from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from email.message import Message
from urllib.error import HTTPError

import pytest

import analytics
import pipeline
import source_rebind
import source_urls
import transcripts
import worker_status
from activities import b2
from activities.discovery import apply_discovery_results
from activities.process import (
    _apply_word_frequency_delta,
    chunk_segments,
    format_timestamp,
    process_transcript,
)
from source_rebind import (
    SourceRebindError,
    _classify,
    _iso_date,
    apply_source_rebind,
    build_reconcile_plan,
    canonical_id_candidates,
    normalize_title,
)
from tests.fakes import ConnectionPool, FakeConn, FakePool


class PoolWithConn(FakePool):
    def __init__(self, conn, **kwargs):
        super().__init__(**kwargs)
        self.conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self.conn


def test_chunk_segments_with_words_and_fallback():
    segments = [
        {
            "start": 0.0,
            "end": 3.0,
            "words": [
                {"word": "a", "start": 0.0, "end": 1.0},
                {"word": "b", "start": 1.0, "end": 2.0},
                {"word": "c", "start": 2.0, "end": 3.0},
            ],
        },
    ]
    chunks = chunk_segments(segments, target_words=2)
    assert len(chunks) == 2
    assert [w["word"] for w in chunks[0]] == ["a", "b"]
    assert [w["word"] for w in chunks[1]] == ["c"]

    fallback = chunk_segments(
        [{"start": 10.0, "end": 14.0, "text": "one two three four"}], target_words=2
    )
    assert len(fallback) == 2
    assert [w["word"] for w in fallback[0]] == ["one", "two"]
    assert fallback[0][0]["start"] == 10.0
    assert fallback[0][1]["start"] == 11.0
    assert chunk_segments([], 2) == []
    assert format_timestamp(0) == "00:00"
    assert format_timestamp(65.9) == "01:05"


@pytest.mark.asyncio
async def test_process_transcript_inserts_chunks(monkeypatch):
    async def noop_refresh():
        return None

    monkeypatch.setattr("activities.process.refresh_word_frequencies", noop_refresh)
    conn = FakeConn()
    pool = PoolWithConn(
        conn,
        fetchrow_results=[
            {
                "video_id": "vid1",
                "episode_title": "Ep",
                "publication_date": date(2026, 1, 1),
                "source_name": "SRC",
                "site": "youtube",
                "podcast_id": "pal",
                "podcast_name": "PAL",
            }
        ],
    )
    monkeypatch.setattr("activities.process.db.get_pool", lambda: pool)
    transcript = {
        "language": "en",
        "segments": [{"start": 0, "end": 2, "text": "hello world"}],
    }

    await process_transcript("ep-1", transcript, target_words=2)

    deletes = [sql for sql, _ in conn.execute_calls if sql.strip().startswith("DELETE")]
    inserts = [
        (sql, args)
        for sql, args in conn.executemany_calls
        if "INSERT INTO transcript_chunks" in sql
    ]
    assert len(deletes) == 1
    assert len(inserts) == 1
    args = inserts[0][1][0]
    assert args[0] == "ep-1"
    assert args[2] == "hello world"
    assert args[14] == "vid1"

    stored = [
        (sql, args) for sql, args in conn.execute_calls if "INSERT INTO episode_transcripts" in sql
    ]
    assert len(stored) == 1
    _sql, stored_args = stored[0]
    assert stored_args[:5] == ("ep-1", "words-v1", "gzip", "en", 2)
    decoded = transcripts.decode_transcript(stored_args[5], language="en")
    assert [w["word"] for w in decoded["segments"][0]["words"]] == ["hello", "world"]


