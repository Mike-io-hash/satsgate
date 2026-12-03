"""Hosted gate prefix matching. The case list matches tests/test_route_wildcards.py."""

from __future__ import annotations

import asyncio
import json

import httpx
from fastapi.testclient import TestClient

from satsgate_gate.cache import CachedSite, GateRoute, match_route
from satsgate_gate.core_client import create_challenge
from test_satsgate_gate import (
    _CoreOnly,
    _close,
    _load_app,
    _patch_dns,
    _prepare,
    _settings,
)

# Same cases as tests/test_route_wildcards.py. Keep the two tuples identical.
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


def _routes(paths: tuple[str, ...]) -> tuple[GateRoute, ...]:
    return tuple(GateRoute(path=item, price_sats=index + 1, max_uses=1, access_seconds=None) for index, item in enumerate(paths))


def _picked(paths: tuple[str, ...], request: str) -> str | None:
    found = match_route(_routes(paths), request)
    if found is None:
        return None
    return found.path


def test_match_vectors_ignore_row_order():
    for paths, request, expected in MATCH_CASES:
        assert _picked(paths, request) == expected
        assert _picked(tuple(reversed(paths)), request) == expected
        site = CachedSite(
            slug="my-shop",
            client_id=1,
            origin_url="https://origin.example",
            payee=None,
            routes=_routes(paths),
        )
        found = site.route(request)
        assert (None if found is None else found.path) == expected


class _Recording(_CoreOnly):
    def __init__(self, app) -> None:
        super().__init__(app)
        self.calls: list[tuple[str, bytes]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.url.path, request.content))
        return await super().handle_async_request(request)


def _open(core_app, settings):
    transport = _Recording(core_app)
    core_client = httpx.AsyncClient(transport=transport, base_url=settings.core_base_url, timeout=5)
    from satsgate_gate.app import create_app

    gate = create_app(settings)
    gate.state.core_client = core_client
    return TestClient(gate), core_client, transport


def test_gate_sends_the_requested_path_and_keeps_exact_bodies(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    settings = _settings(rl_per_site=0, rl_per_buyer=0, abuse_contact="", terms_url="")
    with TestClient(module.app) as core:
        key, _secret = _prepare(core)
        added = core.post(
            "/v1/sites/my-shop/routes",
            headers={"X-Api-Key": key},
            json={"path": "/api/*", "price_sats": 30, "max_uses": 2},
        )
        assert added.status_code == 200, added.text
        gate, client, transport = _open(module.app, settings)
        try:
            with gate as http:
                exact = http.get("/my-shop/blog/post")
                assert exact.status_code == 402, exact.text
                assert exact.json()["resource"] == "gate:my-shop:/blog/post"
                assert exact.json()["redeem_url"] == "https://origin.example/api/blog/post"
                assert exact.json()["amount_sats"] == 21
                wild = http.get("/my-shop/api/x")
                assert wild.status_code == 402, wild.text
                assert wild.json()["resource"] == "gate:my-shop:/api/x"
                assert wild.json()["amount_sats"] == 30
                assert wild.json()["redeem_url"] == "https://origin.example/api/api/x"
                assert wild.json()["max_uses"] == 2
                exact_preimage = core.get(f"/dev/mock/pay/{exact.json()['payment_hash']}").json()["preimage"]
                exact_paid = http.get(
                    "/my-shop/blog/post",
                    headers={"Authorization": f"L402 {exact.json()['macaroon']}:{exact_preimage}"},
                )
                assert exact_paid.status_code == 200, exact_paid.text
                assert exact_paid.json()["redeem_url"] == "https://origin.example/api/blog/post"
                wild_preimage = core.get(f"/dev/mock/pay/{wild.json()['payment_hash']}").json()["preimage"]
                wild_paid = http.get(
                    "/my-shop/api/x",
                    headers={"Authorization": f"L402 {wild.json()['macaroon']}:{wild_preimage}"},
                )
                assert wild_paid.status_code == 200, wild_paid.text
                assert wild_paid.json()["redeem_url"] == "https://origin.example/api/api/x"
        finally:
            _close(client)
    challenge_bodies = []
    receipt_bodies = []
    for path, raw in transport.calls:
        if not raw:
            continue
        if path == "/internal/gate/challenge":
            challenge_bodies.append(json.loads(raw))
        if path == "/internal/gate/receipt":
            receipt_bodies.append(json.loads(raw))
    assert {"slug": "my-shop", "path": "/blog/post"} in [
        {"slug": item["slug"], "path": item["path"]} for item in challenge_bodies
    ]
    assert {"slug": "my-shop", "path": "/api/x"} in [
        {"slug": item["slug"], "path": item["path"]} for item in challenge_bodies
    ]
    assert all(item["path"] != "/api/*" for item in challenge_bodies)
    assert {"slug": "my-shop", "path": "/blog/post"} in [
        {"slug": item["slug"], "path": item["path"]} for item in receipt_bodies
    ]
    assert {"slug": "my-shop", "path": "/api/x"} in [
        {"slug": item["slug"], "path": item["path"]} for item in receipt_bodies
    ]
    assert all(item["path"] != "/api/*" for item in receipt_bodies)


def test_gate_accepts_a_challenge_for_the_concrete_path():
    site = CachedSite(
        slug="my-shop",
        client_id=1,
        origin_url="https://origin.example",
        payee="merchant@pay.example",
        routes=(GateRoute(path="/api/*", price_sats=21, max_uses=1, access_seconds=None),),
    )
    route = site.routes[0]
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        seen["path"] = sent["path"]
        return httpx.Response(
            200,
            json={
                "ok": True,
                "resource": "gate:my-shop:/api/x",
                "amount_sats": 21,
                "macaroon": "macaroon-token",
                "invoice": "lnmock21",
                "payment_hash": "ab" * 32,
                "invoice_expires_at": 1_700_000_100,
                "www_authenticate": 'L402 macaroon="macaroon-token", invoice="lnmock21"',
            },
        )

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://core.test")
        try:
            return await create_challenge(
                client,
                _settings(),
                site,
                route,
                None,
                requested_path="/api/x",
            )
        finally:
            await client.aclose()

    result = asyncio.run(run())
    assert seen["path"] == "/api/x"
    assert result.action == "challenge"
    assert result.challenge is not None
    assert result.challenge.resource == "gate:my-shop:/api/x"
    assert result.challenge.amount_sats == 21
