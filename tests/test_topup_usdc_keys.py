"""USDC top-ups use a collision-free key and can be credited again after a failed grant."""

from __future__ import annotations

import sqlite3

from eth_account import Account
from fastapi.testclient import TestClient

from test_x402 import _buy, _install_poster, _payload, _poster
from test_x402_topup import _app, _header, _quote


def _offer(http, key: str, module, payer):
    offered = http.post("/v1/topup/usdc", headers={"X-Api-Key": key}, json={"usd": "1.00"})
    assert offered.status_code == 402, offered.text
    calls, post = _poster(payer)
    _install_poster(post)
    encoded = _payload(_header(offered, "PAYMENT-REQUIRED"), payer, offered.json()["expires_at"])
    return offered, calls, encoded


def _balance(path: str, client_id: int) -> int:
    with sqlite3.connect(path) as conn:
        return int(conn.execute("SELECT balance_msat FROM clients WHERE id = ?", (client_id,)).fetchone()[0])


def _ledger(path: str, client_id: int) -> int:
    with sqlite3.connect(path) as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(delta_msat), 0) FROM ledger WHERE client_id = ? AND reason = 'topup_x402'",
            (client_id,),
        ).fetchone()
    return int(row[0])


def test_topup_with_a_nonce_that_matches_an_existing_topup_hash_is_credited(tmp_path, monkeypatch) -> None:
    treasury = Account.create()
    payer = Account.create()
    module = _app(tmp_path, monkeypatch, treasury.address)
    _quote(module)
    nonce = "0x" + "ab" * 32
    with TestClient(module.app) as http:
        key = _buy(http)
        with sqlite3.connect(module.config.DB_PATH) as conn:
            client_id = conn.execute("SELECT id FROM clients LIMIT 1").fetchone()[0]
            conn.execute(
                """
                INSERT INTO topups(payment_hash, invoice, sats, credits, status, client_id, created_at)
                VALUES(?, 'ln', 1, 1, 'settled', ?, 1)
                """,
                ("ab" * 32, client_id),
            )
            conn.commit()
        offered, calls, encoded = _offer(http, key, module, payer)
        encoded = _payload(
            _header(offered, "PAYMENT-REQUIRED"),
            payer,
            offered.json()["expires_at"],
            authorization={"nonce": nonce},
        )
        saved = http.post(
            "/v1/topup/usdc",
            headers={"X-Api-Key": key, "PAYMENT-SIGNATURE": encoded},
            json={"usd": "1.00"},
        )
        assert saved.status_code == 200, saved.text
        assert sum(1 for url, _body in calls if str(url).endswith("/settle")) == 1
        with sqlite3.connect(module.config.DB_PATH) as conn:
            rows = conn.execute("SELECT payment_hash FROM topups WHERE client_id = ?", (client_id,)).fetchall()
        hashes = {row[0] for row in rows}
        assert "ab" * 32 in hashes
        assert any(item.startswith("x402:") for item in hashes)


