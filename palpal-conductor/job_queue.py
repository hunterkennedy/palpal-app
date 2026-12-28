"""Job queue operations: create, cancel, enqueue and discovery dispatch helpers.

Kept separate from the scheduler/worker loop in ``scheduler.py`` and the job
completion handlers in ``handlers.py`` so callers only pull in the queue logic
they need. ``pipeline.py`` remains the compatibility facade for existing
imports.
"""

import logging
import uuid

import asyncpg

import db
import pipeline_settings as settings
import source_urls
from activities.discovery import (
    _coerce_filters,
    get_enabled_sources_by_site,
)

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Job creation                                                                 #
# --------------------------------------------------------------------------- #


async def _create_job(
    kind: str,
    payload: dict,
    *,
    episode_id: str | None = None,
    source_id: str | None = None,
) -> str:
    pool = db.get_pool()
    # payload goes through asyncpg's jsonb codec (db.py registers json.dumps/loads),
    # which encodes dicts automatically — dumping it here double-encodes it into a
    # jsonb string scalar instead of an object.
    #
    # URL-bearing fields are encrypted before storage with AAD bound to the new
    # job id/field path; worker/handler reads decrypt them again.
    #
    # episode_id/source_id are the real FK link to the job's target (exactly one
    # is set, enforced by jobs_target_matches_kind) — payload keeps its own copy
    # for the conductor<->blurb wire protocol, but episode_id/source_id are what
    # every DB-side "does this already have a job" check relies on now,
    # including the jobs_one_active_{process,discover}_per_{episode,source}
    # unique partial indexes. A violation there means a concurrent caller won
    # the race for the same target — callers should catch UniqueViolationError.
    job_id = str(uuid.uuid4())
    stored_payload = source_urls.encrypt_job_payload(job_id, payload)
    row = await pool.fetchrow(
        """
        INSERT INTO jobs (id, kind, payload, episode_id, source_id)
        VALUES ($1::uuid, $2, $3::jsonb, $4::uuid, $5::uuid)
        RETURNING id::text
        """,
        job_id,
        kind,
        stored_payload,
        episode_id,
        source_id,
    )
    return row["id"]


async def cancel_process_job(episode_id: str, reason: str) -> None:
    """Cancel any pending/claimed process job for an episode (admin retry/retranscribe/delete)."""
    pool = db.get_pool()
    await pool.execute(
        """
        UPDATE jobs SET status='failed', error=$1
        WHERE kind='process' AND status IN ('pending','claimed')
          AND episode_id = $2::uuid
        """,
        reason,
        episode_id,
    )


async def cancel_jobs_for_source(source_id: str, reason: str) -> None:
    """
    Cancel any live discover job for a source and any live process job for
    its episodes. Call this *before* deleting the source (or its parent
    podcast) — jobs.source_id/episode_id are ON DELETE SET NULL, not CASCADE
    (see migration 037), so a bare cascade delete leaves those jobs sitting in
    the queue with a payload that points at ids which no longer resolve to
    anything. blurb still does the work and the result gets discarded on
    completion, but that's a wasted download/transcribe and a confusing
    failed-job entry for an episode that no longer exists.
    """
    pool = db.get_pool()
    await pool.execute(
        """
        UPDATE jobs SET status='failed', error=$1
        WHERE kind='discover' AND status IN ('pending','claimed')
          AND source_id = $2::uuid
        """,
        reason,
        source_id,
    )
    await pool.execute(
        """
        UPDATE jobs SET status='failed', error=$1
        WHERE kind='process' AND status IN ('pending','claimed')
          AND episode_id IN (SELECT id FROM episodes WHERE source_id = $2::uuid)
        """,
        reason,
        source_id,
    )


