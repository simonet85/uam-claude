"""PostgreSQL persistence and similarity search for UAM memories.

This store is the only place that writes ``memories`` and
``memory_embeddings``. Saving is always paired with the embedding computed on
the already filtered content (ADR-7), and a near-identical memory is merged
instead of duplicated.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, Sequence

from .config import DatabaseSettings
from .embeddings import EMBEDDING_DIM


class MemoryStoreError(RuntimeError):
    pass


class MemoryNotFoundError(MemoryStoreError):
    def __init__(self, memory_id: str) -> None:
        super().__init__(f"memory {memory_id} not found")
        self.memory_id = memory_id


class MemoryTransitionError(MemoryStoreError):
    def __init__(self, memory_id: str, current_status: str, expected: str) -> None:
        super().__init__(
            f"memory {memory_id} is {current_status}, expected {expected}"
        )
        self.memory_id = memory_id
        self.current_status = current_status
        self.expected = expected


@dataclass(frozen=True, slots=True)
class MemoryRecord:
    id: str
    content: str
    memory_type: str
    status: str
    confidence: float | None
    source_session_id: str | None
    source_reference: str | None
    created_at: datetime
    updated_at: datetime
    validated_by: str | None = None
    verification_method: str | None = None
    validated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class MemoryHit:
    record: MemoryRecord
    score: float


@dataclass(frozen=True, slots=True)
class NewMemory:
    content: str
    memory_type: str
    source_session_id: str | None
    source_reference: str | None
    confidence: float | None


@dataclass(frozen=True, slots=True)
class SaveOutcome:
    record: MemoryRecord
    created: bool


class MemoryStore(Protocol):
    def search(
        self,
        embedding: Sequence[float],
        *,
        model: str,
        include_hypotheses: bool,
        memory_types: Sequence[str] | None,
        limit: int,
    ) -> list[MemoryHit]: ...

    def save(
        self,
        memory: NewMemory,
        embedding: Sequence[float],
        *,
        model: str,
        merge_max_distance: float,
    ) -> SaveOutcome: ...

    def list_pending(self) -> list[MemoryRecord]: ...

    def find_ids(self, prefix: str, limit: int = 2) -> list[str]: ...

    def transition(
        self,
        memory_id: str,
        *,
        expected_status: str,
        new_status: str,
        validated_by: str,
        verification_method: str,
    ) -> MemoryRecord: ...


def _vector_literal(embedding: Sequence[float]) -> str:
    values = list(embedding)
    if len(values) != EMBEDDING_DIM:
        raise ValueError(
            f"embedding has dimension {len(values)}, expected {EMBEDDING_DIM}"
        )
    for value in values:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("embedding must contain finite numbers")
    return "[" + ",".join(repr(float(value)) for value in values) + "]"


def _confidence(value: object) -> float | None:
    if value is None:
        return None
    return float(value)


def _record(row: Sequence[object]) -> MemoryRecord:
    return MemoryRecord(
        id=str(row[0]),
        content=str(row[1]),
        memory_type=str(row[2]),
        status=str(row[3]),
        confidence=_confidence(row[4]),
        source_session_id=row[5] if isinstance(row[5], str) else None,
        source_reference=row[6] if isinstance(row[6], str) else None,
        created_at=row[7],  # type: ignore[arg-type]
        updated_at=row[8],  # type: ignore[arg-type]
        validated_by=row[9] if isinstance(row[9], str) else None,
        verification_method=row[10] if isinstance(row[10], str) else None,
        validated_at=row[11],  # type: ignore[arg-type]
    )


_RECORD_COLUMNS = (
    "m.id, m.content, m.memory_type, m.status, m.confidence, "
    "m.source_session_id, m.source_reference, m.created_at, m.updated_at, "
    "m.validated_by, m.verification_method, m.validated_at"
)


class PostgresMemoryStore:
    def __init__(self, settings: DatabaseSettings) -> None:
        try:
            import psycopg
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise MemoryStoreError("psycopg is not installed; run uv sync") from exc

        self._psycopg = psycopg
        try:
            if settings.dsn:
                self._conn = psycopg.connect(
                    settings.dsn,
                    autocommit=True,
                    connect_timeout=5,
                    application_name="uam-memory",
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
                    application_name="uam-memory",
                )
        except psycopg.Error as exc:
            target = (
                "UAM_DATABASE_URL"
                if settings.dsn
                else f"{settings.host}:{settings.port}/{settings.dbname}"
            )
            raise MemoryStoreError(
                f"cannot connect to PostgreSQL ({target}, {type(exc).__name__})"
            ) from exc
        self._iterative_scan = False
        self._check_schema()

    def _check_schema(self) -> None:
        try:
            row = self._conn.execute(
                "SELECT to_regclass('public.memories'), "
                "to_regclass('public.memory_embeddings'), "
                "EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector'), "
                "coalesce((SELECT extversion FROM pg_extension "
                "WHERE extname = 'vector'), '')"
            ).fetchone()
        except self._psycopg.Error as exc:
            raise MemoryStoreError(
                f"cannot inspect PostgreSQL schema: {exc}"
            ) from exc
        if not row or row[0] is None or row[1] is None or not row[2]:
            raise MemoryStoreError(
                "UAM schema is missing; run bash db/apply_migrations.sh first"
            )
        match = re.match(r"(\d+)\.(\d+)", str(row[3]))
        self._iterative_scan = bool(
            match and (int(match.group(1)), int(match.group(2))) >= (0, 8)
        )

    def _prepare_vector_scan(self) -> None:
        self._conn.execute("SET LOCAL hnsw.ef_search = 100")
        if self._iterative_scan:
            self._conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")

    def search(
        self,
        embedding: Sequence[float],
        *,
        model: str,
        include_hypotheses: bool,
        memory_types: Sequence[str] | None,
        limit: int,
    ) -> list[MemoryHit]:
        vector = _vector_literal(embedding)
        statuses = ["VERIFIED", "HYPOTHESIS"] if include_hypotheses else ["VERIFIED"]
        sql = (
            f"SELECT {_RECORD_COLUMNS}, e.embedding <=> %s::vector AS distance "
            "FROM memories m "
            "JOIN memory_embeddings e ON e.memory_id = m.id "
            "WHERE m.status = ANY(%s) AND m.status <> 'OBSOLETE' AND e.model = %s"
        )
        params: list[object] = [vector, statuses, model]
        if memory_types:
            sql += " AND m.memory_type = ANY(%s)"
            params.append(list(memory_types))
        sql += " ORDER BY e.embedding <=> %s::vector LIMIT %s"
        params.extend([vector, limit])

        try:
            with self._conn.transaction():
                self._prepare_vector_scan()
                rows = self._conn.execute(sql, params).fetchall()
        except self._psycopg.Error as exc:
            raise MemoryStoreError(f"cannot search memories: {exc}") from exc
        return [
            MemoryHit(record=_record(row), score=1.0 - float(row[12]))
            for row in rows
        ]

    def save(
        self,
        memory: NewMemory,
        embedding: Sequence[float],
        *,
        model: str,
        merge_max_distance: float,
    ) -> SaveOutcome:
        vector = _vector_literal(embedding)
        try:
            with self._conn.transaction():
                self._conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s))",
                    (f"{model}:{memory.memory_type}",),
                )
                self._prepare_vector_scan()
                candidate = self._conn.execute(
                    f"SELECT {_RECORD_COLUMNS}, "
                    "e.embedding <=> %s::vector AS distance "
                    "FROM memories m "
                    "JOIN memory_embeddings e ON e.memory_id = m.id "
                    "WHERE m.memory_type = %s AND m.status <> 'OBSOLETE' "
                    "AND e.model = %s "
                    "ORDER BY e.embedding <=> %s::vector LIMIT 1",
                    (vector, memory.memory_type, model, vector),
                ).fetchone()
                if candidate is not None and float(candidate[12]) <= merge_max_distance:
                    return SaveOutcome(record=_record(candidate), created=False)

                inserted = self._conn.execute(
                    "INSERT INTO memories "
                    "(content, memory_type, status, source_session_id, "
                    "source_reference, confidence) "
                    "VALUES (%s, %s, 'HYPOTHESIS', %s, %s, %s) "
                    "RETURNING id, created_at, updated_at",
                    (
                        memory.content,
                        memory.memory_type,
                        memory.source_session_id,
                        memory.source_reference,
                        memory.confidence,
                    ),
                ).fetchone()
                assert inserted is not None
                self._conn.execute(
                    "INSERT INTO memory_embeddings (memory_id, model, embedding) "
                    "VALUES (%s, %s, %s::vector)",
                    (inserted[0], model, vector),
                )
                record = MemoryRecord(
                    id=str(inserted[0]),
                    content=memory.content,
                    memory_type=memory.memory_type,
                    status="HYPOTHESIS",
                    confidence=memory.confidence,
                    source_session_id=memory.source_session_id,
                    source_reference=memory.source_reference,
                    created_at=inserted[1],
                    updated_at=inserted[2],
                )
                return SaveOutcome(record=record, created=True)
        except self._psycopg.Error as exc:
            raise MemoryStoreError(f"cannot save memory: {exc}") from exc

    def list_pending(self) -> list[MemoryRecord]:
        try:
            rows = self._conn.execute(
                f"SELECT {_RECORD_COLUMNS} FROM memories m "
                "WHERE m.status = 'HYPOTHESIS' "
                "ORDER BY m.created_at, m.id"
            ).fetchall()
        except self._psycopg.Error as exc:
            raise MemoryStoreError(f"cannot list pending memories: {exc}") from exc
        return [_record(row) for row in rows]

    def find_ids(self, prefix: str, limit: int = 2) -> list[str]:
        """Return up to ``limit`` memory ids starting with ``prefix``.

        ``prefix`` must already be restricted to hex digits and hyphens, so
        it carries no LIKE wildcard.
        """
        try:
            rows = self._conn.execute(
                "SELECT m.id::text FROM memories m "
                "WHERE m.id::text LIKE %s ORDER BY m.id LIMIT %s",
                (prefix + "%", limit),
            ).fetchall()
        except self._psycopg.Error as exc:
            raise MemoryStoreError(f"cannot look up memory ids: {exc}") from exc
        return [row[0] for row in rows]

    def transition(
        self,
        memory_id: str,
        *,
        expected_status: str,
        new_status: str,
        validated_by: str,
        verification_method: str,
    ) -> MemoryRecord:
        if new_status not in ("VERIFIED", "OBSOLETE"):
            raise ValueError(f"unsupported transition target {new_status!r}")
        try:
            with self._conn.transaction():
                row = self._conn.execute(
                    f"SELECT {_RECORD_COLUMNS} FROM memories m "
                    "WHERE m.id = %s FOR UPDATE",
                    (memory_id,),
                ).fetchone()
                if row is None:
                    raise MemoryNotFoundError(memory_id)
                current = _record(row)
                if current.status != expected_status:
                    raise MemoryTransitionError(
                        memory_id, current.status, expected_status
                    )
                self._conn.execute(
                    "UPDATE memories SET status = %s, validated_by = %s, "
                    "verification_method = %s, validated_at = now() "
                    "WHERE id = %s",
                    (new_status, validated_by, verification_method, memory_id),
                )
                updated = self._conn.execute(
                    f"SELECT {_RECORD_COLUMNS} FROM memories m WHERE m.id = %s",
                    (memory_id,),
                ).fetchone()
                assert updated is not None
                return _record(updated)
        except self._psycopg.Error as exc:
            raise MemoryStoreError(f"cannot transition memory: {exc}") from exc

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> PostgresMemoryStore:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()


__all__ = [
    "MemoryHit",
    "MemoryNotFoundError",
    "MemoryRecord",
    "MemoryStore",
    "MemoryStoreError",
    "MemoryTransitionError",
    "NewMemory",
    "PostgresMemoryStore",
    "SaveOutcome",
]
