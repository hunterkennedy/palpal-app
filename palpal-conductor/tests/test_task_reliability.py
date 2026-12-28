import asyncio
import logging
from datetime import UTC, datetime

import httpx
import pytest

import main
import pipeline
from tests.fakes import FakePool


def client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app),
        base_url="http://test",
    )


@pytest.fixture
def auth_headers(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "admin-secret")
    return {"Authorization": "Bearer admin-secret"}


@pytest.fixture
def set_pool(monkeypatch):
    def _set(pool):
        monkeypatch.setattr(main.db, "get_pool", lambda: pool)
        return pool

    return _set


# --------------------------------------------------------------------------- #
# Background task registry and shutdown                                       #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_spawn_background_task_tracks_name_and_discards_on_completion():
    gate = asyncio.Event()

    async def work():
        await gate.wait()

    task = main.spawn_background_task(work(), name="unit-bg-task")
    assert task is not None
    assert task in main._background_tasks
    assert task.get_name() == "unit-bg-task"
    assert "unit-bg-task" in main.get_background_task_status()["names"]

    gate.set()
    await task
    await asyncio.sleep(0)

    assert task not in main._background_tasks
    assert main.get_background_task_status()["active"] == 0


@pytest.mark.asyncio
async def test_spawn_background_task_logs_unhandled_error(caplog):
    async def boom():
        raise RuntimeError("background-failure")

    with caplog.at_level(logging.ERROR):
        task = main.spawn_background_task(boom(), name="failing-bg-task")
        assert task is not None
        await asyncio.wait({task})
        await asyncio.sleep(0)

    assert task not in main._background_tasks
    assert any(
        "failing-bg-task" in rec.getMessage() and "background-failure" in rec.getMessage()
        for rec in caplog.records
    )


@pytest.mark.asyncio
async def test_shutdown_background_tasks_cancels_and_awaits():
    started = asyncio.Event()
    cancelled = False

    async def slow():
        nonlocal cancelled
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled = True
            raise

    task = main.spawn_background_task(slow(), name="slow-bg-task")
    await started.wait()

    await main.shutdown_background_tasks(timeout=1.0)

    assert task is not None and task.done()
    assert task.cancelled()
    assert cancelled
    assert task not in main._background_tasks


@pytest.mark.asyncio
async def test_shutdown_background_tasks_times_out_without_deadlock(caplog):
    started = asyncio.Event()

    async def stubborn():
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await asyncio.sleep(0.2)
            raise

    task = main.spawn_background_task(stubborn(), name="stubborn-bg-task")
    assert task is not None
    await started.wait()
    with caplog.at_level(logging.WARNING):
        await main.shutdown_background_tasks(timeout=0.01)
    assert any("stubborn-bg-task" in rec.getMessage() for rec in caplog.records)
    # Let the task finish cleanup so no pending-task warning leaks into tests.
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_discovery_trigger_uses_tracked_task(monkeypatch, auth_headers, set_pool):
    release = asyncio.Event()
    started = asyncio.Event()

    async def fake_run_discovery(**kwargs):
        started.set()
        await release.wait()
        return {"job_ids": []}

    monkeypatch.setattr(main, "run_discovery", fake_run_discovery)
    set_pool(FakePool(fetchrow_results=[{"id": 1}]))

    async with client() as c:
        res = await c.post("/admin/discover?podcast_id=pal", headers=auth_headers)
    assert res.status_code == 200
    await started.wait()

    tracked = [
        t
        for t in main._background_tasks
        if isinstance(t, asyncio.Task) and t.get_name().startswith("discovery-trigger:")
    ]
    assert len(tracked) == 1
    assert tracked[0].get_name() == "discovery-trigger:pal"
    release.set()
    await tracked[0]


