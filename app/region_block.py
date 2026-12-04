"""Region block: the country list (SATSGATE_GEOBLOCK_COUNTRIES) and known Tor exits.

Seller side: the address of the caller (the seller's browser, CLI or server)
on sign-up, credit quotes, site create/update/origin check, route create/update,
payout changes (Lightning Address, EVM challenge/verify, connect link) and every
core paywall call. Answer: 451 ``region_unavailable`` with a next step.

Buyer side: the end buyer's address on every 402 and every payment or receipt
check. It comes from a trusted proxy (the hosted gate) as X-Satsgate-Buyer-Ip,
or, for a self-hosted proxy, protect() or the SDK, as a reported address
(X-Satsgate-Buyer-Ip from an untrusted peer, or X-Satsgate-Reported-Buyer-Ip,
which the hosted Caddy copies from the stripped header). A reported address is
used only to refuse. It never sets buyer limits or ``buyer_ip_accepted``. No
address means nothing to check. Answer: 451 ``buyer_region_unavailable``,
neutral; proxies show the buyer ``region_unavailable``, "Not available in your
region."

Everything is off while the country list is empty. With the list set, a
missing GeoIP database fails closed at every point (503 ``geoblock_unavailable``).
A missing Tor list fails open (see tor_exits). A blocked action is refused on
its own: the account is not paused or marked. Each refusal is recorded in
``region_block_events`` with a keyed hash of the truncated address only.
"""

from __future__ import annotations

import logging
import time

from fastapi import Request
from fastapi.responses import JSONResponse

from . import config, geoblock, tor_exits
from .client_ip import _valid_ip, buyer_ip_from_trusted_proxy, hash_buyer_ip, peer_is_trusted, resolve_client_ip
from .db import _connect

log = logging.getLogger("satsgate.region_block")

SELLER_ERROR = "region_unavailable"
BUYER_ERROR = "buyer_region_unavailable"
BUYER_PUBLIC_ERROR = "region_unavailable"
BUYER_REGION_MESSAGE = "Not available in your region."
REPORTED_HEADER = "x-satsgate-reported-buyer-ip"
_DEDUPE_SECONDS = 600
_KEEP_SECONDS = 90 * 86400
_NO_STORE = {"Cache-Control": "no-store"}


def seller_message() -> str:
    terms = config.TERMS_URL or "https://satsgate.org/terms"
    return f"Requests from this region or from Tor aren't accepted. See {terms}"


def enabled() -> bool:
    return bool(config.GEOBLOCK_COUNTRIES)


def verdict(ip: str | None) -> tuple[str, str | None] | None:
    """("tor", None) or ("country", code) when refused. Raises GeoblockUnavailable."""
    if not enabled() or not ip or ip == "unknown":
        return None
    if tor_exits.is_exit(ip):
        return ("tor", None)
    code = geoblock.blocked_country(ip)
    if code is not None:
        return ("country", code)
    return None


def caller_ip(request: Request) -> str:
    return resolve_client_ip(
        peer=request.client.host if request.client else None,
        forwarded_for=request.headers.get("x-forwarded-for"),
        trusted_proxies=config.TRUSTED_PROXIES,
    )


def _reported(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text or len(text) > 128:
        return None
    return _valid_ip(text)


def buyer_ips(request: Request, header: str | None) -> list[str]:
    """Every buyer address to screen. Trusted first, then reported ones."""
    peer = request.client.host if request.client else None
    found: list[str] = []
    try:
        trusted = buyer_ip_from_trusted_proxy(peer=peer, header=header, trusted_proxies=config.TRUSTED_PROXIES)
    except ValueError:
        trusted = None
    if trusted:
        found.append(trusted)
    elif header and not peer_is_trusted(peer, config.TRUSTED_PROXIES):
        ip = _reported(header)
        if ip:
            found.append(ip)
    ip = _reported(request.headers.get(REPORTED_HEADER))
    if ip and ip not in found:
        found.append(ip)
    return found


def _unavailable() -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={"ok": False, "error": "geoblock_unavailable"},
        headers=_NO_STORE,
    )


