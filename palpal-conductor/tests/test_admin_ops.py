import json
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest

import caches
import main
import source_urls
from tests.fakes import FakePool

JOB1_ID = "00000000-0000-0000-0000-0000000000a1"
JOB2_ID = "00000000-0000-0000-0000-0000000000a2"
JOB3_ID = "00000000-0000-0000-0000-0000000000a3"
EPISODE1_ID = "00000000-0000-0000-0000-0000000000b1"
SOURCE1_ID = "00000000-0000-0000-0000-0000000000c1"
APPLY_JOB_ID = "00000000-0000-0000-0000-0000000000d1"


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
    holder = {}

    def _set(pool):
        holder["pool"] = pool
        monkeypatch.setattr(main.db, "get_pool", lambda: holder["pool"])
        return pool

    return _set


@pytest.mark.asyncio
async def test_pipeline_settings_get_and_update(monkeypatch, auth_headers, set_pool):
    recorded: list[tuple[Any, ...]] = []

    async def fake_get_all():
        return {"auto_discover": True, "chunk_target_words": 50}

    async def fake_set_int(key, value):
        recorded.append(("int", key, value))

    async def fake_set_string(key, value):
        recorded.append(("str", key, value))

    async def fake_set(key, value):
        recorded.append(("bool", key, value))

    async def fake_reschedule(value):
        recorded.append(("reschedule", value))
        return value

    monkeypatch.setattr(main.pipeline_settings, "get_all", fake_get_all)
    monkeypatch.setattr(main.pipeline_settings, "set_int", fake_set_int)
    monkeypatch.setattr(main.pipeline_settings, "set_string", fake_set_string)
    monkeypatch.setattr(main.pipeline_settings, "set", fake_set)
    monkeypatch.setattr(main, "reschedule_discovery", fake_reschedule)
    set_pool(FakePool(fetchrow_results=[{"id": 7}]))

    async with client() as c:
        got = await c.get("/admin/pipeline-settings", headers=auth_headers)
        updated = await c.post(
            "/admin/pipeline-settings",
            json={
                "auto_download": False,
                "chunk_target_words": 75,
                "discovery_schedule": "0 */3 * * *",
            },
            headers=auth_headers,
        )
    assert got.status_code == 200
    assert updated.status_code == 200
    assert updated.json() == {"auto_discover": True, "chunk_target_words": 50}
    assert ("bool", "auto_download", False) in recorded
    assert ("int", "chunk_target_words", 75) in recorded
    assert ("reschedule", "0 */3 * * *") in recorded
    assert ("str", "discovery_schedule", "0 */3 * * *") in recorded


@pytest.mark.asyncio
async def test_scheduler_pause_resume_status(monkeypatch, auth_headers, set_pool):
    called = []

    async def fake_pause():
        called.append("pause")

    async def fake_resume():
        called.append("resume")

    monkeypatch.setattr(main, "pause_processing", fake_pause)
    monkeypatch.setattr(main, "resume_processing", fake_resume)
    monkeypatch.setattr(
        main, "get_scheduler_status", lambda: {"running": True, "processing_paused": False}
    )
    set_pool(FakePool(fetchrow_results=[{"id": 1}, {"id": 2}]))

    async with client() as c:
        status = await c.get("/admin/scheduler/status", headers=auth_headers)
        paused = await c.post("/admin/scheduler/pause", headers=auth_headers)
        resumed = await c.post("/admin/scheduler/resume", headers=auth_headers)
    assert status.json() == {"running": True, "processing_paused": False}
    assert paused.json()["status"] == "paused"
    assert resumed.json()["status"] == "running"
    assert called == ["pause", "resume"]