# --------------------------------------------------------------------------- #
# Dispatch worker and scheduler shutdown                                      #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_stop_dispatch_worker_awaits_cancellation(monkeypatch):
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def fake_worker():
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await asyncio.sleep(0)
            cancelled.set()
            raise

    monkeypatch.setattr(pipeline, "dispatch_worker", fake_worker)
    monkeypatch.setattr(pipeline, "_dispatch_task", None)
    pipeline.start_dispatch_worker()
    task = pipeline._dispatch_task
    await started.wait()

    await pipeline.stop_dispatch_worker(timeout=1.0)

    assert cancelled.is_set()
    assert task is not None and task.done()
    assert pipeline._dispatch_task is None


@pytest.mark.asyncio
async def test_stop_scheduler_drains_pending_jobs_sync_and_async(monkeypatch):
    started = asyncio.Event()

    async def job():
        started.set()
        await asyncio.sleep(60)

    fake_task = asyncio.create_task(job())
    await started.wait()

    class FakeExecutor:
        _pending_futures = {fake_task}

    class FakeScheduler:
        running = True
        _executors = {"default": FakeExecutor()}

        def shutdown(self, wait=False):
            assert wait is False
            self.running = False

    sched = FakeScheduler()
    monkeypatch.setattr(pipeline, "_scheduler", sched)

    await pipeline.stop_scheduler(timeout=1.0)
    assert sched.running is False
    assert fake_task.done()
    assert fake_task.cancelled()


def test_stop_scheduler_works_without_await_for_sync_callers(monkeypatch):
    class FakeScheduler:
        running = True
        _executors = {}

        def __init__(self):
            self.shutdown_called = False

        def shutdown(self, wait=False):
            self.shutdown_called = True
            self.running = False

    sched = FakeScheduler()
    monkeypatch.setattr(pipeline, "_scheduler", sched)
    result = pipeline.stop_scheduler()
    assert sched.shutdown_called
    assert hasattr(result, "__await__")


def test_stop_scheduler_noops_if_not_running(monkeypatch):
    class FakeScheduler:
        running = False

    monkeypatch.setattr(pipeline, "_scheduler", FakeScheduler())
    result = pipeline.stop_scheduler()
    assert hasattr(result, "__await__")


# --------------------------------------------------------------------------- #
# Persisted auto-pause failure streak                                         #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_failure_streak_persists_and_auto_pauses_at_threshold(monkeypatch, caplog):
    monkeypatch.setattr(pipeline, "_consecutive_failures", 0)
    monkeypatch.setattr(pipeline, "_processing_paused", False)
    pool = FakePool(
        fetchrow_results=[{"status": "failed"}] * 5,
        execute_result="UPDATE 1",
    )
    monkeypatch.setattr(pipeline.db, "get_pool", lambda: pool)

    for _ in range(4):
        await pipeline._check_consecutive_failure("ep-1")
    assert pipeline._consecutive_failures == 4
    assert pipeline._processing_paused is False
    streak_values = [
        args[1] for sql, args in pool.execute_calls if args and args[0] == "consecutive_failures"
    ]
    assert streak_values == ["1", "2", "3", "4"]

    with caplog.at_level(logging.WARNING):
        await pipeline._check_consecutive_failure("ep-1")

    assert pipeline._processing_paused is True
    assert pipeline._consecutive_failures == 0
    assert any(
        "Auto-pausing processing after 5 consecutive failures" in r.getMessage()
        for r in caplog.records
    )
    assert any("processing_paused" in sql and "true" in args for sql, args in pool.execute_calls)
    assert any(
        args and args[0] == "consecutive_failures" and args[1] == "0"
        for sql, args in pool.execute_calls
    )


