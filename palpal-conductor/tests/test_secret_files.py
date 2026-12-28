import logging

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

import auth
import config
import db
import db_migrations
import secret_files
from activities import b2


def _clear_env(monkeypatch, names):
    for name in names:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(f"{name}_FILE", raising=False)


def test_get_secret_prefers_file_over_env_and_strips_trailing_newlines(tmp_path):
    secret_path = tmp_path / "token"
    secret_path.write_text("from-file\n", encoding="utf-8")
    environ = {
        "MY_SECRET": "from-env",
        "MY_SECRET_FILE": str(secret_path),
    }

    assert secret_files.get_secret("MY_SECRET", environ=environ) == "from-file"

    secret_path.write_text("from-crlf\r\n", encoding="utf-8")
    assert secret_files.get_secret("MY_SECRET", environ=environ) == "from-crlf"

    # Backwards compatibility: env fallback when no file is configured.
    assert secret_files.get_secret("MY_SECRET", environ={"MY_SECRET": "env-only"}) == "env-only"
    # Empty *_FILE is treated as unset and falls back to the env value.
    assert (
        secret_files.get_secret(
            "MY_SECRET", environ={"MY_SECRET": "env-only", "MY_SECRET_FILE": ""}
        )
        == "env-only"
    )
    assert secret_files.get_secret("MISSING", default="fallback", environ={}) == "fallback"


def test_get_secret_returns_stripped_value_without_trimming_inner_spaces(tmp_path):
    secret_path = tmp_path / "token"
    secret_path.write_text("  keep leading/trailing spaces  \n", encoding="utf-8")
    value = secret_files.get_secret("SPACED", environ={"SPACED_FILE": str(secret_path)})
    assert value == "  keep leading/trailing spaces  "


@pytest.mark.parametrize(
    "contents",
    ["replace-with-strong-secret\n", "changeme", "example-secret\n", "placeholder"],
)
def test_get_secret_rejects_placeholder_files(tmp_path, contents):
    secret_path = tmp_path / "placeholder"
    secret_path.write_text(contents, encoding="utf-8")

    with pytest.raises(secret_files.SecretFileError, match="SPOT_FILE"):
        secret_files.get_secret("SPOT", environ={"SPOT_FILE": str(secret_path)})


def test_get_secret_rejects_missing_empty_and_unreadable_files(tmp_path):
    with pytest.raises(secret_files.SecretFileError, match="does not exist"):
        secret_files.get_secret(
            "MISSING_FILE_VAR",
            default="should-not-be-used",
            environ={"MISSING_FILE_VAR_FILE": str(tmp_path / "nope")},
        )

    empty = tmp_path / "empty"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(secret_files.SecretFileError, match="empty"):
        secret_files.get_secret("EMPTY", environ={"EMPTY_FILE": str(empty)})

    whitespace = tmp_path / "whitespace"
    whitespace.write_text("\n \r\n", encoding="utf-8")
    with pytest.raises(secret_files.SecretFileError, match="empty"):
        secret_files.get_secret("WS", environ={"WS_FILE": str(whitespace)})

    # A directory path exists but cannot be read as a secret file.
    directory = tmp_path / "dir"
    directory.mkdir()
    with pytest.raises(secret_files.SecretFileError, match="could not be read"):
        secret_files.get_secret("DIR", environ={"DIR_FILE": str(directory)})


def test_require_secret(tmp_path):
    path = tmp_path / "required"
    path.write_text("required-value\n", encoding="utf-8")
    assert secret_files.require_secret("REQ", environ={"REQ_FILE": str(path)}) == "required-value"
    assert secret_files.require_secret("REQ", environ={"REQ": "env-value"}) == "env-value"

    with pytest.raises(secret_files.MissingSecretError, match="REQ"):
        secret_files.require_secret("REQ", environ={})
    with pytest.raises(secret_files.MissingSecretError, match="REQ"):
        secret_files.require_secret("REQ", environ={"REQ": ""})


def _write_file(tmp_path, name, value):
    path = tmp_path / name
    path.write_text(value, encoding="utf-8")
    return path


