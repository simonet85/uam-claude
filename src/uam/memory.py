"""Search and save API for UAM memories.

Every content passed to ``save_memory`` is filtered before embedding and
storage; saving always creates a ``HYPOTHESIS`` and never a ``VERIFIED``
memory (ADR-3, ADR-4, ADR-7). ``search_memory`` returns ``VERIFIED`` memories
by default, excludes ``OBSOLETE`` memories in every case, and only adds
labelled hypotheses when explicitly asked.
"""
from __future__ import annotations

import logging
from typing import Sequence

from .embeddings import Embedder, EmbeddingError
from .memory_store import (
    MemoryHit,
    MemoryStore,
    NewMemory,
    SaveOutcome,
)
from .secrets import DEFAULT_FILTER, SecretFilter

logger = logging.getLogger(__name__)

MEMORY_TYPES = frozenset(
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
HYPOTHESIS = "HYPOTHESIS"
SEARCH_DEFAULT_LIMIT = 5
SEARCH_MAX_LIMIT = 20
MERGE_MAX_DISTANCE = 0.02


class MemoryValidationError(ValueError):
    pass


def _required_text(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise MemoryValidationError(f"{field} must be a string")
    text = value.strip()
    if not text:
        raise MemoryValidationError(f"{field} must not be empty")
    return text


def _memory_type(value: object) -> str:
    if not isinstance(value, str) or value not in MEMORY_TYPES:
        allowed = ", ".join(sorted(MEMORY_TYPES))
        raise MemoryValidationError(f"memory_type must be one of: {allowed}")
    return value


def _memory_types(
    value: str | Sequence[str] | None,
) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        values = list(value)
    else:
        raise MemoryValidationError("memory_type must be a string or a list of strings")
    if not values:
        raise MemoryValidationError("memory_type must not be an empty list")
    seen: list[str] = []
    for item in values:
        checked = _memory_type(item)
        if checked not in seen:
            seen.append(checked)
    return seen


def _limit(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise MemoryValidationError("limit must be an integer")
    if not 1 <= value <= SEARCH_MAX_LIMIT:
        raise MemoryValidationError(
            f"limit must be between 1 and {SEARCH_MAX_LIMIT}"
        )
    return value


def _confidence(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MemoryValidationError("confidence must be a number between 0 and 1")
    if not 0.0 <= float(value) <= 1.0:
        raise MemoryValidationError("confidence must be between 0 and 1")
    return float(value)


class MemoryService:
    def __init__(
        self,
        store: MemoryStore,
        embedder: Embedder,
        secret_filter: SecretFilter = DEFAULT_FILTER,
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._secret_filter = secret_filter

    def search_memory(
        self,
        query: str,
        *,
        limit: int = SEARCH_DEFAULT_LIMIT,
        include_hypotheses: bool = False,
        memory_type: str | Sequence[str] | None = None,
    ) -> list[MemoryHit]:
        text = _required_text(query, "query")
        if not isinstance(include_hypotheses, bool):
            raise MemoryValidationError("include_hypotheses must be a boolean")
        checked_limit = _limit(limit)
        types = _memory_types(memory_type)

        embedding = self._checked_vector(self._embedder.embed_query(text))
        return self._store.search(
            embedding,
            model=self._embedder.model_name,
            include_hypotheses=include_hypotheses,
            memory_types=types,
            limit=checked_limit,
        )

    def save_memory(
        self,
        content: str,
        memory_type: str,
        *,
        source_session_id: str | None = None,
        source_reference: str | None = None,
        confidence: float | int | None = None,
        status: str | None = None,
    ) -> SaveOutcome:
        text = _required_text(content, "content")
        kind = _memory_type(memory_type)
        if status is not None and status != HYPOTHESIS:
            raise MemoryValidationError(
                "save_memory can only create HYPOTHESIS memories; "
                "validation is a human CLI action"
            )
        checked_confidence = _confidence(confidence)
        session_id = self._clean_optional(source_session_id, "source_session_id")
        reference = self._clean_optional(source_reference, "source_reference")

        filtered = self._secret_filter.filter(text, session_id=session_id)
        cleaned = filtered.require_text().strip()
        if not cleaned:
            raise MemoryValidationError("content is empty after secret filtering")

        embedding = self._checked_vector(
            self._embedder.embed_passages([cleaned])[0]
        )
        outcome = self._store.save(
            NewMemory(
                content=cleaned,
                memory_type=kind,
                source_session_id=session_id,
                source_reference=reference,
                confidence=checked_confidence,
            ),
            embedding,
            model=self._embedder.model_name,
            merge_max_distance=MERGE_MAX_DISTANCE,
        )
        if not outcome.created:
            logger.info("save_memory merged with existing memory %s", outcome.record.id)
        return outcome

    def _clean_optional(self, value: object, field: str) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise MemoryValidationError(f"{field} must be a string")
        text = value.strip()
        if not text:
            return None
        return self._secret_filter.filter(text).require_text() or None

    def _checked_vector(self, vector: object) -> list[float]:
        if not isinstance(vector, list) or len(vector) != self._embedder.dimension:
            raise EmbeddingError(
                f"embedder must return {self._embedder.dimension}-dimension vectors"
            )
        return vector


__all__ = [
    "HYPOTHESIS",
    "MEMORY_TYPES",
    "MERGE_MAX_DISTANCE",
    "MemoryHit",
    "MemoryService",
    "MemoryValidationError",
    "SEARCH_DEFAULT_LIMIT",
    "SEARCH_MAX_LIMIT",
    "SaveOutcome",
]
