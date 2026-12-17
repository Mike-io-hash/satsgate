"""Old nonce-only receipt keys are rewritten once when the payer is unambiguous."""

from __future__ import annotations

import sqlite3

from eth_account import Account
from fastapi.testclient import TestClient

from test_x402 import _buy, _load_app, _patch_dns


def _ready(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    http = TestClient(module.app)
    http.__enter__()
    key = _buy(http)
    created = http.post(
        "/v1/sites",
        headers={"X-Api-Key": key},
        json={"slug": "my-shop", "display_name": "My Shop", "origin_url": "https://origin.example", "listed": False},
    )
    assert created.status_code == 200, created.text
    with sqlite3.connect(module.config.DB_PATH) as conn:
        client_id = conn.execute("SELECT id FROM clients LIMIT 1").fetchone()[0]
        site_id = conn.execute("SELECT id FROM sites LIMIT 1").fetchone()[0]
    return module, http, int(client_id), int(site_id)


def _receipt(conn, *, rid: str, payment_hash: str, site_id: int, client_id: int, rail: str, network: str | None) -> None:
    conn.execute(
        """
        INSERT INTO gate_receipts(
          rid, payment_hash, site_id, client_id, path, rail,
          amount_sats, amount_usd_atomic, network, uses, iat, exp, kid, charged
        ) VALUES(?, ?, ?, ?, '/paid', ?, NULL, 1000, ?, 1, 1, 2000000000, 'kid', 1)
        """,
        (rid, payment_hash, site_id, client_id, rail, network),
    )


def _auth(conn, *, network: str, payer: str, nonce: str) -> None:
    conn.execute(
        """
        INSERT INTO x402_authorizations(
          network, asset, payer, nonce, offer_id, value_atomic, pay_to, state,
          credit_charged, uses_consumed, updated_at
        ) VALUES(?, '0x036CbD53842c5426634e7929541eC2318f3dCF7e', ?, ?, 'offer', '1000', ?, 'settled', 1, 1, 1)
        """,
        (network, payer, nonce, payer),
    )


def _hashes(path: str) -> dict[str, str]:
    with sqlite3.connect(path) as conn:
        return {row[0]: row[1] for row in conn.execute("SELECT rid, payment_hash FROM gate_receipts")}


def test_old_receipt_keys_are_rewritten_once(tmp_path, monkeypatch) -> None:
    module, http, client_id, site_id = _ready(tmp_path, monkeypatch)
    try:
        payer = Account.create().address
        network = "eip155:84532"
        with sqlite3.connect(module.config.DB_PATH) as conn:
            for index, hex_nonce in enumerate(("11" * 32, "22" * 32, "33" * 32)):
                _receipt(
                    conn,
                    rid=f"rcp_{index}",
                    payment_hash=f"x402:{hex_nonce}",
                    site_id=site_id,
                    client_id=client_id,
                    rail="x402",
                    network=network,
                )
                _auth(conn, network=network, payer=payer, nonce="0x" + hex_nonce)
            conn.commit()
        module.db.init_db(module.config.DB_PATH)
        rewritten = _hashes(module.config.DB_PATH)
        for index, hex_nonce in enumerate(("11" * 32, "22" * 32, "33" * 32)):
            assert rewritten[f"rcp_{index}"] == f"x402:{network}:{payer.lower()}:{hex_nonce}"
        again = dict(rewritten)
        module.db.init_db(module.config.DB_PATH)
        assert _hashes(module.config.DB_PATH) == again
    finally:
        http.__exit__(None, None, None)


def test_ambiguous_old_key_is_left_unchanged(tmp_path, monkeypatch) -> None:
    module, http, client_id, site_id = _ready(tmp_path, monkeypatch)
    try:
        hex_nonce = "44" * 32
        network = "eip155:84532"
        with sqlite3.connect(module.config.DB_PATH) as conn:
            _receipt(
                conn,
                rid="rcp_amb",
                payment_hash=f"x402:{hex_nonce}",
                site_id=site_id,
                client_id=client_id,
                rail="x402",
                network=network,
            )
            _auth(conn, network=network, payer=Account.create().address, nonce="0x" + hex_nonce)
            _auth(conn, network=network, payer=Account.create().address, nonce="0x" + hex_nonce)
            conn.commit()
        module.db.init_db(module.config.DB_PATH)
        assert _hashes(module.config.DB_PATH)["rcp_amb"] == f"x402:{hex_nonce}"
    finally:
        http.__exit__(None, None, None)


def test_old_key_without_authorization_is_left_unchanged(tmp_path, monkeypatch) -> None:
    module, http, client_id, site_id = _ready(tmp_path, monkeypatch)
    try:
        hex_nonce = "55" * 32
        with sqlite3.connect(module.config.DB_PATH) as conn:
            _receipt(
                conn,
                rid="rcp_none",
                payment_hash=f"x402:{hex_nonce}",
                site_id=site_id,
                client_id=client_id,
                rail="x402",
                network="eip155:84532",
            )
            conn.commit()
        module.db.init_db(module.config.DB_PATH)
        assert _hashes(module.config.DB_PATH)["rcp_none"] == f"x402:{hex_nonce}"
    finally:
        http.__exit__(None, None, None)


def test_new_format_rows_are_never_touched(tmp_path, monkeypatch) -> None:
    module, http, client_id, site_id = _ready(tmp_path, monkeypatch)
    try:
        payer = Account.create().address
        key = f"x402:eip155:84532:{payer.lower()}:{'66' * 32}"
        with sqlite3.connect(module.config.DB_PATH) as conn:
            _receipt(
                conn,
                rid="rcp_new",
                payment_hash=key,
                site_id=site_id,
                client_id=client_id,
                rail="x402",
                network="eip155:84532",
            )
            conn.commit()
        module.db.init_db(module.config.DB_PATH)
        assert _hashes(module.config.DB_PATH)["rcp_new"] == key
    finally:
        http.__exit__(None, None, None)


def test_lightning_receipts_are_never_touched(tmp_path, monkeypatch) -> None:
    module, http, client_id, site_id = _ready(tmp_path, monkeypatch)
    try:
        payment_hash = "77" * 32
        with sqlite3.connect(module.config.DB_PATH) as conn:
            _receipt(
                conn,
                rid="rcp_ln",
                payment_hash=payment_hash,
                site_id=site_id,
                client_id=client_id,
                rail="lightning",
                network=None,
            )
            conn.commit()
        module.db.init_db(module.config.DB_PATH)
        assert _hashes(module.config.DB_PATH)["rcp_ln"] == payment_hash
    finally:
        http.__exit__(None, None, None)