def test_config_validation_accepts_file_backed_secrets(tmp_path):
    env = {
        "CONDUCTOR_ADMIN_KEY_FILE": str(_write_file(tmp_path, "admin", "a" * 24 + "\n")),
        "BLURB_API_KEY_FILE": str(_write_file(tmp_path, "blurb", "b" * 24 + "\n")),
        "DATABASE_URL_FILE": str(
            _write_file(
                tmp_path,
                "db",
                "postgresql://palpal_app:app-password@postgres:5432/palpal\n",
            )
        ),
        "MIGRATION_DATABASE_URL_FILE": str(
            _write_file(
                tmp_path,
                "mig",
                "postgresql://palpal:owner-password@postgres:5432/palpal\n",
            )
        ),
        "SOURCE_URL_ENCRYPTION_KEY_FILE": str(
            _write_file(
                tmp_path,
                "source-url-key",
                "8f8ca92fdc3ca3e249c03cce9bf0a030afbe071f75906c28d9700afb40b6142d\n",
            )
        ),
        "B2_DISABLED_FILE": str(_write_file(tmp_path, "b2disabled", "true\n")),
        # B2 files are deliberately missing/empty; disabled flag means they are
        # not required and must not be read/validated.
        "B2_KEY_ID_FILE": str(_write_file(tmp_path, "b2key", "")),
    }

    config.validate_startup_config(env)


def test_config_validation_rejects_file_errors_and_placeholders(tmp_path):
    base = {
        "DATABASE_URL_FILE": str(
            _write_file(
                tmp_path,
                "db",
                "postgresql://palpal_app:app-password@postgres:5432/palpal\n",
            )
        ),
        "SOURCE_URL_ENCRYPTION_KEY": "8f8ca92fdc3ca3e249c03cce9bf0a030afbe071f75906c28d9700afb40b6142d",
        "B2_DISABLED": "true",
    }
    with pytest.raises(RuntimeError, match="CONDUCTOR_ADMIN_KEY"):
        config.validate_startup_config(
            {
                **base,
                "CONDUCTOR_ADMIN_KEY_FILE": str(tmp_path / "missing-admin"),
                "BLURB_API_KEY_FILE": str(_write_file(tmp_path, "blurb", "b" * 24)),
            }
        )

    with pytest.raises(RuntimeError, match="BLURB_API_KEY"):
        config.validate_startup_config(
            {
                **base,
                "CONDUCTOR_ADMIN_KEY_FILE": str(_write_file(tmp_path, "admin", "a" * 24)),
                "BLURB_API_KEY_FILE": str(_write_file(tmp_path, "blurb-empty", "")),
            }
        )

    with pytest.raises(RuntimeError, match="BLURB_API_KEY"):
        config.validate_startup_config(
            {
                **base,
                "CONDUCTOR_ADMIN_KEY_FILE": str(_write_file(tmp_path, "admin2", "a" * 24)),
                "BLURB_API_KEY_FILE": str(_write_file(tmp_path, "blurb-short", "short\n")),
            }
        )

    with pytest.raises(RuntimeError, match="BLURB_API_KEY"):
        config.validate_startup_config(
            {
                **base,
                "CONDUCTOR_ADMIN_KEY_FILE": str(_write_file(tmp_path, "admin3", "a" * 24)),
                "BLURB_API_KEY_FILE": str(
                    _write_file(tmp_path, "blurb-placeholder", "replace-with-key\n")
                ),
            }
        )

    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        config.validate_startup_config(
            {
                "CONDUCTOR_ADMIN_KEY": "a" * 24,
                "BLURB_API_KEY": "b" * 24,
                "B2_DISABLED": "true",
                "DATABASE_URL_FILE": str(tmp_path / "missing-db"),
            }
        )

    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        config.validate_startup_config(
            {
                "CONDUCTOR_ADMIN_KEY": "a" * 24,
                "BLURB_API_KEY": "b" * 24,
                "B2_DISABLED": "true",
                "DATABASE_URL_FILE": str(
                    _write_file(
                        tmp_path,
                        "db-placeholder",
                        "postgresql://palpal:replace-with-strong-password@postgres:5432/palpal\n",
                    )
                ),
            }
        )

    with pytest.raises(RuntimeError, match="MIGRATION_DATABASE_URL"):
        config.validate_startup_config(
            {
                **base,
                "CONDUCTOR_ADMIN_KEY": "a" * 24,
                "BLURB_API_KEY": "b" * 24,
                "MIGRATION_DATABASE_URL_FILE": str(tmp_path / "missing-mig"),
            }
        )

    with pytest.raises(RuntimeError, match="B2_KEY_ID"):
        config.validate_startup_config(
            {
                "CONDUCTOR_ADMIN_KEY": "a" * 24,
                "BLURB_API_KEY": "b" * 24,
                "SOURCE_URL_ENCRYPTION_KEY": "8f8ca92fdc3ca3e249c03cce9bf0a030afbe071f75906c28d9700afb40b6142d",
                "DATABASE_URL": "postgresql://palpal:realpassword@postgres:5432/palpal",
                "B2_ENDPOINT_URL": "https://s3.us-west-004.backblazeb2.com",
                "B2_KEY_ID_FILE": str(_write_file(tmp_path, "b2-key", "replace-with-b2-key\n")),
                "B2_APP_KEY": "app-key",
                "B2_BUCKET": "bucket",
            }
        )


