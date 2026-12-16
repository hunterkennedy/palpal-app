-- Keep stopwords in the search index so quoted phrases are actually exact.
--
-- The stock 'english' configuration drops stopwords (including words like
-- "there" and contraction pieces like "s" in "there's"). That means
-- websearch_to_tsquery('english', '"there''s multiple"') collapses to just
-- 'multipl', silently turning a phrase search into a single-word search and
-- making ts_headline unable to highlight the stopwords.
--
-- Create an English-stemming configuration that retains stopwords, and
-- normalize apostrophes before indexing/querying so contractions such as
-- "there's" and "don't" are indexed as single tokens instead of splitting into
-- a word plus a stray "s"/"t" token.

DROP TEXT SEARCH CONFIGURATION IF EXISTS palpal_search CASCADE;
DROP TEXT SEARCH DICTIONARY IF EXISTS palpal_stem;

CREATE TEXT SEARCH DICTIONARY palpal_stem (
    TEMPLATE = snowball,
    Language = english,
    StopWords = ''
);

CREATE TEXT SEARCH CONFIGURATION palpal_search (COPY = english);
ALTER TEXT SEARCH CONFIGURATION palpal_search
    ALTER MAPPING REPLACE english_stem WITH palpal_stem;

CREATE OR REPLACE FUNCTION normalize_search_text(input text)
RETURNS text
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
AS $$
    SELECT translate(input, '''’', '');
$$;

CREATE OR REPLACE FUNCTION update_chunk_search_vector()
RETURNS TRIGGER AS $$
BEGIN
    NEW.search_vector :=
        setweight(to_tsvector('palpal_search', normalize_search_text(COALESCE(NEW.text, ''))),          'A') ||
        setweight(to_tsvector('palpal_search', normalize_search_text(COALESCE(NEW.episode_title, ''))), 'B');
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trig_chunk_search_vector ON transcript_chunks;
CREATE TRIGGER trig_chunk_search_vector
    BEFORE INSERT OR UPDATE OF text, episode_title
    ON transcript_chunks
    FOR EACH ROW EXECUTE FUNCTION update_chunk_search_vector();

-- Rebuild existing vectors. Drop the GIN index first so the bulk update does
-- not pay for per-row index maintenance, then recreate it in one pass.
DROP INDEX IF EXISTS idx_chunks_search_vector;

UPDATE transcript_chunks
SET search_vector =
    setweight(to_tsvector('palpal_search', normalize_search_text(COALESCE(text, ''))),          'A') ||
    setweight(to_tsvector('palpal_search', normalize_search_text(COALESCE(episode_title, ''))), 'B');

CREATE INDEX IF NOT EXISTS idx_chunks_search_vector
    ON transcript_chunks USING GIN(search_vector);

ANALYZE transcript_chunks;

-- Keep spell-correction frequencies limited to real content words. The new
-- vectors contain stopwords too, but correct_query() already skips them via
-- the English stemmer; filter them out here so they never become correction
-- candidates for misspellings.
TRUNCATE word_frequencies;
INSERT INTO word_frequencies (word, ndoc, nentry)
SELECT word, ndoc, nentry
FROM ts_stat('SELECT search_vector FROM transcript_chunks')
WHERE to_tsvector('english', word) <> ''::tsvector;
