"""
Legacy Backblaze B2 transcript storage (S3-compatible API signed with AWS SigV4).

Conductor no longer reads or writes raw transcripts in B2; compact transcripts
live in Postgres. This module remains only as a reader for the one-time
``migrate_transcripts.py`` migration script (and its tests).

Objects are stored as:  transcripts/{episode_id}.json
Content:                {"language": "...", "segments": [...]}

Env vars (each also accepts a *_FILE secret-file variant):
  B2_ENDPOINT_URL  — e.g. https://s3.us-east-005.backblazeb2.com
  B2_KEY_ID        — application key ID
  B2_APP_KEY       — application key
  B2_BUCKET        — bucket name
  B2_DISABLED      — true/1/yes to disable legacy transcript storage

All four are required unless B2_DISABLED=true, which turns transcript access
into a no-op. Startup config no longer requires any of these.
"""

import asyncio
import hashlib
import hmac
import json
import logging
from datetime import UTC, datetime
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

import secret_files

logger = logging.getLogger(__name__)

_warned_disabled = False

_REQUIRED_VARS = ("B2_ENDPOINT_URL", "B2_KEY_ID", "B2_APP_KEY", "B2_BUCKET")
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_TIMEOUT_SECONDS = 120


def _disabled_explicitly() -> bool:
    value = secret_files.get_secret("B2_DISABLED", default="") or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _enabled() -> bool:
    if _disabled_explicitly():
        global _warned_disabled
        if not _warned_disabled:
            logger.warning("B2_DISABLED=true — transcript storage is disabled")
            _warned_disabled = True
        return False

    missing = []
    for var in _REQUIRED_VARS:
        try:
            value = secret_files.get_secret(var)
        except secret_files.SecretError as exc:
            raise RuntimeError(
                f"B2 storage is not configured ({exc}). "
                "Set them all, or set B2_DISABLED=true to run without transcript "
                "storage (local/testing only)."
            ) from exc
        if not value:
            missing.append(var)
    if missing:
        raise RuntimeError(
            f"B2 storage is not configured (missing: {', '.join(missing)}). "
            "Set them all, or set B2_DISABLED=true to run without transcript "
            "storage (local/testing only)."
        )
    return True


def _bucket() -> str:
    return secret_files.require_secret("B2_BUCKET")


def _key(episode_id: str) -> str:
    return f"transcripts/{episode_id}.json"


def _now() -> datetime:
    return datetime.now(UTC)


def _host_header(parsed) -> str:
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    default_port = 443 if parsed.scheme == "https" else 80
    if parsed.port is not None and parsed.port != default_port:
        host = f"{host}:{parsed.port}"
    return host


def _region_from_endpoint(parsed) -> str:
    host = parsed.hostname or ""
    labels = host.split(".")
    if len(labels) >= 2 and labels[0] == "s3":
        return labels[1]
    return "us-east-1"


def _hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _sign_request(
    method: str,
    url: str,
    headers: dict[str, str],
    payload: bytes,
    *,
    now: datetime,
    access_key: str,
    secret_key: str,
    region: str,
) -> dict[str, str]:
    """Return headers (including Authorization) for a path-style S3 request."""
    parsed = urlparse(url)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = amz_date[:8]

    signed_headers_map = {
        name.lower().strip(): " ".join(str(value).strip().split())
        for name, value in headers.items()
    }
    signed_headers_map["host"] = _host_header(parsed)
    signed_headers_map["x-amz-date"] = amz_date

    signed_names = sorted(signed_headers_map)
    canonical_headers = "".join(f"{name}:{signed_headers_map[name]}\n" for name in signed_names)
    signed_headers = ";".join(signed_names)
    payload_hash = hashlib.sha256(payload).hexdigest() if payload else _EMPTY_SHA256
    canonical_uri = quote(parsed.path or "/", safe="/~")
    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            "",
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )

    credential_scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    signing_key = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    signing_key = _hmac_sha256(signing_key, region)
    signing_key = _hmac_sha256(signing_key, "s3")
    signing_key = _hmac_sha256(signing_key, "aws4_request")
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    authorization = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    result = dict(headers)
    result["Host"] = signed_headers_map["host"]
    result["X-Amz-Date"] = amz_date
    result["Authorization"] = authorization
    return result


def _http_request(
    method: str,
    key: str,
    *,
    body: bytes | None = None,
    content_type: str | None = None,
) -> tuple[int, bytes]:
    if not _enabled():
        return 200, b""

    endpoint = secret_files.require_secret("B2_ENDPOINT_URL").rstrip("/")
    parsed = urlparse(endpoint)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise RuntimeError("B2_ENDPOINT_URL must be an http(s) URL")

    url = f"{endpoint}/{quote(_bucket(), safe='~')}/{quote(key, safe='/~')}"
    headers: dict[str, str] = {}
    if content_type:
        headers["Content-Type"] = content_type
    headers = _sign_request(
        method,
        url,
        headers,
        body or b"",
        now=_now(),
        access_key=secret_files.require_secret("B2_KEY_ID"),
        secret_key=secret_files.require_secret("B2_APP_KEY"),
        region=_region_from_endpoint(parsed),
    )
    request = Request(url, data=body, headers=headers, method=method.upper())

    last_error: Exception | None = None
    for attempt in range(2):
        try:
            with urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
                return response.status, response.read()
        except HTTPError as exc:
            if exc.code >= 500 and attempt == 0:
                last_error = exc
                continue
            raise
        except (URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt == 0:
                continue
            raise
    raise RuntimeError("B2 request failed") from last_error


async def upload_transcript(episode_id: str, transcript: dict) -> None:
    """Upload transcript JSON to B2. Overwrites if it already exists. No-op if B2 is not configured."""
    if not _enabled():
        return
    data = json.dumps(transcript).encode("utf-8")
    try:
        await asyncio.to_thread(
            _http_request,
            "PUT",
            _key(episode_id),
            body=data,
            content_type="application/json",
        )
    except HTTPError as exc:
        raise RuntimeError(f"B2 upload failed (HTTP {exc.code})") from exc
    except (URLError, OSError) as exc:
        raise RuntimeError("B2 upload failed") from exc
    logger.debug("Uploaded transcript for episode %s to B2", episode_id)


async def download_transcript(episode_id: str) -> dict | None:
    """Download and return transcript JSON from B2. Returns None if not found or B2 is not configured."""
    if not _enabled():
        return None
    try:
        _, data = await asyncio.to_thread(_http_request, "GET", _key(episode_id))
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise RuntimeError(f"B2 download failed (HTTP {exc.code})") from exc
    except (URLError, OSError) as exc:
        raise RuntimeError("B2 download failed") from exc
    return json.loads(data)


async def delete_transcript(episode_id: str) -> None:
    """Delete transcript from B2. No-op if the object does not exist or B2 is not configured."""
    if not _enabled():
        return
    try:
        await asyncio.to_thread(_http_request, "DELETE", _key(episode_id))
    except HTTPError as exc:
        if exc.code == 404:
            return
        raise RuntimeError(f"B2 delete failed (HTTP {exc.code})") from exc
    except (URLError, OSError) as exc:
        raise RuntimeError("B2 delete failed") from exc
    logger.debug("Deleted transcript for episode %s from B2", episode_id)
