"""Authenticated encryption for private feed/source URLs at rest.

RSS/Patreon feed URLs can embed private tokens. They are stored in
``sources.url`` and copied into job payloads/results, so every sensitive URL is
encrypted with AES-256-GCM (``cryptography``) before it reaches Postgres.

Ciphertext format::

    enc:v1:<standard-base64(nonce[12] || ciphertext || tag[16])>

A fresh random 96-bit nonce is generated for every encryption. The associated
data (AAD) is a context string derived from the column, row id and field path,
so a ciphertext cannot be moved to another source/job or swapped between
fields. Legacy plaintext values (anything without the ``enc:`` prefix) are
passed through by :func:`decrypt` so existing rows and older callers keep
working until the startup backfill encrypts them.

The key is resolved via :mod:`secret_files` from ``SOURCE_URL_ENCRYPTION_KEY``
(or ``SOURCE_URL_ENCRYPTION_KEY_FILE``) and must be a 32-byte key encoded as
64 hex characters, standard base64, or URL-safe base64.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import re
from collections.abc import Callable, Mapping
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import secret_files

logger = logging.getLogger(__name__)

KEY_ENV_NAME = "SOURCE_URL_ENCRYPTION_KEY"
CIPHERTEXT_PREFIX = "enc:v1:"
# PostgreSQL ARE: a JSONB text URL key whose string value is not yet encrypted.
# Used by the backfill to skip rows that are already fully encrypted.
_PLAINTEXT_URL_JSON_PATTERN = r'"([A-Za-z_]*url)"[[:space:]]*:[[:space:]]*"(?!enc:v1:)'

_KEY_BYTES = 32
_NONCE_BYTES = 12
_HEX_KEY_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_BASE64_KEY_RE = re.compile(r"^[A-Za-z0-9+/_-]+={0,2}$")


class SourceUrlError(RuntimeError):
    """Base error for source URL encryption/decryption failures."""


class SourceUrlKeyError(SourceUrlError):
    """The source URL encryption key is missing or invalid."""


class MissingSourceUrlKeyError(SourceUrlKeyError):
    """No source URL encryption key is configured."""


class InvalidSourceUrlKeyError(SourceUrlKeyError):
    """The configured source URL encryption key is malformed or weak."""


class SourceUrlDecryptError(SourceUrlError):
    """Ciphertext is malformed, tampered with, or encrypted under another key/context."""


def is_url_field(key: Any) -> bool:
    """True when a JSON object key can carry a feed/source URL."""
    if not isinstance(key, str):
        return False
    lowered = key.lower()
    return lowered == "url" or lowered.endswith("_url")


def _looks_weak(key: bytes) -> bool:
    """Reject obviously weak keys (single repeated byte or short repeating pattern)."""
    if len(set(key)) <= 1:
        return True
    # A random 32-byte key will not repeat with a period dividing 32 that is
    # <= 16 bytes. This catches pasted placeholder/pattern keys without
    # imposing an entropy estimator on legitimate random keys.
    for period in (1, 2, 4, 8, 16):
        if all(byte == key[index % period] for index, byte in enumerate(key)):
            return True
    return False


def parse_key(raw: str) -> bytes:
    """Parse and validate a 32-byte key from hex or base64 text."""
    if not isinstance(raw, str) or not raw.strip():
        raise InvalidSourceUrlKeyError(
            "SOURCE_URL_ENCRYPTION_KEY must be a 32-byte key (64 hex chars or base64)"
        )
    value = raw.strip()
    if secret_files.is_placeholder_secret(value):
        raise InvalidSourceUrlKeyError(
            "SOURCE_URL_ENCRYPTION_KEY is still set to an example placeholder"
        )

    try:
        if _HEX_KEY_RE.fullmatch(value):
            key = bytes.fromhex(value)
        elif _BASE64_KEY_RE.fullmatch(value):
            normalized = value.replace("-", "+").replace("_", "/")
            if len(normalized) % 4 == 1:
                raise ValueError("invalid base64 length")
            padded = normalized + "=" * (-len(normalized) % 4)
            key = base64.b64decode(padded, validate=True)
            # Reject non-canonical encodings (e.g. garbage trailing pad bits).
            if base64.b64encode(key).decode("ascii") != padded:
                raise ValueError("non-canonical base64")
        else:
            raise ValueError("unsupported key encoding")
    except (ValueError, binascii.Error) as exc:
        raise InvalidSourceUrlKeyError(
            "SOURCE_URL_ENCRYPTION_KEY must be a 32-byte key encoded as "
            "64 hex chars or base64/urlsafe-base64"
        ) from exc

    if len(key) != _KEY_BYTES:
        raise InvalidSourceUrlKeyError(
            f"SOURCE_URL_ENCRYPTION_KEY must decode to exactly {_KEY_BYTES} bytes"
        )
    if _looks_weak(key):
        raise InvalidSourceUrlKeyError(
            "SOURCE_URL_ENCRYPTION_KEY is too weak (repeated/all-zero pattern)"
        )
    return key


def get_key(environ: Mapping[str, str] | None = None) -> bytes:
    """Resolve and validate the encryption key from env or secret file.

    Read on every call (not cached) so tests and key rotation take effect
    immediately; parsing a small key is cheap compared with DB/crypto work.
    """
    try:
        raw = secret_files.get_secret(KEY_ENV_NAME, environ=environ)
    except secret_files.SecretError as exc:
        raise SourceUrlKeyError(str(exc)) from exc
    if raw is None or not raw.strip():
        raise MissingSourceUrlKeyError(
            f"{KEY_ENV_NAME} is not set (provide {KEY_ENV_NAME} or {KEY_ENV_NAME}_FILE)"
        )
    return parse_key(raw)


def is_encrypted(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(CIPHERTEXT_PREFIX)


def _validate_context(context: str) -> bytes:
    if not isinstance(context, str) or not context:
        raise ValueError("encryption context must be a non-empty string")
    return context.encode("utf-8")


def encrypt(value: str, context: str) -> str:
    """Encrypt a string with AES-256-GCM and bind it to ``context`` via AAD."""
    if not isinstance(value, str):
        raise TypeError("encrypt() expects a string")
    aad = _validate_context(context)
    key = get_key()
    nonce = os.urandom(_NONCE_BYTES)
    ciphertext = AESGCM(key).encrypt(nonce, value.encode("utf-8"), aad)
    token = base64.b64encode(nonce + ciphertext).decode("ascii")
    return f"{CIPHERTEXT_PREFIX}{token}"


def decrypt(value: str, context: str) -> str:
    """Decrypt an ``enc:v1:`` value; pass legacy unprefixed plaintext through."""
    if not isinstance(value, str):
        raise TypeError("decrypt() expects a string")
    if not value.startswith("enc:"):
        return value
    if not value.startswith(CIPHERTEXT_PREFIX):
        raise SourceUrlDecryptError("Unsupported encrypted URL format")

    aad = _validate_context(context)
    encoded = value[len(CIPHERTEXT_PREFIX) :]
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError, binascii.Error:
        raise SourceUrlDecryptError("Encrypted URL is malformed") from None
    if len(raw) < _NONCE_BYTES + 16:
        raise SourceUrlDecryptError("Encrypted URL is malformed")

    key = get_key()
    nonce = raw[:_NONCE_BYTES]
    ciphertext = raw[_NONCE_BYTES:]
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag:
        raise SourceUrlDecryptError("Encrypted URL failed authentication") from None
    try:
        return plaintext.decode("utf-8")
    except UnicodeDecodeError:
        raise SourceUrlDecryptError("Encrypted URL is not valid UTF-8") from None


# --------------------------------------------------------------------------- #
# Context helpers for row/column-bound values                                 #
# --------------------------------------------------------------------------- #


def source_url_context(source_id: str) -> str:
    return f"sources.url:{source_id}"


def encrypt_source_url(url: str, source_id: str) -> str:
    return encrypt(url, source_url_context(str(source_id)))


def decrypt_source_url(value: str, source_id: str) -> str:
    return decrypt(value, source_url_context(str(source_id)))


def _walk_url_fields(
    value: Any,
    *,
    context_prefix: str,
    path: str,
    transform: Callable[[str, str], str],
) -> Any:
    if isinstance(value, dict):
        changed = False
        out: dict[str, Any] = {}
        for key, item in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            if is_url_field(key) and isinstance(item, str):
                updated = transform(item, f"{context_prefix}:{child_path}")
            else:
                updated = _walk_url_fields(
                    item,
                    context_prefix=context_prefix,
                    path=child_path,
                    transform=transform,
                )
            if updated != item:
                changed = True
            out[key] = updated
        return out if changed else value
    if isinstance(value, list):
        changed = False
        out_list = []
        for index, item in enumerate(value):
            child_path = f"{path}[{index}]"
            updated = _walk_url_fields(
                item,
                context_prefix=context_prefix,
                path=child_path,
                transform=transform,
            )
            if updated != item:
                changed = True
            out_list.append(updated)
        return out_list if changed else value
    return value


def _encrypt_if_needed(text: str, context: str) -> str:
    if is_encrypted(text):
        return text
    return encrypt(text, context)


def encrypt_job_payload(job_id: str, payload: Any) -> Any:
    """Encrypt URL values in a jobs.payload dict (idempotent)."""
    return _walk_url_fields(
        payload,
        context_prefix=f"jobs.payload:{job_id}",
        path="",
        transform=_encrypt_if_needed,
    )


def decrypt_job_payload(job_id: str, payload: Any) -> Any:
    """Decrypt URL values in a jobs.payload dict; legacy plaintext passes through."""
    return _walk_url_fields(
        payload,
        context_prefix=f"jobs.payload:{job_id}",
        path="",
        transform=decrypt,
    )


def encrypt_job_result(job_id: str, result: Any) -> Any:
    """Encrypt URL values in a jobs.result dict (idempotent)."""
    return _walk_url_fields(
        result,
        context_prefix=f"jobs.result:{job_id}",
        path="",
        transform=_encrypt_if_needed,
    )


def decrypt_job_result(job_id: str, result: Any) -> Any:
    """Decrypt URL values in a jobs.result dict; legacy plaintext passes through."""
    return _walk_url_fields(
        result,
        context_prefix=f"jobs.result:{job_id}",
        path="",
        transform=decrypt,
    )


# --------------------------------------------------------------------------- #
# Startup backfill                                                            #
# --------------------------------------------------------------------------- #


def _updated_rows(result: Any, fallback: int) -> int:
    if isinstance(result, str):
        parts = result.split()
        if len(parts) >= 2 and parts[-1].isdigit():
            return int(parts[-1])
    try:
        return int(str(result).split()[-1])
    except ValueError, IndexError:
        return fallback


async def backfill_encrypted_urls(pool=None, *, batch_size: int = 500) -> dict[str, int]:
    """Encrypt legacy plaintext URLs in ``sources`` and ``jobs``.

    Idempotent and batched: already-encrypted values are skipped, only rows
    that actually change are updated, and each batch runs in its own
    transaction. Logs counts only and never URL/key values.
    """
    if pool is None:
        import db

        pool = db.get_pool()
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    # Fail fast if the key is missing/invalid even when there is nothing to do.
    get_key()

    counts = {
        "sources_urls": 0,
        "job_payload_urls": 0,
        "job_result_urls": 0,
    }

    # 1) sources.url
    last_id: str | None = None
    while True:
        async with pool.acquire() as conn, conn.transaction():
            rows = await conn.fetch(
                """
                    SELECT id::text AS id, url
                    FROM sources
                    WHERE url NOT LIKE $1
                      AND ($2::uuid IS NULL OR id > $2::uuid)
                    ORDER BY id
                    LIMIT $3
                    """,
                f"{CIPHERTEXT_PREFIX}%",
                last_id,
                batch_size,
            )
            if not rows:
                break
            last_id = rows[-1]["id"]
            pending = [
                (row["id"], row["url"], encrypt_source_url(row["url"], row["id"]))
                for row in rows
                if not is_encrypted(row["url"])
            ]
            if pending:
                updated = await conn.execute(
                    """
                        UPDATE sources s
                        SET url = v.new_url
                        FROM unnest($1::uuid[], $2::text[], $3::text[])
                             AS v(id, old_url, new_url)
                        WHERE s.id = v.id AND s.url = v.old_url
                        """,
                    [item[0] for item in pending],
                    [item[1] for item in pending],
                    [item[2] for item in pending],
                )
                counts["sources_urls"] += _updated_rows(updated, len(pending))
            if len(rows) < batch_size:
                break

    # 2) jobs.payload URL fields
    last_id = None
    while True:
        async with pool.acquire() as conn, conn.transaction():
            rows = await conn.fetch(
                """
                    SELECT id::text AS id, payload
                    FROM jobs
                    WHERE payload::text ~ $1
                      AND ($2::uuid IS NULL OR id > $2::uuid)
                    ORDER BY id
                    LIMIT $3
                    """,
                _PLAINTEXT_URL_JSON_PATTERN,
                last_id,
                batch_size,
            )
            if not rows:
                break
            last_id = rows[-1]["id"]
            pending_payloads = []
            for row in rows:
                payload = row["payload"]
                updated = encrypt_job_payload(row["id"], payload)
                if updated != payload:
                    pending_payloads.append((row["id"], json.dumps(updated)))
            if pending_payloads:
                updated = await conn.execute(
                    """
                        UPDATE jobs j
                        SET payload = v.payload::jsonb
                        FROM unnest($1::uuid[], $2::text[]) AS v(id, payload)
                        WHERE j.id = v.id
                        """,
                    [item[0] for item in pending_payloads],
                    [item[1] for item in pending_payloads],
                )
                counts["job_payload_urls"] += _updated_rows(updated, len(pending_payloads))
            if len(rows) < batch_size:
                break

    # 3) jobs.result URL fields (dry-run rebind plans, icon URLs, ...)
    last_id = None
    while True:
        async with pool.acquire() as conn, conn.transaction():
            rows = await conn.fetch(
                """
                    SELECT id::text AS id, result
                    FROM jobs
                    WHERE result IS NOT NULL
                      AND result::text ~ $1
                      AND ($2::uuid IS NULL OR id > $2::uuid)
                    ORDER BY id
                    LIMIT $3
                    """,
                _PLAINTEXT_URL_JSON_PATTERN,
                last_id,
                batch_size,
            )
            if not rows:
                break
            last_id = rows[-1]["id"]
            pending_results = []
            for row in rows:
                result = row["result"]
                updated = encrypt_job_result(row["id"], result)
                if updated != result:
                    pending_results.append((row["id"], json.dumps(updated)))
            if pending_results:
                updated = await conn.execute(
                    """
                        UPDATE jobs j
                        SET result = v.result::jsonb
                        FROM unnest($1::uuid[], $2::text[]) AS v(id, result)
                        WHERE j.id = v.id
                        """,
                    [item[0] for item in pending_results],
                    [item[1] for item in pending_results],
                )
                counts["job_result_urls"] += _updated_rows(updated, len(pending_results))
            if len(rows) < batch_size:
                break

    if any(counts.values()):
        logger.info(
            "Source URL backfill encrypted %d source URL(s), %d job payload(s), %d job result(s)",
            counts["sources_urls"],
            counts["job_payload_urls"],
            counts["job_result_urls"],
        )
    else:
        logger.info("Source URL backfill: no plaintext URLs found")
    return counts
