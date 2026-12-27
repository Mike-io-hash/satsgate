"""Best-effort compare of a running local proxy's price with the saved file.

A probe that errors or times out changes nothing. It never fails the command that asked.
"""

from __future__ import annotations

from typing import Any

import httpx


def concrete_priced_route(routes: list[dict[str, Any]] | None) -> tuple[str, int] | None:
    """The first concrete priced HTTP route (no wildcard) and its file price, in sats."""
    for route in routes or []:
        if not isinstance(route, dict) or route.get("kind") == "mcp":
            continue
        path = str(route.get("path") or "")
        if not path.startswith("/") or any(mark in path for mark in "*?["):
            continue
        price = route.get("price_sats")
        if isinstance(price, bool) or not isinstance(price, int) or price <= 0:
            continue
        return path, price
    return None


def probe_live_sats(host: str, port: int, path: str, *, transport: Any = None) -> int | None:
    """The unpaid 402's amount, or None when the proxy did not answer with one."""
    shown = f"[{host}]" if ":" in host else host
    try:
        with httpx.Client(timeout=1.5, transport=transport) as http:
            response = http.get(f"http://{shown}:{port}{path}")
        body = response.json()
    except (httpx.HTTPError, ValueError, OSError, TypeError):
        return None
    if response.status_code != 402 or not isinstance(body, dict):
        return None
    live = body.get("amount_sats", body.get("price_sats"))
    if isinstance(live, bool) or not isinstance(live, int):
        return None
    return live


def mismatch_sentence(path: str, live_sats: int, file_sats: int, *, older: bool = False) -> str:
    if older:
        return (
            f"! The running proxy still charges {live_sats} sats for {path}; the file says {file_sats}. Restart it to apply."
        )
    return (
        f"! The running proxy still charges {live_sats} sats for {path}; the file says {file_sats}. "
        "The current proxy applies the saved price automatically."
    )


def note_mismatch(warnings: list[str], routes: list[dict[str, Any]] | None, host: str, port: int, *, transport: Any = None) -> str | None:
    """Append restart_to_apply when the live price differs. Returns the human sentence, or None."""
    picked = concrete_priced_route(routes)
    if picked is None:
        return None
    path, file_sats = picked
    live = probe_live_sats(host, port, path, transport=transport)
    if live is None or live == file_sats:
        return None
    older = _proxy_is_older(host, port, transport=transport)
    if older and "restart_to_apply" not in warnings:
        warnings.append("restart_to_apply")
    return mismatch_sentence(path, live, file_sats, older=older)


def _proxy_is_older(host: str, port: int, *, transport: Any = None) -> bool:
    shown = f"[{host}]" if ":" in host else host
    try:
        with httpx.Client(timeout=1.5, transport=transport) as http:
            response = http.get(f"http://{shown}:{port}/healthz")
        body = response.json()
    except (httpx.HTTPError, ValueError, OSError, TypeError):
        return False
    version = str(body.get("version") or "") if isinstance(body, dict) else ""
    parts = []
    for piece in version.split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    if not parts:
        return False
    return tuple(parts) < (0, 22, 0)
