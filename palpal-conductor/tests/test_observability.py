import io
import json
import logging
import sys
import uuid
from datetime import UTC, datetime

import httpx
import pytest

import main
import observability as obs


def make_client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app),
        base_url="http://test",
    )


def make_migrations(tmp_path, names):
    for name in names:
        (tmp_path / name).write_text("SELECT 1;\n")
    return tmp_path


class ReadyFakePool:
    def __init__(
        self,
        *,
        applied_migrations=(),
        fetchval_error=None,
        fetch_error=None,
        fetchval_delay=0.0,
    ):
        self.applied_migrations = list(applied_migrations)
        self.fetchval_error = fetchval_error
        self.fetch_error = fetch_error
        self.fetchval_delay = fetchval_delay
        self.fetchval_calls = []
        self.fetch_calls = []

    async def fetchval(self, sql, *args):
        self.fetchval_calls.append((sql, args))
        if self.fetchval_delay:
            import asyncio

            await asyncio.sleep(self.fetchval_delay)
        if self.fetchval_error:
            raise self.fetchval_error
        return 1

    async def fetch(self, sql, *args):
        self.fetch_calls.append((sql, args))
        if self.fetch_error:
            raise self.fetch_error
        return [{"name": name} for name in self.applied_migrations]


# --------------------------------------------------------------------------- #
# Structured logging                                                          #
# --------------------------------------------------------------------------- #


def test_json_formatter_emits_structured_safe_fields():
    record = logging.LogRecord(
        "conductor.test",
        logging.INFO,
        __file__,
        1,
        "job %s finished",
        ("abc-123",),
        None,
    )
    record.request_id = "req-42"
    record.job_id = "abc-123"
    record.count = object()  # non-JSON-serializable extra
    record.token = "super-secret-token"  # sensitive extra dropped
    record.query = "private search"  # sensitive extra dropped

    output = obs.JsonFormatter().format(record)
    data = json.loads(output)

    assert data["level"] == "INFO"
    assert data["logger"] == "conductor.test"
    assert data["message"] == "job abc-123 finished"
    assert data["request_id"] == "req-42"
    assert data["job_id"] == "abc-123"
    assert data["timestamp"].endswith("Z")
    assert "token" not in data
    assert "query" not in data
    assert "super-secret-token" not in output
    assert "private search" not in output
    assert isinstance(data["count"], str)


def test_json_formatter_is_robust_to_unserializable_args_and_exceptions():
    class BadValue:
        def __str__(self):
            raise ValueError("no string for you")

        def __repr__(self):
            raise ValueError("no repr for you")

    try:
        _ = 1 / 0
    except ZeroDivisionError:
        exc_info = sys.exc_info()

    record = logging.LogRecord(
        "conductor.test",
        logging.ERROR,
        __file__,
        1,
        "failed with %s",
        (BadValue(),),
        exc_info,
    )
    output = obs.JsonFormatter().format(record)
    data = json.loads(output)

    assert data["level"] == "ERROR"
    assert data["message"] == "<unformattable log message>"
    assert "ZeroDivisionError" in data["exception"]


def test_json_access_formatter_drops_client_ip_and_query_string():
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("203.0.113.9:43210", "GET", "/search?q=private+query", "1.1", 200),
        None,
    )
    record.request_id = "req-access"

    output = obs.JsonFormatter(access=True).format(record)
    data = json.loads(output)

    assert "203.0.113.9" not in output
    assert "private+query" not in output
    assert data["method"] == "GET"
    assert data["path"] == "/search"
    assert data["status_code"] == 200
    assert data["http_version"] == "1.1"
    assert data["request_id"] == "req-access"


def test_request_id_filter_uses_context_when_not_set(monkeypatch):
    monkeypatch.setattr(obs, "get_request_id", lambda: "ctx-request-id")
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "hello", (), None)
    assert obs.RequestIdFilter().filter(record) is True
    assert getattr(record, "request_id", None) == "ctx-request-id"


def test_configure_logging_configures_json_root_handler(monkeypatch):
    root = logging.getLogger()
    old_handlers = list(root.handlers)
    old_level = root.level
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root.handlers[:] = [handler]
    try:
        monkeypatch.setenv("LOG_FORMAT", "json")
        obs.configure_logging()
        test_logger = logging.getLogger("observability-configure-test")
        test_logger.setLevel(logging.INFO)
        test_logger.info("structured hello", extra={"request_id": "req-log"})

        lines = [line for line in stream.getvalue().splitlines() if line.strip()]
        assert len(lines) == 1
        data = json.loads(lines[0])
        assert data["message"] == "structured hello"
        assert data["level"] == "INFO"
        assert data["logger"] == "observability-configure-test"
        assert data["request_id"] == "req-log"
        assert isinstance(handler.formatter, obs.JsonFormatter)
    finally:
        root.handlers[:] = old_handlers
        root.setLevel(old_level)
        handler.close()


