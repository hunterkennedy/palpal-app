import asyncio
import csv
import inspect
import io
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from urllib.parse import parse_qs, urlparse

from config import validate_startup_config
from redaction import redact_text_urls
from url_validation import InvalidSourceUrl, validate_source_url

import asyncpg
import uvicorn
from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, Response, StreamingResponse

import admin_events
import analytics
import caches
import db
import pipeline_settings
import worker_status
from db_migrations import run_migrations
from auth import verify_admin_token, verify_worker_key
from observability import (
    MIGRATIONS_DIR,
    RequestIdMiddleware,
    collect_readiness,
    configure_logging,
    configure_uvicorn_logging,
)
from models import (
    AnalyticsFeatureEvent,
    AnalyticsOpenEvent,
    AnalyticsSearchEvent,
    BulkActionRequest,
    ChunkResult,
    ChunksResponse,
    EpisodeExistsResponse,
    PodcastResult,
    SearchResponse,
)
from pipeline import (
    run_discovery, wakeup_worker, cancel_process_job,
    start_scheduler, stop_scheduler, start_dispatch_worker, stop_dispatch_worker,
    get_scheduler_status, pause_processing, resume_processing, is_processing_paused,
    recover_interrupted_downloads,
    handle_discover_complete, handle_discover_fail,
    handle_process_complete, handle_process_fail,
    queue_episodes_for_processing,
    cancel_jobs_for_source, cancel_jobs_for_podcast,
    reschedule_discovery, purge_job_history,
    preview_source_change,
)
from source_rebind import SourceRebindError, apply_source_rebind
from activities.b2 import (
    delete_transcript as b2_delete_transcript,
    download_transcript as b2_download_transcript,
    upload_transcript as b2_upload_transcript,
)
from activities.process import process_transcript
from search_utils import (
    HighlightSpec,
    build_relaxed_plan,
    highlight_ranges,
    parse_query,
    render_highlights,
)

configure_logging()
logger = logging.getLogger(__name__)


class _HealthFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return "GET /health" not in record.getMessage()


class _AdminLiveFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return "GET /admin/live" not in record.getMessage()


class _SearchFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return "GET /search" not in record.getMessage()


BACKGROUND_TASK_SHUTDOWN_TIMEOUT = 10.0
_background_tasks: set[asyncio.Future] = set()


def _on_background_task_done(task: asyncio.Future) -> None:
    _background_tasks.discard(task)
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except Exception as exc:  # pragma: no cover - defensive
        logger.error("Background task %s raised while retrieving result: %s", _task_name(task), exc)
        return
    if exc is not None:
        logger.error(
            "Background task %s failed: %s",
            _task_name(task),
            exc,
            exc_info=(type(exc), exc, exc.__traceback__),
        )


def _task_name(task) -> str:
    get_name = getattr(task, "get_name", None)
    if callable(get_name):
        try:
            return str(get_name())
        except Exception:
            pass
    return repr(task)


def spawn_background_task(coro, *, name: str) -> asyncio.Task | None:
    """Create and track a named background task with strong references.

    The done callback removes the task from the registry and logs any unhandled
    exception so fire-and-forget tasks do not disappear silently.
    """
    task = asyncio.create_task(coro)
    if task is None:
        # Test doubles may monkeypatch asyncio.create_task to return None after
        # consuming/closing the coroutine.
        return None
    set_name = getattr(task, "set_name", None)
    if callable(set_name):
        set_name(name)
    if isinstance(task, asyncio.Future):
        _background_tasks.add(task)
        task.add_done_callback(_on_background_task_done)
    return task


async def shutdown_background_tasks(timeout: float | None = None) -> None:
    """Cancel and await all outstanding tracked background tasks."""
    limit = BACKGROUND_TASK_SHUTDOWN_TIMEOUT if timeout is None else timeout
    tasks = [
        task for task in list(_background_tasks)
        if isinstance(task, asyncio.Future) and not task.done()
    ]
    if not tasks:
        return
    for task in tasks:
        task.cancel()
    done, pending = await asyncio.wait(tasks, timeout=limit)
    _background_tasks.difference_update(done)
    for task in pending:
        logger.warning(
            "Background task %s did not finish within %.1fs of shutdown",
            _task_name(task), limit,
        )
    for task in done:
        if task.cancelled():
            continue
        try:
            task.exception()
        except Exception:
            pass


def get_background_task_status() -> dict:
    active = [t for t in _background_tasks if isinstance(t, asyncio.Future) and not t.done()]
    return {"active": len(active), "names": sorted(_task_name(t) for t in active)}


async def _maybe_await(value) -> None:
    if inspect.isawaitable(value):
        await value


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_startup_config()
    # Attach after uvicorn has initialised its own logging
    _access_logger = logging.getLogger("uvicorn.access")
    # Keep these filters idempotent in case lifespan runs more than once (tests).
    for _filter_cls in (_HealthFilter, _AdminLiveFilter, _SearchFilter):
        if not any(type(existing) is _filter_cls for existing in _access_logger.filters):
            _access_logger.addFilter(_filter_cls())
    # Ensure consistent formatting (JSON by default, LOG_FORMAT=text for local
    # development) regardless of how uvicorn was invoked. Privacy filters and
    # the client-IP-free access log fields are preserved.
    configure_logging()
    configure_uvicorn_logging()

    await db.init_pool()
    logger.info("DB pool initialised")
    await run_migrations()
    await recover_interrupted_rechunk_runs()
    await recover_interrupted_downloads()
    await start_scheduler()
    start_dispatch_worker()
    admin_events.start_listener()
    try:
        yield
    finally:
        try:
            await _maybe_await(admin_events.stop_listener())
        except Exception:
            logger.exception("Error stopping admin event listener")
        try:
            await _maybe_await(stop_dispatch_worker())
        except Exception:
            logger.exception("Error stopping dispatch worker")
        try:
            await _maybe_await(stop_scheduler())
        except Exception:
            logger.exception("Error stopping scheduler")
        try:
            await shutdown_background_tasks()
        except Exception:
            logger.exception("Error draining background tasks")
        try:
            await recover_interrupted_rechunk_runs()
        except Exception:
            logger.exception("Error marking interrupted rechunk runs")
        await db.close_pool()
        logger.info("Shutdown complete")


app = FastAPI(title="palpal-conductor", lifespan=lifespan)
app.add_middleware(RequestIdMiddleware)


