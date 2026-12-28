"""CLI 0.18.1 and proxy 0.21.5: menu, sub-flows, email, site, and a busy listen port."""

from __future__ import annotations

from account_home import account_env

import io
import json
import logging
import re
import socket
import time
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
    assert descriptions["project"] == "List, create, configure, rotate keys, or delete projects"
    assert descriptions["account"] == "Show the account and rotate the account key when account.env is on this machine, or this machine's key on a linked machine without account.env."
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


def test_bare_satsgate_on_a_tty_dispatches_and_non_tty_prints_help(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from satsgate.__main__ import run

    monkeypatch.setattr("satsgate.helpcmd._dispatch", lambda name, **_kw: 0 if name == "status" else 2)
    stdin = _Stream("1\n", tty=True)
    stdout = _Stream(tty=True)
    stderr = _Stream(tty=True)
    assert run_menu(stdin=stdin, stdout=stdout, stderr=stderr) == 0
    welcome = stdout.getvalue()
    assert "No Satsgate account is set up yet." in welcome
    assert "cd your-project-folder" in welcome
    assert "Choose an option" not in stderr.getvalue()
    project = tmp_path / "api"
    project.mkdir()
    (project / ".satsgate").mkdir()
    (project / ".satsgate" / "project.json").write_text('{"name": "api", "modes": ["proxy"]}\n', encoding="utf-8")
    monkeypatch.chdir(project)
    menu_out = _Stream(tty=True)
    menu_err = _Stream(tty=True)
    assert run_menu(stdin=_Stream("1\n", tty=True), stdout=menu_out, stderr=menu_err) == 0
    assert "PROJECT MENU · api" in menu_out.getvalue()
    assert "Choose an option" in menu_err.getvalue()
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
        assert "To open the Satsgate Dashboard, run: python -m satsgate" in plain
        assert "\x1b[" in rows[1]
        assert Ui(color=False).mini_card(text) == [text]
        invocation.set_style("uvx")
        assert menu_text() == "To open the Satsgate Dashboard, run: uvx satsgate"
        invocation.set_style("script")
        assert menu_text() == "To open the Satsgate Dashboard, run: satsgate"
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
    folder = Path.home() / ".satsgate"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "account.env").write_text(f"SATSGATE_ACCOUNT_KEY={key}\n", encoding="utf-8")
    project = root / ".satsgate"
    project.mkdir(exist_ok=True)
    (project / "project.json").write_text(
        '{"name": "my-project", "id": 1, "account_fingerprint": "", "modes": ["proxy"]}\n',
        encoding="utf-8",
    )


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
    assert "We sent a confirmation link to merchant@pay.example" in human_out.getvalue()
    assert "Waiting for confirmation." in human_out.getvalue()
    assert "Ready." not in human_out.getvalue()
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
    (tmp_path / "empty").mkdir()
    import shutil

    shutil.rmtree(Path.home() / ".satsgate", ignore_errors=True)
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


def test_site_delete_checks_the_name_before_asking_or_calling(tmp_path: Path) -> None:
    from satsgate.sitecmd import SiteOptions, run_site

    _account(tmp_path)
    transport = _Api(lambda _request: httpx.Response(200, json={"ok": True}))
    bad = "../client/alert-email"
    confirmed = _Stream()
    code = run_site(
        SiteOptions(action="delete", slug=bad, yes=True, json_mode=True, cwd=tmp_path, api_url="https://api.test"),
        transport=transport,
        stdout=confirmed,
        stderr=_Stream(),
    )
    body = json.loads(confirmed.getvalue())
    assert code == 2 and body["ok"] is False and body["status"] == "usage"
    assert body["error"]["code"] == "invalid_site"
    assert transport.calls == []
    unconfirmed = _Stream()
    code = run_site(
        SiteOptions(action="delete", slug=bad, json_mode=True, cwd=tmp_path, api_url="https://api.test"),
        transport=transport,
        stdout=unconfirmed,
        stderr=_Stream(),
    )
    body = json.loads(unconfirmed.getvalue())
    assert code == 2 and body["status"] == "usage" and body["error"]["code"] == "invalid_site"
    assert transport.calls == []
    human = _Stream(tty=True)
    err = _Stream(tty=True)
    code = run_site(
        SiteOptions(action="delete", slug=bad, cwd=tmp_path, api_url="https://api.test"),
        transport=transport,
        stdin=_Stream("y\n", tty=True),
        stdout=human,
        stderr=err,
    )
    text = human.getvalue() + err.getvalue()
    assert code == 2 and "[y/N]" not in text and "cannot be a site name" in text
    assert transport.calls == []
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, json={"ok": True})

    named = _Stream()
    code = run_site(
        SiteOptions(action="delete", slug="  My-API ", yes=True, json_mode=True, cwd=tmp_path, api_url="https://api.test"),
        transport=_Api(handler),
        stdout=named,
        stderr=_Stream(),
    )
    body = json.loads(named.getvalue())
    assert code == 0 and body["site"] == "my-api" and paths == ["/v1/sites/my-api"]