def test_log_format_env_selection(monkeypatch):
    monkeypatch.delenv("LOG_FORMAT", raising=False)
    assert obs.get_log_format() == "json"
    monkeypatch.setenv("LOG_FORMAT", "text")
    assert obs.get_log_format() == "text"
    monkeypatch.setenv("LOG_FORMAT", "json")
    assert obs.get_log_format() == "json"


# --------------------------------------------------------------------------- #
# Request ID middleware                                                       #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_request_id_middleware_generates_and_returns_header(monkeypatch):
    def no_db():
        raise AssertionError("liveness must not touch db")

    monkeypatch.setattr(main.db, "get_pool", no_db)

    async with make_client() as client:
        first = await client.get("/health/live")
        second = await client.get("/health/live")

    assert first.status_code == 200
    assert first.json() == {"status": "ok"}
    id1 = first.headers.get("x-request-id")
    id2 = second.headers.get("x-request-id")
    assert id1 and id2
    # Generated IDs are valid UUIDs and unique per request.
    assert str(uuid.UUID(id1)) == id1
    assert str(uuid.UUID(id2)) == id2
    assert id1 != id2


@pytest.mark.asyncio
async def test_request_id_middleware_honors_safe_header_and_rejects_unsafe(monkeypatch):
    monkeypatch.setattr(main.db, "get_pool", lambda: (_ for _ in ()).throw(AssertionError()))

    async with make_client() as client:
        safe = await client.get("/health/live", headers={"X-Request-ID": "req-safe_123.abc"})
        unsafe = await client.get("/health/live", headers={"X-Request-ID": "bad id with spaces"})
        too_long = await client.get("/health/live", headers={"X-Request-ID": "a" * 200})

    assert safe.headers["x-request-id"] == "req-safe_123.abc"
    assert unsafe.headers["x-request-id"] != "bad id with spaces"
    assert str(uuid.UUID(unsafe.headers["x-request-id"])) == unsafe.headers["x-request-id"]
    assert too_long.headers["x-request-id"] != "a" * 200
    assert str(uuid.UUID(too_long.headers["x-request-id"])) == too_long.headers["x-request-id"]


@pytest.mark.asyncio
async def test_request_id_header_present_on_not_found():
    async with make_client() as client:
        response = await client.get("/route-that-does-not-exist")
    assert response.status_code == 404
    assert response.headers.get("x-request-id")


# --------------------------------------------------------------------------- #
# Health endpoints                                                            #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_health_live_does_not_depend_on_database(monkeypatch):
    monkeypatch.setattr(
        main.db, "get_pool", lambda: (_ for _ in ()).throw(AssertionError("db called"))
    )
    async with make_client() as client:
        response = await client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_health_ready_healthy_with_online_worker(monkeypatch, tmp_path):
    migrations_dir = make_migrations(tmp_path, ["001_a.sql", "002_b.sql"])
    monkeypatch.setattr(main, "MIGRATIONS_DIR", migrations_dir)
    pool = ReadyFakePool(applied_migrations=["001_a.sql", "002_b.sql"])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    monkeypatch.setattr(
        main,
        "get_scheduler_status",
        lambda: {"running": True, "processing_paused": False},
    )

    async def fake_worker_status():
        now = datetime.now(UTC)
        return {
            "connected": True,
            "workers": [
                {"online": True, "last_seen_at": now.isoformat()},
                {"online": False, "last_seen_at": "2020-01-01T00:00:00+00:00"},
            ],
        }

    monkeypatch.setattr(main.worker_status, "get_worker_status", fake_worker_status)

    async with make_client() as client:
        response = await client.get("/health/ready")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ready"
    checks = data["checks"]
    assert checks["database"]["ok"] is True
    assert checks["migrations"] == {
        "ok": True,
        "checked": True,
        "total": 2,
        "applied_count": 2,
        "pending_count": 0,
        "pending": [],
        "fatal": True,
    }
    assert checks["scheduler"] == {
        "ok": True,
        "running": True,
        "processing_paused": False,
        "fatal": False,
    }
    assert checks["worker"]["checked"] is True
    assert checks["worker"]["online"] is True
    assert checks["worker"]["ok"] is True
    assert checks["worker"]["online_count"] == 1
    assert checks["worker"]["total_workers"] == 2
    assert checks["worker"]["last_seen_age_seconds"] >= 0
    assert checks["worker"]["fatal"] is False


