"""Prefix wildcard routes and the 200-route default.

The match cases below are the same list as tests/test_gate_wildcards.py.
"""

from __future__ import annotations

import importlib
import json
import os
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from fastapi.testclient import TestClient

from satsgate_sdk.receipts import verify_receipt
from test_x402 import _install_poster, _payload, _poster, _verify_payee

ROOT = Path(__file__).resolve().parents[1]
_SECRET_KEY = "ab" * 32
_GATE_TOKEN = "test-gate-token"
_UNSET = object()

# Same cases as tests/test_gate_wildcards.py. Keep the two tuples identical.
MATCH_CASES = (
    (("/health",), "/health", "/health"),
    (("/api/*", "/api/health"), "/api/health", "/api/health"),
    (("/api/*", "/api/v2/*"), "/api/v2/x", "/api/v2/*"),
    (("/api/*", "/api/v2/*"), "/api/v1/x", "/api/*"),
    (("/api/*",), "/api", "/api/*"),
    (("/api/*",), "/api/", "/api/*"),
    (("/api/*",), "/api/x", "/api/*"),
    (("/api/*",), "/api/x/y", "/api/*"),
    (("/api/*",), "/apix", None),
    (("/api/*",), "/other", None),
    (("/api/*",), "/api/*", "/api/*"),
)


def _load_app(tmp_path: Path, **env: object):
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    base: dict[str, object] = {
        "SATSGATE_ENV": "development",
        "SATSGATE_WALLET_MODE": "mock",
        "SATSGATE_DEV_MODE": "1",
        "SATSGATE_RL_ENABLED": "0",
        "SATSGATE_MACAROON_SECRET": "test-secret",
        "SATSGATE_MACAROON_KEY_ID": "1",
        "SATSGATE_MACAROON_PREVIOUS_KEYS": "",
        "SATSGATE_DB_PATH": str(tmp_path / "satsgate_test.sqlite3"),
        "SATSGATE_ADMIN_TOKEN": "test-admin-token",
        "SATSGATE_TRUSTED_PROXIES": "testclient",
        "SATSGATE_LN_NETWORK": "mainnet",
        "SATSGATE_SITE_SECRET_KEY": _SECRET_KEY,
        "SATSGATE_SITES_AUTO_APPROVE": "0",
        "SATSGATE_SITES_MAX_PER_ACCOUNT": "3",
        "SATSGATE_SITES_MAX_ROUTES": "200",
        "SATSGATE_GATE_PUBLIC_BASE": "https://gate.satsgate.org",
        "SATSGATE_GATE_TOKEN": _GATE_TOKEN,
        "SATSGATE_GATE_PEERS": "",
        "SATSGATE_X402_CDP": "0",
        "SATSGATE_GEOBLOCK_COUNTRIES": "",
        "SATSGATE_OFAC_EVM_FILE": str(tmp_path / "missing-ofac.txt"),
    }
    base.update(env)
    for key, value in base.items():
        if value is _UNSET:
            os.environ.pop(key, None)
        else:
            os.environ[key] = str(value)
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            sys.modules.pop(name, None)
    return importlib.import_module("app.main")


def _patch_dns(monkeypatch, module):
    def fake(host, port, family=0, socktype=0, proto=0, flags=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port))]

    monkeypatch.setattr(module.ssrf.socket, "getaddrinfo", fake)


def _auth(macaroon: str, preimage: str) -> str:
    return f"L402 {macaroon}:{preimage}"


def _buy(http: TestClient) -> str:
    started = http.post("/v1/topup/lightning", json={"sats": 1000})
    assert started.status_code == 402, started.text
    body = started.json()
    preimage = http.get(f"/dev/mock/pay/{body['payment_hash']}").json()["preimage"]
    settled = http.post(
        "/v1/topup/lightning",
        json={"sats": 1000},
        headers={"Authorization": _auth(body["macaroon"], preimage)},
    )
    assert settled.status_code == 200, settled.text
    return settled.json()["api_key"]


def _gate(http: TestClient, method: str, path: str, **kwargs):
    headers = {"X-Satsgate-Gate-Token": _GATE_TOKEN}
    headers.update(kwargs.pop("headers", {}))
    return http.request(method, path, headers=headers, **kwargs)


