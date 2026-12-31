"""Resolve the public outbound-link site for a source.

Most RSS sources have no public per-episode page, so they intentionally get no
watch link. Patreon's RSS export is different: it is fetched through the RSS
adapter (``site = 'rss'``, no cookies needed), but each item still has a public
Patreon post page. ``sources.link_site`` stores that link override separately
from the adapter site.
"""

from __future__ import annotations

import logging
from urllib.parse import urlparse

import db
import source_urls

logger = logging.getLogger(__name__)

BACKFILL_MARKER_KEY = "source_link_site_backfill_v1"
BACKFILL_MARKER_VALUE = "done"


def link_site_for_source(site: str | None, url: str | None) -> str:
    """Return the outbound link site override, or '' to use the source site."""
    if site != "rss":
        return ""
    try:
        host = (urlparse((url or "").strip()).hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return ""
    if host == "patreon.com" or host.endswith(".patreon.com"):
        return "patreon"
    return ""


def _updated_rows(result, fallback: int) -> int:
    if isinstance(result, str):
        parts = result.split()
        if parts and parts[0] == "UPDATE" and parts[-1].isdigit():
            return int(parts[-1])
    return fallback


async def backfill_source_link_sites(pool=None, *, force: bool = False) -> dict[str, int]:
    """Detect link overrides for existing sources and repair chunk site tags.

    Runs once after upgrade (guarded by a settings marker). URLs are encrypted,
    so detection has to happen in Python rather than in the SQL migration.
    """
    if pool is None:
        pool = db.get_pool()

    counts = {"sources_updated": 0, "chunks_updated": 0}
    async with pool.acquire() as conn:
        if not force:
            marker = await conn.fetchval(
                "SELECT value FROM settings WHERE key = $1", BACKFILL_MARKER_KEY
            )
            if marker == BACKFILL_MARKER_VALUE:
                return counts

        async with conn.transaction():
            rows = await conn.fetch("SELECT id::text, site, url, link_site FROM sources")
            updates: list[tuple[str, str]] = []
            for row in rows:
                try:
                    url = source_urls.decrypt_source_url(row["url"], row["id"])
                except source_urls.SourceUrlDecryptError:
                    logger.warning(
                        "Skipping link-site detection for source %s: undecryptable URL",
                        row["id"],
                    )
                    continue
                desired = link_site_for_source(row["site"], url)
                if desired != (row["link_site"] or ""):
                    updates.append((row["id"], desired))

            if updates:
                result = await conn.execute(
                    """
                    UPDATE sources s
                    SET link_site = v.link_site
                    FROM unnest($1::uuid[], $2::text[]) AS v(id, link_site)
                    WHERE s.id = v.id AND s.link_site IS DISTINCT FROM v.link_site
                    """,
                    [item[0] for item in updates],
                    [item[1] for item in updates],
                )
                counts["sources_updated"] = _updated_rows(result, len(updates))

            result = await conn.execute(
                """
                UPDATE transcript_chunks tc
                SET site = COALESCE(NULLIF(s.link_site, ''), s.site)
                FROM episodes e
                JOIN sources s ON s.id = e.source_id
                WHERE tc.episode_id = e.id
                  AND tc.site IS DISTINCT FROM COALESCE(NULLIF(s.link_site, ''), s.site)
                """
            )
            counts["chunks_updated"] = _updated_rows(result, 0)

            await conn.execute(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES ($1, $2, NOW())
                ON CONFLICT (key) DO UPDATE
                SET value = EXCLUDED.value, updated_at = NOW()
                """,
                BACKFILL_MARKER_KEY,
                BACKFILL_MARKER_VALUE,
            )

    logger.info(
        "Source link-site backfill updated %d source(s) and %d chunk(s)",
        counts["sources_updated"],
        counts["chunks_updated"],
    )
    return counts
