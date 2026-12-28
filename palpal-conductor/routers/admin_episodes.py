"""Admin episode actions, bulk operations, listing, export, detail and rechunking."""

from __future__ import annotations

import asyncio
import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Query

import compat
import db
import pipeline_settings
from auth import verify_admin_token
from helpers import (
    _audit,
    _create_rechunk_run,
    _csv_response,
    _iso,
    _job_payload,
    _record_rechunk_progress,
    _transaction,
)
from models import BulkActionRequest
from redaction import redact_deep, redact_text_urls
from schemas import EpisodeMergeRequest, EpisodeUpdateRequest, UUIDPath, canonicalize_uuid

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post(
    "/admin/episodes/{episode_id}/process",
    tags=["admin"],
    dependencies=[Depends(verify_admin_token)],
)
async def process_episode(episode_id: UUIDPath):
    """Queue a discovered episode through the pipeline immediately — an explicit
    per-episode request, so it bypasses the auto_download toggle and scheduler
    pause state rather than silently no-op'ing when either is off."""
    pool = db.get_pool()
    row = await pool.fetchrow("SELECT status, title FROM episodes WHERE id = $1::uuid", episode_id)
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
    queued = await compat.acall("queue_episodes_for_processing", [episode_id])
    if not queued:
        raise HTTPException(status_code=409, detail="Episode already has an in-flight process job")
    audit_id = await _audit(
        "episode.process",
        target_type="episode",
        target_id=episode_id,
        detail={"title": row["title"]},
    )
    return {"status": "queued", "episode_id": episode_id, "audit_id": audit_id}


