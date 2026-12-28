"""Typed request validation and 4xx behavior for conductor routes."""

import asyncpg
import httpx
import pytest

import main
from tests.fakes import FakePool

VALID_UUID = "00000000-0000-0000-0000-000000000001"
OTHER_UUID = "00000000-0000-0000-0000-000000000002"


def client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app),
        base_url="http://test",
    )


@pytest.fixture
def admin_headers(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "admin-secret")
    return {"Authorization": "Bearer admin-secret"}


@pytest.fixture
def no_db(monkeypatch):
    def _boom():
        raise AssertionError("database should not be touched for invalid requests")

    monkeypatch.setattr(main.db, "get_pool", _boom)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("POST", "/admin/episodes/not-a-uuid/process", {}),
        ("POST", "/admin/episodes/not-a-uuid/update", {"json": {"title": "x"}}),
        ("POST", "/admin/episodes/not-a-uuid/merge", {"json": {"duplicate_id": OTHER_UUID}}),
        ("POST", "/admin/episodes/not-a-uuid/retry", {}),
        ("POST", "/admin/episodes/not-a-uuid/delete", {}),
        ("POST", "/admin/episodes/not-a-uuid/blacklist", {}),
        ("POST", "/admin/episodes/not-a-uuid/unblacklist", {}),
        ("POST", "/admin/episodes/not-a-uuid/retranscribe", {}),
        ("GET", "/admin/episodes/not-a-uuid", {}),
        ("GET", "/admin/jobs/not-a-uuid", {}),
        ("POST", "/admin/jobs/not-a-uuid/cancel", {}),
        ("POST", "/admin/jobs/not-a-uuid/prioritize", {}),
        ("POST", "/admin/jobs/not-a-uuid/retry", {}),
        (
            "PUT",
            "/admin/sources/not-a-uuid",
            {"json": {"name": "x", "site": "rss", "url": "https://feed.example/x"}},
        ),
        ("DELETE", "/admin/sources/not-a-uuid", {}),
        ("POST", "/admin/sources/not-a-uuid/test", {}),
        (
            "POST",
            "/admin/sources/not-a-uuid/preview-url",
            {"json": {"url": "https://youtube.com/@x", "site": "youtube"}},
        ),
        (
            "POST",
            "/admin/sources/not-a-uuid/apply-url",
            {"json": {"job_id": VALID_UUID}},
        ),
        ("POST", "/admin/audit/not-an-int/undo", {}),
    ],
)
async def test_invalid_uuid_and_int_path_params_return_422(
    monkeypatch,
    admin_headers,
    no_db,
    method,
    path,
    kwargs,
):
    async with client() as c:
        res = await c.request(method, path, headers=admin_headers, **kwargs)
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_invalid_worker_job_uuid_returns_422(monkeypatch, no_db):
    monkeypatch.setenv("BLURB_API_KEY", "worker-secret")
    async with client() as c:
        res = await c.post(
            "/worker/jobs/not-a-uuid/progress",
            json={"stage": "downloading"},
            headers={"X-API-Key": "worker-secret"},
        )
    assert res.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("POST", "/admin/podcasts", {"json": {}}),
        ("POST", "/admin/podcasts", {"json": {"id": "   "}}),
        ("POST", "/admin/podcasts", {"json": {"id": "x", "display_order": -1}}),
        ("POST", "/admin/podcasts", {"json": {"id": "x", "extra_field": True}}),
        ("PUT", "/admin/podcasts/pal", {"json": {"enabled": "not-a-bool"}}),
        ("PUT", "/admin/podcasts/order", {"json": {"ids": []}}),
        ("PUT", "/admin/podcasts/order", {"json": {}}),
        ("POST", "/admin/podcasts/pal/sources", {"json": {"site": "rss"}}),
        (
            "POST",
            "/admin/podcasts/pal/sources",
            {"json": {"site": "ftp", "url": "https://feed.example/x"}},
        ),
        (
            "POST",
            "/admin/podcasts/pal/sources",
            {
                "json": {
                    "site": "rss",
                    "url": "https://feed.example/x",
                    "filters": {"title_exclude": "not-a-list"},
                }
            },
        ),
        (
            "POST",
            "/admin/podcasts/pal/sources",
            {
                "json": {
                    "site": "rss",
                    "url": "https://feed.example/x",
                    "filters": {"unknown_filter": True},
                }
            },
        ),
        (
            "POST",
            f"/admin/sources/{VALID_UUID}/preview-url",
            {"json": {"url": "https://feed.example/x", "site": "ftp"}},
        ),
        (
            "POST",
            f"/admin/sources/{VALID_UUID}/preview-url",
            {
                "json": {
                    "site": "rss",
                    "url": "https://feed.example/x",
                    "filters": {"title_exclude": [{"bad": 1}]},
                }
            },
        ),
        (
            "POST",
            f"/admin/sources/{VALID_UUID}/preview-url",
            {"json": {"url": "", "site": "rss"}},
        ),
        (
            "POST",
            f"/admin/sources/{VALID_UUID}/apply-url",
            {"json": {}},
        ),
        (
            "POST",
            f"/admin/sources/{VALID_UUID}/apply-url",
            {"json": {"job_id": "not-a-uuid"}},
        ),
        (
            "POST",
            f"/admin/episodes/{VALID_UUID}/update",
            {"json": {"publication_date": "not-a-date"}},
        ),
        (
            "POST",
            f"/admin/episodes/{VALID_UUID}/update",
            {"json": {"duration_seconds": -1}},
        ),
        (
            "POST",
            f"/admin/episodes/{VALID_UUID}/update",
            {"json": {"unexpected": 1}},
        ),
        (
            "POST",
            f"/admin/episodes/{VALID_UUID}/merge",
            {"json": {"duplicate_id": "not-a-uuid"}},
        ),
        (
            "POST",
            "/admin/episodes/bulk-action",
            {"json": {"action": "nope", "episode_ids": []}},
        ),
        (
            "POST",
            "/admin/episodes/bulk-action",
            {"json": {"action": "retry", "episode_ids": "not-a-list"}},
        ),
        ("POST", "/admin/pipeline-settings", {"json": {"unknown_setting": True}}),
        ("POST", "/admin/pipeline-settings", {"json": {"chunk_target_words": "abc"}}),
        ("POST", "/admin/pipeline-settings", {"json": {"discovery_schedule": ""}}),
        ("POST", "/admin/jobs/purge", {"json": {"older_than_days": -1}}),
        ("POST", "/admin/jobs/purge", {"json": {"older_than_days": "many"}}),
    ],
)
async def test_invalid_request_bodies_return_422(
    admin_headers,
    no_db,
    method,
    path,
    kwargs,
):
    async with client() as c:
        res = await c.request(method, path, headers=admin_headers, **kwargs)
    assert res.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/admin/episodes?podcast_id=" + "x" * 101,
        "/admin/episodes?q=" + "x" * 501,
        "/admin/episodes?site=" + "x" * 21,
        "/admin/episodes/export?q=" + "x" * 501,
        "/admin/jobs/history?q=" + "x" * 501,
        "/admin/jobs/export?q=" + "x" * 501,
        "/search?q=hello&podcast_id=" + "x" * 6001,
    ],
)
async def test_query_params_are_length_bounded(admin_headers, no_db, path):
    async with client() as c:
        res = await c.get(path, headers=admin_headers)
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_discover_podcast_id_is_length_bounded(admin_headers, no_db):
    async with client() as c:
        res = await c.post(
            "/admin/discover?podcast_id=" + "x" * 101,
            headers=admin_headers,
        )
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_admin_responses_force_cache_control_no_store(monkeypatch, admin_headers):
    pool = FakePool(fetch_results=[[], []])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        res = await c.get("/admin/podcasts", headers=admin_headers)
        unauthorized = await c.get("/admin/podcasts")
        health = await c.get("/health/live")
    assert res.status_code == 200
    assert res.headers["cache-control"] == "no-store"
    assert unauthorized.status_code in (401, 403)
    assert unauthorized.headers["cache-control"] == "no-store"
    assert "no-store" not in health.headers.get("cache-control", "")