@pytest.mark.asyncio
async def test_word_frequency_delta_updates_only_changed_episode_words():
    conn = FakeConn()
    await _apply_word_frequency_delta(
        conn,
        old_stats={"old": (2, 3)},
        new_stats={"old": (1, 1), "new": (2, 4)},
    )
    assert len(conn.execute_calls) == 3
    for _sql, args in conn.execute_calls[:2]:
        assert args[0] == ["new", "old"]
        assert args[1] == [2, -1]
        assert args[2] == [4, -2]
    assert conn.execute_calls[2][1] == (["new", "old"],)
    assert "UPDATE word_frequencies" in conn.execute_calls[0][0]
    assert "INSERT INTO word_frequencies" in conn.execute_calls[1][0]
    assert "DELETE FROM word_frequencies" in conn.execute_calls[2][0]

    conn.execute_calls.clear()
    await _apply_word_frequency_delta(conn, {"same": (1, 1)}, {"same": (1, 1)})
    assert conn.execute_calls == []


def test_b2_disabled_and_key_helpers(monkeypatch):
    monkeypatch.setenv("B2_DISABLED", "true")
    assert b2._enabled() is False
    assert b2._key("ep-1") == "transcripts/ep-1.json"

    monkeypatch.delenv("B2_DISABLED", raising=False)
    for var in b2._REQUIRED_VARS:
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(RuntimeError):
        b2._enabled()


def test_b2_sigv4_matches_reference_vectors():
    now = datetime(2026, 12, 17, 0, 42, 31, tzinfo=UTC)
    url = "https://s3.us-west-004.backblazeb2.com/mybucket/transcripts/ep-123.json"
    expected = {
        (
            "PUT",
            b'{"hello":"world"}',
            "application/json",
        ): "AWS4-HMAC-SHA256 Credential=keyid123/20261217/us-west-004/s3/aws4_request, "
        "SignedHeaders=content-type;host;x-amz-date, "
        "Signature=dc10aaf182fe338b26feaa63e90c9ac27f095ab335760ad24e2f84f3a2e1b9c5",
        (
            "GET",
            b"",
            None,
        ): "AWS4-HMAC-SHA256 Credential=keyid123/20261217/us-west-004/s3/aws4_request, "
        "SignedHeaders=host;x-amz-date, "
        "Signature=d3a5ff6fc92d24ccb5e9e46ebd8d461be7bfe13efdc674bd3e95d976c22c8711",
        (
            "DELETE",
            b"",
            None,
        ): "AWS4-HMAC-SHA256 Credential=keyid123/20261217/us-west-004/s3/aws4_request, "
        "SignedHeaders=host;x-amz-date, "
        "Signature=7d3e85f8d028300a5bede4b7e9a19da8da8b1a25d401366e0d83baa0a8b2f8f9",
    }
    for (method, payload, content_type), authorization in expected.items():
        headers = {"Content-Type": content_type} if content_type else {}
        signed = b2._sign_request(
            method,
            url,
            headers,
            payload,
            now=now,
            access_key="keyid123",
            secret_key="appkey456",
            region="us-west-004",
        )
        assert signed["Authorization"] == authorization
        assert signed["Host"] == "s3.us-west-004.backblazeb2.com"
        assert signed["X-Amz-Date"] == "20261217T004231Z"


@pytest.mark.asyncio
async def test_b2_http_operations_and_missing_objects(monkeypatch):
    monkeypatch.delenv("B2_DISABLED", raising=False)
    monkeypatch.setenv("B2_ENDPOINT_URL", "https://s3.us-west-004.backblazeb2.com")
    monkeypatch.setenv("B2_KEY_ID", "keyid123")
    monkeypatch.setenv("B2_APP_KEY", "appkey456")
    monkeypatch.setenv("B2_BUCKET", "mybucket")

    class FakeResponse:
        status = 200

        def __init__(self, data: bytes):
            self._data = data

        def read(self) -> bytes:
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(request)
        if request.get_method() == "GET":
            return FakeResponse(b'{"segments": ["ok"]}')
        return FakeResponse(b"")

    monkeypatch.setattr(b2, "urlopen", fake_urlopen)
    await b2.upload_transcript("ep-1", {"segments": ["ok"]})
    assert calls[-1].get_method() == "PUT"
    assert (
        calls[-1].full_url
        == "https://s3.us-west-004.backblazeb2.com/mybucket/transcripts/ep-1.json"
    )
    assert calls[-1].headers["Authorization"].startswith("AWS4-HMAC-SHA256 ")
    assert calls[-1].headers["Content-type"] == "application/json"

    assert await b2.download_transcript("ep-1") == {"segments": ["ok"]}
    assert calls[-1].get_method() == "GET"

    await b2.delete_transcript("ep-1")
    assert calls[-1].get_method() == "DELETE"

    def missing(request, timeout=None):
        raise HTTPError(request.full_url, 404, "Not Found", Message(), None)

    monkeypatch.setattr(b2, "urlopen", missing)
    assert await b2.download_transcript("missing") is None
    await b2.delete_transcript("missing")


