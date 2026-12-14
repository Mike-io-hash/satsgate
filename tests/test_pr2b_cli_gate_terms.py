"""PR 2B, pass 2: hosted gate (receipts read ./.env, texts, current terms for a new site), MCP closing, expiry, --ref."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from satsgate import files, gate, modes
from satsgate import init as setup


def test_about_minutes_hours_and_days() -> None:
    assert modes.about_minutes(1) == "about 1 minute"
    assert modes.about_minutes(15) == "about 15 minutes"
    assert modes.about_minutes(119) == "about 119 minutes"
    assert modes.about_minutes(120) == "about 2 hours"
    assert modes.about_minutes(60 * 23 + 59) == "about 23 hours"
    assert modes.about_minutes(60 * 24) == "about 1 day"
    assert modes.about_minutes(43199) == "about 30 days"
    assert modes.about_expiry(1_000_000 + 15 * 60, now=1_000_000) == "about 15 minutes"
    assert modes.about_expiry(1_000_000, now=1_000_000) == "about 1 minute"


def test_topup_uses_the_shared_expiry_text(monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate import topup

    monkeypatch.setattr(topup.time, "time", lambda: 1_000_000.0)
    monkeypatch.setattr(modes.time, "time", lambda: 1_000_000.0)
    assert topup._about_expiry(1_000_000 + 30 * 86400) == "about 30 days"
    assert topup._about_expiry(None) == "about 24 hours"


def test_mcp_closing_explains_both_ways() -> None:
    lines = modes.closing_lines("protect", "mcp", "x.")
    assert "Two ways to price MCP tools with protect():" in lines
    joined = "\n".join(lines)
    assert 'protect(mcp, prices="satsgate-prices.json")' in joined
    assert "@paid_tool(sats=25) under @mcp.tool(), then app = protect(mcp.streamable_http_app())" in joined
    assert "Two ways" not in "\n".join(modes.closing_lines("protect", "api", "x."))


@pytest.mark.parametrize("value", ["", "   "])
def test_blank_url_and_site_errors_have_a_subject(value: str) -> None:
    with pytest.raises(gate.GateError) as stop:
        gate.check_origin(value)
    assert stop.value.message.startswith("The public URL must be the https address")
    with pytest.raises(gate.GateError) as stop:
        gate.check_slug(value)
    assert stop.value.message.startswith("That cannot be a site name.")


def test_invalid_mode_choice_says_so() -> None:
    said: list[str] = []
    answers = iter(["7\n", "2\n"])
    console = SimpleNamespace(ask=lambda _p: next(answers), say=said.append)
    assert setup._ask_mode(console) == "protect"
    assert said == ["7 is not one of the options. Type 1, 2, 3 or 4, or press Enter for 1."]


def _receipts_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env_text: str | None, environ: dict[str, str]):
    monkeypatch.chdir(tmp_path)
    for name in (files.ORIGIN_SECRET, files.SITE_SECRET_ALIAS):
        monkeypatch.delenv(name, raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    (tmp_path / gate.GATE_FILE).write_text(json.dumps({"site": "shop-api", "routes": {"/weather": 15}}), encoding="utf-8")
    if env_text is not None:
        (tmp_path / ".env").write_text(env_text, encoding="utf-8")

    async def app(scope, receive, send):  # pragma: no cover - never called here
        return None

    seen: dict[str, str] = {}

    class Store:
        pass

    import satsgate_sdk.receipts as receipts

    class Guard:
        def __init__(self, inner, *, site, secret, store, mount_prefix):
            seen["secret"] = secret

    monkeypatch.setattr(receipts, "SatsgateReceiptMiddleware", Guard)
    gate.gate_receipts(app, store=Store())
    return seen


def test_gate_receipts_reads_the_secret_from_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _receipts_app(tmp_path, monkeypatch, "SATSGATE_ORIGIN_SECRET=from-dotenv\n", {})
    assert seen["secret"] == "from-dotenv"
    assert files.ORIGIN_SECRET not in __import__("os").environ


def test_gate_receipts_environment_wins_over_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _receipts_app(tmp_path, monkeypatch, "SATSGATE_ORIGIN_SECRET=from-dotenv\n", {"SATSGATE_SITE_SECRET": "from-env"})
    assert seen["secret"] == "from-env"


def test_gate_receipts_dotenv_conflict_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(RuntimeError, match="origin_secret_conflict"):
        _receipts_app(tmp_path, monkeypatch, "SATSGATE_ORIGIN_SECRET=a\nSATSGATE_SITE_SECRET=b\n", {})


def test_gate_receipts_without_any_secret_says_where_it_looked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(RuntimeError) as stop:
        _receipts_app(tmp_path, monkeypatch, None, {})
    assert str(stop.value).startswith("SATSGATE_ORIGIN_SECRET is not set, and ./.env does not have it.")


def test_gate_closing_names_pip_and_the_dotenv_read() -> None:
    site = {"site": "shop-api", "gate_url": "https://gate.example/shop-api/", "routes": [{"path": "/weather", "price_sats": 15}],
            "live": False, "why_not_live": [{"code": "origin_not_verified"}], "origin_url": "https://api.example.com"}
    lines = gate.closing_lines(site, human=True)
    joined = "\n".join(lines)
    assert "Install satsgate where your server runs (pip install -U satsgate)" in joined
    assert "gate_receipts also reads it from ./.env" in joined
    assert "The hosted gate sells 1 route " in joined


def test_gate_closing_shows_the_current_terms_when_newer() -> None:
    base = {"site": "shop-api", "gate_url": "https://gate.example/shop-api/", "routes": [], "live": True}
    old = gate.closing_lines({**base, "terms_applied": {"version": "2026-12-05", "site": "shop-api"}, "terms_current": "2026-12-10"}, human=True)
    assert "Terms: the current version is 2026-12-10. To accept it, run satsgate status --accept-terms." in old
    new = gate.closing_lines({**base, "terms_applied": {"version": "2026-12-10", "site": "shop-api", "new": True}}, human=True)
    assert "Terms: accepted the current version (2026-12-10) for this account and site shop-api." in new


def test_new_site_command_has_site_url_prices_and_accept_terms() -> None:
    options = setup.InitOptions(api_url=None, lightning_address=None, want_usdc=None, json_mode=True, mode="gate",
                                site="shop-api", public_url="https://api.example.com", prices=[("/reports/**", 20), ("/weather", 15)])
    command = gate.new_site_command(options, None, human=False)
    assert command == (
        "satsgate init --json --mode gate --public-url https://api.example.com --site shop-api "
        "--price '/reports/**=20' --price /weather=15 --accept-terms"
    )


def test_terms_line_shows_accepted_and_current() -> None:
    run = setup._Run(human=True)
    run.terms_url = "https://satsgate.org/terms"
    run.terms = {"version": "2026-12-05", "accepted": True, "current_version": "2026-12-10", "current_accepted": False}
    assert setup._terms_line(run) == (
        "Terms: accepted (version 2026-12-05). The current version is 2026-12-10; to accept it, run satsgate status "
        "--accept-terms. https://satsgate.org/terms"
    )
    run.terms = {"version": "2026-12-10", "accepted": True, "current_version": "2026-12-10", "current_accepted": True}
    assert setup._terms_line(run) == "Terms: accepted (version 2026-12-10). https://satsgate.org/terms"


@pytest.mark.parametrize("account,expected", [(None, "satsgate init --json --ref ref-ABC"), ("sg_x", "satsgate init --json")])
def test_ref_is_kept_only_before_the_account_exists(account, expected) -> None:
    run = setup._Run(human=False)
    run.options = SimpleNamespace(ref="ref-ABC")
    run.account_key = account
    run.error = {"fix": "satsgate init --json"}
    run.fix = "satsgate init --json"
    setup._keep_ref(run)
    assert run.error["fix"] == expected and run.fix == expected
