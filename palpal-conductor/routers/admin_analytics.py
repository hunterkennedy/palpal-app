"""Admin analytics dashboard and purge endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

import analytics
from auth import verify_admin_token
from helpers import _audit

router = APIRouter()


@router.get("/admin/analytics", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_analytics(
    days: int = Query(30, ge=1, le=730, description="Number of Pacific calendar days to include"),
    min_query_count: int = Query(
        1, ge=1, le=1000, description="Hide queries below this many searches"
    ),
    limit: int = Query(50, ge=1, le=200),
):
    """Aggregate search analytics for the admin console.

    Returns daily totals, top/zero-result queries, per-podcast interest, and
    top clips. It never returns identifiers or individual events.
    """
    return await analytics.dashboard(
        days=days,
        min_query_count=min_query_count,
        limit=limit,
    )


@router.delete("/admin/analytics", tags=["admin"], dependencies=[Depends(verify_admin_token)])
async def admin_analytics_purge():
    """Delete all analytics aggregates and reset the in-memory visitor count."""
    deleted = await analytics.purge_all()
    await _audit("analytics.purge", target_type="analytics", detail={"deleted": deleted})
    return {"status": "ok", "deleted": deleted}
