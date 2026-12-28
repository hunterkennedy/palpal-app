"""Resolve secrets from Docker/Podman secret files with env fallback.

For every secret ``NAME``, a ``NAME_FILE`` environment variable pointing at a
readable file takes precedence over a plain ``NAME`` environment variable.
This keeps existing ``.env`` deployments working while allowing Compose (and
orchestrators) to mount secrets under ``/run/secrets`` instead of exposing
their values in container environment variables.

Secret files are read on every call (never cached) so tests and callers that
change the environment see the new value immediately.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

# Values that are obviously still example defaults. Anything starting with one
# of these prefixes, or matching a bare weak value, is rejected so a
# copy-paste .env or secret file cannot silently run with public secrets.
_PLACEHOLDER_PREFIXES = (
    "changeme",
    "change-me",
    "change_me",
    "replace-",
    "replace_",
    "your-",
    "your_",
    "example",
    "placeholder",
)
_PLACEHOLDER_VALUES = {"changeme", "admin", "password", "secret", "test", "dev", "example"}


class SecretError(RuntimeError):
    """Base error raised when a configured secret cannot be used."""


class SecretFileError(SecretError):
    """Raised when a ``*_FILE`` secret path is missing, unreadable or invalid."""


class MissingSecretError(SecretError):
    """Raised when a required secret is not configured at all."""


def is_placeholder_secret(value: str | None) -> bool:
    if value is None:
        return True
    cleaned = value.strip().lower()
    if not cleaned:
        return True
    if cleaned in _PLACEHOLDER_VALUES:
        return True
    return any(cleaned.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES)


def _read_secret_file(name: str, path: str) -> str:
    file_env = f"{name}_FILE"
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise SecretFileError(f"{file_env} ({path}) does not exist") from exc
    except UnicodeDecodeError as exc:
        raise SecretFileError(f"{file_env} ({path}) is not valid UTF-8 text") from exc
    except OSError as exc:
        reason = exc.strerror or exc.__class__.__name__
        raise SecretFileError(f"{file_env} ({path}) could not be read: {reason}") from exc

    value = raw.rstrip("\r\n")
    if not value.strip():
        raise SecretFileError(f"{file_env} ({path}) is empty")
    if is_placeholder_secret(value):
        raise SecretFileError(f"{file_env} ({path}) contains an example placeholder")
    return value


def get_secret(
    name: str,
    default: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Return ``NAME`` from ``NAME_FILE`` when configured, else from env.

    A configured but missing/unreadable/empty/placeholder file fails closed
    (raises :class:`SecretFileError`) rather than silently falling back to an
    env var. An empty ``NAME_FILE`` value is treated as unset.
    """
    env = os.environ if environ is None else environ
    file_path = (env.get(f"{name}_FILE") or "").strip()
    if file_path:
        return _read_secret_file(name, file_path)

    value = env.get(name)
    if value is None or value == "":
        return default
    if is_placeholder_secret(value):
        raise SecretError(f"{name} is still set to an example placeholder")
    return value


def require_secret(
    name: str,
    *,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Return a required secret or raise :class:`MissingSecretError`."""
    value = get_secret(name, environ=environ)
    if value is None or not value.strip():
        raise MissingSecretError(f"{name} is not set (provide {name} or {name}_FILE)")
    return value
