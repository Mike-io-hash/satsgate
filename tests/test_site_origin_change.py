"""Changing origin_url on an auto-approved site requires a fresh origin check."""

from __future__ import annotations

import importlib

from fastapi.testclient import TestClient

from test_receipt_acceptance import _proof_body
from test_satsgate_gate import _buy, _close, _load_app, _open_gate, _patch_dns, _settings
from test_x402 import _gate

_ADMIN = {"X-Admin-Token": "test-admin-token"}
_TOKEN = {"X-Satsgate-Gate-Token": "test-gate-token"}


def _create(http, key, *, listed: bool = True, accept: str | None = "v1"):
    body = {
        "slug": "my-shop",
        "display_name": "My Shop",
        "origin_url": "https://origin.example",
        "listed": listed,
    }
    if accept is not None:
        body["accept_terms"] = accept
    created = http.post("/v1/sites", headers={"X-Api-Key": key}, json=body)
    assert created.status_code == 200, created.text
    route = http.post(
        "/v1/sites/my-shop/routes",
        headers={"X-Api-Key": key},
        json={"path": "/blog/post", "price_sats": 21},
    )
    assert route.status_code == 200, route.text
    return created


def _verify(http, monkeypatch, module, key, secret):
    monkeypatch.setattr(importlib.import_module("app.origin_check"), "safe_get_response", _proof_body(module, secret))
    checked = http.post("/v1/sites/my-shop/verify-origin", headers={"X-Api-Key": key})
    assert checked.status_code == 200, checked.text
    return checked.json()


def _codes(site: dict) -> list[str]:
    return [reason["code"] for reason in site["activation"]["reasons"]]


def test_origin_change_moves_an_approved_site_to_pending(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_SITES_AUTO_APPROVE="1", SATSGATE_TERMS_VERSION="v1")
    _patch_dns(monkeypatch, module)
    gate, core_client, _origin = _open_gate(module.app, _settings())
    try:
        with TestClient(module.app) as http, gate as public:
            key = _buy(http)
            created = _create(http, key)
            secret = created.json()["origin_secret"]
            assert _verify(http, monkeypatch, module, key, secret)["status"] == "approved"
            listed = http.get("/v1/sites").json()
            assert "my-shop" in listed["sites"].__repr__() or any(item["slug"] == "my-shop" for item in listed.get("sites", []))
            changed = http.patch(
                "/v1/sites/my-shop",
                headers={"X-Api-Key": key},
                json={"origin_url": "https://next.example"},
            )
            assert changed.status_code == 200, changed.text
            site = changed.json()["site"]
            assert site["status"] == "pending"
            assert site["activation"]["live"] is False
            assert "origin_not_verified" in _codes(site)
            status = http.get("/internal/gate/sites/my-shop/status", headers=_TOKEN)
            assert status.status_code == 404
            assert status.json()["error"] == "site_not_active"
            config = http.get("/internal/gate/sites/my-shop", headers=_TOKEN)
            assert config.status_code == 404
            inactive = public.get("/my-shop/blog/post")
            assert inactive.status_code == 404
            assert inactive.json()["error"] == "site_not_active"
            challenge = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/blog/post"})
            assert challenge.status_code == 404
            receipt = _gate(
                http,
                "POST",
                "/internal/gate/receipt",
                json={"slug": "my-shop", "path": "/blog/post", "authorization": "L402 none"},
            )
            assert receipt.status_code == 404
            again = http.get("/v1/sites").json()
            slugs = [item["slug"] for item in again.get("sites", [])]
            assert "my-shop" not in slugs
    finally:
        _close(core_client)


def test_verify_origin_on_the_new_origin_approves_it_again(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_SITES_AUTO_APPROVE="1", SATSGATE_TERMS_VERSION="v1")
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key = _buy(http)
        created = _create(http, key, listed=False)
        secret = created.json()["origin_secret"]
        _verify(http, monkeypatch, module, key, secret)
        changed = http.patch(
            "/v1/sites/my-shop",
            headers={"X-Api-Key": key},
            json={"origin_url": "https://next.example"},
        )
        assert changed.json()["site"]["status"] == "pending"
        restored = _verify(http, monkeypatch, module, key, secret)
        assert restored["status"] == "approved"
        assert restored["site"]["activation"]["live"] is True


def test_patch_with_the_same_origin_keeps_the_site_approved(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_SITES_AUTO_APPROVE="1", SATSGATE_TERMS_VERSION="v1")
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key = _buy(http)
        created = _create(http, key, listed=False)
        _verify(http, monkeypatch, module, key, created.json()["origin_secret"])
        same = http.patch(
            "/v1/sites/my-shop",
            headers={"X-Api-Key": key},
            json={"origin_url": "https://origin.example"},
        )
        assert same.status_code == 200, same.text
        assert same.json()["site"]["status"] == "approved"
        assert same.json()["site"]["activation"]["live"] is True


def test_manual_approval_server_keeps_status_on_origin_change(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_SITES_AUTO_APPROVE="0", SATSGATE_TERMS_VERSION="v1")
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key = _buy(http)
        _create(http, key, listed=False, accept="v1")
        approved = http.post("/v1/admin/sites/my-shop/approve", headers=_ADMIN)
        assert approved.status_code == 200, approved.text
        changed = http.patch(
            "/v1/sites/my-shop",
            headers={"X-Api-Key": key},
            json={"origin_url": "https://next.example"},
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["site"]["status"] == "approved"


def test_secret_rotation_keeps_the_site_approved(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_SITES_AUTO_APPROVE="1", SATSGATE_TERMS_VERSION="v1")
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key = _buy(http)
        created = _create(http, key, listed=False)
        _verify(http, monkeypatch, module, key, created.json()["origin_secret"])
        rotated = http.post("/v1/sites/my-shop/rotate-secret", headers={"X-Api-Key": key})
        assert rotated.status_code == 200, rotated.text
        viewed = http.get("/v1/sites/my-shop", headers={"X-Api-Key": key})
        assert viewed.status_code == 200, viewed.text
        assert viewed.json()["site"]["status"] == "approved"
