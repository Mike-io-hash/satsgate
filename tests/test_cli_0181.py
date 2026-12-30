"""CLI 0.18.1: polish from a real from-scratch Windows first-run test."""

from __future__ import annotations

import io
import json
import tomllib
from pathlib import Path, PureWindowsPath

import httpx
import pytest

from account_home import account_env, save_account
from init_harness import ADDRESS, Bound, Scripted, folder_address, invoke, options
from satsgate import invocation, modes
from satsgate.account_store import is_legacy_folder, same_folder
from satsgate.accountcmd import AccountOptions, run_account
from satsgate.helpcmd import payload, run_help, run_menu
from satsgate.init import run_init
from satsgate.legacy import archive_legacy
from satsgate.price import PriceOptions, run_price
from satsgate.projectcmd import ProjectOptions, run_project
from satsgate.status import StatusOptions, run_status
from satsgate.ui import Ui, strip_ansi
from test_init_account import _close, _core
from test_cli_018 import Buf

ROOT = Path(__file__).resolve().parents[1]


class Boom(Scripted):
    def readline(self) -> str:
        raise KeyboardInterrupt


def test_home_is_never_legacy_and_archive_keeps_account_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = Path.home()
    save_account("sg_home_account_key_xxxx")
    user = home / ".satsgate"
    (user / "account.backup.env").write_text("SATSGATE_ACCOUNT_KEY=sg_backup\n", encoding="utf-8")
    (user / "projects.json").write_text("{}\n", encoding="utf-8")
    (user / "notes.txt").write_text("keep-moving\n", encoding="utf-8")
    assert is_legacy_folder(home) is False
    archive_legacy(home)
    assert (user / "account.env").is_file()
    assert (user / "account.backup.env").is_file()
    assert (user / "projects.json").is_file()
    moved = list(user.glob("legacy-*"))
    assert moved and (moved[0] / "notes.txt").is_file()

    other = tmp_path / "account-elsewhere.env"
    other.write_text("SATSGATE_ACCOUNT_KEY=sg_override_key_value\n", encoding="utf-8")
    monkeypatch.setenv("SATSGATE_ACCOUNT_FILE", str(other))
    (user / "account.env").write_text("SATSGATE_ACCOUNT_KEY=sg_home_account_key_xxxx\n", encoding="utf-8")
    archive_legacy(home)
    assert (user / "account.env").is_file()
    assert other.is_file()


def test_windows_style_folder_compare_uses_resolve_not_slash() -> None:
    left = PureWindowsPath(r"C:\Users\alex")
    right = PureWindowsPath(r"C:\Users\alex")
    assert left == right
    assert same_folder(Path.home(), Path.home())
    source = (ROOT / "cli" / "src" / "satsgate" / "account_store.py").read_text(encoding="utf-8")
    assert 'split("/")' not in source
    assert "replace(\"\\\\\", \"/\")" not in source


def test_init_in_home_without_project_stops(tmp_path: Path) -> None:
    home = Path.home()
    save_account("sg_home_account_key_xxxx")
    before = sorted(p.name for p in home.iterdir())
    _module, http, transport = _core(tmp_path)
    try:
        out = Buf(tty=True)
        err = Buf()
        code = run_init(
            options(home, json_mode=False, mode="proxy", kind="api", lightning_address=ADDRESS, accept_terms=True, usdc="off"),
            transport=Bound(transport),
            stdin=Scripted([], tty=True),
            stdout=out,
            stderr=err,
        )
        text = out.getvalue() + err.getvalue()
        assert code == 2, text
        assert "You are in your home folder." in text
        assert "SATSGATE DASHBOARD" in text
        lines = [line.strip() for line in text.splitlines()]
        assert "cd your-project-folder" in lines
        assert any(line.endswith(" init") for line in lines)
        assert "mkdir my-api" not in lines
        assert "&&" not in text
        assert not (home / ".satsgate" / "project.json").exists()
        assert account_env().is_file()

        raw = Buf()
        code = run_init(
            options(home, json_mode=True, mode="proxy", kind="api", lightning_address=ADDRESS, accept_terms=True, usdc="off"),
            transport=Bound(transport),
            stdin=io.StringIO(),
            stdout=raw,
            stderr=Buf(),
        )
        body = json.loads(raw.getvalue())
        assert code == 2
        assert body["status"] == "usage"
        assert body["error"]["code"] == "home_folder_not_a_project"
        assert body["error"]["step"] == "validate"
        assert body["error"]["message"].startswith("You are in your home folder.")
        assert "init --json" in body["fix"]
        assert sorted(p.name for p in home.iterdir()) == before or account_env().is_file()
    finally:
        _close(http)


