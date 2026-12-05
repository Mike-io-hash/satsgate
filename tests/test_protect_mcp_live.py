"""``protect`` in front of a real MCP server (SSE replies), spoken to by the real MCP client.

The older tests drive ``protect`` with Starlette's TestClient and a JSON-only MCP app. A buyer's
client opens the stream and waits for the reply, which is how ``@paid_tool`` was found to cut the
reply before it was sent. These tests run a live server and the MCP SDK client.

They run in the default job (``mcp`` 2.x, ``MCPServer``) and in the ``proxy-mcp-v1`` job
(``mcp`` 1.x, ``FastMCP``). Neither imports the repo's ``mcp/`` directory.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from typing import Any

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

import satsgate_proxy.protect as protect_module
from satsgate_proxy.protect import paid, paid_tool, protect

KEY_ENV = "SATSGATE_API_KEY"
PREIMAGE = "ab" * 32
TIMEOUT = 20


@pytest.fixture(autouse=True)
def _isolated_tools():
    protect_module._TOOLS.clear()
    yield
    protect_module._TOOLS.clear()


class ScriptedCore(httpx.AsyncBaseTransport):
    """The Satsgate API for ``protect``: one challenge, verify and charge answer. Any other host is refused."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def paths(self) -> list[str]:
        return [path for path, _body in self.calls]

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
        if request.url.path.endswith("/x402/verify"):
            return httpx.Response(200, json={"ok": True, "serve": True, "amount_usd_atomic": 10000, "nonce": "ab" * 32})
        if request.url.path.endswith("/x402/settle"):
            return httpx.Response(200, json={"ok": True}, headers={"PAYMENT-RESPONSE": "e30"})
        return httpx.Response(500, json={"ok": False, "error": "unexpected"})


class Live:
    """An ASGI app served by uvicorn on a free local port, in a thread."""

    def __init__(self, app: Any) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        asyncio.run(self.server.serve([self.sock]))

    def __enter__(self) -> Live:
        self.thread.start()
        deadline = time.monotonic() + TIMEOUT
        while not self.server.started:
            assert time.monotonic() < deadline, "the live server did not start"
            time.sleep(0.02)
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(TIMEOUT)
        self.sock.close()

    def url(self, path: str = "/mcp") -> str:
        return f"http://127.0.0.1:{self.port}{path}"


def _sdk():
    """The MCP Python SDK server class and its flavor, or a skip. ``import mcp`` alone can hit the repo's ``mcp/``."""
    try:
        from mcp.server.mcpserver import MCPServer

        return MCPServer, "v2"
    except ImportError:
        pass
    try:
        from mcp.server.fastmcp import FastMCP

        return FastMCP, "v1"
    except ImportError:
        pytest.skip("MCP Python SDK is not installed")


SHAPES = {
    "default": {},  # what the README shows: a session, replies as SSE
    "stateless_sse": {"stateless_http": True},
    "json": {"stateless_http": True, "json_response": True},  # worked before; must keep working
}


def _build(shape: str, ran: list[str], core: ScriptedCore, *, readme_form: bool = False, **options: Any):
    cls, kind = _sdk()
    shape_options = SHAPES[shape]
    server = cls("demo", **shape_options) if kind == "v1" else cls("demo")

    @server.tool()
    @paid_tool(sats=10)
    def deep_search(q: str) -> str:
        ran.append(q)
        return f"result for {q}"

    @server.tool()
    def ping() -> str:
        ran.append("ping")
        return "pong"

    app = server.streamable_http_app() if kind == "v1" else server.streamable_http_app(**shape_options)
    return protect(app, transport=core, api_url="http://127.0.0.1:9", mcp=None if readme_form else server, **options)


def _field(result: Any, camel: str, snake: str) -> Any:
    """``mcp`` 1.x names result fields in camelCase, 2.x in snake_case."""
    return getattr(result, camel) if hasattr(result, camel) else getattr(result, snake)


async def _talk(url: str) -> dict[str, Any]:
    """The real MCP client: initialize, list tools, one free call, one priced call."""
    from mcp import ClientSession

    try:
        from mcp.client.streamable_http import streamable_http_client as connect
    except ImportError:
        from mcp.client.streamable_http import streamablehttp_client as connect

    out: dict[str, Any] = {}
    async with connect(url) as streams:
        async with ClientSession(streams[0], streams[1]) as session:
            await session.initialize()
            out["tools"] = sorted(tool.name for tool in (await session.list_tools()).tools)
            free = await session.call_tool("ping", {})
            out["free"] = (_field(free, "isError", "is_error"), free.content[0].text)
            priced = await session.call_tool("deep_search", {"q": "hi"})
            out["priced"] = (_field(priced, "isError", "is_error"), _field(priced, "structuredContent", "structured_content"))
    return out


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_hf_real_client_initializes_lists_calls_free_and_gets_the_offer(
    shape: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_ENV, "sgr_test_only_key")
    ran: list[str] = []
    core = ScriptedCore()
    app = _build(shape, ran, core, readme_form=(shape == "default"))
    with Live(app) as live:
        out = asyncio.run(asyncio.wait_for(_talk(live.url()), TIMEOUT))
    assert out["tools"] == ["deep_search", "ping"]
    assert out["free"] == (False, "pong")
    is_error, structured = out["priced"]
    assert is_error is True
    assert structured["error"] == "payment_required"
    assert structured["tool"] == "deep_search"
    assert structured["lightning"]["amount_sats"] == 10
    assert ran == ["ping"], "the priced tool must not run without a payment"
    challenges = [body for path, body in core.calls if path.endswith("/challenge")]
    assert [body["resource"] for body in challenges] == ["route:deep_search"]