def test_source_rebind_pure_helpers():
    assert normalize_title(" Hello, WORLD & Friends! ") == "hello world and friends"
    assert "12345" in canonical_id_candidates("https://www.patreon.com/posts/slug-12345")
    assert "dQw4w9WgXcQ" in canonical_id_candidates("https://youtu.be/dQw4w9WgXcQ")
    assert canonical_id_candidates("plain-id") == {"plain-id"}
    assert canonical_id_candidates(None) == set()
    assert _iso_date(datetime(2026, 1, 2, 3)) == "2026-01-02"
    assert _iso_date(date(2026, 1, 2)) == "2026-01-02"
    assert _iso_date("2026-01-02T00:00:00") == "2026-01-02"

    assert _classify({"video_id": "", "title": "x", "duration": 100}, [], 60) == "invalid"
    assert _classify({"video_id": "v", "title": "", "duration": 100}, [], 60) == "unavailable"
    assert (
        _classify({"video_id": "v", "title": "[Private video]", "duration": 100}, [], 60)
        == "unavailable"
    )
    assert (
        _classify({"video_id": "v", "title": "Trailer", "duration": 100}, ["trailer"], 60)
        == "title_excluded"
    )
    assert _classify({"video_id": "v", "title": "Short", "duration": 10}, [], 60) == "too_short"
    assert _classify({"video_id": "v", "title": "Good", "duration": 60}, [], 60) == "eligible"


@pytest.mark.asyncio
async def test_build_reconcile_plan_matches_rebinds_orphans_and_adds(monkeypatch):
    async def fake_get_int(key, default=0):
        return 60

    monkeypatch.setattr(source_rebind.settings, "get_int", fake_get_int)
    existing = [
        {
            "id": "ep-1",
            "video_id": "12345",
            "title": "Ep One",
            "publication_date": "2026-01-01",
            "duration_seconds": None,
            "status": "failed",
            "blacklisted": False,
        },
        {
            "id": "ep-2",
            "video_id": "gone",
            "title": "Gone Episode",
            "publication_date": "2025-12-01",
            "duration_seconds": 100,
            "status": "processed",
            "blacklisted": False,
        },
    ]
    pool = FakePool(fetch_results=[existing])
    monkeypatch.setattr(source_rebind.db, "get_pool", lambda: pool)
    source = {
        "id": "src-1",
        "podcast_id": "pal",
        "name": "RSS",
        "site": "rss",
        "url": "https://old.example/feed",
        "enabled": True,
        "filters": {},
    }
    entries: list[dict] = [
        {
            "video_id": "https://www.patreon.com/posts/slug-12345",
            "title": "Ep One",
            "pub_date": "2026-01-01",
            "duration": 120,
        },
        {"video_id": "new-vid", "title": "Brand New", "pub_date": "2026-02-01", "duration": 100},
        {"video_id": "trailer-vid", "title": "Trailer", "pub_date": "2026-02-02", "duration": 100},
        {"video_id": "short-vid", "title": "Short", "pub_date": "2026-02-03", "duration": 10},
        {"video_id": "private-vid", "title": "", "pub_date": None, "duration": None},
    ]
    plan = await build_reconcile_plan(
        source,
        entries,
        current_site="rss",
        current_url="https://old.example/feed",
        candidate_site="rss",
        candidate_url="https://new.example/feed",
        candidate_name="New RSS",
        candidate_enabled=True,
        candidate_filters={"title_exclude": ["trailer"]},
    )
    assert plan["kind"] == "source_rebind"
    assert plan["entry_count"] == 5
    assert plan["matched"] == 1
    assert plan["matched_canonical"] == 1
    assert plan["metadata"]["video_id_rebound"] == 1
    assert plan["metadata"]["failed_retried"] == 1
    assert plan["metadata"]["duration_filled"] == 1
    assert plan["would_add"] == 1
    assert plan["would_orphan"] == 1
    assert plan["too_short"] == 1
    assert plan["title_excluded"] == 1
    assert plan["unavailable"] == 1
    assert plan["matches"][0]["episode_id"] == "ep-1"
    assert plan["sample_adds"][0]["video_id"] == "new-vid"


