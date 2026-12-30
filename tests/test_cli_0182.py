"""CLI 0.18.2: Satsgate Dashboard (orange) and Project Menu (cyan), plus the UX fixes."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from account_home import save_account
from satsgate import account_store, invocation, modes
from satsgate import catalog as price_table
from satsgate.accountcmd import _whole_sat_balance
from satsgate.closing import emit_menu, menu_text
from satsgate.context import resolve_root
from satsgate.helpcmd import ENTRIES, PROJECT_MENU_ROWS, payload, rich_project_menu, run_help, run_menu
from satsgate.init import run_init
from satsgate.price import PriceOptions, run_price
from satsgate.projectcmd import _paint_next
from satsgate.projects_view import format_rows, status_label
from satsgate.referral import human_lines, share_command_lines
from satsgate.status import StatusOptions, _dashboard_plain, _missing_account_message, _render_status, run_status
from satsgate.trial import _NEXT_API, _next_human
from satsgate.ui import Ui, strip_ansi
from init_harness import ADDRESS, options


class _TTY(io.StringIO):
    def __init__(self, text: str = "", *, tty: bool = True) -> None:
        super().__init__(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def _color(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("satsgate.ui.Ui.for_streams", lambda *args, **kwargs: Ui(color=True, unicode=True, width=80))


def _project(folder: Path, name: str = "freight-api") -> None:
    state = folder / ".satsgate"
    state.mkdir(parents=True, exist_ok=True)
    (state / "project.json").write_text(
        json.dumps({"name": name, "id": 1, "account_fingerprint": "", "modes": ["proxy"]}) + "\n",
        encoding="utf-8",
    )


def _client_info(**overrides: object) -> dict:
    info = {
        "client_id": 7,
        "payee_lightning_address": "merchant@pay.example",
        "payee_evm_verified": True,
        "payee_flagged": False,
        "payee_evm_address": "0xA3B0123456789064ae",
        "payee_evm_kind": "eoa",
        "suspended": False,
        "terms_url": "https://satsgate.org/terms",
        "alert_email": "owner@example.com",
        "alert_email_status": "confirmed",
        "quota_remaining": 420,
        "quota_resets_at": "2027-01-01T00:00:00Z",
        "balance_sats": 1400,
        "balance_msat": 1_400_000,
        "projects": [
            {"name": "freight-api", "live_sites_count": 0, "usage": {"free_unlocks": 0, "paid_unlocks": 0}},
            {"name": "shop", "live_sites_count": 1, "usage": {"free_unlocks": 0, "paid_unlocks": 0}},
        ],
    }
    info.update(overrides)
    return info


class _Client:
    def __init__(self, info: dict) -> None:
        self.info = info

    def get_client(self) -> dict:
        return self.info

    def close(self) -> None:
        return None


def _panel(**overrides: object) -> dict:
    body = {
        "error": None,
        "scope": "account",
        "account": {"key_preview": "sg_…test", "alert_email": "owner@example.com", "alert_email_status": "confirmed"},
        "payee_lightning_address": "merchant@pay.example",
        "balance_msat": 1_400_000,
        "balance_sats": 1400,
        "quota": {"free_unlocks_left": 420, "resets_at": "2027-01-01T00:00:00Z"},
        "usdc": {"payee_verified": True, "payee_flagged": False, "payee_evm_address": "0xA3B0123456789064ae"},
        "projects": [],
    }
    body.update(overrides)
    return body


# --- 3.1 visual identity ---------------------------------------------------


def test_orange_and_cyan_identity_and_plain_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    ui = Ui(color=True, unicode=True, width=80)
    orange = "\n".join(
        ui.card("Welcome to Satsgate", ["1) python -m satsgate init", "See https://satsgate.org/terms"], tone="orange")
    )
    assert "1;38;5;208" in orange
    assert "1;36" not in orange
    banner = "\n".join(ui.banner("SATSGATE DASHBOARD", "Lightning and USDC", tone="orange"))
    assert "1;38;5;208" in banner
    assert "SATSGATE DASHBOARD" in strip_ansi(banner)
    cyan = "\n".join(ui.card("Project", ["1) python -m satsgate status"], tone="cyan"))
    assert "1;36" in cyan
    assert "1;38;5;208" not in cyan
    plain_ui = Ui(color=False)
    lines = ["1) python -m satsgate init", "cd your-project-folder"]
    assert plain_ui.card("Welcome", lines, tone="orange") == lines
    assert plain_ui.banner("SATSGATE DASHBOARD", "subtitle", tone="orange") == ["SATSGATE DASHBOARD", "subtitle"]
    assert "\x1b[" not in "\n".join(plain_ui.mini_card("To open the Satsgate Dashboard, run: python -m satsgate", tone="orange"))

    stream = _TTY(tty=False)
    for environ in ({"NO_COLOR": "1", "TERM": "xterm"}, {"TERM": "dumb"}, {}):
        built = Ui.for_streams(stream, stream, human=True, environ=environ)
        assert built.color is False
        assert built.card("T", lines, tone="orange") == lines
        assert "\x1b[" not in "\n".join(built.banner("SATSGATE DASHBOARD", tone="orange"))
    silent = Ui.for_streams(stream, stream, human=False, environ={"TERM": "xterm"})
    assert silent.color is False
    monkeypatch.delenv("NO_COLOR", raising=False)


def test_commands_cd_and_mkdir_take_the_card_accent() -> None:
    invocation.set_style("module")
    try:
        ui = Ui(color=True, unicode=True, width=80)
        text = "\n".join(
            ui.card(
                "Add",
                ["  cd your-project-folder", "  python -m satsgate init", "  mkdir my-api", "  cd my-api"],
                tone="orange",
            )
        )
        assert "1;38;5;208m  cd your-project-folder" in text or "1;38;5;208mcd your-project-folder" in text
        assert "python -m satsgate init" in text
        visible = strip_ansi(text)
        assert "cd your-project-folder" in visible
        assert "mkdir my-api" in visible
    finally:
        invocation.set_style(None)


# --- 3.2 welcome -----------------------------------------------------------


def test_no_account_welcome_is_not_the_full_menu() -> None:
    invocation.set_style("module")
    try:
        stdout = _TTY()
        stderr = _TTY()
        assert run_menu(stdin=_TTY("1\n"), stdout=stdout, stderr=stderr) == 0
        text = stdout.getvalue()
        assert "No Satsgate account is set up yet." in text
        assert "cd your-project-folder" in text
        assert "python -m satsgate init" in text
        assert "python -m satsgate try" in text
        assert "&&" not in text
        assert "15)" not in text
        assert "topup" not in text
        assert stderr.getvalue() == ""
        plain = _TTY(tty=False)
        assert run_menu(stdin=_TTY("\n", tty=False), stdout=plain, stderr=_TTY(tty=False)) == 0
        assert "Satsgate CLI" in plain.getvalue()
        assert "No Satsgate account is set up yet." not in plain.getvalue()
    finally:
        invocation.set_style(None)


def test_welcome_card_is_orange(monkeypatch: pytest.MonkeyPatch) -> None:
    _color(monkeypatch)
    invocation.set_style("module")
    try:
        stdout = _TTY()
        assert run_menu(stdin=_TTY("\n"), stdout=stdout, stderr=_TTY()) == 0
        rendered = stdout.getvalue()
        assert "1;38;5;208" in rendered
        assert "Welcome to Satsgate" in strip_ansi(rendered)
    finally:
        invocation.set_style(None)


# --- 3.3 dashboard ---------------------------------------------------------


def test_dashboard_plain_and_orange_cards() -> None:
    body = _panel(
        projects=[
            {
                "name": "freight-api",
                "modes": ["proxy"],
                "kind": "api",
                "live": False,
                "path": r"C:\Users\joelo\satsgate-freight-api",
                "usage": {"free_unlocks": 0, "paid_unlocks": 0},
                "this_folder": True,
            }
        ]
    )
    plain = "\n".join(_dashboard_plain(body))
    assert plain.startswith("SATSGATE DASHBOARD")
    assert "Lightning Address: merchant@pay.example" in plain
    assert "USDC on Base: on (0xA3B0…064ae)" in plain
    assert "Prepaid balance: 1,400 sats (about 700 paid unlocks)" in plain
    assert "Free unlocks this month:" in plain
    assert "Alerts email: owner@example.com (confirmed)" in plain
    assert "Add a new project" in plain
    assert "cd your-project-folder" in plain
    assert "&&" not in plain
    for key in ("t) topup", "e) email", "r) referral", "u) update", "a) account", "s) site"):
        assert key in plain
    assert "m) machines" in plain
    ui = Ui(color=True, unicode=True, width=80)
    rendered = "\n".join(_render_status(ui, body))
    assert "1;38;5;208" in rendered
    visible = strip_ansi(rendered)
    assert "SATSGATE DASHBOARD" in visible
    assert "1;32m" in rendered  # USDC on is green
    off = _panel(usdc={"payee_verified": False, "payee_flagged": False, "payee_evm_address": None})
    assert "1;31m" in "\n".join(_render_status(ui, off))
    paused = _panel(usdc={"payee_verified": True, "payee_flagged": True, "payee_evm_address": "0xA3B0123456789064ae"})
    assert "USDC on Base: paused" in strip_ansi("\n".join(_render_status(ui, paused)))
    assert "1;33m" in "\n".join(_render_status(ui, paused))


def test_dashboard_shortcuts_and_invalid_m(monkeypatch: pytest.MonkeyPatch) -> None:
    save_account("sg_test_account_key_value")
    body = _panel()
    monkeypatch.setattr("satsgate.status._collect", lambda *args, **kwargs: dict(body))
    calls: list[tuple] = []

    def record(name):
        def run(*args, **kwargs):
            calls.append((name, args, kwargs))
            return 0

        return run

    monkeypatch.setattr("satsgate.topup.run_topup", record("topup"))
    monkeypatch.setattr("satsgate.emailcmd.run_email", record("email"))
    monkeypatch.setattr("satsgate.referral.run_referral", record("referral"))
    monkeypatch.setattr("satsgate.accountcmd.run_account", record("account"))
    monkeypatch.setattr("satsgate.sitecmd.run_site", record("site"))
    monkeypatch.setattr("satsgate.update.run", record("update"))
    monkeypatch.setattr("satsgate.usdccmd.run_usdc", record("usdc"))
    monkeypatch.setattr(
        "satsgate.machinescmd._list_payload",
        lambda *args, **kwargs: (200, {"ok": True, "machines": [], "pending_links": []}),
    )
    monkeypatch.setattr("satsgate.machines.maybe_register_existing", lambda *args, **kwargs: None)

    def press(answer: str) -> int:
        calls.clear()
        return run_status(
            StatusOptions(json_mode=False),
            stdout=_TTY(),
            stderr=_TTY(),
            stdin=_TTY(answer),
        )

    assert press("t\n") == 0 and calls[0][0] == "topup"
    assert press("e\n") == 0 and calls[0][0] == "email"
    assert press("r\n") == 0 and calls[0][0] == "referral"
    assert press("a\n") == 0 and calls[0][0] == "account"
    assert press("s\n") == 0 and calls[0][0] == "site"
    assert press("c\n") == 0 and calls[0][0] == "usdc"
    assert press("usdc\n") == 0 and calls[0][0] == "usdc"
    assert press("u\n") == 0 and calls[0][0] == "update"
    assert calls[0][1][0].no_files is True
    stdout = _TTY()
    stderr = _TTY()
    code = run_status(StatusOptions(json_mode=False), stdout=stdout, stderr=stderr, stdin=_TTY("m\n\n"))
    text = stdout.getvalue() + stderr.getvalue()
    assert code == 0, text
    assert "MACHINES" in text or "machines" in text.lower()
    assert stderr.getvalue().count("Choose m/t/e/r/u/a/s/c/f") >= 1


def test_dashboard_opens_project_menu_and_missing_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    folder = tmp_path / "freight-api"
    folder.mkdir()
    save_account("sg_test_account_key_value", folder)
    _project(folder)
    body = _panel(
        projects=[{"name": "freight-api", "path": str(folder), "modes": ["proxy"], "kind": "api", "live": False, "usage": {}}]
    )
    monkeypatch.setattr("satsgate.status._collect", lambda *args, **kwargs: dict(body))
    seen: list[str] = []

    def fake_status(options, **kwargs):
        seen.append(str(Path.cwd()))
        return 0

    monkeypatch.setattr("satsgate.status.run_status", fake_status)
    previous = Path.cwd()
    stdout = _TTY()
    try:
        # Dashboard, pick project 1, Project Menu option 1 (status), then Enter to leave.
        assert run_status(StatusOptions(json_mode=False), stdout=stdout, stderr=_TTY(), stdin=_TTY("1\n1\n\n")) == 0
        assert seen == [str(folder)]
        assert "PROJECT MENU · freight-api" in stdout.getvalue()
    finally:
        import os

        os.chdir(previous)
    missing = _panel(
        projects=[{"name": "ghost", "path": str(tmp_path / "gone"), "modes": ["proxy"], "kind": "api", "live": False, "usage": {}}]
    )
    monkeypatch.setattr("satsgate.status._collect", lambda *args, **kwargs: dict(missing))
    stdout = _TTY()
    code = run_status(StatusOptions(json_mode=False), stdout=stdout, stderr=_TTY(), stdin=_TTY("1\n\n"))
    text = stdout.getvalue()
    assert code == 0, text
    assert "not installed" in text
    assert "init" in text
    assert "&&" not in text


def test_status_json_account_scope_keeps_key_order(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    save_account("sg_test_account_key_value")
    monkeypatch.setattr("satsgate.status._client", lambda *args, **kwargs: _Client(_client_info(projects=[])))
    stdout = io.StringIO()
    code = run_status(
        StatusOptions(json_mode=True, cwd=tmp_path, api_url="https://api.satsgate.org"),
        stdout=stdout,
        stderr=io.StringIO(),
        stdin=io.StringIO(),
    )
    body = json.loads(stdout.getvalue())
    assert code == 0, body
    keys = list(body)
    assert keys.index("payee_lightning_address") < keys.index("usdc")
    assert body["payee_lightning_address"] == "merchant@pay.example"
    assert body["usdc"]["payee_verified"] is True
    assert body["usdc"]["payee_evm_address"] == "0xA3B0123456789064ae"
    assert body["scope"] == "account"
    assert "_panel_rows" not in body
    assert keys[-1] == "menu_command"


# --- 3.4 project menu ------------------------------------------------------


def test_project_menu_is_eight_cyan_options(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    folder = tmp_path / "freight-api"
    folder.mkdir()
    _project(folder, "freight-api")
    save_account("sg_test_account_key_value", folder)
    (folder / ".satsgate" / "project.json").write_text(
        json.dumps({"name": "freight-api", "id": 1, "account_fingerprint": "", "modes": ["proxy"]}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(folder)
    invocation.set_style("module")
    try:
        stdout = _TTY()
        stderr = _TTY()
        assert run_menu(stdin=_TTY("\n"), stdout=stdout, stderr=stderr) == 0
        text = stdout.getvalue()
        assert "PROJECT MENU · freight-api" in text
        assert "Mode proxy (API)" in text
        names = [name for name, _summary in PROJECT_MENU_ROWS]
        assert names == [
            "status",
            "price",
            "init",
            "init --target fly",
            "site",
            "redetect",
            "update",
            "try",
            "--version",
            "service-url",
            "rename",
        ]
        assert "Edit this project's paywall" in text
        assert "files init wrote in this project" in text
        for banned in ("topup", "email", "referral", "project", "account", "<command> --help"):
            assert f") python -m satsgate {banned}" not in text
        assert "d) Go to Satsgate Dashboard" in text
        assert "--help" in text
        assert "Choose an option (1-11, command name, d for Dashboard, Enter to exit): " in stderr.getvalue()
        _color(monkeypatch)
        colored = _TTY()
        assert run_menu(stdin=_TTY("\n"), stdout=colored, stderr=_TTY()) == 0
        rendered = colored.getvalue()
        assert "1;36" in rendered
        assert "1;38;5;208" in rendered  # the Dashboard shortcut
        visible = strip_ansi("\n".join(rich_project_menu(Ui(color=True, width=80), project_name="freight-api", mode_label="proxy (API)", preview="sg_…test")))
        assert visible.count(") python -m satsgate") == 11
    finally:
        invocation.set_style(None)


def test_d_from_project_opens_the_global_dashboard(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    folder = tmp_path / "freight-api"
    folder.mkdir()
    _project(folder, "freight-api")
    save_account("sg_test_account_key_value")
    monkeypatch.chdir(folder)
    body = _panel()
    seen: list[bool] = []

    def fake_collect(options, *args, **kwargs):
        seen.append(bool(options.account_scope))
        return dict(body)

    monkeypatch.setattr("satsgate.status._collect", fake_collect)
    stdout = _TTY()
    assert run_menu(stdin=_TTY("d\n\n"), stdout=stdout, stderr=_TTY()) == 0
    assert seen == [True]
    assert "SATSGATE DASHBOARD" in stdout.getvalue()
    stdout = _TTY()
    assert run_menu(stdin=_TTY("dashboard\n\n"), stdout=stdout, stderr=_TTY()) == 0
    assert seen[-1] is True
    assert "SATSGATE DASHBOARD" in stdout.getvalue()


def test_help_json_and_direct_commands_stay(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    body = payload()
    names = [item["name"] for item in body["commands"]]
    assert [entry.name for entry in ENTRIES if entry.supports_json] == names
    assert "topup" in names and "email" in names and "referral" in names
    assert "project" in names and "account" in names
    out = io.StringIO()
    assert run_help(json_mode=True, stdout=out, stderr=io.StringIO()) == 0
    assert list(json.loads(out.getvalue())) == list(body)
    folder = tmp_path / "api"
    folder.mkdir()
    _project(folder)
    monkeypatch.chdir(folder)
    from satsgate.__main__ import run

    for command in ("topup", "email", "referral", "project", "account"):
        with pytest.raises(SystemExit) as stopped:
            run([command, "--help"])
        assert stopped.value.code in {None, 0}


# --- 3.5 projects view -----------------------------------------------------


def test_status_label_is_live_only_for_gate() -> None:
    assert status_label({"modes": ["gate"], "live": True}) == "live"
    assert status_label({"modes": ["gate"], "live": False}) == "not live"
    assert status_label({"modes": ["proxy"], "live": False}) == "configured"
    assert status_label({"modes": ["proxy"], "proxy_running": True}) == "proxy running"
    assert status_label({"modes": ["proxy"], "proxy_running": False}) == "proxy stopped"
    assert status_label({"modes": ["protect"], "live": False}) == "configured"
    assert status_label({"modes": ["sdk"], "live": False}) == "configured"
    rows = format_rows(
        1,
        {
            "name": "freight-api",
            "modes": ["proxy"],
            "kind": "api",
            "live": False,
            "this_folder": True,
            "usage": {"free_unlocks": 0, "paid_unlocks": 0},
            "path": r"C:\Users\joelo\satsgate-freight-api",
        },
    )
    assert "not live" not in rows[0]
    assert len(rows[0]) <= 76
    assert any(line.strip() == "0 free, 0 paid this month" for line in rows)
    assert rows[-1] == r"     C:\Users\joelo\satsgate-freight-api"
    ui = Ui(color=True, unicode=True, width=80)
    painted = "\n".join(ui.card("Projects", rows, tone="orange"))
    visible = [strip_ansi(line) for line in painted.splitlines()]
    usage_lines = [line for line in visible if "0 free, 0 paid this month" in line]
    assert len(usage_lines) == 1
    assert "C:\\Users\\joelo\\satsgate-freight-api" not in usage_lines[0]
    assert any("satsgate-freight-api" in line for line in visible)


# --- 3.6 closing -----------------------------------------------------------


def test_closing_card_is_the_dashboard(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    invocation.set_style("module")
    try:
        assert menu_text() == "To open the Satsgate Dashboard, run: python -m satsgate"
        console = SimpleNamespace(human=True, ui=Ui(color=True, unicode=True, width=80), stdout=io.StringIO())

        def write(stream, rows):
            stream.write("\n".join(rows))

        console._write = write
        emit_menu(console)
        rendered = console.stdout.getvalue()
        assert "1;38;5;208" in rendered
        assert "To open the Satsgate Dashboard, run: python -m satsgate" in strip_ansi(rendered)
        assert "Dashboard" in strip_ansi(rendered)
    finally:
        invocation.set_style(None)
    save_account("sg_home_account_key_xxxx")
    out = _TTY()
    code = run_init(
        options(Path.home(), json_mode=False, mode="proxy", kind="api", lightning_address=ADDRESS, accept_terms=True, usdc="off"),
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
        stdin=_TTY(""),
        stdout=out,
        stderr=_TTY(),
    )
    text = out.getvalue()
    assert code == 2, text
    assert "To open the Satsgate Dashboard, run:" in text


# --- 3.7 home folder -------------------------------------------------------


def test_price_in_home_points_at_the_dashboard_or_a_project_folder() -> None:
    invocation.set_style("module")
    try:
        home = Path.home()
        stdout = _TTY()
        code = run_price(PriceOptions(cwd=home, json_mode=False), stdout=stdout, stderr=_TTY(), stdin=_TTY())
        text = stdout.getvalue()
        assert code == 3, text
        assert "home folder" in text
        assert "cd your-project-folder" in text
        assert "python -m satsgate init" in text
        assert "Satsgate Dashboard" not in text
        assert "&&" not in text
        save_account("sg_test_account_key_value")
        stdout = _TTY()
        code = run_price(PriceOptions(cwd=home, json_mode=False), stdout=stdout, stderr=_TTY(), stdin=_TTY())
        text = stdout.getvalue()
        assert code == 3, text
        assert "SATSGATE DASHBOARD" in text
        assert text.index("SATSGATE DASHBOARD") < text.index("cd your-project-folder")
        raw = io.StringIO()
        code = run_price(PriceOptions(cwd=home, json_mode=True), stdout=raw, stderr=io.StringIO(), stdin=io.StringIO())
        body = json.loads(raw.getvalue())
        assert code == 3, body
        assert body["error"]["code"] == "no_config"
        assert body["status"] == "not_set_up"
        assert "price --json" in body["error"]["fix"]
        assert "&&" not in body["error"]["fix"]
    finally:
        invocation.set_style(None)


def test_init_in_home_with_account_names_the_dashboard_first() -> None:
    save_account("sg_home_account_key_xxxx")
    home = Path.home()
    for overrides in ({"mode": "protect"}, {"target": "fly"}, {"mode": "proxy"}):
        out = _TTY()
        code = run_init(
            options(home, json_mode=False, lightning_address=ADDRESS, accept_terms=True, usdc="off", **overrides),
            transport=httpx.MockTransport(lambda request: httpx.Response(500)),
            stdin=_TTY(""),
            stdout=out,
            stderr=_TTY(),
        )
        text = out.getvalue()
        assert code == 2, text
        assert "SATSGATE DASHBOARD" in text
        assert "cd your-project-folder" in text
        assert "&&" not in text


def test_missing_account_does_not_say_here(tmp_path: Path) -> None:
    message = _missing_account_message(tmp_path)
    assert "here." not in message
    assert "cd your-project-folder" in message
    assert account_store.is_home(Path.home()) is True
    assert account_store.is_home(tmp_path) is False


def test_missing_project_folder_fix_has_no_and(tmp_path: Path) -> None:
    from satsgate.context import ContextError

    account_store.register_project("ghost", tmp_path / "gone")
    with pytest.raises(ContextError) as caught:
        resolve_root(tmp_path, "ghost")
    assert caught.value.code == "project_folder_unknown"
    assert "&&" not in caught.value.fix
    assert "cd your-project-folder" in caught.value.fix


# --- 3.8 price editor ------------------------------------------------------


def _editor(kind: str, names: list[str], answer: str) -> tuple[price_table.Catalog, list[str]]:
    table = price_table.new_catalog(kind)
    price_table.add_detected(table, names)
    said: list[str] = []

    def ask(_prompt: str) -> str:
        if not hasattr(ask, "used"):
            ask.used = True
            return answer
        return ""

    price_table.review(table, ask, said.append, can_toggle_usdc=False)
    return table, said


def test_price_editor_accepts_semicolon_and_rolls_back() -> None:
    routes = [f"/r{index}" for index in range(1, 16)]
    table, said = _editor("api", routes, "6=15, 13=15; 11=20")
    shown = price_table._display_rows(table)
    assert price_table.effective(table, shown[5]) == 15
    assert price_table.effective(table, shown[12]) == 15
    assert price_table.effective(table, shown[10]) == 20
    assert "Nothing was changed" not in "\n".join(said)
    tools = [f"tool{index}" for index in range(1, 6)]
    table, _said = _editor("mcp", tools, "1=20; 2=30")
    shown = price_table._display_rows(table)
    assert price_table.effective(table, shown[0]) == 20
    assert price_table.effective(table, shown[1]) == 30
    fresh = price_table.new_catalog("api")
    price_table.add_detected(fresh, routes)
    expected = {row.target: price_table.effective(fresh, row) for row in fresh.rows}
    table, said = _editor("api", routes, "1=20; 99=5")
    after = {row.target: price_table.effective(table, row) for row in table.rows}
    assert after == expected
    assert "Nothing was changed" in "\n".join(said)


# --- 3.9 polish ------------------------------------------------------------


def test_project_next_command_is_fully_cyan() -> None:
    invocation.set_style("module")
    try:
        line = (
            "Next: python -m satsgate project create <name> | status [name] | "
            "payee <name> --lightning … | rotate-key <name> | delete <name>"
        )
        rows = _paint_next(Ui(color=True, unicode=True, width=80), line)
        rendered = "\n".join(rows)
        plain = strip_ansi(rendered)
        assert plain.replace("\n", "") == line or plain.splitlines()[0].startswith("Next: python -m satsgate project")
        assert "create <name>" in rendered.split("1;36m", 1)[1]
        assert "rotate-key <name>" in strip_ansi(rendered)
        assert strip_ansi(rendered).replace("\n", " ").startswith("Next: python -m satsgate project create <name>")
    finally:
        invocation.set_style(None)


def test_account_balance_thousands_separator_keeps_format_sats() -> None:
    assert _whole_sat_balance(1_400_000, "1400.000") == "1,400 sats"
    assert _whole_sat_balance(1000, "1.000") == "1 sat"
    assert _whole_sat_balance(0, "0.000") == "0 sats"
    assert _whole_sat_balance(1_152_248, "1152.248") == modes.balance_text(1_152_248, "1152.248")
    assert "," not in modes.format_sats(1_400_000)
    assert modes.format_sats(1_400_000) == "1400 sats"


def test_try_and_referral_commands_are_separate_lines() -> None:
    invocation.set_style("module")
    try:
        human = _next_human(_NEXT_API)
        assert "cd your-project-folder" in human
        assert "python -m satsgate init" in human
        assert "&&" not in human
        assert _NEXT_API == "Next: put the same paywall in front of your API or MCP server with satsgate init."
        body = {
            "link": "https://satsgate.org/?ref=ref-AAAAAA",
            "install": "uvx satsgate@latest init --ref ref-AAAAAA",
            "install_pip": "pip install -U satsgate && python -m satsgate init --ref ref-AAAAAA",
            "referred_total": 0,
            "referred": [],
            "terms_url": "https://satsgate.org/terms",
            "eligible_to_refer": True,
        }
        pip_lines = share_command_lines(body)
        assert pip_lines[0] == "Command to share:"
        assert any(line.strip() == "pip install -U satsgate" for line in pip_lines)
        assert "  cd your-project-folder" in pip_lines
        assert "  python -m satsgate init --ref ref-AAAAAA" in pip_lines
        assert all("&&" not in line for line in pip_lines)
        invocation.set_style("uvx")
        uvx_lines = share_command_lines(body)
        assert uvx_lines == [
            "Command to share:",
            "  cd your-project-folder",
            "  uvx satsgate@latest init --ref ref-AAAAAA",
        ]
        shown = "\n".join(human_lines(body))
        assert "&&" not in shown
        assert "cd your-project-folder" in shown
    finally:
        invocation.set_style(None)


def test_user_facing_commands_do_not_chain_with_and() -> None:
    from satsgate.helpcmd import _welcome_lines

    invocation.set_style("module")
    try:
        chunks = [
            "\n".join(_welcome_lines()),
            "\n".join(_dashboard_plain(_panel())),
            _next_human(_NEXT_API),
            "\n".join(
                share_command_lines(
                    {
                        "install": "uvx satsgate@latest init --ref ref-AAAAAA",
                        "install_pip": "pip install -U satsgate && python -m satsgate init --ref ref-AAAAAA",
                    }
                )
            ),
            _missing_account_message(Path.home()),
        ]
        save_account("sg_test_account_key_value")
        out = _TTY()
        run_price(PriceOptions(cwd=Path.home(), json_mode=False), stdout=out, stderr=_TTY(), stdin=_TTY())
        chunks.append(out.getvalue())
        for chunk in chunks:
            assert "&&" not in chunk
    finally:
        invocation.set_style(None)
