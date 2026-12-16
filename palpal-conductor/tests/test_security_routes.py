from datetime import date

import httpx
import pytest
from fastapi.routing import APIRoute

import caches
import main
from models import EpisodeInfo


class FakePool:
    def __init__(self, *, fetch_rows=None, fetchrow_result=None, fetchval_result=1, fetchrow_error=None):
        self.fetch_rows = fetch_rows or []
        self.fetchrow_result = fetchrow_result
        self.fetchval_result = fetchval_result
        self.fetchrow_error = fetchrow_error
        self.fetch_calls = []
        self.fetchrow_calls = []
        self.fetchval_calls = []
        self.execute_calls = []

    async def fetch(self, sql, *args):
        self.fetch_calls.append((sql, args))
        return self.fetch_rows

    async def fetchrow(self, sql, *args):
        self.fetchrow_calls.append((sql, args))
        if self.fetchrow_error:
            raise self.fetchrow_error
        return self.fetchrow_result

    async def fetchval(self, sql, *args):
        self.fetchval_calls.append((sql, args))
        return self.fetchval_result

    async def execute(self, sql, *args):
        self.execute_calls.append((sql, args))
        return "INSERT 0 1"


def make_client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")


def dependency_names(dependant):
    names = set()
    call = getattr(dependant, "call", None)
    if call is not None:
        names.add(getattr(call, "__name__", str(call)))
    for sub in getattr(dependant, "dependencies", []):
        names.update(dependency_names(sub))
    return names


def test_all_admin_and_worker_routes_have_auth_dependency():
    admin_routes = []
    worker_routes = []
    for route in main.app.routes:
        if not isinstance(route, APIRoute):
            continue
        names = dependency_names(route.dependant)
        if route.path.startswith("/admin"):
            admin_routes.append(route.path)
            assert "verify_admin_token" in names, f"{route.methods} {route.path} missing admin auth"
        if route.path.startswith("/worker"):
            worker_routes.append(route.path)
            assert "verify_worker_key" in names, f"{route.methods} {route.path} missing worker auth"

    assert admin_routes
    assert worker_routes
    assert "/admin/attention/ignore" in admin_routes


@pytest.mark.asyncio
async def test_public_episodes_only_exposes_allowlisted_fields(monkeypatch):
    assert set(EpisodeInfo.model_fields) == {
        "id", "video_id", "title", "publication_date", "podcast_id",
        "podcast_name", "site", "duration_seconds", "youtube_url",
    }
    rows = [{
        "id": "ep-1",
        "video_id": "vid-1",
        "title": "Episode One",
        "publication_date": date(2026, 1, 2),
        "podcast_id": "pal",
        "podcast_name": "Podcast About List",
        "site": "youtube",
        "duration_seconds": 123.0,
    }]
    monkeypatch.setattr(main.db, "get_pool", lambda: FakePool(fetch_rows=rows))
    caches.bust_episodes_cache()
    try:
        async with make_client() as client:
            res = await client.get("/episodes")
        assert res.status_code == 200
        data = res.json()
        assert len(data) == 1
        assert set(data[0]) == {
            "id", "video_id", "title", "publication_date", "podcast_id",
            "podcast_name", "site", "duration_seconds", "youtube_url",
        }
        assert data[0]["youtube_url"] == "https://youtube.com/watch?v=vid-1"
    finally:
        caches.bust_episodes_cache()


@pytest.mark.asyncio
async def test_public_health_hides_internal_details(monkeypatch):
    monkeypatch.setattr(main.db, "get_pool", lambda: FakePool(fetchval_result=1))
    async with make_client() as client:
        ok = await client.get("/health")
    assert ok.status_code == 200
    assert ok.json() == {"status": "ok"}

    class FailingPool(FakePool):
        async def fetchval(self, sql, *args):
            raise RuntimeError("secret connection string")

    monkeypatch.setattr(main.db, "get_pool", lambda: FailingPool())
    async with make_client() as client:
        bad = await client.get("/health")
    assert bad.status_code == 503
    assert bad.json() == {"detail": "db unavailable"}


