"""Worker endpoints (pull-based transcription)."""

from __future__ import annotations

import asyncio
import json
import logging
import os

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response

import compat
import db
import source_urls
import worker_status
from auth import verify_worker_key
from helpers import _add_job_event, _record_progress_event
from redaction import redact_text_urls
from schemas import UUIDPath

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/worker/jobs/next", tags=["worker"])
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
            x_worker_id,
            max_attempts,
        )
        await pool.execute(
            """
            UPDATE jobs
            SET status = 'pending'
            WHERE status = 'claimed' AND claimed_by_worker = $1 AND attempts < $2
            """,
            x_worker_id,
            max_attempts,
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
        x_worker_id,
        compat.call("is_processing_paused"),
    )
    await worker_status.record_heartbeat(x_worker_id)

    if not row:
        return Response(status_code=204)

    worker_label = (x_worker_id or "unknown worker")[:8]
    await _add_job_event(
        pool,
        row["id"],
        f"Claimed by worker {worker_label}",
        stage="claimed",
    )
    payload = source_urls.decrypt_job_payload(row["id"], row["payload"] or {})
    return {"id": row["id"], "kind": row["kind"], "payload": payload}


@router.post("/worker/jobs/{job_id}/complete", tags=["worker"])
async def worker_complete(
    job_id: UUIDPath,
    request: Request,
    _key: str = Depends(verify_worker_key),
    x_worker_id: str | None = Header(default=None),
):
    """
    Receive a job result from blurb and dispatch it to the kind-specific handler
    (discover → apply episodes/orphaning/icon; process → chunk + store transcript).

    We parse the raw request body off the event loop, encrypt URL-bearing
    fields before storing the result, and hand the plaintext result to the
    kind-specific handler.
    """
    await worker_status.record_heartbeat(x_worker_id)
    max_bytes = compat.value("MAX_WORKER_COMPLETE_BYTES")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > max_bytes:
        raise HTTPException(status_code=413, detail="Worker result payload too large")
    raw_body = await request.body()
    if len(raw_body) > max_bytes:
        raise HTTPException(status_code=413, detail="Worker result payload too large")
    try:
        result_json = raw_body.decode("utf-8")
        result = await asyncio.to_thread(json.loads, result_json)
    except UnicodeDecodeError, ValueError:
        raise HTTPException(status_code=400, detail="Worker result is not valid JSON") from None
    if not isinstance(result, dict):
        raise HTTPException(status_code=400, detail="Worker result must be a JSON object")

    # Persist URL-bearing fields encrypted, but hand the handler the plaintext
    # result it just posted (the stored copy is decrypted on read paths that
    # need it, e.g. source-rebind apply). Results without URL fields keep the
    # original JSON string, avoiding a large transcript re-serialization.
    stored_result = source_urls.encrypt_job_result(job_id, result)
    if stored_result is result:
        stored_result_json = result_json
    else:
        stored_result_json = await asyncio.to_thread(json.dumps, stored_result)

    pool = db.get_pool()
    row = await pool.fetchrow(
        """
        UPDATE jobs
        SET status = 'completed', result = $1::text::jsonb
        WHERE id = $2::uuid AND status = 'claimed'
          AND ($3::text IS NULL OR claimed_by_worker IS NULL OR claimed_by_worker = $3)
        RETURNING kind, payload
        """,
        stored_result_json,
        job_id,
        x_worker_id,
    )
    if not row:
        # Job was cancelled or reset (e.g. admin retry, or conductor restarted).
        # Return 200 so blurb doesn't retry — the result is stale and can be discarded.
        logger.warning(
            f"Stale complete for job {job_id} — job no longer claimed, discarding result"
        )
        return {"status": "stale"}

    kind = row["kind"]
    payload = source_urls.decrypt_job_payload(job_id, row["payload"] or {})

    await _add_job_event(
        pool,
        job_id,
        f"{kind.title()} job completed",
        stage="completed",
    )

    try:
        if kind == "discover":
            await compat.acall("handle_discover_complete", job_id, payload, result)
        else:
            await compat.acall("handle_process_complete", job_id, payload, result)
    except Exception as exc:
        # The job was already moved to completed above; never leave a result
        # silently lost. Mark it failed so it is visible and retryable.
        logger.exception("Failed to apply result for job %s", job_id)
        apply_error = f"Failed to apply worker result: {exc}"[:2000]
        await pool.execute(
            "UPDATE jobs SET status = 'failed', error = $1, error_type = 'apply_failed' "
            "WHERE id = $2::uuid",
            apply_error,
            job_id,
        )
        await _add_job_event(
            pool,
            job_id,
            apply_error,
            level="error",
            stage="failed",
        )
        raise HTTPException(status_code=500, detail="Failed to apply worker result") from exc

    logger.info(f"Job {job_id} ({kind}) completed")
    return {"status": "accepted", "kind": kind}


@router.post("/worker/jobs/{job_id}/fail", tags=["worker"])
async def worker_fail(
    job_id: UUIDPath,
    body: dict,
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
        error,
        error_type,
        job_id,
        x_worker_id,
    )
    if not row:
        logger.warning(f"Stale fail for job {job_id} — job no longer claimed, ignoring")
        return {"status": "stale"}

    kind = row["kind"]
    payload = source_urls.decrypt_job_payload(job_id, row["payload"] or {})

    await _add_job_event(
        pool,
        job_id,
        error,
        level="error",
        stage="failed",
    )

    if kind == "discover":
        await compat.acall("handle_discover_fail", job_id, payload, error)
    else:
        await compat.acall("handle_process_fail", job_id, payload, error, error_type)

    logger.warning(f"Worker reported failure for job {job_id} ({kind}, {error_type}): {error}")
    return {"status": "failed", "kind": kind}


@router.post("/worker/jobs/{job_id}/progress", tags=["worker"])
async def worker_progress(
    job_id: UUIDPath,
    body: dict,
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
    except TypeError, ValueError:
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
        json.dumps(progress),
        job_id,
        x_worker_id,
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
            pool,
            job_id,
            event_message,
            stage=progress["stage"],
            percent=percent,
        )
    await worker_status.record_heartbeat(x_worker_id)
    return {"status": "ok", "kind": row["kind"]}


@router.post("/worker/heartbeat", tags=["worker"])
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
