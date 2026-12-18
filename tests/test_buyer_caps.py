"""Buyer-address quotes stay out of the seller account cap and share a global bucket."""

from __future__ import annotations

import sqlite3

from fastapi.testclient import TestClient

from test_x402 import _buy, _gate, _load_app, _patch_dns


def _payee(http, key: str, address: str = "merchant@pay.example") -> None:
    saved = http.post(
        "/v1/client/payee",
        headers={"X-Api-Key": key},
        json={"payee_lightning_address": address},
    )
    assert saved.status_code == 200, saved.text


def _quote(http, key: str, *, resource: str, buyer: str | None):
    headers = {"X-Api-Key": key}
    if buyer is not None:
        headers["X-Satsgate-Buyer-Ip"] = buyer
    return http.post(
        "/v1/paywall/challenge",
        headers=headers,
        json={"resource": resource, "amount_sats": 21},
    )


def test_many_buyer_buckets_do_not_fill_the_seller_account_cap(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_MAX_OPEN_CHALLENGES_PER_CLIENT="100", SATSGATE_BUYER_CHALLENGE_MAX="1000", SATSGATE_BUYER_MAX_OPEN_CHALLENGES="1000")
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key = _buy(http)
        _payee(http, key)
        for index in range(100):
            quoted = _quote(http, key, resource=f"post/{index}", buyer=f"198.51.{index}.10")
            assert quoted.status_code == 200, quoted.text
            assert quoted.json()["invoice"]
        fresh = _quote(http, key, resource="post/fresh", buyer="203.0.113.10")
        assert fresh.status_code == 200, fresh.text
        assert fresh.json()["invoice"]


def test_quotes_without_a_buyer_address_keep_the_account_cap(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_MAX_OPEN_CHALLENGES_PER_CLIENT="100", SATSGATE_BUYER_CHALLENGE_MAX="0", SATSGATE_BUYER_MAX_OPEN_CHALLENGES="0")
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key = _buy(http)
        _payee(http, key)
        for index in range(100):
            quoted = _quote(http, key, resource=f"bare/{index}", buyer=None)
            assert quoted.status_code == 200, quoted.text
        blocked = _quote(http, key, resource="bare/last", buyer=None)
        assert blocked.status_code == 429, blocked.text
        assert blocked.json()["error"] == "too_many_open_challenges"


def test_one_bucket_is_capped_at_30_quotes_per_window_across_sellers(tmp_path, monkeypatch) -> None:
    module = _load_app(
        tmp_path,
        SATSGATE_MAX_OPEN_CHALLENGES_PER_CLIENT="1000",
        SATSGATE_BUYER_CHALLENGE_MAX="1000",
        SATSGATE_BUYER_MAX_OPEN_CHALLENGES="1000",
        SATSGATE_SIGNUP_MAX_PER_IP_PER_DAY="100000",
    )
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        first = _buy(http)
        second = _buy(http)
        _payee(http, first, "merchant@pay.example")
        _payee(http, second, "other@pay.example")
        for index in range(20):
            quoted = _quote(http, first, resource=f"a/{index}", buyer="203.0.113.8")
            assert quoted.status_code == 200, quoted.text
        for index in range(10):
            quoted = _quote(http, second, resource=f"b/{index}", buyer="203.0.113.9")
            assert quoted.status_code == 200, quoted.text
        blocked = _quote(http, second, resource="b/last", buyer="203.0.113.7")
        assert blocked.status_code == 429, blocked.text
        body = blocked.json()
        assert body["error"] == "buyer_rate_limited"
        assert isinstance(body["retry_after_seconds"], int) and body["retry_after_seconds"] >= 1
        assert blocked.headers["retry-after"] == str(body["retry_after_seconds"])
        with sqlite3.connect(module.config.DB_PATH) as conn:
            challenge_plan = " ".join(
                str(row) for row in conn.execute(
                    "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM paywall_challenges WHERE buyer_ip_hash = ? AND created_at > ?",
                    ("abc", 0),
                )
            )
            offer_plan = " ".join(
                str(row) for row in conn.execute(
                    "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM payment_offers WHERE buyer_ip_hash = ? AND created_at > ?",
                    ("abc", 0),
                )
            )
        assert "idx_challenges_buyer_global" in challenge_plan
        assert "idx_offers_buyer_global" in offer_plan


