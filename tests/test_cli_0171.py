"""CLI 0.17.1, proxy 0.21.4, core 0.22.1, connect page 0.18.5.

Color screens, invocation prefixes, human dates, the proxy listen command, and a
re-run of init in a folder that is already set up.
"""

from __future__ import annotations

import io
import json
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from init_harness import API, Bound, Scripted, invoke, options
from satsgate import __version__, guide, invocation
from satsgate.helpcmd import menu_rows, run_help, run_menu
from satsgate.init import InitOptions, _literal_route_path, _proxy_route_rows, run_init
from satsgate.status import StatusOptions, _human_lines, _render_status, run_status
from satsgate.ui import Ui, strip_ansi
from test_init_proxy import _close, _core

ROOT = Path(__file__).resolve().parents[1]
_BARE = re.compile(
    r"(?<![\w./@-])(?<!-m )(?<!uvx )satsgate(?:-proxy)? (?:"
    r"init|try|topup|status|price|referral|help|update|email|site|menu)\b"
)


class _TTY(io.StringIO):
    def __init__(self, text: str = "") -> None:
        super().__init__(text)

    def isatty(self) -> bool:
        return True


def _color(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "satsgate.ui.Ui.for_streams",
        lambda *args, **kwargs: Ui(color=True, unicode=True, width=80),
    )


def _styled(style: str):
    invocation.set_style(style)


class _Health(httpx.BaseTransport):
    def __init__(self, *, price: int = 10, refuse: bool = False) -> None:
        self.price = price
        self.refuse = refuse

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self.refuse:
            raise httpx.ConnectError("proxy stopped", request=request)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"ok": True, "component": "satsgate-proxy"})
        return httpx.Response(402, json={"amount_sats": self.price})


class _WithHealth(Bound):
    def __init__(self, sdk: httpx.BaseTransport, health: httpx.BaseTransport) -> None:
        super().__init__(sdk)
        self.health = health


def _human_init(work: Path, transport: httpx.BaseTransport, health: _Health, **overrides: object) -> tuple[int, str]:
    stdout = _TTY()
    stderr = _TTY()
    code = run_init(
        options(work, json_mode=False, lightning_address=None, **overrides),  # type: ignore[arg-type]
        transport=_WithHealth(transport, health),
        stdin=_TTY("\n"),
        stdout=stdout,
        stderr=stderr,
    )
    return code, stdout.getvalue() + stderr.getvalue()


def _json_init(work: Path, transport: httpx.BaseTransport, health: _Health, **overrides: object):
    stdout = io.StringIO()
    stderr = io.StringIO()
    code = run_init(
        options(work, **overrides),  # type: ignore[arg-type]
        transport=_WithHealth(transport, health),
        stdin=io.StringIO(),
        stdout=stdout,
        stderr=stderr,
    )
    text = stdout.getvalue()
    body = json.loads(text) if text.strip().startswith("{") else None
    return code, body, text + stderr.getvalue()


# --- versions --------------------------------------------------------------


def test_dependency_floors_are_not_behind_the_tree() -> None:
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

    assert floor("satsgate-sdk") >= version(sdk)
    assert floor("satsgate-proxy") >= version(proxy)
    assert cli["project"]["version"] == __version__ == "0.17.1"
    assert proxy == "0.21.4"
    connect = json.loads((ROOT / "web" / "connect" / "package.json").read_text(encoding="utf-8"))
    assert connect["version"] == "0.18.5"
    core = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
    assert 'APP_VERSION = "0.22.1"' in core


# --- menu ------------------------------------------------------------------


def test_plain_menu_bytes_match_the_numbered_list() -> None:
    invocation.set_style("module")
    try:
        stdout = _TTY()
        stderr = _TTY()
        assert run_menu(stdin=_TTY("q\n"), stdout=stdout, stderr=stderr) == 0
        prefix = invocation.cli()
        expected = [f"Satsgate CLI {__version__}", ""]
        for index, (name, summary) in enumerate(menu_rows(), start=1):
            expected.append(f"  {index}) {prefix} {name}")
            expected.append(f"      {summary}")
        expected.append("")
        assert stdout.getvalue() == "\n".join(expected) + "\n"
        assert stderr.getvalue() == "Choose an option (number or name, Enter to exit): "
        assert "\x1b[" not in stdout.getvalue()
        nope = _TTY()
        err = _TTY()
        assert run_menu(stdin=_TTY("nope\n\n"), stdout=nope, stderr=err) == 0
        assert "That is not a menu option. Type a number or a command name.\n" in nope.getvalue()
        assert "\x1b[" not in nope.getvalue()
    finally:
        invocation.set_style(None)


