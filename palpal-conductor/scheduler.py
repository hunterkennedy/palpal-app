"""Conductor scheduler, dispatch loop, processing pause/resume and run state."""

import asyncio
import contextlib
import logging
import os
from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

import analytics
import db
import job_queue
import pipeline_settings as settings

logger = logging.getLogger(__name__)

_scheduler = AsyncIOScheduler(
    job_defaults={
        "coalesce": True,
        "max_instances": 1,
        "misfire_grace_time": 300,
    }
)
_dispatch_wakeup = asyncio.Event()
_dispatch_task: asyncio.Task | None = None
_consecutive_failures = 0
_AUTO_PAUSE_FAILURE_THRESHOLD = 5
_CONSECUTIVE_FAILURES_KEY = "consecutive_failures"

# Gates whether a worker can claim a 'process' job (see /worker/jobs/next).
# Deliberately independent of the APScheduler instance below — pausing this
# no longer stops the discovery cron or the stuck-job reclaim sweep, both of
# which should keep running regardless of whether processing is paused.
# In-memory source of truth; persisted to the 'processing_paused' setting
# only so it survives a conductor restart.
_processing_paused = False

# How often the dispatcher re-sweeps for discovered episodes even without an
# explicit wakeup — catches episodes reset by a rate-limit/backoff failure.
_SWEEP_INTERVAL_SECONDS = 300.0

DEFAULT_DISCOVERY_CRON = "0 */6 * * *"
_SCHEDULER_TIMEZONE = "America/Los_Angeles"


def wakeup_worker() -> None:
    """Signal the dispatcher to sweep for discovered episodes needing a process job."""
    _dispatch_wakeup.set()


async def _persist_consecutive_failures(count: int) -> None:
    """Persist the consecutive process-failure streak so it survives restarts."""
    pool = db.get_pool()
    await pool.execute(
        """INSERT INTO settings (key, value) VALUES ($1, $2)
           ON CONFLICT (key) DO UPDATE SET value=$2, updated_at=NOW()""",
        _CONSECUTIVE_FAILURES_KEY,
        str(max(0, int(count))),
    )


async def _check_consecutive_failure(episode_id: str) -> None:
    """Increment the failure counter and auto-pause processing if threshold is hit.

    The streak is persisted in settings so a conductor restart does not reset
    the auto-pause safety net; each update is a single-row upsert.
    """
    global _consecutive_failures, _processing_paused
    pool = db.get_pool()
    row = await pool.fetchrow("SELECT status FROM episodes WHERE id = $1::uuid", episode_id)
    if row and row["status"] == "failed":
        _consecutive_failures += 1
        if _consecutive_failures >= _AUTO_PAUSE_FAILURE_THRESHOLD:
            logger.warning(
                "Auto-pausing processing after %d consecutive failures", _consecutive_failures
            )
            _processing_paused = True
            await _persist_processing_paused(True)
            _consecutive_failures = 0
            await _persist_consecutive_failures(0)
        else:
            await _persist_consecutive_failures(_consecutive_failures)
    else:
        if _consecutive_failures != 0:
            _consecutive_failures = 0
            await _persist_consecutive_failures(0)


# --------------------------------------------------------------------------- #
# Dispatch loop                                                                #
# --------------------------------------------------------------------------- #


