"""Core polish: provider rate limits, payee check cache, activation text, referrals."""

from __future__ import annotations

import importlib
import os
import sys
import time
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


def _load_app(tmp_path: Path, monkeypatch=None, **env: str):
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
        "SATSGATE_TRUSTED_PROXIES": "",
        "SATSGATE_LN_NETWORK": "mainnet",
        "SATSGATE_GATE_TOKEN": "",
        "SATSGATE_GATE_PEERS": "",
        "SATSGATE_PAYEE_CHECK_CACHE_SECONDS": "600",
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


def test_lnurl_rate_limit_maps_to_502(tmp_path: Path, monkeypatch) -> None:
    module = _load_app(tmp_path)
    from app.ssrf import SSRFError
    from app.wallet_lnaddr import LnurlError, _raise_if_provider_error

    body = module._upstream_error(SSRFError("rate_limited"))
    assert body.status_code == 502
    payload = body.body
    import json

    parsed = json.loads(payload)
    assert parsed["error"] == "payee_provider_rate_limited"
    assert "Too many" not in json.dumps(parsed)
    assert "http" not in parsed["detail"].lower()
    again = module._upstream_error(LnurlError("payee_provider_rate_limited"))
    assert json.loads(again.body)["fix"] == "Wait a few minutes and run the same command again."
    try:
        _raise_if_provider_error({"status": "ERROR", "reason": "Too many payment requests", "url": "https://origin.example"})
    except LnurlError as exc:
        assert exc.code == "payee_provider_rate_limited"
    else:
        raise AssertionError("expected a provider rate limit")
    try:
        _raise_if_provider_error({"status": "ERROR", "reason": "unknown receiver"})
    except LnurlError as exc:
        assert exc.code == "lnurl_provider_error"
    else:
        raise AssertionError("expected a provider error")

    class _Response:
        status_code = 429
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _Client:
        def stream(self, *args, **kwargs):
            return _Response()

    monkeypatch.setattr(module.ssrf, "_shared_client", lambda: _Client())
    monkeypatch.setattr(module.ssrf, "guard_url", lambda url, resolver=None: type("G", (), {"url": url, "ip": "1.1.1.1", "host": "origin.example"})())
    try:
        module.ssrf.safe_get_bytes("https://origin.example/lnurlp/merchant")
    except SSRFError as exc:
        assert exc.code == "rate_limited"
    else:
        raise AssertionError("expected HTTP 429 to be rate_limited")


def test_payee_check_cache_skips_failures_and_expires(tmp_path: Path, monkeypatch) -> None:
    module = _load_app(tmp_path)
    from app.project_routes import _PAYEE_CHECK_CACHE

    _PAYEE_CHECK_CACHE.clear()
    calls = {"n": 0}

    def _probe(address: str) -> bool:
        calls["n"] += 1
        if calls["n"] == 2:
            from app.ssrf import SSRFError

            raise SSRFError("rate_limited")
        return True

    import app.project_routes as project_routes

    monkeypatch.setattr(project_routes, "probe_payee", _probe)
    with TestClient(module.app) as http:
        opened = http.post("/v1/accounts", json={})
        key = opened.json()["api_key"]
        http.post(
            "/v1/client/payee",
            headers={"X-Api-Key": key},
            json={"payee_lightning_address": "merchant@pay.example"},
        )
        first = http.post("/v1/client/payee/check", headers={"X-Api-Key": key}, json={})
        assert first.status_code == 200, first.text
        assert first.json()["cached"] is False and first.json()["lud21"] is True
        second = http.post("/v1/client/payee/check", headers={"X-Api-Key": key}, json={})
        assert second.status_code == 200 and second.json()["cached"] is True
        assert calls["n"] == 1
        _PAYEE_CHECK_CACHE.clear()
        failed = http.post("/v1/client/payee/check", headers={"X-Api-Key": key}, json={})
        assert failed.status_code == 502 and failed.json()["error"] == "payee_provider_rate_limited"
        assert "Too many" not in failed.text
        monkeypatch.setattr(module.config, "PAYEE_CHECK_CACHE_SECONDS", 600)
        recovered = http.post("/v1/client/payee/check", headers={"X-Api-Key": key}, json={})
        assert recovered.status_code == 200 and recovered.json()["cached"] is False
        stamped = int(time.time()) - 601
        for entry in _PAYEE_CHECK_CACHE.values():
            entry["expires_at"] = stamped
        again = http.post("/v1/client/payee/check", headers={"X-Api-Key": key}, json={})
        assert again.status_code == 200 and again.json()["cached"] is False
        assert calls["n"] == 4


def test_activation_reasons_name_init(tmp_path: Path, monkeypatch) -> None:
    module = _load_app(tmp_path, SATSGATE_TERMS_VERSION="2026-12-10")
    monkeypatch.setattr(module.config, "SITES_AUTO_APPROVE", True)
    missing = module._activation(
        {"slug": "my-shop", "status": "pending", "origin_verified_at": None, "terms_version": "2026-12-10"},
        1,
    )
    origin = next(item for item in missing["reasons"] if item["code"] == "origin_not_verified")
    assert origin["detail"] == (
        "Run the SDK receipt middleware or the proxy in receipt mode at your origin so it answers "
        "/.well-known/satsgate-check, then run python -m satsgate init --mode gate "
        "(if python is not found, use python3 on macOS and Linux, or py on Windows)."
    )
    assert "POST /v1/sites/" not in origin["detail"]
    ready = module._activation(
        {"slug": "my-shop", "status": "pending", "origin_verified_at": 10, "terms_version": "2026-12-10"},
        1,
    )
    recheck = next(item for item in ready["reasons"] if item["code"] == "recheck_needed")
    assert recheck["detail"] == (
        "Origin and terms are in place. Run python -m satsgate init --mode gate once more to finish "
        "(if python is not found, use python3 on macOS and Linux, or py on Windows)."
    )
    assert "POST /v1/sites/" not in recheck["detail"]


def test_referral_install_commands() -> None:
    from app.referrals import install_for, install_pip_for

    assert install_for("ref-7KQ2M9") == "uvx satsgate@latest init --ref ref-7KQ2M9"
    assert install_pip_for("ref-7KQ2M9") == "pip install -U satsgate && python -m satsgate init --ref ref-7KQ2M9"


def test_wallet_cache_default_stays_five_minutes() -> None:
    import inspect

    from app.wallet_lnaddr import LightningAddressWallet

    default = inspect.signature(LightningAddressWallet.__init__).parameters["cache_ttl_seconds"].default
    assert default == 300