def test_color_menu_uses_the_help_cards(monkeypatch: pytest.MonkeyPatch) -> None:
    _color(monkeypatch)
    invocation.set_style("module")
    try:
        stdout = _TTY()
        stderr = _TTY()
        assert run_menu(stdin=_TTY("nope\n\n"), stdout=stdout, stderr=stderr) == 0
        rendered = stdout.getvalue()
        visible = strip_ansi(rendered)
        assert "\x1b[" in rendered
        assert "╭" in visible and "╰" in visible
        assert "Satsgate CLI 0.17.1" in visible
        assert "Manage your paywall" in visible
        assert "Set up or extend" in visible
        assert "More" in visible
        assert "1) python -m satsgate status" in visible
        assert "\x1b[1;36m" in rendered  # cyan number and command
        assert "! That is not a menu option. Type a number or a command name." in visible
        assert "Choose an option (number or name, Enter to exit): " in stderr.getvalue()
    finally:
        invocation.set_style(None)


# --- status ----------------------------------------------------------------


def _status_body(**overrides: object) -> dict:
    body: dict = {
        "schema_version": 1,
        "ok": True,
        "status": "ok",
        "exit_code": 0,
        "api_url": API,
        "account": {"key_preview": "sg_abcd…wxyz", "fingerprint": "abc123", "suspended": False},
        "payee_lightning_address": "merchant@pay.example",
        "lud21": {"supported": True, "checked_at": "2026-12-15T17:28:31Z", "source": "cache"},
        "quota": {"free_unlocks_left": 500, "resets_at": "2027-01-01T00:00:00Z"},
        "balance_sats": 0,
        "balance_msat": 0,
        "balance_advice": None,
        "low_balance": False,
        "mode": "proxy",
        "kind": "api",
        "prices": None,
        "usage_24h": None,
        "usdc": {"payee_verified": False, "payee_flagged": False, "routes": []},
        "proxy": {"listen": "127.0.0.1:8080", "running": True},
        "routes": [{"name": "weather", "path": "/weather", "usdc": False, "kind": "api", "price_sats": 10}],
        "free_paths": [],
        "sites": {"count": 0, "live": 0, "items": []},
        "terms": {"version": "2026-12-05", "accepted": True, "can_charge": True, "grace_until": None},
        "address_options": None,
        "next_steps": [],
        "action_required": [],
        "warnings": [],
        "error": None,
        "_config": "satsgate-proxy.yaml",
    }
    body.update(overrides)
    return body


def _flat(text: str) -> str:
    visible = strip_ansi(text)
    for mark in ("│", "╭", "╮", "╰", "╯", "─", "✓", "✗"):
        visible = visible.replace(mark, " ")
    return " ".join(visible.split())


def _paint_status(monkeypatch: pytest.MonkeyPatch, body: dict, style: str) -> str:
    _color(monkeypatch)
    invocation.set_style(style)
    monkeypatch.setattr("satsgate.status._collect", lambda *args, **kwargs: body)
    stdout = _TTY()
    run_status(StatusOptions(json_mode=False, api_url=API), stdin=_TTY(), stdout=stdout, stderr=_TTY())
    return stdout.getvalue()