def _open_shop(http: TestClient, routes: list[dict], *, slug: str = "my-shop", x402: bool = False):
    key = _buy(http)
    payee = http.post(
        "/v1/client/payee",
        headers={"X-Api-Key": key},
        json={"payee_lightning_address": "merchant@pay.example"},
    )
    assert payee.status_code == 200, payee.text
    created = http.post(
        "/v1/sites",
        headers={"X-Api-Key": key},
        json={
            "slug": slug,
            "display_name": "My Shop",
            "origin_url": "https://origin.example",
            "listed": False,
        },
    )
    assert created.status_code == 200, created.text
    stored = []
    for route in routes:
        added = http.post(f"/v1/sites/{slug}/routes", headers={"X-Api-Key": key}, json=route)
        assert added.status_code == 200, added.text
        stored.append(added.json()["route"])
    if x402:
        from eth_account import Account

        owner = Account.create()
        _verify_payee(http, key, owner)
        enabled = http.patch(
            f"/v1/sites/{slug}",
            headers={"X-Api-Key": key},
            json={"rail_x402": True, "x402_mode": "test"},
        )
        assert enabled.status_code == 200, enabled.text
    approved = http.post(f"/v1/admin/sites/{slug}/approve", headers={"X-Admin-Token": "test-admin-token"})
    assert approved.status_code == 200, approved.text
    return key, created.json()["origin_secret"], stored


def _winner(module, paths: tuple[str, ...], request: str) -> str | None:
    routes = [{"path": item, "price_sats": index + 1} for index, item in enumerate(paths)]
    found = module.db_sites.match_route(routes, request)
    if found is None:
        return None
    return found["path"]


def test_match_vectors_ignore_row_order(tmp_path):
    module = _load_app(tmp_path)
    for paths, request, expected in MATCH_CASES:
        assert _winner(module, paths, request) == expected
        assert _winner(module, tuple(reversed(paths)), request) == expected


def test_route_cap_default_is_200_and_env_20_still_applies(tmp_path):
    config_text = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert '_optional_int("SATSGATE_SITES_MAX_ROUTES", 200, minimum=1, maximum=200)' in config_text
    assert "SATSGATE_SITES_MAX_ROUTES: ${SATSGATE_SITES_MAX_ROUTES:-200}" in compose
    unset = _load_app(tmp_path, SATSGATE_SITES_MAX_ROUTES=_UNSET)
    assert unset.config.SITES_MAX_ROUTES == 200
    pinned = _load_app(tmp_path, SATSGATE_SITES_MAX_ROUTES="20")
    assert pinned.config.SITES_MAX_ROUTES == 20


