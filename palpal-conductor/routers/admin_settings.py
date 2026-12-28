"""Admin pipeline settings, discovery triggers and source URL rebind operations."""

from __future__ import annotations

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query

import compat
import pipeline_settings
from auth import verify_admin_token
from helpers import _audit, _normalize_youtube_url
from schemas import (
    UUID_PATTERN,
    PipelineSettingsUpdate,
    SourceApplyRequest,
    SourcePreviewRequest,
    UUIDPath,
    canonicalize_uuid,
)
from source_rebind import SourceRebindError
from url_validation import InvalidSourceUrl, validate_source_url

router = APIRouter()


@router.get("/admin/pipeline-settings", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def get_pipeline_settings():
    """Get current pipeline auto-progression settings."""
    return await pipeline_settings.get_all()


@router.post("/admin/pipeline-settings", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def update_pipeline_settings(body: PipelineSettingsUpdate):
    """Update one or more pipeline settings."""
    updates = body.model_dump(exclude_unset=True)
    for key, value in updates.items():
        if key in pipeline_settings.KNOWN_INT_KEYS:
            await pipeline_settings.set_int(key, int(value))
        elif key in pipeline_settings.KNOWN_STRING_KEYS:
            if key == "discovery_schedule":
                value = await compat.acall("reschedule_discovery", str(value))
            await pipeline_settings.set_string(key, str(value))
        else:
            await pipeline_settings.set(key, bool(value))
    await _audit("settings.update", target_type="settings", detail={"changes": updates})
    return await pipeline_settings.get_all()


@router.post("/admin/discover", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def trigger_discovery(
    podcast_id: str | None = Query(
        None, max_length=100, description="Limit discovery to one podcast ID"
    ),
    source_id: str | None = Query(
        None,
        pattern=UUID_PATTERN,
        max_length=36,
        description="Limit discovery to one source ID",
    ),
    auto_queue: bool = Query(True, description="Automatically queue new episodes for processing"),
    dry_run: bool = Query(False, description="Scrape and summarise only; do not apply results"),
):
    """Manually trigger a discovery run (optionally scoped to one podcast or source)."""
    if source_id is not None:
        source_id = canonicalize_uuid(source_id)
    coro = compat.call(
        "run_discovery",
        podcast_id=podcast_id,
        auto_queue=auto_queue,
        source_id=source_id,
        dry_run=dry_run,
    )
    compat.call(
        "spawn_background_task",
        coro,
        name=f"discovery-trigger:{source_id or podcast_id or 'all'}",
    )
    await _audit(
        "discovery.trigger",
        target_type="discovery",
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


@router.post(
    "/admin/sources/{source_id}/test", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def test_source(source_id: UUIDPath):
    """Queue a dry-run discovery job for one source and return its job id.

    The worker scrapes normally, but conductor summarises the result instead of
    applying inserts/blacklists/orphaning. The summary is stored on the job and
    shown in the admin job drawer.
    """
    result = await compat.acall(
        "run_discovery",
        source_id=source_id,
        auto_queue=False,
        dry_run=True,
    )
    if not result["job_ids"]:
        raise HTTPException(
            status_code=409,
            detail="That source is disabled, missing, or already has a discovery job in flight",
        )
    await _audit(
        "source.test",
        target_type="source",
        target_id=source_id,
        detail={"job_id": result["job_ids"][0]},
    )
    return {"status": "queued", "job_id": result["job_ids"][0], "source_id": source_id}


@router.post(
    "/admin/sources/{source_id}/preview-url",
    tags=["admin"],
    dependencies=[Depends(verify_admin_token)],
)
async def preview_source_url(source_id: UUIDPath, body: SourcePreviewRequest):
    """Scrape a candidate URL/site and build a rebind plan without saving it.

    This is the preview half of the source URL change flow. The job result
    contains the match/orphan/add counts and the full plan that
    ``apply-url`` will apply if the admin confirms it.
    """
    url = body.url.strip()
    site = body.site
    if not url:
        raise HTTPException(status_code=422, detail="A candidate URL is required")
    try:
        url = await validate_source_url(site, url)
    except InvalidSourceUrl as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    if site == "youtube":
        url = _normalize_youtube_url(url)

    try:
        job_id = await compat.acall(
            "preview_source_change",
            source_id,
            url=url,
            site=site,
            name=body.name,
            enabled=body.enabled,
            filters=(
                body.filters.model_dump(exclude_defaults=True) if body.filters is not None else None
            ),
        )
    except asyncpg.UniqueViolationError:
        raise HTTPException(
            status_code=409,
            detail="That source already has a discovery job in flight",
        ) from None
    if not job_id:
        raise HTTPException(status_code=404, detail="Source not found")

    await _audit(
        "source.rebind_preview",
        target_type="source",
        target_id=source_id,
        detail={"job_id": job_id, "site": site},
    )
    return {"status": "queued", "job_id": job_id, "source_id": source_id}


@router.post(
    "/admin/sources/{source_id}/apply-url",
    tags=["admin"],
    dependencies=[Depends(verify_admin_token)],
)
async def apply_source_url(source_id: UUIDPath, body: SourceApplyRequest):
    """Apply a previously reviewed source-rebind preview atomically."""
    job_id = body.job_id
    try:
        counts = await compat.acall(
            "apply_source_rebind",
            source_id,
            job_id,
            auto_queue=body.auto_queue,
        )
    except SourceRebindError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None

    await _audit(
        "source.rebind",
        target_type="source",
        target_id=source_id,
        detail=counts,
    )
    return {"status": "applied", **counts}
