"""PR 3: satsgate help, Manage Satsgate, and the four small CLI fixes."""

from __future__ import annotations

import json
import os
import pty
import sys
import termios
import threading
from io import StringIO
from pathlib import Path

import httpx
import pytest

from init_harness import Bound, Scripted, invoke, options
from satsgate import invocation
from satsgate.__main__ import run
from satsgate.helpcmd import payload, plain_text, run_help
from satsgate.init import network_message
from satsgate.ui import Ui, strip_ansi
from test_cli_referral import _folder, _run as referral_run
from test_paso_e2 import ORIGIN, Origin
from try_harness import Buf, Core

ROOT = Path(__file__).resolve().parents[1]
_TERMS = {
    "SATSGATE_REFERRALS": "1",
    "SATSGATE_TERMS_VERSION": "2026-12-10",
    "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01",
}


def _enable_color(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")


def _pty_text(write) -> str:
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
        write(stdout)
    finally:
        stdout.close()
        thread.join(timeout=2)
        os.close(master)
    return b"".join(chunks).decode("utf-8", errors="replace")


@pytest.fixture
def style():
    previous = invocation.style()
    yield invocation.set_style
    invocation.set_style(previous)


def test_help_plain_prefixes_and_a_pipe(style) -> None:
    expected = {
        "uvx": "uvx satsgate",
        "module": "python -m satsgate",
        "script": "satsgate",
    }
    for name, prefix in expected.items():
        style(name)
        text = plain_text()
        assert text.startswith("Satsgate CLI 0.19.5: manage and configure your Lightning + USDC paywall.\n")
        assert f"  {prefix} status\n" in text
        assert f"  {prefix} init --usdc\n" in text
        assert f"  {prefix} init --target fly\n" in text
        assert f"  {prefix} <command> --help\n" in text
        assert f"  {prefix} --version\n" in text
        assert "Docs: https://github.com/Mike-io-hash/satsgate" in text
        assert text.rstrip().endswith(f"For JSON: {prefix} help --json")
        out, err = StringIO(), StringIO()
        assert run_help(stdout=out, stderr=err) == 0
        assert out.getvalue() == text
        assert "\x1b[" not in out.getvalue()


@pytest.mark.skipif(sys.platform == "win32", reason="pty.openpty is POSIX")
def test_help_rich_cards_and_no_color(style, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_color(monkeypatch)
    style("module")

    def write(stdout) -> None:
        assert run_help(stdout=stdout, stderr=Buf()) == 0

    rendered = _pty_text(write)
    visible = strip_ansi(rendered)
    assert "╭" in visible or "┌" in visible or "Satsgate CLI 0.19.5" in visible
    assert "Manage your paywall" in visible
    assert "python -m satsgate status" in visible
    assert "\x1b[1;36mpython -m satsgate status" in rendered
    monkeypatch.setenv("NO_COLOR", "1")
    plain = _pty_text(write)
    assert plain == plain_text()
    assert "\x1b[" not in plain
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert "\x1b[" not in _pty_text(write)


def test_help_json_is_one_line_and_localized(style) -> None:
    style(None)
    out = StringIO()
    assert run_help(json_mode=True, stdout=out, stderr=StringIO()) == 0
    raw = out.getvalue()
    assert raw.count("\n") == 1 and "\x1b[" not in raw
    body = json.loads(raw)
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
    assert body["schema_version"] == 1 and body["ok"] is True and body["exit_code"] == 0
    assert body["version"] == "0.19.5"
    assert body["invocation"] == "uvx satsgate"
    assert list(body["links"]) == ["docs", "terms", "agents_md"]
    names = [item["name"] for item in body["commands"]]
    assert names == [
        "status",
        "topup",
        "price",
        "referral",
        "email",
        "site",
        "project",
        "account",
        "usdc",
        "machines",
        "init",
        "redetect",
        "service-url",
        "rename",
        "init --usdc",
        "init --target fly",
        "try",
        "update",
        "help",
    ]
    for item in body["commands"]:
        assert list(item) == ["name", "category", "command", "summary", "supports_json"]
        assert item["supports_json"] is True
        assert item["command"].startswith("uvx satsgate ")
    style("script")
    again = StringIO()
    assert run_help(json_mode=True, stdout=again, stderr=StringIO()) == 0
    localized = json.loads(again.getvalue())
    assert localized["invocation"] == "satsgate"
    assert localized["commands"][0]["command"] == "satsgate status"
    assert payload()["commands"][-1]["name"] == "help"


def test_help_unknown_option_is_exit_2() -> None:
    with pytest.raises(SystemExit) as caught:
        run(["help", "--nope"])
    assert caught.value.code == 2


def test_help_command_and_manage_in_every_mode(tmp_path: Path) -> None:
    core = Core(tmp_path / "core", terms_env=_TERMS)
    try:
        cases = (
            ("proxy", {"mode": "proxy", "kind": "api"}),
            ("protect", {"mode": "protect", "kind": "api", "usdc": "off", "prices": [("/weather", 15)]}),
            ("sdk", {"mode": "sdk", "kind": "api", "usdc": "off", "prices": [("/weather", 15)]}),
            ("mcp", {"mode": "protect", "kind": "mcp", "usdc": "off", "prices": [("deep_search", 25)]}),
        )
        for name, flags in cases:
            work = tmp_path / name
            work.mkdir()
            code, body, out, err = invoke(work, core.transport, accept_terms=True, framework="none", **flags)
            assert code == 0, out + err
            assert body["help_command"] == "uvx satsgate help --json"
            assert not any("management commands" in step for step in body["next_steps"])
            human = tmp_path / f"person-{name}"
            human.mkdir()
            answers = ["\n", "n\n"] if name == "proxy" else ["\n", "n\n"]
            human_flags = dict(flags)
            human_flags.setdefault("usdc", "off")
            code, _body, out, err = invoke(
                human,
                core.transport,
                accept_terms=True,
                framework="none",
                json_mode=False,
                stdout_tty=True,
                stdin=Scripted(answers, tty=True),
                **human_flags,
            )
            assert code == 0, out + err
            assert "To open the Satsgate Dashboard, run:" in out
            if name != "proxy":
                assert out.rstrip().endswith("Ready.") or "Ready." in out.splitlines()
        declined = tmp_path / "declined"
        declined.mkdir()
        code, body, out, err = invoke(declined, core.transport, framework="none", mode="proxy", kind="api", usdc="off")
        assert code == 0, out + err
        assert body["status"] in {"terms_required", "ready"}
        assert body["help_command"] == "uvx satsgate help --json"
        person = tmp_path / "person-declined"
        person.mkdir()
        from satsgate.init import run_init

        out_buf, err_buf = Buf(), Buf()
        code = run_init(
            options(person, json_mode=False, mode="proxy", kind="api", framework="none", accept_terms=False, usdc="off", upstream="http://127.0.0.1:3000"),
            transport=Bound(core.transport),
            stdin=Scripted(["n\n", "n\n", "\n", "n\n"], tty=True),
            stdout=out_buf,
            stderr=err_buf,
        )
        assert code == 0, out_buf.text() + err_buf.text()
        assert "management commands" not in out_buf.text()
        assert "management commands" not in out_buf.text()
    finally:
        core.close()


def test_gate_help_command_and_manage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import socket
    from urllib.parse import urlsplit

    core = Core(
        tmp_path / "core",
        terms_env={**_TERMS, "SATSGATE_SITES_AUTO_APPROVE": "1"},
    )
    monkeypatch.setattr(
        core.module.ssrf.socket,
        "getaddrinfo",
        lambda host, port, family=0, socktype=0, proto=0, flags=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port))
        ],
    )
    origin = Origin()

    def check(url, *, headers, resolver=None, timeout=5.0, max_bytes=4096):
        response = origin.client.get(urlsplit(url).path, headers=headers)
        return response.status_code, response.content

    import importlib

    monkeypatch.setattr(importlib.import_module("app.origin_check"), "safe_get_response", check)
    try:
        work = tmp_path / "shop-api"
        work.mkdir()
        code, body, out, err = invoke(
            work, core.transport, upstream=origin, mode="gate", public_url=ORIGIN, accept_terms=True
        )
        assert code == 0, out + err
        assert body["help_command"] == "uvx satsgate help --json"
        assert not any("management commands" in step for step in body["next_steps"])
        person = tmp_path / "person-gate"
        person.mkdir()
        code, _body, out, err = invoke(
            person,
            core.transport,
            upstream=origin,
            mode="gate",
            public_url="https://person-gate.example.com",
            accept_terms=True,
            json_mode=False,
            stdout_tty=True,
            stdin=Scripted(["\n", "\n", "n\n"], tty=True),
        )
        assert code == 0, out + err
        assert "To open the Satsgate Dashboard, run:" in out
        assert "Ready. Site " in out
        assert out.index("Ready. Site ") < out.index("To open the Satsgate Dashboard, run:")
        manage = out.index("To open the Satsgate Dashboard, run:")
        last = out.rstrip().rsplit("\n", 1)[-1]
        assert last.startswith("Live:") or last.startswith("Not live yet") or last.startswith("Deploy it with two things:")
        assert manage < out.rindex(last.strip()[:12])
    finally:
        core.close()


