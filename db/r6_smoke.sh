#!/usr/bin/env bash
# R6 smoke: the real MCP server over stdio, with PostgreSQL and the local
# e5-small model offline. A test MCP client saves a memory, a human validates
# it with the CLI (outside MCP), and the client then finds it (T6).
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

python="${UAM_EMBED_PYTHON:-}"
if [[ -z "$python" ]]; then
  for candidate in benchmarks/.venv/Scripts/python.exe benchmarks/.venv/bin/python; do
    if [[ -x "$candidate" ]]; then
      python="$candidate"
      break
    fi
  done
fi
if [[ -z "$python" ]]; then
  echo "R6 smoke needs torch, transformers and mcp. Create benchmarks/.venv" >&2
  echo "(CONSIGNES section 4) or set UAM_EMBED_PYTHON." >&2
  exit 1
fi
if ! "$python" -c "import torch, transformers, psycopg, mcp, jsonschema" >/dev/null 2>&1; then
  echo "$python cannot import torch, transformers, psycopg, mcp and jsonschema." >&2
  exit 1
fi

docker compose up -d --wait db

smoke_db="uam_r6_smoke_$$"
cleanup() {
  docker compose exec -T db sh -c \
    'dropdb --if-exists --force -U "$POSTGRES_USER" "$1"' sh "$smoke_db" \
    >/dev/null 2>&1 || true
}
trap cleanup EXIT

smoke_sql() {
  docker compose exec -T db sh -c \
    'psql -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$1" -c "$2"' \
    sh "$smoke_db" "$1"
}

assert_eq() {
  if [[ "$1" != "$2" ]]; then
    echo "[smoke] $3: expected $2, got $1" >&2
    exit 1
  fi
}

echo "[smoke] creating temporary database ${smoke_db}"
docker compose exec -T db sh -c \
  'createdb -U "$POSTGRES_USER" "$1"' sh "$smoke_db"

echo "[smoke] applying schema"
docker compose exec -T db sh -c \
  'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -f -' \
  sh "$smoke_db" < db/migrations/001_initial_schema.sql >/dev/null

export HF_HOME="$root/benchmarks/.cache/hf"
export HF_HUB_OFFLINE=1
export PYTHONPATH="$root/src"
export UAM_DATABASE_URL=""
export POSTGRES_DB="$smoke_db"

client() {
  "$python" db/r6_client.py "$@"
}

echo "[smoke] save_memory over stdio creates a HYPOTHESIS"
save_out="$(client save)"
memory_id="$(sed -n 's/^saved //p' <<<"$save_out")"
[[ -n "$memory_id" ]] || { echo "[smoke] no memory id returned" >&2; exit 1; }
assert_eq "$(smoke_sql "select status from memories where id = '$memory_id'")" \
  "HYPOTHESIS" "saved status"
assert_eq "$(smoke_sql "select count(*) from memories")" "4" "memory count after merge"
assert_eq "$(smoke_sql "select count(*) from memory_embeddings")" "4" "embedding count"

echo "[smoke] secrets and status arguments are refused"
client refused >/dev/null
assert_eq "$(smoke_sql "select count(*) from memories")" "4" "memory count after refusal"
assert_eq "$(smoke_sql \
  "select count(*) from memories where content like '%Hunter2!%' or content like '%AKIAIOSFODNN7EXAMPLE%'")" \
  "0" "secret rows"

echo "[smoke] a hypothesis is hidden by default and labelled on demand"
client hidden "$memory_id" >/dev/null

echo "[smoke] the distractors are validated, the target by a human through the CLI"
for distractor in $(sed -n 's/^distractor //p' <<<"$save_out"); do
  UAM_DATABASE_URL="" uv run uam validate "$distractor" --by smoke-human >/dev/null
done
UAM_DATABASE_URL="" uv run uam validate "$memory_id" --by smoke-human \
  --method r6-smoke >/dev/null

echo "[smoke] T6: search_memory now returns the validated memory"
client found "$memory_id"

echo "[smoke] T7: an OBSOLETE memory is never returned"
UAM_DATABASE_URL="" uv run uam obsolete "$memory_id" --by smoke-human >/dev/null
client gone "$memory_id" >/dev/null

echo "[smoke] R6 ok: stdio MCP server saves hypotheses, refuses secrets, and returns only human-validated memories"
