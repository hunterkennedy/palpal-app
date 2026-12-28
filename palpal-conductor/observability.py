"""Structured logging, request IDs, and readiness probes for the conductor.

Kept stdlib-only (plus the existing FastAPI/uvicorn dependencies in main) so it
can be imported by both the app and tests without side effects beyond logging
configuration.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MIGRATIONS_DIR = Path(__file__).parent / "migrations"

# Both health checks and readiness checks should answer well before a typical
# load balancer/probe timeout. Kept as a module constant so tests can shorten it.
READINESS_TIMEOUT_SECONDS = 2.0
WORKER_ONLINE_THRESHOLD_SECONDS = 150

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "palpal_request_id", default=None
)

_RESERVED_RECORD_ATTRS = frozenset(
    set(vars(logging.makeLogRecord({})).keys())
    | {
        "asctime",
        "message",
        "request_id",
        "taskName",
    }
)

# Extra keys that should never be copied from LogRecord.__dict__ into JSON.
# Existing code is not expected to pass these via `extra=`, but logging helpers
# and future callers often do; dropping them is cheap defence in depth.
_SENSITIVE_EXTRA_KEYS = frozenset(
    {
        "authorization",
        "api_key",
        "apikey",
        "body",
        "client_ip",
        "cookie",
        "cookies",
        "ip",
        "password",
        "password_hash",
        "query",
        "request_body",
        "search_query",
        "secret",
        "token",
    }
)


def get_request_id() -> str | None:
    """Return the request id bound to the current async context, if any."""
    return _request_id_var.get()


def normalize_request_id(candidate: str | None) -> str:
    """Honor a short, safe incoming X-Request-ID; otherwise generate one."""
    if candidate:
        cleaned = candidate.strip()
        if _REQUEST_ID_RE.match(cleaned):
            return cleaned
    return str(uuid.uuid4())


class RequestIdFilter(logging.Filter):
    """Attach the current request id to log records without requiring callers."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "request_id", None):
            request_id = get_request_id()
            if request_id:
                record.request_id = request_id
        return True


def _ensure_filter(target: Any, filter_cls: type[logging.Filter]) -> None:
    filters = getattr(target, "filters", None)
    if filters is None:
        return
    if not any(type(existing) is filter_cls for existing in filters):
        target.addFilter(filter_cls())


def _safe_json_default(value: Any) -> str:
    try:
        return str(value)
    except Exception:
        try:
            return repr(value)
        except Exception:
            return "<unserializable>"


