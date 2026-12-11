"""PostgreSQL persistence for the JSONL importer.

This module only writes ``memory_sources`` and ``memory_episodes``. It never
writes to the ``memories`` or ``memory_embeddings`` tables: imports create no
memory (ADR-3).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from .config import DatabaseSettings


class StoreError(RuntimeError):
    pass


class StoreConflict(StoreError):
    pass


@dataclass(frozen=True, slots=True)
class SourceState:
    id: str
    session_id: str
    file_path: str
    file_sha256: str
    lines_read: int
    import_status: str


@dataclass(frozen=True, slots=True)
class EpisodeState:
    id: str
    line_start: int
    line_end: int
    event_hash: str


@dataclass(frozen=True, slots=True)
class EpisodeRecord:
    line_start: int
    line_end: int
    event_hash: str
    kind: str
    summary: str
    redacted: bool
    occurred_at: datetime | None


@dataclass(frozen=True, slots=True)
class EpisodeUpdate:
    episode_id: str
    line_start: int
    line_end: int
    event_hash: str
    kind: str
    summary: str
    redacted: bool
    occurred_at: datetime | None


@dataclass(frozen=True, slots=True)
class SourceUpdate:
    session_id: str
    file_path: str
    project_path: str | None
    file_sha256: str
    lines_read: int
    episodes: tuple[EpisodeRecord, ...] = ()
    updated_episodes: tuple[EpisodeUpdate, ...] = ()
    deleted_episode_ids: tuple[str, ...] = ()
    expected_source_id: str | None = None
    expected_file_sha256: str | None = None
    expected_lines_read: int | None = None


class ImportStore(Protocol):
    def get_source(self, session_id: str) -> SourceState | None: ...

    def list_episodes(self, source_id: str) -> list[EpisodeState]: ...

    def apply_source_update(self, update: SourceUpdate) -> None: ...


class PostgresStore:
    def __init__(self, settings: DatabaseSettings) -> None:
        try:
            import psycopg
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise StoreError("psycopg is not installed; run uv sync") from exc

        self._psycopg = psycopg
        try:
            if settings.dsn:
                self._conn = psycopg.connect(
                    settings.dsn,
                    autocommit=True,
                    connect_timeout=5,
                    application_name="uam-importer",
                )
            else:
                self._conn = psycopg.connect(
                    host=settings.host,
                    port=settings.port,
                    dbname=settings.dbname,
                    user=settings.user,
                    password=settings.password,
                    autocommit=True,
                    connect_timeout=5,
                    application_name="uam-importer",
                )
        except psycopg.Error as exc:
            target = (
                "UAM_DATABASE_URL"
                if settings.dsn
                else f"{settings.host}:{settings.port}/{settings.dbname}"
            )
            raise StoreError(
                f"cannot connect to PostgreSQL ({target}, {type(exc).__name__})"
            ) from exc
        self._check_schema()

    def _check_schema(self) -> None:
        try:
            row = self._conn.execute(
                "SELECT to_regclass('public.memory_sources'), "
                "to_regclass('public.memory_episodes'), "
                "to_regclass('public.memories')"
            ).fetchone()
        except self._psycopg.Error as exc:
            raise StoreError(f"cannot inspect PostgreSQL schema: {exc}") from exc
        if not row or any(value is None for value in row):
            raise StoreError(
                "UAM schema is missing; run bash db/apply_migrations.sh first"
            )

    def get_source(self, session_id: str) -> SourceState | None:
        try:
            row = self._conn.execute(
                "SELECT id, session_id, file_path, file_sha256, lines_read, "
                "import_status FROM memory_sources WHERE session_id = %s",
                (session_id,),
            ).fetchone()
        except self._psycopg.Error as exc:
            raise StoreError(f"cannot read memory source: {exc}") from exc
        if row is None:
            return None
        return SourceState(
            id=str(row[0]),
            session_id=row[1],
            file_path=row[2],
            file_sha256=row[3],
            lines_read=row[4],
            import_status=row[5],
        )

    def list_episodes(self, source_id: str) -> list[EpisodeState]:
        try:
            rows = self._conn.execute(
                "SELECT id, line_start, line_end, event_hash FROM memory_episodes "
                "WHERE source_id = %s ORDER BY line_start, line_end",
                (source_id,),
            ).fetchall()
        except self._psycopg.Error as exc:
            raise StoreError(f"cannot read memory episodes: {exc}") from exc
        return [
            EpisodeState(
                id=str(row[0]),
                line_start=row[1],
                line_end=row[2],
                event_hash=row[3],
            )
            for row in rows
        ]

    def apply_source_update(self, update: SourceUpdate) -> None:
        try:
            with self._conn.transaction():
                self._apply_source_update(update)
        except StoreError:
            raise
        except self._psycopg.Error as exc:
            raise StoreError(f"cannot commit source update: {exc}") from exc

    def _apply_source_update(self, update: SourceUpdate) -> None:
        cursor = self._conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))", (update.session_id,)
        )
        cursor.close()

        row = self._conn.execute(
            "SELECT id, file_sha256, lines_read FROM memory_sources "
            "WHERE session_id = %s FOR UPDATE",
            (update.session_id,),
        ).fetchone()

        if update.expected_source_id is None:
            if row is not None:
                raise StoreConflict(
                    f"source {update.session_id!r} appeared during import"
                )
            source_id = self._conn.execute(
                "INSERT INTO memory_sources "
                "(file_path, project_path, session_id, file_sha256, lines_read, "
                "import_status, imported_at) "
                "VALUES (%s, %s, %s, %s, %s, 'COMPLETE', now()) RETURNING id",
                (
                    update.file_path,
                    update.project_path,
                    update.session_id,
                    update.file_sha256,
                    update.lines_read,
                ),
            ).fetchone()[0]
        else:
            if row is None:
                raise StoreConflict(
                    f"source {update.session_id!r} disappeared during import"
                )
            current_id, current_sha, current_lines = row
            if (
                str(current_id) != update.expected_source_id
                or current_sha != update.expected_file_sha256
                or current_lines != update.expected_lines_read
            ):
                raise StoreConflict(
                    f"source {update.session_id!r} changed during import"
                )
            source_id = current_id
            self._conn.execute(
                "UPDATE memory_sources SET file_path = %s, "
                "project_path = COALESCE(%s, project_path), file_sha256 = %s, "
                "lines_read = %s, import_status = 'COMPLETE', imported_at = now() "
                "WHERE id = %s",
                (
                    update.file_path,
                    update.project_path,
                    update.file_sha256,
                    update.lines_read,
                    source_id,
                ),
            )

        for episode_id in update.deleted_episode_ids:
            cursor = self._conn.execute(
                "DELETE FROM memory_episodes WHERE id = %s AND source_id = %s",
                (episode_id, source_id),
            )
            if cursor.rowcount != 1:
                raise StoreConflict(
                    f"episode {episode_id!r} is not attached to this source"
                )

        for episode in update.updated_episodes:
            cursor = self._conn.execute(
                "UPDATE memory_episodes SET line_start = %s, line_end = %s, "
                "event_hash = %s, kind = %s, summary = %s, redacted = %s, "
                "occurred_at = %s WHERE id = %s AND source_id = %s",
                (
                    episode.line_start,
                    episode.line_end,
                    episode.event_hash,
                    episode.kind,
                    episode.summary,
                    episode.redacted,
                    episode.occurred_at,
                    episode.episode_id,
                    source_id,
                ),
            )
            if cursor.rowcount != 1:
                raise StoreConflict(
                    f"episode {episode.episode_id!r} is not attached to this source"
                )

        if update.episodes:
            with self._conn.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO memory_episodes "
                    "(source_id, line_start, line_end, event_hash, kind, summary, "
                    "redacted, occurred_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    [
                        (
                            source_id,
                            episode.line_start,
                            episode.line_end,
                            episode.event_hash,
                            episode.kind,
                            episode.summary,
                            episode.redacted,
                            episode.occurred_at,
                        )
                        for episode in update.episodes
                    ],
                )

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> PostgresStore:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()