@pytest.mark.asyncio
async def test_health_ready_db_failure_returns_503_without_leaking_details(monkeypatch, tmp_path):
    migrations_dir = make_migrations(tmp_path, ["001_a.sql"])
    monkeypatch.setattr(main, "MIGRATIONS_DIR", migrations_dir)
    pool = ReadyFakePool(
        fetchval_error=RuntimeError("could not connect to postgres://user:supersecret@db/app")
    )
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)

    async def should_not_be_called():
        raise AssertionError("worker status should not be queried when db is down")

    monkeypatch.setattr(main.worker_status, "get_worker_status", should_not_be_called)

    async with make_client() as client:
        response = await client.get("/health/ready")

    assert response.status_code == 503
    data = response.json()
    assert data["status"] == "not_ready"
    checks = data["checks"]
    assert checks["database"]["ok"] is False
    assert checks["migrations"]["ok"] is False
    assert checks["migrations"]["checked"] is False
    assert checks["worker"]["checked"] is False
    raw = response.text
    assert "supersecret" not in raw
    assert "postgres://" not in raw
    assert "RuntimeError" not in raw


@pytest.mark.asyncio
async def test_health_ready_migration_mismatch_returns_503(monkeypatch, tmp_path):
    migrations_dir = make_migrations(tmp_path, ["001_a.sql", "002_b.sql", "003_c.sql"])
    monkeypatch.setattr(main, "MIGRATIONS_DIR", migrations_dir)
    pool = ReadyFakePool(applied_migrations=["001_a.sql"])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    monkeypatch.setattr(
        main,
        "get_scheduler_status",
        lambda: {"running": True, "processing_paused": False},
    )

    async def fake_worker_status():
        return {"connected": False, "workers": []}

    monkeypatch.setattr(main.worker_status, "get_worker_status", fake_worker_status)

    async with make_client() as client:
        response = await client.get("/health/ready")

    assert response.status_code == 503
    data = response.json()
    assert data["status"] == "not_ready"
    checks = data["checks"]
    assert checks["database"]["ok"] is True
    assert checks["migrations"]["ok"] is False
    assert checks["migrations"]["checked"] is True
    assert checks["migrations"]["total"] == 3
    assert checks["migrations"]["applied_count"] == 1
    assert checks["migrations"]["pending_count"] == 2
    assert checks["migrations"]["pending"] == ["002_b.sql", "003_c.sql"]


@pytest.mark.asyncio
async def test_health_ready_migration_query_failure_is_503_and_sanitized(monkeypatch, tmp_path):
    migrations_dir = make_migrations(tmp_path, ["001_a.sql"])
    monkeypatch.setattr(main, "MIGRATIONS_DIR", migrations_dir)
    pool = ReadyFakePool(fetch_error=RuntimeError("relation schema_migrations password=hunter2"))
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)

    async with make_client() as client:
        response = await client.get("/health/ready")

    assert response.status_code == 503
    data = response.json()
    assert data["status"] == "not_ready"
    assert data["checks"]["database"]["ok"] is True
    assert data["checks"]["migrations"]["ok"] is False
    assert data["checks"]["migrations"]["checked"] is False
    assert "hunter2" not in response.text
    assert "RuntimeError" not in response.text


@pytest.mark.asyncio
async def test_health_ready_worker_offline_is_non_fatal(monkeypatch, tmp_path):
    migrations_dir = make_migrations(tmp_path, ["001_a.sql"])
    monkeypatch.setattr(main, "MIGRATIONS_DIR", migrations_dir)
    pool = ReadyFakePool(applied_migrations=["001_a.sql"])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)
    monkeypatch.setattr(
        main,
        "get_scheduler_status",
        lambda: {"running": False, "processing_paused": True},
    )

    async def offline_worker():
        return {
            "connected": False,
            "workers": [{"online": False, "last_seen_at": "2020-01-01T00:00:00+00:00"}],
        }

    monkeypatch.setattr(main.worker_status, "get_worker_status", offline_worker)

    async with make_client() as client:
        response = await client.get("/health/ready")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ready"
    checks = data["checks"]
    assert checks["scheduler"]["running"] is False
    assert checks["scheduler"]["processing_paused"] is True
    assert checks["scheduler"]["fatal"] is False
    assert checks["worker"]["online"] is False
    assert checks["worker"]["ok"] is False
    assert checks["worker"]["fatal"] is False
    assert checks["worker"]["last_seen_age_seconds"] > 0


@pytest.mark.asyncio
async def test_health_ready_db_check_times_out(monkeypatch, tmp_path):
    migrations_dir = make_migrations(tmp_path, ["001_a.sql"])
    monkeypatch.setattr(main, "MIGRATIONS_DIR", migrations_dir)
    monkeypatch.setattr(obs, "READINESS_TIMEOUT_SECONDS", 0.02)
    pool = ReadyFakePool(applied_migrations=["001_a.sql"], fetchval_delay=1.0)
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)

    async with make_client() as client:
        response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["checks"]["database"]["ok"] is False
