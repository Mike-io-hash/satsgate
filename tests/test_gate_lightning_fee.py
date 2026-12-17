"""Lightning unlocks on the hosted gate take the normal service fee."""

from __future__ import annotations

import sqlite3

from eth_account import Account
from fastapi.testclient import TestClient

from test_x402 import _credits, _enable_x402, _gate, _install_poster, _load_app, _patch_dns, _poster, _verify_payee
from test_x402 import _payload


def _issue(http, slug: str, path: str):
    quoted = _gate(http, "POST", "/internal/gate/challenge", json={"slug": slug, "path": path})
    assert quoted.status_code == 200, quoted.text
    body = quoted.json()
    preimage = http.get(f"/dev/mock/pay/{body['payment_hash']}").json()["preimage"]
    return body, preimage


def _unlock(http, slug: str, path: str, body: dict, preimage: str):
    return _gate(
        http,
        "POST",
        "/internal/gate/receipt",
        json={"slug": slug, "path": path, "authorization": f"L402 {body['macaroon']}:{preimage}"},
    )


def _shop(http, key: str, slug: str, *, test_usdc: bool) -> None:
    created = http.post(
        "/v1/sites",
        headers={"X-Api-Key": key},
        json={"slug": slug, "display_name": slug, "origin_url": f"https://{slug}.example", "listed": False},
    )
    assert created.status_code == 200, created.text
    route = http.post(
        f"/v1/sites/{slug}/routes",
        headers={"X-Api-Key": key},
        json={"path": "/paid", "price_sats": 21},
    )
    assert route.status_code == 200, route.text
    approved = http.post(f"/v1/admin/sites/{slug}/approve", headers={"X-Admin-Token": "test-admin-token"})
    assert approved.status_code == 200, approved.text
    if test_usdc:
        updated = http.patch(
            f"/v1/sites/{slug}",
            headers={"X-Api-Key": key},
            json={"rail_x402": True, "rail_lightning": True, "x402_mode": "test"},
        )
        assert updated.status_code == 200, updated.text


def _deltas(module, client_id: int) -> list[int]:
    with sqlite3.connect(module.config.DB_PATH) as conn:
        rows = conn.execute(
            "SELECT delta_msat FROM ledger WHERE client_id = ? AND reason = 'paywall_verify' ORDER BY id",
            (client_id,),
        ).fetchall()
    return [int(row[0]) for row in rows]


def test_lightning_unlock_on_a_site_with_usdc_test_mode_takes_the_normal_fee(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_FREE_QUOTA="0", SATSGATE_SITES_MAX_PER_ACCOUNT="3")
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    with TestClient(module.app) as http:
        from test_x402 import _buy

        key = _buy(http)
        _verify_payee(http, key, owner)
        http.post(
            "/v1/client/payee",
            headers={"X-Api-Key": key},
            json={"payee_lightning_address": "merchant@pay.example"},
        )
        _shop(http, key, "normal-shop", test_usdc=False)
        _shop(http, key, "test-shop", test_usdc=True)
        with sqlite3.connect(module.config.DB_PATH) as conn:
            client_id = conn.execute("SELECT id FROM clients LIMIT 1").fetchone()[0]
        before = _credits(http, key)
        for _ in range(3):
            body, preimage = _issue(http, "normal-shop", "/paid")
            paid = _unlock(http, "normal-shop", "/paid", body, preimage)
            assert paid.status_code == 200, paid.text
        normal = _credits(http, key)
        for _ in range(3):
            body, preimage = _issue(http, "test-shop", "/paid")
            paid = _unlock(http, "test-shop", "/paid", body, preimage)
            assert paid.status_code == 200, paid.text
        test_balance = _credits(http, key)
        assert normal - before == test_balance - normal
        assert normal < before
        with sqlite3.connect(module.config.DB_PATH) as conn:
            modes = conn.execute(
                "SELECT test_mode FROM paywall_challenges WHERE resource LIKE 'gate:test-shop:%'"
            ).fetchall()
            charged = conn.execute(
                "SELECT charged FROM gate_receipts WHERE path = '/paid' AND rail = 'lightning'"
            ).fetchall()
        assert modes and all(int(row[0]) == 0 for row in modes)
        assert charged and all(int(row[0]) == 1 for row in charged)
        assert _deltas(module, client_id)


