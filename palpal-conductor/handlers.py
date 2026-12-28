"""Job completion/failure handlers for discover and process jobs."""

import base64
import logging
import os
from datetime import datetime
from typing import Any, cast

import db
import pipeline_settings as settings
import scheduler
import source_urls
from activities.discovery import apply_channel_icon, apply_discovery_results, get_source
from activities.process import process_transcript
from redaction import redact_text_urls
from source_rebind import build_reconcile_plan

logger = logging.getLogger(__name__)


async def _summarize_dry_run(job_id: str, source, entries: list[dict], payload: dict) -> None:
    """Turn a dry-run discovery result into a compact summary stored on the job."""
    pool = db.get_pool()

    if payload.get("reconcile"):
        plan = await build_reconcile_plan(
            source,
            entries,
            current_site=str(payload.get("current_site") or ""),
            current_url=str(payload.get("current_url") or source["url"]),
            candidate_site=str(payload.get("site") or ""),
            candidate_url=str(payload.get("url") or ""),
            candidate_name=payload.get("name"),
            candidate_enabled=payload.get("enabled"),
            candidate_filters=payload.get("filters"),
        )
        plan["dry_run"] = True
        stored_plan = source_urls.encrypt_job_result(job_id, plan)
        await pool.execute(
            "UPDATE jobs SET result = $1::jsonb WHERE id = $2::uuid",
            stored_plan,
            job_id,
        )
        logger.info(
            "Rebind preview %s: %d entries, %d matched, %d would add, %d would orphan, %d ambiguous",
            job_id,
            plan["entry_count"],
            plan["matched"],
            plan["would_add"],
            plan["would_orphan"],
            plan["ambiguous_count"],
        )
        return

    title_exclude = [str(s).lower() for s in (source["filters"] or {}).get("title_exclude", [])]
    min_duration = await settings.get_int("min_episode_duration_seconds")

    title_excluded = 0
    unavailable = 0
    too_short = 0
    eligible: list[dict] = []
    seen_ids: list[str] = []

    for entry in entries:
        video_id = entry.get("video_id")
        title = entry.get("title") or ""
        if not video_id:
            continue
        seen_ids.append(video_id)
        if not title or (title.startswith("[") and title.endswith("]")):
            unavailable += 1
            continue
        if any(excl in title.lower() for excl in title_exclude):
            title_excluded += 1
            continue
        duration = entry.get("duration")
        if min_duration and duration is not None and duration < min_duration:
            too_short += 1
            continue
        eligible.append(entry)

    known_rows = await pool.fetch(
        "SELECT video_id FROM episodes WHERE source_id = $1::uuid",
        source["id"],
    )
    known = {r["video_id"] for r in known_rows}
    seen = set(seen_ids)
    summary = {
        "dry_run": True,
        "entry_count": len(seen_ids),
        "would_import": len([e for e in eligible if e.get("video_id") not in known]),
        "already_known": len([e for e in eligible if e.get("video_id") in known]),
        "title_excluded": title_excluded,
        "unavailable": unavailable,
        "too_short": too_short,
        "would_orphan": len(known - seen),
        "title_exclude": title_exclude,
        "min_duration_seconds": min_duration,
        "sample": [
            {
                "video_id": e.get("video_id"),
                "title": e.get("title") or "",
                "pub_date": e.get("pub_date") or e.get("publication_date"),
                "duration": e.get("duration"),
            }
            for e in eligible[:30]
        ],
    }
    await pool.execute(
        "UPDATE jobs SET result = $1::jsonb WHERE id = $2::uuid",
        source_urls.encrypt_job_result(job_id, summary),
        job_id,
    )
    logger.info(
        "Dry-run discovery %s: %d entries, %d would import, %d known, %d excluded, %d unavailable, %d too short",
        job_id,
        summary["entry_count"],
        summary["would_import"],
        summary["already_known"],
        title_excluded,
        unavailable,
        too_short,
    )


async def handle_discover_complete(job_id: str, payload: dict, result: dict) -> None:
    payload = source_urls.decrypt_job_payload(job_id, payload)
    source_id = payload["source_id"]
    podcast_id = payload.get("podcast_id", "")
    entries = result.get("entries", [])
    icon = result.get("icon")

    source = await get_source(source_id)
    if not source:
        logger.warning(
            f"Discover job {job_id}: source {source_id} no longer exists, discarding result"
        )
        return

    if payload.get("dry_run"):
        await _summarize_dry_run(job_id, source, entries, payload)
        return

    new_episodes, reactivated_count = await apply_discovery_results(
        source_id, source["filters"], entries
    )

    if icon and icon.get("bytes_b64"):
        try:
            image_bytes = base64.b64decode(icon["bytes_b64"])
            await apply_channel_icon(
                podcast_id, icon.get("url", ""), icon.get("content_type", "image/jpeg"), image_bytes
            )
        except Exception as exc:
            logger.warning(f"Discover job {job_id}: failed to apply channel icon: {exc}")

    if payload.get("auto_queue", True) and (new_episodes or reactivated_count):
        scheduler.wakeup_worker()


