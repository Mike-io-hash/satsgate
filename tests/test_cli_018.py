"""CLI 0.18.1: global account, projects, dashboard, and the listed UX fixes."""

from __future__ import annotations

import io
import json
import os
import stat
from pathlib import Path

import httpx
import pytest

from account_home import account_env, account_key, save_account
from init_harness import ADDRESS, Scripted, invoke
from satsgate import account_store
from satsgate.accountcmd import AccountOptions, run_account
from satsgate.helpcmd import ENTRIES
from satsgate.projectcmd import ProjectOptions, run_project
from satsgate.status import StatusOptions, _human_lines, _render_status, run_status
from satsgate.ui import Ui, strip_ansi
from test_init_account import _close, _core
from test_cli_0171 import _color


class Buf(io.StringIO):
    def __init__(self, text: str = "", *, tty: bool = False) -> None:
        super().__init__(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def test_account_file_is_private_and_windows_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "Users" / "alex"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    assert account_store.user_dir() == home / ".satsgate"
    account_store.write_account_key("sg_test_account_key_value")
    path = home / ".satsgate" / "account.env"
    assert path.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_symlink_in_user_folder_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "real"
    target.mkdir()
    link = Path.home() / ".satsgate"
    if link.exists():
        return
    link.symlink_to(target)
    with pytest.raises(Exception):
        account_store.read_account_key()


def test_account_file_override_is_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "override.env"
    path.write_text("SATSGATE_ACCOUNT_KEY=sg_override_key_value\n", encoding="utf-8")
    before = path.read_text(encoding="utf-8")
    monkeypatch.setenv("SATSGATE_ACCOUNT_FILE", str(path))
    assert account_store.read_account_key() == "sg_override_key_value"
    with pytest.raises(account_store.AccountFileReadOnly):
        account_store.write_account_key("sg_other")
    assert path.read_text(encoding="utf-8") == before
    out = Buf()
    code = run_account(AccountOptions(action="rotate-key", yes=True, json_mode=True), stdout=out, stderr=Buf())
    body = json.loads(out.getvalue())
    assert code == 3
    assert body["error"]["code"] == "account_file_read_only"
    assert path.read_text(encoding="utf-8") == before


def test_init_writes_project_layout_and_keeps_account_key_out_of_the_folder(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "freight-api"
    work.mkdir()
    try:
        code, body, _out, _err = invoke(work, transport, lightning_address=ADDRESS, project="freight-api")
    finally:
        _close(http)
    assert code == 0, body
    assert account_env().is_file()
    assert not (work / ".satsgate" / "account.env").exists()
    project = json.loads((work / ".satsgate" / "project.json").read_text(encoding="utf-8"))
    assert project["name"] == "freight-api"
    assert (work / ".satsgate" / "project.env").read_text(encoding="utf-8").startswith("SATSGATE_PROJECT_KEY=sgp_")
    assert (work / ".satsgate" / "mode_proxy").is_dir()
    env = (work / ".env").read_text(encoding="utf-8")
    assert "SATSGATE_API_KEY=sgp_" in env
    assert "sg_" not in env
    mapping = json.loads((Path.home() / ".satsgate" / "projects.json").read_text(encoding="utf-8"))
    assert mapping["freight-api"] == str(work.resolve())


def test_legacy_folder_json_asks_and_does_not_choose(tmp_path: Path) -> None:
    work = tmp_path / "old"
    work.mkdir()
    (work / ".satsgate").mkdir()
    (work / ".satsgate" / "account.env").write_text("SATSGATE_ACCOUNT_KEY=sg_legacy_folder_key\n", encoding="utf-8")
    _module, http, transport = _core(tmp_path)
    try:
        code, body, _out, _err = invoke(work, transport, lightning_address=ADDRESS)
    finally:
        _close(http)
    assert code == 3
    assert body["error"]["code"] == "legacy_folder_format"
    assert body["error"]["message"] == (
        "This folder uses the old Satsgate format (one account per folder). "
        "Satsgate now uses one account for all your projects."
    )
    assert body["options"]
    assert (work / ".satsgate" / "account.env").is_file()
    assert not (work / ".satsgate" / "project.json").exists()


def test_legacy_adopt_and_use_global_and_stop(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    opened = http.post("/v1/accounts", json={})
    key = opened.json()["api_key"]
    work = tmp_path / "adopt-me"
    work.mkdir()
    (work / ".satsgate").mkdir()
    (work / ".satsgate" / "account.env").write_text(f"SATSGATE_ACCOUNT_KEY={key}\n", encoding="utf-8")
    try:
        code, body, _out, _err = invoke(
            work, transport, lightning_address=ADDRESS, adopt_folder_account=True, project="adopt-me"
        )
        assert code == 0, body
        assert account_key() == key
        archives = list((work / ".satsgate").glob("legacy-*"))
        assert archives
        assert (archives[0] / "account.env").is_file()

        other = tmp_path / "use-global"
        other.mkdir()
        (other / ".satsgate").mkdir()
        (other / ".satsgate" / "account.env").write_text("SATSGATE_ACCOUNT_KEY=sg_other_legacy_key\n", encoding="utf-8")
        code, body, _out, _err = invoke(
            other, transport, lightning_address=ADDRESS, use_global_account=True, project="use-global"
        )
        assert code == 0, body
        assert account_key() == key
        assert list((other / ".satsgate").glob("legacy-*"))
    finally:
        _close(http)


def test_invalid_project_makes_no_http_call() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(500, json={"ok": False})

    save_account("sg_test_account_key_value")
    for name in ("../x", "has space", "a?b=1"):
        out = Buf()
        code = run_project(
            ProjectOptions(action="create", name=name, json_mode=True, api_url="http://127.0.0.1:9"),
            transport=httpx.MockTransport(handler),
            stdout=out,
            stderr=Buf(),
        )
        body = json.loads(out.getvalue())
        assert code == 2
        assert body["error"]["code"] == "invalid_project"
        assert body["error"]["message"] == account_store.INVALID_PROJECT
    assert calls == []


def test_account_key_needed_when_only_project_key(tmp_path: Path) -> None:
    root = tmp_path / "server"
    root.mkdir()
    (root / ".satsgate").mkdir()
    (root / ".satsgate" / "project.env").write_text("SATSGATE_PROJECT_KEY=sgp_only_project_key\n", encoding="utf-8")
    (root / ".satsgate" / "project.json").write_text(
        '{"name": "server", "id": 1, "account_fingerprint": "", "modes": ["proxy"]}\n', encoding="utf-8"
    )
    out = Buf()
    code = run_project(
        ProjectOptions(action="list", json_mode=True, cwd=root, api_url="http://127.0.0.1:9"),
        stdout=out,
        stderr=Buf(),
    )
    body = json.loads(out.getvalue())
    assert code == 3
    assert body["error"]["code"] == "account_key_needed"


def test_project_flag_errors() -> None:
    from satsgate.context import ContextError, resolve_root

    save_account("sg_test_account_key_value")
    with pytest.raises(ContextError) as missing:
        resolve_root(Path.cwd(), "no-such-project")
    assert missing.value.code == "project_not_found"
    assert missing.value.exit_code == 2
    account_store.write_projects({"weather-mcp": str(Path.home() / "missing-folder")})
    with pytest.raises(ContextError) as unknown:
        resolve_root(Path.cwd(), "weather-mcp")
    assert unknown.value.code == "project_folder_unknown"
    assert unknown.value.exit_code == 3


def test_status_outside_a_project_is_account_scope(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "freight-api"
    work.mkdir()
    try:
        code, _body, _out, _err = invoke(work, transport, lightning_address=ADDRESS, project="freight-api")
        assert code == 0
        out = Buf()
        empty = tmp_path / "elsewhere"
        empty.mkdir()
        status = run_status(
            StatusOptions(cwd=empty, json_mode=True, api_url="http://127.0.0.1:9"),
            transport=transport,
            stdout=out,
            stderr=Buf(),
        )
    finally:
        _close(http)
    body = json.loads(out.getvalue())
    assert status == 0, body
    assert body["scope"] == "account"
    assert body["projects"][0]["name"] == "freight-api"
    assert "usage" in body["projects"][0]


def test_help_lists_project_and_account() -> None:
    names = {entry.name: entry.summary for entry in ENTRIES}
    assert names["project"] == "List, create, configure, rotate keys, or delete projects"
    assert names["account"] == "Show the account and rotate the account key when account.env is on this machine, or this machine's key on a linked machine without account.env."


def test_proxy_stops_cleanly_on_cancelled_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    import satsgate_proxy.__main__ as proxy_main

    def boom(*_args, **_kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(proxy_main.uvicorn.Server, "run", boom)
    from satsgate_proxy.client_ip import CLIENT_IP_LINES

    source = next(iter(CLIENT_IP_LINES))
    monkeypatch.setattr(proxy_main, "load_settings", lambda *a, **k: type("S", (), {
        "host": "127.0.0.1",
        "port": 8080,
        "core_base_url": "http://127.0.0.1:9",
        "api_key": "sgp_test_key_value",
        "upstream_base_url": "http://127.0.0.1:3000",
        "routes": [],
        "inject_headers": [],
        "dotenv_names": [],
        "client_ip_source": source,
    })())
    monkeypatch.setattr(proxy_main, "_bind_listen_socket", lambda *a, **k: None)
    monkeypatch.setattr(proxy_main, "build_app", lambda settings: None)
    monkeypatch.setattr(proxy_main, "self_check", lambda settings: {})
    monkeypatch.setattr(proxy_main, "log_self_check", lambda *a, **k: None)
    err = io.StringIO()
    monkeypatch.setattr(proxy_main.sys, "stderr", err)
    with pytest.raises(SystemExit) as stopped:
        proxy_main.main(["--config", "satsgate-proxy.yaml"])
    assert stopped.value.code == 0
    assert "satsgate-proxy: stopped." in err.getvalue()


def test_proxy_stops_cleanly_on_keyboard_interrupt(monkeypatch: pytest.MonkeyPatch) -> None:
    import satsgate_proxy.__main__ as proxy_main

    def boom(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(proxy_main.uvicorn.Server, "run", boom)
    from satsgate_proxy.client_ip import CLIENT_IP_LINES

    source = next(iter(CLIENT_IP_LINES))
    monkeypatch.setattr(proxy_main, "load_settings", lambda *a, **k: type("S", (), {
        "host": "127.0.0.1",
        "port": 8080,
        "core_base_url": "http://127.0.0.1:9",
        "api_key": "sgp_test_key_value",
        "upstream_base_url": "http://127.0.0.1:3000",
        "routes": [],
        "inject_headers": [],
        "dotenv_names": [],
        "client_ip_source": source,
    })())
    monkeypatch.setattr(proxy_main, "_bind_listen_socket", lambda *a, **k: None)
    monkeypatch.setattr(proxy_main, "build_app", lambda settings: None)
    monkeypatch.setattr(proxy_main, "self_check", lambda settings: {})
    monkeypatch.setattr(proxy_main, "log_self_check", lambda *a, **k: None)
    err = io.StringIO()
    monkeypatch.setattr(proxy_main.sys, "stderr", err)
    with pytest.raises(SystemExit) as stopped:
        proxy_main.main(["--config", "satsgate-proxy.yaml"])
    assert stopped.value.code == 0
    assert "satsgate-proxy: stopped." in err.getvalue()


def test_cyan_cards_on_color_and_plain_without_ansi(monkeypatch: pytest.MonkeyPatch) -> None:
    _color(monkeypatch)
    ui = Ui(color=True, unicode=True, width=80)
    rows = ui.card("Account", ["Prepaid balance: 0 sats"], tone="cyan")
    painted = "\n".join(rows)
    assert "\x1b[1;36m" in painted
    plain = Ui()
    assert plain.card("Account", ["Prepaid balance: 0 sats"], tone="cyan") == ["Prepaid balance: 0 sats"]
    assert "\x1b[" not in "\n".join(plain.card("Account", ["Prepaid balance: 0 sats"], tone="cyan"))
    assert strip_ansi(painted).startswith("╭")


def test_global_panel_color_keeps_account_lines_inside_the_card() -> None:
    body = {
        "error": None,
        "scope": "account",
        "account": {"key_preview": "sg_…test", "alert_email": None},
        "balance_sats": 12,
        "quota": {"free_unlocks_left": 480, "resets_at": "2027-01-01T00:00:00Z"},
        "projects": [
            {
                "name": "freight-api",
                "modes": ["proxy"],
                "kind": "api",
                "live": False,
                "path": "/tmp/freight-api",
                "usage": {"free_unlocks": 1, "paid_unlocks": 0},
            }
        ],
    }
    ui = Ui(color=True, unicode=True, width=80)
    painted = strip_ansi("\n".join(_render_status(ui, body)))
    assert "Account" in painted
    assert "This machine sgm_" not in painted
    account_card, _, rest = painted.partition("Projects")
    assert "Prepaid balance:" in account_card
    assert "Free unlocks this month:" in account_card
    assert "Alerts email:" in account_card
    assert "Prepaid balance:" not in rest
    assert "Free unlocks this month:" not in rest
    assert "Alerts email:" not in rest
    assert painted.count("Projects") == 1
    plain = "\n".join(_human_lines(body))
    assert "\x1b[" not in plain
    assert "Free unlocks this month:" in plain
    assert "Alerts email:" in plain
    assert "Projects" in plain


def test_init_does_not_announce_account_before_it_exists(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    notices = (
        "Account: a new free Satsgate account was created",
        "Your Satsgate account key is saved in",
    )
    try:
        cancelled = tmp_path / "cancelled"
        cancelled.mkdir()
        code, _body, out, err = invoke(
            cancelled,
            transport,
            json_mode=False,
            stdout_tty=True,
            lightning_address=None,
            framework="none",
            mode="proxy",
            kind="api",
            stdin=Scripted([ADDRESS + "\n", "n\n", "\n"], tty=True),
        )
        text = out + err
        assert code == 0, text
        for notice in notices:
            assert notice not in text
        assert not account_env().exists()

        missing = tmp_path / "missing-address"
        missing.mkdir()

        def gone(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(404)

        code, _body, out, err = invoke(
            missing,
            transport,
            json_mode=False,
            stdout_tty=True,
            lightning_address="ghost@wallet.example",
            framework="none",
            mode="proxy",
            kind="api",
            lnurl=httpx.MockTransport(gone),
            stdin=Scripted(["\n"], tty=True),
        )
        text = out + err
        assert code == 2, text
        for notice in notices:
            assert notice not in text
        assert not account_env().exists()
    finally:
        _close(http)


def test_project_flag_without_a_command_opens_the_menu_on_a_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from satsgate.__main__ import run

    save_account("sg_test_account_key_value")
    folder = tmp_path / "freight-api"
    folder.mkdir()
    (folder / ".satsgate").mkdir()
    (folder / ".satsgate" / "project.json").write_text(
        '{"name": "freight-api", "id": 1, "account_fingerprint": "", "modes": ["proxy"]}\n',
        encoding="utf-8",
    )
    account_store.register_project("freight-api", folder)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    stdin = Buf("\n", tty=True)
    stdout = Buf(tty=True)
    stderr = Buf(tty=True)
    monkeypatch.setattr("sys.stdin", stdin)
    monkeypatch.setattr("sys.stdout", stdout)
    monkeypatch.setattr("sys.stderr", stderr)
    code = run(["--project", "freight-api"])
    text = stdout.getvalue() + stderr.getvalue()
    assert code == 0, text
    assert "PROJECT MENU · freight-api" in text
    assert "Mode proxy (API) · this machine" in text
    assert "sgm_" not in text
    assert "Choose an option" in text


def test_interactive_price_uses_cards_in_color_and_plain_without_ansi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from satsgate import catalog as price_table
    from satsgate.price import PriceOptions, run_price

    def write_config(folder: Path) -> None:
        table = price_table.new_catalog("api")
        price_table.apply_change(table, "/weather", 15, source="detected")
        text = price_table.render(
            table,
            api_url="https://api.satsgate.org",
            upstream="http://127.0.0.1:3000",
            public_base="http://127.0.0.1:8080",
            config="satsgate-proxy.yaml",
            start="satsgate-proxy --config satsgate-proxy.yaml",
        )
        (folder / "satsgate-proxy.yaml").write_text(text, encoding="utf-8")

    color_dir = tmp_path / "color"
    color_dir.mkdir()
    write_config(color_dir)
    _color(monkeypatch)
    stdout = Buf(tty=True)
    stderr = Buf(tty=True)
    code = run_price(
        PriceOptions(cwd=color_dir),
        stdout=stdout,
        stderr=stderr,
        stdin=Buf("/weather 20\n\n", tty=True),
    )
    painted = stdout.getvalue()
    plain = strip_ansi(painted)
    assert code == 0, painted + stderr.getvalue()
    assert "\x1b[1;36m" in painted
    assert "\x1b[1;32m" in painted
    assert "Prices" in plain
    assert "Updated prices" in plain
    assert "/weather: 15 sats -> 20 sats" in plain
    assert "Saved in satsgate-proxy.yaml." in plain

    quiet = tmp_path / "plain"
    quiet.mkdir()
    write_config(quiet)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr(
        "satsgate.ui.Ui.for_streams",
        lambda *args, **kwargs: Ui(),
    )
    stdout = Buf(tty=True)
    stderr = Buf(tty=True)
    code = run_price(
        PriceOptions(cwd=quiet),
        stdout=stdout,
        stderr=stderr,
        stdin=Buf("/weather 20\n\n", tty=True),
    )
    text = stdout.getvalue()
    assert code == 0, text + stderr.getvalue()
    assert "\x1b[" not in text
    assert "Prices in satsgate-proxy.yaml" in text
    assert "/weather: 15 sats -> 20 sats" in text
    assert "Updated prices" not in text
    assert "╭" not in text


def test_global_panel_missing_folder_exits_3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing = tmp_path / "gone"
    body = {
        "schema_version": 1,
        "ok": True,
        "status": "ok",
        "exit_code": 0,
        "error": None,
        "scope": "account",
        "account": {"key_preview": "sg_…test"},
        "balance_sats": 0,
        "quota": {"free_unlocks_left": 500, "resets_at": "2027-01-01"},
        "projects": [{"name": "ghost", "path": str(missing), "modes": ["proxy"], "kind": "api", "live": False, "usage": {}}],
    }
    monkeypatch.setattr("satsgate.status._collect", lambda *args, **kwargs: dict(body))
    stdout = Buf(tty=True)
    stderr = Buf(tty=True)
    code = run_status(
        StatusOptions(json_mode=False),
        stdout=stdout,
        stderr=stderr,
        stdin=Buf("1\n\n", tty=True),
    )
    text = stdout.getvalue() + stderr.getvalue()
    assert code == 0, text
    assert "not installed" in text
    assert "init" in text
    assert "&&" not in text


def test_invalid_project_name_is_rejected_before_the_account_key() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(500, json={"ok": False})

    for action in ("create", "payee", "rotate-key", "delete", "status"):
        out = Buf()
        code = run_project(
            ProjectOptions(action=action, name="../evil", json_mode=True, api_url="http://127.0.0.1:9", yes=True),
            transport=httpx.MockTransport(handler),
            stdout=out,
            stderr=Buf(),
        )
        body = json.loads(out.getvalue())
        assert code == 2, body
        assert body["error"]["code"] == "invalid_project"
    assert calls == []
