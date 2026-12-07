"""Site and route errors carry a cause and a next step; balance texts read in sats."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from satsgate import modes
from test_sites import _buy, _create, _load_app, _patch_dns

# Exact public texts. The code, the HTTP status and every other field stay as they were.
EXPECTED = {
    "invalid_slug": (
        "The site name must be 3 to 40 characters: lowercase letters, digits and hyphens, "
        "starting and ending with a letter or digit.",
        "Pick another slug, for example my-shop, and call POST /v1/sites again.",
    ),
    "slug_reserved": ("That site name is reserved.", "Pick another slug and call POST /v1/sites again."),
    "slug_taken": ("That site name is already taken.", "Pick another slug and call POST /v1/sites again."),
    "site_limit": (
        "This account already has 3 sites, the most it can have.",
        "Reuse one of your sites (GET /v1/sites/mine lists them), "
        "or delete one with DELETE /v1/sites/{slug} if you no longer need it.",
    ),
    "route_limit": (
        "This site already has 200 routes, the most it can have.",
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
    "invalid_display_name": ("display_name must be 1 to 80 characters.", "Send a display_name of 1 to 80 characters."),
    "invalid_description": ("description can be at most 300 characters.", "Shorten the description."),
    "invalid_origin": (
        "origin_url must be a public https URL, with no user, query or fragment.",
        "Send origin_url as the https address where buyers reach your API, for example https://shop.example.com.",
    ),
    "origin_rejected": (
        "origin_url points to a private or local address, which the hosted gate cannot reach.",
        "Use a public https address for your API.",
    ),
    "empty_update": ("Nothing to update: the request had no fields.", "Send at least one field to change."),
    "x402_mode_invalid": ('x402_mode must be "test" or "live".', 'Send x402_mode as "test" or "live".'),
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

STATUS = {code: 400 for code in EXPECTED}
STATUS.update({"slug_taken": 409, "route_exists": 409, "site_limit": 409, "route_limit": 409})
STATUS.update({"site_secret_key_unconfigured": 503})


@pytest.fixture()
def loaded(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    from app import config

    # The production defaults; the shared test env lowers the route cap.
    monkeypatch.setattr(config, "SITES_MAX_PER_ACCOUNT", 3)
    monkeypatch.setattr(config, "SITES_MAX_ROUTES", 200)
    with TestClient(module.app) as client:
        yield module, client


def test_every_known_code_has_its_exact_detail_and_fix(loaded) -> None:
    module, _http = loaded
    from app import site_errors

    assert site_errors.CODES == frozenset(EXPECTED)
    for code, (detail, fix) in EXPECTED.items():
        assert site_errors.explain(code) == {"detail": detail, "fix": fix}, code
    assert site_errors.explain("payee_flagged") == {}
    assert site_errors.explain("invalid_limit") == {}


def test_sites_error_adds_fields_and_keeps_code_and_status(loaded) -> None:
    module, _http = loaded
    for code, (detail, fix) in EXPECTED.items():
        if code in {"site_not_found", "route_not_found"}:
            continue
        response = module._sites_error(ValueError(code))
        assert response.status_code == STATUS[code], code
        body = response.body.decode("utf-8")
        import json

        assert json.loads(body) == {"ok": False, "error": code, "detail": detail, "fix": fix}, code


def test_payee_flagged_and_unknown_codes_are_unchanged(loaded) -> None:
    module, _http = loaded
    import json

    from app import payee_flags

    flagged = module._sites_error(ValueError("payee_flagged"))
    assert flagged.status_code == 403
    assert json.loads(flagged.body) == {"ok": False, "error": "payee_flagged", "hint": payee_flags.SELLER_PAUSED_MESSAGE}
    other = module._sites_error(ValueError("invalid_cursor"))
    assert other.status_code == 400
    assert json.loads(other.body) == {"ok": False, "error": "invalid_cursor"}
    terms = module._sites_error(ValueError("terms_not_accepted"))
    assert terms.status_code == 400
    assert "detail" not in json.loads(terms.body) and "fix" not in json.loads(terms.body)


def test_slug_in_the_url_fills_the_fix_and_a_bad_one_does_not(loaded) -> None:
    module, _http = loaded
    from app import site_errors

    assert site_errors.explain("route_not_found", slug="my-shop")["fix"] == (
        "List the site with GET /v1/sites/my-shop to see its route ids."
    )
    assert site_errors.explain("route_not_found", slug="Bad Slug!")["fix"] == EXPECTED["route_not_found"][1]


def test_limits_follow_the_server_settings(loaded, monkeypatch) -> None:
    module, _http = loaded
    from app import config, site_errors

    monkeypatch.setattr(config, "SITES_MAX_PER_ACCOUNT", 1)
    monkeypatch.setattr(config, "SITES_MAX_ROUTES", 1)
    assert site_errors.explain("site_limit")["detail"] == "This account already has 1 sites, the most it can have."
    assert site_errors.explain("route_limit")["detail"] == "This site already has 1 routes, the most it can have."


def test_http_errors_a_seller_meets_first(loaded) -> None:
    _module, http = loaded
    key = _buy(http)
    _create(http, key, slug="my-shop")
    headers = {"X-Api-Key": key}

    taken = http.post(
        "/v1/sites",
        headers=headers,
        json={"slug": "my-shop", "display_name": "My Shop", "origin_url": "https://origin.example"},
    )
    assert taken.status_code == 409
    assert taken.json() == {"ok": False, "error": "slug_taken", "detail": EXPECTED["slug_taken"][0], "fix": EXPECTED["slug_taken"][1]}

    star = http.post("/v1/sites/my-shop/routes", headers=headers, json={"path": "/*", "price_sats": 10})
    assert star.status_code == 400
    assert star.json()["error"] == "invalid_path"
    assert star.json()["fix"] == "Send the route again with a valid path."

    first = http.post("/v1/sites/my-shop/routes", headers=headers, json={"path": "/weather", "price_sats": 10})
    assert first.status_code == 200, first.text
    again = http.post("/v1/sites/my-shop/routes", headers=headers, json={"path": "/weather", "price_sats": 10})
    assert again.status_code == 409
    assert again.json() == {
        "ok": False,
        "error": "route_exists",
        "detail": "This site already has a route with that path.",
        "fix": "Change its price with PATCH /v1/sites/my-shop/routes/{route_id}, or send a different path.",
    }

    missing = http.get("/v1/sites/no-such-shop", headers=headers)
    assert missing.status_code == 404
    assert missing.json() == {"ok": False, "error": "site_not_found", **dict(zip(("detail", "fix"), EXPECTED["site_not_found"]))}

    no_route = http.delete("/v1/sites/my-shop/routes/999999", headers=headers)
    assert no_route.status_code == 404
    assert no_route.json()["error"] == "route_not_found"
    assert no_route.json()["fix"] == "List the site with GET /v1/sites/my-shop to see its route ids."

    empty = http.patch("/v1/sites/my-shop", headers=headers, json={})
    assert empty.status_code == 400
    assert empty.json()["error"] == "empty_update"
    assert empty.json()["detail"] == EXPECTED["empty_update"][0]


# ---- balance texts

# The non-negative rows of the CLI table (tests/test_status_modes.py). Both formatters must agree.
SHARED_CASES = (
    (0, "0 sats"),
    (1, "0.001 sats (0 sats and 1 millisat)"),
    (500, "0.5 sats (0 sats and 500 millisats)"),
    (999, "0.999 sats (0 sats and 999 millisats)"),
    (1000, "1 sat"),
    (1001, "1.001 sats (1 sat and 1 millisat)"),
    (1500, "1.5 sats (1 sat and 500 millisats)"),
    (12500, "12.5 sats (12 sats and 500 millisats)"),
    (1152248, "1152.248 sats (1152 sats and 248 millisats)"),
    (12345678, "12345.678 sats (12345 sats and 678 millisats)"),
)


@pytest.mark.parametrize("msat,text", SHARED_CASES)
def test_core_and_cli_write_the_balance_the_same_way(loaded, msat: int, text: str) -> None:
    from app.pricing import format_sats

    assert format_sats(msat) == text
    assert modes.format_sats(msat) == text


def test_core_formatter_refuses_a_negative_or_non_integer(loaded) -> None:
    from app.pricing import format_sats

    with pytest.raises(ValueError):
        format_sats(-1)
    with pytest.raises(TypeError):
        format_sats(1.5)  # type: ignore[arg-type]


def test_cannot_cover_advice_names_the_balance_in_sats(loaded) -> None:
    from app.advice import balance_advice

    tip = balance_advice(balance_msat=1, free_remaining=0, resets_at="x", resets_local="y", cannot_cover_fee=True)
    assert tip is not None and tip["code"] == "balance_low"
    assert tip["message"].startswith(
        "Your prepaid balance cannot cover this item. It has 0.001 sats (0 sats and 1 millisat) left. "
    )
    assert "msat" not in tip["message"]
    assert tip["balance_msat"] == 1 and tip["balance_sats"] == "0.001"


def test_balance_emails_read_in_sats(loaded) -> None:
    from app.email_templates import render

    subject, text, html_body = render("balance.low", client_id=7, params={"balance_msat": 12500, "estimated_unlocks_remaining": 6})
    assert subject == "Satsgate: prepaid balance is low"
    assert "Your prepaid balance is low: 12.5 sats (12 sats and 500 millisats)." in text
    assert "msat)" not in text
    assert "12.5 sats (12 sats and 500 millisats)." in html_body
    _s, missing, _h = render("balance.low", client_id=7, params={})
    assert "Your prepaid balance is low: not available." in missing
    subject, text, _h = render("balance.zero", client_id=7, params={"balance_msat": 0})
    assert subject == "Satsgate: prepaid balance is zero"
    assert "Your prepaid balance is 0 sats." in text
    assert "0 msat" not in text