async def handle_discover_fail(job_id: str, payload: dict, error: str) -> None:
    logger.error(f"Discover job {job_id} failed for source {payload.get('source_id')}: {error}")


async def handle_process_complete(job_id: str, payload: dict, result: dict) -> None:
    episode_id = payload["episode_id"]
    pool = db.get_pool()

    transcript = result.get("transcript")
    publication_date = result.get("publication_date")
    duration_seconds = result.get("duration_seconds")

    if publication_date:
        try:
            pub_date = datetime.strptime(publication_date, "%Y-%m-%d").date()
            await pool.execute(
                "UPDATE episodes SET publication_date = COALESCE(publication_date, $1) WHERE id = $2::uuid",
                pub_date,
                episode_id,
            )
        except Exception as exc:
            logger.warning(
                f"Job {job_id}: failed to set publication_date {publication_date!r} for {episode_id}: {exc}"
            )

    if duration_seconds is not None:
        await pool.execute(
            "UPDATE episodes SET duration_seconds = COALESCE(duration_seconds, $1) WHERE id = $2::uuid",
            duration_seconds,
            episode_id,
        )

    try:
        target_words = await settings.get_int("chunk_target_words") or 50
        await process_transcript(
            episode_id, cast(dict[str, Any], transcript), target_words=target_words
        )
        await pool.execute(
            "UPDATE episodes SET status='processed', failure_streak=0, next_attempt_at=NULL "
            "WHERE id=$1::uuid",
            episode_id,
        )
        logger.info(f"Episode {episode_id} fully processed")
    except Exception as exc:
        logger.error(f"process_transcript failed for {episode_id}: {exc}")
        await pool.execute(
            "UPDATE episodes SET status='failed', error_message=$1 WHERE id=$2::uuid",
            redact_text_urls(str(exc))[:2000],
            episode_id,
        )

    await scheduler._check_consecutive_failure(episode_id)


# Maps the error_type blurb reports on a failed process job to what happens
# to the episode. 'rate_limited' goes back to 'discovered' — transient, the
# dispatcher's periodic sweep will retry it without a tight retry loop.
_PROCESS_ERROR_OUTCOME = {
    "unavailable": "failed",
    "age_restricted": "failed",
    "too_short": "blacklisted",
    "rate_limited": "discovered",
    "other": "failed",
}


async def handle_process_fail(
    job_id: str, payload: dict, error: str, error_type: str | None
) -> None:
    episode_id = payload["episode_id"]
    error = redact_text_urls(error)[:2000]

    pool = db.get_pool()
    outcome = _PROCESS_ERROR_OUTCOME.get(error_type or "other", "failed")

    if outcome == "blacklisted":
        logger.info(f"Episode {episode_id} blacklisted: {error}")
        await pool.execute(
            "UPDATE episodes SET status='blacklisted', blacklisted=TRUE, error_message=$1, "
            "next_attempt_at=NULL WHERE id=$2::uuid",
            error,
            episode_id,
        )
    elif outcome == "discovered":
        max_retries = int(os.environ.get("RATE_LIMIT_MAX_RETRIES", "8"))
        logger.warning(f"Episode {episode_id} rate limited, will retry with backoff: {error}")
        # Exponential backoff starting at 5 minutes, capped at 6 hours. Once the
        # retry budget is exhausted the episode becomes failed so it needs an
        # explicit retry instead of cycling forever.
        await pool.execute(
            """
            UPDATE episodes
            SET failure_streak = failure_streak + 1,
                next_attempt_at = now() + make_interval(
                    secs => LEAST(300 * POWER(2, LEAST(failure_streak, 5)), 21600)
                ),
                status = CASE WHEN failure_streak + 1 >= $2 THEN 'failed' ELSE 'discovered' END,
                error_message = CASE WHEN failure_streak + 1 >= $2 THEN $1 ELSE NULL END
            WHERE id = $3::uuid
            """,
            error,
            max_retries,
            episode_id,
        )
    else:
        logger.error(f"Episode {episode_id} failed ({error_type}): {error}")
        await pool.execute(
            "UPDATE episodes SET status='failed', error_message=$1, next_attempt_at=NULL "
            "WHERE id=$2::uuid",
            error,
            episode_id,
        )
        await scheduler._check_consecutive_failure(episode_id)
