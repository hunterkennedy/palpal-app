import os

# Values that are obviously still example defaults. Anything starting with one
# of these prefixes, or matching a bare weak value, is rejected at startup so a
# copy-paste .env deployment cannot silently run with public-Internet secrets.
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

_MIN_SECRET_LENGTH = 16


def is_placeholder_secret(value: str | None) -> bool:
    if value is None:
        return True
    cleaned = value.strip().lower()
    if not cleaned:
        return True
    if cleaned in _PLACEHOLDER_VALUES:
        return True
    return any(cleaned.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES)


def validate_startup_config(environ: dict[str, str] | None = None) -> None:
    """Fail fast if required secrets are missing, weak, or example placeholders.

    Called once from the app lifespan so a misconfigured deployment stops at
    boot instead of accepting requests with a known secret.
    """
    env = os.environ if environ is None else environ
    errors: list[str] = []

    for name in ("CONDUCTOR_ADMIN_KEY", "BLURB_API_KEY"):
        value = env.get(name)
        if is_placeholder_secret(value):
            errors.append(f"{name} is missing or still set to an example placeholder")
        elif len(value) < _MIN_SECRET_LENGTH:
            errors.append(f"{name} must be at least {_MIN_SECRET_LENGTH} characters")

    database_url = env.get("DATABASE_URL", "")
    if is_placeholder_secret(database_url) or "changeme" in database_url.lower():
        errors.append("DATABASE_URL is missing or still contains an example placeholder")

    b2_disabled = env.get("B2_DISABLED", "").strip().lower() in ("1", "true", "yes", "on")
    if not b2_disabled:
        for name in ("B2_ENDPOINT_URL", "B2_KEY_ID", "B2_APP_KEY", "B2_BUCKET"):
            if is_placeholder_secret(env.get(name)):
                errors.append(f"{name} is missing or still an example placeholder unless B2_DISABLED=true")

    if errors:
        raise RuntimeError(
            "Refusing to start with insecure configuration:\n  - "
            + "\n  - ".join(errors)
        )