async def dispatch_worker() -> None:
    """Background loop: sweeps for discovered episodes on wakeup or on a fixed interval."""
    while True:
        try:
            _dispatch_wakeup.clear()

            if not _processing_paused:
                await job_queue.sync_process_jobs()

            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(_dispatch_wakeup.wait(), timeout=_SWEEP_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(f"Dispatch worker unhandled error: {exc}")
            await asyncio.sleep(5)


def start_dispatch_worker() -> None:
    global _dispatch_task
    _dispatch_task = asyncio.create_task(dispatch_worker(), name="dispatch-worker")
    logger.info("Dispatch worker started")


async def stop_dispatch_worker(timeout: float = 5.0) -> None:
    """Cancel the dispatch loop and wait for it to finish (bounded by timeout)."""
    global _dispatch_task
    task = _dispatch_task
    _dispatch_task = None
    if task is None:
        logger.info("Dispatch worker stopped")
        return
    if not task.done():
        task.cancel()
        done, pending = await asyncio.wait({task}, timeout=timeout)
        if pending:
            logger.warning("Dispatch worker did not stop within %.1fs", timeout)
        elif task in done and not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.error("Dispatch worker exited with error: %s", exc)
    elif not task.cancelled():
        # Consume any exception so asyncio does not warn about it.
        exc = task.exception()
        if exc is not None:
            logger.error("Dispatch worker exited with error: %s", exc)
    logger.info("Dispatch worker stopped")


def get_dispatch_status() -> dict:
    """Status of conductor's own dispatch loop — NOT the remote blurb worker
    (see worker_status.get_worker_status for that). Named distinctly so the
    two don't get confused when both end up in the same /admin/live payload."""
    active = 1 if _dispatch_task and not _dispatch_task.done() else 0
    return {"active": active, "capacity": 1}


# --------------------------------------------------------------------------- #
# Startup / reclaim                                                           #
# --------------------------------------------------------------------------- #


async def recover_interrupted_downloads() -> None:
    """
    On startup, reset any episode stuck in 'downloading' that has no live
    process job back to 'discovered'.

    Unlike the old design (where conductor downloaded audio and blurb fetched
    it over HTTP), blurb now downloads and holds audio locally — an in-flight
    claimed job safely survives a conductor restart and will post its result
    back whenever conductor comes back up. Nothing needs to be cancelled here.
    """
    pool = db.get_pool()
    result = await pool.execute(
        """
        UPDATE episodes
        SET status = 'discovered', error_message = 'Reset: no active process job found'
        WHERE status = 'downloading' AND blacklisted = FALSE
          AND NOT EXISTS (
              SELECT 1 FROM jobs j
              WHERE j.kind = 'process' AND j.status IN ('pending', 'claimed')
                AND j.episode_id = episodes.id
          )
        """
    )
    n = int(result.split()[-1])
    if n:
        logger.warning(
            "Startup recovery: %d episode(s) stuck in 'downloading' reset to discovered", n
        )
    else:
        logger.info("Startup recovery: no orphaned in-flight episodes found")


async def reclaim_stuck_jobs() -> None:
    """
    Reset jobs stuck in 'claimed' with no recent progress (2+ hours since claim
    or last progress report) back to 'pending' — a blurb worker likely died
    mid-job without reporting back. Jobs that already used up their attempt
    budget are marked failed instead of looping forever. Then reset any
    'downloading' episode left with no live job. Runs every 30 minutes.
    """
    pool = db.get_pool()
    max_attempts = int(os.environ.get("JOB_MAX_ATTEMPTS", "3"))
    exhausted = await pool.execute(
        """
        UPDATE jobs
        SET status = 'failed', error = 'Reclaim: exceeded maximum attempts',
            error_type = 'max_attempts'
        WHERE status = 'claimed'
          AND COALESCE(progress_at, claimed_at) < now() - interval '2 hours'
          AND attempts >= $1
        """,
        max_attempts,
    )
    exhausted_n = int(exhausted.split()[-1])
    if exhausted_n:
        logger.warning(
            "Marked %d stuck job(s) failed after exceeding %d attempt(s)",
            exhausted_n,
            max_attempts,
        )
    result = await pool.execute(
        """
        UPDATE jobs SET status = 'pending'
        WHERE status = 'claimed'
          AND COALESCE(progress_at, claimed_at) < now() - interval '2 hours'
          AND attempts < $1
        """,
        max_attempts,
    )
    n = int(result.split()[-1])
    if n:
        logger.warning(f"Reclaimed {n} stuck job(s) back to pending")
    else:
        logger.info("No stuck jobs found")

    await recover_interrupted_downloads()
    await _record_job_run("last_reclaim_run")


# --------------------------------------------------------------------------- #
# Scheduler                                                                    #
# --------------------------------------------------------------------------- #


async def _persist_processing_paused(paused: bool) -> None:
    pool = db.get_pool()
    await pool.execute(
        """INSERT INTO settings (key, value) VALUES ('processing_paused', $1)
           ON CONFLICT (key) DO UPDATE SET value=$1, updated_at=NOW()""",
        "true" if paused else "false",
    )


async def _record_job_run(key: str) -> None:
    pool = db.get_pool()
    await pool.execute(
        """INSERT INTO settings (key, value) VALUES ($1, $2)
           ON CONFLICT (key) DO UPDATE SET value=$2, updated_at=NOW()""",
        key,
        datetime.now(UTC).isoformat(),
    )


async def scheduled_discovery() -> None:
    """Scheduled wrapper — skipped when auto_discover is off."""
    if not await settings.get("auto_discover"):
        logger.info("Scheduled discovery skipped (auto_discover=false)")
        return
    await job_queue.run_discovery(auto_queue=True)
    await _record_job_run("last_discovery_run")


async def purge_job_history() -> int:
    """Delete finished jobs older than the configured retention window."""
    days = await settings.get_int("job_history_retention_days", default=0)
    if days <= 0:
        return 0
    pool = db.get_pool()
    result = await pool.execute(
        """
        DELETE FROM jobs
        WHERE status IN ('completed', 'failed')
          AND COALESCE(finished_at, created_at) < now() - ($1::int * interval '1 day')
        """,
        days,
    )
    deleted = int(result.split()[-1])
    if deleted:
        logger.info("Retention: purged %d job(s) older than %d days", deleted, days)
        await _record_job_run("last_history_purge")
    return deleted


def _discovery_trigger(cron: str) -> CronTrigger:
    return CronTrigger.from_crontab(cron, timezone=_SCHEDULER_TIMEZONE)


async def reschedule_discovery(cron: str | None) -> str:
    """Apply a cron expression to the live discovery job.

    Returns the expression actually applied (falls back to the default if the
    stored value is invalid).
    """
    expression = (cron or "").strip() or DEFAULT_DISCOVERY_CRON
    try:
        trigger = _discovery_trigger(expression)
    except Exception as exc:
        logger.warning("Invalid discovery schedule %r (%s); using default", expression, exc)
        expression = DEFAULT_DISCOVERY_CRON
        trigger = _discovery_trigger(expression)

    if _scheduler.get_job("discovery"):
        _scheduler.reschedule_job("discovery", trigger=trigger)
    else:
        _scheduler.add_job(scheduled_discovery, trigger=trigger, id="discovery")
    logger.info("Discovery schedule set to %s (%s)", expression, _SCHEDULER_TIMEZONE)
    return expression


async def start_scheduler() -> None:
    global _processing_paused, _consecutive_failures
    pool = db.get_pool()
    rows = await pool.fetch(
        "SELECT key, value FROM settings WHERE key IN "
        "('processing_paused', 'consecutive_failures', 'last_discovery_run', "
        "'last_reclaim_run', 'discovery_schedule')"
    )
    state = {row["key"]: row["value"] for row in rows}

    _processing_paused = state.get("processing_paused", "false").lower() == "true"
    try:
        _consecutive_failures = max(0, int(state.get(_CONSECUTIVE_FAILURES_KEY, "0")))
    except TypeError, ValueError:
        _consecutive_failures = 0
    now = datetime.now(UTC)

    def _next_run(last_key: str, **delta_kwargs) -> datetime:
        last_str = state.get(last_key)
        if last_str:
            try:
                last = datetime.fromisoformat(last_str)
                candidate = last + timedelta(**delta_kwargs)
                if candidate > now:
                    return candidate
            except ValueError:
                pass
        return now + timedelta(**delta_kwargs)

    await reschedule_discovery(state.get("discovery_schedule"))
    _scheduler.add_job(
        reclaim_stuck_jobs,
        "interval",
        minutes=30,
        id="reclaim",
        next_run_time=_next_run("last_reclaim_run", minutes=30),
    )
    _scheduler.add_job(
        purge_job_history,
        "interval",
        hours=6,
        id="history-purge",
    )
    _scheduler.add_job(
        analytics.purge_old_analytics,
        "interval",
        hours=24,
        id="analytics-purge",
        next_run_time=now + timedelta(minutes=10),
    )
    # The scheduler itself always runs — the discovery cron (gated by its own
    # auto_discover check) and the reclaim sweep are unrelated to whether
    # processing is paused, and should never stop as a side effect of it.
    _scheduler.start()
    logger.info(
        "Scheduler started (discovery=%s, reclaim every 30min); processing %s",
        state.get("discovery_schedule") or DEFAULT_DISCOVERY_CRON,
        "paused" if _processing_paused else "running",
    )


def _scheduler_pending_futures() -> set:
    pending: set = set()
    executors = getattr(_scheduler, "_executors", None) or {}
    if isinstance(executors, dict):
        for executor in executors.values():
            futures = getattr(executor, "_pending_futures", None) or ()
            for future in futures:
                if not getattr(future, "done", lambda: True)():
                    pending.add(future)
    return pending


class _SchedulerShutdownAwaitable:
    """Awaitable returned by ``stop_scheduler()`` so both sync and async callers work."""

    def __init__(self, pending: set, timeout: float = 5.0):
        self._pending = pending
        self._timeout = timeout

    def __await__(self):
        return self._drain().__await__()

    async def _drain(self) -> None:
        # Let AsyncIOScheduler's call_soon_threadsafe shutdown callback run so it
        # cancels pending job futures before we wait on them.
        await asyncio.sleep(0)
        waits = {f for f in self._pending if isinstance(f, asyncio.Future) and not f.done()}
        if not waits:
            return
        for future in waits:
            future.cancel()
        done, still_pending = await asyncio.wait(waits, timeout=self._timeout)
        if still_pending:
            logger.warning(
                "%d scheduled job(s) did not stop within %.1fs",
                len(still_pending),
                self._timeout,
            )
        for future in done:
            if future.cancelled():
                continue
            with contextlib.suppress(Exception):
                future.exception()


def stop_scheduler(timeout: float = 5.0) -> _SchedulerShutdownAwaitable:
    """Ask APScheduler to shut down and cancel its pending job futures.

    APScheduler's AsyncIOScheduler schedules shutdown on the event loop, so a
    sync call starts shutdown immediately; optionally ``await`` the returned
    awaitable (as the app lifespan does) to drain cancelled job futures.
    """
    pending = _scheduler_pending_futures()
    if getattr(_scheduler, "running", False):
        try:
            _scheduler.shutdown(wait=False)
        except Exception:
            logger.exception("Failed to stop scheduler")
    return _SchedulerShutdownAwaitable(pending, timeout)


async def shutdown_scheduler(timeout: float = 5.0) -> None:
    """Stop the scheduler and drain any in-flight scheduled jobs."""
    await stop_scheduler(timeout=timeout)


def is_processing_paused() -> bool:
    """Whether a 'process' job can currently be claimed — checked by
    /worker/jobs/next. Does not affect 'discover' jobs or the scheduler."""
    return _processing_paused


def get_scheduler_status() -> dict:
    """Return processing-paused state, scheduled-job next-run times, and
    conductor's own dispatch-loop status (distinct from the remote blurb
    worker's status)."""
    jobs = []
    for job in _scheduler.get_jobs():
        jobs.append(
            {
                "id": job.id,
                "next_run": job.next_run_time.isoformat() if job.next_run_time else None,
            }
        )
    return {
        "running": _scheduler.running,
        "processing_paused": _processing_paused,
        "consecutive_failures": _consecutive_failures,
        "jobs": jobs,
        "dispatch": get_dispatch_status(),
    }


async def pause_processing() -> None:
    """Stop 'process' jobs from being claimed. Does not touch the scheduler —
    discovery and reclaim keep running; manual discovery keeps working too."""
    global _processing_paused
    _processing_paused = True
    await _persist_processing_paused(True)
    logger.info("Processing paused via admin")


async def resume_processing() -> None:
    global _consecutive_failures, _processing_paused
    _consecutive_failures = 0
    _processing_paused = False
    await _persist_processing_paused(False)
    await _persist_consecutive_failures(0)
    wakeup_worker()
    logger.info("Processing resumed via admin")
