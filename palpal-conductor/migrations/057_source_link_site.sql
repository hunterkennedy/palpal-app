-- Migration 057: track a source's public outbound-link site separately from
-- its adapter site. Patreon's RSS feed is fetched as site='rss' (no cookies),
-- but its episodes still have public Patreon post pages. Existing encrypted
-- source URLs are inspected by the startup backfill in source_links.py.

ALTER TABLE sources ADD COLUMN IF NOT EXISTS link_site TEXT NOT NULL DEFAULT '';
