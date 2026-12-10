"""Referral codes, attach, reward, sweep, and powered_by."""

from __future__ import annotations

import importlib
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from test_internal_gate import _gate
from test_x402 import _auth, _buy, _load_app, _patch_dns

TERMS = {
    "SATSGATE_REFERRALS": "1",
    "SATSGATE_TERMS_VERSION": "2026-12-10",
    "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01",
    "SATSGATE_TERMS_MIN_VERSION": "",
}
PAYEE = "merchant@pay.example"


def _stamp(moment: datetime) -> int:
    return int(moment.replace(tzinfo=timezone.utc).timestamp())


def _sql(module, statement: str, args=()):
    with module.db._connect(module.config.DB_PATH) as conn:
        conn.execute(statement, args)


def _rows(module, statement: str, args=()):
    with module.db._connect(module.config.DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(statement, args).fetchall()


def _bind(module):
    module.referrals = importlib.import_module("app.referrals")
    module.terms = importlib.import_module("app.terms")
    module.email_templates = importlib.import_module("app.email_templates")
    module.email_send = importlib.import_module("app.email_send")
    return module


def _open(tmp_path: Path, **env: str):
    merged = dict(TERMS)
    merged.update(env)
    return _bind(_load_app(tmp_path, **merged))


def _account(http: TestClient, body: dict | None = None) -> tuple[str, int]:
    response = http.post("/v1/accounts", json=body) if body is not None else http.post("/v1/accounts", json={})
    assert response.status_code == 201, response.text
    payload = response.json()
    return payload["api_key"], int(payload["client_id"])


def _accept(http: TestClient, key: str, version: str = "2026-12-10") -> None:
    accepted = http.post("/v1/client/terms", headers={"X-Api-Key": key}, json={"accept_terms": version})
    assert accepted.status_code == 200, accepted.text


def _payee(module, client_id: int, address: str = PAYEE) -> None:
    _sql(module, "UPDATE clients SET payee_lightning_address = ? WHERE id = ?", (address, client_id))


def _unlock(module, client_id: int) -> None:
    _sql(
        module,
        """
        INSERT INTO client_quota(client_id, period_utc, bucket_id, used_unlocks)
        VALUES(?, '2026-12', ?, 1)
        ON CONFLICT(client_id, period_utc) DO UPDATE SET used_unlocks = 1
        """,
        (client_id, f"client:{client_id}"),
    )


def _attach(module, referred: int, referrer: int, when: int) -> None:
    _sql(
        module,
        """
        INSERT INTO referrals(
          referred_client_id, referrer_client_id, attached_at, attached_via, updated_at
        ) VALUES(?, ?, ?, 'put', ?)
        """,
        (referred, referrer, when, when),
    )


def _topup(
    module,
    client_id: int,
    sats: int,
    when: int,
    *,
    network: str | None = None,
    rail: str = "lightning",
) -> str:
    payment = f"topup-{client_id}-{when}-{sats}-{network or 'ln'}"
    _sql(
        module,
        """
        INSERT INTO topups(
          payment_hash, invoice, sats, credits, status, client_id, created_at, settled_at, network, rail
        ) VALUES(?, 'invoice', ?, ?, 'settled', ?, ?, ?, ?, ?)
        """,
        (payment, sats, sats, client_id, when, when, network, rail),
    )
    return payment


def _ready_pair(module, http: TestClient, when: int) -> tuple[int, int, str]:
    referrer_key, referrer = _account(http)
    referred_key, referred = _account(http)
    _accept(http, referrer_key)
    _accept(http, referred_key)
    _payee(module, referrer, "referrer@pay.example")
    _payee(module, referred, "referred@pay.example")
    _unlock(module, referrer)
    _sql(module, "UPDATE clients SET created_at = ? WHERE id IN (?, ?)", (when, referrer, referred))
    code = _rows(module, "SELECT code FROM referral_codes WHERE client_id = ?", (referrer,))[0]["code"]
    return referrer, referred, code


def test_signup_code_and_field_never_rejects(tmp_path, monkeypatch) -> None:
    off = _bind(_load_app(tmp_path / "off", SATSGATE_REFERRALS="0"))
    with TestClient(off.app) as http:
        plain = http.post("/v1/accounts", json={})
        assert plain.status_code == 201
        assert "referral" not in plain.json()
        disabled = http.post("/v1/accounts", json={"referral_code": "ref-7KQ2M9"})
        assert disabled.status_code == 201
        assert disabled.json()["referral"] == {"status": "disabled"}
        extra = http.post("/v1/accounts", json={"name": "Ada"})
        assert extra.status_code == 422
        assert _rows(off, "SELECT COUNT(*) AS n FROM referral_codes")[0]["n"] == 0

    module = _open(tmp_path / "on")
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        absent = http.post("/v1/accounts", json={})
        assert absent.status_code == 201 and "referral" not in absent.json()
        key, client_id = absent.json()["api_key"], absent.json()["client_id"]
        code = _rows(module, "SELECT code FROM referral_codes WHERE client_id = ?", (client_id,))[0]["code"]
        assert module.referrals.code_matches(code)
        again = http.get("/v1/client", headers={"X-Api-Key": key}).json()["referral"]["code"]
        assert again == code
        for bad in ("nope", "", 12, {"code": "ref-7KQ2M9"}, None):
            created = http.post("/v1/accounts", json={"referral_code": bad})
            assert created.status_code == 201, bad
            assert created.json()["referral"]["status"] == "not_found"
            assert created.json()["referral"]["fix"] == "uvx satsgate referral --use <code>"
        attached = http.post("/v1/accounts", json={"referral_code": code})
        assert attached.status_code == 201
        assert attached.json()["referral"] == {"status": "attached"}
        refused = http.post("/v1/accounts", json={"referral_code": code, "email": "merchant@pay.example"})
        assert refused.status_code == 422


def test_put_errors_in_order_and_idempotent_repeat(tmp_path) -> None:
    module = _open(tmp_path)
    clock = {"now": _stamp(datetime(2026, 12, 15))}
    module.referrals.now = lambda: clock["now"]
    with TestClient(module.app) as http:
        key, client_id = _account(http)
        _accept(http, key)
        owner_key, owner = _account(http)
        code = http.get("/v1/client/referral", headers={"X-Api-Key": owner_key}).json()["code"]
        restricted = http.post(
            "/v1/api-keys",
            headers={"X-Api-Key": key},
            json={"label": "reader", "scope": "paywall"},
        )
        assert restricted.status_code == 200, restricted.text
        denied = http.put(
            "/v1/client/referral",
            headers={"X-Api-Key": restricted.json()["api_key"]},
            json={"code": code},
        )
        assert denied.status_code == 403 and denied.json()["error"] == "insufficient_scope"

        early = _stamp(datetime(2026, 12, 9, 23, 59))
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (early, client_id))
        predates = http.put("/v1/client/referral", headers={"X-Api-Key": key}, json={"code": code})
        assert predates.status_code == 409 and predates.json()["error"] == "referral_account_predates_program"
        assert "2026-12-10" in predates.json()["detail"]

        start = _stamp(datetime(2026, 12, 10))
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (start, client_id))
        missing = http.put("/v1/client/referral", headers={"X-Api-Key": key}, json={"code": "ref-ZZZZZZ"})
        assert missing.status_code == 404 and missing.json()["error"] == "referral_not_found"
        assert "ref-ZZZZZZ" in missing.json()["detail"]
        bare = http.put("/v1/client/referral", headers={"X-Api-Key": key}, json={"code": "nope"})
        assert bare.status_code == 404 and "ref-" not in bare.json()["detail"]
        own = http.get("/v1/client/referral", headers={"X-Api-Key": key}).json()["code"]
        selfish = http.put("/v1/client/referral", headers={"X-Api-Key": key}, json={"code": own})
        assert selfish.status_code == 409 and selfish.json()["error"] == "referral_self"

        saved = http.put("/v1/client/referral", headers={"X-Api-Key": key}, json={"code": code})
        assert saved.status_code == 200, saved.text
        assert saved.json()["ok"] is True and saved.json()["referred_by_status"] == "attached"
        assert saved.json()["first_topup_before"] == "2027-06-08"
        repeat = http.put("/v1/client/referral", headers={"X-Api-Key": key}, json={"code": code})
        assert repeat.status_code == 200 and repeat.json() == saved.json()
        other = http.put("/v1/client/referral", headers={"X-Api-Key": key}, json={"code": own})
        assert other.status_code == 409 and other.json()["error"] == "referral_already_set"

        fresh_key, fresh = _account(http)
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (start, fresh))
        _topup(module, fresh, 1000, start + 10)
        locked = http.put("/v1/client/referral", headers={"X-Api-Key": fresh_key}, json={"code": code})
        assert locked.status_code == 409 and locked.json()["error"] == "referral_locked"

        late_key, late = _account(http)
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (start, late))
        clock["now"] = start + (181 * 86400)
        closed = http.put("/v1/client/referral", headers={"X-Api-Key": late_key}, json={"code": code})
        assert closed.status_code == 409 and closed.json()["error"] == "referral_window_closed"
        for response in (predates, missing, selfish, other, locked, closed):
            assert set(response.json()) == {"ok", "error", "detail", "fix"}
            assert response.json()["ok"] is False


