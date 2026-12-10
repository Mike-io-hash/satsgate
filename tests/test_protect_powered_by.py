"""protect() asks for powered_by by default and can turn it off.

The 402 bytes with it off match the 0.20.1 proxy fixture. @paid and @paid_tool follow the setting.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from satsgate_proxy.protect import ProtectError, paid, paid_tool, protect
from test_proxy_powered_by import (
    BLOCK,
    YAML,
    BlockWorld,
    _assert_http_off,
    _assert_http_on,
    _assert_request_matches,
    _fixture,
    _HEADER,
    _flag,
    _http,
)
from test_satsgate_proxy import KEY


def _protect_app():
    app = FastAPI()

    @app.get("/blog/one")
    @paid(sats=100, name="article", description="Read an article")
    def article() -> dict:
        return {"ok": True}

    return app


@pytest.fixture
def _protect_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("SATSGATE_API_KEY", KEY)
    monkeypatch.delenv("SATSGATE_PUBLIC_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    import satsgate_proxy.protect as protect_module

    protect_module._TOOLS.clear()
    yield
    protect_module._TOOLS.clear()


@pytest.mark.usefixtures("_protect_env")
def test_protect_shows_the_block_and_off_matches_the_0201_fixture() -> None:
    fixture = _fixture("http_lightning")
    on_world = BlockWorld(BLOCK)
    on = protect(_protect_app(), transport=on_world, api_url="http://core.test")
    with TestClient(on) as http:
        shown = http.get("/blog/one")
    _assert_request_matches(on_world.core_calls[0], fixture, powered=True)
    _assert_http_on(shown, fixture)

    off_world = BlockWorld(BLOCK)
    off = protect(_protect_app(), transport=off_world, api_url="http://core.test", powered_by=False)
    with TestClient(off) as http:
        hidden = http.get("/blog/one")
    _assert_request_matches(off_world.core_calls[0], fixture, powered=False)
    _assert_http_off(hidden, fixture)


@pytest.mark.usefixtures("_protect_env")
@pytest.mark.parametrize("value", ["no", 0, None])
def test_protect_rejects_a_non_bool(value: object) -> None:
    with pytest.raises(ProtectError, match="powered_by must be true or false"):
        protect(_protect_app(), api_url="http://core.test", powered_by=value)  # type: ignore[arg-type]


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


@pytest.mark.usefixtures("_protect_env")
@pytest.mark.parametrize("enabled", [True, False])
def test_paid_and_paid_tool_follow_the_app_setting(enabled: bool) -> None:
    built = _mcp_server()
    if built is None:
        pytest.skip("MCP Python SDK is not installed")
    server, kind = built

    @server.tool()
    @paid_tool(sats=21, name="quote")
    def quote() -> str:
        return "quoted"

    app = server.streamable_http_app(json_response=True, stateless_http=True) if kind == "v2" else server.streamable_http_app()
    world = BlockWorld(BLOCK)
    protect(app, mcp=server, transport=world, api_url="http://core.test", powered_by=enabled)
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    body = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "quote", "arguments": {}}}
    with TestClient(app, base_url="http://shop.example", raise_server_exceptions=False) as http:
        response = http.post("/mcp", json=body, headers=headers)
    assert world.core_calls, response.text
    sent = world.core_calls[0]["headers"].get(_HEADER)
    structured = response.json()["result"]["structuredContent"]
    if enabled:
        assert sent == "1"
        assert list(structured)[-1] == "powered_by"
        assert structured["powered_by"] == BLOCK
    else:
        assert sent is None
        assert "powered_by" not in structured

    http_world = BlockWorld(BLOCK)
    api = FastAPI()

    @api.get("/priced")
    @paid(sats=21)
    def priced() -> dict:
        return {"ok": True}

    protect(api, transport=http_world, api_url="http://core.test", powered_by=enabled)
    with TestClient(api) as http:
        classic = http.get("/priced")
    assert classic.status_code == 402
    assert (classic.json().get("powered_by") == BLOCK) is enabled
    assert (http_world.core_calls[0]["headers"].get(_HEADER) == "1") is enabled


@pytest.mark.usefixtures("_protect_env")
def test_paid_route_follows_the_setting_on_its_own() -> None:
    import satsgate_proxy.protect as protect_module

    protect_module._TOOLS.clear()
    for enabled in (True, False):
        world = BlockWorld(BLOCK)
        api = FastAPI()

        @api.get("/priced")
        @paid(sats=21, name="priced")
        def priced() -> dict:
            return {"ok": True}

        protect(api, transport=world, api_url="http://core.test", powered_by=enabled)
        with TestClient(api) as http:
            classic = http.get("/priced")
        assert classic.status_code == 402, classic.text
        assert (classic.json().get("powered_by") == BLOCK) is enabled
        assert (world.core_calls[0]["headers"].get(_HEADER) == "1") is enabled


def test_proxy_and_protect_402_bytes_match_with_the_block_on_and_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two sellers assemble the same 402. See also tests/test_proxy_parity.py."""
    monkeypatch.setenv("SATSGATE_API_KEY", KEY)
    monkeypatch.chdir(tmp_path)
    for enabled, block in ((True, BLOCK), (False, BLOCK)):
        proxy_world = BlockWorld(block)
        text = YAML if enabled else _flag(YAML, "false")
        _settings, proxy = _http(tmp_path, monkeypatch, text, proxy_world)
        protect_world = BlockWorld(block)
        app = protect(
            _protect_app(),
            transport=protect_world,
            api_url="http://core.test",
            powered_by=enabled,
        )
        with proxy as proxy_http, TestClient(app) as protect_http:
            proxy_body = proxy_http.get("/blog/one")
            protect_body = protect_http.get("/blog/one")
        assert proxy_body.status_code == protect_body.status_code == 402
        assert proxy_body.content == protect_body.content
        assert proxy_body.headers.get("www-authenticate") == protect_body.headers.get("www-authenticate")
        assert proxy_body.headers.get("cache-control") == protect_body.headers.get("cache-control")
        assert ("powered_by" in proxy_body.json()) is enabled
