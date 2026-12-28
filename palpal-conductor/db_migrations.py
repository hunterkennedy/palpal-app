"""
Automatic SQL migration runner.

On startup, scans palpal-conductor/migrations/*.sql in alphabetical order,
checks which files have already been recorded in the schema_migrations table,
and applies any that are pending — in order, inside a transaction.

All migration files should be written idempotently (IF NOT EXISTS, IF EXISTS,
DROP ... IF EXISTS, etc.) so that partial failures can be safely retried by
just restarting the conductor.

Safety:
* The whole run is serialised with a PostgreSQL session advisory lock so two
  conductor instances starting at the same time cannot race each other.
* Each migration's SHA-256 checksum is stored when applied. Already-applied
  migrations are verified on every startup: if a file changed after it was
  applied, startup is refused with a clear error. Legacy rows recorded before
  checksums existed are backfilled if their current file is unchanged.
* When MIGRATION_DATABASE_URL is configured (recommended, owner role with DDL
  privileges), migrations use a dedicated short-lived connection from that DSN
  instead of the runtime pool so the app role can remain least-privilege.
"""

import asyncio
import hashlib
import logging
from pathlib import Path

import asyncpg

import db

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / "migrations"

# Deterministic Postgres advisory lock key ("PALPAL" + 1), shared by all
# conductor instances so concurrent startups serialise their migration run.
MIGRATION_LOCK_KEY = 0x50414C50414C0001


class MigrationChecksumMismatchError(RuntimeError):
    """Raised when an applied migration file has changed on disk."""


def _checksum_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def _connect_migration_connection(dsn: str):
    """Open the dedicated migration connection (monkeypatchable in tests)."""
    return await asyncpg.connect(dsn=dsn)


async def _close_migration_connection(conn) -> None:
    close = getattr(conn, "close", None)
    if not callable(close):
        return
    try:
        await asyncio.shield(close())
    except asyncio.CancelledError:
        _terminate_connection(conn)
        raise
    except Exception:
        logger.exception("Failed to close migration connection")
        _terminate_connection(conn)


async def run_migrations() -> None:
    if db.has_explicit_migration_database_url():
        dsn = db.get_migration_database_url()
        logger.info("Migrations: using dedicated MIGRATION_DATABASE_URL connection")
        conn = await _connect_migration_connection(dsn)
        try:
            await _run_migrations_on_connection(conn)
        finally:
            await _close_migration_connection(conn)
        return

    logger.warning(
        "MIGRATION_DATABASE_URL is not configured; falling back to DATABASE_URL "
        "for migrations (use a separate owner-role DSN so the runtime role can "
        "lack DDL privileges)"
    )
    pool = db.get_pool()
    async with pool.acquire() as conn:
        await _run_migrations_on_connection(conn)


async def _run_migrations_on_connection(conn) -> None:
    await conn.execute("SELECT pg_advisory_lock($1)", MIGRATION_LOCK_KEY)
    try:
        await _run_migrations_locked(conn)
    finally:
        try:
            await asyncio.shield(conn.execute("SELECT pg_advisory_unlock($1)", MIGRATION_LOCK_KEY))
        except asyncio.CancelledError:
            # If we were cancelled while waiting to unlock, make sure the
            # server-side session lock cannot outlive this connection.
            _terminate_connection(conn)
            raise
        except Exception:
            logger.exception("Failed to release migration advisory lock; discarding connection")
            _terminate_connection(conn)


def _terminate_connection(conn) -> None:
    """Drop a connection whose session-level advisory lock may still be held."""
    terminate = getattr(conn, "terminate", None)
    if callable(terminate):
        try:
            terminate()
        except Exception:
            logger.exception("Failed to terminate migration connection")


async def _run_migrations_locked(conn) -> None:
    # Ensure the tracking table (and checksum column for pre-existing DBs)
    # exists. Safe to run every time; bootstrap lives here rather than in a
    # numbered migration because the runner must read checksums before it can
    # decide which numbered migrations are pending.
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            name       TEXT        PRIMARY KEY,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            checksum   TEXT
        )
    """)
    await conn.execute("""
        ALTER TABLE schema_migrations
            ADD COLUMN IF NOT EXISTS checksum TEXT
    """)

    migration_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if not migration_files:
        logger.info("Migrations: no files found in %s", MIGRATIONS_DIR)
        return

    # Read each file once: the checksum and the SQL executed must match.
    current = {}
    for migration_file in migration_files:
        data = migration_file.read_bytes()
        current[migration_file.name] = (
            _checksum_bytes(data),
            data.decode("utf-8"),
        )

    rows = await conn.fetch("SELECT name, checksum FROM schema_migrations")
    applied = {row["name"]: row["checksum"] for row in rows}

    for name, recorded_checksum in applied.items():
        if name not in current:
            logger.warning(
                "Migrations: applied migration %s is no longer present on disk",
                name,
            )
            continue
        actual_checksum = current[name][0]
        if recorded_checksum is None:
            logger.info("Migrations: backfilling checksum for %s", name)
            await conn.execute(
                "UPDATE schema_migrations SET checksum = $1 WHERE name = $2",
                actual_checksum,
                name,
            )
        elif recorded_checksum != actual_checksum:
            raise MigrationChecksumMismatchError(
                f"Migration {name} has been modified since it was applied "
                f"(recorded SHA-256 {recorded_checksum}, "
                f"current SHA-256 {actual_checksum}). "
                "Refusing to run migrations; restore the original file or add "
                "a new migration instead."
            )

    pending = [f for f in migration_files if f.name not in applied]

    if not pending:
        logger.info("Migrations: all %d up to date", len(migration_files))
        return

    logger.info("Migrations: %d pending — %s", len(pending), [f.name for f in pending])

    for migration_file in pending:
        name = migration_file.name
        checksum, sql = current[name]
        logger.info("Applying migration: %s", name)
        try:
            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute(
                    "INSERT INTO schema_migrations (name, checksum) VALUES ($1, $2)",
                    name,
                    checksum,
                )
            logger.info("Migration applied:  %s", name)
        except Exception as exc:
            logger.error("Migration FAILED:   %s — %s", name, exc)
            raise
