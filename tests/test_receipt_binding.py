"""A receipt is only issued for the site that settled the payment."""

from __future__ import annotations

import base64
import json
import sqlite3
import time

import pytest
from eth_account import Account
from fastapi.testclient import TestClient

from satsgate_sdk.receipts import ReceiptError, verify_receipt
from test_x402 import _buy, _gate, _install_poster, _load_app, _patch_dns, _payload, _poster, _verify_payee
from test_x402_cdp import _cdp_env, _material

_NONCE = "0x" + "ab" * 32


def _claims(token: str) -> dict:
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def _shop(http, key: str, slug: str, *, mode: str, path: str) -> str:
    created = http.post(
        "/v1/sites",
        headers={"X-Api-Key": key},
        json={"slug": slug, "display_name": slug, "origin_url": f"https://{slug}.example", "listed": False},
    )
    assert created.status_code == 200, created.text
    route = http.post(
        f"/v1/sites/{slug}/routes",
        headers={"X-Api-Key": key},
        json={"path": path, "price_currency": "usd", "price_usd_atomic": 10_000},
    )
    assert route.status_code == 200, route.text
    approved = http.post(f"/v1/admin/sites/{slug}/approve", headers={"X-Admin-Token": "test-admin-token"})
    assert approved.status_code == 200, approved.text
    updated = http.patch(
        f"/v1/sites/{slug}",
        headers={"X-Api-Key": key},
        json={"rail_x402": True, "rail_lightning": False, "x402_mode": mode},
    )
    assert updated.status_code == 200, updated.text
    return created.json()["origin_secret"]


def _pay(http, slug: str, path: str, buyer, nonce: str):
    quoted = _gate(http, "POST", "/internal/gate/challenge", json={"slug": slug, "path": path})
    assert quoted.status_code == 200, quoted.text
    encoded = _payload(
        quoted.headers["payment-required"],
        buyer,
        quoted.json()["expires_at"],
        authorization={"nonce": nonce},
    )
    paid = _gate(
        http,
        "POST",
        "/internal/gate/x402/receipt",
        json={"slug": slug, "path": path, "payment_signature": encoded},
    )
    return encoded, paid


def test_same_nonce_on_two_sites_never_signs_the_other_sites_receipt(tmp_path, monkeypatch) -> None:
    key_id, secret, _key = _material()
    module = _load_app(tmp_path, SATSGATE_SITES_MAX_PER_ACCOUNT="3", **_cdp_env(key_id, secret))
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    buyer = Account.create()
    _calls, post = _poster(buyer)
    _install_poster(post)
    with TestClient(module.app) as http:
        key = _buy(http)
        _verify_payee(http, key, owner)
        secret_a = _shop(http, key, "shop-a", mode="test", path="/alpha")
        secret_b = _shop(http, key, "shop-b", mode="live", path="/beta")
        _encoded_a, paid_a = _pay(http, "shop-a", "/alpha", buyer, _NONCE)
        assert paid_a.status_code == 200, paid_a.text
        _encoded_b, paid_b = _pay(http, "shop-b", "/beta", buyer, _NONCE)
        assert paid_b.status_code in {200, 409}, paid_b.text
        if paid_b.status_code == 409:
            assert paid_b.json()["error"] == "receipt_conflict"
            assert "receipt" not in paid_b.json()
            return
        token = paid_b.json()["receipt"]
        claims = _claims(token)
        assert claims["aud"] == "shop-b"
        assert claims["sub"] == "/beta"
        assert claims["amt"]["network"] == "eip155:8453"
        with pytest.raises(ReceiptError):
            verify_receipt(token, secret=secret_b, site="shop-b", path="/alpha")
        with pytest.raises(ReceiptError):
            verify_receipt(token, secret=secret_a, site="shop-a", path="/alpha")


