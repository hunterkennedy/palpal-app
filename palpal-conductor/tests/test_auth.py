import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

import auth


@pytest.mark.asyncio
async def test_admin_token_requires_matching_key(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "expected-admin-key")

    ok = HTTPAuthorizationCredentials(scheme="Bearer", credentials="expected-admin-key")
    assert await auth.verify_admin_token(ok) == "expected-admin-key"

    bad = HTTPAuthorizationCredentials(scheme="Bearer", credentials="wrong-admin-key")
    with pytest.raises(HTTPException) as exc:
        await auth.verify_admin_token(bad)
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_worker_key_requires_matching_key(monkeypatch):
    monkeypatch.setenv("BLURB_API_KEY", "expected-worker-key")

    assert await auth.verify_worker_key("expected-worker-key") == "expected-worker-key"
    with pytest.raises(HTTPException) as exc:
        await auth.verify_worker_key("wrong-worker-key")
    assert exc.value.status_code == 401