@pytest.mark.asyncio
async def test_failure_streak_resets_on_success_and_resume_persists_zero(monkeypatch):
    monkeypatch.setattr(pipeline, "_consecutive_failures", 3)
    monkeypatch.setattr(pipeline, "_processing_paused", False)
    pool = FakePool(
        fetchrow_results=[{"status": "processed"}],
        execute_result="UPDATE 1",
    )
    monkeypatch.setattr(pipeline.db, "get_pool", lambda: pool)

    await pipeline._check_consecutive_failure("ep-ok")
    assert pipeline._consecutive_failures == 0
    assert any(
        args and args[0] == "consecutive_failures" and args[1] == "0"
        for sql, args in pool.execute_calls
    )

    # Success with a zero streak does not need a write.
    pool.execute_calls.clear()
    await pipeline._check_consecutive_failure("ep-ok")
    assert pool.execute_calls == []

    monkeypatch.setattr(pipeline, "_consecutive_failures", 4)
    monkeypatch.setattr(pipeline, "_processing_paused", True)
    monkeypatch.setattr(pipeline, "wakeup_worker", lambda: None)
    pool.execute_calls.clear()
    await pipeline.resume_processing()
    assert pipeline._consecutive_failures == 0
    assert pipeline._processing_paused is False
    assert any("processing_paused" in sql and "false" in args for sql, args in pool.execute_calls)
    assert any(
        args and args[0] == "consecutive_failures" and args[1] == "0"
        for sql, args in pool.execute_calls
    )


@pytest.mark.asyncio
async def test_start_scheduler_reloads_persisted_pause_and_failure_streak(monkeypatch):
    class FakeScheduler:
        def __init__(self):
            self.running = False
            self.jobs = {}

        def get_job(self, job_id):
            return self.jobs.get(job_id)

        def add_job(self, func, trigger=None, id=None, **kwargs):
            self.jobs[id] = {"func": func, "trigger": trigger, **kwargs}

        def reschedule_job(self, job_id, trigger):
            self.jobs[job_id] = {"trigger": trigger}

        def start(self):
            self.running = True

        def get_jobs(self):
            return []

    pool = FakePool(
        fetch_results=[
            [
                {"key": "processing_paused", "value": "true"},
                {"key": "consecutive_failures", "value": "4"},
                {"key": "discovery_schedule", "value": "0 */3 * * *"},
            ]
        ]
    )
    monkeypatch.setattr(pipeline.db, "get_pool", lambda: pool)
    monkeypatch.setattr(pipeline, "_scheduler", FakeScheduler())
    monkeypatch.setattr(pipeline, "_processing_paused", False)
    monkeypatch.setattr(pipeline, "_consecutive_failures", 0)

    await pipeline.start_scheduler()

    assert pipeline._processing_paused is True
    assert pipeline._consecutive_failures == 4
    assert pipeline.get_scheduler_status()["consecutive_failures"] == 4


# --------------------------------------------------------------------------- #
# Persisted rechunk progress                                                  #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_rechunk_records_run_progress_for_success_failure_and_skip(
    monkeypatch,
    auth_headers,
    set_pool,
):
    episodes = [{"id": "ep-1"}, {"id": "ep-2"}, {"id": "ep-3"}]
    pool = FakePool(
        fetch_results=[episodes],
        fetchval_results=[42],
        fetchrow_results=[{"id": 99}],  # audit
        execute_result="UPDATE 1",
    )
    set_pool(pool)

    async def fake_get_int(key, default=0):
        return 25

    async def fake_download(episode_id):
        if episode_id == "ep-3":
            return None
        return {"segments": []}

    async def fake_process(episode_id, transcript, target_words=50):
        if episode_id == "ep-2":
            raise RuntimeError("chunk failed")

    monkeypatch.setattr(main.pipeline_settings, "get_int", fake_get_int)
    monkeypatch.setattr("activities.b2.download_transcript", fake_download)
    monkeypatch.setattr(main, "process_transcript", fake_process)

    async with client() as c:
        res = await c.post("/admin/episodes/rechunk?podcast_id=pal", headers=auth_headers)
    assert res.status_code == 200
    body = res.json()
    assert body == {"queued": 3, "target_words": 25, "run_id": 42}

    insert_sql, insert_args = pool.fetchval_calls[0]
    assert "INSERT INTO rechunk_runs" in insert_sql
    assert insert_args[:5] == ("running", 3, 3, 25, "pal")

    tasks = [
        t
        for t in main._background_tasks
        if isinstance(t, asyncio.Task) and t.get_name().startswith("rechunk:")
    ]
    assert len(tasks) == 3
    await asyncio.gather(*tasks)

    progress_args = [args for sql, args in pool.execute_calls if "UPDATE rechunk_runs" in sql]
    assert sorted(progress_args) == [(42, 0, 0, 1), (42, 0, 1, 0), (42, 1, 0, 0)]
    update_sql = next(sql for sql, _ in pool.execute_calls if "UPDATE rechunk_runs" in sql)
    assert "finished_at" in update_sql and "status" in update_sql


