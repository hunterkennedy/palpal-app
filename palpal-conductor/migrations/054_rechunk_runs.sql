-- Migration 054: persisted background rechunk run progress.
--
-- rechunk_all_episodes fans out one background task per processed episode.
-- Each invocation records a run row so progress survives conductor restarts
-- and the admin console can poll /admin/rechunk/status.

CREATE TABLE IF NOT EXISTS rechunk_runs (
    id           BIGSERIAL PRIMARY KEY,
    status       TEXT NOT NULL DEFAULT 'running',
    total        INTEGER NOT NULL DEFAULT 0,
    queued       INTEGER NOT NULL DEFAULT 0,
    completed    INTEGER NOT NULL DEFAULT 0,
    failed       INTEGER NOT NULL DEFAULT 0,
    skipped      INTEGER NOT NULL DEFAULT 0,
    target_words INTEGER,
    podcast_id   TEXT,
    started_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at  TIMESTAMPTZ,
    error        TEXT
);

CREATE INDEX IF NOT EXISTS idx_rechunk_runs_started_at
    ON rechunk_runs (started_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_rechunk_runs_running
    ON rechunk_runs (id) WHERE status = 'running';
