"""A standard x402 client signs validBefore = its now + maxTimeoutSeconds. Fixed clock."""

from __future__ import annotations

import base64
import importlib
import json
import sqlite3
import time

import pytest
from eth_account import Account
from fastapi.testclient import TestClient

from test_x402 import _enable_x402, _gate, _load_app, _patch_dns, _site, _verify_payee

T0 = 1_800_000_000
WINDOW = 60
URL = "https://gate.test/shop/item"
_BUYER = "203.0.113.77"


@pytest.fixture()
def x402(tmp_path):
    _load_app(tmp_path)
    return importlib.import_module("app.x402")


def _offer(x402):
    pay_to = Account.create().address
    req = x402.accept_for(
        resource_url=URL,
        amount=10000,
        pay_to=pay_to,
        timeout_seconds=WINDOW,
        network=x402.NETWORK_SEPOLIA,
    )
    return {
        "expires_at": T0 + WINDOW,
        "resource_url": URL,
        "network": x402.NETWORK_SEPOLIA,
        "requirements": req,
        "pay_to": pay_to,
        "amount_usd_atomic": 10000,
    }


def _sign(offer, accept, *, client_now):
    """What the official client does: validBefore = client_now + maxTimeoutSeconds, validAfter 0."""
    return {
        "x402Version": 2,
        "resource": {"url": URL},
        "accepted": dict(accept),
        "payload": {
            "signature": "0x" + "11" * 65,
            "authorization": {
                "from": Account.create().address,
                "to": offer["pay_to"],
                "value": "10000",
                "validAfter": "0",
                "validBefore": str(client_now + int(accept["maxTimeoutSeconds"])),
                "nonce": "0x" + "ab" * 32,
            },
        },
    }


def _accept(encoded: str) -> dict:
    document = json.loads(base64.standard_b64decode(encoded))
    return document["accepts"][0]


def _pin(monkeypatch):
    state = {"now": int(time.time())}

    def clock() -> float:
        return float(state["now"])

    for name in ("app.main", "app.internal_gate", "app.x402", "app.x402_service", "app.x402_topup"):
        monkeypatch.setattr(importlib.import_module(name).time, "time", clock)
    return state