@pytest.mark.asyncio
async def test_admin_live_and_attention_grouping(monkeypatch, auth_headers, set_pool):
    async def fake_worker_status():
        return {"connected": True, "workers": [{"worker_id": "w1", "online": True}]}

    monkeypatch.setattr(main.worker_status, "get_worker_status", fake_worker_status)
    attention_rows = [
        {
            "id": "ep1",
            "title": "Broken",
            "status": "failed",
            "error_message": "rate limit 429",
            "updated_at": None,
            "blacklisted": False,
            "site": "youtube",
            "source_name": "SRC",
            "podcast_id": "pal",
            "podcast_name": "Podcast About List",
        }
    ]
    pool = FakePool(
        fetch_results=[
            [
                {
                    "podcast_id": "pal",
                    "display_name": "Podcast About List",
                    "discovered": 1,
                    "downloading": 0,
                    "processed": 2,
                    "failed": 1,
                    "orphaned": 0,
                    "blacklisted": 0,
                }
            ],
            attention_rows,
            attention_rows,
        ],
        fetchrow_results=[{"value": json.dumps(["rate_limited"])}],
    )
    set_pool(pool)
    async with client() as c:
        live = await c.get("/admin/live", headers=auth_headers)
        attention = await c.get("/admin/attention", headers=auth_headers)
        attention_all = await c.get("/admin/attention?include_ignored=true", headers=auth_headers)
    assert live.status_code == 200
    assert live.json()["blurb"]["connected"] is True
    assert live.json()["by_podcast"][0]["processed"] == 2
    data = attention.json()
    assert data["total"] == 0  # ignored by default
    assert data["ignored_keys"] == ["rate_limited"]
    data_all = attention_all.json()
    assert data_all["total"] == 1
    assert data_all["groups"][0]["key"] == "rate_limited"
    assert data_all["groups"][0]["episode_ids"] == ["ep1"]


@pytest.mark.asyncio
async def test_admin_global_search(monkeypatch, auth_headers, set_pool):
    pool = FakePool(
        fetch_results=[
            [
                {
                    "id": "e1",
                    "title": "Hello",
                    "status": "processed",
                    "site": "youtube",
                    "podcast_name": "PAL",
                }
            ],
            [{"id": "pal", "display_name": "Podcast About List", "enabled": True}],
            [
                {
                    "id": "j1",
                    "kind": "process",
                    "status": "completed",
                    "error": None,
                    "episode_title": "Hello",
                    "source_name": "SRC",
                }
            ],
        ]
    )
    set_pool(pool)
    async with client() as c:
        res = await c.get("/admin/search?q=hello&limit=5", headers=auth_headers)
    assert res.status_code == 200
    body = res.json()
    assert body["episodes"][0]["id"] == "e1"
    assert body["podcasts"][0]["id"] == "pal"
    assert body["jobs"][0]["id"] == "j1"
    assert pool.fetch_calls[0][1][0] == "%hello%"
    assert pool.fetch_calls[0][1][1] == 5


