import json
import logging
import os

import asyncpg

import secret_files

logger = logging.getLogger(__name__)

_pool: asyncpg.Pool | None = None


async def _init_conn(conn: asyncpg.Connection) -> None:
    """Register JSON/JSONB codecs so columns come back as Python dicts."""
    await conn.set_type_codec(
        "jsonb",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
        format="text",
    )
    await conn.set_type_codec(
        "json",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
        format="text",
    )


def get_database_url() -> str:
    """Runtime DSN (least-privilege app role), preferring DATABASE_URL_FILE."""
    return secret_files.require_secret("DATABASE_URL")


def has_explicit_migration_database_url(environ: dict[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return bool(
        (env.get("MIGRATION_DATABASE_URL") or "").strip()
        or (env.get("MIGRATION_DATABASE_URL_FILE") or "").strip()
    )


def get_migration_database_url() -> str:
    """Migration DSN (owner role), falling back to DATABASE_URL for compatibility."""
    if has_explicit_migration_database_url():
        return secret_files.require_secret("MIGRATION_DATABASE_URL")
    logger.warning(
        "MIGRATION_DATABASE_URL is not configured; falling back to DATABASE_URL "
        "for migrations (use a separate owner-role DSN so the runtime role can "
        "lack DDL privileges)"
    )
    return get_database_url()


async def init_pool() -> None:
    global _pool
    dsn = get_database_url()
    _pool = await asyncpg.create_pool(
        dsn=dsn,
        min_size=int(os.environ.get("DB_POOL_MIN", 4)),
        max_size=int(os.environ.get("DB_POOL_MAX", 20)),
        init=_init_conn,
        command_timeout=int(os.environ.get("DB_COMMAND_TIMEOUT", "30")),
        timeout=int(os.environ.get("DB_CONNECT_TIMEOUT", "10")),
        max_inactive_connection_lifetime=300,  # recycle idle connections every 5 min
    )


async def close_pool() -> None:
    global _pool
    if _pool:
        await _pool.close()
        _pool = None


def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("DB pool not initialised")
    return _pool
