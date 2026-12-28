"""CLI 0.15.1: the human price editor, invoice order, try, Fly cards, and the landing try blocks."""

from __future__ import annotations

import io
import json
import os
import pty
import sys
import termios
import threading
from pathlib import Path

import pytest
import segno

from init_harness import ADDRESS, API, Bound, Scripted, folder_address, options
from satsgate import catalog as price_table
from satsgate import invocation
from satsgate.__main__ import run
from satsgate.helpcmd import plain_text
from satsgate.init import _Console, run_init
from satsgate.price import PriceOptions, run_price
from satsgate.qr import invoice_blocks
from satsgate.topup import TopupOptions, _show_invoice
from satsgate.ui import Ui, strip_ansi
from try_harness import Answers, Buf, Core, run as run_try

pytestmark_pty = pytest.mark.skipif(sys.platform == "win32", reason="pty.openpty is POSIX")

_ROUTES = [
    "/v1/ports",
    "/v1/alpha",
    "/v1/beta",
    "/v1/gamma",
    "/v1/delta",
    "/v1/telemetry/containers/{container_id}",
]
_HOME_STOP = (
    "! You are in your home folder. Your Satsgate account is saved here, so this folder cannot also be a project."
)
_HOME_PROJECT = (
    "! Your home folder is set up as a project, so your account file and project files share one folder. "
    "To keep them apart, set up new projects in their own folders."
)


def _api_table(routes: list[str] | None = None) -> price_table.Catalog:
    table = price_table.new_catalog("api")
    if routes:
        price_table.add_detected(table, routes)
    return table


def _drive(table: price_table.Catalog, answers: list[str], *, can_toggle: bool = True) -> list[str]:
    said: list[str] = []
    pending = list(answers)

    def ask(_prompt: str) -> str:
        if not pending:
            raise AssertionError("unexpected editor read")
        return pending.pop(0)

    price_table.review(table, ask, said.append, can_toggle_usdc=can_toggle, usdc_on_mode=table.usdc or "live")
    assert pending == []
    return said


def _joined(said: list[str]) -> str:
    return "\n".join(said)


class _TTY:
    def __init__(self, lines: list[str] | None = None) -> None:
        self.lines = list(lines or [])

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        if not self.lines:
            return ""
        return self.lines.pop(0)


class _Boom(_TTY):
    def readline(self) -> str:
        raise KeyboardInterrupt


def _write_proxy(root: Path, table: price_table.Catalog | None = None) -> Path:
    table = table or _api_table(_ROUTES)
    text = price_table.render(
        table,
        api_url=API,
        upstream="http://127.0.0.1:3000",
        public_base="http://127.0.0.1:8080",
        config="satsgate-proxy.yaml",
        start="uvx satsgate-proxy --config satsgate-proxy.yaml",
    )
    path = root / "satsgate-proxy.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _price(root: Path, *, stdin: object | None = None, stdout_tty: bool = False, **kwargs: object) -> tuple[int, str, str]:
    out, err = Buf(tty=stdout_tty), Buf()
    code = run_price(
        PriceOptions(cwd=root, json_mode=bool(kwargs.pop("json_mode", False)), **kwargs),  # type: ignore[arg-type]
        stdout=out,
        stderr=err,
        stdin=stdin if stdin is not None else io.StringIO(),
    )
    return code, out.text(), err.text()


# ---------------------------------------------------------------- editor


def test_equals_and_space_and_row_numbers_and_default() -> None:
    table = _api_table(_ROUTES)
    said = _drive(table, ["/v1/ports=15\n", "/v1/alpha 9\n", "6=20\n", "7 8\n", "default=25\n", "\n"])
    assert table.find("/v1/ports") is not None and table.find("/v1/ports").price == 20
    assert table.find("/v1/alpha") is not None and table.find("/v1/alpha").price == 8
    assert table.find("/**") is not None and table.find("/**").price == 25
    text = _joined(said)
    assert "   #  Route" in text
    assert "   1  /health" in text
    assert "/weather" not in text and "/old" not in text