class _Boom(httpx.BaseTransport):
    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        raise self.exc


def test_network_sentences_for_init_status_try_and_referral(tmp_path: Path) -> None:
    from satsgate.init import run_init
    from satsgate.status import StatusOptions, run_status
    from satsgate.trial import TryOptions, run_try

    connect = httpx.ConnectError("down")
    timeout = httpx.ReadTimeout("slow")
    assert "did not answer (ConnectError)" in network_message("https://api.satsgate.org", connect)
    assert "took too long to answer (ReadTimeout)" in network_message("https://api.satsgate.org", timeout)

    out, err = Buf(), Buf()
    code = run_init(
        options(tmp_path / "init", json_mode=True, accept_terms=True, framework="none"),
        transport=_Boom(connect),
        stdout=out,
        stderr=err,
        stdin=Buf(),
    )
    body = json.loads(out.text())
    assert code == 1 and body["error"]["code"] == "network"
    assert body["error"]["message"] == network_message(body["api_url"], connect)
    assert "ConnectError" in body["error"]["message"]

    out = Buf()
    code = run_init(
        options(tmp_path / "init-timeout", json_mode=True, accept_terms=True, framework="none"),
        transport=_Boom(timeout),
        stdout=out,
        stderr=Buf(),
        stdin=Buf(),
    )
    body = json.loads(out.text())
    assert code == 1
    assert "took too long to answer (ReadTimeout)" in body["error"]["message"]

    shop = tmp_path / "status"
    shop.mkdir()
    from account_home import save_account

    save_account("sg_statuskey", shop)
    out = Buf()
    code = run_status(StatusOptions(api_url="http://127.0.0.1:9", json_mode=True, cwd=shop), transport=_Boom(connect), stdout=out, stderr=Buf())
    body = json.loads(out.text())
    assert code == 1 and body["error"]["code"] == "network"
    assert body["error"]["message"] == network_message("http://127.0.0.1:9", connect)
    human = Buf(tty=True)
    code = run_status(
        StatusOptions(api_url="http://127.0.0.1:9", json_mode=False, cwd=shop),
        transport=_Boom(timeout),
        stdout=human,
        stderr=Buf(),
        stdin=Buf(),
    )
    assert code == 1
    assert "took too long to answer (ReadTimeout)" in human.text()
    assert "Traceback" not in human.text()

    (tmp_path / "try").mkdir()
    tried = Buf()
    code = run_try(
        TryOptions(api_url="http://127.0.0.1:9", lightning_address="merchant@pay.example", json_mode=True, cwd=tmp_path / "try"),
        transport=_Boom(timeout),
        stdout=tried,
        stderr=Buf(),
        stdin=Buf(),
    )
    body = json.loads(tried.text())
    assert code == 1 and body["error"]["code"] in {"failed", "network"}
    assert "took too long to answer (ReadTimeout)" in body["error"]["message"]

    from satsgate.referral import ReferralOptions, run_referral

    root = _folder(tmp_path, name="referral")
    code, body, _text = referral_run(root, _Boom(connect))
    assert code == 1 and body["error"] == {"code": "network", "message": "ConnectError", "fix": "uvx satsgate referral"}
    assert body["detail"] == "ConnectError"
    human_out = Buf(tty=True)
    code = run_referral(
        ReferralOptions(api_url="http://127.0.0.1:9", json_mode=False, cwd=root),
        transport=_Boom(connect),
        stdout=human_out,
        stderr=Buf(),
        stdin=Buf(),
    )
    assert code == 1
    assert network_message("http://127.0.0.1:9", connect) in human_out.text()
    assert "Traceback" not in human_out.text()


