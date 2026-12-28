"""Admin job queue, history, export and job actions."""

from __future__ import annotations

import asyncio

import asyncpg
from fastapi import APIRouter, Body, Depends, HTTPException, Query

import compat
import db
from auth import verify_admin_token
from helpers import (
    _ACTIVE_JOB_SELECT,
    _add_job_event,
    _audit,
    _csv_response,
    _iso,
    _job_payload,
    _redact_job_urls,
)
from redaction import redact_deep, redact_text_urls
from schemas import JobPurgeRequest, UUIDPath

router = APIRouter()


@router.get("/admin/jobs", tags=["admin"], dependencies=[Depends(verify_admin_token)])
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
            page_size,
            offset,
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


@router.get("/admin/jobs/history", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_job_history(
    status: str | None = Query(None, max_length=50, description="completed | failed | all"),
    kind: str | None = Query(None, max_length=50, description="discover | process"),
    q: str | None = Query(
        None, max_length=500, description="Match episode title, source name or error text"
    ),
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
            *args,
            page_size,
            offset,
        ),
        pool.fetchrow(
            f"SELECT COUNT(*) FROM jobs j "
            f"LEFT JOIN episodes e ON e.id = j.episode_id "
            f"LEFT JOIN sources src ON src.id = j.source_id {where_sql}",
            *args,
        ),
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


@router.get("/admin/jobs/export", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_export_jobs(
    status: str | None = Query(None, max_length=50),
    kind: str | None = Query(None, max_length=50),
    q: str | None = Query(None, max_length=500),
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
        status_filter,
        kind_filter,
        q,
    )
    return _csv_response(
        "palpal-jobs.csv",
        [
            "kind",
            "status",
            "target",
            "error_type",
            "error",
            "attempts",
            "priority",
            "worker",
            "created_at",
            "claimed_at",
            "finished_at",
        ],
        [
            [
                r["kind"],
                r["status"],
                r["episode_title"] or r["source_name"] or "",
                r["error_type"],
                redact_text_urls(r["error"]),
                r["attempts"],
                r["priority"],
                r["claimed_by_worker"],
                _iso(r["created_at"]),
                _iso(r["claimed_at"]),
                _iso(r["finished_at"]),
            ]
            for r in rows
        ],
    )


@router.get("/admin/jobs/{job_id}", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_job_detail(job_id: UUIDPath):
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
    payload["payload"] = redact_deep(_redact_job_urls(payload.get("payload")))
    if payload.get("dry_run_result") is not None:
        payload["dry_run_result"] = redact_deep(_redact_job_urls(payload["dry_run_result"]))
    payload["events"] = [
        {
            "id": e["id"],
            "created_at": _iso(e["created_at"]),
            "level": e["level"],
            "stage": redact_text_urls(e["stage"]) if isinstance(e["stage"], str) else e["stage"],
            "percent": float(e["percent"]) if e["percent"] is not None else None,
            "message": redact_text_urls(e["message"]),
        }
        for e in event_rows
    ]
    return payload


@router.post(
    "/admin/jobs/{job_id}/cancel", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def admin_cancel_job(job_id: UUIDPath):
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
        pool,
        job_id,
        "Cancelled by admin",
        level="warning",
        stage="cancelled",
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
        "job.cancel",
        target_type="job",
        target_id=job_id,
        detail={"kind": row["kind"], "previous_status": row["status"]},
        undo={
            "job_id": job_id,
            "episode_id": row["episode_id"],
            "episode_status": episode_before["status"] if episode_before else None,
            "episode_error": episode_before["error_message"] if episode_before else None,
        },
    )
    return {"status": "cancelled", "job_id": job_id, "audit_id": audit_id}


@router.post(
    "/admin/jobs/{job_id}/prioritize", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def admin_prioritize_job(job_id: UUIDPath):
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
        "job.prioritize",
        target_type="job",
        target_id=job_id,
        detail={"previous_priority": previous["priority"] if previous else 0},
        undo={"job_id": job_id, "previous_priority": previous["priority"] if previous else 0},
    )
    return {"status": "prioritized", "job_id": job_id, "audit_id": audit_id}


@router.post(
    "/admin/jobs/{job_id}/retry", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def admin_retry_job(job_id: UUIDPath):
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
    except asyncpg.UniqueViolationError:
        raise HTTPException(
            status_code=409,
            detail="The target already has an active job — wait for it to finish first",
        ) from None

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
    compat.call("wakeup_worker")
    await _add_job_event(pool, job_id, "Re-queued by admin", stage="retried")
    audit_id = await _audit(
        "job.retry",
        target_type="job",
        target_id=job_id,
        detail={"kind": row["kind"], "episode_id": row["episode_id"]},
    )
    return {"status": "queued", "job_id": job_id, "audit_id": audit_id}


@router.post("/admin/jobs/purge", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_purge_jobs(body: JobPurgeRequest | None = Body(default=None)):
    """Delete finished job history older than N days (default: everything)."""
    pool = db.get_pool()
    days = body.older_than_days if body is not None else None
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
        "jobs.purge",
        target_type="jobs",
        detail={"older_than_days": days, "deleted": deleted},
    )
    return {"status": "purged", "deleted": deleted}