def test_same_nonce_on_two_networks_both_credit(tmp_path, monkeypatch) -> None:
    treasury = Account.create()
    payer = Account.create()
    module = _app(tmp_path, monkeypatch, treasury.address)
    _quote(module)
    with TestClient(module.app) as http:
        key = _buy(http)
        offered, _calls, encoded = _offer(http, key, module, payer)
        saved = http.post(
            "/v1/topup/usdc",
            headers={"X-Api-Key": key, "PAYMENT-SIGNATURE": encoded},
            json={"usd": "1.00"},
        )
        assert saved.status_code == 200, saved.text
        with sqlite3.connect(module.config.DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            client_id = conn.execute("SELECT id FROM clients LIMIT 1").fetchone()[0]
            row = conn.execute("SELECT * FROM x402_authorizations").fetchone()
            before = _balance(module.config.DB_PATH, client_id)
            conn.execute(
                """
                INSERT INTO x402_authorizations(
                  network, asset, payer, nonce, offer_id, value_atomic, pay_to, state,
                  credit_charged, uses_consumed, updated_at, tx_hash
                ) VALUES(?, ?, ?, ?, ?, ?, ?, 'settling', 0, 0, ?, ?)
                """,
                (
                    "eip155:8453",
                    "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
                    row["payer"],
                    row["nonce"],
                    row["offer_id"],
                    row["value_atomic"],
                    row["pay_to"],
                    row["updated_at"],
                    "0x" + "ee" * 32,
                ),
            )
            conn.commit()
        from app import db_x402

        granted = db_x402.grant_topup_credits(
            module.config.DB_PATH,
            network="eip155:8453",
            asset="0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
            payer=row["payer"],
            nonce=row["nonce"],
            tx_hash="0x" + "ee" * 32,
            client_id=int(client_id),
            offer_id=row["offer_id"],
            plan_id="usdc",
            credits=1,
            sats=int(offered.json()["sats"]),
            amount_usd_atomic=int(offered.json()["usd_atomic"]),
            pay_to=row["pay_to"],
            expires_at=int(offered.json()["expires_at"]),
            now=int(row["updated_at"]),
        )
        assert granted["msat_added"] > 0
        assert _balance(module.config.DB_PATH, client_id) == before + granted["msat_added"]
        with sqlite3.connect(module.config.DB_PATH) as conn:
            networks = {item[0] for item in conn.execute("SELECT network FROM topups WHERE rail = 'x402'")}
        assert networks == {"eip155:84532", "eip155:8453"}


def test_grant_failure_after_settle_is_502_topup_grant_pending_and_retry_credits_once(tmp_path, monkeypatch) -> None:
    treasury = Account.create()
    payer = Account.create()
    module = _app(tmp_path, monkeypatch, treasury.address)
    _quote(module)
    from app import db_x402

    real = db_x402.grant_topup_credits
    state = {"n": 0}

    def boom(*args, **kwargs):
        state["n"] += 1
        if state["n"] == 1:
            raise sqlite3.IntegrityError("forced")
        return real(*args, **kwargs)

    monkeypatch.setattr(db_x402, "grant_topup_credits", boom)
    with TestClient(module.app) as http:
        key = _buy(http)
        offered, calls, encoded = _offer(http, key, module, payer)
        headers = {"X-Api-Key": key, "PAYMENT-SIGNATURE": encoded}
        pending = http.post("/v1/topup/usdc", headers=headers, json={"usd": "1.00"})
        assert pending.status_code == 502, pending.text
        assert pending.json()["error"] == "topup_grant_pending"
        assert pending.json()["retry_after_seconds"] == 5
        assert pending.headers["retry-after"] == "5"
        saved = http.post("/v1/topup/usdc", headers=headers, json={"usd": "1.00"})
        assert saved.status_code == 200, saved.text
        assert sum(1 for url, _body in calls if str(url).endswith("/settle")) == 1
        with sqlite3.connect(module.config.DB_PATH) as conn:
            client_id = conn.execute("SELECT id FROM clients LIMIT 1").fetchone()[0]
        assert _balance(module.config.DB_PATH, client_id) == _ledger(module.config.DB_PATH, client_id) + _balance_without_topup(module.config.DB_PATH, client_id)


def _balance_without_topup(path: str, client_id: int) -> int:
    with sqlite3.connect(path) as conn:
        other = conn.execute(
            """
            SELECT COALESCE(SUM(delta_msat), 0) FROM ledger
            WHERE client_id = ? AND reason != 'topup_x402'
            """,
            (client_id,),
        ).fetchone()
    return int(other[0])


def test_topup_replay_after_credit_is_409(tmp_path, monkeypatch) -> None:
    treasury = Account.create()
    payer = Account.create()
    module = _app(tmp_path, monkeypatch, treasury.address)
    _quote(module)
    with TestClient(module.app) as http:
        key = _buy(http)
        _offered, _calls, encoded = _offer(http, key, module, payer)
        headers = {"X-Api-Key": key, "PAYMENT-SIGNATURE": encoded}
        saved = http.post("/v1/topup/usdc", headers=headers, json={"usd": "1.00"})
        assert saved.status_code == 200, saved.text
        replay = http.post("/v1/topup/usdc", headers=headers, json={"usd": "1.00"})
        assert replay.status_code == 409
        assert replay.json()["error"] == "x402_replay"
