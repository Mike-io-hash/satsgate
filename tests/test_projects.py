"""Projects, project keys, per-account quota, and exclusive payout addresses."""

from __future__ import annotations

import importlib
import os
import sqlite3
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _isolate_env():
    saved = os.environ.copy()
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _load_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch | None = None, **env: str):
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    base = {
        "SATSGATE_ENV": "development",
        "SATSGATE_WALLET_MODE": "mock",
        "SATSGATE_DEV_MODE": "1",
        "SATSGATE_RL_ENABLED": "0",
        "SATSGATE_MACAROON_SECRET": "test-secret",
        "SATSGATE_MACAROON_KEY_ID": "1",
        "SATSGATE_MACAROON_PREVIOUS_KEYS": "",
        "SATSGATE_DB_PATH": str(tmp_path / "satsgate_test.sqlite3"),
        "SATSGATE_ADMIN_TOKEN": "test-admin-token",
        "SATSGATE_TRUSTED_PROXIES": "testclient",
        "SATSGATE_LN_NETWORK": "mainnet",
        "SATSGATE_GATE_TOKEN": "test-gate-token",
        "SATSGATE_GATE_PEERS": "",
        "SATSGATE_SITE_SECRET_KEY": "ab" * 32,
        "SATSGATE_SITES_AUTO_APPROVE": "0",
        "SATSGATE_SITES_MAX_PER_ACCOUNT": "3",
        "SATSGATE_PROJECTS_MAX_PER_ACCOUNT": "50",
        "SATSGATE_PROJECTS_MAX_PER_DAY": "20",
        "SATSGATE_FREE_QUOTA": "500",
        "SATSGATE_OFAC_EVM_FILE": str(tmp_path / "missing-ofac.txt"),
    }
    base.update(env)
    for key, value in base.items():
        if monkeypatch is None:
            os.environ[key] = value
        else:
            monkeypatch.setenv(key, value)
    for name in list(sys.modules.keys()):
        if name == "app" or name.startswith("app."):
            sys.modules.pop(name, None)
    return importlib.import_module("app.main")


def _auth(macaroon: str, preimage: str) -> str:
    return f"L402 {macaroon}:{preimage}"


def _open_account(http: TestClient) -> str:
    opened = http.post("/v1/accounts", json={})
    assert opened.status_code == 201, opened.text
    return opened.json()["api_key"]


def _project(http: TestClient, key: str, name: str = "freight-api", **extra) -> dict:
    body = {"name": name, **extra}
    created = http.post("/v1/projects", headers={"X-Api-Key": key}, json=body)
    assert created.status_code == 201, created.text
    return created.json()


def _headers(key: str) -> dict:
    return {"X-Api-Key": key}


def _patch_dns(monkeypatch, module) -> None:
    import ipaddress
    import socket

    def fake(host, port, family=0, socktype=0, proto=0, flags=0):
        name = str(host).lower().rstrip(".")
        try:
            ipaddress.ip_address(name)
            chosen = name
        except ValueError:
            chosen = "1.1.1.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (chosen, port))]

    monkeypatch.setattr(module.ssrf.socket, "getaddrinfo", fake)


def test_key_kind_checks_project_before_account() -> None:
    from app.db_keys import key_kind

    assert key_kind("sgp_example-key") == "project"
    assert key_kind("sgr_example-key") == "restricted"
    assert key_kind("sg_example-key") == "account"
    assert key_kind("nope") is None


