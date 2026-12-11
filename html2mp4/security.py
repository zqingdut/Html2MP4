from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


class SSRFBlockedError(ValueError):
    """Raised when a URL resolves to a disallowed private, loopback, or metadata IP."""


_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
    "instance-data",
}


def is_ip_blocked(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_public_url(url: str) -> str:
    """Validate that a URL is http/https and resolves strictly to public IP addresses."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise SSRFBlockedError(f"Unsupported URL scheme: {parsed.scheme!r}")
    if not parsed.hostname:
        raise SSRFBlockedError("URL missing hostname")

    host = parsed.hostname.lower().rstrip(".")
    if host in _BLOCKED_HOSTNAMES or host.endswith(".internal") or host.endswith(".local"):
        raise SSRFBlockedError(f"Blocked internal hostname: {host}")

    # Direct IP literal check
    try:
        ipaddress.ip_address(host)
        if is_ip_blocked(host):
            raise SSRFBlockedError(f"Blocked private/reserved IP: {host}")
        return url
    except ValueError:
        pass

    # DNS resolution check (all returned A/AAAA records must be public)
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"DNS lookup failed for {host}: {exc}") from exc

    if not infos:
        raise SSRFBlockedError(f"No DNS records resolved for {host}")

    for _, _, _, _, sockaddr in infos:
        ip_str = sockaddr[0]
        if is_ip_blocked(ip_str):
            raise SSRFBlockedError(f"Hostname {host} resolved to blocked IP {ip_str}")

    return url