def _sse_json(response: httpx.Response) -> dict[str, Any]:
    if response.headers.get("content-type", "").startswith("application/json"):
        return response.json()
    for line in response.text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    raise AssertionError(f"no message in {response.text[:200]!r}")


def _open_session(http: httpx.Client, live: Live) -> dict[str, str]:
    """Raw MCP handshake over SSE. Returns the headers every later request carries."""
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    init = http.post(
        live.url(),
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
        },
    )
    assert init.status_code == 200, init.text
    assert "serverInfo" in _sse_json(init)["result"]
    headers = {**headers, "mcp-session-id": init.headers["mcp-session-id"], "mcp-protocol-version": "2025-06-18"}
    http.post(live.url(), headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    return headers


def _call_search(http: httpx.Client, live: Live, headers: dict[str, str], ident: int, params_extra: dict[str, Any] | None = None, **extra: str) -> httpx.Response:
    params: dict[str, Any] = {"name": "deep_search", "arguments": {"q": "hi"}}
    if params_extra:
        params["_meta"] = params_extra
    return http.post(
        live.url(),
        headers={**headers, **extra},
        json={"jsonrpc": "2.0", "id": ident, "method": "tools/call", "params": params},
    )


def _assert_paid_result(reply: httpx.Response, ran: list[str]) -> None:
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "no-store"
    result = _sse_json(reply)["result"]
    assert result["isError"] is False
    assert result["content"][0]["text"] == "result for hi"
    assert ran == ["hi"]


def test_hf_paid_call_over_sse_runs_the_tool_and_is_charged_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, "sgr_test_only_key")
    ran: list[str] = []
    core = ScriptedCore()
    app = _build("default", ran, core)
    with Live(app) as live, httpx.Client(timeout=TIMEOUT) as http:
        headers = _open_session(http, live)
        offer = _sse_json(_call_search(http, live, headers, 2))["result"]["structuredContent"]
        reply = _call_search(http, live, headers, 3, Authorization=f"L402 {offer['lightning']['macaroon']}:{PREIMAGE}")
    _assert_paid_result(reply, ran)
    assert core.paths().count("/v1/paywall/charge") == 1


def test_hf_usdc_payment_in_meta_runs_the_tool_over_sse_and_settles_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The x402 payment travels in ``_meta``. The middleware rewrites the body, so this is the second replay."""
    monkeypatch.setenv(KEY_ENV, "sgr_test_only_key")
    ran: list[str] = []
    core = ScriptedCore()
    app = _build("default", ran, core, usdc="test", public_url="http://127.0.0.1:9")
    payment = {"x402Version": 2, "scheme": "exact", "payload": {}}
    with Live(app) as live, httpx.Client(timeout=TIMEOUT) as http:
        headers = _open_session(http, live)
        reply = _call_search(http, live, headers, 2, {"x402/payment": payment})
    _assert_paid_result(reply, ran)
    assert core.paths().count("/v1/paywall/x402/verify") == 1
    assert core.paths().count("/v1/paywall/x402/settle") == 1
    assert core.paths().count("/v1/paywall/charge") == 0


def test_hf_disabled_protect_serves_a_priced_tool_inside_a_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """``enabled=False`` (local development) must serve the priced tool free, on ``mcp`` 1.x too."""
    monkeypatch.delenv(KEY_ENV, raising=False)
    ran: list[str] = []
    core = ScriptedCore()
    app = _build("default", ran, core, enabled=False)
    with Live(app) as live, httpx.Client(timeout=TIMEOUT) as http:
        headers = _open_session(http, live)
        reply = _call_search(http, live, headers, 2)
    assert reply.status_code == 200
    result = _sse_json(reply)["result"]
    assert result["isError"] is False
    assert result["content"][0]["text"] == "result for hi"
    assert ran == ["hi"]
    assert core.calls == []


def test_hf_free_streaming_post_route_is_not_cut_when_tools_are_priced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any streamed POST reply in an app with a priced tool went through the same buffering."""
    monkeypatch.setenv(KEY_ENV, "sgr_test_only_key")
    core = ScriptedCore()

    @paid_tool(sats=10)
    def lookup(q: str) -> str:
        return q

    async def stream(request: Request) -> StreamingResponse:
        body = await request.body()

        async def parts():
            yield b"one "
            await asyncio.sleep(0.05)
            yield b"two "
            yield f"echo={len(body)}".encode()

        return StreamingResponse(parts(), media_type="text/plain")

    app = Starlette(routes=[Route("/stream", stream, methods=["POST"])])
    app = protect(app, transport=core, api_url="http://127.0.0.1:9")
    big = json.dumps({"x": "y" * 300_000})
    with Live(app) as live, httpx.Client(timeout=TIMEOUT) as http:
        reply = http.post(live.url("/stream"), content=big, headers={"Content-Type": "application/json"})
    assert reply.status_code == 200
    assert reply.text == f"one two echo={len(big)}"
    assert core.calls == []