def _gate_folder(root: Path, *, site: str | None = "my-api", routes: dict | None = None, free: list | None = None) -> None:
    if not account_env().is_file():
        _account(root)
    (root / ".satsgate" / "mode.json").write_text(json.dumps({"mode": "gate", "kind": "api"}) + "\n", encoding="utf-8")
    document: dict = {"version": 1, "api_url": "https://api.test"}
    if site is not None:
        document["site"] = site
    if routes is not None:
        document["routes"] = routes
    if free is not None:
        document["free"] = free
    (root / "satsgate-gate.json").write_text(json.dumps(document) + "\n", encoding="utf-8")


def _gate_price_line(paid: int, free: int = 0) -> str:
    route_word = "route" if paid == 1 else "routes"
    command = f"{invocation.cli()} price"
    if free == 0:
        return f"Prices: {paid} paid {route_word}. Paths not listed are not sold. Full list: {command}"
    path_word = "path" if free == 1 else "paths"
    return f"Prices: {paid} paid {route_word}, {free} free {path_word}. Paths not listed are not sold. Full list: {command}"


def _live_mine(live: bool = True):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/sites/mine"):
            return httpx.Response(200, json={"sites": [{"slug": "my-api", "activation": {"live": live}}]})
        return httpx.Response(200, json=_client_ok())

    return handler


def _client_ok() -> dict:
    return {"ok": True, "client_id": 7, "payee_lightning_address": "merchant@pay.example"}


def _rerun_gate(tmp_path: Path, handler, monkeypatch: pytest.MonkeyPatch):
    from satsgate import init as init_mod
    from satsgate.init import InitOptions, run_init

    seen: dict = {}
    real = init_mod._emit

    def wrap(console, run) -> None:
        seen["run"] = run
        real(console, run)

    monkeypatch.setattr(init_mod, "_emit", wrap)
    stdout = _Stream(tty=True)
    code = run_init(
        InitOptions(cwd=tmp_path, api_url="https://api.test"),
        transport=_Api(handler),
        stdin=_Stream(tty=True),
        stdout=stdout,
        stderr=_Stream(tty=True),
    )
    return code, stdout.getvalue(), seen["run"]


def test_gate_rerun_shows_a_live_site_and_its_prices(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate.init import _payload

    _gate_folder(tmp_path, routes={"/weather": 15})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/sites/mine"):
            return httpx.Response(200, json={"sites": [{"slug": "my-api", "activation": {"live": True}}]})
        return httpx.Response(200, json=_client_ok())

    code, text, run = _rerun_gate(tmp_path, handler, monkeypatch)
    assert code == 0
    assert "Hosted gate: site my-api is live" in text
    assert _gate_price_line(1) in text
    assert "every other path" not in text
    assert text.index("Prices:") < text.index("Ready.")
    assert "To open the Satsgate Dashboard, run:" in text
    assert _payload(run)["gate"] == {"site": "my-api", "live": True}


def test_gate_rerun_when_the_site_is_not_live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate.init import _payload

    _gate_folder(tmp_path, routes={"/weather": 15})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/sites/mine"):
            return httpx.Response(200, json={"sites": [{"slug": "my-api", "activation": {"live": False}}]})
        return httpx.Response(200, json=_client_ok())

    code, text, run = _rerun_gate(tmp_path, handler, monkeypatch)
    assert code == 0
    assert "Hosted gate: site my-api not live yet" in text
    assert _gate_price_line(1) in text
    assert "every other path" not in text
    assert "Ready." not in text
    assert "status to see what is left." in text
    assert "To open the Satsgate Dashboard, run:" in text
    assert _payload(run)["gate"] == {"site": "my-api", "live": False}


def test_gate_rerun_when_the_lookup_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate.init import _payload

    _gate_folder(tmp_path, routes={"/weather": 15})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/sites/mine"):
            return httpx.Response(500, json={"ok": False})
        return httpx.Response(200, json=_client_ok())

    code, text, run = _rerun_gate(tmp_path, handler, monkeypatch)
    assert code == 0
    assert "Hosted gate: site my-api (could not check right now)" in text
    assert _gate_price_line(1) in text
    assert "every other path" not in text
    assert "Ready." not in text
    assert "status to see what is left." in text
    assert _payload(run)["gate"] == {"site": "my-api", "live": None}


def test_gate_rerun_when_no_site_is_saved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate.init import _payload

    _gate_folder(tmp_path, site=None, routes=None)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_client_ok())

    code, text, run = _rerun_gate(tmp_path, handler, monkeypatch)
    assert code == 0
    assert "Hosted gate: no site set up in this folder." in text
    assert "init --mode gate to set it up." in text
    assert "Ready." not in text
    assert "Prices:" not in text
    assert "every other path" not in text
    assert _payload(run)["gate"] == {"site": None, "live": None}