@pytest.mark.asyncio
async def test_admin_attention_ignore_route_exists_requires_auth_and_works(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "admin-secret")
    pool = FakePool(fetchrow_result=None)
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)

    async with make_client() as client:
        unauth = await client.post("/admin/attention/ignore", json={"category": "orphaned"})
        assert unauth.status_code in (401, 403)

        ok = await client.post(
            "/admin/attention/ignore",
            json={"category": "orphaned", "ignored": True},
            headers={"Authorization": "Bearer admin-secret"},
        )
    assert ok.status_code == 200
    assert ok.json() == {"status": "ok", "ignored": ["orphaned"]}
    assert any("INSERT INTO settings" in sql for sql, _ in pool.execute_calls)

    async with make_client() as client:
        invalid = await client.post(
            "/admin/attention/ignore",
            json={"category": "not-a-category"},
            headers={"Authorization": "Bearer admin-secret"},
        )
    assert invalid.status_code == 400


@pytest.mark.asyncio
async def test_admin_job_detail_redacts_source_urls(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "admin-secret")
    row = {
        "id": "job-1",
        "kind": "discover",
        "status": "completed",
        "error": None,
        "error_type": None,
        "created_at": None,
        "claimed_at": None,
        "finished_at": None,
        "attempts": 1,
        "priority": 0,
        "claimed_by_worker": "worker-1",
        "progress": {},
        "progress_at": None,
        "payload": {
            "site": "rss",
            "url": "https://feeds.example/private?token=secret",
            "source_url": "https://feeds.example/private",
            "title": "keep me",
        },
        "has_result": True,
        "dry_run_result": {
            "from": {"url": "https://old.example/rss?token=old"},
            "to": {"url": "https://new.example/rss?token=new"},
            "entries": [{"title": "ok", "video_id": "v1"}],
        },
        "episode_id": None,
        "episode_title": None,
        "episode_podcast": None,
        "source_id": "source-1",
        "source_name": "Some RSS",
        "source_podcast": "Pod",
    }
    pool = FakePool(fetchrow_result=row, fetch_rows=[])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)

    async with make_client() as client:
        res = await client.get(
            "/admin/jobs/00000000-0000-0000-0000-000000000001",
            headers={"Authorization": "Bearer admin-secret"},
        )
    assert res.status_code == 200
    body = res.json()
    assert body["payload"]["url"] == "[redacted]"
    assert body["payload"]["source_url"] == "[redacted]"
    assert body["payload"]["title"] == "keep me"
    assert body["dry_run_result"]["from"]["url"] == "[redacted]"
    assert body["dry_run_result"]["to"]["url"] == "[redacted]"
    assert body["dry_run_result"]["entries"][0]["title"] == "ok"


@pytest.mark.asyncio
async def test_worker_endpoints_reject_bad_key(monkeypatch):
    monkeypatch.setenv("BLURB_API_KEY", "worker-secret")
    async with make_client() as client:
        wrong = await client.post(
            "/worker/jobs/00000000-0000-0000-0000-000000000001/progress",
            json={"stage": "downloading"},
            headers={"X-API-Key": "wrong"},
        )
    assert wrong.status_code == 401


@pytest.mark.asyncio
async def test_worker_complete_rejects_oversized_payload(monkeypatch):
    monkeypatch.setenv("BLURB_API_KEY", "worker-secret")
    monkeypatch.setattr(main, "MAX_WORKER_COMPLETE_BYTES", 8)
    async with make_client() as client:
        res = await client.post(
            "/worker/jobs/00000000-0000-0000-0000-000000000001/complete",
            content=b'{"transcript":"too big"}',
            headers={"X-API-Key": "worker-secret", "Content-Type": "application/json"},
        )
    assert res.status_code == 413


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("complete", {"transcript": {"segments": []}}),
        ("fail", {"error": "boom", "error_type": "other"}),
        ("progress", {"stage": "downloading"}),
    ],
)
async def test_worker_job_updates_require_matching_worker_owner(monkeypatch, path, body):
    monkeypatch.setenv("BLURB_API_KEY", "worker-secret")
    pool = FakePool(fetchrow_result=None)
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)

    async with make_client() as client:
        res = await client.post(
            f"/worker/jobs/00000000-0000-0000-0000-000000000001/{path}",
            json=body,
            headers={"X-API-Key": "worker-secret", "X-Worker-ID": "worker-a"},
        )
    assert res.status_code == 200
    assert res.json()["status"] == "stale"
    assert pool.fetchrow_calls, "expected worker update query"
    sql, args = pool.fetchrow_calls[0]
    assert "claimed_by_worker" in sql and ("$3" in sql or "$4" in sql)
    assert "worker-a" in args


@pytest.mark.asyncio
async def test_search_query_validation_rejects_bad_input_before_db():
    async with make_client() as client:
        missing = await client.get("/search")
        too_long = await client.get("/search", params={"q": "x" * 501})
    assert missing.status_code == 422
    assert too_long.status_code == 422
