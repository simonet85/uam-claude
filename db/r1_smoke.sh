#!/usr/bin/env bash
# R1 smoke: schema, pgvector search and persistence across a container
# restart. It runs on a temporary database: the fixtures it inserts (a fake
# VERIFIED memory among them) must never land in the real memory base.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

if [[ ! -f .env ]]; then
  echo "Missing .env: cp .env.example .env and set POSTGRES_PASSWORD." >&2
  exit 1
fi

# Migrations are idempotent: applying them to the real base is safe.
bash db/apply_migrations.sh

smoke_db="uam_r1_smoke_$$"
cleanup() {
  docker compose exec -T db sh -c \
    'dropdb --if-exists --force -U "$POSTGRES_USER" "$1"' sh "$smoke_db" \
    >/dev/null 2>&1 || true
}
trap cleanup EXIT

smoke_psql() {
  docker compose exec -T db sh -c \
    'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -f -' sh "$smoke_db"
}

echo "[smoke] creating temporary database ${smoke_db}"
docker compose exec -T db sh -c \
  'createdb -U "$POSTGRES_USER" "$1"' sh "$smoke_db"
for migration in db/migrations/*.sql; do
  smoke_psql < "$migration" >/dev/null
  # Second pass: migrations must stay idempotent.
  smoke_psql < "$migration" >/dev/null
done

echo "[smoke] running smoke test"
smoke_psql < db/smoke_test.sql

echo "[smoke] restarting db"
docker compose restart db >/dev/null
docker compose up -d --wait db

echo "[smoke] verifying persistence"
smoke_psql < db/verify_persistence.sql

echo "[smoke] R1 ok: 4 tables, pgvector + HNSW, nearest-neighbour search, persistence after restart"