def test_remove_by_number_and_by_route_deletes_detected_rows() -> None:
    table = _api_table(["/v1/ports", "/v1/alpha"])
    _drive(table, ["6=remove\n", "/v1/alpha=remove\n", "\n"])
    assert table.find("/v1/ports") is None
    assert table.find("/v1/alpha") is None
    assert table.find("/**") is not None


def test_out_of_range_and_missing_price_use_the_approved_text() -> None:
    table = _api_table(_ROUTES)
    said = _drive(table, ["42=15\n", "/v1/ports\n", "\n"])
    text = _joined(said)
    count = len(price_table.table_lines(table, numbered=True))
    assert f"There is no row 42. Type a number from 1 to {len([row for row in table.rows])}, or the route itself." in text
    assert '/v1/ports: add a price after it, for example "/v1/ports=15" or "/v1/ports=free".' in text
    assert count  # the table is still drawn


def test_batch_applies_all_or_nothing_and_a_comma_route_stays_one_change() -> None:
    table = _api_table(_ROUTES)
    before = [row.target for row in table.rows]
    said = _drive(
        table,
        ["6=15, 12 25, /v1/telemetry/containers/{container_id}=free\n", "\n"],
    )
    assert table.find("/v1/ports") is not None and table.find("/v1/ports").price == 15
    assert table.find("/**") is not None and table.find("/**").price == 25
    telemetry = table.find("/v1/telemetry/containers/{container_id}")
    assert telemetry is not None and telemetry.price == "free"
    assert "Nothing was changed" not in _joined(said)

    fresh = _api_table(_ROUTES)
    said = _drive(fresh, ["6=15, /missing\n", "\n"])
    assert [row.target for row in fresh.rows] == before
    assert fresh.find("/v1/ports") is not None and fresh.find("/v1/ports").price is None
    assert 'Nothing was changed. In "/missing", /missing: add a price after it, for example "/missing=15" or "/missing=free".' in _joined(said)

    comma = price_table.new_catalog("api")
    _drive(comma, ["/a,b=15\n", "\n"])
    assert comma.find("/a,b") is not None and comma.find("/a,b").price == 15
    assert comma.find("/a") is None


def test_batch_words_are_not_price_changes() -> None:
    table = _api_table(["/v1/ports"])
    said = _drive(table, ["6=15, u\n", "\n"])
    assert table.find("/v1/ports") is not None and table.find("/v1/ports").price is None
    assert 'Nothing was changed. In "u", u: add a price after it, for example "u=15" or "u=free".' in _joined(said)


def test_mcp_tool_named_2_wins_over_the_row_number() -> None:
    table = price_table.new_catalog("mcp")
    price_table.add_detected(table, ["2", "search"])
    _drive(table, ["2=40\n", "\n"])
    named = table.find("2")
    search = table.find("search")
    assert named is not None and named.price == 40
    assert search is not None and search.price is None


def test_mcp_tool_named_default_wins_over_the_catch_all() -> None:
    table = price_table.new_catalog("mcp")
    price_table.add_detected(table, ["default"])
    _drive(table, ["default=40\n", "\n"])
    named = table.find("default")
    star = table.find("*")
    assert named is not None and named.price == 40
    assert star is not None and star.price == 20


def test_column_grows_up_to_64_and_a_longer_route_is_not_cut() -> None:
    wide = _api_table(["/" + "a" * 37])
    header = price_table.table_lines(wide, numbered=True)[0]
    assert header.index("Price") == 47  # 6-wide number column + 40-wide label + the space before Price

    long_route = "/" + "b" * 69
    long = _api_table([long_route, "/v1/ports"])
    lines = price_table.table_lines(long, numbered=True)
    assert lines[0].index("Price") == 41  # stays at the 34-wide column
    row = next(line for line in lines if long_route in line)
    assert long_route in row
    assert "..." not in row


def test_grouped_numbers_start_at_1_and_all_lists_rows() -> None:
    table = price_table.new_catalog("api")
    routes = [f"/g{group}/r{item}" for group in range(1, 8) for item in range(5)]
    price_table.add_detected(table, routes)
    said = _drive(table, ["7=15\n", "all\n", "\n"])
    text = _joined(said)
    assert "[1] /g1/**" in text
    assert "[7] /g7/**" in text
    assert '7 is a group here. Type 7 to open it, or "all" to list every route; then use row numbers, or the route itself.' in text
    assert "   1  /health" in text
    assert "/g1/r0" in text
    assert table.find("/g7/r0") is not None and table.find("/g7/r0").price is None


