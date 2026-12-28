"""
Live change feed for the admin console.

Postgres statement-level triggers in migration 040 publish a NOTIFY on the
``palpal_admin`` channel for every table the console watches. A single
dedicated connection LISTENs for those notifications, coalesces bursts from a
bulk action, and fans out a tiny ``invalidate`` event to every connected SSE
client.

The event deliberately contains only table names, not rows: the console already
knows how to fetch exactly the page it is looking at, and row payloads would
mean re-implementing every query/authorisation rule in this module. The win over
the old 3-second polling loop is that work happens only when something actually
changed, and it arrives immediately.

The same notification stream also drives cross-process cache invalidation:
every conductor process runs this listener (started from ``main.lifespan``), so
a DB change made by another instance or a worker immediately clears this
process's caches even when there are no SSE subscribers. If a deployment runs
without the listener (e.g. a script that never starts the app lifespan), caches
still fall back to their TTLs and local admin mutations still bust immediately.
"""

import asyncio
import contextlib
import json
import logging
import threading
from datetime import UTC, datetime

import asyncpg

import caches
import db

logger = logging.getLogger(__name__)

CHANNEL = "palpal_admin"
_DEBOUNCE_SECONDS = 0.15
# High-frequency progress/heartbeat tables coalesce to a slower tick so a
# single active job doesn't fan out an SSE invalidation every few hundred ms.
_SLOW_DEBOUNCE_SECONDS = 1.5
_SLOW_TABLES = {"worker_heartbeats", "job_events"}
MAX_SUBSCRIBERS = 64

_subscribers: set[asyncio.Queue] = set()
_listener_task: asyncio.Task | None = None
_pending_tables: set[str] = set()
_flush_handle: asyncio.TimerHandle | None = None
_flush_delay: float = 0.0
_state_lock = threading.RLock()


def subscriber_count() -> int:
    return len(_subscribers)


def subscribe() -> asyncio.Queue | None:
    """Register an SSE client, or return None when the subscriber cap is reached."""
    if len(_subscribers) >= MAX_SUBSCRIBERS:
        return None
    queue: asyncio.Queue = asyncio.Queue(maxsize=64)
    _subscribers.add(queue)
    return queue


def unsubscribe(queue: asyncio.Queue) -> None:
    _subscribers.discard(queue)


def _flush() -> None:
    """Send one coalesced invalidation, then reset for the next burst."""
    global _flush_handle, _flush_delay
    with _state_lock:
        _flush_handle = None
        _flush_delay = 0.0
        tables = sorted(_pending_tables)
        _pending_tables.clear()
    if not tables or not _subscribers:
        return

    payload = {
        "tables": tables,
        "at": datetime.now(UTC).isoformat(),
    }
    encoded = json.dumps(payload)

    for queue in list(_subscribers):
        try:
            queue.put_nowait(encoded)
        except asyncio.QueueFull:
            # A client that has stopped reading must not block everyone else.
            # Drop its oldest pending event and keep the newest invalidation.
            with contextlib.suppress(asyncio.QueueEmpty):
                queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(encoded)


def _invalidate_caches(table: str) -> None:
    """Bust process-local caches for a remote DB change; never raises."""
    try:
        caches.invalidate_for_table(table)
    except Exception:
        logger.exception("Admin events: cache invalidation failed for table %s", table)


def _on_notify(conn, pid, channel, payload) -> None:
    """asyncpg LISTEN callback (runs on the event loop thread).

    Cache invalidation happens immediately for every process and does not
    depend on SSE subscribers or the debounce timer. The SSE flush is an
    additional, best-effort fan-out; a caller without a running event loop
    (e.g. a worker thread or synchronous test) still gets cache invalidation.
    """
    global _flush_handle, _flush_delay
    table = None
    try:
        data = json.loads(payload)
        if isinstance(data, dict):
            table = data.get("table")
    except Exception:
        pass
    if not isinstance(table, str) or not table:
        table = "*"

    _invalidate_caches(table)

    delay = _SLOW_DEBOUNCE_SECONDS if table in _SLOW_TABLES else _DEBOUNCE_SECONDS
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.debug("Admin events: no running event loop; skipped SSE flush for %s", table)
        return

    with _state_lock:
        _pending_tables.add(table)
        if _flush_handle is None:
            _flush_delay = delay
            _flush_handle = loop.call_later(delay, _flush)
        elif delay < _flush_delay:
            # A fast-changing table arrived while a slow flush was pending — bring
            # the flush forward rather than delaying the more important change.
            _flush_handle.cancel()
            _flush_delay = delay
            _flush_handle = loop.call_later(delay, _flush)


async def _listen_loop() -> None:
    """Own a dedicated LISTEN connection, reconnecting if it drops.

    Deliberately not taken from the query pool: a permanently-held pool slot
    would starve every other query if someone runs with DB_POOL_MAX=1.
    """
    while True:
        conn = None
        try:
            conn = await asyncpg.connect(dsn=db.get_database_url())
            await conn.add_listener(CHANNEL, _on_notify)
            logger.info("Admin events: listening on %s", CHANNEL)

            while not conn.is_closed():
                await asyncio.sleep(5)
                # Active ping detects half-open TCP connections that asyncpg
                # still reports as open but will never deliver notifications on.
                await conn.fetchval("SELECT 1")

            logger.warning("Admin events: listener connection closed, reconnecting")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Admin events: listener error (%s), retrying in 3s", exc)
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    await conn.remove_listener(CHANNEL, _on_notify)
                with contextlib.suppress(Exception):
                    await conn.close()
        await asyncio.sleep(3)


def start_listener() -> None:
    global _listener_task
    if _listener_task is None or _listener_task.done():
        _listener_task = asyncio.create_task(_listen_loop(), name="admin-events")
        logger.info("Admin events: listener starting")


async def stop_listener() -> None:
    global _listener_task, _flush_handle, _flush_delay
    with _state_lock:
        if _flush_handle is not None:
            _flush_handle.cancel()
            _flush_handle = None
        _flush_delay = 0.0
        _pending_tables.clear()
    if _listener_task is not None:
        _listener_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _listener_task
        _listener_task = None
    _subscribers.clear()
    logger.info("Admin events: listener stopped")
