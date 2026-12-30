-- Migration 056: store compact raw transcripts in Postgres.
--
-- Raw Whisper JSON previously lived in Backblaze B2 while search chunks lived
-- in transcript_chunks. Keep only the word stream needed to re-chunk (word,
-- start, end) plus language, gzip-compressed in Postgres, so DB backups cover
-- it and no external transcript bucket/keys are needed.
--
-- Existing raw transcripts are backfilled by migrate_transcripts.py before
-- transcript keys are stripped from jobs.result.

CREATE TABLE IF NOT EXISTS episode_transcripts (
    episode_id  UUID        PRIMARY KEY REFERENCES episodes(id) ON DELETE CASCADE,
    format      TEXT        NOT NULL DEFAULT 'words-v1',
    codec       TEXT        NOT NULL DEFAULT 'gzip',
    language    TEXT        NOT NULL DEFAULT '',
    word_count  INTEGER     NOT NULL DEFAULT 0 CHECK (word_count >= 0),
    data        BYTEA       NOT NULL CHECK (octet_length(data) > 0),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