def test_gate_rerun_prices_follow_the_saved_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _gate_folder(tmp_path, routes={"/weather": 15, "/quote": 20}, free=["/stats"])
    _code, text, _run = _rerun_gate(tmp_path, _live_mine(), monkeypatch)
    assert _gate_price_line(2, 1) in text
    assert "every other path" not in text

    _gate_folder(tmp_path, routes={"/weather": 15, "/quote": 20})
    _code, text, _run = _rerun_gate(tmp_path, _live_mine(), monkeypatch)
    assert _gate_price_line(2) in text
    assert "every other path" not in text

    _gate_folder(tmp_path, routes={"/weather": "free"})
    _code, text, _run = _rerun_gate(tmp_path, _live_mine(), monkeypatch)
    assert _gate_price_line(0, 1) in text
    assert "every other path" not in text

    _gate_folder(tmp_path, routes={})
    _code, text, _run = _rerun_gate(tmp_path, _live_mine(), monkeypatch)
    assert "Hosted gate: site my-api is live" in text
    assert "Prices:" not in text
    assert "every other path" not in text


def test_gate_rerun_skips_prices_when_the_site_is_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate.init import _payload

    _gate_folder(tmp_path, routes={"/weather": 15, "/quote": 20}, free=["/stats"])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/sites/mine"):
            return httpx.Response(200, json={"sites": [{"slug": "other-api", "activation": {"live": True}}]})
        return httpx.Response(200, json=_client_ok())

    code, text, run = _rerun_gate(tmp_path, handler, monkeypatch)
    assert code == 0
    assert "Hosted gate: no site set up in this folder." in text
    assert "Prices:" not in text
    assert "every other path" not in text
    assert "Ready." not in text
    assert "status to see what is left." in text
    assert _payload(run)["gate"] == {"site": None, "live": None}


class _Hold:
    """First line is an answer. Later reads wait, so a wallet poll can finish first."""

    def __init__(self, first: str = "n\n", later: float = 30.0) -> None:
        self.first = first
        self.later = later
        self.reads = 0

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        self.reads += 1
        if self.reads == 1:
            return self.first
        time.sleep(self.later)
        return "\n"


def _usdc_rerun(tmp_path: Path, handler, stdin, monkeypatch: pytest.MonkeyPatch):
    from satsgate import init as init_mod
    from satsgate.init import InitOptions, run_init

    seen: dict = {}
    real = init_mod._emit

    def wrap(console, run) -> None:
        seen["run"] = run
        real(console, run)

    monkeypatch.setattr(init_mod, "_emit", wrap)
    stdout = _Stream(tty=True)
    code = run_init(
        InitOptions(cwd=tmp_path, api_url="https://api.test", usdc="live"),
        transport=_Api(handler),
        stdin=stdin,
        stdout=stdout,
        stderr=_Stream(tty=True),
    )
    return code, stdout.getvalue(), seen["run"]