def test_gate_lightning_quote_reuses_the_open_invoice_for_the_offer_window(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_CHALLENGE_REUSE_SECONDS="30")
    _patch_dns(monkeypatch, module)
    clock = {"now": 1_700_000_000}
    monkeypatch.setattr(module.time, "time", lambda: clock["now"])
    with TestClient(module.app) as http:
        key = _buy(http)
        _payee(http, key)
        created = http.post(
            "/v1/sites",
            headers={"X-Api-Key": key},
            json={"slug": "my-shop", "display_name": "My Shop", "origin_url": "https://origin.example", "listed": False},
        )
        assert created.status_code == 200, created.text
        route = http.post(
            "/v1/sites/my-shop/routes",
            headers={"X-Api-Key": key},
            json={"path": "/blog/post", "price_sats": 21},
        )
        assert route.status_code == 200, route.text
        http.post("/v1/admin/sites/my-shop/approve", headers={"X-Admin-Token": "test-admin-token"})
        headers = {"X-Satsgate-Buyer-Ip": "203.0.113.10"}
        first = _gate(http, "POST", "/internal/gate/challenge", headers=headers, json={"slug": "my-shop", "path": "/blog/post"})
        assert first.status_code == 200, first.text
        clock["now"] += 45
        second = _gate(http, "POST", "/internal/gate/challenge", headers=headers, json={"slug": "my-shop", "path": "/blog/post"})
        assert second.status_code == 200, second.text
        assert second.json()["payment_hash"] == first.json()["payment_hash"]
        assert second.json()["reused"] is True


def test_dual_rail_gate_quotes_count_once_toward_the_global_bucket_cap(tmp_path, monkeypatch) -> None:
    """A merged dual-rail quote inserts a challenge and a linked offer. It counts once."""
    from eth_account import Account

    from test_x402 import _verify_payee

    module = _load_app(
        tmp_path,
        SATSGATE_MAX_OPEN_CHALLENGES_PER_CLIENT="1000",
        SATSGATE_BUYER_CHALLENGE_MAX="1000",
        SATSGATE_BUYER_MAX_OPEN_CHALLENGES="1000",
        SATSGATE_CHALLENGE_REUSE_SECONDS="0",
    )
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _payee(http, key)
        _verify_payee(http, key, owner)
        created = http.post(
            "/v1/sites",
            headers={"X-Api-Key": key},
            json={"slug": "dual-shop", "display_name": "Dual Shop", "origin_url": "https://origin.example", "listed": False},
        )
        assert created.status_code == 200, created.text
        route = http.post(
            "/v1/sites/dual-shop/routes",
            headers={"X-Api-Key": key},
            json={"path": "/blog/post", "price_sats": 21},
        )
        assert route.status_code == 200, route.text
        approved = http.post("/v1/admin/sites/dual-shop/approve", headers={"X-Admin-Token": "test-admin-token"})
        assert approved.status_code == 200, approved.text
        updated = http.patch(
            "/v1/sites/dual-shop",
            headers={"X-Api-Key": key},
            json={"rail_x402": True, "rail_lightning": True, "x402_mode": "test"},
        )
        assert updated.status_code == 200, updated.text
        headers = {"X-Satsgate-Buyer-Ip": "203.0.113.10"}
        for _index in range(30):
            quoted = _gate(http, "POST", "/internal/gate/challenge", headers=headers, json={"slug": "dual-shop", "path": "/blog/post"})
            assert quoted.status_code == 200, quoted.text
            assert quoted.json()["invoice"]
            assert quoted.headers["payment-required"]
        blocked = _gate(http, "POST", "/internal/gate/challenge", headers=headers, json={"slug": "dual-shop", "path": "/blog/post"})
        assert blocked.status_code == 429, blocked.text
        body = blocked.json()
        assert body["error"] == "buyer_rate_limited"
        assert isinstance(body["retry_after_seconds"], int) and body["retry_after_seconds"] >= 1
        assert blocked.headers["retry-after"] == str(body["retry_after_seconds"])


def test_reuse_zero_still_disables_reuse(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_CHALLENGE_REUSE_SECONDS="0")
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key = _buy(http)
        _payee(http, key)
        created = http.post(
            "/v1/sites",
            headers={"X-Api-Key": key},
            json={"slug": "my-shop", "display_name": "My Shop", "origin_url": "https://origin.example", "listed": False},
        )
        assert created.status_code == 200, created.text
        http.post(
            "/v1/sites/my-shop/routes",
            headers={"X-Api-Key": key},
            json={"path": "/blog/post", "price_sats": 21},
        )
        http.post("/v1/admin/sites/my-shop/approve", headers={"X-Admin-Token": "test-admin-token"})
        headers = {"X-Satsgate-Buyer-Ip": "203.0.113.10"}
        first = _gate(http, "POST", "/internal/gate/challenge", headers=headers, json={"slug": "my-shop", "path": "/blog/post"})
        second = _gate(http, "POST", "/internal/gate/challenge", headers=headers, json={"slug": "my-shop", "path": "/blog/post"})
        assert first.status_code == 200 and second.status_code == 200
        assert second.json()["payment_hash"] != first.json()["payment_hash"]
        assert second.json().get("reused") is not True
