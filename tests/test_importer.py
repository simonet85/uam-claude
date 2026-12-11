from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from uam.importer import ImportStats, run_import
from uam.store import (
    EpisodeRecord,
    EpisodeState,
    EpisodeUpdate,
    SourceState,
    SourceUpdate,
)

SESSION = "session-r3"
CWD = r"C:\work\demo"
TIMESTAMP = "2026-01-01T12:00:00Z"
OCCURRED_AT = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _record(
    role: str,
    content: object,
    *,
    session: str = SESSION,
    timestamp: str = TIMESTAMP,
    **extra: object,
) -> dict[str, object]:
    value: dict[str, object] = {
        "type": role,
        "sessionId": session,
        "timestamp": timestamp,
        "cwd": CWD,
        "message": {"role": role, "content": content},
    }
    value.update(extra)
    return value


def _write_jsonl(path: Path, records: list[dict[str, object]]) -> None:
    body = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body.encode("utf-8"))


class FakeStore:
    def __init__(self) -> None:
        self.sources: dict[str, SourceState] = {}
        self.episodes: dict[str, list[EpisodeState]] = {}
        self.records: dict[str, EpisodeRecord | EpisodeUpdate] = {}
        self.projects: dict[str, str | None] = {}
        self.applied: list[SourceUpdate] = []
        self._source_seq = 0
        self._episode_seq = 0

    def get_source(self, session_id: str) -> SourceState | None:
        return self.sources.get(session_id)

    def list_episodes(self, source_id: str) -> list[EpisodeState]:
        return sorted(
            self.episodes.get(source_id, []),
            key=lambda episode: (episode.line_start, episode.line_end),
        )

    def apply_source_update(self, update: SourceUpdate) -> None:
        current = self.sources.get(update.session_id)
        if update.expected_source_id is None:
            assert current is None
            self._source_seq += 1
            source_id = f"source-{self._source_seq}"
        else:
            assert current is not None
            assert current.id == update.expected_source_id
            assert current.file_sha256 == update.expected_file_sha256
            assert current.lines_read == update.expected_lines_read
            source_id = current.id

        self.sources[update.session_id] = SourceState(
            id=source_id,
            session_id=update.session_id,
            file_path=update.file_path,
            file_sha256=update.file_sha256,
            lines_read=update.lines_read,
            import_status="COMPLETE",
        )
        self.projects[source_id] = update.project_path
        episodes = self.episodes.setdefault(source_id, [])

        for episode_id in update.deleted_episode_ids:
            assert any(episode.id == episode_id for episode in episodes)
            episodes[:] = [
                episode for episode in episodes if episode.id != episode_id
            ]
            self.records.pop(episode_id, None)

        for item in update.updated_episodes:
            assert any(episode.id == item.episode_id for episode in episodes)
            episodes[:] = [
                replace(
                    episode,
                    line_start=item.line_start,
                    line_end=item.line_end,
                    event_hash=item.event_hash,
                )
                if episode.id == item.episode_id
                else episode
                for episode in episodes
            ]
            self.records[item.episode_id] = item

        for record in update.episodes:
            self._episode_seq += 1
            episode_id = f"episode-{self._episode_seq}"
            episodes.append(
                EpisodeState(
                    id=episode_id,
                    line_start=record.line_start,
                    line_end=record.line_end,
                    event_hash=record.event_hash,
                )
            )
            self.records[episode_id] = record

        self.applied.append(update)


def test_t1_import_builds_one_episode_per_turn(tmp_path: Path) -> None:
    session_file = tmp_path / "projects" / "demo" / f"{SESSION}.jsonl"
    _write_jsonl(
        session_file,
        [
            _record("user", "Bonjour"),
            _record("assistant", "Salut"),
        ],
    )
    store = FakeStore()

    stats = run_import([session_file.parent], store)

    assert stats.files_discovered == 1
    assert stats.files_imported == 1
    assert stats.episodes_created == 1
    assert stats.events_imported == 2

    source = store.get_source(SESSION)
    assert source is not None
    assert source.lines_read == 2
    assert source.import_status == "COMPLETE"
    assert store.projects[source.id] == CWD

    episodes = store.list_episodes(source.id)
    assert len(episodes) == 1
    assert episodes[0].line_start == 1
    assert episodes[0].line_end == 2
    summary = store.records[episodes[0].id].summary
    assert summary == "user: Bonjour\nassistant: Salut"
    assert store.records[episodes[0].id].kind == "turn"
    assert store.records[episodes[0].id].occurred_at == OCCURRED_AT
    expected_hash = hashlib.sha256(
        f"{SESSION}\0{1}\0{2}\0{summary}".encode("utf-8")
    ).hexdigest()
    assert episodes[0].event_hash == expected_hash