def test_program_off_hides_the_route(tmp_path) -> None:
    module = _bind(_load_app(tmp_path, SATSGATE_REFERRALS="0"))
    with TestClient(module.app) as http:
        key, _client = _account(http)
        hidden = http.get("/v1/client/referral", headers={"X-Api-Key": key})
        assert hidden.status_code == 404 and hidden.json()["error"] == "referrals_disabled"
        assert "client_referral" not in http.get("/.well-known/satsgate.json").json()["api"]["endpoints"]
        assert "referral_program" not in http.get("/v1/plans").json()
        assert "referral" not in http.get("/v1/balance", headers={"X-Api-Key": key}).json()


def test_plans_discovery_and_detail_shape(tmp_path) -> None:
    module = _open(tmp_path)
    with TestClient(module.app) as http:
        key, _client = _account(http)
        _accept(http, key)
        plans = http.get("/v1/plans").json()["referral_program"]
        assert plans["reward_max_sats"] == 10000 and plans["window_days"] == 180
        assert plans["max_rewards_per_365_days"] == 20
        assert plans["terms_version"] == "2026-12-10"
        assert plans["terms_url"].endswith("/terms#referral-program")
        manifest = http.get("/.well-known/satsgate.json").json()
        assert manifest["api"]["endpoints"]["client_referral"]["path"] == "/v1/client/referral"
        body = http.get("/v1/client/referral", headers={"X-Api-Key": key}).json()
        assert body["eligible_to_refer"] is False
        assert body["eligible_reason"] == "needs_paid_live_unlock"
        assert body["referred"] == [] and body["referred_total"] == 0
        assert body["install"] == f"uvx satsgate init --ref {body['code']}"
        assert body["link"] == f"https://satsgate.org/?ref={body['code']}"


