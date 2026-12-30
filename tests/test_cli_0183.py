"""CLI 0.18.3: price-editor polish, empty site message, home-folder card, USDC, and navigation."""

from __future__ import annotations

import inspect
import io
import json
import os
import queue
import threading
import time
from pathlib import Path

import httpx
import pytest

from account_home import save_account
from satsgate import catalog as price_table
from satsgate import invocation
from satsgate.closing import DASHBOARD_NAV_TEXT
from satsgate.helpcmd import PROJECT_MENU_ROWS, payload, run_help, run_menu
from satsgate.init import run_init
from satsgate.price import PriceOptions, run_price
from satsgate.sitecmd import SiteOptions, run_site
from satsgate.status import StatusOptions, run_status
from satsgate.ui import Ui, strip_ansi
from satsgate.usdccmd import UsdcOptions, run_usdc
from satsgate.__main__ import build_parser, run


API = "https://api.test"
KEY = "sg_test_account_key_value"
ADDR = "0xA3B0123456789064ae"
LINK = "https://connect.example/one-time-wallet-link"


class _TTY(io.StringIO):
    def __init__(self, text: str = "", *, tty: bool = True) -> None:
        super().__init__(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


class _Boom(io.StringIO):
    def isatty(self) -> bool:
        return False

    def readline(self) -> str:
        raise AssertionError("stdin must not be read")


class _Hold(_TTY):
    """First line is the browser answer; later reads wait so the wallet poll can finish."""

    def __init__(self, first: str) -> None:
        super().__init__("")
        self._first = first
        self._reads = 0

    def readline(self) -> str:
        self._reads += 1
        if self._reads == 1:
            return self._first
        time.sleep(2)
        return "\n"


def _color(monkeypatch: pytest.MonkeyPatch, *, width: int = 80) -> None:
    monkeypatch.setattr(
        "satsgate.ui.Ui.for_streams",
        lambda *args, **kwargs: Ui(color=True, unicode=True, width=width),
    )


def _project(folder: Path, name: str = "freight-api") -> None:
    state = folder / ".satsgate"
    state.mkdir(parents=True, exist_ok=True)
    (state / "project.json").write_text(
        json.dumps({"name": name, "id": 1, "account_fingerprint": "", "modes": ["proxy"]}) + "\n",
        encoding="utf-8",
    )


def _client_info(**overrides: object) -> dict:
    info = {
        "ok": True,
        "client_id": 7,
        "payee_lightning_address": "merchant@pay.example",
        "payee_evm_verified": False,
        "payee_flagged": False,
        "payee_evm_address": None,
        "suspended": False,
        "quota_remaining": 420,
        "quota_resets_at": "2027-01-01T00:00:00Z",
        "balance_sats": 1400,
        "balance_msat": 1_400_000,
        "projects": [],
    }
    info.update(overrides)
    return info


def _usdc_handler(
    *,
    verified: bool = False,
    flagged: bool = False,
    verified_later: bool = False,
    status: int = 200,
    connect_calls: list | None = None,
):
    state = {"gets": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if status != 200 and request.url.path.endswith("/v1/client"):
            return httpx.Response(status, json={"ok": False, "error": "invalid_api_key"})
        if request.url.path.endswith("/payee/evm/connect"):
            if connect_calls is not None:
                connect_calls.append(str(request.url))
            return httpx.Response(
                200,
                json={"ok": True, "connect_url": LINK, "expires_at": int(time.time()) + 3600},
            )
        if request.url.path.endswith("/v1/client"):
            state["gets"] += 1
            body = _client_info(
                payee_evm_verified=verified,
                payee_flagged=flagged,
                payee_evm_address=ADDR if verified or verified_later else None,
            )
            if verified_later and state["gets"] > 1:
                body["payee_evm_verified"] = True
                body["payee_evm_address"] = ADDR
            return httpx.Response(200, json=body)
        return httpx.Response(404, json={"ok": False, "error": "missing"})

    return handler


def _drive(table: price_table.Catalog, answers: list[str]) -> list[str]:
    said: list[str] = []
    pending = list(answers)

    def ask(_prompt: str) -> str:
        if not pending:
            raise AssertionError("unexpected editor read")
        return pending.pop(0)

    price_table.review(table, ask, said.append, can_toggle_usdc=True, usdc_on_mode="live")
    assert pending == []
    return said


def _api_table(routes: list[str]) -> price_table.Catalog:
    table = price_table.new_catalog("api")
    price_table.add_detected(table, routes)
    return table


def _row_number(table: price_table.Catalog, target: str) -> int:
    shown = price_table._shown_rows(table, set())
    for number, row in enumerate(shown, start=1):
        if row.target == target:
            return number
    raise AssertionError(target)


# --- 3.1 example ------------------------------------------------------------


def test_example_prefers_a_multi_segment_route() -> None:
    table = _api_table(["/ping", "/v1/alerts"])
    help_line = price_table.editor_help(table)
    number = _row_number(table, "/v1/alerts")
    assert f'"/v1/alerts=15" or "{number}=15"' in help_line
    assert '"/ping=15"' not in help_line
    only_ping = _api_table(["/ping"])
    ping_help = price_table.editor_help(only_ping)
    ping_number = _row_number(only_ping, "/ping")
    assert f'"/ping=15" or "{ping_number}=15"' in ping_help


def test_example_ignores_a_multi_segment_route_hidden_in_a_group() -> None:
    routes = [f"/g{group}/r{item}" for group in range(4) for item in range(8)]
    routes.append("/solo")
    table = _api_table(routes)
    help_line = price_table.editor_help(table)
    assert '"/solo=15"' in help_line
    assert "/g0/r0" not in help_line.split("Examples:", 1)[1]


def test_example_skips_mcp_free_default_and_catch_all() -> None:
    tools = price_table.new_catalog("mcp")
    price_table.add_detected(tools, ["deep_search", "other_tool"])
    assert price_table.editor_help(tools).startswith(
        'Type a change and press Enter. Examples: "deep_search=25" or "1=25"'
    )
    empty = price_table.new_catalog("api")
    help_line = price_table.editor_help(empty)
    assert "/health" not in help_line.split("Examples:", 1)[1].split("/health=5", 1)[0]
    assert '"6=15" or "default=15"' in help_line


# --- 3.1 notice -------------------------------------------------------------


def test_new_route_that_ends_like_a_listed_one_prints_the_notice() -> None:
    table = _api_table(["/v1/tariffs/search"])
    said = _drive(table, ["/search=15\n", "\n"])
    text = "\n".join(said)
    assert table.find("/search") is not None
    number = _row_number(table, "/v1/tariffs/search")
    notice = (
        f'Added new route /search (15 sats). Did you mean #{number} /v1/tariffs/search? '
        'Use "/search=remove" to drop it.'
    )
    assert notice in text
    assert text.index("/search") < text.index(notice)
    free = _api_table(["/v1/tariffs/search"])
    free_said = "\n".join(_drive(free, ["/search=free\n", "\n"]))
    free_number = _row_number(free, "/v1/tariffs/search")
    assert (
        f'Added new route /search (free). Did you mean #{free_number} /v1/tariffs/search? '
        'Use "/search=remove" to drop it.'
    ) in free_said


def test_notice_lists_two_and_three_matches() -> None:
    two = _api_table(["/v1/a/search", "/v2/b/search"])
    two_text = "\n".join(_drive(two, ["/search=15\n", "\n"]))
    n1 = _row_number(two, "/v1/a/search")
    n2 = _row_number(two, "/v2/b/search")
    assert f"Did you mean #{n1} /v1/a/search or #{n2} /v2/b/search?" in two_text
    three = _api_table(["/v1/a/search", "/v2/b/search", "/v3/c/search"])
    three_text = "\n".join(_drive(three, ["/search=15\n", "\n"]))
    a = _row_number(three, "/v1/a/search")
    b = _row_number(three, "/v2/b/search")
    assert f"Did you mean #{a} /v1/a/search, #{b} /v2/b/search, or 1 more?" in three_text
    assert "/v3/c/search" not in three_text.split("Did you mean", 1)[1]


def test_notice_omits_the_number_when_the_match_is_hidden() -> None:
    routes = [f"/g{group}/r{item}" for group in range(4) for item in range(8)]
    routes.extend(["/v1/tariffs/search", "/v1/tariffs/other"])
    table = _api_table(routes)
    text = "\n".join(_drive(table, ["/search=15\n", "\n"]))
    assert "Did you mean /v1/tariffs/search?" in text
    assert "Did you mean #" not in text


def test_notice_is_silent_for_existing_rows_and_other_edits() -> None:
    table = _api_table(["/v1/tariffs/search", "/search"])
    text = "\n".join(_drive(table, ["/search=20\n", "\n"]))
    assert "Did you mean" not in text
    numbered = _api_table(["/v1/tariffs/search"])
    number = _row_number(numbered, "/v1/tariffs/search")
    assert "Did you mean" not in "\n".join(_drive(numbered, [f"{number}=20\n", "\n"]))
    removed = _api_table(["/v1/tariffs/search"])
    assert "Did you mean" not in "\n".join(_drive(removed, ["/v1/tariffs/search=remove\n", "\n"]))
    defaulted = _api_table(["/v1/tariffs/search"])
    assert "Did you mean" not in "\n".join(_drive(defaulted, ["default=25\n", "\n"]))
    tools = price_table.new_catalog("mcp")
    price_table.add_detected(tools, ["search", "deep_search"])
    assert "Did you mean" not in "\n".join(_drive(tools, ["other=15\n", "\n"]))
    lonely = _api_table(["/v1/alerts"])
    assert "Did you mean" not in "\n".join(_drive(lonely, ["/search=15\n", "\n"]))
    batch = _api_table(["/v1/tariffs/search"])
    rejected = "\n".join(_drive(batch, ["/search=15, nope\n", "\n"]))
    assert "Nothing was changed." in rejected
    assert "Did you mean" not in rejected
    assert batch.find("/search") is None


def test_comma_batch_prints_one_notice_per_added_route() -> None:
    table = _api_table(["/v1/a/search", "/v1/b/alerts"])
    text = "\n".join(_drive(table, ["/search=15, /alerts=free\n", "\n"]))
    assert text.count("Added new route") == 2
    assert text.index("Added new route /search") < text.index("Added new route /alerts")
    assert text.index("USDC on Base:") < text.index("Added new route /search")


def test_direct_price_json_is_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "my-api"
    folder.mkdir()
    _project(folder)
    save_account(KEY, folder)
    table = _api_table(["/v1/tariffs/search"])
    (folder / "satsgate-proxy.yaml").write_text(
        price_table.render(
            table,
            api_url="https://api.satsgate.org",
            upstream="http://127.0.0.1:3000",
            public_base="http://127.0.0.1:8080",
            config="satsgate-proxy.yaml",
            start="satsgate-proxy --config satsgate-proxy.yaml",
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(folder)
    stdout = io.StringIO()
    code = run_price(
        PriceOptions(changes=[("/search", 15)], json_mode=True, cwd=folder),
        stdout=stdout,
        stderr=io.StringIO(),
        stdin=io.StringIO(),
    )
    body = json.loads(stdout.getvalue())
    assert code == 0, body
    assert "Did you mean" not in stdout.getvalue()
    assert any(item.get("target") == "/search" for item in body.get("changes") or body.get("catalog") or [])


# --- 3.2 site ---------------------------------------------------------------


def test_empty_site_list_asks_for_a_project_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    save_account(KEY)

    def sites(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "sites": []})

    for style, prefix in ((None, "uvx satsgate"), ("module", "python -m satsgate")):
        invocation.set_style(style)
        try:
            shown = _TTY()
            assert (
                run_site(
                    SiteOptions(cwd=tmp_path, api_url=API),
                    transport=httpx.MockTransport(sites),
                    stdin=_TTY(),
                    stdout=shown,
                    stderr=_TTY(),
                )
                == 0
            )
            lines = [line for line in shown.getvalue().splitlines() if line.strip() and not line.startswith("Go to ")]
            assert lines[0] == "No hosted gate sites on this account."
            assert lines[1] == "To set one up, on the machine where your project will run, open a project folder and run:"
            assert lines[2].strip() == "cd your-project-folder"
            assert lines[3].strip() == f"{prefix} init --mode gate"
        finally:
            invocation.set_style(None)

    listed = io.StringIO()
    assert (
        run_site(
            SiteOptions(json_mode=True, cwd=tmp_path, api_url=API),
            transport=httpx.MockTransport(sites),
            stdout=listed,
            stderr=io.StringIO(),
        )
        == 0
    )
    body = json.loads(listed.getvalue())
    assert list(body) == [
        "schema_version",
        "ok",
        "exit_code",
        "status",
        "count",
        "sites",
        "error",
        "next_steps",
        "action_required",
        "warnings",
        "menu_command",
    ]
    assert body["next_steps"] == []

    def some(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"ok": True, "sites": [{"slug": "my-api", "gate_url": "https://gate.example/my-api", "live": True, "routes": [{}]}]},
        )

    shown = _TTY()
    assert run_site(SiteOptions(cwd=tmp_path, api_url=API), transport=httpx.MockTransport(some), stdin=_TTY(), stdout=shown, stderr=_TTY()) == 0
    assert "my-api  live  https://gate.example/my-api  (1 route)" in shown.getvalue()

    _color(monkeypatch)
    colored = _TTY()
    invocation.set_style("module")
    try:
        assert run_site(SiteOptions(cwd=tmp_path, api_url=API), transport=httpx.MockTransport(sites), stdin=_TTY(), stdout=colored, stderr=_TTY()) == 0
        rendered = colored.getvalue()
        visible = strip_ansi(rendered)
        assert "Hosted gate sites" in visible
        assert "1;36" in rendered
        assert "cd your-project-folder" in visible
    finally:
        invocation.set_style(None)


# --- 3.3 home folder --------------------------------------------------------


def test_home_folder_dashboard_command_is_orange(monkeypatch: pytest.MonkeyPatch) -> None:
    save_account(KEY)
    invocation.set_style("module")
    try:
        home = Path.home()
        _color(monkeypatch)
        out = _TTY()
        code = run_price(PriceOptions(cwd=home, json_mode=False), stdout=out, stderr=_TTY(), stdin=_TTY())
        text = out.getvalue()
        assert code == 3, text
        visible = strip_ansi(text)
        assert "open the SATSGATE DASHBOARD:" in visible
        assert "\x1b[1;38;5;208mpython -m satsgate\x1b[0m" in text
        assert "\x1b[1;36m" in text
        assert "cd your-project-folder" in visible
        plain = _TTY()
        monkeypatch.setattr("satsgate.ui.Ui.for_streams", lambda *args, **kwargs: Ui())
        run_price(PriceOptions(cwd=home, json_mode=False), stdout=plain, stderr=_TTY(), stdin=_TTY())
        assert "\x1b[" not in plain.getvalue()
        assert "open the SATSGATE DASHBOARD:" in plain.getvalue()

        from init_harness import ADDRESS, options

        _color(monkeypatch)
        init_out = _TTY()
        code = run_init(
            options(home, json_mode=False, mode="proxy", kind="api", lightning_address=ADDRESS, accept_terms=True, usdc="off"),
            transport=httpx.MockTransport(lambda request: httpx.Response(500)),
            stdin=_TTY(""),
            stdout=init_out,
            stderr=_TTY(),
        )
        init_text = init_out.getvalue()
        assert code == 2, init_text
        assert "open the SATSGATE DASHBOARD:" in strip_ansi(init_text)
        assert "\x1b[1;38;5;208mpython -m satsgate\x1b[0m" in init_text
        raw = io.StringIO()
        code = run_init(
            options(home, json_mode=True, mode="proxy", kind="api", lightning_address=ADDRESS, accept_terms=True, usdc="off"),
            transport=httpx.MockTransport(lambda request: httpx.Response(500)),
            stdin=io.StringIO(),
            stdout=raw,
            stderr=io.StringIO(),
        )
        body = json.loads(raw.getvalue())
        assert code == 2, body
        assert "SATSGATE DASHBOARD" not in json.dumps(body)
        ui = Ui(color=True, unicode=True, width=80)
        other = "\n".join(ui.card("Welcome", ["hello", "  python -m satsgate"], tone="red"))
        assert "\x1b[1;38;5;208mpython -m satsgate\x1b[0m" not in other
    finally:
        invocation.set_style(None)


# --- 3.4 usdc ---------------------------------------------------------------


def test_usdc_human_creates_a_link_and_waits(monkeypatch: pytest.MonkeyPatch, local_browser: bool) -> None:
    assert local_browser is True
    save_account(KEY)
    monkeypatch.setattr("satsgate.init._CONNECT_POLL_SECONDS", 0.01)
    monkeypatch.setattr("webbrowser.open", lambda *_a, **_k: None)
    stdout = _TTY()
    stderr = _TTY()
    code = run_usdc(
        UsdcOptions(api_url=API),
        transport=httpx.MockTransport(_usdc_handler(verified_later=True)),
        stdin=_Hold("n\n"),
        stdout=stdout,
        stderr=stderr,
    )
    text = stdout.getvalue() + stderr.getvalue()
    assert code == 0, text
    assert LINK in text
    assert text.count(LINK) == 1
    path = Path.home() / ".satsgate" / "connect-link.txt"
    assert not path.exists()
    assert "Ready. USDC on Base: on" in text
    assert "Project Menu" in text
    assert "option 2" in text


def test_usdc_enter_during_wait_exits_zero(monkeypatch: pytest.MonkeyPatch, local_browser: bool) -> None:
    assert local_browser is True
    save_account(KEY)
    monkeypatch.setattr("satsgate.init._CONNECT_POLL_SECONDS", 0.05)
    stdout = _TTY()
    code = run_usdc(
        UsdcOptions(api_url=API),
        transport=httpx.MockTransport(_usdc_handler()),
        stdin=_TTY("n\n\n"),
        stdout=stdout,
        stderr=_TTY(),
    )
    text = stdout.getvalue()
    assert code == 0, text
    assert "satsgate usdc" in text or "uvx satsgate usdc" in text
    path = Path.home() / ".satsgate" / "connect-link.txt"
    assert path.is_file()
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600


def test_usdc_already_connected_does_not_create_a_link() -> None:
    save_account(KEY)
    calls: list[str] = []
    link = Path.home() / ".satsgate" / "connect-link.txt"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.write_text("old\n", encoding="utf-8")
    stdout = _TTY()
    code = run_usdc(
        UsdcOptions(api_url=API),
        transport=httpx.MockTransport(_usdc_handler(verified=True, connect_calls=calls)),
        stdin=_TTY(),
        stdout=stdout,
        stderr=_TTY(),
    )
    text = stdout.getvalue()
    assert code == 0, text
    assert "USDC on Base: on" in text
    assert "This wallet is connected to your whole account." in text
    assert "Project Menu" in text
    assert "option 2" in text
    assert calls == []
    assert not link.exists()


def test_usdc_replace_asks_and_can_stop_or_continue(local_browser: bool) -> None:
    assert local_browser is True
    save_account(KEY)
    calls: list[str] = []
    stdout = _TTY()
    code = run_usdc(
        UsdcOptions(api_url=API, replace=True),
        transport=httpx.MockTransport(_usdc_handler(verified=True, connect_calls=calls)),
        stdin=_TTY("n\n"),
        stdout=stdout,
        stderr=_TTY(),
    )
    assert code == 0
    assert "Stopped. Nothing was changed." in stdout.getvalue()
    assert calls == []
    stdout = _TTY()
    code = run_usdc(
        UsdcOptions(api_url=API, replace=True),
        transport=httpx.MockTransport(_usdc_handler(verified=True, connect_calls=calls)),
        stdin=_TTY("y\nn\n\n"),
        stdout=stdout,
        stderr=_TTY(),
    )
    assert code == 0
    assert calls
    assert LINK in stdout.getvalue()


def test_usdc_flagged_check_json_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    save_account(KEY)
    calls: list[str] = []
    stdout = _TTY()
    code = run_usdc(
        UsdcOptions(api_url=API),
        transport=httpx.MockTransport(_usdc_handler(flagged=True, connect_calls=calls)),
        stdin=_TTY(),
        stdout=stdout,
        stderr=_TTY(),
    )
    assert code == 3
    assert calls == []

    raw = io.StringIO()
    err = io.StringIO()
    code = run_usdc(
        UsdcOptions(api_url=API, json_mode=True),
        transport=httpx.MockTransport(_usdc_handler()),
        stdin=io.StringIO(),
        stdout=raw,
        stderr=err,
    )
    body = json.loads(raw.getvalue())
    assert code == 0, body
    assert body["status"] == "pending"
    assert body["connect_link_file"]
    assert body["connect_expires_at"]
    assert body["action_required"][0]["command"].endswith("usdc --check --json")
    assert LINK not in raw.getvalue()
    assert LINK not in err.getvalue()

    raw = io.StringIO()
    code = run_usdc(
        UsdcOptions(api_url=API, json_mode=True),
        transport=httpx.MockTransport(_usdc_handler(verified=True)),
        stdout=raw,
        stderr=io.StringIO(),
        stdin=io.StringIO(),
    )
    body = json.loads(raw.getvalue())
    assert list(body) == [
        "schema_version",
        "ok",
        "exit_code",
        "status",
        "already_connected",
        "usdc",
        "connect_link_file",
        "connect_expires_at",
        "error",
        "next_steps",
        "action_required",
        "warnings",
        "menu_command",
    ]
    assert body["status"] == "connected"
    assert body["usdc"]["payee_evm_address"] == ADDR

    calls.clear()
    raw = io.StringIO()
    code = run_usdc(
        UsdcOptions(api_url=API, json_mode=True, check=True),
        transport=httpx.MockTransport(_usdc_handler(connect_calls=calls)),
        stdout=raw,
        stderr=io.StringIO(),
        stdin=io.StringIO(),
    )
    body = json.loads(raw.getvalue())
    assert code == 0
    assert body["status"] == "not_connected"
    assert calls == []

    raw = io.StringIO()
    code = run_usdc(
        UsdcOptions(api_url=API, json_mode=True, check=True, replace=True),
        stdout=raw,
        stderr=io.StringIO(),
        stdin=io.StringIO(),
    )
    assert code == 2
    assert json.loads(raw.getvalue())["error"]["code"] == "usage"

    raw = io.StringIO()
    # no account in this isolated home after we... account is saved. Use a fresh check by removing? 
    # The autouse fixture already isolated home; this test saved an account. Run no-account in a nested way:
    Path.home().joinpath(".satsgate", "account.env").unlink()
    code = run_usdc(UsdcOptions(api_url=API, json_mode=True), stdout=raw, stderr=io.StringIO(), stdin=io.StringIO())
    assert code == 3
    save_account(KEY)

    raw = io.StringIO()
    code = run_usdc(
        UsdcOptions(api_url=API, json_mode=True),
        transport=httpx.MockTransport(_usdc_handler(status=401)),
        stdout=raw,
        stderr=io.StringIO(),
        stdin=io.StringIO(),
    )
    body = json.loads(raw.getvalue())
    assert code == 3
    assert body["error"]["code"] == "account_key_rejected"

    def boom(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    raw = io.StringIO()
    code = run_usdc(
        UsdcOptions(api_url=API, json_mode=True),
        transport=httpx.MockTransport(boom),
        stdout=raw,
        stderr=io.StringIO(),
        stdin=io.StringIO(),
    )
    assert code == 1

    monkeypatch.setattr("satsgate.usdccmd._save_link", lambda _url: False)
    raw = io.StringIO()
    code = run_usdc(
        UsdcOptions(api_url=API, json_mode=True),
        transport=httpx.MockTransport(_usdc_handler()),
        stdout=raw,
        stderr=io.StringIO(),
        stdin=io.StringIO(),
    )
    body = json.loads(raw.getvalue())
    assert code == 1
    assert body["error"]["code"] == "connect_link_not_saved"


def test_usdc_wiring_and_init_usdc_still_works(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for style, prefix in (("uvx", "uvx satsgate"), ("module", "python -m satsgate"), ("script", "satsgate")):
        invocation.set_style(style)
        try:
            assert invocation.localize("satsgate usdc --check --json") == f"{prefix} usdc --check --json"
        finally:
            invocation.set_style(None)
    body = payload()
    names = [item["name"] for item in body["commands"]]
    assert "usdc" in names
    assert names.index("usdc") == names.index("account") + 1
    assert "init --usdc" in names
    usdc = next(item for item in body["commands"] if item["name"] == "usdc")
    assert usdc["supports_json"] is True
    parser = build_parser(["init", "--usdc"])
    args = parser.parse_args(["init", "--usdc"])
    assert args.usdc == "live"
    names = [name for name, _summary in PROJECT_MENU_ROWS]
    assert names == ["status", "price", "init", "init --target fly", "site", "redetect", "update", "try", "--version", "service-url", "rename"]
    assert names[-1] == "rename"
    assert len(PROJECT_MENU_ROWS) == 11

    folder = tmp_path / "my-api"
    folder.mkdir()
    _project(folder)
    save_account(KEY, folder)
    monkeypatch.chdir(folder)
    seen: list[str] = []

    def record(name):
        def run_cmd(*_a, **_k):
            seen.append(name)
            return 0

        return run_cmd

    monkeypatch.setattr("satsgate.usdccmd.run_usdc", record("usdc"))
    body_panel = {
        "error": None,
        "scope": "account",
        "account": {"key_preview": "sg_…test"},
        "payee_lightning_address": "merchant@pay.example",
        "balance_msat": 1_400_000,
        "balance_sats": 1400,
        "quota": {"free_unlocks_left": 420, "resets_at": "2027-01-01T00:00:00Z"},
        "usdc": {"payee_verified": False, "payee_flagged": False, "payee_evm_address": None},
        "projects": [],
    }
    monkeypatch.setattr("satsgate.status._collect", lambda *args, **kwargs: dict(body_panel))
    assert run_status(StatusOptions(), stdout=_TTY(), stderr=_TTY(), stdin=_TTY("c\n\n")) == 0
    assert seen == ["usdc"]
    seen.clear()
    assert run_status(StatusOptions(), stdout=_TTY(), stderr=_TTY(), stdin=_TTY("usdc\n\n")) == 0
    assert seen == ["usdc"]
    stdout = _TTY()
    stderr = _TTY()
    monkeypatch.setattr(
        "satsgate.machinescmd._list_payload",
        lambda *args, **kwargs: (200, {"ok": True, "machines": [], "pending_links": []}),
    )
    monkeypatch.setattr("satsgate.machines.maybe_register_existing", lambda *args, **kwargs: None)
    assert run_status(StatusOptions(), stdout=stdout, stderr=stderr, stdin=_TTY("m\n\n")) == 0
    assert "MACHINES" in stdout.getvalue() + stderr.getvalue()


# --- 3.5 navigation ---------------------------------------------------------


def _panel(**overrides: object) -> dict:
    body = {
        "error": None,
        "scope": "account",
        "account": {"key_preview": "sg_…test", "alert_email": "owner@example.com", "alert_email_status": "confirmed"},
        "payee_lightning_address": "merchant@pay.example",
        "balance_msat": 1_400_000,
        "balance_sats": 1400,
        "quota": {"free_unlocks_left": 420, "resets_at": "2027-01-01T00:00:00Z"},
        "usdc": {"payee_verified": True, "payee_flagged": False, "payee_evm_address": ADDR},
        "projects": [],
    }
    body.update(overrides)
    return body


def test_project_menu_navigation_cards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "freight-api"
    folder.mkdir()
    save_account(KEY, folder)
    _project(folder, "freight-api")
    monkeypatch.chdir(folder)
    monkeypatch.setattr("satsgate.price.run_price", lambda *a, **k: 0)
    stdout = _TTY()
    stderr = _TTY()
    assert run_menu(stdin=_TTY("2\n\n"), stdout=stdout, stderr=stderr) == 0
    text = stdout.getvalue() + stderr.getvalue()
    assert "p) Return to Project Menu (freight-api)" in text
    assert DASHBOARD_NAV_TEXT in text
    assert "Choose p (Project Menu), d (Dashboard), or Enter to exit: " in stderr.getvalue()
    assert "To open the Satsgate Dashboard, run: " not in text

    monkeypatch.setattr(
        "satsgate.status._collect",
        lambda *a, **k: {
            "schema_version": 1,
            "ok": True,
            "status": "ok",
            "exit_code": 0,
            "error": None,
            "scope": "project",
            "account": {"key_preview": "sg_…", "fingerprint": "abcd"},
            "payee_lightning_address": "merchant@pay.example",
            "lud21": None,
            "quota": {"free_unlocks_left": 500, "resets_at": "2027-01-01"},
            "balance_sats": 0,
            "balance_msat": 0,
            "mode": "proxy",
            "kind": "api",
            "proxy": None,
            "routes": [],
            "sites": None,
            "terms": None,
            "next_steps": [],
            "action_required": [],
            "warnings": [],
            "usdc": {},
            "usage_24h": None,
            "free_paths": [],
        },
    )
    stdout = _TTY()
    stderr = _TTY()
    assert run_menu(stdin=_TTY("1\n\n"), stdout=stdout, stderr=stderr) == 0
    text = stdout.getvalue() + stderr.getvalue()
    assert "p) Return to Project Menu (freight-api)" in text
    assert "To open the Satsgate Dashboard, run: " not in text

    def fake_init(*_a, **kwargs):
        from satsgate.init import _Console, _emit_manage
        from satsgate.ui import Ui as UiCls

        console = _Console(kwargs["stdin"], kwargs["stdout"], kwargs["stderr"], human=True, ui=UiCls())
        _emit_manage(console)
        return 0

    monkeypatch.setattr("satsgate.init.run_init", fake_init)
    stdout = _TTY()
    assert run_menu(stdin=_TTY("3\n\n"), stdout=stdout, stderr=_TTY()) == 0
    assert "To open the Satsgate Dashboard, run: " not in stdout.getvalue()
    assert "p) Return to Project Menu (freight-api)" in stdout.getvalue()

    _color(monkeypatch)
    stdout = _TTY()
    monkeypatch.setattr("satsgate.price.run_price", lambda *a, **k: 0)
    assert run_menu(stdin=_TTY("2\n\n"), stdout=stdout, stderr=_TTY()) == 0
    rendered = stdout.getvalue()
    assert "1;36" in rendered
    assert "1;38;5;208" in rendered
    visible = strip_ansi(rendered)
    nav = visible[visible.rindex("p) Return to Project Menu") :]
    assert nav.index("p) Return to Project Menu") < nav.index("d) Go to Satsgate Dashboard")


def test_navigation_keys_and_dashboard_return(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "freight-api"
    folder.mkdir()
    save_account(KEY, folder)
    _project(folder, "freight-api")
    monkeypatch.chdir(folder)
    monkeypatch.setattr("satsgate.price.run_price", lambda *a, **k: 0)
    stdout = _TTY()
    assert run_menu(stdin=_TTY("2\np\n\n"), stdout=stdout, stderr=_TTY()) == 0
    assert stdout.getvalue().count("PROJECT MENU · freight-api") == 2

    monkeypatch.setattr("satsgate.status._collect", lambda *a, **k: dict(_panel()))
    stdout = _TTY()
    assert run_menu(stdin=_TTY("2\nd\n\n"), stdout=stdout, stderr=_TTY()) == 0
    assert "SATSGATE DASHBOARD" in stdout.getvalue()

    for ending in ("q\n", "\n", ""):
        stdout = _TTY()
        stdin = _TTY("2\n" + ending)
        assert run_menu(stdin=stdin, stdout=stdout, stderr=_TTY()) == 0

    stdout = _TTY()
    stderr = _TTY()
    assert run_menu(stdin=_TTY("2\nx\n\n"), stdout=stdout, stderr=stderr) == 0
    text = stdout.getvalue()
    assert "! Type p, d, or press Enter to exit." in text
    assert text.count("p) Return to Project Menu") == 1

    class _Ctrl(_TTY):
        def readline(self) -> str:
            data = super().readline()
            if data == "BOOM\n":
                raise KeyboardInterrupt
            return data

    stdout = _TTY()
    assert run_menu(stdin=_Ctrl("2\nBOOM\n"), stdout=stdout, stderr=_TTY()) == 0

    seen = {"n": 0}

    def collect(*_a, **_k):
        seen["n"] += 1
        body = dict(_panel())
        if seen["n"] > 1:
            body["balance_sats"] = 42
            body["balance_msat"] = 42_000
            body["usdc"] = {"payee_verified": False, "payee_flagged": False, "payee_evm_address": None}
        return body

    monkeypatch.setattr("satsgate.status._collect", collect)
    monkeypatch.setattr("satsgate.emailcmd.run_email", lambda *a, **k: 0)
    stdout = _TTY()
    stderr = _TTY()
    start = tmp_path / "homeish"
    start.mkdir()
    monkeypatch.chdir(start)
    assert run_status(StatusOptions(), stdout=stdout, stderr=stderr, stdin=_TTY("e\nd\n\n")) == 0
    text = stdout.getvalue() + stderr.getvalue()
    assert "Choose d (Dashboard), or Enter to exit: " in stderr.getvalue()
    assert "p) Return to Project Menu" not in text
    assert DASHBOARD_NAV_TEXT in text
    assert seen["n"] >= 2
    assert "42" in text or "USDC on Base: off" in text

    for key, target in (
        ("t", "satsgate.topup.run_topup"),
        ("e", "satsgate.emailcmd.run_email"),
        ("r", "satsgate.referral.run_referral"),
        ("u", "satsgate.update.run"),
        ("a", "satsgate.accountcmd.run_account"),
        ("s", "satsgate.sitecmd.run_site"),
        ("c", "satsgate.usdccmd.run_usdc"),
    ):
        monkeypatch.setattr(target, lambda *a, **k: 0)
        stdout = _TTY()
        stderr = _TTY()
        monkeypatch.setattr("satsgate.status._collect", lambda *a, **k: dict(_panel()))
        assert run_status(StatusOptions(), stdout=stdout, stderr=stderr, stdin=_TTY(f"{key}\n\n")) == 0
        assert DASHBOARD_NAV_TEXT in stdout.getvalue()
        assert "Choose d (Dashboard), or Enter to exit: " in stderr.getvalue()


def test_round_trips_do_not_stack_and_restore_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    start = tmp_path / "start"
    start.mkdir()
    folder_a = tmp_path / "project-a"
    folder_b = tmp_path / "project-b"
    folder_a.mkdir()
    folder_b.mkdir()
    _project(folder_a, "project-a")
    _project(folder_b, "project-b")
    save_account(KEY)
    mapping = Path.home() / ".satsgate" / "projects.json"
    mapping.write_text(json.dumps({"project-a": str(folder_a), "project-b": str(folder_b)}) + "\n", encoding="utf-8")
    monkeypatch.chdir(start)
    depths: list[int] = []
    cwds: list[str] = []
    dash_folders: list[str] = []

    def fake_price(*_a, **_k):
        depths.append(len(inspect.stack()))
        cwds.append(str(Path.cwd()))
        return 0

    def collect(options, *args, **kwargs):
        dash_folders.append(str(Path.cwd()))
        return dict(
            _panel(
                projects=[
                    {
                        "name": "project-a",
                        "path": str(folder_a),
                        "modes": ["proxy"],
                        "kind": "api",
                        "live": False,
                        "usage": {},
                        "this_folder": Path.cwd() == folder_a,
                    },
                    {
                        "name": "project-b",
                        "path": str(folder_b),
                        "modes": ["proxy"],
                        "kind": "api",
                        "live": False,
                        "usage": {},
                        "this_folder": Path.cwd() == folder_b,
                    },
                ]
            )
        )

    monkeypatch.setattr("satsgate.price.run_price", fake_price)
    monkeypatch.setattr("satsgate.status._collect", collect)
    script = []
    for _ in range(20):
        script.extend(["1\n", "2\n", "d\n", "2\n", "2\n", "p\n", "d\n"])
    script.append("\n")
    code = run_status(StatusOptions(), stdout=_TTY(), stderr=_TTY(), stdin=_TTY("".join(script)))
    assert code == 0
    assert depths
    assert depths[0] == depths[-1]
    assert all(path in {str(folder_a), str(folder_b)} for path in cwds)
    assert all(path == str(start) for path in dash_folders)
    assert Path.cwd() == start

    def boom(*_a, **_k):
        raise RuntimeError("stop")

    monkeypatch.setattr("satsgate.price.run_price", boom)
    with pytest.raises(RuntimeError):
        run_status(StatusOptions(), stdout=_TTY(), stderr=_TTY(), stdin=_TTY("1\n2\n"))
    assert Path.cwd() == start


def test_navigation_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "freight-api"
    folder.mkdir()
    _project(folder)
    save_account(KEY, folder)
    monkeypatch.chdir(folder)
    monkeypatch.setattr("satsgate.price.run_price", lambda *a, **k: 3)
    assert run_menu(stdin=_TTY("2\n\n"), stdout=_TTY(), stderr=_TTY()) == 3
    assert run_menu(stdin=_TTY("\n"), stdout=_TTY(), stderr=_TTY()) == 0
    missing = _panel(
        projects=[{"name": "ghost", "path": str(tmp_path / "gone"), "modes": ["proxy"], "kind": "api", "live": False, "usage": {}}]
    )
    monkeypatch.setattr("satsgate.status._collect", lambda *a, **k: dict(missing))
    monkeypatch.chdir(tmp_path)
    assert run_status(StatusOptions(), stdout=_TTY(), stderr=_TTY(), stdin=_TTY("1\n\n")) == 0


def test_direct_commands_never_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    save_account(KEY)
    boom = _Boom()
    stdout = io.StringIO()

    def client(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_client_info(payee_evm_verified=True, payee_evm_address=ADDR))

    assert (
        run_status(
            StatusOptions(json_mode=True, api_url=API),
            transport=httpx.MockTransport(client),
            stdout=stdout,
            stderr=io.StringIO(),
            stdin=boom,
        )
        == 0
    )
    assert "Choose p" not in stdout.getvalue() and "Choose d" not in stdout.getvalue()

    folder = tmp_path / "my-api"
    folder.mkdir()
    _project(folder)
    monkeypatch.chdir(folder)
    stdout = _TTY()
    monkeypatch.setattr(
        "satsgate.status._collect",
        lambda *a, **k: {
            "schema_version": 1,
            "ok": True,
            "status": "ok",
            "exit_code": 0,
            "error": None,
            "account": {"key_preview": "sg_…", "fingerprint": "abcd"},
            "payee_lightning_address": "merchant@pay.example",
            "lud21": None,
            "quota": {"free_unlocks_left": 500, "resets_at": "2027-01-01"},
            "balance_sats": 0,
            "balance_msat": 0,
            "mode": "proxy",
            "kind": "api",
            "proxy": None,
            "routes": [],
            "sites": None,
            "terms": None,
            "next_steps": [],
            "action_required": [],
            "warnings": [],
            "usdc": {},
            "usage_24h": None,
            "free_paths": [],
        },
    )
    assert run_status(StatusOptions(), stdout=stdout, stderr=_TTY(), stdin=boom) == 0
    shown = stdout.getvalue()
    assert "From this project folder," in shown or "To open the Satsgate Dashboard, run:" in shown
    assert "Choose p" not in shown

    stdout = _TTY(tty=False)
    assert run_status(StatusOptions(), stdout=stdout, stderr=_TTY(tty=False), stdin=_TTY(tty=False)) == 0
    assert "Choose d" not in stdout.getvalue()

    parser = build_parser(["--version"])
    assert parser.parse_args(["--version"]).version is True
    assert run(["--version"]) == 0

    raw = io.StringIO()
    assert (
        run_usdc(
            UsdcOptions(api_url=API, json_mode=True, check=True),
            transport=httpx.MockTransport(_usdc_handler(verified=True)),
            stdout=raw,
            stderr=io.StringIO(),
            stdin=boom,
        )
        == 0
    )
    assert "Choose" not in raw.getvalue()

    def sites(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "sites": []})

    shown = _TTY()
    assert run_site(SiteOptions(api_url=API), transport=httpx.MockTransport(sites), stdin=_TTY(), stdout=shown, stderr=_TTY()) == 0
    site_text = shown.getvalue()
    assert "From this project folder," in site_text or "To open the Satsgate Dashboard, run:" in site_text
    assert "Choose p" not in site_text

    help_out = io.StringIO()
    assert run_help(stdout=help_out, stderr=io.StringIO()) == 0
    assert "Choose p" not in help_out.getvalue()


def test_mini_card_wraps_and_paints_letters() -> None:
    text = DASHBOARD_NAV_TEXT
    assert len(text) == 75
    ui = Ui(color=True, unicode=True, width=60)
    rows = ui.mini_card(text, tone="orange")
    visible = [strip_ansi(row) for row in rows]
    lengths = {len(row) for row in visible}
    assert len(lengths) == 1
    assert max(lengths) <= 60
    assert visible[0].startswith("╭") or visible[0].startswith("+")
    short = "To open the Satsgate Dashboard, run: uvx satsgate"
    wide = Ui(color=True, unicode=True, width=80)
    rendered = wide.mini_card(short, tone="orange")
    assert len(rendered) == 3
    painted = wide.inline("p) Return to Project Menu (my-api)", accent="cyan")
    assert "\x1b[1;36mp)\x1b[0m" in painted
    painted_d = wide.inline(DASHBOARD_NAV_TEXT, accent="orange")
    assert "\x1b[1;38;5;208md)\x1b[0m" in painted_d


def test_new_texts_have_no_double_ampersand_and_plain_has_no_ansi(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    ui = Ui.for_streams(_TTY(), _TTY(), human=True)
    assert ui.color is False
    texts = [
        DASHBOARD_NAV_TEXT,
        "p) Return to Project Menu (my-api)",
        "Choose p (Project Menu), d (Dashboard), or Enter to exit: ",
        "Choose d (Dashboard), or Enter to exit: ",
        "! Type p, d, or press Enter to exit.",
        "! Type d, or press Enter to exit.",
        "To set one up, on the machine where your project will run, open a project folder and run:",
        "open the SATSGATE DASHBOARD:",
        'Added new route /search (15 sats). Did you mean #15 /v1/tariffs/search? Use "/search=remove" to drop it.',
    ]
    for text in texts:
        assert "&&" not in text
        assert "\x1b[" not in text


class _BlockingStdin:
    """A TTY stdin whose readline() blocks until a line is pushed, like a real terminal."""

    def __init__(self) -> None:
        self._queue: queue.Queue[str | None] = queue.Queue()

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        item = self._queue.get()
        if item is None:
            return ""
        return item

    def push(self, line: str) -> None:
        self._queue.put(line)

    def close(self) -> None:
        self._queue.put(None)

    def fileno(self) -> int:
        raise OSError("no fileno")


def _wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("timed out waiting for the interactive session")


def _usdc_connect_handler(state: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/payee/evm/connect"):
            state["connects"] = int(state.get("connects") or 0) + 1
            return httpx.Response(
                200,
                json={"ok": True, "connect_url": LINK, "expires_at": int(time.time()) + 3600},
            )
        if request.url.path.endswith("/v1/client"):
            verified = bool(state.get("verified"))
            return httpx.Response(
                200,
                json=_client_info(
                    payee_evm_verified=verified,
                    payee_evm_address=ADDR if verified else None,
                ),
            )
        return httpx.Response(404, json={"ok": False, "error": "missing"})

    return handler


def _drive_dashboard_usdc(monkeypatch: pytest.MonkeyPatch, stdin: _BlockingStdin, stdout: _TTY, stderr: _TTY, state: dict):
    monkeypatch.setattr("satsgate.init._CONNECT_POLL_SECONDS", 0.01)
    monkeypatch.setattr("webbrowser.open", lambda *_a, **_k: None)
    transport = httpx.MockTransport(_usdc_connect_handler(state))
    real_usdc = run_usdc

    def with_transport(options, **kwargs):
        options.api_url = API
        kwargs["transport"] = transport
        return real_usdc(options, **kwargs)

    monkeypatch.setattr("satsgate.usdccmd.run_usdc", with_transport)
    result: dict[str, int] = {}

    def run() -> None:
        result["code"] = run_status(
            StatusOptions(api_url=API),
            transport=transport,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        _wait_until(lambda: "Choose m/t/e/r/u/a/s/c/f, or press Enter to exit:" in stderr.getvalue())
        stdin.push("c\n")
        _wait_until(lambda: "Open it in your browser?" in stderr.getvalue() + stdout.getvalue())
        stdin.push("n\n")
        _wait_until(lambda: "Waiting for the wallet." in stdout.getvalue())
        state["verified"] = True
        _wait_until(lambda: "Choose d (Dashboard), or Enter to exit:" in stderr.getvalue())
        _wait_until(lambda: "Ready. USDC on Base: on" in stdout.getvalue())
        return thread, result
    except Exception:
        stdin.close()
        thread.join(timeout=5)
        raise


def _stop_interactive(thread: threading.Thread, stdin: _BlockingStdin) -> None:
    stdin.close()
    thread.join(timeout=5)


def test_one_d_after_wallet_connect_returns_to_the_dashboard(
    monkeypatch: pytest.MonkeyPatch, local_browser: bool
) -> None:
    assert local_browser is True
    save_account(KEY)
    stdin = _BlockingStdin()
    stdout = _TTY()
    stderr = _TTY()
    state: dict = {"verified": False}
    thread, result = _drive_dashboard_usdc(monkeypatch, stdin, stdout, stderr, state)
    try:
        before = stdout.getvalue().count("SATSGATE DASHBOARD")
        stdin.push("d\n")
        _wait_until(lambda: stdout.getvalue().count("SATSGATE DASHBOARD") > before, timeout=3.0)
        _wait_until(lambda: stderr.getvalue().count("Choose m/t/e/r/u/a/s/c/f, or press Enter to exit:") >= 2)
        stdin.push("\n")
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert result.get("code") == 0
        assert stdout.getvalue().count("SATSGATE DASHBOARD") >= 2
    finally:
        _stop_interactive(thread, stdin)


def test_one_enter_after_wallet_connect_exits(monkeypatch: pytest.MonkeyPatch, local_browser: bool) -> None:
    assert local_browser is True
    save_account(KEY)
    stdin = _BlockingStdin()
    stdout = _TTY()
    stderr = _TTY()
    state: dict = {"verified": False}
    thread, result = _drive_dashboard_usdc(monkeypatch, stdin, stdout, stderr, state)
    try:
        stdin.push("\n")
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert result.get("code") == 0
        assert "Choose d (Dashboard), or Enter to exit:" in stderr.getvalue()
    finally:
        _stop_interactive(thread, stdin)


def test_one_p_after_init_wallet_wait_returns_to_the_project_menu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "my-api"
    folder.mkdir()
    save_account(KEY, folder)
    _project(folder, "my-api")
    monkeypatch.chdir(folder)

    def fake_init(*_a, **kwargs):
        from satsgate.init import _Console

        console = _Console(kwargs["stdin"], kwargs["stdout"], kwargs["stderr"], human=True, ui=Ui())
        console.read_in_background()
        kwargs["stdout"].write("Wallet connected.\n")
        return 0

    monkeypatch.setattr("satsgate.init.run_init", fake_init)
    stdin = _BlockingStdin()
    stdout = _TTY()
    stderr = _TTY()
    result: dict[str, int] = {}

    def run() -> None:
        result["code"] = run_menu(stdin=stdin, stdout=stdout, stderr=stderr)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        _wait_until(lambda: "Choose an option (1-11, command name, d for Dashboard, Enter to exit): " in stderr.getvalue())
        stdin.push("3\n")
        _wait_until(lambda: "Choose p (Project Menu), d (Dashboard), or Enter to exit: " in stderr.getvalue())
        stdin.push("p\n")
        _wait_until(lambda: stdout.getvalue().count("PROJECT MENU · my-api") >= 2, timeout=3.0)
        stdin.push("\n")
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert result.get("code") == 0
    finally:
        _stop_interactive(thread, stdin)


def test_pending_reader_is_shared_with_stringio_and_eof() -> None:
    from satsgate.stdin_pending import read_in_background, read_line, take_pending_line

    stream = io.StringIO("first\nsecond\n")
    holder = read_in_background(stream)
    holder["done"].wait(timeout=1)
    assert take_pending_line(stream) == "first\n"
    assert read_line(stream) == "second\n"
    empty = io.StringIO("")
    read_in_background(empty)
    assert read_line(empty) == ""
    assert take_pending_line(empty) is None

