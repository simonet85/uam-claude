from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from uam.memory_store import (
    MemoryNotFoundError,
    MemoryRecord,
    MemoryTransitionError,
)
from uam.validation import (
    DEFAULT_METHOD,
    OBSOLETE_METHOD,
    REJECT_METHOD,
    ValidationError,
    ValidationService,
)

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
MEMORY_ID = "11111111-1111-4111-8111-111111111111"
SECOND_ID = "22222222-2222-4222-8222-222222222222"
THIRD_ID = "33333333-3333-4333-8333-333333333333"


def _record(
    memory_id: str,
    *,
    status: str = "HYPOTHESIS",
    content: str = "Hibernate mappe VARCHAR2 sur Oracle",
    created_offset: int = 0,
) -> MemoryRecord:
    created = NOW + timedelta(minutes=created_offset)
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


class FakeValidationStore:
    def __init__(self, records: list[MemoryRecord]) -> None:
        self.records = {record.id: record for record in records}
        self.calls: list[dict[str, str]] = []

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
        self.calls.append(
            {
                "memory_id": memory_id,
                "expected": expected_status,
                "new": new_status,
                "by": validated_by,
                "method": verification_method,
            }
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


def test_pending_lists_only_hypotheses_in_creation_order() -> None:
    store = FakeValidationStore(
        [
            _record(SECOND_ID, content="Deuxieme", created_offset=2),
            _record(MEMORY_ID, content="Premiere", created_offset=1),
            _record(THIRD_ID, status="VERIFIED", created_offset=0),
        ]
    )
    service = ValidationService(store)

    pending = service.pending()

    assert [record.id for record in pending] == [MEMORY_ID, SECOND_ID]


def test_validate_sets_audit_fields() -> None:
    store = FakeValidationStore([_record(MEMORY_ID)])
    service = ValidationService(store)

    result = service.validate(MEMORY_ID, validated_by="alice")

    assert result.previous_status == "HYPOTHESIS"
    record = result.memory
    assert record.status == "VERIFIED"
    assert record.validated_by == "alice"
    assert record.verification_method == DEFAULT_METHOD
    assert record.validated_at == NOW
    assert store.calls[0]["expected"] == "HYPOTHESIS"
    assert store.calls[0]["new"] == "VERIFIED"


def test_validate_uses_requested_method() -> None:
    store = FakeValidationStore([_record(MEMORY_ID)])
    service = ValidationService(store)

    result = service.validate(
        MEMORY_ID, validated_by="alice", method="reproduced-test"
    )

    assert result.memory.verification_method == "reproduced-test"


def test_reject_records_rejected_method() -> None:
    store = FakeValidationStore([_record(MEMORY_ID)])
    service = ValidationService(store)

    result = service.reject(MEMORY_ID, validated_by="bob")

    assert result.previous_status == "HYPOTHESIS"
    assert result.memory.status == "OBSOLETE"
    assert result.memory.validated_by == "bob"
    assert result.memory.verification_method == REJECT_METHOD
    assert result.memory.validated_at == NOW


def test_obsolete_requires_a_verified_memory() -> None:
    store = FakeValidationStore([_record(MEMORY_ID)])
    service = ValidationService(store)
    service.validate(MEMORY_ID, validated_by="alice")

    result = service.obsolete(MEMORY_ID, validated_by="bob")

    assert result.previous_status == "VERIFIED"
    assert result.memory.status == "OBSOLETE"
    assert result.memory.validated_by == "bob"
    assert result.memory.verification_method == OBSOLETE_METHOD


def test_obsolete_refuses_a_hypothesis() -> None:
    store = FakeValidationStore([_record(MEMORY_ID)])
    service = ValidationService(store)

    with pytest.raises(MemoryTransitionError, match="expected VERIFIED"):
        service.obsolete(MEMORY_ID, validated_by="alice")


@pytest.mark.parametrize(
    "action",
    ["validate", "reject"],
)
def test_hypothesis_actions_refuse_verified_memory(action: str) -> None:
    store = FakeValidationStore([_record(MEMORY_ID, status="VERIFIED")])
    service = ValidationService(store)

    with pytest.raises(MemoryTransitionError, match="expected HYPOTHESIS"):
        getattr(service, action)(MEMORY_ID, validated_by="alice")


def test_all_actions_refuse_obsolete_memory() -> None:
    store = FakeValidationStore([_record(MEMORY_ID, status="OBSOLETE")])
    service = ValidationService(store)

    with pytest.raises(MemoryTransitionError):
        service.validate(MEMORY_ID, validated_by="alice")
    with pytest.raises(MemoryTransitionError):
        service.reject(MEMORY_ID, validated_by="alice")
    with pytest.raises(MemoryTransitionError):
        service.obsolete(MEMORY_ID, validated_by="alice")


def test_unknown_memory_is_refused() -> None:
    store = FakeValidationStore([])
    service = ValidationService(store)

    with pytest.raises(MemoryNotFoundError):
        service.validate(MEMORY_ID, validated_by="alice")


@pytest.mark.parametrize(
    "memory_id",
    [
        "",
        "not-a-uuid",
        "abc",
        "abcd-",
        "1111111%",
        "11111111-1111-4111-8111-1111111111111",
    ],
)
def test_invalid_uuid_is_refused_before_store(memory_id: str) -> None:
    store = FakeValidationStore([_record(MEMORY_ID)])
    service = ValidationService(store)

    with pytest.raises(ValidationError, match="invalid memory id"):
        service.validate(memory_id, validated_by="alice")

    assert store.calls == []


def test_uuid_is_normalized() -> None:
    store = FakeValidationStore([_record(MEMORY_ID)])
    service = ValidationService(store)

    result = service.validate(
        MEMORY_ID.upper(), validated_by="alice"
    )

    assert result.memory.id == MEMORY_ID
    assert store.calls[0]["memory_id"] == MEMORY_ID


@pytest.mark.parametrize("actor", ["", "   "])
def test_empty_actor_is_refused(actor: str) -> None:
    store = FakeValidationStore([_record(MEMORY_ID)])
    service = ValidationService(store)

    with pytest.raises(ValidationError, match="validated_by"):
        service.validate(MEMORY_ID, validated_by=actor)


@pytest.mark.parametrize("method", ["", "   "])
def test_empty_method_is_refused(method: str) -> None:
    store = FakeValidationStore([_record(MEMORY_ID)])
    service = ValidationService(store)

    with pytest.raises(ValidationError, match="verification_method"):
        service.validate(MEMORY_ID, validated_by="alice", method=method)


def test_actor_and_method_are_trimmed() -> None:
    store = FakeValidationStore([_record(MEMORY_ID)])
    service = ValidationService(store)

    result = service.validate(
        f"  {MEMORY_ID}  ", validated_by=" alice ", method=" proof "
    )

    assert result.memory.validated_by == "alice"
    assert result.memory.verification_method == "proof"


@pytest.mark.parametrize(
    "prefix", ["1111", "11111111", "11111111-", "11111111-1111-4111-8111"]
)
def test_unique_prefix_resolves_to_full_id(prefix: str) -> None:
    store = FakeValidationStore([_record(MEMORY_ID)])
    service = ValidationService(store)

    result = service.validate(prefix.upper(), validated_by="alice")

    assert result.memory.id == MEMORY_ID
    assert store.calls[0]["memory_id"] == MEMORY_ID


def test_ambiguous_prefix_is_refused() -> None:
    other = "11112222-2222-4222-8222-222222222222"
    store = FakeValidationStore([_record(MEMORY_ID), _record(other)])
    service = ValidationService(store)

    with pytest.raises(ValidationError, match="ambiguous"):
        service.reject("1111", validated_by="alice")

    assert store.calls == []


def test_unknown_prefix_is_not_found() -> None:
    store = FakeValidationStore([_record(MEMORY_ID)])
    service = ValidationService(store)

    with pytest.raises(MemoryNotFoundError):
        service.validate("abcd1234", validated_by="alice")
