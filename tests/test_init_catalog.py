"""Paso 6b B+C: the price table of `satsgate init` (T-6B.*). Defaults, detection, --price, USDC, re-runs."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import httpx
import pytest
import yaml
from eth_account import Account
from fastapi.testclient import TestClient

from satsgate import catalog as price_table
from satsgate.init import _Console, _wait_for_wallet, render_yaml
from satsgate_proxy.config import load_settings
from test_x402 import _load_app, _verify_payee

from init_harness import API, RecordingSync, Scripted, folder_address, invoke

SPEC = {
    "openapi": "3.1.0",
    "paths": {
        "/weather": {"get": {}},
        "/weather/{city}": {"get": {}},
        "/weather/today": {"get": {}},
        "/stats": {"get": {}, "post": {}},
        "/health": {"get": {}},
    },
}
TOOLS = [{"name": "deep_search"}, {"name": "summarize"}, {"name": "ping"}, {"name": "bad name!"}]


@pytest.fixture(autouse=True)
def _quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")


@pytest.fixture()
def core(tmp_path: Path):
    module = _load_app(tmp_path, SATSGATE_FREE_QUOTA="500")
    http = TestClient(module.app)
    http.__enter__()
    try:
        yield module, http, RecordingSync(http)
    finally:
        http.__exit__(None, None, None)


@pytest.fixture()
def work(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


def _openapi(spec: dict | None, *, at: str = "/openapi.json"):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.method != "GET":
            return httpx.Response(404)
        if spec is not None and request.url.path == at:
            return httpx.Response(200, json=spec)
        return httpx.Response(404)

    return httpx.MockTransport(handler), seen


def _mcp(tools: list[dict], *, sse: bool = False):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            calls.append("DELETE")
            return httpx.Response(200)
        body = json.loads(request.content)
        calls.append(body["method"])
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        if body["method"] == "initialize":
            result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}, "serverInfo": {"name": "t", "version": "1"}}
        elif body["method"] == "tools/list":
            result = {"tools": tools}
        else:
            raise AssertionError(f"detection called {body['method']}")
        message = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        headers = {"mcp-session-id": "s-1"}
        if sse:
            return httpx.Response(200, text=f"event: message\ndata: {json.dumps(message)}\n\n", headers={**headers, "content-type": "text/event-stream"})
        return httpx.Response(200, json=message, headers=headers)

    return httpx.MockTransport(handler), calls


def _run(work: Path, transport: RecordingSync, upstream=None, **overrides):
    return invoke(work, transport, upstream=upstream, **overrides)


def _yaml(work: Path) -> dict:
    return yaml.safe_load((work / "satsgate-proxy.yaml").read_text(encoding="utf-8"))


def _settings(work: Path, monkeypatch: pytest.MonkeyPatch):
    for line in (work / ".env").read_text(encoding="utf-8").splitlines():
        key, value = line.split("=", 1)
        monkeypatch.setenv(key, value)
    return load_settings(work / "satsgate-proxy.yaml")


# ---------------------------------------------------------------- defaults


def test_6b_1_defaults_charge_every_path_10_sats_with_five_free(core, work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _module, _http, transport = core
    code, body, _out, _err = invoke(work, transport)
    assert code == 0, body
    document = _yaml(work)
    assert document["free_paths"] == ["/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico"]
    assert [route["path"] for route in document["routes"]] == ["/**"]
    route = document["routes"][0]
    assert route["methods"] == ["GET", "POST", "PUT", "PATCH", "DELETE"]
    assert route["price_sats"] == 10 and route["access"] == "per_request" and route["scope"] == "route"
    assert "x402" not in route
    text = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    assert price_table.owned(text)
    assert body["config"] == "new"
    assert body["detection"]["source"] == "none"
    assert body["usdc"]["status"] == "off" and body["usdc"]["mode"] is None
    assert body["catalog"][-1] == {
        "target": "/**", "kind": "default", "price_sats": 10, "free": False, "source": "default", "usdc": False, "path": "/**"
    }
    assert sum(1 for item in body["catalog"] if item["free"]) == 5
    assert body["route"]["path"] == "/**" and body["route"]["resource"] == "route:default"
    settings = _settings(work, monkeypatch)
    assert len(settings.free_patterns) == 5


def test_6b_2_openapi_routes_prefill_the_table_and_order_exact_first(core, work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _module, _http, transport = core
    upstream, seen = _openapi(SPEC)
    code, body, _out, _err = _run(work, transport, upstream, prices=[("/weather/today", 25)])
    assert code == 0, body
    # Without --upstream init first looks at both default ports (the first answer wins), then reads the spec to build the table.
    assert seen == ["/openapi.json", "/openapi.json"]
    assert body["detection"] == {
        "source": "openapi", "url": "http://127.0.0.1:3000/openapi.json", "count": 5, "detail": None, "spec_path": "/openapi.json"
    }
    paths = [route["path"] for route in _yaml(work)["routes"]]
    assert paths == ["/stats", "/weather", "/weather/today", "/weather/*", "/**"]
    names = [route["name"] for route in _yaml(work)["routes"]]
    assert names == ["stats", "weather", "weather-today", "weather-any", "default"]
    prices = {item["target"]: item["price_sats"] for item in body["catalog"]}
    assert prices["/weather/today"] == 25 and prices["/weather/{city}"] == 10 and prices["/health"] is None
    settings = _settings(work, monkeypatch)
    from satsgate_proxy.match import match_request

    assert match_request(settings.routes, settings.free_patterns, "GET", "/weather/today").route.price_sats == 25
    assert match_request(settings.routes, settings.free_patterns, "POST", "/weather/paris").route.price_sats == 10
    assert match_request(settings.routes, settings.free_patterns, "GET", "/health").kind == "free"


def test_6b_3_no_route_list_falls_back_to_every_path(core, work: Path) -> None:
    _module, _http, transport = core
    upstream, seen = _openapi(None)
    code, body, _out, _err = _run(work, transport, upstream)
    assert code == 0, body
    # No OpenAPI document: init also asks if this is an MCP server. The first look (both default ports are the same fake here) comes before the read.
    assert seen[-len(price_table.OPENAPI_PATHS) - 1 :] == [*price_table.OPENAPI_PATHS, "/mcp"]
    assert body["detection"]["source"] == "none" and body["detection"]["detail"] == "HTTP 404"
    assert "catalog_not_detected" in body["warnings"]
    assert [route["path"] for route in _yaml(work)["routes"]] == ["/**"]


def test_6b_3b_spec_at_another_path_is_found_and_made_free(core, work: Path) -> None:
    _module, _http, transport = core
    upstream, _seen = _openapi({"swagger": "2.0", "basePath": "/v1", "paths": {"/items/{id}": {"get": {}}}}, at="/swagger.json")
    code, body, _out, _err = _run(work, transport, upstream)
    assert code == 0, body
    document = _yaml(work)
    assert "/swagger.json" in document["free_paths"]
    assert [route["path"] for route in document["routes"]] == ["/v1/items/*", "/**"]


# ---------------------------------------------------------------- --price


def test_6b_4_price_flags_set_free_and_priced_rows(core, work: Path) -> None:
    _module, _http, transport = core
    code, body, _out, _err = invoke(work, transport, prices=[("/weather", 15), ("/stats", "free"), ("/docs", 5)])
    assert code == 0, body
    document = _yaml(work)
    assert "/stats" in document["free_paths"] and "/docs" not in document["free_paths"]
    assert {route["path"]: route["price_sats"] for route in document["routes"]} == {"/docs": 5, "/weather": 15, "/**": 10}


@pytest.mark.parametrize(
    ("prices", "fragment"),
    [
        ([("deep_search", 25)], "deep_search is a tool name"),
        ([("/**", "free")], "/** cannot be free"),
        ([("/weather/**", "free"), ("/weather/today", 15)], "free paths always win"),
    ],
)
def test_6b_4b_bad_prices_stop_before_any_account(core, work: Path, prices, fragment: str) -> None:
    _module, _http, transport = core
    code, body, _out, _err = invoke(work, transport, prices=prices)
    assert code == 2, body
    assert body["error"]["code"] == "bad_price"
    assert fragment in body["error"]["message"]
    assert not (work / ".satsgate").exists()
    assert transport.requests == []


def test_6b_4c_flag_parsing_messages() -> None:
    assert price_table.parse_flag("/weather=15") == ("/weather", 15)
    assert price_table.parse_flag("/stats=free") == ("/stats", "free")
    assert price_table.parse_flag("/items/{id}=7") == ("/items/{id}", 7)
    assert price_table.parse_flag("deep_search=25") == ("deep_search", 25)
    for bad, text in (("weather", "use TARGET=SATS"), ("/a=0", "1 to 10000000"), ("/a=ten", "not a price"), ("/a/*x=1", "whole segment")):
        with pytest.raises(price_table.CatalogError, match=text):
            price_table.parse_flag(bad)


def test_6b_4d_path_flag_keeps_the_0_4_config_and_refuses_price(core, work: Path) -> None:
    _module, _http, transport = core
    code, body, _out, _err = invoke(work, transport, path="/paid/**", prices=[("/a", 2)])
    assert code == 2 and "--path writes the single-route config" in body["error"]["message"]
    code, body, _out, _err = invoke(work, transport, path="/paid/**")
    assert code == 0, body
    text = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    assert text == render_yaml(api_url=API, upstream="http://127.0.0.1:3000", route_path="/paid/**")


# ---------------------------------------------------------------- grouping


def test_6b_5_more_than_30_routes_are_grouped_and_json_lists_all() -> None:
    table = price_table.new_catalog("api")
    price_table.add_detected(table, [f"/weather/r{i}" for i in range(12)] + [f"/geo/g{i}" for i in range(25)] + ["/one"])
    price_table.apply_change(table, "/geo/g3", 40, source="edited")
    lines = price_table.table_lines(table)
    assert any("/weather/**" in line and "12 routes" in line and "10 sats" in line for line in lines)
    assert any("/geo/**" in line and "25 routes" in line and "10-40 sats" in line for line in lines)
    assert not any("/weather/r1 " in line for line in lines)
    opened = price_table.table_lines(table, {"all"})
    assert any(line.strip().startswith("/weather/r1 ") for line in opened)
    assert len(price_table.to_json(table)) == 5 + 38 + 1
    price_table.apply_change(table, "/weather/**", 20, source="edited")
    values = {item["target"]: item["price_sats"] for item in price_table.to_json(table)}
    assert values["/weather/r5"] == 20 and values["/geo/g1"] == 10 and values["/geo/g3"] == 40


# ---------------------------------------------------------------- MCP


@pytest.mark.parametrize("sse", [False, True])
def test_6b_6_mcp_tools_list_prefills_and_price_marks_free(core, work: Path, sse: bool) -> None:
    _module, _http, transport = core
    upstream, calls = _mcp(TOOLS, sse=sse)
    code, body, _out, _err = _run(
        work, transport, upstream, kind="mcp", paid_tools=[("deep_search", 21)], prices=[("ping", "free")]
    )
    assert code == 0, body
    # Without --upstream init looks at the default ports first (one MCP handshake), then reads the tools to build the table.
    handshake = ["initialize", "notifications/initialized", "tools/list", "DELETE"]
    assert calls[-4:] == handshake and calls == handshake * 2
    assert "tools/call" not in calls
    policy = _yaml(work)["routes"][0]["mcp"]
    assert policy["default"] == {"price_sats": 10, "access": "per_request"}
    assert policy["tools"] == {
        "deep_search": {"price_sats": 21, "access": "per_request"},
        "summarize": {"price_sats": 10, "access": "per_request"},
        "ping": "free",
    }
    assert body["route"]["tools"] == {"deep_search": 21, "summarize": 10, "ping": "free"}
    assert body["route"]["resource"] == "route:mcp:deep_search"
    assert body["detection"]["count"] == 3 and "1 tool name(s) skipped" in body["detection"]["detail"]


# ---------------------------------------------------------------- USDC


def test_6b_7_verified_wallet_turns_usdc_on_live(core, work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module, http, transport = core
    code, body, _out, _err = invoke(work, transport, path="/paid/**")
    assert code == 0, body
    key = (work / ".satsgate" / "account.env").read_text(encoding="utf-8").split("=", 1)[1].strip()
    _verify_payee(http, key, Account.create())
    monkeypatch.setattr(module.x402_mod, "mainnet_enabled", lambda: True)
    fresh = work.parent / "fresh"
    fresh.mkdir()
    (fresh / ".satsgate").mkdir()
    (fresh / ".satsgate" / "account.env").write_text(f"SATSGATE_ACCOUNT_KEY={key}\n", encoding="utf-8")
    code, body, _out, _err = invoke(fresh, transport, lightning_address=folder_address(work))
    assert code == 0, body
    assert body["usdc"] == {
        "enabled": True, "connect_link_file": None, "expires_at": None, "expires_at_iso": None, "status": "on", "mode": "live", "wallet_verified": True, "payee_flagged": False
    }
    assert _yaml(fresh)["routes"][0]["x402_mode"] == "live"
    assert body["test_402"]["rail_x402"] is True


def test_6b_7b_live_unavailable_falls_back_to_lightning_when_nobody_asked(core, work: Path) -> None:
    _module, http, transport = core
    code, body, _out, _err = invoke(work, transport, path="/paid/**")
    key = (work / ".satsgate" / "account.env").read_text(encoding="utf-8").split("=", 1)[1].strip()
    _verify_payee(http, key, Account.create())
    fresh = work.parent / "fresh"
    fresh.mkdir()
    (fresh / ".satsgate").mkdir()
    (fresh / ".satsgate" / "account.env").write_text(f"SATSGATE_ACCOUNT_KEY={key}\n", encoding="utf-8")
    code, body, _out, _err = invoke(fresh, transport, lightning_address=folder_address(work))
    assert code == 0, body
    assert "usdc_live_unavailable" in body["warnings"]
    assert body["usdc"]["enabled"] is False and "x402" not in (fresh / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    assert body["files"]["satsgate-proxy.yaml"] == "created"
    explicit, explicit_body, _o, _e = invoke(fresh, transport, usdc="live", lightning_address=folder_address(work))
    assert explicit == 1
    assert explicit_body["error"]["code"] == "x402_mainnet_disabled"
    assert "--usdc=test" in explicit_body["error"]["message"] and "--usdc=off" in explicit_body["error"]["message"]


def test_6b_7c_agent_usdc_without_wallet_is_pending_with_the_exact_command(core, work: Path) -> None:
    _module, _http, transport = core
    code, body, out, err = invoke(work, transport, usdc="live", lightning_address="merchant@pay.example")
    assert code == 0, body
    assert body["status"] == "ready"
    assert body["usdc"]["status"] == "pending" and body["usdc"]["mode"] == "live" and body["usdc"]["enabled"] is False
    link = (work / ".satsgate" / "connect-link.txt").read_text(encoding="utf-8").strip()
    assert link not in out + err
    assert any(
        step.endswith("then run: satsgate init --json --api-url http://127.0.0.1:9 --lightning-address merchant@pay.example --usdc")
        for step in body["next_steps"]
    )


def test_6b_7d_want_usdc_is_usdc_test_and_conflicts_are_named(core, work: Path) -> None:
    _module, _http, transport = core
    code, body, _out, _err = invoke(work, transport, want_usdc=True, usdc="live")
    assert code == 2 and "Keep one of them" in body["error"]["message"]
    code, body, _out, _err = invoke(work, transport, want_usdc=True)
    assert code == 0, body
    assert "want_usdc_renamed" in body["warnings"] and body["usdc"]["mode"] == "test"


def test_6b_7e_human_wait_turns_usdc_on_when_the_wallet_connects(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("satsgate.init._CONNECT_POLL_SECONDS", 0.01)
    release = threading.Event()

    class _Blocking:
        def isatty(self) -> bool:
            return True

        def readline(self) -> str:
            release.wait(5)
            return "\n"

    class _Client:
        calls = 0

        def get_client(self) -> dict:
            self.calls += 1
            return {"payee_evm_verified": self.calls >= 3}

    said: list[str] = []
    console = _Console(_Blocking(), None, None, human=True)  # type: ignore[arg-type]
    console.say = said.append  # type: ignore[method-assign]
    import time

    assert _wait_for_wallet(console, _Client(), int(time.time()) + 60) is True  # type: ignore[arg-type]
    assert said[-1] == "Wallet connected. USDC is on."
    release.set()
    console.stderr = type("S", (), {"write": lambda self, t: None, "flush": lambda self: None})()
    assert console.ask("> ") == "\n"


# ---------------------------------------------------------------- re-runs and the human screen


def test_6b_8_rerun_keeps_own_table_and_keeps_an_edited_one(core, work: Path) -> None:
    _module, _http, transport = core
    upstream, _seen = _openapi(SPEC)
    code, body, _out, _err = _run(work, transport, upstream, prices=[("/weather", 15)])
    assert code == 0, body
    again, again_body, _o, _e = invoke(work, transport)
    assert again == 0, again_body
    assert again_body["config"] == "kept" and again_body["files"]["satsgate-proxy.yaml"] == "unchanged"
    assert {item["target"]: item["price_sats"] for item in again_body["catalog"]}["/weather"] == 15
    path = work / "satsgate-proxy.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("price_sats: 15", "price_sats: 16"), encoding="utf-8")
    edited_text = path.read_text(encoding="utf-8")
    edited, edited_body, _o, _e = invoke(work, transport)
    assert edited == 0, edited_body
    assert edited_body["config"] == "kept_edited" and "config_kept_edited" in edited_body["warnings"]
    assert path.read_text(encoding="utf-8") == edited_text
    refused, refused_body, _o, _e = invoke(work, transport, prices=[("/weather", 20)])
    assert refused == 3 and refused_body["error"]["code"] == "file_exists"
    assert "mv satsgate-proxy.yaml satsgate-proxy.yaml.bak" in refused_body["error"]["message"]
    assert path.read_text(encoding="utf-8") == edited_text


def test_6b_8b_a_0_4_config_is_kept_on_a_plain_rerun(core, work: Path) -> None:
    _module, _http, transport = core
    code, body, _out, _err = invoke(work, transport, path="/paid/**")
    assert code == 0, body
    before = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    again, again_body, _o, _e = invoke(work, transport)
    assert again == 0, again_body
    assert again_body["config"] == "kept_legacy" and (work / "satsgate-proxy.yaml").read_text(encoding="utf-8") == before
    assert any("was written by an earlier satsgate and is kept" in step for step in again_body["next_steps"])
    clash, clash_body, _o, _e = invoke(work, transport, kind="mcp")
    assert clash == 2 and clash_body["error"]["code"] == "kind_conflict"


def test_6b_9_human_edits_the_table_and_confirms_with_enter(core, work: Path) -> None:
    _module, _http, transport = core
    stdin = Scripted(
        ["\n", "\n", "merchant@pay.example\n", "y\n", "n\n", "weather 5\n", "/** free\n", "/weather 15\n", "/stats free\n", "\n", "n\n"],
        tty=True,
    )
    code, _body, out, _err = invoke(
        work, transport, stdin=stdin, json_mode=False, lightning_address=None, want_usdc=None, framework=None
    )
    assert code == 0, out
    assert stdin.lines == []
    assert "weather is a tool name" in out
    assert "/** cannot be free" in out
    document = _yaml(work)
    assert "/stats" in document["free_paths"]
    assert {route["path"]: route["price_sats"] for route in document["routes"]} == {"/weather": 15, "/**": 10}


def test_6b_11_detection_never_leaves_an_injected_transport() -> None:
    from satsgate.init import _NoUpstream, _upstream_transport

    assert _upstream_transport(None) is None
    upstream = httpx.MockTransport(lambda request: httpx.Response(200))
    assert _upstream_transport(type("T", (), {"upstream": upstream})()) is upstream
    guard = _upstream_transport(object())
    assert isinstance(guard, _NoUpstream)
    with pytest.raises(httpx.ConnectError):
        guard.handle_request(httpx.Request("GET", "http://127.0.0.1:3000/openapi.json"))


def test_6b_8c_rerun_of_own_table_keeps_usdc_until_usdc_off(core, work: Path) -> None:
    _module, http, transport = core
    code, body, _out, _err = invoke(work, transport, path="/paid/**")
    assert code == 0, body
    key = (work / ".satsgate" / "account.env").read_text(encoding="utf-8").split("=", 1)[1].strip()
    _verify_payee(http, key, Account.create())
    fresh = work.parent / "fresh"
    (fresh / ".satsgate").mkdir(parents=True)
    (fresh / ".satsgate" / "account.env").write_text(f"SATSGATE_ACCOUNT_KEY={key}\n", encoding="utf-8")
    code, body, _out, _err = invoke(fresh, transport, usdc="test", lightning_address=folder_address(work))
    assert code == 0, body
    before = (fresh / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    assert "x402_mode: test" in before
    code, again, _out, _err = invoke(fresh, transport, lightning_address=folder_address(work))
    assert code == 0, again
    assert again["config"] == "kept" and (fresh / "satsgate-proxy.yaml").read_text(encoding="utf-8") == before
    assert again["usdc"]["enabled"] is True and again["usdc"]["status"] == "on"
    assert any("USDC stays on in this config" in step and "--usdc=off" in step for step in again["next_steps"])
    code, off, _out, _err = invoke(fresh, transport, usdc="off", lightning_address=folder_address(work))
    assert code == 0, off
    assert off["usdc"]["enabled"] is False and "x402" not in (fresh / "satsgate-proxy.yaml").read_text(encoding="utf-8")


def test_6b_4e_prices_stay_between_1_and_10_000_000_sats() -> None:
    assert price_table.parse_flag("/weather=10000000") == ("/weather", 10_000_000)
    for bad in ("/weather=0", "/weather=10000001"):
        with pytest.raises(price_table.CatalogError, match="from 1 to 10000000"):
            price_table.parse_flag(bad)


def _price_line(body: dict) -> str:
    return next(step for step in body["next_steps"] if step.startswith("Prices:"))


def test_6b_12_no_listed_routes_says_what_happens_and_how_to_add_a_price(core, work: Path) -> None:
    _module, _http, transport = core
    upstream, _seen = _openapi(None)
    code, body, _out, _err = _run(work, transport, upstream)
    assert code == 0, body
    line = _price_line(body)
    assert "route(s)" not in line
    assert line.startswith("Prices: no routes were found in an OpenAPI document at http://127.0.0.1:3000/openapi.json, ")
    assert "so every path costs 10 sats unless it is free. Free: /health, /docs, /openapi.json, /robots.txt, /favicon.ico." in line
    assert "type /route SATS on the price table" in line and "run satsgate init --price /route=SATS" in line

    again = work.parent / "again"
    (again / ".satsgate").mkdir(parents=True)
    (again / ".satsgate" / "account.env").write_text((work / ".satsgate" / "account.env").read_text(encoding="utf-8"), encoding="utf-8")
    (again / "satsgate-proxy.yaml").write_text((work / "satsgate-proxy.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    code, body, _out, _err = _run(again, transport, upstream, lightning_address=folder_address(work))
    assert code == 0 and body["config"] == "kept", body
    assert _price_line(body).startswith("Prices: no routes are listed in the table, so every path costs 10 sats unless it is free.")


def test_6b_12b_listed_routes_use_singular_and_plural(core, work: Path) -> None:
    _module, _http, transport = core
    one = {"openapi": "3.1.0", "paths": {"/weather": {"get": {}}}}
    upstream, _seen = _openapi(one)
    code, body, _out, _err = _run(work, transport, upstream)
    assert code == 0, body
    assert _price_line(body).startswith("Prices: 1 priced route, 5 free paths, every other path 10 sats.")
    upstream, _seen = _openapi(SPEC)
    two = work.parent / "two"
    (two / ".satsgate").mkdir(parents=True)
    (two / ".satsgate" / "account.env").write_text((work / ".satsgate" / "account.env").read_text(encoding="utf-8"), encoding="utf-8")
    code, body, _out, _err = _run(two, transport, upstream, lightning_address=folder_address(work))
    assert code == 0, body
    detected = [item for item in body["catalog"] if item["kind"] == "route" and item["price_sats"] is not None and item["target"] != "/**"]
    assert len(detected) == 4
    assert _price_line(body).startswith("Prices: 4 priced routes, 5 free paths, every other path 10 sats.")


def test_6b_13_rerun_v04_mcp_without_tools(core, work: Path) -> None:
    """A 0.4 MCP config with no tools is kept and still loads. The placeholder tool makes the YAML valid."""
    _module, _http, transport = core
    code, body, _out, _err = invoke(work, transport)
    assert code == 0, body
    text = render_yaml(
        api_url=API,
        upstream="http://127.0.0.1:8000",
        route_path="/mcp",
        mcp_tools=(),
    )
    (work / "satsgate-proxy.yaml").write_text(text, encoding="utf-8")
    code, body, _out, _err = invoke(work, transport, kind="mcp")
    assert code == 0, body
    assert (body.get("error") or {}).get("code") != "invalid_yaml"


def test_6b_12c_price_summary_names_the_config_file(core, work: Path) -> None:
    _module, _http, transport = core
    upstream, _seen = _openapi(None)
    code, body, _out, _err = _run(work, transport, upstream)
    assert code == 0, body
    line = _price_line(body)
    assert "Prices live in satsgate-proxy.yaml; you can also edit them there and restart the proxy." in line
    assert "{config}" not in line
