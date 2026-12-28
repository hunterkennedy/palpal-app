"""Cross-process cache invalidation via the Postgres LISTEN/NOTIFY stream."""

import asyncio
import json
import threading
from typing import Any

import httpx
import pytest

import admin_events
import caches
import main
import pipeline_settings


def _seed_all_caches():
    caches.set_podcasts([{"id": "pal", "display_name": "Podcast About List"}])
    main._placeholders_cache = ["seed placeholder"]
    pipeline_settings._cache = {"auto_discover": True}
    pipeline_settings._int_cache = {"chunk_target_words": 50}
    pipeline_settings._string_cache = {"discovery_schedule": "0 * * * *"}


def _assert_all_caches_empty():
    assert caches.get_podcasts() is None
    assert main._placeholders_cache is None
    assert pipeline_settings._cache is None
    assert pipeline_settings._int_cache is None
    assert pipeline_settings._string_cache is None


@pytest.fixture(autouse=True)
def _clean_cache_and_listener_state():
    caches.bust_all_caches()
    main._placeholders_cache = None
    pipeline_settings._cache = None
    pipeline_settings._int_cache = None
    pipeline_settings._string_cache = None
    admin_events._subscribers.clear()
    admin_events._pending_tables.clear()
    yield
    caches.bust_all_caches()
    main._placeholders_cache = None
    pipeline_settings._cache = None
    pipeline_settings._int_cache = None
    pipeline_settings._string_cache = None
    admin_events._subscribers.clear()
    admin_events._pending_tables.clear()
    handle = admin_events._flush_handle
    if handle is not None:
        handle.cancel()
        admin_events._flush_handle = None
    admin_events._flush_delay = 0.0


def test_remote_notify_invalidates_caches_without_subscribers_or_event_loop():
    assert admin_events.subscriber_count() == 0
    _seed_all_caches()

    # Direct invocation from sync code (no running loop) must still bust.
    admin_events._on_notify(
        None,
        0,
        admin_events.CHANNEL,
        json.dumps({"table": "podcasts", "op": "UPDATE"}),
    )

    _assert_all_caches_empty()


@pytest.mark.parametrize("table", ["podcasts", "sources", "episodes", "settings", "PODCASTS", "*"])
def test_each_watched_table_invalidates_process_caches(table):
    _seed_all_caches()

    admin_events._on_notify(
        None,
        0,
        admin_events.CHANNEL,
        json.dumps({"table": table, "op": "UPDATE"}),
    )

    _assert_all_caches_empty()


def test_malformed_notify_payload_conservatively_invalidates():
    _seed_all_caches()

    admin_events._on_notify(None, 0, admin_events.CHANNEL, "not-json")

    _assert_all_caches_empty()


def test_unrelated_table_notification_leaves_caches_intact():
    _seed_all_caches()

    admin_events._on_notify(
        None,
        0,
        admin_events.CHANNEL,
        json.dumps({"table": "jobs", "op": "UPDATE"}),
    )

    assert caches.get_podcasts() == [{"id": "pal", "display_name": "Podcast About List"}]
    assert main._placeholders_cache == ["seed placeholder"]
    assert pipeline_settings._cache == {"auto_discover": True}
    assert pipeline_settings._int_cache == {"chunk_target_words": 50}
    assert pipeline_settings._string_cache == {"discovery_schedule": "0 * * * *"}


def test_remote_notify_from_worker_thread_is_safe_and_idempotent():
    _seed_all_caches()
    errors = []

    def worker():
        try:
            for _ in range(2):
                admin_events._on_notify(
                    None,
                    0,
                    admin_events.CHANNEL,
                    json.dumps({"table": "sources", "op": "UPDATE"}),
                )
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()

    assert errors == []
    _assert_all_caches_empty()


@pytest.mark.asyncio
async def test_notify_invalidates_immediately_and_still_fans_out_sse():
    _seed_all_caches()
    queue = admin_events.subscribe()
    assert queue is not None
    try:
        admin_events._on_notify(
            None,
            0,
            admin_events.CHANNEL,
            json.dumps({"table": "settings", "op": "UPDATE"}),
        )
        # The debounce must not delay cache invalidation.
        _assert_all_caches_empty()
        assert "settings" in admin_events._pending_tables

        payload = await asyncio.wait_for(queue.get(), timeout=1.0)
        event = json.loads(payload)
        assert event["tables"] == ["settings"]
    finally:
        admin_events.unsubscribe(queue)


@pytest.mark.asyncio
async def test_local_admin_cache_bust_is_immediate_without_notify(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "admin-secret")
    caches.set_podcasts([{"id": "pal", "display_name": "Podcast About List"}])
    assert caches.get_podcasts() is not None

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        res = await client.post(
            "/admin/podcasts/cache/bust",
            headers={"Authorization": "Bearer admin-secret"},
        )

    assert res.status_code == 200
    assert res.json() == {"status": "busted"}
    assert caches.get_podcasts() is None


@pytest.mark.asyncio
async def test_listen_loop_keepalive_ping_and_reconnect(monkeypatch):
    real_sleep = asyncio.sleep
    connects: list[tuple[int, str]] = []
    events: list[tuple[Any, ...]] = []
    sleeps: list[float] = []

    class FakeConn:
        def __init__(self, index):
            self.index = index
            self.closed = False

        def is_closed(self):
            return self.closed

        async def add_listener(self, channel, callback):
            events.append(("add", self.index, channel, callback))

        async def remove_listener(self, channel, callback):
            events.append(("remove", self.index, channel, callback))

        async def close(self):
            events.append(("close", self.index))

        async def fetchval(self, sql):
            events.append(("ping", self.index, sql))
            if self.index == 1:
                # Healthy keepalive ping, then simulate the server closing the
                # connection so the loop exits and reconnects.
                self.closed = True
                return 1
            raise ConnectionError("connection reset")

    async def fake_connect(dsn):
        index = len(connects) + 1
        connects.append((index, dsn))
        return FakeConn(index)

    async def fake_sleep(delay):
        sleeps.append(delay)
        if len(sleeps) >= 4:
            raise asyncio.CancelledError
        await real_sleep(0)

    monkeypatch.setenv("DATABASE_URL", "postgresql://test/db")
    monkeypatch.setattr(admin_events.asyncpg, "connect", fake_connect)
    monkeypatch.setattr(admin_events.asyncio, "sleep", fake_sleep)

    task = asyncio.create_task(admin_events._listen_loop())
    try:
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        if not task.done():
            task.cancel()

    assert len(connects) == 2
    adds = [event for event in events if event[0] == "add"]
    assert len(adds) == 2
    assert all(
        event[2] == admin_events.CHANNEL and event[3] is admin_events._on_notify for event in adds
    )
    assert any(event[0] == "ping" and event[2] == "SELECT 1" for event in events)
    assert any(event[0] == "remove" for event in events)
    assert any(event[0] == "close" for event in events)
    assert 5 in sleeps
    assert 3 in sleeps
