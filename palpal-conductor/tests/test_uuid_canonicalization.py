"""Uppercase/mixed-case UUID inputs are canonicalized to lowercase end-to-end."""

import httpx
import pytest

import main
import source_urls
from tests.fakes import FakePool

JOB_LOWER = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
JOB_UPPER = JOB_LOWER.upper()
SOURCE_LOWER = "abcdef01-2345-6789-abcd-ef0123456789"
SOURCE_UPPER = SOURCE_LOWER.upper()
EPISODE_UPPER = "0123abcd-4567-89ef-0123-456789abcdef"
EPISODE_LOWER = EPISODE_UPPER.lower()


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
def worker_headers(monkeypatch):
    monkeypatch.setenv("BLURB_API_KEY", "worker-secret")
    return {"X-API-Key": "worker-secret", "X-Worker-ID": "worker-1"}


@pytest.mark.asyncio
async def test_worker_complete_uppercase_job_id_canonicalized_and_decrypts_payload(
    monkeypatch, worker_headers
):
    plaintext_url = "https://feeds.example/private?token=secret"
    stored_payload = source_urls.encrypt_job_payload(
        JOB_LOWER, {"source_id": "src-1", "site": "rss", "url": plaintext_url}
    )
    pool = FakePool(fetchrow_results=[{"kind": "discover", "payload": stored_payload}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    captured = {}

    async def fake_handler(job_id, payload, result):
        captured["job_id"] = job_id
        captured["payload"] = payload
        captured["result"] = result

    monkeypatch.setattr(main, "handle_discover_complete", fake_handler)

    async with client() as c:
        res = await c.post(
            f"/worker/jobs/{JOB_UPPER}/complete",
            json={"entries": [], "source_url": plaintext_url},
            headers=worker_headers,
        )
    assert res.status_code == 200
    assert res.json() == {"status": "accepted", "kind": "discover"}
    sql, args = pool.fetchrow_calls[0]
    assert "UPDATE jobs" in sql
    assert args[1] == JOB_LOWER
    assert captured["job_id"] == JOB_LOWER
    assert captured["payload"]["url"] == plaintext_url
    assert captured["result"]["source_url"] == plaintext_url


@pytest.mark.asyncio
async def test_worker_fail_and_progress_uppercase_job_id_canonicalized(monkeypatch, worker_headers):
    pool = FakePool(fetchrow_results=[{"kind": "discover", "payload": {}}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    captured = {}

    async def fake_fail(job_id, payload, error):
        captured["job_id"] = job_id

    monkeypatch.setattr(main, "handle_discover_fail", fake_fail)
    async with client() as c:
        failed = await c.post(
            f"/worker/jobs/{JOB_UPPER}/fail",
            json={"error": "boom", "error_type": "other"},
            headers=worker_headers,
        )
    assert failed.status_code == 200
    assert pool.fetchrow_calls[0][1][2] == JOB_LOWER
    assert captured["job_id"] == JOB_LOWER

    progress_pool = FakePool(fetchrow_results=[{"kind": "process", "episode_id": None}])
    monkeypatch.setattr(main.db, "get_pool", lambda: progress_pool)
    async with client() as c:
        progressed = await c.post(
            f"/worker/jobs/{JOB_UPPER}/progress",
            json={"stage": "downloading", "percent": 50},
            headers=worker_headers,
        )
    assert progressed.status_code == 200
    assert progress_pool.fetchrow_calls[0][1][1] == JOB_LOWER
    progress_event = next(
        sql_args for sql, sql_args in progress_pool.execute_calls if "INSERT INTO job_events" in sql
    )
    assert progress_event[0] == JOB_LOWER


@pytest.mark.asyncio
async def test_admin_source_update_uppercase_id_encrypts_with_canonical_context(
    monkeypatch, admin_headers
):
    pool = FakePool(fetchrow_results=[{"podcast_id": "pal"}, {"id": 1}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        res = await c.put(
            f"/admin/sources/{SOURCE_UPPER}",
            json={
                "name": "RSS",
                "site": "rss",
                "url": "https://feed.example/new?token=secret",
                "enabled": True,
                "filters": {},
            },
            headers=admin_headers,
        )
    assert res.status_code == 200
    sql, args = next((s, a) for s, a in pool.fetchrow_calls if "UPDATE sources" in s)
    assert args[5] == SOURCE_LOWER
    assert args[2].startswith("enc:v1:")
    assert (
        source_urls.decrypt_source_url(args[2], SOURCE_LOWER)
        == "https://feed.example/new?token=secret"
    )


@pytest.mark.asyncio
async def test_admin_apply_url_uppercase_source_and_job_ids(monkeypatch, admin_headers):
    captured = {}

    async def fake_apply(source_id, job_id, auto_queue=True):
        captured["source_id"] = source_id
        captured["job_id"] = job_id
        captured["auto_queue"] = auto_queue
        return {"matched": 1}

    monkeypatch.setattr(main, "apply_source_rebind", fake_apply)
    pool = FakePool(fetchrow_results=[{"id": 1}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        res = await c.post(
            f"/admin/sources/{SOURCE_UPPER}/apply-url",
            json={"job_id": JOB_UPPER},
            headers=admin_headers,
        )
    assert res.status_code == 200
    assert captured == {"source_id": SOURCE_LOWER, "job_id": JOB_LOWER, "auto_queue": True}


@pytest.mark.asyncio
async def test_bulk_episode_action_canonicalizes_uppercase_ids_and_dedupes(
    monkeypatch, admin_headers
):
    pool = FakePool(
        fetch_results=[
            [
                {
                    "id": EPISODE_LOWER,
                    "status": "discovered",
                    "title": "Episode",
                    "blacklisted": False,
                }
            ]
        ],
        fetchrow_results=[{"id": 9}],
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        res = await c.post(
            "/admin/episodes/bulk-action",
            json={
                "action": "blacklist",
                "episode_ids": [EPISODE_UPPER, EPISODE_LOWER],
            },
            headers=admin_headers,
        )
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 1
    assert body["results"] == [{"id": EPISODE_LOWER, "ok": True}]
    select_sql, select_args = pool.fetch_calls[0]
    assert "SELECT id::text" in select_sql
    assert select_args[0] == [EPISODE_LOWER]
    update_sql, update_args = next(
        (sql, args) for sql, args in pool.execute_calls if "UPDATE episodes" in sql
    )
    assert update_args[0] == [EPISODE_LOWER]


@pytest.mark.asyncio
async def test_chunks_query_and_discover_query_canonicalize_uppercase_uuid(
    monkeypatch, admin_headers
):
    pool = FakePool(fetch_results=[[]], fetchrow_results=[{"id": 1}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        res = await c.get("/chunks", params={"chunk_id": JOB_UPPER})
    assert res.status_code == 404
    assert pool.fetch_calls[0][1][0] == JOB_LOWER

    captured = {}

    def fake_discovery(**kwargs):
        captured.update(kwargs)

        async def noop():
            return None

        return noop()

    def fake_spawn(coro, name=None):
        coro.close()
        captured["name"] = name

    monkeypatch.setattr(main, "run_discovery", fake_discovery)
    monkeypatch.setattr(main, "spawn_background_task", fake_spawn)
    async with client() as c:
        res = await c.post(
            f"/admin/discover?source_id={SOURCE_UPPER}",
            headers=admin_headers,
        )
    assert res.status_code == 200
    assert res.json()["source_id"] == SOURCE_LOWER
    assert captured["source_id"] == SOURCE_LOWER
    assert captured["name"] == f"discovery-trigger:{SOURCE_LOWER}"