async def cancel_jobs_for_podcast(podcast_id: str, reason: str) -> None:
    """Same as cancel_jobs_for_source but for every source under a podcast —
    call before a podcast delete cascades through its sources and episodes."""
    pool = db.get_pool()
    await pool.execute(
        """
        UPDATE jobs SET status='failed', error=$1
        WHERE kind='discover' AND status IN ('pending','claimed')
          AND source_id IN (SELECT id FROM sources WHERE podcast_id = $2)
        """,
        reason,
        podcast_id,
    )
    await pool.execute(
        """
        UPDATE jobs SET status='failed', error=$1
        WHERE kind='process' AND status IN ('pending','claimed')
          AND episode_id IN (
              SELECT e.id FROM episodes e JOIN sources s ON s.id = e.source_id
              WHERE s.podcast_id = $2
          )
        """,
        reason,
        podcast_id,
    )


async def _enqueue_process_jobs(rows, *, min_duration: int | None = None) -> int:
    """Create a 'process' job for each row (episode_id/video_id/site/source_url) and
    flip the episode to 'downloading'. Shared by the auto-dispatch sweep and by admin
    actions that force a specific episode through immediately.

    Rows are pre-filtered by the caller's NOT EXISTS check, but that check isn't
    atomic with this insert — the unique partial index on (episode_id) for live
    process jobs is the real guard against a duplicate, and a concurrent winner
    of that race is not an error, just a no-op for this row.

    All rows are inserted in one statement inside a transaction; conflicts are
    skipped by ``ON CONFLICT DO NOTHING`` and only the episodes whose job was
    actually created get their status flipped to 'downloading'.
    """
    if not rows:
        return 0
    pool = db.get_pool()
    if min_duration is None:
        min_duration = await settings.get_int("min_episode_duration_seconds")
    episode_ids = [row["episode_id"] for row in rows]
    sites = [row["site"] for row in rows]
    video_ids = [row["video_id"] for row in rows]
    job_ids = [str(uuid.uuid4()) for _ in rows]
    encrypted_urls = []
    for row, job_id in zip(rows, job_ids, strict=False):
        try:
            source_id = row["source_id"]
        except KeyError, IndexError, TypeError:
            source_id = None
        plaintext_url = source_urls.decrypt_source_url(
            row["source_url"], str(source_id) if source_id else ""
        )
        encrypted_urls.append(
            source_urls.encrypt_job_payload(job_id, {"url": plaintext_url})["url"]
        )

    async with pool.acquire() as conn, conn.transaction():
        returned = await conn.fetch(
            """
                INSERT INTO jobs (id, kind, payload, episode_id)
                SELECT r.job_id, 'process',
                       jsonb_build_object(
                           'episode_id', r.episode_id,
                           'site', r.site,
                           'video_id', r.video_id,
                           'min_duration_seconds', $6::int,
                           'url', r.url
                       ),
                       r.episode_id
                FROM unnest($1::uuid[], $2::uuid[], $3::text[], $4::text[], $5::text[])
                     AS r(job_id, episode_id, site, video_id, url)
                ON CONFLICT DO NOTHING
                RETURNING episode_id::text
                """,
            job_ids,
            episode_ids,
            sites,
            video_ids,
            encrypted_urls,
            min_duration,
        )
        created_ids = [row["episode_id"] for row in (returned or [])]
        if created_ids:
            await conn.execute(
                "UPDATE episodes SET status='downloading' WHERE id = ANY($1::uuid[])",
                created_ids,
            )
    skipped = len(rows) - len(created_ids)
    if skipped:
        logger.info("%d episode(s) already have a live process job, skipping", skipped)
    return len(created_ids)


