"""Worker endpoint body limits, validation, redaction and off-loop work."""

import json
import threading
from typing import Any

import httpx
import pytest
from fastapi import HTTPException

import main
import source_urls
import worker_status
from routers import worker as worker_router
from tests.fakes import FakePool

JOB_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
SECRET_URL = "https://feeds.example/private/token123?token=supersecret"


def client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app),
        base_url="http://test",
    )


@pytest.fixture
def worker_headers(monkeypatch):
    monkeypatch.setenv("BLURB_API_KEY", "worker-secret")
    return {"X-API-Key": "worker-secret", "X-Worker-ID": "worker-1"}


@pytest.mark.asyncio
async def test_worker_complete_streaming_cap_rejects_chunked_body(monkeypatch, worker_headers):
    monkeypatch.setattr(main, "MAX_WORKER_COMPLETE_BYTES", 16)
    pool = FakePool(fetchrow_results=[{"kind": "discover", "payload": {}}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)

    async def chunks():
        yield b'{"entries": ['
        yield b"0, 0, 0, 0, 0, 0, 0, 0, 0, 0"
        yield b"]}"

    async with client() as c:
        res = await c.post(
            f"/worker/jobs/{JOB_ID}/complete",
            content=chunks(),
            headers={**worker_headers, "Content-Type": "application/json"},
        )
    assert res.status_code == 413
    assert pool.fetchrow_calls == []


@pytest.mark.asyncio
async def test_read_limited_body_ignores_lying_content_length_and_stops_streaming():
    consumed = 0

    class FakeRequest:
        headers = {"content-length": "1"}

        async def stream(self):
            nonlocal consumed
            for _ in range(5):
                consumed += 1
                yield b"0123456789"

    lying_request: Any = FakeRequest()
    with pytest.raises(HTTPException) as exc_info:
        await worker_router._read_limited_body(lying_request, 15)
    assert exc_info.value.status_code == 413
    assert consumed == 2  # stopped as soon as the cap was exceeded, not EOF

    class EarlyRejectRequest:
        headers = {"content-length": "999"}

        async def stream(self):
            raise AssertionError("stream must not be consumed after oversized header")

    early_request: Any = EarlyRejectRequest()
    with pytest.raises(HTTPException) as exc_info:
        await worker_router._read_limited_body(early_request, 15)
    assert exc_info.value.status_code == 413


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("fail", {"error": "x" * 200}),
        ("progress", {"stage": "downloading", "detail": "x" * 200}),
    ],
)
async def test_worker_small_endpoints_enforce_body_cap(monkeypatch, worker_headers, path, payload):
    monkeypatch.setattr(main, "MAX_WORKER_SMALL_BODY_BYTES", 64)

    async def chunks():
        yield json.dumps(payload).encode("utf-8")

    async with client() as c:
        res = await c.post(
            f"/worker/jobs/{JOB_ID}/{path}",
            content=chunks(),
            headers={"X-API-Key": "worker-secret", "Content-Type": "application/json"},
        )
    assert res.status_code == 413


@pytest.mark.asyncio
async def test_worker_heartbeat_enforces_body_cap(monkeypatch):
    monkeypatch.setenv("BLURB_API_KEY", "worker-secret")
    monkeypatch.setattr(main, "MAX_WORKER_SMALL_BODY_BYTES", 32)

    async def chunks():
        yield json.dumps({"state": "x" * 100}).encode("utf-8")

    async with client() as c:
        res = await c.post(
            "/worker/heartbeat",
            content=chunks(),
            headers={"X-API-Key": "worker-secret", "Content-Type": "application/json"},
        )
    assert res.status_code == 413