def _record(*, side: str, reason: str, country: str | None, surface: str, client_id: int | None, ip: str) -> None:
    try:
        ip_hash = hash_buyer_ip(ip, secret=config.MACAROON_SECRET)
    except ValueError:
        ip_hash = None
    now = int(time.time())
    try:
        with _connect(config.DB_PATH) as conn:
            recent = conn.execute(
                """
                SELECT 1 FROM region_block_events
                WHERE side = ? AND surface = ? AND COALESCE(client_id, 0) = ? AND COALESCE(ip_hash, '') = ?
                  AND created_at >= ?
                LIMIT 1
                """,
                (side, surface, int(client_id or 0), ip_hash or "", now - _DEDUPE_SECONDS),
            ).fetchone()
            if recent is None:
                conn.execute(
                    """
                    INSERT INTO region_block_events(created_at, side, reason, country, surface, client_id, ip_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (now, side, reason, country, surface, client_id, ip_hash),
                )
            conn.execute("DELETE FROM region_block_events WHERE created_at < ?", (now - _KEEP_SECONDS,))
    except Exception:  # noqa: BLE001
        log.warning("region block event was not recorded (surface %s)", surface)
    log.info("region block side=%s reason=%s surface=%s", side, reason, surface)


def seller_block(request: Request, *, surface: str, client_id: int | None = None) -> JSONResponse | None:
    """451 for the seller's own address, or None when the action may continue."""
    if not enabled():
        return None
    ip = caller_ip(request)
    try:
        geoblock.ensure_ready()
        found = verdict(ip)
    except geoblock.GeoblockUnavailable:
        return _unavailable()
    if found is None:
        return None
    reason, country = found
    _record(side="seller", reason=reason, country=country, surface=surface, client_id=client_id, ip=ip)
    message = seller_message()
    return JSONResponse(
        status_code=451,
        content={"ok": False, "error": SELLER_ERROR, "detail": message, "hint": message},
        headers=_NO_STORE,
    )


def buyer_block(
    request: Request, header: str | None, *, surface: str, client_id: int | None
) -> JSONResponse | None:
    """Neutral 451 for the end buyer's address, or None."""
    if not enabled():
        return None
    try:
        geoblock.ensure_ready()
        for ip in buyer_ips(request, header):
            found = verdict(ip)
            if found is not None:
                reason, country = found
                _record(side="buyer", reason=reason, country=country, surface=surface, client_id=client_id, ip=ip)
                return JSONResponse(
                    status_code=451,
                    content={"ok": False, "error": BUYER_ERROR, "detail": BUYER_REGION_MESSAGE},
                    headers=_NO_STORE,
                )
    except geoblock.GeoblockUnavailable:
        return _unavailable()
    return None


def paywall_block(
    request: Request, header: str | None, *, surface: str, client_id: int, seller: bool = True
) -> JSONResponse | None:
    """Core paywall call: the seller's server first (public routes only), then the buyer."""
    if seller:
        refused = seller_block(request, surface=surface, client_id=client_id)
        if refused is not None:
            return refused
    return buyer_block(request, header, surface=surface, client_id=client_id)


def counts(now: int | None = None) -> dict:
    """For GET /v1/admin/compliance. Counts only; no address, no hash."""
    clock = int(time.time()) if now is None else int(now)
    since = clock - 86400
    with _connect(config.DB_PATH) as conn:
        rows = conn.execute(
            "SELECT side, COUNT(*) AS n FROM region_block_events WHERE created_at >= ? GROUP BY side",
            (since,),
        ).fetchall()
        sellers = conn.execute(
            """
            SELECT COUNT(DISTINCT client_id) AS n FROM region_block_events
            WHERE created_at >= ? AND side = 'seller' AND client_id IS NOT NULL
            """,
            (since,),
        ).fetchone()
    by_side = {"seller": 0, "buyer": 0}
    for row in rows:
        by_side[str(row["side"])] = int(row["n"])
    return {"region_blocks_24h": by_side, "region_blocked_accounts_24h": int(sellers["n"])}
