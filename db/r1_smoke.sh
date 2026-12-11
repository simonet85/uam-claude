#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

if [[ ! -f .env ]]; then
  echo "Missing .env: cp .env.example .env and set POSTGRES_PASSWORD." >&2
  exit 1
fi

bash db/apply_migrations.sh

echo "[smoke] running smoke test"
docker compose exec -T db sh -c \
  'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f -' \
  < db/smoke_test.sql

echo "[smoke] restarting db"
docker compose restart db >/dev/null
docker compose up -d --wait db

echo "[smoke] verifying persistence"
docker compose exec -T db sh -c \
  'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f -' \
  < db/verify_persistence.sql

echo "[smoke] R1 ok: 4 tables, pgvector + HNSW, nearest-neighbour search, persistence after restart"
