\set ON_ERROR_STOP on

DO $$
DECLARE
  missing text;
BEGIN
  SELECT string_agg(t.name, ', ') INTO missing
  FROM unnest(ARRAY[
    'memory_sources', 'memory_episodes', 'memories', 'memory_embeddings'
  ]) AS t(name)
  WHERE to_regclass('public.' || t.name) IS NULL;

  IF missing IS NOT NULL THEN
    RAISE EXCEPTION 'missing tables after restart: %', missing;
  END IF;

  IF to_regclass('public.memory_embeddings_hnsw') IS NULL THEN
    RAISE EXCEPTION 'HNSW index is missing after restart';
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM memory_sources
    WHERE id = '11111111-1111-1111-1111-111111111111'
  ) THEN
    RAISE EXCEPTION 'smoke source did not survive restart';
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM memory_episodes
    WHERE id = '22222222-2222-2222-2222-222222222222'
  ) THEN
    RAISE EXCEPTION 'smoke episode did not survive restart';
  END IF;

  IF (SELECT count(*) FROM memories WHERE id IN (
      '33333333-3333-3333-3333-333333333333',
      '44444444-4444-4444-4444-444444444444'
  )) <> 2 THEN
    RAISE EXCEPTION 'smoke memories did not survive restart';
  END IF;

  IF (SELECT count(*) FROM memory_embeddings WHERE memory_id IN (
      '33333333-3333-3333-3333-333333333333',
      '44444444-4444-4444-4444-444444444444'
  )) <> 2 THEN
    RAISE EXCEPTION 'smoke embeddings did not survive restart';
  END IF;

  RAISE NOTICE 'persistence ok: smoke rows are still present after restart';
END;
$$;
