\set ON_ERROR_STOP on

BEGIN;

INSERT INTO memory_sources (
  id, file_path, project_path, session_id, file_sha256, lines_read, import_status
)
VALUES (
  '11111111-1111-1111-1111-111111111111',
  '/tmp/uam-smoke.jsonl',
  '/tmp/uam-smoke',
  'smoke-session',
  repeat('a', 64),
  2,
  'COMPLETE'
)
ON CONFLICT (id) DO UPDATE SET
  file_path = EXCLUDED.file_path,
  project_path = EXCLUDED.project_path,
  session_id = EXCLUDED.session_id,
  file_sha256 = EXCLUDED.file_sha256,
  lines_read = EXCLUDED.lines_read,
  import_status = EXCLUDED.import_status;

INSERT INTO memory_episodes (
  id, source_id, line_start, line_end, event_hash, kind, summary, redacted, occurred_at
)
VALUES (
  '22222222-2222-2222-2222-222222222222',
  '11111111-1111-1111-1111-111111111111',
  1,
  2,
  'smoke-event-1',
  'turn',
  'Smoke episode: Oracle VARCHAR2 BYTE vs CHAR',
  false,
  now()
)
ON CONFLICT (id) DO UPDATE SET
  source_id = EXCLUDED.source_id,
  line_start = EXCLUDED.line_start,
  line_end = EXCLUDED.line_end,
  event_hash = EXCLUDED.event_hash,
  kind = EXCLUDED.kind,
  summary = EXCLUDED.summary,
  redacted = EXCLUDED.redacted,
  occurred_at = EXCLUDED.occurred_at;

INSERT INTO memories (
  id, content, memory_type, status, source_session_id, source_reference,
  source_episode_id, confidence, validated_by, verification_method, validated_at
)
VALUES (
  '33333333-3333-3333-3333-333333333333',
  'Oracle VARCHAR2 compare les longueurs en octets par defaut ; utiliser CHAR semantics pour compter les caracteres.',
  'LESSON',
  'VERIFIED',
  'smoke-session',
  'smoke:1-2',
  '22222222-2222-2222-2222-222222222222',
  0.99,
  'smoke-test',
  'smoke-test',
  now()
)
ON CONFLICT (id) DO UPDATE SET
  content = EXCLUDED.content,
  memory_type = EXCLUDED.memory_type,
  status = EXCLUDED.status,
  source_session_id = EXCLUDED.source_session_id,
  source_reference = EXCLUDED.source_reference,
  source_episode_id = EXCLUDED.source_episode_id,
  confidence = EXCLUDED.confidence,
  validated_by = EXCLUDED.validated_by,
  verification_method = EXCLUDED.verification_method,
  validated_at = EXCLUDED.validated_at;

INSERT INTO memories (
  id, content, memory_type, status, source_session_id, source_reference,
  source_episode_id, confidence
)
VALUES (
  '44444444-4444-4444-4444-444444444444',
  'Hypothese de fumee non verifiee.',
  'FACT',
  'HYPOTHESIS',
  'smoke-session',
  'smoke:2',
  '22222222-2222-2222-2222-222222222222',
  0.60
)
ON CONFLICT (id) DO UPDATE SET
  content = EXCLUDED.content,
  memory_type = EXCLUDED.memory_type,
  status = EXCLUDED.status,
  source_session_id = EXCLUDED.source_session_id,
  source_reference = EXCLUDED.source_reference,
  source_episode_id = EXCLUDED.source_episode_id,
  confidence = EXCLUDED.confidence,
  validated_by = NULL,
  verification_method = NULL,
  validated_at = NULL;

INSERT INTO memory_embeddings (memory_id, model, embedding)
VALUES (
  '33333333-3333-3333-3333-333333333333',
  'intfloat/multilingual-e5-small@smoke',
  array_prepend(1.0::real, array_fill(0.0::real, ARRAY[383]))::vector(384)
)
ON CONFLICT (memory_id, model) DO UPDATE SET
  embedding = EXCLUDED.embedding;

INSERT INTO memory_embeddings (memory_id, model, embedding)
VALUES (
  '44444444-4444-4444-4444-444444444444',
  'intfloat/multilingual-e5-small@smoke',
  array_prepend(
    0.0::real,
    array_prepend(1.0::real, array_fill(0.0::real, ARRAY[382]))
  )::vector(384)
)
ON CONFLICT (memory_id, model) DO UPDATE SET
  embedding = EXCLUDED.embedding;

COMMIT;

DO $$
DECLARE
  missing text;
  q vector(384) := array_prepend(1.0::real, array_fill(0.0::real, ARRAY[383]))::vector(384);
  top_id uuid;
  top_distance double precision;
BEGIN
  SELECT string_agg(t.name, ', ') INTO missing
  FROM unnest(ARRAY[
    'memory_sources', 'memory_episodes', 'memories', 'memory_embeddings'
  ]) AS t(name)
  WHERE to_regclass('public.' || t.name) IS NULL;

  IF missing IS NOT NULL THEN
    RAISE EXCEPTION 'missing tables: %', missing;
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
    RAISE EXCEPTION 'pgvector extension is missing';
  END IF;

  IF to_regclass('public.memory_embeddings_hnsw') IS NULL THEN
    RAISE EXCEPTION 'HNSW index is missing';
  END IF;

  IF (SELECT count(*) FROM memory_embeddings
      WHERE memory_id IN (
        '33333333-3333-3333-3333-333333333333',
        '44444444-4444-4444-4444-444444444444'
      )) <> 2 THEN
    RAISE EXCEPTION 'smoke embeddings are missing';
  END IF;

  SELECT memory_id, embedding <=> q
  INTO top_id, top_distance
  FROM memory_embeddings
  ORDER BY embedding <=> q
  LIMIT 1;

  IF top_id <> '33333333-3333-3333-3333-333333333333' THEN
    RAISE EXCEPTION 'unexpected nearest memory: %', top_id;
  END IF;

  IF top_distance > 0.001 THEN
    RAISE EXCEPTION 'unexpected cosine distance: %', top_distance;
  END IF;

  RAISE NOTICE 'smoke ok: nearest=% distance=%', top_id, top_distance;
END;
$$;