async def sync_process_jobs() -> int:
    """
    Create a 'process' job for every 'discovered' episode that doesn't already
    have one pending/claimed. Idempotent — safe to call after discovery
    completes, after an admin action, or from the periodic sweep. Returns the
    number of jobs created.

    Excludes blank-title episodes — a title-less entry means the source
    listed it as private/unfetchable (see apply_discovery_results), so it can
    never actually download; dispatching it just burns a doomed job and, if
    it keeps happening, chips away at the consecutive-failure auto-pause.
    Discovery stopped inserting these going forward, but leftover rows from
    before that fix (anything not already swept by migration 038) can still
    be sitting in 'discovered'.

    This is the *automatic* dispatch path, so it respects the auto_download
    toggle. Admin actions that target a specific episode (process/retry/
    retranscribe) use queue_episodes_for_processing() instead, which bypasses
    this toggle — those are explicit requests, not automatic behavior, and
    should never silently no-op just because auto-dispatch is paused.
    """
    if not await settings.get("auto_download"):
        return 0

    pool = db.get_pool()
    rows = await pool.fetch(
        """
        SELECT e.id::text AS episode_id, e.video_id, s.site, s.url AS source_url,
               s.id::text AS source_id
        FROM episodes e
        JOIN sources s ON s.id = e.source_id
        JOIN podcasts p ON s.podcast_id = p.id
        WHERE e.status = 'discovered' AND e.blacklisted = FALSE AND e.title != ''
          AND (e.next_attempt_at IS NULL OR e.next_attempt_at <= now())
          AND NOT EXISTS (
              SELECT 1 FROM jobs j
              WHERE j.kind = 'process' AND j.status IN ('pending', 'claimed')
                AND j.episode_id = e.id
          )
        ORDER BY p.priority DESC, p.display_order ASC, e.created_at DESC
        """
    )
    n = await _enqueue_process_jobs(rows)
    if n:
        logger.info(f"Dispatcher: created {n} process job(s)")
    return n


async def queue_episodes_for_processing(episode_ids: list[str]) -> int:
    """
    Force-queue specific discovered episodes for processing right now. Used by
    admin actions (process/retry/retranscribe) that target particular episodes
    by explicit request — bypasses both the auto_download toggle and the
    scheduler's paused state, since those gates are meant to control automatic
    dispatch, not an explicit per-episode admin action. Returns the number of
    jobs actually created (an episode already mid-flight is skipped).
    """
    if not episode_ids:
        return 0
    pool = db.get_pool()
    rows = await pool.fetch(
        """
        SELECT e.id::text AS episode_id, e.video_id, s.site, s.url AS source_url,
               s.id::text AS source_id
        FROM episodes e
        JOIN sources s ON s.id = e.source_id
        WHERE e.id = ANY($1::uuid[]) AND e.status = 'discovered' AND e.blacklisted = FALSE AND e.title != ''
          AND NOT EXISTS (
              SELECT 1 FROM jobs j
              WHERE j.kind = 'process' AND j.status IN ('pending', 'claimed')
                AND j.episode_id = e.id
          )
        """,
        episode_ids,
    )
    n = await _enqueue_process_jobs(rows)
    if n:
        logger.info(f"Force-queued {n} process job(s) via admin action")
    return n


# --------------------------------------------------------------------------- #
# Discovery — enqueue-only; blurb does the actual scraping                    #
# --------------------------------------------------------------------------- #