def _forwarded_client_ip(request: Request) -> str | None:
    """Read the client IP forwarded by the frontend.

    The frontend already resolves the trustworthy last X-Forwarded-For hop.
    This value is used only for in-memory unique-searcher counting and is never
    logged or stored.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        if hops:
            return hops[-1]
    return request.client.host if request.client else None


# --------------------------------------------------------------------------- #
# Worker endpoints (pull-based transcription)                                 #
# --------------------------------------------------------------------------- #

MAX_WORKER_COMPLETE_BYTES = 64 * 1024 * 1024  # transcript JSON result cap

@app.get("/worker/jobs/next", tags=["worker"])
async def worker_next_job(
    _key: str = Depends(verify_worker_key),
    x_worker_id: str | None = Header(default=None),
):
    """Atomically claim the next pending job (discover or process). Returns 204 if none.

    If X-Worker-ID is supplied and that worker already has a claimed job, the job
    is reset to pending and immediately returned — transparently recovering from
    dropped connections without waiting for the scheduled reclaim.

    Falls back to a 10-minute time-based reclaim for workers without an ID.

    While processing is paused, 'process' jobs are skipped entirely — this is
    the one place that gate is actually enforced, so a pending process job
    (whether auto-dispatched, admin-queued, or left over from before the
    pause) truly cannot start, no matter how it got created. 'discover' jobs
    are unaffected: pausing stops the pipeline, not manual/scheduled discovery.
    """
    pool = db.get_pool()
    max_attempts = int(os.environ.get("JOB_MAX_ATTEMPTS", "3"))

    if x_worker_id:
        # If this worker already has a claimed job, something went wrong on its
        # last attempt. Reset it to pending so we can hand it straight back,
        # unless it has already exhausted its attempt budget.
        await pool.execute(
            """
            UPDATE jobs
            SET status = 'failed', error = 'Reclaim: exceeded maximum attempts',
                error_type = 'max_attempts'
            WHERE status = 'claimed' AND claimed_by_worker = $1 AND attempts >= $2
            """,
            x_worker_id, max_attempts,
        )
        await pool.execute(
            """
            UPDATE jobs
            SET status = 'pending'
            WHERE status = 'claimed' AND claimed_by_worker = $1 AND attempts < $2
            """,
            x_worker_id, max_attempts,
        )
    else:
        # Fallback time-based reclaim for workers that don't send an ID. Uses
        # the same 2-hour no-progress window as the scheduled reclaim sweep so
        # slow downloads/transcriptions are not double-run after 10 minutes.
        await pool.execute(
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
        await pool.execute(
            """
            UPDATE jobs
            SET status = 'pending'
            WHERE status = 'claimed'
              AND COALESCE(progress_at, claimed_at) < now() - interval '2 hours'
              AND attempts < $1
            """,
            max_attempts,
        )

    row = await pool.fetchrow(
        """
        UPDATE jobs
        SET status = 'claimed', claimed_at = now(), claimed_by_worker = $1
        WHERE id = (
            SELECT id FROM jobs
            WHERE status = 'pending'
              AND (kind != 'process' OR NOT $2)
            ORDER BY priority DESC, created_at
            LIMIT 1
            FOR UPDATE SKIP LOCKED
        )
        RETURNING id::text, kind, payload
        """,
        x_worker_id, is_processing_paused(),
    )
    await worker_status.record_heartbeat(x_worker_id)

    if not row:
        return Response(status_code=204)

    worker_label = (x_worker_id or "unknown worker")[:8]
    await _add_job_event(
        pool, row["id"],
        f"Claimed by worker {worker_label}",
        stage="claimed",
    )
    return {"id": row["id"], "kind": row["kind"], "payload": row["payload"]}


@app.post("/worker/jobs/{job_id}/complete", tags=["worker"])
async def worker_complete(
    job_id: str, request: Request,
    _key: str = Depends(verify_worker_key),
    x_worker_id: str | None = Header(default=None),
):
    """
    Receive a job result from blurb and dispatch it to the kind-specific handler
    (discover → apply episodes/orphaning/icon; process → chunk + store transcript).

    We accept the raw request body and pass the JSON string directly to postgres
    to avoid blocking the event loop with json.loads on large transcripts, then
    parse it in a thread for the handler.
    """
    await worker_status.record_heartbeat(x_worker_id)
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_WORKER_COMPLETE_BYTES:
        raise HTTPException(status_code=413, detail="Worker result payload too large")
    raw_body = await request.body()
    if len(raw_body) > MAX_WORKER_COMPLETE_BYTES:
        raise HTTPException(status_code=413, detail="Worker result payload too large")
    try:
        result_json = raw_body.decode("utf-8")
        result = await asyncio.to_thread(json.loads, result_json)
    except (UnicodeDecodeError, ValueError):
        raise HTTPException(status_code=400, detail="Worker result is not valid JSON")
    if not isinstance(result, dict):
        raise HTTPException(status_code=400, detail="Worker result must be a JSON object")

    pool = db.get_pool()
    row = await pool.fetchrow(
        """
        UPDATE jobs
        SET status = 'completed', result = $1::text::jsonb
        WHERE id = $2::uuid AND status = 'claimed'
          AND ($3::text IS NULL OR claimed_by_worker IS NULL OR claimed_by_worker = $3)
        RETURNING kind, payload
        """,
        result_json, job_id, x_worker_id,
    )
    if not row:
        # Job was cancelled or reset (e.g. admin retry, or conductor restarted).
        # Return 200 so blurb doesn't retry — the result is stale and can be discarded.
        logger.warning(f"Stale complete for job {job_id} — job no longer claimed, discarding result")
        return {"status": "stale"}

    kind = row["kind"]
    payload = row["payload"]

    await _add_job_event(
        pool, job_id, f"{kind.title()} job completed", stage="completed",
    )

    try:
        if kind == "discover":
            await handle_discover_complete(job_id, payload, result)
        else:
            await handle_process_complete(job_id, payload, result)
    except Exception as exc:
        # The job was already moved to completed above; never leave a result
        # silently lost. Mark it failed so it is visible and retryable.
        logger.exception("Failed to apply result for job %s", job_id)
        apply_error = f"Failed to apply worker result: {exc}"[:2000]
        await pool.execute(
            "UPDATE jobs SET status = 'failed', error = $1, error_type = 'apply_failed' "
            "WHERE id = $2::uuid",
            apply_error, job_id,
        )
        await _add_job_event(
            pool, job_id, apply_error, level="error", stage="failed",
        )
        raise HTTPException(status_code=500, detail="Failed to apply worker result") from exc

    logger.info(f"Job {job_id} ({kind}) completed")
    return {"status": "accepted", "kind": kind}


@app.post("/worker/jobs/{job_id}/fail", tags=["worker"])
async def worker_fail(
    job_id: str, body: dict,
    _key: str = Depends(verify_worker_key),
    x_worker_id: str | None = Header(default=None),
):
    """Record a worker failure and dispatch it to the kind-specific handler."""
    await worker_status.record_heartbeat(x_worker_id)
    pool = db.get_pool()
    error = redact_text_urls(str(body.get("error") or "unknown error"))[:2000]
    error_type = body.get("error_type")
    row = await pool.fetchrow(
        """
        UPDATE jobs
        SET status = 'failed', error = $1, error_type = $2
        WHERE id = $3::uuid AND status = 'claimed'
          AND ($4::text IS NULL OR claimed_by_worker IS NULL OR claimed_by_worker = $4)
        RETURNING kind, payload
        """,
        error, error_type, job_id, x_worker_id,
    )
    if not row:
        logger.warning(f"Stale fail for job {job_id} — job no longer claimed, ignoring")
        return {"status": "stale"}

    kind = row["kind"]
    payload = row["payload"]

    await _add_job_event(
        pool, job_id,
        error,
        level="error",
        stage="failed",
    )

    if kind == "discover":
        await handle_discover_fail(job_id, payload, error)
    else:
        await handle_process_fail(job_id, payload, error, error_type)

    logger.warning(f"Worker reported failure for job {job_id} ({kind}, {error_type}): {error}")
    return {"status": "failed", "kind": kind}


@app.post("/worker/jobs/{job_id}/progress", tags=["worker"])
async def worker_progress(
    job_id: str, body: dict,
    _key: str = Depends(verify_worker_key),
    x_worker_id: str | None = Header(default=None),
):
    """Live progress for a claimed job.

    blurb reports coarse stages ('downloading', 'transcribing', ...) plus an
    optional percentage and human-readable detail. Progress is stored on the
    job row so /admin/jobs and /admin/episodes can show what is actually
    happening, instead of treating every claimed job as an opaque blob.
    """
    stage = (body.get("stage") or "")[:80]
    detail = (body.get("detail") or "")[:500] or None
    percent = body.get("percent")
    try:
        percent = None if percent is None else max(0.0, min(100.0, float(percent)))
    except (TypeError, ValueError):
        percent = None

    progress = {"stage": stage or "working"}
    if percent is not None:
        progress["percent"] = round(percent, 1)
    if detail:
        progress["detail"] = detail

    pool = db.get_pool()
    row = await pool.fetchrow(
        """
        UPDATE jobs
        SET progress = $1::jsonb, progress_at = now()
        WHERE id = $2::uuid AND status = 'claimed'
          AND ($3::text IS NULL OR claimed_by_worker IS NULL OR claimed_by_worker = $3)
        RETURNING kind, episode_id::text
        """,
        json.dumps(progress), job_id, x_worker_id,
    )
    if not row:
        return {"status": "stale"}
    await _record_progress_event(
        pool,
        job_id,
        progress["stage"],
        percent,
        detail or progress["stage"],
    )
    event_message = (body.get("event") or "")[:2000]
    if event_message:
        await _add_job_event(
            pool, job_id, event_message,
            stage=progress["stage"],
            percent=percent,
        )
    await worker_status.record_heartbeat(x_worker_id)
    return {"status": "ok", "kind": row["kind"]}


@app.post("/worker/heartbeat", tags=["worker"])
async def worker_heartbeat(
    body: dict | None = None,
    _key: str = Depends(verify_worker_key),
    x_worker_id: str | None = Header(default=None),
):
    """
    Lightweight liveness ping, independent of job polling. Job-claim polling
    backs off up to 12h when idle, so blurb calls this on a short fixed
    interval instead so the admin panel's connectivity indicator stays fresh.

    Newer blurb versions also include their local state, so the console can
    show the current stage instead of only a last-seen timestamp. Older
    workers that send no body keep working unchanged.
    """
    if body:
        await worker_status.record_state(
            x_worker_id,
            state=body.get("state"),
            stage=body.get("stage"),
            job_id=str(body["job_id"]) if body.get("job_id") else None,
            detail=body.get("detail"),
            progress=body.get("progress") if isinstance(body.get("progress"), dict) else None,
            health=body.get("health") if isinstance(body.get("health"), dict) else None,
        )
    else:
        await worker_status.record_heartbeat(x_worker_id)
    return {"status": "ok"}


# --------------------------------------------------------------------------- #
# Admin endpoints                                                              #
# --------------------------------------------------------------------------- #


@app.get("/admin/pipeline-settings", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def get_pipeline_settings():
    """Get current pipeline auto-progression settings."""
    return await pipeline_settings.get_all()


@app.post("/admin/pipeline-settings", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def update_pipeline_settings(body: dict):
    """Update one or more pipeline settings. Pass {key: bool} pairs."""
    for key, value in body.items():
        if key in pipeline_settings.KNOWN_INT_KEYS:
            await pipeline_settings.set_int(key, int(value))
        elif key in pipeline_settings.KNOWN_STRING_KEYS:
            if key == "discovery_schedule":
                value = await reschedule_discovery(str(value))
            await pipeline_settings.set_string(key, str(value))
        else:
            await pipeline_settings.set(key, bool(value))
    await _audit("settings.update", target_type="settings", detail={"changes": body})
    return await pipeline_settings.get_all()


@app.post("/admin/discover", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def trigger_discovery(
    podcast_id: str | None = Query(None, description="Limit discovery to one podcast ID"),
    source_id: str | None = Query(None, description="Limit discovery to one source ID"),
    auto_queue: bool = Query(True, description="Automatically queue new episodes for processing"),
    dry_run: bool = Query(False, description="Scrape and summarise only; do not apply results"),
):
    """Manually trigger a discovery run (optionally scoped to one podcast or source)."""
    spawn_background_task(
        run_discovery(
            podcast_id=podcast_id,
            auto_queue=auto_queue,
            source_id=source_id,
            dry_run=dry_run,
        ),
        name=f"discovery-trigger:{source_id or podcast_id or 'all'}",
    )
    await _audit(
        "discovery.trigger", target_type="discovery",
        target_id=source_id or podcast_id,
        detail={"auto_queue": auto_queue, "dry_run": dry_run},
    )
    return {
        "status": "started",
        "podcast_id": podcast_id,
        "source_id": source_id,
        "auto_queue": auto_queue,
        "dry_run": dry_run,
    }


@app.post("/admin/sources/{source_id}/test", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def test_source(source_id: str):
    """Queue a dry-run discovery job for one source and return its job id.

    The worker scrapes normally, but conductor summarises the result instead of
    applying inserts/blacklists/orphaning. The summary is stored on the job and
    shown in the admin job drawer.
    """
    result = await run_discovery(source_id=source_id, auto_queue=False, dry_run=True)
    if not result["job_ids"]:
        raise HTTPException(
            status_code=409,
            detail="That source is disabled, missing, or already has a discovery job in flight",
        )
    await _audit(
        "source.test", target_type="source", target_id=source_id,
        detail={"job_id": result["job_ids"][0]},
    )
    return {"status": "queued", "job_id": result["job_ids"][0], "source_id": source_id}


@app.post("/admin/sources/{source_id}/preview-url", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def preview_source_url(source_id: str, body: dict):
    """Scrape a candidate URL/site and build a rebind plan without saving it.

    This is the preview half of the source URL change flow. The job result
    contains the match/orphan/add counts and the full plan that
    ``apply-url`` will apply if the admin confirms it.
    """
    url = str(body.get("url") or "").strip()
    site = str(body.get("site") or "").strip()
    if not url:
        raise HTTPException(status_code=422, detail="A candidate URL is required")
    if site not in ("youtube", "patreon", "rss"):
        raise HTTPException(status_code=422, detail="site must be youtube, patreon, or rss")
    try:
        url = await validate_source_url(site, url)
    except InvalidSourceUrl as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if site == "youtube":
        url = _normalize_youtube_url(url)

    raw_filters = body.get("filters")
    filters = raw_filters if isinstance(raw_filters, dict) else None
    name = body.get("name") if isinstance(body.get("name"), str) else None
    enabled = body.get("enabled") if isinstance(body.get("enabled"), bool) else None

    try:
        job_id = await preview_source_change(
            source_id, url=url, site=site, name=name, enabled=enabled, filters=filters,
        )
    except asyncpg.exceptions.UniqueViolationError:
        raise HTTPException(
            status_code=409,
            detail="That source already has a discovery job in flight",
        ) from None
    if not job_id:
        raise HTTPException(status_code=404, detail="Source not found")

    await _audit(
        "source.rebind_preview", target_type="source", target_id=source_id,
        detail={"job_id": job_id, "site": site},
    )
    return {"status": "queued", "job_id": job_id, "source_id": source_id}


@app.post("/admin/sources/{source_id}/apply-url", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def apply_source_url(source_id: str, body: dict):
    """Apply a previously reviewed source-rebind preview atomically."""
    job_id = str(body.get("job_id") or "").strip()
    if not job_id:
        raise HTTPException(status_code=422, detail="job_id is required")

    try:
        counts = await apply_source_rebind(
            source_id,
            job_id,
            auto_queue=bool(body.get("auto_queue", True)),
        )
    except SourceRebindError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None

    await _audit(
        "source.rebind", target_type="source", target_id=source_id,
        detail=counts,
    )
    return {"status": "applied", **counts}


@app.get("/admin/scheduler/status", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def scheduler_status():
    """Current scheduler state and job next-run times."""
    return get_scheduler_status()


@app.get("/admin/rechunk/status", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def rechunk_status():
    """Latest persisted rechunk run progress (and its fields at top level)."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        """
        SELECT id, status, total, queued, completed, failed, skipped,
               target_words, podcast_id, started_at, finished_at, error
        FROM rechunk_runs
        ORDER BY id DESC
        LIMIT 1
        """
    )
    if not row:
        empty = {
            "id": None,
            "status": "idle",
            "total": 0,
            "queued": 0,
            "completed": 0,
            "failed": 0,
            "skipped": 0,
            "target_words": None,
            "podcast_id": None,
            "started_at": None,
            "finished_at": None,
            "error": None,
        }
        return {**empty, "run": None}
    data = dict(row)
    data["started_at"] = _iso(data.get("started_at"))
    data["finished_at"] = _iso(data.get("finished_at"))
    return {**data, "run": data}


@app.post("/admin/scheduler/pause", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def scheduler_pause():
    """Pause processing — no 'process' job can be claimed by a worker while this
    is set, regardless of how it was created. Discovery (scheduled or manual)
    and the stuck-job reclaim sweep are unaffected."""
    await pause_processing()
    audit_id = await _audit(
        "scheduler.pause", target_type="scheduler",
        detail={"processing_paused": True}, undo={"processing_paused": False},
    )
    return {"status": "paused", "audit_id": audit_id}


@app.post("/admin/scheduler/resume", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def scheduler_resume():
    """Resume processing — also clears the auto-pause failure streak."""
    await resume_processing()
    audit_id = await _audit(
        "scheduler.resume", target_type="scheduler",
        detail={"processing_paused": False}, undo={"processing_paused": True},
    )
    return {"status": "running", "audit_id": audit_id}


# --------------------------------------------------------------------------- #
# Console: live stream + consolidated overview                                #
# --------------------------------------------------------------------------- #

@app.get("/admin/stream", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_stream():
    """Server-sent invalidation stream for the admin console.

    Sends an `invalidate` event (with the changed table names) whenever a
    watched table changes. The console debounces these and refetches only the
    queries it currently has open. A comment line every 15s keeps proxies from
    idling the connection out.
    """
    queue = admin_events.subscribe()
    if queue is None:
        raise HTTPException(status_code=429, detail="Too many admin streams")

    async def event_generator():
        try:
            yield "retry: 3000\n\n"
            yield "event: ready\ndata: {}\n\n"
            while True:
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield f"event: invalidate\ndata: {payload}\n\n"
        finally:
            admin_events.unsubscribe(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


_ATTENTION_META = {
    "orphaned": {
        "label": "Missing from source",
        "description": "Previously discovered episodes that disappeared from the feed/channel.",
        "severity": "medium",
    },
    "rate_limited": {
        "label": "Rate limited",
        "description": "The source or downloader was throttled. Retrying later usually works.",
        "severity": "medium",
    },
    "age_restricted": {
        "label": "Age restricted",
        "description": "The source requires a logged-in/age-verified session.",
        "severity": "high",
    },
    "unavailable": {
        "label": "Private or unavailable",
        "description": "The episode is gone, private, or no longer fetchable.",
        "severity": "high",
    },
    "too_short": {
        "label": "Too short",
        "description": "Below the configured duration floor.",
        "severity": "low",
    },
    "network": {
        "label": "Network or timeout",
        "description": "Transient connectivity/DNS/timeout failures.",
        "severity": "medium",
    },
    "missing_title": {
        "label": "Missing metadata",
        "description": "The source listed the item without a usable title.",
        "severity": "medium",
    },
    "transcript": {
        "label": "Transcript or chunk failure",
        "description": "Download succeeded but transcript/chunk processing failed.",
        "severity": "high",
    },
    "other": {
        "label": "Other failures",
        "description": "Uncategorised failures that need a closer look.",
        "severity": "medium",
    },
}


def _attention_category(status: str, error: str | None) -> str:
    text = (error or "").lower()
    if status == "orphaned":
        return "orphaned"
    if "rate limit" in text or "429" in text or "too many requests" in text:
        return "rate_limited"
    if "age" in text and ("restrict" in text or "confirm" in text):
        return "age_restricted"
    if any(word in text for word in ("private", "unavailable", "removed", "not found", "404", "410")):
        return "unavailable"
    if "too short" in text or "shorter than" in text or "duration" in text:
        return "too_short"
    if any(word in text for word in ("timeout", "timed out", "connection", "network", "dns", "getaddrinfo")):
        return "network"
    if "title" in text:
        return "missing_title"
    if any(word in text for word in ("transcript", "chunk", "whisper", "ffmpeg")):
        return "transcript"
    return "other"


async def _get_ignored_attention(pool) -> set[str]:
    row = await pool.fetchrow("SELECT value FROM settings WHERE key = 'attention_ignored'")
    if not row:
        return set()
    try:
        value = json.loads(row["value"])
        return {str(v) for v in value} if isinstance(value, list) else set()
    except Exception:
        return set()


@app.get("/admin/attention", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_attention(include_ignored: bool = Query(False)):
    """Grouped failed/orphaned episodes for triage.

    Instead of one flat table, the console can reason about a whole failure
    class ("age restricted", "rate limited") and act on it at once. Ignored
    categories are an explicit setting so a known-benign failure class does not
    keep demanding attention.
    """
    pool = db.get_pool()
    ignored = await _get_ignored_attention(pool)
    rows = await pool.fetch(
        """
        SELECT e.id::text, e.title, e.status, e.error_message, e.updated_at,
               e.blacklisted, s.site, s.name AS source_name,
               p.id AS podcast_id, p.display_name AS podcast_name
        FROM episodes e
        JOIN sources  s ON s.id = e.source_id
        JOIN podcasts p ON p.id = s.podcast_id
        WHERE e.status IN ('failed', 'orphaned')
        ORDER BY e.updated_at DESC NULLS LAST
        LIMIT 2000
        """
    )

    grouped: dict[str, dict] = {}
    for row in rows:
        category = _attention_category(row["status"], row["error_message"])
        group = grouped.setdefault(category, {
            "key": category,
            "label": _ATTENTION_META[category]["label"],
            "description": _ATTENTION_META[category]["description"],
            "severity": _ATTENTION_META[category]["severity"],
            "ignored": category in ignored,
            "count": 0,
            "episode_ids": [],
            "episodes": [],
        })
        group["count"] += 1
        group["episode_ids"].append(row["id"])
        if len(group["episodes"]) < 12:
            group["episodes"].append({
                "id": row["id"],
                "title": row["title"],
                "status": row["status"],
                "error_message": row["error_message"],
                "site": row["site"],
                "podcast_id": row["podcast_id"],
                "podcast_name": row["podcast_name"],
                "source_name": row["source_name"],
                "updated_at": _iso(row["updated_at"]),
                "blacklisted": row["blacklisted"],
            })

    groups = sorted(
        grouped.values(),
        key=lambda g: (g["ignored"], -g["count"], g["label"]),
    )
    visible = [g for g in groups if include_ignored or not g["ignored"]]
    return {
        "groups": visible,
        "ignored_keys": sorted(ignored),
        "total": sum(g["count"] for g in visible),
        "total_all": sum(g["count"] for g in groups),
    }


@app.get("/admin/search", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_search(q: str = Query(..., min_length=2, max_length=200), limit: int = Query(8, ge=1, le=20)):
    """Small cross-entity search used by the command palette.

    Episode title/podcast/source hits, podcast names, and job targets/errors.
    Intentionally capped: this is a jump-to tool, not a reporting endpoint.
    """
    pool = db.get_pool()
    like = f"%{q}%"
    episode_rows, podcast_rows, job_rows = await asyncio.gather(
        pool.fetch(
            """
            SELECT e.id::text, e.title, e.status, s.site,
                   p.display_name AS podcast_name
            FROM episodes e
            JOIN sources  s ON s.id = e.source_id
            JOIN podcasts p ON p.id = s.podcast_id
            WHERE e.title ILIKE $1 OR p.display_name ILIKE $1 OR s.name ILIKE $1
            ORDER BY e.publication_date DESC NULLS LAST, e.created_at DESC
            LIMIT $2
            """,
            like, limit,
        ),
        pool.fetch(
            """
            SELECT id, display_name, enabled
            FROM podcasts
            WHERE display_name ILIKE $1 OR id ILIKE $1
            ORDER BY display_order, display_name
            LIMIT $2
            """,
            like, limit,
        ),
        pool.fetch(
            """
            SELECT j.id::text, j.kind, j.status, j.error,
                   e.title AS episode_title, src.name AS source_name
            FROM jobs j
            LEFT JOIN episodes e ON e.id = j.episode_id
            LEFT JOIN sources  src ON src.id = j.source_id
            WHERE COALESCE(e.title, '') ILIKE $1
               OR COALESCE(src.name, '') ILIKE $1
               OR COALESCE(j.error, '') ILIKE $1
            ORDER BY j.created_at DESC
            LIMIT $2
            """,
            like, limit,
        ),
    )
    return {
        "episodes": [
            {
                "id": r["id"], "title": r["title"], "status": r["status"],
                "site": r["site"], "podcast_name": r["podcast_name"],
            }
            for r in episode_rows
        ],
        "podcasts": [dict(r) for r in podcast_rows],
        "jobs": [
            {
                "id": r["id"], "kind": r["kind"], "status": r["status"], "error": r["error"],
                "episode_title": r["episode_title"], "source_name": r["source_name"],
            }
            for r in job_rows
        ],
    }


@app.get("/admin/analytics", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_analytics(
    days: int = Query(30, ge=1, le=730, description="Number of Pacific calendar days to include"),
    min_query_count: int = Query(1, ge=1, le=1000, description="Hide queries below this many searches"),
    limit: int = Query(50, ge=1, le=200),
):
    """Aggregate search analytics for the admin console.

    Returns daily totals, top/zero-result queries, per-podcast interest, and
    top clips. It never returns identifiers or individual events.
    """
    return await analytics.dashboard(
        days=days,
        min_query_count=min_query_count,
        limit=limit,
    )


@app.delete("/admin/analytics", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_analytics_purge():
    """Delete all analytics aggregates and reset the in-memory visitor count."""
    deleted = await analytics.purge_all()
    await _audit("analytics.purge", target_type="analytics", detail={"deleted": deleted})
    return {"status": "ok", "deleted": deleted}


@app.get("/admin/audit", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_list_audit(
    limit: int = Query(100, ge=1, le=500),
    before_id: int | None = Query(None),
):
    pool = db.get_pool()
    rows = await pool.fetch(
        """
        SELECT id, created_at, action, target_type, target_id, detail, undo, undone_at
        FROM admin_audit
        WHERE ($1::bigint IS NULL OR id < $1)
        ORDER BY id DESC
        LIMIT $2
        """,
        before_id, limit,
    )
    return [
        {
            "id": r["id"],
            "created_at": _iso(r["created_at"]),
            "action": r["action"],
            "target_type": r["target_type"],
            "target_id": r["target_id"],
            "detail": r["detail"] or {},
            "undoable": r["undo"] is not None and r["undone_at"] is None,
            "undone_at": _iso(r["undone_at"]),
        }
        for r in rows
    ]


@app.post("/admin/audit/{audit_id}/undo", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_undo_audit(audit_id: int):
    pool = db.get_pool()
    row = await pool.fetchrow(
        "SELECT * FROM admin_audit WHERE id = $1 AND undone_at IS NULL",
        audit_id,
    )
    if not row:
        raise HTTPException(status_code=409, detail="Action is already undone or does not exist")
    action = row["action"]
    undo = row["undo"] or {}
    if not undo:
        raise HTTPException(status_code=409, detail="This action cannot be undone")

    if action in ("scheduler.pause", "scheduler.resume"):
        if action == "scheduler.pause":
            await resume_processing()
        else:
            await pause_processing()
    elif action in ("episode.blacklist", "episode.unblacklist"):
        episode_id = undo.get("episode_id")
        if not episode_id:
            raise HTTPException(status_code=409, detail="Missing undo state")
        await pool.execute(
            """
            UPDATE episodes
            SET blacklisted = $1, status = $2, error_message = $3
            WHERE id = $4::uuid
            """,
            bool(undo.get("blacklisted")), undo.get("status"),
            undo.get("error_message"), episode_id,
        )
    elif action == "job.cancel":
        job_id = undo.get("job_id")
        try:
            await pool.execute(
                """
                UPDATE jobs
                SET status = 'pending', error = NULL, error_type = NULL,
                    claimed_at = NULL, claimed_by_worker = NULL
                WHERE id = $1::uuid
                """,
                job_id,
            )
        except asyncpg.exceptions.UniqueViolationError:
            raise HTTPException(
                status_code=409,
                detail="The target already has an active job; cannot restore the cancelled job",
            )
        if undo.get("episode_id"):
            await pool.execute(
                "UPDATE episodes SET status = $1, error_message = $2 WHERE id = $3::uuid",
                undo.get("episode_status"), undo.get("episode_error"), undo["episode_id"],
            )
        wakeup_worker()
    elif action == "job.prioritize":
        await pool.execute(
            "UPDATE jobs SET priority = $1 WHERE id = $2::uuid",
            int(undo.get("previous_priority", 0)), undo.get("job_id"),
        )
    else:
        raise HTTPException(status_code=409, detail="This action cannot be undone")

    await pool.execute(
        "UPDATE admin_audit SET undone_at = now() WHERE id = $1", audit_id
    )
    await _audit(
        "audit.undo",
        target_type=row["target_type"],
        target_id=row["target_id"],
        detail={"audit_id": audit_id, "action": action},
    )
    return {"status": "undone", "audit_id": audit_id}


@app.post("/admin/attention/ignore", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_attention_ignore(body: dict):
    """Ignore/restore an attention category globally."""
    category = str(body.get("category", "")).strip()
    if category not in _ATTENTION_META:
        raise HTTPException(status_code=400, detail="Unknown attention category")
    ignored = bool(body.get("ignored", True))
    pool = db.get_pool()
    current = await _get_ignored_attention(pool)
    if ignored:
        current.add(category)
    else:
        current.discard(category)
    await pool.execute(
        """
        INSERT INTO settings (key, value) VALUES ('attention_ignored', $1)
        ON CONFLICT (key) DO UPDATE SET value = $1, updated_at = NOW()
        """,
        json.dumps(sorted(current)),
    )
    return {"status": "ok", "ignored": sorted(current)}


def _iso(value):
    return value.isoformat() if value is not None else None


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe_cell(value):
    """Neutralize spreadsheet formula injection in CSV export cells."""
    if isinstance(value, str):
        stripped = value.lstrip()
        if stripped and stripped[0] in _CSV_FORMULA_PREFIXES:
            return "'" + value
    return value


def _csv_response(filename: str, headers: list[str], rows: list[list]) -> Response:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(headers)
    writer.writerows([[_csv_safe_cell(cell) for cell in row] for row in rows])
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


_ACTIVE_JOB_SELECT = """
    SELECT j.id::text, j.kind, j.status, j.claimed_by_worker, j.claimed_at,
           j.created_at, j.priority, j.attempts, j.progress, j.progress_at,
           e.id::text AS episode_id, e.title AS episode_title,
           ep_pod.display_name AS episode_podcast,
           src.id::text AS source_id, src.name AS source_name,
           src_pod.display_name AS source_podcast
    FROM jobs j
    LEFT JOIN episodes e       ON e.id = j.episode_id
    LEFT JOIN sources  es      ON es.id = e.source_id
    LEFT JOIN podcasts ep_pod  ON ep_pod.id = es.podcast_id
    LEFT JOIN sources  src     ON src.id = j.source_id
    LEFT JOIN podcasts src_pod ON src_pod.id = src.podcast_id
