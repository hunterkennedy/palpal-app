import asyncio
import ipaddress
import socket
from urllib.parse import urlparse

VALID_SITES = ("youtube", "patreon", "rss")

_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
}

_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
}

_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")


class InvalidSourceUrl(ValueError):
    pass


def _is_blocked_address(ip_text: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    return not addr.is_global or addr.is_multicast


def validate_source_url_syntax(site: str, url: str) -> str:
    """Validate a source URL's scheme/host without doing network I/O."""
    if site not in VALID_SITES:
        raise InvalidSourceUrl("site must be youtube, patreon, or rss")
    url = (url or "").strip()
    if not url:
        raise InvalidSourceUrl("A URL is required")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise InvalidSourceUrl("URL must use http or https")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise InvalidSourceUrl("URL must include a hostname")

    # Literal IP addresses are only acceptable if globally routable.
    if _is_blocked_address(host):
        raise InvalidSourceUrl("URL host must be a public address")

    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_SUFFIXES):
        raise InvalidSourceUrl("URL host is not allowed")

    if site == "youtube":
        if host not in _YOUTUBE_HOSTS:
            raise InvalidSourceUrl("YouTube sources must point at a youtube.com or youtu.be URL")
    elif site == "patreon":
        if host != "patreon.com" and not host.endswith(".patreon.com"):
            raise InvalidSourceUrl("Patreon sources must point at a patreon.com URL")
    return url


def _resolve_host(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return []
    addresses: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            addresses.append(str(sockaddr[0]))
    return addresses


async def validate_source_url(site: str, url: str) -> str:
    """Syntax validation plus a best-effort DNS check for non-allowlisted hosts.

    Allowlisted YouTube/Patreon hosts skip DNS. For arbitrary RSS hosts we
    resolve and reject any private/loopback/link-local result. Resolution
    failure is tolerated (the worker will simply fail to fetch an unresolvable
    host) so offline test environments and temporarily unavailable DNS do not
    block legitimate sources.
    """
    url = validate_source_url_syntax(site, url)
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if site == "youtube" or site == "patreon":
        return url
    try:
        addresses = await asyncio.wait_for(asyncio.to_thread(_resolve_host, host), timeout=2.0)
    except (asyncio.TimeoutError, OSError):
        return url
    for address in addresses:
        if _is_blocked_address(address):
            raise InvalidSourceUrl("URL host resolves to a non-public address")
    return url
