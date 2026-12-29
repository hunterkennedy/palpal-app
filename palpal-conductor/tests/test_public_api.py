import asyncio
import json
from datetime import date, datetime, timezone

import pytest

import caches
import main
from routers import public as public_router
from tests.fakes import FakePool

CHUNK_ID = "00000000-0000-0000-0000-0000000000e2"


def client():
    import httpx

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app),
        base_url="http://test",
    )


def chunk_row(**overrides):
    row = {
        "id": "chunk-1",
        "episode_id": "episode-1",
        "chunk_index": 2,
        "text": "hello world",
        "start_time": 10.0,
        "end_time": 20.0,
        "duration": 10.0,
        "start_formatted": "00:10",
        "start_minutes": 0.166,
        "word_count": 2,
        "podcast_id": "pal",
        "podcast_name": "Podcast About List",
        "source_name": "PALYoutubePlaylist",
        "site": "youtube",
        "episode_title": "Episode 1",
        "video_id": "vid123",
        "publication_date": date(2026, 1, 2),
        "rank": 0.5,
        "text_highlighted": "<mark>hello</mark> world",
        "title_highlighted": None,
    }
    row.update(overrides)
    return row


@pytest.mark.asyncio
async def test_search_success_passes_filters_and_returns_results(monkeypatch):
    seen = {}

    async def fake_correct(pool, q):
        return None

    monkeypatch.setattr(main, "correct_query", fake_correct)
    pool = FakePool(
        fetch_results=[[chunk_row()]],
        fetchrow_results=[{"count": 1}],
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)

    original_fetch = pool.fetch

    async def capture_fetch(sql, *args):
        seen["args"] = args
        seen["sql"] = sql
        return await original_fetch(sql, *args)

    monkeypatch.setattr(pool, "fetch", capture_fetch)

    async with client() as c:
        res = await c.get(
            "/search",
            params={
                "q": "hello",
                "podcast_id": "pal",
                "page": 2,
                "page_size": 5,
                "date_from": "2026-01-01",
                "date_to": "2026-12-31",
            },
        )
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 1
    assert data["page"] == 2
    assert data["page_size"] == 5
    assert data["relaxed"] is False
    assert data["results"][0]["id"] == "chunk-1"
    assert data["results"][0]["text_highlighted"].startswith("<mark>")
    assert data["corrected_query"] is None
    # search_q, podcast_id, page_size, offset, date_from, date_to, tsquery
    assert seen["args"][0] == "hello"
    assert seen["args"][1] == "pal"
    assert seen["args"][2] == 5
    assert seen["args"][3] == 5
    assert seen["args"][4] == date(2026, 1, 1)
    assert seen["args"][5] == date(2026, 12, 31)
    assert seen["args"][6] == "'hello'"
    assert "to_tsquery('simple'" in seen["sql"]
    assert "ANY(string_to_array($2, ','))" in seen["sql"]
    assert "tc.next_context" in seen["sql"]
    assert "LIMIT $3 OFFSET $4" in seen["sql"]
    assert "LIMIT 10001" in pool.fetchrow_calls[0][0]


