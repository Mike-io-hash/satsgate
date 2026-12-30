"""Core 0.23.5: optional public_url, preservation, and race-safe backfill."""

from __future__ import annotations

from fastapi.testclient import TestClient
from test_x402 import _load_app


def _headers(key: str) -> dict[str, str]:
    return {"X-Api-Key": key}


def _app(tmp_path):
    module = _load_app(tmp_path, SATSGATE_SITE_SECRET_KEY="11" * 32)
    http = TestClient(module.app)
    http.__enter__()
    return module, http


def _install(http, key: str) -> tuple[str, int]:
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
        json={"project": "freight-api"},
    ).json()
    installation = created.get("installation") or created
    return machine_key, int(installation["id"])


def _config(**extra):
    body = {
        "schema": 1,
        "mode": "proxy",
        "kind": "api",
        "service_url": "http://127.0.0.1:3000",
        "usdc": "off",
        "routes": [{"path": "/rates", "price_sats": 20}],
        "default_price_sats": 20,
        "detection": "ok",
    }
    body.update(extra)
    return body


def test_public_url_validation_and_normalization(tmp_path) -> None:
    module, http = _app(tmp_path)
    try:
        key = http.post("/v1/accounts", json={}).json()["api_key"]
        machine_key, installation_id = _install(http, key)
        ok = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(key),
            json={"config": _config(public_url="https://api.example.com/")},
        )
        assert ok.status_code == 200, ok.text
        stored = http.get(f"/v1/installations/{installation_id}/config", headers=_headers(key)).json()["config"]
        assert stored["public_url"] == "https://api.example.com"
        loopback = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(key),
            json={"config": _config(public_url="http://127.0.0.1:8080")},
        )
        assert loopback.status_code == 200, loopback.text
        stored = http.get(f"/v1/installations/{installation_id}/config", headers=_headers(key)).json()["config"]
        assert stored["public_url"] == "http://127.0.0.1:8080"
        for bad in ("", "https://api.example.com/v1", "https://api.example.com?x=1", "https://user:pass@api.example.com", "https://api.example.com#x"):
            rejected = http.put(
                f"/v1/installations/{installation_id}/config",
                headers=_headers(key),
                json={"config": _config(public_url=bad)},
            )
            assert rejected.status_code == 400, bad
            assert rejected.json()["field"] == "public_url"
        too_long = "https://" + ("a" * 2048) + ".example"
        rejected = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(key),
            json={"config": _config(public_url=too_long)},
        )
        assert rejected.status_code == 400
        omitted_none = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(key),
            json={"config": _config(public_url=None, usdc="on")},
        )
        assert omitted_none.status_code == 200, omitted_none.text
        stored = http.get(f"/v1/installations/{installation_id}/config", headers=_headers(key)).json()["config"]
        assert "public_url" not in stored
        del module
        del machine_key
    finally:
        http.__exit__(None, None, None)


def test_omitting_public_url_preserves_stored_value(tmp_path) -> None:
    module, http = _app(tmp_path)
    try:
        key = http.post("/v1/accounts", json={}).json()["api_key"]
        _machine_key, installation_id = _install(http, key)
        first = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(key),
            json={"config": _config(public_url="https://api.example.com")},
        )
        assert first.status_code == 200, first.text
        revision = first.json()["revision"]
        again = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(key),
            json={"config": _config()},
        )
        assert again.status_code == 200, again.text
        assert again.json()["unchanged"] is True
        assert again.json()["revision"] == revision
        stored = http.get(f"/v1/installations/{installation_id}/config", headers=_headers(key)).json()["config"]
        assert stored["public_url"] == "https://api.example.com"
        del module
    finally:
        http.__exit__(None, None, None)


def test_if_revision_matches_conflict_and_inplace_backfill(tmp_path) -> None:
    module, http = _app(tmp_path)
    try:
        key = http.post("/v1/accounts", json={}).json()["api_key"]
        _machine_key, installation_id = _install(http, key)
        first = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(key),
            json={"config": _config()},
        )
        assert first.status_code == 200, first.text
        revision = first.json()["revision"]
        conflict = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(key),
            json={
                "config": _config(public_url="https://api.example.com"),
                "base_revision": revision - 1,
                "if_revision_matches": True,
            },
        )
        assert conflict.status_code == 409
        assert conflict.json()["error"] == "revision_conflict"
        backfill = http.put(
            f"/v1/installations/{installation_id}/config",
            headers=_headers(key),
            json={
                "config": _config(public_url="https://api.example.com"),
                "base_revision": revision,
                "if_revision_matches": True,
                "summary": "Synced local public URL",
            },
        )
        assert backfill.status_code == 200, backfill.text
        body = backfill.json()
        assert body["ok"] is True
        assert body["unchanged"] is False
        assert body["revision"] == revision
        assert body["overwrote_newer"] is False
        stored = http.get(f"/v1/installations/{installation_id}/config", headers=_headers(key)).json()
        assert stored["revision"] == revision
        assert stored["config"]["public_url"] == "https://api.example.com"
        del module
    finally:
        http.__exit__(None, None, None)
