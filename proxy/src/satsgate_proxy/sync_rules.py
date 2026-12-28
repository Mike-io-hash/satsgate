"""Decide whether a local config file or the server revision wins on the first sync."""

from __future__ import annotations

from pathlib import Path
from typing import Any

ALWAYS_FREE = ("/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico")


def usdc_mode(value: object) -> str:
    text = str(value or "off")
    if text in {"on", "live"}:
        return "live"
    if text == "test":
        return "test"
    return "off"


def fingerprint(document: dict[str, Any] | None) -> tuple[Any, ...] | None:
    if not isinstance(document, dict):
        return None
    kind_hint = "mcp" if document.get("kind") == "mcp" else "api"
    routes: list[tuple[str, int]] = []
    for item in document.get("routes") or []:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        try:
            price = int(item.get("price_sats") or 0)
        except (TypeError, ValueError):
            continue
        path = str(item["path"])
        if kind_hint != "mcp" and path.startswith("/"):
            parts = path.split("/")[1:]
            path = "/" + "/".join("*" if part.startswith("{") and part.endswith("}") else part for part in parts)
        routes.append((path, price))
    routes.sort()
    default = document.get("default_price_sats")
    try:
        default_price = 20 if default is None else int(default)
    except (TypeError, ValueError):
        default_price = 20
    service = str(document.get("service_url") or "").rstrip("/")
    if "://" in service:
        from urllib.parse import urlsplit

        parts = urlsplit(service)
        if parts.scheme and parts.netloc:
            service = f"{parts.scheme}://{parts.netloc}"
    return (
        str(document.get("kind") or "api"),
        service,
        usdc_mode(document.get("usdc")),
        default_price,
        tuple(routes),
    )


def decide_without_digest(
    *,
    local: dict[str, Any] | None,
    server: dict[str, Any] | None,
    owned: bool | None,
    file_mtime: int | None,
    updated_at: int | None,
) -> str:
    """Return upload, apply, or record for a first sync with no stored digest."""
    if local is None:
        return "skip"
    if server is None or fingerprint(local) == fingerprint(server):
        return "record"
    if owned is False:
        return "upload"
    if file_mtime is None:
        return "upload"
    if updated_at is None or file_mtime >= int(updated_at):
        return "upload"
    return "apply"


def carry_redetect(document: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
    """Keep custom prices and a free default when remote redetect publishes a new list."""
    updated = dict(document)
    state = str(found.get("state") or "pending_unreachable")
    if not found.get("ok"):
        updated["detection"] = state
        return updated
    default = document.get("default_price_sats")
    try:
        default_price = 20 if default is None else int(default)
    except (TypeError, ValueError):
        default_price = 20
    kind = "mcp" if document.get("kind") == "mcp" else "api"

    def _norm(path: str) -> str:
        if kind == "mcp" or not path.startswith("/"):
            return path
        parts = path.split("/")[1:]
        return "/" + "/".join("*" if part.startswith("{") and part.endswith("}") else part for part in parts)

    old: dict[str, int] = {}
    for item in document.get("routes") or []:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        try:
            old[_norm(str(item["path"]))] = int(item.get("price_sats") or 0)
        except (TypeError, ValueError):
            continue
    published: set[str] = set()
    routes: list[dict[str, Any]] = []
    for item in found.get("routes") or []:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        path = _norm(str(item["path"]))
        if path in published:
            continue
        published.add(path)
        if path in old:
            price = old[path]
        elif kind == "api" and path in ALWAYS_FREE:
            price = 0
        else:
            price = default_price
        routes.append({"path": path, "price_sats": price})
    for path, price in old.items():
        if price <= 0 and path not in published and path not in ALWAYS_FREE:
            routes.append({"path": path, "price_sats": 0})
    updated["routes"] = routes
    updated["default_price_sats"] = default_price
    updated["detection"] = "ok"
    updated["usdc"] = document.get("usdc") or "off"
    updated["service_url"] = document.get("service_url")
    updated["mode"] = document.get("mode")
    updated["kind"] = kind
    return updated


def file_mtime(path: Path) -> int | None:
    try:
        return int(path.stat().st_mtime)
    except OSError:
        return None
