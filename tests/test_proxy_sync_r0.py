"""R-0: partial apply when USDC is on without server.public_base, and redetect backoff."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import yaml
from init_harness import invoke
from satsgate_proxy.config_sync import ProxySync, patch_yaml
from test_init_account import _close, _core
from test_init_catalog import SPEC, _openapi
from test_pr3_corrections import _installation, _project_key, _proxy_sync, _stored


@pytest.fixture(autouse=True)
def _quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")


def test_patch_yaml_holds_x402_without_public_base() -> None:
    current = {
        "server": {"host": "127.0.0.1", "port": 8080},
        "upstream": {"base_url": "http://127.0.0.1:3000"},
        "routes": [{"name": "weather", "path": "/weather", "price_sats": 20, "methods": ["GET"]}],
    }
    document = {
        "kind": "api",
        "usdc": "on",
        "service_url": "http://127.0.0.1:3000",
        "default_price_sats": 15,
        "routes": [{"path": "/weather", "price_sats": 15}],
    }
    patched = patch_yaml(current, document, x402_ready=False)
    weather = next(item for item in patched["routes"] if item.get("path") == "/weather")
    assert weather["price_sats"] == 15
    assert "x402" not in weather
    ready = dict(current)
    ready["server"] = {"host": "127.0.0.1", "port": 8080, "public_base": "https://pay.example"}
    enabled = patch_yaml(ready, document, x402_ready=True)
    weather = next(item for item in enabled["routes"] if item.get("path") == "/weather")
    assert weather["x402"] is True


def test_usdc_without_public_base_applies_prices_and_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    work = tmp_path / "usdc-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    sync = None
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        path = work / "satsgate-proxy.yaml"
        text = path.read_text(encoding="utf-8")
        assert "public_base" not in text
        sync = _proxy_sync(work, transport, monkeypatch)
        assert sync.poll_once() is True
        key = _project_key(work)
        installation = _installation(http, key)
        current = _stored(http, key, installation)["config"]
        current["usdc"] = "on"
        current["default_price_sats"] = 15
        current["routes"] = [
            {"path": item["path"], "price_sats": 15 if item.get("price_sats") else item.get("price_sats")}
            for item in current["routes"]
        ]
        saved = http.put(
            f"/v1/installations/{installation}/config",
            headers={"X-Api-Key": key},
            json={"config": current, "summary": "15 sats and USDC"},
        )
        assert saved.status_code == 200, saved.text
        revision = int(saved.json()["revision"])
        with caplog.at_level(logging.WARNING, logger="satsgate_proxy"):
            assert sync.poll_once() is True
            first = caplog.text
            assert sync.poll_once() is True
        yaml_text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(yaml_text)
        assert "x402" not in yaml_text
        prices = [item.get("price_sats") for item in data["routes"] if item.get("path") not in {None, "/**"}]
        assert 15 in prices or data["routes"][-1]["price_sats"] == 15
        state = json.loads((work / ".satsgate" / "sync-state.json").read_text(encoding="utf-8"))
        assert int(state["revision"]) == revision
        assert sync.revision == revision
        assert sync.sync_warning == "usdc_needs_public_url"
        assert "server.public_base" in first
        from account_home import account_key

        listed = http.get("/v1/installations", headers={"X-Api-Key": account_key()}).json()["installations"]
        row = next(item for item in listed if item["id"] == installation)
        assert row["last_applied_revision"] == revision
        assert row["last_sync_warning"] == "usdc_needs_public_url"
        data.setdefault("server", {})
        data["server"]["public_base"] = "https://pay.example"
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        assert sync.poll_once() is True
        enabled = path.read_text(encoding="utf-8")
        assert "x402: true" in enabled
        stored = _stored(http, key, installation)["config"]
        assert stored["usdc"] in {"on", "live"}
        listed = http.get("/v1/installations", headers={"X-Api-Key": account_key()}).json()["installations"]
        row = next(item for item in listed if item["id"] == installation)
        assert row["last_sync_warning"] in {None, ""}
        assert sync.sync_warning == ""
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def test_adding_public_base_after_restart_enables_x402(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "usdc-restart"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    sync = None
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        path = work / "satsgate-proxy.yaml"
        sync = _proxy_sync(work, transport, monkeypatch)
        assert sync.poll_once() is True
        key = _project_key(work)
        installation = _installation(http, key)
        current = _stored(http, key, installation)["config"]
        current["usdc"] = "on"
        saved = http.put(
            f"/v1/installations/{installation}/config",
            headers={"X-Api-Key": key},
            json={"config": current, "summary": "USDC on"},
        )
        assert saved.status_code == 200, saved.text
        assert sync.poll_once() is True
        assert "x402" not in path.read_text(encoding="utf-8")
        state = json.loads((work / ".satsgate" / "sync-state.json").read_text(encoding="utf-8"))
        assert state.get("sync_warning") == "usdc_needs_public_url"
        sync.close()
        sync = None
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data.setdefault("server", {})
        data["server"]["public_base"] = "https://pay.example"
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        restarted = _proxy_sync(work, transport, monkeypatch)
        try:
            assert restarted.poll_once() is True
        finally:
            restarted.close()
        assert "x402: true" in path.read_text(encoding="utf-8")
        stored = _stored(http, key, installation)["config"]
        assert stored["usdc"] in {"on", "live"}
        from account_home import account_key

        listed = http.get("/v1/installations", headers={"X-Api-Key": account_key()}).json()["installations"]
        row = next(item for item in listed if item["id"] == installation)
        assert row["last_sync_warning"] in {None, ""}
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def test_redetect_backoff_skips_the_next_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    sync = ProxySync.__new__(ProxySync)
    sync._redetect_failures = 0
    sync._redetect_retry_at = 0.0
    times = {"now": 1000.0}
    monkeypatch.setattr("satsgate_proxy.config_sync.time.monotonic", lambda: times["now"])
    sync._note_redetect(False)
    assert sync._redetect_failures == 1
    assert sync._redetect_retry_at == 1060.0
    assert sync._redetect_ready() is False
    times["now"] = 1060.0
    assert sync._redetect_ready() is True
    sync._note_redetect(False)
    assert sync._redetect_retry_at == 1360.0
    times["now"] = 1360.0
    sync._note_redetect(False)
    assert sync._redetect_retry_at == 2260.0
    times["now"] = 2260.0
    sync._note_redetect(False)
    assert sync._redetect_retry_at == 3160.0
    sync._note_redetect(True)
    assert sync._redetect_failures == 0
    assert sync._redetect_retry_at == 0.0
