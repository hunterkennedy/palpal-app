"""SSRF hardening tests for source URL syntax and DNS validation."""

import pytest

import url_validation
from url_validation import InvalidSourceUrl


def test_syntax_rejects_malformed_urls_bad_ports_userinfo_and_invalid_chars():
    bad_urls = [
        "http://[::1",
        "https://[2001:db8::1/feed",
        "http://feeds.example:99999/feed",
        "http://feeds.example:65536/feed",
        "http://feeds.example:abc/feed",
        "http://feeds.example:0/feed",
        "https://user:pass@feeds.example/feed",
        "https://user@feeds.example/feed",
        "https://@feeds.example/feed",
        "https://feeds.example\\@evil.example/feed",
        "https://feeds.example/feed\nheader",
        "https://feeds.example/feed\x00",
        "https://feeds.example/feed with space",
        "ftp://feeds.example/feed",
        "file:///etc/passwd",
        "http:///missing-host",
        "",
    ]
    for url in bad_urls:
        with pytest.raises(InvalidSourceUrl):
            url_validation.validate_source_url_syntax("rss", url)


@pytest.mark.parametrize(
    "url",
    [
        "http://2130706433/feed",
        "http://0x7f000001/feed",
        "http://0x7f.0x0.0x0.0x1/feed",
        "http://127.1/feed",
        "http://127.0.1/feed",
        "http://0177.0.0.1/feed",
        "http://017700000001/feed",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/feed",
        "http://192.168.1.1/feed",
        "http://10.0.0.1/feed",
        "http://172.16.0.1/feed",
        "http://127.0.0.1/feed",
        "http://0.0.0.0/feed",
        "http://[::1]/feed",
        "http://[::ffff:127.0.0.1]/feed",
        "http://[::ffff:169.254.169.254]/feed",
        "http://[fd00::1]/feed",
        "http://[fe80::1]/feed",
    ],
)
def test_syntax_blocks_shorthand_and_non_public_ip_literals(url):
    with pytest.raises(InvalidSourceUrl):
        url_validation.validate_source_url_syntax("rss", url)


def test_syntax_allows_public_ips_and_allowlisted_hosts():
    assert (
        url_validation.validate_source_url_syntax("rss", "http://93.184.216.34/feed")
        == "http://93.184.216.34/feed"
    )
    assert (
        url_validation.validate_source_url_syntax("rss", "http://[2606:4700:4700::1111]/feed")
        == "http://[2606:4700:4700::1111]/feed"
    )
    assert (
        url_validation.validate_source_url_syntax("youtube", "https://youtu.be/abc?list=PL1")
        == "https://youtu.be/abc?list=PL1"
    )
    assert (
        url_validation.validate_source_url_syntax("patreon", "https://www.patreon.com/feed")
        == "https://www.patreon.com/feed"
    )
    with pytest.raises(InvalidSourceUrl):
        url_validation.validate_source_url_syntax("youtube", "https://evil.example/playlist")
    with pytest.raises(InvalidSourceUrl):
        url_validation.validate_source_url_syntax("patreon", "https://evil.example/feed")


@pytest.mark.asyncio
async def test_dns_failure_fails_closed_by_default(monkeypatch):
    monkeypatch.delenv("ALLOW_UNRESOLVED_RSS_HOSTS", raising=False)

    def unavailable(_host):
        raise OSError("DNS unavailable")

    monkeypatch.setattr(url_validation, "_resolve_host", unavailable)
    with pytest.raises(InvalidSourceUrl, match="could not be resolved"):
        await url_validation.validate_source_url("rss", "https://feeds.example/private")

    monkeypatch.setattr(url_validation, "_resolve_host", lambda _host: [])
    with pytest.raises(InvalidSourceUrl, match="could not be resolved"):
        await url_validation.validate_source_url("rss", "https://feeds.example/private")

    def timed_out(_host):
        raise TimeoutError("dns timeout")

    monkeypatch.setattr(url_validation, "_resolve_host", timed_out)
    with pytest.raises(InvalidSourceUrl, match="could not be resolved"):
        await url_validation.validate_source_url("rss", "https://feeds.example/private")


@pytest.mark.asyncio
async def test_dns_unresolved_override_is_opt_in_for_tests_only(monkeypatch):
    monkeypatch.setenv("ALLOW_UNRESOLVED_RSS_HOSTS", "true")

    def unavailable(_host):
        raise OSError("DNS unavailable")

    monkeypatch.setattr(url_validation, "_resolve_host", unavailable)
    assert (
        await url_validation.validate_source_url("rss", "https://feeds.example/private")
        == "https://feeds.example/private"
    )


@pytest.mark.asyncio
async def test_dns_private_resolution_always_rejected_even_with_override(monkeypatch):
    monkeypatch.setenv("ALLOW_UNRESOLVED_RSS_HOSTS", "true")
    monkeypatch.setattr(url_validation, "_resolve_host", lambda _host: ["127.0.0.1"])
    with pytest.raises(InvalidSourceUrl, match="non-public"):
        await url_validation.validate_source_url("rss", "https://feeds.example/private")

    monkeypatch.setattr(
        url_validation,
        "_resolve_host",
        lambda _host: ["93.184.216.34", "10.0.0.1"],
    )
    with pytest.raises(InvalidSourceUrl, match="non-public"):
        await url_validation.validate_source_url("rss", "https://feeds.example/private")


@pytest.mark.asyncio
async def test_dns_public_resolution_allowed(monkeypatch):
    monkeypatch.delenv("ALLOW_UNRESOLVED_RSS_HOSTS", raising=False)
    monkeypatch.setattr(url_validation, "_resolve_host", lambda _host: ["93.184.216.34"])
    assert (
        await url_validation.validate_source_url("rss", "https://feeds.example/private")
        == "https://feeds.example/private"
    )