def test_reward_uses_principal_not_bonus_and_ignores_testnet(tmp_path) -> None:
    module = _open(tmp_path)
    fixed = _stamp(datetime(2026, 12, 15))
    module.referrals.now = lambda: fixed
    with TestClient(module.app) as http:
        referrer, referred, code = _ready_pair(module, http, _stamp(datetime(2026, 12, 10)))
        _attach(module, referred, referrer, fixed)
        for sats, expected in ((1000, 1000), (10_000, 10_000), (100_000, 10_000)):
            _sql(module, "DELETE FROM referrals WHERE referred_client_id = ?", (referred,))
            _sql(module, "DELETE FROM ledger WHERE reason = 'referral_credit'")
            _sql(module, "DELETE FROM topups WHERE client_id = ?", (referred,))
            _attach(module, referred, referrer, fixed)
            _topup(module, referred, sats, fixed)
            module.referrals.on_paid_topup(referred, "ignored", sats + 1)
            shares = _rows(module, "SELECT referred_status, referrer_status, reward_msat, principal_sats FROM referrals")
            assert shares[0]["principal_sats"] == sats
            assert shares[0]["reward_msat"] == expected * 1000
            assert shares[0]["referred_status"] == "rewarded"
            assert shares[0]["referrer_status"] == "rewarded"
            credits = _rows(module, "SELECT delta_msat, ref FROM ledger WHERE reason = 'referral_credit' ORDER BY ref")
            assert [int(row["delta_msat"]) for row in credits] == [expected * 1000, expected * 1000]

        _sql(module, "DELETE FROM referrals")
        _sql(module, "DELETE FROM ledger WHERE reason = 'referral_credit'")
        _sql(module, "DELETE FROM topups")
        _attach(module, referred, referrer, fixed)
        _topup(module, referred, 5000, fixed, network="eip155:84532", rail="x402")
        module.referrals.on_paid_topup(referred, "testnet", 5000)
        row = _rows(module, "SELECT first_topup_ref FROM referrals")[0]
        assert row["first_topup_ref"] is None
        _topup(module, referred, 5000, fixed + 1, network="eip155:8453", rail="x402")
        module.referrals.on_paid_topup(referred, "mainnet", 5000)
        paid = _rows(module, "SELECT principal_sats, referred_status FROM referrals")[0]
        assert paid["principal_sats"] == 5000 and paid["referred_status"] == "rewarded"