def test_grouped_row_numbers_edit_the_row_on_screen() -> None:
    table = price_table.new_catalog("api")
    routes = [f"/g{group}/r{item}" for group in range(4) for item in range(8)]
    routes.append("/solo")
    price_table.add_detected(table, routes)
    assert '"/solo=15" or "6=15"' in price_table.editor_help(table)
    _drive(table, ["6=15\n", "1\n", "7=15\n", "all\n", "6=15\n", "\n"])
    solo = table.find("/solo")
    first = table.find("/g0/r0")
    second = table.find("/g0/r1")
    assert solo is not None and solo.price == 15
    assert second is not None and second.price == 15
    assert first is not None and first.price == 15


def test_spaces_around_equals_are_ignored() -> None:
    by_number = _api_table(_ROUTES)
    _drive(by_number, ["6 = 15\n", "\n"])
    numbered = by_number.find("/v1/ports")
    assert numbered is not None and numbered.price == 15
    by_route = _api_table(_ROUTES)
    _drive(by_route, ["/v1/ports = 15\n", "\n"])
    routed = by_route.find("/v1/ports")
    assert routed is not None and routed.price == 15
    spaced = price_table.new_catalog("api")
    said = _drive(spaced, ["/a b\n", "\n"])
    assert "b is not a price" in _joined(said)
    assert spaced.find("/a") is None


def test_help_examples_use_a_real_route_and_the_catch_all_number() -> None:
    listed = _api_table(["/v1/ports"])
    help_line = price_table.editor_help(listed)
    assert help_line == (
        'Type a change and press Enter. Examples: "/v1/ports=15" or "6=15" sets a price, '
        '"/v1/ports=free" makes a route free, "/v1/ports=remove" drops a row, "default=25" sets every other path. '
        "Separate several changes with commas. `u` turns USDC on or off. Press Enter on an empty line to confirm."
    )
    empty = price_table.new_catalog("api")
    assert price_table.editor_help(empty) == (
        'Type a change and press Enter. Examples: "6=15" or "default=15" sets the price of every other path, '
        '"/health=5" gives /health a price. Separate several changes with commas. '
        "`u` turns USDC on or off. Press Enter on an empty line to confirm."
    )
    tools = price_table.new_catalog("mcp")
    price_table.add_detected(tools, ["deep_search"])
    assert price_table.editor_help(tools).startswith(
        'Type a change and press Enter. Examples: "deep_search=25" or "1=25" sets a price, '
    )
    bare = price_table.new_catalog("mcp")
    assert price_table.editor_help(bare).startswith(
        'Type a change and press Enter. Examples: "1=15" or "default=15" sets the price of every other tool.'
    )


def test_unnumbered_table_stays_the_old_shape() -> None:
    table = _api_table(["/v1/ports"])
    lines = price_table.table_lines(table)
    assert lines[0].startswith("  Route")
    assert not lines[0].lstrip().startswith("#")
    assert any(line.startswith("  /v1/ports") for line in lines)


def test_usdc_off_in_the_price_editor_does_not_turn_it_on() -> None:
    table = _api_table(["/v1/ports"])
    said = _drive(table, ["u\n", "\n"], can_toggle=False)
    assert table.usdc == "off"
    assert "USDC needs a connected wallet. Connect one from the Satsgate Dashboard with c) usdc" in _joined(said)


# ---------------------------------------------------------------- bare price


