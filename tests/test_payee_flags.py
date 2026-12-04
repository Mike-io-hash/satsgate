"""Payout-address mark: blocked addresses, conservative lift, admin view, whole paid-service pause."""

from __future__ import annotations

import os
import sqlite3
import time

from eth_account import Account
from test_receipt_acceptance import _mod
from fastapi.testclient import TestClient
from test_x402 import _buy, _gate, _load_app, _patch_dns, _sign, _site, _verify_payee

ADMIN = {"X-Admin-Token": "test-admin-token"}


def _ofac(path, *addresses) -> None:
    path.write_text("".join(a.lower() + "\n" for a in addresses) or "# empty\n", encoding="utf-8")
    stamp = time.time() + 5 + len(list(path.parent.iterdir()))
    os.utime(path, (stamp, stamp))


def _app(tmp_path, monkeypatch, ofac_file):
    module = _load_app(tmp_path, SATSGATE_OFAC_EVM_FILE=str(ofac_file), SATSGATE_GEOBLOCK_COUNTRIES="")
    _patch_dns(monkeypatch, module)
    return module


def _db(tmp_path):
    conn = sqlite3.connect(tmp_path / "satsgate_test.sqlite3")
    conn.row_factory = sqlite3.Row
    return conn


def _flagged_at(tmp_path, client_id=1):
    with _db(tmp_path) as conn:
        row = conn.execute("SELECT payee_flagged_at FROM clients WHERE id = ?", (client_id,)).fetchone()
    return None if row is None else row["payee_flagged_at"]


def _events(tmp_path):
    with _db(tmp_path) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM payee_flag_events ORDER BY id").fetchall()]


def _seller(http, owner):
    key = _buy(http)
    _verify_payee(http, key, owner)
    return key


def _flag(module, ofac_file, owner):
    _ofac(ofac_file, owner.address)
    _mod("app.ofac").refresh()


