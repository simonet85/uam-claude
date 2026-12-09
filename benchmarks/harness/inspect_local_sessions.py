#!/usr/bin/env python
"""Read-only, aggregate-only inspection of local Claude Code sessions.

Never prints or copies message content: only counts and boolean flags that
show whether the T4 scenario exists in the local history.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

BENCH_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import common

FLAG_PATTERNS = {
    "varchar2": re.compile(r"varchar2", re.IGNORECASE),
    "ora_error": re.compile(r"\bORA-\d{5}\b", re.IGNORECASE),
    "hibernate": re.compile(r"hibernate", re.IGNORECASE),
    "pgvector": re.compile(r"pgvector", re.IGNORECASE),
    "mcp": re.compile(r"\bMCP\b"),
    "docker_wsl": re.compile(r"(docker|wsl2?)", re.IGNORECASE),
    "bearer_header": re.compile(r"authorization:\s*bearer\s+\S+", re.IGNORECASE),
}

USER_ROOT = Path.home() / ".claude" / "projects"


def candidate_wsl_roots() -> list[Path]:
    names = {os.environ.get("USERNAME", ""), Path.home().name, "chris"}
    roots = []
    for name in sorted(filter(None, names)):
        roots.append(Path("//wsl.localhost/Ubuntu-22.04/home") / name / ".claude" / "projects")
        roots.append(Path("//wsl$/Ubuntu-22.04/home") / name / ".claude" / "projects")
    return roots


def scan_root(root: Path, max_bytes: int) -> dict:
    started = time.perf_counter()
    summary: dict = {
        "root": str(root),
        "available": False,
        "projects": 0,
        "files": 0,
        "lines": 0,
        "invalid_lines": 0,
        "scanned_bytes": 0,
        "truncated": False,
        "read_errors": 0,
        "line_types": {},
        "flags": {name: False for name in FLAG_PATTERNS},
    }
    try:
        accessible = root.exists()
    except OSError as exc:
        summary["reason"] = f"cannot access root: {exc.__class__.__name__}"
        return summary
    if not accessible:
        summary["reason"] = "path not found (WSL disk may not be mounted, or no sessions here)"
        return summary

    summary["available"] = True
    try:
        project_dirs = [entry for entry in root.iterdir() if entry.is_dir()]
    except OSError as exc:
        summary["available"] = False
        summary["reason"] = f"cannot list root: {exc.__class__.__name__}"
        return summary
    summary["projects"] = len(project_dirs)
    try:
        files = sorted(
            {path for directory in [root, *project_dirs] for path in directory.glob("*.jsonl")}
        )
    except OSError as exc:
        summary["available"] = False
        summary["reason"] = f"cannot list files: {exc.__class__.__name__}"
        return summary
    summary["files"] = len(files)

    for path in files:
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if summary["scanned_bytes"] >= max_bytes:
                        summary["truncated"] = True
                        break
                    summary["scanned_bytes"] += len(line.encode("utf-8", errors="replace"))
                    summary["lines"] += 1
                    for name, pattern in FLAG_PATTERNS.items():
                        if not summary["flags"][name] and pattern.search(line):
                            summary["flags"][name] = True
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        summary["invalid_lines"] += 1
                        continue
                    if isinstance(record, dict):
                        line_type = record.get("type")
                        if isinstance(line_type, str):
                            summary["line_types"][line_type] = (
                                summary["line_types"].get(line_type, 0) + 1
                            )
        except OSError:
            summary["read_errors"] += 1
        if summary["truncated"]:
            break

    summary["duration_s"] = round(time.perf_counter() - started, 3)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", action="append", default=[], help="session root (repeatable)")
    parser.add_argument("--include-wsl", action="store_true", help="probe WSL roots too")
    parser.add_argument(
        "--max-bytes", type=int, default=512 * 1024 * 1024, help="cap per root"
    )
    parser.add_argument(
        "--out", default=str(common.RESULTS_DIR / "local_sessions.json")
    )
    args = parser.parse_args()

    roots = [Path(value) for value in args.root] or [USER_ROOT]
    if args.include_wsl:
        roots.extend(candidate_wsl_roots())

    seen = set()
    results = []
    for root in roots:
        key = str(root).lower()
        if key in seen:
            continue
        seen.add(key)
        results.append(scan_root(root, args.max_bytes))

    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "note": "aggregate statistics only; no session content is read into the repository",
        "roots": results,
    }
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(payload, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
