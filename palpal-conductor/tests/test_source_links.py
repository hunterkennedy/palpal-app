import pytest

import source_links
import source_urls
from tests.fakes import FakePool


def test_link_site_for_source_detects_patreon_rss_only():
    assert (
        source_links.link_site_for_source("rss", "https://www.patreon.com/api/rss/u/1/feed")
        == "patreon"
    )
    assert source_links.link_site_for_source("rss", "https://patreon.com/public-rss/1") == "patreon"
    assert source_links.link_site_for_source("rss", "https://feed.patreon.com/x") == "patreon"
    assert source_links.link_site_for_source("rss", "https://feeds.example/podcast.xml") == ""
    assert source_links.link_site_for_source("rss", "https://notpatreon.com/feed") == ""
    assert (
        source_links.link_site_for_source("patreon", "https://www.patreon.com/collection/1") == ""
    )
    assert source_links.link_site_for_source("youtube", "https://youtube.com/@x") == ""
    assert source_links.link_site_for_source("rss", "not a url") == ""


@pytest.mark.asyncio
async def test_backfill_source_link_sites_updates_sources_and_chunks():
    patreon_url = "https://www.patreon.com/api/rss/u/1/feed?token=secret"
    generic_url = "https://feeds.example/podcast.xml"
    rows = [
        {
            "id": "00000000-0000-0000-0000-000000000001",
            "site": "rss",
            "url": source_urls.encrypt_source_url(
                patreon_url, "00000000-0000-0000-0000-000000000001"
            ),
            "link_site": "",
        },
        {
            "id": "00000000-0000-0000-0000-000000000002",
            "site": "rss",
            "url": source_urls.encrypt_source_url(
                generic_url, "00000000-0000-0000-0000-000000000002"
            ),
            "link_site": "",
        },
    ]
    pool = FakePool(fetch_results=[rows], fetchval_results=[None], execute_result="UPDATE 1")

    counts = await source_links.backfill_source_link_sites(pool)

    assert counts == {"sources_updated": 1, "chunks_updated": 1}
    source_update = next((sql, args) for sql, args in pool.execute_calls if "UPDATE sources" in sql)
    assert source_update[1][0] == ["00000000-0000-0000-0000-000000000001"]
    assert source_update[1][1] == ["patreon"]
    chunk_update = next(
        (sql, args) for sql, args in pool.execute_calls if "UPDATE transcript_chunks" in sql
    )
    assert "COALESCE(NULLIF(s.link_site, ''), s.site)" in chunk_update[0]
    marker_insert = next(
        (sql, args) for sql, args in pool.execute_calls if "INSERT INTO settings" in sql
    )
    assert marker_insert[1] == (
        source_links.BACKFILL_MARKER_KEY,
        source_links.BACKFILL_MARKER_VALUE,
    )


@pytest.mark.asyncio
async def test_backfill_source_link_sites_skips_after_marker():
    pool = FakePool(fetchval_results=[source_links.BACKFILL_MARKER_VALUE])
    counts = await source_links.backfill_source_link_sites(pool)
    assert counts == {"sources_updated": 0, "chunks_updated": 0}
    assert pool.fetch_calls == []
    assert pool.execute_calls == []
