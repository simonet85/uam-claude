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
  echo "R4 smoke needs torch and transformers. Create benchmarks/.venv" >&2
  echo "(CONSIGNES section 4) or set UAM_EMBED_PYTHON." >&2
  exit 1
fi
if ! "$python" -c "import torch, transformers, psycopg" >/dev/null 2>&1; then
  echo "$python cannot import torch, transformers and psycopg." >&2
  exit 1
fi

docker compose up -d --wait db

smoke_db="uam_r4_smoke_$$"
cleanup() {
  docker compose exec -T db sh -c \
    'dropdb --if-exists --force -U "$POSTGRES_USER" "$1"' sh "$smoke_db" \
    >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "[smoke] creating temporary database ${smoke_db}"
docker compose exec -T db sh -c \
  'createdb -U "$POSTGRES_USER" "$1"' sh "$smoke_db"

echo "[smoke] applying schema"
docker compose exec -T db sh -c \
  'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -f -' \
  sh "$smoke_db" < db/migrations/001_initial_schema.sql >/dev/null

export HF_HOME="$root/benchmarks/.cache/hf"
export HF_HUB_OFFLINE=1
export TOKENIZERS_PARALLELISM=false
export PYTHONPATH="$root/src"
export UAM_DATABASE_URL=""
export POSTGRES_DB="$smoke_db"

echo "[smoke] exercising search_memory and save_memory"
"$python" - <<'PY'
import psycopg

from uam.config import load_database_settings, load_project_env
from uam.embeddings import EMBEDDING_MODEL, E5SmallEmbedder
from uam.memory import MemoryService
from uam.memory_store import PostgresMemoryStore
from uam.secrets import SecretRejectedError

load_project_env()
settings = load_database_settings()


def connect():
    if settings.dsn:
        return psycopg.connect(settings.dsn, autocommit=True)
    return psycopg.connect(
        host=settings.host,
        port=settings.port,
        dbname=settings.dbname,
        user=settings.user,
        password=settings.password,
        autocommit=True,
    )


def count(sql: str, params: tuple = ()) -> int:
    with connect() as conn:
        return int(conn.execute(sql, params).fetchone()[0])


with PostgresMemoryStore(settings) as store:
    service = MemoryService(store, E5SmallEmbedder())

    target = service.save_memory(
        "Hibernate mappe les colonnes VARCHAR2 sur Oracle avec @Nationalized "
        "et columnDefinition",
        "TECHNICAL_CONTEXT",
        source_session_id="r4-smoke-session",
        source_reference="db/r4_smoke.sh",
        confidence=0.9,
    )
    postgres = service.save_memory(
        "PostgreSQL 16 avec pgvector indexe les vecteurs HNSW",
        "TECHNICAL_CONTEXT",
        source_reference="docker-compose.yml",
    )
    docker = service.save_memory(
        "Docker Desktop limite /dev/shm a 64 Mo et exige shm_size 1gb",
        "TECHNICAL_CONTEXT",
        source_reference="CONSIGNES.md",
    )
    preference = service.save_memory(
        "Preference : commits en francais et messages courts",
        "PREFERENCE",
        confidence=0.7,
    )
    hypothesis = service.save_memory(
        "Kubernetes pourrait heberger la V2",
        "TASK_CONTEXT",
        confidence=0.3,
    )
    redis = service.save_memory(
        "Redis sert de cache partage entre les sessions",
        "DECISION",
    )
    secret = service.save_memory(
        "Le mot de passe de test est password=Hunter2! et ne doit pas fuir",
        "LESSON",
    )

    assert target.record.status == "HYPOTHESIS"
    assert hypothesis.record.status == "HYPOTHESIS"
    assert "[REDACTED:password]" in secret.record.content
    assert "Hunter2!" not in secret.record.content

    with connect() as conn:
        for record in (target, postgres, docker, preference):
            conn.execute(
                "UPDATE memories SET status = 'VERIFIED', validated_by = %s, "
                "verification_method = %s, validated_at = now() WHERE id = %s",
                ("smoke-human", "synthetic", record.record.id),
            )
        conn.execute(
            "UPDATE memories SET status = 'OBSOLETE' WHERE id = %s",
            (redis.record.id,),
        )

    hits = service.search_memory("Hibernate Oracle VARCHAR2 mapping")
    assert hits, "verified search returned nothing"
    assert all(hit.record.status == "VERIFIED" for hit in hits)
    ids = [hit.record.id for hit in hits]
    assert target.record.id in ids[:3], f"T4 target not in top 3: {ids}"

    included = service.search_memory(
        "Hibernate Oracle VARCHAR2 mapping", include_hypotheses=True
    )
    included_ids = [hit.record.id for hit in included]
    statuses = {hit.record.status for hit in included}
    assert "HYPOTHESIS" in statuses, "hypotheses were not labelled"
    assert hypothesis.record.id in included_ids
    assert redis.record.id not in included_ids, "OBSOLETE memory was returned"
    assert all(hit.record.status != "OBSOLETE" for hit in included)

    preferences = service.search_memory(
        "Hibernate Oracle VARCHAR2", memory_type="PREFERENCE"
    )
    assert [hit.record.id for hit in preferences] == [preference.record.id]

    limited = service.search_memory("PostgreSQL pgvector", limit=2)
    assert len(limited) <= 2

    merged = service.save_memory(
        "Hibernate mappe les colonnes VARCHAR2 sur Oracle avec @Nationalized "
        "et columnDefinition",
        "TECHNICAL_CONTEXT",
        source_reference="db/r4_smoke.sh",
    )
    assert merged.created is False, "near identical memory was duplicated"
    assert merged.record.id == target.record.id
    assert merged.record.status == "VERIFIED", "merge downgraded a verified memory"

    before = count("SELECT count(*) FROM memories")
    rejected = "\n".join(
        [
            "password=Hunter2!",
            "Authorization: Bearer faketoken0123456789abcdef",
            "AKIAIOSFODNN7EXAMPLE",
            "valeur q8Zr3kLw9Xp2Vm7Nb4Tc6Yh1Jf5Sd0Ga",
        ]
    )
    try:
        service.save_memory(rejected, "LESSON")
    except SecretRejectedError:
        pass
    else:
        raise AssertionError("save_memory accepted too many secrets")
    assert count("SELECT count(*) FROM memories") == before

    memories = count("SELECT count(*) FROM memories")
    embeddings = count("SELECT count(*) FROM memory_embeddings")
    assert embeddings == memories, f"{embeddings} embeddings for {memories} memories"
    assert count(
        "SELECT count(*) FROM memory_embeddings WHERE model = %s",
        (EMBEDDING_MODEL,),
    ) == memories
    assert count(
        "SELECT count(*) FROM memories WHERE content LIKE %s",
        ("%Hunter2!%",),
    ) == 0, "raw secret leaked into memories"
    assert count(
        "SELECT count(*) FROM memories WHERE content LIKE %s",
        ("%[REDACTED:password]%",),
    ) == 1

    print(
        f"[smoke] {memories} memories, {embeddings} e5-small embeddings, "
        "T4 top-3, hypotheses labelled, obsolete excluded, merge and secrets ok"
    )
PY

echo "[smoke] R4 ok: search defaults to VERIFIED, hypotheses explicit, OBSOLETE excluded, save stays HYPOTHESIS"
