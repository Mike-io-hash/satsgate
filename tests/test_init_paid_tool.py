"""Priced MCP tools from inside the app. Unmarked tools and the handshake stay free."""

from __future__ import annotations

import json
import logging

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

import satsgate_proxy.protect as protect_module
from satsgate_proxy.protect import ProtectError, paid, paid_tool, protect

KEY_ENV = "SATSGATE_API_KEY"

_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
_PREIMAGE = "ab" * 32


@pytest.fixture(autouse=True)
def _isolated_tools():
    protect_module._TOOLS.clear()
    yield
    protect_module._TOOLS.clear()


def _client(app):
    return TestClient(app, base_url="http://127.0.0.1:9", raise_server_exceptions=False)


def _rpc(name: str, arguments: dict | None = None, *, ident: int = 1, method: str = "tools/call") -> dict:
    body: dict = {"jsonrpc": "2.0", "id": ident, "method": method}
    if method == "tools/call":
        body["params"] = {"name": name, "arguments": arguments or {}}
    elif arguments is not None:
        body["params"] = arguments
    return body


def _post(http, body, headers=None):
    merged = dict(_HEADERS)
    if headers:
        merged.update(headers)
    return http.post("/mcp", json=body, headers=merged)


def _offer(response):
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["isError"] is True
    structured = result["structuredContent"]
    assert structured["error"] == "payment_required"
    assert response.headers["cache-control"] == "no-store"
    return structured


def _auth(structured) -> dict:
    lightning = structured["lightning"]
    return {"Authorization": f"L402 {lightning['macaroon']}:{_PREIMAGE}"}


def _core(**kwargs) -> ScriptedCore:
    core = ScriptedCore()
    return core


def _protect(app, core, server=None, **kwargs):
    return protect(app, transport=core, api_url="http://127.0.0.1:9", mcp=server, **kwargs)


