"""Short cache of an approved site. Status is never cached.

The cache may hold the route's main price and which rails are enabled.
It must not hold a derived quote. That amount is locked on the challenge.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class GateRoute:
    path: str
    price_sats: int | None
    max_uses: int | None
    access_seconds: int | None
    price_currency: str = "sats"
    price_usd_atomic: int | None = None


def wildcard_prefix(pattern: str) -> str | None:
    """Directory prefix of a stored ``/prefix/*`` route.

    The star counts only when it is the whole final segment. ``/*`` alone
    is not a prefix wildcard. This copy matches core ``match_route``.
    """
    if not isinstance(pattern, str) or not pattern.endswith("/*") or pattern.count("*") != 1:
        return None
    prefix = pattern[:-2]
    if not prefix.startswith("/"):
        return None
    return prefix


def match_route(routes, path: str):
    """Exact path wins. Otherwise the longest matching prefix wildcard wins."""
    exact = None
    best = None
    best_len = -1
    for route in routes:
        stored = getattr(route, "path", None)
        if not isinstance(stored, str):
            continue
        if stored == path:
            exact = route
            continue
        prefix = wildcard_prefix(stored)
        if prefix is None:
            continue
        if path == prefix or path.startswith(prefix + "/"):
            if len(prefix) > best_len:
                best = route
                best_len = len(prefix)
    if exact is not None:
        return exact
    return best


@dataclass(frozen=True)
class CachedSite:
    slug: str
    client_id: int
    origin_url: str
    payee: str | None
    routes: tuple[GateRoute, ...]
    rail_lightning: bool = True
    rail_x402: bool = False
    x402_mode: str = ""

    def route(self, path: str) -> GateRoute | None:
        return match_route(self.routes, path)

    def resource(self, path: str) -> str:
        return f"gate:{self.slug}:{path}"


class SiteCache:
    def __init__(self, ttl_seconds: float) -> None:
        self.ttl_seconds = float(ttl_seconds)
        self._lock = threading.Lock()
        self._items: dict[str, tuple[float, CachedSite]] = {}

    def get(self, slug: str) -> CachedSite | None:
        if self.ttl_seconds <= 0:
            return None
        now = time.monotonic()
        with self._lock:
            item = self._items.get(slug)
            if item is None:
                return None
            expires, site = item
            if now >= expires:
                del self._items[slug]
                return None
            return site

    def put(self, site: CachedSite) -> None:
        if self.ttl_seconds <= 0:
            return
        with self._lock:
            self._items[site.slug] = (time.monotonic() + self.ttl_seconds, site)

    def drop(self, slug: str) -> None:
        with self._lock:
            self._items.pop(slug, None)
