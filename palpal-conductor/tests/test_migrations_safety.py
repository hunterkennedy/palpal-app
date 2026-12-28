import asyncio
import hashlib
from contextlib import asynccontextmanager

import pytest

import db_migrations


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class FakeMigrationConn:
    """Asyncpg-like connection that records migration runner operations."""

    def __init__(self, applied_rows=None, cancel_marker=None):
        self.applied_rows = list(applied_rows or [])
        self.cancel_marker = cancel_marker
        self.execute_calls = []
        self.fetch_calls = []
        self.lock_calls = []
        self.unlock_calls = []
        self.terminated = False

    async def execute(self, sql, *args):
        self.execute_calls.append((sql, args))
        if "pg_advisory_lock" in sql:
            self.lock_calls.append(args)
            return "SELECT 1"
        if "pg_advisory_unlock" in sql:
            self.unlock_calls.append(args)
            return True
        if self.cancel_marker and self.cancel_marker in sql:
            raise asyncio.CancelledError()
        return "OK"

    async def fetch(self, sql, *args):
        self.fetch_calls.append((sql, args))
        if "FROM schema_migrations" in sql:
            return [dict(row) for row in self.applied_rows]
        return []

    @asynccontextmanager
    async def transaction(self):
        yield

    def terminate(self):
        self.terminated = True


class FakeMigrationPool:
    def __init__(self, conn):
        self.conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self.conn


def _setup(monkeypatch, tmp_path, sql_files, conn):
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    for name, content in sql_files.items():
        (migrations_dir / name).write_text(content, encoding="utf-8")
    monkeypatch.setattr(db_migrations, "MIGRATIONS_DIR", migrations_dir)
    monkeypatch.setattr(db_migrations.db, "get_pool", lambda: FakeMigrationPool(conn))
    return migrations_dir


def _insert_calls(conn):
    return [
        (sql, args)
        for sql, args in conn.execute_calls
        if "INSERT INTO schema_migrations" in sql
    ]


def _backfill_calls(conn):
    return [
        (sql, args)
        for sql, args in conn.execute_calls
        if "UPDATE schema_migrations SET checksum" in sql
    ]


def _applied_sql_calls(conn):
    # Migration bodies do not look like runner control statements.
    control_fragments = (
        "pg_advisory_lock",
        "pg_advisory_unlock",
        "CREATE TABLE IF NOT EXISTS schema_migrations",
        "ALTER TABLE schema_migrations",
        "INSERT INTO schema_migrations",
        "UPDATE schema_migrations SET checksum",
    )
    return [
        (sql, args)
        for sql, args in conn.execute_calls
        if not any(fragment in sql for fragment in control_fragments)
    ]


@pytest.mark.asyncio
async def test_advisory_lock_is_acquired_and_released_with_fixed_key(monkeypatch, tmp_path):
    conn = FakeMigrationConn()
    _setup(monkeypatch, tmp_path, {"001_init.sql": "SELECT 1;"}, conn)

    await db_migrations.run_migrations()

    assert conn.lock_calls == [(db_migrations.MIGRATION_LOCK_KEY,)]
    assert conn.unlock_calls == [(db_migrations.MIGRATION_LOCK_KEY,)]
    assert isinstance(db_migrations.MIGRATION_LOCK_KEY, int)
    # Lock must be acquired before any migration work, unlock after it.
    lock_index = next(
        i for i, (sql, _) in enumerate(conn.execute_calls) if "pg_advisory_lock" in sql
    )
    unlock_index = next(
        i for i, (sql, _) in enumerate(conn.execute_calls) if "pg_advisory_unlock" in sql
    )
    assert lock_index == 0
    assert unlock_index == len(conn.execute_calls) - 1


@pytest.mark.asyncio
async def test_new_migration_is_applied_and_checksum_recorded(monkeypatch, tmp_path):
    sql = "CREATE TABLE IF NOT EXISTS widgets (id INT);"
    conn = FakeMigrationConn()
    _setup(monkeypatch, tmp_path, {"001_widgets.sql": sql}, conn)

    await db_migrations.run_migrations()

    assert _applied_sql_calls(conn) == [(sql, ())]
    assert _insert_calls(conn) == [
        ("INSERT INTO schema_migrations (name, checksum) VALUES ($1, $2)",
         ("001_widgets.sql", _sha256(sql)))
    ]