@router.post(
    "/admin/episodes/{episode_id}/update",
    tags=["admin"],
    dependencies=[Depends(verify_admin_token)],
)
async def update_episode_metadata(episode_id: UUIDPath, body: EpisodeUpdateRequest):
    """Correct episode metadata without re-running the pipeline."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        "SELECT title, publication_date, duration_seconds FROM episodes WHERE id = $1::uuid",
        episode_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Episode not found")

    fields = body.model_fields_set
    title_source = body.title if "title" in fields and body.title is not None else row["title"]
    title = str(title_source if title_source is not None else "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="title cannot be empty")

    if "publication_date" in fields:
        publication_date = body.publication_date
    else:
        publication_date = row["publication_date"]

    if "duration_seconds" in fields:
        duration = body.duration_seconds
    else:
        raw_duration = row["duration_seconds"]
        try:
            duration = float(raw_duration) if raw_duration not in (None, "") else None
        except TypeError, ValueError:
            raise HTTPException(
                status_code=400, detail="duration_seconds must be a number"
            ) from None

    async with _transaction(pool) as conn:
        await conn.execute(
            """
            UPDATE episodes
            SET title = $1, publication_date = $2, duration_seconds = $3
            WHERE id = $4::uuid
            """,
            title,
            publication_date or None,
            duration,
            episode_id,
        )
        await conn.execute(
            """
            UPDATE transcript_chunks
            SET episode_title = $1, publication_date = $2
            WHERE episode_id = $3::uuid
            """,
            title,
            publication_date or None,
            episode_id,
        )
        audit_id = await _audit(
            "episode.update",
            target_type="episode",
            target_id=episode_id,
            detail={
                "title": title,
                "publication_date": str(publication_date or ""),
                "duration_seconds": duration,
            },
            pool=conn,
        )
    return {"status": "updated", "audit_id": audit_id}


@router.post(
    "/admin/episodes/{episode_id}/merge", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def merge_duplicate_episode(episode_id: UUIDPath, body: EpisodeMergeRequest):
    """Merge a duplicate episode into this one.

    Requires both rows to belong to the same source. Chunks are moved only when
    the target has none and the duplicate does; if both already have chunks the
    merge is refused rather than silently discarding a transcript.
    """
    duplicate_id = body.duplicate_id
    if not duplicate_id or duplicate_id.casefold() == episode_id.casefold():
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

    await compat.acall("cancel_process_job", duplicate_id, "Cancelled: duplicate merged")
    if duplicate_chunks:
        # Preserve the raw transcript under the target id so a future re-chunk
        # of the merged episode still works.
        try:
            transcript = await compat.acall_b2("b2_download_transcript", duplicate_id)
            if transcript:
                await compat.acall_b2("b2_upload_transcript", episode_id, transcript)
            await compat.acall_b2("b2_delete_transcript", duplicate_id)
        except Exception as exc:
            logger.warning(
                "Merge: transcript copy from %s to %s failed: %s", duplicate_id, episode_id, exc
            )

    async with _transaction(pool) as conn:
        await conn.execute(
            """
            UPDATE episodes
            SET publication_date = COALESCE(publication_date, $1),
                duration_seconds = COALESCE(duration_seconds, $2),
                title = CASE WHEN title = '' THEN $3 ELSE title END
            WHERE id = $4::uuid
            """,
            duplicate["publication_date"],
            duplicate["duration_seconds"],
            duplicate["title"],
            episode_id,
        )
        if duplicate_chunks:
            await conn.execute(
                "UPDATE transcript_chunks SET episode_id = $1::uuid WHERE episode_id = $2::uuid",
                episode_id,
                duplicate_id,
            )
        await conn.execute("DELETE FROM episodes WHERE id = $1::uuid", duplicate_id)
        audit_id = await _audit(
            "episode.merge",
            target_type="episode",
            target_id=episode_id,
            detail={"duplicate_id": duplicate_id, "moved_chunks": bool(duplicate_chunks)},
            pool=conn,
        )
    return {"status": "merged", "audit_id": audit_id}


@router.post(
    "/admin/episodes/{episode_id}/retry", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def retry_episode(episode_id: UUIDPath):
    """Retry a failed or stuck episode from the beginning. Force-queues it directly
    rather than resuming the whole scheduler as a side effect — retrying one
    episode shouldn't silently undo a deliberate (or auto-triggered) pause."""
    pool = db.get_pool()
    row = await pool.fetchrow("SELECT status, title FROM episodes WHERE id = $1::uuid", episode_id)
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
    await compat.acall("cancel_process_job", episode_id, "Cancelled by admin retry")
    async with _transaction(pool) as conn:
        await conn.execute(
            "UPDATE episodes SET status='discovered', error_message=NULL, "
            "failure_streak=0, next_attempt_at=NULL WHERE id=$1::uuid",
            episode_id,
        )
        audit_id = await _audit(
            "episode.retry",
            target_type="episode",
            target_id=episode_id,
            detail={"title": row["title"], "previous_status": row["status"]},
            pool=conn,
        )
    await compat.acall("queue_episodes_for_processing", [episode_id])
    return {"status": "queued", "episode_id": episode_id, "audit_id": audit_id}