def test_flag_records_the_flagging_address_and_audits(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    owner = Account.create()
    with TestClient(module.app) as http:
        _seller(http, owner)
        _flag(module, ofac_file, owner)
        listed = http.get("/v1/admin/payee-flags", headers=ADMIN).json()
    assert _flagged_at(tmp_path) is not None
    assert [a["client_id"] for a in listed["flagged_accounts"]] == [1]
    assert listed["flagged_accounts"][0]["clear_check"] == "address_still_listed"
    assert len(listed["blocked_addresses"]) == 1
    assert owner.address.lower() not in str(listed).lower()
    actions = [e["action"] for e in _events(tmp_path)]
    assert "flagged" in actions and "address_blocked" in actions


def test_new_clean_address_does_not_lift_and_old_address_stays_blocked(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    owner, clean = Account.create(), Account.create()
    with TestClient(module.app) as http:
        key = _seller(http, owner)
        _flag(module, ofac_file, owner)
        _verify_payee(http, key, clean)
        assert _flagged_at(tmp_path) is not None
        back = http.post(
            "/v1/client/payee/evm/challenge",
            headers={"X-Api-Key": key},
            json={"address": owner.address},
        )
        assert back.status_code == 403, back.text
        assert back.json()["error"] == "paid_service_paused"
        _ofac(ofac_file)
        _mod("app.ofac").refresh()
        assert _flagged_at(tmp_path) is None
        still_blocked = http.post(
            "/v1/client/payee/evm/challenge",
            headers={"X-Api-Key": key},
            json={"address": owner.address},
        )
    assert still_blocked.status_code == 403, still_blocked.text
    assert still_blocked.json()["error"] == "payee_not_allowed"


def test_lift_only_when_recorded_address_leaves_the_list(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    owner = Account.create()
    with TestClient(module.app) as http:
        _seller(http, owner)
        _flag(module, ofac_file, owner)
        assert _flagged_at(tmp_path) is not None
        ofac_file.unlink()
        _mod("app.ofac").refresh()
        assert _flagged_at(tmp_path) is not None, "a missing list never lifts"
        _ofac(ofac_file)
        _mod("app.ofac").refresh()
    assert _flagged_at(tmp_path) is None
    lifted = [e for e in _events(tmp_path) if e["action"] == "unflagged"]
    assert len(lifted) == 1 and lifted[0]["source"] in {"ofac_reload", "ofac_check"}


def test_startup_pass_backfills_listed_current_and_never_lifts(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    listed_owner, moved_owner = Account.create(), Account.create()
    with TestClient(module.app) as http:
        _seller(http, listed_owner)
        key2 = _buy(http)
        _verify_payee(http, key2, moved_owner)
    with _db(tmp_path) as conn:
        conn.execute("UPDATE clients SET payee_flagged_at = 1")
        conn.execute("DELETE FROM payee_blocked_addresses")
        conn.execute("DELETE FROM schema_migrations WHERE name = 'payee_flag_startup_pass'")
        conn.commit()
    _ofac(ofac_file, listed_owner.address)
    flags = module.payee_flags
    assert flags.startup_pass() == "done"
    assert flags.startup_pass() == "already_done"
    assert _flagged_at(tmp_path, 1) is not None
    assert _flagged_at(tmp_path, 2) is not None
    with _db(tmp_path) as conn:
        rows = conn.execute("SELECT client_id, source FROM payee_blocked_addresses").fetchall()
    assert [(r["client_id"], r["source"]) for r in rows] == [(1, "startup")]


def test_startup_pass_defers_without_list(tmp_path, monkeypatch):
    ofac_file = tmp_path / "missing-ofac.txt"
    _app(tmp_path, monkeypatch, ofac_file)
    with _db(tmp_path) as conn:
        conn.execute("DELETE FROM schema_migrations WHERE name = 'payee_flag_startup_pass'")
        conn.commit()
    assert _mod("app.payee_flags").startup_pass() == "deferred"


def test_patch_refuses_to_turn_usdc_on_while_flagged(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    owner = Account.create()
    with TestClient(module.app) as http:
        key = _seller(http, owner)
        _site(http, key, path="/paid", body={"price_sats": 21})
        _flag(module, ofac_file, owner)
        refused = http.patch("/v1/sites/my-shop", headers={"X-Api-Key": key}, json={"rail_x402": True})
        client = http.get("/v1/client", headers={"X-Api-Key": key}).json()
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"] == "payee_flagged"
    assert "contact Satsgate support" in refused.json()["hint"]
    assert client["payee_flagged"] is True
    assert "Paid service is paused for this account" in client["payee_flag_next_step"]


def test_admin_unflag_and_unblock_rules(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    owner = Account.create()
    with TestClient(module.app) as http:
        _seller(http, owner)
        _flag(module, ofac_file, owner)
        listed = http.get("/v1/admin/payee-flags", headers=ADMIN).json()
        blocked_id = listed["blocked_addresses"][0]["id"]
        still = http.post("/v1/admin/clients/1/payee-flag/clear", headers=ADMIN, json={"reason": "checked"})
        still_unblock = http.post(f"/v1/admin/payee-blocked-addresses/{blocked_id}/unblock", headers=ADMIN, json={"reason": "checked"})
        blank = http.post("/v1/admin/clients/1/payee-flag/clear", headers=ADMIN, json={"reason": "   "})
        _ofac(ofac_file)
        _mod("app.ofac").refresh()
        # The consult above lifts it automatically; flag again by hand is not needed.
    assert still.status_code == 409 and still.json()["error"] == "address_still_listed"
    assert still_unblock.status_code == 409 and still_unblock.json()["error"] == "address_still_listed"
    assert blank.status_code in {400, 422}


def test_admin_refuses_unknown_origin_and_missing_list(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    owner = Account.create()
    with TestClient(module.app) as http:
        _seller(http, owner)
        with _db(tmp_path) as conn:
            conn.execute("UPDATE clients SET payee_flagged_at = 1")
            conn.commit()
        unknown = http.post("/v1/admin/clients/1/payee-flag/clear", headers=ADMIN, json={"reason": "checked"})
        ofac_file.unlink()
        missing = http.post("/v1/admin/clients/1/payee-flag/clear", headers=ADMIN, json={"reason": "checked"})
    assert unknown.status_code == 409 and unknown.json()["error"] == "origin_address_unknown"
    assert missing.status_code == 503 and missing.json()["error"] == "ofac_list_unavailable"
    assert _flagged_at(tmp_path) is not None


def test_whole_paid_service_paused_on_every_rail_and_topups(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    owner = Account.create()
    with TestClient(module.app) as http:
        key = _seller(http, owner)
        _site(http, key, path="/paid", body={"price_sats": 21})
        before = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/paid"})
        assert before.status_code == 200, before.text
        _flag(module, ofac_file, owner)
        challenge = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/paid"})
        core = http.post("/v1/paywall/challenge", headers={"X-Api-Key": key}, json={"amount_sats": 21, "resource": "r"})
        topup = http.post("/v1/topup/lightning", headers={"X-Api-Key": key}, json={"sats": 1000})
        compliance = http.get("/v1/admin/compliance", headers=ADMIN).json()
    for response in (challenge, core):
        assert response.status_code == 503, response.text
        assert response.json()["error"] == "service_unavailable"
        assert "sanction" not in response.text.lower()
    assert topup.status_code == 403 and topup.json()["error"] == "paid_service_paused"
    assert compliance["payee_flagged_accounts"] == 1


def test_unflagged_accounts_and_suspension_are_unchanged(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    owner = Account.create()
    with TestClient(module.app) as http:
        key = _seller(http, owner)
        _site(http, key, path="/paid", body={"price_sats": 21})
        challenge = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/paid"})
        client = http.get("/v1/client", headers={"X-Api-Key": key}).json()
    assert challenge.status_code == 200, challenge.text
    assert client["payee_flagged"] is False and client["payee_flag_next_step"] is None
    with _db(tmp_path) as conn:
        assert conn.execute("SELECT suspended_at FROM clients WHERE id = 1").fetchone()["suspended_at"] is None


def _challenge(http):
    return _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/paid"})


def test_receipts_paused_on_both_rails_and_lightning_returns_after_lift(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    owner = Account.create()
    with TestClient(module.app) as http:
        key = _seller(http, owner)
        _site(http, key, path="/paid", body={"price_sats": 21})
        _flag(module, ofac_file, owner)
        ln = _gate(http, "POST", "/internal/gate/receipt", json={"slug": "my-shop", "path": "/paid", "authorization": "L402 x"})
        x4 = _gate(
            http,
            "POST",
            "/internal/gate/x402/receipt",
            json={"slug": "my-shop", "path": "/paid", "payment_signature": "not-a-signature"},
        )
        for response in (ln, x4):
            assert response.status_code == 503, response.text
            assert response.json()["error"] == "service_unavailable"
            assert "sanction" not in response.text.lower()
        _ofac(ofac_file)
        _mod("app.ofac").refresh()
        assert _flagged_at(tmp_path) is None
        again = _challenge(http)
    assert again.status_code == 200, again.text
    assert "invoice" in again.json()


def test_lightning_topup_issued_before_the_flag_is_still_credited(tmp_path, monkeypatch):
    from test_x402 import _auth

    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    owner = Account.create()
    with TestClient(module.app) as http:
        key = _seller(http, owner)
        started = http.post("/v1/topup/lightning", headers={"X-Api-Key": key}, json={"sats": 1000})
        assert started.status_code == 402, started.text
        body = started.json()
        preimage = http.get(f"/dev/mock/pay/{body['payment_hash']}").json()["preimage"]
        before = http.get("/v1/client", headers={"X-Api-Key": key}).json()
        _flag(module, ofac_file, owner)
        new_quote = http.post("/v1/topup/lightning", headers={"X-Api-Key": key}, json={"sats": 1000})
        claimed = http.post(
            "/v1/topup/lightning",
            headers={"X-Api-Key": key, "Authorization": _auth(body["macaroon"], preimage)},
            json={"sats": 1000},
        )
        after = http.get("/v1/client", headers={"X-Api-Key": key}).json()
    assert new_quote.status_code == 403 and new_quote.json()["error"] == "paid_service_paused"
    assert claimed.status_code == 200, claimed.text
    assert after["balance_sats"] > before["balance_sats"] or after.get("balance_msat", 0) > before.get("balance_msat", 0)


def test_admin_unblock_success_is_audited(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    owner = Account.create()
    with TestClient(module.app) as http:
        _seller(http, owner)
        _flag(module, ofac_file, owner)
        blocked_id = http.get("/v1/admin/payee-flags", headers=ADMIN).json()["blocked_addresses"][0]["id"]
        _ofac(ofac_file)
        _mod("app.ofac").refresh()
        ok = http.post(
            f"/v1/admin/payee-blocked-addresses/{blocked_id}/unblock",
            headers=ADMIN,
            json={"reason": "address left the list"},
        )
    assert ok.status_code == 200, ok.text
    events = [e for e in _events(tmp_path) if e["action"] == "address_unblocked"]
    assert len(events) == 1
    assert events[0]["source"] == "admin" and events[0]["reason"] == "address left the list"
    assert owner.address.lower() not in str(events).lower()


def test_connecting_a_listed_address_flags_and_pauses_and_lifts_only_when_it_leaves(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    listed, clean = Account.create(), Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _site(http, key, path="/paid", body={"price_sats": 21})
        assert _challenge(http).status_code == 200
        _ofac(ofac_file, listed.address)
        _mod("app.ofac").refresh()
        refused = http.post(
            "/v1/client/payee/evm/challenge",
            headers={"X-Api-Key": key},
            json={"address": listed.address},
        )
        assert refused.status_code == 403, refused.text
        body = refused.json()
        assert body["error"] == "paid_service_paused"
        assert body["payee_flagged"] is True
        assert "Paid service is paused" in body["hint"]
        assert "support" in body["hint"].lower()
        assert "sanction" not in refused.text.lower() and "ofac" not in refused.text.lower()
        assert _flagged_at(tmp_path) is not None
        client = http.get("/v1/client", headers={"X-Api-Key": key}).json()
        assert client["payee_flagged"] is True
        assert client["payee_evm_verified"] is False
        assert "Paid service is paused" in (client["payee_flag_next_step"] or "")
        listed_admin = http.get("/v1/admin/payee-flags", headers=ADMIN).json()
        assert listed_admin["flagged_accounts"][0]["clear_check"] == "address_still_listed"
        assert listed.address.lower() not in str(listed_admin).lower()
        assert http.get("/v1/admin/compliance", headers=ADMIN).json()["payee_flagged_accounts"] == 1
        assert _challenge(http).status_code == 503
        topup = http.post("/v1/topup/lightning", headers={"X-Api-Key": key}, json={"sats": 1000})
        assert topup.status_code == 403 and topup.json()["error"] == "paid_service_paused"
        unflag = http.post(
            "/v1/admin/clients/1/payee-flag/clear",
            headers=ADMIN,
            json={"reason": "trying to override a listed address"},
        )
        assert unflag.status_code == 409, unflag.text
        assert unflag.json()["error"] == "address_still_listed"
        _verify_payee(http, key, clean)
        assert _flagged_at(tmp_path) is not None
        _ofac(ofac_file)
        _mod("app.ofac").refresh()
        assert _flagged_at(tmp_path) is None
        again = _challenge(http)
    assert again.status_code == 200, again.text
    events = _events(tmp_path)
    flagged = [e for e in events if e["action"] == "flagged"]
    assert len(flagged) == 1 and flagged[0]["source"] == "connect"
    assert any(e["action"] == "address_blocked" and e["source"] == "connect" for e in events)
    assert any(e["action"] == "unflagged" for e in events)
    assert listed.address.lower() not in str(events).lower()


def test_verify_of_a_listed_address_flags_the_account(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    _ofac(ofac_file)
    module = _app(tmp_path, monkeypatch, ofac_file)
    owner = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        challenge = http.post(
            "/v1/client/payee/evm/challenge",
            headers={"X-Api-Key": key},
            json={"address": owner.address},
        )
        assert challenge.status_code == 200, challenge.text
        message = challenge.json()["message"]
        _ofac(ofac_file, owner.address)
        _mod("app.ofac").refresh()
        saved = http.post(
            "/v1/client/payee/evm",
            headers={"X-Api-Key": key},
            json={"address": owner.address, "signature": _sign(owner, message)},
        )
        assert saved.status_code == 403, saved.text
        assert saved.json()["error"] == "paid_service_paused"
        client = http.get("/v1/client", headers={"X-Api-Key": key}).json()
    assert _flagged_at(tmp_path) is not None
    assert client["payee_evm_verified"] is False
    assert any(e["action"] == "flagged" and e["source"] == "connect" for e in _events(tmp_path))
