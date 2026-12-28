"""
Pipeline auto-progression settings.

Settings are stored in the `settings` table and cached in memory.
The cache is invalidated whenever a value is written. Missing/default lookups
are cached as well (the key sets are fixed, so the caches stay bounded) and
callers' per-call defaults are applied without re-querying the database.
"""

import contextlib
import logging
from typing import Any

import db

logger = logging.getLogger(__name__)

KNOWN_KEYS = {
    "auto_discover",
    "auto_download",
    "analytics_enabled",
    "analytics_store_queries",
}
KNOWN_INT_KEYS = {
    "min_episode_duration_seconds",
    "chunk_target_words",
    "job_history_retention_days",
    "analytics_query_retention_days",
    "analytics_aggregate_retention_days",
}
KNOWN_STRING_KEYS = {"discovery_schedule"}

_MISSING = object()

_cache: dict[str, bool] | None = None
_int_cache: dict[str, Any] | None = None
_string_cache: dict[str, Any] | None = None


async def _load_bool_cache() -> dict[str, bool]:
    global _cache
    if _cache is None:
        pool = db.get_pool()
        rows = await pool.fetch(
            "SELECT key, value FROM settings WHERE key = ANY($1)", list(KNOWN_KEYS)
        )
        cache = {row["key"]: row["value"].lower() == "true" for row in rows}
        # Default to True for any key not yet in DB.
        for key in KNOWN_KEYS:
            cache.setdefault(key, True)
        _cache = cache
    return _cache


async def get_all() -> dict[str, Any]:
    result: dict[str, Any] = dict(await _load_bool_cache())

    for key in KNOWN_INT_KEYS:
        result[key] = await get_int(key, default=0)

    for key in KNOWN_STRING_KEYS:
        result[key] = await get_string(key)

    return result


async def get(key: str, default: bool = True) -> bool:
    cache = await _load_bool_cache()
    return cache.get(key, default)


async def set(key: str, value: bool) -> None:
    global _cache
    if key not in KNOWN_KEYS:
        raise ValueError(f"Unknown setting: {key}")
    pool = db.get_pool()
    await pool.execute(
        """INSERT INTO settings (key, value) VALUES ($2, $1)
           ON CONFLICT (key) DO UPDATE SET value=$1, updated_at=NOW()""",
        str(value).lower(),
        key,
    )
    if _cache is not None:
        _cache[key] = value
    logger.info("Pipeline setting %s = %s", key, value)


async def get_int(key: str, default: int = 0) -> int:
    global _int_cache
    if key not in KNOWN_INT_KEYS:
        raise ValueError(f"Unknown int setting: {key}")
    if _int_cache is None or key not in _int_cache:
        pool = db.get_pool()
        rows = await pool.fetch(
            "SELECT key, value FROM settings WHERE key = ANY($1)", list(KNOWN_INT_KEYS)
        )
        cache: dict[str, Any] = dict.fromkeys(KNOWN_INT_KEYS, _MISSING)
        for row in rows:
            with contextlib.suppress(ValueError, TypeError):
                cache[row["key"]] = int(row["value"])
        _int_cache = cache
    value = _int_cache.get(key, _MISSING)
    return default if value is _MISSING else value


async def set_int(key: str, value: int) -> None:
    global _int_cache
    if key not in KNOWN_INT_KEYS:
        raise ValueError(f"Unknown int setting: {key}")
    pool = db.get_pool()
    await pool.execute(
        """INSERT INTO settings (key, value) VALUES ($2, $1)
           ON CONFLICT (key) DO UPDATE SET value=$1, updated_at=NOW()""",
        str(value),
        key,
    )
    _int_cache = None
    logger.info("Pipeline setting %s = %s", key, value)


async def get_string(key: str, default: str = "") -> str:
    global _string_cache
    if key not in KNOWN_STRING_KEYS:
        raise ValueError(f"Unknown string setting: {key}")
    if _string_cache is None or key not in _string_cache:
        pool = db.get_pool()
        rows = await pool.fetch(
            "SELECT key, value FROM settings WHERE key = ANY($1)", list(KNOWN_STRING_KEYS)
        )
        cache: dict[str, Any] = dict.fromkeys(KNOWN_STRING_KEYS, _MISSING)
        for row in rows:
            cache[row["key"]] = row["value"] or ""
        _string_cache = cache
    value = _string_cache.get(key, _MISSING)
    return default if value is _MISSING else value


async def set_string(key: str, value: str) -> None:
    global _string_cache
    if key not in KNOWN_STRING_KEYS:
        raise ValueError(f"Unknown string setting: {key}")
    pool = db.get_pool()
    await pool.execute(
        """INSERT INTO settings (key, value) VALUES ($2, $1)
           ON CONFLICT (key) DO UPDATE SET value=$1, updated_at=NOW()""",
        value,
        key,
    )
    _string_cache = None
    logger.info("Pipeline setting %s updated", key)
