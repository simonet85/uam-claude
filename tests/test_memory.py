from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from uam.embeddings import EmbeddingError
from uam.memory import (
    MemoryService,
    MemoryValidationError,
    SEARCH_DEFAULT_LIMIT,
)
from uam.memory_store import (
    MemoryHit,
    MemoryRecord,
    NewMemory,
    SaveOutcome,
)
from uam.secrets import SecretRejectedError

KEYWORDS = (
    "hibernate",
    "oracle",
    "varchar2",
    "postgres",
    "pgvector",
    "docker",
    "redis",
    "password",
    "commit",
    "kubernetes",
    "python",
    "windows",
)

HIBERNATE = "Hibernate mappe les colonnes VARCHAR2 sur Oracle"
HIBERNATE_QUERY = "Hibernate Oracle VARCHAR2 mapping"


class KeywordEmbedder:
    model_name = "fake-e5"
    dimension = 384

    def __init__(self) -> None:
        self.passages: list[str] = []
        self.queries: list[str] = []

    def _vector(self, text: str) -> list[float]:
        lowered = text.lower()
        vector = [0.0] * self.dimension
        for index, keyword in enumerate(KEYWORDS):
            if keyword in lowered:
                vector[index] = 1.0
        if not any(vector):
            vector[len(KEYWORDS)] = 1.0
        norm = math.sqrt(sum(value * value for value in vector))
        return [value / norm for value in vector]

    def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return self._vector(text)

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        self.passages.extend(texts)
        return [self._vector(text) for text in texts]


def _cosine(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right))


class FakeMemoryStore:
    def __init__(self) -> None:
        self.records: dict[str, MemoryRecord] = {}
        self.embeddings: dict[str, list[float]] = {}
        self._seq = 0

    def set_status(self, memory_id: str, status: str) -> None:
        current = self.records[memory_id]
        self.records[memory_id] = replace(current, status=status)

    def search(
        self,
        embedding: list[float],
        *,
        model: str,
        include_hypotheses: bool,
        memory_types: list[str] | None,
        limit: int,
    ) -> list[MemoryHit]:
        statuses = {"VERIFIED", "HYPOTHESIS"} if include_hypotheses else {"VERIFIED"}
        hits = []
        for memory_id, record in self.records.items():
            if record.status not in statuses or record.status == "OBSOLETE":
                continue
            if memory_types and record.memory_type not in memory_types:
                continue
            hits.append(
                MemoryHit(record, _cosine(embedding, self.embeddings[memory_id]))
            )
        hits.sort(key=lambda hit: (-hit.score, hit.record.id))
        return hits[:limit]

    def save(
        self,
        memory: NewMemory,
        embedding: list[float],
        *,
        model: str,
        merge_max_distance: float,
    ) -> SaveOutcome:
        candidates = [
            (memory_id, record)
            for memory_id, record in self.records.items()
            if record.memory_type == memory.memory_type
            and record.status != "OBSOLETE"
        ]
        if candidates:
            memory_id, record = max(
                candidates,
                key=lambda item: _cosine(embedding, self.embeddings[item[0]]),
            )
            if 1.0 - _cosine(embedding, self.embeddings[memory_id]) <= (
                merge_max_distance
            ):
                return SaveOutcome(record=record, created=False)

        self._seq += 1
        memory_id = f"memory-{self._seq}"
        now = datetime.now(timezone.utc)
        record = MemoryRecord(
            id=memory_id,
            content=memory.content,
            memory_type=memory.memory_type,
            status="HYPOTHESIS",
            confidence=memory.confidence,
            source_session_id=memory.source_session_id,
            source_reference=memory.source_reference,
            created_at=now,
            updated_at=now,
        )
        self.records[memory_id] = record
        self.embeddings[memory_id] = embedding
        return SaveOutcome(record=record, created=True)


def _service() -> tuple[MemoryService, FakeMemoryStore, KeywordEmbedder]:
    store = FakeMemoryStore()
    embedder = KeywordEmbedder()
    return MemoryService(store, embedder), store, embedder


def _verified(service: MemoryService, store: FakeMemoryStore, content: str, kind: str):
    outcome = service.save_memory(content, kind)
    store.set_status(outcome.record.id, "VERIFIED")
    return outcome.record.id


def test_save_creates_hypothesis_with_filtered_embedding() -> None:
    service, store, embedder = _service()

    outcome = service.save_memory(
        HIBERNATE,
        "TECHNICAL_CONTEXT",
        source_session_id="session-1",
        source_reference="src/dao.py:42",
        confidence=0.8,
    )

    assert outcome.created is True
    record = outcome.record
    assert record.status == "HYPOTHESIS"
    assert record.memory_type == "TECHNICAL_CONTEXT"
    assert record.confidence == 0.8
    assert record.source_session_id == "session-1"
    assert record.source_reference == "src/dao.py:42"
    assert embedder.passages == [HIBERNATE]
    assert store.embeddings[record.id] == embedder._vector(HIBERNATE)