async def run_discovery(
    podcast_id: str | None = None,
    auto_queue: bool = True,
    source_id: str | None = None,
    dry_run: bool = False,
) -> dict:
    """
    Enqueue a 'discover' job for every enabled source (or one podcast's, or a
    single source). Discovery itself now runs on blurb, using its local
    YouTube/Patreon cookies (RSS sources need no local credential at all — any
    auth is embedded in the feed URL) — conductor never touches
    YouTube/Patreon credentials. This returns as soon as the jobs are queued;
    results land asynchronously via handle_discover_complete as blurb works
    through it.

    auto_queue=False tags the jobs so their results are written to the DB
    without auto-dispatching process jobs afterward — useful for reviewing
    a backlog before committing to processing it.

    dry_run=True asks the worker to scrape the source without applying the
    result (no inserts/blacklists/orphaning). The job result is then summarised
    for the admin console's source test view.
    """
    label = source_id or podcast_id or "all"

    sources_by_site: list[tuple[str, list]] = []
    if source_id:
        # Single-source rerun is a precision tool in the console (one feed is
        # broken; don't re-scrape the whole podcast). SourceRow doesn't carry
        # `site`, so read that one row directly.
        pool = db.get_pool()
        row = await pool.fetchrow(
            "SELECT id::text, site, url, podcast_id FROM sources "
            "WHERE id = $1::uuid AND enabled = TRUE",
            source_id,
        )
        if row:
            source = dict(row)
            source["url"] = source_urls.decrypt_source_url(row["url"], row["id"])
            sources_by_site = [(row["site"], [source])]
    else:
        yt_sources = await get_enabled_sources_by_site("youtube", podcast_id=podcast_id)
        patreon_sources = await get_enabled_sources_by_site("patreon", podcast_id=podcast_id)
        rss_sources = await get_enabled_sources_by_site("rss", podcast_id=podcast_id)
        sources_by_site = [
            ("youtube", yt_sources),
            ("patreon", patreon_sources),
            ("rss", rss_sources),
        ]

    queued = 0
    job_ids: list[str] = []
    for site, sources in sources_by_site:
        for source in sources:
            try:
                job_id = await _create_job(
                    "discover",
                    {
                        "source_id": source["id"],
                        "site": site,
                        "url": source["url"],
                        "podcast_id": source["podcast_id"],
                        "auto_queue": auto_queue,
                        "dry_run": dry_run,
                    },
                    source_id=source["id"],
                )
                queued += 1
                job_ids.append(job_id)
            except asyncpg.exceptions.UniqueViolationError:
                logger.info(
                    "Source %s already has a discover job in flight, skipping", source["id"]
                )

    logger.info(
        f"Discovery run queued (scope={label}, dry_run={dry_run}): {queued} discover job(s)"
    )
    return {"sources": queued, "discover_jobs_queued": queued, "job_ids": job_ids}


async def preview_source_change(
    source_id: str,
    *,
    url: str,
    site: str,
    name: str | None = None,
    enabled: bool | None = None,
    filters: dict | None = None,
) -> str | None:
    """Queue a dry-run discovery against a candidate URL without saving it.

    The job is tagged as a reconcile preview. When blurb returns the entries,
    ``_summarize_dry_run`` matches them against the source's existing episodes
    and stores a plan the admin can review and apply atomically.

    Returns None when the source no longer exists. Raises
    asyncpg.UniqueViolationError when another discovery job is already in flight
    for the source (the same unique index ordinary discovery relies on).
    """
    pool = db.get_pool()
    source = await pool.fetchrow(
        """
        SELECT id::text, podcast_id, name, site, url, enabled, filters
        FROM sources
        WHERE id = $1::uuid
        """,
        source_id,
    )
    if not source:
        return None

    # A scheduled discovery may be sitting pending (e.g. the worker is offline).
    # It cannot run concurrently with the preview and would immediately be
    # superseded by the rebind anyway, so retire it. A claimed job is left alone:
    # its owner is actively scraping, and the unique index below reports the
    # conflict instead of cancelling in-flight work.
    await pool.execute(
        """
        UPDATE jobs
        SET status = 'failed',
            error = 'Superseded by source rebind preview',
            error_type = 'superseded'
        WHERE kind = 'discover'
          AND status = 'pending'
          AND source_id = $1::uuid
        """,
        source_id,
    )

    current_url = source_urls.decrypt_source_url(source["url"], source["id"])
    job_id = await _create_job(
        "discover",
        {
            "source_id": source_id,
            "podcast_id": source["podcast_id"],
            "site": site,
            "url": url,
            "auto_queue": False,
            "dry_run": True,
            "reconcile": True,
            "current_site": source["site"],
            "current_url": current_url,
            "name": name if name is not None else source["name"],
            "enabled": source["enabled"] if enabled is None else bool(enabled),
            "filters": filters if isinstance(filters, dict) else _coerce_filters(source["filters"]),
        },
        source_id=source_id,
    )
    logger.info("Source %s: rebind preview queued as job %s", source_id, job_id)
    return job_id
