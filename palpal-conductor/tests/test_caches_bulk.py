import asyncio
from datetime import date

import pytest

import activities.discovery as discovery
import caches
from activities.discovery import apply_discovery_results
from tests.fakes import FakePool


def test_bounded_cache_ttl_expiry_and_entry_lru_eviction():
    now = [100.0]
    cache = caches.BoundedTTLCache(
        max_entries=3,
        max_bytes=100_000,
        ttl=10.0,
        clock=lambda: now[0],
    )

    assert cache.set("a", 1) is True
    assert cache.set("b", 2) is True
    assert cache.set("c", 3) is True
    assert cache.get("a") == 1  # touch a: b is now least-recently-used
    assert cache.set("d", 4) is True

    assert cache.get("b") is None
    assert cache.get("a") == 1
    assert cache.get("c") == 3
    assert cache.get("d") == 4
    assert len(cache) == 3

    now[0] = 109.9
    assert cache.get("a") == 1
    now[0] = 110.0
    assert cache.get("a") is None
    assert cache.get("c") is None
    assert len(cache) == 0

    now2 = [0.0]
    cache2 = caches.BoundedTTLCache(max_entries=3, ttl=10.0, clock=lambda: now2[0])
    cache2.set("x", "x")
    now2[0] = 5.0
    cache2.set("y", "y")
    now2[0] = 10.0
    assert cache2.get("x") is None
    assert cache2.get("y") == "y"
    now2[0] = 15.0
    assert cache2.get("y") is None
    assert len(cache2) == 0


def test_bounded_cache_byte_budget_and_oversized_values():
    cache = caches.BoundedTTLCache(
        max_entries=10,
        max_bytes=10,
        ttl=60.0,
        size_of=len,
    )
    assert cache.set("a", "12345") is True
    assert cache.set("b", "67890") is True
    assert cache.set("c", "x") is True  # evicts a, the LRU entry
    assert cache.get("a") is None
    assert cache.get("b") == "67890"
    assert cache.get("c") == "x"
    assert cache.stats()["bytes"] == 6

    assert cache.set("big", "x" * 11) is False
    assert cache.get("big") is None
    assert cache.get("b") == "67890"
    assert cache.get("c") == "x"


def test_podcast_cache_public_api_ttl_and_bust(monkeypatch):
    now = [500.0]
    monkeypatch.setattr(caches, "PODCASTS_TTL", 5.0)
    monkeypatch.setattr(caches._podcasts_cache, "_clock", lambda: now[0])
    caches.bust_podcasts_cache()
    try:
        payload = [{"id": "pal", "display_name": "Podcast About List"}]
        assert caches.get_podcasts() is None
        caches.set_podcasts(payload)
        assert caches.get_podcasts() == payload
        now[0] = 504.0
        assert caches.get_podcasts() == payload
        now[0] = 505.0
        assert caches.get_podcasts() is None

        caches.set_podcasts(payload)
        assert caches.get_podcasts() == payload
        caches.bust_podcasts_cache()
        assert caches.get_podcasts() is None
        caches.bust_all_caches()
    finally:
        caches.bust_podcasts_cache()


@pytest.mark.asyncio
async def test_cache_get_or_load_single_flight_and_error_retry():
    cache = caches.BoundedTTLCache(max_entries=4, ttl=60.0)
    calls = 0
    gate = asyncio.Event()

    async def loader():
        nonlocal calls
        calls += 1
        await gate.wait()
        return ["value"]

    tasks = [asyncio.create_task(cache.get_or_load("k", loader)) for _ in range(5)]
    await asyncio.sleep(0.01)
    gate.set()
    results = await asyncio.gather(*tasks)
    assert calls == 1
    assert results == [["value"]] * 5
    assert cache.get("k") == ["value"]

    # Cached value avoids invoking the loader again.
    assert await cache.get_or_load("k", loader) == ["value"]
    assert calls == 1

    # A failed load is shared by current waiters and cleared for a retry.
    fail_calls = 0

    async def failing_loader():
        nonlocal fail_calls
        fail_calls += 1
        await asyncio.sleep(0)
        raise RuntimeError("boom")

    failures = await asyncio.gather(
        *(cache.get_or_load("bad", failing_loader) for _ in range(3)),
        return_exceptions=True,
    )
    assert fail_calls == 1
    assert all(isinstance(result, RuntimeError) for result in failures)

    async def ok_loader():
        return "ok"

    assert await cache.get_or_load("bad", ok_loader) == "ok"


