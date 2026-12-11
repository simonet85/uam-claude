#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

if [[ ! -f .env ]]; then
  echo "Missing .env: cp .env.example .env and set POSTGRES_PASSWORD." >&2
  exit 1
fi

docker compose up -d --wait db

shopt -s nullglob
migrations=(db/migrations/*.sql)
if (( ${#migrations[@]} == 0 )); then
  echo "No migration found in db/migrations/." >&2
  exit 1
fi

for migration in "${migrations[@]}"; do
  echo "[migrate] ${migration}"
  docker compose exec -T db sh -c \
    'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f -' \
    < "$migration"
done

echo "[migrate] done"
