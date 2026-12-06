"""Step D1: MCP tools priced from satsgate-prices.json. No segno import, so the mcp 1.x CI job runs it."""

from __future__ import annotations

import pytest

import satsgate_proxy.protect as protect_module
from satsgate_proxy.protect import ProtectError, paid_tool, protect
from test_init_paid_tool import ScriptedCore

KEY = "sgr_test_only_0001"
API = "http://127.0.0.1:9"
FILE = {"version": 1, "kind": "api", "default_sats": 10, "prices": {"/weather": 15}}


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.setenv("SATSGATE_API_KEY", KEY)
    monkeypatch.setenv("SATSGATE_API_URL", API)
    monkeypatch.chdir(tmp_path)
    protect_module._TOOLS.clear()
    yield
    protect_module._TOOLS.clear()


def _challenges(core: ScriptedCore) -> list[dict]:
    return [body for path, body in core.calls if path.endswith("/challenge")]


# --- MCP tools from the prices file ---


def _mcp_server():
    try:
        from mcp.server.fastmcp import FastMCP

        return FastMCP("demo", stateless_http=True, json_response=True), "v1"
    except ImportError:
        pass
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        return None
    return MCPServer("demo"), "v2"


_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _call(http, name: str, ident: int = 1):
    body = {"jsonrpc": "2.0", "id": ident, "method": "tools/call", "params": {"name": name, "arguments": {}}}
    return http.post("/mcp", json=body, headers=_HEADERS)


def test_d1_mcp_tools_priced_from_the_file() -> None:
    built = _mcp_server()
    if built is None:
        pytest.skip("MCP Python SDK is not installed")
    server, kind = built

    @server.tool()
    def ping() -> str:
        return "pong"

    @server.tool()
    def deep_search() -> str:
        return "deep"

    @server.tool()
    def lookup() -> str:
        return "look"

    @server.tool()
    @paid_tool(sats=5)
    def summarize() -> str:
        return "sum"

    @server.tool()
    @paid_tool(sats=4)
    def translate() -> str:
        return "t"

    @server.tool()
    @paid_tool(sats=7)
    def hello() -> str:
        return "hi there"

    app = server.streamable_http_app(json_response=True, stateless_http=True) if kind == "v2" else server.streamable_http_app()
    core = ScriptedCore()
    prices = {"version": 1, "kind": "mcp", "default_sats": 10, "free": ["ping", "hello"], "prices": {"deep_search": 25, "translate": 9}}
    protect(app, mcp=server, prices=prices, transport=core, api_url=API)
    from starlette.testclient import TestClient

    with TestClient(app, base_url=API, raise_server_exceptions=False) as http:
        free = _call(http, "ping")
        made_free = _call(http, "hello")
        for name in ("deep_search", "lookup", "summarize", "translate"):
            offered = _call(http, name)
            assert offered.status_code == 200 and offered.json()["result"]["isError"] is True, name
    assert "pong" in free.text
    assert "hi there" in made_free.text
    assert [(b["resource"], b["amount_sats"]) for b in _challenges(core)] == [
        ("route:deep_search", 25),
        ("route:lookup", 10),
        ("route:summarize", 5),
        ("route:translate", 9),
    ]


def test_d1_api_prices_file_on_an_mcp_server_is_refused() -> None:
    built = _mcp_server()
    if built is None:
        pytest.skip("MCP Python SDK is not installed")
    server, _kind = built
    with pytest.raises(ProtectError, match='This prices file is for HTTP routes \\("kind": "api"\\)'):
        protect(server, prices=FILE)
