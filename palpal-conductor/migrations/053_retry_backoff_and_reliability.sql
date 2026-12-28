-- Migration 053: retry backoff and reliability bookkeeping.
--
-- * episodes.failure_streak / next_attempt_at back off rate-limited episodes
--   instead of re-queuing them on every 5-minute dispatcher sweep.
-- * index jobs(claimed_by_worker) for the worker self-reclaim path.
-- * index worker_heartbeats(last_seen_at) for liveness/status queries.

ALTER TABLE episodes
    ADD COLUMN IF NOT EXISTS failure_streak INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS next_attempt_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_episodes_next_attempt_at
    ON episodes (next_attempt_at) WHERE status = 'discovered';

CREATE INDEX IF NOT EXISTS idx_jobs_claimed_by_worker
    ON jobs (claimed_by_worker) WHERE status = 'claimed';

CREATE INDEX IF NOT EXISTS idx_worker_heartbeats_last_seen
    ON worker_heartbeats (last_seen_at DESC);