@pytest.mark.asyncio
async def test_rechunk_dry_run_skips_run_record_and_tasks(
    monkeypatch,
    auth_headers,
    set_pool,
):
    pool = FakePool(fetch_results=[[{"id": "ep-1"}, {"id": "ep-2"}]])

    async def fake_get_int(key, default=0):
        return 30

    monkeypatch.setattr(main.pipeline_settings, "get_int", fake_get_int)
    set_pool(pool)

    async with client() as c:
        res = await c.post(
            "/admin/episodes/rechunk?dry_run=true",
            headers=auth_headers,
        )
    assert res.status_code == 200
    assert res.json() == {"queued": 2, "target_words": 30, "dry_run": True}
    assert pool.fetchval_calls == []
    assert pool.execute_calls == []
    assert not [
        t
        for t in main._background_tasks
        if isinstance(t, asyncio.Task) and t.get_name().startswith("rechunk:")
    ]


@pytest.mark.asyncio
async def test_rechunk_status_endpoint_returns_latest_run(
    auth_headers,
    set_pool,
):
    started = datetime(2026, 1, 2, tzinfo=UTC)
    finished = datetime(2026, 1, 2, 0, 5, tzinfo=UTC)
    pool = FakePool(
        fetchrow_results=[
            {
                "id": 7,
                "status": "completed",
                "total": 2,
                "queued": 2,
                "completed": 2,
                "failed": 0,
                "skipped": 2,
                "target_words": 50,
                "podcast_id": "pal",
                "started_at": started,
                "finished_at": finished,
                "error": None,
            }
        ]
    )
    set_pool(pool)

    async with client() as c:
        res = await c.get("/admin/rechunk/status", headers=auth_headers)
    assert res.status_code == 200
    body = res.json()
    assert body["id"] == 7
    assert body["status"] == "completed"
    assert body["total"] == 2 and body["completed"] == 2
    assert body["started_at"] == started.isoformat()
    assert body["finished_at"] == finished.isoformat()
    assert body["run"]["id"] == 7
    assert "ORDER BY id DESC" in pool.fetchrow_calls[0][0]


@pytest.mark.asyncio
async def test_rechunk_status_endpoint_when_no_run_exists(auth_headers, set_pool):
    set_pool(FakePool(fetchrow_results=[None]))
    async with client() as c:
        res = await c.get("/admin/rechunk/status", headers=auth_headers)
    assert res.status_code == 200
    assert res.json()["status"] == "idle"
    assert res.json()["run"] is None


@pytest.mark.asyncio
async def test_recover_interrupted_rechunk_runs(monkeypatch):
    pool = FakePool(execute_result="UPDATE 2")
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    n = await main.recover_interrupted_rechunk_runs()
    assert n == 2
    sql, _ = pool.execute_calls[0]
    assert "status = 'interrupted'" in sql
    assert "WHERE status = 'running'" in sql

    monkeypatch.setattr(main.db, "get_pool", lambda: FakePool(execute_result="OK"))
    assert await main.recover_interrupted_rechunk_runs() == 0


def test_migration_054_defines_rechunk_runs_table():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1] / "migrations" / "054_rechunk_runs.sql"
    ).read_text()
    assert "CREATE TABLE IF NOT EXISTS rechunk_runs" in migration
    for column in (
        "status",
        "total",
        "queued",
        "completed",
        "failed",
        "started_at",
        "finished_at",
    ):
        assert column in migration