def test_status_color_commands_use_the_invocation_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    guide_step = guide.guide_step("init", replace=True)
    states = [
        _status_body(
            ok=False,
            status="usage",
            exit_code=2,
            error={"code": "missing_account", "message": "No account in .satsgate/. Run satsgate try or satsgate init here."},
            account=None,
        ),
        _status_body(
            lud21={"supported": False, "checked_at": "2026-12-15T17:28:31Z", "source": "cache"},
            warnings=["lud21_not_supported"],
            next_steps=[guide_step],
            address_options=guide.address_options(),
        ),
        _status_body(
            lud21={"supported": None, "checked_at": None, "source": None},
            next_steps=["Run satsgate status --check-address to check the Lightning Address now."],
        ),
        _status_body(
            terms={
                "version": "2026-12-05",
                "accepted": False,
                "can_charge": False,
                "grace_until": None,
                "referral_needs_terms": True,
            },
            warnings=["terms_not_accepted"],
            next_steps=["Run satsgate status --accept-terms"],
        ),
        _status_body(
            mode="gate",
            proxy=None,
            routes=None,
            gate={"site": "shop", "routes": 1, "live": False, "secret_in_env": True, "secret_matches": False},
            sites={"count": 1, "live": 0, "items": [{"slug": "shop", "live": False, "gate_url": "https://gate.example", "why_not_live": []}]},
            next_steps=[
                "SATSGATE_ORIGIN_SECRET in .env is not this site's secret. Run satsgate init --mode gate --rotate-secret, "
                "then give your server the new value."
            ],
        ),
    ]
    try:
        for style, prefix in (("module", "python -m satsgate"), ("uvx", "uvx satsgate")):
            for body in states:
                rendered = _paint_status(monkeypatch, body, style)
                visible = strip_ansi(rendered)
                assert "\x1b[" in rendered
                assert _BARE.search(visible) is None, visible
                assert prefix in visible
    finally:
        invocation.set_style(None)