@pytest.mark.asyncio
async def test_apply_source_rebind_validates_preview(monkeypatch):
    async def run(fetchrow_results):
        conn = FakeConn(fetchrow_results=fetchrow_results)
        monkeypatch.setattr(source_rebind.db, "get_pool", lambda: ConnectionPool(conn))
        with pytest.raises(SourceRebindError) as exc:
            await apply_source_rebind("src-1", "job-1")
        return str(exc.value)

    assert "Preview job not found" in await run([None])
    assert "not a completed discovery job" in await run(
        [
            {
                "kind": "process",
                "status": "completed",
                "payload": {},
                "result": {},
            }
        ]
    )
    assert "not a source-rebind preview" in await run(
        [
            {
                "kind": "discover",
                "status": "completed",
                "payload": {},
                "result": {},
            }
        ]
    )
    assert "already been applied" in await run(
        [
            {
                "kind": "discover",
                "status": "completed",
                "payload": {"reconcile": True, "dry_run": True},
                "result": {"kind": "source_rebind", "source_id": "src-1", "applied_at": "x"},
            }
        ]
    )


@pytest.mark.asyncio
async def test_apply_discovery_results_filters_blacklists_and_orphans(monkeypatch):
    async def fake_get_int(key, default=0):
        return 60

    monkeypatch.setattr("activities.discovery.settings.get_int", fake_get_int)

    class BulkDiscoveryConn(FakeConn):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.fetch_calls = []

        async def fetch(self, sql, *args):
            self.fetch_calls.append((sql, args))
            if "INSERT INTO episodes" in sql:
                return [
                    {"id": "ep-new", "video_id": "v1"},
                    {"id": "ep-short", "video_id": "v4"},
                ]
            return []

    conn = BulkDiscoveryConn(execute_result="UPDATE 1")
    entries: list[dict] = [
        {"video_id": "v1", "title": "Good", "pub_date": "2026-01-02", "duration": 100},
        {"video_id": "v2", "title": "A Trailer", "pub_date": "2026-01-03", "duration": 100},
        {"video_id": "", "title": "No id"},
        {"video_id": "v3", "title": "[Private video]", "duration": 100},
        {"video_id": "v4", "title": "Short", "duration": 10},
    ]
    new_episodes, reactivated = await apply_discovery_results(
        "src-1",
        {"title_exclude": ["trailer"]},
        entries,
        conn=conn,
    )
    assert new_episodes == [{"episode_id": "ep-new", "video_id": "v1"}]
    assert reactivated == 1
    assert len(conn.fetch_calls) == 1
    assert "unnest" in conn.fetch_calls[0][0]
    inserted_titles = conn.fetch_calls[0][1][2]
    assert inserted_titles == ["Good", "Short"]
    assert len(conn.execute_calls) == 3  # retro-blacklist, orphan, reactivate


def test_reschedule_discovery_validation_and_scheduler(monkeypatch):
    trigger = pipeline._discovery_trigger("0 */6 * * *")
    assert trigger is not None
    with pytest.raises(ValueError):
        pipeline._discovery_trigger("not a cron")

    calls = []

    class FakeScheduler:
        def get_job(self, job_id):
            return object() if job_id == "discovery" else None

        def reschedule_job(self, job_id, trigger):
            calls.append(("reschedule", job_id))

        def add_job(self, func, trigger, id):
            calls.append(("add", id))

    monkeypatch.setattr(pipeline, "_scheduler", FakeScheduler())
    import asyncio

    applied = asyncio.run(pipeline.reschedule_discovery("invalid"))
    assert applied == pipeline.DEFAULT_DISCOVERY_CRON
    assert calls[-1] == ("reschedule", "discovery")
    calls.clear()
    applied = asyncio.run(pipeline.reschedule_discovery("0 */2 * * *"))
    assert applied == "0 */2 * * *"


