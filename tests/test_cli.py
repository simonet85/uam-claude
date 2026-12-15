from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from uam import cli
from uam.config import ConfigError
from uam.memory_store import (
    MemoryNotFoundError,
    MemoryRecord,
    MemoryTransitionError,
)

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
FIRST_ID = "11111111-1111-4111-8111-111111111111"
SECOND_ID = "22222222-2222-4222-8222-222222222222"
THIRD_ID = "33333333-3333-4333-8333-333333333333"


def _record(
    memory_id: str,
    *,
    status: str = "HYPOTHESIS",
    content: str = "Hibernate mappe VARCHAR2 sur Oracle",
    offset: int = 0,
) -> MemoryRecord:
    created = NOW + timedelta(minutes=offset)
    return MemoryRecord(
        id=memory_id,
        content=content,
        memory_type="TECHNICAL_CONTEXT",
        status=status,
        confidence=0.8,
        source_session_id="session-1",
        source_reference="README.md",
        created_at=created,
        updated_at=created,
    )


class CliStore:
    def __init__(self, records: list[MemoryRecord]) -> None:
        self.records = {record.id: record for record in records}

    def __enter__(self) -> CliStore:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        pass

    def list_pending(self) -> list[MemoryRecord]:
        return sorted(
            (
                record
                for record in self.records.values()
                if record.status == "HYPOTHESIS"
            ),
            key=lambda record: (record.created_at, record.id),
        )

    def find_ids(self, prefix: str, limit: int = 2) -> list[str]:
        return sorted(i for i in self.records if i.startswith(prefix))[:limit]

    def transition(
        self,
        memory_id: str,
        *,
        expected_status: str,
        new_status: str,
        validated_by: str,
        verification_method: str,
    ) -> MemoryRecord:
        record = self.records.get(memory_id)
        if record is None:
            raise MemoryNotFoundError(memory_id)
        if record.status != expected_status:
            raise MemoryTransitionError(
                memory_id, record.status, expected_status
            )
        updated = replace(
            record,
            status=new_status,
            validated_by=validated_by,
            verification_method=verification_method,
            validated_at=NOW,
            updated_at=NOW,
        )
        self.records[memory_id] = updated
        return updated


def _install(
    monkeypatch: pytest.MonkeyPatch, records: list[MemoryRecord]
) -> CliStore:
    store = CliStore(records)
    monkeypatch.setattr(cli, "load_project_env", lambda *a, **k: False)
    monkeypatch.setattr(cli, "load_database_settings", lambda: object())
    monkeypatch.setattr(cli, "PostgresMemoryStore", lambda settings: store)
    return store


