"""Conductor FastAPI application entrypoint.

Route handlers live in cohesive modules under ``routers/``; this module wires
up logging/lifespan, the FastAPI app, and re-exports collaborators so existing
callers and tests that monkeypatch ``main.*`` keep working.
"""

import asyncio
import logging
import os
from contextlib import asynccontextmanager

import asyncpg
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import admin_events
import analytics
import caches
import compat
import db
import pipeline_settings
import source_urls
import worker_status
from activities.b2 import delete_transcript as b2_delete_transcript
from activities.b2 import download_transcript as b2_download_transcript
from activities.b2 import upload_transcript as b2_upload_transcript
from activities.process import process_transcript
from auth import verify_admin_token, verify_worker_key
from background import (
    BACKGROUND_TASK_SHUTDOWN_TIMEOUT,
    _background_tasks,
    _maybe_await,
    _on_background_task_done,
    _task_name,
    get_background_task_status,
    shutdown_background_tasks,
    spawn_background_task,
)
from config import validate_startup_config
from db_migrations import run_migrations
from helpers import (
    _ACTIVE_JOB_SELECT,
    _CSV_FORMULA_PREFIXES,
    _REDACTED_URL_KEYS,
    _add_job_event,
    _audit,
    _create_rechunk_run,
    _csv_response,
    _csv_safe_cell,
    _delete_transcripts_for_episodes,
    _iso,
    _job_payload,
    _normalize_youtube_url,
    _record_progress_event,
    _record_rechunk_progress,
    _redact_job_urls,
    _transaction,
    recover_interrupted_rechunk_runs,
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
from observability import (
    MIGRATIONS_DIR,
    RequestIdMiddleware,
    collect_readiness,
    configure_logging,
    configure_uvicorn_logging,
)
from pipeline import (
    cancel_jobs_for_podcast,
    cancel_jobs_for_source,
    cancel_process_job,
    get_scheduler_status,
    handle_discover_complete,
    handle_discover_fail,
    handle_process_complete,
    handle_process_fail,
    is_processing_paused,
    pause_processing,
    preview_source_change,
    purge_job_history,
    queue_episodes_for_processing,
    recover_interrupted_downloads,
    reschedule_discovery,
    resume_processing,
    run_discovery,
    start_dispatch_worker,
    start_scheduler,
    stop_dispatch_worker,
    stop_scheduler,
    wakeup_worker,
)
from redaction import redact_text_urls
from routers import admin_analytics as _admin_analytics_router
from routers import admin_episodes as _admin_episodes_router
from routers import admin_jobs as _admin_jobs_router
from routers import admin_overview as _admin_overview_router
from routers import admin_podcasts as _admin_podcasts_router
from routers import admin_settings as _admin_settings_router
from routers import admin_system as _admin_system_router
from routers import public as _public_router
from routers import search as _search_router
from routers import worker as _worker_router

# Re-export route handlers and helpers from the split router modules.
from routers.admin_analytics import admin_analytics, admin_analytics_purge
from routers.admin_episodes import (
    _EPISODE_SORTS,
    _UUID_RE,
    _episode_filter_args,
    _episode_filter_sql,
    _resolve_episode_ids,
    admin_episode_detail,
    admin_export_episodes,
    admin_list_episodes,
    blacklist_episode,
    bulk_episode_action,
    delete_episode,
    merge_duplicate_episode,
    process_all_discovered,
    process_episode,
    rechunk_all_episodes,
    retranscribe_episode,
    retry_episode,
    unblacklist_episode,
    update_episode_metadata,
)
from routers.admin_jobs import (
    admin_cancel_job,
    admin_export_jobs,
    admin_job_detail,
    admin_job_history,
    admin_list_jobs,
    admin_prioritize_job,
    admin_purge_jobs,
    admin_retry_job,
)
from routers.admin_overview import (
    _ATTENTION_META,
    _attention_category,
    _get_ignored_attention,
    admin_attention,
    admin_attention_ignore,
    admin_list_audit,
    admin_live,
    admin_overview,
    admin_search,
    admin_stream,
    admin_undo_audit,
    rechunk_status,
    scheduler_pause,
    scheduler_resume,
    scheduler_status,
)
from routers.admin_podcasts import (
    admin_delete_podcast,
    admin_delete_source,
    admin_list_podcasts,
    bust_podcasts_cache_endpoint,
    create_podcast,
    create_source,
    reorder_podcasts,
    update_podcast,
    update_source,
)
from routers.admin_settings import (
    apply_source_url,
    get_pipeline_settings,
    preview_source_url,
    test_source,
    trigger_discovery,
    update_pipeline_settings,
)
from routers.admin_system import (
    create_whats_new,
    delete_whats_new,
    get_search_placeholders,
    health,
    health_live,
    health_ready,
    set_search_placeholders,
    whats_new,
)
from routers.public import (
    _CHUNK_FIELDS,
    _fetch_podcasts,
    _forwarded_client_ip,
    chunks,
    episodes_check,
    get_podcast_image,
    ingest_analytics_feature,
    ingest_analytics_open,
    ingest_analytics_search,
    podcasts,
)
from routers.search import (
    _EDGE_VECTOR_SQL,
    _PHRASE_EDGE_MAX_NDOC,
    _RESULT_COUNT_CAP,
    _apply_query_corrections,
    _correctable_words,
    _format_search_rows,
    _phrase_edge_worthwhile,
    correct_query,
    search,
)
from routers.worker import (
    worker_complete,
    worker_fail,
    worker_heartbeat,
    worker_next_job,
    worker_progress,
)
from search_utils import (
    HighlightSpec,
    build_relaxed_plan,
    highlight_ranges,
    parse_query,
    render_highlights,
)
from source_rebind import SourceRebindError, apply_source_rebind
from url_validation import InvalidSourceUrl, validate_source_url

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


MAX_WORKER_COMPLETE_BYTES = 64 * 1024 * 1024  # transcript JSON result cap
MAX_WORKER_SMALL_BODY_BYTES = 1024 * 1024  # fail/progress/heartbeat body cap
_placeholders_cache: list[str] | None = None

# Remember the original B2 activity callables so route helpers can honor
# monkeypatches applied to either ``main`` or ``activities.b2``.
compat.register_originals(
    {
        "b2_delete_transcript": b2_delete_transcript,
        "b2_download_transcript": b2_download_transcript,
        "b2_upload_transcript": b2_upload_transcript,
    }
)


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
    await source_urls.backfill_encrypted_urls()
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


class _AdminNoStoreMiddleware:
    """Pure-ASGI middleware forcing Cache-Control: no-store on /admin/* responses."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or ""
        if not (path == "/admin" or path.startswith("/admin/")):
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                headers = [
                    (key, value)
                    for key, value in (message.get("headers") or [])
                    if key.lower() != b"cache-control"
                ]
                headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)


app = FastAPI(title="palpal-conductor", lifespan=lifespan)
app.add_middleware(RequestIdMiddleware)
app.add_middleware(_AdminNoStoreMiddleware)


async def _invalid_request_data_handler(request: Request, exc: Exception) -> JSONResponse:
    """Return 422 instead of a 500 when a malformed value reaches asyncpg."""
    return JSONResponse(status_code=422, content={"detail": "Invalid request parameter"})


app.add_exception_handler(asyncpg.exceptions.DataError, _invalid_request_data_handler)


def _register_routes(router) -> None:
    """Register a router's APIRoute objects directly on the app.

    FastAPI stores ``include_router()`` calls as lazy ``_IncludedRouter``
    wrappers; registering the routes directly keeps ``app.routes`` populated
    with concrete ``APIRoute`` entries (used by route-introspection tests and
    the existing route table ordering).
    """
    app.router.routes.extend(router.routes)
    mark_changed = getattr(app.router, "_mark_routes_changed", None)
    if callable(mark_changed):
        mark_changed()


# Worker endpoints first, then admin groups, then public/search endpoints.
for _router_module in (
    _worker_router,
    _admin_overview_router,
    _admin_settings_router,
    _admin_analytics_router,
    _admin_jobs_router,
    _admin_episodes_router,
    _admin_podcasts_router,
    _admin_system_router,
    _public_router,
    _search_router,
):
    _register_routes(_router_module.router)


# --------------------------------------------------------------------------- #
# Entrypoint                                                                   #
# --------------------------------------------------------------------------- #

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    import copy

    log_config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    log_config["formatters"]["access"]["fmt"] = (
        '%(asctime)s %(levelprefix)s "%(request_line)s" %(status_code)s'
    )
    log_config["formatters"]["default"]["fmt"] = "%(asctime)s %(levelprefix)s %(message)s"
    uvicorn.run("main:app", host="0.0.0.0", port=port, log_level="info", log_config=log_config)
