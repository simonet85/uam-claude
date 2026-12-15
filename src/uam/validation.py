"""Human validation of memories, outside MCP (ADR-4).

The only allowed transitions are the ones documented in the design dossier:

- ``HYPOTHESIS`` -> ``VERIFIED`` (explicit human validation)
- ``HYPOTHESIS`` -> ``OBSOLETE`` (rejection)
- ``VERIFIED`` -> ``OBSOLETE`` (invalidation)

Every transition records ``validated_by``, ``verification_method`` and
``validated_at``. The fields describe the latest human decision that produced
the current status.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from .memory_store import MemoryNotFoundError, MemoryRecord, MemoryStore

HYPOTHESIS = "HYPOTHESIS"
VERIFIED = "VERIFIED"
OBSOLETE = "OBSOLETE"
DEFAULT_METHOD = "manual-review"
REJECT_METHOD = "rejected"
OBSOLETE_METHOD = "obsolete"


class ValidationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class TransitionResult:
    memory: MemoryRecord
    previous_status: str


class ValidationService:
    def __init__(self, store: MemoryStore) -> None:
        self._store = store

    def pending(self) -> list[MemoryRecord]:
        return self._store.list_pending()

    def validate(
        self,
        memory_id: str,
        *,
        validated_by: str,
        method: str = DEFAULT_METHOD,
    ) -> TransitionResult:
        return self._transition(
            memory_id,
            expected=HYPOTHESIS,
            new=VERIFIED,
            validated_by=validated_by,
            method=method,
        )

    def reject(self, memory_id: str, *, validated_by: str) -> TransitionResult:
        return self._transition(
            memory_id,
            expected=HYPOTHESIS,
            new=OBSOLETE,
            validated_by=validated_by,
            method=REJECT_METHOD,
        )

    def obsolete(self, memory_id: str, *, validated_by: str) -> TransitionResult:
        return self._transition(
            memory_id,
            expected=VERIFIED,
            new=OBSOLETE,
            validated_by=validated_by,
            method=OBSOLETE_METHOD,
        )

    def _transition(
        self,
        memory_id: object,
        *,
        expected: str,
        new: str,
        validated_by: object,
        method: object,
    ) -> TransitionResult:
        checked_id = self._resolve_id(memory_id)
        actor = _text(validated_by, "validated_by")
        checked_method = _text(method, "verification_method")
        memory = self._store.transition(
            checked_id,
            expected_status=expected,
            new_status=new,
            validated_by=actor,
            verification_method=checked_method,
        )
        return TransitionResult(memory=memory, previous_status=expected)

    def _resolve_id(self, value: object) -> str:
        """Accept a full UUID or a unique prefix of at least 4 hex digits."""
        if not isinstance(value, str) or not value.strip():
            raise ValidationError(f"invalid memory id: {value!r}")
        text = value.strip().lower()
        try:
            return str(uuid.UUID(text))
        except ValueError:
            pass
        if not _ID_PREFIX_RE.fullmatch(text):
            raise ValidationError(f"invalid memory id: {value!r}")
        matches = self._store.find_ids(text, limit=2)
        if not matches:
            raise MemoryNotFoundError(text)
        if len(matches) > 1:
            raise ValidationError(
                f"memory id prefix {text!r} is ambiguous; give more characters"
            )
        return matches[0]


# A UUID prefix: at least 4 hex digits, hyphens only where a UUID has them.
_ID_PREFIX_RE = re.compile(
    r"[0-9a-f]{4,7}|[0-9a-f]{8}(?:-[0-9a-f]{0,4}(?:-[0-9a-f]{0,4}"
    r"(?:-[0-9a-f]{0,4}(?:-[0-9a-f]{0,12})?)?)?)?"
)


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must not be empty")
    return value.strip()


__all__ = [
    "DEFAULT_METHOD",
    "HYPOTHESIS",
    "OBSOLETE",
    "OBSOLETE_METHOD",
    "REJECT_METHOD",
    "TransitionResult",
    "VERIFIED",
    "ValidationError",
    "ValidationService",
]