@pytest.mark.parametrize("status", ["VERIFIED", "OBSOLETE", "verified"])
def test_save_refuses_non_hypothesis_status(status: str) -> None:
    service, store, _ = _service()

    with pytest.raises(MemoryValidationError, match="HYPOTHESIS"):
        service.save_memory(HIBERNATE, "FACT", status=status)

    assert store.records == {}


def test_save_accepts_explicit_hypothesis_status() -> None:
    service, _, _ = _service()

    outcome = service.save_memory(HIBERNATE, "FACT", status="HYPOTHESIS")

    assert outcome.record.status == "HYPOTHESIS"


def test_save_filters_secrets_before_embedding() -> None:
    service, store, embedder = _service()
    content = "Hibernate password=Hunter2! sur Oracle"

    outcome = service.save_memory(content, "TECHNICAL_CONTEXT")

    stored = store.records[outcome.record.id].content
    assert "[REDACTED:password]" in stored
    assert "Hunter2!" not in stored
    assert embedder.passages == [stored]
    assert "Hunter2!" not in embedder.passages[0]


def test_save_rejects_content_with_too_many_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    service, store, embedder = _service()
    content = "\n".join(
        [
            "password=Hunter2!",
            "Authorization: Bearer faketoken0123456789abcdef",
            "AKIAIOSFODNN7EXAMPLE",
            "valeur q8Zr3kLw9Xp2Vm7Nb4Tc6Yh1Jf5Sd0Ga",
        ]
    )

    with caplog.at_level("WARNING", logger="uam.secrets"):
        with pytest.raises(SecretRejectedError):
            service.save_memory(content, "LESSON")

    assert store.records == {}
    assert embedder.passages == []
    for secret in (
        "Hunter2!",
        "faketoken0123456789abcdef",
        "AKIAIOSFODNN7EXAMPLE",
        "q8Zr3kLw9Xp2Vm7Nb4Tc6Yh1Jf5Sd0Ga",
    ):
        assert secret not in caplog.text


def test_save_filters_source_metadata() -> None:
    service, _, _ = _service()

    outcome = service.save_memory(
        HIBERNATE,
        "FACT",
        source_reference="password=Hunter2!",
    )

    assert outcome.record.source_reference == "password=[REDACTED:password]"
    assert "Hunter2!" not in (outcome.record.source_reference or "")


def test_save_merges_near_identical_memory() -> None:
    service, store, embedder = _service()

    first = service.save_memory(HIBERNATE, "FACT")
    second = service.save_memory("Oracle VARCHAR2 Hibernate mapping", "FACT")

    assert first.created is True
    assert second.created is False
    assert second.record.id == first.record.id
    assert len(store.records) == 1
    assert len(embedder.passages) == 2


def test_save_merge_does_not_downgrade_verified_memory() -> None:
    service, store, _ = _service()
    first = service.save_memory(HIBERNATE, "FACT")
    store.set_status(first.record.id, "VERIFIED")

    second = service.save_memory(HIBERNATE, "FACT")

    assert second.created is False
    assert second.record.id == first.record.id
    assert second.record.status == "VERIFIED"


def test_save_does_not_merge_across_types() -> None:
    service, store, _ = _service()

    service.save_memory(HIBERNATE, "FACT")
    outcome = service.save_memory(HIBERNATE, "PREFERENCE")

    assert outcome.created is True
    assert len(store.records) == 2


def test_save_does_not_merge_into_obsolete_memory() -> None:
    service, store, _ = _service()

    first = service.save_memory(HIBERNATE, "FACT")
    store.set_status(first.record.id, "OBSOLETE")
    second = service.save_memory(HIBERNATE, "FACT")

    assert second.created is True
    assert second.record.id != first.record.id


def test_save_validates_content_type_and_confidence() -> None:
    service, _, _ = _service()

    with pytest.raises(MemoryValidationError, match="content"):
        service.save_memory("   ", "FACT")
    with pytest.raises(MemoryValidationError, match="memory_type"):
        service.save_memory(HIBERNATE, "UNKNOWN")
    with pytest.raises(MemoryValidationError, match="confidence"):
        service.save_memory(HIBERNATE, "FACT", confidence=1.2)
    with pytest.raises(MemoryValidationError, match="confidence"):
        service.save_memory(HIBERNATE, "FACT", confidence=-0.1)
    with pytest.raises(MemoryValidationError, match="confidence"):
        service.save_memory(HIBERNATE, "FACT", confidence=True)