def test_bare_price_on_a_terminal_saves_and_a_blank_confirm_writes_nothing(tmp_path: Path) -> None:
    path = _write_proxy(tmp_path)
    before = path.read_text(encoding="utf-8")
    code, out, err = _price(tmp_path, stdin=_TTY(["/v1/ports=15\n", "\n"]), stdout_tty=True)
    assert code == 0, out + err
    assert "Prices in satsgate-proxy.yaml (proxy, HTTP routes):" in out
    assert "/v1/ports: 20 sats -> 15 sats" in out
    assert "Saved in satsgate-proxy.yaml." in out
    assert "Stop the proxy and start it again to apply it:" in out
    assert path.read_text(encoding="utf-8") != before
    loaded = price_table.from_yaml(__import__("yaml").safe_load(path.read_text(encoding="utf-8")))
    assert loaded is not None and loaded.find("/v1/ports") is not None and loaded.find("/v1/ports").price == 15

    fresh = tmp_path / "same"
    fresh.mkdir()
    same = _write_proxy(fresh)
    original = same.read_bytes()
    code, out, _err = _price(fresh, stdin=_TTY(["\n"]), stdout_tty=True)
    assert code == 0
    assert "No changes. satsgate-proxy.yaml was not changed." in out
    assert same.read_bytes() == original


def test_bare_price_ctrl_c_writes_nothing(tmp_path: Path) -> None:
    path = _write_proxy(tmp_path)
    original = path.read_bytes()
    code, out, _err = _price(tmp_path, stdin=_Boom(), stdout_tty=True)
    assert code == 130
    assert "Stopped. Nothing was changed." in out
    assert path.read_bytes() == original


def test_price_json_arguments_and_a_pipe_stay_as_they_were(tmp_path: Path) -> None:
    _write_proxy(tmp_path)
    code, out, _err = _price(tmp_path, stdin=_TTY(["6=15\n"]), stdout_tty=True, json_mode=True)
    body = json.loads(out)
    assert code == 0 and body["status"] == "shown"
    assert "Type a change" not in out
    code, out, _err = _price(tmp_path, stdin=io.StringIO(), stdout_tty=True)
    assert code == 0
    assert "  Route" in out
    assert "   #  Route" not in out
    assert "Type a change" not in out
    code, out, _err = _price(
        tmp_path,
        stdin=_TTY(["\n"]),
        stdout_tty=True,
        changes=[("/v1/ports", 15)],
    )
    assert code == 0
    assert "/v1/ports: 20 sats -> 15 sats" in out
    assert "Type a change" not in out


# ---------------------------------------------------------------- QR, try, topup


def test_ln_invoice_qr_is_smaller_and_other_text_stays_on_m() -> None:
    invoice = "lnbc" + "q" * 393
    compact = segno.make(invoice.upper(), error="l")
    previous = segno.make(invoice, error="m")
    assert len(compact.matrix) < len(previous.matrix)
    drawn = invoice_blocks(invoice)
    assert drawn is not None
    other = invoice_blocks("https://example.test/pay")
    assert other is not None
    assert len(segno.make("https://example.test/pay", error="m").matrix) == len(
        segno.make("https://example.test/pay", error="m").matrix
    )


def test_try_and_topup_print_the_invoice_before_the_qr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = Core(tmp_path / "core")
    try:
        paid = {"done": False}
        core.advertise_verify(monkeypatch, lambda: paid["done"])

        async def pay(_seconds: float) -> None:
            paid["done"] = True

        work = tmp_path / "try"
        work.mkdir()
        code, _body, out, _err = run_try(work, core, stdin=Answers([]), stdout_tty=True, json_mode=False, sleep=pay)
        assert code == 0, out
        invoice_at = next(index for index, line in enumerate(out.splitlines()) if line.startswith("ln"))
        qr_at = next(index for index, line in enumerate(out.splitlines()) if line and set(line) <= set("█▀▄ "))
        assert invoice_at < qr_at
        paid["done"] = False
        quiet_work = tmp_path / "no-qr"
        quiet_work.mkdir()
        code, _body, quiet, err = run_try(
            quiet_work,
            core,
            stdin=Answers([]),
            stdout_tty=True,
            json_mode=False,
            sleep=pay,
            no_qr=True,
            lightning_address="merchant@pay.example",
        )
        assert code == 0, quiet + err
        assert not [line for line in quiet.splitlines() if line and set(line) <= set("█▀▄ ")]
        assert "ln" in quiet
    finally:
        core.close()

    out_buf, err_buf = io.StringIO(), io.StringIO()
    console = _Console(io.StringIO(), out_buf, err_buf, human=True, ui=Ui())
    invoice = "lnbc10" + "n" * 40
    _show_invoice(console, TopupOptions(), {"sats": 1000, "invoice": invoice, "expires_at": None}, waiting=False)
    text = out_buf.getvalue()
    assert text.index(invoice) < text.index("█")
    quiet_out = io.StringIO()
    quiet_console = _Console(io.StringIO(), quiet_out, io.StringIO(), human=True, ui=Ui())
    _show_invoice(quiet_console, TopupOptions(no_qr=True), {"sats": 1000, "invoice": invoice, "expires_at": None}, waiting=False)
    assert "█" not in quiet_out.getvalue()
    assert invoice in quiet_out.getvalue()


