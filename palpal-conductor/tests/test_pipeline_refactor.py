from contextlib import asynccontextmanager

import pytest

import analytics
import handlers
import job_queue
import pipeline
import pipeline_settings
import scheduler
import source_urls
from tests.fakes import ConnectionPool, FakeConn, FakePool


class RecordingConn:
    def __init__(self, returned):
        self.returned = returned
        self.fetch_calls = []
        self.execute_calls = []
        self.transactions = 0

    async def fetch(self, sql, *args):
        self.fetch_calls.append((sql, args))
        return self.returned

    async def execute(self, sql, *args):
        self.execute_calls.append((sql, args))
        return "UPDATE 1"

    @asynccontextmanager
    async def transaction(self):
        self.transactions += 1
        yield


class RecordingPool:
    def __init__(self, conn):
        self.conn = conn
        self.acquire_calls = 0

    @asynccontextmanager
    async def acquire(self):
        self.acquire_calls += 1
        yield self.conn


def _process_rows():
    return [
        {
            "episode_id": "ep-1",
            "video_id": "v1",
            "site": "youtube",
            "source_id": "src-1",
            "source_url": "https://youtube.com/watch?v=v1",
        },
        {
            "episode_id": "ep-2",
            "video_id": "v2",
            "site": "rss",
            "source_id": "src-2",
            "source_url": "https://example.com/feed",
        },
    ]


@pytest.mark.asyncio
async def test_enqueue_process_jobs_is_atomic_and_only_updates_created(monkeypatch):
    async def fake_get_int(key, default=0):
        return 120

    monkeypatch.setattr(pipeline.settings, "get_int", fake_get_int)
    conn = RecordingConn(returned=[{"episode_id": "ep-1"}])
    pool = RecordingPool(conn)
    monkeypatch.setattr(pipeline.db, "get_pool", lambda: pool)

    created = await pipeline._enqueue_process_jobs(_process_rows())

    assert created == 1
    assert pool.acquire_calls == 1
    assert conn.transactions == 1
    assert len(conn.fetch_calls) == 1
    sql, args = conn.fetch_calls[0]
    assert "INSERT INTO jobs" in sql
    assert "unnest" in sql
    assert "ON CONFLICT DO NOTHING" in sql
    assert "RETURNING episode_id" in sql
    for key in ("episode_id", "site", "video_id", "min_duration_seconds", "url"):
        assert key in sql
    assert len(args) == 6
    job_ids, episode_ids, sites, video_ids, encrypted_urls, min_duration = args
    assert len(job_ids) == 2 and len(set(job_ids)) == 2
    assert episode_ids == ["ep-1", "ep-2"]
    assert sites == ["youtube", "rss"]
    assert video_ids == ["v1", "v2"]
    assert min_duration == 120
    for job_id, encrypted, plaintext in zip(
        job_ids,
        encrypted_urls,
        ["https://youtube.com/watch?v=v1", "https://example.com/feed"],
        strict=False,
    ):
        assert encrypted.startswith("enc:v1:")
        assert plaintext not in encrypted
        assert source_urls.decrypt_job_payload(job_id, {"url": encrypted})["url"] == plaintext
    assert len(conn.execute_calls) == 1
    update_sql, update_args = conn.execute_calls[0]
    assert "UPDATE episodes SET status='downloading'" in update_sql
    assert "ANY($1::uuid[])" in update_sql
    assert update_args == (["ep-1"],)


@pytest.mark.asyncio
async def test_enqueue_process_jobs_conflicts_are_skipped_without_status_write(monkeypatch):
    async def fake_get_int(key, default=0):
        return 0

    monkeypatch.setattr(pipeline.settings, "get_int", fake_get_int)
    conn = RecordingConn(returned=[])
    pool = RecordingPool(conn)
    monkeypatch.setattr(pipeline.db, "get_pool", lambda: pool)

    created = await pipeline._enqueue_process_jobs(_process_rows())

    assert created == 0
    assert conn.transactions == 1
    assert len(conn.fetch_calls) == 1
    assert conn.execute_calls == []

    # Empty input short-circuits without touching the database or settings.
    pool2 = RecordingPool(RecordingConn(returned=[]))
    monkeypatch.setattr(pipeline.db, "get_pool", lambda: pool2)
    assert await pipeline._enqueue_process_jobs([]) == 0
    assert pool2.acquire_calls == 0