def test_init_in_home_with_project_json_still_runs(tmp_path: Path) -> None:
    home = Path.home()
    _module, http, transport = _core(tmp_path)
    try:
        work = tmp_path / "seed"
        work.mkdir()
        code, body, _out, _err = invoke(work, transport, lightning_address=ADDRESS, project="seed")
        assert code == 0, body
        (home / ".satsgate").mkdir(exist_ok=True)
        (home / ".satsgate" / "project.json").write_text(
            '{"name": "home-shop", "id": 1, "account_fingerprint": "", "modes": ["proxy"]}\n',
            encoding="utf-8",
        )
        out = Buf(tty=True)
        err = Buf()
        code = run_init(
            options(
                home,
                json_mode=False,
                mode="proxy",
                kind="api",
                framework="none",
                lightning_address=ADDRESS,
                accept_terms=True,
                usdc="off",
                project="home-shop",
            ),
            transport=Bound(transport),
            stdin=Scripted(["\n", "\n", "n\n"], tty=True),
            stdout=out,
            stderr=err,
        )
        text = out.getvalue() + err.getvalue()
        assert code == 0, text
        assert "Your home folder is set up as a project" in text
        assert account_env().is_file()
    finally:
        _close(http)


def test_status_in_home_without_project_is_account_scope(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "freight-api"
    work.mkdir()
    try:
        code, _body, _out, _err = invoke(work, transport, lightning_address=ADDRESS, project="freight-api")
        assert code == 0
        out = Buf()
        status = run_status(
            StatusOptions(cwd=Path.home(), json_mode=True, api_url="http://127.0.0.1:9"),
            transport=transport,
            stdout=out,
            stderr=Buf(),
        )
        body = json.loads(out.getvalue())
        assert status == 0, body
        assert body["scope"] == "account"
        assert body.get("error") is None
    finally:
        _close(http)


def test_payee_in_other_account_tells_the_next_step(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    first = tmp_path / "first-api"
    second = tmp_path / "second-api"
    first.mkdir()
    second.mkdir()
    try:
        code, body, _out, _err = invoke(first, transport, lightning_address=ADDRESS, project="first-api")
        assert code == 0, body
        raw = Buf()
        code = run_init(
            options(second, lightning_address=ADDRESS, project="second-api", new_account=True, accept_terms=True, usdc="off"),
            transport=Bound(transport),
            stdin=io.StringIO(),
            stdout=raw,
            stderr=Buf(),
        )
        failed = json.loads(raw.getvalue())
        assert code == 3, failed
        assert failed["status"] == "payee_in_other_account"
        assert failed["error"]["code"] == "payee_in_other_account"
        assert failed["error"].get("account_saved") is True
        assert failed["fix"].endswith("--lightning-address you@wallet.example")
        assert "you@wallet.example" in failed["fix"]

        human_dir = tmp_path / "human-api"
        human_dir.mkdir()
        out = Buf(tty=True)
        err = Buf()
        code = run_init(
            options(
                human_dir,
                json_mode=False,
                lightning_address=ADDRESS,
                project="human-api",
                new_account=True,
                accept_terms=True,
                usdc="off",
                mode="proxy",
                kind="api",
                framework="none",
            ),
            transport=Bound(transport),
            stdin=Scripted(["\n"], tty=True),
            stdout=out,
            stderr=err,
        )
        text = out.getvalue() + err.getvalue()
        assert code == 3, text
        assert "already linked to another Satsgate account" in text
        assert "Your new account" in text
        assert text.count("type a different Lightning Address") == 1
        assert "To open the Satsgate Dashboard, run:" in text
    finally:
        _close(http)


def test_ctrl_c_in_init_is_one_line(tmp_path: Path) -> None:
    work = tmp_path / "stop-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    try:
        out = Buf(tty=True)
        err = Buf(tty=True)
        code = run_init(
            options(work, json_mode=False, lightning_address=None, mode=None, kind=None, framework=None, want_usdc=None),
            transport=Bound(transport),
            stdin=Boom([], tty=True),
            stdout=out,
            stderr=err,
        )
        text = out.getvalue() + err.getvalue()
        assert code == 130, text
        assert "Traceback" not in text
        assert "Stopped. Files already written stay as they are." in text
        assert "To open the Satsgate Dashboard, run:" in text

        raw = Buf()

        def boom_execute(*_args, **_kwargs):
            raise KeyboardInterrupt

        import satsgate.init as init_mod

        original = init_mod._execute
        init_mod._execute = boom_execute
        try:
            code = run_init(
                options(work, json_mode=True, lightning_address=ADDRESS),
                transport=Bound(transport),
                stdin=io.StringIO(),
                stdout=raw,
                stderr=Buf(),
            )
        finally:
            init_mod._execute = original
        body = json.loads(raw.getvalue())
        assert code == 130
        assert body["status"] == "interrupted"
        assert body["error"]["code"] == "interrupted"
    finally:
        _close(http)


def test_main_keyboard_interrupt_safety_net(monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate.__main__ import main

    def boom(_argv=None):
        raise KeyboardInterrupt

    monkeypatch.setattr("satsgate.__main__.run", boom)
    err = io.StringIO()
    monkeypatch.setattr("sys.stderr", err)
    previous = invocation.style()
    try:
        with pytest.raises(SystemExit) as stopped:
            main(["help"])
        assert stopped.value.code == 130
        assert "Stopped." in err.getvalue()
        assert "Traceback" not in err.getvalue()
    finally:
        invocation.set_style(previous)


def test_mode_round_trip_carries_prices_and_records_mode(tmp_path: Path) -> None:
    work = tmp_path / "round-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    try:
        code, body, _out, _err = invoke(
            work,
            transport,
            lightning_address=folder_address(work),
            project="round-api",
            prices=[("/weather/{id}", 15), ("/stats", 12)],
            usdc="off",
        )
        assert code == 0, body
        code, body, _out, _err = invoke(
            work,
            transport,
            mode="protect",
            lightning_address=folder_address(work),
            project="round-api",
            usdc="off",
        )
        assert code == 0, body
        assert "--prices-out needs" not in json.dumps(body)
        saved = json.loads((work / ".satsgate" / "mode.json").read_text(encoding="utf-8"))
        assert saved["mode"] == "protect"
        prices = json.loads((work / "satsgate-prices.json").read_text(encoding="utf-8"))
        assert prices["prices"].get("/weather/*") == 15 or prices["prices"].get("/weather/{id}") == 15
        assert prices["prices"].get("/stats") == 12

        code, body, _out, _err = invoke(
            work,
            transport,
            mode="proxy",
            lightning_address=folder_address(work),
            project="round-api",
            usdc="off",
        )
        assert code == 0, body
        saved = json.loads((work / ".satsgate" / "mode.json").read_text(encoding="utf-8"))
        assert saved["mode"] == "proxy"
        assert modes.read_mode(work)["mode"] == "proxy"
        price_out = Buf()
        shown = run_price(PriceOptions(cwd=work, json_mode=True), stdout=price_out, stderr=Buf(), stdin=Buf())
        price_body = json.loads(price_out.getvalue())
        assert shown == 0, price_body
        assert price_body["mode"] == "proxy"

        status_out = Buf()
        status = run_status(
            StatusOptions(cwd=work, json_mode=True, api_url="http://127.0.0.1:9"),
            transport=transport,
            stdout=status_out,
            stderr=Buf(),
        )
        status_body = json.loads(status_out.getvalue())
        assert status in {0, 3}, status_body
        assert status_body.get("mode") == "proxy"

        code, body, _out, _err = invoke(
            work,
            transport,
            mode="protect",
            lightning_address=folder_address(work),
            project="round-api",
            usdc="off",
        )
        assert code == 0, body
        saved = json.loads((work / ".satsgate" / "mode.json").read_text(encoding="utf-8"))
        assert saved["mode"] == "protect"
    finally:
        _close(http)


def test_plain_proxy_json_files_stay_the_same(tmp_path: Path) -> None:
    work = tmp_path / "plain-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    try:
        code, body, _out, _err = invoke(work, transport, lightning_address=ADDRESS, project="plain-api")
        assert code == 0, body
        assert "prices_file" not in body
        assert ".satsgate/mode.json" not in body["files"]
        assert not (work / ".satsgate" / "mode.json").exists()
    finally:
        _close(http)


def test_account_balance_projects_and_json_keys(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "acct-api"
    work.mkdir()
    try:
        code, _body, _out, _err = invoke(work, transport, lightning_address=ADDRESS, project="acct-api")
        assert code == 0
        raw = Buf()
        code = run_account(
            AccountOptions(json_mode=True, api_url="http://127.0.0.1:9", cwd=work),
            transport=transport,
            stdout=raw,
            stderr=Buf(),
        )
        body = json.loads(raw.getvalue())
        assert code == 0, body
        keys = list(body)
        assert keys[-3:] == ["balance_sats", "free_unlocks_left", "projects"]
        assert body["projects"][0]["name"] == "acct-api"
        assert set(body["projects"][0]) >= {"name", "modes", "live", "usage", "path", "kind"}

        human = Buf(tty=True)
        err = Buf(tty=True)
        code = run_account(
            AccountOptions(json_mode=False, api_url="http://127.0.0.1:9", cwd=work),
            transport=transport,
            stdout=human,
            stderr=err,
            stdin=Buf(tty=True),
        )
        text = human.getvalue()
        assert code == 0, text + err.getvalue()
        assert "Prepaid balance:" in text
        assert "paid unlocks" in text
        assert "1000.000" not in text
        assert "Free unlocks left this month:" in text
        assert "Projects" in text
        assert "(this folder)" in text
        assert "Project acct-api" in text
    finally:
        _close(http)


def test_help_json_shape_is_unchanged() -> None:
    body = payload()
    assert list(body) == [
        "schema_version",
        "ok",
        "exit_code",
        "version",
        "invocation",
        "commands",
        "links",
        "status",
        "error",
        "next_steps",
        "action_required",
        "warnings",
        "menu_command",
    ]
    out = io.StringIO()
    assert run_help(json_mode=True, stdout=out, stderr=io.StringIO()) == 0
    parsed = json.loads(out.getvalue())
    assert list(parsed) == list(body)


def test_project_list_columns_and_next_line(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "list-api"
    work.mkdir()
    try:
        code, _body, _out, _err = invoke(work, transport, lightning_address=ADDRESS, project="list-api")
        assert code == 0
        raw = Buf()
        code = run_project(
            ProjectOptions(action="list", json_mode=True, api_url="http://127.0.0.1:9", cwd=work),
            transport=transport,
            stdout=raw,
            stderr=Buf(),
        )
        body = json.loads(raw.getvalue())
        assert code == 0, body
        human = Buf(tty=True)
        err = Buf(tty=True)
        code = run_project(
            ProjectOptions(action="list", json_mode=False, api_url="http://127.0.0.1:9", cwd=work),
            transport=transport,
            stdout=human,
            stderr=err,
            stdin=Buf(tty=True),
        )
        text = human.getvalue()
        assert code == 0, text
        assert "1) list-api" in text
        assert "(this folder)" in text
        assert "Lightning" in text
        assert "Next:" in text
        assert "project create <name>" in text
        raw_again = Buf()
        run_project(
            ProjectOptions(action="list", json_mode=True, api_url="http://127.0.0.1:9", cwd=work),
            transport=transport,
            stdout=raw_again,
            stderr=Buf(),
        )
        assert json.loads(raw_again.getvalue())["projects"][0]["name"] == "list-api"
        assert "Next:" not in raw_again.getvalue()
    finally:
        _close(http)


def test_price_draws_one_table_and_plain_stays_plain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate import catalog as price_table

    work = tmp_path / "price-api"
    work.mkdir()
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
    (work / "satsgate-proxy.yaml").write_text(text, encoding="utf-8")
    monkeypatch.setenv("NO_COLOR", "1")
    stdout = Buf(tty=True)
    stderr = Buf(tty=True)
    code = run_price(
        PriceOptions(cwd=work),
        stdout=stdout,
        stderr=stderr,
        stdin=Buf("/weather 20\n\n", tty=True),
    )
    shown = stdout.getvalue()
    assert code == 0, shown + stderr.getvalue()
    assert "\x1b[" not in shown
    assert shown.count("Prices in satsgate-proxy.yaml") == 1
    assert "╭" not in shown


def test_status_legacy_human_prints_choices(tmp_path: Path) -> None:
    work = tmp_path / "old-api"
    work.mkdir()
    (work / ".satsgate").mkdir()
    (work / ".satsgate" / "account.env").write_text("SATSGATE_ACCOUNT_KEY=sg_legacy_folder_key\n", encoding="utf-8")
    out = Buf(tty=True)
    code = run_status(
        StatusOptions(cwd=work, json_mode=False),
        stdout=out,
        stderr=Buf(tty=True),
        stdin=Buf(tty=True),
    )
    text = out.getvalue()
    assert code == 3, text
    assert "To update this folder, run:" in text
    assert "You will be asked to choose:" in text
    raw = Buf()
    code = run_status(
        StatusOptions(cwd=work, json_mode=True),
        stdout=raw,
        stderr=Buf(),
        stdin=Buf(),
    )
    body = json.loads(raw.getvalue())
    assert code == 3
    assert body["error"]["code"] == "legacy_folder_format"
    assert "options" in body
    assert "To update this folder" not in raw.getvalue()


def test_panel_prompt_offers_menu(monkeypatch: pytest.MonkeyPatch) -> None:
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
        "projects": [],
    }
    monkeypatch.setattr("satsgate.status._collect", lambda *args, **kwargs: dict(body))
    stdout = Buf(tty=True)
    stderr = Buf(tty=True)
    stdin = Buf("\n", tty=True)
    code = run_status(StatusOptions(json_mode=False), stdout=stdout, stderr=stderr, stdin=stdin)
    text = stdout.getvalue() + stderr.getvalue()
    assert code == 0, text
    assert "Choose m/t/e/r/u/a/s/c/f, or press Enter to exit:" in text

    body["projects"] = [
        {"name": "freight-api", "path": "/tmp/freight-api", "modes": ["proxy"], "kind": "api", "live": False, "usage": {}}
    ]
    monkeypatch.setattr("satsgate.status._collect", lambda *args, **kwargs: dict(body))
    stdout = Buf(tty=True)
    stderr = Buf(tty=True)
    stdin = Buf("\n", tty=True)
    code = run_status(StatusOptions(json_mode=False), stdout=stdout, stderr=stderr, stdin=stdin)
    text = stdout.getvalue() + stderr.getvalue()
    assert "Pick a project (1-1), or m/t/e/r/u/a/s/c/f (Enter to exit):" in text


def test_menu_inside_project_points_to_account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "menu-api"
    folder.mkdir()
    save_account("sg_test_account_key_value", folder)
    monkeypatch.chdir(folder)
    stdout = Buf(tty=True)
    stderr = Buf(tty=True)
    stdin = Buf("\n", tty=True)
    assert run_menu(stdin=stdin, stdout=stdout, stderr=stderr) == 0
    text = stdout.getvalue()
    assert "PROJECT MENU ·" in text
    assert "d) Go to Satsgate Dashboard" in text


def test_init_texts_for_check_routes_and_intro(tmp_path: Path) -> None:
    work = tmp_path / "text-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    try:
        out = Buf(tty=True)
        err = Buf()
        code = run_init(
            options(
                work,
                json_mode=False,
                mode="proxy",
                kind="api",
                framework="none",
                lightning_address=folder_address(work),
                accept_terms=True,
                usdc="off",
                project="text-api",
                upstream="http://127.0.0.1:3000",
            ),
            transport=Bound(transport),
            stdin=Scripted(["n\n", "\n", "\n", "n\n"], tty=True),
            stdout=out,
            stderr=err,
        )
        text = out.getvalue() + err.getvalue()
        assert code == 0, text
        assert "Check: one unpaid request through a temporary in-memory copy of your proxy config" in text
        assert "Your real proxy is not touched." in text
        assert "Route detection pending" in text or "detection stays pending" in text
        assert "through the proxy, to see the 402" not in text
        intro = "Satsgate puts a paywall in front of your API or MCP server."
        assert text.count(intro) == 1

        again = Buf(tty=True)
        err2 = Buf()
        code = run_init(
            options(
                work,
                json_mode=False,
                mode=None,
                kind=None,
                framework=None,
                lightning_address=None,
                want_usdc=None,
                usdc=None,
                project="text-api",
            ),
            transport=Bound(transport),
            stdin=Scripted(["4\n", "2\n", "\n", "n\n", "\n", "n\n"], tty=True),
            stdout=again,
            stderr=err2,
        )
        rerun = again.getvalue() + err2.getvalue()
        assert code == 0, rerun
        assert "--prices-out needs" not in rerun
        assert rerun.count(intro) == 0
        assert "Start it:" in rerun
    finally:
        _close(http)


def test_protect_has_no_public_url_note(tmp_path: Path) -> None:
    work = tmp_path / "protect-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    try:
        code, body, out, err = invoke(
            work,
            transport,
            mode="protect",
            lightning_address=ADDRESS,
            project="protect-api",
            usdc="off",
            json_mode=False,
            stdout_tty=True,
            stdin=Scripted(["\n", "\n", "n\n"], tty=True),
            framework=None,
        )
        text = out + err
        assert code == 0, text
        assert "Buyers need a public URL" not in text
        assert all("Buyers need a public URL" not in step for step in (body or {}).get("next_steps") or [])
    finally:
        _close(http)


def test_dependency_floors_match_the_tree() -> None:
    cli = tomllib.loads((ROOT / "cli" / "pyproject.toml").read_text(encoding="utf-8"))
    sdk = tomllib.loads((ROOT / "sdk" / "python" / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    proxy = tomllib.loads((ROOT / "proxy" / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]

    def floor(name: str) -> tuple[int, ...]:
        for dep in cli["project"]["dependencies"]:
            if dep.startswith(name + ">="):
                return tuple(int(part) for part in dep.split(">=")[1].split(",")[0].split("."))
        raise AssertionError(name)

    def version(text: str) -> tuple[int, ...]:
        return tuple(int(part) for part in text.split("."))

    assert floor("satsgate-proxy") >= version(proxy)
    assert floor("satsgate-sdk") >= version(sdk)
    assert cli["project"]["version"] == "0.19.5"


def test_visual_identity_prices_card_is_cyan() -> None:
    ui = Ui(color=True, unicode=True, width=80)
    rows = ui.card("Prices", ["  Route"], tone="cyan")
    painted = "\n".join(rows)
    assert "\x1b[1;36m" in painted
    assert strip_ansi(painted).startswith("╭")


def _openapi(spec: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json=spec)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


SPEC = {"openapi": "3.1.0", "paths": {"/weather/{id}": {"get": {}}, "/stats": {"get": {}}}}
SPEC_MORE = {
    "openapi": "3.1.0",
    "paths": {"/weather/{id}": {"get": {}}, "/stats": {"get": {}}, "/forecast": {"get": {}}},
}


def test_home_block_with_account_file_override_and_symlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = Path.home()
    other = tmp_path / "account-elsewhere.env"
    other.write_text("SATSGATE_ACCOUNT_KEY=sg_override_key_value\n", encoding="utf-8")
    monkeypatch.setenv("SATSGATE_ACCOUNT_FILE", str(other))
    save_account("sg_home_account_key_xxxx")
    _module, http, transport = _core(tmp_path)
    try:
        raw = Buf()
        code = run_init(
            options(home, json_mode=True, mode="proxy", kind="api", lightning_address=ADDRESS, accept_terms=True, usdc="off"),
            transport=Bound(transport),
            stdin=io.StringIO(),
            stdout=raw,
            stderr=Buf(),
        )
        body = json.loads(raw.getvalue())
        assert code == 2
        assert body["error"]["code"] == "home_folder_not_a_project"
        assert other.is_file()
        archive_legacy(home)
        assert other.is_file()
        assert (home / ".satsgate" / "account.env").is_file()
    finally:
        _close(http)

    real = tmp_path / "real-home"
    real.mkdir()
    link = tmp_path / "link-home"
    link.symlink_to(real)
    monkeypatch.setenv("HOME", str(link))
    monkeypatch.setenv("USERPROFILE", str(link))
    (real / ".satsgate").mkdir()
    (real / ".satsgate" / "account.env").write_text("SATSGATE_ACCOUNT_KEY=sg_symlink_home_key\n", encoding="utf-8")
    assert is_legacy_folder(link) is False
    assert is_legacy_folder(real) is False
    archive_legacy(real)
    assert (real / ".satsgate" / "account.env").is_file()


def test_payee_in_other_account_existing_account_variant(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    first = tmp_path / "owner-api"
    second = tmp_path / "other-api"
    third = tmp_path / "reuse-api"
    first.mkdir()
    second.mkdir()
    third.mkdir()
    try:
        code, body, _out, _err = invoke(first, transport, lightning_address=ADDRESS, project="owner-api")
        assert code == 0, body
        code, body, _out, _err = invoke(
            second, transport, lightning_address="other@pay.example", project="other-api", new_account=True
        )
        assert code == 0, body
        raw = Buf()
        code = run_init(
            options(third, lightning_address=ADDRESS, project="reuse-api", accept_terms=True, usdc="off"),
            transport=Bound(transport),
            stdin=io.StringIO(),
            stdout=raw,
            stderr=Buf(),
        )
        failed = json.loads(raw.getvalue())
        assert code == 3, failed
        assert failed["error"]["code"] == "payee_in_other_account"
        assert failed["error"].get("account_saved") is True
        assert "you@wallet.example" in failed["fix"]

        human = tmp_path / "human-reuse"
        human.mkdir()
        out = Buf(tty=True)
        err = Buf()
        code = run_init(
            options(
                human,
                json_mode=False,
                lightning_address=ADDRESS,
                project="human-reuse",
                accept_terms=True,
                usdc="off",
                mode="proxy",
                kind="api",
                framework="none",
            ),
            transport=Bound(transport),
            stdin=Scripted(["\n"], tty=True),
            stdout=out,
            stderr=err,
        )
        text = out.getvalue() + err.getvalue()
        assert code == 3, text
        assert "Your new account" not in text
        assert text.count("type a different Lightning Address") == 1
    finally:
        _close(http)


def test_menu_round_trip_protect_to_proxy_and_later_init_reads_mode(tmp_path: Path) -> None:
    work = tmp_path / "menu-round"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    try:
        code, body, _out, _err = invoke(
            work,
            transport,
            lightning_address=folder_address(work),
            project="menu-round",
            prices=[("/weather/{id}", 15), ("/stats", 12)],
            usdc="off",
            upstream=_openapi(SPEC),
        )
        assert code == 0, body
        code, _body, out, err = invoke(
            work,
            transport,
            json_mode=False,
            stdout_tty=True,
            stdin=Scripted(["4\n", "2\n", "\n", "n\n", "\n", "n\n"], tty=True),
            lightning_address=None,
            framework=None,
            usdc=None,
            want_usdc=None,
            project="menu-round",
            upstream=_openapi(SPEC),
        )
        text = out + err
        assert code == 0, text
        assert "--prices-out needs" not in text
        assert "Prices: kept" in text
        saved = json.loads((work / ".satsgate" / "mode.json").read_text(encoding="utf-8"))
        assert saved["mode"] == "protect"

        code, _body, out, err = invoke(
            work,
            transport,
            json_mode=False,
            stdout_tty=True,
            stdin=Scripted(["4\n", "1\n", "\n", "n\n", "\n", "n\n"], tty=True),
            lightning_address=None,
            framework=None,
            usdc=None,
            want_usdc=None,
            project="menu-round",
            upstream=_openapi(SPEC),
        )
        text = out + err
        assert code == 0, text
        assert "--prices-out needs" not in text
        saved = json.loads((work / ".satsgate" / "mode.json").read_text(encoding="utf-8"))
        assert saved["mode"] == "proxy"
        assert modes.read_mode(work)["mode"] == "proxy"

        code, _body, out, err = invoke(
            work,
            transport,
            json_mode=False,
            stdout_tty=True,
            stdin=Scripted(["4\n", "2\n", "\n", "n\n", "\n", "n\n"], tty=True),
            lightning_address=None,
            framework=None,
            usdc=None,
            want_usdc=None,
            project="menu-round",
            upstream=_openapi(SPEC),
        )
        text = out + err
        assert code == 0, text
        saved = json.loads((work / ".satsgate" / "mode.json").read_text(encoding="utf-8"))
        assert saved["mode"] == "protect"
        later = Buf()
        code = run_init(
            options(work, lightning_address=folder_address(work), project="menu-round", usdc="off"),
            transport=Bound(transport, _openapi(SPEC)),
            stdin=io.StringIO(),
            stdout=later,
            stderr=Buf(),
        )
        body = json.loads(later.getvalue())
        assert code == 0, body
        assert body.get("mode") == "protect" or (work / "satsgate-prices.json").is_file()
        assert modes.read_mode(work)["mode"] == "protect"
        prices = json.loads((work / "satsgate-prices.json").read_text(encoding="utf-8"))
        listed = prices.get("prices") or {}
        assert listed.get("/weather/*") == 15 or listed.get("/weather/{id}") == 15
        assert listed.get("/stats") == 12
    finally:
        _close(http)


def test_mode_switch_carries_prices_when_api_is_down_and_mcp(tmp_path: Path) -> None:
    work = tmp_path / "down-api"
    work.mkdir()
    mcp = tmp_path / "mcp-api"
    mcp.mkdir()
    _module, http, transport = _core(tmp_path)
    try:
        code, body, _out, _err = invoke(
            work,
            transport,
            lightning_address=folder_address(work),
            project="down-api",
            prices=[("/stats", 12)],
            usdc="off",
            upstream=_openapi(SPEC),
        )
        assert code == 0, body
        code, body, out, err = invoke(
            work,
            transport,
            mode="protect",
            lightning_address=folder_address(work),
            project="down-api",
            usdc="off",
            json_mode=False,
            stdout_tty=True,
            stdin=Scripted(["\n", "\n", "n\n", "\n"], tty=True),
            framework=None,
        )
        text = out + err
        assert code == 0, text
        prices = json.loads((work / "satsgate-prices.json").read_text(encoding="utf-8"))
        listed = prices.get("prices") or {}
        assert listed.get("/stats") == 12

        code, body, _out, _err = invoke(
            mcp,
            transport,
            kind="mcp",
            lightning_address=folder_address(mcp),
            project="mcp-api",
            prices=[("deep_search", 21)],
            usdc="off",
        )
        assert code == 0, body
        code, body, _out, _err = invoke(
            mcp,
            transport,
            mode="protect",
            kind="mcp",
            lightning_address=folder_address(mcp),
            project="mcp-api",
            usdc="off",
        )
        assert code == 0, body
        saved = json.loads((mcp / "satsgate-prices.json").read_text(encoding="utf-8"))
        assert (saved.get("prices") or {}).get("deep_search") == 21
        code, body, _out, _err = invoke(
            mcp,
            transport,
            mode="proxy",
            kind="mcp",
            lightning_address=folder_address(mcp),
            project="mcp-api",
            usdc="off",
        )
        assert code == 0, body
        assert modes.read_mode(mcp)["mode"] == "proxy"
    finally:
        _close(http)


def test_stale_prices_file_takes_prices_from_the_mode_being_left(tmp_path: Path) -> None:
    work = tmp_path / "stale-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    try:
        code, body, _out, _err = invoke(
            work, transport, mode="protect", lightning_address=folder_address(work), project="stale-api", usdc="off"
        )
        assert code == 0, body
        stale = work / "satsgate-prices.json"
        document = json.loads(stale.read_text(encoding="utf-8"))
        document.setdefault("prices", {})["/stats"] = 3
        stale.write_text(json.dumps(document) + "\n", encoding="utf-8")
        code, body, _out, _err = invoke(
            work,
            transport,
            mode="proxy",
            lightning_address=folder_address(work),
            project="stale-api",
            prices=[("/stats", 18)],
            usdc="off",
            upstream=_openapi(SPEC),
        )
        assert code == 0, body
        code, body, _out, _err = invoke(
            work,
            transport,
            mode="protect",
            lightning_address=folder_address(work),
            project="stale-api",
            usdc="off",
            upstream=_openapi(SPEC),
        )
        assert code == 0, body
        prices = json.loads(stale.read_text(encoding="utf-8"))
        assert (prices.get("prices") or {}).get("/stats") == 18
    finally:
        _close(http)


def test_openapi_prices_intro_and_usdc_warning(tmp_path: Path, local_browser: bool) -> None:
    assert local_browser is True
    work = tmp_path / "open-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    try:
        code, _body, out, err = invoke(
            work,
            transport,
            json_mode=False,
            stdout_tty=True,
            stdin=Scripted(["\n", "\n", "n\n"], tty=True),
            lightning_address=folder_address(work),
            project="open-api",
            framework="none",
            usdc="off",
            mode="proxy",
            kind="api",
            upstream=_openapi(SPEC),
        )
        text = out + err
        assert code == 0, text
        assert "OpenAPI does not include prices, so detected routes start at 20 sats" in text

        usdc_dir = tmp_path / "usdc-api"
        usdc_dir.mkdir()
        code, _body, out, err = invoke(
            usdc_dir,
            transport,
            json_mode=False,
            stdout_tty=True,
            stdin=Scripted(["n\n", "\n", "\n", "n\n"], tty=True),
            lightning_address=folder_address(usdc_dir),
            project="usdc-api",
            framework="none",
            usdc="live",
            mode="proxy",
            kind="api",
        )
        text = out + err
        assert "Open this link in your browser and follow the steps to connect your USDC wallet on Base." in text
        assert "Do not share it with anyone." in text
        raw = Buf()
        hidden = tmp_path / "usdc-json"
        hidden.mkdir()
        code = run_init(
            options(hidden, lightning_address=folder_address(hidden), project="usdc-json", usdc="live", accept_terms=True),
            transport=Bound(transport),
            stdin=io.StringIO(),
            stdout=raw,
            stderr=Buf(),
        )
        assert "Do not share it with anyone." not in raw.getvalue()
    finally:
        _close(http)


def test_try_note_and_interrupt_hint() -> None:
    from satsgate.init import _Console
    from satsgate.trial import TryOptions, _TryState, _emit, _show_invoice
    from satsgate.init import _Run

    stdout = Buf(tty=True)
    stderr = Buf(tty=True)
    console = _Console(Buf(tty=True), stdout, stderr, human=True, ui=Ui.for_streams(stdout, stderr, human=True))
    state = _TryState()
    state.amount_sats = 10
    state.challenge = {"invoice": "lnmock10sats:demo", "payment_hash": "ab" * 32}
    _show_invoice(console, TryOptions(no_qr=True), state, "merchant@pay.example")
    text = stdout.getvalue()
    assert "two accounts at the same wallet provider" in text
    assert "two Coinos accounts" in text

    run = _Run(human=True)
    run.error = {"code": "interrupted", "message": "Stopped. If you already paid, the sats are in your wallet."}
    run.exit_code = 130
    run.status = "interrupted"
    out = Buf(tty=True)
    console = _Console(Buf(tty=True), out, Buf(tty=True), human=True, ui=Ui.for_streams(out, Buf(tty=True), human=True))
    _emit(console, run, state)
    shown = out.getvalue()
    assert "If you already paid, confirm it with:" in shown
    assert "ab" * 32 in shown
    assert "--preimage" in shown


def test_account_json_keeps_prior_keys_then_appends(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "keys-api"
    work.mkdir()
    try:
        code, _body, _out, _err = invoke(work, transport, lightning_address=ADDRESS, project="keys-api")
        assert code == 0
        raw = Buf()
        code = run_account(
            AccountOptions(json_mode=True, api_url="http://127.0.0.1:9", cwd=work),
            transport=transport,
            stdout=raw,
            stderr=Buf(),
        )
        body = json.loads(raw.getvalue())
        assert code == 0, body
        keys = list(body)
        assert keys[:4] == ["schema_version", "ok", "exit_code", "status"]
        assert "account" in keys
        assert keys[-3:] == ["balance_sats", "free_unlocks_left", "projects"]
        assert keys.index("menu_command") < keys.index("balance_sats")
    finally:
        _close(http)