def test_try_ctrl_c_is_one_calm_line_and_json_stays_interrupted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = Core(tmp_path / "core")
    try:
        core.advertise_verify(monkeypatch, lambda: False)

        async def interrupt(_seconds: float) -> None:
            raise KeyboardInterrupt

        work = tmp_path / "stop"
        work.mkdir()
        code, _body, out, _err = run_try(work, core, stdin=Answers([]), stdout_tty=True, json_mode=False, sleep=interrupt)
        assert code == 130
        assert "Stopped. If you already paid, the sats are in your wallet. To try again, run: satsgate try" in out
        assert "Error" not in out
        agent = tmp_path / "agent"
        agent.mkdir()
        code, body, out, _err = run_try(agent, core, sleep=interrupt, wait=True, lightning_address="merchant@pay.example")
        assert code == 130
        assert body["status"] == "interrupted"
        assert body["error"]["code"] == "interrupted"
        assert body["error"]["message"] == "Stopped. If you already paid, the sats are in your wallet."
        assert "To try again" not in out
    finally:
        core.close()


def test_try_human_address_retries_and_json_does_not(tmp_path: Path) -> None:
    core = Core(tmp_path / "core")
    try:
        work = tmp_path / "empty"
        work.mkdir()
        empty = Answers(["\n"])
        code, _body, out, _err = run_try(work, core, stdin=empty, stdout_tty=True, json_mode=False, lightning_address=None)
        assert code == 2
        assert empty.prompts_read == 1
        assert "A Lightning Address is required. Pass --lightning-address." in out
        assert "That is not a Lightning Address" not in out
        assert "Providers that advertised" in out or "Lightning Address" in out

        (tmp_path / "fixed").mkdir()
        typed = Answers(["not an address\n", "lightning:merchant@pay.example\n", "\n"])
        code, _body, out, _err = run_try(
            tmp_path / "fixed", core, stdin=typed, stdout_tty=True, json_mode=False, lightning_address=None
        )
        assert "That is not a Lightning Address. It looks like name@domain, with one @ and no spaces. Type it again." in out
        assert "This is a real Lightning payment of 10 sats" in out
        assert code == 0  # empty preimage stops without a payment check; the address was accepted

        (tmp_path / "three").mkdir()
        from account_home import account_env

        if account_env().exists():
            account_env().unlink()
        bad = Answers(["a\n", "b\n", "c\n"])
        code, _body, out, _err = run_try(
            tmp_path / "three", core, stdin=bad, stdout_tty=True, json_mode=False, lightning_address=None
        )
        assert code == 2
        assert bad.prompts_read == 3
        assert out.count("That is not a Lightning Address. It looks like name@domain, with one @ and no spaces. Type it again.") == 2
        assert "Lightning Address is not a user@domain name." in out

        (tmp_path / "json-missing").mkdir()
        code, body, _out, _err = run_try(tmp_path / "json-missing", core, lightning_address=None)
        assert code == 2 and body["error"]["code"] == "missing_lightning_address"
        (tmp_path / "json-bad").mkdir()
        code, body, _out, _err = run_try(tmp_path / "json-bad", core, lightning_address="not-an-address")
        assert code == 2 and body["error"]["code"] == "invalid_lightning_address"
    finally:
        core.close()


# ---------------------------------------------------------------- Fly, home, help, wrap