def test_save_without_confidence_keeps_null() -> None:
    service, _, _ = _service()

    outcome = service.save_memory(HIBERNATE, "FACT")

    assert outcome.record.confidence is None


def test_search_returns_verified_only_by_default() -> None:
    service, store, _ = _service()
    verified_id = _verified(service, store, HIBERNATE, "TECHNICAL_CONTEXT")
    hypothesis = service.save_memory("Redis cache partage", "FACT")
    obsolete_id = _verified(service, store, "Docker shm limite", "LESSON")
    store.set_status(obsolete_id, "OBSOLETE")

    default_hits = service.search_memory(HIBERNATE_QUERY)
    included_hits = service.search_memory(HIBERNATE_QUERY, include_hypotheses=True)

    assert [hit.record.id for hit in default_hits] == [verified_id]
    statuses = {hit.record.status for hit in included_hits}
    assert statuses == {"VERIFIED", "HYPOTHESIS"}
    assert hypothesis.record.status == "HYPOTHESIS"
    assert all(hit.record.status != "OBSOLETE" for hit in included_hits)
    assert obsolete_id not in [hit.record.id for hit in included_hits]


def test_t4_hibernate_scenario_is_returned_in_top_three() -> None:
    service, store, _ = _service()
    target = _verified(service, store, HIBERNATE, "TECHNICAL_CONTEXT")
    _verified(service, store, "PostgreSQL pgvector index HNSW", "TECHNICAL_CONTEXT")
    _verified(service, store, "Docker limite shm a 64 Mo", "TECHNICAL_CONTEXT")
    _verified(service, store, "Redis cache pour les sessions", "DECISION")
    _verified(service, store, "Python 3.11 pour le projet", "TECHNICAL_CONTEXT")

    hits = service.search_memory(HIBERNATE_QUERY)

    assert hits[0].record.id == target
    assert target in [hit.record.id for hit in hits[:3]]


def test_search_limit_defaults_and_bounds() -> None:
    service, store, _ = _service()
    types = sorted(
        {
            "FACT",
            "PREFERENCE",
            "DECISION",
            "LESSON",
            "PROCEDURE",
            "TECHNICAL_CONTEXT",
            "TASK_CONTEXT",
        }
    )
    for index, kind in enumerate(types):
        _verified(service, store, f"PostgreSQL pgvector variante {index}", kind)

    assert len(service.search_memory("PostgreSQL")) == SEARCH_DEFAULT_LIMIT
    assert len(service.search_memory("PostgreSQL", limit=20)) == 7

    for limit in (0, 21, True):
        with pytest.raises(MemoryValidationError, match="limit"):
            service.search_memory("PostgreSQL", limit=limit)


def test_search_filters_memory_type() -> None:
    service, store, _ = _service()
    fact_id = _verified(service, store, "Hibernate sur Oracle", "FACT")
    preference_id = _verified(service, store, "Hibernate sur Oracle", "PREFERENCE")

    facts = service.search_memory("Hibernate Oracle", memory_type="FACT")
    both = service.search_memory(
        "Hibernate Oracle", memory_type=["FACT", "PREFERENCE"]
    )

    assert [hit.record.id for hit in facts] == [fact_id]
    assert {hit.record.id for hit in both} == {fact_id, preference_id}
    with pytest.raises(MemoryValidationError, match="memory_type"):
        service.search_memory("Hibernate", memory_type="UNKNOWN")


def test_search_validates_query_and_flags() -> None:
    service, _, _ = _service()

    with pytest.raises(MemoryValidationError, match="query"):
        service.search_memory("   ")
    with pytest.raises(MemoryValidationError, match="include_hypotheses"):
        service.search_memory("Hibernate", include_hypotheses="yes")  # type: ignore[arg-type]


def test_search_embeds_only_the_query() -> None:
    service, _, embedder = _service()

    service.search_memory(HIBERNATE_QUERY)

    assert embedder.queries == [HIBERNATE_QUERY]
    assert embedder.passages == []


def test_service_rejects_wrong_embedding_dimension() -> None:
    class BrokenEmbedder(KeywordEmbedder):
        dimension = 384

        def _vector(self, text: str) -> list[float]:
            return [1.0, 0.0, 0.0]

    service = MemoryService(FakeMemoryStore(), BrokenEmbedder())

    with pytest.raises(EmbeddingError):
        service.save_memory(HIBERNATE, "FACT")
    with pytest.raises(EmbeddingError):
        service.search_memory("Hibernate")