def test_import_normalizes_content_blocks_and_ignores_meta(tmp_path: Path) -> None:
    session_file = tmp_path / "session.jsonl"
    _write_jsonl(
        session_file,
        [
            _record("user", "Lis le README"),
            _record(
                "assistant",
                [
                    {"type": "thinking", "thinking": "raisonnement interne"},
                    {"type": "text", "text": "Je lis."},
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "Read",
                        "input": {"path": "README.md"},
                    },
                ],
            ),
            _record(
                "user",
                [{"type": "tool_result", "tool_use_id": "t1", "content": "contenu"}],
            ),
            {"type": "system", "subtype": "turn_duration", "durationMs": 12},
            _record("assistant", "Fini."),
            _record("assistant", "sous-agent", isSidechain=True),
            _record("assistant", "meta", isMeta=True),
        ],
    )
    store = FakeStore()

    stats = run_import([session_file.parent], store)

    source = store.get_source(SESSION)
    assert source is not None
    episodes = store.list_episodes(source.id)
    assert len(episodes) == 1
    assert episodes[0].line_start == 1
    assert episodes[0].line_end == 7
    assert store.records[episodes[0].id].summary == (
        "user: Lis le README\n"
        "assistant: Je lis.\n"
        'tool_call Read: {"path":"README.md"}\n'
        "tool_result: contenu\n"
        "assistant: Fini."
    )
    assert stats.invalid_lines == 0


def test_t2_rerun_is_idempotent_and_growth_reopens_last_turn(
    tmp_path: Path,
) -> None:
    session_file = tmp_path / "session.jsonl"
    _write_jsonl(
        session_file,
        [
            _record("user", "Premiere question"),
            _record("assistant", "Premiere reponse"),
        ],
    )
    store = FakeStore()

    first = run_import([session_file.parent], store)
    assert first.files_imported == 1
    assert first.episodes_created == 1
    source = store.get_source(SESSION)
    assert source is not None
    episode_id = store.list_episodes(source.id)[0].id

    second = run_import([session_file.parent], store)
    assert second.files_skipped == 1
    assert second.episodes_created == 0
    assert len(store.applied) == 1

    _write_jsonl(
        session_file,
        [
            _record("user", "Premiere question"),
            _record("assistant", "Premiere reponse"),
            _record("assistant", "Suite de la reponse"),
        ],
    )
    third = run_import([session_file.parent], store)

    assert third.episodes_created == 0
    assert third.episodes_updated == 1
    source = store.get_source(SESSION)
    assert source is not None
    episodes = store.list_episodes(source.id)
    assert len(episodes) == 1
    assert episodes[0].id == episode_id
    assert episodes[0].line_end == 3
    assert store.records[episode_id].summary == (
        "user: Premiere question\n"
        "assistant: Premiere reponse\n"
        "assistant: Suite de la reponse"
    )

    _write_jsonl(
        session_file,
        [
            _record("user", "Premiere question"),
            _record("assistant", "Premiere reponse"),
            _record("assistant", "Suite de la reponse"),
            _record("user", "Deuxieme question"),
            _record("assistant", "Deuxieme reponse"),
        ],
    )
    fourth = run_import([session_file.parent], store)

    assert fourth.episodes_created == 1
    assert fourth.episodes_updated == 1
    source = store.get_source(SESSION)
    assert source is not None
    episodes = store.list_episodes(source.id)
    assert len(episodes) == 2
    assert episodes[0].id == episode_id
    assert episodes[0].line_end == 3
    assert episodes[1].line_start == 4
    assert episodes[1].line_end == 5


def test_partial_trailing_line_is_deferred(tmp_path: Path) -> None:
    session_file = tmp_path / "session.jsonl"
    user_line = json.dumps(_record("user", "Question"), ensure_ascii=False).encode()
    assistant_line = json.dumps(
        _record("assistant", "Reponse"), ensure_ascii=False
    ).encode()
    session_file.write_bytes(user_line + b"\n" + assistant_line)
    store = FakeStore()

    first = run_import([session_file.parent], store)
    assert first.files_imported == 1
    source = store.get_source(SESSION)
    assert source is not None
    assert source.lines_read == 1
    episodes = store.list_episodes(source.id)
    assert episodes[0].line_end == 1
    assert store.records[episodes[0].id].summary == "user: Question"

    session_file.write_bytes(user_line + b"\n" + assistant_line + b"\n")
    second = run_import([session_file.parent], store)

    assert second.episodes_updated == 1
    source = store.get_source(SESSION)
    assert source is not None
    assert source.lines_read == 2
    episodes = store.list_episodes(source.id)
    assert len(episodes) == 1
    assert episodes[0].line_end == 2
    assert store.records[episodes[0].id].summary == (
        "user: Question\nassistant: Reponse"
    )


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    session_file = tmp_path / "session.jsonl"
    _write_jsonl(
        session_file,
        [
            _record("user", "Question"),
            _record("assistant", "Reponse"),
        ],
    )
    store = FakeStore()

    stats = run_import([session_file.parent], store, dry_run=True)

    assert stats.dry_run
    assert stats.files_imported == 1
    assert stats.episodes_created == 1
    assert store.applied == []
    assert store.sources == {}

    applied = run_import([session_file.parent], store)
    assert applied.files_imported == 1
    assert len(store.applied) == 1


