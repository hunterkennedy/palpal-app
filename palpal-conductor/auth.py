import secrets

from fastapi import Header, HTTPException, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

import secret_files

_bearer = HTTPBearer()


def _constant_time_equals(provided: str, expected: str) -> bool:
    """Compare header values as bytes so non-ASCII input returns False instead of raising."""
    try:
        return secrets.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))
    except UnicodeEncodeError, TypeError:
        return False


def _required_secret(name: str) -> str:
    try:
        expected = secret_files.get_secret(name)
    except secret_files.SecretError:
        expected = None
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Server authentication is not configured",
        )
    return expected


async def verify_admin_token(
    credentials: HTTPAuthorizationCredentials = Security(_bearer),
) -> str:
    """FastAPI dependency: validates the Bearer token matches CONDUCTOR_ADMIN_KEY."""
    expected = _required_secret("CONDUCTOR_ADMIN_KEY")
    if not _constant_time_equals(credentials.credentials, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
        )
    return credentials.credentials


async def verify_worker_key(
    x_api_key: str = Header(..., alias="X-API-Key"),
) -> str:
    """FastAPI dependency: validates the X-API-Key header matches BLURB_API_KEY."""
    expected = _required_secret("BLURB_API_KEY")
    if not _constant_time_equals(x_api_key, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
        )
    return x_api_key
