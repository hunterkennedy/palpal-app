import asyncio
import ipaddress
import os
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
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")


class InvalidSourceUrl(ValueError):
    pass


def _is_blocked_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(addr, ipaddress.IPv6Address) and (
        addr.ipv4_mapped is not None or addr.is_site_local
    ):
        return True
    if isinstance(addr, ipaddress.IPv4Address) and addr in _CGNAT_NETWORK:
        return True
    return (
        not addr.is_global
        or addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def _is_blocked_address(ip_text: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_text)
    except ValueError:
        # Resolved addresses must parse; fail closed if they do not.
        return True
    return _is_blocked_ip(addr)


def _looks_like_numeric_label(label: str) -> bool:
    if not label:
        return False
    lower = label.lower()
    if lower.startswith("0x"):
        return len(lower) > 2 and all(ch in "0123456789abcdef" for ch in lower[2:])
    return all(ch in "0123456789" for ch in label)


def _looks_like_noncanonical_ip(host: str) -> bool:
    """Detect shorthand/non-canonical numeric IPv4 forms.

    ``socket``/browsers accept forms such as ``2130706433``, ``0x7f000001``,
    ``127.1`` and ``0177.0.0.1`` as loopback. We reject every all-numeric/
    hex-dotted literal that is not already a canonical IP parsed above.
    """
    labels = host.split(".")
    return bool(labels) and all(_looks_like_numeric_label(label) for label in labels)


def _parse_host(site: str, url: str) -> tuple[str, str]:
    if site not in VALID_SITES:
        raise InvalidSourceUrl("site must be youtube, patreon, or rss")
    url = (url or "").strip()
    if not url:
        raise InvalidSourceUrl("A URL is required")
    if any(ch == "\\" or ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in url):
        raise InvalidSourceUrl("URL contains invalid characters")
    try:
        parsed = urlparse(url)
    except ValueError:
        raise InvalidSourceUrl("URL is malformed") from None
    if parsed.scheme.lower() not in ("http", "https"):
        raise InvalidSourceUrl("URL must use http or https")
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise InvalidSourceUrl("URL must not include credentials")
    try:
        port = parsed.port
        host = (parsed.hostname or "").strip().lower().rstrip(".")
    except ValueError:
        raise InvalidSourceUrl("URL host or port is invalid") from None
    if port is not None and not (1 <= port <= 65535):
        raise InvalidSourceUrl("URL port is invalid")
    if not host or len(host) > 253:
        raise InvalidSourceUrl("URL must include a valid hostname")

    # Literal IP addresses are only acceptable if globally routable.
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        addr = None
    if addr is not None:
        if _is_blocked_ip(addr):
            raise InvalidSourceUrl("URL host must be a public address")
    elif ":" in host or _looks_like_noncanonical_ip(host):
        raise InvalidSourceUrl("URL host must be a public address")

    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_SUFFIXES):
        raise InvalidSourceUrl("URL host is not allowed")

    if site == "youtube":
        if host not in _YOUTUBE_HOSTS:
            raise InvalidSourceUrl("YouTube sources must point at a youtube.com or youtu.be URL")
    elif site == "patreon" and host != "patreon.com" and not host.endswith(".patreon.com"):
        raise InvalidSourceUrl("Patreon sources must point at a patreon.com URL")
    return url, host


def validate_source_url_syntax(site: str, url: str) -> str:
    """Validate a source URL's scheme/host without doing network I/O."""
    validated, _host = _parse_host(site, url)
    return validated


def _resolve_host(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            addresses.append(str(sockaddr[0]))
    return addresses


async def validate_source_url(site: str, url: str) -> str:
    """Syntax validation plus a fail-closed DNS check for non-allowlisted hosts.

    Allowlisted YouTube/Patreon hosts skip DNS. For arbitrary RSS hosts we
    resolve and reject any private/loopback/link-local/CGNAT/metadata result.
    Resolution failure or timeout is rejected by default; tests/offline setups
    can opt into tolerating unresolvable hosts with
    ``ALLOW_UNRESOLVED_RSS_HOSTS=true``.

    Note: the worker (blurb) must still re-check the resolved address at
    connect time and re-validate every redirect hop; this conductor-side check
    cannot prevent DNS rebinding between validation and fetch.
    """
    url, host = _parse_host(site, url)
    if site in ("youtube", "patreon"):
        return url
    try:
        addresses = await asyncio.wait_for(asyncio.to_thread(_resolve_host, host), timeout=2.0)
    except TimeoutError, OSError, UnicodeError:
        addresses = []
    if not addresses:
        allow_unresolved = os.environ.get("ALLOW_UNRESOLVED_RSS_HOSTS", "").strip().lower()
        if allow_unresolved in ("1", "true", "yes"):
            return url
        raise InvalidSourceUrl("URL host could not be resolved")
    for address in addresses:
        if _is_blocked_address(address):
            raise InvalidSourceUrl("URL host resolves to a non-public address")
    return url