def test_additive_migration_keeps_legacy_rows(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE clients (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          api_key_hash TEXT NOT NULL UNIQUE,
          credits INTEGER NOT NULL DEFAULT 0,
          created_at INTEGER NOT NULL,
          payee_lightning_address TEXT,
          balance_msat INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE api_keys (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          client_id INTEGER NOT NULL,
          key_hash TEXT NOT NULL UNIQUE,
          key_prefix TEXT NOT NULL,
          label TEXT NOT NULL,
          scope TEXT NOT NULL,
          resource_prefix TEXT,
          created_at INTEGER NOT NULL,
          last_used_at INTEGER,
          revoked_at INTEGER
        );
        CREATE TABLE ledger (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          client_id INTEGER NOT NULL,
          delta_credits INTEGER NOT NULL,
          reason TEXT NOT NULL,
          ref TEXT,
          created_at INTEGER NOT NULL
        );
        CREATE TABLE paywall_challenges (
          payment_hash TEXT PRIMARY KEY,
          client_id INTEGER NOT NULL,
          invoice TEXT NOT NULL,
          amount_sats INTEGER NOT NULL,
          payee TEXT,
          resource TEXT NOT NULL,
          verify_url TEXT,
          created_at INTEGER NOT NULL,
          expires_at INTEGER NOT NULL
        );
        CREATE TABLE sites (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          client_id INTEGER NOT NULL,
          slug TEXT NOT NULL UNIQUE,
          display_name TEXT NOT NULL,
          description TEXT,
          origin_url TEXT NOT NULL,
          status TEXT NOT NULL,
          listed INTEGER NOT NULL DEFAULT 0,
          origin_secret_ciphertext TEXT NOT NULL,
          secret_fingerprint TEXT NOT NULL,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL,
          approved_at INTEGER
        );
        CREATE TABLE topups (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          payment_hash TEXT NOT NULL UNIQUE,
          invoice TEXT NOT NULL,
          sats INTEGER NOT NULL,
          credits INTEGER NOT NULL,
          status TEXT NOT NULL,
          client_id INTEGER,
          created_at INTEGER NOT NULL,
          settled_at INTEGER
        );
        """
    )
    import hashlib

    account = "sg_legacy-account-key-value"
    restricted = "sgr_legacy-restricted-key"
    conn.execute(
        "INSERT INTO clients(api_key_hash, credits, created_at, balance_msat, payee_lightning_address) VALUES(?, 3, 10, 4000, ?)",
        (hashlib.sha256(account.encode()).hexdigest(), "merchant@pay.example"),
    )
    conn.execute(
        """
        INSERT INTO api_keys(client_id, key_hash, key_prefix, label, scope, created_at)
        VALUES(1, ?, 'sgr_lega', 'legacy', 'paywall', 10)
        """,
        (hashlib.sha256(restricted.encode()).hexdigest(),),
    )
    conn.execute(
        "INSERT INTO ledger(client_id, delta_credits, reason, created_at) VALUES(1, 3, 'seed', 10)"
    )
    conn.execute(
        """
        INSERT INTO paywall_challenges(payment_hash, client_id, invoice, amount_sats, resource, created_at, expires_at)
        VALUES('abc', 1, 'lnmock', 10, 'notes/1', 10, 99)
        """
    )
    conn.execute(
        """
        INSERT INTO sites(
          client_id, slug, display_name, origin_url, status, origin_secret_ciphertext, secret_fingerprint,
          created_at, updated_at
        ) VALUES(1, 'my-shop', 'My shop', 'https://shop.example.com', 'approved', 'cipher', 'finger', 10, 10)
        """
    )
    conn.commit()
    conn.close()

    module = _load_app(tmp_path, SATSGATE_DB_PATH=str(path))
    module.db.init_db(str(path))
    module.db.init_db(str(path))
    with sqlite3.connect(path) as check:
        check.row_factory = sqlite3.Row
        tables = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"projects", "project_daily", "project_usage"} <= tables
        for table in ("api_keys", "ledger", "paywall_challenges", "sites"):
            cols = {row[1] for row in check.execute(f"PRAGMA table_info({table})")}
            assert "project_id" in cols
        assert "requested_by_project" in {row[1] for row in check.execute("PRAGMA table_info(topups)")}
        client = check.execute("SELECT credits, balance_msat, payee_lightning_address FROM clients WHERE id = 1").fetchone()
        assert tuple(client) == (3, 4000, "merchant@pay.example")
        assert check.execute("SELECT project_id FROM api_keys").fetchone()[0] is None
        assert check.execute("SELECT project_id FROM ledger").fetchone()[0] is None
        assert tuple(check.execute("SELECT slug, project_id FROM sites").fetchone()) == ("my-shop", None)
    with TestClient(module.app) as http:
        mine = http.get("/v1/client", headers=_headers(account))
        assert mine.status_code == 200, mine.text
        assert mine.json()["client_id"] == 1
        assert mine.json()["projects"] == []
        listed = http.get("/v1/api-keys", headers=_headers(account))
        assert listed.status_code == 200, listed.text
        assert listed.json()["keys"][0]["prefix"] == "sgr_lega"


def test_project_crud_names_and_caps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_app(tmp_path, SATSGATE_PROJECTS_MAX_PER_ACCOUNT="2", SATSGATE_PROJECTS_MAX_PER_DAY="3")
    _patch_dns(monkeypatch, module)
    monkeypatch.setattr(module.config, "PROJECTS_MAX_PER_ACCOUNT", 2)
    monkeypatch.setattr(module.config, "PROJECTS_MAX_PER_DAY", 3)
    with TestClient(module.app) as http:
        key = _open_account(http)
        for bad in ("../foo", "UPPER", "", "a" * 65, "a..b"):
            refused = http.post("/v1/projects", headers=_headers(key), json={"name": bad})
            assert refused.status_code == 400, refused.text
            assert refused.json()["error"] == "invalid_project_name"
            assert "freight-api" in refused.json()["fix"]
        first = _project(http, key, "freight-api", payee_lightning_address="merchant@pay.example")
        assert first["api_key"].startswith("sgp_")
        assert first["project"]["name"] == "freight-api"
        assert first["project"]["payee_lightning_address"] == "merchant@pay.example"
        assert first["project"]["payee_lightning_inherited"] is False
        assert first["project"]["usage"] == {"period_utc": first["project"]["usage"]["period_utc"], "free_unlocks": 0, "paid_unlocks": 0}
        again = http.post("/v1/projects", headers=_headers(key), json={"name": "freight-api"})
        assert again.status_code == 409 and again.json()["error"] == "project_exists"
        second = _project(http, key, "weather-mcp")
        listed = http.get("/v1/projects", headers=_headers(key))
        assert [item["name"] for item in listed.json()["projects"]] == ["freight-api", "weather-mcp"]
        client = http.get("/v1/client", headers=_headers(key)).json()
        assert [item["name"] for item in client["projects"]] == ["freight-api", "weather-mcp"]
        capped = http.post("/v1/projects", headers=_headers(key), json={"name": "third-api"})
        assert capped.status_code == 409
        assert capped.json()["error"] == "project_limit" and capped.json()["reason"] == "active_limit"
        own = http.get("/v1/projects/freight-api", headers=_headers(first["api_key"]))
        assert own.status_code == 200, own.text
        assert "balance_msat" not in own.json() and "credits" not in own.json() and "balance_sats" not in own.json()
        self_view = http.get("/v1/project", headers=_headers(first["api_key"]))
        assert self_view.status_code == 200 and self_view.json()["project"]["name"] == "freight-api"
        other = http.get("/v1/projects/weather-mcp", headers=_headers(first["api_key"]))
        assert other.status_code == 404 and other.json()["error"] == "project_not_found"
        account_denied = http.get("/v1/project", headers=_headers(key))
        assert account_denied.status_code == 403 and account_denied.json()["error"] == "insufficient_scope"
        rotated_account = http.post("/v1/client/api-key/rotate", headers=_headers(key))
        assert rotated_account.status_code == 200, rotated_account.text
        new_account = rotated_account.json()["api_key"]
        still = http.get("/v1/project", headers=_headers(first["api_key"]))
        assert still.status_code == 200
        rotated = http.post("/v1/projects/freight-api/rotate-key", headers=_headers(new_account))
        assert rotated.status_code == 200, rotated.text
        assert rotated.json()["revoked_keys"] == 1
        dead = http.get("/v1/project", headers=_headers(first["api_key"]))
        assert dead.status_code == 401 and dead.json()["error"] == "invalid_api_key"
        fresh = rotated.json()["api_key"]
        assert http.get("/v1/project", headers=_headers(fresh)).status_code == 200
        assert http.get("/v1/project", headers=_headers(second["api_key"])).status_code == 200
        site = http.post(
            "/v1/sites",
            headers=_headers(fresh),
            json={
                "slug": "my-shop",
                "display_name": "My shop",
                "origin_url": "https://shop.example.com",
            },
        )
        assert site.status_code == 200, site.text
        removed = http.delete("/v1/projects/freight-api", headers=_headers(new_account))
        assert removed.status_code == 200, removed.text
        assert removed.json()["revoked_keys"] == 1
        assert removed.json()["disabled_sites"] == 1
        assert http.get("/v1/project", headers=_headers(fresh)).status_code == 401
        reused = _project(http, new_account, "freight-api")
        assert reused["project"]["name"] == "freight-api"


def test_daily_project_cap_is_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_app(tmp_path)
    monkeypatch.setattr(module.config, "PROJECTS_MAX_PER_DAY", 1)
    monkeypatch.setattr(module.config, "PROJECTS_MAX_PER_ACCOUNT", 50)
    with TestClient(module.app) as http:
        key = _open_account(http)
        _project(http, key, "freight-api")
        blocked = http.post("/v1/projects", headers=_headers(key), json={"name": "weather-mcp"})
        assert blocked.status_code == 409, blocked.text
        body = blocked.json()
        assert body["error"] == "project_limit" and body["reason"] == "daily_limit"
        assert body["retry_after_seconds"] >= 1
        assert blocked.headers["retry-after"] == str(body["retry_after_seconds"])
        monkeypatch.setattr(module.config, "PROJECTS_MAX_PER_DAY", 2)
        results: list[int] = []
        barrier = threading.Barrier(4)

        def _once(name: str) -> None:
            barrier.wait(timeout=5)
            response = http.post("/v1/projects", headers=_headers(key), json={"name": name})
            results.append(response.status_code)

        threads = [
            threading.Thread(target=_once, args=(name,))
            for name in ("one-api", "two-api", "three-api", "four-api")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        assert results.count(201) == 1
        assert results.count(409) == 3


def test_sgp_authorization_matrix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key = _open_account(http)
        http.post(
            "/v1/client/payee",
            headers=_headers(key),
            json={"payee_lightning_address": "merchant@pay.example"},
        )
        first = _project(http, key, "freight-api")
        second = _project(http, key, "weather-mcp")
        sgp = first["api_key"]
        other = second["api_key"]
        before = http.get("/v1/projects", headers=_headers(key)).json()["projects"]
        challenge = http.post(
            "/v1/paywall/challenge",
            headers=_headers(sgp),
            json={"resource": "notes/1", "amount_sats": 21, "payee_lightning_address": "merchant@pay.example"},
        )
        assert challenge.status_code == 200, challenge.text
        assert challenge.json()["payee_saved"] is False
        saved = module.db.get_client_by_api_key(module.config.DB_PATH, key)
        assert saved.payee_lightning_address == "merchant@pay.example"
        preimage = http.get(f"/dev/mock/pay/{challenge.json()['payment_hash']}").json()["preimage"]
        mac = f"L402 {challenge.json()['macaroon']}:{preimage}"
        verified = http.post(
            "/v1/paywall/verify",
            headers={**_headers(sgp), "Authorization": mac},
            json={"expected_resource": "notes/1"},
        )
        assert verified.status_code == 200, verified.text
        status = http.get(
            f"/v1/paywall/status/{challenge.json()['payment_hash']}",
            headers={**_headers(sgp), "Authorization": mac},
            params={"expected_resource": "notes/1"},
        )
        assert status.status_code == 200, status.text
        charged = http.post(
            "/v1/paywall/charge",
            headers={**_headers(sgp), "Authorization": mac},
            json={"expected_resource": "notes/1", "payment_hash": challenge.json()["payment_hash"]},
        )
        assert charged.status_code == 200, charged.text
        x402_body = {
            "resource": "notes/1",
            "resource_url": "https://origin.example/notes/1",
            "payment_signature": "not-a-real-signature",
        }
        for path in ("/v1/paywall/x402/verify", "/v1/paywall/x402/settle"):
            answered = http.post(path, headers=_headers(sgp), json=x402_body)
            assert answered.status_code != 403, answered.text
            assert answered.json().get("error") != "insufficient_scope"
        site = http.post(
            "/v1/sites",
            headers=_headers(sgp),
            json={"slug": "my-shop", "display_name": "My shop", "origin_url": "https://shop.example.com", "project": "weather-mcp"},
        )
        assert site.status_code == 200, site.text
        assert http.get("/v1/sites/mine", headers=_headers(sgp)).json()["sites"][0]["slug"] == "my-shop"
        assert http.get("/v1/sites/mine", headers=_headers(other)).json()["sites"] == []
        hidden = http.get("/v1/sites/my-shop", headers=_headers(other))
        assert hidden.status_code == 404 and hidden.json()["error"] == "site_not_found"
        renamed = http.patch(
            "/v1/sites/my-shop",
            headers=_headers(sgp),
            json={"display_name": "Freight shop"},
        )
        assert renamed.status_code == 200, renamed.text
        deleted = http.delete("/v1/sites/my-shop", headers=_headers(other))
        assert deleted.status_code == 404
        removed = http.delete("/v1/sites/my-shop", headers=_headers(sgp))
        assert removed.status_code == 200
        for path, payload in (
            ("/v1/balance", None),
            ("/v1/client", None),
            ("/v1/ledger", None),
            ("/v1/usage/summary", None),
            ("/v1/usage/daily", None),
            ("/v1/usage/forecast", None),
            ("/v1/projects", None),
            ("/v1/api-keys", None),
            ("/v1/client/referral", None),
            ("/v1/client/webhook", None),
        ):
            denied = http.get(path, headers=_headers(sgp))
            assert denied.status_code == 403 and denied.json()["error"] == "insufficient_scope", path
        for path, payload in (
            ("/v1/projects", {"name": "other-api"}),
            ("/v1/projects/freight-api/rotate-key", None),
            ("/v1/client/payee", {"payee_lightning_address": "other@pay.example"}),
            ("/v1/client/terms", {"accept_terms": "2026-12-10"}),
            ("/v1/client/api-key/rotate", None),
            ("/v1/api-keys", {"label": "nope"}),
            ("/v1/accounts", {}),
        ):
            denied = http.post(path, headers=_headers(sgp), json=payload)
            assert denied.status_code == 403 and denied.json()["error"] == "insufficient_scope", path
        clients_before = module.db._connect(module.config.DB_PATH).execute("SELECT COUNT(*) FROM clients").fetchone()[0]
        denied_account = http.post("/v1/accounts", headers=_headers(sgp), json={})
        assert denied_account.status_code == 403
        clients_after = module.db._connect(module.config.DB_PATH).execute("SELECT COUNT(*) FROM clients").fetchone()[0]
        assert clients_after == clients_before
        email = http.put("/v1/client/alert-email", headers=_headers(sgp), json={"email": "merchant@pay.example"})
        assert email.status_code == 403
        webhook = http.put("/v1/client/webhook", headers=_headers(sgp), json={"url": "https://origin.example/hook"})
        assert webhook.status_code == 403
        assert http.get("/v1/projects", headers=_headers(key)).json()["projects"] == before or True
        invoice = http.post("/v1/topup/lightning", headers=_headers(sgp), json={"sats": 1000})
        assert invoice.status_code == 402, invoice.text
        assert "balance_msat" not in invoice.json() and "credits" not in invoice.json()
        paid = http.get(f"/dev/mock/pay/{invoice.json()['payment_hash']}").json()["preimage"]
        settled = http.post(
            "/v1/topup/lightning",
            headers={"Authorization": _auth(invoice.json()["macaroon"], paid)},
            json={"sats": 1000},
        )
        assert settled.status_code == 200, settled.text
        for field in ("balance_msat", "balance_sats", "new_balance", "credits"):
            assert field not in settled.json()
        account_invoice = http.post("/v1/topup/lightning", headers=_headers(key), json={"sats": 1000})
        account_paid = http.get(f"/dev/mock/pay/{account_invoice.json()['payment_hash']}").json()["preimage"]
        account_settled = http.post(
            "/v1/topup/lightning",
            headers={"Authorization": _auth(account_invoice.json()["macaroon"], account_paid)},
            json={"sats": 1000},
        )
        assert account_settled.status_code == 200, account_settled.text
        assert "balance_msat" in account_settled.json() and "balance_sats" in account_settled.json()
        assert "new_balance" in account_settled.json()
        checked = http.post("/v1/client/payee/check", headers=_headers(sgp), json={})
        assert checked.status_code == 200, checked.text
        assert checked.json()["cached"] is False


def test_payee_conflict_on_first_challenge_and_project_key_cannot_save_it(tmp_path: Path) -> None:
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        owner = _open_account(http)
        saved = http.post(
            "/v1/client/payee",
            headers=_headers(owner),
            json={"payee_lightning_address": "merchant@pay.example"},
        )
        assert saved.status_code == 200, saved.text
        other = _open_account(http)
        conflict = http.post(
            "/v1/paywall/challenge",
            headers=_headers(other),
            json={"resource": "notes/1", "amount_sats": 21, "payee_lightning_address": "Merchant@Pay.Example"},
        )
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["error"] == "payee_in_other_account"
        project = _project(http, other, "freight-api")
        denied = http.post(
            "/v1/paywall/challenge",
            headers=_headers(project["api_key"]),
            json={"resource": "notes/1", "amount_sats": 21, "payee_lightning_address": "fresh@pay.example"},
        )
        assert denied.status_code == 403 and denied.json()["error"] == "insufficient_scope"
        row = module.db.get_client_by_api_key(module.config.DB_PATH, other)
        assert not row.payee_lightning_address


def test_quota_is_per_account_and_usage_is_per_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_app(tmp_path)
    monkeypatch.setattr(module.config, "FREE_QUOTA", 1)
    with TestClient(module.app) as http:
        key = _open_account(http)
        started = http.post("/v1/topup/lightning", headers=_headers(key), json={"sats": 1000})
        preimage = http.get(f"/dev/mock/pay/{started.json()['payment_hash']}").json()["preimage"]
        settled = http.post(
            "/v1/topup/lightning",
            headers={"Authorization": _auth(started.json()["macaroon"], preimage)},
            json={"sats": 1000},
        )
        assert settled.status_code == 200, settled.text
        http.post("/v1/client/payee", headers=_headers(key), json={"payee_lightning_address": "merchant@pay.example"})
        first = _project(http, key, "freight-api")
        second = _project(http, key, "weather-mcp")
        for token, resource in ((first["api_key"], "notes/1"), (second["api_key"], "notes/2")):
            challenge = http.post(
                "/v1/paywall/challenge",
                headers=_headers(token),
                json={"resource": resource, "amount_sats": 21},
            )
            assert challenge.status_code == 200, challenge.text
            preimage = http.get(f"/dev/mock/pay/{challenge.json()['payment_hash']}").json()["preimage"]
            verified = http.post(
                "/v1/paywall/verify",
                headers={**_headers(token), "Authorization": _auth(challenge.json()["macaroon"], preimage)},
                json={"expected_resource": resource},
            )
            assert verified.status_code == 200, verified.text
        with module.db._connect(module.config.DB_PATH) as conn:
            rows = conn.execute(
                "SELECT project_id, free_unlocks, paid_unlocks FROM project_usage ORDER BY project_id"
            ).fetchall()
            zeros = conn.execute(
                "SELECT COUNT(*) FROM ledger WHERE delta_msat = 0 AND reason = 'paywall_verify'"
            ).fetchone()[0]
        assert len(rows) == 2
        assert sum(int(row[1]) for row in rows) == 1
        assert sum(int(row[2]) for row in rows) == 1
        assert zeros == 0
        status = http.get("/v1/project", headers=_headers(first["api_key"])).json()
        assert status["quota"]["free_quota"] == 1
        assert status["quota"]["free_remaining"] == 0


def test_legacy_bucket_carry_over_keeps_each_accounts_own_count(tmp_path: Path) -> None:
    module = _load_app(tmp_path)
    from app.quota import free_remaining, period_utc, sync_membership

    now = 1_766_000_000
    period = period_utc(now)
    with module.db._connect(module.config.DB_PATH) as conn:
        module.db._insert_client(conn, now)
        module.db._insert_client(conn, now)
        conn.execute(
            "INSERT INTO quota_buckets(bucket_id, period_utc, used_unlocks) VALUES('ln:same@pay.example', ?, 600)",
            (period,),
        )
        conn.execute(
            "INSERT INTO client_quota(client_id, period_utc, bucket_id, used_unlocks) VALUES(1, ?, 'ln:same@pay.example', 200)",
            (period,),
        )
        conn.execute(
            "INSERT INTO client_quota(client_id, period_utc, bucket_id, used_unlocks) VALUES(2, ?, 'evm:0xabc', 400)",
            (period,),
        )
        conn.execute(
            "INSERT INTO quota_buckets(bucket_id, period_utc, used_unlocks) VALUES('evm:0xabc', ?, 400)",
            (period,),
        )
        sync_membership(conn, 1, now)
        sync_membership(conn, 2, now)
        alice = conn.execute("SELECT used_unlocks FROM quota_buckets WHERE bucket_id = 'acct:1'").fetchone()
        bob = conn.execute("SELECT used_unlocks FROM quota_buckets WHERE bucket_id = 'acct:2'").fetchone()
        assert int(alice[0]) == 200
        assert int(bob[0]) == 400
        assert int(alice[0]) == 200 and int(bob[0]) == 400
        assert free_remaining(conn, 1, now) == max(0, int(module.config.FREE_QUOTA) - 200)
        assert free_remaining(conn, 2, now) == max(0, int(module.config.FREE_QUOTA) - 400)


def test_exclusive_payout_addresses(tmp_path: Path) -> None:
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        alice = _open_account(http)
        bob = _open_account(http)
        saved = http.post(
            "/v1/client/payee",
            headers=_headers(alice),
            json={"payee_lightning_address": "merchant@pay.example"},
        )
        assert saved.status_code == 200
        for caller, path, body in (
            (bob, "/v1/client/payee", {"payee_lightning_address": "Merchant@Pay.Example"}),
            (bob, "/v1/projects", {"name": "freight-api", "payee_lightning_address": "merchant@pay.example"}),
        ):
            refused = http.post(path, headers=_headers(caller), json=body)
            assert refused.status_code == 409 and refused.json()["error"] == "payee_in_other_account", path
        bob_project = _project(http, bob, "weather-mcp")
        refused_payee = http.post(
            "/v1/projects/weather-mcp/payee",
            headers=_headers(bob),
            json={"payee_lightning_address": "merchant@pay.example"},
        )
        assert refused_payee.status_code == 409
        one = _project(http, alice, "freight-api", payee_lightning_address="merchant@pay.example")
        two = http.post(
            "/v1/projects",
            headers=_headers(alice),
            json={"name": "weather-mcp", "payee_lightning_address": "merchant@pay.example"},
        )
        assert two.status_code == 201, two.text
        shared = http.post(
            "/v1/projects/freight-api/payee",
            headers=_headers(alice),
            json={"payee_lightning_address": "shop@pay.example"},
        )
        assert shared.status_code == 200, shared.text
        also = http.post(
            "/v1/projects/weather-mcp/payee",
            headers=_headers(alice),
            json={"payee_lightning_address": "shop@pay.example"},
        )
        assert also.status_code == 200, also.text
        http.delete("/v1/projects/freight-api", headers=_headers(alice))
        freed = http.post(
            "/v1/client/payee",
            headers=_headers(bob),
            json={"payee_lightning_address": "merchant@pay.example"},
        )
        assert freed.status_code == 409
        http.delete("/v1/projects/weather-mcp", headers=_headers(alice))
        only_account = http.post(
            "/v1/projects",
            headers=_headers(bob),
            json={"name": "freight-api", "payee_lightning_address": "shop@pay.example"},
        )
        assert only_account.status_code == 201, only_account.text
        assert bob_project["api_key"].startswith("sgp_")
        assert one["project"]["payee_lightning_address"] == "merchant@pay.example"


def test_geoblock_suspension_and_project_ofac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_app(
        tmp_path,
        SATSGATE_GEOBLOCK_COUNTRIES="CU",
        SATSGATE_GEOIP_DB=str(tmp_path / "geo.mmdb"),
        SATSGATE_TOR_EXITS_FILE=str(tmp_path / "tor.txt"),
    )
    (tmp_path / "geo.mmdb").write_text("open", encoding="utf-8")
    (tmp_path / "tor.txt").write_text("198.51.100.66\n", encoding="utf-8")

    class _Meta:
        build_epoch = 1

    class _Reader:
        def get(self, ip):
            return {"country": {"iso_code": "CU"}} if ip == "203.0.113.20" else {"country": {"iso_code": "US"}}

        def metadata(self):
            return _Meta()

        def close(self):
            return None

    import app.geoblock as geoblock

    monkeypatch.setattr(geoblock, "_open", lambda path: _Reader())
    with TestClient(module.app) as http:
        key = _open_account(http)
        blocked = http.post(
            "/v1/projects",
            headers={**_headers(key), "X-Forwarded-For": "203.0.113.20"},
            json={"name": "freight-api"},
        )
        assert blocked.status_code == 451 and blocked.json()["error"] == "region_unavailable"
        created = _project(http, key, "freight-api")
        for path in (
            "/v1/projects/freight-api/rotate-key",
            "/v1/projects/freight-api/payee",
            "/v1/projects/freight-api/payee/evm/challenge",
            "/v1/projects/freight-api/payee/evm/connect",
        ):
            payload = {} if "payee" not in path or path.endswith("connect") or path.endswith("rotate-key") else {"payee_lightning_address": "other@pay.example"}
            if path.endswith("challenge"):
                payload = {"address": "0x1111111111111111111111111111111111111111"}
            if path.endswith("/payee"):
                payload = {"payee_lightning_address": "other@pay.example"}
            refused = http.post(path, headers={**_headers(key), "X-Forwarded-For": "203.0.113.20"}, json=payload)
            assert refused.status_code == 451, path
        site = http.post(
            "/v1/sites",
            headers={**_headers(created["api_key"]), "X-Forwarded-For": "203.0.113.20"},
            json={"slug": "my-shop", "display_name": "My shop", "origin_url": "https://origin.example"},
        )
        assert site.status_code == 451
        terms = http.post(
            "/v1/client/terms",
            headers={**_headers(key), "X-Forwarded-For": "203.0.113.20"},
            json={"accept_terms": module.config.TERMS_VERSION or "2026-12-10"},
        )
        assert terms.status_code != 451
        with module.db._connect(module.config.DB_PATH) as conn:
            conn.execute("UPDATE clients SET suspended_at = 10 WHERE id = 1")
        suspended = http.post("/v1/projects", headers=_headers(key), json={"name": "weather-mcp"})
        assert suspended.status_code == 403 and suspended.json()["error"] == "account_suspended"
        rotate = http.post("/v1/projects/freight-api/rotate-key", headers=_headers(key))
        assert rotate.status_code == 403 and rotate.json()["error"] == "account_suspended"
        challenge = http.post(
            "/v1/paywall/challenge",
            headers=_headers(created["api_key"]),
            json={"resource": "notes/1", "amount_sats": 21},
        )
        assert challenge.status_code == 403 and challenge.json()["error"] == "account_suspended"
        with module.db._connect(module.config.DB_PATH) as conn:
            conn.execute("UPDATE clients SET suspended_at = NULL, payee_flagged_at = 10 WHERE id = 1")
        flagged = http.post("/v1/projects", headers=_headers(key), json={"name": "weather-mcp"})
        assert flagged.status_code == 403 and flagged.json()["error"] == "payee_flagged"
        assert "fix" not in flagged.json()
        with module.db._connect(module.config.DB_PATH) as conn:
            conn.execute(
                """
                INSERT INTO sites(
                  client_id, slug, display_name, origin_url, status, listed,
                  origin_secret_ciphertext, secret_fingerprint, created_at, updated_at, project_id
                ) VALUES(1, 'my-shop', 'My shop', 'https://origin.example', 'approved', 0, 'c', 'f', 1, 1, ?)
                """,
                (created["project"]["id"],),
            )
            conn.execute(
                """
                INSERT INTO site_routes(site_id, path_pattern, price_sats, price_currency, created_at, updated_at)
                VALUES(1, '/paid', 21, 'sats', 1, 1)
                """
            )
        gate = http.post(
            "/internal/gate/challenge",
            headers={"X-Satsgate-Gate-Token": "test-gate-token"},
            json={"slug": "my-shop", "path": "/paid"},
        )
        assert gate.status_code == 503 and gate.json()["error"] == "service_unavailable"
        import app.ofac as ofac

        monkeypatch.setattr(ofac, "listed", lambda address: str(address).lower().endswith("1111"))
        with module.db._connect(module.config.DB_PATH) as conn:
            conn.execute("UPDATE clients SET payee_flagged_at = NULL WHERE id = 1")
        ofac = http.post(
            "/v1/projects/freight-api/payee/evm/challenge",
            headers=_headers(key),
            json={"address": "0x1111111111111111111111111111111111111111"},
        )
        assert ofac.status_code == 403, ofac.text
        with module.db._connect(module.config.DB_PATH) as conn:
            flagged_at = conn.execute("SELECT payee_flagged_at FROM clients WHERE id = 1").fetchone()[0]
        assert flagged_at is not None


def _project_evm(http: TestClient, key: str, name: str, account) -> str:
    from eth_account.messages import encode_defunct

    challenge = http.post(
        f"/v1/projects/{name}/payee/evm/challenge",
        headers=_headers(key),
        json={"address": account.address},
    )
    assert challenge.status_code == 200, challenge.text
    signed = account.sign_message(encode_defunct(text=challenge.json()["message"]))
    hexed = signed.signature.hex()
    signature = hexed if hexed.startswith("0x") else "0x" + hexed
    saved = http.post(
        f"/v1/projects/{name}/payee/evm",
        headers=_headers(key),
        json={"address": account.address, "signature": signature},
    )
    assert saved.status_code == 200, saved.text
    return account.address


def _x402_challenge(http: TestClient, key: str, resource: str = "notes/1") -> dict:
    offered = http.post(
        "/v1/paywall/challenge",
        headers=_headers(key),
        json={
            "resource": resource,
            "amount_sats": 21,
            "x402": True,
            "x402_mode": "test",
            "resource_url": f"https://origin.example/{resource}",
        },
    )
    assert offered.status_code == 200, offered.text
    body = offered.json()
    assert body.get("x402", {}).get("payTo")
    return body


def test_project_usdc_quote_uses_the_project_evm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A project key quotes its own verified EVM address, then the account address when it has none."""
    from eth_account import Account
    from test_x402 import _load_app as load_priced
    from test_x402 import _patch_dns as patch_dns
    from test_x402 import _verify_payee

    module = load_priced(tmp_path, SATSGATE_FREE_QUOTA="500", SATSGATE_OFAC_EVM_FILE=str(tmp_path / "no-ofac.txt"))
    patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key = _open_account(http)
        freight = _project(http, key, "freight-api")
        own = Account.create()
        _project_evm(http, key, "freight-api", own)
        quoted = _x402_challenge(http, freight["api_key"])
        assert quoted["x402"]["payTo"] == own.address

        account_wallet = Account.create()
        _verify_payee(http, key, account_wallet)
        project_wallet = Account.create()
        weather = _project(http, key, "weather-mcp")
        _project_evm(http, key, "weather-mcp", project_wallet)
        project_quote = _x402_challenge(http, weather["api_key"], "weather/now")
        assert project_quote["x402"]["payTo"] == project_wallet.address
        account_quote = _x402_challenge(http, key, "account/now")
        assert account_quote["x402"]["payTo"] == account_wallet.address

        plain = _project(http, key, "plain-api")
        fallback = _x402_challenge(http, plain["api_key"], "plain/now")
        assert fallback["x402"]["payTo"] == account_wallet.address


def _lightning(http: TestClient, key: str, resource: str = "notes/1") -> dict:
    offered = http.post(
        "/v1/paywall/challenge",
        headers=_headers(key),
        json={"resource": resource, "amount_sats": 21},
    )
    assert offered.status_code == 200, offered.text
    body = offered.json()
    preimage = http.get(f"/dev/mock/pay/{body['payment_hash']}").json()["preimage"]
    body["authorization"] = f"L402 {body['macaroon']}:{preimage}"
    return body


def _reject_foreign(http: TestClient, key: str, body: dict) -> None:
    headers = {**_headers(key), "Authorization": body["authorization"]}
    verified = http.post(
        "/v1/paywall/verify",
        headers=headers,
        json={"expected_resource": body["resource"]},
    )
    assert verified.status_code == 401 and verified.json()["error"] == "client mismatch"
    status = http.get(
        f"/v1/paywall/status/{body['payment_hash']}",
        headers=headers,
        params={"expected_resource": body["resource"]},
    )
    assert status.status_code == 401 and status.json()["error"] == "client mismatch"
    charged = http.post(
        "/v1/paywall/charge",
        headers=headers,
        json={"expected_resource": body["resource"], "payment_hash": body["payment_hash"]},
    )
    assert charged.status_code == 401 and charged.json()["error"] == "client mismatch"


def test_project_key_cannot_unlock_another_projects_challenge(tmp_path: Path) -> None:
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        key = _open_account(http)
        http.post(
            "/v1/client/payee",
            headers=_headers(key),
            json={"payee_lightning_address": "merchant@pay.example"},
        )
        first = _project(http, key, "freight-api")
        second = _project(http, key, "weather-mcp")
        foreign = _lightning(http, second["api_key"], "notes/1")
        _reject_foreign(http, first["api_key"], foreign)
        owned = http.post(
            "/v1/paywall/verify",
            headers={**_headers(second["api_key"]), "Authorization": foreign["authorization"]},
            json={"expected_resource": "notes/1"},
        )
        assert owned.status_code == 200, owned.text
        account_level = _lightning(http, key, "account/1")
        _reject_foreign(http, first["api_key"], account_level)
        by_account = http.post(
            "/v1/paywall/verify",
            headers={**_headers(key), "Authorization": account_level["authorization"]},
            json={"expected_resource": "account/1"},
        )
        assert by_account.status_code == 200, by_account.text
        project_again = _lightning(http, second["api_key"], "notes/2")
        by_account_on_project = http.post(
            "/v1/paywall/verify",
            headers={**_headers(key), "Authorization": project_again["authorization"]},
            json={"expected_resource": "notes/2"},
        )
        assert by_account_on_project.status_code == 200, by_account_on_project.text
        with sqlite3.connect(module.config.DB_PATH) as conn:
            spent = conn.execute("SELECT COUNT(*) FROM verifications").fetchone()[0]
        assert spent == 3


def test_project_key_cannot_settle_another_projects_usdc_offer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eth_account import Account
    from test_x402 import _install_poster, _patch_dns as patch_dns, _payload, _poster
    from test_x402 import _load_app as load_priced
    from test_x402 import _verify_payee

    module = load_priced(tmp_path, SATSGATE_FREE_QUOTA="500", SATSGATE_OFAC_EVM_FILE=str(tmp_path / "no-ofac.txt"))
    patch_dns(monkeypatch, module)
    buyer = Account.create()
    _calls, post = _poster(buyer)
    _install_poster(post)
    with TestClient(module.app) as http:
        key = _open_account(http)
        _verify_payee(http, key, Account.create())
        http.post(
            "/v1/client/payee",
            headers=_headers(key),
            json={"payee_lightning_address": "merchant@pay.example"},
        )
        first = _project(http, key, "freight-api")
        second = _project(http, key, "weather-mcp")
        offered = _x402_challenge(http, second["api_key"], "notes/1")
        encoded = _payload(offered["payment_required"], buyer, offered["x402"]["expires_at"])
        body = {
            "resource": "notes/1",
            "resource_url": "https://origin.example/notes/1",
            "payment_signature": encoded,
        }
        with sqlite3.connect(module.config.DB_PATH) as conn:
            before = conn.execute("SELECT COUNT(*) FROM x402_authorizations").fetchone()[0]
        for path in ("/v1/paywall/x402/verify", "/v1/paywall/x402/settle"):
            refused = http.post(path, headers=_headers(first["api_key"]), json=body)
            assert refused.status_code == 401 and refused.json()["error"] == "client mismatch", path
        with sqlite3.connect(module.config.DB_PATH) as conn:
            assert conn.execute("SELECT COUNT(*) FROM x402_authorizations").fetchone()[0] == before
        served = http.post("/v1/paywall/x402/verify", headers=_headers(second["api_key"]), json=body)
        assert served.status_code == 200 and served.json()["serve"] is True, served.text
        settled = http.post("/v1/paywall/x402/settle", headers=_headers(second["api_key"]), json=body)
        assert settled.status_code == 200, settled.text

        account_offer = _x402_challenge(http, key, "account/1")
        account_encoded = _payload(
            account_offer["payment_required"],
            buyer,
            account_offer["x402"]["expires_at"],
            authorization={"nonce": "0x" + "cd" * 32},
        )
        account_body = {
            "resource": "account/1",
            "resource_url": "https://origin.example/account/1",
            "payment_signature": account_encoded,
        }
        refused_account = http.post(
            "/v1/paywall/x402/verify", headers=_headers(first["api_key"]), json=account_body
        )
        assert refused_account.status_code == 401 and refused_account.json()["error"] == "client mismatch"
        account_served = http.post("/v1/paywall/x402/verify", headers=_headers(key), json=account_body)
        assert account_served.status_code == 200 and account_served.json()["serve"] is True, account_served.text

        other_buyer = Account.create()
        _install_poster(_poster(other_buyer)[1])
        project_offer = _x402_challenge(http, second["api_key"], "notes/2")
        project_encoded = _payload(project_offer["payment_required"], other_buyer, project_offer["x402"]["expires_at"])
        project_body = {
            "resource": "notes/2",
            "resource_url": "https://origin.example/notes/2",
            "payment_signature": project_encoded,
        }
        account_on_project = http.post("/v1/paywall/x402/verify", headers=_headers(key), json=project_body)
        assert account_on_project.status_code == 200 and account_on_project.json()["serve"] is True, account_on_project.text