@pytest.mark.asyncio
async def test_invalid_chunk_id_returns_422(no_db):
    async with client() as c:
        res = await c.get("/chunks", params={"chunk_id": "not-a-uuid"})
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_invalid_attention_category_returns_400(admin_headers, no_db):
    async with client() as c:
        res = await c.post(
            "/admin/attention/ignore",
            json={"category": "not-a-category", "ignored": True},
            headers=admin_headers,
        )
    assert res.status_code == 400
    assert res.json() == {"detail": "Unknown attention category"}


@pytest.mark.asyncio
async def test_duplicate_podcast_returns_409_from_unique_violation(
    monkeypatch,
    admin_headers,
):
    class UniqueViolationPool(FakePool):
        async def execute(self, sql, *args):
            raise asyncpg.UniqueViolationError("duplicate key value violates unique constraint")

    monkeypatch.setattr(main.db, "get_pool", lambda: UniqueViolationPool())
    async with client() as c:
        res = await c.post(
            "/admin/podcasts",
            json={"id": "pal", "display_name": "Podcast About List"},
            headers=admin_headers,
        )
    assert res.status_code == 409
    assert res.json() == {"detail": "Podcast ID already exists"}


@pytest.mark.asyncio
async def test_valid_typed_requests_still_accepted(monkeypatch, admin_headers):
    pool = FakePool(
        fetchrow_results=[{"id": 1}, {"id": 2}, {"id": 3}],
        execute_result="DELETE 3",
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        created = await c.post(
            "/admin/podcasts",
            json={"id": "new-pod", "display_name": "New", "enabled": True, "display_order": 2},
            headers=admin_headers,
        )
        purged = await c.post(
            "/admin/jobs/purge",
            json={"older_than_days": 7},
            headers=admin_headers,
        )
        purged_empty = await c.post(
            "/admin/jobs/purge",
            json={},
            headers=admin_headers,
        )
    assert created.status_code == 200
    assert created.json() == {"status": "created", "id": "new-pod"}
    assert purged.status_code == 200
    assert purged.json() == {"status": "purged", "deleted": 3}
    assert purged_empty.status_code == 200
    assert purged_empty.json() == {"status": "purged", "deleted": 3}


@pytest.mark.asyncio
async def test_asyncpg_data_error_is_mapped_to_422(monkeypatch, admin_headers):
    class DataErrorPool(FakePool):
        async def fetchrow(self, sql, *args):
            raise asyncpg.exceptions.DataError("invalid input syntax for type uuid")

    monkeypatch.setattr(main.db, "get_pool", lambda: DataErrorPool())
    async with client() as c:
        res = await c.get(f"/admin/episodes/{VALID_UUID}", headers=admin_headers)
    assert res.status_code == 422
    assert res.json() == {"detail": "Invalid request parameter"}
