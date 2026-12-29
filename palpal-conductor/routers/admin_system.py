"""Health endpoints, search-placeholder settings, and What's New entries."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import JSONResponse

import compat
import db
import worker_status
from auth import verify_admin_token
from schemas import SearchPlaceholdersBody, WhatsNewCreateRequest

router = APIRouter()


@router.get("/search-placeholders", tags=["search"])
async def get_search_placeholders():
    """Rotating search bar placeholder texts."""
    cached = compat.value("_placeholders_cache")
    if cached is not None:
        return cached
    pool = db.get_pool()
    row = await pool.fetchrow("SELECT value FROM settings WHERE key = 'search_placeholders'")
    items = json.loads(row["value"]) if row else []
    compat.set_value("_placeholders_cache", items)
    return items


@router.put(
    "/admin/search-placeholders", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def set_search_placeholders(body: SearchPlaceholdersBody = Body(...)):
    """Replace the list of search bar placeholder texts."""
    items = [str(s).strip() for s in body if str(s).strip()]
    pool = db.get_pool()
    await pool.execute(
        """INSERT INTO settings (key, value) VALUES ('search_placeholders', $1)
           ON CONFLICT (key) DO UPDATE SET value=$1, updated_at=NOW()""",
        json.dumps(items),
    )
    compat.set_value("_placeholders_cache", items)
    return items


def _whats_new_payload(rows) -> list[dict]:
    return [
        {
            "id": row["id"],
            "content": row["content"],
            "posted_at": row["posted_at"].isoformat(),
        }
        for row in rows
    ]


async def _list_whats_new() -> list[dict]:
    pool = db.get_pool()
    rows = await pool.fetch(
        "SELECT id, content, posted_at FROM whats_new ORDER BY posted_at DESC"
    )
    return _whats_new_payload(rows)


@router.get("/whats-new", tags=["meta"])
async def whats_new():
    """All What's New entries, newest first."""
    return await _list_whats_new()


@router.post(
    "/admin/whats-new", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def create_whats_new(body: WhatsNewCreateRequest):
    """Create a new What's New entry."""
    pool = db.get_pool()
    await pool.execute("INSERT INTO whats_new (content) VALUES ($1)", body.content)
    return await _list_whats_new()


@router.delete(
    "/admin/whats-new/{entry_id}", tags=["admin"], dependencies=[Depends(verify_admin_token)]
)
async def delete_whats_new(entry_id: int):
    """Delete a What's New entry by ID."""
    pool = db.get_pool()
    result = await pool.execute("DELETE FROM whats_new WHERE id = $1", entry_id)
    if result == "DELETE 0":
        raise HTTPException(status_code=404, detail="Entry not found")
    return await _list_whats_new()


@router.get("/health", tags=["meta"])
async def health():
    try:
        await asyncio.wait_for(db.get_pool().fetchval("SELECT 1"), timeout=3.0)
    except Exception:
        raise HTTPException(status_code=503, detail="db unavailable") from None
    return {"status": "ok"}


@router.get("/health/live", tags=["meta"])
async def health_live():
    """Process liveness only — deliberately does not touch the database."""
    return {"status": "ok"}


@router.get("/health/ready", tags=["meta"])
async def health_ready():
    """Readiness: DB connectivity and migrations gate readiness; scheduler and
    blurb worker state are reported as non-fatal operational context."""
    ready, report = await compat.acall(
        "collect_readiness",
        db.get_pool,
        compat.value("get_scheduler_status"),
        worker_status.get_worker_status,
        migrations_dir=compat.value("MIGRATIONS_DIR"),
    )
    return JSONResponse(status_code=200 if ready else 503, content=report)
