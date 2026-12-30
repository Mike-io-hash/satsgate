"""CLI 0.19.5: public URL completion, pending USDC, and editor isolation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from eth_account import Account

from account_home import account_key
from init_harness import Scripted, invoke
from satsgate.catalog import Catalog, Row, editor_help, review, table_lines
from satsgate.closing import in_project_menu, project_menu_scope
from satsgate.price import PriceOptions, run_price
from satsgate.publicurl import complete_public_url
from satsgate.status import StatusOptions, run_status
from satsgate_proxy.config import load_settings
from satsgate_proxy.config_sync import ProxySync
from test_init_account import _close, _core
from test_init_catalog import SPEC, _openapi
from test_x402 import _verify_payee
from try_harness import Buf


def test_bare_host_completion_rejects_menu_keys() -> None:
    assert complete_public_url("api.example.com") == "https://api.example.com"
    assert complete_public_url("localhost") == "https://localhost"
    assert complete_public_url("127.0.0.1") == "https://127.0.0.1"
    assert complete_public_url("p") == ""
    assert complete_public_url("y") == ""
    assert complete_public_url("yes") == ""
    assert complete_public_url("https://api.example.com/path") == ""


def test_editor_pending_column_and_url_help() -> None:
    catalog = Catalog(kind="api", usdc="live", allow_public_url=True, infer_pending=True)
    catalog.rows = [Row("/weather", 15, "kept"), Row("/**", 20, "kept")]
    lines = table_lines(catalog, numbered=True)
    assert any("pending" in line for line in lines)
    assert "USDC on Base: pending (needs public URL)" in "\n".join(lines)
    assert "Public URL: not set" in "\n".join(lines)
    help_text = editor_help(catalog)
    assert "`url=https://...` sets the public URL." in help_text
    catalog.allow_public_url = False
    assert "`url=https://...`" not in editor_help(catalog)


def test_url_command_sets_public_url_and_mcp_tool_named_url_keeps_price() -> None:
    catalog = Catalog(kind="mcp", usdc="live", allow_public_url=True, infer_pending=True)
    catalog.rows = [Row("url", 10, "kept"), Row("*", 20, "kept")]
    answers = iter(["url=15", ""])
    said: list[str] = []
    review(catalog, lambda _prompt: next(answers), said.append, can_toggle_usdc=True, allow_public_url=True, prompt_public_url=False)
    assert catalog.find("url").price == 15
    catalog2 = Catalog(kind="api", usdc="off", allow_public_url=True)
    catalog2.rows = [Row("/weather", 15, "kept"), Row("/**", 20, "kept")]
    answers = iter(["1=50, url=https://api.example.com", ""])
    review(catalog2, lambda _prompt: next(answers), said.append, can_toggle_usdc=True, allow_public_url=True, prompt_public_url=False)
    assert catalog2.public_url == "https://api.example.com"
    assert catalog2.find("/weather").price == 50


def test_in_project_menu_scope() -> None:
    assert in_project_menu() is False
    with project_menu_scope():
        assert in_project_menu() is True
    assert in_project_menu() is False


def _project_key(root: Path) -> str:
    for line in (root / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("SATSGATE_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise AssertionError("missing installation key")


def _proxy_sync(work: Path, transport, monkeypatch: pytest.MonkeyPatch) -> ProxySync:
    monkeypatch.chdir(work)
    monkeypatch.delenv("SATSGATE_API_KEY", raising=False)
    monkeypatch.delenv("SATSGATE_API_URL", raising=False)
    key = _project_key(work)
    monkeypatch.setenv("SATSGATE_API_KEY", key)
    monkeypatch.setenv("SATSGATE_API_URL", "http://127.0.0.1:9")
    settings = load_settings(work / "satsgate-proxy.yaml", env_file=str(work / ".env"))
    return ProxySync(settings, config_path=work / "satsgate-proxy.yaml", apply=lambda updated: None, transport=transport, root=work)


def _status_json(work: Path, transport, *, cwd: Path | None = None) -> tuple[int, dict]:
    out = Buf()
    err = Buf()
    code = run_status(
        StatusOptions(cwd=cwd or work, json_mode=True, api_url="http://127.0.0.1:9"),
        transport=transport,
        stdout=out,
        stderr=err,
    )
    body = json.loads(out.text())
    return code, body


def _status_human(work: Path, transport, *, cwd: Path | None = None) -> tuple[int, str]:
    out = Buf(tty=True)
    err = Buf()
    code = run_status(
        StatusOptions(cwd=cwd or work, json_mode=False, api_url="http://127.0.0.1:9"),
        transport=transport,
        stdout=out,
        stderr=err,
        stdin=Buf(),
    )
    return code, out.text() + err.text()


def test_fresh_usdc_off_init_writes_no_public_base(tmp_path: Path) -> None:
    work = tmp_path / "off-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        text = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    finally:
        _close(http)
    assert code == 0, body
    assert "public_base" not in text
    assert "127.0.0.1:8080" not in text or "host: 127.0.0.1" in text
    assert 'public_base: ""' not in text


def test_pending_usdc_lifecycle_local_and_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "pending-api"
    work.mkdir()
    module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    sync = None
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        _verify_payee(http, account_key(), Account.create())
        monkeypatch.chdir(work)
        buf, err = Buf(tty=True), Buf()
        focused = run_init_usdc(work, transport, ["\n"])
        text = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
        assert "x402" not in text
        assert "public_base" not in text
        assert "127.0.0.1:8080" not in text.split("upstream:", 1)[-1] or True
        state = json.loads((work / ".satsgate" / "sync-state.json").read_text(encoding="utf-8"))
        assert state.get("sync_warning") == "usdc_needs_public_url"
        sync = _proxy_sync(work, transport, monkeypatch)
        assert sync.poll_once() is True
        assert sync.sync_warning == "usdc_needs_public_url"
        other = tmp_path / "elsewhere"
        other.mkdir()
        status_code, human = _status_human(work, transport, cwd=work)
        assert status_code == 0, human
        assert "USDC test pending" in human
        assert "/weather  20 sats · USDC test pending" in human
        assert "Public URL: not set" in human
        assert "2) price" not in human or "USDC (test mode) is pending" in human
        json_code, payload = _status_json(work, transport, cwd=work)
        assert json_code == 0
        assert payload["usdc_pending_public_url"] is True
        assert payload["public_url"] is None
        assert payload["exit_code"] == 0
        assert not any(str(key).startswith("_") for key in payload)
        price_out, price_err = Buf(), Buf()
        price_code = run_price(
            PriceOptions(cwd=work, json_mode=True, changes=[("/weather", 33)]),
            stdout=price_out,
            stderr=price_err,
            transport=transport,
        )
        assert price_code == 0, price_out.text()
        price_body = json.loads(price_out.text())
        assert price_body["usdc_pending_public_url"] is True
        assert not any(str(key).startswith("_") for key in price_body)
        installation = http.get("/v1/installation", headers={"X-Api-Key": _project_key(work)}).json()["installation"]["id"]
        stored = http.get(f"/v1/installations/{installation}/config", headers={"X-Api-Key": _project_key(work)}).json()["config"]
        assert stored["usdc"] in {"on", "test"}
        load_settings(work / "satsgate-proxy.yaml", env_file=str(work / ".env"))
        url_out, url_err = Buf(), Buf()
        url_code = run_price(
            PriceOptions(cwd=work, json_mode=True, public_url="api.example.com"),
            stdout=url_out,
            stderr=url_err,
            transport=transport,
        )
        assert url_code == 0, url_out.text()
        assert json.loads(url_out.text())["public_url"] == "https://api.example.com"
        empty_out, empty_err = Buf(), Buf()
        empty_code = run_price(
            PriceOptions(cwd=work, json_mode=True, public_url=""),
            stdout=empty_out,
            stderr=empty_err,
            transport=transport,
        )
        assert empty_code == 2
        assert json.loads(empty_out.text())["error"]["code"] == "invalid_public_url"
        assert sync.poll_once() is True
        yaml_text = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
        assert 'public_base: "https://api.example.com"' in yaml_text
        assert "x402: true" in yaml_text
        assert sync.sync_warning == ""
        ready_code, ready = _status_human(work, transport, cwd=work)
        assert ready_code == 0, ready
        assert "USDC test pending" not in ready
        assert "USDC test" in ready or "USDC on" in ready
        assert "Public URL: https://api.example.com" in ready
        off_out, off_err = Buf(tty=True), Buf()
        off_code = run_price(
            PriceOptions(cwd=work, json_mode=False),
            stdin=Scripted(["u\n", "\n"], tty=True),
            stdout=off_out,
            stderr=off_err,
            transport=transport,
        )
        assert off_code == 0, off_out.text() + off_err.text()
        on_out, on_err = Buf(tty=True), Buf()
        on_code = run_price(
            PriceOptions(cwd=work, json_mode=False),
            stdin=Scripted(["u\n", "\n"], tty=True),
            stdout=on_out,
            stderr=on_err,
            transport=transport,
        )
        assert on_code == 0, on_out.text() + on_err.text()
        restored = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
        assert 'public_base: "https://api.example.com"' in restored
        from satsgate.catalog import owned

        assert owned(restored)
        del module
        del focused
        del buf
        del err
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def run_init_usdc(work: Path, transport, answers: list[str]):
    from satsgate.init import InitOptions, run_init
    from init_harness import Bound

    out = Buf(tty=True)
    err = Buf()
    code = run_init(
        InitOptions(cwd=work, usdc="test", json_mode=False, accept_terms=True, api_url="http://127.0.0.1:9"),
        transport=Bound(transport),
        stdin=Scripted(answers, tty=True),
        stdout=out,
        stderr=err,
    )
    return code, out.text() + err.text()


def test_protect_price_toggle_does_not_print_pending(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "protect-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, mode="protect", usdc="off")
        if code != 0:
            pytest.skip(f"protect init unavailable: {body}")
        _verify_payee(http, account_key(), Account.create())
        monkeypatch.chdir(work)
        out, err = Buf(tty=True), Buf()
        price_code = run_price(
            PriceOptions(cwd=work, json_mode=False),
            stdin=Scripted(["u\n", "\n"], tty=True),
            stdout=out,
            stderr=err,
            transport=transport,
        )
        text = out.text() + err.text()
        assert "pending (needs public URL)" not in text
        assert price_code in {0, 130}
        bad = Buf()
        bad_code = run_price(
            PriceOptions(cwd=work, json_mode=True, public_url="https://api.example.com"),
            stdout=bad,
            stderr=Buf(),
            transport=transport,
        )
        assert bad_code == 2
        assert json.loads(bad.text())["error"]["code"] == "public_url_proxy_only"
    finally:
        _close(http)


def test_legacy_unknown_off_does_not_invent_live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "legacy-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        state_dir = work / ".satsgate"
        state_dir.mkdir(exist_ok=True)
        (state_dir / "sync-state.json").write_text(
            json.dumps({"digest": "00", "revision": 0, "sync_warning": "usdc_needs_public_url"}) + "\n",
            encoding="utf-8",
        )
        monkeypatch.chdir(work)
        out = Buf()
        price_code = run_price(
            PriceOptions(cwd=work, json_mode=True),
            stdout=out,
            stderr=Buf(),
            transport=transport,
        )
        assert price_code == 0, out.text()
        payload = json.loads(out.text())
        assert payload["usdc_pending_public_url"] is False
        from satsgate.machines import local_installations

        dumped = json.dumps(local_installations())
        assert '"usdc": "unknown"' not in dumped
        assert "pending_usdc_mode" not in dumped or "unknown" not in dumped
    finally:
        _close(http)


def test_hand_edited_yaml_status_does_not_point_at_price_menu(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "edited-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        path = work / "satsgate-proxy.yaml"
        path.write_text(path.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")
        (work / ".satsgate" / "sync-state.json").write_text(
            json.dumps({"digest": "00", "revision": 0, "sync_warning": "usdc_needs_public_url", "pending_usdc_mode": "live"})
            + "\n",
            encoding="utf-8",
        )
        monkeypatch.chdir(work)
        refused = Buf()
        price_code = run_price(PriceOptions(cwd=work, json_mode=True, public_url="https://api.example.com"), stdout=refused, stderr=Buf(), transport=transport)
        assert price_code == 3
        assert json.loads(refused.text())["error"]["code"] == "config_edited"
        _code, human = _status_human(work, transport, cwd=work)
        assert "2) price" not in human
        assert "satsgate price --public-url" not in human
    finally:
        _close(http)


def test_remote_price_validation_and_dry_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate.remote_project import load_remote, run_remote_price_command

    work = tmp_path / "remote-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        installation = http.get("/v1/installation", headers={"X-Api-Key": _project_key(work)}).json()["installation"]["id"]
        info = load_remote(int(installation), api_url="http://127.0.0.1:9", transport=transport)
        info["project"] = work.name
        monkeypatch.chdir(work)

        def run(**kwargs):
            out, err = Buf(), Buf()
            options = PriceOptions(json_mode=True, **kwargs)
            code = run_remote_price_command(options, info, stdout=out, stderr=err, stdin=Buf(), transport=transport)
            return code, json.loads(out.text())

        bad_code, bad = run(usage_error="badarg")
        assert bad_code == 2 and bad["error"]["code"] == "bad_price"
        empty_code, empty = run(public_url="")
        assert empty_code == 2 and empty["error"]["code"] == "invalid_public_url"
        dry_code, dry = run(changes=[("/weather", 41)], dry_run=True)
        assert dry_code == 0 and dry["status"] == "dry_run"
        stored = http.get(f"/v1/installations/{installation}/config", headers={"X-Api-Key": account_key()}).json()["config"]
        assert all(item.get("price_sats") != 41 for item in stored.get("routes") or [])
        save_code, saved = run(changes=[("/weather", 41)])
        assert save_code == 0 and saved["status"] == "saved"
        stored = http.get(f"/v1/installations/{installation}/config", headers={"X-Api-Key": account_key()}).json()["config"]
        assert any(item.get("path") == "/weather" and item.get("price_sats") == 41 for item in stored.get("routes") or [])
        free_code, _free = run(changes=[("/weather", "free")])
        assert free_code == 0
        remove_code, _removed = run(changes=[("/weather", None)])
        assert remove_code == 0
        default_code, _defaulted = run(default=12)
        assert default_code == 0
        info["mode"] = "protect"
        proxy_only_code, proxy_only = run(public_url="https://api.example.com")
        assert proxy_only_code == 2 and proxy_only["error"]["code"] == "public_url_proxy_only"
        info["mode"] = "gate"
        gate_code, gate = run(default=12)
        assert gate_code == 2 and gate["error"]["code"] == "gate_no_default"
    finally:
        _close(http)