def test_lightning_payment_triggers_the_hook(tmp_path, monkeypatch) -> None:
    module = _open(tmp_path)
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        referrer_key, referrer = _account(http)
        _accept(http, referrer_key)
        _payee(module, referrer, "referrer@pay.example")
        _unlock(module, referrer)
        code = http.get("/v1/client", headers={"X-Api-Key": referrer_key}).json()["referral"]["code"]
        opened = http.post("/v1/accounts", json={"referral_code": code})
        assert opened.json()["referral"]["status"] == "attached"
        key = opened.json()["api_key"]
        _accept(http, key)
        _payee(module, opened.json()["client_id"])
        started = http.post("/v1/topup/lightning", json={"sats": 1000}, headers={"X-Api-Key": key})
        assert started.status_code == 402, started.text
        preimage = http.get(f"/dev/mock/pay/{started.json()['payment_hash']}").json()["preimage"]
        settled = http.post(
            "/v1/topup/lightning",
            json={"sats": 1000},
            headers={"X-Api-Key": key, "Authorization": _auth(started.json()["macaroon"], preimage)},
        )
        assert settled.status_code == 200, settled.text
        share = _rows(module, "SELECT referred_status, principal_sats FROM referrals")[0]
        assert share["referred_status"] == "rewarded" and share["principal_sats"] == 1000
        replay = http.post(
            "/v1/topup/lightning",
            json={"sats": 1000},
            headers={"X-Api-Key": key, "Authorization": _auth(started.json()["macaroon"], preimage)},
        )
        assert replay.status_code == 200
        assert len(_rows(module, "SELECT id FROM ledger WHERE reason = 'referral_credit'")) == 2