@pytest.mark.asyncio
async def test_unchanged_applied_migrations_pass_without_reapplying(monkeypatch, tmp_path):
    sql = "SELECT 1;"
    conn = FakeMigrationConn(
        applied_rows=[{"name": "001_init.sql", "checksum": _sha256(sql)}]
    )
    _setup(monkeypatch, tmp_path, {"001_init.sql": sql}, conn)

    await db_migrations.run_migrations()

    assert _applied_sql_calls(conn) == []
    assert _insert_calls(conn) == []
    assert _backfill_calls(conn) == []
    assert conn.unlock_calls == [(db_migrations.MIGRATION_LOCK_KEY,)]


@pytest.mark.asyncio
async def test_legacy_applied_migration_without_checksum_is_backfilled(monkeypatch, tmp_path):
    sql = "SELECT 1;"
    conn = FakeMigrationConn(
        applied_rows=[{"name": "001_init.sql", "checksum": None}]
    )
    _setup(monkeypatch, tmp_path, {"001_init.sql": sql}, conn)

    await db_migrations.run_migrations()

    assert _applied_sql_calls(conn) == []
    assert _insert_calls(conn) == []
    assert _backfill_calls(conn) == [
        ("UPDATE schema_migrations SET checksum = $1 WHERE name = $2",
         (_sha256(sql), "001_init.sql"))
    ]


@pytest.mark.asyncio
async def test_modified_applied_migration_refuses_to_start(monkeypatch, tmp_path):
    original = "DROP TABLE old_thing;"
    modified = "DROP TABLE something_else;"
    conn = FakeMigrationConn(
        applied_rows=[{"name": "001_drop.sql", "checksum": _sha256(original)}]
    )
    _setup(monkeypatch, tmp_path, {"001_drop.sql": modified}, conn)

    with pytest.raises(db_migrations.MigrationChecksumMismatchError) as exc_info:
        await db_migrations.run_migrations()

    message = str(exc_info.value)
    assert "001_drop.sql" in message
    assert "modified since it was applied" in message
    assert _sha256(original) in message
    assert _sha256(modified) in message
    assert _applied_sql_calls(conn) == []
    assert _insert_calls(conn) == []
    assert conn.unlock_calls == [(db_migrations.MIGRATION_LOCK_KEY,)]


@pytest.mark.asyncio
async def test_lock_released_when_migration_raises(monkeypatch, tmp_path):
    conn = FakeMigrationConn()
    _setup(monkeypatch, tmp_path, {"001_bad.sql": "SELECT broken_syntax;"}, conn)
    original_execute = conn.execute

    async def failing_execute(sql, *args):
        if sql == "SELECT broken_syntax;":
            await original_execute(sql, *args)
            raise RuntimeError("syntax error")
        return await original_execute(sql, *args)

    monkeypatch.setattr(conn, "execute", failing_execute)

    with pytest.raises(RuntimeError, match="syntax error"):
        await db_migrations.run_migrations()

    assert conn.unlock_calls == [(db_migrations.MIGRATION_LOCK_KEY,)]


@pytest.mark.asyncio
async def test_lock_released_when_migration_is_cancelled(monkeypatch, tmp_path):
    conn = FakeMigrationConn(cancel_marker="CANCEL_ME")
    _setup(monkeypatch, tmp_path, {"001_cancel.sql": "-- CANCEL_ME\nSELECT 1;"}, conn)

    with pytest.raises(asyncio.CancelledError):
        await db_migrations.run_migrations()

    assert conn.unlock_calls == [(db_migrations.MIGRATION_LOCK_KEY,)]
    assert not conn.terminated


@pytest.mark.asyncio
async def test_connection_terminated_if_unlock_fails(monkeypatch, tmp_path):
    conn = FakeMigrationConn()
    _setup(monkeypatch, tmp_path, {"001_init.sql": "SELECT 1;"}, conn)
    original_execute = conn.execute

    async def failing_unlock(sql, *args):
        if "pg_advisory_unlock" in sql:
            conn.unlock_calls.append(args)
            raise ConnectionError("connection lost")
        return await original_execute(sql, *args)

    monkeypatch.setattr(conn, "execute", failing_unlock)

    await db_migrations.run_migrations()

    assert conn.unlock_calls == [(db_migrations.MIGRATION_LOCK_KEY,)]
    assert conn.terminated