def _format_timestamp(created: float) -> str:
    try:
        return (
            datetime.fromtimestamp(created, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
    except Exception:
        return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _strip_query(path: str) -> str:
    """Never retain query strings in logs (they can contain search terms/tokens)."""
    for separator in ("?", "#"):
        if separator in path:
            path = path.split(separator, 1)[0]
    return path


def _access_fields(record: logging.LogRecord) -> dict[str, Any]:
    """Extract safe fields from a uvicorn access record.

    uvicorn's raw record args are (client_addr, method, full_path, http_version,
    status_code). Client address is deliberately discarded, and any query string
    is stripped from the path.
    """
    args = record.args
    if not isinstance(args, tuple) or len(args) < 5:
        return {}
    _client_addr, method, full_path, http_version, status_code = args[:5]
    status_raw: Any = status_code
    try:
        status_value: Any = int(status_raw)
    except TypeError, ValueError:
        status_value = str(status_raw)
    return {
        "method": str(method),
        "path": _strip_query(str(full_path)),
        "http_version": str(http_version),
        "status_code": status_value,
    }


def _safe_log_message(record: logging.LogRecord, *, access: bool = False) -> str:
    if access:
        fields = _access_fields(record)
        if fields:
            return (
                f"{fields['method']} {fields['path']} "
                f"HTTP/{fields['http_version']} {fields['status_code']}"
            )
        # Do not call getMessage() for an unparseable access record: the raw
        # message format is safe (no args interpolated), while args may contain
        # a client address.
        try:
            return str(record.msg)
        except Exception:
            return "<unformattable access log>"
    try:
        return record.getMessage()
    except Exception:
        try:
            return f"{record.msg!r} {record.args!r}"
        except Exception:
            return "<unformattable log message>"


class JsonFormatter(logging.Formatter):
    """Emit one JSON object per log line, robust to arbitrary extras/args."""

    def __init__(self, *, access: bool = False):
        super().__init__()
        self.access = access

    def format(self, record: logging.LogRecord) -> str:
        fields = _access_fields(record) if self.access else {}
        data: dict[str, Any] = {
            "timestamp": _format_timestamp(record.created),
            "level": record.levelname,
            "logger": record.name,
            "message": _safe_log_message(record, access=self.access),
        }
        if fields:
            data.update(fields)

        request_id = getattr(record, "request_id", None) or get_request_id()
        if request_id:
            data["request_id"] = request_id

        if not self.access:
            for key, value in record.__dict__.items():
                if key in _RESERVED_RECORD_ATTRS or key.startswith("_"):
                    continue
                if key.lower() in _SENSITIVE_EXTRA_KEYS:
                    continue
                data[key] = value

        if record.exc_info:
            try:
                data["exception"] = self.formatException(record.exc_info)
            except Exception:
                data["exception"] = "<unformattable exception>"
        if record.stack_info:
            try:
                data["stack_info"] = self.formatStack(record.stack_info)
            except Exception:
                data["stack_info"] = "<unformattable stack>"

        try:
            return json.dumps(data, ensure_ascii=False, default=_safe_json_default)
        except Exception:
            # Last-resort line: never let logging itself take the app down.
            fallback = {
                "timestamp": data.get("timestamp"),
                "level": data.get("level"),
                "logger": data.get("logger"),
                "message": _safe_json_default(data.get("message")),
            }
            if "request_id" in data:
                fallback["request_id"] = data["request_id"]
            return json.dumps(fallback, default=_safe_json_default)


def get_log_format() -> str:
    value = os.environ.get("LOG_FORMAT", "json").strip().lower()
    return "text" if value in ("text", "plain", "console") else "json"


def configure_logging() -> None:
    """Configure conductor/root logging for JSON (default) or text output."""
    root = logging.getLogger()
    if not root.handlers:
        root.setLevel(logging.INFO)
        root.addHandler(logging.StreamHandler())

    if get_log_format() == "json":
        formatter: logging.Formatter = JsonFormatter()
    else:
        formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")

    for handler in root.handlers:
        handler.setFormatter(formatter)
        _ensure_filter(handler, RequestIdFilter)


def configure_uvicorn_logging() -> None:
    """Apply the chosen format to root + uvicorn loggers after uvicorn starts.

    Existing privacy filters on ``uvicorn.access`` are left untouched; this only
    swaps formatters and adds RequestIdFilter. In text mode the previous uvicorn
    formatters/formats are preserved.
    """
    log_format = get_log_format()
    if log_format == "json":
        root_formatter: logging.Formatter = JsonFormatter()
        access_formatter: logging.Formatter = JsonFormatter(access=True)
        uvicorn_formatter: logging.Formatter = JsonFormatter()
    else:
        from uvicorn.logging import AccessFormatter, DefaultFormatter

        root_formatter = DefaultFormatter("%(asctime)s %(levelprefix)s %(message)s")
        access_formatter = AccessFormatter(
            '%(asctime)s %(levelprefix)s "%(request_line)s" %(status_code)s'
        )
        uvicorn_formatter = DefaultFormatter("%(asctime)s %(levelprefix)s %(message)s")

    for handler in logging.getLogger().handlers:
        handler.setFormatter(root_formatter)
        _ensure_filter(handler, RequestIdFilter)

    for logger_name, formatter in (
        ("uvicorn", uvicorn_formatter),
        ("uvicorn.error", uvicorn_formatter),
        ("uvicorn.access", access_formatter),
    ):
        uvicorn_logger = logging.getLogger(logger_name)
        _ensure_filter(uvicorn_logger, RequestIdFilter)
        for handler in uvicorn_logger.handlers:
            handler.setFormatter(formatter)
            _ensure_filter(handler, RequestIdFilter)


class RequestIdMiddleware:
    """Pure-ASGI middleware assigning/returning X-Request-ID per request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        incoming: str | None = None
        for key, value in scope.get("headers") or []:
            if key.lower() == b"x-request-id":
                try:
                    incoming = value.decode("latin-1")
                except Exception:
                    incoming = None
                break

        request_id = normalize_request_id(incoming)
        state = scope.get("state")
        if not isinstance(state, dict):
            state = {}
            scope["state"] = state
        state["request_id"] = request_id

        token = _request_id_var.set(request_id)

        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                headers = [
                    (key, value)
                    for key, value in (message.get("headers") or [])
                    if key.lower() != b"x-request-id"
                ]
                headers.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            _request_id_var.reset(token)


# --------------------------------------------------------------------------- #
# Readiness                                                                   #
# --------------------------------------------------------------------------- #


def _migration_filenames(migrations_dir: Path | str | None) -> list[str]:
    directory = Path(migrations_dir) if migrations_dir is not None else MIGRATIONS_DIR
    try:
        return sorted(path.name for path in directory.glob("*.sql"))
    except OSError:
        return []


def _migration_name(row: Any) -> str | None:
    if isinstance(row, str):
        return row
    if isinstance(row, dict):
        value = row.get("name")
        return str(value) if value is not None else None
    try:
        value = row["name"]
        return str(value) if value is not None else None
    except Exception:
        return getattr(row, "name", None)


def _age_seconds(value: Any, now: datetime) -> float | None:
    if value is None:
        return None
    dt: datetime | None = None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)):
        return max(0.0, now.timestamp() - float(value))
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return max(0.0, (now - dt).total_seconds())


async def collect_readiness(
    pool_getter: Callable[[], Any],
    scheduler_status_getter: Callable[[], dict],
    worker_status_getter: Callable[[], Awaitable[dict]],
    *,
    migrations_dir: Path | str | None = None,
    timeout: float | None = None,
) -> tuple[bool, dict]:
    """Build the /health/ready payload.

    Only database connectivity and migration state gate readiness. Scheduler
    and worker status are reported for operators and explicitly marked
    non-fatal, so a temporarily offline blurb worker does not drain traffic from
    the conductor. Exception details are never included in the response.
    """
    if timeout is None:
        timeout = READINESS_TIMEOUT_SECONDS

    migration_files = _migration_filenames(migrations_dir)
    total_migrations = len(migration_files)

    pool = None
    try:
        pool = pool_getter()
    except Exception:
        pool = None

    db_ok = False
    if pool is not None:
        try:
            await asyncio.wait_for(pool.fetchval("SELECT 1"), timeout=timeout)
            db_ok = True
        except Exception:
            db_ok = False

    if db_ok and pool is not None:
        try:
            rows = await asyncio.wait_for(
                pool.fetch("SELECT name FROM schema_migrations"), timeout=timeout
            )
            applied = {name for row in (rows or []) if (name := _migration_name(row)) is not None}
            pending = [name for name in migration_files if name not in applied]
            migrations = {
                "ok": not pending,
                "checked": True,
                "total": total_migrations,
                "applied_count": len(set(migration_files) & applied),
                "pending_count": len(pending),
                "pending": pending,
                "fatal": True,
            }
        except Exception:
            migrations = {
                "ok": False,
                "checked": False,
                "total": total_migrations,
                "applied_count": None,
                "pending_count": None,
                "pending": None,
                "fatal": True,
            }
    else:
        migrations = {
            "ok": False,
            "checked": False,
            "total": total_migrations,
            "applied_count": None,
            "pending_count": None,
            "pending": None,
            "fatal": True,
        }

    scheduler: dict[str, Any]
    try:
        scheduler_raw = scheduler_status_getter() or {}
        scheduler_running = bool(scheduler_raw.get("running"))
        scheduler = {
            "ok": scheduler_running,
            "running": scheduler_running,
            "processing_paused": bool(scheduler_raw.get("processing_paused")),
            "fatal": False,
        }
    except Exception:
        scheduler = {
            "ok": False,
            "running": False,
            "processing_paused": None,
            "fatal": False,
        }

    worker: dict[str, Any] = {
        "ok": False,
        "checked": False,
        "online": False,
        "online_count": 0,
        "total_workers": 0,
        "last_seen_age_seconds": None,
        "fatal": False,
    }
    if db_ok:
        try:
            worker_raw = await asyncio.wait_for(worker_status_getter(), timeout=timeout)
            if not isinstance(worker_raw, dict):
                worker_raw = {}
            workers = worker_raw.get("workers")
            if not isinstance(workers, list):
                workers = []
            now = datetime.now(UTC)
            online_count = 0
            ages: list[float] = []
            for item in workers:
                if not isinstance(item, dict):
                    continue
                age = _age_seconds(item.get("last_seen_at"), now)
                if age is not None:
                    ages.append(age)
                is_online = item.get("online")
                if is_online is None and age is not None:
                    is_online = age <= WORKER_ONLINE_THRESHOLD_SECONDS
                if is_online:
                    online_count += 1
            online = online_count > 0
            worker = {
                "ok": online,
                "checked": True,
                "online": online,
                "online_count": online_count,
                "total_workers": len(workers),
                "last_seen_age_seconds": round(min(ages), 1) if ages else None,
                "fatal": False,
            }
        except Exception:
            pass

    ready = db_ok and bool(migrations["ok"])
    report = {
        "status": "ready" if ready else "not_ready",
        "checks": {
            "database": {"ok": db_ok, "fatal": True},
            "migrations": migrations,
            "scheduler": scheduler,
            "worker": worker,
        },
    }
    return ready, report
