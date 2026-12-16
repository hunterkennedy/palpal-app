-- Track more per-query tuning signals (aggregate-only, same privacy rules as
-- analytics_query_daily): corrected searches and low-result searches.

ALTER TABLE analytics_query_daily
    ADD COLUMN IF NOT EXISTS corrected_searches BIGINT NOT NULL DEFAULT 0;

ALTER TABLE analytics_query_daily
    ADD COLUMN IF NOT EXISTS low_result_searches BIGINT NOT NULL DEFAULT 0;
