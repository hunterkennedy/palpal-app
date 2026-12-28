import uuid

import pytest

import analytics
from analytics import _clean_id, _clean_ids, normalize_query
from tests.fakes import ConnectionPool, FakeConn


def test_normalize_query_rejects_pii_and_sensitive_patterns():
    assert normalize_query("email me at person@example.com") is None
    assert normalize_query("visit https://example.com/private") is None
    assert normalize_query("visit www.example.com") is None
    assert normalize_query("call 555-123-4567") is None
    assert normalize_query("account 1234567") is None


def test_normalize_query_normalizes_and_truncates():
    assert normalize_query("  Hello\x00   WORLD  ") == "hello world"
    long_query = "a" * 300
    normalized = normalize_query(long_query)
    assert normalized is not None
    assert len(normalized) == 200
    assert normalize_query("") is None


def test_clean_ids_bounds_and_deduplicates():
    assert _clean_id("  ") is None
    assert _clean_id("x" * 101) is None
    cleaned = _clean_ids(["one", "one", "two", "x" * 101, "three"])
    assert cleaned == ["one", "two", "three"]


@pytest.fixture
def analytics_enabled(monkeypatch):
    async def fake_get(key, default=True):
        return True

    monkeypatch.setattr(analytics.pipeline_settings, "get", fake_get)
    analytics.reset_memory()
    yield
    analytics.reset_memory()


def test_in_memory_visitor_sets_are_bounded(monkeypatch):
    analytics.reset_memory()
    monkeypatch.setattr(analytics, "MAX_VISITORS", 2)
    assert analytics._note_visitor("203.0.113.1") == 1
    assert analytics._note_visitor("203.0.113.2") == 2
    assert analytics._note_visitor("203.0.113.3") == 2
    assert analytics._note_visitor("203.0.113.1") == 2
    assert len(analytics._visitors) == 2

    analytics.reset_memory()
    monkeypatch.setattr(analytics, "MAX_FEATURE_VISITORS", 2)
    assert analytics._note_feature_visitor("search", "clear", "203.0.113.1") == 1
    assert analytics._note_feature_visitor("search", "clear", "203.0.113.2") == 2
    assert analytics._note_feature_visitor("search", "clear", "203.0.113.3") == 2
    assert len(analytics._feature_visitors[("search", "clear")]) == 2

    analytics.reset_memory()
    monkeypatch.setattr(analytics, "MAX_FEATURE_BUCKETS", 1)
    assert analytics._note_feature_visitor("search", "clear", "203.0.113.1") == 1
    assert analytics._note_feature_visitor("page", "view", "203.0.113.2") == 0
    assert len(analytics._feature_visitors) == 1


@pytest.mark.asyncio
async def test_query_daily_insert_is_capped_per_day(monkeypatch, analytics_enabled):
    monkeypatch.setattr(analytics, "MAX_QUERIES_PER_DAY", 5)
    conn = FakeConn(execute_result="INSERT 0 1")
    monkeypatch.setattr(analytics.db, "get_pool", lambda: ConnectionPool(conn))
    ok = await analytics.record_search(
        query="hello",
        result_count=1,
        podcast_filter=None,
        top_podcast_ids=[],
        corrected=False,
        client_ip=None,
    )
    assert ok is True
    query_sql, query_args = next(
        (sql, args) for sql, args in conn.execute_calls if "analytics_query_daily" in sql
    )
    assert "COUNT(*)" in query_sql
    assert "< $6::bigint" in query_sql
    assert "ON CONFLICT (day, query) DO UPDATE" in query_sql
    assert query_args[1] == "hello"
    assert query_args[5] == 5
    # The aggregate daily search row is still written unconditionally.
    assert any("analytics_search_daily" in sql for sql, _ in conn.execute_calls)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chunk_row", "episode_id", "podcast_id", "source_site"),
    [
        (None, None, "pal", "youtube"),
        (
            {
                "episode_id": "00000000-0000-0000-0000-0000000000e1",
                "podcast_id": "pal",
                "site": "youtube",
            },
            "00000000-0000-0000-0000-0000000000e2",
            "pal",
            "youtube",
        ),
        (
            {
                "episode_id": "00000000-0000-0000-0000-0000000000e1",
                "podcast_id": "other",
                "site": "youtube",
            },
            "00000000-0000-0000-0000-0000000000e1",
            "pal",
            "youtube",
        ),
        (
            {
                "episode_id": "00000000-0000-0000-0000-0000000000e1",
                "podcast_id": "pal",
                "site": "rss",
            },
            "00000000-0000-0000-0000-0000000000e1",
            "pal",
            "youtube",
        ),
    ],
)
async def test_record_open_rejects_missing_or_mismatched_chunk(
    monkeypatch,
    analytics_enabled,
    chunk_row,
    episode_id,
    podcast_id,
    source_site,
):
    conn = FakeConn(fetchval_results=[1], fetchrow_results=[chunk_row])
    monkeypatch.setattr(analytics.db, "get_pool", lambda: ConnectionPool(conn))
    ok = await analytics.record_open(
        podcast_id=podcast_id,
        episode_id=uuid.UUID(episode_id) if episode_id else None,
        chunk_id=uuid.UUID("00000000-0000-0000-0000-0000000000e1"),
        source_site=source_site,
    )
    assert ok is False
    assert conn.execute_calls == []


@pytest.mark.asyncio
async def test_record_open_validates_chunk_and_uses_verified_values(monkeypatch, analytics_enabled):
    episode_id = "00000000-0000-0000-0000-0000000000e1"
    chunk_id = "00000000-0000-0000-0000-0000000000c1"
    conn = FakeConn(
        fetchval_results=[1],
        fetchrow_results=[{"episode_id": episode_id, "podcast_id": "pal", "site": "youtube"}],
        execute_result="INSERT 0 1",
    )
    monkeypatch.setattr(analytics.db, "get_pool", lambda: ConnectionPool(conn))
    ok = await analytics.record_open(
        podcast_id="pal",
        episode_id=uuid.UUID(episode_id.upper()),
        chunk_id=uuid.UUID(chunk_id.upper()),
        source_site=None,
    )
    assert ok is True
    clip_sql, clip_args = next(
        (sql, args) for sql, args in conn.execute_calls if "analytics_clip_daily" in sql
    )
    assert "INSERT INTO analytics_clip_daily" in clip_sql
    assert clip_args[1] == uuid.UUID(chunk_id)
    assert clip_args[2] == episode_id
    assert clip_args[3] == "pal"
    assert clip_args[4] == "youtube"

    conn.execute_calls.clear()
    assert (
        await analytics.record_open(
            podcast_id="pal",
            chunk_id=uuid.UUID(chunk_id),
            source_site="not-a-site",
        )
        is False
    )
    assert conn.execute_calls == []