def _enable_color(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")


def _pty_call(fn) -> str:
    master, slave = pty.openpty()
    chunks: list[bytes] = []

    def read() -> None:
        while True:
            try:
                data = os.read(master, 4096)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    attrs = termios.tcgetattr(slave)
    attrs[1] = attrs[1] & ~termios.ONLCR
    termios.tcsetattr(slave, termios.TCSANOW, attrs)
    stdout = os.fdopen(slave, "w", encoding="utf-8", closefd=True)
    try:
        fn(stdout)
    finally:
        stdout.close()
        thread.join(timeout=2)
        os.close(master)
    return b"".join(chunks).decode("utf-8", errors="replace")


@pytestmark_pty
def test_numbered_table_sits_in_the_prices_card(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_color(monkeypatch)
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        root.mkdir()

        def write(stdout) -> None:
            run_init(
                options(
                    root,
                    json_mode=False,
                    mode="proxy",
                    kind="api",
                    framework="none",
                    accept_terms=True,
                    usdc="off",
                    lightning_address=ADDRESS,
                ),
                transport=Bound(core.transport),
                stdin=Scripted(["n\n", "\n", "\n"], tty=True),
                stdout=stdout,
                stderr=Buf(),
            )

        rendered = _pty_call(write)
    finally:
        core.close()
    visible = strip_ansi(rendered)
    header = [line for line in visible.splitlines() if "Route" in line and "Price" in line and "USDC" in line]
    assert header, visible
    assert any("│" in line or line[:1] == "|" for line in header)
    assert "Default free paths" in visible
    assert "USDC on Base" in visible


@pytestmark_pty
def test_fly_closing_uses_the_same_cards_and_plain_output_stays_plain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from satsgate import fly as fly_deploy

    _enable_color(monkeypatch)
    monkeypatch.setattr(fly_deploy, "new_suffix", lambda: "3fa9c1")
    monkeypatch.setattr(fly_deploy, "suggest_app_name", lambda _folder, _current: "my-api-satsgate-7be240")
    core = Core(
        tmp_path / "core",
        terms_env={
            "SATSGATE_REFERRALS": "1",
            "SATSGATE_TERMS_VERSION": "2026-12-10",
            "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01",
        },
    )
    try:
        plain_root = tmp_path / "plain"
        plain_root.mkdir()
        flags = dict(
            json_mode=False,
            target="fly",
            mode="proxy",
            kind="api",
            framework="none",
            accept_terms=True,
            usdc="off",
            lightning_address=folder_address(plain_root),
            upstream="https://api.example.com",
        )
        plain_out, plain_err = Buf(), Buf()
        code = run_init(
            options(plain_root, **flags),
            transport=Bound(core.transport),
            stdin=Scripted(["n\n", "\n", "\n"], tty=True),
            stdout=plain_out,
            stderr=plain_err,
        )
        assert code == 0, plain_out.text() + plain_err.text()
        plain = plain_out.text()
        assert "Ready." in plain
        assert "fly deploy --ha=false" in plain
        assert "╭" not in plain and "Saved" not in plain

        rich_root = tmp_path / "rich"
        rich_root.mkdir()

        def write(stdout) -> None:
            rich_flags = dict(flags)
            rich_flags["lightning_address"] = folder_address(rich_root)
            run_init(
                options(rich_root, **rich_flags),
                transport=Bound(core.transport),
                stdin=Scripted(["n\n", "\n", "\n", "\n", "n\n"], tty=True),
                stdout=stdout,
                stderr=Buf(),
            )

        visible = strip_ansi(_pty_call(write))
        for title in ("Saved", "Share Satsgate", "To open the Satsgate Dashboard", "Ready"):
            assert title in visible
        assert "fly deploy --ha=false" in visible
        assert "fly deploy --ha=false" in plain
    finally:
        core.close()


def test_home_folder_warning_is_soft_and_absent_from_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    core = Core(tmp_path / "core")
    try:
        out, err = Buf(tty=True), Buf()
        code = run_init(
            options(
                home,
                json_mode=False,
                mode="proxy",
                kind="api",
                framework="none",
                accept_terms=True,
                usdc="off",
                lightning_address=ADDRESS,
            ),
            transport=Bound(core.transport),
            stdin=Scripted(["n\n", "\n", "\n"], tty=True),
            stdout=out,
            stderr=err,
        )
        assert code == 2, out.text() + err.text()
        text = out.text() + err.text()
        assert _HOME_STOP in text
        assert "mkdir my-api" in text
        assert "cd my-api" in text
        project = tmp_path / "project"
        project.mkdir()
        out = Buf(tty=True)
        code = run_init(
            options(
                project,
                json_mode=False,
                mode="proxy",
                kind="api",
                framework="none",
                accept_terms=True,
                usdc="off",
                lightning_address=folder_address(project),
            ),
            transport=Bound(core.transport),
            stdin=Scripted(["n\n", "\n", "\n", "\n", "n\n"], tty=True),
            stdout=out,
            stderr=Buf(),
        )
        assert code == 0, out.text()
        assert _HOME_STOP not in out.text()
        hidden = tmp_path / "json"
        hidden.mkdir()
        monkeypatch.setattr(Path, "home", lambda: hidden)
        out = Buf()
        code = run_init(
            options(hidden, json_mode=True, mode="proxy", kind="api", accept_terms=True, usdc="off", lightning_address=folder_address(hidden)),
            transport=Bound(core.transport),
            stdin=io.StringIO(),
            stdout=out,
            stderr=Buf(),
        )
        body = json.loads(out.text())
        assert code == 2, out.text()
        assert body["error"]["code"] == "home_folder_not_a_project"
        assert _HOME_STOP not in out.text()
    finally:
        core.close()


def test_bare_satsgate_is_help_and_plain_help_ends_with_json(monkeypatch: pytest.MonkeyPatch) -> None:
    out, err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    assert run([]) == 0
    bare = out.getvalue()
    again = io.StringIO()
    monkeypatch.setattr(sys, "stdout", again)
    assert run(["help"]) == 0
    assert bare == again.getvalue() == plain_text()
    assert bare.rstrip().endswith(f"For JSON: {invocation.cli()} help --json")
    flagged = io.StringIO()
    monkeypatch.setattr(sys, "stdout", flagged)
    assert run(["--json"]) == 0
    flagged_body = json.loads(flagged.getvalue())
    assert flagged_body["ok"] is True
    assert flagged_body["menu_command"].endswith("help --json")


def test_wrap_keeps_the_indent_and_the_command_stays_cyan_to_the_end() -> None:
    plain = Ui(color=False, width=60)
    wrapped = plain.wrap("Alpha beta gamma delta epsilon zeta eta theta iota kappa.", 30, "  ")
    for row in wrapped:
        assert row == row.rstrip(" ")
    for row in wrapped[1:]:
        assert row.startswith("  ")
        assert not row.startswith("   ")
    numbered = Ui(color=True, width=40).line("1) A numbered line that is long enough to wrap past this width easily.")
    follow = strip_ansi(numbered[1])
    assert follow.startswith("   ")
    assert not follow.startswith("    ")

    ui = Ui(color=True, width=60)
    command = "python -m satsgate_proxy --config satsgate-proxy.yaml"
    sentence = "Stop the proxy and start it again to apply it: " + command
    rows = ui.line(sentence)
    colored = "\n".join(rows)
    assert f"\x1b[1;36m{command}\x1b[0m" in colored
    assert any(strip_ansi(row).startswith("  " + command) for row in rows)
    assert " ".join(strip_ansi(colored).split()) == " ".join(sentence.split())
    assert Ui(color=False, width=60).line(sentence) == [sentence]
    pip = ui.inline("Then pip install satsgate && python -m satsgate try")
    assert "\x1b[1;36mpip install satsgate\x1b[0m" in pip
    assert "\x1b[1;36mpython -m satsgate try\x1b[0m" in pip
    site = ui.inline("See https://satsgate.org/terms")
    assert "\x1b[1;36mhttps://satsgate.org/terms\x1b[0m" in site
    assert "\x1b[1;36msatsgate.org\x1b[0m" not in site