@pytest.mark.asyncio
async def test_cache_bust_prevents_stale_inflight_repopulation():
    cache = caches.BoundedTTLCache(max_entries=4, ttl=60.0)
    started = asyncio.Event()
    release = asyncio.Event()

    async def stale_loader():
        started.set()
        await release.wait()
        return "stale"

    stale_task = asyncio.create_task(cache.get_or_load("k", stale_loader))
    await started.wait()
    cache.invalidate("k")

    fresh_calls = 0

    async def fresh_loader():
        nonlocal fresh_calls
        fresh_calls += 1
        return "fresh"

    assert await cache.get_or_load("k", fresh_loader) == "fresh"
    assert fresh_calls == 1

    release.set()
    assert await stale_task == "stale"
    assert cache.get("k") == "fresh"


@pytest.mark.asyncio
async def test_apply_discovery_results_bulk_insert_preserves_order_and_filters(monkeypatch):
    async def fake_get_int(key, default=0):
        return 60

    monkeypatch.setattr(discovery.settings, "get_int", fake_get_int)
    entries: list[dict] = [
        {"video_id": "v1", "title": "Good One", "pub_date": "2026-01-02", "duration": 100},
        {"video_id": "v2", "title": "[Private video]", "pub_date": None, "duration": 100},
        {"video_id": "v3", "title": "", "duration": 100},
        {"video_id": "v4", "title": "Trailing Trailer", "duration": 100},
        {"video_id": "v5", "title": "Short Clip", "pub_date": "2026-01-05", "duration": 10},
        {"video_id": "v1", "title": "Duplicate", "pub_date": "2026-01-06", "duration": 200},
        {"video_id": "v6", "title": "Good Two", "pub_date": "bad-date", "duration": 90},
    ]
    # RETURNING order is intentionally different from source order.
    returned = [
        {"id": "ep-6", "video_id": "v6"},
        {"id": "ep-5", "video_id": "v5"},
        {"id": "ep-1", "video_id": "v1"},
    ]
    pool = FakePool(fetch_results=[returned], execute_result="UPDATE 0")
    monkeypatch.setattr(discovery.db, "get_pool", lambda: pool)

    new_episodes, reactivated = await apply_discovery_results(
        "src-1",
        {"title_exclude": ["trailer"]},
        entries,
    )
    assert new_episodes == [
        {"episode_id": "ep-1", "video_id": "v1"},
        {"episode_id": "ep-6", "video_id": "v6"},
    ]
    assert reactivated == 0
    assert len(pool.fetch_calls) == 1
    sql, args = pool.fetch_calls[0]
    assert "unnest" in sql
    assert "ON CONFLICT (source_id, video_id) DO NOTHING" in sql
    assert "RETURNING id::text, video_id" in sql

    source_id, video_ids, titles, dates, durations, blacklisted, errors = args
    assert source_id == "src-1"
    assert video_ids == ["v1", "v5", "v6"]
    assert titles == ["Good One", "Short Clip", "Good Two"]
    assert dates == [date(2026, 1, 2), date(2026, 1, 5), None]
    assert durations == [100, 10, 90]
    assert blacklisted == [False, True, False]
    assert errors == [
        None,
        "Auto-blacklisted: duration 10s < minimum 60s",
        None,
    ]
    assert len(pool.execute_calls) == 3
    assert pool.execute_calls[0][1] == ("src-1", ["v5"])  # retro-blacklist


