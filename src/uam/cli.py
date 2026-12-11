"""Command line interface for human memory validation (ADR-4).

This command is deliberately outside MCP: the agent can only propose
hypotheses, while a human validates, rejects or obsoletes them here.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from typing import Sequence

from .config import ConfigError, load_database_settings, load_project_env
from .memory_store import (
    MemoryNotFoundError,
    MemoryRecord,
    MemoryStoreError,
    MemoryTransitionError,
    PostgresMemoryStore,
)
from .validation import (
    DEFAULT_METHOD,
    TransitionResult,
    ValidationError,
    ValidationService,
)

_MAX_CONTENT_CHARS = 200


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _record_payload(record: MemoryRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "content": record.content,
        "memory_type": record.memory_type,
        "status": record.status,
        "confidence": record.confidence,
        "source_session_id": record.source_session_id,
        "source_reference": record.source_reference,
        "created_at": _iso(record.created_at),
        "updated_at": _iso(record.updated_at),
        "validated_by": record.validated_by,
        "verification_method": record.verification_method,
        "validated_at": _iso(record.validated_at),
    }


def _one_line(text: str) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= _MAX_CONTENT_CHARS:
        return collapsed
    return collapsed[: _MAX_CONTENT_CHARS - 1].rstrip() + "…"


def _print_pending(records: Sequence[MemoryRecord], as_json: bool) -> None:
    if as_json:
        print(
            json.dumps(
                [_record_payload(record) for record in records],
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    if not records:
        print("No pending hypotheses.")
        return
    for record in records:
        confidence = (
            "-" if record.confidence is None else f"{record.confidence:.2f}"
        )
        print(
            f"{record.id}  {record.memory_type}  confidence={confidence}  "
            f"session={record.source_session_id or '-'}  "
            f"ref={record.source_reference or '-'}"
        )
        print(f"  {_one_line(record.content)}")


def _print_transition(
    action: str, result: TransitionResult, as_json: bool
) -> None:
    record = result.memory
    if as_json:
        print(
            json.dumps(
                {
                    "action": action,
                    "previous_status": result.previous_status,
                    "memory": _record_payload(record),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    verb = {
        "validate": "validated",
        "reject": "rejected",
        "obsolete": "obsoleted",
    }[action]
    print(
        f"{verb} {record.id}: {result.previous_status} -> {record.status} "
        f"by {record.validated_by} (method={record.verification_method}, "
        f"at={_iso(record.validated_at)})"
    )


def _default_actor() -> str:
    for name in ("UAM_VALIDATED_BY", "USERNAME", "USER", "LOGNAME"):
        value = os.environ.get(name)
        if value and value.strip():
            return value.strip()
    raise ValidationError(
        "cannot determine the validator; pass --by or set UAM_VALIDATED_BY"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="uam",
        description=(
            "Validate, reject or obsolete memories as a human. "
            "These actions are never exposed through MCP (ADR-4)."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)

    pending = commands.add_parser(
        "pending", help="List memories waiting for human validation."
    )
    pending.add_argument(
        "--json", action="store_true", help="Print the hypotheses as JSON."
    )

    transitions = {
        "validate": "Move a HYPOTHESIS to VERIFIED.",
        "reject": "Move a HYPOTHESIS to OBSOLETE (refuted).",
        "obsolete": "Move a VERIFIED memory to OBSOLETE (invalidated).",
    }
    for name, help_text in transitions.items():
        command = commands.add_parser(name, help=help_text)
        command.add_argument("memory_id", metavar="ID")
        command.add_argument(
            "--by",
            metavar="NAME",
            help="Human validator; defaults to UAM_VALIDATED_BY or the OS user.",
        )
        command.add_argument(
            "--json", action="store_true", help="Print the transition as JSON."
        )
        if name == "validate":
            command.add_argument(
                "--method",
                default=DEFAULT_METHOD,
                help=f"Verification method (default: {DEFAULT_METHOD}).",
            )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    load_project_env()

    try:
        settings = load_database_settings()
        with PostgresMemoryStore(settings) as store:
            service = ValidationService(store)
            if args.command == "pending":
                records = service.pending()
                _print_pending(records, args.json)
                return 0

            actor = (args.by or "").strip() or _default_actor()
            if args.command == "validate":
                result = service.validate(
                    args.memory_id, validated_by=actor, method=args.method
                )
            elif args.command == "reject":
                result = service.reject(args.memory_id, validated_by=actor)
            else:
                result = service.obsolete(args.memory_id, validated_by=actor)
            _print_transition(args.command, result, args.json)
            return 0
    except (ValidationError, MemoryNotFoundError, MemoryTransitionError) as exc:
        print(f"uam {args.command}: {exc}", file=sys.stderr)
        return 1
    except (ConfigError, MemoryStoreError) as exc:
        print(f"uam {args.command}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