@pytest.mark.asyncio
async def test_admin_jobs_list_history_export_and_actions(monkeypatch, auth_headers, set_pool):
    monkeypatch.setattr(main, "wakeup_worker", lambda: None)
    active_row: dict[str, Any] = {
        "id": "j1",
        "kind": "process",
        "status": "pending",
        "claimed_by_worker": None,
        "claimed_at": None,
        "created_at": None,
        "priority": 2,
        "attempts": 0,
        "progress": {},
        "progress_at": None,
        "episode_id": None,
        "episode_title": None,
        "episode_podcast": None,
        "source_id": None,
        "source_name": None,
        "source_podcast": None,
    }
    history_row: dict[str, Any] = {
        "id": "j2",
        "kind": "discover",
        "status": "completed",
        "error": None,
        "error_type": None,
        "created_at": None,
        "claimed_at": None,
        "finished_at": None,
        "attempts": 1,
        "claimed_by_worker": "w1",
        "progress": {},
        "episode_id": None,
        "episode_title": None,
        "episode_podcast": None,
        "source_id": "s1",
        "source_name": "Source",
        "source_podcast": "PAL",
    }
    pool = FakePool(
        fetch_results=[
            [active_row],
            [{"kind": "process", "status": "pending", "n": 1}],  # jobs list
            [history_row],
            [{"status": "completed", "n": 1}],  # history rows + counts
            [
                {
                    "kind": "discover",
                    "status": "completed",
                    "error_type": None,
                    "error": None,
                    "attempts": 1,
                    "priority": 0,
                    "created_at": None,
                    "claimed_at": None,
                    "finished_at": None,
                    "claimed_by_worker": "w1",
                    "episode_title": None,
                    "source_name": "Source",
                }
            ],  # export
        ],
        fetchrow_results=[
            {"count": 1},  # history total
            {"id": "j2", "kind": "discover", "status": "failed", "episode_id": None, "payload": {}},
            {"id": 11},  # audit cancel
            {"priority": 0},
            {"id": 12},  # audit prioritize
            {
                "id": "j3",
                "kind": "process",
                "status": "failed",
                "episode_id": None,
                "blacklisted": None,
            },
            {"id": 13},  # audit retry
            {"id": 14},  # audit purge
        ],
        execute_result="UPDATE 1",
    )
    set_pool(pool)
    async with client() as c:
        listed = await c.get("/admin/jobs?page=1&page_size=10", headers=auth_headers)
        history = await c.get("/admin/jobs/history?q=hello", headers=auth_headers)
        exported = await c.get(
            "/admin/jobs/export?status=completed&kind=discover", headers=auth_headers
        )
        cancelled = await c.post(f"/admin/jobs/{JOB2_ID}/cancel", headers=auth_headers)
        prioritized = await c.post(f"/admin/jobs/{JOB1_ID}/prioritize", headers=auth_headers)
        retried = await c.post(f"/admin/jobs/{JOB3_ID}/retry", headers=auth_headers)
        # purge uses execute returning DELETE count
        pool.execute_result = "DELETE 5"
        purged = await c.post(
            "/admin/jobs/purge", json={"older_than_days": 7}, headers=auth_headers
        )
    assert listed.status_code == 200
    assert listed.json()["active"][0]["id"] == "j1"
    assert history.json()["jobs"][0]["id"] == "j2"
    assert history.json()["total"] == 1
    assert exported.status_code == 200
    assert "text/csv" in exported.headers["content-type"]
    assert 'attachment; filename="palpal-jobs.csv"' in exported.headers["content-disposition"]
    assert "Source" in exported.text
    assert cancelled.json()["status"] == "cancelled"
    assert prioritized.json()["status"] == "prioritized"
    assert retried.json()["status"] == "queued"
    assert purged.json()["deleted"] == 5
    assert any("DELETE FROM jobs" in sql for sql, _ in pool.execute_calls)


@pytest.mark.asyncio
async def test_admin_episodes_list_export_update_and_bulk_action(
    monkeypatch, auth_headers, set_pool
):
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
    valid_uuid = "00000000-0000-0000-0000-000000000001"
    pool = FakePool(
        fetch_results=[
            [episode_row],
            [{"status": "processed", "n": 1, "bl": 0}],  # admin list
            [
                {
                    "title": "Episode 1",
                    "podcast_name": "PAL",
                    "source_name": "SRC",
                    "site": "youtube",
                    "status": "processed",
                    "publication_date": date(2026, 1, 1),
                    "duration_seconds": 100.0,
                    "blacklisted": False,
                    "error_message": None,
                    "video_id": "v1",
                    "created_at": None,
                    "updated_at": None,
                }
            ],  # export
            [
                {
                    "id": valid_uuid,
                    "status": "discovered",
                    "title": "Episode 1",
                    "blacklisted": False,
                }
            ],
        ],
        fetchrow_results=[
            {"count": 1},  # list total
            {"title": "Old", "publication_date": None, "duration_seconds": None},  # update lookup
            {"id": 21},  # update audit
            {"id": 22},  # bulk audit
        ],
        execute_result="UPDATE 1",
    )
    set_pool(pool)
    async with client() as c:
        listed = await c.get(
            "/admin/episodes?status=processed&podcast_id=pal&sort=title", headers=auth_headers
        )
        exported = await c.get("/admin/episodes/export?q=Episode", headers=auth_headers)
        updated = await c.post(
            f"/admin/episodes/{EPISODE1_ID}/update",
            json={"title": "New title", "publication_date": "2026-02-02", "duration_seconds": 125},
            headers=auth_headers,
        )
        invalid_bulk = await c.post(
            "/admin/episodes/bulk-action",
            json={"action": "nope", "episode_ids": [valid_uuid]},
            headers=auth_headers,
        )
        bulk = await c.post(
            "/admin/episodes/bulk-action",
            json={"action": "blacklist", "episode_ids": [valid_uuid, "bad-id"]},
            headers=auth_headers,
        )
    assert listed.status_code == 200
    assert listed.json()["episodes"][0]["id"] == "e1"
    assert listed.json()["counts"]["processed"] == 1
    assert exported.status_code == 200
    assert "Episode 1" in exported.text
    assert updated.status_code == 200
    assert any(
        args[0] == "New title" for sql, args in pool.execute_calls if "UPDATE episodes" in sql
    )
    assert invalid_bulk.status_code in (400, 422)
    assert bulk.status_code == 200
    body = bulk.json()
    assert body["queued"] == 1
    assert any(r["id"] == "bad-id" and not r["ok"] for r in body["results"])


