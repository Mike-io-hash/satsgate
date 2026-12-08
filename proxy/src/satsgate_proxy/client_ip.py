"""Buyer address for the proxy.

Same forwarding rule as the core: X-Forwarded-For counts only when the TCP
peer is listed in this proxy's trusted_proxies. The core applies that rule
again to X-Satsgate-Buyer-Ip, using the proxy's egress address.

On Fly.io (server.platform: auto, the default) the buyer address comes from
the Fly-Client-IP header, and only when the TCP peer is Fly's own proxy
(172.16.0.0/12). X-Forwarded-For is never read for this: a value the client
sends is kept at its left. An explicit trusted_proxies list always wins.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping

PLATFORMS = ("auto", "off")
# Fly's proxy reaches the machine from this private IPv4 block.
FLY_PROXY_NETWORK = ipaddress.ip_network("172.16.0.0/12")
FLY_CLIENT_IP_HEADER = "fly-client-ip"


def _parse_trusted(raw: str) -> tuple[set[str], list[ipaddress.IPv4Network | ipaddress.IPv6Network]]:
    literals: set[str] = set()
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for part in (raw or "").split(","):
        item = part.strip()
        if not item:
            continue
        if item in {"*", "0.0.0.0/0", "::/0"}:
            continue
        try:
            if "/" in item:
                networks.append(ipaddress.ip_network(item, strict=False))
            else:
                literals.add(str(ipaddress.ip_address(item)))
        except ValueError:
            if len(item) <= 64:
                literals.add(item)
    return literals, networks


def _is_trusted(
    peer: str,
    literals: set[str],
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> bool:
    if peer in literals:
        return True
    try:
        addr = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return any(addr in network for network in networks)


def _valid_ip(value: str) -> str | None:
    text = value.strip()
    if not text:
        return None
    if text.startswith("["):
        end = text.find("]")
        if end == -1:
            return None
        text = text[1:end]
    elif text.count(":") == 1 and "." in text:
        host, _, port = text.rpartition(":")
        if port.isdigit():
            text = host
    try:
        return str(ipaddress.ip_address(text.split("%", 1)[0]))
    except ValueError:
        return None


def resolve_client_ip(*, peer: str | None, forwarded_for: str | None, trusted_proxies: str) -> str:
    """Return the address that should own this request's buyer bucket."""
    peer_text = (peer or "").strip() or "unknown"
    if len(peer_text) > 64:
        peer_text = "unknown"

    literals, networks = _parse_trusted(trusted_proxies)
    if not _is_trusted(peer_text, literals, networks):
        return peer_text

    parts = [part.strip() for part in (forwarded_for or "").split(",") if part.strip()]
    for hop in reversed(parts):
        ip = _valid_ip(hop)
        if ip is None:
            continue
        if not _is_trusted(ip, literals, networks):
            return ip
    return peer_text


def client_ip_source(platform: str, trusted_proxies: str, environ: Mapping[str, str]) -> str:
    """Where the buyer address comes from: "trusted_proxies", "fly" or "peer"."""
    if trusted_proxies.strip():
        return "trusted_proxies"
    if platform == "auto" and (environ.get("FLY_APP_NAME") or "").strip():
        return "fly"
    return "peer"


CLIENT_IP_LINES = {
    "fly": "client ip: fly (Fly-Client-IP from the Fly proxy)",
    "trusted_proxies": "client ip: trusted_proxies (X-Forwarded-For from the listed proxies)",
    "peer": "client ip: peer",
}


def fly_client_ip(*, peer: str | None, header: str | None) -> str | None:
    """The Fly-Client-IP value, canonical, when the TCP peer is Fly's proxy; else None."""
    try:
        addr = ipaddress.ip_address((peer or "").strip())
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if addr not in FLY_PROXY_NETWORK:
        return None
    text = (header or "").strip()
    if not text or len(text) > 64:
        return None
    try:
        client = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(client, ipaddress.IPv6Address) and client.ipv4_mapped is not None:
        client = client.ipv4_mapped
    return str(client)


def buyer_ip_for_core(
    *,
    peer: str | None,
    forwarded_for: str | None,
    trusted_proxies: str,
    source: str = "peer",
    fly_header: str | None = None,
) -> str | None:
    """Canonical IP to send as X-Satsgate-Buyer-Ip, or None when it is not an IP.

    A non-IP peer such as the test client is omitted. The core rejects a
    non-IP value when the caller is trusted, and ignores the header otherwise.
    With source "fly", Fly-Client-IP is used when the peer is Fly's proxy;
    any other request falls back to the peer.
    """
    if source == "fly":
        from_fly = fly_client_ip(peer=peer, header=fly_header)
        if from_fly is not None:
            return from_fly
    resolved = resolve_client_ip(peer=peer, forwarded_for=forwarded_for, trusted_proxies=trusted_proxies)
    try:
        return str(ipaddress.ip_address(resolved))
    except ValueError:
        return None