def _row(module, offer_id: str):
    with sqlite3.connect(module.config.DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute("SELECT * FROM payment_offers WHERE id = ?", (offer_id,)).fetchone()


@pytest.mark.parametrize(
    "served_at,signed_at",
    [(T0, T0), (T0, T0 + 1), (T0, T0 + 10), (T0 + 20, T0 + 21), (T0 + 29, T0 + 39)],
)
def test_sw_1_signature_a_little_later_is_accepted(x402, served_at, signed_at):
    offer = _offer(x402)
    accept = x402.served_accept(offer["requirements"], expires_at=offer["expires_at"], now=served_at)
    payload = _sign(offer, accept, client_now=signed_at)
    x402.validate_payload(payload, offer=offer, now=min(signed_at, offer["expires_at"] - 1))


def test_sw_2_served_window_is_left_minus_margin(x402):
    offer = _offer(x402)
    fresh = x402.served_accept(offer["requirements"], expires_at=T0 + WINDOW, now=T0)
    reused = x402.served_accept(offer["requirements"], expires_at=T0 + WINDOW, now=T0 + 20)
    assert fresh["maxTimeoutSeconds"] == WINDOW - x402.SIGNING_MARGIN_SECONDS
    assert reused["maxTimeoutSeconds"] == 30
    assert offer["requirements"]["maxTimeoutSeconds"] == WINDOW
    assert fresh is not offer["requirements"]


def test_sw_3_after_the_offer_end_is_still_expired(x402):
    offer = _offer(x402)
    accept = x402.served_accept(offer["requirements"], expires_at=offer["expires_at"], now=T0)
    late = _sign(offer, accept, client_now=T0 + x402.SIGNING_MARGIN_SECONDS + 1)
    with pytest.raises(x402.X402Error) as err:
        x402.validate_payload(late, offer=offer, now=T0 + 1)
    assert err.value.code == "expired"
    with pytest.raises(x402.X402Error) as ended:
        x402.validate_payload(_sign(offer, accept, client_now=T0), offer=offer, now=T0 + WINDOW)
    assert ended.value.code == "expired"
    forged = _sign(offer, accept, client_now=T0)
    forged["payload"]["authorization"]["validBefore"] = str(offer["expires_at"] + 1)
    with pytest.raises(x402.X402Error) as past:
        x402.validate_payload(forged, offer=offer, now=T0 + 1)
    assert past.value.code == "expired"


def test_sw_4_valid_after_in_the_future_is_still_expired(x402):
    offer = _offer(x402)
    accept = x402.served_accept(offer["requirements"], expires_at=offer["expires_at"], now=T0)
    payload = _sign(offer, accept, client_now=T0)
    payload["payload"]["authorization"]["validAfter"] = str(T0 + 5)
    with pytest.raises(x402.X402Error) as err:
        x402.validate_payload(payload, offer=offer, now=T0)
    assert err.value.code == "expired"


def test_sw_5_reuse_floor_is_margin_plus_minimum(x402):
    assert x402.reuse_floor(T0) == T0 + x402.SIGNING_MARGIN_SECONDS + x402.MIN_SERVED_SECONDS
    assert x402.SIGNING_MARGIN_SECONDS == 10
    assert x402.MIN_SERVED_SECONDS == 20


def test_sw_6_served_value_never_drops_below_one(x402):
    offer = _offer(x402)
    served = x402.served_accept(offer["requirements"], expires_at=T0 + WINDOW, now=T0 + WINDOW)
    assert served["maxTimeoutSeconds"] == 1


def test_sw_7_facilitator_gets_what_the_buyer_accepted(x402):
    offer = _offer(x402)
    accept = x402.served_accept(offer["requirements"], expires_at=offer["expires_at"], now=T0 + 20)
    sent = x402.facilitator_requirements(offer["requirements"], _sign(offer, accept, client_now=T0 + 20))
    assert sent["maxTimeoutSeconds"] == 30
    assert offer["requirements"]["maxTimeoutSeconds"] == WINDOW
    forged = dict(accept, maxTimeoutSeconds=3600)
    assert x402.facilitator_requirements(offer["requirements"], {"accepted": forged})["maxTimeoutSeconds"] == WINDOW


@pytest.mark.parametrize("bad", [0, True, "50", 61, -1])
def test_sw_8_accepted_timeout_outside_the_stored_window_is_rejected(x402, bad):
    offer = _offer(x402)
    accept = x402.served_accept(offer["requirements"], expires_at=offer["expires_at"], now=T0)
    payload = _sign(offer, accept, client_now=T0)
    payload["accepted"]["maxTimeoutSeconds"] = bad
    with pytest.raises(x402.X402Error) as err:
        x402.validate_payload(payload, offer=offer, now=T0)
    assert err.value.code == "bad_signature"


def test_sw_9_route_reuses_above_the_floor_and_issues_below_it(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    clock = _pin(monkeypatch)
    owner = Account.create()
    with TestClient(module.app) as http:
        from test_x402 import _buy

        key = _buy(http)
        _verify_payee(http, key, owner)
        _site(http, key, path="/paid", body={"price_currency": "usd", "price_usd_atomic": 10_000})
        _enable_x402(http, key)
        clock["now"] = int(time.time())

        def challenge():
            response = _gate(
                http,
                "POST",
                "/internal/gate/challenge",
                json={"slug": "my-shop", "path": "/paid"},
                headers={"X-Satsgate-Buyer-Ip": _BUYER},
            )
            assert response.status_code == 200, response.text
            return response.json()

        first = challenge()
        x402 = importlib.import_module("app.x402")
        assert first["reused"] is False
        assert _accept(first["payment_required"])["maxTimeoutSeconds"] == x402.offer_timeout_seconds() - 10
        row = _row(module, first["offer_id"])
        stored = json.loads(row["requirements_json"])
        assert stored["maxTimeoutSeconds"] == int(row["expires_at"]) - int(row["created_at"])
        db_x402 = importlib.import_module("app.db_x402")
        common = dict(
            client_id=row["client_id"],
            resource=row["resource"],
            price_currency=row["price_currency"],
            main_sats=row["amount_sats"],
            main_usd=row["amount_usd_atomic"],
            pay_to=row["pay_to"],
            buyer_ip_hash=row["buyer_ip_hash"],
            max_uses=row["max_uses"],
            access_seconds=row["access_seconds"],
            network=row["network"],
        )
        expires = int(row["expires_at"])
        assert db_x402.find_reusable_offer(module.config.DB_PATH, now=expires - 31, **common)["id"] == first["offer_id"]
        assert db_x402.find_reusable_offer(module.config.DB_PATH, now=expires - 30, **common) is None
        clock["now"] = expires - 31
        again = challenge()
        assert again["reused"] is True
        assert again["offer_id"] == first["offer_id"]
        left = expires - clock["now"]
        assert _accept(again["payment_required"])["maxTimeoutSeconds"] == left - x402.SIGNING_MARGIN_SECONDS
        assert json.loads(_row(module, first["offer_id"])["requirements_json"])["maxTimeoutSeconds"] == stored["maxTimeoutSeconds"]
        clock["now"] = expires - 30
        fresh = challenge()
        assert fresh["reused"] is False
        assert fresh["offer_id"] != first["offer_id"]
        assert _accept(fresh["payment_required"])["maxTimeoutSeconds"] == x402.offer_timeout_seconds() - 10


def test_sw_12_amount_topup_stays_payable_one_second_later(tmp_path, monkeypatch):
    """POST /v1/topup/usdc advertises the signing window, and a standard client can pay it."""
    treasury = Account.create().address
    payer = Account.create()
    module = _load_app(tmp_path, SATSGATE_TREASURY_EVM_ADDRESS=treasury)
    clock = _pin(monkeypatch)
    from test_x402 import _TX, _buy, _install_poster, _poster

    with TestClient(module.app) as http:
        key = _buy(http)
        issued_at = int(time.time())
        clock["now"] = issued_at
        offered = http.post("/v1/topup/usdc", headers={"X-Api-Key": key}, json={"usd": "1.00"})
        assert offered.status_code == 402, offered.text
        x402 = importlib.import_module("app.x402")
        window = x402.offer_timeout_seconds()
        document = json.loads(base64.standard_b64decode(offered.headers["PAYMENT-REQUIRED"]))
        accept = document["accepts"][0]
        assert accept["maxTimeoutSeconds"] == window - x402.SIGNING_MARGIN_SECONDS
        stored = json.loads(_row(module, offered.json()["offer_id"])["requirements_json"])
        assert stored["maxTimeoutSeconds"] == window
        signed_at = issued_at + 1
        clock["now"] = signed_at
        payload = {
            "x402Version": 2,
            "resource": document["resource"],
            "accepted": accept,
            "payload": {
                "signature": "0x" + "11" * 65,
                "authorization": {
                    "from": payer.address,
                    "to": accept["payTo"],
                    "value": accept["amount"],
                    "validAfter": "0",
                    "validBefore": str(issued_at + 1 + int(accept["maxTimeoutSeconds"])),
                    "nonce": "0x" + "ab" * 32,
                },
            },
        }
        encoded = base64.standard_b64encode(json.dumps(payload).encode()).decode()
        calls, post = _poster(payer)
        _install_poster(post)
        saved = http.post(
            "/v1/topup/usdc",
            headers={"X-Api-Key": key, "PAYMENT-SIGNATURE": encoded},
            json={"usd": "1.00"},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["tx"] == _TX
        assert [url for url, _body in calls if url.endswith("/verify")]
        assert [url for url, _body in calls if url.endswith("/settle")]
        for _url, sent in calls:
            assert sent["paymentRequirements"]["maxTimeoutSeconds"] == accept["maxTimeoutSeconds"]


def test_sw_10_pack_reuses_above_the_floor_and_issues_below_it(tmp_path, monkeypatch):
    treasury = Account.create().address
    module = _load_app(tmp_path, SATSGATE_TREASURY_EVM_ADDRESS=treasury)
    clock = _pin(monkeypatch)
    with TestClient(module.app) as http:
        from test_x402 import _buy

        _buy(http)
        with sqlite3.connect(module.config.DB_PATH) as conn:
            client_id = conn.execute("SELECT id FROM clients").fetchone()[0]
        clock["now"] = int(time.time())
        topup = importlib.import_module("app.x402_topup")
        plan = importlib.import_module("app.plans").get_plan("starter")
        url = "https://api.test/v1/topup/starter/x402"

        def issue():
            return topup.issue(client_id=client_id, plan=plan, resource_url=url)

        first = issue()
        x402 = importlib.import_module("app.x402")
        assert first["reused"] is False
        assert _accept(first["payment_required"])["maxTimeoutSeconds"] == x402.offer_timeout_seconds() - 10
        row = _row(module, first["offer_id"])
        db_x402 = importlib.import_module("app.db_x402")
        common = dict(
            client_id=client_id,
            resource=row["resource"],
            pay_to=row["pay_to"],
            amount_usd_atomic=row["amount_usd_atomic"],
            grant_credits=row["grant_credits"],
            network=row["network"],
        )
        expires = int(row["expires_at"])
        assert db_x402.find_topup_offer(module.config.DB_PATH, now=expires - 31, **common)["id"] == first["offer_id"]
        assert db_x402.find_topup_offer(module.config.DB_PATH, now=expires - 30, **common) is None
        clock["now"] = expires - 31
        again = issue()
        assert again["reused"] is True
        assert again["offer_id"] == first["offer_id"]
        assert _accept(again["payment_required"])["maxTimeoutSeconds"] == 31 - x402.SIGNING_MARGIN_SECONDS
        clock["now"] = expires - 30
        fresh = issue()
        assert fresh["reused"] is False
        assert fresh["offer_id"] != first["offer_id"]


def test_sw_11_gate_lightning_quote_reuses_above_the_floor_and_reissues_below_it(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    clock = _pin(monkeypatch)
    owner = Account.create()
    with TestClient(module.app) as http:
        from test_x402 import _buy

        key = _buy(http)
        _verify_payee(http, key, owner)
        _site(http, key, path="/blog/post", body={"price_sats": 21, "max_uses": 1})
        turned = http.patch("/v1/sites/my-shop", headers={"X-Api-Key": key}, json={"rail_x402": True})
        assert turned.status_code == 200, turned.text
        clock["now"] = int(time.time())

        def challenge():
            response = _gate(
                http,
                "POST",
                "/internal/gate/challenge",
                json={"slug": "my-shop", "path": "/blog/post"},
                headers={"X-Satsgate-Buyer-Ip": _BUYER},
            )
            assert response.status_code == 200, response.text
            return response.json()

        first = challenge()
        x402 = importlib.import_module("app.x402")
        assert "invoice" in first
        assert first["reused"] is False
        window = x402.offer_timeout_seconds()
        assert _accept(first["payment_required"])["maxTimeoutSeconds"] == window - 10
        expires = int(first["x402"]["expires_at"])
        clock["now"] = expires - 31
        again = challenge()
        assert again["reused"] is True
        assert again["payment_hash"] == first["payment_hash"]
        assert int(again["x402"]["expires_at"]) == expires
        assert _accept(again["payment_required"])["maxTimeoutSeconds"] == 31 - x402.SIGNING_MARGIN_SECONDS
        clock["now"] = expires - 30
        fresh = challenge()
        assert fresh["payment_hash"] == first["payment_hash"]
        assert int(fresh["x402"]["expires_at"]) == clock["now"] + window
        assert _accept(fresh["payment_required"])["maxTimeoutSeconds"] == window - 10