def test_lightning_unlock_counts_toward_free_unlocks_on_usdc_test_sites(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_FREE_QUOTA="2")
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    with TestClient(module.app) as http:
        from test_x402 import _buy

        key = _buy(http)
        _verify_payee(http, key, owner)
        http.post(
            "/v1/client/payee",
            headers={"X-Api-Key": key},
            json={"payee_lightning_address": "merchant@pay.example"},
        )
        _shop(http, key, "test-shop", test_usdc=True)
        before = http.get("/v1/balance", headers={"X-Api-Key": key}).json()["free_unlocks_remaining"]
        body, preimage = _issue(http, "test-shop", "/paid")
        paid = _unlock(http, "test-shop", "/paid", body, preimage)
        assert paid.status_code == 200, paid.text
        after = http.get("/v1/balance", headers={"X-Api-Key": key}).json()["free_unlocks_remaining"]
        assert after == before - 1


def test_sats_priced_x402_test_mode_keeps_the_offer_when_lightning_cannot_be_issued(tmp_path, monkeypatch) -> None:
    """A sats-priced test-mode route still returns the x402 offer when Lightning cannot be issued."""
    module = _load_app(tmp_path, SATSGATE_FREE_QUOTA="0")
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    with TestClient(module.app) as http:
        from test_x402 import _buy

        key = _buy(http)
        _verify_payee(http, key, owner)
        http.post(
            "/v1/client/payee",
            headers={"X-Api-Key": key},
            json={"payee_lightning_address": "merchant@pay.example"},
        )
        created = http.post(
            "/v1/sites",
            headers={"X-Api-Key": key},
            json={"slug": "trial-shop", "display_name": "Trial", "origin_url": "https://origin.example", "listed": False},
        )
        assert created.status_code == 200, created.text
        route = http.post(
            "/v1/sites/trial-shop/routes",
            headers={"X-Api-Key": key},
            json={"path": "/paid", "price_sats": 21},
        )
        assert route.status_code == 200, route.text
        approved = http.post("/v1/admin/sites/trial-shop/approve", headers={"X-Admin-Token": "test-admin-token"})
        assert approved.status_code == 200, approved.text
        updated = http.patch(
            "/v1/sites/trial-shop",
            headers={"X-Api-Key": key},
            json={"rail_x402": True, "rail_lightning": True, "x402_mode": "test"},
        )
        assert updated.status_code == 200, updated.text
        with sqlite3.connect(module.config.DB_PATH) as conn:
            conn.execute("UPDATE clients SET balance_msat = 0")
        issued = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "trial-shop", "path": "/paid"})
        assert issued.status_code == 200, issued.text
        assert issued.headers["payment-required"]
        body = issued.json()
        assert body["payment_required"]
        assert "invoice" not in body


def test_usdc_test_mode_receipts_still_do_not_debit(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_FREE_QUOTA="0")
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    buyer = Account.create()
    with TestClient(module.app) as http:
        from test_x402 import _buy

        key = _buy(http)
        _verify_payee(http, key, owner)
        created = http.post(
            "/v1/sites",
            headers={"X-Api-Key": key},
            json={"slug": "my-shop", "display_name": "My Shop", "origin_url": "https://origin.example", "listed": False},
        )
        assert created.status_code == 200, created.text
        added = http.post(
            "/v1/sites/my-shop/routes",
            headers={"X-Api-Key": key},
            json={"path": "/paid", "price_currency": "usd", "price_usd_atomic": 10_000},
        )
        assert added.status_code == 200, added.text
        http.post("/v1/admin/sites/my-shop/approve", headers={"X-Admin-Token": "test-admin-token"})
        _enable_x402(http, key)
        _calls, post = _poster(buyer)
        _install_poster(post)
        before = _credits(http, key)
        quoted = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/paid"})
        assert quoted.status_code == 200, quoted.text
        encoded = _payload(quoted.headers["payment-required"], buyer, quoted.json()["expires_at"])
        paid = _gate(
            http,
            "POST",
            "/internal/gate/x402/receipt",
            json={"slug": "my-shop", "path": "/paid", "payment_signature": encoded},
        )
        assert paid.status_code == 200, paid.text
        assert _credits(http, key) == before
        with sqlite3.connect(module.config.DB_PATH) as conn:
            charged = conn.execute("SELECT charged FROM gate_receipts WHERE rail = 'x402'").fetchone()
        assert int(charged[0]) == 0