_UNEXPECTED = (
    "Unexpected error (PermissionError). Run the same command again; if it keeps failing, "
    "see https://github.com/Mike-io-hash/satsgate/issues"
)


def _no_internet(message: str) -> None:
    assert message == _UNEXPECTED
    lowered = message.lower()
    assert "internet" not in lowered
    assert "did not answer" not in lowered
    assert "network" not in lowered


def test_init_non_network_error_does_not_blame_the_connection(tmp_path: Path) -> None:
    from satsgate.init import InitOptions, run_init

    root = tmp_path / "init"
    root.mkdir()
    out = Buf()
    code = run_init(
        InitOptions(api_url="http://127.0.0.1:9", lightning_address="merchant@pay.example", json_mode=True, cwd=root, framework="none", new_account=True),
        transport=_Boom(PermissionError("denied")),
        stdout=out,
        stderr=Buf(),
        stdin=Buf(),
    )
    body = json.loads(out.text())
    assert code == 1 and body["exit_code"] == 1 and body["error"]["code"] == "network"
    _no_internet(body["error"]["message"])


def test_try_non_network_error_does_not_blame_the_connection(tmp_path: Path) -> None:
    from satsgate.trial import TryOptions, run_try

    root = tmp_path / "try"
    root.mkdir()
    out = Buf()
    code = run_try(
        TryOptions(api_url="http://127.0.0.1:9", lightning_address="merchant@pay.example", json_mode=True, cwd=root),
        transport=_Boom(PermissionError("denied")),
        stdout=out,
        stderr=Buf(),
        stdin=Buf(),
    )
    body = json.loads(out.text())
    assert code == 1 and body["exit_code"] == 1 and body["error"]["code"] == "network"
    _no_internet(body["error"]["message"])