def test_two_hundred_routes_fit_and_the_next_one_is_rejected(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key, _secret, stored = _open_shop(http, [{"path": f"/r/{index:03d}", "price_sats": 21} for index in range(200)])
        assert len(stored) == 200
        extra = http.post(
            "/v1/sites/my-shop/routes",
            headers={"X-Api-Key": key},
            json={"path": "/r/200", "price_sats": 21},
        )
        assert extra.status_code == 409
        assert extra.json()["error"] == "route_limit"
        edited = http.patch(
            f"/v1/sites/my-shop/routes/{stored[0]['id']}",
            headers={"X-Api-Key": key},
            json={"price_sats": 22},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["route"]["price_sats"] == 22
        assert edited.json()["route"]["path"] == "/r/000"


def test_sites_per_account_stays_3(tmp_path, monkeypatch):
    config_text = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert '_optional_int("SATSGATE_SITES_MAX_PER_ACCOUNT", 3, minimum=1, maximum=100)' in config_text
    assert "SATSGATE_SITES_MAX_PER_ACCOUNT: ${SATSGATE_SITES_MAX_PER_ACCOUNT:-3}" in compose
    module = _load_app(tmp_path, SATSGATE_SITES_MAX_PER_ACCOUNT=_UNSET)
    assert module.config.SITES_MAX_PER_ACCOUNT == 3
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key = _buy(http)
        for slug in ("shop-a", "shop-b", "shop-c"):
            created = http.post(
                "/v1/sites",
                headers={"X-Api-Key": key},
                json={"slug": slug, "display_name": "Shop", "origin_url": "https://origin.example"},
            )
            assert created.status_code == 200, created.text
        fourth = http.post(
            "/v1/sites",
            headers={"X-Api-Key": key},
            json={"slug": "shop-d", "display_name": "Shop", "origin_url": "https://origin.example"},
        )
        assert fourth.status_code == 409
        assert fourth.json()["error"] == "site_limit"


def test_wildcard_patterns_are_checked_on_create_and_on_path_change(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key, _secret, stored = _open_shop(http, [{"path": "/api/*", "price_sats": 21}])
        assert stored[0]["path"] == "/api/*"
        again = http.post(
            "/v1/sites/my-shop/routes",
            headers={"X-Api-Key": key},
            json={"path": "/api/*", "price_sats": 9},
        )
        assert again.status_code == 409
        assert again.json()["error"] == "route_exists"
        for path in ("/api*", "/api/*/x", "/api/**", "/*", "/api/*/", "/api/*/"):
            rejected = http.post(
                "/v1/sites/my-shop/routes",
                headers={"X-Api-Key": key},
                json={"path": path, "price_sats": 21},
            )
            assert rejected.status_code == 400, path
            assert rejected.json()["error"] == "invalid_path"
        edited = http.patch(
            f"/v1/sites/my-shop/routes/{stored[0]['id']}",
            headers={"X-Api-Key": key},
            json={"path": "/api*"},
        )
        assert edited.status_code == 400
        assert edited.json()["error"] == "invalid_path"
        kept = http.get("/v1/sites/my-shop", headers={"X-Api-Key": key})
        assert kept.json()["site"]["routes"][0]["path"] == "/api/*"


@contextmanager
def _shop_with_mixed_routes(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        _open_shop(
            http,
            [
                {"path": "/api/*", "price_sats": 30, "max_uses": 2},
                {"path": "/api/health", "price_sats": 5, "max_uses": 1},
                {"path": "/api/v2/*", "price_sats": 40, "max_uses": 4},
            ],
        )
        yield http


def test_wildcard_challenge_prices_the_pattern_and_binds_the_request(tmp_path, monkeypatch):
    with _shop_with_mixed_routes(tmp_path, monkeypatch) as http:
        covered = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/api/x"})
        assert covered.status_code == 200, covered.text
        assert covered.json()["amount_sats"] == 30
        assert covered.json()["max_uses"] == 2
        assert covered.json()["resource"] == "gate:my-shop:/api/x"
        literal = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/api/*"})
        assert literal.status_code == 200, literal.text
        assert literal.json()["resource"] == "gate:my-shop:/api/*"
        bare = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/api"})
        assert bare.status_code == 200, bare.text
        assert bare.json()["amount_sats"] == 30
        assert bare.json()["resource"] == "gate:my-shop:/api"


def test_exact_route_beats_a_wildcard(tmp_path, monkeypatch):
    with _shop_with_mixed_routes(tmp_path, monkeypatch) as http:
        exact = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/api/health"})
        assert exact.status_code == 200, exact.text
        assert exact.json()["amount_sats"] == 5
        assert exact.json()["resource"] == "gate:my-shop:/api/health"
        other = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/api/other"})
        assert other.status_code == 200, other.text
        assert other.json()["amount_sats"] == 30
        assert other.json()["resource"] == "gate:my-shop:/api/other"


def test_longest_prefix_wins(tmp_path, monkeypatch):
    with _shop_with_mixed_routes(tmp_path, monkeypatch) as http:
        nested = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/api/v2/x"})
        assert nested.status_code == 200, nested.text
        assert nested.json()["amount_sats"] == 40
        assert nested.json()["resource"] == "gate:my-shop:/api/v2/x"
        older = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/api/v1/x"})
        assert older.status_code == 200, older.text
        assert older.json()["amount_sats"] == 30
        assert older.json()["resource"] == "gate:my-shop:/api/v1/x"


def test_unknown_path_is_not_found(tmp_path, monkeypatch):
    with _shop_with_mixed_routes(tmp_path, monkeypatch) as http:
        missing = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/nope"})
        assert missing.status_code == 404
        assert missing.json()["error"] == "not_found"
        beside = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/apix"})
        assert beside.status_code == 404


def test_long_requested_path_under_a_wildcard_is_not_found(tmp_path, monkeypatch):
    """A request whose resource would exceed 200 characters is 404, not 500."""
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    from app import internal_gate

    with TestClient(module.app) as http:
        _open_shop(http, [{"path": "/api/*", "price_sats": 21, "max_uses": 1}])
        prefix = "gate:my-shop:"
        room = internal_gate._RESOURCE_MAX - len(prefix)
        exact = "/api/" + "a" * (room - len("/api/"))
        assert len(internal_gate.gate_resource("my-shop", exact)) == internal_gate._RESOURCE_MAX
        ok = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": exact})
        assert ok.status_code == 200, ok.text
        assert ok.json()["resource"] == f"gate:my-shop:{exact}"
        assert ok.json()["amount_sats"] == 21
        over = exact + "x"
        assert len(over) < 200
        assert len(internal_gate.gate_resource("my-shop", over)) == internal_gate._RESOURCE_MAX + 1
        denied = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": over})
        assert denied.status_code == 404
        assert denied.json()["error"] == "not_found"
        long_path = "/api/" + "a" * (190 - len("/api/"))
        assert len(long_path) == 190
        assert len(internal_gate.gate_resource("my-shop", long_path)) > internal_gate._RESOURCE_MAX
        long_denied = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": long_path})
        assert long_denied.status_code == 404
        assert long_denied.json()["error"] == "not_found"


def test_lightning_receipt_sub_is_the_concrete_path(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        _key, secret, _stored = _open_shop(http, [{"path": "/api/*", "price_sats": 21, "max_uses": 1}])
        challenge = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/api/x"})
        assert challenge.status_code == 200, challenge.text
        offered = challenge.json()
        preimage = http.get(f"/dev/mock/pay/{offered['payment_hash']}").json()["preimage"]
        paid = _gate(
            http,
            "POST",
            "/internal/gate/receipt",
            json={
                "slug": "my-shop",
                "path": "/api/x",
                "authorization": _auth(offered["macaroon"], preimage),
            },
        )
        assert paid.status_code == 200, paid.text
        checked = verify_receipt(paid.json()["receipt"], secret=secret, site="my-shop", path="/api/x")
        assert checked.claims["sub"] == "/api/x"
        assert checked.claims["res"] == "gate:my-shop:/api/x"


def test_x402_test_receipt_sub_is_the_concrete_path(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    from eth_account import Account

    buyer = Account.create()
    with TestClient(module.app) as http:
        _key, secret, _stored = _open_shop(
            http,
            [{"path": "/api/*", "price_currency": "usd", "price_usd_atomic": 10_000}],
            x402=True,
        )
        issued = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/api/x"})
        assert issued.status_code == 200, issued.text
        body = issued.json()
        assert body["resource"] == "gate:my-shop:/api/x"
        document = json.loads(__import__("base64").standard_b64decode(body["payment_required"]))
        assert document["resource"]["url"].endswith("/my-shop/api/x")
        assert "/api/*" not in document["resource"]["url"]
        encoded = _payload(body["payment_required"], buyer, body["expires_at"])
        _calls, post = _poster(buyer)
        facilitator = importlib.import_module("app.x402_facilitator")
        previous = facilitator.poster
        _install_poster(post)
        try:
            paid = _gate(
                http,
                "POST",
                "/internal/gate/x402/receipt",
                json={"slug": "my-shop", "path": "/api/x", "payment_signature": encoded},
            )
        finally:
            facilitator.poster = previous
        assert paid.status_code == 200, paid.text
        checked = verify_receipt(paid.json()["receipt"], secret=secret, site="my-shop", path="/api/x")
        assert checked.claims["sub"] == "/api/x"
        assert checked.claims["res"] == "gate:my-shop:/api/x"


def test_macaroon_for_one_concrete_path_is_rejected_on_another(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key, _secret, _stored = _open_shop(http, [{"path": "/api/*", "price_sats": 21}])
        before = http.get("/v1/balance", headers={"X-Api-Key": key}).json()["balance_msat"]
        challenge = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/api/a"})
        assert challenge.status_code == 200, challenge.text
        offered = challenge.json()
        assert offered["resource"] == "gate:my-shop:/api/a"
        preimage = http.get(f"/dev/mock/pay/{offered['payment_hash']}").json()["preimage"]
        crossed = _gate(
            http,
            "POST",
            "/internal/gate/receipt",
            json={
                "slug": "my-shop",
                "path": "/api/b",
                "authorization": _auth(offered["macaroon"], preimage),
            },
        )
        assert crossed.status_code == 401, crossed.text
        assert crossed.json()["error"] == "resource mismatch"
        assert crossed.json()["expected_resource"] == "gate:my-shop:/api/b"
        assert http.get("/v1/balance", headers={"X-Api-Key": key}).json()["balance_msat"] == before
        same = _gate(
            http,
            "POST",
            "/internal/gate/receipt",
            json={
                "slug": "my-shop",
                "path": "/api/a",
                "authorization": _auth(offered["macaroon"], preimage),
            },
        )
        assert same.status_code == 200, same.text
        assert http.get("/v1/balance", headers={"X-Api-Key": key}).json()["balance_msat"] == before - 2000


def test_exact_route_responses_match_the_fce743e_fixture(tmp_path):
    out = tmp_path / "exact.json"
    db = tmp_path / "exact.sqlite3"
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("SATSGATE_"):
            del env[key]
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tests" / "exact_route_capture.py"), str(db), str(out)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    got = json.loads(out.read_text(encoding="utf-8"))
    expected = json.loads((ROOT / "tests" / "fixtures" / "exact-routes-fce743e.json").read_text(encoding="utf-8"))
    assert got == expected
