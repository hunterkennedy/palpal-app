import re
from urllib.parse import urlparse

_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)


def redact_text_urls(text: str | None) -> str:
    """Scrub credentials and query strings from URLs embedded in free text.

    Worker/feed error messages and job events can include private RSS/Patreon
    URLs whose query parameters carry access tokens. Keep scheme/host/path for
    debugging while removing the parts that can contain secrets.
    """
    if not text:
        return text or ""

    def _scrub(match: re.Match) -> str:
        raw = match.group(0)
        try:
            parsed = urlparse(raw)
        except ValueError:
            return raw
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return raw
        host = parsed.hostname or ""
        if parsed.port:
            host = f"{host}:{parsed.port}"
        path = parsed.path or ""
        suffix = "?[redacted]" if parsed.query else ""
        if parsed.username or parsed.password:
            return f"{parsed.scheme}://[redacted]@{host}{path}{suffix}"
        return f"{parsed.scheme}://{host}{path}{suffix}"

    return _URL_RE.sub(_scrub, text)
