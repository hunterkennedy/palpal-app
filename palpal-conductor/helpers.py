"""Shared helpers used across conductor route modules."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlencode, urlparse

from fastapi.responses import Response

import compat
import db
import source_urls
from redaction import redact_deep, redact_text_urls

logger = logging.getLogger(__name__)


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
    for key in ("error", "error_message"):
        if isinstance(d.get(key), str):
            d[key] = redact_text_urls(d[key])
    d["progress"] = redact_deep(d.get("progress") or {})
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
        job_id,
        level,
        redact_text_urls(stage)[:200] if isinstance(stage, str) else stage,
        percent,
        redact_text_urls(message)[:2000],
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
        action,
        target_type,
        target_id,
        detail or {},
        undo,
    )
    return row["id"]


@asynccontextmanager
async def _transaction(pool):
    """Run a group of statements atomically on a single pooled connection."""
    async with pool.acquire() as conn, conn.transaction():
        yield conn


async def _delete_transcripts_for_episodes(episode_ids: list[str]) -> None:
    """Best-effort B2 blob cleanup (used when cascades delete episode rows)."""
    if not episode_ids:
        return
    sem = asyncio.Semaphore(8)

    async def _one(episode_id: str):
        async with sem:
            try:
                await compat.acall_b2("b2_delete_transcript", episode_id)
            except Exception as exc:
                logger.warning("Failed to delete B2 transcript for episode %s: %s", episode_id, exc)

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
        job_id,
        redact_text_urls(stage)[:200] if isinstance(stage, str) else stage,
        percent,
        redact_text_urls(message)[:2000],
    )


_REDACTED_URL_KEYS = {
    "url",
    "current_url",
    "feed_url",
    "source_url",
    "thumbnail_url",
    "image_url",
}


def _redact_url_value(item):
    if isinstance(item, str):
        return "[redacted]"
    if isinstance(item, list):
        return [_redact_url_value(sub) for sub in item]
    if isinstance(item, dict):
        return _redact_job_urls(item)
    return item


def _redact_job_urls(value):
    """Never send source/feed URLs (which can embed private RSS tokens) to the browser."""
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if source_urls.is_url_field(key):
                cleaned[key] = _redact_url_value(item)
            else:
                cleaned[key] = _redact_job_urls(item)
        return cleaned
    if isinstance(value, list):
        return [_redact_job_urls(item) for item in value]
    return value


def _normalize_youtube_url(url: str) -> str:
    """
    If a YouTube URL contains a playlist param, return the canonical playlist URL.
    e.g. https://youtu.be/VIDEO?list=PL... → https://www.youtube.com/playlist?list=PL...
    """
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    if "list" in qs:
        playlist_id = qs["list"][0]
        return f"https://www.youtube.com/playlist?{urlencode({'list': playlist_id})}"
    return url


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
    except ValueError, IndexError, AttributeError:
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
    except TypeError, ValueError:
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
            run_id,
            completed,
            failed,
            skipped,
        )
    except Exception as exc:
        logger.warning("Failed to record rechunk progress for run %s: %s", run_id, exc)
