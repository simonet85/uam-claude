"""Command line interface for human memory validation (ADR-4).

This command is deliberately outside MCP: the agent can only propose
hypotheses, while a human validates, rejects or obsoletes them here.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import textwrap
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

_SHORT_ID_CHARS = 8
_MAX_CONTENT_LINES = 6
_MIN_CONTENT_WIDTH = 30
_DEFAULT_WIDTH = 120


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


def _short_ids(records: Sequence[MemoryRecord]) -> list[str]:
    """Shortest prefixes (8 characters or more) that stay unique in the list."""
    length = _SHORT_ID_CHARS
    ids = [record.id for record in records]
    while length < 36 and len({value[:length] for value in ids}) < len(ids):
        length += 1
    return [value[:length] for value in ids]


def _wrap(text: str, width: int, max_lines: int | None) -> list[str]:
    lines: list[str] = []
    for paragraph in text.splitlines() or [""]:
        lines.extend(
            textwrap.wrap(
                " ".join(paragraph.split()),
                width=width,
                break_on_hyphens=False,
            )
            or [""]
        )
    while len(lines) > 1 and not lines[-1]:
        lines.pop()
    if max_lines is not None and len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        lines[-1] = (last[: width - 1].rstrip() if len(last) >= width else last) + "…"
    return lines


def _print_pending(
    records: Sequence[MemoryRecord], as_json: bool, full: bool = False
) -> None:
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

    headers = ("#", "ID", "TYPE", "CONF", "CONTENT")
    rows = [
        (
            str(index),
            short_id,
            record.memory_type,
            "-" if record.confidence is None else f"{record.confidence:.2f}",
        )
        for index, (record, short_id) in enumerate(
            zip(records, _short_ids(records)), start=1
        )
    ]
    widths = [
        max(len(headers[column]), *(len(row[column]) for row in rows))
        for column in range(4)
    ]
    indent = sum(widths) + 2 * len(widths)
    total = shutil.get_terminal_size((_DEFAULT_WIDTH, 24)).columns - 1
    content_width = max(_MIN_CONTENT_WIDTH, total - indent)
    rule = "-" * (indent + content_width)

    def line(cells: Sequence[str], text: str) -> str:
        left = "".join(
            cell.ljust(width) + "  " for cell, width in zip(cells, widths)
        )
        return (left + text).rstrip()

    blank = [""] * 4
    print(line(headers[:4], headers[4]))
    print(rule)
    for record, cells in zip(records, rows):
        content = _wrap(
            record.content, content_width, None if full else _MAX_CONTENT_LINES
        )
        print(line(cells, content[0]))
        for extra in content[1:]:
            print(line(blank, extra))
        source = record.source_reference or "-"
        for extra in _wrap(f"source: {source}", content_width, 2):
            print(line(blank, extra))
        print(rule)
    print(
        f"{len(records)} pending. "
        'uam validate <ID> --method "how it was checked" | uam reject <ID>'
        + ("" if full else " | --full: whole content | --json: every field")
    )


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
    pending.add_argument(
        "--full",
        action="store_true",
        help="Show each memory's whole content instead of its first lines.",
    )

    transitions = {
        "validate": "Move a HYPOTHESIS to VERIFIED.",
        "reject": "Move a HYPOTHESIS to OBSOLETE (refuted).",
        "obsolete": "Move a VERIFIED memory to OBSOLETE (invalidated).",
    }
    for name, help_text in transitions.items():
        command = commands.add_parser(name, help=help_text)
        command.add_argument(
            "memory_id",
            metavar="ID",
            help="Full id, or a unique prefix of at least 4 characters.",
        )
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
                _print_pending(records, args.json, args.full)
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