@pytest.mark.asyncio
async def test_search_corrects_only_when_original_has_no_results(monkeypatch):
    calls = {"correct": 0}

    async def fake_correct(pool, q):
        calls["correct"] += 1
        return "hello world"

    monkeypatch.setattr(main, "correct_query", fake_correct)
    pool = FakePool(
        fetch_results=[[], [chunk_row(text="hello world")]],
        fetchrow_results=[{"count": 0}, {"count": 1}],
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        res = await c.get("/search?q=helo")
    assert res.status_code == 200
    body = res.json()
    assert body["corrected_query"] == "hello world"
    assert body["relaxed"] is False
    assert body["total"] == 1
    assert calls["correct"] == 1

    # When the original query has results, spell correction isn't triggered.
    calls["correct"] = 0
    pool2 = FakePool(
        fetch_results=[[chunk_row()]],
        fetchrow_results=[{"count": 1}],
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool2)
    async with client() as c:
        res2 = await c.get("/search?q=hello")
    assert res2.json()["corrected_query"] is None
    assert calls["correct"] == 0


@pytest.mark.asyncio
async def test_search_relaxed_fallback_uses_prefix_terms(monkeypatch):
    seen = {}

    async def fake_correct(pool, q):
        return None

    monkeypatch.setattr(main, "correct_query", fake_correct)
    pool = FakePool(
        fetch_results=[[], [chunk_row(text="marshmallow")]],
        fetchrow_results=[{"count": 0}, {"count": 1}],
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)

    original_fetch = pool.fetch

    async def capture_fetch(sql, *args):
        seen["sql"] = sql
        seen["args"] = args
        return await original_fetch(sql, *args)

    monkeypatch.setattr(pool, "fetch", capture_fetch)

    async with client() as c:
        res = await c.get("/search?q=marshm")
    assert res.status_code == 200
    body = res.json()
    assert body["relaxed"] is True
    assert body["corrected_query"] is None
    assert body["total"] == 1
    assert ":*" in seen["args"][6]
    assert body["results"][0]["text_highlighted"] == "<mark>marshmallow</mark>"


def test_correctable_words_and_replacement_preserve_syntax():
    assert main._correctable_words('"there\'s multiple" eating -poop OR smores') == [
        "eating",
        "smores",
    ]
    corrected = main._apply_query_corrections(
        '"helo wrld" -helo helo OR wrld',
        {"helo": "hello", "wrld": "world"},
    )
    assert corrected == '"helo wrld" -helo hello OR world'


@pytest.mark.asyncio
async def test_search_uses_phrase_highlighter_and_boundary_edge_plan(monkeypatch):
    seen = {}

    async def fake_correct(pool, q):
        return None

    monkeypatch.setattr(main, "correct_query", fake_correct)
    pool = FakePool(
        fetch_results=[
            [
                chunk_row(
                    text="There's multiple things",
                    text_highlighted="ignored",
                )
            ]
        ],
        fetchrow_results=[{"count": 1}],
        fetchval_results=[10],  # phrase is selective enough to check boundaries
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)

    original_fetch = pool.fetch

    async def capture_fetch(sql, *args):
        seen["sql"] = sql
        seen["args"] = args
        return await original_fetch(sql, *args)

    monkeypatch.setattr(pool, "fetch", capture_fetch)

    async with client() as c:
        res = await c.get("/search", params={"q": '"there\'s multiple"'})
    assert res.status_code == 200
    body = res.json()
    assert body["results"][0]["text_highlighted"] == "<mark>There's multiple</mark> things"
    assert "'there' <-> 'multipl'" in seen["args"][6]
    assert "'there' <-> 'is' <-> 'multipl'" in seen["args"][6]
    assert "palpal_search" in seen["sql"]
    assert "edge_matches" in seen["sql"]
    assert "next_context" in seen["sql"]
    assert "ts_rank(" in seen["sql"]
    assert "ts_rank_cd(" not in seen["sql"]


def test_format_search_rows_extends_text_for_boundary_phrase():
    from search_utils import parse_query

    plan = parse_query('"Blue Peanut Yeah"')
    rows = [
        chunk_row(
            text="This is Big Blue Peanut.",
            next_context="Yeah. He is cute.",
            episode_title="Title",
        )
    ]
    results = main._format_search_rows(rows, plan.highlight)
    assert results[0].text == "This is Big Blue Peanut. Yeah. He is cute."
    assert results[0].text_highlighted is not None
    assert "<mark>Blue Peanut. Yeah</mark>" in results[0].text_highlighted
    assert results[0].title_highlighted == "Title"


@pytest.mark.asyncio
async def test_chunks_returns_context_window_and_flags(monkeypatch):
    rows = [
        chunk_row(chunk_index=1, id="c1", max_index=5),
        chunk_row(chunk_index=2, id="c2", max_index=5),
        chunk_row(chunk_index=3, id="c3", max_index=5),
    ]
    pool = FakePool(fetch_results=[rows])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        res = await c.get(f"/chunks?chunk_id={CHUNK_ID}&radius=1")
    assert res.status_code == 200
    body = res.json()
    assert [c["id"] for c in body["chunks"]] == ["c1", "c2", "c3"]
    assert body["has_more_before"] is True
    assert body["has_more_after"] is True
    assert pool.fetch_calls[0][1] == (CHUNK_ID, 1)


@pytest.mark.asyncio
async def test_chunks_returns_404_when_not_found(monkeypatch):
    monkeypatch.setattr(main.db, "get_pool", lambda: FakePool(fetch_results=[[]]))
    async with client() as c:
        res = await c.get("/chunks?chunk_id=00000000-0000-0000-0000-0000000000ff&radius=2")
    assert res.status_code == 404


@pytest.mark.asyncio
async def test_podcasts_lists_and_caches_public_config(monkeypatch):
    caches.bust_podcasts_cache()
    rows = [
        {
            "id": "pal",
            "display_name": "Podcast About List",
            "image": "https://img.example/icon.jpg",
            "has_icon": True,
            "social_sections": [{"title": "Links", "links": []}],
            "display_order": 1,
        }
    ]
    pool = FakePool(fetch_results=[rows])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    try:
        async with client() as c:
            first = await c.get("/podcasts")
            second = await c.get("/podcasts")
        assert first.status_code == 200
        assert first.json()[0]["id"] == "pal"
        assert first.json()[0]["has_icon"] is True
        assert second.status_code == 200
        assert len(pool.fetch_calls) == 1  # second served from cache
    finally:
        caches.bust_podcasts_cache()


@pytest.mark.asyncio
async def test_podcasts_cache_bust_during_inflight_load_does_not_store_stale(monkeypatch):
    caches.bust_podcasts_cache()
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    def podcast(pid):
        return {
            "id": pid,
            "display_name": pid,
            "image": "",
            "has_icon": False,
            "social_sections": [],
            "display_order": 1,
        }

    async def fake_fetch():
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await release.wait()
            return [podcast("stale")]
        return [podcast("fresh")]

    monkeypatch.setattr(public_router, "_fetch_podcasts", fake_fetch)
    try:
        async with client() as c:
            stale_request = asyncio.create_task(c.get("/podcasts"))
            await started.wait()
            caches.bust_podcasts_cache()
            release.set()
            stale_response = await stale_request
            assert stale_response.status_code == 200
            assert stale_response.json()[0]["id"] == "stale"

            fresh_response = await c.get("/podcasts")
            assert fresh_response.status_code == 200
            assert fresh_response.json()[0]["id"] == "fresh"
        assert calls == 2
        cached = caches.get_podcasts()
        assert cached[0]["id"] == "fresh"
    finally:
        caches.bust_podcasts_cache()


@pytest.mark.asyncio
async def test_podcast_image_serves_safe_types_and_rejects_unsafe(monkeypatch):
    png = b"\x89PNG\r\n\x1a\nfake"
    pool = FakePool(
        fetchrow_results=[
            {"icon": png, "icon_content_type": "image/png; charset=binary"},
            {"icon": b"<svg>", "icon_content_type": "image/svg+xml"},
            None,
        ]
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        ok = await c.get("/podcasts/pal/image")
        svg = await c.get("/podcasts/pal/image")
        missing = await c.get("/podcasts/pal/image")
    assert ok.status_code == 200
    assert ok.content == png
    assert ok.headers["content-type"].startswith("image/png")
    assert ok.headers["x-content-type-options"] == "nosniff"
    assert svg.status_code == 404
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_episode_exists_check(monkeypatch):
    pool = FakePool(fetchrow_results=[{"?column?": 1}, None])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        found = await c.get("/episodes/check", params={"video_id": "vid1"})
        missing = await c.get("/episodes/check", params={"video_id": "vid2"})
    assert found.json() == {"exists": True}
    assert missing.json() == {"exists": False}


@pytest.mark.asyncio
async def test_public_episodes_catalog_is_not_exposed():
    async with client() as c:
        res = await c.get("/episodes", params={"page": 1, "page_size": 50})
    assert res.status_code == 404


@pytest.mark.asyncio
async def test_admin_episodes_catalog_pagination_bounds_and_shape(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "admin-secret")
    headers = {"Authorization": "Bearer admin-secret"}
    episode_row = {
        "id": "e1",
        "video_id": "v1",
        "title": "Episode 1",
        "publication_date": date(2026, 1, 1),
        "status": "processed",
        "error_message": None,
        "blacklisted": False,
        "podcast_id": "pal",
        "podcast_name": "PAL",
        "source_name": "SRC",
        "site": "youtube",
        "duration_seconds": 100.0,
        "created_at": None,
        "updated_at": None,
        "active_job_id": None,
        "active_job_status": None,
        "active_job_worker": None,
        "active_job_claimed_at": None,
        "active_job_created_at": None,
        "active_job_progress": None,
        "active_job_attempts": None,
        "active_job_priority": None,
    }
    pool = FakePool(
        fetch_results=[[episode_row], [{"status": "processed", "n": 1, "bl": 0}]],
        fetchrow_results=[{"count": 1}],
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        ok = await c.get(
            "/admin/episodes",
            params={"page": 2, "page_size": 5},
            headers=headers,
        )
        bad_page = await c.get(
            "/admin/episodes",
            params={"page": 0},
            headers=headers,
        )
        too_big = await c.get(
            "/admin/episodes",
            params={"page_size": 201},
            headers=headers,
        )
        too_small = await c.get(
            "/admin/episodes",
            params={"page_size": 0},
            headers=headers,
        )
    assert ok.status_code == 200
    body = ok.json()
    assert set(body) == {"episodes", "total", "page", "page_size", "counts"}
    assert body["page"] == 2
    assert body["page_size"] == 5
    assert body["total"] == 1
    assert body["episodes"][0]["id"] == "e1"
    assert bad_page.status_code == 422
    assert too_big.status_code == 422
    assert too_small.status_code == 422
    # The limited query received LIMIT 5 OFFSET 5 as the last two bind args.
    rows_sql, rows_args = pool.fetch_calls[0]
    assert rows_args[-2:] == (5, 5)
    assert "LIMIT" in rows_sql and "OFFSET" in rows_sql


@pytest.mark.asyncio
async def test_search_placeholders_get_and_admin_update(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "admin-secret")
    main._placeholders_cache = None
    pool = FakePool(
        fetchrow_results=[{"value": json.dumps(["first", "second"])}],
        execute_result="INSERT 0 1",
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    try:
        async with client() as c:
            get_res = await c.get("/search-placeholders")
            put_res = await c.put(
                "/admin/search-placeholders",
                json=["new one", " ", "new two"],
                headers={"Authorization": "Bearer admin-secret"},
            )
            cached = await c.get("/search-placeholders")
        assert get_res.json() == ["first", "second"]
        assert put_res.json() == ["new one", "new two"]
        assert cached.json() == ["new one", "new two"]
        assert len(pool.execute_calls) == 1
        assert pool.execute_calls[0][1][0] == json.dumps(["new one", "new two"])
    finally:
        main._placeholders_cache = None


@pytest.mark.asyncio
async def test_whats_new_list_create_and_delete(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "admin-secret")
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    rows = [{"id": 1, "content": "hello", "posted_at": now}]
    pool = FakePool(fetch_results=[rows, rows], execute_result="INSERT 0 1")
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    headers = {"Authorization": "Bearer admin-secret"}
    async with client() as c:
        listed = await c.get("/whats-new")
        created = await c.post(
            "/admin/whats-new",
            json={"content": "  new entry  "},
            headers=headers,
        )
        blank = await c.post(
            "/admin/whats-new",
            json={"content": "   "},
            headers=headers,
        )
    assert listed.status_code == 200
    assert listed.json()[0]["content"] == "hello"
    assert listed.json()[0]["posted_at"].startswith("2026-01-02T03:04:05")
    assert created.status_code == 200
    assert pool.execute_calls[0][1] == ("new entry",)
    assert blank.status_code == 422

    missing_pool = FakePool(execute_result="DELETE 0")
    monkeypatch.setattr(main.db, "get_pool", lambda: missing_pool)
    async with client() as c:
        missing = await c.delete("/admin/whats-new/99", headers=headers)
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_analytics_search_and_open_ingestion(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "admin-secret")
    captured = []

    async def fake_record_search(**kwargs):
        captured.append(("search", kwargs))
        return True

    async def fake_record_open(**kwargs):
        captured.append(("open", kwargs))
        return True

    async def fake_record_feature(**kwargs):
        captured.append(("feature", kwargs))
        return True

    monkeypatch.setattr(main.analytics, "record_search", fake_record_search)
    monkeypatch.setattr(main.analytics, "record_open", fake_record_open)
    monkeypatch.setattr(main.analytics, "record_feature", fake_record_feature)
    headers = {
        "Authorization": "Bearer admin-secret",
        "X-Forwarded-For": "1.2.3.4, 203.0.113.9",
    }
    async with client() as c:
        search_res = await c.post(
            "/analytics/search",
            json={
                "query": "hello",
                "result_count": 3,
                "podcast_filter": "pal,joe-box",
                "top_podcast_ids": ["pal"],
                "corrected": True,
                "podcast_scope": "multi",
                "date_range": "last_month",
                "group_by": "podcast",
            },
            headers=headers,
        )
        open_res = await c.post(
            "/analytics/open",
            json={
                "podcast_id": "pal",
                "episode_id": "00000000-0000-0000-0000-000000000001",
                "chunk_id": "00000000-0000-0000-0000-000000000002",
                "source_site": "youtube",
            },
            headers=headers,
        )
    assert search_res.status_code == 204
    assert open_res.status_code == 204
    assert captured[0][0] == "search"
    assert captured[0][1]["query"] == "hello"
    assert captured[0][1]["result_count"] == 3
    assert captured[0][1]["podcast_filter"] == "pal,joe-box"
    assert captured[0][1]["client_ip"] == "203.0.113.9"
    assert captured[1][0] == "open"
    assert captured[1][1]["podcast_id"] == "pal"
    assert captured[0][1]["podcast_scope"] == "multi"
    assert captured[0][1]["date_range"] == "last_month"
    assert captured[0][1]["group_by"] == "podcast"

    async with client() as c:
        feature_res = await c.post(
            "/analytics/feature",
            json={"feature": "filters", "action": "applied"},
            headers=headers,
        )
        invalid_res = await c.post(
            "/analytics/feature",
            json={"feature": "filters", "action": "free text"},
            headers=headers,
        )
    assert feature_res.status_code == 204
    assert invalid_res.status_code == 400
    assert captured[2][0] == "feature"
    assert captured[2][1]["feature"] == "filters"
    assert captured[2][1]["action"] == "applied"
    assert str(captured[1][1]["chunk_id"]) == "00000000-0000-0000-0000-000000000002"
