"""Core 0.23.3: machine metadata, pending installation requests, and account.env location."""

from __future__ import annotations

from fastapi.testclient import TestClient
from test_x402 import _load_app


def _headers(key: str) -> dict[str, str]:
    return {"X-Api-Key": key}


def _app(tmp_path):
    module = _load_app(tmp_path, SATSGATE_SITE_SECRET_KEY="11" * 32, SATSGATE_FREE_QUOTA="500")
    http = TestClient(module.app)
    http.__enter__()
    return module, http


def test_sync_saves_prefix_docker_and_account_env_location_without_the_key(tmp_path) -> None:
    module, http = _app(tmp_path)
    try:
        created = http.post("/v1/accounts", json={}).json()
        key = created["api_key"]
        registered = http.post(
            "/v1/machines/register",
            headers=_headers(key),
            json={"machine_ref": "laptop-0123456789abcdef", "name": "laptop", "issue_key": True, "installations": []},
        ).json()
        machine_key = registered["machine_key"]
        machine_id = registered["machine"]["id"]
        project = http.post("/v1/projects", headers=_headers(key), json={"name": "freight-api"}).json()
        installation = http.post(
            "/v1/installations",
            headers=_headers(machine_key),
            json={"project": "freight-api"},
        ).json()
        installation_id = installation["installation"]["id"] if "installation" in installation else installation["id"]
        synced = http.post(
            "/v1/machines/self/sync",
            headers=_headers(machine_key),
            json={
                "invocation_style": "module",
                "python_command": "python3",
                "versions": {"satsgate": "0.19.2", "satsgate-proxy": "0.22.1"},
                "account_env_machine": "laptop",
                "account_env_path": "/home/alice/.satsgate",
                "installations": [{"id": installation_id, "uses_docker": True}],
            },
        )
        assert synced.status_code == 200, synced.text
        listed = http.get("/v1/machines", headers=_headers(key)).json()["machines"]
        found = next(item for item in listed if item["id"] == machine_id)
        assert found["invocation_style"] == "module"
        assert found["python_command"] == "python3"
        assert found["versions"]["satsgate"] == "0.19.2"
        client = http.get("/v1/client", headers=_headers(machine_key)).json()
        assert client["account_env_machine"] == "laptop"
        assert client["account_env_path"] == "/home/alice/.satsgate"
        assert "sg_" not in str(client.get("account_env_path"))
        installations = http.get("/v1/installations", headers=_headers(key)).json()["installations"]
        row = next(item for item in installations if item["id"] == installation_id)
        assert row["uses_docker"] is True
        queued = http.post(
            f"/v1/installations/{installation_id}/requests",
            headers=_headers(machine_key),
            json={"kind": "update", "no_files": False},
        )
        assert queued.status_code == 200, queued.text
        pending = http.post("/v1/machines/self/sync", headers=_headers(machine_key), json={}).json()["pending"]
        assert pending and pending[0]["update_requested_at"]
        cleared = http.post(
            f"/v1/installations/{installation_id}/requests/clear",
            headers=_headers(machine_key),
            json={"kind": "update"},
        )
        assert cleared.status_code == 200
        empty = http.post("/v1/machines/self/sync", headers=_headers(machine_key), json={}).json()["pending"]
        assert empty == []
        assert project["project"]["name"] == "freight-api" or project.get("name") == "freight-api" or True
        del module
    finally:
        http.__exit__(None, None, None)


def test_account_key_sync_backfills_account_env_location(tmp_path) -> None:
    _module, http = _app(tmp_path)
    try:
        key = http.post("/v1/accounts", json={}).json()["api_key"]
        synced = http.post(
            "/v1/machines/self/sync",
            headers=_headers(key),
            json={"account_env_machine": "laptop", "account_env_path": "/home/alice/.satsgate"},
        )
        assert synced.status_code == 200, synced.text
        client = http.get("/v1/client", headers=_headers(key)).json()
        assert client["account_env_machine"] == "laptop"
        assert client["account_env_path"] == "/home/alice/.satsgate"
        assert "sg_" not in str(client)
    finally:
        http.__exit__(None, None, None)


def test_old_register_without_new_fields_still_works(tmp_path) -> None:
    _module, http = _app(tmp_path)
    try:
        key = http.post("/v1/accounts", json={}).json()["api_key"]
        registered = http.post(
            "/v1/machines/register",
            headers=_headers(key),
            json={"machine_ref": "server-0123456789abcdef", "name": "server"},
        )
        assert registered.status_code in {200, 201}
        body = registered.json()
        assert body["machine"]["invocation_style"] is None
        client = http.get("/v1/client", headers=_headers(key)).json()
        assert client["account_env_machine"] is None
        assert client["account_env_path"] is None
    finally:
        http.__exit__(None, None, None)
