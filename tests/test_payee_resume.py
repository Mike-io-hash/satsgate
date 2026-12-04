"""Turn USDC back on from the connect signature. Marks come only from an address change."""

from __future__ import annotations

import importlib
import json
import os
import sqlite3

from eth_account import Account
from fastapi.testclient import TestClient

from test_payee_connect import _buy, _headers, _install_empty_base, _load_app, _mint_link, _patch_dns, _sign
ACTION = "Action: turn USDC back on for the sites that had it on\n"
TODAY = (
    "Satsgate x402 payee\n"
    "Domain: satsgate\n"
    "Client: {client}\n"
    "Address: {address}\n"
    "Nonce: {nonce}\n"
    "Expires: {expires}\n"
)


def _rows(sql: str, args=()):
    with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, args).fetchall()


def _sites():
    return _rows("SELECT slug, rail_lightning, rail_x402, x402_mode, x402_paused_at FROM sites ORDER BY slug")


def _emails():
    return _rows("SELECT kind, to_email, params_json FROM email_outbox ORDER BY id")


def _set_email():
    with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
        conn.execute(
            "UPDATE clients SET alert_email = ?, alert_email_confirmed_at = 1 WHERE id = 1",
            ("seller@proton.me",),
        )


def _make_site(http, key, slug="shop"):
    created = http.post(
        "/v1/sites",
        headers={"X-Api-Key": key},
        json={
            "slug": slug,
            "display_name": slug,
            "origin_url": "https://origin.example",
            "listed": False,
        },
    )
    assert created.status_code == 200, created.text
    approved = http.post(f"/v1/admin/sites/{slug}/approve", headers={"X-Admin-Token": "test-admin-token"})
    assert approved.status_code == 200, approved.text
    return created


def _patch(http, key, slug, body):
    saved = http.patch(f"/v1/sites/{slug}", headers={"X-Api-Key": key}, json=body)
    assert saved.status_code == 200, saved.text
    return saved.json()["site"]


def _challenge(http, token, account, resume=None):
    payload = {"address": account.address}
    if resume is not None:
        payload["resume_usdc"] = resume
    response = http.post("/v1/connect/evm/challenge", headers=_headers(token), json=payload)
    assert response.status_code == 200, response.text
    return response


def _verify(http, token, account, message, **extra):
    body = {"address": account.address, "signature": _sign(account, message)}
    body.update(extra)
    return http.post("/v1/connect/evm/verify", headers=_headers(token), json=body)


def _connect(http, key, account, *, resume=None, sign_text=None):
    token, _body = _mint_link(http, key)
    challenge = _challenge(http, token, account, resume)
    message = challenge.json()["message"]
    signed = message if sign_text is None else sign_text(message)
    saved = _verify(http, token, account, signed)
    return token, challenge, saved


def _render(_module, params, *, client_id=7):
    import app.email_templates as templates

    return templates.render("payee_evm_changed", client_id=client_id, params=params)


def _base_params(**extra):
    params = {
        "new": "0x862E…3010",
        "previous": "0x1111…1111",
        "at": "2026-12-03 12:00 UTC",
        "via": "connect page",
        "rails_cleared": False,
        "rails_resumed": 0,
        "rails_resumed_live": 0,
        "rails_resumed_test": 0,
        "rails_paused": 0,
        "rails_dead": 0,
        "funded": None,
    }
    params.update(extra)
    return params