@pytest.mark.asyncio
async def test_worker_progress_redacts_and_bounds_stage_detail_and_event(
    monkeypatch, worker_headers
):
    pool = FakePool(fetchrow_results=[{"kind": "process", "episode_id": None}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    long_detail = f"{SECRET_URL} " + "d" * 1000
    body = {
        "stage": f"downloading {SECRET_URL}",
        "detail": long_detail,
        "percent": 42.424,
        "event": f"event {SECRET_URL}",
    }
    async with client() as c:
        res = await c.post(
            f"/worker/jobs/{JOB_ID}/progress",
            json=body,
            headers=worker_headers,
        )
    assert res.status_code == 200
    update_sql, update_args = pool.fetchrow_calls[0]
    assert "UPDATE jobs" in update_sql
    progress = json.loads(update_args[0])
    assert len(progress["stage"]) <= 80
    assert len(progress["detail"]) <= 500
    assert "token123" not in json.dumps(progress)
    assert "supersecret" not in json.dumps(progress)
    assert progress["stage"] == "downloading https://feeds.example/[redacted]"
    assert progress["percent"] == 42.4

    progress_event = next(
        args for sql, args in pool.execute_calls if "INSERT INTO job_events" in sql
    )
    assert "supersecret" not in str(progress_event)
    assert len(progress_event[1]) <= 80
    assert len(progress_event[3]) <= 2000
    for event_args in [args for sql, args in pool.execute_calls if "INSERT INTO job_events" in sql]:
        assert "supersecret" not in str(event_args)
        assert len(str(event_args[-1])) <= 2000


@pytest.mark.asyncio
async def test_worker_progress_wrong_json_types_do_not_500(monkeypatch, worker_headers):
    pool = FakePool(fetchrow_results=[{"kind": "process", "episode_id": None}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        res = await c.post(
            f"/worker/jobs/{JOB_ID}/progress",
            json={
                "stage": {"nested": "object"},
                "detail": ["not", "a", "string"],
                "percent": "not-a-number",
                "event": 123,
            },
            headers=worker_headers,
        )
    assert res.status_code == 200
    progress = json.loads(pool.fetchrow_calls[0][1][0])
    assert progress == {"stage": "working"}


@pytest.mark.asyncio
async def test_worker_fail_redacts_error_and_handles_wrong_error_type(monkeypatch, worker_headers):
    pool = FakePool(fetchrow_results=[{"kind": "discover", "payload": {}}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    captured = {}

    async def fake_fail(job_id, payload, error):
        captured["error"] = error

    monkeypatch.setattr(main, "handle_discover_fail", fake_fail)
    async with client() as c:
        res = await c.post(
            f"/worker/jobs/{JOB_ID}/fail",
            json={"error": f"failed {SECRET_URL}", "error_type": {"bad": True}},
            headers=worker_headers,
        )
    assert res.status_code == 200
    sql, args = pool.fetchrow_calls[0]
    assert "UPDATE jobs" in sql
    assert "supersecret" not in args[0]
    assert "token123" not in args[0]
    assert "https://feeds.example/[redacted]" in args[0]
    assert args[1] is None
    assert captured["error"] == args[0]


@pytest.mark.asyncio
async def test_worker_heartbeat_recursively_redacts_and_handles_wrong_types(
    monkeypatch, worker_headers
):
    pool = FakePool()
    monkeypatch.setattr(worker_status.db, "get_pool", lambda: pool)
    async with client() as c:
        res = await c.post(
            "/worker/heartbeat",
            json={
                "state": f"working {SECRET_URL}",
                "stage": f"transcribe {SECRET_URL}",
                "job_id": f"job {SECRET_URL}",
                "detail": f"detail {SECRET_URL}",
                "progress": {
                    "stage": f"download {SECRET_URL}",
                    "nested": [{"note": f"note {SECRET_URL}"}],
                    "percent": 10,
                },
                "health": {"url": SECRET_URL, "items": [f"x {SECRET_URL}"], "ok": True},
            },
            headers=worker_headers,
        )
    assert res.status_code == 200
    args = pool.execute_calls[0][1]
    assert args[0] == "worker-1"
    assert "supersecret" not in str(args)
    assert "token123" not in str(args)
    assert args[1] == "working https://feeds.example/[redacted]"
    assert args[5]["stage"] == "download https://feeds.example/[redacted]"
    assert args[5]["nested"][0]["note"] == "note https://feeds.example/[redacted]"
    assert args[6]["url"] == "https://feeds.example/[redacted]"

    pool.execute_calls.clear()
    async with client() as c:
        res2 = await c.post(
            "/worker/heartbeat",
            json={
                "state": {"x": 1},
                "stage": 5,
                "job_id": {"bad": 1},
                "detail": ["x"],
                "progress": "not-a-dict",
                "health": [1, 2],
            },
            headers=worker_headers,
        )
    assert res2.status_code == 200
    args2 = pool.execute_calls[0][1]
    assert args2[1:5] == (None, None, None, None)
    assert args2[5] == {}
    assert args2[6] == {}


@pytest.mark.asyncio
async def test_worker_status_get_redacts_legacy_rows(monkeypatch):
    from datetime import UTC, datetime

    pool = FakePool(
        fetch_results=[
            [
                {
                    "worker_id": "w1",
                    "last_seen_at": datetime.now(UTC),
                    "state": f"working {SECRET_URL}",
                    "stage": f"stage {SECRET_URL}",
                    "job_id": "j1",
                    "detail": f"detail {SECRET_URL}",
                    "progress": {"detail": f"progress {SECRET_URL}"},
                    "health": {"note": f"health {SECRET_URL}"},
                }
            ]
        ]
    )
    monkeypatch.setattr(worker_status.db, "get_pool", lambda: pool)
    status = await worker_status.get_worker_status()
    worker = status["workers"][0]
    serialized = json.dumps(worker)
    assert "supersecret" not in serialized
    assert "token123" not in serialized
    assert worker["state"] == "working https://feeds.example/[redacted]"
    assert worker["progress"]["detail"] == "progress https://feeds.example/[redacted]"
    assert worker["health"]["note"] == "health https://feeds.example/[redacted]"


@pytest.mark.asyncio
async def test_worker_complete_recursion_error_is_400_before_db_update(monkeypatch, worker_headers):
    def boom(*args, **kwargs):
        raise RecursionError("too deep")

    monkeypatch.setattr(source_urls, "encrypt_job_result", boom)
    pool = FakePool(fetchrow_results=[{"kind": "discover", "payload": {}}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        res = await c.post(
            f"/worker/jobs/{JOB_ID}/complete",
            json={"entries": []},
            headers=worker_headers,
        )
    assert res.status_code == 400
    assert pool.fetchrow_calls == []


@pytest.mark.asyncio
async def test_worker_complete_encrypts_off_event_loop_thread(monkeypatch, worker_headers):
    seen_threads = []
    original = source_urls.encrypt_job_result

    def recording_encrypt(job_id, result):
        seen_threads.append(threading.get_ident())
        return original(job_id, result)

    monkeypatch.setattr(source_urls, "encrypt_job_result", recording_encrypt)
    pool = FakePool(fetchrow_results=[None])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        res = await c.post(
            f"/worker/jobs/{JOB_ID}/complete",
            json={"entries": []},
            headers=worker_headers,
        )
    assert res.status_code == 200
    assert res.json() == {"status": "stale"}
    assert seen_threads and seen_threads[0] != threading.get_ident()


@pytest.mark.asyncio
async def test_worker_complete_apply_error_is_redacted(monkeypatch, worker_headers):
    pool = FakePool(fetchrow_results=[{"kind": "discover", "payload": {}}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)

    async def failing_handler(job_id, payload, result):
        raise RuntimeError(f"could not fetch {SECRET_URL}")

    monkeypatch.setattr(main, "handle_discover_complete", failing_handler)
    async with client() as c:
        res = await c.post(
            f"/worker/jobs/{JOB_ID}/complete",
            json={"entries": []},
            headers=worker_headers,
        )
    assert res.status_code == 500
    error_update = next(
        args for sql, args in pool.execute_calls if "SET status = 'failed', error" in sql
    )
    assert "supersecret" not in error_update[0]
    assert "token123" not in error_update[0]
    assert "https://feeds.example/[redacted]" in error_update[0]
    assert len(error_update[0]) <= 2000
