#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"
unset VIRTUAL_ENV

if [[ ! -f .env ]]; then
  echo "Missing .env: cp .env.example .env and set POSTGRES_PASSWORD." >&2
  exit 1
fi

if ! docker compose ps db >/dev/null 2>&1; then
  echo "Docker is not available; start Docker Desktop first." >&2
  exit 1
fi

docker compose up -d --wait db

smoke_db="uam_r3_smoke_$$"
fixture_root="$(mktemp -d)"
if command -v cygpath >/dev/null 2>&1; then
  fixture_root_arg="$(cygpath -w "$fixture_root")"
else
  fixture_root_arg="$fixture_root"
fi

cleanup() {
  docker compose exec -T db sh -c \
    'dropdb --if-exists -U "$POSTGRES_USER" "$1"' sh "$smoke_db" \
    >/dev/null 2>&1 || true
  rm -rf "$fixture_root"
}
trap cleanup EXIT

smoke_sql() {
  docker compose exec -T db sh -c \
    'psql -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$1" -c "$2"' \
    sh "$smoke_db" "$1"
}

assert_eq() {
  local actual="$1"
  local expected="$2"
  local label="$3"
  if [[ "$actual" != "$expected" ]]; then
    echo "[smoke] ${label}: expected ${expected}, got ${actual}" >&2
    exit 1
  fi
}

run_import() {
  UAM_DATABASE_URL="" POSTGRES_DB="$smoke_db" \
    uv run uam-import --root "$fixture_root_arg" --json "$@"
}

echo "[smoke] creating temporary database ${smoke_db}"
docker compose exec -T db sh -c \
  'createdb -U "$POSTGRES_USER" "$1"' sh "$smoke_db"

echo "[smoke] applying schema"
docker compose exec -T db sh -c \
  'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -f -' \
  sh "$smoke_db" < db/migrations/001_initial_schema.sql >/dev/null

FIXTURE_ROOT="$fixture_root_arg" uv run python - <<'PY'
import json
import os
from pathlib import Path

root = Path(os.environ["FIXTURE_ROOT"]) / "demo"
root.mkdir(parents=True, exist_ok=True)
session = "r3-smoke-session"

def record(role: str, content: str, line: int) -> dict:
    return {
        "type": role,
        "sessionId": session,
        "timestamp": f"2026-01-01T00:00:0{line}Z",
        "cwd": "C:/work/uam-smoke",
        "message": {"role": role, "content": content},
    }

records = [
    record("user", "Question un", 1),
    record("assistant", "Reponse un", 2),
    record("user", "Question deux password=Hunter2!", 3),
    record("assistant", "Reponse deux", 4),
]
path = root / f"{session}.jsonl"
path.write_text(
    "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records),
    encoding="utf-8",
    newline="\n",
)
PY

echo "[smoke] dry-run must not write"
run_import --dry-run >/dev/null
assert_eq "$(smoke_sql 'select count(*) from memory_sources')" "0" \
  "dry-run memory_sources"
assert_eq "$(smoke_sql 'select count(*) from memory_episodes')" "0" \
  "dry-run memory_episodes"

echo "[smoke] importing synthetic session"
run_import >/dev/null
assert_eq "$(smoke_sql 'select count(*) from memory_sources')" "1" "sources"
assert_eq "$(smoke_sql 'select count(*) from memory_episodes')" "2" "episodes"
assert_eq "$(smoke_sql 'select count(*) from memories')" "0" "memories"
assert_eq "$(smoke_sql 'select lines_read from memory_sources')" "4" \
  "lines_read"
assert_eq "$(smoke_sql \
  "select count(*) from memory_episodes where summary like '%[REDACTED:password]%'")" \
  "1" "redacted episode"
assert_eq "$(smoke_sql \
  "select count(*) from memory_episodes where summary like '%Hunter2!%'")" \
  "0" "raw secret leak"

echo "[smoke] rerun must be idempotent"
run_import >/dev/null
assert_eq "$(smoke_sql 'select count(*) from memory_episodes')" "2" \
  "episodes after rerun"

echo "[smoke] appending to the last turn"
FIXTURE_ROOT="$fixture_root_arg" uv run python - <<'PY'
import json
import os
from pathlib import Path

root = Path(os.environ["FIXTURE_ROOT"]) / "demo"
session = "r3-smoke-session"
record = {
    "type": "assistant",
    "sessionId": session,
    "timestamp": "2026-01-01T00:00:05Z",
    "cwd": "C:/work/uam-smoke",
    "message": {"role": "assistant", "content": "Suite de la reponse deux"},
}
with (root / f"{session}.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
PY

run_import >/dev/null
assert_eq "$(smoke_sql 'select count(*) from memory_episodes')" "2" \
  "episodes after growth"
assert_eq "$(smoke_sql 'select max(line_end) from memory_episodes')" "5" \
  "last line_end"
assert_eq "$(smoke_sql 'select lines_read from memory_sources')" "5" \
  "lines_read after growth"
assert_eq "$(smoke_sql 'select count(*) from memories')" "0" "memories final"

echo "[smoke] R3 ok: dry-run read-only, resume idempotent, growth reopens the last turn, secrets redacted, no memories created"