async def test_auth_reads_secret_files(monkeypatch, tmp_path):
    _clear_env(monkeypatch, ["CONDUCTOR_ADMIN_KEY", "BLURB_API_KEY"])
    admin_file = _write_file(tmp_path, "admin", "expected-admin-key-from-file\n")
    worker_file = _write_file(tmp_path, "worker", "expected-worker-key-from-file\n")
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY_FILE", str(admin_file))
    monkeypatch.setenv("BLURB_API_KEY_FILE", str(worker_file))

    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer", credentials="expected-admin-key-from-file"
    )
    assert await auth.verify_admin_token(credentials) == "expected-admin-key-from-file"
    assert (
        await auth.verify_worker_key("expected-worker-key-from-file")
        == "expected-worker-key-from-file"
    )

    bad = HTTPAuthorizationCredentials(scheme="Bearer", credentials="wrong")
    with pytest.raises(HTTPException) as exc:
        await auth.verify_admin_token(bad)
    assert exc.value.status_code == 401

    # A configured-but-unreadable secret file fails closed as not configured.
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY_FILE", str(tmp_path / "missing"))
    with pytest.raises(HTTPException) as exc:
        await auth.verify_admin_token(credentials)
    assert exc.value.status_code == 503


async def test_db_reads_dsns_from_secret_files(monkeypatch, tmp_path, caplog):
    _clear_env(monkeypatch, ["DATABASE_URL", "MIGRATION_DATABASE_URL"])
    app_file = _write_file(
        tmp_path,
        "app-dsn",
        "postgresql://palpal_app:apppass@postgres:5432/palpal\n",
    )
    mig_file = _write_file(
        tmp_path,
        "mig-dsn",
        "postgresql://palpal:ownerpass@postgres:5432/palpal\n",
    )
    monkeypatch.setenv("DATABASE_URL_FILE", str(app_file))
    monkeypatch.setenv("MIGRATION_DATABASE_URL_FILE", str(mig_file))

    assert db.get_database_url() == "postgresql://palpal_app:apppass@postgres:5432/palpal"
    assert db.has_explicit_migration_database_url() is True
    assert db.get_migration_database_url() == "postgresql://palpal:ownerpass@postgres:5432/palpal"

    # init_pool consumes the file-backed DSN and exposes it for legacy readers.
    captured = {}

    class FakePool:
        async def close(self):
            captured["closed"] = True

    async def fake_create_pool(**kwargs):
        captured.update(kwargs)
        return FakePool()

    monkeypatch.setattr(db.asyncpg, "create_pool", fake_create_pool)
    monkeypatch.setattr(db, "_pool", None)
    try:
        await db.init_pool()
        assert captured["dsn"] == "postgresql://palpal_app:apppass@postgres:5432/palpal"
        assert db.get_pool() is not None
    finally:
        await db.close_pool()
    assert captured.get("closed") is True

    # Without MIGRATION_DATABASE_URL, fall back to DATABASE_URL with a warning.
    monkeypatch.delenv("MIGRATION_DATABASE_URL_FILE", raising=False)
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    with caplog.at_level(logging.WARNING):
        assert (
            db.get_migration_database_url()
            == "postgresql://palpal_app:apppass@postgres:5432/palpal"
        )
    assert any("MIGRATION_DATABASE_URL" in record.message for record in caplog.records)


async def test_b2_reads_secret_files(monkeypatch, tmp_path):
    _clear_env(
        monkeypatch,
        [
            "B2_ENDPOINT_URL",
            "B2_KEY_ID",
            "B2_APP_KEY",
            "B2_BUCKET",
            "B2_DISABLED",
        ],
    )
    monkeypatch.setenv(
        "B2_ENDPOINT_URL_FILE",
        str(_write_file(tmp_path, "b2-endpoint", "https://s3.us-west-004.backblazeb2.com\n")),
    )
    monkeypatch.setenv("B2_KEY_ID_FILE", str(_write_file(tmp_path, "b2-key", "keyid123\n")))
    monkeypatch.setenv("B2_APP_KEY_FILE", str(_write_file(tmp_path, "b2-app", "appkey456\n")))
    monkeypatch.setenv("B2_BUCKET_FILE", str(_write_file(tmp_path, "b2-bucket", "mybucket\n")))
    monkeypatch.setattr(b2, "_warned_disabled", False)

    assert b2._enabled() is True
    assert b2._bucket() == "mybucket"

    class FakeResponse:
        status = 200

        def read(self):
            return b""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    requests = []

    def fake_urlopen(request, timeout=None):
        requests.append(request)
        return FakeResponse()

    monkeypatch.setattr(b2, "urlopen", fake_urlopen)
    status, body = b2._http_request("PUT", "transcripts/ep.json", body=b"{}")
    assert (status, body) == (200, b"")
    assert requests and requests[0].full_url.startswith(
        "https://s3.us-west-004.backblazeb2.com/mybucket/transcripts/ep.json"
    )
    assert "Credential=keyid123/" in requests[0].headers["Authorization"]

    monkeypatch.setenv("B2_DISABLED_FILE", str(_write_file(tmp_path, "b2-off", "true\n")))
    assert b2._enabled() is False