@pytest.mark.asyncio
async def test_apply_discovery_results_batches_inserts_and_skips_empty_batch(monkeypatch):
    async def fake_get_int(key, default=0):
        return 0

    monkeypatch.setattr(discovery.settings, "get_int", fake_get_int)
    monkeypatch.setattr(discovery, "_INSERT_BATCH_SIZE", 2)
    entries = [
        {"video_id": "v1", "title": "One", "duration": 100},
        {"video_id": "v2", "title": "Two", "duration": 100},
        {"video_id": "v3", "title": "Three", "duration": 100},
    ]
    pool = FakePool(
        fetch_results=[
            [{"id": "ep-2", "video_id": "v2"}, {"id": "ep-1", "video_id": "v1"}],
            [{"id": "ep-3", "video_id": "v3"}],
        ],
        execute_result="UPDATE 0",
    )
    monkeypatch.setattr(discovery.db, "get_pool", lambda: pool)

    new_episodes, _ = await apply_discovery_results("src-1", {}, entries)
    assert new_episodes == [
        {"episode_id": "ep-1", "video_id": "v1"},
        {"episode_id": "ep-2", "video_id": "v2"},
        {"episode_id": "ep-3", "video_id": "v3"},
    ]
    assert len(pool.fetch_calls) == 2
    assert pool.fetch_calls[0][1][1] == ["v1", "v2"]
    assert pool.fetch_calls[1][1][1] == ["v3"]

    pool.fetch_calls.clear()
    filtered_entries = [{"video_id": "p1", "title": "[Private video]"}]
    new_episodes, _ = await apply_discovery_results("src-1", {}, filtered_entries)
    assert new_episodes == []
    assert pool.fetch_calls == []  # no bulk insert query when nothing is eligible


@pytest.mark.asyncio
async def test_apply_discovery_results_counts_only_inserted_conflict_misses(monkeypatch):
    async def fake_get_int(key, default=0):
        return 60

    monkeypatch.setattr(discovery.settings, "get_int", fake_get_int)
    entries = [
        {"video_id": "existing-good", "title": "Already There", "duration": 100},
        {"video_id": "existing-short", "title": "Already Short", "duration": 10},
        {"video_id": "brand-new", "title": "Brand New", "duration": 100},
        {"video_id": "new-short", "title": "New Short", "duration": 10},
    ]
    pool = FakePool(
        fetch_results=[
            [
                {"id": "ep-new", "video_id": "brand-new"},
                {"id": "ep-short", "video_id": "new-short"},
            ]
        ],
        execute_result="UPDATE 2",
    )
    monkeypatch.setattr(discovery.db, "get_pool", lambda: pool)

    new_episodes, reactivated = await apply_discovery_results("src-1", {}, entries)
    assert new_episodes == [{"episode_id": "ep-new", "video_id": "brand-new"}]
    assert reactivated == 2
    assert len(pool.fetch_calls) == 1


@pytest.mark.asyncio
async def test_apply_discovery_results_refreshes_existing_titles_and_chunks(monkeypatch):
    async def fake_get_int(key, default=0):
        return 0

    monkeypatch.setattr(discovery.settings, "get_int", fake_get_int)
    entries = [
        {"video_id": "v1", "title": "#332 - Corrected Title", "duration": 100},
        {"video_id": "v2", "title": "#331 - Unchanged Title", "duration": 100},
    ]
    # Insert returns nothing because both episodes already exist; the title
    # sync reports one updated episode.
    pool = FakePool(fetch_results=[[]], fetchval_results=[1], execute_result="UPDATE 0")
    monkeypatch.setattr(discovery.db, "get_pool", lambda: pool)

    new_episodes, reactivated = await apply_discovery_results("src-1", {}, entries)
    assert new_episodes == []
    assert reactivated == 0
    assert len(pool.fetchval_calls) == 1
    sql, args = pool.fetchval_calls[0]
    assert "UPDATE episodes e" in sql
    assert "SET title = v.title" in sql
    assert "AND e.title IS DISTINCT FROM v.title" in sql
    assert "UPDATE transcript_chunks tc" in sql
    assert "SET episode_title = updated.title" in sql
    assert args == ("src-1", ["v1", "v2"], ["#332 - Corrected Title", "#331 - Unchanged Title"])
