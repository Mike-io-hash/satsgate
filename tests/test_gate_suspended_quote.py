"""A suspended account cannot mint a new hosted-gate quote."""

from __future__ import annotations

import sqlite3

from fastapi.testclient import TestClient

from test_x402 import _buy, _gate, _load_app, _patch_dns, _site


def test_suspended_account_gate_quote_is_403_account_suspended(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key = _buy(http)
        _site(http, key, path="/blog/post", body={"price_sats": 21, "max_uses": 1})
        http.post(
            "/v1/client/payee",
            headers={"X-Api-Key": key},
            json={"payee_lightning_address": "merchant@pay.example"},
        )
        with sqlite3.connect(module.config.DB_PATH) as conn:
            client_id = conn.execute("SELECT id FROM clients").fetchone()[0]
        assert module.db.suspend_client(module.config.DB_PATH, client_id=client_id, reason="review")
        with sqlite3.connect(module.config.DB_PATH) as conn:
            conn.execute("UPDATE sites SET status = 'approved' WHERE slug = 'my-shop'")
            conn.commit()
        quoted = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/blog/post"})
        assert quoted.status_code == 403, quoted.text
        assert quoted.json() == {"ok": False, "error": "account_suspended"}
        assert quoted.headers["cache-control"] == "no-store"
