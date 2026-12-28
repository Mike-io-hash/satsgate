"""PR #115 correction round 1: come-back color, status routes, remote init, folder copy."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from satsgate import invocation
from satsgate.helpcmd import project_screen
from satsgate.init import InitOptions, _Console, run_init
from satsgate.navigation import Exit, Ran, run_session
from satsgate.remote_project import _remote_init_edit, remote_project_screen
from satsgate.session_ui import come_back_lines, emit_come_back
from satsgate.status import _render_status
from satsgate.ui import Ui, strip_ansi

ROOT = Path(__file__).resolve().parents[1]
ORANGE = "\x1b[1;38;5;208m"


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class _Lines:
    def __init__(self, lines: list[str]) -> None:
        self.lines = list(lines)

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        if not self.lines:
            return ""
        return self.lines.pop(0)


def _remote_info(**overrides: Any) -> dict[str, Any]:
    info = {
        "installation_id": 7,
        "project": "my-api",
        "machine_id": 2,
        "machine_name": "freight-api-server",
        "last_seen_at": 10**12,
        "last_applied_revision": 3,
        "machine_listed": True,
        "config": {
            "schema": 1,
            "mode": "proxy",
            "kind": "api",
            "service_url": "http://127.0.0.1:3000",
            "usdc": "off",
            "routes": [{"path": "/weather", "price_sats": 20}],
            "default_price_sats": 20,
            "detection": "ok",
        },
        "revision": 4,
        "mode": "proxy",
        "kind": "api",
        "mode_saved": True,
        "kind_saved": True,
        "changes": [],
        "key": "sg_test_account_key_value",
        "api_url": "http://127.0.0.1:9",
        "this_machine": False,
        "uses_docker": False,
        "invocation_style": "module",
        "python_command": "python",
        "versions": {},
        "folder": None,
        "overwrote_newer": False,
    }
    info.update(overrides)
    return info


_REMOTE_ANSWERS = {
    "1": ["1\n"],
    "2": ["2\n", "\n"],
    "3": ["3\n", "\n", "\n", "\n", "n\n", "\n"],
    "4": ["4\n", "\n"],
    "5": ["5\n"],
    "6": ["6\n"],
    "7": ["7\n", "n\n"],
    "8": ["8\n", "\n"],
    "9": ["9\n"],
    "10": ["10\n", "\n"],
    "11": ["11\n", "\n"],
}


def _account_status_body() -> dict[str, Any]:
    return {
        "error": None,
        "scope": "account",
        "account": {
            "key_preview": "sg_…test",
            "fingerprint": "abc",
            "suspended": False,
            "alert_email": None,
        },
        "payee_lightning_address": "pay@example.com",
        "quota": {"free_unlocks_left": 500, "resets_at": "2027-01-01T00:00:00Z"},
        "balance_sats": 0,
        "balance_msat": 0,
        "usdc": {},
        "projects": [],
        "machines": [],
        "pending_links": [],
    }


def _stub_remote_network(monkeypatch: pytest.MonkeyPatch, info: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = dict(info or _remote_info())
    monkeypatch.setattr("satsgate.machines.maybe_register_existing", lambda *a, **k: None)
    monkeypatch.setattr("satsgate.remote_project.load_remote", lambda *a, **k: dict(payload))
    monkeypatch.setattr("satsgate.remote_project.refresh_polling", lambda current, transport=None: current)
    monkeypatch.setattr("satsgate.status._collect", lambda *a, **k: _account_status_body())

    def fake_keyed(api_url, method, path, **kwargs):
        if path == "/v1/client":
            return 200, {"payee_lightning_address": "pay@example.com", "client_id": 1}
        if str(path).endswith("/config"):
            return 200, {"revision": 5, "overwrote_newer": False}
        if str(path).endswith("/requests") or str(path).endswith("/redetect"):
            return 200, {"ok": True, "status": "queued"}
        return 200, {"ok": True, "sites": []}

    monkeypatch.setattr("satsgate.machines.keyed", fake_keyed)
    return payload


def _save_test_account() -> None:
    folder = Path.home() / ".satsgate"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "account.env").write_text("SATSGATE_ACCOUNT_KEY=sg_test_account_key_value\n", encoding="utf-8")


_RETURN_PROMPT = "Choose p (Project Menu), d (Dashboard), or Enter to exit: "
_REMOTE_MENU_TITLE = "PROJECT MENU · my-api · freight-api-server · remote"


def _assert_return_cards(text: str, prompt_stream: str) -> None:
    assert "p) Return to Project Menu (my-api)" in text
    assert "d) Go to Satsgate Dashboard (account, all projects, topup, email, referral)" in text
    assert _RETURN_PROMPT in prompt_stream
    assert "Go to Satsgate Dashboard: press d from the Project Menu." not in text


@pytest.mark.parametrize("option", list(_REMOTE_ANSWERS))
def test_remote_subflow_returns_ran_and_session_honors_p_d_enter(monkeypatch: pytest.MonkeyPatch, option: str) -> None:
    _stub_remote_network(monkeypatch)
    _save_test_account()
    stdout = _TTY()
    stderr = _TTY()
    outcome = remote_project_screen(
        7,
        stdin=_Lines(_REMOTE_ANSWERS[option]),
        stdout=stdout,
        stderr=stderr,
        api_url="http://127.0.0.1:9",
    )
    text = stdout.getvalue() + stderr.getvalue()
    assert isinstance(outcome, Ran)
    assert outcome.origin == "remote_project"
    assert outcome.code == 0
    assert text.count("PROJECT MENU") == 1
    from satsgate import chosen

    chosen.clear()


def _dashboard_then_real_remote(monkeypatch: pytest.MonkeyPatch):
    from satsgate.navigation import Goto
    from satsgate.status import dashboard_screen

    calls = {"n": 0}

    def opener(options, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return Goto("remote_project", Path("7"))
        return dashboard_screen(options, **kwargs)

    monkeypatch.setattr("satsgate.status.dashboard_screen", opener)
    return calls


def test_return_cards_cover_every_remote_option() -> None:
    covered = set()
    for mark in getattr(test_real_remote_subflow_shows_return_cards_and_prompt, "pytestmark", []):
        if mark.name == "parametrize" and mark.args and mark.args[0] == "option":
            covered = set(mark.args[1])
    assert covered == set(_REMOTE_ANSWERS)


@pytest.mark.parametrize("option", list(_REMOTE_ANSWERS))
def test_real_remote_subflow_shows_return_cards_and_prompt(monkeypatch: pytest.MonkeyPatch, option: str) -> None:
    _stub_remote_network(monkeypatch)
    _save_test_account()
    _dashboard_then_real_remote(monkeypatch)
    stdin = _Lines([*_REMOTE_ANSWERS[option], "\n", "unused-line\n"])
    out = _TTY()
    err = _TTY()
    run_session("dashboard", stdin=stdin, stdout=out, stderr=err)
    text = out.getvalue() + err.getvalue()
    menu_at = text.find(_REMOTE_MENU_TITLE)
    cards_at = text.find("p) Return to Project Menu (my-api)")
    assert menu_at >= 0
    assert cards_at > menu_at
    _assert_return_cards(text, err.getvalue())
    assert err.getvalue().endswith(_RETURN_PROMPT)
    assert "unused-line\n" in stdin.lines
    from satsgate import chosen

    chosen.clear()


@pytest.mark.parametrize("option", ["1", "9"])
def test_real_remote_subflow_return_cards_and_navigation(monkeypatch: pytest.MonkeyPatch, option: str) -> None:
    _stub_remote_network(monkeypatch)
    _save_test_account()
    _dashboard_then_real_remote(monkeypatch)

    out = _TTY()
    err = _TTY()
    run_session(
        "dashboard",
        stdin=_Lines([*_REMOTE_ANSWERS[option], "p\n", "\n"]),
        stdout=out,
        stderr=err,
    )
    text = out.getvalue() + err.getvalue()
    _assert_return_cards(text, err.getvalue())
    assert text.count(_REMOTE_MENU_TITLE) >= 2
    assert "PROJECT MENU · satsgate" not in text

    _dashboard_then_real_remote(monkeypatch)
    out = _TTY()
    err = _TTY()
    run_session(
        "dashboard",
        stdin=_Lines([*_REMOTE_ANSWERS[option], "d\n", "\n"]),
        stdout=out,
        stderr=err,
    )
    text = out.getvalue() + err.getvalue()
    _assert_return_cards(text, err.getvalue())
    assert "SATSGATE DASHBOARD" in text

    _dashboard_then_real_remote(monkeypatch)
    stdin = _Lines([*_REMOTE_ANSWERS[option], "\n", "unused-line\n"])
    out = _TTY()
    err = _TTY()
    run_session("dashboard", stdin=stdin, stdout=out, stderr=err)
    text = out.getvalue() + err.getvalue()
    _assert_return_cards(text, err.getvalue())
    assert err.getvalue().endswith(_RETURN_PROMPT)
    assert "unused-line\n" in stdin.lines
    from satsgate import chosen

    chosen.clear()


@pytest.mark.parametrize("python_bin", ["python", "python3"])
@pytest.mark.parametrize("project_folder", [True, False])
def test_come_back_command_is_orange(python_bin: str, project_folder: bool) -> None:
    previous_bin = invocation._python_override
    invocation.set_style("module")
    invocation.set_python_bin(python_bin)
    try:
        lines = come_back_lines(project_folder=project_folder)
        ui = Ui(color=True, unicode=True, width=80)
        rendered = ui.card("Come back later", lines, tone="orange")
        command_rows = [row for row in rendered if python_bin + " -m satsgate" in strip_ansi(row)]
        assert command_rows
        assert ORANGE + f"{python_bin} -m satsgate" in command_rows[0]
        plain_lines = [strip_ansi(row) for row in rendered]
        body = [line[2:-2].rstrip() if line.startswith("│") else line for line in plain_lines if line.startswith("│")]
        assert body[0].startswith("To come back later, you only need to run:")
        assert body[1].strip() == f"{python_bin} -m satsgate"
        expected_open = (
            "From this folder it opens the Project Menu of this project."
            if project_folder
            else "From this folder it opens the Satsgate Dashboard."
        )
        assert body[2].startswith(expected_open)
        stdout = io.StringIO()
        emit_come_back(Ui(color=False), stdout, project_folder=project_folder)
        assert "\x1b[" not in stdout.getvalue()
        assert stdout.getvalue().splitlines() == lines
    finally:
        invocation.set_style(None)
        invocation.set_python_bin(previous_bin)


def test_come_back_also_paints_py_and_uvx() -> None:
    ui = Ui(color=True, unicode=True, width=80)
    for command in ("py -m satsgate", "uvx satsgate"):
        rows = ui.card(
            "Come back later",
            ["To come back later, you only need to run:", f"  {command}", "From this folder it opens the Satsgate Dashboard."],
            tone="orange",
        )
        joined = "\n".join(rows)
        assert ORANGE + command in joined


def _drive_remote_init(monkeypatch: pytest.MonkeyPatch, answers: list[str], *, lightning: str = "pay@example.com", overwrote: bool = False):
    calls: list[tuple[str, str]] = []

    def fake_keyed(api_url, method, path, **kwargs):
        calls.append((method, path))
        if method == "GET" and path == "/v1/client":
            return 200, {"payee_lightning_address": lightning}
        if method == "PUT":
            return 200, {"revision": 5, "overwrote_newer": overwrote}
        return 200, {}

    monkeypatch.setattr("satsgate.machines.keyed", fake_keyed)
    monkeypatch.setattr("satsgate.remote_project.refresh_polling", lambda info, transport=None: info)
    monkeypatch.setattr("satsgate.remote_project.load_remote", lambda *a, **k: _remote_info())
    stdout = io.StringIO()
    stderr = io.StringIO()
    console = _Console(_Lines([line if line.endswith("\n") else line + "\n" for line in answers]), stdout, stderr, human=True)
    info = _remote_info()
    _remote_init_edit(console, info, transport=None)
    return console, stdout.getvalue() + stderr.getvalue(), calls, info


def test_remote_init_asks_full_questions_and_skips_noop_saves(monkeypatch: pytest.MonkeyPatch) -> None:
    _console, text, calls, _info = _drive_remote_init(monkeypatch, ["", "", "", "n", ""])
    assert "Where does your service run on freight-api-server?" in text
    assert "Lightning Address (Enter to keep the saved one): " in text
    assert "Default price in sats (or free)" in text
    assert "Edit route or tool prices? [y/N]" in text
    assert "USDC on Base (on/test/off)" in text
    assert "No changes." in text
    assert ("PUT", "/v1/installations/7/config") not in calls
    assert ("POST", "/v1/client/payee") not in calls

    _console, text, calls, _info = _drive_remote_init(monkeypatch, ["", "pay@example.com", "", "n", ""])
    assert "No changes." in text
    assert "! Replaced a newer change" not in text
    assert ("PUT", "/v1/installations/7/config") not in calls
    assert ("POST", "/v1/client/payee") not in calls

    _console, text, calls, _info = _drive_remote_init(monkeypatch, ["", "pay@example.com", "15", "n", ""])
    assert "No changes." not in text
    assert ("PUT", "/v1/installations/7/config") in calls
    assert ("POST", "/v1/client/payee") not in calls

    _console, text, calls, _info = _drive_remote_init(monkeypatch, ["", "other@example.com", "", "n", ""])
    assert ("PUT", "/v1/installations/7/config") in calls
    assert ("POST", "/v1/client/payee") in calls

    _console, text, calls, info = _drive_remote_init(
        monkeypatch, ["http://127.0.0.1:4000", "", "", "n", ""], overwrote=True
    )
    assert ("PUT", "/v1/installations/7/config") in calls
    assert "! Replaced a newer change" in text
    assert info.get("overwrote_newer") is True


def test_rerun_init_and_exit_card(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "satsgate.ui._real_terminal",
        lambda stream: bool(getattr(stream, "isatty", lambda: False)()),
    )
    from init_harness import invoke
    from try_harness import Core

    installed = tmp_path / "installed-api"
    installed.mkdir()
    core = Core(tmp_path / "core")
    code, _body, _out, err = invoke(
        installed,
        core.transport,
        mode="proxy",
        kind="api",
        prices=[("/weather", 15)],
        usdc="off",
        accept_terms=True,
    )
    assert code == 0, err or _out
    opened: list[str] = []

    def fake_session(start, **_kwargs):
        opened.append(start)
        return 0

    monkeypatch.setattr("satsgate.navigation.run_session", fake_session)
    project = tmp_path / "my-api"
    project.mkdir()
    (project / ".satsgate").mkdir()
    (project / ".satsgate" / "project.json").write_text('{"name":"my-api"}\n', encoding="utf-8")
    monkeypatch.chdir(project)
    stdout = _TTY()
    code = run_init(InitOptions(cwd=project), stdin=_Lines(["\n"]), stdout=stdout, stderr=_TTY())
    assert code == 0
    assert opened == ["project"]
    assert "Edit this project's paywall" not in stdout.getvalue()
    assert "Where does your service run?" not in stdout.getvalue()

    opened.clear()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr("satsgate.account_store.is_home", lambda root: Path(root) == home)
    monkeypatch.setattr("satsgate.account_store.read_account_key", lambda: "sg_test")
    monkeypatch.setattr("satsgate.machine_store.read_session_key", lambda: "sg_test")
    monkeypatch.chdir(home)
    code = run_init(InitOptions(cwd=home), stdin=_Lines(["\n"]), stdout=_TTY(), stderr=_TTY())
    assert code == 0
    assert opened == ["dashboard"]

    opened.clear()
    fresh = tmp_path / "fresh-api"
    fresh.mkdir()
    monkeypatch.chdir(fresh)
    entered: list[str] = []

    def first_time(*_a, **_k):
        entered.append("execute")

    import satsgate.init as init_mod

    real_execute = init_mod._execute
    real_emit = init_mod._emit
    monkeypatch.setattr("satsgate.init._execute", first_time)
    monkeypatch.setattr("satsgate.init._emit", lambda *a, **k: None)
    fresh_out = _TTY()
    run_init(InitOptions(cwd=fresh), stdin=_Lines(["\n"]), stdout=fresh_out, stderr=_TTY())
    assert opened == []
    assert entered == ["execute"]
    assert "PROJECT MENU" not in fresh_out.getvalue()
    assert "SATSGATE DASHBOARD" not in fresh_out.getvalue()
    monkeypatch.setattr("satsgate.init._execute", real_execute)
    monkeypatch.setattr("satsgate.init._emit", real_emit)

    try:
        monkeypatch.setenv("SATSGATE_API_URL", "http://127.0.0.1:9")
        monkeypatch.setattr(
            "satsgate.init._validate_saved_key",
            lambda *a, **k: {"client_id": 1, "payee_lightning_address": "pay@example.com"},
        )
        monkeypatch.setattr("satsgate.init._probe", lambda *a, **k: True)
        asked: list[str] = []
        real_ask = _Console.ask

        def watch_ask(self, prompt: str) -> str:
            asked.append(prompt)
            return real_ask(self, prompt)

        monkeypatch.setattr(_Console, "ask", watch_ask)
        monkeypatch.chdir(installed)
        edit_out = _TTY()
        edit_err = _TTY()
        outcome = project_screen(
            stdin=_Lines(["3\n", "\n"]),
            stdout=edit_out,
            stderr=edit_err,
        )
        edit_text = edit_out.getvalue() + edit_err.getvalue()
        assert isinstance(outcome, Ran)
        assert "Change anything?" in edit_text
        assert "Choice [Enter]:" in " ".join(asked) or "Choice [Enter]:" in edit_text
        assert "How will you charge?" not in edit_text
    finally:
        core.close()

    monkeypatch.chdir(project)
    out = _TTY()
    run_session("project", stdin=_Lines(["\n"]), stdout=out, stderr=_TTY(), project_path=project)
    assert "To come back later, you only need to run:" in out.getvalue()
    assert "From this folder it opens the Project Menu of this project." in out.getvalue()

    monkeypatch.setattr("satsgate.account_store.is_home", lambda root: Path(root) == home)
    monkeypatch.chdir(home)
    out = _TTY()
    monkeypatch.setattr("satsgate.status._collect", lambda *a, **k: _account_status_body())
    run_session("dashboard", stdin=_Lines(["\n"]), stdout=out, stderr=_TTY())
    assert "To come back later, you only need to run:" in out.getvalue()
    assert "From this folder it opens the Satsgate Dashboard." in out.getvalue()

    _stub_remote_network(monkeypatch)
    _save_test_account()
    from satsgate.navigation import Goto

    calls = {"n": 0}

    def opener(options, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return Goto("remote_project", Path("7"))
        return Exit(0)

    monkeypatch.setattr("satsgate.status.dashboard_screen", opener)
    monkeypatch.chdir(home)
    out = _TTY()
    run_session("dashboard", stdin=_Lines(["\n"]), stdout=out, stderr=_TTY())
    remote_text = out.getvalue()
    assert _REMOTE_MENU_TITLE in remote_text
    assert "To come back later, you only need to run:" in remote_text
    assert "From this folder it opens the Satsgate Dashboard." in remote_text

    _dashboard_then_real_remote(monkeypatch)
    monkeypatch.chdir(project)
    out = _TTY()
    err = _TTY()
    run_session("dashboard", stdin=_Lines(["1\n", "\n"]), stdout=out, stderr=err)
    after_subflow = out.getvalue() + err.getvalue()
    assert "Choose p (Project Menu), d (Dashboard), or Enter to exit: " in err.getvalue()
    assert "To come back later, you only need to run:" in after_subflow
    assert "From this folder it opens the Project Menu of this project." in after_subflow

    json_out = io.StringIO()
    run_init(InitOptions(cwd=project, json_mode=True), stdin=_Lines([]), stdout=json_out, stderr=io.StringIO())
    assert "Come back later" not in json_out.getvalue()
    assert "To come back later, you only need to run:" not in json_out.getvalue()

    plain_out = io.StringIO()
    plain_err = io.StringIO()
    run_init(InitOptions(cwd=project), stdin=io.StringIO("\n"), stdout=plain_out, stderr=plain_err)
    plain = plain_out.getvalue() + plain_err.getvalue()
    assert "Come back later" not in plain
    assert "To come back later, you only need to run:" not in plain
    from satsgate import chosen

    chosen.clear()


def test_local_status_routes_stay_inside_the_proxy_card() -> None:
    api_body = {
        "error": None,
        "scope": "project",
        "account": {"key_preview": "sg_…test", "fingerprint": "abc", "suspended": False},
        "payee_lightning_address": "pay@example.com",
        "terms": None,
        "lud21": None,
        "quota": {"free_unlocks_left": 500, "resets_at": 1798761600},
        "balance_sats": 0,
        "balance_msat": 0,
        "usage_24h": None,
        "usdc": {"payee_verified": False, "payee_flagged": False},
        "mode": "proxy",
        "kind": "api",
        "proxy": {"listen": "127.0.0.1:8080", "running": True},
        "routes": [{"name": "weather", "path": "/weather", "price_sats": 10, "usdc": False, "kind": "api"}],
        "free_paths": [],
        "sites": None,
        "next_steps": [],
        "action_required": [],
        "warnings": [],
    }
    ui = Ui(color=True, unicode=True, width=80)
    rows = [strip_ansi(row) for row in _render_status(ui, api_body)]
    start = next(i for i, row in enumerate(rows) if "Proxy and routes" in row)
    end = next(i for i, row in enumerate(rows[start + 1 :], start + 1) if row.startswith("╰"))
    inside = "\n".join(rows[start : end + 1])
    outside = "\n".join(rows[:start] + rows[end + 1 :])
    assert "/weather  10 sats · USDC off" in inside
    assert "/weather  10 sats · USDC off" not in outside

    mcp_body = dict(api_body)
    mcp_body["kind"] = "mcp"
    mcp_body["routes"] = [
        {
            "name": "mcp",
            "path": "/mcp",
            "kind": "mcp",
            "usdc": False,
            "tools": {"forecast": 20},
            "default": 20,
            "free_tools": [],
        }
    ]
    rows = [strip_ansi(row) for row in _render_status(ui, mcp_body)]
    start = next(i for i, row in enumerate(rows) if "Proxy and routes" in row)
    end = next(i for i, row in enumerate(rows[start + 1 :], start + 1) if row.startswith("╰"))
    inside = "\n".join(rows[start : end + 1])
    outside = "\n".join(rows[:start] + rows[end + 1 :])
    assert "Route mcp /mcp:" in inside
    assert "Route mcp /mcp:" not in outside


def test_folder_instruction_replacements() -> None:
    from satsgate import helpcmd, init, price, status
    from satsgate.sitecmd import run_site
    from satsgate.usdccmd import _JSON_NEXT

    welcome = "\n".join(helpcmd._welcome_lines())
    assert "on the machine where your project lives, open your project folder and run init:" in welcome
    source_init = Path(init.__file__).read_text(encoding="utf-8")
    assert "To add a new project, on the machine where your project lives, open its folder and run init there:" in source_init
    assert "On the machine where your project lives, open your project folder and run init there. If you do not have one yet:" in source_init
    assert "On the machine where your project lives, open your project folder and run init there." in source_init
    assert "On the machine where your project lives, open your project folder, then run:" in source_init
    source_price = Path(price.__file__).read_text(encoding="utf-8")
    assert "Or, on the machine where your project lives, open your project folder and run init to add a new project:" in source_price
    assert "On the machine where your project lives, open your project folder and run init first:" in source_price
    assert "On the machine where your project lives, open your project folder and run" in source_price
    assert "On the machine where your project will run, open your project folder (cd your-project-folder)" in status._MISSING_ACCOUNT
    source_site = Path(run_site.__code__.co_filename).read_text(encoding="utf-8")
    assert "To set one up, on the machine where your project will run, open a project folder and run:" in source_site
    assert _JSON_NEXT == (
        "To turn USDC on or off for one project, open that project's complete Project Menu from the Dashboard "
        "and use option 2, or run satsgate price --project <name>."
    )
    source_try = (ROOT / "cli" / "src" / "satsgate" / "trial.py").read_text(encoding="utf-8")
    assert "Next: on the machine where your project will run, put the same paywall in front of your API or MCP server:" in source_try


def test_stale_phrases_are_gone_from_user_facing_tree() -> None:
    banned_substrings = (
        "Stored config for",
        "This machine sgm_",
        "Open your project folder in the terminal and run:",
        "To set one up in a project folder:",
        "open its folder and run: satsgate price (press u)",
    )
    banned_line_starts = (
        "Open your project folder and run init",
        "To add a new project, open its folder",
        "Or open your project folder",
        "To set one up, open a project folder and run:",
        "Next: put the same paywall",
        "To put a paywall on your API or MCP server, open your project folder and run init:",
        "Open your project folder, then run:",
        "Open your project folder and run init first:",
        "No account in ~/.satsgate. Open your project folder (cd your-project-folder)",
        "Open its folder and run:",
    )
    roots = [
        ROOT / "cli" / "src",
        ROOT / "cli" / "README.md",
        ROOT / "README.md",
        ROOT / "proxy" / "README.md",
        ROOT / "sdk" / "python" / "README.md",
        ROOT / "mcp" / "README.md",
        ROOT / "gate" / "README.md",
        ROOT / "AGENTS.md",
        ROOT / "llms.txt",
        ROOT / "CUSTOMER_QUICKSTART.md",
        ROOT / "docs",
        ROOT / "web",
    ]
    hits: list[str] = []
    for root in roots:
        if not root.exists():
            continue
        paths = [root] if root.is_file() else [path for path in root.rglob("*") if path.is_file()]
        for path in paths:
            if path.suffix not in {".py", ".md", ".txt", ".js", ".html", ".json"}:
                continue
            text = path.read_text(encoding="utf-8")
            for phrase in banned_substrings:
                if phrase in text:
                    hits.append(f"{path}: {phrase}")
            for line in text.splitlines():
                stripped = line.strip().strip('"').strip("'")
                for prefix in banned_line_starts:
                    if stripped.startswith(prefix):
                        hits.append(f"{path}: {stripped}")
            if "Go to Satsgate Dashboard: press d from the Project Menu." in text and path.suffix == ".py" and "cli/src" in str(path):
                hits.append(f"{path}: press d closing")
    assert hits == []