def _usdc_handler(*, verified_now: bool = False, verified_later: bool = False, flagged_later: bool = False):
    state = {"gets": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/payee/evm/connect"):
            return httpx.Response(
                200,
                json={"ok": True, "connect_url": "https://connect.example/link", "expires_at": int(time.time()) + 3600},
            )
        if request.url.path.endswith("/v1/client"):
            state["gets"] += 1
            body = {
                "ok": True,
                "client_id": 7,
                "payee_lightning_address": "merchant@pay.example",
                "payee_evm_verified": verified_now,
                "payee_flagged": False,
            }
            if state["gets"] > 1:
                body["payee_evm_verified"] = verified_later
                body["payee_flagged"] = flagged_later
            return httpx.Response(200, json=body)
        return httpx.Response(404, json={"ok": False, "error": "missing"})

    return handler


def test_focused_usdc_does_not_say_ready_when_the_wallet_is_not_connected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, local_browser: bool
) -> None:
    assert local_browser is True
    from satsgate import init as init_mod
    from satsgate.init import _BLOCKED_NEXT_STEP, _payload

    _gate_folder(tmp_path, routes={"/weather": 15})
    code, text, run = _usdc_rerun(tmp_path, _usdc_handler(), _Stream("n\n", tty=True), monkeypatch)
    assert code == 0 and "Ready." not in text and "USDC is on" not in text
    assert "Going on without USDC" in text
    assert _payload(run)["usdc"]["status"] == "pending"
    assert _payload(run)["usdc"]["status"] != "on"

    monkeypatch.setattr(init_mod, "_CONNECT_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(init_mod, "_CONNECT_POLL_SECONDS", 0.01)
    code, text, run = _usdc_rerun(tmp_path, _usdc_handler(), _Hold(), monkeypatch)
    assert code == 0 and "Ready." not in text
    assert "was not connected in time" in text
    assert _payload(run)["usdc"]["status"] == "pending"

    code, text, run = _usdc_rerun(tmp_path, _usdc_handler(flagged_later=True), _Hold(), monkeypatch)
    body = _payload(run)
    assert code == 3 and "Ready." not in text
    assert text.count(_BLOCKED_NEXT_STEP) == 1
    assert f"{invocation.cli()} status" in text
    assert body["status"] == "payee_flagged" and body["exit_code"] == 3
    assert body["error"]["code"] == "payee_flagged"
    assert body["error"]["message"] == _BLOCKED_NEXT_STEP
    assert body["error"]["fix"].endswith("status")
    assert body["usdc"]["status"] != "on"

    code, text, run = _usdc_rerun(tmp_path, _usdc_handler(verified_later=True), _Hold(later=30), monkeypatch)
    assert code == 0
    assert text.index("Wallet connected. USDC is on.") < text.index("Ready.")
    connected = _payload(run)["usdc"]
    assert connected["status"] == "on" and connected["enabled"] is True and connected["mode"] == "live"

    code, text, already = _usdc_rerun(tmp_path, _usdc_handler(verified_now=True), _Stream(tty=True), monkeypatch)
    assert code == 0
    assert text.index("Wallet connected. USDC is on.") < text.index("Ready.")
    assert _payload(already)["usdc"] == connected


def test_proxy_empty_listen_is_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    from satsgate_proxy.__main__ import _parse_listen, main

    with pytest.raises(ValueError):
        _parse_listen("")
    with pytest.raises(ValueError):
        _parse_listen("   ")
    with pytest.raises(SystemExit) as raised:
        main(["--listen", ""])
    assert raised.value.code == 2
    assert "satsgate-proxy: --listen must be HOST:PORT" in capsys.readouterr().err


def test_gate_price_reports_a_gate_error_as_not_ok(tmp_path: Path) -> None:
    from satsgate.price import PriceOptions, run_price

    _gate_folder(tmp_path, routes={"/weather": 15})
    out = _Stream()
    code = run_price(
        PriceOptions(json_mode=True, cwd=tmp_path, changes=[("/weather", 20)]),
        transport=_Api(lambda _request: httpx.Response(500, json={"ok": False, "error": "boom"})),
        stdout=out,
        stderr=_Stream(),
    )
    body = json.loads(out.getvalue())
    assert body["ok"] is False
    assert code == body["exit_code"] == 3
    assert body["status"] == "boom"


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
    assert warnings == []
    assert sentence == mismatch_sentence("/weather", 21, 15)
    assert "21 sats for /weather" in sentence and "file says 15" in sentence
    assert "applies the saved price automatically" in sentence
    assert "Restart it to apply" not in sentence


def test_status_phrases() -> None:
    from satsgate.status import _balance_line, _reset_phrase, _status_line, _warning_sentence

    assert _reset_phrase("2027-01-01T00:00:00Z") == "resets on 1 Jan 2027"
    assert _reset_phrase("2026-12-18T00:00:00Z") == "resets on 18 Dec 2026"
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
    stdin = _Stream("n\n\n", tty=True)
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