class ScriptedCore(httpx.AsyncBaseTransport):
    """Answers paywall calls. Kept here so the MCP 1.x job does not import segno."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != "127.0.0.1" or request.url.port != 9:
            raise AssertionError(f"unexpected host {request.url.host}")
        body = json.loads(request.content.decode() or "{}")
        self.calls.append((request.url.path, body))
        if request.url.path.endswith("/challenge"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "macaroon": "bWFjYXJvb24",
                    "invoice": "lnbc1testinvoice",
                    "payment_hash": "cd" * 32,
                    "invoice_expires_at": 1893456000,
                    "amount_sats": body["amount_sats"],
                    "resource": body["resource"],
                    "www_authenticate": 'L402 macaroon="bWFjYXJvb24", invoice="lnbc1testinvoice"',
                },
            )
        if request.url.path.endswith("/v1/paywall/verify"):
            return httpx.Response(200, json={"ok": True, "settled": True, "payment_hash": "cd" * 32, "amount_sats": 10})
        if request.url.path.endswith("/v1/paywall/charge"):
            return httpx.Response(200, json={"ok": True, "settled": True})
        return httpx.Response(500, json={"ok": False, "error": "unexpected"})


class _Once(ScriptedCore):
    """The second verify is token_used_up, so the same token cannot run the tool again."""

    def __init__(self) -> None:
        super().__init__()
        self.verifies = 0

    async def handle_async_request(self, request):
        if request.url.path.endswith("/v1/paywall/verify"):
            self.verifies += 1
            if self.verifies > 1:
                body = json.loads(request.content.decode() or "{}")
                self.calls.append((request.url.path, body))
                return httpx.Response(401, json={"ok": False, "error": "token_used_up"})
        return await super().handle_async_request(request)


def _fake(handlers: dict):
    async def endpoint(request):
        payload = await request.json()
        if isinstance(payload, list):
            return JSONResponse({"ran": True})
        if payload.get("method") != "tools/call":
            return JSONResponse({"jsonrpc": "2.0", "id": payload.get("id"), "result": {}})
        name = payload["params"]["name"]
        try:
            result = handlers[name](**payload["params"].get("arguments", {}))
        except Exception as exc:
            result = {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
        if not isinstance(result, dict) or "isError" not in result:
            result = {"isError": False, "content": [{"type": "text", "text": str(result)}]}
        return JSONResponse({"jsonrpc": "2.0", "id": payload["id"], "result": result})

    return Starlette(routes=[Route("/mcp", endpoint, methods=["POST"])])


def test_pt_direct_call_does_not_run_the_tool() -> None:
    ran = []

    @paid_tool(sats=10)
    def secret(q: str) -> str:
        ran.append(q)
        return q

    with pytest.raises(RuntimeError, match="does not run over stdio"):
        secret("x")
    assert ran == []


def test_pt_paid_tool_twice_is_rejected() -> None:
    def secret() -> str:
        return "x"

    wrapped = paid_tool(sats=10)(secret)
    with pytest.raises(ProtectError, match="used twice"):
        paid_tool(sats=10)(wrapped)


def test_pt_account_key_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, "sg_accountkeyvalue1234")
    app = _fake({})
    with pytest.raises(ProtectError) as caught:
        protect(app)
    assert "is not a restricted key: it must start with sgr_. Use the key that satsgate init writes to .env, and never put your account key in an app." in str(caught.value)
    assert "sg_accountkeyvalue1234" not in str(caught.value)
    built = _server()
    if built is None:
        return
    server, _kind = built
    with pytest.raises(ProtectError) as caught:
        protect(server)
    assert "is not a restricted key: it must start with sgr_. Use the key that satsgate init writes to .env, and never put your account key in an app." in str(caught.value)
    assert "sg_accountkeyvalue1234" not in str(caught.value)


def test_pt_unpaid_paid_and_reused_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, "sgr_testkeyvalue")
    ran = []

    @paid_tool(sats=10)
    def deep_search(q: str) -> str:
        ran.append(q)
        return f"result for {q}"

    def ping() -> str:
        ran.append("ping")
        return "pong"

    core = _Once()
    app = _protect(_fake({"deep_search": deep_search, "ping": ping}), core)
    with _client(app) as http:
        free = _post(http, _rpc("ping"))
        listed = _post(http, {"jsonrpc": "2.0", "id": 8, "method": "tools/list"})
        opened = _post(
            http,
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
            },
        )
        unpaid = _post(http, _rpc("deep_search", {"q": "hi"}, ident=2))
        offer = _offer(unpaid)
        assert offer["lightning"]["amount_sats"] == 10
        assert offer["lightning"]["resource"] == "route:deep_search"
        paid = _post(http, _rpc("deep_search", {"q": "hi"}, ident=3), _auth(offer))
        again = _post(http, _rpc("deep_search", {"q": "hi"}, ident=4), _auth(offer))
    assert free.status_code == 200
    assert free.json()["result"]["isError"] is False
    assert listed.status_code == 200
    assert opened.status_code == 200
    assert paid.status_code == 200
    assert paid.headers["cache-control"] == "no-store"
    assert paid.json()["result"]["content"][0]["text"] == "result for hi"
    assert again.status_code == 200
    assert again.json()["result"]["structuredContent"]["reason"] == "token_used_up"
    assert ran == ["ping", "hi"]
    assert [path for path, _body in core.calls].count("/v1/paywall/charge") == 1
    assert core.calls[0][0].endswith("/challenge")


def test_pt_failed_tool_is_not_charged_and_the_token_still_works(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, "sgr_testkeyvalue")
    state = {"fail": True}
    ran = []

    @paid_tool(sats=10)
    def fail(text: str) -> str:
        ran.append(text)
        if state["fail"]:
            raise RuntimeError("nope")
        return text

    core = ScriptedCore()
    app = _protect(_fake({"fail": fail}), core)
    with _client(app) as http:
        unpaid = _post(http, _rpc("fail", {"text": "x"}))
        offer = _offer(unpaid)
        failed = _post(http, _rpc("fail", {"text": "x"}, ident=2), _auth(offer))
        state["fail"] = False
        retried = _post(http, _rpc("fail", {"text": "x"}, ident=3), _auth(offer))
    assert failed.json()["result"]["isError"] is True
    assert retried.json()["result"]["isError"] is False
    assert ran == ["x", "x"]
    assert [path for path, _body in core.calls].count("/v1/paywall/charge") == 1


def test_pt_unmarked_initialize_and_list_make_no_api_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, "sgr_testkeyvalue")

    @paid_tool(sats=10)
    def deep_search(q: str) -> str:
        return q

    core = ScriptedCore()
    app = _protect(_fake({"deep_search": deep_search, "ping": lambda: "pong"}), core)
    with _client(app) as http:
        _post(http, _rpc("ping"))
        _post(http, {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {}})
        _post(http, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert core.calls == []


def test_pt_batch_with_a_priced_tool_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, "sgr_testkeyvalue")
    ran = []

    @paid_tool(sats=10)
    def deep_search(q: str) -> str:
        ran.append(q)
        return q

    core = ScriptedCore()
    app = _protect(_fake({"deep_search": deep_search}), core)
    batch = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "deep_search", "arguments": {"q": "a"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    with _client(app) as http:
        response = _post(http, batch)
    assert response.status_code == 400
    assert response.json()["error"]["data"]["error"] == "batch_with_paid_tool"
    assert ran == []
    assert core.calls == []


def test_pt_duplicate_names_are_not_free(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, "sgr_testkeyvalue")
    ran = []

    @paid_tool(sats=10, name="same")
    def one(q: str) -> str:
        ran.append("one")
        return q

    @paid_tool(sats=5, name="same")
    def two(q: str) -> str:
        ran.append("two")
        return q

    core = ScriptedCore()
    app = _protect(_fake({"same": one}), core)
    with _client(app) as http:
        response = _post(http, _rpc("same", {"q": "a"}))
    assert response.status_code == 500
    assert response.json()["error"] == "paywall_misconfigured"
    assert ran == []
    assert core.calls == []


def test_pt_disabled_serves_the_tool_free(monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    monkeypatch.delenv(KEY_ENV, raising=False)
    ran = []

    @paid_tool(sats=10)
    def deep_search(q: str) -> str:
        ran.append(q)
        return q

    with caplog.at_level(logging.WARNING, logger="satsgate_proxy"):
        app = protect(_fake({"deep_search": deep_search}), enabled=False)
    with _client(app) as http:
        response = _post(http, _rpc("deep_search", {"q": "hi"}))
    assert response.status_code == 200
    assert response.json()["result"]["isError"] is False
    assert ran == ["hi"]
    assert "paid endpoints are served without payment" in caplog.text


def test_pt_paid_route_still_works_and_a_shared_name_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, "sgr_testkeyvalue")
    ran = []

    @paid(sats=10, name="deep_search")
    async def joke(request):
        ran.append("joke")
        return JSONResponse({"joke": "paid"})

    @paid_tool(sats=10)
    def deep_search(q: str) -> str:
        ran.append(q)
        return q

    async def endpoint(request):
        payload = await request.json()
        result = deep_search(**payload["params"].get("arguments", {}))
        return JSONResponse(
            {"jsonrpc": "2.0", "id": payload["id"], "result": {"isError": False, "content": [{"type": "text", "text": result}]}}
        )

    app = Starlette(routes=[Route("/joke", joke), Route("/mcp", endpoint, methods=["POST"])])
    core = ScriptedCore()
    protected = _protect(app, core)
    with _client(protected) as http:
        route = http.get("/joke")
        tool = _post(http, _rpc("deep_search", {"q": "hi"}))
    assert route.status_code == 402
    assert route.json()["amount_sats"] == 10
    assert tool.status_code == 500
    assert ran == []


def test_pt_real_mcp_server_charges_only_a_successful_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    built = _server()
    if built is None:
        pytest.skip("MCP Python SDK is not installed")
    server, kind = built
    monkeypatch.setenv(KEY_ENV, "sgr_testkeyvalue")
    ran = []

    @server.tool()
    @paid_tool(sats=10)
    def deep_search(q: str) -> str:
        ran.append(q)
        return f"result for {q}"

    @server.tool()
    def ping() -> str:
        ran.append("ping")
        return "pong"

    core = _Once()
    app = _http_app(server, kind)
    protected = _protect(app, core, server)
    with _client(protected) as http:
        free = _post(http, _rpc("ping"))
        opened = _post(
            http,
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
            },
            {"MCP-Protocol-Version": "2025-11-25"},
        )
        unpaid = _post(http, _rpc("deep_search", {"q": "hi"}, ident=2))
        offer = _offer(unpaid)
        paid = _post(http, _rpc("deep_search", {"q": "hi"}, ident=3), _auth(offer))
        again = _post(http, _rpc("deep_search", {"q": "hi"}, ident=4), _auth(offer))
    assert free.status_code == 200 and "pong" in free.text
    assert opened.status_code == 200
    assert paid.status_code == 200 and "result for hi" in paid.text
    assert paid.headers["cache-control"] == "no-store"
    again_body = again.json()
    structured = again_body["result"].get("structuredContent") or {}
    assert structured.get("reason") == "token_used_up" or again_body["result"]["isError"] is True
    assert ran == ["ping", "hi"]
    assert [path for path, _body in core.calls].count("/v1/paywall/charge") == 1


def test_pt_unbound_priced_name_is_not_free(monkeypatch: pytest.MonkeyPatch) -> None:
    built = _server()
    if built is None:
        pytest.skip("MCP Python SDK is not installed")
    monkeypatch.setenv(KEY_ENV, "sgr_testkeyvalue")
    ran = []

    @paid_tool(sats=10)
    def secret(q: str) -> str:
        ran.append(q)
        return q

    server, kind = built

    @server.tool()
    def ping() -> str:
        return "pong"

    core = ScriptedCore()
    protected = _protect(_http_app(server, kind), core, server)
    with _client(protected) as http:
        response = _post(http, _rpc("secret", {"q": "x"}))
    assert response.status_code == 500
    assert response.json()["error"] == "paywall_misconfigured"
    assert ran == []
    assert core.calls == []


def _server():
    """A FastMCP 1.x or MCPServer 2.x instance, or None when the SDK is not installed.

    ``import mcp`` is not enough: the repo's ``mcp/`` directory is on the path and is not the SDK.
    """
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError:
        FastMCP = None
    if FastMCP is not None:
        return FastMCP("demo", stateless_http=True, json_response=True), "v1"
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        return None
    return MCPServer("demo"), "v2"


def _http_app(server, kind: str):
    if kind == "v2":
        return server.streamable_http_app(json_response=True, stateless_http=True)
    return server.streamable_http_app()
