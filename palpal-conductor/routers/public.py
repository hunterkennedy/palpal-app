"""Public API: analytics ingestion, chunks, podcasts and episode lookup."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status

import analytics
import caches
import db
from auth import verify_admin_token
from models import (
    AnalyticsFeatureEvent,
    AnalyticsOpenEvent,
    AnalyticsSearchEvent,
    ChunkResult,
    ChunksResponse,
    EpisodeExistsResponse,
    PodcastResult,
)
from schemas import UUID_PATTERN, canonicalize_uuid

router = APIRouter()


def _forwarded_client_ip(request: Request) -> str | None:
    """Read the client IP forwarded by the frontend.

    The frontend already resolves the trustworthy last X-Forwarded-For hop.
    This value is used only for in-memory unique-searcher counting and is never
    logged or stored.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        if hops:
            return hops[-1]
    return request.client.host if request.client else None


@router.post(
    "/analytics/search",
    tags=["analytics"],
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_admin_token)],
)
async def ingest_analytics_search(
    body: AnalyticsSearchEvent,
    request: Request,
):
    """Record one intentional search. Internal endpoint; frontend-only caller.

    The client IP is used only to update the in-memory daily unique-searcher
    count. It is never written to Postgres or a log.
    """
    await analytics.record_search(
        query=body.query,
        result_count=body.result_count,
        podcast_filter=body.podcast_filter,
        top_podcast_ids=body.top_podcast_ids,
        corrected=body.corrected,
        client_ip=_forwarded_client_ip(request),
        podcast_scope=body.podcast_scope,
        date_range=body.date_range,
        group_by=body.group_by,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/analytics/feature",
    tags=["analytics"],
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_admin_token)],
)
async def ingest_analytics_feature(
    body: AnalyticsFeatureEvent,
    request: Request,
):
    """Record one allowlisted feature-usage event as a daily aggregate.

    Unknown feature/action pairs are rejected. The client IP is used only for
    the in-memory daily unique-visitor estimate and is never persisted.
    """
    if not analytics.is_allowed_feature_event(body.feature, body.action):
        raise HTTPException(status_code=400, detail="Unknown feature event")
    await analytics.record_feature(
        feature=body.feature,
        action=body.action,
        client_ip=_forwarded_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/analytics/open",
    tags=["analytics"],
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_admin_token)],
)
async def ingest_analytics_open(body: AnalyticsOpenEvent):
    """Record one outbound result-link open. Never linked to a search."""
    await analytics.record_open(
        podcast_id=body.podcast_id,
        episode_id=body.episode_id,
        chunk_id=body.chunk_id,
        source_site=body.source_site,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


_CHUNK_FIELDS = (
    "id",
    "episode_id",
    "chunk_index",
    "text",
    "start_time",
    "end_time",
    "duration",
    "start_formatted",
    "start_minutes",
    "word_count",
    "podcast_id",
    "podcast_name",
    "source_name",
    "site",
    "episode_title",
    "video_id",
    "publication_date",
)


@router.get("/chunks", tags=["search"], response_model=ChunksResponse)
async def chunks(
    chunk_id: str = Query(
        ..., pattern=UUID_PATTERN, max_length=36, description="UUID of the central chunk"
    ),
    radius: int = Query(2, ge=0, le=10, description="Number of chunks on each side"),
) -> ChunksResponse:
    chunk_id = canonicalize_uuid(chunk_id)
    pool = db.get_pool()
    rows = await pool.fetch(
        """
        WITH center AS (
            SELECT tc.episode_id, tc.chunk_index
            FROM transcript_chunks tc
            JOIN episodes e ON e.id = tc.episode_id
            JOIN sources  s ON s.id = e.source_id
            JOIN podcasts p ON p.id = s.podcast_id
            WHERE tc.id = $1::uuid
              AND e.blacklisted = FALSE
              AND p.enabled = TRUE
        ),
        bounds AS (
            SELECT MAX(tc2.chunk_index) AS max_index
            FROM transcript_chunks tc2, center
            WHERE tc2.episode_id = center.episode_id
        )
        SELECT tc.id::text, tc.episode_id::text, tc.chunk_index, tc.text,
               tc.start_time, tc.end_time, tc.duration, tc.start_formatted,
               tc.start_minutes, tc.word_count, tc.podcast_id, tc.podcast_name,
               tc.source_name, tc.site, tc.episode_title, tc.video_id, tc.publication_date,
               bounds.max_index
        FROM transcript_chunks tc, center, bounds
        WHERE tc.episode_id = center.episode_id
          AND tc.chunk_index BETWEEN center.chunk_index - $2 AND center.chunk_index + $2
        ORDER BY tc.chunk_index
        """,
        chunk_id,
        radius,
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Chunk not found")

    has_more_before = rows[0]["chunk_index"] > 0
    has_more_after = rows[-1]["chunk_index"] < rows[0]["max_index"]
    results = [ChunkResult(**{k: row[k] for k in _CHUNK_FIELDS}) for row in rows]

    return ChunksResponse(
        chunks=results, has_more_before=has_more_before, has_more_after=has_more_after
    )


async def _fetch_podcasts() -> list[PodcastResult]:
    pool = db.get_pool()
    rows = await pool.fetch(
        """
        SELECT id, display_name, image,
               (icon IS NOT NULL) AS has_icon,
               social_sections, display_order
        FROM podcasts
        WHERE enabled = TRUE
        ORDER BY display_order
        """
    )
    results = []
    for row in rows:
        results.append(PodcastResult(**dict(row)))
    return results


@router.get("/podcasts", tags=["search"], response_model=list[PodcastResult])
async def podcasts() -> list[PodcastResult]:
    """Enabled podcasts with sources. Cached for 10 minutes."""
    return await caches.get_or_load_podcasts(_fetch_podcasts)


@router.get("/podcasts/{podcast_id}/image", tags=["search"])
async def get_podcast_image(podcast_id: str = Path(..., min_length=1, max_length=100)) -> Response:
    """Return the stored channel icon for a podcast."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        "SELECT icon, icon_content_type FROM podcasts WHERE id = $1 AND enabled = TRUE",
        podcast_id,
    )
    if not row or not row["icon"]:
        raise HTTPException(status_code=404, detail="No icon available")
    # Icons come from remote sources (e.g. an RSS feed's artwork). Never serve
    # a scriptable type such as image/svg+xml from this origin.
    icon_type = (row["icon_content_type"] or "image/jpeg").split(";")[0].strip().lower()
    if icon_type not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        raise HTTPException(status_code=404, detail="Unsupported icon type")
    return Response(
        content=bytes(row["icon"]),
        media_type=icon_type,
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


# The unauthenticated full /episodes catalog was intentionally removed (see
# commit 8691b13) so public callers cannot enumerate episode metadata. Only the
# boolean processed check below remains; the paginated catalog lives behind
# admin auth at /admin/episodes (page/page_size bounded in the schema).
@router.get("/episodes/check", tags=["episodes"])
async def episodes_check(
    video_id: str = Query(..., max_length=500, description="YouTube video ID to look up"),
) -> EpisodeExistsResponse:
    """Returns true only if the episode has been fully processed (has transcript chunks)."""
    pool = db.get_pool()
    row = await pool.fetchrow(
        """
        SELECT 1
        FROM transcript_chunks tc
        JOIN episodes e ON e.id = tc.episode_id
        JOIN sources  s ON s.id = e.source_id
        JOIN podcasts p ON p.id = s.podcast_id
        WHERE e.video_id = $1
          AND e.blacklisted = FALSE
          AND p.enabled = TRUE
        LIMIT 1
        """,
        video_id,
    )
    return EpisodeExistsResponse(exists=row is not None)
