import os
from collections.abc import Mapping
from urllib.parse import urlsplit

import source_urls
from secret_files import (
    SecretError,
    get_secret,
    is_placeholder_secret,
)

# Re-exported for callers/tests that imported these from config previously.
__all__ = ["is_placeholder_secret", "validate_startup_config"]

_MIN_SECRET_LENGTH = 16


def _has_secret_source(env: Mapping[str, str], name: str) -> bool:
    return bool((env.get(name) or "").strip() or (env.get(f"{name}_FILE") or "").strip())


def _database_url_is_placeholder(value: str | None) -> bool:
    if is_placeholder_secret(value):
        return True
    assert value is not None
    lowered = value.lower()
    if "changeme" in lowered or "replace-with" in lowered or "replace_with" in lowered:
        return True
    try:
        password = urlsplit(value).password
    except ValueError:
        return True
    return password is not None and is_placeholder_secret(password)


def validate_startup_config(environ: Mapping[str, str] | None = None) -> None:
    """Fail fast if required secrets are missing, weak, or example placeholders.

    Supports both plain environment variables and ``*_FILE`` secret files (via
    :mod:`secret_files`), validating the resolved values in either case so a
    misconfigured deployment stops at boot instead of accepting requests with a
    known secret.
    """
    env = os.environ if environ is None else environ
    errors: list[str] = []

    for name in ("CONDUCTOR_ADMIN_KEY", "BLURB_API_KEY"):
        try:
            value = get_secret(name, environ=env)
        except SecretError as exc:
            errors.append(str(exc))
            continue
        if is_placeholder_secret(value):
            errors.append(f"{name} is missing or still set to an example placeholder")
        elif len(value or "") < _MIN_SECRET_LENGTH:
            errors.append(f"{name} must be at least {_MIN_SECRET_LENGTH} characters")

    try:
        database_url = get_secret("DATABASE_URL", environ=env)
    except SecretError as exc:
        errors.append(str(exc))
        database_url = None
    if _database_url_is_placeholder(database_url):
        errors.append("DATABASE_URL is missing or still contains an example placeholder")

    try:
        source_urls.get_key(environ=env)
    except source_urls.SourceUrlError as exc:
        errors.append(str(exc))

    if _has_secret_source(env, "MIGRATION_DATABASE_URL"):
        try:
            migration_url = get_secret("MIGRATION_DATABASE_URL", environ=env)
        except SecretError as exc:
            errors.append(str(exc))
        else:
            if _database_url_is_placeholder(migration_url):
                errors.append(
                    "MIGRATION_DATABASE_URL is missing or still contains an example placeholder"
                )

    try:
        b2_disabled_value = get_secret("B2_DISABLED", default="", environ=env)
    except SecretError as exc:
        errors.append(str(exc))
        b2_disabled_value = ""
    b2_disabled = (b2_disabled_value or "").strip().lower() in ("1", "true", "yes", "on")
    if not b2_disabled:
        for name in ("B2_ENDPOINT_URL", "B2_KEY_ID", "B2_APP_KEY", "B2_BUCKET"):
            try:
                value = get_secret(name, environ=env)
            except SecretError as exc:
                errors.append(str(exc))
                continue
            if is_placeholder_secret(value):
                errors.append(
                    f"{name} is missing or still an example placeholder unless B2_DISABLED=true"
                )

    if errors:
        raise RuntimeError(
            "Refusing to start with insecure configuration:\n  - " + "\n  - ".join(errors)
        )