def test_topup_non_network_error_does_not_blame_the_connection(tmp_path: Path) -> None:
    from satsgate.topup import TopupOptions, run_topup

    root = tmp_path / "topup"
    from account_home import save_account

    save_account("sg_topupkey", root)
    out = Buf()
    code = run_topup(
        TopupOptions(api_url="http://127.0.0.1:9", sats="1000", json_mode=True, cwd=root),
        transport=_Boom(PermissionError("denied")),
        stdout=out,
        stderr=Buf(),
        stdin=Buf(),
    )
    body = json.loads(out.text())
    assert code == 1 and body["exit_code"] == 1 and body["error"]["code"] == "failed"
    _no_internet(body["error"]["message"])


def test_status_non_network_error_does_not_blame_the_connection(tmp_path: Path) -> None:
    from satsgate.status import StatusOptions, run_status

    root = tmp_path / "status"
    from account_home import save_account

    save_account("sg_statuskey", root)
    out = Buf()
    code = run_status(
        StatusOptions(api_url="http://127.0.0.1:9", json_mode=True, cwd=root),
        transport=_Boom(PermissionError("denied")),
        stdout=out,
        stderr=Buf(),
        stdin=Buf(),
    )
    body = json.loads(out.text())
    assert code == 1 and body["exit_code"] == 1 and body["error"]["code"] == "network"
    _no_internet(body["error"]["message"])


def test_help_wrapped_description_stays_in_its_column() -> None:
    from satsgate.helpcmd import rich_rows

    ui = Ui(color=True, unicode=True, width=60)
    visible = strip_ansi("\n".join(rich_rows(ui))).splitlines()
    assert visible and all(len(line) <= 80 for line in visible)
    bodies = [line[2:-2] for line in visible if line.startswith("│") and line.endswith("│")]

    def indent(body: str) -> int:
        return len(body) - len(body.lstrip(" "))

    first = next(body for body in bodies if body.lstrip().startswith("Check balance"))
    follow = next(body for body in bodies if body.lstrip().startswith("Address, terms"))
    assert indent(first) == indent(follow) == 4
    assert not follow.lstrip().startswith("Check balance")


def test_paid_topup_balance_matches_and_gitignore_is_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_topup import _account, _lud21, _run

    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        _account(core, root)
        _lud21(core, monkeypatch, lambda: True)
        code, body, _text, _err = _run(core, root, sats="1000", wait=True)
        assert code == 0 and body["status"] == "paid"
        assert body["balance"]["balance_sats"] == body["paid"]["balance_sats"]
        assert body["balance"]["balance_msat"] == body["paid"]["balance_msat"]

        fresh = tmp_path / "fresh"
        fresh.mkdir()
        opened = core.http.post("/v1/accounts", json={})
        assert opened.status_code == 201, opened.text
        key = opened.json()["api_key"]
        key_file = fresh / "key.env"
        key_file.write_text(f"SATSGATE_ACCOUNT_KEY={key}\n", encoding="utf-8")
        assert not (fresh / ".satsgate").exists()
        code, body, text, err = _run(core, fresh, account_env=str(key_file), sats="1000", no_wait=True)
        assert code == 0, text + err
        pending = Path.home() / ".satsgate" / "topup.json"
        assert pending.is_file()
    finally:
        core.close()


