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

smoke_db="uam_r5_smoke_$$"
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
  local actual="$1"
  local expected="$2"
  local label="$3"
  if [[ "$actual" != "$expected" ]]; then
    echo "[smoke] ${label}: expected ${expected}, got ${actual}" >&2
    exit 1
  fi
}

run_uam() {
  UAM_DATABASE_URL="" POSTGRES_DB="$smoke_db" uv run uam "$@"
}

new_memory() {
  local content="$1"
  local kind="$2"
  local confidence="$3"
  smoke_sql "with inserted as (insert into memories (content, memory_type, status, confidence, source_session_id, source_reference) values ('$content', '$kind', 'HYPOTHESIS', $confidence, 'r5-smoke-session', 'db/r5_smoke.sh') returning id) select id from inserted"
}

echo "[smoke] creating temporary database ${smoke_db}"
docker compose exec -T db sh -c \
  'createdb -U "$POSTGRES_USER" "$1"' sh "$smoke_db"

echo "[smoke] applying schema"
docker compose exec -T db sh -c \
  'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -f -' \
  sh "$smoke_db" < db/migrations/001_initial_schema.sql >/dev/null

validate_id="$(new_memory 'Hibernate maps VARCHAR2 on Oracle' TECHNICAL_CONTEXT 0.9)"
reject_id="$(new_memory 'Redis serves as a shared cache' DECISION 0.4)"
obsolete_id="$(new_memory 'Docker shm must be one gigabyte' TECHNICAL_CONTEXT 0.7)"
pending_id="$(new_memory 'Python 3.11 is required' FACT 0.6)"

echo "[smoke] pending lists hypotheses with source and confidence"
pending_json="$(run_uam pending --json)"
for memory_id in "$validate_id" "$reject_id" "$obsolete_id" "$pending_id"; do
  grep -q "$memory_id" <<<"$pending_json"
done
pending_text="$(run_uam pending)"
grep -q "$pending_id" <<<"$pending_text"
grep -q "confidence=0.60" <<<"$pending_text"
grep -q "session=r5-smoke-session" <<<"$pending_text"

echo "[smoke] validate traces the human decision"
validate_out="$(run_uam validate "$validate_id" --by smoke-human --method manual-smoke)"
grep -q "HYPOTHESIS -> VERIFIED" <<<"$validate_out"
assert_eq "$(smoke_sql \
  "select status || '|' || validated_by || '|' || verification_method || '|' || (validated_at is not null)::text from memories where id = '$validate_id'")" \
  "VERIFIED|smoke-human|manual-smoke|true" "validate audit"

echo "[smoke] reject moves a hypothesis to OBSOLETE"
reject_out="$(run_uam reject "$reject_id" --by smoke-human)"
grep -q "HYPOTHESIS -> OBSOLETE" <<<"$reject_out"
assert_eq "$(smoke_sql \
  "select status || '|' || validated_by || '|' || verification_method || '|' || (validated_at is not null)::text from memories where id = '$reject_id'")" \
  "OBSOLETE|smoke-human|rejected|true" "reject audit"

echo "[smoke] obsolete moves a verified memory to OBSOLETE"
run_uam validate "$obsolete_id" --by smoke-human >/dev/null
obsolete_out="$(run_uam obsolete "$obsolete_id" --by smoke-human)"
grep -q "VERIFIED -> OBSOLETE" <<<"$obsolete_out"
assert_eq "$(smoke_sql \
  "select status || '|' || validated_by || '|' || verification_method || '|' || (validated_at is not null)::text from memories where id = '$obsolete_id'")" \
  "OBSOLETE|smoke-human|obsolete|true" "obsolete audit"

echo "[smoke] pending no longer lists transitioned memories"
pending_json="$(run_uam pending --json)"
grep -q "$pending_id" <<<"$pending_json"
for memory_id in "$validate_id" "$reject_id" "$obsolete_id"; do
  if grep -q "$memory_id" <<<"$pending_json"; then
    echo "[smoke] ${memory_id} should not be pending" >&2
    exit 1
  fi
done

echo "[smoke] invalid transitions are refused"
if run_uam validate "$reject_id" --by smoke-human >/dev/null 2>&1; then
  echo "[smoke] validate accepted an OBSOLETE memory" >&2
  exit 1
fi
if run_uam reject "$validate_id" --by smoke-human >/dev/null 2>&1; then
  echo "[smoke] reject accepted a VERIFIED memory" >&2
  exit 1
fi
if run_uam obsolete "$pending_id" --by smoke-human >/dev/null 2>&1; then
  echo "[smoke] obsolete accepted a HYPOTHESIS" >&2
  exit 1
fi
if run_uam validate 00000000-0000-0000-0000-000000000000 --by smoke-human \
  >/dev/null 2>&1; then
  echo "[smoke] validate accepted an unknown memory" >&2
  exit 1
fi
if run_uam validate not-a-uuid --by smoke-human >/dev/null 2>&1; then
  echo "[smoke] validate accepted an invalid UUID" >&2
  exit 1
fi

assert_eq "$(smoke_sql "select count(*) from memories")" "4" "memory count"
assert_eq "$(smoke_sql "select count(*) from memories where status = 'VERIFIED'")" \
  "1" "verified count"
assert_eq "$(smoke_sql "select count(*) from memories where status = 'OBSOLETE'")" \
  "2" "obsolete count"
assert_eq "$(smoke_sql "select count(*) from memories where status = 'HYPOTHESIS'")" \
  "1" "hypothesis count"
assert_eq "$(smoke_sql \
  "select count(*) from memories where status = 'VERIFIED' and (validated_by is null or verification_method is null or validated_at is null)")" \
  "0" "verified rows without audit"

echo "[smoke] R5 ok: pending, validate, reject and obsolete are traced; invalid transitions are refused"