def test_hf_paid_route_keeps_its_402_and_paid_body_over_a_live_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ``@paid`` HTTP path does not change: 402 first, then the body of a 2xx after payment."""
    monkeypatch.setenv(KEY_ENV, "sgr_test_only_key")
    core = ScriptedCore()

    @paid(sats=10)
    async def echo(request: Request) -> JSONResponse:
        return JSONResponse({"size": len(await request.body())})

    app = Starlette(routes=[Route("/echo", echo, methods=["POST"])])
    app = protect(app, transport=core, api_url="http://127.0.0.1:9")
    big = json.dumps({"x": "y" * 300_000})
    with Live(app) as live, httpx.Client(timeout=TIMEOUT) as http:
        unpaid = http.post(live.url("/echo"), content=big, headers={"Content-Type": "application/json"})
        offer = unpaid.json()
        paid_reply = http.post(
            live.url("/echo"),
            content=big,
            headers={"Content-Type": "application/json", "Authorization": f"L402 {offer['macaroon']}:{PREIMAGE}"},
        )
    assert unpaid.status_code == 402 and offer["amount_sats"] == 10
    assert paid_reply.status_code == 200 and paid_reply.json() == {"size": len(big)}
    assert core.paths().count("/v1/paywall/charge") == 1


def _scripted_receive(messages: list[dict[str, Any]], tail: asyncio.Event):
    """Server ``receive``: the given messages, then it waits until ``tail`` is set and reports a disconnect."""
    pending = list(messages)

    async def receive() -> dict[str, Any]:
        if pending:
            return pending.pop(0)
        await tail.wait()
        return {"type": "http.disconnect"}

    return receive


def test_hf_buffered_body_is_handed_once_then_the_real_receive_decides() -> None:
    async def scenario() -> None:
        tail = asyncio.Event()
        chunks = [
            {"type": "http.request", "body": b"ab", "more_body": True},
            {"type": "http.request", "body": b"cd", "more_body": True},
            {"type": "http.request", "body": b"ef", "more_body": False},
        ]
        body, replay = await protect_module._buffer_request(_scripted_receive(chunks, tail))
        assert body == b"abcdef"
        assert await replay() == {"type": "http.request", "body": b"abcdef", "more_body": False}
        later = asyncio.ensure_future(replay())
        await asyncio.sleep(0.05)
        assert not later.done(), "the client is still connected: no disconnect may be reported"
        tail.set()
        assert await asyncio.wait_for(later, 2) == {"type": "http.disconnect"}

        forwarded = protect_module._replay(b"{}", _scripted_receive([], tail))
        assert await forwarded() == {"type": "http.request", "body": b"{}", "more_body": False}
        assert await forwarded() == {"type": "http.disconnect"}

    asyncio.run(scenario())


def test_hf_tool_ticket_comes_from_the_request_the_sdk_hands_over_and_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = protect_module.PaidSpec(sats=10, access="per_request", description=None, name="deep_search")
    stale = protect_module._Ticket(gate=None, scope={})  # the first request of a session: no tool
    admitted = protect_module._Ticket(gate=None, scope={}, tool_name="deep_search")
    other = protect_module._Ticket(gate=None, scope={}, tool_name="another_tool")
    token = protect_module._TICKET.set(stale)
    try:
        monkeypatch.setattr(protect_module, "_sdk_request_scope", lambda: {protect_module._SCOPE_TICKET: admitted})
        assert protect_module._tool_ticket(spec) is admitted
        monkeypatch.setattr(protect_module, "_sdk_request_scope", lambda: {protect_module._SCOPE_TICKET: other})
        assert protect_module._tool_ticket(spec) is None
        monkeypatch.setattr(protect_module, "_sdk_request_scope", lambda: {})
        assert protect_module._tool_ticket(spec) is None
        monkeypatch.setattr(protect_module, "_sdk_request_scope", lambda: None)
        assert protect_module._tool_ticket(spec) is None
        with pytest.raises(RuntimeError, match="protect"):
            protect_module._require_tool(spec, "deep_search")
        protect_module._TICKET.set(admitted)  # mcp 2.x: the request's own context
        assert protect_module._tool_ticket(spec) is admitted
    finally:
        protect_module._TICKET.reset(token)
