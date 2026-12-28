"""Integration test for separate owner vs least-privilege app DB roles.

Opt-in: skipped unless both TEST_DATABASE_URL (owner/migration role) and
TEST_APP_DATABASE_URL (runtime app role) point at disposable ``*_test`` /
``test_*`` databases. Provision the app role/grants first (for example via
scripts/init-db-roles.sh against the test DB or the fresh-volume init script).
"""

import os
from urllib.parse import unquote, urlparse

import asyncpg
import pytest

import db_migrations

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
TEST_APP_DATABASE_URL = os.environ.get("TEST_APP_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not (TEST_DATABASE_URL and TEST_APP_DATABASE_URL),
    reason=(
        "TEST_DATABASE_URL and TEST_APP_DATABASE_URL are required for DB role integration tests"
    ),
)


def _validate_test_dsn(dsn: str, env_name: str) -> str:
    parsed = urlparse(dsn)
    db_name = parsed.path.lstrip("/").split("/", 1)[0]
    is_test_name = db_name == "test" or db_name.endswith("_test") or db_name.startswith("test_")
    if (
        not db_name
        or db_name in {"palpal", "postgres", "template0", "template1"}
        or not is_test_name
    ):
        raise RuntimeError(
            f"Refusing to run DB role tests against database {db_name!r} via "
            f"{env_name}: point it at a disposable test database named '*_test' "
            "or 'test_*' (e.g. palpal_test)."
        )
    return dsn


@pytest.mark.asyncio
async def test_app_role_can_dml_but_cannot_run_ddl(monkeypatch):
    assert TEST_DATABASE_URL is not None
    owner_dsn = _validate_test_dsn(TEST_DATABASE_URL, "TEST_DATABASE_URL")
    assert TEST_APP_DATABASE_URL
    app_dsn = _validate_test_dsn(TEST_APP_DATABASE_URL, "TEST_APP_DATABASE_URL")

    # Run migrations as the owner role so the public schema/tables exist.
    # Tell the migration runner which app role to harden (matches the test DSN).
    app_user = unquote(urlparse(app_dsn).username or "")
    assert app_user
    monkeypatch.delenv("MIGRATION_DATABASE_URL_FILE", raising=False)
    monkeypatch.setenv("MIGRATION_DATABASE_URL", owner_dsn)
    monkeypatch.setenv("PALPAL_APP_USER", app_user)
    await db_migrations.run_migrations()

    conn = await asyncpg.connect(app_dsn)
    owner_conn = await asyncpg.connect(owner_dsn)
    test_audit_id = None
    try:
        key = "__role_privilege_test__"
        await conn.execute("DELETE FROM settings WHERE key = $1", key)
        await conn.execute("INSERT INTO settings (key, value) VALUES ($1, $2)", key, "one")
        await conn.execute("UPDATE settings SET value = $2 WHERE key = $1", key, "two")
        assert await conn.fetchval("SELECT value FROM settings WHERE key = $1", key) == "two"
        await conn.execute("DELETE FROM settings WHERE key = $1", key)

        # schema_migrations is read-only (SELECT only) for the runtime app role.
        assert await conn.fetchval("SELECT COUNT(*) FROM schema_migrations") >= 0
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute(
                "INSERT INTO schema_migrations (name, checksum) VALUES ($1, $2)",
                "__role_test__",
                "x",
            )
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute(
                "UPDATE schema_migrations SET checksum = 'x' WHERE name = '__nope__'"
            )
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute("DELETE FROM schema_migrations WHERE name = '__nope__'")
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute("TRUNCATE TABLE schema_migrations")

        # admin_audit allows append/read/update (undone_at) but not delete/truncate.
        assert await conn.fetchval("SELECT COUNT(*) FROM admin_audit") >= 0
        test_audit_id = await conn.fetchval(
            """
            INSERT INTO admin_audit (action, target_type, target_id, detail)
            VALUES ('__role_privilege_test__', 'test', 'x', '{}'::jsonb)
            RETURNING id
            """
        )
        await conn.execute(
            "UPDATE admin_audit SET undone_at = NOW() WHERE id = $1",
            test_audit_id,
        )
        assert await conn.fetchval(
            "SELECT undone_at IS NOT NULL FROM admin_audit WHERE id = $1",
            test_audit_id,
        )
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute("DELETE FROM admin_audit WHERE id = $1", test_audit_id)
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute("TRUNCATE TABLE admin_audit")

        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await conn.execute("CREATE TABLE public.__role_test_denied (id int)")
    finally:
        if test_audit_id is not None:
            await owner_conn.execute("DELETE FROM admin_audit WHERE id = $1", test_audit_id)
        await owner_conn.close()
        await conn.close()