def test_t9_invalid_lines_are_isolated(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = tmp_path / "projects"
    session_file = root / "session.jsonl"
    session_file.parent.mkdir(parents=True)
    lines = [
        json.dumps(_record("user", "Question 1"), ensure_ascii=False),
        '{"broken": "password=Hunter2!',
        json.dumps(_record("assistant", "Reponse 1"), ensure_ascii=False),
        json.dumps(_record("user", "Question 2"), ensure_ascii=False),
        json.dumps(_record("assistant", "Reponse 2"), ensure_ascii=False),
    ]
    session_file.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))

    other_file = root / "other.jsonl"
    _write_jsonl(
        other_file,
        [
            _record("user", "Autre", session="other-session"),
            _record("assistant", "Session intacte", session="other-session"),
        ],
    )
    store = FakeStore()

    with caplog.at_level(logging.WARNING, logger="uam.importer"):
        stats = run_import([root], store)

    assert stats.files_failed == 0
    assert stats.invalid_lines == 1
    assert stats.files_imported == 2
    assert any("invalid JSON ignored" in record.message for record in caplog.records)
    assert "Hunter2!" not in caplog.text

    source = store.get_source(SESSION)
    assert source is not None
    assert source.lines_read == 5
    episodes = store.list_episodes(source.id)
    assert len(episodes) == 2
    assert episodes[0].line_start == 1
    assert episodes[0].line_end == 3
    assert episodes[1].line_start == 4
    assert episodes[1].line_end == 5
    assert store.get_source("other-session") is not None


def test_secrets_are_filtered_before_store(tmp_path: Path) -> None:
    session_file = tmp_path / "session.jsonl"
    _write_jsonl(
        session_file,
        [
            _record("user", "Mon mot de passe est password=Hunter2! merci"),
            _record("assistant", "api_key=abc123def456"),
        ],
    )
    store = FakeStore()

    stats = run_import([session_file.parent], store)

    assert stats.redacted_events == 2
    assert stats.rejected_events == 0
    source = store.get_source(SESSION)
    assert source is not None
    episode = store.list_episodes(source.id)[0]
    record = store.records[episode.id]
    assert record.redacted is True
    assert "[REDACTED:password]" in record.summary
    assert "[REDACTED:api_key]" in record.summary
    assert "Hunter2!" not in record.summary
    assert "abc123def456" not in record.summary
    assert store.applied[0].updated_episodes == ()
    assert "Hunter2!" not in repr(store.applied[0])


