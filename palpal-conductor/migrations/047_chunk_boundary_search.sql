-- Index overlapping boundary windows so phrases spanning two adjacent
-- transcript chunks can still be found.
--
-- Each chunk stores the first 12 words of the following chunk in
-- `next_context`. Query matching also checks an expression GIN index over
-- (last 12 words of this chunk + next_context) when a phrase is present, and
-- filters out matches that are already fully present in the following chunk.
-- The next_context column is also used by the application highlighter to show
-- the whole phrase when it crosses a chunk boundary.

ALTER TABLE transcript_chunks
    ADD COLUMN IF NOT EXISTS next_context TEXT NOT NULL DEFAULT '';

CREATE OR REPLACE FUNCTION chunk_head_words(input text)
RETURNS text
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $$
    SELECT array_to_string(
        (regexp_split_to_array(btrim(COALESCE(input, '')), '\s+'))[1:12],
        ' '
    );
$$;

CREATE OR REPLACE FUNCTION chunk_tail_words(input text)
RETURNS text
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $$
    WITH parts AS (
        SELECT regexp_split_to_array(btrim(COALESCE(input, '')), '\s+') AS words
    )
    SELECT array_to_string(
        words[GREATEST(1, COALESCE(array_length(words, 1), 1) - 11):array_length(words, 1)],
        ' '
    )
    FROM parts;
$$;

CREATE OR REPLACE FUNCTION update_chunk_next_context(target_episode uuid, target_index integer)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    new_context text;
BEGIN
    IF target_index < 0 THEN
        RETURN;
    END IF;

    SELECT chunk_head_words(t.text) INTO new_context
    FROM transcript_chunks t
    WHERE t.episode_id = target_episode
      AND t.chunk_index = target_index + 1;

    new_context := COALESCE(new_context, '');

    UPDATE transcript_chunks
    SET next_context = new_context
    WHERE episode_id = target_episode
      AND chunk_index = target_index
      AND next_context IS DISTINCT FROM new_context;
END;
$$;

CREATE OR REPLACE FUNCTION sync_chunk_next_context()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        PERFORM update_chunk_next_context(NEW.episode_id, NEW.chunk_index - 1);
        PERFORM update_chunk_next_context(NEW.episode_id, NEW.chunk_index);
    ELSIF TG_OP = 'UPDATE' THEN
        IF OLD.episode_id IS DISTINCT FROM NEW.episode_id
           OR OLD.chunk_index IS DISTINCT FROM NEW.chunk_index THEN
            PERFORM update_chunk_next_context(OLD.episode_id, OLD.chunk_index - 1);
            PERFORM update_chunk_next_context(NEW.episode_id, NEW.chunk_index - 1);
            PERFORM update_chunk_next_context(NEW.episode_id, NEW.chunk_index);
        ELSE
            PERFORM update_chunk_next_context(NEW.episode_id, NEW.chunk_index - 1);
        END IF;
    ELSIF TG_OP = 'DELETE' THEN
        PERFORM update_chunk_next_context(OLD.episode_id, OLD.chunk_index - 1);
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trig_chunk_sync_next_context_ins_del ON transcript_chunks;
CREATE TRIGGER trig_chunk_sync_next_context_ins_del
    AFTER INSERT OR DELETE
    ON transcript_chunks
    FOR EACH ROW EXECUTE FUNCTION sync_chunk_next_context();

DROP TRIGGER IF EXISTS trig_chunk_sync_next_context_upd ON transcript_chunks;
CREATE TRIGGER trig_chunk_sync_next_context_upd
    AFTER UPDATE OF text, chunk_index, episode_id
    ON transcript_chunks
    FOR EACH ROW EXECUTE FUNCTION sync_chunk_next_context();

-- Backfill existing chunks.
WITH contexts AS (
    SELECT id,
           COALESCE(
               chunk_head_words(LEAD(text) OVER (
                   PARTITION BY episode_id ORDER BY chunk_index
               )),
               ''
           ) AS next_context
    FROM transcript_chunks
)
UPDATE transcript_chunks tc
SET next_context = contexts.next_context
FROM contexts
WHERE tc.id = contexts.id
  AND tc.next_context IS DISTINCT FROM contexts.next_context;

CREATE INDEX IF NOT EXISTS idx_chunks_edge_search_vector
    ON transcript_chunks USING GIN (
        to_tsvector(
            'palpal_search',
            normalize_search_text(
                chunk_tail_words(text) || ' ' || next_context
            )
        )
    );

ANALYZE transcript_chunks;
