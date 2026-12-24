"""Correction round 1 for PR 3: checksum, first sync, redetect prices, and notices."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx
import pytest
from init_harness import Scripted, invoke
from satsgate import catalog as price_table
from satsgate.price import PriceOptions, run_price
from satsgate.ui import Ui
from satsgate_proxy.config import load_settings
from satsgate_proxy.config_sync import ProtectSync, ProxySync
from satsgate_sdk.config_sync import PriceSync
from satsgate_sdk.prices import PriceList
from test_init_account import _close, _core
from test_init_catalog import SPEC, _openapi
from try_harness import Buf

@pytest.fixture(autouse=True)
def _quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")
    monkeypatch.delenv("SATSGATE_INSTALLATIONS_MAX_PER_MACHINE", raising=False)
    monkeypatch.delenv("SATSGATE_MACHINES_MAX_PER_ACCOUNT", raising=False)


def _project_key(root: Path) -> str:
    for line in (root / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("SATSGATE_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise AssertionError("missing installation key")


def _drop_state(root: Path) -> None:
    path = root / ".satsgate" / "sync-state.json"
    if path.exists():
        path.unlink()


def _installation(http, key: str) -> int:
    response = http.get("/v1/installation", headers={"X-Api-Key": key})
    assert response.status_code == 200, response.text
    return int(response.json()["installation"]["id"])


def _stored(http, key: str, installation: int) -> dict:
    return http.get(f"/v1/installations/{installation}/config", headers={"X-Api-Key": key}).json()


class _Holder:
    def __init__(self, table: PriceList) -> None:
        self.prices = table if table.kind == "api" else None
        self.tool_prices = table if table.kind == "mcp" else None
        self.usdc = table.usdc
        self.settings = None


def _proxy_sync(work: Path, transport, monkeypatch: pytest.MonkeyPatch) -> ProxySync:
    monkeypatch.chdir(work)
    monkeypatch.delenv("SATSGATE_API_KEY", raising=False)
    monkeypatch.delenv("SATSGATE_API_URL", raising=False)
    key = _project_key(work)
    monkeypatch.setenv("SATSGATE_API_KEY", key)
    monkeypatch.setenv("SATSGATE_API_URL", "http://127.0.0.1:9")
    settings = load_settings(work / "satsgate-proxy.yaml", env_file=str(work / ".env"))
    return ProxySync(
        settings,
        config_path=work / "satsgate-proxy.yaml",
        apply=lambda updated: None,
        transport=transport,
        root=work,
    )


def test_remote_price_keeps_checksum_and_price_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "owned-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    sync = None
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        sync = _proxy_sync(work, transport, monkeypatch)
        assert sync.poll_once() is True
        key = _project_key(work)
        installation = _installation(http, key)
        current = _stored(http, key, installation)["config"]
        current["routes"] = [{"path": "/weather", "price_sats": 33}]
        saved = http.put(
            f"/v1/installations/{installation}/config",
            headers={"X-Api-Key": key},
            json={"config": current, "summary": "33 sats on /weather"},
        )
        assert saved.status_code == 200, saved.text
        assert sync.poll_once() is True
        text = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
        assert "# init-checksum:" in text
        assert "# satsgate-proxy config written by `satsgate init`." in text
        assert price_table.owned(text)
        buf, err = Buf(), Buf()
        code = run_price(
            PriceOptions(cwd=work, changes=[("/weather", 25)], json_mode=True),
            stdout=buf,
            stderr=err,
            transport=transport,
        )
        assert code == 0, buf.text() + err.text()
        assert "price_sats: 25" in (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def test_manual_edit_before_first_proxy_sync_is_uploaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "edit-first"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    sync = None
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        state = work / ".satsgate" / "sync-state.json"
        assert state.is_file()
        _drop_state(work)
        path = work / "satsgate-proxy.yaml"
        path.write_text(path.read_text(encoding="utf-8").replace("price_sats: 20", "price_sats: 44", 1), encoding="utf-8")
        sync = _proxy_sync(work, transport, monkeypatch)
        assert sync.poll_once() is True
        assert "price_sats: 44" in path.read_text(encoding="utf-8")
        key = _project_key(work)
        stored = _stored(http, key, _installation(http, key))["config"]
        assert 44 in [item["price_sats"] for item in stored["routes"]]
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def test_remote_change_while_proxy_stopped_is_applied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "remote-first"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    sync = None
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        _drop_state(work)
        key = _project_key(work)
        installation = _installation(http, key)
        current = _stored(http, key, installation)["config"]
        current["routes"] = [
            {"path": item["path"], "price_sats": 33 if item["path"] == "/weather" else item["price_sats"]}
            for item in current["routes"]
        ]
        saved = http.put(
            f"/v1/installations/{installation}/config",
            headers={"X-Api-Key": key},
            json={"config": current, "summary": "remote 33"},
        )
        assert saved.status_code == 200, saved.text
        path = work / "satsgate-proxy.yaml"
        earlier = int(saved.json().get("updated_at") or time.time()) - 5
        os.utime(path, (earlier, earlier))
        sync = _proxy_sync(work, transport, monkeypatch)
        assert sync.poll_once() is True
        assert "price_sats: 33" in path.read_text(encoding="utf-8")
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def test_init_and_price_record_the_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "digest-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        state = json.loads((work / ".satsgate" / "sync-state.json").read_text(encoding="utf-8"))
        assert state.get("digest")
        buf, err = Buf(), Buf()
        code = run_price(
            PriceOptions(cwd=work, changes=[("/weather", 25)], json_mode=True),
            stdout=buf,
            stderr=err,
            transport=transport,
        )
        assert code == 0, buf.text() + err.text()
        again = json.loads((work / ".satsgate" / "sync-state.json").read_text(encoding="utf-8"))
        assert again.get("digest") and again["digest"] != state["digest"]
    finally:
        _close(http)


def _prepare_prices(work: Path, transport, http, monkeypatch: pytest.MonkeyPatch, mode: str) -> tuple[str, int]:
    origin, _seen = _openapi(SPEC)
    code, body, _out, err = invoke(work, transport, mode=mode, accept_terms=True, usdc="off", upstream=origin)
    assert code == 0, body or err
    monkeypatch.chdir(work)
    monkeypatch.delenv("SATSGATE_API_KEY", raising=False)
    monkeypatch.delenv("SATSGATE_API_URL", raising=False)
    key = _project_key(work)
    monkeypatch.setenv("SATSGATE_API_KEY", key)
    monkeypatch.setenv("SATSGATE_API_URL", "http://127.0.0.1:9")
    return key, _installation(http, key)


def test_protect_and_sdk_first_sync_keeps_a_manual_edit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        for mode in ("protect", "sdk"):
            work = tmp_path / f"{mode}-edit"
            work.mkdir()
            key, installation = _prepare_prices(work, transport, http, monkeypatch, mode)
            _drop_state(work)
            path = work / "satsgate-prices.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            data["prices"]["/weather"] = 44
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            if mode == "protect":
                sync = ProtectSync(_Holder(PriceList.load(path, sync=False)), prices_path=path, transport=transport, root=work)
                assert sync.poll_once() is True
                sync.close()
            else:
                table = PriceList.load(path, sync=False)
                sync = PriceSync(table, path, key=key, transport=transport)
                assert sync.poll_once() is True
                sync.close()
            assert json.loads(path.read_text(encoding="utf-8"))["prices"]["/weather"] == 44
            stored = _stored(http, key, installation)["config"]
            assert any(item["path"] == "/weather" and item["price_sats"] == 44 for item in stored["routes"])
    finally:
        _close(http)


def test_stored_digest_uploads_edits_and_applies_remote_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "digest-sync"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    sync = None
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        sync = _proxy_sync(work, transport, monkeypatch)
        assert sync.poll_once() is True
        path = work / "satsgate-proxy.yaml"
        path.write_text(path.read_text(encoding="utf-8").replace("price_sats: 20", "price_sats: 44", 1), encoding="utf-8")
        assert sync.poll_once() is True
        key = _project_key(work)
        installation = _installation(http, key)
        stored = _stored(http, key, installation)["config"]
        assert any(item["price_sats"] == 44 for item in stored["routes"])
        current = stored
        current["routes"] = [
            {"path": item["path"], "price_sats": 31 if item["path"] == "/weather" else item["price_sats"]}
            for item in current["routes"]
        ]
        saved = http.put(
            f"/v1/installations/{installation}/config",
            headers={"X-Api-Key": key},
            json={"config": current, "summary": "remote 31"},
        )
        assert saved.status_code == 200, saved.text
        assert sync.poll_once() is True
        assert "price_sats: 31" in path.read_text(encoding="utf-8")
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def test_protect_and_sdk_apply_a_remote_change_after_the_file_is_older(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        for mode in ("protect", "sdk"):
            work = tmp_path / f"{mode}-remote"
            work.mkdir()
            key, installation = _prepare_prices(work, transport, http, monkeypatch, mode)
            _drop_state(work)
            current = _stored(http, key, installation)["config"]
            current["routes"] = [
                {"path": item["path"], "price_sats": 33 if item["path"] == "/weather" else item["price_sats"]}
                for item in current["routes"]
            ]
            saved = http.put(
                f"/v1/installations/{installation}/config",
                headers={"X-Api-Key": key},
                json={"config": current, "summary": "remote 33"},
            )
            assert saved.status_code == 200, saved.text
            path = work / "satsgate-prices.json"
            earlier = int(time.time()) - 30
            os.utime(path, (earlier, earlier))
            if mode == "protect":
                sync = ProtectSync(_Holder(PriceList.load(path, sync=False)), prices_path=path, transport=transport, root=work)
                assert sync.poll_once() is True
                sync.close()
            else:
                sync = PriceSync(PriceList.load(path, sync=False), path, key=key, transport=transport)
                assert sync.poll_once() is True
                sync.close()
            assert json.loads(path.read_text(encoding="utf-8"))["prices"]["/weather"] == 33
    finally:
        _close(http)


def test_protect_upload_keeps_service_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "protect-url"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    sync = None
    try:
        key, installation = _prepare_prices(work, transport, http, monkeypatch, "protect")
        before = _stored(http, key, installation)["config"]["service_url"]
        assert before
        path = work / "satsgate-prices.json"
        sync = ProtectSync(_Holder(PriceList.load(path, sync=False)), prices_path=path, transport=transport, root=work)
        assert sync.poll_once() is True
        data = json.loads(path.read_text(encoding="utf-8"))
        data["prices"]["/weather"] = 18
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        assert sync.poll_once() is True
        after = _stored(http, key, installation)["config"]
        assert after["service_url"] == before
        assert after.get("detection")
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def _split(origin, transport):
    class Split(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.host == "127.0.0.1" and request.url.port == 9:
                return transport.handle_request(request)
            return origin.handle_request(request)

    return Split()


def test_remote_redetect_keeps_custom_prices(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "redetect-keep"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    later, _later_seen = _openapi(
        {
            "openapi": "3.1.0",
            "paths": {
                "/weather": {"get": {}},
                "/stats": {"get": {}},
                "/forecast": {"get": {}},
                "/health": {"get": {}},
            },
        }
    )
    sync = None
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        key = _project_key(work)
        installation = _installation(http, key)
        current = _stored(http, key, installation)["config"]
        current["default_price_sats"] = 0
        routes = []
        for item in current["routes"]:
            price = 77 if item["path"] == "/weather" else item["price_sats"]
            routes.append({"path": item["path"], "price_sats": price})
        routes.append({"path": "/secret", "price_sats": 0})
        current["routes"] = routes
        saved = http.put(
            f"/v1/installations/{installation}/config",
            headers={"X-Api-Key": key},
            json={"config": current, "summary": "custom prices"},
        )
        assert saved.status_code == 200, saved.text
        from account_home import account_key

        asked = http.post(f"/v1/installations/{installation}/redetect", headers={"X-Api-Key": account_key()})
        assert asked.status_code == 200, asked.text
        sync = _proxy_sync(work, transport, monkeypatch)
        split = _split(later, transport)
        sync.transport = split
        sync.client.transport = split
        assert sync.poll_once() is True
        stored = _stored(http, key, installation)["config"]
        prices = {item["path"]: item["price_sats"] for item in stored["routes"]}
        assert stored["default_price_sats"] == 0
        assert prices["/weather"] == 77
        assert prices["/health"] == 0
        assert prices["/secret"] == 0
        assert prices["/forecast"] == 0
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def test_failed_redetect_only_updates_detection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "redetect-fail"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    sync = None
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        key = _project_key(work)
        installation = _installation(http, key)
        before = _stored(http, key, installation)["config"]
        from account_home import account_key

        asked = http.post(f"/v1/installations/{installation}/redetect", headers={"X-Api-Key": account_key()})
        assert asked.status_code == 200, asked.text
        sync = _proxy_sync(work, transport, monkeypatch)

        class Down(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                if request.url.host == "127.0.0.1" and request.url.port == 9:
                    return transport.handle_request(request)
                raise httpx.ConnectError("down")

        sync.transport = Down()
        sync.client.transport = Down()
        assert sync.poll_once() is True
        after = _stored(http, key, installation)["config"]
        assert after["routes"] == before["routes"]
        assert after["default_price_sats"] == before["default_price_sats"]
        assert after["detection"] == "pending_unreachable"
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def test_price_live_line_when_proxy_is_not_running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "live-price"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        buf, err = Buf(), Buf()
        code = run_price(
            PriceOptions(cwd=work, changes=[("/weather", 25)], json_mode=True),
            stdout=buf,
            stderr=err,
            transport=transport,
        )
        payload = json.loads(buf.text())
        assert code == 0
        assert payload["restart_required"] is False
        assert payload["restart_command"] is None
    finally:
        _close(http)


def test_plain_mini_card_returns_the_text() -> None:
    text = "Go to Satsgate Dashboard: python -m satsgate"
    assert Ui(color=False).mini_card(text) == [text]
    two = "Go to Satsgate Dashboard: run python -m satsgate outside a project folder\n(inside this folder, python -m satsgate opens the Project Menu, then press d)."
    assert Ui(color=False).mini_card(two) == [two]
    colored = Ui(color=True, unicode=True, width=100).mini_card(two, tone="orange")
    assert "outside a project folder" in colored[1]
    assert len(colored[0]) <= 100


def test_usdc_toggle_turns_live_on_from_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "usdc-off"
    work.mkdir()
    module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        from account_home import account_key
        from eth_account import Account
        from test_x402 import _verify_payee

        _verify_payee(http, account_key(), Account.create())
        monkeypatch.chdir(work)
        buf, err = Buf(tty=True), Buf()
        code = run_price(
            PriceOptions(cwd=work, json_mode=False),
            stdin=Scripted(["u\n", "\n"], tty=True),
            stdout=buf,
            stderr=err,
            transport=transport,
        )
        text = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
        assert code == 0, buf.text() + err.text()
        assert "x402: true" in text
        buf, err = Buf(tty=True), Buf()
        code = run_price(
            PriceOptions(cwd=work, json_mode=False),
            stdin=Scripted(["u\n", "\n"], tty=True),
            stdout=buf,
            stderr=err,
            transport=transport,
        )
        text = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
        assert "x402: true" not in text
    finally:
        _close(http)


def test_pending_card_says_the_proxy_sends_requests(tmp_path: Path) -> None:
    work = tmp_path / "protect-down"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    try:
        refused = httpx.MockTransport(lambda request: (_ for _ in ()).throw(httpx.ConnectError("refused")))
        code, body, out, err = invoke(
            work,
            transport,
            mode="protect",
            accept_terms=True,
            usdc="off",
            json_mode=False,
            origin_url="http://127.0.0.1:8001",
            upstream=refused,
            stdin=Scripted(["\n", "n\n"], tty=True),
            stdout_tty=True,
        )
        shown = out + err
        assert "The proxy sends requests to" in shown
        assert "Requests go to" not in shown
    finally:
        _close(http)
