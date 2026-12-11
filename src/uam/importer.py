"""Idempotent importer for Claude Code JSONL sessions.

The importer only writes cleaned episodes to ``memory_sources`` and
``memory_episodes``. It never creates memories or embeddings (ADR-3), and every
text is passed through the secret filter before it reaches the store.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from .config import ConfigError, load_database_settings, load_project_env, resolve_roots
from .secrets import DEFAULT_FILTER, SecretFilter
from .store import (
    EpisodeRecord,
    EpisodeState,
    EpisodeUpdate,
    ImportStore,
    PostgresStore,
    SourceState,
    SourceUpdate,
    StoreConflict,
    StoreError,
)

logger = logging.getLogger(__name__)

EPISODE_KIND = "turn"
MAX_EVENT_CHARS = 8000
MAX_SUMMARY_CHARS = 24000
SESSION_HEADER_LINES = 100


@dataclass
class ImportStats:
    dry_run: bool
    root_count: int
    unavailable_roots: int = 0
    files_discovered: int = 0
    duplicate_sessions: int = 0
    files_imported: int = 0
    files_skipped: int = 0
    files_failed: int = 0
    lines_processed: int = 0
    events_imported: int = 0
    episodes_created: int = 0
    episodes_updated: int = 0
    episodes_deleted: int = 0
    redacted_events: int = 0
    rejected_events: int = 0
    invalid_lines: int = 0
    ignored_records: int = 0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class SessionFile:
    path: Path
    root: Path
    root_index: int
    session_id: str


@dataclass(frozen=True, slots=True)
class NormalizedEvent:
    segments: tuple[str, ...]
    is_user_prompt: bool
    timestamp: datetime | None
    cwd: str | None


@dataclass
class _Turn:
    line_start: int
    last_line: int
    replacement_id: str | None = None
    segments: list[str] = field(default_factory=list)
    occurred_at: datetime | None = None
    redacted: bool = False
    event_count: int = 0

    def add_segment(self, text: str, *, redacted: bool, occurred_at: datetime | None) -> None:
        self.segments.append(text)
        self.redacted = self.redacted or redacted
        self.event_count += 1
        if self.occurred_at is None and occurred_at is not None:
            self.occurred_at = occurred_at


def discover_session_files(
    roots: Sequence[Path], stats: ImportStats
) -> list[SessionFile]:
    files: list[SessionFile] = []
    seen_paths: set[str] = set()

    for index, root in enumerate(roots):
        try:
            root_exists = root.exists()
            is_file = root_exists and root.is_file()
            is_dir = root_exists and root.is_dir()
        except OSError as exc:
            stats.unavailable_roots += 1
            logger.warning("project root unavailable: %s (%s)", root, exc)
            continue

        if not root_exists:
            stats.unavailable_roots += 1
            logger.warning("project root unavailable: %s", root)
            continue

        if is_file:
            candidates = [root] if root.suffix.lower() == ".jsonl" else []
            if not candidates:
                stats.unavailable_roots += 1
                logger.warning("project root is not a JSONL file: %s", root)
        elif is_dir:
            try:
                candidates = sorted(
                    (path for path in root.rglob("*.jsonl") if path.is_file()),
                    key=lambda path: os.path.normcase(str(path)),
                )
            except OSError as exc:
                stats.unavailable_roots += 1
                logger.warning("cannot scan project root %s: %s", root, exc)
                continue
        else:
            stats.unavailable_roots += 1
            logger.warning("project root is neither a file nor a directory: %s", root)
            continue

        for path in candidates:
            key = _path_key(path)
            if key in seen_paths:
                continue
            seen_paths.add(key)
            session_id = _read_session_id(path)
            if not session_id:
                session_id = _fallback_session_id(path)
                logger.debug(
                    "no sessionId in first %d lines of %s; using %s",
                    SESSION_HEADER_LINES,
                    path,
                    session_id,
                )
            files.append(
                SessionFile(
                    path=path,
                    root=root,
                    root_index=index,
                    session_id=session_id,
                )
            )

    files.sort(key=lambda item: (item.root_index, os.path.normcase(str(item.path))))
    stats.files_discovered = len(files)
    return files


def select_unique_sessions(
    files: Sequence[SessionFile], store: ImportStore, stats: ImportStats
) -> list[SessionFile]:
    grouped: dict[str, list[SessionFile]] = {}
    for item in files:
        grouped.setdefault(item.session_id, []).append(item)

    selected: list[SessionFile] = []
    for session_id, group in grouped.items():
        if len(group) == 1:
            selected.append(group[0])
            continue

        chosen = group[0]
        source = store.get_source(session_id)
        if source is not None:
            for item in group:
                if _same_path(item.path, source.file_path):
                    chosen = item
                    break

        skipped = [item for item in group if item is not chosen]
        stats.duplicate_sessions += len(skipped)
        logger.warning(
            "duplicate session %s: keeping %s, skipping %s",
            session_id,
            chosen.path,
            ", ".join(str(item.path) for item in skipped),
        )
        selected.append(chosen)

    selected.sort(key=lambda item: (item.root_index, os.path.normcase(str(item.path))))
    return selected


def run_import(
    roots: Sequence[Path],
    store: ImportStore,
    *,
    dry_run: bool = False,
    secret_filter: SecretFilter = DEFAULT_FILTER,
) -> ImportStats:
    stats = ImportStats(dry_run=dry_run, root_count=len(roots))

    files = discover_session_files(roots, stats)
    selected = select_unique_sessions(files, store, stats)

    for item in selected:
        logger.info("importing session %s from %s", item.session_id, item.path)
        try:
            _import_file(item, store, stats, dry_run=dry_run, secret_filter=secret_filter)
        except StoreConflict as exc:
            stats.files_failed += 1
            logger.error("import conflict for %s: %s", item.path, exc)
        except StoreError as exc:
            stats.files_failed += 1
            logger.error("import failed for %s: %s", item.path, exc)
        except OSError as exc:
            stats.files_failed += 1
            logger.error("cannot read %s: %s", item.path, exc)

    logger.info(
        "import %s: files=%d imported=%d skipped=%d failed=%d episodes=+%d ~%d -%d",
        "dry-run" if dry_run else "complete",
        stats.files_discovered,
        stats.files_imported,
        stats.files_skipped,
        stats.files_failed,
        stats.episodes_created,
        stats.episodes_updated,
        stats.episodes_deleted,
    )
    return stats


def _import_file(
    item: SessionFile,
    store: ImportStore,
    stats: ImportStats,
    *,
    dry_run: bool,
    secret_filter: SecretFilter,
) -> None:
    source = store.get_source(item.session_id)
    data = item.path.read_bytes()
    file_sha256 = hashlib.sha256(data).hexdigest()
    lines = _complete_lines(data)
    total_lines = len(lines)

    if source is not None:
        if (
            source.file_sha256 == file_sha256
            and source.import_status == "COMPLETE"
            and source.lines_read == total_lines
        ):
            stats.files_skipped += 1
            logger.info("unchanged session skipped: %s", item.path)
            return
        if total_lines < source.lines_read:
            stats.files_failed += 1
            logger.error(
                "session file shrank from %d to %d complete lines; refusing to "
                "rewrite history: %s",
                source.lines_read,
                total_lines,
                item.path,
            )
            return
        if (
            source.import_status == "COMPLETE"
            and source.file_sha256 != file_sha256
            and total_lines == source.lines_read
        ):
            stats.files_skipped += 1
            logger.warning(
                "session file changed without new complete lines; skipped: %s",
                item.path,
            )
            return
        episodes = store.list_episodes(source.id)
        start_line, replacement = _resume_point(source, episodes)
    else:
        episodes = []
        start_line = 1
        replacement = None

    lines_to_scan = max(0, total_lines - start_line + 1)
    stats.lines_processed += lines_to_scan

    new_episodes, updated_episodes, deleted_episode_ids, project_path = _scan_turns(
        item=item,
        lines=lines,
        start_line=start_line,
        total_lines=total_lines,
        replacement=replacement,
        stats=stats,
        secret_filter=secret_filter,
    )

    update = SourceUpdate(
        session_id=item.session_id,
        file_path=str(item.path),
        project_path=project_path,
        file_sha256=file_sha256,
        lines_read=total_lines,
        episodes=tuple(new_episodes),
        updated_episodes=tuple(updated_episodes),
        deleted_episode_ids=tuple(deleted_episode_ids),
        expected_source_id=source.id if source is not None else None,
        expected_file_sha256=source.file_sha256 if source is not None else None,
        expected_lines_read=source.lines_read if source is not None else None,
    )

    if dry_run:
        stats.files_imported += 1
        stats.episodes_created += len(new_episodes)
        stats.episodes_updated += len(updated_episodes)
        stats.episodes_deleted += len(deleted_episode_ids)
        logger.info(
            "dry-run: would write %d new, %d updated, %d deleted episodes for %s",
            len(new_episodes),
            len(updated_episodes),
            len(deleted_episode_ids),
            item.path,
        )
        return

    store.apply_source_update(update)
    stats.files_imported += 1
    stats.episodes_created += len(new_episodes)
    stats.episodes_updated += len(updated_episodes)
    stats.episodes_deleted += len(deleted_episode_ids)


def _resume_point(
    source: SourceState, episodes: Sequence[EpisodeState]
) -> tuple[int, EpisodeState | None]:
    if episodes:
        last = max(episodes, key=lambda episode: (episode.line_end, episode.line_start))
        if last.line_end == source.lines_read:
            return last.line_start, last
    return source.lines_read + 1, None


def _scan_turns(
    *,
    item: SessionFile,
    lines: Sequence[bytes],
    start_line: int,
    total_lines: int,
    replacement: EpisodeState | None,
    stats: ImportStats,
    secret_filter: SecretFilter,
) -> tuple[list[EpisodeRecord], list[EpisodeUpdate], list[str], str | None]:
    new_episodes: list[EpisodeRecord] = []
    updated_episodes: list[EpisodeUpdate] = []
    deleted_ids: list[str] = []
    project_path: str | None = None
    current: _Turn | None = None

    first_line = max(1, start_line)
    for line_number in range(first_line, total_lines + 1):
        raw = lines[line_number - 1]
        event = _normalize_line(
            raw,
            path=item.path,
            line_number=line_number,
            stats=stats,
        )
        if event is not None and project_path is None and event.cwd:
            cwd_result = secret_filter.filter(
                event.cwd,
                source_path=str(item.path),
                session_id=item.session_id,
                line_number=line_number,
            )
            if not cwd_result.rejected:
                project_path = cwd_result.require_text()

        is_reopen_start = (
            replacement is not None
            and current is None
            and line_number == replacement.line_start
        )
        is_new_prompt = event is not None and event.is_user_prompt

        if is_reopen_start:
            current = _Turn(
                line_start=line_number,
                last_line=line_number,
                replacement_id=replacement.id,
            )
        elif current is not None and is_new_prompt:
            _finalize_turn(current, item.session_id, new_episodes, updated_episodes, deleted_ids)
            current = _Turn(line_start=line_number, last_line=line_number)
        elif current is None and is_new_prompt:
            current = _Turn(line_start=line_number, last_line=line_number)

        if current is not None:
            current.last_line = line_number

        if event is None or current is None:
            continue

        accepted, summary, redacted = _filter_event(
            event,
            path=item.path,
            session_id=item.session_id,
            line_number=line_number,
            secret_filter=secret_filter,
            stats=stats,
        )
        if not accepted:
            continue
        current.add_segment(
            summary,
            redacted=redacted,
            occurred_at=event.timestamp,
        )

    if current is not None:
        if total_lines >= current.line_start:
            current.last_line = max(current.last_line, total_lines)
        _finalize_turn(current, item.session_id, new_episodes, updated_episodes, deleted_ids)

    return new_episodes, updated_episodes, deleted_ids, project_path


def _finalize_turn(
    turn: _Turn,
    session_id: str,
    new_episodes: list[EpisodeRecord],
    updated_episodes: list[EpisodeUpdate],
    deleted_ids: list[str],
) -> None:
    summary = _truncate("\n".join(turn.segments), MAX_SUMMARY_CHARS)
    if turn.event_count == 0 or not summary.strip():
        if turn.replacement_id is not None:
            deleted_ids.append(turn.replacement_id)
        return

    line_end = max(turn.last_line, turn.line_start)
    event_hash = _event_hash(session_id, turn.line_start, line_end, summary)

    if turn.replacement_id is not None:
        updated_episodes.append(
            EpisodeUpdate(
                episode_id=turn.replacement_id,
                line_start=turn.line_start,
                line_end=line_end,
                event_hash=event_hash,
                kind=EPISODE_KIND,
                summary=summary,
                redacted=turn.redacted,
                occurred_at=turn.occurred_at,
            )
        )
        return

    new_episodes.append(
        EpisodeRecord(
            line_start=turn.line_start,
            line_end=line_end,
            event_hash=event_hash,
            kind=EPISODE_KIND,
            summary=summary,
            redacted=turn.redacted,
            occurred_at=turn.occurred_at,
        )
    )


def _normalize_line(
    raw: bytes,
    *,
    path: Path,
    line_number: int,
    stats: ImportStats,
) -> NormalizedEvent | None:
    text = raw.decode("utf-8", errors="replace").rstrip("\r")
    if not text.strip():
        stats.ignored_records += 1
        return None
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        stats.invalid_lines += 1
        logger.warning(
            "invalid JSON ignored: path=%s line=%d column=%d",
            path,
            line_number,
            exc.colno,
        )
        return None
    if not isinstance(value, dict):
        stats.ignored_records += 1
        return None

    event = _normalize_record(value)
    if event is None:
        stats.ignored_records += 1
        return None
    return _without_nul(event)


def _without_nul(event: NormalizedEvent) -> NormalizedEvent:
    # JSON may carry \u0000 (binary tool output); PostgreSQL text refuses NUL
    # and would fail the whole file's transaction.
    if not any("\x00" in part for part in event.segments) and (
        event.cwd is None or "\x00" not in event.cwd
    ):
        return event
    return replace(
        event,
        segments=tuple(part.replace("\x00", "") for part in event.segments),
        cwd=None if event.cwd is None else event.cwd.replace("\x00", ""),
    )


def _normalize_record(record: dict[str, Any]) -> NormalizedEvent | None:
    record_type = record.get("type")
    if record_type not in {"user", "assistant"}:
        return None
    if record.get("isSidechain") is True or record.get("isMeta") is True:
        return None

    message = record.get("message")
    if not isinstance(message, dict):
        return None
    role = message.get("role") or record_type
    if role not in {"user", "assistant"} or role != record_type:
        return None

    content = message.get("content")
    segments: list[str] = []
    has_user_text = False

    if isinstance(content, str):
        cleaned = content.strip()
        if cleaned:
            segments.append(f"{role}: {cleaned}")
            has_user_text = role == "user"
    elif isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "text":
                block_text = block.get("text")
                if isinstance(block_text, str) and block_text.strip():
                    segments.append(f"{role}: {block_text.strip()}")
                    if role == "user":
                        has_user_text = True
            elif block_type == "tool_use" and role == "assistant":
                name = block.get("name")
                if not isinstance(name, str) or not name.strip():
                    name = "unknown"
                payload = _serialize_tool_input(block.get("input"))
                if payload:
                    segments.append(f"tool_call {name}: {payload}")
                else:
                    segments.append(f"tool_call {name}")
            elif block_type == "tool_result" and role == "user":
                result_text = _content_text(block.get("content"))
                if result_text.strip():
                    label = "error" if block.get("is_error") is True else "tool_result"
                    segments.append(f"{label}: {result_text.strip()}")
                else:
                    segments.append("tool_result: [non-text]")
            elif block_type == "image" and role == "user":
                segments.append("image: [non-text]")

    if not segments:
        return None

    timestamp = _parse_timestamp(record.get("timestamp"))
    cwd = record.get("cwd")
    if not isinstance(cwd, str) or not cwd.strip():
        cwd = None
    return NormalizedEvent(
        segments=tuple(segments),
        is_user_prompt=has_user_text,
        timestamp=timestamp,
        cwd=cwd,
    )


def _filter_event(
    event: NormalizedEvent,
    *,
    path: Path,
    session_id: str,
    line_number: int,
    secret_filter: SecretFilter,
    stats: ImportStats,
) -> tuple[bool, str, bool]:
    combined = "\n".join(event.segments)
    result = secret_filter.filter(
        combined,
        source_path=str(path),
        session_id=session_id,
        line_number=line_number,
    )
    if result.rejected:
        stats.rejected_events += 1
        return False, "", False
    if result.redacted:
        stats.redacted_events += 1
    stats.events_imported += 1
    return True, _truncate(result.require_text(), MAX_EVENT_CHARS), result.redacted


def _serialize_tool_input(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
    except (TypeError, ValueError):
        return str(value)


def _content_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") == "text" and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif item.get("type") == "image":
                    parts.append("[image]")
        return "\n".join(parts)
    return _serialize_tool_input(value)


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _event_hash(session_id: str, line_start: int, line_end: int, summary: str) -> str:
    payload = f"{session_id}\0{line_start}\0{line_end}\0{summary}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = text[: max(0, limit - 1)]
    last_open = head.rfind("[")
    last_close = head.rfind("]")
    if last_open > last_close:
        head = head[:last_open]
    return head.rstrip() + "…"


def _complete_lines(data: bytes) -> list[bytes]:
    parts = data.split(b"\n")
    return parts[:-1]


def _read_session_id(path: Path) -> str | None:
    try:
        with path.open("rb") as handle:
            for index, raw in enumerate(handle):
                if index >= SESSION_HEADER_LINES:
                    break
                line = raw.rstrip(b"\r\n")
                if not line:
                    continue
                try:
                    value = json.loads(line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict):
                    session_id = value.get("sessionId")
                    if isinstance(session_id, str) and session_id.strip():
                        return session_id.strip()
    except OSError:
        return None
    return None


def _fallback_session_id(path: Path) -> str:
    return path.stem or path.name


def _path_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _same_path(left: Path, right: str) -> bool:
    return _path_key(left) == os.path.normcase(os.path.abspath(str(Path(right))))


def _format_summary(stats: ImportStats) -> str:
    mode = "dry-run (no rows written)" if stats.dry_run else "apply"
    action = "would import" if stats.dry_run else "imported"
    return (
        f"{mode}: roots={stats.root_count} unavailable={stats.unavailable_roots} "
        f"files={stats.files_discovered} {action}={stats.files_imported} "
        f"skipped={stats.files_skipped} failed={stats.files_failed} "
        f"duplicates={stats.duplicate_sessions}; "
        f"episodes created={stats.episodes_created} updated={stats.episodes_updated} "
        f"deleted={stats.episodes_deleted}; events={stats.events_imported} "
        f"redacted={stats.redacted_events} rejected={stats.rejected_events} "
        f"invalid_lines={stats.invalid_lines}"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="uam-import",
        description=(
            "Import Claude Code JSONL sessions into PostgreSQL without creating "
            "memories (ADR-3)."
        ),
    )
    parser.add_argument(
        "--root",
        action="append",
        metavar="PATH",
        help=(
            "Session root to scan; repeatable. Defaults to UAM_PROJECT_ROOTS "
            "or the Windows/WSL2 Claude project directories."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read the database state and report planned work without writing.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the import statistics as JSON on stdout.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Log every imported or skipped session.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    load_project_env()

    try:
        roots = resolve_roots(args.root)
        if not roots:
            raise ConfigError("no project roots configured")
        settings = load_database_settings()
        with PostgresStore(settings) as store:
            stats = run_import(roots, store, dry_run=args.dry_run)
    except (ConfigError, StoreError) as exc:
        print(f"import failed: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(stats.as_dict(), ensure_ascii=False, indent=2))
    else:
        print(_format_summary(stats))

    if stats.files_failed:
        return 1
    if stats.root_count and stats.unavailable_roots == stats.root_count:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