def test_usage_line_uses_the_invocation_prefix(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("satsgate.invocation.detect", lambda: "module")
    from satsgate.__main__ import build_parser, main

    invocation.set_style(None)
    try:
        parser = build_parser(["topup", "--help"])
        assert parser.prog == "satsgate"
        with pytest.raises(SystemExit) as raised:
            main(["--help"])
        assert raised.value.code == 0
        assert "usage: python -m satsgate" in capsys.readouterr().out
        with pytest.raises(SystemExit) as bogus:
            main(["init", "--bogus"])
        assert bogus.value.code == 2
        assert "usage: python -m satsgate" in capsys.readouterr().err
    finally:
        invocation.set_style(None)


def test_lud21_proxy_dates_terms_and_glyphs(monkeypatch: pytest.MonkeyPatch) -> None:
    _color(monkeypatch)
    invocation.set_style("module")
    try:
        lud21 = _status_body(
            lud21={"supported": False, "checked_at": "2026-12-15T17:28:31Z", "source": "cache"},
            warnings=["lud21_not_supported"],
            next_steps=[guide.guide_step("init", replace=True)],
        )
        visible = strip_ansi(_paint_status(monkeypatch, lud21, "module"))
        flat = " ".join(visible.split())
        assert "LUD-21: not supported by your Lightning Address" in flat
        assert "checked 2026-12-15" not in flat
        problem = flat.index("! Your Lightning Address does not support automatic payment checks (LUD-21).")
        fix = flat.index("To fix it: get a Lightning Address that supports LUD-21, then run:")
        providers = flat.index("Providers that supported it on 2026-11-27:")
        assert problem < fix < providers
        assert "Agents can still pay with a preimage." not in flat
        assert "Get a Lightning Address that advertises LUD-21 verify" not in flat
        assert "Buyers can still pay, but agents must send the payment proof (preimage) by hand." in flat
        assert flat.count("does not support automatic payment checks") == 1

        checked = _status_body()
        checked_text = _flat(_paint_status(monkeypatch, checked, "module"))
        assert "LUD-21: advertises LUD-21 verify (checked on 15 Dec 2026)" in checked_text

        grace = _status_body(
            terms={"version": "2026-12-10", "accepted": False, "can_charge": True, "grace_until": "2026-12-31"}
        )
        grace_text = _flat(_paint_status(monkeypatch, grace, "module"))
        assert "Charging continues through 31 Dec 2026 (UTC)." in grace_text
        assert "2026-12-31 UTC" not in grace_text

        referral = _status_body(
            terms={
                "version": "2026-12-05",
                "accepted": True,
                "can_charge": True,
                "grace_until": None,
                "referral_needs_terms": True,
            }
        )
        monkeypatch.setattr("satsgate.status._collect", lambda *args, **kwargs: {**referral, "_referral_block": True})
        stdout = _TTY()
        run_status(StatusOptions(json_mode=False, api_url=API), stdin=_TTY(), stdout=stdout, stderr=_TTY())
        referred = _flat(stdout.getvalue())
        assert "Terms: accepted (version 2026-12-05)" in referred
        assert "Referral credit needs the newer terms. Accept them: python -m satsgate status --accept-terms" in referred
        assert "accept the current terms" not in referred

        unchecked = _status_body(
            lud21={"supported": None, "checked_at": None, "source": None},
            next_steps=["Run satsgate status --check-address to check the Lightning Address now."],
        )
        unchecked_text = _flat(_paint_status(monkeypatch, unchecked, "module"))
        assert "Status: OK. Lightning Address not checked yet." in unchecked_text

        down = _status_body(
            proxy={"listen": "127.0.0.1:8080", "running": False},
            next_steps=["The proxy is not answering. Start it: python -m satsgate_proxy --config satsgate-proxy.yaml"],
        )
        down_text = _flat(_paint_status(monkeypatch, down, "module"))
        assert down_text.count("The proxy is not answering") == 0
        assert down_text.count("The proxy is not running") == 1
        assert "! Status: not charging. The proxy is not running. Start it: python -m satsgate_proxy --config satsgate-proxy.yaml" in down_text
        assert "! !" not in down_text

        warned = _render_status(
            Ui(color=True, unicode=True, width=80),
            _status_body(warnings=["balance_low"], proxy={"listen": "127.0.0.1:8080", "running": False}, exit_code=0),
        )
        assert "! !" not in strip_ansi("\n".join(warned))
        assert "✓ ✓" not in strip_ansi("\n".join(warned))
        assert "✓ !" not in strip_ansi("\n".join(warned))
    finally:
        invocation.set_style(None)


def test_human_dates_and_json_keep_iso() -> None:
    from satsgate.terms import grace_sentence, human_day

    assert human_day("2026-12-15T17:28:31Z") == "15 Dec 2026"
    assert human_day("not-a-date") is None
    assert grace_sentence("2026-12-31") == "Charging continues through 31 Dec 2026 (UTC)."
    body = _status_body(
        lud21={"supported": True, "checked_at": "2026-12-15T17:28:31Z", "source": "cache"},
        terms={"version": "2026-12-10", "accepted": False, "can_charge": True, "grace_until": "2026-12-31"},
    )
    assert body["lud21"]["checked_at"] == "2026-12-15T17:28:31Z"
    assert body["terms"]["grace_until"] == "2026-12-31"
    lines = _human_lines(body)
    assert any("31 Dec 2026 (UTC)" in line for line in lines)
    assert any("checked on 15 Dec 2026" in line for line in lines)


# --- proxy listen ----------------------------------------------------------


def test_proxy_port_command_follows_how_it_was_started() -> None:
    from satsgate_proxy.__main__ import alternate_listen_command, proxy_program

    module = ["python", "-m", "satsgate_proxy"]
    assert proxy_program(orig_argv=module, which=lambda _name: None) == "python -m satsgate_proxy"
    assert (
        alternate_listen_command(
            "127.0.0.1:8081",
            ["--config", "satsgate-proxy.yaml"],
            orig_argv=module,
            which=lambda _name: None,
        )
        == "python -m satsgate_proxy --config satsgate-proxy.yaml --listen 127.0.0.1:8081"
    )
    assert (
        alternate_listen_command(
            "127.0.0.1:8082",
            ["--listen", "127.0.0.1:8080", "--config", "satsgate-proxy.yaml"],
            orig_argv=module,
            which=lambda _name: None,
        )
        == "python -m satsgate_proxy --listen 127.0.0.1:8082 --config satsgate-proxy.yaml"
    )
    assert (
        alternate_listen_command("[::1]:8082", ["--listen", "[::1]:8081"], orig_argv=module, which=lambda _name: None)
        == "python -m satsgate_proxy --listen [::1]:8082"
    )
    assert (
        alternate_listen_command(
            "127.0.0.1:8081",
            [],
            argv0="satsgate-proxy",
            orig_argv=["uvx", "satsgate-proxy"],
            prefix="/home/user/.cache/uv/archive-v0/abc",
            environ={},
            which=lambda _name: None,
        )
        == "uvx satsgate-proxy --listen 127.0.0.1:8081"
    )
    assert (
        alternate_listen_command(
            "127.0.0.1:8081",
            ["--config", "mine.yaml"],
            orig_argv=["satsgate-proxy"],
            prefix="/usr",
            environ={},
            which=lambda name: "/usr/bin/satsgate-proxy" if name == "satsgate-proxy" else None,
        )
        == "satsgate-proxy --config mine.yaml --listen 127.0.0.1:8081"
    )
    # Config from the environment is not invented on the command line.
    assert "--config" not in alternate_listen_command("127.0.0.1:8081", [], orig_argv=module, which=lambda _name: None)


# --- json key order --------------------------------------------------------


def test_email_site_referral_json_keys(tmp_path: Path) -> None:
    from satsgate.emailcmd import EmailOptions, run_email
    from satsgate.referral import ReferralOptions, run_referral
    from satsgate.sitecmd import SiteOptions, run_site

    folder = tmp_path / ".satsgate"
    folder.mkdir()
    (folder / "account.env").write_text("SATSGATE_ACCOUNT_KEY=sg_test_account_key_value\n", encoding="utf-8")

    def email(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "alert_email": "o***@old.example",
                "alert_email_pending": "s***@new.example",
                "alert_email_status": "pending",
                "email": "merchant@pay.example",
            },
        )

    stdout = io.StringIO()
    assert (
        run_email(
            EmailOptions(address="merchant@pay.example", json_mode=True, cwd=tmp_path, api_url="https://api.test"),
            transport=httpx.MockTransport(email),
            stdout=stdout,
            stderr=io.StringIO(),
        )
        == 0
    )
    body = json.loads(stdout.getvalue())
    assert list(body)[-3:] == ["menu_command", "confirmed", "next_step"]
    assert body["confirmed"] is False
    assert body["next_step"] == "Open the confirmation link sent to merchant@pay.example within 24 hours."
    assert body["status"] == "pending_confirmation"
    human = _TTY()
    assert (
        run_email(
            EmailOptions(address="merchant@pay.example", cwd=tmp_path, api_url="https://api.test"),
            transport=httpx.MockTransport(email),
            stdin=_TTY(),
            stdout=human,
            stderr=_TTY(),
        )
        == 0
    )
    text = human.getvalue()
    assert "terms deadlines" not in text
    assert "webhook problems" in text
    assert "Your current alert email keeps receiving alerts until the new one is confirmed." in text
    assert text.index("Your current alert email") < text.index("Waiting for confirmation.")
    assert "Ready." not in text

    def sites(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "sites": []})

    listed = io.StringIO()
    assert (
        run_site(
            SiteOptions(json_mode=True, cwd=tmp_path, api_url="https://api.test"),
            transport=httpx.MockTransport(sites),
            stdout=listed,
            stderr=io.StringIO(),
        )
        == 0
    )
    site_body = json.loads(listed.getvalue())
    assert list(site_body) == [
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
    assert site_body["next_steps"] == []
    shown = _TTY()
    assert (
        run_site(
            SiteOptions(cwd=tmp_path, api_url="https://api.test"),
            transport=httpx.MockTransport(sites),
            stdin=_TTY(),
            stdout=shown,
            stderr=_TTY(),
        )
        == 0
    )
    lines = [line for line in shown.getvalue().splitlines() if line.strip()]
    assert lines[0] == "No hosted gate sites on this account."
    assert lines[1].startswith("To set one up: ")
    assert lines[1].endswith("init --mode gate")

    core = {
        "ok": True,
        "link": "https://satsgate.org/?ref=abc",
        "code": "abc",
        "referred_total": 0,
        "counts": {},
        "terms_url": "https://satsgate.org/terms",
        "eligible_to_refer": False,
        "eligible_reason": "needs_terms",
    }

    def referral(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=core)

    referred = io.StringIO()
    assert (
        run_referral(
            ReferralOptions(json_mode=True, cwd=tmp_path, api_url="https://api.test"),
            transport=httpx.MockTransport(referral),
            stdout=referred,
            stderr=io.StringIO(),
        )
        == 0
    )
    referral_body = json.loads(referred.getvalue())
    assert list(referral_body) == [
        "schema_version",
        "exit_code",
        *core,
        "status",
        "error",
        "next_steps",
        "action_required",
        "warnings",
        "menu_command",
    ]
    assert referral_body["status"] == "shown"
    human_ref = _TTY()
    invocation.set_style(None)
    assert (
        run_referral(
            ReferralOptions(cwd=tmp_path, api_url="https://api.test"),
            transport=httpx.MockTransport(referral),
            stdin=_TTY(),
            stdout=human_ref,
            stderr=_TTY(),
        )
        == 0
    )
    assert "accept the newest terms" in human_ref.getvalue()
    assert "accept the current terms" not in human_ref.getvalue()


def test_status_json_key_order_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    body = _status_body()
    monkeypatch.setattr("satsgate.status._collect", lambda *args, **kwargs: dict(body))
    stdout = io.StringIO()
    assert run_status(StatusOptions(json_mode=True, api_url=API), stdin=io.StringIO(), stdout=stdout, stderr=io.StringIO()) == 0
    parsed = json.loads(stdout.getvalue())
    assert list(parsed) == [
        "schema_version",
        "ok",
        "status",
        "exit_code",
        "api_url",
        "account",
        "payee_lightning_address",
        "lud21",
        "quota",
        "balance_sats",
        "balance_msat",
        "balance_advice",
        "low_balance",
        "mode",
        "kind",
        "prices",
        "usage_24h",
        "usdc",
        "proxy",
        "routes",
        "free_paths",
        "sites",
        "terms",
        "address_options",
        "next_steps",
        "action_required",
        "warnings",
        "error",
        "menu_command",
    ]
    assert parsed["lud21"]["checked_at"] == "2026-12-15T17:28:31Z"


# --- route rows and init re-run --------------------------------------------


def test_route_rows_skip_wildcards_and_keep_mcp() -> None:
    class _Pattern:
        def __init__(self, pattern: str) -> None:
            self.pattern = pattern

    class _Mcp:
        literal_path = "/mcp"

    class _Route:
        def __init__(self, **kwargs: object) -> None:
            self.__dict__.update(kwargs)

    settings = SimpleNamespace(
        routes=[
            _Route(mcp=_Mcp(), pattern=_Pattern("^/mcp$"), price_sats=0),
            _Route(mcp=None, pattern=_Pattern("^/weather$"), price_sats=15),
            _Route(mcp=None, pattern=_Pattern("^/paid(?:/.*)?$"), price_sats=10),
            _Route(mcp=None, pattern=_Pattern("^/id/[0-9]+$"), price_sats=5),
        ]
    )
    rows = _proxy_route_rows(settings)  # type: ignore[arg-type]
    assert rows == [
        {"kind": "mcp", "path": "/mcp"},
        {"kind": "api", "path": "/weather", "price_sats": 15},
    ]


def test_literal_route_path_keeps_globs_and_skips_regex() -> None:
    from satsgate_proxy.match import compile_glob

    class _Route:
        def __init__(self, pattern: str) -> None:
            self.pattern = compile_glob(pattern) if pattern.startswith("/") else type("P", (), {"pattern": pattern})()
            self.mcp = None
            self.price_sats = 10

    def path_of(pattern: str) -> str | None:
        if pattern.startswith("/"):
            route = _Route(pattern)
        else:
            route = type("R", (), {"pattern": type("P", (), {"pattern": pattern})(), "mcp": None})()
        return _literal_route_path(route)

    assert path_of("/weather") == "/weather"
    assert path_of("/v1.0") == "/v1.0"
    assert path_of("/a+b") == "/a+b"
    assert path_of("/foo(bar)") == "/foo(bar)"
    assert path_of("/a|b") == "/a|b"
    assert path_of("/a{b}") == "/a{b}"
    assert path_of("/file\\d") == "/file\\d"
    assert path_of("/paid/**") is None
    assert path_of("/weather/*") is None
    assert path_of(r"^/v1/items/\d+$") is None
    assert path_of(r"^/v1/items/\w+$") is None
    assert path_of(r"^/v1/items/\s+$") is None
    assert path_of(r"^/v1/items/\D+$") is None
    assert path_of(r"^/v1/items/\W+$") is None
    assert path_of(r"^/v1/items/\S+$") is None
    assert path_of(r"^/v1/items/.+$") is None
    assert path_of(r"^/a|b$") is None
    assert path_of(r"^/a(b)$") is None
    assert path_of(r"^/a{2}$") is None


def test_init_rerun_in_a_configured_proxy_folder_finishes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, _out, _err = invoke(work, transport, path="/weather")
        assert code == 0, body

        code, text = _human_init(work, transport, _Health(price=10))
        assert code == 0, text
        assert "Ready." in text
        assert "Unexpected error" not in text
        assert "AttributeError" not in text
        assert "Check OK" in text

        code, text = _human_init(work, transport, _Health(refuse=True))
        assert code == 0, text
        assert "Ready." in text
        assert "Unexpected error" not in text

        code, again, raw = _json_init(work, transport, _Health(price=10), path="/weather")
        assert code == 0, raw
        assert again is not None and again.get("status") != "failed"
        assert "Unexpected error" not in raw

        fresh = tmp_path / "fresh"
        fresh.mkdir()
        code, first, raw = _json_init(fresh, transport, _Health(price=10), path="/weather")
        assert code == 0, raw
        assert first is not None and first.get("status") != "failed"
        assert "Unexpected error" not in raw

        code, text = _human_init(work, transport, _Health(price=21))
        assert code == 0, text
        assert "Ready." in text
        assert "The running proxy still charges 21 sats for /weather; the file says 10." in text
        code, mismatched, raw = _json_init(work, transport, _Health(price=21), path="/weather")
        assert code == 0, raw
        assert "restart_to_apply" in (mismatched or {}).get("warnings", [])

        from satsgate.helpcmd import _dispatch

        health = _Health(price=10)
        real_init = run_init

        def injected(opts: InitOptions, **kwargs: object) -> int:
            opts.cwd = work
            opts.api_url = API
            kwargs["transport"] = _WithHealth(transport, health)
            return real_init(opts, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr("satsgate.init.run_init", injected)
        stdout = _TTY()
        stderr = _TTY()
        code = _dispatch("init", stdin=_TTY("\n"), stdout=stdout, stderr=stderr)
        menu_text = stdout.getvalue() + stderr.getvalue()
        assert code == 0, menu_text
        assert "Ready." in menu_text
        assert "Unexpected error" not in menu_text
    finally:
        _close(http)


# --- visual identity guard -------------------------------------------------


def _screen(monkeypatch: pytest.MonkeyPatch, name: str, fn) -> str:
    _color(monkeypatch)
    invocation.set_style("module")
    try:
        return fn()
    finally:
        invocation.set_style(None)


def test_human_screens_use_the_visual_identity(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A color terminal draws a card or ANSI on every human screen.

    Exempt (a single sentence with no label and no command, so there is nothing to color):
    none of the screens below. `site` with no sites now includes the setup command, which is cyan.
    """
    screens: dict[str, str] = {}

    def menu() -> str:
        stdout = _TTY()
        run_menu(stdin=_TTY("\n"), stdout=stdout, stderr=_TTY())
        return stdout.getvalue()

    def help_screen() -> str:
        stdout = _TTY()
        run_help(stdout=stdout, stderr=_TTY())
        return stdout.getvalue()

    screens["menu"] = _screen(monkeypatch, "menu", menu)
    screens["help"] = _screen(monkeypatch, "help", help_screen)

    def status_screen() -> str:
        stdout = _TTY()
        run_status(StatusOptions(json_mode=False, cwd=tmp_path, api_url=API), stdin=_TTY(), stdout=stdout, stderr=_TTY())
        return stdout.getvalue()

    def topup_screen() -> str:
        from satsgate.topup import TopupOptions, run_topup

        stdout = _TTY()
        run_topup(TopupOptions(cwd=tmp_path, api_url=API), stdin=_TTY(), stdout=stdout, stderr=_TTY())
        return stdout.getvalue()

    def price_screen() -> str:
        from satsgate.price import PriceOptions, run_price

        stdout = _TTY()
        run_price(PriceOptions(cwd=tmp_path), stdin=_TTY(), stdout=stdout, stderr=_TTY())
        return stdout.getvalue()

    def referral_screen() -> str:
        from satsgate.referral import ReferralOptions, run_referral

        stdout = _TTY()
        run_referral(ReferralOptions(cwd=tmp_path, api_url=API), stdin=_TTY(), stdout=stdout, stderr=_TTY())
        return stdout.getvalue()

    def email_screen() -> str:
        from satsgate.emailcmd import EmailOptions, run_email

        stdout = _TTY()
        run_email(EmailOptions(cwd=tmp_path, api_url=API), stdin=_TTY("\n"), stdout=stdout, stderr=_TTY())
        return stdout.getvalue()

    def site_screen() -> str:
        from satsgate.sitecmd import SiteOptions, run_site

        folder = tmp_path / "site"
        folder.mkdir()
        (folder / ".satsgate").mkdir()
        (folder / ".satsgate" / "account.env").write_text("SATSGATE_ACCOUNT_KEY=sg_test_account_key_value\n", encoding="utf-8")

        def empty(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"ok": True, "sites": []})

        stdout = _TTY()
        run_site(
            SiteOptions(cwd=folder, api_url="https://api.test"),
            transport=httpx.MockTransport(empty),
            stdin=_TTY(),
            stdout=stdout,
            stderr=_TTY(),
        )
        return stdout.getvalue()

    def update_screen() -> str:
        from satsgate.update import run as run_update

        stdout = _TTY()
        run_update(
            SimpleNamespace(check=True, dry_run=True, yes=True, json=False, no_files=True, finish=False, stamp=None),
            stdin=_TTY(),
            stdout=stdout,
            stderr=_TTY(),
            root=tmp_path,
            fetch=lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("offline")),
            versions={"satsgate": "0.17.1", "satsgate-sdk": "0.11.3", "satsgate-proxy": "0.21.4"},
        )
        return stdout.getvalue()

    screens["status"] = _screen(monkeypatch, "status", status_screen)
    screens["topup"] = _screen(monkeypatch, "topup", topup_screen)
    screens["price"] = _screen(monkeypatch, "price", price_screen)
    screens["referral"] = _screen(monkeypatch, "referral", referral_screen)
    screens["email"] = _screen(monkeypatch, "email", email_screen)
    screens["site"] = _screen(monkeypatch, "site", site_screen)
    screens["update"] = _screen(monkeypatch, "update", update_screen)

    _module, http, transport = _core(tmp_path / "core")
    try:
        def one(folder: str, **overrides: object) -> str:
            work = tmp_path / folder
            work.mkdir()
            stdout = _TTY()
            stderr = _TTY()
            run_init(
                options(work, json_mode=False, **overrides),  # type: ignore[arg-type]
                transport=Bound(transport),
                stdin=Scripted(["\n", "n\n", "\n", "n\n"], tty=True),
                stdout=stdout,
                stderr=stderr,
            )
            return stdout.getvalue() + stderr.getvalue()

        screens["init-proxy"] = _screen(monkeypatch, "init-proxy", lambda: one("proxy", path="/weather", usdc="off"))
        screens["init-protect"] = _screen(
            monkeypatch, "init-protect", lambda: one("protect", mode="protect", prices=[("/weather", 15)], usdc="off")
        )
        screens["init-sdk"] = _screen(
            monkeypatch, "init-sdk", lambda: one("sdk", mode="sdk", prices=[("/weather", 15)], usdc="off")
        )
        screens["init-gate"] = _screen(
            monkeypatch,
            "init-gate",
            lambda: one(
                "gate",
                mode="gate",
                public_url="https://api.example.com",
                site="shop-api",
                usdc="off",
                kind="api",
                accept_terms=True,
            ),
        )

        def try_screen() -> str:
            from satsgate.trial import TryOptions, run_try

            stdout = _TTY()
            run_try(
                TryOptions(api_url=API, lightning_address="merchant@pay.example", json_mode=False, cwd=tmp_path / "try", no_qr=True),
                transport=Bound(transport),
                stdin=Scripted(["n\n"], tty=True),
                stdout=stdout,
                stderr=_TTY(),
            )
            return stdout.getvalue()

        (tmp_path / "try").mkdir()
        screens["try"] = _screen(monkeypatch, "try", try_screen)
    finally:
        _close(http)

    # Screens that print one undecorated sentence (no label, no command) would be listed here.
    # Every screen in this release has a card or a colored command, so the list is empty.
    allow: set[str] = set()
    plain = []
    doubled = []
    for name, rendered in screens.items():
        visible = strip_ansi(rendered)
        if name not in allow and "\x1b[" not in rendered and "╭" not in visible and "+" not in visible.splitlines()[:3]:
            plain.append(name)
        if "! !" in visible or "✓ ✓" in visible or "✓ !" in visible:
            doubled.append(name)
    assert plain == [], {name: strip_ansi(screens[name])[:400] for name in plain}
    assert doubled == [], {name: strip_ansi(screens[name]) for name in doubled}


def test_windows_path_note_is_in_both_install_docs() -> None:
    note = 'On Windows, pip may warn: "The script satsgate.exe is installed in ... which is not on PATH"'
    for rel in ("README.md", "CUSTOMER_QUICKSTART.md"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert note in text
        assert text.index("needs nothing on your `PATH`") < text.index(note)