@pytest.mark.asyncio
async def test_analytics_record_search_single_podcast_upsert_with_both_counters(monkeypatch):
    analytics.reset_memory()

    async def fake_get(key, default=True):
        return True

    monkeypatch.setattr(analytics.pipeline_settings, "get", fake_get)
    conn = FakeConn(execute_result="INSERT 0 1")
    monkeypatch.setattr(analytics.db, "get_pool", lambda: ConnectionPool(conn))

    ok = await analytics.record_search(
        query="hello",
        result_count=3,
        podcast_filter="pal,joe-box",
        top_podcast_ids=["joe-box", "third"],
        corrected=False,
        client_ip="203.0.113.9",
    )
    assert ok is True

    writes = [
        (sql, args) for sql, args in conn.executemany_calls if "analytics_podcast_daily" in sql
    ]
    assert len(writes) == 1
    sql, args = writes[0]
    assert "WHERE EXISTS (SELECT 1 FROM podcasts WHERE id = $2)" in sql
    assert "filtered_searches" in sql and "impressions" in sql
    assert "EXCLUDED.filtered_searches" in sql
    assert "EXCLUDED.impressions" in sql
    by_podcast = {row[1]: (row[2], row[3]) for row in args}
    assert by_podcast == {
        "pal": (1, 0),
        "joe-box": (1, 1),
        "third": (0, 1),
    }
    assert all(row[0] == analytics.today() for row in args)
    assert not any("analytics_podcast_daily" in sql for sql, _ in conn.execute_calls)


@pytest.mark.asyncio
async def test_pipeline_settings_caches_missing_defaults_and_invalidates(monkeypatch):
    monkeypatch.setattr(pipeline_settings, "_cache", None)
    monkeypatch.setattr(pipeline_settings, "_int_cache", None)
    monkeypatch.setattr(pipeline_settings, "_string_cache", None)
    pool = FakePool(
        fetch_results=[
            [],  # initial int load: all missing
            [{"key": "chunk_target_words", "value": "75"}],  # reload after set_int
            [],  # initial string load: missing
            [{"key": "discovery_schedule", "value": "0 */3 * * *"}],  # reload after set_string
            [],  # initial bool load: all missing -> default True
        ]
    )
    monkeypatch.setattr(pipeline_settings.db, "get_pool", lambda: pool)

    assert await pipeline_settings.get_int("min_episode_duration_seconds", default=60) == 60
    # Missing key stays cached; a different caller default is applied locally.
    assert await pipeline_settings.get_int("min_episode_duration_seconds", default=30) == 30
    assert await pipeline_settings.get_int("chunk_target_words", default=50) == 50
    assert len(pool.fetch_calls) == 1

    await pipeline_settings.set_int("chunk_target_words", 75)
    assert await pipeline_settings.get_int("chunk_target_words") == 75
    assert len(pool.fetch_calls) == 2
    assert await pipeline_settings.get_int("min_episode_duration_seconds", default=30) == 30
    assert len(pool.fetch_calls) == 2

    assert await pipeline_settings.get_string("discovery_schedule", default="") == ""
    assert (
        await pipeline_settings.get_string("discovery_schedule", default="fallback") == "fallback"
    )
    assert len(pool.fetch_calls) == 3

    await pipeline_settings.set_string("discovery_schedule", "0 */3 * * *")
    assert await pipeline_settings.get_string("discovery_schedule") == "0 */3 * * *"
    assert len(pool.fetch_calls) == 4

    assert await pipeline_settings.get("auto_download") is True
    assert await pipeline_settings.get("analytics_enabled") is True
    assert len(pool.fetch_calls) == 5
    await pipeline_settings.set("auto_download", False)
    assert await pipeline_settings.get("auto_download") is False
    assert len(pool.fetch_calls) == 5

    all_settings = await pipeline_settings.get_all()
    assert len(pool.fetch_calls) == 5
    assert all_settings["auto_download"] is False
    assert all_settings["chunk_target_words"] == 75
    assert all_settings["min_episode_duration_seconds"] == 0
    assert all_settings["discovery_schedule"] == "0 */3 * * *"


def test_pipeline_facade_reexports_and_forwards_monkeypatches(monkeypatch):
    assert pipeline.run_discovery is job_queue.run_discovery
    assert pipeline._enqueue_process_jobs is job_queue._enqueue_process_jobs
    assert pipeline.start_scheduler is scheduler.start_scheduler
    assert pipeline.handle_process_complete is handlers.handle_process_complete
    assert pipeline._create_job is job_queue._create_job

    sentinel = object()
    monkeypatch.setattr(pipeline, "_scheduler", sentinel)
    assert scheduler._scheduler is sentinel

    def fake_wakeup() -> None:
        return None

    monkeypatch.setattr(pipeline, "wakeup_worker", fake_wakeup)
    assert scheduler.wakeup_worker is fake_wakeup