@pytest.mark.asyncio
async def test_pipeline_job_enqueue_and_cancel_helpers(monkeypatch):
    async def fake_get_int(key, default=0):
        return 0

    monkeypatch.setattr(pipeline.settings, "get_int", fake_get_int)

    pool = FakePool(
        fetch_results=[
            [
                {
                    "episode_id": "ep-1",
                    "video_id": "v1",
                    "site": "youtube",
                    "source_id": "src-1",
                    "source_url": "https://youtube.com/watch?v=v1",
                }
            ],
            [{"episode_id": "ep-1"}],
        ],
        execute_result="UPDATE 1",
    )
    monkeypatch.setattr(pipeline.db, "get_pool", lambda: pool)

    queued = await pipeline.queue_episodes_for_processing(["ep-1"])
    assert queued == 1
    insert_sql, insert_args = pool.fetch_calls[1]
    assert "INSERT INTO jobs" in insert_sql
    assert "unnest" in insert_sql
    assert "ON CONFLICT DO NOTHING" in insert_sql
    assert "RETURNING episode_id" in insert_sql
    assert len(insert_args) == 6
    job_ids, episode_ids, sites, video_ids, encrypted_urls, min_duration = insert_args
    assert len(job_ids) == 1 and job_ids[0]
    assert episode_ids == ["ep-1"]
    assert sites == ["youtube"]
    assert video_ids == ["v1"]
    assert min_duration == 0
    assert encrypted_urls[0].startswith("enc:v1:")
    assert "youtube.com" not in encrypted_urls[0]
    assert (
        source_urls.decrypt_job_payload(job_ids[0], {"url": encrypted_urls[0]})["url"]
        == "https://youtube.com/watch?v=v1"
    )
    assert any("status='downloading'" in sql for sql, _ in pool.execute_calls)

    await pipeline.cancel_process_job("ep-1", "reason")
    await pipeline.cancel_jobs_for_source("src-1", "reason")
    await pipeline.cancel_jobs_for_podcast("pal", "reason")
    assert any("source_id" in args or "src-1" in args for sql, args in pool.execute_calls)
    assert pool.execute_calls[-1][1] == ("reason", "pal")


@pytest.mark.asyncio
async def test_worker_status_heartbeat_state_and_online(monkeypatch):
    pool = FakePool(
        fetch_results=[
            [
                {
                    "worker_id": "w-fresh",
                    "last_seen_at": datetime.now(UTC),
                    "state": "polling",
                    "stage": None,
                    "job_id": None,
                    "detail": None,
                    "progress": {},
                    "health": {},
                },
                {
                    "worker_id": "w-old",
                    "last_seen_at": datetime.now(UTC) - timedelta(hours=1),
                    "state": "offline",
                    "stage": None,
                    "job_id": None,
                    "detail": None,
                    "progress": {},
                    "health": {},
                },
            ]
        ]
    )
    monkeypatch.setattr(worker_status.db, "get_pool", lambda: pool)
    await worker_status.record_heartbeat("w1")
    await worker_status.record_state(
        "w1", state="working", detail="x" * 2500, progress={"p": 1}, health={"ok": True}
    )
    assert len(pool.execute_calls) == 2
    assert len(pool.execute_calls[1][1][4]) == 2000
    status = await worker_status.get_worker_status()
    assert status["connected"] is True
    assert status["workers"][0]["worker_id"] == "w-fresh"
    assert status["workers"][0]["online"] is True
    assert status["workers"][1]["online"] is False