@pytest.mark.asyncio
async def test_admin_podcast_and_source_crud(monkeypatch, auth_headers, set_pool):
    monkeypatch.setattr(caches, "bust_podcasts_cache", lambda: None)

    async def fake_cancel_source(*args, **kwargs):
        return None

    async def fake_cancel_podcast(*args, **kwargs):
        return None

    monkeypatch.setattr(main, "cancel_jobs_for_source", fake_cancel_source)
    monkeypatch.setattr(main, "cancel_jobs_for_podcast", fake_cancel_podcast)

    now = datetime(2026, 1, 1, tzinfo=UTC)
    pool = FakePool(
        fetch_results=[
            [
                {
                    "id": "pal",
                    "display_name": "PAL",
                    "enabled": True,
                    "display_order": 1,
                    "priority": 0,
                    "source_count": 1,
                    "total": 2,
                    "discovered": 0,
                    "downloading": 0,
                    "processed": 2,
                    "failed": 0,
                    "orphaned": 0,
                    "blacklisted": 0,
                }
            ],
            [
                {
                    "id": "s1",
                    "podcast_id": "pal",
                    "name": "Source",
                    "site": "rss",
                    "url": source_urls.encrypt_source_url("https://feed.example/x?token=t", "s1"),
                    "enabled": True,
                    "filters": '{"title_exclude":["trailer"]}',
                    "episode_count": 2,
                    "processed": 2,
                    "problems": 0,
                    "last_discover_status": "completed",
                    "last_discover_at": now,
                    "last_discover_error": None,
                }
            ],
        ],
        fetchrow_results=[
            {"id": 30},
            {"id": 31},
            {"id": 32},  # create/update/delete podcast audits
            {"id": "source-1"},
            {"id": 33},  # create source + audit
            {"podcast_id": "pal"},
            {"id": 34},  # update source + audit
            {"id": 35},  # delete source audit
        ],
        execute_result="DELETE 1",
    )
    set_pool(pool)

    async with client() as c:
        podcasts = await c.get("/admin/podcasts", headers=auth_headers)
        created = await c.post(
            "/admin/podcasts",
            json={"id": "new-pod", "display_name": "New", "enabled": True},
            headers=auth_headers,
        )
        updated = await c.put(
            "/admin/podcasts/pal",
            json={"display_name": "Renamed", "enabled": False, "display_order": 3, "priority": 1},
            headers=auth_headers,
        )
        ordered = await c.put(
            "/admin/podcasts/order", json={"ids": ["b", "a"]}, headers=auth_headers
        )
        deleted = await c.delete("/admin/podcasts/pal", headers=auth_headers)
        create_source = await c.post(
            "/admin/podcasts/pal/sources",
            json={
                "name": "YT",
                "site": "youtube",
                "url": "https://youtu.be/abc123?list=PL99",
                "enabled": True,
                "filters": {"title_exclude": ["trailer"]},
            },
            headers=auth_headers,
        )
        update_source = await c.put(
            f"/admin/sources/{SOURCE1_ID}",
            json={
                "name": "RSS",
                "site": "rss",
                "url": "https://feed.example/new",
                "enabled": True,
                "filters": {},
            },
            headers=auth_headers,
        )
        delete_source = await c.delete(f"/admin/sources/{SOURCE1_ID}", headers=auth_headers)

    assert podcasts.status_code == 200
    assert podcasts.json()[0]["sources"][0]["filters"] == {"title_exclude": ["trailer"]}
    assert podcasts.json()[0]["sources"][0]["url"] == "https://feed.example/x?token=t"
    assert podcasts.json()[0]["sources"][0]["last_discover_at"].startswith("2026-01-01")
    assert created.json() == {"status": "created", "id": "new-pod"}
    assert updated.json() == {"status": "updated"}
    assert ordered.json()["count"] == 2
    assert deleted.json() == {"status": "deleted"}
    assert create_source.status_code == 200
    create_args = [args for sql, args in pool.fetchrow_calls if "INSERT INTO sources" in sql][0]
    inserted_id = create_args[0]
    inserted_url = create_args[4]
    assert inserted_url.startswith("enc:v1:")
    assert "youtube.com" not in inserted_url
    assert (
        source_urls.decrypt_source_url(inserted_url, inserted_id)
        == "https://www.youtube.com/playlist?list=PL99"
    )
    update_args = [args for sql, args in pool.fetchrow_calls if "UPDATE sources" in sql][0]
    assert update_args[2].startswith("enc:v1:")
    assert "feed.example" not in update_args[2]
    assert source_urls.decrypt_source_url(update_args[2], SOURCE1_ID) == "https://feed.example/new"
    assert update_source.json() == {"status": "updated"}
    assert delete_source.json() == {"status": "deleted"}


