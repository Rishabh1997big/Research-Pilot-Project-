"""RA4: SSRF guard. The reader only ever connects to public internet addresses.

    ok, reason = is_public_url("http://169.254.169.254/latest/meta-data")   # (False, "...link-local...")

Rules: http or https only; no user name or password in the URL; the host must not be localhost and every address it
resolves to must be a public one (not loopback, private, link-local - which includes the cloud metadata address
169.254.169.254 -, multicast, reserved or unspecified, IPv4 and IPv6). The reader checks again after every redirect,
so a public page cannot bounce it to an internal address.

Reasons are short codes: "host_not_found" means DNS failed (the page is broken, not unsafe); everything else means
the URL is unsafe.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

Resolver = Callable[[str], list[str]]

HOST_NOT_FOUND = "host_not_found"


def system_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def is_public_url(url: str, resolver: Resolver | None = None, resolve: bool = True) -> tuple[bool, str]:
    """(True, "") for a public http(s) URL. With resolve=False only the URL itself is checked (no DNS lookup)."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return False, "malformed_url"
    if parts.scheme.lower() not in ("http", "https"):
        return False, "scheme_not_allowed"
    if parts.username is not None or parts.password is not None:
        return False, "credentials_in_url"
    if not host:
        return False, "no_host"
    host = host.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return False, "localhost"

    try:
        addresses = [str(ipaddress.ip_address(host))]
    except ValueError:
        if not resolve:
            return True, ""
        try:
            addresses = (resolver or system_resolver)(host)
        except (OSError, UnicodeError):
            return False, HOST_NOT_FOUND
        if not addresses:
            return False, HOST_NOT_FOUND

    for address in addresses:
        reason = _private_reason(address)
        if reason:
            return False, reason
    return True, ""


def connected_to_public_address(response: Any) -> bool:
    """False when the connection behind `response` went to a private address.

    is_public_url() checks the addresses a host name resolves to, but the HTTP client resolves the name again when it
    connects. A host that answers DNS with a public address first and 127.0.0.1 a moment later (DNS rebinding) passes
    the check and still reaches the private address. This looks at the address actually connected to, so such a
    response is never read. (Transports without a network stream, such as test transports, count as public.)"""
    stream = getattr(response, "extensions", {}).get("network_stream")
    if stream is None:
        return True
    try:
        peer = stream.get_extra_info("server_addr")
    except Exception:  # noqa: BLE001 - an unknown stream type: nothing to check
        return True
    if not peer:
        return True
    return not _private_reason(str(peer[0]))


def _private_reason(address: str) -> str:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return "bad_address"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    checks = (
        ("loopback", ip.is_loopback),
        ("private_address", ip.is_private),
        ("link_local", ip.is_link_local),
        ("multicast", ip.is_multicast),
        ("reserved", ip.is_reserved),
        ("unspecified", ip.is_unspecified),
        ("not_global", not ip.is_global),
    )
    return next((name for name, hit in checks if hit), "")
