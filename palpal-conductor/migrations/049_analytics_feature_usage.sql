-- Aggregate feature-usage counters. Same privacy rules as 045_search_analytics:
-- daily aggregates only, no event-level rows, no IDs, no free text.
--
-- analytics_feature_daily counts fixed (feature, action) pairs from the
-- server-side allowlist in analytics.py. unique_visitors is the maximum
-- in-memory daily unique-visitor estimate seen for that pair (HMAC with a
-- rotating daily secret, never persisted).
--
-- analytics_search_option_daily counts which search options were used, one
-- row per (day, dimension, value), with enum-only values.

CREATE TABLE IF NOT EXISTS analytics_feature_daily (
    day             DATE        NOT NULL,
    feature         TEXT        NOT NULL,
    action          TEXT        NOT NULL,
    events          BIGINT      NOT NULL DEFAULT 0,
    unique_visitors INTEGER     NOT NULL DEFAULT 0,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (day, feature, action)
);

CREATE INDEX IF NOT EXISTS idx_analytics_feature_daily_day
    ON analytics_feature_daily (day DESC);

CREATE TABLE IF NOT EXISTS analytics_search_option_daily (
    day       DATE   NOT NULL,
    dimension TEXT   NOT NULL,
    value     TEXT   NOT NULL,
    searches  BIGINT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (day, dimension, value)
);

CREATE INDEX IF NOT EXISTS idx_analytics_search_option_daily_day
    ON analytics_search_option_daily (day DESC);
