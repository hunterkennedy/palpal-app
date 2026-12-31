import httpx
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

import auth
import config
import main
import redaction
import url_validation
from tests.conftest import TEST_SOURCE_URL_ENCRYPTION_KEY
from tests.fakes import FakePool


def test_startup_config_rejects_placeholders_and_weak_secrets():
    base = {
        "DATABASE_URL": "postgresql://palpal:realpassword123@localhost:5432/palpal",
        "CONDUCTOR_ADMIN_KEY": "a" * 20,
        "BLURB_API_KEY": "b" * 20,
        "SOURCE_URL_ENCRYPTION_KEY": TEST_SOURCE_URL_ENCRYPTION_KEY,
        "B2_DISABLED": "true",
    }
    config.validate_startup_config(base)

    with pytest.raises(RuntimeError, match="CONDUCTOR_ADMIN_KEY"):
        config.validate_startup_config({**base, "CONDUCTOR_ADMIN_KEY": "changeme-admin-secret"})
    with pytest.raises(RuntimeError, match="BLURB_API_KEY"):
        config.validate_startup_config({**base, "BLURB_API_KEY": "short"})
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        config.validate_startup_config(
            {**base, "DATABASE_URL": "postgresql://palpal:changeme@localhost/palpal"}
        )
    # B2 transcript credentials are no longer required by conductor.
    config.validate_startup_config(
        {key: value for key, value in base.items() if not key.startswith("B2_")}
    )


@pytest.mark.asyncio
async def test_auth_rejects_non_ascii_header_without_500(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_ADMIN_KEY", "expected-admin-key")
    monkeypatch.setenv("BLURB_API_KEY", "expected-worker-key")
    with pytest.raises(HTTPException) as admin_exc:
        await auth.verify_admin_token(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="é")
        )
    assert admin_exc.value.status_code == 401
    with pytest.raises(HTTPException) as worker_exc:
        await auth.verify_worker_key("é")
    assert worker_exc.value.status_code == 401


def test_csv_cells_neutralize_formula_injection():
    assert main._csv_safe_cell("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    assert main._csv_safe_cell("+cmd|' /C calc'!A0") == "'+cmd|' /C calc'!A0"
    assert main._csv_safe_cell("  @evil") == "'  @evil"
    assert main._csv_safe_cell("-1") == "'-1"
    assert main._csv_safe_cell("normal title") == "normal title"
    assert main._csv_safe_cell(None) is None


@pytest.mark.asyncio
async def test_source_url_validation_blocks_ssrf_and_wrong_hosts():
    assert (
        await url_validation.validate_source_url("youtube", "https://youtu.be/abc123?list=PL99")
        == "https://youtu.be/abc123?list=PL99"
    )
    assert (
        await url_validation.validate_source_url("rss", "https://feeds.example/private?token=x")
        == "https://feeds.example/private?token=x"
    )

    bad_cases = [
        ("youtube", "https://evil.example/playlist"),
        ("patreon", "https://evil.example/c/123"),
        ("rss", "http://169.254.169.254/latest/meta-data/"),
        ("rss", "http://127.0.0.1:8000/admin"),
        ("rss", "http://[::1]/"),
        ("rss", "http://localhost/feed.xml"),
        ("rss", "http://metadata.google.internal/"),
        ("rss", "ftp://feeds.example/feed"),
        ("rss", "file:///etc/passwd"),
    ]
    for site, url in bad_cases:
        with pytest.raises(url_validation.InvalidSourceUrl):
            await url_validation.validate_source_url(site, url)


def test_redact_text_urls_strips_credentials_paths_and_query_tokens():
    text = (
        "failed fetching https://feeds.example/private/token123?token=supersecret "
        "and https://user:pass@example.com/feed?a=1&b=2"
    )
    cleaned = redaction.redact_text_urls(text)
    assert "supersecret" not in cleaned
    assert "token123" not in cleaned
    assert "user:pass" not in cleaned
    assert cleaned == (
        "failed fetching https://feeds.example/[redacted] and https://example.com/[redacted]"
    )
    assert redaction.redact_text_urls("https://www.youtube.com/watch?v=abc") == (
        "https://www.youtube.com/[redacted]"
    )
    assert redaction.redact_text_urls("plain message") == "plain message"
    assert redaction.redact_text_urls(None) == ""


def test_redact_text_urls_fails_closed_on_malformed_urls_and_ports():
    assert redaction.redact_text_urls("bad http://[::1/feed") == "bad [redacted]"
    assert redaction.redact_text_urls("bad http://example.com:99999/feed") == "bad [redacted]"
    assert redaction.redact_text_urls("bad http://example.com:abc/feed") == "bad [redacted]"
    assert (
        redaction.redact_text_urls("ok http://[2001:db8::1]:8080/private?token=x")
        == "ok http://[2001:db8::1]:8080/[redacted]"
    )
    assert redaction.redact_text_urls("http:///no-host") == "[redacted]"


def test_redact_text_urls_recurses_through_json_values():
    value = {
        "detail": "fetch https://feeds.example/private/token?x=1 failed",
        "nested": [{"error": "https://user:pass@example.com/a/b"}],
        "count": 3,
    }
    cleaned = redaction.redact_deep(value)
    assert "token" not in str(cleaned)
    assert "user:pass" not in str(cleaned)
    assert cleaned["count"] == 3
    assert cleaned["detail"] == "fetch https://feeds.example/[redacted] failed"


@pytest.mark.asyncio
async def test_worker_complete_rejects_invalid_json_before_marking_complete(monkeypatch):
    monkeypatch.setenv("BLURB_API_KEY", "worker-secret")
    pool = FakePool(fetchrow_results=[{"kind": "process", "payload": {}}])
    monkeypatch.setattr(main.db, "get_pool", lambda: pool)

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post(
            "/worker/jobs/00000000-0000-0000-0000-000000000001/complete",
            content=b"not-json",
            headers={"X-API-Key": "worker-secret", "Content-Type": "application/json"},
        )
    assert res.status_code == 400
    assert pool.fetchrow_calls == []


def test_normalize_youtube_url_encodes_playlist_value():
    assert main._normalize_youtube_url("https://youtu.be/abc?list=PL99") == (
        "https://www.youtube.com/playlist?list=PL99"
    )
    normalized = main._normalize_youtube_url("https://youtu.be/abc?list=PL%26injected%3D1")
    assert normalized == "https://www.youtube.com/playlist?list=PL%26injected%3D1"