def test_message_without_the_flag_is_unchanged_and_the_account_route_ignores_it(tmp_path):
    module = _load_app(tmp_path)
    import app.x402 as x402

    owner = Account.create()
    pinned = x402.payee_message(client_id=7, address=owner.address, nonce="0x" + "ab" * 16, expires=1_700_000_000)
    assert pinned == TODAY.format(client=7, address=owner.address, nonce="0x" + "ab" * 16, expires=1_700_000_000)
    assert ACTION not in pinned
    with_line = x402.payee_message(
        client_id=7,
        address=owner.address,
        nonce="0x" + "ab" * 16,
        expires=1_700_000_000,
        resume=True,
    )
    assert with_line == pinned + ACTION
    assert with_line.splitlines()[-1] == ACTION.strip()
    trimmed = with_line.rstrip("\n")
    assert trimmed in x402.payee_message_candidates(with_line)
    with TestClient(module.app) as http:
        key = _buy(http)
        ignored = http.post(
            "/v1/client/payee/evm/challenge",
            headers={"X-Api-Key": key},
            json={"address": owner.address, "resume_usdc": True},
        )
        assert ignored.status_code == 200, ignored.text
        assert ACTION not in ignored.json()["message"]
        assert ignored.json()["message"].endswith("\n")
        token, _body = _mint_link(http, key)
        plain = _challenge(http, token, owner)
        assert ACTION not in plain.json()["message"]


