"""Core 0.23.4: last_sync_warning, project_folder, and backward-compatible polls."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
from test_x402 import _load_app


def _headers(key: str) -> dict[str, str]:
    return {"X-Api-Key": key}


def _app(tmp_path):
    module = _load_app(tmp_path, SATSGATE_SITE_SECRET_KEY="11" * 32)
    http = TestClient(module.app)
    http.__enter__()
    return module, http


def _install(http, key: str) -> tuple[str, int, str]:
    registered = http.post(
        "/v1/machines/register",
        headers=_headers(key),
        json={"machine_ref": "laptop-0123456789abcdef", "name": "laptop", "issue_key": True, "installations": []},
    ).json()
    machine_key = registered["machine_key"]
    http.post("/v1/projects", headers=_headers(key), json={"name": "freight-api"})
    created = http.post(
        "/v1/installations",
        headers=_headers(machine_key),
        json={"project": "freight-api", "project_folder": "/home/ubuntu/satsgate-freight-api"},
    ).json()
    installation = created.get("installation") or created
    installation_id = int(installation["id"])
    installation_key = created.get("installation_key") or installation.get("installation_key")
    return machine_key, installation_id, installation_key or ""


def test_migration_adds_nullable_columns(tmp_path: Path) -> None:
    module, http = _app(tmp_path)
    try:
        db_path = module.config.DB_PATH
        conn = sqlite3.connect(db_path)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(installations)").fetchall()}
        conn.close()
        assert "last_sync_warning" in cols
        assert "project_folder" in cols
    finally:
        http.__exit__(None, None, None)


def test_sync_warning_and_project_folder_round_trip(tmp_path: Path) -> None:
    module, http = _app(tmp_path)
    try:
        key = http.post("/v1/accounts", json={}).json()["api_key"]
        machine_key, installation_id, installation_key = _install(http, key)
        listed = http.get("/v1/installations", headers=_headers(key)).json()["installations"]
        row = next(item for item in listed if item["id"] == installation_id)
        assert row["project_folder"] == "/home/ubuntu/satsgate-freight-api"
        assert row["last_sync_warning"] is None
        if installation_key:
            ack = http.get(
                f"/v1/installations/{installation_id}/config?applied_revision=0&sync_warning=usdc_needs_public_url",
                headers=_headers(installation_key),
            )
            assert ack.status_code == 200, ack.text
            listed = http.get("/v1/installations", headers=_headers(key)).json()["installations"]
            row = next(item for item in listed if item["id"] == installation_id)
            assert row["last_sync_warning"] == "usdc_needs_public_url"
            cleared = http.get(
                f"/v1/installations/{installation_id}/config?applied_revision=0&sync_warning=",
                headers=_headers(installation_key),
            )
            assert cleared.status_code == 200
            listed = http.get("/v1/installations", headers=_headers(key)).json()["installations"]
            row = next(item for item in listed if item["id"] == installation_id)
            assert row["last_sync_warning"] is None
            ignored = http.get(
                f"/v1/installations/{installation_id}/config?applied_revision=0&sync_warning=NOT VALID",
                headers=_headers(installation_key),
            )
            assert ignored.status_code == 200
        old = http.get(
            f"/v1/installations/{installation_id}/config?applied_revision=0",
            headers=_headers(installation_key or machine_key),
        )
        assert old.status_code == 200
        saved = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(key),
            json={
                "config": {
                    "schema": 1,
                    "mode": "proxy",
                    "kind": "api",
                    "service_url": "http://127.0.0.1:3000",
                    "usdc": "off",
                    "routes": [],
                    "default_price_sats": 20,
                    "detection": "ok",
                },
                "project_folder": "C:\\Users\\joelo\\latam-market-mcp",
            },
        )
        assert saved.status_code == 200, saved.text
        listed = http.get("/v1/installations", headers=_headers(key)).json()["installations"]
        row = next(item for item in listed if item["id"] == installation_id)
        assert row["project_folder"] == "C:\\Users\\joelo\\latam-market-mcp"
        del module
    finally:
        http.__exit__(None, None, None)


def test_old_proxy_omitting_sync_warning_leaves_the_column(tmp_path: Path) -> None:
    module, http = _app(tmp_path)
    try:
        key = http.post("/v1/accounts", json={}).json()["api_key"]
        _machine_key, installation_id, installation_key = _install(http, key)
        if not installation_key:
            return
        http.get(
            f"/v1/installations/{installation_id}/config?applied_revision=0&sync_warning=usdc_needs_public_url",
            headers=_headers(installation_key),
        )
        http.get(
            f"/v1/installations/{installation_id}/config?applied_revision=0",
            headers=_headers(installation_key),
        )
        listed = http.get("/v1/installations", headers=_headers(key)).json()["installations"]
        row = next(item for item in listed if item["id"] == installation_id)
        assert row["last_sync_warning"] == "usdc_needs_public_url"
        del module
    finally:
        http.__exit__(None, None, None)