async def test_b2_reports_placeholder_and_missing_secret_files(monkeypatch, tmp_path):
    _clear_env(
        monkeypatch,
        ["B2_ENDPOINT_URL", "B2_KEY_ID", "B2_APP_KEY", "B2_BUCKET", "B2_DISABLED"],
    )
    monkeypatch.setenv(
        "B2_ENDPOINT_URL_FILE", str(_write_file(tmp_path, "e", "https://example-b2\n"))
    )
    monkeypatch.setenv("B2_KEY_ID_FILE", str(_write_file(tmp_path, "k", "keyid\n")))
    monkeypatch.setenv("B2_APP_KEY_FILE", str(tmp_path / "missing"))
    monkeypatch.setenv("B2_BUCKET_FILE", str(_write_file(tmp_path, "b", "bucket\n")))
    with pytest.raises(RuntimeError, match="B2_APP_KEY_FILE"):
        b2._enabled()


class _FakeMigrationConn:
    def __init__(self):
        self.execute_calls = []
        self.fetch_calls = []
        self.closed = False
        self.terminated = False

    async def execute(self, sql, *args):
        self.execute_calls.append((sql, args))
        if "pg_advisory_unlock" in sql:
            return True
        return "OK"

    async def fetch(self, sql, *args):
        self.fetch_calls.append((sql, args))
        return []

    async def fetchval(self, sql, *args):
        return None

    def transaction(self):
        conn = self

        class _Tx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *args):
                return False

        return _Tx()

    async def close(self):
        self.closed = True

    def terminate(self):
        self.terminated = True


async def test_migrations_use_dedicated_connection_from_migration_file(monkeypatch, tmp_path):
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    (migrations_dir / "001_test.sql").write_text("SELECT 1;", encoding="utf-8")
    monkeypatch.setattr(db_migrations, "MIGRATIONS_DIR", migrations_dir)

    conn = _FakeMigrationConn()
    connected = []

    async def fake_connect(dsn):
        connected.append(dsn)
        return conn

    monkeypatch.setattr(db_migrations, "_connect_migration_connection", fake_connect)
    monkeypatch.setattr(
        db,
        "get_pool",
        lambda: (_ for _ in ()).throw(AssertionError("runtime pool must not be used")),
    )
    monkeypatch.setenv(
        "MIGRATION_DATABASE_URL_FILE",
        str(
            _write_file(
                tmp_path,
                "migration-dsn",
                "postgresql://palpal:owner@postgres:5432/palpal\n",
            )
        ),
    )
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)

    await db_migrations.run_migrations()

    assert connected == ["postgresql://palpal:owner@postgres:5432/palpal"]
    assert conn.closed is True
    assert any("pg_advisory_lock" in sql for sql, _ in conn.execute_calls)
    assert any("pg_advisory_unlock" in sql for sql, _ in conn.execute_calls)
    assert any("INSERT INTO schema_migrations" in sql for sql, _ in conn.execute_calls)


async def test_dedicated_migration_connection_closes_when_lock_fails(monkeypatch, tmp_path):
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    (migrations_dir / "001_test.sql").write_text("SELECT 1;", encoding="utf-8")
    monkeypatch.setattr(db_migrations, "MIGRATIONS_DIR", migrations_dir)

    conn = _FakeMigrationConn()

    async def fail_lock(sql, *args):
        raise RuntimeError("lock failed")

    conn.execute = fail_lock  # type: ignore[method-assign]

    async def fake_connect(dsn):
        return conn

    monkeypatch.setattr(db_migrations, "_connect_migration_connection", fake_connect)
    monkeypatch.setenv("MIGRATION_DATABASE_URL", "postgresql://palpal:owner@postgres:5432/palpal")
    monkeypatch.delenv("MIGRATION_DATABASE_URL_FILE", raising=False)

    with pytest.raises(RuntimeError, match="lock failed"):
        await db_migrations.run_migrations()

    assert conn.closed is True