@pytest.mark.asyncio
async def test_admin_audit_list_and_undo(monkeypatch, auth_headers, set_pool):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    audit_row = {
        "id": 1,
        "created_at": now,
        "action": "job.prioritize",
        "target_type": "job",
        "target_id": "j1",
        "detail": {},
        "undo": {"job_id": "j1", "previous_priority": 0},
        "undone_at": None,
    }
    pool = FakePool(
        fetch_results=[[audit_row]],
        fetchrow_results=[audit_row, {"id": 2}],
        execute_result="UPDATE 1",
    )
    set_pool(pool)
    async with client() as c:
        listed = await c.get("/admin/audit?limit=10", headers=auth_headers)
        undone = await c.post("/admin/audit/1/undo", headers=auth_headers)
    assert listed.status_code == 200
    assert listed.json()[0]["action"] == "job.prioritize"
    assert listed.json()[0]["undoable"] is True
    assert undone.json() == {"status": "undone", "audit_id": 1}
    assert any("UPDATE admin_audit SET undone_at" in sql for sql, _ in pool.execute_calls)


@pytest.mark.asyncio
async def test_admin_analytics_get_and_purge(monkeypatch, auth_headers, set_pool):
    calls = []

    async def fake_dashboard(**kwargs):
        calls.append(kwargs)
        return {"totals": {"searches": 3}}

    async def fake_purge():
        return {"analytics_search_daily": 1}

    monkeypatch.setattr(main.analytics, "dashboard", fake_dashboard)
    monkeypatch.setattr(main.analytics, "purge_all", fake_purge)
    set_pool(FakePool(fetchrow_results=[{"id": 41}]))
    async with client() as c:
        got = await c.get(
            "/admin/analytics?days=7&min_query_count=2&limit=10", headers=auth_headers
        )
        purged = await c.delete("/admin/analytics", headers=auth_headers)
    assert got.json() == {"totals": {"searches": 3}}
    assert calls == [{"days": 7, "min_query_count": 2, "limit": 10}]
    assert purged.json() == {"status": "ok", "deleted": {"analytics_search_daily": 1}}


