"""Cause and next step for the site and route API errors.

``detail`` says what happened. ``fix`` is the next call to make. Both are added
next to ``ok`` and ``error``; the code and the HTTP status never change, so a
client that reads only ``error`` keeps working. ``payee_flagged`` keeps its
``hint`` and gets no ``fix``: there is nothing to undo from the API.
"""

from __future__ import annotations

import re

from . import config

_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$")

_TEXTS: dict[str, tuple[str, str]] = {
    "invalid_slug": (
        "The site name must be 3 to 40 characters: lowercase letters, digits and hyphens, "
        "starting and ending with a letter or digit.",
        "Pick another slug, for example my-shop, and call POST /v1/sites again.",
    ),
    "slug_reserved": (
        "That site name is reserved.",
        "Pick another slug and call POST /v1/sites again.",
    ),
    "slug_taken": (
        "That site name is already taken.",
        "Pick another slug and call POST /v1/sites again.",
    ),
    "site_limit": (
        "This account already has {max_sites} sites, the most it can have.",
        "Reuse one of your sites (GET /v1/sites/mine lists them), "
        "or delete one with DELETE /v1/sites/{slug} if you no longer need it.",
    ),
    "route_limit": (
        "This site already has {max_routes} routes, the most it can have.",
        "Use a prefix wildcard such as /api/* for a group of routes, or delete a route you no longer sell.",
    ),
    "route_exists": (
        "This site already has a route with that path.",
        "Change its price with PATCH /v1/sites/{slug}/routes/{route_id}, or send a different path.",
    ),
    "invalid_path": (
        "That route path is not valid. Use an exact path such as /weather, or a prefix wildcard "
        "ending in /* such as /api/*. /* alone, ** and a * in the middle are not accepted.",
        "Send the route again with a valid path.",
    ),
    "invalid_price": (
        'The route needs one price: price_sats (1 to 10000000), or price_currency "usd" with price_usd_atomic.',
        "Send the route again with one price.",
    ),
    "invalid_usage": (
        "max_uses and access_seconds must be whole numbers within the allowed range.",
        "Send positive values, or leave them out to use the defaults.",
    ),
    "price_conflict": (
        "A route has one price. price_sats and a USDC price were both sent.",
        'Send only price_sats (Lightning), or only price_currency "usd" with price_usd_atomic.',
    ),
    "invalid_display_name": (
        "display_name must be 1 to 80 characters.",
        "Send a display_name of 1 to 80 characters.",
    ),
    "invalid_description": (
        "description can be at most 300 characters.",
        "Shorten the description.",
    ),
    "invalid_origin": (
        "origin_url must be a public https URL, with no user, query or fragment.",
        "Send origin_url as the https address where buyers reach your API, for example https://shop.example.com.",
    ),
    "origin_rejected": (
        "origin_url points to a private or local address, which the hosted gate cannot reach.",
        "Use a public https address for your API.",
    ),
    "empty_update": (
        "Nothing to update: the request had no fields.",
        "Send at least one field to change.",
    ),
    "x402_mode_invalid": (
        'x402_mode must be "test" or "live".',
        'Send x402_mode as "test" or "live".',
    ),
    "rails_required": (
        "A site must keep at least one payment method on: Lightning or USDC.",
        "Leave rail_lightning or rail_x402 on.",
    ),
    "payee_evm_not_verified": (
        "USDC needs a verified wallet on this account. Lightning works without it.",
        "Create a connect link with POST /v1/client/payee/evm/connect and open it in a browser, "
        "or keep selling with Lightning.",
    ),
    "site_not_found": (
        "This account has no site with that name.",
        "List your sites with GET /v1/sites/mine and use one of their slugs.",
    ),
    "route_not_found": (
        "This site has no route with that id.",
        "List the site with GET /v1/sites/{slug} to see its route ids.",
    ),
    "site_secret_key_unconfigured": (
        "Sites cannot be created or changed on this server right now. Nothing was changed.",
        "Try again later. If it continues, contact Satsgate support (see SUPPORT.md in the repository).",
    ),
}

CODES = frozenset(_TEXTS)


def _fill(text: str, *, slug: str | None) -> str:
    text = text.replace("{max_sites}", str(int(config.SITES_MAX_PER_ACCOUNT)))
    text = text.replace("{max_routes}", str(int(config.SITES_MAX_ROUTES)))
    if slug and _SLUG.fullmatch(slug):
        text = text.replace("{slug}", slug)
    return text


def explain(code: str, *, slug: str | None = None) -> dict[str, str]:
    """``{"detail": ..., "fix": ...}`` for a known code, else ``{}``.

    The slug of the URL replaces ``{slug}`` when it is a valid site name.
    Otherwise ``{slug}`` and ``{route_id}`` stay as written, the notation of
    the API reference.
    """
    texts = _TEXTS.get(code)
    if texts is None:
        return {}
    detail, fix = texts
    return {
        "detail": _fill(detail, slug=slug),
        "fix": _fill(fix, slug=slug),
    }