"""


def _job_payload(row: dict) -> dict:
    d = dict(row)
    for key in ("claimed_at", "created_at", "finished_at", "progress_at"):
        if key in d:
            d[key] = _iso(d.get(key))
    if isinstance(d.get("error"), str):
        d["error"] = redact_text_urls(d["error"])
    d["progress"] = d.get("progress") or {}
    return d


async def _add_job_event(
    pool,
    job_id: str,
    message: str,
    *,
    level: str = "info",
    stage: str | None = None,
    percent: float | None = None,
) -> None:
    await pool.execute(
        """
        INSERT INTO job_events (job_id, level, stage, percent, message)
        VALUES ($1::uuid, $2, $3, $4, $5)
        """,
        job_id, level, stage, percent, redact_text_urls(message)[:2000],
    )


async def _audit(
    action: str,
    *,
    target_type: str | None = None,
    target_id: str | None = None,
    detail: dict | None = None,
    undo: dict | None = None,
    pool=None,
) -> int:
    pool = pool or db.get_pool()
    row = await pool.fetchrow(
        """
        INSERT INTO admin_audit (action, target_type, target_id, detail, undo)
        VALUES ($1, $2, $3, $4, $5)
        RETURNING id
        """,
        action, target_type, target_id, detail or {}, undo,
    )
    return row["id"]


@asynccontextmanager
async def _transaction(pool):
    """Run a group of statements atomically on a single pooled connection."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            yield conn


async def _delete_transcripts_for_episodes(episode_ids: list[str]) -> None:
    """Best-effort B2 blob cleanup (used when cascades delete episode rows)."""
    if not episode_ids:
        return
    sem = asyncio.Semaphore(8)

    async def _one(episode_id: str):
        async with sem:
            try:
                await b2_delete_transcript(episode_id)
            except Exception as exc:
                logger.warning(
                    "Failed to delete B2 transcript for episode %s: %s", episode_id, exc
                )

    await asyncio.gather(*(_one(episode_id) for episode_id in episode_ids))


async def _record_progress_event(
    pool,
    job_id: str,
    stage: str,
    percent: float | None,
    message: str,
) -> None:
    """Keep exactly one rolling progress row per (job, stage)."""
    await pool.execute(
        """
        INSERT INTO job_events (job_id, level, stage, percent, message)
        VALUES ($1::uuid, 'progress', $2, $3, $4)
        ON CONFLICT (job_id, stage) WHERE level = 'progress'
        DO UPDATE SET
            percent = EXCLUDED.percent,
            message = EXCLUDED.message,
            created_at = now()
        """,
        job_id, stage, percent, redact_text_urls(message)[:2000],
    )


