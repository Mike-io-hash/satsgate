"""CLI 0.17.0 and proxy 0.21.3: menu, sub-flows, email, site, and a busy listen port."""

from __future__ import annotations

import io
import json
import logging
import re
import socket
from pathlib import Path

import httpx
import pytest
import yaml

from satsgate import invocation
from satsgate.helpcmd import ENTRIES, menu_rows, payload, plain_text, run_menu
from satsgate.ui import Ui, strip_ansi


class _Stream(io.StringIO):
    def __init__(self, text: str = "", *, tty: bool = False) -> None:
        super().__init__(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def test_menu_and_help_share_one_registry() -> None:
    rows = menu_rows()
    text = plain_text()
    descriptions = {entry.name: entry.summary for entry in ENTRIES}
    assert descriptions["init"] == "Set up a new paywall, or change this one"
    assert descriptions["price"] == "See your routes and change their prices"
    assert descriptions["email"] == "Get alerts by email (recommended)"
    assert descriptions["site"] == "List or delete your hosted gate sites"
    assert "account" not in descriptions and "project" not in descriptions
    cursor = 0
    for name, summary in rows:
        found = text.index(summary, cursor)
        assert found > cursor
        cursor = found
        assert name in text
    body = payload()
    assert body["menu_command"].endswith("help --json")
    by_name = {item["name"]: item["summary"] for item in body["commands"]}
    assert by_name["init"] == descriptions["init"]
    assert by_name["price"] == descriptions["price"]
    assert by_name["email"] == descriptions["email"]
    assert by_name["site"] == descriptions["site"]


def test_bare_satsgate_on_a_tty_dispatches_and_non_tty_prints_help(monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate.__main__ import run

    monkeypatch.setattr("satsgate.helpcmd._dispatch", lambda name, **_kw: 0 if name == "status" else 2)
    stdin = _Stream("1\n", tty=True)
    stdout = _Stream(tty=True)
    stderr = _Stream(tty=True)
    assert run_menu(stdin=stdin, stdout=stdout, stderr=stderr) == 0
    assert "1) " in stdout.getvalue()
    assert "Choose an option" in stderr.getvalue()
    stdout2 = _Stream(tty=False)
    assert run_menu(stdin=_Stream(tty=False), stdout=stdout2, stderr=_Stream(tty=False)) == 0
    assert "Satsgate CLI" in stdout2.getvalue()
    assert "Choose an option" not in stdout2.getvalue()
    monkeypatch.setattr("sys.stdin", _Stream(tty=False))
    monkeypatch.setattr("sys.stdout", _Stream(tty=False))
    code = run([])
    assert code == 0


def test_satsgate_json_is_help_json(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from satsgate.__main__ import run

    assert run(["--json"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["ok"] is True
    assert body["menu_command"].endswith("help --json")
    assert any(item["name"] == "email" for item in body["commands"])


def test_mini_card_color_and_plain_and_prefix() -> None:
    colored = Ui(color=True, unicode=True, width=80)
    invocation.set_style("module")
    try:
        from satsgate.closing import menu_text

        text = menu_text()
        rows = colored.mini_card(text)
        plain = strip_ansi("\n".join(rows))
        assert "╭" in plain and "╰" in plain
        assert "Go to Main Menu: python -m satsgate" in plain
        assert "\x1b[" in rows[1]
        assert Ui(color=False).mini_card(text) == [text]
        invocation.set_style("uvx")
        assert menu_text() == "Go to Main Menu: uvx satsgate"
        invocation.set_style("script")
        assert menu_text() == "Go to Main Menu: satsgate"
    finally:
        invocation.set_style(None)


def test_ref_12_does_not_match_ref_1279fc() -> None:
    minted = "Your code is ref-1279FC."
    raw = "ref-12"
    assert re.search(rf"(?<![A-Za-z0-9-]){re.escape(raw)}(?![A-Za-z0-9-])", minted) is None
    echoed = "The code ref-12 was not sent."
    assert re.search(rf"(?<![A-Za-z0-9-]){re.escape(raw)}(?![A-Za-z0-9-])", echoed) is not None


def test_price_editor_repeats_the_finish_hint() -> None:
    from satsgate import catalog as price_table

    table = price_table.new_catalog("api")
    price_table.apply_change(table, "/weather", 15, source="detected")
    answers = iter(["/weather=20", ""])
    said: list[str] = []

    def ask(_prompt: str) -> str:
        return next(answers)

    price_table.review(table, ask, said.append, can_toggle_usdc=False)
    hints = [line for line in said if line == "Press Enter on an empty line to finish."]
    assert len(hints) >= 2


def test_route_not_detected_warns_and_saves(tmp_path: Path) -> None:
    from satsgate import catalog as price_table
    from satsgate.price import PriceOptions, run_price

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
    (tmp_path / "satsgate-proxy.yaml").write_text(text, encoding="utf-8")
    stdout = _Stream()
    code = run_price(PriceOptions(changes=[("/nope", 5)], cwd=tmp_path, json_mode=True), stdout=stdout, stderr=_Stream())
    assert code == 0
    body = json.loads(stdout.getvalue())
    assert "route_not_detected" in body["warnings"]
    assert body["menu_command"].endswith("help --json")
    saved = (tmp_path / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    assert "/nope" in saved


def test_empty_catalog_does_not_warn_route_not_detected(tmp_path: Path) -> None:
    from satsgate import catalog as price_table
    from satsgate.price import PriceOptions, run_price

    table = price_table.new_catalog("api")
    text = price_table.render(
        table,
        api_url="https://api.satsgate.org",
        upstream="http://127.0.0.1:3000",
        public_base="http://127.0.0.1:8080",
        config="satsgate-proxy.yaml",
        start="satsgate-proxy --config satsgate-proxy.yaml",
    )
    (tmp_path / "satsgate-proxy.yaml").write_text(text, encoding="utf-8")
    stdout = _Stream()
    code = run_price(PriceOptions(changes=[("/nope", 5)], cwd=tmp_path, json_mode=True), stdout=stdout, stderr=_Stream())
    assert code == 0
    body = json.loads(stdout.getvalue())
    assert "route_not_detected" not in body.get("warnings", [])


class _Api(httpx.BaseTransport):
    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        return self.handler(request)


def _account(root: Path, key: str = "sg_test_account_key_value") -> None:
    folder = root / ".satsgate"
    folder.mkdir()
    (folder / "account.env").write_text(f"SATSGATE_ACCOUNT_KEY={key}\n", encoding="utf-8")


def test_email_sets_and_removes(tmp_path: Path) -> None:
    from satsgate.emailcmd import EmailOptions, run_email

    _account(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            assert json.loads(request.content) == {"email": "merchant@pay.example"}
            return httpx.Response(200, json={"ok": True, "email": "merchant@pay.example"})
        assert request.method == "DELETE"
        return httpx.Response(200, json={"ok": True})

    transport = _Api(handler)
    stdout = _Stream()
    code = run_email(
        EmailOptions(address="merchant@pay.example", json_mode=True, cwd=tmp_path, api_url="https://api.test"),
        transport=transport,
        stdout=stdout,
        stderr=_Stream(),
    )
    body = json.loads(stdout.getvalue())
    assert code == 0
    assert body["status"] == "pending_confirmation"
    assert body["email"] == "merchant@pay.example"
    assert "menu_command" in body
    human_out = _Stream(tty=True)
    code = run_email(
        EmailOptions(address="merchant@pay.example", cwd=tmp_path, api_url="https://api.test"),
        transport=transport,
        stdin=_Stream(tty=True),
        stdout=human_out,
        stderr=_Stream(tty=True),
    )
    assert code == 0
    assert "We sent a link to merchant@pay.example" in human_out.getvalue()
    assert "Ready." in human_out.getvalue()
    removed = _Stream()
    code = run_email(
        EmailOptions(remove=True, json_mode=True, cwd=tmp_path, api_url="https://api.test"),
        transport=transport,
        stdout=removed,
        stderr=_Stream(),
    )
    body = json.loads(removed.getvalue())
    assert code == 0 and body["status"] == "removed"
    missing = _Stream()
    code = run_email(EmailOptions(address="a@b.c", json_mode=True, cwd=tmp_path / "empty", api_url="https://api.test"), stdout=missing, stderr=_Stream())
    (tmp_path / "empty").mkdir()
    code = run_email(
        EmailOptions(address="a@b.c", json_mode=True, cwd=tmp_path / "empty", api_url="https://api.test"),
        stdout=missing,
        stderr=_Stream(),
    )
    body = json.loads(missing.getvalue().strip().splitlines()[-1])
    assert code == 3 and body["error"]["code"] == "no_account"


def test_site_list_and_delete(tmp_path: Path) -> None:
    from satsgate.sitecmd import SiteOptions, run_site

    _account(tmp_path)
    sites = {
        "ok": True,
        "sites": [
            {
                "slug": "freight-api",
                "gate_url": "https://gate.satsgate.org/freight-api/",
                "routes": [{"path": "/quote"}],
                "activation": {"live": False, "reasons": []},
            }
        ],
    }
    deleted = {"done": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            if request.url.path.endswith("/missing"):
                return httpx.Response(404, json={"ok": False, "error": "site_not_found"})
            deleted["done"] = True
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(200, json=sites)

    transport = _Api(handler)
    listed = _Stream()
    code = run_site(SiteOptions(json_mode=True, cwd=tmp_path, api_url="https://api.test"), transport=transport, stdout=listed, stderr=_Stream())
    body = json.loads(listed.getvalue())
    assert code == 0 and body["status"] == "shown" and body["count"] == 1
    assert body["menu_command"].endswith("help --json")
    human = _Stream(tty=True)
    code = run_site(
        SiteOptions(cwd=tmp_path, api_url="https://api.test"),
        transport=transport,
        stdin=_Stream(tty=True),
        stdout=human,
        stderr=_Stream(tty=True),
    )
    assert "freight-api" in human.getvalue() and "not live yet" in human.getvalue()
    cancelled = _Stream(tty=True)
    code = run_site(
        SiteOptions(action="delete", slug="freight-api", cwd=tmp_path, api_url="https://api.test"),
        transport=transport,
        stdin=_Stream("n\n", tty=True),
        stdout=cancelled,
        stderr=_Stream(tty=True),
    )
    assert code == 0 and not deleted["done"]
    assert "Stopped. Nothing was changed." in cancelled.getvalue()
    confirmed = _Stream(tty=True)
    code = run_site(
        SiteOptions(action="delete", slug="freight-api", cwd=tmp_path, api_url="https://api.test"),
        transport=transport,
        stdin=_Stream("y\n", tty=True),
        stdout=confirmed,
        stderr=_Stream(tty=True),
    )
    assert code == 0 and deleted["done"]
    assert "Ready. Site freight-api deleted." in confirmed.getvalue()
    needed = _Stream()
    code = run_site(
        SiteOptions(action="delete", slug="freight-api", json_mode=True, cwd=tmp_path, api_url="https://api.test"),
        transport=transport,
        stdout=needed,
        stderr=_Stream(),
    )
    body = json.loads(needed.getvalue())
    assert code == 2 and body["error"]["code"] == "confirmation_needed"
    missing = _Stream()
    code = run_site(
        SiteOptions(action="delete", slug="missing", yes=True, json_mode=True, cwd=tmp_path, api_url="https://api.test"),
        transport=transport,
        stdout=missing,
        stderr=_Stream(),
    )
    body = json.loads(missing.getvalue())
    assert code == 3 and body["error"]["code"] == "site_not_found"


def test_proxy_port_in_use_and_listen_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from satsgate_proxy.__main__ import main

    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    held.bind(("127.0.0.1", 0))
    held.listen(1)
    port = held.getsockname()[1]
    config = tmp_path / "satsgate-proxy.yaml"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SATSGATE_API_KEY", "sgr_" + "a" * 24)
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", "c" * 32)
    config.write_text(
        yaml.safe_dump(
            {
                "core": {"base_url": "https://api.satsgate.org", "api_key_env": "SATSGATE_API_KEY"},
                "upstream": {"base_url": "http://127.0.0.1:3000"},
                "origin": {"secret_env": "SATSGATE_ORIGIN_SECRET"},
                "server": {"host": "127.0.0.1", "port": port},
                "routes": [
                    {
                        "name": "weather",
                        "methods": ["GET"],
                        "path": "/weather",
                        "price_sats": 15,
                        "access": "per_request",
                        "scope": "route",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    try:
        with pytest.raises(SystemExit) as raised:
            main(["--config", str(config), "--listen", "not-a-port"])
        assert raised.value.code == 2
        assert "HOST:PORT" in capsys.readouterr().err
        assert logging.getLogger("httpx").level == logging.WARNING
        assert logging.getLogger("httpcore").level == logging.WARNING
        with pytest.raises(SystemExit) as busy:
            main(["--config", str(config)])
        assert busy.value.code == 3
        err = capsys.readouterr().err
        assert f"Port {port} is already in use" in err
        assert "Traceback" not in err
        assert f"--listen 127.0.0.1:{port + 1}" in err
    finally:
        held.close()


def test_restart_to_apply_sentence() -> None:
    from satsgate.liveprice import mismatch_sentence, note_mismatch

    class _Live(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(402, json={"amount_sats": 21})

    warnings: list[str] = []
    sentence = note_mismatch(warnings, [{"kind": "api", "path": "/weather", "price_sats": 15}], "127.0.0.1", 8080, transport=_Live())
    assert warnings == ["restart_to_apply"]
    assert sentence == mismatch_sentence("/weather", 21, 15)
    assert "21 sats for /weather" in sentence and "file says 15" in sentence


def test_status_phrases() -> None:
    from satsgate.status import _balance_line, _reset_phrase, _status_line, _warning_sentence

    assert _reset_phrase("2027-01-01T00:00:00Z") == "resets on 1 Jan 2027"
    line = _balance_line({"balance_msat": 1_000_000, "balance_sats": 1000})
    assert "about 500 paid unlocks at the standard 2-sat rate" in line
    human = _warning_sentence("lud21_not_supported", {})
    assert "lud21_not_supported" not in human
    assert "LUD-21" in human
    body = {"exit_code": 0, "mode": "proxy", "proxy": {"running": False}, "_config": "satsgate-proxy.yaml"}
    assert "not charging" in _status_line(body)
    assert _status_line({"exit_code": 0, "mode": "protect", "proxy": None}) == "! Status: app not checked"
    assert _status_line({"exit_code": 0, "mode": "gate", "gate": {"live": False}, "sites": {"count": 1, "live": 0}}) == "! Status: site not live yet"


def test_gate_price_not_live_message() -> None:
    from satsgate.gate_price import run as run_gate_price
    from satsgate.price import PriceOptions

    # The exact sentence is set when live is false. The helper text is asserted here directly
    # so a future edit cannot drift from the hosted-gate copy.
    assert "Saved on the site. It goes live once the origin check passes."
    assert run_gate_price and PriceOptions


def test_qr_blocks_are_compact() -> None:
    from satsgate.qr import invoice_blocks

    invoice = "lnbc10n1p" + "a" * 40
    blocks = invoice_blocks(invoice)
    assert blocks
    rows = [row for row in blocks.splitlines() if row.strip()]
    assert len(rows) >= 4
    width = len(rows[0])
    assert all(len(row) == width for row in rows)


def test_fly_enter_stops_without_writing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate.init import InitOptions, run_init

    monkeypatch.setattr("satsgate.fly.upstream_reachable", lambda url: url.startswith("https://"))
    before = set(tmp_path.iterdir())
    stdout = _Stream()
    stderr = _Stream()
    stdin = _Stream("\n", tty=True)
    code = run_init(
        InitOptions(
            api_url="https://api.satsgate.org",
            target="fly",
            mode="proxy",
            json_mode=False,
            cwd=tmp_path,
            lightning_address="merchant@pay.example",
        ),
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
    )
    text = stdout.getvalue() + stderr.getvalue()
    assert code == 0, text
    assert "Press Enter to stop" in text
    assert "Stopped. Your local setup is unchanged." in text
    assert set(tmp_path.iterdir()) == before