def test_resume_flag_is_ignored_when_nothing_would_turn_on(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _token, _challenge_body, first = _connect(http, key, owner)
        assert first.status_code == 200, first.text
        _make_site(http, key)
        _patch(http, key, "shop", {"rail_x402": True})
        token, _body = _mint_link(http, key)
        info = http.get("/v1/connect/evm", headers=_headers(token))
        assert info.json()["usdc_sites_on"] == 1
        assert info.json()["usdc_sites_paused"] == 0
        same = _challenge(http, token, owner, resume=True)
        assert ACTION not in same.json()["message"]


def test_address_change_with_the_action_line_turns_usdc_back_on(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    other = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _connect(http, key, owner)
        _make_site(http, key, "liveish")
        _make_site(http, key, "testish")
        _patch(http, key, "liveish", {"rail_x402": True})
        _patch(http, key, "testish", {"rail_x402": True})
        with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
            conn.execute("UPDATE sites SET x402_mode = 'live' WHERE slug = 'liveish'")
            conn.execute("UPDATE sites SET x402_mode = '' WHERE slug = 'testish'")
        monkeypatch.setattr(module.db_sites.x402, "mainnet_enabled", lambda: True)
        _set_email()
        before = len(_emails())
        _token, challenge, saved = _connect(http, key, other, resume=True)
        assert ACTION in challenge.json()["message"]
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["rails_cleared"] is True
        assert body["usdc_resumed_live"] == 1
        assert body["usdc_resumed_test"] == 1
        assert body["usdc_not_resumed"] == 0
        assert body["usdc_paused"] == 0
        assert body["usdc_funded"] is True
        assert body["usdc_blocked"] is None
        assert "unless the signed message asked" in body["note"]
        modes = {row["slug"]: (row["rail_x402"], row["x402_mode"], row["x402_paused_at"]) for row in _sites()}
        assert modes["liveish"] == (1, "live", None)
        assert modes["testish"] == (1, "test", None)
        assert len(_emails()) == before + 1
        last = _emails()[-1]
        rendered = _render(module, json.loads(last["params_json"]))
        assert "turned back on for 2 sites" in rendered[1]
        assert "1 live (Base)" in rendered[1]
        assert "1 in test mode" in rendered[1]


def test_address_change_without_the_action_line_leaves_usdc_off(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    other = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _connect(http, key, owner)
        _make_site(http, key)
        _patch(http, key, "shop", {"rail_lightning": False, "rail_x402": True})
        _set_email()
        _token, challenge, saved = _connect(http, key, other, resume=False)
        assert ACTION not in challenge.json()["message"]
        body = saved.json()
        assert body["rails_cleared"] is True
        assert body["usdc_resumed_live"] == 0
        assert body["usdc_resumed_test"] == 0
        assert body["usdc_paused"] == 1
        assert body["usdc_dead_sites"] == 1
        assert body["usdc_funded"] is None
        row = _sites()[0]
        assert row["rail_x402"] == 0
        assert row["rail_lightning"] == 0
        assert row["x402_paused_at"] is not None
        text = _render(module, json.loads(_emails()[-1]["params_json"]))
        assert text[0] == "Satsgate: your USDC payout address changed and USDC is off"
        assert "USDC was turned off on 1 site. That site accepts no payment until USDC is on." in text[1]
        assert "of them" not in text[1]
        assert "If this was you, you don't need to do anything." not in text[1]
        assert text[1].find("Turn USDC back on") < text[1].find("If you did not make this change")


def test_address_change_with_no_usdc_site_sends_the_unchanged_email(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    other = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _connect(http, key, owner)
        _make_site(http, key)
        _set_email()
        _token, _challenge_body, saved = _connect(http, key, other, resume=True)
        assert saved.json()["usdc_paused"] == 0
        row = _sites()[0]
        assert row["x402_paused_at"] is None
        params = json.loads(_emails()[-1]["params_json"])
        assert params["rails_paused"] == 0
        subject, text, _html = _render(module, params)
        assert subject == "Satsgate: your USDC payout address changed"
        assert "USDC on your sites was left as it was." in text
        assert "0 sites" not in text
        assert "Turn USDC back on" not in text


def test_verify_body_cannot_ask_for_a_resume(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    other = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _connect(http, key, owner)
        _make_site(http, key)
        _patch(http, key, "shop", {"rail_x402": True})
        token, _body = _mint_link(http, key)
        challenge = _challenge(http, token, other, resume=False)
        saved = _verify(http, token, other, challenge.json()["message"], resume_usdc=True)
        assert saved.status_code == 200, saved.text
        assert saved.json()["usdc_resumed_test"] == 0
        assert saved.json()["usdc_paused"] == 1
        assert _sites()[0]["rail_x402"] == 0


def test_same_address_resumes_a_paused_site_and_a_clean_account_does_not_change(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    other = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _connect(http, key, owner)
        _make_site(http, key)
        _patch(http, key, "shop", {"rail_x402": True})
        _set_email()
        _connect(http, key, other, resume=False)
        assert _sites()[0]["rail_x402"] == 0
        emails = len(_emails())
        _token, challenge, saved = _connect(http, key, other, resume=True)
        assert ACTION in challenge.json()["message"]
        assert saved.json()["rails_cleared"] is False
        assert saved.json()["usdc_resumed_test"] == 1
        assert saved.json()["usdc_paused"] == 0
        assert _sites()[0]["rail_x402"] == 1
        assert _sites()[0]["x402_paused_at"] is None
        assert len(_emails()) == emails

        again_token, again_challenge, again = _connect(http, key, other, resume=True)
        assert ACTION not in again_challenge.json()["message"]
        assert again.json()["usdc_resumed_live"] == 0
        assert again.json()["usdc_resumed_test"] == 0
        assert again.json()["usdc_paused"] == 0
        assert again.json()["rails_cleared"] is False
        assert len(_emails()) == emails
        del again_token


def test_live_site_waits_for_mainnet_and_a_later_connect_resumes_it(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    other = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _connect(http, key, owner)
        _make_site(http, key)
        _patch(http, key, "shop", {"rail_x402": True})
        with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
            conn.execute("UPDATE sites SET x402_mode = 'live' WHERE slug = 'shop'")
        _token, _challenge_body, saved = _connect(http, key, other, resume=True)
        assert saved.json()["usdc_not_resumed"] == 1
        assert saved.json()["usdc_resumed_live"] == 0
        assert saved.json()["usdc_paused"] == 1
        assert saved.json()["usdc_funded"] is None
        row = _sites()[0]
        assert row["rail_x402"] == 0
        assert row["x402_mode"] == "live"
        assert row["x402_paused_at"] is not None
        monkeypatch.setattr(module.db_sites.x402, "mainnet_enabled", lambda: True)
        _token, _challenge_body, later = _connect(http, key, other, resume=True)
        assert later.json()["usdc_resumed_live"] == 1
        assert later.json()["usdc_not_resumed"] == 0
        assert later.json()["usdc_paused"] == 0
        assert _sites()[0]["rail_x402"] == 1
        assert _sites()[0]["x402_mode"] == "live"
        assert _sites()[0]["x402_paused_at"] is None


def test_flagged_suspended_and_unverified_resume_nothing_and_a_flag_sets_no_mark(tmp_path, monkeypatch):
    ofac_file = tmp_path / "ofac.txt"
    ofac_file.write_text("# empty\n", encoding="utf-8")
    module = _load_app(tmp_path, SATSGATE_OFAC_EVM_FILE=str(ofac_file))
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    other = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _connect(http, key, owner)
        _make_site(http, key, "flagged")
        _patch(http, key, "flagged", {"rail_x402": True})
        module.db_x402.flag_payee(os.environ["SATSGATE_DB_PATH"], client_id=1, now=50)
        flagged = _rows("SELECT rail_x402, x402_paused_at FROM sites WHERE slug = 'flagged'")[0]
        assert flagged["rail_x402"] == 0
        assert flagged["x402_paused_at"] is None

        with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
            conn.execute("UPDATE clients SET payee_flagged_at = NULL")
            conn.execute("UPDATE sites SET rail_x402 = 1, x402_paused_at = NULL WHERE slug = 'flagged'")
        _connect(http, key, other, resume=False)
        marked = _rows("SELECT x402_paused_at FROM sites WHERE slug = 'flagged'")[0]["x402_paused_at"]
        assert marked is not None
        module.db_x402.flag_payee(os.environ["SATSGATE_DB_PATH"], client_id=1, now=60)
        kept = _rows("SELECT x402_paused_at, rail_x402 FROM sites WHERE slug = 'flagged'")[0]
        assert kept["x402_paused_at"] == marked
        assert kept["rail_x402"] == 0
        # Keep a recorded flagging address on the list so the consult during
        # verify does not lift the mark. Use the previous address, not the one
        # being signed: a listed address is refused at challenge.
        ofac_file.write_text(owner.address.lower() + "\n", encoding="utf-8")
        os.utime(ofac_file, None)
        importlib.import_module("app.ofac").refresh()
        _token, _challenge_body, blocked = _connect(http, key, other, resume=True)
        assert blocked.json()["usdc_blocked"] == "payee_flagged"
        ofac_file.write_text("# empty\n", encoding="utf-8")
        os.utime(ofac_file, None)
        importlib.import_module("app.ofac").refresh()
        assert blocked.json()["usdc_resumed_test"] == 0
        assert _rows("SELECT rail_x402 FROM sites")[0]["rail_x402"] == 0

        with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
            conn.execute("UPDATE clients SET payee_flagged_at = NULL, suspended_at = NULL")
        token, _body = _mint_link(http, key)
        with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
            conn.execute("UPDATE clients SET suspended_at = ?", (70,))
        challenge = _challenge(http, token, other, resume=True)
        suspended = _verify(http, token, other, challenge.json()["message"])
        assert suspended.status_code == 200, suspended.text
        assert suspended.json()["usdc_blocked"] == "account_suspended"
        assert suspended.json()["usdc_resumed_test"] == 0

    with module.db._connect(os.environ["SATSGATE_DB_PATH"]) as conn:
        conn.execute("BEGIN")
        conn.execute("UPDATE clients SET suspended_at = NULL, payee_evm_verified_at = NULL")
        conn.execute("UPDATE sites SET rail_x402 = 0, x402_paused_at = 80")
        result = module.db_sites.resume_paused_x402(conn, client_id=1, now=90)
        still = conn.execute("SELECT rail_x402, x402_paused_at FROM sites").fetchone()
        conn.execute("ROLLBACK")
    assert result["usdc_resumed_live"] == 0
    assert result["usdc_resumed_test"] == 0
    assert result["usdc_blocked"] is None
    assert still["rail_x402"] == 0
    assert still["x402_paused_at"] == 80


def test_patch_off_before_the_change_is_not_marked_and_patch_clears_a_mark(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    other = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _connect(http, key, owner)
        _make_site(http, key, "kept")
        _make_site(http, key, "manual")
        _patch(http, key, "kept", {"rail_x402": True})
        _patch(http, key, "manual", {"rail_x402": True})
        _patch(http, key, "manual", {"rail_x402": False})
        manual = _rows("SELECT x402_paused_at, rail_x402 FROM sites WHERE slug = 'manual'")[0]
        assert manual["rail_x402"] == 0
        assert manual["x402_paused_at"] is None
        _connect(http, key, other, resume=True)
        rows = {row["slug"]: row for row in _sites()}
        assert rows["kept"]["rail_x402"] == 1
        assert rows["kept"]["x402_paused_at"] is None
        assert rows["manual"]["rail_x402"] == 0
        assert rows["manual"]["x402_paused_at"] is None
        with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
            conn.execute("UPDATE sites SET x402_paused_at = 5 WHERE slug = 'manual'")
        cleared_on = _patch(http, key, "manual", {"rail_x402": True})
        assert cleared_on["x402_paused"] is False
        assert cleared_on["rail_x402"] is True
        with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
            conn.execute("UPDATE sites SET x402_paused_at = 6 WHERE slug = 'manual'")
        cleared_off = _patch(http, key, "manual", {"rail_x402": False})
        assert cleared_off["x402_paused"] is False
        assert cleared_off["rail_x402"] is False
        assert _rows("SELECT x402_paused_at FROM sites WHERE slug = 'manual'")[0]["x402_paused_at"] is None


def test_replay_bad_signature_and_stale_challenge_change_nothing(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    _install_empty_base(module)
    owner = Account.create()
    other = Account.create()
    stranger = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _connect(http, key, owner)
        _make_site(http, key)
        _patch(http, key, "shop", {"rail_x402": True})
        token, _body = _mint_link(http, key)
        challenge = _challenge(http, token, other, resume=True)
        message = challenge.json()["message"]
        bad = http.post(
            "/v1/connect/evm/verify",
            headers=_headers(token),
            json={"address": other.address, "signature": _sign(stranger, message)},
        )
        assert bad.status_code == 400
        assert _sites()[0]["rail_x402"] == 1
        assert _sites()[0]["x402_paused_at"] is None
        with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
            conn.execute("UPDATE clients SET payee_evm_pending_expires = 1")
        stale = _verify(http, token, other, message)
        assert stale.status_code == 400
        assert stale.json()["error"] == "stale_challenge"
        assert _sites()[0]["rail_x402"] == 1
        fresh, challenge, saved = _connect(http, key, other, resume=True)
        assert saved.json()["usdc_resumed_test"] == 1
        replay = http.post(
            "/v1/connect/evm/verify",
            headers=_headers(fresh),
            json={"address": other.address, "signature": _sign(other, challenge.json()["message"])},
        )
        assert replay.status_code == 401
        assert _sites()[0]["rail_x402"] == 1
        assert _sites()[0]["x402_paused_at"] is None


def test_session_counts_and_owner_paused_flag(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    owner = Account.create()
    other = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _connect(http, key, owner)
        _make_site(http, key, "one")
        _make_site(http, key, "two")
        _patch(http, key, "one", {"rail_x402": True})
        _patch(http, key, "two", {"rail_x402": True})
        token, _body = _mint_link(http, key)
        info = http.get("/v1/connect/evm", headers=_headers(token)).json()
        assert info["usdc_sites_on"] == 2
        assert info["usdc_sites_paused"] == 0
        _connect(http, key, other, resume=False)
        token, _body = _mint_link(http, key)
        info = http.get("/v1/connect/evm", headers=_headers(token)).json()
        assert info["usdc_sites_on"] == 0
        assert info["usdc_sites_paused"] == 2
        mine = http.get("/v1/sites/mine", headers={"X-Api-Key": key}).json()["sites"]
        assert {site["slug"]: site["x402_paused"] for site in mine} == {"one": True, "two": True}
        one = http.get("/v1/sites/one", headers={"X-Api-Key": key}).json()["site"]
        assert one["x402_paused"] is True
        public = http.get("/v1/sites").json()
        assert "x402_paused" not in json.dumps(public)


def test_funded_is_false_only_without_free_unlocks_and_balance(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    monkeypatch.setattr(module.db_sites.x402, "mainnet_enabled", lambda: True)
    owner = Account.create()
    other = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        _connect(http, key, owner)
        _make_site(http, key)
        _patch(http, key, "shop", {"rail_x402": True, "x402_mode": "live"})
        _token, _challenge_body, funded = _connect(http, key, other, resume=True)
        assert funded.json()["usdc_resumed_live"] == 1
        assert funded.json()["usdc_funded"] is True
        with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
            conn.execute("UPDATE sites SET rail_x402 = 0, x402_paused_at = 9, x402_mode = 'test'")
        _token, _challenge_body, test_only = _connect(http, key, other, resume=True)
        assert test_only.json()["usdc_resumed_test"] == 1
        assert test_only.json()["usdc_funded"] is None
        with module.db._connect(os.environ["SATSGATE_DB_PATH"]) as conn:
            import time

            import app.quota as quota

            now = int(time.time())
            bucket = quota.bucket_id_for(conn, 1)
            period = quota.period_utc(now)
            conn.execute(
                """
                INSERT INTO quota_buckets(bucket_id, period_utc, used_unlocks)
                VALUES(?, ?, 500)
                ON CONFLICT(bucket_id, period_utc) DO UPDATE SET used_unlocks = 500
                """,
                (bucket, period),
            )
            conn.execute("UPDATE sites SET rail_x402 = 0, x402_paused_at = 11, x402_mode = 'live'")
            conn.execute("UPDATE clients SET balance_msat = 0")
        _token, _challenge_body, broke = _connect(http, key, other, resume=True)
        assert broke.json()["usdc_resumed_live"] == 1
        assert broke.json()["usdc_funded"] is False
        with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
            conn.execute("UPDATE clients SET balance_msat = 5000")
            conn.execute("UPDATE sites SET rail_x402 = 0, x402_paused_at = 12, x402_mode = 'live'")
        _token, _challenge_body, topped = _connect(http, key, other, resume=True)
        assert topped.json()["usdc_funded"] is True


def test_migration_adds_the_column_once(tmp_path):
    module = _load_app(tmp_path)
    path = os.environ["SATSGATE_DB_PATH"]
    module.db.init_db(path)
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO clients(api_key_hash, credits, created_at) VALUES(?, 1, 1)",
            ("hash-kept",),
        )
        conn.execute("ALTER TABLE sites DROP COLUMN x402_paused_at")
        missing = {row[1] for row in conn.execute("PRAGMA table_info(sites)")}
        assert "x402_paused_at" not in missing
    module.db.init_db(path)
    with sqlite3.connect(path) as conn:
        names = [row[1] for row in conn.execute("PRAGMA table_info(sites)")]
        assert names.count("x402_paused_at") == 1
        conn.execute(
            """
            INSERT INTO sites(
              client_id, slug, display_name, origin_url, status, listed,
              origin_secret_ciphertext, secret_fingerprint, created_at, updated_at
            ) VALUES(1, 'kept', 'Kept', 'https://origin.example', 'pending', 0, 'blob', 'fp', 3, 4)
            """
        )
        before = conn.execute("SELECT updated_at, x402_paused_at FROM sites").fetchone()
    module.db.init_db(path)
    with sqlite3.connect(path) as conn:
        names = [row[1] for row in conn.execute("PRAGMA table_info(sites)")]
        assert names.count("x402_paused_at") == 1
        after = conn.execute("SELECT updated_at, x402_paused_at FROM sites").fetchone()
    assert before[0] == 4
    assert before[1] is None
    assert after[0] == 4
    assert after[1] is None


def test_email_cases_and_webhook_keep_the_old_fields(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    full = "0x862E9Fd82d2AC9D3938051C29e65Eb9C71923010"

    def render(**extra):
        subject, text, html = _render(module, _base_params(**extra))
        assert full not in text
        assert full not in html
        assert "<br>" in html or "<p>" in html
        return subject, text

    subject, text = render(rails_resumed_live=1, rails_resumed_test=2, rails_resumed=3, rails_cleared=True)
    assert subject == "Satsgate: your USDC payout address changed"
    assert "USDC was turned back on for 3 sites: 1 live (Base), 2 in test mode (Base Sepolia)." in text
    assert "If this was you, you don't need to do anything." in text

    _subject, live_only = render(rails_resumed_live=1, rails_resumed=1, rails_cleared=True)
    assert "for 1 site (live, Base)." in live_only
    _subject, test_only = render(rails_resumed_test=2, rails_resumed=2, rails_cleared=True)
    assert "for 2 sites (test mode, Base Sepolia, test USDC only)." in test_only

    _subject, skipped = render(
        rails_resumed_test=1,
        rails_resumed=1,
        rails_paused=1,
        rails_cleared=True,
        funded=False,
    )
    assert "1 site stayed off because live USDC is not available on this server." in skipped
    assert "prepaid balance is empty" in skipped
    assert skipped.find("turned back on") < skipped.find("stayed off")
    assert skipped.find("stayed off") < skipped.find("prepaid balance")

    subject, off = render(rails_cleared=True, rails_paused=2, rails_dead=0)
    assert subject == "Satsgate: your USDC payout address changed and USDC is off"
    assert "USDC was turned off on 2 sites." in off
    assert "of them accept" not in off
    assert "If this was you, you don't need to do anything." not in off
    assert off.find("want USDC back on") < off.find("If you did not make this change")
    assert "POST https://api.satsgate.org/v1/client/payee/evm/connect" in off

    _subject, none_off = render(rails_cleared=True, rails_paused=0, rails_dead=0)
    assert none_off and _subject == "Satsgate: your USDC payout address changed"
    assert "USDC on your sites was left as it was." in none_off
    assert "If this was you, you don't need to do anything." in none_off
    assert "0 sites" not in none_off

    _subject, one_dead = render(rails_cleared=True, rails_paused=1, rails_dead=1)
    assert "USDC was turned off on 1 site. That site accepts no payment until USDC is on." in one_dead
    _subject, one_of = render(rails_cleared=True, rails_paused=3, rails_dead=1)
    assert "USDC was turned off on 3 sites. 1 of them accepts no payment until USDC is on." in one_of
    _subject, two_of = render(rails_cleared=True, rails_paused=3, rails_dead=2)
    assert "USDC was turned off on 3 sites. 2 of them accept no payment until USDC is on." in two_of

    subject, same = render(rails_cleared=False)
    assert subject == "Satsgate: your USDC payout address changed"
    assert "USDC on your sites was left as it was." in same
    assert "If this was you, you don't need to do anything." in same

    _patch_dns(monkeypatch, module)
    owner = Account.create()
    other = Account.create()
    with TestClient(module.app) as http:
        key = _buy(http)
        saved = http.put(
            "/v1/client/webhook",
            headers={"X-Api-Key": key},
            json={"url": "https://hooks.example/satsgate"},
        )
        assert saved.status_code == 200, saved.text
        _connect(http, key, owner)
        _make_site(http, key)
        _patch(http, key, "shop", {"rail_x402": True})
        _connect(http, key, other, resume=True)
    hooks = _rows("SELECT kind, body_json FROM webhook_outbox WHERE kind = 'payee_evm_changed'")
    assert hooks
    data = json.loads(hooks[-1]["body_json"])["data"]
    for key_name in ("new", "previous", "at", "via", "rails_cleared"):
        assert key_name in data
    assert data["rails_resumed"] == data["rails_resumed_live"] + data["rails_resumed_test"]
    assert data["rails_resumed"] == 1
    assert other.address not in json.dumps(data)
    assert owner.address not in json.dumps(data)