@pytest.mark.asyncio
async def test_admin_discovery_and_source_rebind_routes(monkeypatch, auth_headers, set_pool):
    scheduled = []

    def fake_create_task(coro):
        scheduled.append(coro)
        coro.close()
        return None

    async def fake_run_discovery(**kwargs):
        return {"job_ids": ["job-1"], **kwargs}

    async def fake_preview(source_id, **kwargs):
        return "job-2"

    async def fake_apply(source_id, job_id, auto_queue=True):
        return {"matched": 1, "added": 2}

    monkeypatch.setattr(main.asyncio, "create_task", fake_create_task)
    monkeypatch.setattr(main, "run_discovery", fake_run_discovery)
    monkeypatch.setattr(main, "preview_source_change", fake_preview)
    monkeypatch.setattr(main, "apply_source_rebind", fake_apply)
    set_pool(FakePool(fetchrow_results=[{"id": i} for i in range(50, 60)]))
    async with client() as c:
        discover = await c.post("/admin/discover?podcast_id=pal&dry_run=true", headers=auth_headers)
        tested = await c.post(f"/admin/sources/{SOURCE1_ID}/test", headers=auth_headers)
        preview = await c.post(
            f"/admin/sources/{SOURCE1_ID}/preview-url",
            json={"url": "https://youtube.com/@x", "site": "youtube"},
            headers=auth_headers,
        )
        bad_site = await c.post(
            f"/admin/sources/{SOURCE1_ID}/preview-url",
            json={"url": "https://x", "site": "ftp"},
            headers=auth_headers,
        )
        applied = await c.post(
            f"/admin/sources/{SOURCE1_ID}/apply-url",
            json={"job_id": APPLY_JOB_ID},
            headers=auth_headers,
        )
        missing_job = await c.post(
            f"/admin/sources/{SOURCE1_ID}/apply-url", json={}, headers=auth_headers
        )
    assert discover.status_code == 200
    assert discover.json()["status"] == "started"
    assert len(scheduled) == 1
    assert tested.json()["job_id"] == "job-1"
    assert preview.json()["job_id"] == "job-2"
    assert bad_site.status_code == 422
    assert applied.json() == {"status": "applied", "matched": 1, "added": 2}
    assert missing_job.status_code == 422


@pytest.mark.asyncio
async def test_admin_episode_process_retry_blacklist_and_delete(
    monkeypatch, auth_headers, set_pool
):
    async def fake_queue(ids):
        return len(ids)

    async def fake_cancel(*args, **kwargs):
        return None

    async def fake_b2_delete(*args, **kwargs):
        return None

    monkeypatch.setattr(main, "queue_episodes_for_processing", fake_queue)
    monkeypatch.setattr(main, "cancel_process_job", fake_cancel)
    monkeypatch.setattr(main, "b2_delete_transcript", fake_b2_delete)

    pool = FakePool(
        fetchrow_results=[
            {"status": "discovered", "title": "Ep"},
            {"id": 61},  # process
            {"status": "failed", "title": "Ep"},
            {"id": 62},  # retry
            {"status": "discovered", "error_message": None, "blacklisted": False},
            {"id": 63},  # blacklist
            {"id": "e1", "title": "Ep", "status": "processed"},
            {"id": 64},  # delete + audit
        ],
        execute_result="UPDATE 1",
    )
    set_pool(pool)
    async with client() as c:
        process = await c.post(f"/admin/episodes/{EPISODE1_ID}/process", headers=auth_headers)
        retry = await c.post(f"/admin/episodes/{EPISODE1_ID}/retry", headers=auth_headers)
        blacklist = await c.post(f"/admin/episodes/{EPISODE1_ID}/blacklist", headers=auth_headers)
        delete = await c.post(f"/admin/episodes/{EPISODE1_ID}/delete", headers=auth_headers)
    assert process.json()["status"] == "queued"
    assert retry.json()["status"] == "queued"
    assert blacklist.json()["status"] == "blacklisted"
    assert delete.json()["status"] == "deleted"
    assert any("DELETE FROM episodes" in sql for sql, _ in pool.execute_calls)