@pytest.mark.asyncio
async def test_analytics_record_search_and_open(monkeypatch):
    monkeypatch.setattr(analytics, "reset_memory", analytics.reset_memory)
    analytics.reset_memory()

    async def fake_get(key, default=True):
        return True

    monkeypatch.setattr(analytics.pipeline_settings, "get", fake_get)
    conn = FakeConn(fetchval_results=[1, 1], execute_result="INSERT 0 1")
    monkeypatch.setattr(analytics.db, "get_pool", lambda: ConnectionPool(conn))

    ok = await analytics.record_search(
        query="  Hello   WORLD ",
        result_count=0,
        podcast_filter="pal,joe-box,pal",
        top_podcast_ids=["pal", "pal", "joe-box"],
        corrected=True,
        client_ip="203.0.113.9",
    )
    assert ok is True
    sqls = [sql for sql, _ in conn.execute_calls]
    assert any("analytics_search_daily" in sql for sql in sqls)
    assert any("analytics_query_daily" in sql for sql in sqls)
    podcast_writes = [
        (sql, args) for sql, args in conn.executemany_calls if "analytics_podcast_daily" in sql
    ]
    assert len(podcast_writes) == 1
    podcast_sql, podcast_args = podcast_writes[0]
    assert "filtered_searches" in podcast_sql and "impressions" in podcast_sql
    assert [(args[1], args[2], args[3]) for args in podcast_args] == [
        ("pal", 1, 1),
        ("joe-box", 1, 1),
    ]
    query_args = [args for sql, args in conn.execute_calls if "analytics_query_daily" in sql][0]
    assert query_args[1] == "hello world"
    assert query_args[2:5] == (1, 1, 0)  # zero_result, corrected, low_result (0 results)

    conn.execute_calls.clear()
    ok_open = await analytics.record_open(
        podcast_id="pal",
        episode_id=None,
        chunk_id=None,
        source_site="youtube",
    )
    assert ok_open is True
    sqls = [sql for sql, _ in conn.execute_calls]
    assert len(sqls) == 2
    assert all("analytics_search_daily" in s or "analytics_podcast_daily" in s for s in sqls)

    # PII-like queries are counted but not persisted as query text.
    conn.execute_calls.clear()
    conn.executemany_calls.clear()
    await analytics.record_search(
        query="email person@example.com",
        result_count=1,
        podcast_filter=None,
        top_podcast_ids=[],
        corrected=False,
        client_ip=None,
        podcast_scope="multi",
        date_range="last_week",
        group_by="episode",
    )
    assert not any("analytics_query_daily" in sql for sql, _ in conn.execute_calls)
    option_sql, option_args = conn.executemany_calls[-1]
    assert "analytics_search_option_daily" in option_sql
    assert "multi" in {value for _, _, value in option_args}
    by_dimension = {dimension: value for _, dimension, value in option_args}
    assert by_dimension == {
        "podcast_scope": "multi",
        "date_range": "last_week",
        "group_by": "episode",
    }

    # Feature events are allowlisted and stored as daily aggregates.
    conn.execute_calls.clear()
    ok_feature = await analytics.record_feature(
        feature="save",
        action="save",
        client_ip="203.0.113.9",
    )
    assert ok_feature is True
    feature_sql, feature_args = conn.execute_calls[-1]
    assert "analytics_feature_daily" in feature_sql
    assert feature_args[1:3] == ("save", "save")
    assert (
        await analytics.record_feature(
            feature="save",
            action="not_allowed",
            client_ip="203.0.113.9",
        )
        is False
    )
    assert (
        await analytics.record_feature(
            feature="notes",
            action="delete",
            client_ip="203.0.113.9",
        )
        is False
    )
    assert (
        await analytics.record_feature(
            feature="unknown",
            action="view",
            client_ip="203.0.113.9",
        )
        is False
    )