@router.post(
    "/admin/episodes/{episode_id}/delete",
    tags=["admin"],
    dependencies=[Depends(verify_admin_token)],
)
async def delete_episode(episode_id: UUIDPath):
    """Hard-delete an episode and all associated data (transcript, chunks)."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        "SELECT id, title, status FROM episodes WHERE id = $1::uuid", episode_id
    )
    if not row:
        raise HTTPException(status_code=404, detail="Episode not found")
    await compat.acall("cancel_process_job", episode_id, "Cancelled by admin delete")
    await compat.acall_b2("b2_delete_transcript", episode_id)
    async with _transaction(pool) as conn:
        await conn.execute("DELETE FROM episodes WHERE id = $1::uuid", episode_id)
        await _audit(
            "episode.delete",
            target_type="episode",
            target_id=episode_id,
            detail={"title": row["title"], "status": row["status"], "undoable": False},
            pool=conn,
        )
    return {"status": "deleted", "episode_id": episode_id}


@router.post(
    "/admin/episodes/{episode_id}/blacklist",
    tags=["admin"],
    dependencies=[Depends(verify_admin_token)],
)
async def blacklist_episode(episode_id: UUIDPath):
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
    await compat.acall("cancel_process_job", episode_id, "Cancelled by admin blacklist")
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
        "episode.blacklist",
        target_type="episode",
        target_id=episode_id,
        detail={"previous_status": episode["status"], "status": "blacklisted"},
        undo={
            "episode_id": episode_id,
            "blacklisted": bool(episode["blacklisted"]),
            "status": episode["status"],
            "error_message": episode["error_message"],
        },
    )
    return {"status": "blacklisted", "episode_id": episode_id, "audit_id": audit_id}


@router.post(
    "/admin/episodes/{episode_id}/unblacklist",
    tags=["admin"],
    dependencies=[Depends(verify_admin_token)],
)
async def unblacklist_episode(episode_id: UUIDPath):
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
        "episode.unblacklist",
        target_type="episode",
        target_id=episode_id,
        detail={"previous_status": episode["status"]},
        undo={
            "episode_id": episode_id,
            "blacklisted": bool(episode["blacklisted"]),
            "status": episode["status"],
            "error_message": episode["error_message"],
        },
    )
    compat.call("wakeup_worker")
    return {"status": "unblacklisted", "episode_id": episode_id, "audit_id": audit_id}


@router.post(
    "/admin/episodes/{episode_id}/retranscribe",
    tags=["admin"],
    dependencies=[Depends(verify_admin_token)],
)
async def retranscribe_episode(episode_id: UUIDPath):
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
    await compat.acall("cancel_process_job", episode_id, "Cancelled by retranscribe")

    async with _transaction(pool) as conn:
        await conn.execute(
            "UPDATE episodes SET status='discovered', error_message=NULL, "
            "failure_streak=0, next_attempt_at=NULL WHERE id=$1::uuid",
            episode_id,
        )
        await conn.execute("DELETE FROM transcript_chunks WHERE episode_id = $1::uuid", episode_id)
        audit_id = await _audit(
            "episode.retranscribe",
            target_type="episode",
            target_id=episode_id,
            detail={"title": row["title"]},
            pool=conn,
        )
    await compat.acall("queue_episodes_for_processing", [episode_id])
    return {"status": "retranscribing", "episode_id": episode_id, "audit_id": audit_id}


@router.post("/admin/episodes/rechunk", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def rechunk_all_episodes(
    podcast_id: str | None = Query(None, max_length=100),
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
        rows = await pool.fetch("SELECT id::text FROM episodes WHERE status = 'processed'")

    if dry_run:
        return {"queued": len(rows), "target_words": target_words, "dry_run": True}

    run_id = await _create_rechunk_run(len(rows), target_words, podcast_id)
    if run_id is None:
        logger.warning(
            "Rechunk: could not create persisted run record; progress will not be tracked"
        )

    sem = asyncio.Semaphore(4)

    async def _rechunk(episode_id: str) -> None:
        async with sem:
            try:
                transcript = await compat.acall_b2("b2_download_transcript", episode_id)
                if not transcript:
                    logger.warning(
                        "rechunk: no transcript in B2 for episode %s, skipping", episode_id
                    )
                    await _record_rechunk_progress(run_id, skipped=1)
                    return
                await compat.acall(
                    "process_transcript",
                    episode_id,
                    transcript,
                    target_words=target_words,
                )
                await _record_rechunk_progress(run_id, completed=1)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("rechunk failed for episode %s: %s", episode_id, exc)
                await _record_rechunk_progress(run_id, failed=1)

    for row in rows:
        compat.call(
            "spawn_background_task",
            _rechunk(row["id"]),
            name=f"rechunk:{row['id']}",
        )

    await _audit(
        "episodes.rechunk",
        target_type="episode-set",
        detail={
            "podcast_id": podcast_id,
            "queued": len(rows),
            "target_words": target_words,
            "run_id": run_id,
        },
    )
    return {"queued": len(rows), "target_words": target_words, "run_id": run_id}


@router.post(
    "/admin/episodes/process-discovered", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def process_all_discovered(podcast_id: str | None = Query(None, max_length=100)):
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
    queued = await compat.acall("queue_episodes_for_processing", [r["id"] for r in rows])
    await _audit(
        "episodes.process_discovered",
        target_type="episode-set",
        detail={"podcast_id": podcast_id, "queued": queued},
    )
    return {"queued": queued}


_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


async def _resolve_episode_ids(
    pool,
    body: BulkActionRequest,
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
        episode_id = canonicalize_uuid(raw)
        if episode_id in seen:
            continue
        seen.add(episode_id)
        ids.append(episode_id)
    return ids


@router.post(
    "/admin/episodes/bulk-action", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def bulk_episode_action(body: BulkActionRequest):
    """Apply an action to a set of episodes.

    Targets can be explicit ids or `all_matching` + the same filters as
    /admin/episodes (this is what powers "select all N matching" in the
    console). Actions are executed set-wise instead of one query per episode,
    so a 500-episode retry is a handful of statements, not 1,500.
    """
    if body.action not in (
        "retry",
        "process",
        "delete",
        "blacklist",
        "unblacklist",
        "retranscribe",
    ):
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
                    found_ids,
                    "Cancelled by admin blacklist",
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
                    "episodes.bulk.blacklist",
                    target_type="episode-set",
                    detail={"action": action, "total": len(ids), "ok": len(found_ids)},
                    pool=conn,
                )
        else:
            audit_id = await _audit(
                "episodes.bulk.blacklist",
                target_type="episode-set",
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
                found_ids,
                "Cancelled by admin delete",
            )
        sem = asyncio.Semaphore(8)
        ok_to_delete: list[str] = []

        async def _delete_blob(episode_id: str):
            async with sem:
                try:
                    await compat.acall_b2("b2_delete_transcript", episode_id)
                    return episode_id, None
                except Exception as exc:
                    return episode_id, str(exc)

        delete_results = await asyncio.gather(*(_delete_blob(i) for i in found_ids))
        for episode_id, error in delete_results:
            if error:
                results.append(
                    {
                        "id": episode_id,
                        "ok": False,
                        "detail": f"transcript delete failed: {redact_text_urls(error)}",
                    }
                )
            else:
                ok_to_delete.append(episode_id)
        if ok_to_delete:
            async with _transaction(pool) as conn:
                await conn.execute("DELETE FROM episodes WHERE id = ANY($1::uuid[])", ok_to_delete)
                audit_id = await _audit(
                    "episodes.bulk.delete",
                    target_type="episode-set",
                    detail={"action": action, "total": len(ids), "ok": len(ok_to_delete)},
                    pool=conn,
                )
        else:
            audit_id = await _audit(
                "episodes.bulk.delete",
                target_type="episode-set",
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
                    "episodes.bulk.unblacklist",
                    target_type="episode-set",
                    detail={"total": len(ids), "ok": len(found_ids)},
                    pool=conn,
                )
            compat.call("wakeup_worker")
        else:
            audit_id = await _audit(
                "episodes.bulk.unblacklist",
                target_type="episode-set",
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
            results.append(
                {
                    "id": episode_id,
                    "ok": False,
                    "detail": "no title — private/unfetchable, can never download",
                }
            )
            continue
        if action == "process" and row["status"] != "discovered":
            results.append(
                {"id": episode_id, "ok": False, "detail": f"cannot process '{row['status']}'"}
            )
            continue
        if action == "retry" and row["status"] not in ("failed", "downloading"):
            results.append(
                {"id": episode_id, "ok": False, "detail": f"cannot retry '{row['status']}'"}
            )
            continue
        if action == "retranscribe" and row["status"] == "downloading":
            results.append(
                {"id": episode_id, "ok": False, "detail": "episode is currently downloading"}
            )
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
                f"episodes.bulk.{action}",
                target_type="episode-set",
                detail={"action": action, "total": len(ids), "ok": len(eligible)},
                pool=conn,
            )
        await compat.acall("queue_episodes_for_processing", eligible)
        results.extend({"id": i, "ok": True} for i in eligible)
    elif eligible:
        # 'process': nothing to reset before queueing.
        audit_id = await _audit(
            f"episodes.bulk.{action}",
            target_type="episode-set",
            detail={"action": action, "total": len(ids), "ok": len(eligible)},
        )
        await compat.acall("queue_episodes_for_processing", eligible)
        results.extend({"id": i, "ok": True} for i in eligible)
    else:
        audit_id = await _audit(
            f"episodes.bulk.{action}",
            target_type="episode-set",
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


@router.get("/admin/episodes", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_list_episodes(
    status: str | None = Query(
        None,
        max_length=50,
        description="Status value, 'attention' (failed + orphaned), "
        "'blacklisted', or omit/'all' for no filter",
    ),
    podcast_id: str | None = Query(None, max_length=100),
    site: str | None = Query(None, max_length=20),
    q: str | None = Query(
        None, max_length=500, description="Case-insensitive title/podcast/source substring filter"
    ),
    sort: str = Query(
        "newest", max_length=50, description="newest | oldest | updated | title | status | duration"
    ),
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
            *filter_args,
            page_size,
            offset,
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
                "id",
                "video_id",
                "title",
                "publication_date",
                "status",
                "error_message",
                "blacklisted",
                "podcast_id",
                "podcast_name",
                "source_name",
                "site",
                "duration_seconds",
                "created_at",
                "updated_at",
            )
        }
        if isinstance(episode.get("error_message"), str):
            episode["error_message"] = redact_text_urls(episode["error_message"])
        episode["youtube_url"] = f"https://youtube.com/watch?v={row['video_id']}"
        episode["active_job"] = (
            {
                "id": row["active_job_id"],
                "kind": "process",
                "status": row["active_job_status"],
                "claimed_by_worker": row["active_job_worker"],
                "claimed_at": _iso(row["active_job_claimed_at"]),
                "created_at": _iso(row["active_job_created_at"]),
                "progress": redact_deep(row["active_job_progress"] or {}),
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


@router.get("/admin/episodes/export", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_export_episodes(
    status: str | None = Query(None, max_length=50),
    podcast_id: str | None = Query(None, max_length=100),
    site: str | None = Query(None, max_length=20),
    q: str | None = Query(None, max_length=500),
    sort: str = Query("newest", max_length=50),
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
            "title",
            "podcast",
            "source",
            "site",
            "status",
            "published",
            "duration_seconds",
            "blacklisted",
            "error_message",
            "video_id",
            "created_at",
            "updated_at",
        ],
        [
            [
                r["title"],
                r["podcast_name"],
                r["source_name"],
                r["site"],
                r["status"],
                r["publication_date"],
                r["duration_seconds"],
                r["blacklisted"],
                redact_text_urls(r["error_message"]),
                r["video_id"],
                _iso(r["created_at"]),
                _iso(r["updated_at"]),
            ]
            for r in rows
        ],
    )


@router.get(
    "/admin/episodes/{episode_id}", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def admin_episode_detail(episode_id: UUIDPath):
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

    empty_chunks = sum(
        1 for c in chunk_meta if (c["word_count"] or 0) <= 0 or (c["chars"] or 0) <= 0
    )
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
    if isinstance(episode.get("error_message"), str):
        episode["error_message"] = redact_text_urls(episode["error_message"])
    episode["youtube_url"] = f"https://youtube.com/watch?v={row['video_id']}"
    return {"episode": episode, "jobs": [_job_payload(j) for j in jobs], "index": index}