def test_status_refuses_a_symlinked_account_file(tmp_path: Path) -> None:
    from satsgate.status import StatusOptions, run_status

    root = tmp_path / "shop"
    root.mkdir()
    folder = Path.home() / ".satsgate"
    folder.mkdir(parents=True, exist_ok=True)
    target = root / "real.env"
    target.write_text("SATSGATE_ACCOUNT_KEY=sg_not_the_real_key\n", encoding="utf-8")
    (folder / "account.env").symlink_to(target)
    out, err = Buf(), Buf()
    code = run_status(
        StatusOptions(api_url="http://127.0.0.1:9", json_mode=True, cwd=root),
        stdout=out,
        stderr=err,
        stdin=Buf(),
    )
    body = json.loads(out.text())
    assert code == 3
    assert body["status"] == "symlink_refused"
    assert body["error"]["code"] == "symlink_refused"
    assert body["error"]["message"] == "account.env is a symlink."
    assert "Traceback" not in out.text() + err.text()
    human = Buf(tty=True)
    code = run_status(
        StatusOptions(api_url="http://127.0.0.1:9", json_mode=False, cwd=root),
        stdout=human,
        stderr=Buf(),
        stdin=Buf(),
    )
    assert code == 3
    assert "account.env is a symlink." in human.text()
    assert "Traceback" not in human.text()


@pytest.mark.skipif(sys.platform == "win32", reason="pty.openpty is POSIX")
def test_qr_block_has_no_ansi_on_a_pty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate.qr import invoice_blocks
    from satsgate.trial import TryOptions, run_try

    _enable_color(monkeypatch)
    core = Core(tmp_path / "core", terms_env=_TERMS)
    try:
        work = tmp_path / "try"
        work.mkdir()

        held: dict[str, int] = {}

        def write(stdout) -> None:
            held["code"] = run_try(
                TryOptions(
                    api_url="http://127.0.0.1:9",
                    lightning_address="merchant@pay.example",
                    json_mode=False,
                    cwd=work,
                    accept_terms=True,
                    no_qr=False,
                    timeout=0,
                ),
                transport=Bound(core.transport),
                stdin=Scripted(["n\n"], tty=True),
                stdout=stdout,
                stderr=Buf(),
            )

        rendered = _pty_text(write)
        assert isinstance(held.get("code"), int)
    finally:
        core.close()
    blocks = {"▀", "▄", "█"}
    qr_lines = [line for line in rendered.splitlines() if blocks.intersection(line)]
    assert qr_lines, rendered[-400:]
    assert all("\x1b[" not in line for line in qr_lines)
    assert invoice_blocks("lnbc1") is not None


def test_docs_name_the_current_versions_and_drop_env_file() -> None:
    anywhere = (ROOT / "docs" / "deploy-anywhere.md").read_text(encoding="utf-8")
    assert "ghcr.io/mike-io-hash/satsgate-proxy:0.22.4" in anywhere
    assert "ghcr.io/mike-io-hash/satsgate-proxy:0.21.0" not in anywhere
    assert '"version":"0.22.4"' in anywhere
    api = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")
    assert "satsgate-gate` (version 0.15.9" in api
    assert "satsgate-mcp is 0.15.2" in api
    assert "satsgate-mcp` (version 0.15.2" in api
    assert "The MCP package is 0.15.2." in api
    quick = (ROOT / "CUSTOMER_QUICKSTART.md").read_text(encoding="utf-8")
    assert "satsgate-mcp`](https://github.com/Mike-io-hash/satsgate/blob/main/mcp/README.md) (version 0.15.2)" in quick
    svg = (ROOT / "docs" / "diagrams" / "cli.svg").read_text(encoding="utf-8")
    readme = (ROOT / "cli" / "README.md").read_text(encoding="utf-8")
    assert "--env-file .env satsgate-proxy" not in svg
    assert "--env-file .env satsgate-proxy" not in readme
    assert "uvx satsgate-proxy --config satsgate-proxy.yaml" in svg
    assert "uvx satsgate-proxy --config satsgate-proxy.yaml" in readme
    assert "satsgate help --json" in (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "satsgate help --json" in (ROOT / "llms.txt").read_text(encoding="utf-8")
    assert "`status`, `topup`, `referral`" in (ROOT / "llms.txt").read_text(encoding="utf-8")
    assert (ROOT / "README.md").read_text(encoding="utf-8").count("\n") < 266
