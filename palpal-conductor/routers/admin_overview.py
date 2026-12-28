"""Admin console overview, live status, SSE stream, attention, search and audit."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

import admin_events
import compat
import db
import pipeline_settings
import worker_status
from auth import verify_admin_token
from helpers import _ACTIVE_JOB_SELECT, _audit, _iso, _job_payload
from redaction import redact_deep, redact_text_urls
from schemas import AttentionIgnoreRequest

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/admin/scheduler/status", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def scheduler_status():
    """Current scheduler state and job next-run times."""
    return compat.call("get_scheduler_status")


@router.get("/admin/rechunk/status", tags=["admin"], dependencies=[Depends(verify_admin_token)])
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
    if isinstance(data.get("error"), str):
        data["error"] = redact_text_urls(data["error"])
    return {**data, "run": data}


@router.post("/admin/scheduler/pause", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def scheduler_pause():
    """Pause processing — no 'process' job can be claimed by a worker while this
    is set, regardless of how it was created. Discovery (scheduled or manual)
    and the stuck-job reclaim sweep are unaffected."""
    await compat.acall("pause_processing")
    audit_id = await _audit(
        "scheduler.pause",
        target_type="scheduler",
        detail={"processing_paused": True},
        undo={"processing_paused": False},
    )
    return {"status": "paused", "audit_id": audit_id}


@router.post("/admin/scheduler/resume", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def scheduler_resume():
    """Resume processing — also clears the auto-pause failure streak."""
    await compat.acall("resume_processing")
    audit_id = await _audit(
        "scheduler.resume",
        target_type="scheduler",
        detail={"processing_paused": False},
        undo={"processing_paused": True},
    )
    return {"status": "running", "audit_id": audit_id}


@router.get("/admin/stream", tags=["admin"], dependencies=[Depends(verify_admin_token)])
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
                except TimeoutError:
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
    if any(
        word in text for word in ("private", "unavailable", "removed", "not found", "404", "410")
    ):
        return "unavailable"
    if "too short" in text or "shorter than" in text or "duration" in text:
        return "too_short"
    if any(
        word in text
        for word in ("timeout", "timed out", "connection", "network", "dns", "getaddrinfo")
    ):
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


@router.get("/admin/attention", tags=["admin"], dependencies=[Depends(verify_admin_token)])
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
        group = grouped.setdefault(
            category,
            {
                "key": category,
                "label": _ATTENTION_META[category]["label"],
                "description": _ATTENTION_META[category]["description"],
                "severity": _ATTENTION_META[category]["severity"],
                "ignored": category in ignored,
                "count": 0,
                "episode_ids": [],
                "episodes": [],
            },
        )
        group["count"] += 1
        group["episode_ids"].append(row["id"])
        if len(group["episodes"]) < 12:
            group["episodes"].append(
                {
                    "id": row["id"],
                    "title": row["title"],
                    "status": row["status"],
                    "error_message": (
                        redact_text_urls(row["error_message"])
                        if isinstance(row["error_message"], str)
                        else row["error_message"]
                    ),
                    "site": row["site"],
                    "podcast_id": row["podcast_id"],
                    "podcast_name": row["podcast_name"],
                    "source_name": row["source_name"],
                    "updated_at": _iso(row["updated_at"]),
                    "blacklisted": row["blacklisted"],
                }
            )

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


@router.get("/admin/search", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_search(
    q: str = Query(..., min_length=2, max_length=200), limit: int = Query(8, ge=1, le=20)
):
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
            like,
            limit,
        ),
        pool.fetch(
            """
            SELECT id, display_name, enabled
            FROM podcasts
            WHERE display_name ILIKE $1 OR id ILIKE $1
            ORDER BY display_order, display_name
            LIMIT $2
            """,
            like,
            limit,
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
            like,
            limit,
        ),
    )
    return {
        "episodes": [
            {
                "id": r["id"],
                "title": r["title"],
                "status": r["status"],
                "site": r["site"],
                "podcast_name": r["podcast_name"],
            }
            for r in episode_rows
        ],
        "podcasts": [dict(r) for r in podcast_rows],
        "jobs": [
            {
                "id": r["id"],
                "kind": r["kind"],
                "status": r["status"],
                "error": redact_text_urls(r["error"])
                if isinstance(r["error"], str)
                else r["error"],
                "episode_title": r["episode_title"],
                "source_name": r["source_name"],
            }
            for r in job_rows
        ],
    }


@router.get("/admin/audit", tags=["admin"], dependencies=[Depends(verify_admin_token)])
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
        before_id,
        limit,
    )
    return [
        {
            "id": r["id"],
            "created_at": _iso(r["created_at"]),
            "action": r["action"],
            "target_type": r["target_type"],
            "target_id": r["target_id"],
            "detail": redact_deep(r["detail"] or {}),
            "undoable": r["undo"] is not None and r["undone_at"] is None,
            "undone_at": _iso(r["undone_at"]),
        }
        for r in rows
    ]


@router.post(
    "/admin/audit/{audit_id}/undo", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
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
            await compat.acall("resume_processing")
        else:
            await compat.acall("pause_processing")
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
            bool(undo.get("blacklisted")),
            undo.get("status"),
            undo.get("error_message"),
            episode_id,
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
            ) from None
        if undo.get("episode_id"):
            await pool.execute(
                "UPDATE episodes SET status = $1, error_message = $2 WHERE id = $3::uuid",
                undo.get("episode_status"),
                undo.get("episode_error"),
                undo["episode_id"],
            )
        compat.call("wakeup_worker")
    elif action == "job.prioritize":
        await pool.execute(
            "UPDATE jobs SET priority = $1 WHERE id = $2::uuid",
            int(undo.get("previous_priority", 0)),
            undo.get("job_id"),
        )
    else:
        raise HTTPException(status_code=409, detail="This action cannot be undone")

    await pool.execute("UPDATE admin_audit SET undone_at = now() WHERE id = $1", audit_id)
    await _audit(
        "audit.undo",
        target_type=row["target_type"],
        target_id=row["target_id"],
        detail={"audit_id": audit_id, "action": action},
    )
    return {"status": "undone", "audit_id": audit_id}


@router.post("/admin/attention/ignore", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_attention_ignore(body: AttentionIgnoreRequest):
    """Ignore/restore an attention category globally."""
    category = body.category.strip()
    if category not in _ATTENTION_META:
        raise HTTPException(status_code=400, detail="Unknown attention category")
    ignored = body.ignored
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


@router.get("/admin/overview", tags=["admin"], dependencies=[Depends(verify_admin_token)])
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

    # typeshed's asyncio.gather() only has positional overloads up to six
    # awaitables; annotate the heterogeneous 11-result unpack explicitly.
    gathered: Any = await asyncio.gather(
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
    ) = gathered

    job_count_map = {f"{r['kind']}_{r['status']}": r["n"] for r in job_counts}
    runs = {r["key"]: r["value"] for r in run_rows}
    workers_online = sum(1 for w in blurb.get("workers", []) if w.get("online"))
    process_active = job_count_map.get("process_pending", 0) + job_count_map.get(
        "process_claimed", 0
    )
    avg_process = float(throughput["avg_process_seconds"] or 0)
    queue_eta = (process_active * avg_process / max(1, workers_online)) if avg_process else None

    return {
        "scheduler": compat.call("get_scheduler_status"),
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
                    "avg_seconds": float(r["avg_seconds"])
                    if r["avg_seconds"] is not None
                    else None,
                }
                for r in throughput_sites
            ],
        },
        "last_runs": {
            "discovery": runs.get("last_discovery_run"),
            "reclaim": runs.get("last_reclaim_run"),
        },
        "generated_at": datetime.now(UTC).isoformat(),
    }


@router.get("/admin/live", tags=["admin"], dependencies=[Depends(verify_admin_token)])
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
        "scheduler": compat.call("get_scheduler_status"),
        "blurb": blurb,
        "by_podcast": [dict(r) for r in by_podcast_rows],
    }
