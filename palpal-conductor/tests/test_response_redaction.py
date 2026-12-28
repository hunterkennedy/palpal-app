"""Legacy/stored worker errors and progress are redacted at response boundaries."""

from datetime import UTC, datetime

import httpx
import pytest

import helpers
import main
from tests.fakes import FakePool

SECRET_URL = "https://feeds.example/private/token123?token=supersecret"
EPISODE_ID = "00000000-0000-0000-0000-0000000000e1"


def client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app),
        base_url="http://test",
    )


@pytest.fixture
def admin_headers(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "admin-secret")
    return {"Authorization": "Bearer admin-secret"}


def assert_no_secret(value):
    import json

    serialized = json.dumps(value)
    assert "supersecret" not in serialized
    assert "token123" not in serialized
    assert "https://feeds.example/[redacted]" in serialized


def test_job_payload_redacts_error_and_nested_progress():
    payload = helpers._job_payload(
        {
            "id": "j1",
            "error": f"failed fetching {SECRET_URL}",
            "progress": {
                "stage": f"stage {SECRET_URL}",
                "detail": f"detail {SECRET_URL}",
                "nested": [f"x {SECRET_URL}"],
            },
        }
    )
    assert_no_secret(payload)


@pytest.mark.asyncio
async def test_admin_attention_and_search_redact_job_and_episode_errors(monkeypatch, admin_headers):
    attention_row = {
        "id": EPISODE_ID,
        "title": "Broken",
        "status": "failed",
        "error_message": f"network error {SECRET_URL}",
        "updated_at": None,
        "blacklisted": False,
        "site": "rss",
        "source_name": "SRC",
        "podcast_id": "pal",
        "podcast_name": "PAL",
    }
    pool = FakePool(
        fetchrow_results=[None],
        fetch_results=[
            [attention_row],
            [],
            [],
            [
                {
                    "id": "j1",
                    "kind": "discover",
                    "status": "failed",
                    "error": f"job failed {SECRET_URL}",
                    "episode_title": None,
                    "source_name": "SRC",
                }
            ],
        ],
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        attention = await c.get("/admin/attention", headers=admin_headers)
        search = await c.get("/admin/search?q=broken", headers=admin_headers)
    assert attention.status_code == 200
    assert search.status_code == 200
    assert_no_secret(attention.json())
    assert_no_secret(search.json()["jobs"][0])


@pytest.mark.asyncio
async def test_admin_episode_list_and_detail_redact_error_and_progress(monkeypatch, admin_headers):
    episode_row = {
        "id": EPISODE_ID,
        "video_id": "v1",
        "title": "Episode",
        "publication_date": None,
        "status": "failed",
        "error_message": f"download failed {SECRET_URL}",
        "blacklisted": False,
        "podcast_id": "pal",
        "podcast_name": "PAL",
        "source_name": "SRC",
        "site": "rss",
        "duration_seconds": 100.0,
        "created_at": None,
        "updated_at": None,
        "active_job_id": "j1",
        "active_job_status": "claimed",
        "active_job_worker": "w1",
        "active_job_claimed_at": None,
        "active_job_created_at": None,
        "active_job_progress": {
            "stage": f"download {SECRET_URL}",
            "detail": f"detail {SECRET_URL}",
        },
        "active_job_attempts": 1,
        "active_job_priority": 0,
    }
    list_pool = FakePool(
        fetch_results=[[episode_row], [{"status": "failed", "n": 1, "bl": 0}]],
        fetchrow_results=[{"count": 1}],
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: list_pool)
    async with client() as c:
        listed = await c.get("/admin/episodes", headers=admin_headers)
    assert listed.status_code == 200
    assert_no_secret(listed.json())

    detail_episode = {
        "id": EPISODE_ID,
        "video_id": "v1",
        "title": "Episode",
        "publication_date": None,
        "status": "failed",
        "error_message": f"download failed {SECRET_URL}",
        "blacklisted": False,
        "duration_seconds": 100.0,
        "created_at": None,
        "updated_at": None,
        "source_id": "s1",
        "source_name": "SRC",
        "site": "rss",
        "podcast_id": "pal",
        "podcast_name": "PAL",
        "chunk_count": 0,
        "word_count": 0,
        "first_chunk_at": None,
        "last_chunk_at": None,
    }
    detail_job = {
        "id": "j1",
        "kind": "process",
        "status": "failed",
        "error": f"job failed {SECRET_URL}",
        "error_type": "other",
        "attempts": 1,
        "priority": 0,
        "progress": {"stage": f"stage {SECRET_URL}", "detail": f"detail {SECRET_URL}"},
        "progress_at": None,
        "created_at": None,
        "claimed_at": None,
        "finished_at": None,
        "claimed_by_worker": "w1",
    }
    detail_pool = FakePool(
        fetchrow_results=[detail_episode],
        fetch_results=[[detail_job], [], []],
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: detail_pool)
    async with client() as c:
        detail = await c.get(f"/admin/episodes/{EPISODE_ID}", headers=admin_headers)
    assert detail.status_code == 200
    assert_no_secret(detail.json())


@pytest.mark.asyncio
async def test_admin_podcasts_and_audit_redact_legacy_errors_and_details(
    monkeypatch, admin_headers
):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    podcast_row = {
        "id": "pal",
        "display_name": "PAL",
        "enabled": True,
        "display_order": 1,
        "priority": 0,
        "source_count": 1,
        "total": 0,
        "discovered": 0,
        "downloading": 0,
        "processed": 0,
        "failed": 0,
        "orphaned": 0,
        "blacklisted": 0,
    }
    source_row = {
        "id": "s1",
        "podcast_id": "pal",
        "name": "RSS",
        "site": "rss",
        "url": "https://feeds.example/source",
        "enabled": True,
        "filters": {},
        "episode_count": 0,
        "processed": 0,
        "problems": 0,
        "last_discover_status": "failed",
        "last_discover_at": now,
        "last_discover_error": f"discover failed {SECRET_URL}",
    }
    pool = FakePool(
        fetch_results=[
            [podcast_row],
            [source_row],
            [
                {
                    "id": 1,
                    "created_at": now,
                    "action": "episode.update",
                    "target_type": "episode",
                    "target_id": EPISODE_ID,
                    "detail": {"note": f"contact {SECRET_URL}"},
                    "undo": None,
                    "undone_at": None,
                }
            ],
        ]
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        podcasts = await c.get("/admin/podcasts", headers=admin_headers)
        audit = await c.get("/admin/audit", headers=admin_headers)
    assert podcasts.status_code == 200
    assert audit.status_code == 200
    assert_no_secret(podcasts.json())
    assert_no_secret(audit.json())


@pytest.mark.asyncio
async def test_admin_overview_recent_failures_redacts_errors(monkeypatch, admin_headers):
    async def fake_settings_get_all():
        return {}

    async def fake_worker_status():
        return {"connected": True, "workers": []}

    monkeypatch.setattr(main.pipeline_settings, "get_all", fake_settings_get_all)
    monkeypatch.setattr(main.worker_status, "get_worker_status", fake_worker_status)
    monkeypatch.setattr(
        main,
        "get_scheduler_status",
        lambda: {"running": True, "processing_paused": False},
    )
    counts_row = {
        "total": 0,
        "discovered": 0,
        "downloading": 0,
        "processed": 0,
        "failed": 0,
        "orphaned": 0,
        "blacklisted": 0,
        "blacklisted_flag": 0,
        "attention": 0,
    }
    throughput_row = {
        "completed_24h": 0,
        "process_completed_7d": 0,
        "avg_process_seconds": None,
        "avg_discover_seconds": None,
    }
    failure_row = {
        "id": "j1",
        "kind": "discover",
        "error": f"discover failed {SECRET_URL}",
        "error_type": "other",
        "finished_at": None,
        "created_at": None,
        "episode_title": None,
        "source_name": "SRC",
        "episode_podcast": None,
        "source_podcast": "PAL",
        "progress": {"detail": f"detail {SECRET_URL}"},
    }
    pool = FakePool(
        fetch_results=[
            [],
            [],
            [],
            [failure_row],
            [],
            [],
        ],
        fetchrow_results=[counts_row, throughput_row],
        fetchval_results=[0],
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    async with client() as c:
        res = await c.get("/admin/overview", headers=admin_headers)
    assert res.status_code == 200
    body = res.json()
    assert_no_secret(body["jobs"]["recent_failures"][0])