def test_hook_twice_and_unique_index_credit_once(tmp_path) -> None:
    module = _open(tmp_path)
    fixed = _stamp(datetime(2026, 12, 15))
    module.referrals.now = lambda: fixed
    with TestClient(module.app) as http:
        referrer, referred, _code = _ready_pair(module, http, _stamp(datetime(2026, 12, 10)))
        _attach(module, referred, referrer, fixed)
        _topup(module, referred, 2000, fixed)
        module.referrals.on_paid_topup(referred, "a", 2000)
        module.referrals.on_paid_topup(referred, "a", 2000)
        module.referrals.sweep_once()
        module.referrals.sweep_once()
        assert len(_rows(module, "SELECT id FROM ledger WHERE reason = 'referral_credit'")) == 2
        with module.db._connect(module.config.DB_PATH) as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO ledger(client_id, delta_credits, delta_msat, reason, ref, created_at)
                    VALUES(?, 0, 1000, 'referral_credit', ?, ?)
                    """,
                    (referred, f"referral:{referred}:referred", fixed),
                )
            except sqlite3.IntegrityError:
                rejected = True
            else:
                rejected = False
        assert rejected


def test_concurrent_first_topups_credit_once(tmp_path) -> None:
    module = _open(tmp_path)
    fixed = _stamp(datetime(2026, 12, 15))
    module.referrals.now = lambda: fixed
    with TestClient(module.app) as http:
        referrer, referred, _code = _ready_pair(module, http, _stamp(datetime(2026, 12, 10)))
        _attach(module, referred, referrer, fixed)
        _topup(module, referred, 3000, fixed, network=None)
        _topup(module, referred, 4000, fixed + 5)
        errors = []

        def once(tag: str) -> None:
            try:
                module.referrals.on_paid_topup(referred, tag, 3000)
            except Exception as exc:  # pragma: no cover - the hook swallows
                errors.append(exc)

        threads = [threading.Thread(target=once, args=(tag,)) for tag in ("a", "b")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        assert errors == []
        credits = _rows(module, "SELECT ref, delta_msat FROM ledger WHERE reason = 'referral_credit' ORDER BY ref")
        assert len(credits) == 2
        assert {int(row["delta_msat"]) for row in credits} == {3_000_000}


def test_pending_referrer_is_credited_by_the_sweep_and_then_expires(tmp_path) -> None:
    module = _open(tmp_path)
    created = _stamp(datetime(2026, 12, 10))
    fixed = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: fixed
    with TestClient(module.app) as http:
        referrer_key, referrer = _account(http)
        referred_key, referred = _account(http)
        _accept(http, referred_key)
        _payee(module, referred, "one@pay.example")
        _sql(module, "UPDATE clients SET created_at = ? WHERE id IN (?, ?)", (created, referrer, referred))
        _attach(module, referred, referrer, fixed)
        _topup(module, referred, 1500, fixed)
        module.referrals.on_paid_topup(referred, "top", 1500)
        row = _rows(module, "SELECT referred_status, referrer_status, referrer_reason FROM referrals")[0]
        assert row["referred_status"] == "rewarded"
        assert row["referrer_status"] == "pending" and row["referrer_reason"] == "referrer_needs_terms"
        _accept(http, referrer_key)
        _payee(module, referrer, "two@pay.example")
        _unlock(module, referrer)
        assert module.referrals.sweep_once()["credited"] == 1
        done = _rows(module, "SELECT referrer_status FROM referrals")[0]
        assert done["referrer_status"] == "rewarded"

        other_key, other = _account(http)
        _accept(http, other_key)
        _payee(module, other, "three@pay.example")
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (created, other))
        _attach(module, other, referrer, fixed)
        _sql(
            module,
            """
            UPDATE referrals SET first_topup_ref = 'old', first_topup_at = ?, principal_sats = 1000,
              reward_msat = 1000000, referred_status = 'pending', referred_reason = 'referred_needs_payout',
              referrer_status = 'pending', referrer_reason = 'referrer_not_eligible', referrer_due_until = ?
            WHERE referred_client_id = ?
            """,
            (fixed - (200 * 86400), fixed - 86400, other),
        )
        assert module.referrals.sweep_once()["expired"] >= 1
        expired = _rows(
            module,
            "SELECT referred_status, referrer_status FROM referrals WHERE referred_client_id = ?",
            (other,),
        )[0]
        assert expired["referred_status"] == "expired" and expired["referrer_status"] == "expired"


def test_shared_payee_self_and_limit(tmp_path) -> None:
    module = _open(tmp_path)
    created = _stamp(datetime(2026, 12, 10))
    fixed = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: fixed
    with TestClient(module.app) as http:
        referrer, _referred, code = _ready_pair(module, http, created)
        _payee(module, referrer, PAYEE)
        http2_key, fresh = _account(http)
        _accept(http, http2_key)
        _payee(module, fresh, PAYEE)
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (created, fresh))
        selfish = http.put("/v1/client/referral", headers={"X-Api-Key": http2_key}, json={"code": code})
        assert selfish.status_code == 409 and selfish.json()["error"] == "referral_self"

        third_key, third = _account(http)
        _accept(http, third_key)
        _payee(module, third, "solo@pay.example")
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (created, third))
        _payee(module, referrer, "referrer-only@pay.example")
        stranger_key, stranger = _account(http)
        _payee(module, stranger, "solo@pay.example")
        saved = http.put("/v1/client/referral", headers={"X-Api-Key": third_key}, json={"code": code})
        assert saved.status_code == 200, saved.text
        _topup(module, third, 2000, fixed)
        module.referrals.on_paid_topup(third, "shared", 2000)
        shared = _rows(module, "SELECT referred_status, referred_reason, referrer_status FROM referrals")[0]
        assert shared["referred_status"] == "denied" and shared["referred_reason"] == "payee_shared"
        assert shared["referrer_status"] == "denied"

        _sql(module, "DELETE FROM referrals")
        _sql(module, "DELETE FROM ledger WHERE reason = 'referral_credit'")
        _payee(module, third, "unique-third@pay.example")
        _attach(module, third, referrer, fixed)
        for index in range(20):
            _sql(
                module,
                """
                INSERT INTO ledger(client_id, delta_credits, delta_msat, reason, ref, created_at)
                VALUES(?, 0, 1000, 'referral_credit', ?, ?)
                """,
                (referrer, f"referral:{1000 + index}:referrer", fixed - 10),
            )
        _topup(module, third, 2000, fixed + 1)
        module.referrals.on_paid_topup(third, "limit", 2000)
        limited = _rows(module, "SELECT referred_status, referrer_status, referrer_reason FROM referrals")[0]
        assert limited["referred_status"] == "rewarded"
        assert limited["referrer_status"] == "denied" and limited["referrer_reason"] == "referrer_limit"


def test_monthly_cap_waits_for_the_next_month(tmp_path) -> None:
    module = _open(tmp_path, SATSGATE_REFERRAL_MONTHLY_CAP_SATS="15000")
    created = _stamp(datetime(2026, 12, 10))
    fixed = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: fixed
    with TestClient(module.app) as http:
        referrer, referred, _code = _ready_pair(module, http, created)
        _attach(module, referred, referrer, fixed)
        _topup(module, referred, 10_000, fixed)
        module.referrals.on_paid_topup(referred, "cap", 10_000)
        row = _rows(module, "SELECT referred_status, referrer_status, referrer_reason FROM referrals")[0]
        assert row["referred_status"] == "rewarded"
        assert row["referrer_status"] == "pending" and row["referrer_reason"] == "monthly_cap"
        module.referrals.now = lambda: _stamp(datetime(2027, 1, 3))
        assert module.referrals.sweep_once()["credited"] == 1
        assert _rows(module, "SELECT referrer_status FROM referrals")[0]["referrer_status"] == "rewarded"


def test_sweep_starts_only_with_the_program_and_is_quiet_when_idle(tmp_path, caplog) -> None:
    off = _bind(_load_app(tmp_path / "off", SATSGATE_REFERRALS="0"))
    assert off.referrals.should_run() is False
    assert off.email_send.sender_should_run() is False
    module = _open(tmp_path / "on")
    assert module.referrals.should_run() is True
    assert module.email_send.sender_should_run() is False
    caplog.set_level("INFO", logger="satsgate.referrals")
    assert module.referrals.sweep_once() == {"credited": 0, "expired": 0}
    assert "referral sweep" not in caplog.text
    stop = threading.Event()
    stop.set()
    module.referrals.loop(stop)


def test_notices_omit_the_other_account(tmp_path) -> None:
    module = _open(tmp_path)
    fixed = _stamp(datetime(2026, 12, 20))
    module.referrals.now = lambda: fixed
    with TestClient(module.app) as http:
        referrer, referred, _code = _ready_pair(module, http, _stamp(datetime(2026, 12, 10)))
        _sql(
            module,
            "UPDATE clients SET alert_email = ?, alert_email_confirmed_at = ? WHERE id = ?",
            ("merchant@pay.example", fixed, referred),
        )
        _attach(module, referred, referrer, fixed)
        _topup(module, referred, 10_000, fixed)
        module.referrals.on_paid_topup(referred, "mail", 10_000)
        mail = _rows(module, "SELECT kind, to_email, params_json FROM email_outbox")
        assert len(mail) == 1
        assert mail[0]["kind"] == "referral_rewarded" and mail[0]["to_email"] == "merchant@pay.example"
        rendered = module.email_templates.render(
            client_id=referred,
            kind="referral_rewarded",
            params={"role": "referred", "msat": 10_000_000, "balance_msat": 21_000_000},
        )
        assert rendered[0] == "Referral credit added to your Satsgate balance"
        assert "Satsgate added 10,000 sats of referral credit to your account, together with your first paid top-up." in rendered[1]
        assert "Balance: 21000 sats" in rendered[1]
        assert "prepaid service balance" in rendered[1]
        assert "referrer@" not in rendered[1] and "if it wasn't you" not in rendered[1].lower()
        referrer_mail = module.email_templates.render(
            client_id=referrer,
            kind="referral_rewarded",
            params={"role": "referrer", "msat": 1_000_000, "balance_msat": 1_000_000},
        )
        assert "An account you referred made its first paid top-up." in referrer_mail[1]
        assert "1,000 sats" in referrer_mail[1]
        assert "merchant@pay.example" not in referrer_mail[1]


def test_powered_by_is_opt_in_and_last(tmp_path, monkeypatch) -> None:
    off = _bind(_load_app(tmp_path / "off", SATSGATE_REFERRALS="0"))
    off.config.FREE_QUOTA = 500
    _patch_dns(monkeypatch, off)
    with TestClient(off.app) as http:
        key = _buy(http)
        plain = http.post(
            "/v1/paywall/challenge",
            headers={"X-Api-Key": key, "X-Satsgate-Powered-By": "1"},
            json={"resource": "notes/1", "amount_sats": 21, "payee_lightning_address": PAYEE},
        )
        assert plain.status_code == 200, plain.text
        assert "powered_by" not in plain.json()

    module = _open(tmp_path / "on")
    module.config.FREE_QUOTA = 500
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key, client_id = _account(http)
        _accept(http, key)
        body = {
            "resource": "notes/1",
            "amount_sats": 21,
            "payee_lightning_address": PAYEE,
        }
        quiet = http.post("/v1/paywall/challenge", headers={"X-Api-Key": key}, json=body)
        assert quiet.status_code == 200, quiet.text
        assert "powered_by" not in quiet.json()
        asked = http.post(
            "/v1/paywall/challenge",
            headers={"X-Api-Key": key, "X-Satsgate-Powered-By": "1"},
            json=body,
        )
        assert asked.status_code == 200, asked.text
        payload = asked.json()
        assert list(payload)[-1] == "powered_by"
        block = payload["powered_by"]
        assert block["name"] == "Satsgate"
        assert block["install"].startswith("uvx satsgate init --ref ref-")
        assert block["url"].startswith("https://satsgate.org/?ref=ref-")
        assert "WWW-Authenticate" not in payload or payload["www_authenticate"].startswith("L402 ")
        assert asked.headers.get("www-authenticate", "").startswith("L402 ") or "www-authenticate" not in {
            key.lower() for key in asked.headers
        }
        module.db.suspend_client(module.config.DB_PATH, client_id=client_id, reason="abuse")
        suspended = http.post(
            "/v1/paywall/challenge",
            headers={"X-Api-Key": key, "X-Satsgate-Powered-By": "1"},
            json=body,
        )
        assert suspended.status_code == 200, suspended.text
        assert "powered_by" not in suspended.json()

        _sql(module, "UPDATE clients SET suspended_at = NULL, payee_flagged_at = ? WHERE id = ?", (1, client_id))
        flagged = http.post(
            "/v1/paywall/challenge",
            headers={"X-Api-Key": key, "X-Satsgate-Powered-By": "1"},
            json=body,
        )
        assert "powered_by" not in flagged.json()


def test_internal_challenge_carries_powered_by(tmp_path, monkeypatch) -> None:
    module = _open(tmp_path)
    module.config.FREE_QUOTA = 500
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key, _client = _account(http)
        _accept(http, key)
        payee = http.post(
            "/v1/client/payee",
            headers={"X-Api-Key": key},
            json={"payee_lightning_address": PAYEE},
        )
        assert payee.status_code == 200, payee.text
        created = http.post(
            "/v1/sites",
            headers={"X-Api-Key": key},
            json={
                "slug": "my-shop",
                "display_name": "My Shop",
                "origin_url": "https://origin.example",
                "listed": False,
                "accept_terms": "2026-12-10",
            },
        )
        assert created.status_code == 200, created.text
        route = http.post(
            "/v1/sites/my-shop/routes",
            headers={"X-Api-Key": key},
            json={"path": "/blog/post", "price_sats": 21},
        )
        assert route.status_code == 200, route.text
        approved = http.post("/v1/admin/sites/my-shop/approve", headers={"X-Admin-Token": "test-admin-token"})
        assert approved.status_code == 200, approved.text
        challenge = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/blog/post"})
        assert challenge.status_code == 200, challenge.text
        body = challenge.json()
        assert list(body)[-1] == "powered_by"
        assert body["powered_by"]["name"] == "Satsgate"
        assert "payment_required" not in body or body["payment_required"]


def test_gate_402_appends_powered_by_last() -> None:
    from types import SimpleNamespace

    from satsgate_gate.app import _challenge_response
    from satsgate_gate.core_client import Challenge, CoreResult
    from test_satsgate_gate import _settings

    challenge = Challenge(
        resource="gate:my-shop:/blog/post",
        max_uses=1,
        access_seconds=None,
        macaroon="mac",
        invoice="lnbc1invoice",
        payment_hash="ab" * 32,
        invoice_expires_at=1,
        amount_sats=21,
        www_authenticate='L402 macaroon="mac", invoice="lnbc1invoice"',
        payment_required="required-header",
        x402={"testing": False, "x402_mode": "live"},
        powered_by={"name": "Satsgate", "url": "https://satsgate.org/?ref=ref-7KQ2M9", "install": "uvx satsgate init --ref ref-7KQ2M9"},
    )
    response = _challenge_response(
        CoreResult(action="challenge", challenge=challenge),
        None,
        SimpleNamespace(origin_url="https://origin.example"),
        "/blog/post",
        _settings(abuse_contact="abuse@example.com"),
    )
    assert response.status_code == 402
    body = response.body
    import json

    payload = json.loads(body)
    assert list(payload)[-1] == "powered_by"
    assert payload["powered_by"]["url"].endswith("ref-7KQ2M9")
    assert response.headers["www-authenticate"].startswith("L402 ")
    assert response.headers["payment-required"] == "required-header"


def test_usdc_hook_is_after_the_grant() -> None:
    text = Path("app/x402_topup.py").read_text(encoding="utf-8")
    grant = text.index("grant_topup_credits(")
    hook = text.index("on_paid_topup(")
    assert grant < hook
    assert "eip155:8453" in text[grant:hook + 180]


def test_migration_is_idempotent(tmp_path) -> None:
    module = _open(tmp_path)
    with TestClient(module.app) as http:
        _account(http)
    path = module.config.DB_PATH

    def snapshot() -> list:
        with sqlite3.connect(path) as conn:
            conn.row_factory = sqlite3.Row
            tables = [
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
            ]
            found = []
            for name in tables:
                if name.startswith("sqlite_"):
                    continue
                rows = conn.execute(f"SELECT * FROM {name}").fetchall()
                found.append((name, [tuple(row) for row in rows]))
            return found

    before = snapshot()
    module.db.init_db(path)
    module.db.init_db(path)
    assert snapshot() == before


def test_code_collision_retries(tmp_path, monkeypatch) -> None:
    module = _open(tmp_path)
    with TestClient(module.app) as http:
        _key, client_id = _account(http)
        taken = _rows(module, "SELECT code FROM referral_codes WHERE client_id = ?", (client_id,))[0]["code"]
        codes = iter([taken, "ref-7KQ2M9"])
        monkeypatch.setattr(module.referrals, "_new_code", lambda: next(codes))
        _key2, other = _account(http)
        minted = _rows(module, "SELECT code FROM referral_codes WHERE client_id = ?", (other,))[0]["code"]
        assert minted == "ref-7KQ2M9"
        assert module.referrals.code_matches(minted)
