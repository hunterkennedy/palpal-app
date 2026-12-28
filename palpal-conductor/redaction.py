import re
from typing import Any
from urllib.parse import urlparse

_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_MAX_REDACTION_DEPTH = 8


def _redact_url(raw: str) -> str:
    """Redact one URL to scheme://host/[redacted], failing closed on errors.

    Path segments and query strings on private RSS/Patreon feeds frequently
    embed access tokens, so the path is always redacted as well. Malformed
    URLs (invalid IPv6 brackets, non-numeric/out-of-range ports, etc.) become
    ``[redacted]`` instead of leaking the original text or raising.
    """
    try:
        parsed = urlparse(raw)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            return "[redacted]"
        host = (parsed.hostname or "").strip()
        if not host:
            return "[redacted]"
        port = parsed.port
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if port is not None:
            host = f"{host}:{port}"
        return f"{scheme}://{host}/[redacted]"
    except ValueError, UnicodeError:
        return "[redacted]"


def redact_text_urls(text: str | None) -> str:
    """Scrub URLs embedded in free text down to scheme + host only.

    Worker/feed error messages and job events can include private RSS/Patreon
    URLs whose path and/or query parameters carry access tokens. Keep the
    scheme and host for debugging while removing credentials, paths and query
    strings. Invalid URLs fail closed to ``[redacted]``.
    """
    if not text:
        return text or ""

    return _URL_RE.sub(lambda match: _redact_url(match.group(0)), text)


def redact_deep(value: Any, *, _depth: int = 0) -> Any:
    """Recursively redact URL strings in JSON-like values (dict/list/scalars).

    Depth is bounded so hostile/deeply nested worker payloads cannot trigger
    unbounded recursion; anything beyond the limit fails closed.
    """
    if isinstance(value, str):
        return redact_text_urls(value)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if _depth >= _MAX_REDACTION_DEPTH:
        return "[redacted]"
    if isinstance(value, dict):
        return {
            redact_text_urls(str(key)): redact_deep(item, _depth=_depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_deep(item, _depth=_depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_deep(item, _depth=_depth + 1) for item in value)
    return value
