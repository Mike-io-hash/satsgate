"""Core 0.23.0: machines, installations, per-installation config, and link codes."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

import sys

from fastapi.testclient import TestClient
from test_region_block import CU, US, _app as _geo_app, _seller_refused
from test_x402 import _load_app

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "core-0.22.2.sql"
OLD_ACCOUNT = "sg_olb5_m5Ipu-zBd6tQh9wyjaAohyE1bxdqeDBCR0Q_lE"
OLD_PROJECT = "sgp_kJc1ufR5YmufJdF5BI0HPFflQMyNsyu4kRFg3Af5Puw"
OLD_RESTRICTED = "sgr_Ac-65C-gH0zd2gUr3MeiuTw8U7k1fb1sVwzmMR3qdhY"
CONFIG = {
    "schema": 1,
    "mode": "proxy",
    "kind": "api",
    "service_url": "http://127.0.0.1:8001",
    "usdc": "off",
    "routes": [{"path": "/rates", "price_sats": 20}],
    "default_price_sats": 20,
    "detection": "ok",
}
NEW_TABLES = (
    "machines",
    "installations",
    "installation_configs",
    "installation_config_changes",
    "machine_link_codes",
    "machine_link_reviews",
)
FORBIDDEN_IMPORTS = {"httpx", "requests", "urllib.request", "socket", "app.ssrf", "app.origin_check"}


def _headers(key: str) -> dict:
    return {"X-Api-Key": key}


def _account(http: TestClient) -> str:
    created = http.post("/v1/accounts", json={})
    assert created.status_code == 201, created.text
    return created.json()["api_key"]


def _project(http: TestClient, key: str, name: str = "freight-api") -> dict:
    created = http.post("/v1/projects", headers=_headers(key), json={"name": name})
    assert created.status_code == 201, created.text
    return created.json()


def _register(http: TestClient, key: str, ref: str = "nb-7f3a9c2e1b0d4e6f", name: str = "notebook", **extra):
    body = {"machine_ref": ref, "name": name, **extra}
    return http.post("/v1/machines/register", headers=_headers(key), json=body)


def _poll_token() -> tuple[str, str]:
    token = os.urandom(32).hex()
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return token, digest


def _config(**overrides) -> dict:
    document = json.loads(json.dumps(CONFIG))
    document.update(overrides)
    return document


def test_migration_from_previous_core_keeps_rows_and_keys(tmp_path):
    db_path = tmp_path / "satsgate_test.sqlite3"
    restored = sqlite3.connect(db_path)
    restored.executescript(FIXTURE.read_text(encoding="utf-8"))
    restored.close()
    before = sqlite3.connect(db_path)
    client_hash = before.execute("SELECT api_key_hash FROM clients WHERE id = 1").fetchone()[0]
    key_count = before.execute("SELECT COUNT(*) FROM api_keys").fetchone()[0]
    before.close()
    module = _load_app(tmp_path)
    module.db.init_db(str(db_path))
    module.db.init_db(str(db_path))
    after = sqlite3.connect(db_path)
    after.row_factory = sqlite3.Row
    assert after.execute("SELECT api_key_hash FROM clients WHERE id = 1").fetchone()[0] == client_hash
    assert after.execute("SELECT COUNT(*) FROM api_keys").fetchone()[0] == key_count
    cols = {row["name"] for row in after.execute("PRAGMA table_info(api_keys)")}
    assert "machine_id" in cols and "installation_id" in cols
    for table in NEW_TABLES:
        assert after.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    after.close()
    with TestClient(module.app) as http:
        assert http.get("/v1/client", headers=_headers(OLD_ACCOUNT)).status_code == 200
        assert http.get("/v1/project", headers=_headers(OLD_PROJECT)).status_code == 200
        assert http.get("/v1/balance", headers=_headers(OLD_RESTRICTED)).status_code == 200


def test_machine_keys_register_link_remove_and_rotate(tmp_path):
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        key = _account(http)
        created = _register(http, key)
        assert created.status_code == 201, created.text
        machine_key = created.json()["machine_key"]
        assert machine_key.startswith("sgm_")
        machine_id = created.json()["machine"]["id"]
        assert http.get("/v1/client", headers=_headers(machine_key)).status_code == 200
        token, digest = _poll_token()
        link = http.post("/v1/machine-links", json={"poll_token_hash": digest, "suggested_name": "srv-fletes"})
        assert link.status_code == 201, link.text
        code = link.json()["code"]
        assert http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": code}).status_code == 200
        approved = http.post("/v1/machine-links/approve", headers=_headers(key), json={"code": code, "name": "srv-fletes"})
        assert approved.status_code == 200, approved.text
        assert "machine_key" not in approved.json()
        polled = http.post("/v1/machine-links/poll", json={"code": code, "poll_token": token})
        assert polled.status_code == 200, polled.text
        linked_key = polled.json()["machine_key"]
        assert linked_key.startswith("sgm_")
        rotated = http.post("/v1/machines/self/rotate-key", headers=_headers(machine_key))
        assert rotated.status_code == 200, rotated.text
        assert http.get("/v1/client", headers=_headers(machine_key)).status_code == 401
        new_key = rotated.json()["machine_key"]
        assert http.get("/v1/client", headers=_headers(new_key)).status_code == 200
        assert http.get("/v1/client", headers=_headers(linked_key)).status_code == 200
        removed = http.delete(f"/v1/machines/{machine_id}", headers=_headers(key))
        assert removed.status_code == 200 and removed.json()["removed"] is True
        assert http.get("/v1/client", headers=_headers(new_key)).status_code == 401
        assert http.get("/v1/client", headers=_headers(linked_key)).status_code == 200


def test_machine_key_matches_account_routes_except_account_rotate(tmp_path):
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        key = _account(http)
        _project(http, key)
        machine_key = _register(http, key).json()["machine_key"]
        restricted = http.post(
            "/v1/api-keys",
            headers=_headers(key),
            json={"label": "reader", "scope": "paywall"},
        ).json()["api_key"]
        routes = [
            ("GET", "/v1/balance", None),
            ("GET", "/v1/client", None),
            ("GET", "/v1/ledger", None),
            ("GET", "/v1/usage/summary", None),
            ("GET", "/v1/projects", None),
            ("GET", "/v1/projects/freight-api", None),
            ("GET", "/v1/api-keys", None),
            ("GET", "/v1/sites/mine", None),
            ("GET", "/v1/client/webhook", None),
        ]
        for method, path, body in routes:
            account = http.request(method, path, headers=_headers(key), json=body)
            machine = http.request(method, path, headers=_headers(machine_key), json=body)
            assert machine.status_code == account.status_code, (path, machine.text, account.text)
        rotate = http.post("/v1/client/api-key/rotate", headers=_headers(machine_key))
        assert rotate.status_code == 403
        assert rotate.json()["error"] == "insufficient_scope"
        assert rotate.json()["detail"] == (
            "This machine API key can manage this account from this machine. "
            "To rotate only this machine's key, call POST /v1/machines/self/rotate-key."
        )
        listed = http.post("/v1/projects/freight-api/rotate-key", headers=_headers(key)).json()["api_key"]
        assert http.get("/v1/balance", headers=_headers(listed)).status_code == 403
        assert http.get("/v1/balance", headers=_headers(restricted)).status_code == 200
        assert http.get("/v1/projects", headers=_headers(listed)).status_code == 403
        assert http.get("/v1/machines", headers=_headers(listed)).status_code == 403
        assert http.get("/v1/machines", headers=_headers(restricted)).status_code == 403
        keys = http.get("/v1/api-keys", headers=_headers(key)).json()["keys"]
        assert all(item["scope"] != "machine" for item in keys)


def test_topup_with_machine_key_attaches_to_the_account(tmp_path):
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        key = _account(http)
        machine_key = _register(http, key).json()["machine_key"]
        invoice = http.post("/v1/topup/lightning", headers=_headers(machine_key), json={"sats": 1000})
        assert invoice.status_code == 402, invoice.text
        payment_hash = invoice.json()["payment_hash"]
        with module.db._connect(module.config.DB_PATH) as conn:
            row = conn.execute("SELECT client_id FROM topups WHERE payment_hash = ?", (payment_hash,)).fetchone()
        client_id = http.get("/v1/client", headers=_headers(key)).json()["client_id"]
        assert row is not None and int(row["client_id"]) == int(client_id)


def test_register_is_idempotent_and_never_overwrites_or_merges(tmp_path):
    module = _load_app(tmp_path, SATSGATE_MACHINES_MAX_PER_ACCOUNT="2")
    with TestClient(module.app) as http:
        key = _account(http)
        other = _account(http)
        _project(http, key)
        first = _register(
            http,
            key,
            installations=[{"project": "freight-api", "config": _config()}, {"project": "missing-api", "config": _config()}],
        )
        assert first.status_code == 201, first.text
        body = first.json()
        assert body["created"] is True
        assert body["skipped"] == [{"project": "missing-api", "reason": "project_not_found"}]
        installation_id = body["installations"][0]["id"]
        changed = dict(CONFIG)
        changed["routes"] = [{"path": "/rates", "price_sats": 99}]
        again = _register(http, key, installations=[{"project": "freight-api", "config": changed}])
        assert again.status_code == 200 and again.json()["created"] is False
        assert "machine_key" not in again.json()
        stored = http.get(f"/v1/installations/{installation_id}/config", headers=_headers(key)).json()
        assert stored["config"]["routes"][0]["price_sats"] == 20
        other_reg = _register(http, other, ref="ot-7f3a9c2e1b0d4e6f", name="other-box")
        assert other_reg.status_code == 201
        listed = http.get("/v1/machines", headers=_headers(key)).json()["machines"]
        assert len(listed) == 1
        second = _register(http, key, ref="sv-7f3a9c2e1b0d4e6f", name="srv-fletes")
        assert second.status_code == 201
        capped = _register(http, key, ref="xx-7f3a9c2e1b0d4e6f", name="third")
        assert capped.status_code == 409 and capped.json()["error"] == "machine_limit"


def test_installations_two_machines_legacy_rotate_delete_self_and_attach(tmp_path):
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        key = _account(http)
        project = _project(http, key)
        legacy = project["api_key"]
        one = _register(http, key).json()
        two = _register(http, key, ref="sv-7f3a9c2e1b0d4e6f", name="srv-fletes").json()
        missing = http.post("/v1/installations", headers=_headers(key), json={"project": "freight-api"})
        assert missing.status_code == 400 and missing.json()["error"] == "machine_required"
        first = http.post(
            "/v1/installations",
            headers=_headers(one["machine_key"]),
            json={"project": "freight-api"},
        )
        assert first.status_code == 201, first.text
        second = http.post(
            "/v1/installations",
            headers=_headers(two["machine_key"]),
            json={"project": "freight-api"},
        )
        assert second.status_code == 201, second.text
        key_a = first.json()["installation_key"]
        key_b = second.json()["installation_key"]
        assert key_a != key_b
        assert http.get("/v1/project", headers=_headers(key_a)).status_code == 200
        assert http.get("/v1/project", headers=_headers(key_b)).status_code == 200
        rotated = http.post("/v1/projects/freight-api/rotate-key", headers=_headers(key))
        assert rotated.status_code == 200
        assert rotated.json()["kept_installation_keys"] == 2
        assert http.get("/v1/project", headers=_headers(legacy)).status_code == 401
        assert http.get("/v1/project", headers=_headers(key_a)).status_code == 200
        assert http.get("/v1/project", headers=_headers(key_b)).status_code == 200
        self_view = http.get("/v1/installation", headers=_headers(key_a))
        assert self_view.status_code == 200
        assert self_view.json()["machine"]["name"] == "notebook"
        assert self_view.json()["machine_removed"] is False
        blocked = http.post(
            "/v1/installations/self/attach",
            headers=_headers(key_a),
            json={"machine_id": two["machine"]["id"]},
        )
        assert blocked.status_code == 409
        http.delete(f"/v1/machines/{one['machine']['id']}", headers=_headers(key))
        assert http.get("/v1/project", headers=_headers(key_a)).status_code == 200
        clash = http.post(
            "/v1/installations/self/attach",
            headers=_headers(key_a),
            json={"machine_id": two["machine"]["id"]},
        )
        assert clash.status_code == 409 and clash.json()["error"] == "installation_exists"
        three = _register(http, key, ref="lp-7f3a9c2e1b0d4e6f", name="laptop").json()
        attached = http.post(
            "/v1/installations/self/attach",
            headers=_headers(key_a),
            json={"machine_id": three["machine"]["id"]},
        )
        assert attached.status_code == 200, attached.text
        deleted = http.delete("/v1/projects/freight-api", headers=_headers(key))
        assert deleted.status_code == 200
        assert http.get("/v1/project", headers=_headers(key_a)).status_code == 401
        assert http.get("/v1/project", headers=_headers(key_b)).status_code == 401


def test_config_validation_revisions_history_and_redetect(tmp_path):
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        key = _account(http)
        _project(http, key)
        machine = _register(http, key).json()
        created = http.post(
            "/v1/installations",
            headers=_headers(machine["machine_key"]),
            json={"project": "freight-api", "copy_config": False},
        ).json()
        installation_id = created["installation"]["id"]
        inst_key = created["installation_key"]
        empty = http.get(f"/v1/installations/{installation_id}/config", headers=_headers(inst_key)).json()
        assert empty["revision"] == 0 and empty["config"] is None
        bad = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(inst_key),
            json={"config": {**CONFIG, "extra": 1}},
        )
        assert bad.status_code == 400 and bad.json()["error"] == "invalid_config"
        assert "extra" in bad.json()["detail"]
        huge = _config(routes=[{"path": "/" + ("a" * 180), "price_sats": 1} for _ in range(500)])
        # 500 routes of long paths still need to exceed 64 KiB; pad service_url if needed.
        saved = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(inst_key),
            json={"config": CONFIG, "summary": "20 sats on /rates"},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["revision"] == 1
        same = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(inst_key),
            json={"config": CONFIG},
        )
        assert same.json()["unchanged"] is True and same.json()["revision"] == 1
        newer = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(machine["machine_key"]),
            json={"config": _config(default_price_sats=21), "base_revision": 1},
        )
        assert newer.json()["revision"] == 2
        stale = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(key),
            json={"config": _config(default_price_sats=22), "base_revision": 1},
        )
        assert stale.json()["overwrote_newer"] is True and stale.json()["revision"] == 3
        unchanged = http.get(
            f"/v1/installations/{installation_id}/config?since_revision=3",
            headers=_headers(inst_key),
        ).json()
        assert unchanged["ok"] is True
        assert unchanged["changed"] is False
        assert unchanged["revision"] == 3
        assert unchanged["redetect_requested_at"] is None
        read = http.get(
            f"/v1/installations/{installation_id}/config?applied_revision=3&redetect_done=1",
            headers=_headers(inst_key),
        ).json()
        assert read["changed"] is True
        assert read["updated_by_machine_name"] is None
        asked = http.post(f"/v1/installations/{installation_id}/redetect", headers=_headers(key))
        assert asked.status_code == 200
        seen = http.get(f"/v1/installations/{installation_id}/config", headers=_headers(inst_key)).json()
        assert seen["redetect_requested_at"] is not None
        cleared = http.get(
            f"/v1/installations/{installation_id}/config?applied_revision=3&redetect_done=1",
            headers=_headers(inst_key),
        ).json()
        assert cleared["redetect_requested_at"] is None
        for index in range(55):
            http.put(
                f"/v1/installations/{installation_id}/config",
                headers=_headers(machine["machine_key"]),
                json={"config": _config(default_price_sats=index), "summary": f"{index} sats"},
            )
        history = http.get(f"/v1/installations/{installation_id}/changes", headers=_headers(key)).json()["changes"]
        assert len(history) == 50
        writer = http.get(f"/v1/installations/{installation_id}/config", headers=_headers(key)).json()
        assert writer["updated_by_machine_name"] == "notebook"
        too_big = _config()
        too_big["routes"] = [{"path": f"/r{i}-" + ("x" * 180), "price_sats": 1} for i in range(400)]
        over = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(key),
            json={"config": too_big},
        )
        assert over.status_code == 400 and over.json()["error"] == "invalid_config"
        del huge


def test_link_codes_format_expiry_delivery_limits_and_secret(tmp_path, monkeypatch):
    module = _load_app(tmp_path, SATSGATE_MACHINE_LINK_TTL_SECONDS="60")
    with TestClient(module.app) as http:
        key = _account(http)
        token, digest = _poll_token()
        created = http.post("/v1/machine-links", json={"poll_token_hash": digest, "suggested_name": "notebook"})
        assert created.status_code == 201, created.text
        body = created.json()
        code = body["code"]
        assert len(code) == 7 and code[3] == "-"
        alphabet = set("23456789ABCDEFGHJKMNPQRSTVWXYZ")
        assert set(code.replace("-", "")) <= alphabet
        assert body["approve_at"] == (
            "On a machine that already has your account, open the Satsgate Dashboard and choose m) machines, then a) approve."
        )
        assert "sg_" not in created.text
        compact = code.replace("-", "").lower()
        pending = http.post("/v1/machine-links/poll", json={"code": compact, "poll_token": token})
        assert pending.json()["status"] == "pending"
        preview = http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": f" {code.lower()} "})
        assert preview.status_code == 200, preview.text
        approved = http.post("/v1/machine-links/approve", headers=_headers(key), json={"code": code})
        assert approved.status_code == 200
        assert "sg_" not in approved.text and "sgm_" not in approved.text
        first = http.post("/v1/machine-links/poll", json={"code": code, "poll_token": token})
        assert first.json()["status"] == "approved" and first.json()["machine_key"].startswith("sgm_")
        again = http.post("/v1/machine-links/poll", json={"code": code, "poll_token": token})
        assert again.json()["machine_key"] == first.json()["machine_key"]
        with module.db._connect(module.config.DB_PATH) as conn:
            conn.execute(
                "UPDATE machine_link_codes SET delivered_at = ? WHERE status = 'approved'",
                (int(time.time()) - 301,),
            )
        done = http.post("/v1/machine-links/poll", json={"code": code, "poll_token": token})
        assert done.json() == {"ok": True, "status": "delivered"}
        token2, digest2 = _poll_token()
        code2 = http.post("/v1/machine-links", json={"poll_token_hash": digest2}).json()["code"]
        for _ in range(5):
            bad = http.post("/v1/machine-links/poll", json={"code": code2, "poll_token": "wrong-token"})
            assert bad.status_code == 401 and bad.json()["error"] == "link_poll_unauthorized"
            assert "pending" not in bad.text
        cancelled = http.post("/v1/machine-links/poll", json={"code": code2, "poll_token": token2})
        assert cancelled.json()["status"] == "cancelled"
        token3, digest3 = _poll_token()
        code3 = http.post("/v1/machine-links", json={"poll_token_hash": digest3}).json()["code"]
        with module.db._connect(module.config.DB_PATH) as conn:
            conn.execute(
                "UPDATE machine_link_codes SET expires_at = 1 WHERE code_hash = ?",
                (hashlib.sha256(code3.replace("-", "").encode("ascii")).hexdigest(),),
            )
        expired = http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": code3})
        assert expired.status_code == 410
        assert expired.json()["detail"] == "That code expired. Run init again on that machine to get a new one."
        missing = http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": "K7P-4QD"})
        assert missing.status_code == 404
        assert missing.json()["detail"] == "No machine is waiting with that code. Check the code shown on the new machine."
        token4, digest4 = _poll_token()
        code4 = http.post("/v1/machine-links", json={"poll_token_hash": digest4}).json()["code"]
        denied_early = http.post("/v1/machine-links/deny", headers=_headers(key), json={"code": code4})
        assert denied_early.status_code == 404
        http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": code4})
        denied = http.post("/v1/machine-links/deny", headers=_headers(key), json={"code": code4})
        assert denied.status_code == 200
        assert http.post("/v1/machine-links/poll", json={"code": code4, "poll_token": token4}).json()["status"] == "cancelled"
        routes = sys.modules["app.machine_routes"]
        routes.reset_limiters()
        for _ in range(5):
            fail = http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": "ZZZ-ZZZ"})
            assert fail.status_code == 404
        limited = http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": "ZZZ-ZZZ"})
        assert limited.status_code == 429 and limited.json()["error"] == "link_attempts_limited"
        assert "retry_after_seconds" in limited.json()
        routes.reset_limiters()
        other = _account(http)
        for index in range(5):
            fail = http.post(
                "/v1/machine-links/preview",
                headers={**_headers(other), "X-Forwarded-For": "203.0.113.10"},
                json={"code": "ZZZ-ZZZ"},
            )
            assert fail.status_code == 404, fail.text
        ip_limited = http.post(
            "/v1/machine-links/preview",
            headers={**_headers(key), "X-Forwarded-For": "203.0.113.10"},
            json={"code": "ZZZ-ZZZ"},
        )
        assert ip_limited.status_code == 429
        routes.reset_limiters()
        for index in range(300):
            routes.FAIL_GLOBAL.add("g")
        global_limited = http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": "ZZZ-ZZZ"})
        assert global_limited.status_code == 429
        routes.reset_limiters()
        with module.db._connect(module.config.DB_PATH) as conn:
            conn.execute(
                """
                INSERT INTO machine_link_codes(
                  code_hash, poll_token_hash, created_at, expires_at, status, delivered_at, code_display
                ) VALUES('oldhash', 'oldpoll', 1, 1, 'delivered', 1, 'AAA-AAA')
                """
            )
        token5, digest5 = _poll_token()
        http.post("/v1/machine-links", json={"poll_token_hash": digest5})
        with module.db._connect(module.config.DB_PATH) as conn:
            left = conn.execute("SELECT COUNT(*) FROM machine_link_codes WHERE code_hash = 'oldhash'").fetchone()[0]
        assert left == 0
    secretless = tmp_path / "nosecret"
    secretless.mkdir()
    bare = _load_app(secretless, SATSGATE_SITE_SECRET_KEY="")
    with TestClient(bare.app) as http:
        key = _account(http)
        token, digest = _poll_token()
        code = http.post("/v1/machine-links", json={"poll_token_hash": digest}).json()["code"]
        http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": code})
        refused = http.post("/v1/machine-links/approve", headers=_headers(key), json={"code": code})
        assert refused.status_code == 503 and refused.json()["error"] == "machine_links_unavailable"


def test_geoblock_and_standing_on_new_creation(tmp_path, monkeypatch):
    module = _geo_app(tmp_path, monkeypatch)
    with TestClient(module.app) as http:
        created = http.post("/v1/accounts", json={}, headers={"X-Forwarded-For": US})
        key = created.json()["api_key"]
        _seller_refused(
            http.post(
                "/v1/machines/register",
                headers={**_headers(key), "X-Forwarded-For": CU},
                json={"machine_ref": "nb-7f3a9c2e1b0d4e6f", "name": "notebook"},
            )
        )
        _seller_refused(http.post("/v1/machine-links", headers={"X-Forwarded-For": CU}, json={"poll_token_hash": "ab" * 32}))
        machine = http.post(
            "/v1/machines/register",
            headers={**_headers(key), "X-Forwarded-For": US},
            json={"machine_ref": "nb-7f3a9c2e1b0d4e6f", "name": "notebook"},
        ).json()
        _seller_refused(
            http.post(
                f"/v1/machines/{machine['machine']['id']}/rotate-key",
                headers={**_headers(key), "X-Forwarded-For": CU},
            )
        )
        http.post("/v1/projects", headers={**_headers(key), "X-Forwarded-For": US}, json={"name": "freight-api"})
        _seller_refused(
            http.post(
                "/v1/installations",
                headers={**_headers(key), "X-Forwarded-For": CU},
                json={"project": "freight-api", "machine_id": machine["machine"]["id"]},
            )
        )
        listed = http.get("/v1/machines", headers={**_headers(key), "X-Forwarded-For": CU})
        assert listed.status_code == 200
        with module.db._connect(module.config.DB_PATH) as conn:
            conn.execute("UPDATE clients SET suspended_at = 10 WHERE id = 1")
        suspended = http.post(
            "/v1/machines/register",
            headers={**_headers(key), "X-Forwarded-For": US},
            json={"machine_ref": "sv-7f3a9c2e1b0d4e6f", "name": "srv-fletes"},
        )
        assert suspended.status_code == 403 and suspended.json()["error"] == "account_suspended"
        with module.db._connect(module.config.DB_PATH) as conn:
            conn.execute("UPDATE clients SET suspended_at = NULL, payee_flagged_at = 10 WHERE id = 1")
        flagged = http.post(
            "/v1/installations",
            headers={**_headers(key), "X-Forwarded-For": US},
            json={"project": "freight-api", "machine_id": machine["machine"]["id"]},
        )
        assert flagged.status_code == 403 and flagged.json()["error"] == "payee_flagged"


def test_security_emails_for_link_remove_and_rotate(tmp_path):
    module = _load_app(tmp_path, SATSGATE_RESEND_API_KEY="re_test_key_value_not_a_secret", SATSGATE_EMAIL_ENABLED="0")
    with TestClient(module.app) as http:
        key = _account(http)
        saved = http.put("/v1/client/alert-email", headers=_headers(key), json={"email": "seller@proton.me"})
        assert saved.status_code == 200, saved.text
        with sqlite3.connect(module.config.DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            token = json.loads(conn.execute("SELECT params_json FROM email_outbox ORDER BY id DESC").fetchone()[0])["token"]
        confirmed = http.post("/v1/connect/alert-email/confirm", headers={"X-Email-Token": token})
        assert confirmed.status_code == 200, confirmed.text
        machine = _register(http, key).json()
        poll, digest = _poll_token()
        code = http.post("/v1/machine-links", json={"poll_token_hash": digest, "suggested_name": "srv-fletes"}).json()["code"]
        http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": code})
        http.post("/v1/machine-links/approve", headers=_headers(key), json={"code": code})
        http.post("/v1/machines/self/rotate-key", headers=_headers(machine["machine_key"]))
        http.delete(f"/v1/machines/{machine['machine']['id']}", headers=_headers(key))
        with sqlite3.connect(module.config.DB_PATH) as conn:
            kinds = [row[0] for row in conn.execute("SELECT kind FROM email_outbox ORDER BY id")]
        assert "machine_linked" in kinds
        assert "machine_key_rotated" in kinds
        assert "machine_removed" in kinds


def test_closed_network_tables_and_modules_never_dial_a_machine(tmp_path):
    module = _load_app(tmp_path)
    with module.db._connect(module.config.DB_PATH) as conn:
        for table in NEW_TABLES:
            cols = [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]
            assert cols, table
            assert not any("ip" in name.lower() and name != "pending_key_ciphertext" for name in cols), (table, cols)
    for rel in ("app/machine_routes.py", "app/db_machines.py"):
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"), filename=rel)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        assert not (imported & FORBIDDEN_IMPORTS), (rel, imported)
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "urlopen" not in text
        assert "httpx" not in text and "requests." not in text
        if "service_url" in text:
            assert "urlsplit" in text
            for needle in ("urlopen", "httpx.", "requests.get", "requests.post"):
                assert needle not in text
    with TestClient(module.app) as http:
        key = _account(http)
        _project(http, key)
        machine = _register(http, key).json()
        created = http.post(
            "/v1/installations",
            headers=_headers(machine["machine_key"]),
            json={"project": "freight-api"},
        ).json()
        token, digest = _poll_token()
        code = http.post("/v1/machine-links", json={"poll_token_hash": digest}).json()["code"]
        http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": code})
        http.post("/v1/machine-links/approve", headers=_headers(key), json={"code": code, "name": "srv-fletes"})
        polled = http.post("/v1/machine-links/poll", json={"code": code, "poll_token": token})
        assert polled.json()["status"] == "approved"
        read = http.get(
            f"/v1/installations/{created['installation']['id']}/config",
            headers=_headers(created["installation_key"]),
        )
        assert read.status_code == 200
        asked = http.post(
            f"/v1/installations/{created['installation']['id']}/redetect",
            headers=_headers(key),
        )
        assert asked.status_code == 200


def test_two_accounts_preview_the_same_code_independently(tmp_path):
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        first = _account(http)
        second = _account(http)
        token, digest = _poll_token()
        code = http.post("/v1/machine-links", json={"poll_token_hash": digest, "suggested_name": "notebook"}).json()["code"]
        other_token, other_digest = _poll_token()
        other_code = http.post("/v1/machine-links", json={"poll_token_hash": other_digest}).json()["code"]
        assert http.post("/v1/machine-links/preview", headers=_headers(first), json={"code": code}).status_code == 200
        assert http.post("/v1/machine-links/preview", headers=_headers(second), json={"code": code}).status_code == 200
        http.post("/v1/machine-links/preview", headers=_headers(first), json={"code": other_code})
        one = http.get("/v1/machines", headers=_headers(first)).json()["pending_links"]
        two = http.get("/v1/machines", headers=_headers(second)).json()["pending_links"]
        assert {item["code"] for item in one} == {code, other_code}
        assert {item["code"] for item in two} == {code}
        del token, other_token


def _db_dump(db_path: str) -> str:
    conn = sqlite3.connect(db_path)
    try:
        return "\n".join(conn.iterdump())
    finally:
        conn.close()


def test_link_code_is_not_stored_in_clear(tmp_path):
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        key = _account(http)
        token, digest = _poll_token()
        created = http.post("/v1/machine-links", json={"poll_token_hash": digest, "suggested_name": "notebook"})
        code = created.json()["code"]
        assert http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": code}).status_code == 200
        listed = http.get("/v1/machines", headers=_headers(key)).json()["pending_links"]
        assert listed[0]["code"] == code
        dump = _db_dump(module.config.DB_PATH)
        assert code not in dump
        assert code.replace("-", "") not in dump
        with module.db._connect(module.config.DB_PATH) as conn:
            stored = conn.execute("SELECT code_display, code_hash FROM machine_link_codes").fetchone()
        assert stored["code_display"]
        assert stored["code_display"] != code
        http.post("/v1/machine-links/approve", headers=_headers(key), json={"code": code, "name": "notebook"})
        with module.db._connect(module.config.DB_PATH) as conn:
            after = conn.execute("SELECT code_display, status FROM machine_link_codes").fetchone()
        assert after["status"] == "approved"
        assert after["code_display"] is None
        del token


def test_cleanup_removes_unpolled_pending_and_uncollected_approved(tmp_path):
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        key = _account(http)
        old = int(time.time()) - 2 * 24 * 3600
        with module.db._connect(module.config.DB_PATH) as conn:
            conn.execute(
                """
                INSERT INTO machine_link_codes(
                  code_hash, poll_token_hash, created_at, expires_at, status, code_display
                ) VALUES('pendinghash', 'pendingpoll', ?, ?, 'pending', 'cipher')
                """,
                (old, old + 10),
            )
            pending_id = conn.execute("SELECT id FROM machine_link_codes WHERE code_hash = 'pendinghash'").fetchone()[0]
            conn.execute(
                "INSERT INTO machine_link_reviews(link_id, client_id, reviewed_at) VALUES(?, 1, ?)",
                (pending_id, old),
            )
            conn.execute(
                """
                INSERT INTO machine_link_codes(
                  code_hash, poll_token_hash, created_at, expires_at, status, approved_at, pending_key_ciphertext
                ) VALUES('approvedhash', 'approvedpoll', ?, ?, 'approved', ?, 'secret-cipher')
                """,
                (old, old + 10, old),
            )
        token, digest = _poll_token()
        created = http.post("/v1/machine-links", json={"poll_token_hash": digest})
        assert created.status_code == 201, created.text
        with module.db._connect(module.config.DB_PATH) as conn:
            left_pending = conn.execute(
                "SELECT COUNT(*) FROM machine_link_codes WHERE code_hash = 'pendinghash'"
            ).fetchone()[0]
            left_approved = conn.execute(
                "SELECT COUNT(*) FROM machine_link_codes WHERE code_hash = 'approvedhash'"
            ).fetchone()[0]
            reviews = conn.execute(
                "SELECT COUNT(*) FROM machine_link_reviews WHERE link_id = ?",
                (pending_id,),
            ).fetchone()[0]
        assert left_pending == 0
        assert left_approved == 0
        assert reviews == 0
        del key, token


def test_link_code_hash_collision_generates_another_code(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    machines = module.db_machines if hasattr(module, "db_machines") else __import__("app.db_machines", fromlist=["*"])
    import sys

    db_machines = sys.modules["app.db_machines"]
    colliding = "K7P4QD"
    digest = hashlib.sha256(colliding.encode("ascii")).hexdigest()
    with module.db._connect(module.config.DB_PATH) as conn:
        conn.execute(
            """
            INSERT INTO machine_link_codes(
              code_hash, poll_token_hash, created_at, expires_at, status
            ) VALUES(?, 'oldpoll', 1, 1, 'delivered')
            """,
            (digest,),
        )
    calls = {"n": 0}
    real = db_machines._new_link_code

    def fake(conn):
        calls["n"] += 1
        if calls["n"] == 1:
            return colliding, digest
        return real(conn)

    monkeypatch.setattr(db_machines, "_new_link_code", fake)
    with TestClient(module.app) as http:
        token, poll_digest = _poll_token()
        created = http.post("/v1/machine-links", json={"poll_token_hash": poll_digest})
        assert created.status_code == 201, created.text
        assert created.json()["code"] != "K7P-4QD"
        del token, machines


def test_failed_attempt_limits_ignore_non_guessing_errors(tmp_path):
    module = _load_app(tmp_path, SATSGATE_MACHINES_MAX_PER_ACCOUNT="1")
    routes = sys.modules["app.machine_routes"]
    routes.reset_limiters()
    with TestClient(module.app) as http:
        key = _account(http)
        _register(http, key)
        token, digest = _poll_token()
        code = http.post("/v1/machine-links", json={"poll_token_hash": digest}).json()["code"]
        http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": code})
        for _ in range(5):
            bad_name = http.post(
                "/v1/machine-links/approve",
                headers=_headers(key),
                json={"code": code, "name": "???"},
            )
            assert bad_name.status_code == 400 and bad_name.json()["error"] == "invalid_machine_name"
        still = http.post("/v1/machine-links/approve", headers=_headers(key), json={"code": code, "name": "notebook"})
        assert still.status_code == 409 and still.json()["error"] == "machine_limit"
        again = http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": code})
        assert again.status_code == 200, again.text
        del token


def test_deny_does_not_claim_cancelled_when_nothing_changed(tmp_path):
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        key = _account(http)
        token, digest = _poll_token()
        code = http.post("/v1/machine-links", json={"poll_token_hash": digest}).json()["code"]
        http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": code})
        http.post("/v1/machine-links/approve", headers=_headers(key), json={"code": code, "name": "notebook"})
        denied = http.post("/v1/machine-links/deny", headers=_headers(key), json={"code": code})
        assert denied.status_code == 404
        assert denied.json()["detail"] == "No machine is waiting with that code. Check the code shown on the new machine."
        polled = http.post("/v1/machine-links/poll", json={"code": code, "poll_token": token})
        assert polled.json()["status"] == "approved"
        token2, digest2 = _poll_token()
        code2 = http.post("/v1/machine-links", json={"poll_token_hash": digest2}).json()["code"]
        http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": code2})
        with module.db._connect(module.config.DB_PATH) as conn:
            conn.execute(
                "UPDATE machine_link_codes SET expires_at = 1 WHERE code_hash = ?",
                (hashlib.sha256(code2.replace("-", "").encode("ascii")).hexdigest(),),
            )
        expired = http.post("/v1/machine-links/deny", headers=_headers(key), json={"code": code2})
        assert expired.status_code == 410
        assert expired.json()["detail"] == "That code expired. Run init again on that machine to get a new one."
        del token2


def test_attach_respects_installations_per_machine_cap(tmp_path):
    module = _load_app(
        tmp_path,
        SATSGATE_INSTALLATIONS_MAX_PER_MACHINE="1",
        SATSGATE_MACHINES_MAX_PER_ACCOUNT="50",
    )
    with TestClient(module.app) as http:
        key = _account(http)
        _project(http, key, "freight-api")
        _project(http, key, "weather-api")
        one_resp = _register(http, key)
        assert one_resp.status_code == 201, one_resp.text
        one = one_resp.json()
        two_resp = _register(http, key, ref="sv-7f3a9c2e1b0d4e6f", name="srv-fletes")
        assert two_resp.status_code == 201, two_resp.text
        two = two_resp.json()
        first = http.post(
            "/v1/installations",
            headers=_headers(one["machine_key"]),
            json={"project": "freight-api"},
        ).json()
        http.post(
            "/v1/installations",
            headers=_headers(two["machine_key"]),
            json={"project": "weather-api"},
        )
        http.delete(f"/v1/machines/{one['machine']['id']}", headers=_headers(key))
        moved = http.post(
            "/v1/installations/self/attach",
            headers=_headers(first["installation_key"]),
            json={"machine_id": two["machine"]["id"]},
        )
        assert moved.status_code == 409 and moved.json()["error"] == "installation_limit"


def test_pending_ip_cap_releases_approved_codes(tmp_path):
    module = _load_app(tmp_path, SATSGATE_MACHINE_LINK_MAX_PENDING_PER_IP="1")
    routes = sys.modules["app.machine_routes"]
    routes.reset_limiters()
    with TestClient(module.app) as http:
        key = _account(http)
        token, digest = _poll_token()
        first = http.post("/v1/machine-links", json={"poll_token_hash": digest})
        assert first.status_code == 201, first.text
        code = first.json()["code"]
        blocked = http.post("/v1/machine-links", json={"poll_token_hash": hashlib.sha256(b"other-token-value-32bytes!!!!").hexdigest()})
        assert blocked.status_code == 429
        http.post("/v1/machine-links/preview", headers=_headers(key), json={"code": code})
        approved = http.post("/v1/machine-links/approve", headers=_headers(key), json={"code": code, "name": "notebook"})
        assert approved.status_code == 200, approved.text
        token2, digest2 = _poll_token()
        second = http.post("/v1/machine-links", json={"poll_token_hash": digest2})
        assert second.status_code == 201, second.text
        del token, token2


def test_cancelled_wrong_token_polls_free_pending_ip_slot(tmp_path):
    module = _load_app(tmp_path, SATSGATE_MACHINE_LINK_MAX_PENDING_PER_IP="1")
    routes = sys.modules["app.machine_routes"]
    routes.reset_limiters()
    with TestClient(module.app) as http:
        token, digest = _poll_token()
        first = http.post("/v1/machine-links", json={"poll_token_hash": digest})
        assert first.status_code == 201, first.text
        code = first.json()["code"]
        blocked = http.post(
            "/v1/machine-links",
            json={"poll_token_hash": hashlib.sha256(b"other-token-value-32bytes!!!!").hexdigest()},
        )
        assert blocked.status_code == 429
        for _ in range(5):
            bad = http.post("/v1/machine-links/poll", json={"code": code, "poll_token": "wrong-token"})
            assert bad.status_code == 401 and bad.json()["error"] == "link_poll_unauthorized"
        token2, digest2 = _poll_token()
        second = http.post("/v1/machine-links", json={"poll_token_hash": digest2})
        assert second.status_code == 201, second.text
        del token, token2


def test_reissue_key_keeps_exactly_one_active_installation_key(tmp_path):
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        key = _account(http)
        _project(http, key)
        registered = _register(
            http,
            key,
            installations=[{"project": "freight-api", "config": _config()}],
        )
        assert registered.status_code == 201, registered.text
        machine_id = registered.json()["machine"]["id"]
        keys = []
        for _ in range(3):
            issued = http.post(
                "/v1/installations",
                headers=_headers(key),
                json={"project": "freight-api", "machine_id": machine_id, "reissue_key": True},
            )
            assert issued.status_code == 200, issued.text
            installation_key = issued.json()["installation_key"]
            assert installation_key.startswith("sgp_")
            keys.append(installation_key)
        assert len(set(keys)) == 3
        live = http.get("/v1/installation", headers=_headers(keys[-1]))
        assert live.status_code == 200, live.text
        for stale in keys[:-1]:
            refused = http.get("/v1/installation", headers=_headers(stale))
            assert refused.status_code == 401
        installation_id = live.json()["installation"]["id"]
        with module.db._connect(module.config.DB_PATH) as conn:
            active = conn.execute(
                """
                SELECT COUNT(*) FROM api_keys
                WHERE installation_id = ? AND scope = 'project' AND revoked_at IS NULL
                """,
                (installation_id,),
            ).fetchone()[0]
        assert active == 1


def test_rename_project_permissions_and_errors(tmp_path):
    module = _load_app(tmp_path)
    with TestClient(module.app) as http:
        key = _account(http)
        created = _project(http, key, "freight-api")
        project_key = created["api_key"]
        other = _account(http)
        restricted = http.post("/v1/api-keys", headers=_headers(key), json={"label": "reader"})
        assert restricted.status_code == 200, restricted.text
        restricted_key = restricted.json()["api_key"]
        registered = _register(http, key)
        assert registered.status_code == 201, registered.text
        machine_key = registered.json()["machine_key"]

        renamed = http.patch("/v1/projects/freight-api", headers=_headers(key), json={"name": "quotes-api"})
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["name"] == "quotes-api"

        machine_renamed = http.patch(
            "/v1/projects/quotes-api", headers=_headers(machine_key), json={"name": "freight-api"}
        )
        assert machine_renamed.status_code == 200, machine_renamed.text
        assert machine_renamed.json()["name"] == "freight-api"

        project_denied = http.patch(
            "/v1/projects/freight-api", headers=_headers(project_key), json={"name": "other-api"}
        )
        assert project_denied.status_code == 403
        assert project_denied.json()["error"] == "insufficient_scope"

        restricted_denied = http.patch(
            "/v1/projects/freight-api", headers=_headers(restricted_key), json={"name": "other-api"}
        )
        assert restricted_denied.status_code == 403
        assert restricted_denied.json()["error"] == "insufficient_scope"

        missing_key = http.patch("/v1/projects/freight-api", json={"name": "other-api"})
        assert missing_key.status_code == 401

        other_account = http.patch(
            "/v1/projects/freight-api", headers=_headers(other), json={"name": "other-api"}
        )
        assert other_account.status_code == 404
        assert other_account.json()["error"] == "project_not_found"

        extra = http.patch(
            "/v1/projects/freight-api",
            headers=_headers(key),
            json={"name": "other-api", "extra": True},
        )
        assert extra.status_code == 422

        taken = _project(http, key, "taken-api")
        conflict = http.patch("/v1/projects/freight-api", headers=_headers(key), json={"name": "taken-api"})
        assert conflict.status_code == 409
        assert conflict.json()["error"] == "project_exists"
        assert taken["project"]["name"] == "taken-api"