def test_same_nonce_different_payer_same_network_gets_its_own_receipt(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    first = Account.create()
    second = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _verify_payee(http, key, owner)
        _shop(http, key, "shop-a", mode="test", path="/alpha")
        _calls, post = _poster(first)
        _install_poster(post)
        _encoded, paid = _pay(http, "shop-a", "/alpha", first, _NONCE)
        assert paid.status_code == 200, paid.text
        _calls, post = _poster(second)
        _install_poster(post)
        _encoded, other = _pay(http, "shop-a", "/alpha", second, _NONCE)
        assert other.status_code == 200, other.text
        assert _claims(paid.json()["receipt"])["jti"] != _claims(other.json()["receipt"])["jti"]


def test_same_payer_same_nonce_other_network_gets_its_own_receipt(tmp_path, monkeypatch) -> None:
    key_id, secret, _key = _material()
    module = _load_app(tmp_path, SATSGATE_SITES_MAX_PER_ACCOUNT="3", **_cdp_env(key_id, secret))
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    buyer = Account.create()
    _calls, post = _poster(buyer)
    _install_poster(post)
    with TestClient(module.app) as http:
        key = _buy(http)
        _verify_payee(http, key, owner)
        _shop(http, key, "shop-a", mode="test", path="/alpha")
        _shop(http, key, "shop-b", mode="live", path="/beta")
        _encoded, first = _pay(http, "shop-a", "/alpha", buyer, _NONCE)
        assert first.status_code == 200, first.text
        _encoded, second = _pay(http, "shop-b", "/beta", buyer, _NONCE)
        assert second.status_code == 200, second.text
        assert _claims(first.json()["receipt"])["amt"]["network"] == "eip155:84532"
        assert _claims(second.json()["receipt"])["amt"]["network"] == "eip155:8453"
        assert _claims(first.json()["receipt"])["jti"] != _claims(second.json()["receipt"])["jti"]


def test_presenting_a_settled_signature_at_another_site_is_receipt_conflict(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_SITES_MAX_PER_ACCOUNT="3")
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    buyer = Account.create()
    _calls, post = _poster(buyer)
    _install_poster(post)
    with TestClient(module.app) as http:
        key = _buy(http)
        _verify_payee(http, key, owner)
        _shop(http, key, "shop-a", mode="test", path="/alpha")
        _shop(http, key, "shop-b", mode="test", path="/beta")
        encoded, paid = _pay(http, "shop-b", "/beta", buyer, _NONCE)
        assert paid.status_code == 200, paid.text
        with sqlite3.connect(module.config.DB_PATH) as conn:
            site_a = conn.execute("SELECT id FROM sites WHERE slug = 'shop-a'").fetchone()[0]
            conn.execute("UPDATE gate_receipts SET site_id = ? WHERE path = '/beta'", (site_a,))
            conn.commit()
        again = _gate(
            http,
            "POST",
            "/internal/gate/x402/receipt",
            json={"slug": "shop-b", "path": "/beta", "payment_signature": encoded},
        )
        assert again.status_code == 409, again.text
        assert again.json()["error"] == "receipt_conflict"
        assert "receipt" not in again.json()
        assert "." not in again.text.split("receipt_conflict")[0]


def test_receipt_ph_claim_is_the_bare_nonce(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    buyer = Account.create()
    _calls, post = _poster(buyer)
    _install_poster(post)
    with TestClient(module.app) as http:
        key = _buy(http)
        _verify_payee(http, key, owner)
        _shop(http, key, "shop-a", mode="test", path="/alpha")
        _encoded, paid = _pay(http, "shop-a", "/alpha", buyer, _NONCE)
        assert paid.status_code == 200, paid.text
        ph = _claims(paid.json()["receipt"])["ph"]
        assert ph == "ab" * 32
        assert ":" not in ph
        assert not ph.startswith("x402")


def test_lightning_receipt_of_another_site_is_receipt_conflict(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_SITES_MAX_PER_ACCOUNT="3")
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key = _buy(http)
        http.post(
            "/v1/client/payee",
            headers={"X-Api-Key": key},
            json={"payee_lightning_address": "merchant@pay.example"},
        )
        created = http.post(
            "/v1/sites",
            headers={"X-Api-Key": key},
            json={"slug": "shop-a", "display_name": "A", "origin_url": "https://a.example", "listed": False},
        )
        assert created.status_code == 200, created.text
        other = http.post(
            "/v1/sites",
            headers={"X-Api-Key": key},
            json={"slug": "shop-b", "display_name": "B", "origin_url": "https://b.example", "listed": False},
        )
        assert other.status_code == 200, other.text
        http.post("/v1/sites/shop-a/routes", headers={"X-Api-Key": key}, json={"path": "/paid", "price_sats": 21})
        http.post("/v1/admin/sites/shop-a/approve", headers={"X-Admin-Token": "test-admin-token"})
        http.post("/v1/admin/sites/shop-b/approve", headers={"X-Admin-Token": "test-admin-token"})
        quoted = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "shop-a", "path": "/paid"})
        assert quoted.status_code == 200, quoted.text
        preimage = http.get(f"/dev/mock/pay/{quoted.json()['payment_hash']}").json()["preimage"]
        paid = _gate(
            http,
            "POST",
            "/internal/gate/receipt",
            json={
                "slug": "shop-a",
                "path": "/paid",
                "authorization": f"L402 {quoted.json()['macaroon']}:{preimage}",
            },
        )
        assert paid.status_code == 200, paid.text
        from app.gate_receipts import ReceiptIssueError, existing_body

        with sqlite3.connect(module.config.DB_PATH) as conn:
            site_b = conn.execute("SELECT id, client_id FROM sites WHERE slug = 'shop-b'").fetchone()
        with pytest.raises(ReceiptIssueError) as caught:
            existing_body(
                quoted.json()["payment_hash"],
                secret=other.json()["origin_secret"],
                aud="shop-b",
                now=int(time.time()),
                site_id=int(site_b[0]),
                client_id=int(site_b[1]),
            )
        assert caught.value.code == "receipt_conflict"
        assert caught.value.status == 409