@pytest.mark.asyncio
async def test_analytics_purge_dashboard_and_disable(monkeypatch):
    async def fake_get(key, default=True):
        return False

    monkeypatch.setattr(analytics.pipeline_settings, "get", fake_get)
    assert await analytics.record_open(podcast_id="pal") is False
    assert (
        await analytics.record_search(
            query="x",
            result_count=0,
            podcast_filter=None,
            top_podcast_ids=[],
            corrected=False,
            client_ip=None,
        )
        is False
    )

    async def fake_get_int(key, default=0):
        return {
            "analytics_query_retention_days": 180,
            "analytics_aggregate_retention_days": 730,
        }.get(key, default)

    monkeypatch.setattr(analytics.pipeline_settings, "get_int", fake_get_int)
    pool = FakePool(execute_result="DELETE 2")
    monkeypatch.setattr(analytics.db, "get_pool", lambda: pool)
    purged = await analytics.purge_old_analytics()
    assert purged == {
        "analytics_query_daily": 2,
        "analytics_search_daily": 2,
        "analytics_podcast_daily": 2,
        "analytics_clip_daily": 2,
        "analytics_feature_daily": 2,
        "analytics_search_option_daily": 2,
    }
    monkeypatch.setattr(analytics, "reset_memory", lambda: None)
    all_deleted = await analytics.purge_all()
    assert all_deleted == {
        "analytics_search_daily": 2,
        "analytics_query_daily": 2,
        "analytics_podcast_daily": 2,
        "analytics_clip_daily": 2,
        "analytics_feature_daily": 2,
        "analytics_search_option_daily": 2,
    }

    today = analytics.today()
    daily_rows = [
        {
            "day": today,
            "searches": 2,
            "unique_searchers": 1,
            "zero_result_searches": 1,
            "corrected_searches": 0,
            "opens": 1,
        }
    ]
    query_rows = [
        {
            "query": "hello",
            "searches": 2,
            "zero_result_searches": 1,
            "corrected_searches": 1,
            "low_result_searches": 0,
        }
    ]
    zero_rows = [
        {
            "query": "nope",
            "searches": 1,
            "zero_result_searches": 1,
            "corrected_searches": 0,
            "low_result_searches": 0,
        }
    ]
    tuning_rows = [
        {
            "query": "hello",
            "searches": 2,
            "zero_result_searches": 1,
            "corrected_searches": 1,
            "low_result_searches": 0,
        }
    ]
    podcast_rows = [
        {
            "podcast_id": "pal",
            "display_name": "PAL",
            "enabled": True,
            "impressions": 25,
            "filtered_searches": 1,
            "opens": 0,
            "last_open": None,
        }
    ]
    clip_rows = [
        {
            "chunk_id": "c1",
            "episode_id": "e1",
            "podcast_id": "pal",
            "podcast_name": "PAL",
            "episode_title": "Ep",
            "start_formatted": "00:01",
            "text": "hello",
            "source_site": "youtube",
            "opens": 1,
            "last_opened": today,
        }
    ]
    feature_rows = [
        {
            "feature": "save",
            "action": "save",
            "events": 4,
            "unique_visitor_days": 2,
        }
    ]
    search_option_rows = [
        {
            "dimension": "podcast_scope",
            "value": "single",
            "searches": 1,
        }
    ]
    dash_pool = FakePool(
        fetch_results=[
            daily_rows,
            query_rows,
            zero_rows,
            tuning_rows,
            podcast_rows,
            clip_rows,
            feature_rows,
            search_option_rows,
        ]
    )
    monkeypatch.setattr(analytics.db, "get_pool", lambda: dash_pool)
    data = await analytics.dashboard(days=7, min_query_count=1, limit=10)
    assert data["totals"]["searches"] == 2
    assert data["totals"]["zero_result_rate"] == 0.5
    assert data["top_queries"][0]["query"] == "hello"
    assert data["top_queries"][0]["zero_result_rate"] == 0.5
    assert data["top_queries"][0]["corrected_searches"] == 1
    assert data["tuning_queries"][0]["query"] == "hello"
    assert data["tuning_queries"][0]["low_result_searches"] == 0
    assert data["review_candidates"][0]["podcast_id"] == "pal"
    assert data["top_clips"][0]["chunk_id"] == "c1"
    assert data["features"] == [
        {
            "feature": "save",
            "action": "save",
            "events": 4,
            "unique_visitor_days": 2,
        }
    ]
    assert data["search_options"] == [
        {
            "dimension": "podcast_scope",
            "value": "single",
            "searches": 1,
        }
    ]
    assert data["retention"] == {"query_days": 180, "aggregate_days": 730}