def test_pending_json_lists_hypotheses(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(
        monkeypatch,
        [
            _record(SECOND_ID, content="Deuxieme", offset=2),
            _record(FIRST_ID, content="Premiere", offset=1),
            _record(THIRD_ID, status="VERIFIED"),
        ],
    )

    assert cli.main(["pending", "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert [item["id"] for item in payload] == [FIRST_ID, SECOND_ID]
    assert payload[0]["content"] == "Premiere"
    assert payload[0]["source_session_id"] == "session-1"
    assert payload[0]["source_reference"] == "README.md"
    assert payload[0]["confidence"] == 0.8
    assert payload[0]["status"] == "HYPOTHESIS"


def test_pending_text_is_a_table_with_short_ids(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(
        monkeypatch,
        [_record(FIRST_ID), _record(SECOND_ID, content="Deuxieme", offset=1)],
    )
    monkeypatch.setenv("COLUMNS", "100")

    assert cli.main(["pending"]) == 0

    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].split() == ["#", "ID", "TYPE", "CONF", "CONTENT"]
    assert FIRST_ID not in out
    assert "1  11111111  TECHNICAL_CONTEXT  0.80  Hibernate mappe VARCHAR2" in out
    assert "source: README.md" in out
    assert "2 pending." in out
    assert all(len(line) <= 99 for line in lines[:-1])


def test_pending_short_ids_grow_until_unique(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    twin = "11111111-1999-4111-8111-111111111111"
    _install(monkeypatch, [_record(FIRST_ID), _record(twin, offset=1)])

    assert cli.main(["pending"]) == 0

    out = capsys.readouterr().out
    assert "11111111-11 " in out
    assert "11111111-19 " in out


def test_pending_truncates_long_content_unless_full(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    words = " ".join(f"mot{index}" for index in range(400))
    _install(monkeypatch, [_record(FIRST_ID, content=words)])
    monkeypatch.setenv("COLUMNS", "100")

    assert cli.main(["pending"]) == 0
    short = capsys.readouterr().out
    assert "…" in short
    assert "mot399" not in short

    assert cli.main(["pending", "--full"]) == 0
    full = capsys.readouterr().out
    assert "mot399" in full
    assert "…" not in full


def test_transition_accepts_short_id(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _install(monkeypatch, [_record(FIRST_ID), _record(SECOND_ID)])

    assert cli.main(["reject", "22222222", "--by", "bob"]) == 0

    assert store.records[SECOND_ID].status == "OBSOLETE"
    assert store.records[FIRST_ID].status == "HYPOTHESIS"
    assert SECOND_ID in capsys.readouterr().out


def test_pending_empty_outputs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, [])

    assert cli.main(["pending"]) == 0
    assert "No pending hypotheses." in capsys.readouterr().out

    assert cli.main(["pending", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_validate_json_records_human_decision(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _install(monkeypatch, [_record(FIRST_ID)])

    code = cli.main(
        [
            "validate",
            FIRST_ID,
            "--by",
            "alice",
            "--method",
            "reproduced-test",
            "--json",
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == "validate"
    assert payload["previous_status"] == "HYPOTHESIS"
    assert payload["memory"]["status"] == "VERIFIED"
    assert payload["memory"]["validated_by"] == "alice"
    assert payload["memory"]["verification_method"] == "reproduced-test"
    assert payload["memory"]["validated_at"] is not None
    assert store.records[FIRST_ID].status == "VERIFIED"


def test_validate_defaults_actor_from_environment(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _install(monkeypatch, [_record(FIRST_ID)])
    monkeypatch.setenv("UAM_VALIDATED_BY", "env-human")

    assert cli.main(["validate", FIRST_ID]) == 0

    assert store.records[FIRST_ID].validated_by == "env-human"
    out = capsys.readouterr().out
    assert "HYPOTHESIS -> VERIFIED" in out
    assert "by env-human" in out
    assert "method=manual-review" in out


def test_reject_and_obsolete_transitions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _install(
        monkeypatch,
        [
            _record(FIRST_ID),
            _record(SECOND_ID, content="PostgreSQL pgvector index"),
        ],
    )

    assert cli.main(["reject", FIRST_ID, "--by", "bob"]) == 0
    assert store.records[FIRST_ID].status == "OBSOLETE"
    assert store.records[FIRST_ID].verification_method == "rejected"
    assert "rejected" in capsys.readouterr().out

    assert cli.main(["validate", SECOND_ID, "--by", "alice"]) == 0
    capsys.readouterr()
    assert cli.main(["obsolete", SECOND_ID, "--by", "bob"]) == 0
    assert store.records[SECOND_ID].status == "OBSOLETE"
    assert store.records[SECOND_ID].verification_method == "obsolete"
    assert store.records[SECOND_ID].validated_by == "bob"
    out = capsys.readouterr().out
    assert "VERIFIED -> OBSOLETE" in out


def test_invalid_transition_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, [_record(FIRST_ID, status="VERIFIED")])

    assert cli.main(["validate", FIRST_ID, "--by", "alice"]) == 1

    err = capsys.readouterr().err
    assert "expected HYPOTHESIS" in err
    assert FIRST_ID in err


def test_unknown_memory_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, [])

    assert cli.main(["validate", FIRST_ID, "--by", "alice"]) == 1

    assert "not found" in capsys.readouterr().err


def test_invalid_uuid_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, [])

    assert cli.main(["validate", "not-a-uuid", "--by", "alice"]) == 1

    assert "invalid memory id" in capsys.readouterr().err


def test_empty_method_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, [_record(FIRST_ID)])

    assert (
        cli.main(
            ["validate", FIRST_ID, "--by", "alice", "--method", "   "]
        )
        == 1
    )

    assert "verification_method" in capsys.readouterr().err


def test_config_error_exits_two(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "load_project_env", lambda *a, **k: False)

    def broken() -> object:
        raise ConfigError("POSTGRES_PASSWORD is not set")

    monkeypatch.setattr(cli, "load_database_settings", broken)

    assert cli.main(["pending"]) == 2

    assert "POSTGRES_PASSWORD" in capsys.readouterr().err