@app.get("/admin/overview", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_overview():
    """One consolidated snapshot for the console's landing page.

    The old panel assembled this from /admin/live, /admin/jobs and a 30s
    /admin/podcasts call, which meant three clocks and three sources of truth.
    This is one query batch on one clock.
    """
    pool = db.get_pool()

    async def _by_podcast():
        return await pool.fetch(
            """
            SELECT p.id, p.display_name, p.enabled, p.display_order, p.priority,
                   COUNT(e.id) AS total,
                   COUNT(*) FILTER (WHERE e.status = 'discovered')  AS discovered,
                   COUNT(*) FILTER (WHERE e.status = 'downloading') AS downloading,
                   COUNT(*) FILTER (WHERE e.status = 'processed')   AS processed,
                   COUNT(*) FILTER (WHERE e.status = 'failed')      AS failed,
                   COUNT(*) FILTER (WHERE e.status = 'orphaned')    AS orphaned,
                   COUNT(*) FILTER (WHERE e.blacklisted)            AS blacklisted
            FROM podcasts p
            LEFT JOIN sources  s ON s.podcast_id = p.id
            LEFT JOIN episodes e ON e.source_id  = s.id
            GROUP BY p.id, p.display_name, p.enabled, p.display_order, p.priority
            ORDER BY p.display_order, p.id
            """
        )

    async def _counts():
        return await pool.fetchrow(
            """
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE status = 'discovered')  AS discovered,
                   COUNT(*) FILTER (WHERE status = 'downloading') AS downloading,
                   COUNT(*) FILTER (WHERE status = 'processed')   AS processed,
                   COUNT(*) FILTER (WHERE status = 'failed')      AS failed,
                   COUNT(*) FILTER (WHERE status = 'orphaned')    AS orphaned,
                   COUNT(*) FILTER (WHERE status = 'blacklisted') AS blacklisted,
                   COUNT(*) FILTER (WHERE blacklisted)            AS blacklisted_flag,
                   COUNT(*) FILTER (WHERE status IN ('failed', 'orphaned')) AS attention
            FROM episodes
            """
        )

    async def _job_counts():
        return await pool.fetch(
            """
            SELECT kind, status, COUNT(*) AS n FROM jobs
            WHERE status IN ('pending', 'claimed')
            GROUP BY kind, status
            """
        )

    async def _active_jobs():
        return await pool.fetch(
            f"""
            {_ACTIVE_JOB_SELECT}
            WHERE j.status IN ('pending', 'claimed')
            ORDER BY j.priority DESC, j.created_at
            LIMIT 12
            """
        )

    async def _recent_failures():
        return await pool.fetch(
            """
            SELECT j.id::text, j.kind, j.error, j.error_type, j.finished_at, j.created_at,
                   e.title AS episode_title, src.name AS source_name,
                   ep_pod.display_name AS episode_podcast,
                   src_pod.display_name AS source_podcast
            FROM jobs j
            LEFT JOIN episodes e       ON e.id = j.episode_id
            LEFT JOIN sources  es      ON es.id = e.source_id
            LEFT JOIN podcasts ep_pod  ON ep_pod.id = es.podcast_id
            LEFT JOIN sources  src     ON src.id = j.source_id
            LEFT JOIN podcasts src_pod ON src_pod.id = src.podcast_id
            WHERE j.status = 'failed'
            ORDER BY COALESCE(j.finished_at, j.created_at) DESC
            LIMIT 8
            """
        )

    async def _runs():
        return await pool.fetch(
            """
            SELECT key, value FROM settings
            WHERE key IN ('last_discovery_run', 'last_reclaim_run', 'processing_paused')
            """
        )

    async def _failed_24h():
        return await pool.fetchval(
            "SELECT COUNT(*) FROM jobs WHERE status = 'failed' "
            "AND COALESCE(finished_at, created_at) > now() - interval '24 hours'"
        )

    async def _throughput():
        return await pool.fetchrow(
            """
            SELECT
                COUNT(*) FILTER (
                    WHERE status = 'completed'
                      AND COALESCE(finished_at, created_at) > now() - interval '24 hours'
                ) AS completed_24h,
                COUNT(*) FILTER (
                    WHERE kind = 'process' AND status = 'completed'
                      AND COALESCE(finished_at, created_at) > now() - interval '7 days'
                ) AS process_completed_7d,
                AVG(EXTRACT(EPOCH FROM (finished_at - claimed_at))) FILTER (
                    WHERE kind = 'process' AND status = 'completed'
                      AND claimed_at IS NOT NULL AND finished_at IS NOT NULL
                      AND finished_at > now() - interval '7 days'
                ) AS avg_process_seconds,
                AVG(EXTRACT(EPOCH FROM (finished_at - claimed_at))) FILTER (
                    WHERE kind = 'discover' AND status = 'completed'
                      AND claimed_at IS NOT NULL AND finished_at IS NOT NULL
                      AND finished_at > now() - interval '7 days'
                ) AS avg_discover_seconds
            FROM jobs
            """
        )

    async def _throughput_by_site():
        return await pool.fetch(
            """
            SELECT COALESCE(payload->>'site', 'unknown') AS site,
                   COUNT(*) AS n,
                   AVG(EXTRACT(EPOCH FROM (finished_at - claimed_at))) AS avg_seconds
            FROM jobs
            WHERE kind = 'process' AND status = 'completed'
              AND claimed_at IS NOT NULL AND finished_at IS NOT NULL
              AND finished_at > now() - interval '7 days'
            GROUP BY 1
            ORDER BY 1
            """
        )

    (
        settings,
        pods,
        counts,
        job_counts,
        active_jobs,
        recent_failures,
        run_rows,
        blurb,
        throughput,
        throughput_sites,
        failed_24h,
    ) = await asyncio.gather(
        pipeline_settings.get_all(),
        _by_podcast(),
        _counts(),
        _job_counts(),
        _active_jobs(),
        _recent_failures(),
        _runs(),
        worker_status.get_worker_status(),
        _throughput(),
        _throughput_by_site(),
        _failed_24h(),
    )

    job_count_map = {f"{r['kind']}_{r['status']}": r["n"] for r in job_counts}
    runs = {r["key"]: r["value"] for r in run_rows}
    workers_online = sum(1 for w in blurb.get("workers", []) if w.get("online"))
    process_active = job_count_map.get("process_pending", 0) + job_count_map.get("process_claimed", 0)
    avg_process = float(throughput["avg_process_seconds"] or 0)
    queue_eta = (process_active * avg_process / max(1, workers_online)) if avg_process else None

    return {
        "scheduler": get_scheduler_status(),
        "blurb": blurb,
        "settings": settings,
        "counts": dict(counts),
        "podcasts": [dict(r) for r in pods],
        "jobs": {
            "counts": job_count_map,
            "active_total": sum(job_count_map.values()),
            "active": [_job_payload(r) for r in active_jobs],
            "recent_failures": [_job_payload(r) for r in recent_failures],
            "failed_24h": failed_24h,
        },
        "throughput": {
            "completed_24h": throughput["completed_24h"],
            "process_completed_7d": throughput["process_completed_7d"],
            "avg_process_seconds": avg_process or None,
            "avg_discover_seconds": (
                float(throughput["avg_discover_seconds"])
                if throughput["avg_discover_seconds"] is not None
                else None
            ),
            "jobs_per_hour": round((throughput["completed_24h"] or 0) / 24, 2),
            "workers_online": workers_online,
            "queue_eta_seconds": queue_eta,
            "by_site": [
                {
                    "site": r["site"],
                    "count": r["n"],
                    "avg_seconds": float(r["avg_seconds"]) if r["avg_seconds"] is not None else None,
                }
                for r in throughput_sites
            ],
        },
        "last_runs": {
            "discovery": runs.get("last_discovery_run"),
            "reclaim": runs.get("last_reclaim_run"),
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/admin/episodes/{episode_id}/process", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def process_episode(episode_id: str):
    """Queue a discovered episode through the pipeline immediately — an explicit
    per-episode request, so it bypasses the auto_download toggle and scheduler
    pause state rather than silently no-op'ing when either is off."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        "SELECT status, title FROM episodes WHERE id = $1::uuid", episode_id
    )
    if not row:
        raise HTTPException(status_code=404, detail="Episode not found")
    if row["status"] != "discovered":
        raise HTTPException(
            status_code=409,
            detail=f"Episode is '{row['status']}' — only discovered episodes can be queued this way",
        )
    if not row["title"]:
        raise HTTPException(
            status_code=409,
            detail="Episode has no title — the source lists it as private/unfetchable, so it can never download",
        )
    queued = await queue_episodes_for_processing([episode_id])
    if not queued:
        raise HTTPException(status_code=409, detail="Episode already has an in-flight process job")
    audit_id = await _audit(
        "episode.process", target_type="episode", target_id=episode_id,
        detail={"title": row["title"]},
    )
    return {"status": "queued", "episode_id": episode_id, "audit_id": audit_id}


@app.get("/admin/live", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_live():
    """Lightweight real-time status for the admin panel: scheduler/processing
    state, blurb connectivity, per-podcast pipeline counts. Job-level detail
    (what's actually pending/claimed/failed right now) lives in /admin/jobs."""
    pool = db.get_pool()

    blurb, by_podcast_rows = await asyncio.gather(
        worker_status.get_worker_status(),
        pool.fetch(
            """
            SELECT s.podcast_id, p.display_name,
                   COUNT(*) FILTER (WHERE e.status = 'discovered')   AS discovered,
                   COUNT(*) FILTER (WHERE e.status = 'downloading')  AS downloading,
                   COUNT(*) FILTER (WHERE e.status = 'processed')    AS processed,
                   COUNT(*) FILTER (WHERE e.status = 'failed')       AS failed,
                   COUNT(*) FILTER (WHERE e.status = 'orphaned')     AS orphaned,
                   COUNT(*) FILTER (WHERE e.blacklisted)             AS blacklisted
            FROM episodes e
            JOIN sources s ON e.source_id = s.id
            JOIN podcasts p ON s.podcast_id = p.id
            GROUP BY s.podcast_id, p.display_name, p.display_order
            ORDER BY p.display_order
            """
        ),
    )

    return {
        "scheduler": get_scheduler_status(),
        "blurb": blurb,
        "by_podcast": [dict(r) for r in by_podcast_rows],
    }


@app.get("/admin/jobs", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_list_jobs(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
):
    """The active job queue: pending/claimed jobs with target, progress,
    attempts and priority. History lives in /admin/jobs/history, which can be
    filtered and paged independently instead of only ever showing a 20-row tail.
    """
    pool = db.get_pool()
    offset = (page - 1) * page_size

    active_rows, counts_rows = await asyncio.gather(
        pool.fetch(
            f"""
            {_ACTIVE_JOB_SELECT}
            WHERE j.status IN ('pending', 'claimed')
            ORDER BY j.priority DESC, j.created_at
            LIMIT $1 OFFSET $2
            """,
            page_size, offset,
        ),
        pool.fetch(
            """
            SELECT kind, status, COUNT(*) AS n FROM jobs
            WHERE status IN ('pending', 'claimed')
            GROUP BY kind, status
            """
        ),
    )

    active_total = sum(r["n"] for r in counts_rows)

    return {
        "active": [_job_payload(r) for r in active_rows],
        "active_total": active_total,
        "page": page,
        "page_size": page_size,
        "counts": {f"{r['kind']}_{r['status']}": r["n"] for r in counts_rows},
    }


@app.get("/admin/jobs/history", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_job_history(
    status: str | None = Query(None, description="completed | failed | all"),
    kind: str | None = Query(None, description="discover | process"),
    q: str | None = Query(None, description="Match episode title, source name or error text"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
):
    """Paged, filtered job history. Replaces the old fixed 20-row 'recent' tail."""
    pool = db.get_pool()
    offset = (page - 1) * page_size
    status_filter = None if status in (None, "all") else status
    kind_filter = None if kind in (None, "all") else kind

    where_sql = """
        WHERE j.status IN ('completed', 'failed')
          AND ($1::text IS NULL OR j.status = $1)
          AND ($2::text IS NULL OR j.kind = $2)
          AND ($3::text IS NULL OR
               COALESCE(e.title, '') ILIKE '%' || $3 || '%' OR
               COALESCE(src.name, '') ILIKE '%' || $3 || '%' OR
               COALESCE(j.error, '') ILIKE '%' || $3 || '%')
    """
    args = [status_filter, kind_filter, q]

    rows, total_row, counts_rows = await asyncio.gather(
        pool.fetch(
            f"""
            SELECT j.id::text, j.kind, j.status, j.error, j.error_type,
                   j.created_at, j.claimed_at, j.finished_at, j.attempts,
                   j.claimed_by_worker, j.progress,
                   e.id::text AS episode_id, e.title AS episode_title,
                   ep_pod.display_name AS episode_podcast,
                   src.id::text AS source_id, src.name AS source_name,
                   src_pod.display_name AS source_podcast
            FROM jobs j
            LEFT JOIN episodes e       ON e.id = j.episode_id
            LEFT JOIN sources  es      ON es.id = e.source_id
            LEFT JOIN podcasts ep_pod  ON ep_pod.id = es.podcast_id
            LEFT JOIN sources  src     ON src.id = j.source_id
            LEFT JOIN podcasts src_pod ON src_pod.id = src.podcast_id
            {where_sql}
            ORDER BY COALESCE(j.finished_at, j.created_at) DESC
            LIMIT $4 OFFSET $5
            """,
            *args, page_size, offset,
        ),
        pool.fetchrow(f"SELECT COUNT(*) FROM jobs j "
                      f"LEFT JOIN episodes e ON e.id = j.episode_id "
                      f"LEFT JOIN sources src ON src.id = j.source_id {where_sql}", *args),
        pool.fetch(
            """
            SELECT status, COUNT(*) AS n FROM jobs
            WHERE status IN ('completed', 'failed')
            GROUP BY status
            """
        ),
    )

    return {
        "jobs": [_job_payload(r) for r in rows],
        "total": total_row["count"],
        "page": page,
        "page_size": page_size,
        "counts": {r["status"]: r["n"] for r in counts_rows},
    }


@app.get("/admin/jobs/export", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_export_jobs(
    status: str | None = Query(None),
    kind: str | None = Query(None),
    q: str | None = Query(None),
):
    """CSV export of finished job history, using the same filters as the UI."""
    pool = db.get_pool()
    status_filter = None if status in (None, "all") else status
    kind_filter = None if kind in (None, "all") else kind
    rows = await pool.fetch(
        """
        SELECT j.kind, j.status, j.error_type, j.error, j.attempts, j.priority,
               j.created_at, j.claimed_at, j.finished_at, j.claimed_by_worker,
               e.title AS episode_title, src.name AS source_name
        FROM jobs j
        LEFT JOIN episodes e ON e.id = j.episode_id
        LEFT JOIN sources  src ON src.id = j.source_id
        WHERE j.status IN ('completed', 'failed')
          AND ($1::text IS NULL OR j.status = $1)
          AND ($2::text IS NULL OR j.kind = $2)
          AND ($3::text IS NULL OR
               COALESCE(e.title, '') ILIKE '%' || $3 || '%' OR
               COALESCE(src.name, '') ILIKE '%' || $3 || '%' OR
               COALESCE(j.error, '') ILIKE '%' || $3 || '%')
        ORDER BY COALESCE(j.finished_at, j.created_at) DESC
        LIMIT 50000
        """,
        status_filter, kind_filter, q,
    )
    return _csv_response(
        "palpal-jobs.csv",
        [
            "kind", "status", "target", "error_type", "error", "attempts", "priority",
            "worker", "created_at", "claimed_at", "finished_at",
        ],
        [
            [
                r["kind"], r["status"], r["episode_title"] or r["source_name"] or "",
                r["error_type"], redact_text_urls(r["error"]), r["attempts"], r["priority"],
                r["claimed_by_worker"], _iso(r["created_at"]),
                _iso(r["claimed_at"]), _iso(r["finished_at"]),
            ]
            for r in rows
        ],
    )


_REDACTED_URL_KEYS = {"url", "current_url", "feed_url", "source_url"}


def _redact_job_urls(value):
    """Never send source/feed URLs (which can embed private RSS tokens) to the browser."""
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if key in _REDACTED_URL_KEYS and isinstance(item, str):
                cleaned[key] = "[redacted]"
            else:
                cleaned[key] = _redact_job_urls(item)
        return cleaned
    if isinstance(value, list):
        return [_redact_job_urls(item) for item in value]
    return value


@app.get("/admin/jobs/{job_id}", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_job_detail(job_id: str):
    """Full details for one job, including payload and complete error text."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        """
        SELECT j.id::text, j.kind, j.status, j.error, j.error_type,
               j.created_at, j.claimed_at, j.finished_at, j.attempts,
               j.priority, j.claimed_by_worker, j.progress, j.progress_at,
               j.payload, (j.result IS NOT NULL) AS has_result,
               CASE WHEN j.kind = 'discover'
                          AND COALESCE((j.payload->>'dry_run')::boolean, false)
                    THEN j.result ELSE NULL END AS dry_run_result,
               e.id::text AS episode_id, e.title AS episode_title,
               ep_pod.display_name AS episode_podcast,
               src.id::text AS source_id, src.name AS source_name,
               src_pod.display_name AS source_podcast
        FROM jobs j
        LEFT JOIN episodes e       ON e.id = j.episode_id
        LEFT JOIN sources  es      ON es.id = e.source_id
        LEFT JOIN podcasts ep_pod  ON ep_pod.id = es.podcast_id
        LEFT JOIN sources  src     ON src.id = j.source_id
        LEFT JOIN podcasts src_pod ON src_pod.id = src.podcast_id
        WHERE j.id = $1::uuid
        """,
        job_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")

    event_rows = await pool.fetch(
        """
        SELECT * FROM (
            SELECT id, created_at, level, stage, percent, message
            FROM job_events
            WHERE job_id = $1::uuid
            ORDER BY created_at DESC, id DESC
            LIMIT 120
        ) recent
        ORDER BY created_at ASC, id ASC
        """,
        job_id,
    )
    payload = _job_payload(row)
    if isinstance(payload.get("error"), str):
        payload["error"] = redact_text_urls(payload["error"])
    payload["payload"] = _redact_job_urls(payload.get("payload"))
    if payload.get("dry_run_result") is not None:
        payload["dry_run_result"] = _redact_job_urls(payload["dry_run_result"])
    payload["events"] = [
        {
            "id": e["id"],
            "created_at": _iso(e["created_at"]),
            "level": e["level"],
            "stage": e["stage"],
            "percent": float(e["percent"]) if e["percent"] is not None else None,
            "message": redact_text_urls(e["message"]),
        }
        for e in event_rows
    ]
    return payload


@app.post("/admin/jobs/{job_id}/cancel", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_cancel_job(job_id: str):
    """Cancel a pending/claimed job and release its episode back to the queue.

    A claimed job may still be running on blurb; the stale-complete guard in
    /worker/jobs/{id}/complete discards whatever it posts back because the job
    is no longer 'claimed'. Duration-probe jobs are left alone on the episode
    side — they target already-processed rows.
    """
    pool = db.get_pool()
    row = await pool.fetchrow(
        """
        UPDATE jobs
        SET status = 'failed',
            error = 'Cancelled by admin',
            error_type = 'cancelled'
        WHERE id = $1::uuid AND status IN ('pending', 'claimed')
        RETURNING kind, status, episode_id::text, payload
        """,
        job_id,
    )
    if not row:
        raise HTTPException(status_code=409, detail="Job is not pending or claimed")

    episode_before = None
    if row["episode_id"]:
        episode_before = await pool.fetchrow(
            "SELECT status, error_message FROM episodes WHERE id = $1::uuid",
            row["episode_id"],
        )

    await _add_job_event(
        pool, job_id, "Cancelled by admin", level="warning", stage="cancelled",
    )

    if row["kind"] == "process" and row["episode_id"]:
        await pool.execute(
            """
            UPDATE episodes
            SET status = 'discovered', error_message = 'Job cancelled by admin'
            WHERE id = $1::uuid AND status = 'downloading' AND blacklisted = FALSE
            """,
            row["episode_id"],
        )
    audit_id = await _audit(
        "job.cancel", target_type="job", target_id=job_id,
        detail={"kind": row["kind"], "previous_status": row["status"]},
        undo={
            "job_id": job_id,
            "episode_id": row["episode_id"],
            "episode_status": episode_before["status"] if episode_before else None,
            "episode_error": episode_before["error_message"] if episode_before else None,
        },
    )
    return {"status": "cancelled", "job_id": job_id, "audit_id": audit_id}


@app.post("/admin/jobs/{job_id}/prioritize", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_prioritize_job(job_id: str):
    """Move a pending job to the front of its queue."""
    pool = db.get_pool()
    previous = await pool.fetchrow(
        "SELECT priority FROM jobs WHERE id = $1::uuid AND status = 'pending'", job_id
    )
    result = await pool.execute(
        "UPDATE jobs SET priority = GREATEST(priority, 1) WHERE id = $1::uuid AND status = 'pending'",
        job_id,
    )
    if result == "UPDATE 0":
        raise HTTPException(status_code=409, detail="Only pending jobs can be prioritized")
    await _add_job_event(pool, job_id, "Prioritized by admin", stage="prioritized")
    audit_id = await _audit(
        "job.prioritize", target_type="job", target_id=job_id,
        detail={"previous_priority": previous["priority"] if previous else 0},
        undo={"job_id": job_id, "previous_priority": previous["priority"] if previous else 0},
    )
    return {"status": "prioritized", "job_id": job_id, "audit_id": audit_id}


@app.post("/admin/jobs/{job_id}/retry", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_retry_job(job_id: str):
    """Put a finished job back on the queue without losing its original payload."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        """
        SELECT j.id, j.kind, j.status, j.episode_id::text, j.payload,
               e.blacklisted
        FROM jobs j
        LEFT JOIN episodes e ON e.id = j.episode_id
        WHERE j.id = $1::uuid
        """,
        job_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    if row["status"] not in ("completed", "failed"):
        raise HTTPException(status_code=409, detail="Only finished jobs can be retried")
    if row["blacklisted"]:
        raise HTTPException(
            status_code=409,
            detail="The episode is blacklisted — remove the blacklist before retrying",
        )

    try:
        await pool.execute(
            """
            UPDATE jobs
            SET status = 'pending', error = NULL, error_type = NULL,
                claimed_at = NULL, claimed_by_worker = NULL,
                progress = '{}'::jsonb, progress_at = NULL, attempts = 0
            WHERE id = $1::uuid
            """,
            job_id,
        )
    except asyncpg.exceptions.UniqueViolationError:
        raise HTTPException(
            status_code=409,
            detail="The target already has an active job — wait for it to finish first",
        )

    if row["kind"] == "process" and row["episode_id"]:
        await pool.execute(
            """
            UPDATE episodes
            SET status = 'downloading', error_message = NULL,
                failure_streak = 0, next_attempt_at = NULL
            WHERE id = $1::uuid AND blacklisted = FALSE
            """,
            row["episode_id"],
        )
    wakeup_worker()
    await _add_job_event(pool, job_id, "Re-queued by admin", stage="retried")
    audit_id = await _audit(
        "job.retry", target_type="job", target_id=job_id,
        detail={"kind": row["kind"], "episode_id": row["episode_id"]},
    )
    return {"status": "queued", "job_id": job_id, "audit_id": audit_id}


@app.post("/admin/jobs/purge", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_purge_jobs(body: dict = Body(default={})):
    """Delete finished job history older than N days (default: everything)."""
    pool = db.get_pool()
    days = body.get("older_than_days")
    if days is None:
        result = await pool.execute("DELETE FROM jobs WHERE status IN ('completed', 'failed')")
    else:
        result = await pool.execute(
            "DELETE FROM jobs WHERE status IN ('completed', 'failed') "
            "AND COALESCE(finished_at, created_at) < now() - ($1::int * interval '1 day')",
            int(days),
        )
    deleted = int(result.split()[-1])
    await _audit(
        "jobs.purge", target_type="jobs",
        detail={"older_than_days": days, "deleted": deleted},
    )
    return {"status": "purged", "deleted": deleted}


@app.post("/admin/episodes/{episode_id}/update", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def update_episode_metadata(episode_id: str, body: dict):
    """Correct episode metadata without re-running the pipeline."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        "SELECT title, publication_date, duration_seconds FROM episodes WHERE id = $1::uuid",
        episode_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Episode not found")

    title = str(body.get("title", row["title"])).strip()
    if not title:
        raise HTTPException(status_code=400, detail="title cannot be empty")
    publication_date = body.get("publication_date", row["publication_date"])
    duration = body.get("duration_seconds", row["duration_seconds"])
    try:
        duration = float(duration) if duration not in (None, "") else None
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="duration_seconds must be a number")

    async with _transaction(pool) as conn:
        await conn.execute(
            """
            UPDATE episodes
            SET title = $1, publication_date = $2, duration_seconds = $3
            WHERE id = $4::uuid
            """,
            title, publication_date or None, duration, episode_id,
        )
        await conn.execute(
            """
            UPDATE transcript_chunks
            SET episode_title = $1, publication_date = $2
            WHERE episode_id = $3::uuid
            """,
            title, publication_date or None, episode_id,
        )
        audit_id = await _audit(
            "episode.update", target_type="episode", target_id=episode_id,
            detail={
                "title": title,
                "publication_date": str(publication_date or ""),
                "duration_seconds": duration,
            },
            pool=conn,
        )
    return {"status": "updated", "audit_id": audit_id}


@app.post("/admin/episodes/{episode_id}/merge", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def merge_duplicate_episode(episode_id: str, body: dict):
    """Merge a duplicate episode into this one.

    Requires both rows to belong to the same source. Chunks are moved only when
    the target has none and the duplicate does; if both already have chunks the
    merge is refused rather than silently discarding a transcript.
    """
    duplicate_id = str(body.get("duplicate_id", "")).strip()
    if not duplicate_id or duplicate_id == episode_id:
        raise HTTPException(status_code=400, detail="A different duplicate_id is required")

    pool = db.get_pool()
    target, duplicate = await asyncio.gather(
        pool.fetchrow(
            "SELECT id, source_id, title, publication_date, duration_seconds FROM episodes WHERE id = $1::uuid",
            episode_id,
        ),
        pool.fetchrow(
            "SELECT id, source_id, title, publication_date, duration_seconds FROM episodes WHERE id = $1::uuid",
            duplicate_id,
        ),
    )
    if not target or not duplicate:
        raise HTTPException(status_code=404, detail="Episode not found")
    if target["source_id"] != duplicate["source_id"]:
        raise HTTPException(status_code=409, detail="Episodes belong to different sources")

    target_chunks = await pool.fetchval(
        "SELECT COUNT(*) FROM transcript_chunks WHERE episode_id = $1::uuid", episode_id
    )
    duplicate_chunks = await pool.fetchval(
        "SELECT COUNT(*) FROM transcript_chunks WHERE episode_id = $1::uuid", duplicate_id
    )
    if target_chunks and duplicate_chunks:
        raise HTTPException(
            status_code=409,
            detail="Both episodes already have transcripts; delete the unwanted copy manually",
        )

    await cancel_process_job(duplicate_id, "Cancelled: duplicate merged")
    if duplicate_chunks:
        # Preserve the raw transcript under the target id so a future re-chunk
        # of the merged episode still works.
        try:
            transcript = await b2_download_transcript(duplicate_id)
            if transcript:
                await b2_upload_transcript(episode_id, transcript)
            await b2_delete_transcript(duplicate_id)
        except Exception as exc:
            logger.warning("Merge: transcript copy from %s to %s failed: %s", duplicate_id, episode_id, exc)

    async with _transaction(pool) as conn:
        await conn.execute(
            """
            UPDATE episodes
            SET publication_date = COALESCE(publication_date, $1),
                duration_seconds = COALESCE(duration_seconds, $2),
                title = CASE WHEN title = '' THEN $3 ELSE title END
            WHERE id = $4::uuid
            """,
            duplicate["publication_date"], duplicate["duration_seconds"],
            duplicate["title"], episode_id,
        )
        if duplicate_chunks:
            await conn.execute(
                "UPDATE transcript_chunks SET episode_id = $1::uuid WHERE episode_id = $2::uuid",
                episode_id, duplicate_id,
            )
        await conn.execute("DELETE FROM episodes WHERE id = $1::uuid", duplicate_id)
        audit_id = await _audit(
            "episode.merge", target_type="episode", target_id=episode_id,
            detail={"duplicate_id": duplicate_id, "moved_chunks": bool(duplicate_chunks)},
            pool=conn,
        )
    return {"status": "merged", "audit_id": audit_id}


@app.post("/admin/episodes/{episode_id}/retry", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def retry_episode(episode_id: str):
    """Retry a failed or stuck episode from the beginning. Force-queues it directly
    rather than resuming the whole scheduler as a side effect — retrying one
    episode shouldn't silently undo a deliberate (or auto-triggered) pause."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        "SELECT status, title FROM episodes WHERE id = $1::uuid", episode_id
    )
    if not row:
        raise HTTPException(status_code=404, detail="Episode not found")
    if row["status"] not in ("failed", "downloading"):
        raise HTTPException(
            status_code=409,
            detail=f"Episode is '{row['status']}' — only failed or stuck episodes can be retried",
        )
    if not row["title"]:
        raise HTTPException(
            status_code=409,
            detail="Episode has no title — the source lists it as private/unfetchable, so it can never download. Delete or blacklist it instead.",
        )
    await cancel_process_job(episode_id, "Cancelled by admin retry")
    async with _transaction(pool) as conn:
        await conn.execute(
            "UPDATE episodes SET status='discovered', error_message=NULL, "
            "failure_streak=0, next_attempt_at=NULL WHERE id=$1::uuid",
            episode_id,
        )
        audit_id = await _audit(
            "episode.retry", target_type="episode", target_id=episode_id,
            detail={"title": row["title"], "previous_status": row["status"]},
            pool=conn,
        )
    await queue_episodes_for_processing([episode_id])
    return {"status": "queued", "episode_id": episode_id, "audit_id": audit_id}


@app.post("/admin/episodes/{episode_id}/delete", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def delete_episode(episode_id: str):
    """Hard-delete an episode and all associated data (transcript, chunks)."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        "SELECT id, title, status FROM episodes WHERE id = $1::uuid", episode_id
    )
    if not row:
        raise HTTPException(status_code=404, detail="Episode not found")
    await cancel_process_job(episode_id, "Cancelled by admin delete")
    await b2_delete_transcript(episode_id)
    async with _transaction(pool) as conn:
        await conn.execute("DELETE FROM episodes WHERE id = $1::uuid", episode_id)
        await _audit(
            "episode.delete", target_type="episode", target_id=episode_id,
            detail={"title": row["title"], "status": row["status"], "undoable": False},
            pool=conn,
        )
    return {"status": "deleted", "episode_id": episode_id}


@app.post("/admin/episodes/{episode_id}/blacklist", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def blacklist_episode(episode_id: str):
    """Mark an episode as blacklisted — kept in DB to prevent re-discovery, but
    skipped by automatic processing. Cancels any in-flight process job first —
    without this, a download/transcribe already underway keeps running and its
    eventual result flips status to 'processed' behind the blacklist's back.
    A 'downloading' episode has no job driving it anymore once cancelled, so
    it's moved to 'blacklisted' rather than left stuck; any other status is
    left as-is (e.g. an already-processed episode keeps its transcript)."""
    pool = db.get_pool()
    episode = await pool.fetchrow(
        "SELECT status, error_message, blacklisted FROM episodes WHERE id = $1::uuid",
        episode_id,
    )
    if not episode:
        raise HTTPException(status_code=404, detail="Episode not found")
    await cancel_process_job(episode_id, "Cancelled by admin blacklist")
    result = await pool.execute(
        """
        UPDATE episodes
        SET blacklisted = TRUE,
            status = CASE WHEN status = 'downloading' THEN 'blacklisted' ELSE status END
        WHERE id = $1::uuid
        """,
        episode_id,
    )
    if result == "UPDATE 0":
        raise HTTPException(status_code=404, detail="Episode not found")
    audit_id = await _audit(
        "episode.blacklist", target_type="episode", target_id=episode_id,
        detail={"previous_status": episode["status"], "status": "blacklisted"},
        undo={
            "episode_id": episode_id,
            "blacklisted": bool(episode["blacklisted"]),
            "status": episode["status"],
            "error_message": episode["error_message"],
        },
    )
    return {"status": "blacklisted", "episode_id": episode_id, "audit_id": audit_id}


@app.post("/admin/episodes/{episode_id}/unblacklist", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def unblacklist_episode(episode_id: str):
    """Remove the blacklist flag from an episode. Auto-blacklisting (from the
    duration filter, or a 'too_short' processing outcome) also sets status to
    'blacklisted' directly — if we only cleared the flag here, the episode would
    be left with blacklisted=false but status='blacklisted' forever, a state no
    process/retry/retranscribe button matches. Reset status back to 'discovered'
    in that case so the episode re-enters the normal pipeline."""
    pool = db.get_pool()
    episode = await pool.fetchrow(
        "SELECT status, error_message, blacklisted FROM episodes WHERE id = $1::uuid",
        episode_id,
    )
    if not episode:
        raise HTTPException(status_code=404, detail="Episode not found")
    result = await pool.execute(
        """
        UPDATE episodes
        SET blacklisted   = FALSE,
            status        = CASE WHEN status = 'blacklisted' THEN 'discovered' ELSE status END,
            error_message = CASE WHEN status = 'blacklisted' THEN NULL ELSE error_message END
        WHERE id = $1::uuid
        """,
        episode_id,
    )
    if result == "UPDATE 0":
        raise HTTPException(status_code=404, detail="Episode not found")
    audit_id = await _audit(
        "episode.unblacklist", target_type="episode", target_id=episode_id,
        detail={"previous_status": episode["status"]},
        undo={
            "episode_id": episode_id,
            "blacklisted": bool(episode["blacklisted"]),
            "status": episode["status"],
            "error_message": episode["error_message"],
        },
    )
    wakeup_worker()
    return {"status": "unblacklisted", "episode_id": episode_id, "audit_id": audit_id}


@app.post("/admin/episodes/{episode_id}/retranscribe", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def retranscribe_episode(episode_id: str):
    """Delete existing transcript/chunks and re-run the full pipeline from download."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        "SELECT id, status, title FROM episodes WHERE id = $1::uuid", episode_id
    )
    if not row:
        raise HTTPException(status_code=404, detail="Episode not found")
    if row["status"] == "downloading":
        raise HTTPException(
            status_code=409,
            detail="Episode is currently downloading — wait for it to complete before retranscribing",
        )
    if not row["title"]:
        raise HTTPException(
            status_code=409,
            detail="Episode has no title — the source lists it as private/unfetchable, so it can never download. Delete or blacklist it instead.",
        )
    await cancel_process_job(episode_id, "Cancelled by retranscribe")

    async with _transaction(pool) as conn:
        await conn.execute(
            "UPDATE episodes SET status='discovered', error_message=NULL, "
            "failure_streak=0, next_attempt_at=NULL WHERE id=$1::uuid",
            episode_id,
        )
        await conn.execute("DELETE FROM transcript_chunks WHERE episode_id = $1::uuid", episode_id)
        audit_id = await _audit(
            "episode.retranscribe", target_type="episode", target_id=episode_id,
            detail={"title": row["title"]},
            pool=conn,
        )
    await queue_episodes_for_processing([episode_id])
    return {"status": "retranscribing", "episode_id": episode_id, "audit_id": audit_id}


async def recover_interrupted_rechunk_runs() -> int:
    """Mark rechunk runs left 'running' by a previous conductor process as interrupted."""
    pool = db.get_pool()
    result = await pool.execute(
        """
        UPDATE rechunk_runs
        SET status = 'interrupted',
            finished_at = COALESCE(finished_at, now()),
            error = COALESCE(error, 'Conductor restarted before rechunk run finished')
        WHERE status = 'running'
        """
    )
    try:
        n = int(str(result).split()[-1])
    except (ValueError, IndexError, AttributeError):
        n = 0
    if n:
        logger.warning("Rechunk recovery: marked %d interrupted run(s)", n)
    return n


async def _create_rechunk_run(total: int, target_words: int, podcast_id: str | None) -> int | None:
    pool = db.get_pool()
    value = await pool.fetchval(
        """
        INSERT INTO rechunk_runs
            (status, total, queued, target_words, podcast_id, finished_at)
        VALUES
            ($1, $2, $3, $4, $5, CASE WHEN $2 = 0 THEN now() ELSE NULL END)
        RETURNING id
        """,
        "completed" if total == 0 else "running",
        total,
        total,
        target_words,
        podcast_id,
    )
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


async def _record_rechunk_progress(
    run_id: int | None,
    *,
    completed: int = 0,
    failed: int = 0,
    skipped: int = 0,
) -> None:
    """Atomically advance one rechunk run's counters and finalize it when done."""
    if run_id is None:
        return
    try:
        pool = db.get_pool()
        await pool.execute(
            """
            UPDATE rechunk_runs
            SET completed = completed + $2,
                failed    = failed + $3,
                skipped   = skipped + $4,
                finished_at = CASE
                    WHEN completed + $2 + failed + $3 + skipped + $4 >= total
                    THEN now()
                    ELSE finished_at
                END,
                status = CASE
                    WHEN completed + $2 + failed + $3 + skipped + $4 >= total
                    THEN CASE WHEN failed + $3 > 0 THEN 'failed' ELSE 'completed' END
                    ELSE 'running'
                END
            WHERE id = $1
            """,
            run_id, completed, failed, skipped,
        )
    except Exception as exc:
        logger.warning("Failed to record rechunk progress for run %s: %s", run_id, exc)


@app.post("/admin/episodes/rechunk", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def rechunk_all_episodes(
    podcast_id: str | None = Query(None),
    dry_run: bool = Query(False),
):
    """
    Re-chunk all processed episodes from stored raw segments using the current
    chunk_target_words setting. Runs in the background; returns episode count queued.
    Pass dry_run=true to count affected episodes without executing.
    """
    pool = db.get_pool()
    target_words = await pipeline_settings.get_int("chunk_target_words") or 50

    if podcast_id:
        rows = await pool.fetch(
            """SELECT e.id::text FROM episodes e
               JOIN sources s ON e.source_id = s.id
               WHERE e.status = 'processed' AND s.podcast_id = $1""",
            podcast_id,
        )
    else:
        rows = await pool.fetch(
            "SELECT id::text FROM episodes WHERE status = 'processed'"
        )

    if dry_run:
        return {"queued": len(rows), "target_words": target_words, "dry_run": True}

    run_id = await _create_rechunk_run(len(rows), target_words, podcast_id)
    if run_id is None:
        logger.warning("Rechunk: could not create persisted run record; progress will not be tracked")

    sem = asyncio.Semaphore(4)

    async def _rechunk(episode_id: str) -> None:
        async with sem:
            try:
                from activities.b2 import download_transcript as b2_download_transcript
                transcript = await b2_download_transcript(episode_id)
                if not transcript:
                    logger.warning("rechunk: no transcript in B2 for episode %s, skipping", episode_id)
                    await _record_rechunk_progress(run_id, skipped=1)
                    return
                await process_transcript(episode_id, transcript, target_words=target_words)
                await _record_rechunk_progress(run_id, completed=1)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("rechunk failed for episode %s: %s", episode_id, exc)
                await _record_rechunk_progress(run_id, failed=1)

    for row in rows:
        spawn_background_task(_rechunk(row["id"]), name=f"rechunk:{row['id']}")

    await _audit(
        "episodes.rechunk", target_type="episode-set",
        detail={
            "podcast_id": podcast_id,
            "queued": len(rows),
            "target_words": target_words,
            "run_id": run_id,
        },
    )
    return {"queued": len(rows), "target_words": target_words, "run_id": run_id}


@app.post("/admin/episodes/process-discovered", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def process_all_discovered(podcast_id: str | None = Query(None)):
    """Queue discovered episodes through the pipeline immediately, optionally
    filtered by podcast. An explicit request, so bypasses auto_download/pause."""
    pool = db.get_pool()
    if podcast_id:
        rows = await pool.fetch(
            """SELECT e.id::text FROM episodes e
               JOIN sources s ON e.source_id = s.id
               WHERE e.status = 'discovered' AND e.blacklisted = FALSE AND s.podcast_id = $1""",
            podcast_id,
        )
    else:
        rows = await pool.fetch(
            "SELECT id::text FROM episodes WHERE status = 'discovered' AND blacklisted = FALSE"
        )
    queued = await queue_episodes_for_processing([r["id"] for r in rows])
    await _audit(
        "episodes.process_discovered", target_type="episode-set",
        detail={"podcast_id": podcast_id, "queued": queued},
    )
    return {"queued": queued}


_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


async def _resolve_episode_ids(
    pool, body: BulkActionRequest,
) -> list[str]:
    """Resolve a bulk target set from explicit ids or the active filter."""
    if body.all_matching and body.filter:
        f = body.filter
        args = _episode_filter_args(f.status, f.podcast_id, f.site, f.q)
        rows = await pool.fetch(
            f"""
            SELECT e.id::text
            FROM episodes e
            JOIN sources  s ON s.id = e.source_id
            JOIN podcasts p ON p.id = s.podcast_id
            {_episode_filter_sql()}
            LIMIT 5001
            """,
            *args,
        )
        if len(rows) > 5000:
            raise HTTPException(
                status_code=400,
                detail="That filter matches more than 5,000 episodes — narrow it first",
            )
        return [r["id"] for r in rows]

    seen: set[str] = set()
    ids: list[str] = []
    for raw in body.episode_ids:
        episode_id = str(raw)
        if episode_id in seen:
            continue
        seen.add(episode_id)
        ids.append(episode_id)
    return ids


@app.post("/admin/episodes/bulk-action", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def bulk_episode_action(body: BulkActionRequest):
    """Apply an action to a set of episodes.

    Targets can be explicit ids or `all_matching` + the same filters as
    /admin/episodes (this is what powers "select all N matching" in the
    console). Actions are executed set-wise instead of one query per episode,
    so a 500-episode retry is a handful of statements, not 1,500.
    """
    if body.action not in ("retry", "process", "delete", "blacklist", "unblacklist", "retranscribe"):
        raise HTTPException(status_code=400, detail="invalid action")

    pool = db.get_pool()
    ids = await _resolve_episode_ids(pool, body)
    if not ids:
        return {"queued": 0, "total": 0, "results": []}

    valid_ids = [i for i in ids if _UUID_RE.match(i)]
    results: list[dict] = [
        {"id": i, "ok": False, "detail": "invalid episode id"} for i in ids if i not in valid_ids
    ]
    rows = await pool.fetch(
        "SELECT id::text, status, title, blacklisted FROM episodes WHERE id = ANY($1::uuid[])",
        valid_ids,
    )
    by_id = {r["id"]: r for r in rows}
    for episode_id in valid_ids:
        if episode_id not in by_id:
            results.append({"id": episode_id, "ok": False, "detail": "not found"})

    action = body.action
    found_ids = [i for i in valid_ids if i in by_id]

    if action == "blacklist":
        if found_ids:
            async with _transaction(pool) as conn:
                await conn.execute(
                    """
                    UPDATE jobs SET status = 'failed', error = $2
                    WHERE kind = 'process' AND status IN ('pending', 'claimed')
                      AND episode_id = ANY($1::uuid[])
                    """,
                    found_ids, "Cancelled by admin blacklist",
                )
                await conn.execute(
                    """
                    UPDATE episodes
                    SET blacklisted = TRUE,
                        status = CASE WHEN status = 'downloading' THEN 'blacklisted' ELSE status END
                    WHERE id = ANY($1::uuid[])
                    """,
                    found_ids,
                )
                audit_id = await _audit(
                    "episodes.bulk.blacklist", target_type="episode-set",
                    detail={"action": action, "total": len(ids), "ok": len(found_ids)},
                    pool=conn,
                )
        else:
            audit_id = await _audit(
                "episodes.bulk.blacklist", target_type="episode-set",
                detail={"action": action, "total": len(ids), "ok": 0},
            )
        results.extend({"id": i, "ok": True} for i in found_ids)
        return {
            "queued": sum(1 for r in results if r["ok"]),
            "total": len(ids),
            "results": results,
            "audit_id": audit_id,
        }

    if action == "delete":
        if found_ids:
            await pool.execute(
                """
                UPDATE jobs SET status = 'failed', error = $2
                WHERE kind = 'process' AND status IN ('pending', 'claimed')
                  AND episode_id = ANY($1::uuid[])
                """,
                found_ids, "Cancelled by admin delete",
            )
        sem = asyncio.Semaphore(8)
        ok_to_delete: list[str] = []

        async def _delete_blob(episode_id: str):
            async with sem:
                try:
                    await b2_delete_transcript(episode_id)
                    return episode_id, None
                except Exception as exc:
                    return episode_id, str(exc)

        delete_results = await asyncio.gather(*(_delete_blob(i) for i in found_ids))
        for episode_id, error in delete_results:
            if error:
                results.append({"id": episode_id, "ok": False, "detail": f"transcript delete failed: {error}"})
            else:
                ok_to_delete.append(episode_id)
        if ok_to_delete:
            async with _transaction(pool) as conn:
                await conn.execute(
                    "DELETE FROM episodes WHERE id = ANY($1::uuid[])", ok_to_delete
                )
                audit_id = await _audit(
                    "episodes.bulk.delete", target_type="episode-set",
                    detail={"action": action, "total": len(ids), "ok": len(ok_to_delete)},
                    pool=conn,
                )
        else:
            audit_id = await _audit(
                "episodes.bulk.delete", target_type="episode-set",
                detail={"action": action, "total": len(ids), "ok": 0},
            )
        results.extend({"id": i, "ok": True} for i in ok_to_delete)
        return {
            "queued": sum(1 for r in results if r["ok"]),
            "total": len(ids),
            "results": results,
            "audit_id": audit_id,
        }

    if action == "unblacklist":
        if found_ids:
            async with _transaction(pool) as conn:
                await conn.execute(
                    """
                    UPDATE episodes
                    SET blacklisted   = FALSE,
                        status        = CASE WHEN status = 'blacklisted' THEN 'discovered' ELSE status END,
                        error_message = CASE WHEN status = 'blacklisted' THEN NULL ELSE error_message END,
                        failure_streak = 0,
                        next_attempt_at = NULL
                    WHERE id = ANY($1::uuid[])
                    """,
                    found_ids,
                )
                audit_id = await _audit(
                    "episodes.bulk.unblacklist", target_type="episode-set",
                    detail={"total": len(ids), "ok": len(found_ids)},
                    pool=conn,
                )
            wakeup_worker()
        else:
            audit_id = await _audit(
                "episodes.bulk.unblacklist", target_type="episode-set",
                detail={"total": len(ids), "ok": 0},
            )
        results.extend({"id": i, "ok": True} for i in found_ids)
        return {
            "queued": sum(1 for r in results if r["ok"]),
            "total": len(ids),
            "results": results,
            "audit_id": audit_id,
        }

    # process / retry / retranscribe all end with a force-queued process job.
    eligible: list[str] = []
    for episode_id in found_ids:
        row = by_id[episode_id]
        if row["blacklisted"]:
            results.append({"id": episode_id, "ok": False, "detail": "blacklisted"})
            continue
        if not row["title"]:
            results.append({"id": episode_id, "ok": False, "detail": "no title — private/unfetchable, can never download"})
            continue
        if action == "process" and row["status"] != "discovered":
            results.append({"id": episode_id, "ok": False, "detail": f"cannot process '{row['status']}'"})
            continue
        if action == "retry" and row["status"] not in ("failed", "downloading"):
            results.append({"id": episode_id, "ok": False, "detail": f"cannot retry '{row['status']}'"})
            continue
        if action == "retranscribe" and row["status"] == "downloading":
            results.append({"id": episode_id, "ok": False, "detail": "episode is currently downloading"})
            continue
        eligible.append(episode_id)

    if eligible and action in ("retry", "retranscribe"):
        async with _transaction(pool) as conn:
            await conn.execute(
                """
                UPDATE jobs SET status = 'failed', error = $2
                WHERE kind = 'process' AND status IN ('pending', 'claimed')
                  AND episode_id = ANY($1::uuid[])
                """,
                eligible,
                "Cancelled by admin retry" if action == "retry" else "Cancelled by retranscribe",
            )
            await conn.execute(
                "UPDATE episodes SET status = 'discovered', error_message = NULL, "
                "failure_streak = 0, next_attempt_at = NULL WHERE id = ANY($1::uuid[])",
                eligible,
            )
            if action == "retranscribe":
                await conn.execute(
                    "DELETE FROM transcript_chunks WHERE episode_id = ANY($1::uuid[])",
                    eligible,
                )
            audit_id = await _audit(
                f"episodes.bulk.{action}", target_type="episode-set",
                detail={"action": action, "total": len(ids), "ok": len(eligible)},
                pool=conn,
            )
        await queue_episodes_for_processing(eligible)
        results.extend({"id": i, "ok": True} for i in eligible)
    elif eligible:
        # 'process': nothing to reset before queueing.
        audit_id = await _audit(
            f"episodes.bulk.{action}", target_type="episode-set",
            detail={"action": action, "total": len(ids), "ok": len(eligible)},
        )
        await queue_episodes_for_processing(eligible)
        results.extend({"id": i, "ok": True} for i in eligible)
    else:
        audit_id = await _audit(
            f"episodes.bulk.{action}", target_type="episode-set",
            detail={"action": action, "total": len(ids), "ok": len(eligible)},
        )
    return {
        "queued": len(eligible),
        "total": len(ids),
        "results": results,
        "audit_id": audit_id,
    }


def _episode_filter_args(status, podcast_id, site, q):
    """Shared filter state for /admin/episodes and bulk-by-filter actions."""
    blacklisted_only = status == "blacklisted"
    attention = status == "attention"
    status_filter = None if status in (None, "all", "blacklisted", "attention") else status
    podcast_filter = None if podcast_id in (None, "all") else podcast_id
    site_filter = None if site in (None, "all") else site
    return [blacklisted_only, status_filter, podcast_filter, site_filter, q, attention]


def _episode_filter_sql() -> str:
    return """
        WHERE ($1::boolean IS NOT TRUE OR e.blacklisted = TRUE)
          AND ($2::text IS NULL OR e.status = $2)
          AND ($3::text IS NULL OR s.podcast_id = $3)
          AND ($4::text IS NULL OR s.site = $4)
          AND ($5::text IS NULL OR
               e.title        ILIKE '%' || $5 || '%' OR
               p.display_name ILIKE '%' || $5 || '%' OR
               s.name         ILIKE '%' || $5 || '%')
          AND ($6::boolean IS NOT TRUE OR e.status IN ('failed', 'orphaned'))
    """


_EPISODE_SORTS = {
    "newest": "e.publication_date DESC NULLS LAST, e.created_at DESC",
    "oldest": "e.publication_date ASC NULLS LAST, e.created_at ASC",
    "updated": "e.updated_at DESC NULLS LAST",
    "title": "e.title ASC",
    "status": "e.status ASC, e.publication_date DESC NULLS LAST",
    "duration": "e.duration_seconds DESC NULLS LAST",
}


@app.get("/admin/episodes", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_list_episodes(
    status: str | None = Query(
        None,
        description="Status value, 'attention' (failed + orphaned), "
                    "'blacklisted', or omit/'all' for no filter",
    ),
    podcast_id: str | None = Query(None),
    site: str | None = Query(None),
    q: str | None = Query(None, description="Case-insensitive title/podcast/source substring filter"),
    sort: str = Query("newest", description="newest | oldest | updated | title | status | duration"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
):
    """Paginated, server-filtered episode list for the admin console.

    Each row carries its live process job (if any) including progress, so the
    table can distinguish "downloading 42%" from "transcribing" without a
    second request per row. Status-tab counts stay global, matching the tab UX.
    """
    pool = db.get_pool()
    offset = (page - 1) * page_size
    filter_args = _episode_filter_args(status, podcast_id, site, q)
    filter_sql = _episode_filter_sql()
    order_sql = _EPISODE_SORTS.get(sort, _EPISODE_SORTS["newest"])

    rows, total_row, counts_rows = await asyncio.gather(
        pool.fetch(
            f"""
            SELECT
                e.id::text, e.video_id, e.title, e.publication_date, e.status,
                e.error_message, e.blacklisted, s.podcast_id, p.display_name AS podcast_name,
                s.name AS source_name, s.site, e.duration_seconds,
                e.created_at, e.updated_at,
                aj.id::text AS active_job_id,
                aj.status AS active_job_status,
                aj.claimed_by_worker AS active_job_worker,
                aj.claimed_at AS active_job_claimed_at,
                aj.created_at AS active_job_created_at,
                aj.progress AS active_job_progress,
                aj.attempts AS active_job_attempts,
                aj.priority AS active_job_priority
            FROM episodes e
            JOIN sources  s ON s.id = e.source_id
            JOIN podcasts p ON p.id = s.podcast_id
            LEFT JOIN LATERAL (
                SELECT j.id, j.status, j.claimed_by_worker, j.claimed_at,
                       j.created_at, j.progress, j.attempts, j.priority
                FROM jobs j
                WHERE j.kind = 'process' AND j.episode_id = e.id
                  AND j.status IN ('pending', 'claimed')
                ORDER BY (j.status = 'claimed') DESC, j.created_at DESC
                LIMIT 1
            ) aj ON TRUE
            {filter_sql}
            ORDER BY {order_sql}
            LIMIT ${len(filter_args) + 1} OFFSET ${len(filter_args) + 2}
            """,
            *filter_args, page_size, offset,
        ),
        pool.fetchrow(
            f"""
            SELECT COUNT(*)
            FROM episodes e
            JOIN sources  s ON s.id = e.source_id
            JOIN podcasts p ON p.id = s.podcast_id
            {filter_sql}
            """,
            *filter_args,
        ),
        pool.fetch(
            "SELECT status, COUNT(*) AS n, COUNT(*) FILTER (WHERE blacklisted) AS bl "
            "FROM episodes GROUP BY status"
        ),
    )

    counts: dict[str, int] = {"all": 0, "blacklisted": 0, "attention": 0}
    for r in counts_rows:
        counts[r["status"]] = r["n"]
        counts["all"] += r["n"]
        counts["blacklisted"] += r["bl"]
        if r["status"] in ("failed", "orphaned"):
            counts["attention"] += r["n"]

    episodes = []
    for row in rows:
        episode = {
            k: row[k]
            for k in (
                "id", "video_id", "title", "publication_date", "status",
                "error_message", "blacklisted", "podcast_id", "podcast_name",
                "source_name", "site", "duration_seconds", "created_at", "updated_at",
            )
        }
        episode["youtube_url"] = f"https://youtube.com/watch?v={row['video_id']}"
        episode["active_job"] = (
            {
                "id": row["active_job_id"],
                "kind": "process",
                "status": row["active_job_status"],
                "claimed_by_worker": row["active_job_worker"],
                "claimed_at": _iso(row["active_job_claimed_at"]),
                "created_at": _iso(row["active_job_created_at"]),
                "progress": row["active_job_progress"] or {},
                "attempts": row["active_job_attempts"],
                "priority": row["active_job_priority"],
            }
            if row["active_job_id"]
            else None
        )
        episodes.append(episode)

    return {
        "episodes": episodes,
        "total": total_row["count"],
        "page": page,
        "page_size": page_size,
        "counts": counts,
    }


@app.get("/admin/episodes/export", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_export_episodes(
    status: str | None = Query(None),
    podcast_id: str | None = Query(None),
    site: str | None = Query(None),
    q: str | None = Query(None),
    sort: str = Query("newest"),
):
    """CSV export of the current episode filter (up to 50k rows)."""
    pool = db.get_pool()
    args = _episode_filter_args(status, podcast_id, site, q)
    order_sql = _EPISODE_SORTS.get(sort, _EPISODE_SORTS["newest"])
    rows = await pool.fetch(
        f"""
        SELECT e.title, p.display_name AS podcast_name, s.name AS source_name, s.site,
               e.status, e.publication_date, e.duration_seconds, e.blacklisted,
               e.error_message, e.video_id, e.created_at, e.updated_at
        FROM episodes e
        JOIN sources  s ON s.id = e.source_id
        JOIN podcasts p ON p.id = s.podcast_id
        {_episode_filter_sql()}
        ORDER BY {order_sql}
        LIMIT 50000
        """,
        *args,
    )
    return _csv_response(
        "palpal-episodes.csv",
        [
            "title", "podcast", "source", "site", "status", "published", "duration_seconds",
            "blacklisted", "error_message", "video_id", "created_at", "updated_at",
        ],
        [
            [
                r["title"], r["podcast_name"], r["source_name"], r["site"], r["status"],
                r["publication_date"], r["duration_seconds"], r["blacklisted"],
                redact_text_urls(r["error_message"]), r["video_id"],
                _iso(r["created_at"]), _iso(r["updated_at"]),
            ]
            for r in rows
        ],
    )


@app.get("/admin/episodes/{episode_id}", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_episode_detail(episode_id: str):
    """Everything the console's episode drawer needs, in one request."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        """
        SELECT e.id::text, e.video_id, e.title, e.publication_date, e.status,
               e.error_message, e.blacklisted, e.duration_seconds,
               e.created_at, e.updated_at,
               s.id::text AS source_id, s.name AS source_name, s.site,
               p.id AS podcast_id, p.display_name AS podcast_name,
               (SELECT COUNT(*) FROM transcript_chunks tc WHERE tc.episode_id = e.id) AS chunk_count,
               (SELECT COALESCE(SUM(tc.word_count), 0) FROM transcript_chunks tc WHERE tc.episode_id = e.id) AS word_count,
               (SELECT MIN(tc.start_time) FROM transcript_chunks tc WHERE tc.episode_id = e.id) AS first_chunk_at,
               (SELECT MAX(tc.end_time) FROM transcript_chunks tc WHERE tc.episode_id = e.id) AS last_chunk_at
        FROM episodes e
        JOIN sources  s ON s.id = e.source_id
        JOIN podcasts p ON p.id = s.podcast_id
        WHERE e.id = $1::uuid
        """,
        episode_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Episode not found")

    jobs = await pool.fetch(
        """
        SELECT id::text, kind, status, error, error_type, attempts, priority,
               progress, progress_at, created_at, claimed_at, finished_at,
               claimed_by_worker
        FROM jobs
        WHERE episode_id = $1::uuid
        ORDER BY created_at DESC
        LIMIT 25
        """,
        episode_id,
    )

    chunk_meta = await pool.fetch(
        """
        SELECT chunk_index, start_time, end_time, word_count,
               LENGTH(text) AS chars
        FROM transcript_chunks
        WHERE episode_id = $1::uuid
        ORDER BY chunk_index
        """,
        episode_id,
    )
    chunk_preview = await pool.fetch(
        """
        SELECT chunk_index, start_time, end_time, word_count, text
        FROM transcript_chunks
        WHERE episode_id = $1::uuid
        ORDER BY chunk_index
        LIMIT 80
        """,
        episode_id,
    )

    empty_chunks = sum(1 for c in chunk_meta if (c["word_count"] or 0) <= 0 or (c["chars"] or 0) <= 0)
    max_gap = 0.0
    previous_end = None
    for chunk in chunk_meta:
        start = float(chunk["start_time"] or 0)
        end = float(chunk["end_time"] or 0)
        if previous_end is not None:
            max_gap = max(max_gap, max(0.0, start - previous_end))
        previous_end = end
    first_start = float(chunk_meta[0]["start_time"]) if chunk_meta else 0.0
    last_end = float(chunk_meta[-1]["end_time"]) if chunk_meta else 0.0
    expected_duration = float(row["duration_seconds"]) if row["duration_seconds"] else None
    short_transcript = bool(
        expected_duration
        and expected_duration > 60
        and last_end > 0
        and last_end < expected_duration * 0.65
    )

    index = {
        "chunk_count": len(chunk_meta),
        "word_count": sum(int(c["word_count"] or 0) for c in chunk_meta),
        "coverage_seconds": max(0.0, last_end - first_start),
        "first_chunk_at": first_start,
        "last_chunk_at": last_end,
        "max_gap_seconds": round(max_gap, 1),
        "empty_chunks": empty_chunks,
        "short_transcript": short_transcript,
        "expected_duration_seconds": expected_duration,
        "chunks": [
            {
                "chunk_index": c["chunk_index"],
                "start_time": float(c["start_time"] or 0),
                "end_time": float(c["end_time"] or 0),
                "word_count": int(c["word_count"] or 0),
                "text": c["text"],
            }
            for c in chunk_preview
        ],
    }

    episode = dict(row)
    episode["youtube_url"] = f"https://youtube.com/watch?v={row['video_id']}"
    return {"episode": episode, "jobs": [_job_payload(j) for j in jobs], "index": index}


@app.post("/admin/podcasts/cache/bust", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def bust_podcasts_cache_endpoint() -> dict:
    """Force the next /podcasts request to re-query the DB. Every admin action that
    changes podcast/source config already does this automatically."""
    caches.bust_podcasts_cache()
    return {"status": "busted"}


@app.get("/admin/podcasts", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_list_podcasts():
    """All podcasts (including disabled) with source config and live stats.

    Stats are included here so the console can render the podcast page without
    joining a second aggregate endpoint that disagrees with /admin/overview.
    """
    pool = db.get_pool()
    pod_rows, src_rows = await asyncio.gather(
        pool.fetch(
            """
            SELECT p.id, p.display_name, p.enabled, p.display_order, p.priority,
                   COUNT(DISTINCT s.id) AS source_count,
                   COUNT(e.id) AS total,
                   COUNT(*) FILTER (WHERE e.status = 'discovered')  AS discovered,
                   COUNT(*) FILTER (WHERE e.status = 'downloading') AS downloading,
                   COUNT(*) FILTER (WHERE e.status = 'processed')   AS processed,
                   COUNT(*) FILTER (WHERE e.status = 'failed')      AS failed,
                   COUNT(*) FILTER (WHERE e.status = 'orphaned')    AS orphaned,
                   COUNT(*) FILTER (WHERE e.blacklisted)            AS blacklisted
            FROM podcasts p
            LEFT JOIN sources  s ON s.podcast_id = p.id
            LEFT JOIN episodes e ON e.source_id  = s.id
            GROUP BY p.id, p.display_name, p.enabled, p.display_order, p.priority
            ORDER BY p.display_order, p.id
            """
        ),
        pool.fetch(
            """
            SELECT s.id::text, s.podcast_id, s.name, s.site, s.url, s.enabled, s.filters,
                   COUNT(e.id) AS episode_count,
                   COUNT(*) FILTER (WHERE e.status = 'processed') AS processed,
                   COUNT(*) FILTER (WHERE e.status IN ('failed', 'orphaned')) AS problems,
                   lj.status AS last_discover_status,
                   lj.created_at AS last_discover_at,
                   lj.error AS last_discover_error
            FROM sources s
            LEFT JOIN episodes e ON e.source_id = s.id
            LEFT JOIN LATERAL (
                SELECT status, created_at, error
                FROM jobs
                WHERE kind = 'discover' AND source_id = s.id
                ORDER BY created_at DESC
                LIMIT 1
            ) lj ON TRUE
            GROUP BY s.id, s.podcast_id, s.name, s.site, s.url, s.enabled, s.filters,
                     lj.status, lj.created_at, lj.error
            ORDER BY s.name
            """
        ),
    )

    pods = {r["id"]: {**dict(r), "sources": []} for r in pod_rows}
    for s in src_rows:
        entry = dict(s)
        f = entry["filters"]
        entry["filters"] = f if isinstance(f, dict) else (json.loads(f) if isinstance(f, str) else {})
        entry["last_discover_at"] = _iso(entry.get("last_discover_at"))
        pid = entry.pop("podcast_id")
        if pid in pods:
            pods[pid]["sources"].append(entry)
    return list(pods.values())


@app.put("/admin/podcasts/order", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def reorder_podcasts(body: dict):
    """Persist a complete podcast order in one statement.

    The old panel issued one PUT per changed row after a drag; reordering ten
    podcasts meant ten round-trips and ten cache busts.
    """
    ids = body.get("ids")
    if not isinstance(ids, list) or not ids:
        raise HTTPException(status_code=400, detail="ids must be a non-empty list")
    pool = db.get_pool()
    await pool.execute(
        """
        UPDATE podcasts p
        SET display_order = u.ord - 1
        FROM unnest($1::text[]) WITH ORDINALITY AS u(id, ord)
        WHERE p.id = u.id
        """,
        [str(i) for i in ids],
    )
    caches.bust_podcasts_cache()
    return {"status": "reordered", "count": len(ids)}


@app.post("/admin/podcasts", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def create_podcast(body: dict):
    """Create a new podcast."""
    pod_id = str(body.get("id", "")).strip()
    if not pod_id:
        raise HTTPException(status_code=400, detail="id is required")
    pool = db.get_pool()
    try:
        await pool.execute(
            "INSERT INTO podcasts (id, display_name, enabled, display_order) VALUES ($1, $2, $3, $4)",
            pod_id, body.get("display_name", pod_id),
            bool(body.get("enabled", True)), int(body.get("display_order", 0)),
        )
    except Exception as e:
        if "unique" in str(e).lower() or "duplicate" in str(e).lower():
            raise HTTPException(status_code=409, detail="Podcast ID already exists")
        raise
    caches.bust_podcasts_cache()
    await _audit(
        "podcast.create", target_type="podcast", target_id=pod_id,
        detail={"display_name": body.get("display_name", pod_id)},
    )
    return {"status": "created", "id": pod_id}


@app.put("/admin/podcasts/{podcast_id}", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def update_podcast(podcast_id: str, body: dict):
    """Update podcast metadata."""
    pool = db.get_pool()
    result = await pool.execute(
        "UPDATE podcasts SET display_name=$1, enabled=$2, display_order=$3, priority=$4 WHERE id=$5",
        body.get("display_name", podcast_id),
        bool(body.get("enabled", True)), int(body.get("display_order", 0)),
        int(body.get("priority", 0)), podcast_id,
    )
    if result == "UPDATE 0":
        raise HTTPException(status_code=404, detail="Podcast not found")
    caches.bust_podcasts_cache()
    await _audit(
        "podcast.update", target_type="podcast", target_id=podcast_id,
        detail={
            "display_name": body.get("display_name", podcast_id),
            "enabled": bool(body.get("enabled", True)),
            "display_order": int(body.get("display_order", 0)),
        },
    )
    return {"status": "updated"}


@app.delete("/admin/podcasts/{podcast_id}", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_delete_podcast(podcast_id: str):
    """Delete a podcast and all its sources and episodes (cascade). Cancels
    any live discover/process jobs underneath it first — see
    cancel_jobs_for_podcast for why a bare cascade delete isn't enough."""
    pool = db.get_pool()
    episode_rows = await pool.fetch(
        """
        SELECT e.id::text AS id
        FROM episodes e JOIN sources s ON s.id = e.source_id
        WHERE s.podcast_id = $1
        """,
        podcast_id,
    )
    await cancel_jobs_for_podcast(podcast_id, "Cancelled: podcast deleted")
    async with _transaction(pool) as conn:
        result = await conn.execute("DELETE FROM podcasts WHERE id = $1", podcast_id)
        if result == "DELETE 0":
            raise HTTPException(status_code=404, detail="Podcast not found")
        await _audit(
            "podcast.delete", target_type="podcast", target_id=podcast_id,
            detail={"undoable": False},
            pool=conn,
        )
    await _delete_transcripts_for_episodes([r["id"] for r in episode_rows])
    caches.bust_podcasts_cache()
    return {"status": "deleted"}



def _normalize_youtube_url(url: str) -> str:
    """
    If a YouTube URL contains a playlist param, return the canonical playlist URL.
    e.g. https://youtu.be/VIDEO?list=PL... → https://www.youtube.com/playlist?list=PL...
    """
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    if "list" in qs:
        playlist_id = qs["list"][0]
        return f"https://www.youtube.com/playlist?list={playlist_id}"
    return url


@app.post("/admin/podcasts/{podcast_id}/sources", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def create_source(podcast_id: str, body: dict):
    """Add a source to a podcast."""
    pool = db.get_pool()
    filters = body.get("filters", {})
    site = str(body.get("site") or "youtube").strip()
    try:
        url = await validate_source_url(site, str(body.get("url") or ""))
    except InvalidSourceUrl as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if site == "youtube":
        url = _normalize_youtube_url(url)
    enabled = bool(body.get("enabled", True))
    row = await pool.fetchrow(
        "INSERT INTO sources (podcast_id, name, site, url, enabled, filters) VALUES ($1, $2, $3, $4, $5, $6::jsonb) RETURNING id::text",
        podcast_id, body.get("name", ""), site,
        url, enabled, json.dumps(filters),
    )
    caches.bust_podcasts_cache()
    await _audit(
        "source.create", target_type="source", target_id=row["id"],
        detail={"podcast_id": podcast_id, "name": body.get("name", ""), "site": site},
    )
    return {"status": "created"}


@app.put("/admin/sources/{source_id}", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def update_source(source_id: str, body: dict):
    """Update a source."""
    pool = db.get_pool()
    filters = body.get("filters", {})
    site = str(body.get("site") or "youtube").strip()
    try:
        url = await validate_source_url(site, str(body.get("url") or ""))
    except InvalidSourceUrl as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if site == "youtube":
        url = _normalize_youtube_url(url)
    enabled = bool(body.get("enabled", True))
    row = await pool.fetchrow(
        "UPDATE sources SET name=$1, site=$2, url=$3, enabled=$4, filters=$5::jsonb WHERE id=$6::uuid RETURNING podcast_id",
        body.get("name", ""), site, url, enabled, json.dumps(filters), source_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Source not found")
    caches.bust_podcasts_cache()
    await _audit(
        "source.update", target_type="source", target_id=source_id,
        detail={"name": body.get("name", ""), "site": site, "enabled": enabled},
    )
    return {"status": "updated"}


@app.delete("/admin/sources/{source_id}", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_delete_source(source_id: str):
    """Delete a source (cascades to its episodes). Cancels any live discover
    job for it and process jobs for its episodes first — see
    cancel_jobs_for_source for why a bare cascade delete isn't enough."""
    pool = db.get_pool()
    episode_rows = await pool.fetch(
        "SELECT id::text AS id FROM episodes WHERE source_id = $1::uuid", source_id
    )
    await cancel_jobs_for_source(source_id, "Cancelled: source deleted")
    async with _transaction(pool) as conn:
        result = await conn.execute("DELETE FROM sources WHERE id = $1::uuid", source_id)
        if result == "DELETE 0":
            raise HTTPException(status_code=404, detail="Source not found")
        await _audit(
            "source.delete", target_type="source", target_id=source_id,
            detail={"undoable": False},
            pool=conn,
        )
    await _delete_transcripts_for_episodes([r["id"] for r in episode_rows])
    caches.bust_podcasts_cache()
    return {"status": "deleted"}


# --------------------------------------------------------------------------- #
# Search API                                                                   #
# --------------------------------------------------------------------------- #

def _correctable_words(q: str) -> list[str]:
    """Extract plain positive words outside quotes, skipping OR and -negations."""
    words: set[str] = set()
    for index, part in enumerate(re.split(r'("[^"]*")', q)):
        if index % 2:
            continue
        for match in re.finditer(r'(-?)\b([a-zA-Z]{3,})\b', part):
            if match.group(1) == "-":
                continue
            word = match.group(2).lower()
            if word == "or":
                continue
            words.add(word)
    return sorted(words)


def _apply_query_corrections(q: str, corrections: dict[str, str]) -> str:
    """Replace words only outside quoted phrases and without touching -terms."""
    parts = re.split(r'("[^"]*")', q)
    for index, part in enumerate(parts):
        if index % 2:
            continue

        def replace(match: re.Match) -> str:
            prefix, word = match.group(1), match.group(2)
            if prefix == "-" or word.lower() == "or":
                return match.group(0)
            replacement = corrections.get(word.lower())
            return f"{prefix}{replacement}" if replacement else match.group(0)

        parts[index] = re.sub(r'(-?)\b([a-zA-Z]{3,})\b', replace, part)
    return "".join(parts)


async def correct_query(pool, q: str) -> str | None:
    """
    Attempt to correct misspelled words in q against the word_frequencies corpus.
    Returns a corrected query string, or None if no corrections were needed.
    Quoted phrases and operators are left untouched.
    """
    words = _correctable_words(q)
    if not words:
        return None

    corrections: dict[str, str] = {}
    for word in words:
        # Stem via the English FTS config so "marshmallows" → "marshmallow"
        # and we check the same representation that's stored in word_frequencies
        stem = await pool.fetchval(
            "SELECT lexeme FROM unnest(to_tsvector('english', $1)) LIMIT 1",
            word,
        )
        if not stem:
            continue
        if await pool.fetchval("SELECT 1 FROM word_frequencies WHERE word = $1", stem):
            continue  # word is in corpus, no correction needed
        if await pool.fetchval(
            "SELECT 1 FROM word_frequencies WHERE word LIKE $1 || '%' LIMIT 1",
            stem,
        ):
            continue  # incomplete/prefix word; let prefix fallback handle it
        # Find closest trigram match, prefer high-frequency words
        correction = await pool.fetchval(
            """
            SELECT word FROM word_frequencies
            WHERE similarity(word, $1) > 0.45
            ORDER BY similarity(word, $1) DESC, nentry DESC
            LIMIT 1
            """,
            stem,
        )
        if correction:
            corrections[word] = correction

    if not corrections:
        return None

    corrected = _apply_query_corrections(q, corrections)
    return corrected if corrected.lower() != q.lower() else None


_RESULT_COUNT_CAP = 10001
_PHRASE_EDGE_MAX_NDOC = 25000
_EDGE_VECTOR_SQL = (
    "to_tsvector('palpal_search', normalize_search_text("
    "chunk_tail_words(tc.text) || ' ' || tc.next_context))"
)


async def _phrase_edge_worthwhile(pool, plan) -> bool:
    """Run boundary-window matching only for reasonably selective phrases.

    Scanning the boundary index for very common phrases like "don't know"
    adds noticeable latency for little value, while rare phrases benefit most
    from finding a match split across two chunks.
    """
    words = sorted({stem for phrase in plan.highlight.phrases for stem in phrase})
    if not words:
        return False
    min_ndoc = await pool.fetchval(
        """
        SELECT MIN(wf.ndoc)
        FROM unnest($1::text[]) AS w(word)
        JOIN word_frequencies wf ON wf.word = w.word
        """,
        words,
    )
    if min_ndoc is None:
        return False
    return int(min_ndoc) <= _PHRASE_EDGE_MAX_NDOC


def _format_search_rows(rows, spec: HighlightSpec) -> list[ChunkResult]:
    results: list[ChunkResult] = []
    for row in rows:
        data = dict(row)
        next_context = (data.pop("next_context", None) or "").strip()
        original_text = data.get("text") or ""
        full_text = f"{original_text} {next_context}".strip() if next_context else original_text
        if next_context:
            full_ranges = highlight_ranges(full_text, spec)
            # Only show the next chunk's leading words when the matched phrase
            # actually crosses the boundary.
            text_to_render = (
                full_text
                if any(end > len(original_text) for _, end in full_ranges)
                else original_text
            )
        else:
            text_to_render = original_text
        ranges = highlight_ranges(text_to_render, spec)
        data["text"] = text_to_render
        data["text_highlighted"] = render_highlights(text_to_render, ranges)

        title = data.get("episode_title") or ""
        if title:
            title_ranges = highlight_ranges(title, spec)
            data["title_highlighted"] = render_highlights(title, title_ranges)
        else:
            data["title_highlighted"] = None
        results.append(ChunkResult(**data))
    return results


@app.get("/search", tags=["search"], response_model=SearchResponse)
async def search(
    q: str = Query(..., min_length=1, max_length=500, description="Full-text search query"),
    podcast_id: str | None = Query(None, description="Filter to a single podcast ID"),
    page: int = Query(1, ge=1, le=1000, description="Page number (1-based)"),
    page_size: int = Query(20, ge=1, le=100, description="Results per page"),
    # Typed as date so asyncpg receives a date object: the SQL casts ($5::date)
    # make Postgres report these params as `date`, and asyncpg refuses to
    # encode strings for that type.
    date_from: date | None = Query(None, description="Only include episodes published on/after this date (YYYY-MM-DD)"),
    date_to: date | None = Query(None, description="Only include episodes published on/before this date (YYYY-MM-DD)"),
) -> SearchResponse:
    # Never log the query or client IP here. Search terms can contain personal
    # data, and access logs are deliberately kept identifier-free.
    pool = db.get_pool()
    offset = (page - 1) * page_size

    async def run_search(search_q: str, plan, *, page_offset: int):
        include_edge = False
        if plan.has_positive_phrase:
            include_edge = await _phrase_edge_worthwhile(pool, plan)

        select_cols = """
            tc.id::text, tc.episode_id::text, tc.chunk_index, tc.text,
            tc.start_time, tc.end_time, tc.duration, tc.start_formatted,
            tc.start_minutes, tc.word_count, tc.podcast_id, tc.podcast_name,
            tc.source_name, tc.site, tc.episode_title, tc.video_id, tc.publication_date,
            tc.next_context
        """
        joins = """
            FROM transcript_chunks tc
            JOIN episodes e ON e.id = tc.episode_id
            JOIN sources  s ON s.id = e.source_id
            JOIN podcasts p ON p.id = s.podcast_id
        """
        main_filters = """
              AND numnode(websearch_to_tsquery('english', $1)) > 0
              AND e.blacklisted = FALSE
              AND p.enabled = TRUE
              AND ($2::text IS NULL OR tc.podcast_id = ANY(string_to_array($2, ',')))
              AND ($5::date IS NULL OR tc.publication_date >= $5::date)
              AND ($6::date IS NULL OR tc.publication_date <= $6::date)
        """
        count_filters = """
                  AND numnode(websearch_to_tsquery('english', $1)) > 0
                  AND e.blacklisted = FALSE
                  AND p.enabled = TRUE
                  AND ($2::text IS NULL OR tc.podcast_id = ANY(string_to_array($2, ',')))
                  AND ($3::date IS NULL OR tc.publication_date >= $3::date)
                  AND ($4::date IS NULL OR tc.publication_date <= $4::date)
        """

        if include_edge:
            edge_where = f"""
                WHERE NOT (tc.search_vector @@ query)
                  AND {_EDGE_VECTOR_SQL} @@ query
                  AND NOT EXISTS (
                      SELECT 1
                      FROM transcript_chunks n
                      WHERE n.episode_id = tc.episode_id
                        AND n.chunk_index = tc.chunk_index + 1
                        AND n.search_vector @@ query
                  )
            """
            main_q = f"""
                WITH self_matches AS (
                    SELECT {select_cols},
                           ts_rank(tc.search_vector, query, 1) AS rank
                    {joins}
                    CROSS JOIN (SELECT to_tsquery('simple', $7) AS query) query
                    WHERE tc.search_vector @@ query
                    {main_filters}
                ),
                edge_matches AS (
                    SELECT {select_cols},
                           ts_rank({_EDGE_VECTOR_SQL}, query, 1) AS rank
                    {joins}
                    CROSS JOIN (SELECT to_tsquery('simple', $7) AS query) query
                    {edge_where}
                    {main_filters}
                )
                SELECT *
                FROM (
                    SELECT * FROM self_matches
                    UNION ALL
                    SELECT * FROM edge_matches
                ) combined
                ORDER BY combined.rank
                    * POWER(0.999, GREATEST(0, COALESCE(
                        EXTRACT(DAYS FROM NOW() - combined.publication_date)::float, 0
                    ))) DESC
                LIMIT $3 OFFSET $4
            """
            count_q = f"""
                WITH self_matches AS (
                    SELECT 1 AS one
                    {joins}
                    CROSS JOIN (SELECT to_tsquery('simple', $5) AS query) query
                    WHERE tc.search_vector @@ query
                    {count_filters}
                ),
                edge_matches AS (
                    SELECT 1 AS one
                    {joins}
                    CROSS JOIN (SELECT to_tsquery('simple', $5) AS query) query
                    {edge_where}
                    {count_filters}
                )
                SELECT COUNT(*)
                FROM (
                    SELECT one FROM self_matches
                    UNION ALL
                    SELECT one FROM edge_matches
                    LIMIT {_RESULT_COUNT_CAP}
                ) capped
            """
        else:
            # rank * freshness decay: 0.999^days_old (~30% decay after 1 year, ~50% after 2)
            # NULL publication_date gets no decay (treated as age 0)
            # ts_rank rather than ts_rank_cd: cover-density ranking scans all positions
            # in the stopword-retaining vector and is ~10x slower on common terms.
            rank_sql = "ts_rank(tc.search_vector, query, 1)"
            order_clause = (
                f"{rank_sql}"
                " * POWER(0.999, GREATEST(0, COALESCE(EXTRACT(DAYS FROM NOW() - tc.publication_date)::float, 0)))"
                " DESC"
            )
            main_q = f"""
                SELECT {select_cols}, {rank_sql} AS rank
                {joins}
                CROSS JOIN (SELECT to_tsquery('simple', $7) AS query) query
                WHERE tc.search_vector @@ query
                {main_filters}
                ORDER BY {order_clause}
                LIMIT $3 OFFSET $4
            """
            count_q = f"""
                SELECT COUNT(*)
                FROM (
                    SELECT 1
                    {joins}
                    CROSS JOIN (SELECT to_tsquery('simple', $5) AS query) query
                    WHERE tc.search_vector @@ query
                    {count_filters}
                    LIMIT {_RESULT_COUNT_CAP}
                ) capped
            """

        rows, total_row = await asyncio.gather(
            pool.fetch(
                main_q, search_q, podcast_id, page_size, page_offset,
                date_from, date_to, plan.tsquery,
            ),
            pool.fetchrow(count_q, search_q, podcast_id, date_from, date_to, plan.tsquery),
        )
        total = total_row["count"] if total_row else 0
        return rows, total

    plan = parse_query(q)
    if plan.tsquery:
        rows, total = await run_search(q, plan, page_offset=offset)
    else:
        rows, total = [], 0

    corrected_query: str | None = None
    relaxed = False

    # Search the original query first. Only fall back to a spelling correction
    # if it found nothing, and keep the original query visible in the UI.
    if total == 0:
        candidate = await correct_query(pool, q)
        if candidate and candidate.lower() != q.lower():
            candidate_plan = parse_query(candidate)
            if candidate_plan.tsquery:
                c_rows, c_total = await run_search(
                    candidate, candidate_plan, page_offset=offset
                )
                if c_total > 0:
                    rows, total = c_rows, c_total
                    corrected_query = candidate
                    plan = candidate_plan

    # Still nothing? Relax phrases/ANDs into prefix OR terms and label the
    # results as broader matches instead of returning an empty page.
    if total == 0:
        relaxed_plan = build_relaxed_plan(plan)
        if relaxed_plan and relaxed_plan.tsquery:
            r_rows, r_total = await run_search(
                q, relaxed_plan, page_offset=offset
            )
            if r_total > 0:
                rows, total = r_rows, r_total
                relaxed = True
                plan = relaxed_plan

    results = _format_search_rows(rows, plan.highlight)
    return SearchResponse(
        total=total,
        page=page,
        page_size=page_size,
        results=results,
        corrected_query=corrected_query,
        relaxed=relaxed,
    )


# --------------------------------------------------------------------------- #
# Privacy-preserving analytics ingestion                                      #
# --------------------------------------------------------------------------- #

@app.post(
    "/analytics/search",
    tags=["analytics"],
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_admin_token)],
)
async def ingest_analytics_search(
    body: AnalyticsSearchEvent,
    request: Request,
):
    """Record one intentional search. Internal endpoint; frontend-only caller.

    The client IP is used only to update the in-memory daily unique-searcher
    count. It is never written to Postgres or a log.
    """
    await analytics.record_search(
        query=body.query,
        result_count=body.result_count,
        podcast_filter=body.podcast_filter,
        top_podcast_ids=body.top_podcast_ids,
        corrected=body.corrected,
        client_ip=_forwarded_client_ip(request),
        podcast_scope=body.podcast_scope,
        date_range=body.date_range,
        group_by=body.group_by,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post(
    "/analytics/feature",
    tags=["analytics"],
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_admin_token)],
)
async def ingest_analytics_feature(
    body: AnalyticsFeatureEvent,
    request: Request,
):
    """Record one allowlisted feature-usage event as a daily aggregate.

    Unknown feature/action pairs are rejected. The client IP is used only for
    the in-memory daily unique-visitor estimate and is never persisted.
    """
    if not analytics.is_allowed_feature_event(body.feature, body.action):
        raise HTTPException(status_code=400, detail="Unknown feature event")
    await analytics.record_feature(
        feature=body.feature,
        action=body.action,
        client_ip=_forwarded_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post(
    "/analytics/open",
    tags=["analytics"],
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_admin_token)],
)
async def ingest_analytics_open(body: AnalyticsOpenEvent):
    """Record one outbound result-link open. Never linked to a search."""
    await analytics.record_open(
        podcast_id=body.podcast_id,
        episode_id=body.episode_id,
        chunk_id=body.chunk_id,
        source_site=body.source_site,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


_CHUNK_FIELDS = (
    "id", "episode_id", "chunk_index", "text", "start_time", "end_time", "duration",
    "start_formatted", "start_minutes", "word_count", "podcast_id", "podcast_name",
    "source_name", "site", "episode_title", "video_id", "publication_date",
)


@app.get("/chunks", tags=["search"], response_model=ChunksResponse)
async def chunks(
    chunk_id: str = Query(..., description="UUID of the central chunk"),
    radius: int = Query(2, ge=0, le=10, description="Number of chunks on each side"),
) -> ChunksResponse:
    pool = db.get_pool()
    rows = await pool.fetch(
        """
        WITH center AS (
            SELECT tc.episode_id, tc.chunk_index
            FROM transcript_chunks tc
            JOIN episodes e ON e.id = tc.episode_id
            JOIN sources  s ON s.id = e.source_id
            JOIN podcasts p ON p.id = s.podcast_id
            WHERE tc.id = $1::uuid
              AND e.blacklisted = FALSE
              AND p.enabled = TRUE
        ),
        bounds AS (
            SELECT MAX(tc2.chunk_index) AS max_index
            FROM transcript_chunks tc2, center
            WHERE tc2.episode_id = center.episode_id
        )
        SELECT tc.id::text, tc.episode_id::text, tc.chunk_index, tc.text,
               tc.start_time, tc.end_time, tc.duration, tc.start_formatted,
               tc.start_minutes, tc.word_count, tc.podcast_id, tc.podcast_name,
               tc.source_name, tc.site, tc.episode_title, tc.video_id, tc.publication_date,
               bounds.max_index
        FROM transcript_chunks tc, center, bounds
        WHERE tc.episode_id = center.episode_id
          AND tc.chunk_index BETWEEN center.chunk_index - $2 AND center.chunk_index + $2
        ORDER BY tc.chunk_index
        """,
        chunk_id, radius,
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Chunk not found")

    has_more_before = rows[0]["chunk_index"] > 0
    has_more_after = rows[-1]["chunk_index"] < rows[0]["max_index"]
    results = [ChunkResult(**{k: row[k] for k in _CHUNK_FIELDS}) for row in rows]

    return ChunksResponse(chunks=results, has_more_before=has_more_before, has_more_after=has_more_after)


async def _fetch_podcasts() -> list[PodcastResult]:
    pool = db.get_pool()
    rows = await pool.fetch(
        """
        SELECT id, display_name, image,
               (icon IS NOT NULL) AS has_icon,
               social_sections, display_order
        FROM podcasts
        WHERE enabled = TRUE
        ORDER BY display_order
        """
    )
    results = []
    for row in rows:
        results.append(PodcastResult(**dict(row)))
    return results


@app.get("/podcasts", tags=["search"], response_model=list[PodcastResult])
async def podcasts() -> list[PodcastResult]:
    """Enabled podcasts with sources. Cached for 10 minutes."""
    cached = caches.get_podcasts()
    if cached is not None:
        return cached

    data = await _fetch_podcasts()
    caches.set_podcasts(data)
    return data


@app.get("/podcasts/{podcast_id}/image", tags=["search"])
async def get_podcast_image(podcast_id: str) -> Response:
    """Return the stored channel icon for a podcast."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        "SELECT icon, icon_content_type FROM podcasts WHERE id = $1 AND enabled = TRUE",
        podcast_id,
    )
    if not row or not row["icon"]:
        raise HTTPException(status_code=404, detail="No icon available")
    # Icons come from remote sources (e.g. an RSS feed's artwork). Never serve
    # a scriptable type such as image/svg+xml from this origin.
    icon_type = (row["icon_content_type"] or "image/jpeg").split(";")[0].strip().lower()
    if icon_type not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        raise HTTPException(status_code=404, detail="Unsupported icon type")
    return Response(
        content=bytes(row["icon"]),
        media_type=icon_type,
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/episodes/check", tags=["episodes"])
async def episodes_check(
    video_id: str = Query(..., description="YouTube video ID to look up"),
) -> EpisodeExistsResponse:
    """Returns true only if the episode has been fully processed (has transcript chunks)."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        """
        SELECT 1
        FROM transcript_chunks tc
        JOIN episodes e ON e.id = tc.episode_id
        JOIN sources  s ON s.id = e.source_id
        JOIN podcasts p ON p.id = s.podcast_id
        WHERE e.video_id = $1
          AND e.blacklisted = FALSE
          AND p.enabled = TRUE
        LIMIT 1
        """,
        video_id,
    )
    return EpisodeExistsResponse(exists=row is not None)


# --------------------------------------------------------------------------- #
_placeholders_cache: list[str] | None = None


@app.get("/search-placeholders", tags=["search"])
async def get_search_placeholders():
    """Rotating search bar placeholder texts."""
    global _placeholders_cache
    if _placeholders_cache is not None:
        return _placeholders_cache
    pool = db.get_pool()
    row = await pool.fetchrow("SELECT value FROM settings WHERE key = 'search_placeholders'")
    _placeholders_cache = json.loads(row["value"]) if row else []
    return _placeholders_cache


@app.put("/admin/search-placeholders", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def set_search_placeholders(body: list[str] = Body(...)):
    """Replace the list of search bar placeholder texts."""
    global _placeholders_cache
    items = [str(s).strip() for s in body if str(s).strip()]
    pool = db.get_pool()
    await pool.execute(
        """INSERT INTO settings (key, value) VALUES ('search_placeholders', $1)
           ON CONFLICT (key) DO UPDATE SET value=$1, updated_at=NOW()""",
        json.dumps(items),
    )
    _placeholders_cache = items
    return items


# Health                                                                       #
# --------------------------------------------------------------------------- #

@app.get("/health", tags=["meta"])
async def health():
    try:
        await asyncio.wait_for(db.get_pool().fetchval("SELECT 1"), timeout=3.0)
    except Exception:
        raise HTTPException(status_code=503, detail="db unavailable")
    return {"status": "ok"}


@app.get("/health/live", tags=["meta"])
async def health_live():
    """Process liveness only — deliberately does not touch the database."""
    return {"status": "ok"}


@app.get("/health/ready", tags=["meta"])
async def health_ready():
    """Readiness: DB connectivity and migrations gate readiness; scheduler and
    blurb worker state are reported as non-fatal operational context."""
    ready, report = await collect_readiness(
        db.get_pool,
        get_scheduler_status,
        worker_status.get_worker_status,
        migrations_dir=MIGRATIONS_DIR,
    )
    return JSONResponse(status_code=200 if ready else 503, content=report)


# --------------------------------------------------------------------------- #
# Entrypoint                                                                   #
# --------------------------------------------------------------------------- #

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    import copy
    log_config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    log_config["formatters"]["access"]["fmt"] = "%(asctime)s %(levelprefix)s \"%(request_line)s\" %(status_code)s"
    log_config["formatters"]["default"]["fmt"] = "%(asctime)s %(levelprefix)s %(message)s"
    uvicorn.run("main:app", host="0.0.0.0", port=port, log_level="info", log_config=log_config)
