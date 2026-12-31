"""Admin podcast and source CRUD."""

from __future__ import annotations

import asyncio
import json
import uuid

import asyncpg
from fastapi import APIRouter, Body, Depends, HTTPException, Path

import caches
import compat
import db
import source_links
import source_urls
from auth import verify_admin_token
from helpers import (
    _audit,
    _iso,
    _normalize_youtube_url,
    _transaction,
)
from redaction import redact_text_urls
from schemas import (
    PodcastCreateRequest,
    PodcastOrderRequest,
    PodcastUpdateRequest,
    SourceCreateRequest,
    SourceUpdateRequest,
    UUIDPath,
)
from url_validation import InvalidSourceUrl, validate_source_url

router = APIRouter()


@router.post(
    "/admin/podcasts/cache/bust", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def bust_podcasts_cache_endpoint() -> dict:
    """Force the next /podcasts request to re-query the DB. Every admin action that
    changes podcast/source config already does this automatically."""
    caches.bust_podcasts_cache()
    return {"status": "busted"}


@router.get("/admin/podcasts", tags=["admin"], dependencies=[Depends(verify_admin_token)])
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
        entry["url"] = source_urls.decrypt_source_url(entry["url"], entry["id"])
        f = entry["filters"]
        entry["filters"] = (
            f if isinstance(f, dict) else (json.loads(f) if isinstance(f, str) else {})
        )
        entry["last_discover_at"] = _iso(entry.get("last_discover_at"))
        if isinstance(entry.get("last_discover_error"), str):
            entry["last_discover_error"] = redact_text_urls(entry["last_discover_error"])
        pid = entry.pop("podcast_id")
        if pid in pods:
            pods[pid]["sources"].append(entry)
    return list(pods.values())


@router.put("/admin/podcasts/order", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def reorder_podcasts(body: PodcastOrderRequest):
    """Persist a complete podcast order in one statement.

    The old panel issued one PUT per changed row after a drag; reordering ten
    podcasts meant ten round-trips and ten cache busts.
    """
    ids = body.ids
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


@router.post("/admin/podcasts", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def create_podcast(body: PodcastCreateRequest):
    """Create a new podcast."""
    pod_id = body.id
    display_name = body.display_name if body.display_name is not None else pod_id
    pool = db.get_pool()
    try:
        await pool.execute(
            "INSERT INTO podcasts (id, display_name, enabled, display_order) VALUES ($1, $2, $3, $4)",
            pod_id,
            display_name,
            body.enabled,
            body.display_order,
        )
    except asyncpg.UniqueViolationError:
        raise HTTPException(status_code=409, detail="Podcast ID already exists") from None
    caches.bust_podcasts_cache()
    await _audit(
        "podcast.create",
        target_type="podcast",
        target_id=pod_id,
        detail={"display_name": display_name},
    )
    return {"status": "created", "id": pod_id}


@router.put(
    "/admin/podcasts/{podcast_id}", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def update_podcast(
    podcast_id: str = Path(..., min_length=1, max_length=100),
    body: PodcastUpdateRequest = Body(...),
):
    """Update podcast metadata."""
    display_name = body.display_name if body.display_name is not None else podcast_id
    pool = db.get_pool()
    result = await pool.execute(
        "UPDATE podcasts SET display_name=$1, enabled=$2, display_order=$3, priority=$4 WHERE id=$5",
        display_name,
        body.enabled,
        body.display_order,
        body.priority,
        podcast_id,
    )
    if result == "UPDATE 0":
        raise HTTPException(status_code=404, detail="Podcast not found")
    caches.bust_podcasts_cache()
    await _audit(
        "podcast.update",
        target_type="podcast",
        target_id=podcast_id,
        detail={
            "display_name": display_name,
            "enabled": body.enabled,
            "display_order": body.display_order,
        },
    )
    return {"status": "updated"}


@router.delete(
    "/admin/podcasts/{podcast_id}", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def admin_delete_podcast(podcast_id: str = Path(..., min_length=1, max_length=100)):
    """Delete a podcast and all its sources and episodes (cascade). Cancels
    any live discover/process jobs underneath it first — see
    cancel_jobs_for_podcast for why a bare cascade delete isn't enough."""
    pool = db.get_pool()
    await compat.acall("cancel_jobs_for_podcast", podcast_id, "Cancelled: podcast deleted")
    async with _transaction(pool) as conn:
        result = await conn.execute("DELETE FROM podcasts WHERE id = $1", podcast_id)
        if result == "DELETE 0":
            raise HTTPException(status_code=404, detail="Podcast not found")
        await _audit(
            "podcast.delete",
            target_type="podcast",
            target_id=podcast_id,
            detail={"undoable": False},
            pool=conn,
        )
    caches.bust_podcasts_cache()
    return {"status": "deleted"}


@router.post(
    "/admin/podcasts/{podcast_id}/sources",
    tags=["admin"],
    dependencies=[Depends(verify_admin_token)],
)
async def create_source(
    podcast_id: str = Path(..., min_length=1, max_length=100),
    body: SourceCreateRequest = Body(...),
):
    """Add a source to a podcast."""
    filters = body.filters.model_dump(exclude_defaults=True)
    site = body.site
    try:
        url = await validate_source_url(site, body.url)
    except InvalidSourceUrl as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    if site == "youtube":
        url = _normalize_youtube_url(url)
    pool = db.get_pool()
    source_id = str(uuid.uuid4())
    stored_url = source_urls.encrypt_source_url(url, source_id)
    link_site = source_links.link_site_for_source(site, url)
    try:
        row = await pool.fetchrow(
            """
            INSERT INTO sources
                (id, podcast_id, name, site, url, enabled, filters, link_site)
            VALUES ($1::uuid, $2, $3, $4, $5, $6, $7::jsonb, $8)
            RETURNING id::text
            """,
            source_id,
            podcast_id,
            body.name,
            site,
            stored_url,
            body.enabled,
            json.dumps(filters),
            link_site,
        )
    except asyncpg.ForeignKeyViolationError:
        raise HTTPException(status_code=404, detail="Podcast not found") from None
    caches.bust_podcasts_cache()
    await _audit(
        "source.create",
        target_type="source",
        target_id=row["id"],
        detail={"podcast_id": podcast_id, "name": body.name, "site": site},
    )
    return {"status": "created"}


@router.put(
    "/admin/sources/{source_id}", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def update_source(source_id: UUIDPath, body: SourceUpdateRequest):
    """Update a source."""
    filters = body.filters.model_dump(exclude_defaults=True)
    site = body.site
    try:
        url = await validate_source_url(site, body.url)
    except InvalidSourceUrl as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    if site == "youtube":
        url = _normalize_youtube_url(url)
    pool = db.get_pool()
    stored_url = source_urls.encrypt_source_url(url, source_id)
    link_site = source_links.link_site_for_source(site, url)
    row = await pool.fetchrow(
        """
        UPDATE sources
        SET name=$1, site=$2, url=$3, enabled=$4, filters=$5::jsonb, link_site=$7
        WHERE id=$6::uuid
        RETURNING podcast_id
        """,
        body.name,
        site,
        stored_url,
        body.enabled,
        json.dumps(filters),
        source_id,
        link_site,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Source not found")
    await pool.execute(
        """
        UPDATE transcript_chunks tc
        SET site = $2,
            source_name = $3
        FROM episodes e
        WHERE tc.episode_id = e.id
          AND e.source_id = $1::uuid
          AND (tc.site IS DISTINCT FROM $2 OR tc.source_name IS DISTINCT FROM $3)
        """,
        source_id,
        link_site or site,
        body.name,
    )
    caches.bust_podcasts_cache()
    await _audit(
        "source.update",
        target_type="source",
        target_id=source_id,
        detail={"name": body.name, "site": site, "enabled": body.enabled},
    )
    return {"status": "updated"}


@router.delete(
    "/admin/sources/{source_id}", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def admin_delete_source(source_id: UUIDPath):
    """Delete a source (cascades to its episodes). Cancels any live discover
    job for it and process jobs for its episodes first — see
    cancel_jobs_for_source for why a bare cascade delete isn't enough."""
    pool = db.get_pool()
    await compat.acall("cancel_jobs_for_source", source_id, "Cancelled: source deleted")
    async with _transaction(pool) as conn:
        result = await conn.execute("DELETE FROM sources WHERE id = $1::uuid", source_id)
        if result == "DELETE 0":
            raise HTTPException(status_code=404, detail="Source not found")
        await _audit(
            "source.delete",
            target_type="source",
            target_id=source_id,
            detail={"undoable": False},
            pool=conn,
        )
    caches.bust_podcasts_cache()
    return {"status": "deleted"}