def test_rejected_events_are_excluded_without_leaking(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    four_secrets = "\n".join(
        [
            "password=Hunter2!",
            "Authorization: Bearer faketoken0123456789abcdef",
            "AKIAIOSFODNN7EXAMPLE",
            "valeur q8Zr3kLw9Xp2Vm7Nb4Tc6Yh1Jf5Sd0Ga",
        ]
    )
    session_file = tmp_path / "session.jsonl"
    _write_jsonl(
        session_file,
        [
            _record("user", "Tour normal"),
            _record("assistant", four_secrets),
            _record("user", four_secrets),
            _record("assistant", "Reponse propre"),
        ],
    )
    store = FakeStore()

    with caplog.at_level(logging.WARNING, logger="uam.secrets"):
        stats = run_import([session_file.parent], store)

    assert stats.rejected_events == 2
    source = store.get_source(SESSION)
    assert source is not None
    episodes = store.list_episodes(source.id)
    assert len(episodes) == 2
    assert store.records[episodes[0].id].summary == "user: Tour normal"
    assert store.records[episodes[1].id].summary == "assistant: Reponse propre"
    for secret in (
        "Hunter2!",
        "faketoken0123456789abcdef",
        "AKIAIOSFODNN7EXAMPLE",
        "q8Zr3kLw9Xp2Vm7Nb4Tc6Yh1Jf5Sd0Ga",
    ):
        assert secret not in caplog.text
        assert secret not in repr(store.applied)


def test_project_path_is_filtered_before_store(tmp_path: Path) -> None:
    session_file = tmp_path / "session.jsonl"
    cwd = "C:/work/password=Hunter2!"
    _write_jsonl(
        session_file,
        [
            _record("user", "Question", cwd=cwd),
            _record("assistant", "Reponse", cwd=cwd),
        ],
    )
    store = FakeStore()

    stats = run_import([session_file.parent], store)

    source = store.get_source(SESSION)
    assert source is not None
    assert store.projects[source.id] == "C:/work/password=[REDACTED:password]"
    assert "Hunter2!" not in (store.projects[source.id] or "")
    assert stats.redacted_events == 0


def test_duplicate_session_across_roots_is_imported_once(tmp_path: Path) -> None:
    windows_root = tmp_path / "windows"
    wsl_root = tmp_path / "wsl"
    _write_jsonl(
        windows_root / "session.jsonl",
        [
            _record("user", "Version Windows"),
            _record("assistant", "Reponse Windows"),
        ],
    )
    _write_jsonl(
        wsl_root / "session.jsonl",
        [
            _record("user", "Version WSL"),
            _record("assistant", "Reponse WSL"),
        ],
    )
    store = FakeStore()

    stats = run_import([windows_root, wsl_root], store)

    assert stats.files_discovered == 2
    assert stats.duplicate_sessions == 1
    assert stats.files_imported == 1
    source = store.get_source(SESSION)
    assert source is not None
    assert source.file_path == str(windows_root / "session.jsonl")
    episode = store.list_episodes(source.id)[0]
    assert "Version Windows" in store.records[episode.id].summary


def test_unavailable_root_does_not_block_others(tmp_path: Path) -> None:
    valid_root = tmp_path / "valid"
    _write_jsonl(
        valid_root / "session.jsonl",
        [
            _record("user", "Question"),
            _record("assistant", "Reponse"),
        ],
    )
    store = FakeStore()

    stats = run_import([tmp_path / "missing", valid_root], store)

    assert stats.unavailable_roots == 1
    assert stats.files_failed == 0
    assert stats.files_imported == 1
    assert store.get_source(SESSION) is not None


def test_session_fallback_and_empty_file(tmp_path: Path) -> None:
    session_file = tmp_path / "fallback-name.jsonl"
    session_file.write_bytes(b"")
    store = FakeStore()

    stats = run_import([session_file.parent], store)

    assert stats.files_imported == 1
    source = store.get_source("fallback-name")
    assert source is not None
    assert source.lines_read == 0
    assert store.list_episodes(source.id) == []


def test_crlf_input_is_supported(tmp_path: Path) -> None:
    session_file = tmp_path / "session.jsonl"
    records = [
        _record("user", "Question"),
        _record("assistant", "Reponse"),
    ]
    body = "\r\n".join(json.dumps(record, ensure_ascii=False) for record in records)
    session_file.write_bytes((body + "\r\n").encode("utf-8"))
    store = FakeStore()

    stats = run_import([session_file.parent], store)

    source = store.get_source(SESSION)
    assert source is not None
    assert stats.invalid_lines == 0
    assert source.lines_read == 2
    episode = store.list_episodes(source.id)[0]
    assert store.records[episode.id].summary == "user: Question\nassistant: Reponse"


def test_importer_source_contains_no_memory_writes() -> None:
    src = Path(__file__).resolve().parents[1] / "src" / "uam"
    combined = (src / "importer.py").read_text(encoding="utf-8") + (
        src / "store.py"
    ).read_text(encoding="utf-8")
    forbidden = re.compile(
        r"(?i)\b(?:insert\s+into|update|delete\s+from)\s+"
        r"(?:public\.)?(?:memories|memory_embeddings)\b"
    )
    assert forbidden.search(combined) is None
    assert "FROM memories" not in combined
    assert re.search(
        r"(?i)\b(?:from|join|into|update)\s+(?:public\.)?memory_embeddings\b",
        combined,
    ) is None


def test_nul_characters_are_stripped_before_store(tmp_path: Path) -> None:
    # PostgreSQL text refuses NUL; one \u0000 used to fail the whole file.
    session_file = tmp_path / "session.jsonl"
    _write_jsonl(
        session_file,
        [
            _record("user", "Lire le fichier"),
            _record("assistant", "octets\u0000binaires\u0000ici"),
        ],
    )
    store = FakeStore()

    stats = run_import([session_file.parent], store)

    assert stats.files_failed == 0
    source = store.get_source(SESSION)
    assert source is not None
    summary = store.records[store.list_episodes(source.id)[0].id].summary
    assert "\x00" not in summary
    assert "octetsbinairesici" in summary
