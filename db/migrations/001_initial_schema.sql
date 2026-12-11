BEGIN;

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS memory_sources (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  file_path     text NOT NULL,
  project_path  text,
  session_id    text NOT NULL UNIQUE,
  file_sha256   text NOT NULL,
  lines_read    integer NOT NULL DEFAULT 0 CHECK (lines_read >= 0),
  import_status text NOT NULL DEFAULT 'PENDING'
                CHECK (import_status IN ('PENDING', 'IN_PROGRESS', 'COMPLETE', 'FAILED')),
  imported_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS memory_episodes (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id   uuid NOT NULL REFERENCES memory_sources(id) ON DELETE CASCADE,
  line_start  integer NOT NULL CHECK (line_start >= 1),
  line_end    integer NOT NULL,
  event_hash  text NOT NULL UNIQUE,
  kind        text NOT NULL,
  summary     text NOT NULL,
  redacted    boolean NOT NULL DEFAULT false,
  occurred_at timestamptz,
  CHECK (line_end >= line_start)
);

CREATE TABLE IF NOT EXISTS memories (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  content             text NOT NULL,
  -- Types canoniques de specs/mission.md.
  memory_type         text NOT NULL
                      CHECK (memory_type IN (
                        'FACT', 'PREFERENCE', 'DECISION', 'LESSON',
                        'PROCEDURE', 'TECHNICAL_CONTEXT', 'TASK_CONTEXT'
                      )),
  status              text NOT NULL DEFAULT 'HYPOTHESIS'
                      CHECK (status IN ('HYPOTHESIS', 'VERIFIED', 'OBSOLETE')),
  source_session_id   text,
  source_reference    text,
  source_episode_id   uuid REFERENCES memory_episodes(id) ON DELETE SET NULL,
  confidence          numeric(3,2) CHECK (confidence BETWEEN 0 AND 1),
  validated_by        text,
  verification_method text,
  validated_at        timestamptz,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CHECK (
    status <> 'VERIFIED'
    OR (validated_by IS NOT NULL AND verification_method IS NOT NULL AND validated_at IS NOT NULL)
  )
);

CREATE TABLE IF NOT EXISTS memory_embeddings (
  memory_id  uuid NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
  -- Identifiant complet du modèle, révision incluse.
  model      text NOT NULL,
  embedding  vector(384) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (memory_id, model)
);

CREATE INDEX IF NOT EXISTS memory_episodes_source_id_idx
  ON memory_episodes(source_id);
CREATE INDEX IF NOT EXISTS memories_status_idx
  ON memories(status);
CREATE INDEX IF NOT EXISTS memories_memory_type_idx
  ON memories(memory_type);
CREATE INDEX IF NOT EXISTS memories_source_episode_id_idx
  ON memories(source_episode_id);
CREATE INDEX IF NOT EXISTS memory_embeddings_hnsw
  ON memory_embeddings USING hnsw (embedding vector_cosine_ops)
  WITH (m = 16, ef_construction = 64);

CREATE OR REPLACE FUNCTION uam_set_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS memories_set_updated_at ON memories;
CREATE TRIGGER memories_set_updated_at
  BEFORE UPDATE ON memories
  FOR EACH ROW EXECUTE FUNCTION uam_set_updated_at();

COMMIT;
