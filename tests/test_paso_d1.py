"""Step D1: the prices file in protect and MCP, sats=, .env, safer defaults, USDC fallback, and SDK x402."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from starlette.routing import Mount

import satsgate_proxy.core_client as core_client
import satsgate_proxy.protect as protect_module
from protect_harness import KEY_ENV, ScriptedCore, client
from satsgate_proxy.__main__ import log_self_check, self_check
from satsgate_proxy.config import McpPolicy, ToolPrice
from satsgate_proxy.core_client import fix_command, seller_fix, seller_line
from satsgate_proxy.protect import ProtectError, paid, paid_tool, protect
from satsgate_sdk import PriceList, SatsgateClient, SatsgateError

KEY = "sgr_test_only_0001"
API = "http://127.0.0.1:9"
FILE = {"version": 1, "kind": "api", "default_sats": 10, "prices": {"/weather": 15, "/forecast/*": 12}}


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv(KEY_ENV, KEY)
    monkeypatch.setenv("SATSGATE_API_URL", API)
    monkeypatch.delenv("SATSGATE_PUBLIC_URL", raising=False)
    monkeypatch.chdir(tmp_path)  # no stray .env
    protect_module._TOOLS.clear()
    core_client._usdc_paused.clear()
    monkeypatch.setattr(core_client, "_usdc_fallback_logged", False)
    yield
    protect_module._TOOLS.clear()


def _app(calls: list[str] | None = None) -> FastAPI:
    seen = calls if calls is not None else []
    app = FastAPI()

    @app.get("/weather")
    def weather() -> dict:
        seen.append("weather")
        return {"weather": "sunny"}

    @app.get("/forecast/{city}")
    def forecast(city: str) -> dict:
        return {"city": city}

    @app.get("/other")
    def other() -> dict:
        seen.append("other")
        return {"other": True}

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    return app


def _challenges(core: ScriptedCore) -> list[dict]:
    return [body for path, body in core.calls if path.endswith("/challenge")]


# --- prices file in protect (HTTP) ---


def test_d1_prices_file_prices_routes_without_decorators() -> None:
    core = ScriptedCore()
    calls: list[str] = []
    app = protect(_app(calls), prices=FILE, transport=core)
    with client(app) as http:
        health = http.get("/health")
        assert core.calls == []
        weather = http.get("/weather")
        forecast = http.get("/forecast/paris")
        other = http.get("/other")
        missing = http.get("/missing")
        wrong_method = http.post("/weather")
    assert health.status_code == 200
    assert [weather.status_code, forecast.status_code, other.status_code] == [402, 402, 402]
    assert [(b["resource"], b["amount_sats"]) for b in _challenges(core)] == [
        ("route:weather", 15),
        ("route:forecast-any", 12),
        ("route:default", 10),
    ]
    assert missing.status_code == 404 and wrong_method.status_code == 405
    assert len(_challenges(core)) == 3  # no 402, no API call, for a 404 or a 405
    assert calls == []


def test_d1_prices_file_from_disk_and_paid_response_is_charged(caplog) -> None:
    Path("satsgate-prices.json").write_text(json.dumps(FILE), encoding="utf-8")
    core = ScriptedCore()
    with caplog.at_level(logging.INFO, logger="satsgate_proxy"):
        app = protect(_app(), prices="satsgate-prices.json", transport=core)
    assert "satsgate protect ready: 2 routes with their own price in satsgate-prices.json, every other route 10 sats, 5 free paths." in caplog.text
    assert "key fingerprint " in caplog.text and KEY not in caplog.text
    with client(app) as http:
        served = http.get("/weather", headers={"Authorization": "L402 bWFjYXJvb24:" + "ab" * 32})
    assert served.status_code == 200 and served.json() == {"weather": "sunny"}
    assert served.headers["cache-control"] == "no-store"
    assert [path for path, _ in core.calls].count("/v1/paywall/charge") == 1


def test_d1_sats_shorthand_charges_everything_but_the_usual_free_paths(caplog) -> None:
    core = ScriptedCore()
    with caplog.at_level(logging.INFO, logger="satsgate_proxy"):
        app = protect(_app(), sats=7, transport=core)
    assert "satsgate protect ready: every route 7 sats except the usual free paths. USDC off." in caplog.text
    with caplog.at_level(logging.INFO, logger="satsgate_proxy"):
        protect(_app(), transport=core)
    assert "satsgate protect ready: charging @paid routes and @paid_tool tools only. USDC off." in caplog.text
    with client(app) as http:
        assert http.get("/health").status_code == 200
        assert http.get("/other").status_code == 402
        assert http.get("/weather").status_code == 402
    assert [(b["resource"], b["amount_sats"]) for b in _challenges(core)] == [("route:default", 7), ("route:default", 7)]


def test_d1_listed_path_beats_paid_and_paid_beats_the_rest(caplog) -> None:
    core = ScriptedCore()
    app = FastAPI()

    @app.get("/weather")
    @paid(sats=21)
    def weather() -> dict:
        return {"w": 1}

    @app.get("/joke")
    @paid(sats=8)
    def joke() -> dict:
        return {"j": 1}

    @app.get("/health")
    @paid(sats=9)
    def health() -> dict:
        return {"ok": True}

    with caplog.at_level(logging.INFO, logger="satsgate_proxy"):
        protect(app, prices=FILE, transport=core)
    assert "satsgate protect: /weather is 15 sats in the prices file; that replaces @paid(sats=21) on weather" in caplog.text
    assert "satsgate protect: /health is free in the prices file; that replaces @paid(sats=9) on health" in caplog.text
    with client(app) as http:
        assert http.get("/weather").status_code == 402
        assert http.get("/joke").status_code == 402
        free = http.get("/health")
    assert free.status_code == 200 and free.json() == {"ok": True}
    assert [(b["resource"], b["amount_sats"]) for b in _challenges(core)] == [("route:weather", 15), ("route:joke", 8)]


def test_d1_the_rest_does_not_charge_a_mounted_app_unless_listed() -> None:
    inner = FastAPI()

    @inner.get("/x")
    def x() -> dict:
        return {"x": 1}

    core = ScriptedCore()
    app = _app()
    app.router.routes.append(Mount("/sub", app=inner))
    app2 = _app()
    app2.router.routes.append(Mount("/sub", app=inner))
    protect(app, prices=FILE, transport=core)
    protect(app2, prices={**FILE, "prices": {"/sub/**": 4}}, transport=core)
    with client(app) as http:
        assert http.get("/sub/x").status_code == 200
    with client(app2) as http:
        assert http.get("/sub/x").status_code == 402
    assert [(b["resource"], b["amount_sats"]) for b in _challenges(core)] == [("route:sub-all", 4)]


def test_d1_no_api_call_at_startup_and_a_summary_line(caplog) -> None:
    core = ScriptedCore()
    with caplog.at_level(logging.INFO, logger="satsgate_proxy"):
        app = protect(_app(), prices=FILE, transport=core)
        with client(app):
            pass
    assert core.calls == []
    assert "satsgate protect ready: 2 routes with their own price, every other route 10 sats, 5 free paths. USDC off. (127.0.0.1:9, key fingerprint " in caplog.text
    assert KEY not in caplog.text
    assert "key fingerprint " in caplog.text


def test_d1_usdc_comes_from_the_file_unless_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_PUBLIC_URL", "https://shop.example")
    core = ScriptedCore()
    with client(protect(_app(), prices={**FILE, "usdc": "test"}, transport=core)) as http:
        offer = http.get("/weather")
    assert offer.headers.get("payment-required") == "dGVzdA"
    with client(protect(_app(), prices={**FILE, "usdc": "test"}, usdc="off", transport=core)) as http:
        plain = http.get("/weather")
    assert "payment-required" not in plain.headers
    first, second = _challenges(core)
    assert first["x402"] is True and first["x402_mode"] == "test"
    assert first["resource_url"] == "https://shop.example/weather"
    assert "x402" not in second


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"prices": FILE, "sats": 10}, "protect\\(\\) got both prices= and sats=. Pass only one of them"),
        ({"sats": 0}, "sats must be a whole number from 1 to 10000000"),
        ({"prices": {"kind": "mcp"}}, 'This prices file is for MCP tools \\("kind": "mcp"\\)'),
        ({"prices": {"prices": {"/a": "ten"}}}, "the price of /a must be a whole number"),
        ({"prices": "nope.json"}, "nope.json was not found in the folder where the app starts"),
        ({"prices": 5}, "prices= takes the path of satsgate-prices.json"),
        ({"core_timeout": 0}, "core_timeout must be a number of seconds from 0.1 to 120"),
    ],
)
def test_d1_bad_arguments_stop_protect_with_the_fix(kwargs: dict, message: str) -> None:
    with pytest.raises(ProtectError, match=message):
        protect(_app(), **kwargs)


def test_d1_core_timeout_reaches_the_settings() -> None:
    app = protect(_app(), sats=5, core_timeout=3.5)
    paywall = next(item for item in app.user_middleware if item.cls is protect_module._Paywall)
    assert paywall.kwargs["settings"].core_timeout == 3.5
    assert protect(_app(), sats=5).user_middleware[-1].kwargs["settings"].core_timeout == 20.0


# --- .env, misplaced @paid, bare @paid ---


def test_d1_reads_only_satsgate_names_from_dotenv(monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    monkeypatch.delenv(KEY_ENV)
    monkeypatch.delenv("SATSGATE_API_URL")
    Path(".env").write_text(
        f"OTHER_SECRET=nope\nexport SATSGATE_API_KEY='{KEY}'\nSATSGATE_API_URL={API}\n", encoding="utf-8"
    )
    with caplog.at_level(logging.INFO, logger="satsgate_proxy"):
        app = protect(_app(), sats=5)
    settings = app.user_middleware[-1].kwargs["settings"]
    assert settings.api_key == KEY and settings.core_base_url == API
    assert "using SATSGATE_API_KEY, SATSGATE_API_URL from ./.env" in caplog.text
    assert KEY not in caplog.text
    import os

    assert "OTHER_SECRET" not in os.environ and KEY_ENV not in os.environ


def test_d1_environment_beats_dotenv_and_missing_key_says_where(monkeypatch: pytest.MonkeyPatch) -> None:
    Path(".env").write_text("SATSGATE_API_KEY=sgr_from_file_0001\n", encoding="utf-8")
    assert protect(_app(), sats=5).user_middleware[-1].kwargs["settings"].api_key == KEY
    monkeypatch.delenv(KEY_ENV)
    Path(".env").write_text(f"SATSGATE_API_KEY={KEY}\nSATSGATE_API_URL=http://other.example\n", encoding="utf-8")
    assert protect(_app(), sats=5).user_middleware[-1].kwargs["settings"].core_base_url == API
    Path(".env").write_text("NOTHING=1\n", encoding="utf-8")
    with pytest.raises(ProtectError, match=r"SATSGATE_API_KEY is not set, and ./.env does not have it"):
        protect(_app(), sats=5)


def test_d1_misplaced_paid_stops_protect() -> None:
    app = FastAPI()

    @paid(sats=21)
    @app.get("/wrong")
    def wrong() -> dict:
        return {"secret": "content"}

    with pytest.raises(ProtectError, match="@paid is above the route decorator on /wrong"):
        protect(app, transport=ScriptedCore())


def test_d1_paid_without_a_price_is_10_sats() -> None:
    core = ScriptedCore()
    app = FastAPI()

    @app.get("/bare")
    @paid
    def bare() -> dict:
        return {}

    @app.get("/empty")
    @paid()
    def empty() -> dict:
        return {}

    protect(app, transport=core)
    with client(app) as http:
        assert http.get("/bare").status_code == 402
        assert http.get("/empty").status_code == 402
    assert [b["amount_sats"] for b in _challenges(core)] == [10, 10]

    @paid_tool
    def tool_a() -> str:
        return "a"

    assert protect_module._TOOLS["tool_a"].spec.sats == 10


# --- USDC fallback and fixes in the log ---


class _Unverified(ScriptedCore):
    def __init__(self, error: str = "payee_evm_not_verified") -> None:
        super().__init__()
        self.error = error

    def _challenge(self, body: dict) -> httpx.Response:
        if body.get("x402"):
            return httpx.Response(400, json={"ok": False, "error": self.error})
        return super()._challenge(body)


def test_d1_unverified_usdc_wallet_sells_on_lightning_and_logs_once(monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    core = _Unverified()
    app = protect(_app(), sats=5, usdc="test", public_url="https://shop.example", transport=core)
    caplog.set_level(logging.WARNING, logger="satsgate_proxy")
    with client(app) as http:
        first = http.get("/other")
        second = http.get("/other")
    assert first.status_code == 402 and second.status_code == 402
    assert first.headers["www-authenticate"].startswith("L402 ")
    assert "payment-required" not in first.headers
    assert [bool(b.get("x402")) for b in _challenges(core)] == [True, False, False]
    assert caplog.text.count('error=payee_evm_not_verified fix="satsgate init --usdc"') == 1
    assert "core challenge" not in caplog.text
    assert "Satsgate: USDC is on but this account has no verified USDC wallet, so buyers are offered Lightning only." in caplog.text
    monkeypatch.setattr(core_client.time, "monotonic", lambda: 10**9)
    with client(app) as http:
        http.get("/other")
    assert bool(_challenges(core)[-2].get("x402")) is True  # after the pause, USDC is asked again
    assert caplog.text.count("error=payee_evm_not_verified") == 1  # logged once per process


@pytest.mark.parametrize("error", ["payee_flagged", "terms_not_accepted", "invalid_resource_url"])
def test_d1_other_usdc_errors_still_stop_the_sale(error: str, caplog) -> None:
    core = _Unverified(error)
    app = protect(_app(), sats=5, usdc="test", public_url="https://shop.example", transport=core)
    with caplog.at_level(logging.WARNING, logger="satsgate_proxy"), client(app) as http:
        refused = http.get("/other")
    assert refused.status_code == 502
    assert len(_challenges(core)) == 1
    assert core_client._usdc_paused == {}


def test_d1_fix_command_and_seller_fix() -> None:
    assert fix_command("terms_not_accepted") == ' error=terms_not_accepted fix="satsgate status --accept-terms"'
    assert fix_command("payee_flagged") == ""  # no command: contact support, see SUPPORT.md
    assert fix_command("lnurl_timeout").startswith(' error=lnurl_timeout fix="satsgate init --lightning-address YOUR_NEW_LIGHTNING_ADDRESS')
    assert fix_command("api_key_revoked") == ' error=api_key_revoked fix="satsgate init --replace-api-key"'
    assert fix_command("core_unreachable") == ' error=core_unreachable fix="check the Satsgate API URL and the network"'
    assert fix_command("something_else") == "" and fix_command(None) == ""
    assert "Lightning only" in seller_fix("payee_evm_not_verified")
    assert "accept-terms" not in seller_fix("terms_not_accepted")
    assert "SUPPORT.md" in seller_fix("payee_flagged") and "satsgate status" not in seller_fix("payee_flagged")
    line = seller_line("terms_not_accepted")
    assert line.startswith("buyers get a 502 until this account accepts the Satsgate terms.")
    assert line.endswith('error=terms_not_accepted fix="satsgate status --accept-terms"')
    assert line.count("terms_not_accepted") == 1 and line.count("satsgate status --accept-terms") == 1


# --- proxy self-check ---


def _settings(routes):
    return SimpleNamespace(routes=routes, mode="core", api_key=KEY, core_base_url=API)


def _mcp_route(default: int, tools=()):
    entry = ToolPrice(free=default == 0, price_sats=default, access=None, description=None)
    policy = McpPolicy(signal="in_band", default=entry, tools=tuple(tools), paid=(), literal_path="/mcp")
    return SimpleNamespace(mcp=policy, price_sats=0, resource="route:mcp", name="mcp")


def test_d1_self_check_covers_mcp_only_configs_and_logs_info_when_ok(caplog) -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    tool = ("deep", ToolPrice(free=False, price_sats=25, access=None, description=None))
    line = self_check(_settings([_mcp_route(10, [tool])]), transport=httpx.MockTransport(handler))
    assert line == "self-check ok: Satsgate answered route mcp with an unpaid 402. Nothing was paid."
    assert seen == [{"resource": "route:mcp", "amount_sats": 25}]
    assert self_check(_settings([_mcp_route(0)])) == "self-check skipped: no priced route or tool."
    log = logging.getLogger("satsgate_proxy")
    with caplog.at_level(logging.INFO, logger="satsgate_proxy"):
        log_self_check(log, line)
        log_self_check(log, "self-check skipped: no priced route or tool.")
        log_self_check(log, "self-check failed: buyers get a 502 until this account accepts the Satsgate terms.")
    assert [record.levelname for record in caplog.records] == ["INFO", "INFO", "WARNING"]


def test_d1_self_check_failure_names_the_fix() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"ok": False, "error": "terms_not_accepted"})

    route = SimpleNamespace(mcp=None, price_sats=10, resource="route:a", name="a")
    line = self_check(_settings([route]), transport=httpx.MockTransport(handler))
    assert line == (
        "self-check failed: buyers get a 502 until this account accepts the Satsgate terms. "
        'error=terms_not_accepted fix="satsgate status --accept-terms"'
    )
    assert line.count("terms_not_accepted") == 1

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    line = self_check(_settings([route]), transport=httpx.MockTransport(down))
    assert line.startswith("self-check failed: Satsgate at http://127.0.0.1:9 did not answer (ConnectError)")
    assert line.endswith('error=core_unreachable fix="check the Satsgate API URL and the network"')


# --- SDK ---


def _sdk(handler) -> SatsgateClient:
    return SatsgateClient(base_url=API, api_key=KEY, transport=httpx.MockTransport(handler))


def test_d1_sdk_dual_challenge_and_headers() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        payload = {
            "ok": True,
            "resource": body["resource"],
            "amount_sats": body["amount_sats"],
            "macaroon": "bWFj",
            "invoice": "lnbc1",
            "payment_hash": "cd" * 32,
            "valid_until": 1,
            "www_authenticate": 'L402 macaroon="bWFj", invoice="lnbc1"',
        }
        if body.get("x402"):
            payload["payment_required"] = "cmVx"
            payload["x402"] = {"scheme": "exact"}
        return httpx.Response(200, json=payload)

    sdk = _sdk(handler)
    dual = sdk.paywall_challenge(resource="route:weather", amount_sats=15, usdc="live", resource_url="https://shop.example/weather")
    plain = sdk.paywall_challenge(resource="route:weather", amount_sats=15)
    assert seen[0] == {
        "resource": "route:weather",
        "amount_sats": 15,
        "x402": True,
        "x402_mode": "live",
        "resource_url": "https://shop.example/weather",
    }
    assert seen[1] == {"resource": "route:weather", "amount_sats": 15}
    assert dual.headers() == {
        "WWW-Authenticate": 'L402 macaroon="bWFj", invoice="lnbc1"',
        "Cache-Control": "no-store",
        "PAYMENT-REQUIRED": "cmVx",
    }
    assert dual.x402 == {"scheme": "exact"}
    assert "PAYMENT-REQUIRED" not in plain.headers() and plain.payment_required is None
    with pytest.raises(ValueError, match="usdc needs resource_url"):
        sdk.paywall_challenge(resource="r", amount_sats=1, usdc="live")
    with pytest.raises(ValueError, match='usdc must be "test" or "live"'):
        sdk.paywall_challenge(resource="r", amount_sats=1, usdc="on", resource_url="https://a.example/x")


def test_d1_sdk_x402_verify_and_settle() -> None:
    answers = {
        "/v1/paywall/x402/verify": httpx.Response(200, json={"ok": True, "serve": True, "amount_usd_atomic": 1000, "nonce": "ab"}),
        "/v1/paywall/x402/settle": httpx.Response(200, json={"ok": True}, headers={"payment-response": "cGFpZA"}),
    }
    seen: list[tuple[str, dict, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content), request.headers.get("x-satsgate-buyer-ip")))
        return answers[request.url.path]

    sdk = _sdk(handler)
    args = {"payment_signature": "c2ln", "expected_resource": "route:weather", "resource_url": "https://shop.example/weather"}
    verified = sdk.x402_verify(**args, buyer_ip="203.0.113.7")
    settled = sdk.x402_settle(**args)
    assert verified.ok and verified.amount_usd_atomic == 1000 and verified.nonce == "ab"
    assert settled.ok and settled.headers() == {"PAYMENT-RESPONSE": "cGFpZA"}
    assert seen[0] == (
        "/v1/paywall/x402/verify",
        {"resource": "route:weather", "resource_url": "https://shop.example/weather", "payment_signature": "c2ln"},
        "203.0.113.7",
    )
    answers["/v1/paywall/x402/verify"] = httpx.Response(402, json={"ok": False, "error": "payment_invalid", "reason": "expired"})
    rejected = sdk.x402_verify(**args)
    assert (rejected.ok, rejected.error, rejected.reason, rejected.http_status) == (False, "payment_invalid", "expired", 402)
    answers["/v1/paywall/x402/verify"] = httpx.Response(401, json={"ok": False, "error": "invalid_api_key"})
    with pytest.raises(SatsgateError):
        sdk.x402_verify(**args)


def test_d1_sdk_price_list_is_exported() -> None:
    price = PriceList.from_dict(FILE).lookup("GET", "/weather")
    assert price is not None and (price.sats, price.resource) == (15, "route:weather")
