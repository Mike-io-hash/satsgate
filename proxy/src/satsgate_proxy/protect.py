"""Charge for endpoints of a Starlette or FastAPI app from inside the app.

``@paid(sats=10)`` wraps one endpoint. ``@paid_tool(sats=10)`` prices one MCP tool.
``protect(app)`` adds a middleware that gives those decorators what they need. A paid
endpoint answers 402 until the request carries a payment the Satsgate API accepts.
Then the endpoint runs, and the payment is charged only after its response is 2xx.
A priced ``tools/call`` is charged only after the tool result succeeds. The app's
router picks the endpoint, so ``include_router``, mounts and prefixes need nothing special.

Requests to endpoints without ``@paid``, and MCP messages that are not a priced
``tools/call``, are not changed, not buffered, and cost no network call.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import dataclasses
import functools
import inspect
import json
import logging
import os
import re
import secrets
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import State
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from satsgate_proxy.app import Admitted, _Notice, _json, admit_payment, settle_payment
from satsgate_proxy.config import (
    DEFAULT_RESPONSE_BYTES,
    MAX_PRICE_SATS,
    ConfigError,
    McpPolicy,
    Route,
    Settings,
    ToolPrice,
    _TOOL_NAME,
    _description,
    _parse_access,
    _routes,
    settings_from_mapping,
)
from satsgate_proxy.mcp_http import (
    FreeForward,
    PaidCall,
    Parsed,
    RpcError,
    classify,
    inspect_post,
    mcp_tool_succeeded,
    note_rejection,
    rejection_body,
    strip_x402_payment,
    x402_meta_payment,
)

log = logging.getLogger("satsgate_proxy")

API_KEY_ENV = "SATSGATE_API_KEY"
API_URL_ENV = "SATSGATE_API_URL"
PUBLIC_URL_ENV = "SATSGATE_PUBLIC_URL"
DEFAULT_API_URL = "https://api.satsgate.org"

# Settings needs an origin. protect never calls it: the app serves its own endpoints.
_UNUSED_ORIGIN = "http://satsgate-app.invalid"
_UNUSED_SECRET_ENV = "SATSGATE_PROTECT_UNUSED_SECRET"
_MARK = "__satsgate_paid__"
_GATED = "__satsgate_gated__"
_TOOL_MARK = "__satsgate_paid_tool__"
_SCOPE_TICKET = "satsgate.ticket"
_USDC = ("off", "test", "live")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]+")
_PATHSEND = "http.response.pathsend"

F = TypeVar("F", bound=Callable[..., Any])


class ProtectError(ConfigError):
    """``protect`` or ``@paid`` cannot be set up safely. Messages never contain a key."""


@dataclass(frozen=True)
class PaidSpec:
    """The price ``@paid`` puts on one endpoint."""

    sats: int
    access: str
    description: str | None
    name: str


@dataclass
class _Ticket:
    """One request seen by the middleware. The wrapper fills ``grant``."""

    gate: _Paywall | None
    scope: dict[str, Any]
    websocket: bool = False
    grant: tuple[Request, Settings, Route, Admitted] | None = None
    entered: bool = False
    tool_name: str | None = None


_TICKET: contextvars.ContextVar[_Ticket | None] = contextvars.ContextVar("satsgate_protect_ticket", default=None)


def _default_name(endpoint: Any) -> str:
    raw = str(getattr(endpoint, "__name__", "") or "endpoint")
    cleaned = _NAME_CHARS.sub("-", raw).strip("-_")[:64]
    return cleaned if cleaned and _NAME.fullmatch(cleaned) else "endpoint"


def paid(
    func: object = None,
    /,
    *,
    sats: int | None = None,
    access: str = "per_request",
    description: str | None = None,
    name: str | None = None,
) -> Callable[[F], F]:
    """Put a price on one endpoint. ``protect(app)`` must be called on the app.

    ``sats``: price of one unlock (1 to 10,000,000). ``access``: ``per_request``
    (default), ``uses:N`` or ``pass:<seconds>``, as in the proxy config.
    ``description``: text on the invoice. ``name``: the name the buyer's token is
    bound to, ``route:<name>`` (default: the function name).

    Put ``@paid`` directly above the function, below ``@app.get(...)``. The other
    order is caught at the first request and answered with a 500, never served free.
    """
    if func is not None:
        raise TypeError("use @paid(sats=N), with the price in sats")
    if isinstance(sats, bool) or not isinstance(sats, int) or not 1 <= sats <= MAX_PRICE_SATS:
        raise ProtectError(f"@paid sats must be an integer from 1 to {MAX_PRICE_SATS}")
    try:
        _parse_access(access)
        cleaned = _description(description)
    except ConfigError as exc:
        raise ProtectError(f"@paid {exc}") from exc
    if name is not None and (not isinstance(name, str) or not _NAME.fullmatch(name)):
        raise ProtectError("@paid name must be 1 to 64 letters, digits, - or _, starting with a letter or digit")

    def wrap(endpoint: F) -> F:
        if not inspect.isfunction(endpoint):
            raise ProtectError("@paid goes directly on the endpoint function")
        if inspect.isgeneratorfunction(endpoint) or inspect.isasyncgenfunction(endpoint):
            raise ProtectError("@paid does not work on generator endpoints. Return the whole response instead.")
        if getattr(endpoint, _MARK, None) is not None:
            raise ProtectError(f"@paid is used twice on {endpoint.__qualname__!r}")
        spec = PaidSpec(sats=sats, access=access, description=cleaned, name=name or _default_name(endpoint))
        is_async = inspect.iscoroutinefunction(endpoint)
        owner = (getattr(endpoint, "__module__", ""), endpoint.__qualname__)

        @functools.wraps(endpoint)
        async def gated(*args: Any, **kwargs: Any) -> Any:
            ticket = _TICKET.get()
            if ticket is None:
                raise RuntimeError(
                    f"{endpoint.__qualname__} has @paid but protect(app) is not active for this request. "
                    f"Call protect(app). In unit tests, call {endpoint.__qualname__}.__wrapped__ instead."
                )
            if ticket.websocket:
                raise RuntimeError("@paid works on HTTP endpoints only")
            if ticket.gate is not None and not ticket.entered:
                ticket.entered = True
                outcome = await ticket.gate.admit(ticket, spec, owner)
                if isinstance(outcome, Response):
                    return outcome
            if is_async:
                return await endpoint(*args, **kwargs)
            return await run_in_threadpool(endpoint, *args, **kwargs)

        # Only the original carries _MARK alone. If the router ever calls it, @paid was
        # put above the route decorator and the middleware answers 500.
        setattr(endpoint, _MARK, spec)
        setattr(gated, _MARK, spec)
        setattr(gated, _GATED, True)
        return gated  # type: ignore[return-value]

    return wrap


class _ToolReg:
    """One priced tool name in this process. A second function with the same name conflicts."""

    __slots__ = ("conflict", "origin", "spec", "wrapper")

    def __init__(self, spec: PaidSpec, origin: int, wrapper: Callable[..., Any]) -> None:
        self.spec = spec
        self.origin = origin
        self.wrapper = wrapper
        self.conflict = False


_TOOLS: dict[str, _ToolReg] = {}


def _remember_tool(spec: PaidSpec, origin: int, wrapper: Callable[..., Any]) -> None:
    current = _TOOLS.get(spec.name)
    if current is None:
        _TOOLS[spec.name] = _ToolReg(spec, origin, wrapper)
        return
    if current.origin != origin:
        current.conflict = True
        return
    current.spec = spec
    current.wrapper = wrapper


def _spec_of(fn: object) -> PaidSpec | None:
    seen: set[int] = set()
    current = fn
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        mark = getattr(current, _TOOL_MARK, None)
        if isinstance(mark, PaidSpec):
            return mark
        current = getattr(current, "__wrapped__", None)
    return None


def _sdk_request_scope() -> dict[str, Any] | None:
    """The scope of the HTTP request the MCP SDK is answering, when it keeps one (``mcp`` 1.x)."""
    try:
        from mcp.server.lowlevel.server import request_ctx

        scope = getattr(request_ctx.get().request, "scope", None)
    except (ImportError, LookupError, AttributeError):
        return None
    return scope if isinstance(scope, dict) else None


def _tool_ticket(spec: PaidSpec) -> _Ticket | None:
    """The ticket of the request that admitted this tool call, or None.

    ``mcp`` 2.x runs the tool in the request's own context. ``mcp`` 1.x runs a session's tools in
    the task that opened the session, so the context variable still holds the first request's ticket.
    There the middleware leaves the ticket on the request scope, which the SDK hands to the tool.
    """
    ticket = _TICKET.get()
    if ticket is not None and ticket.tool_name == spec.name:
        return ticket
    scope = _sdk_request_scope()
    found = scope.get(_SCOPE_TICKET) if scope is not None else None
    if isinstance(found, _Ticket) and found.tool_name == spec.name:
        return found
    return None


def _require_tool(spec: PaidSpec, qualname: str) -> None:
    if _tool_ticket(spec) is None:
        raise RuntimeError(
            f"{qualname} has @paid_tool but protect() is not active for this call. "
            "Call protect() on the MCP HTTP app. A priced tool does not run over stdio."
        )


def paid_tool(
    func: object = None,
    /,
    *,
    sats: int | None = None,
    access: str = "per_request",
    description: str | None = None,
    name: str | None = None,
) -> Callable[[F], F]:
    """Put a price on one MCP tool. ``protect`` must wrap the tool's HTTP app.

    ``sats``: price of one successful call (1 to 10,000,000). ``access``: ``per_request``
    (default), ``uses:N`` or ``pass:<seconds>``, as in the proxy config.
    ``description``: text on the invoice. ``name``: the name the buyer's token is
    bound to, ``route:<name>`` (default: the function name).

    Put ``@paid_tool`` directly above the function, below ``@mcp.tool()``. A call
    with no active ``protect`` — including stdio — raises and does not run the function.
    """
    if func is not None:
        raise TypeError("use @paid_tool(sats=N), with the price in sats")
    if isinstance(sats, bool) or not isinstance(sats, int) or not 1 <= sats <= MAX_PRICE_SATS:
        raise ProtectError(f"@paid_tool sats must be an integer from 1 to {MAX_PRICE_SATS}")
    try:
        _parse_access(access)
        cleaned = _description(description)
    except ConfigError as exc:
        raise ProtectError(f"@paid_tool {exc}") from exc
    if name is not None and (not isinstance(name, str) or not _TOOL_NAME.fullmatch(name)):
        raise ProtectError("@paid_tool name must be 1 to 128 letters, digits, dot, underscore or hyphen")

    def wrap(endpoint: F) -> F:
        if not inspect.isfunction(endpoint):
            raise ProtectError("@paid_tool goes directly on the tool function")
        if inspect.isgeneratorfunction(endpoint) or inspect.isasyncgenfunction(endpoint):
            raise ProtectError("@paid_tool does not work on generator tools. Return the whole result instead.")
        if getattr(endpoint, _TOOL_MARK, None) is not None:
            raise ProtectError(f"@paid_tool is used twice on {endpoint.__qualname__!r}")
        tool_name = name or getattr(endpoint, "__name__", "")
        if not isinstance(tool_name, str) or not _TOOL_NAME.fullmatch(tool_name):
            raise ProtectError("@paid_tool name must be 1 to 128 letters, digits, dot, underscore or hyphen")
        spec = PaidSpec(sats=sats, access=access, description=cleaned, name=tool_name)
        is_async = inspect.iscoroutinefunction(endpoint)
        qualname = endpoint.__qualname__

        if is_async:

            @functools.wraps(endpoint)
            async def gated(*args: Any, **kwargs: Any) -> Any:
                _require_tool(spec, qualname)
                return await endpoint(*args, **kwargs)

        else:

            @functools.wraps(endpoint)
            def gated(*args: Any, **kwargs: Any) -> Any:
                _require_tool(spec, qualname)
                return endpoint(*args, **kwargs)

        # The original carries the mark too, so a server that stored it still prices the tool.
        # The "used twice" check reads the mark on whatever object the decorator receives.
        setattr(endpoint, _TOOL_MARK, spec)
        setattr(gated, _TOOL_MARK, spec)
        _remember_tool(spec, id(endpoint), gated)
        return gated  # type: ignore[return-value]

    return wrap


def _is_starlette(app: Any) -> bool:
    return isinstance(getattr(app, "user_middleware", None), list) and hasattr(getattr(app, "router", None), "routes")


def _is_mcp_server(app: Any) -> bool:
    if _is_starlette(app):
        return False
    return callable(getattr(app, "streamable_http_app", None)) or callable(getattr(app, "streamable_http", None))


def _open_streamable(server: Any) -> Any:
    opener = getattr(server, "streamable_http_app", None)
    if not callable(opener):
        opener = getattr(server, "streamable_http", None)
    if not callable(opener):
        raise TypeError("protect() takes a Starlette or FastAPI app, or a FastMCP or MCPServer")
    opened = opener()
    if not _is_starlette(opened):
        raise TypeError("protect() takes a Starlette or FastAPI app, or a FastMCP or MCPServer")
    return opened


def protect(
    app: Any,
    *,
    enabled: bool = True,
    usdc: str = "off",
    public_url: str | None = None,
    api_url: str | None = None,
    trusted_proxies: str | list[str] | None = None,
    max_response_bytes: int = DEFAULT_RESPONSE_BYTES,
    transport: httpx.AsyncBaseTransport | None = None,
    mcp: Any = None,
) -> Any:
    """Charge for the ``@paid`` endpoints and ``@paid_tool`` tools of an app. Returns the app.

    Reads the restricted key from ``SATSGATE_API_KEY`` (``satsgate init`` writes it
    to ``.env``) and raises here, before the app serves anything, when it is missing
    or is not a restricted ``sgr_`` key. ``enabled=False`` serves paid endpoints and
    priced tools for free, for local development only.

    Pass a FastMCP or MCPServer and this calls ``streamable_http_app()`` (or
    ``streamable_http()``). If that app is already built, pass it and ``mcp=server``.
    ``usdc``: ``off`` (default), ``test`` (Base Sepolia) or ``live`` (Base). USDC needs
    the app's public URL (``public_url`` or ``SATSGATE_PUBLIC_URL``). ``api_url``
    defaults to ``SATSGATE_API_URL``, then the public Satsgate API. A paid response
    is held in memory until it is charged: ``max_response_bytes`` caps it.
    ``transport`` carries the calls to the Satsgate API (tests).
    """
    server = mcp
    if _is_mcp_server(app):
        server = app
        app = _open_streamable(server)
    if not _is_starlette(app):
        raise TypeError("protect() takes a Starlette or FastAPI app, or a FastMCP or MCPServer")
    if getattr(app, "middleware_stack", None) is not None:
        raise RuntimeError("call protect() before the app starts")
    if any(getattr(item, "cls", None) is _Paywall for item in app.user_middleware):
        raise ProtectError("protect() was already called on this app")
    settings: Settings | None = None
    if enabled:
        settings = _base_settings(
            public_url=public_url,
            api_url=api_url,
            trusted_proxies=trusted_proxies,
            max_response_bytes=max_response_bytes,
            usdc=usdc,
        )
    else:
        log.warning("satsgate protect is disabled: paid endpoints are served without payment")
    # Innermost: the app's own middleware (CORS, compression, logging) also wraps the 402.
    app.user_middleware.append(
        Middleware(_Paywall, settings=settings, usdc=usdc, transport=transport, mcp_server=server)
    )
    return app


def _base_settings(
    *,
    public_url: str | None,
    api_url: str | None,
    trusted_proxies: str | list[str] | None,
    max_response_bytes: int,
    usdc: str,
) -> Settings:
    key = (os.environ.get(API_KEY_ENV) or "").strip()
    if not key:
        raise ProtectError(
            f"{API_KEY_ENV} is not set. It is the restricted sgr_ key that satsgate init writes to .env. "
            "Set it in the app's environment, or pass enabled=False for local development."
        )
    if not key.startswith("sgr_") or len(key) < 12:
        raise ProtectError(f"{API_KEY_ENV} must be a restricted sgr_ key. Never give the app the account key.")
    if usdc not in _USDC:
        raise ProtectError("usdc must be off, test, or live")
    public = (public_url or os.environ.get(PUBLIC_URL_ENV) or "").strip()
    if usdc != "off" and not public:
        raise ProtectError(f"USDC needs the public URL of the app. Pass public_url= or set {PUBLIC_URL_ENV}.")
    server: dict[str, object] = {}
    if public:
        server["public_base"] = public
    if trusted_proxies is not None:
        server["trusted_proxies"] = trusted_proxies
    data: dict[str, object] = {
        "core": {
            "base_url": (api_url or os.environ.get(API_URL_ENV) or DEFAULT_API_URL).strip(),
            "api_key_env": API_KEY_ENV,
        },
        "upstream": {"base_url": _UNUSED_ORIGIN},
        "origin": {"secret_env": _UNUSED_SECRET_ENV},
        "server": server,
        "limits": {"max_response_bytes": max_response_bytes},
        "routes": [_route_mapping(PaidSpec(1, "per_request", None, "satsgate-protect"), usdc)],
    }
    # The key comes from the environment above. The unused origin secret never leaves memory.
    environ = {API_KEY_ENV: key, _UNUSED_SECRET_ENV: secrets.token_hex(32)}
    try:
        settings = settings_from_mapping(data, environ=environ)
    except ConfigError as exc:
        raise ProtectError(str(exc)) from exc
    return dataclasses.replace(settings, routes=())


def _route_mapping(spec: PaidSpec, usdc: str) -> dict[str, object]:
    item: dict[str, object] = {
        "name": spec.name,
        "methods": ["GET"],
        "path_regex": "^/$",
        "price_sats": spec.sats,
        "access": spec.access,
        "scope": "route",
    }
    if spec.description is not None:
        item["description"] = spec.description
    if usdc != "off":
        item["x402"] = True
        item["x402_mode"] = usdc
    return item


class _Engine:
    """What the proxy's payment functions read from ``request.app.state``. One per event loop."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None) -> None:
        self.state = State()
        self.state.settings = settings
        self.state.http = httpx.AsyncClient(transport=transport, follow_redirects=False)

    async def aclose(self) -> None:
        await self.state.http.aclose()


def _misplaced(endpoint: object) -> bool:
    return getattr(endpoint, _MARK, None) is not None and not getattr(endpoint, _GATED, False)


def _paid_start(message: dict[str, Any], extra: tuple[tuple[str, str], ...]) -> dict[str, Any]:
    headers = [(name, value) for name, value in message.get("headers", []) if name.lower() != b"cache-control"]
    headers.append((b"cache-control", b"no-store"))
    for name, value in extra:
        if name and value and "\r" not in value and "\n" not in value:
            headers.append((name.lower().encode("latin-1"), value.encode("latin-1")))
    return {**message, "headers": headers}


class _Paywall:
    """Innermost middleware. Gives each request a ticket and charges paid 2xx responses."""

    def __init__(
        self,
        app: Any,
        *,
        settings: Settings | None,
        usdc: str,
        transport: httpx.AsyncBaseTransport | None,
        mcp_server: Any = None,
    ) -> None:
        self.app = app
        self.settings = settings
        self.usdc = usdc
        self.transport = transport
        self._engines: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, _Engine] = weakref.WeakKeyDictionary()
        self._routes: dict[PaidSpec, Route] = {}
        self._owners: dict[str, tuple[Any, ...]] = {}
        self._bound: dict[str, PaidSpec] = {}
        self._watch = False
        self._bind_tools(mcp_server)

    def _engine(self) -> _Engine:
        # Serverless runtimes may skip lifespan or use a new loop: one client per loop, made on first use.
        loop = asyncio.get_running_loop()
        engine = self._engines.get(loop)
        if engine is None:
            if self.settings is None:
                raise RuntimeError("satsgate protect is disabled")
            engine = _Engine(self.settings, self.transport)
            self._engines[loop] = engine
        return engine

    def _route(self, spec: PaidSpec) -> Route:
        route = self._routes.get(spec)
        if route is None:
            route = _routes([_route_mapping(spec, self.usdc)])[0]
            self._routes[spec] = route
        return route

    async def admit(self, ticket: _Ticket, spec: PaidSpec, owner: tuple[str, str]) -> Response | None:
        """Called by the ``@paid`` wrapper, after routing, before the endpoint runs."""
        known = self._owners.setdefault(spec.name, owner)
        if known != owner:
            log.error(
                "two @paid endpoints are named %r (%s and %s). Pass name= to @paid on one of them.",
                spec.name,
                ".".join(known),
                ".".join(owner),
            )
            return _json(500, "paywall_misconfigured")
        engine = self._engine()
        route = self._route(spec)
        engine_scope = dict(ticket.scope)
        engine_scope["app"] = engine
        engine_scope["state"] = {}
        request = Request(engine_scope)
        outcome = await admit_payment(request, engine.state.settings, route)
        if isinstance(outcome, Response):
            return outcome
        ticket.grant = (request, engine.state.settings, route, outcome)
        extensions = ticket.scope.get("extensions")
        if isinstance(extensions, dict) and _PATHSEND in extensions:
            # A paid response must pass through send() so it can be held until charged.
            ticket.scope["extensions"] = {key: value for key, value in extensions.items() if key != _PATHSEND}
        return None

    async def _lifespan(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        async def watched() -> dict[str, Any]:
            message = await receive()
            if message.get("type") == "lifespan.shutdown":
                engine = self._engines.pop(asyncio.get_running_loop(), None)
                if engine is not None:
                    await engine.aclose()
            return message

        await self.app(scope, watched, send)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        kind = scope["type"]
        if kind == "lifespan":
            await self._lifespan(scope, receive, send)
            return
        if kind not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        gate = self if self.settings is not None else None
        ticket = _Ticket(gate=gate, scope=scope, websocket=kind == "websocket")
        token = _TICKET.set(ticket)
        try:
            if kind == "websocket":
                await self.app(scope, receive, send)
            else:
                await self._http(ticket, scope, receive, send)
        finally:
            _TICKET.reset(token)

    def _bind_tools(self, server: Any) -> None:
        """Remember which priced tools belong to this app. Other apps do not inherit them."""
        if server is None:
            if not _TOOLS:
                return
            self._watch = True
            for name, reg in _TOOLS.items():
                if not reg.conflict:
                    self._bound[name] = reg.spec
            return
        self._watch = True
        for tool_name, fn in _iter_server_tools(server):
            spec = _spec_of(fn)
            if spec is None:
                reg = _TOOLS.get(tool_name)
                if reg is not None and not reg.conflict:
                    spec = reg.spec
            if spec is None:
                continue
            self._bound[tool_name] = spec
            if tool_name != spec.name:
                self._bound.setdefault(spec.name, spec)

    def _tool_route(self, spec: PaidSpec) -> Route:
        route = self._routes.get(spec)
        if route is None:
            access = _parse_access(spec.access)
            x402_on = self.usdc != "off"
            route = Route(
                name=spec.name,
                methods=frozenset({"POST"}),
                pattern=re.compile(r".*"),
                price_sats=spec.sats,
                access=access,
                scope="route",
                resource=f"route:{spec.name}",
                description=spec.description,
                x402=x402_on,
                x402_mode=self.usdc if x402_on else "",
            )
            self._routes[spec] = route
        return route

    def _policy(self) -> McpPolicy:
        items: list[tuple[str, ToolPrice]] = []
        for name, spec in self._bound.items():
            reg = _TOOLS.get(spec.name)
            if reg is not None and reg.conflict:
                continue
            items.append(
                (
                    name,
                    ToolPrice(
                        free=False,
                        price_sats=spec.sats,
                        access=_parse_access(spec.access),
                        description=spec.description,
                    ),
                )
            )
        free = ToolPrice(free=True, price_sats=0, access=None, description=None)
        return McpPolicy(signal="in_band", default=free, tools=tuple(items), paid=(), literal_path="/mcp")

    def _tool_status(self, name: str) -> str:
        reg = _TOOLS.get(name)
        bound = self._bound.get(name)
        if reg is not None and reg.conflict:
            return "conflict"
        if bound is not None:
            bound_reg = _TOOLS.get(bound.name)
            if bound_reg is not None and bound_reg.conflict:
                return "conflict"
            return "paid"
        if reg is not None:
            return "unbound"
        return "free"

    def _claim_tool(self, spec: PaidSpec) -> Response | None:
        reg = _TOOLS.get(spec.name)
        origin: Any = reg.origin if reg is not None else spec.name
        owner = ("tool", origin)
        known = self._owners.setdefault(spec.name, owner)
        if known != owner:
            log.error("a priced tool and another price share the name %r. Pass name= on one of them.", spec.name)
            return _json(500, "paywall_misconfigured")
        return None

    async def _http(self, ticket: _Ticket, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if self._watch and _might_be_mcp(scope):
            body, replay = await _buffer_request(receive)
            handled = await self._mcp(ticket, scope, body, receive, send)
            if handled:
                return
            receive = replay
        await self._http_route(ticket, scope, receive, send)

    async def _mcp(
        self,
        ticket: _Ticket,
        scope: dict[str, Any],
        body: bytes,
        receive: Any,
        send: Any,
    ) -> bool:
        decision = self._classify_mcp(scope, body)
        if decision is None:
            return False
        kind = decision[0]
        if kind == "pass":
            return False
        if kind == "misconfigured":
            await _send_response(_json(500, "paywall_misconfigured"), scope, send)
            return True
        if kind == "reject":
            error = decision[1]
            assert isinstance(error, RpcError)
            note_rejection(error)
            await _send_response(
                JSONResponse(rejection_body(error), status_code=400, headers={"Cache-Control": "no-store"}),
                scope,
                send,
            )
            return True
        spec, call, forward, has_meta, meta = decision[1:]
        assert isinstance(spec, PaidSpec) and isinstance(call, PaidCall)
        if self.settings is None:
            ticket.tool_name = spec.name
            scope[_SCOPE_TICKET] = ticket
            return False
        claimed = self._claim_tool(spec)
        if claimed is not None:
            await _send_response(claimed, scope, send)
            return True
        notice = _Notice(call.tool_name, call.request_id)
        if has_meta and (_has_header(scope, "payment-signature") or _has_l402(scope)):
            await _send_response(_json(400, "one_rail_only", notice), scope, send)
            return True
        if has_meta and not isinstance(meta, dict):
            await _send_response(_json(400, "bad_signature", notice), scope, send)
            return True
        engine = self._engine()
        route = self._tool_route(spec)
        admit_scope = _engine_scope(scope, engine)
        if has_meta and isinstance(meta, dict):
            encoded = base64.standard_b64encode(
                json.dumps(meta, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).decode("ascii")
            admit_scope = _with_header(admit_scope, "payment-signature", encoded)
            forward = strip_x402_payment(forward)
        request = Request(admit_scope)
        outcome = await admit_payment(request, engine.state.settings, route, notice=notice)
        if isinstance(outcome, Response):
            await _send_response(outcome, scope, send)
            return True
        ticket.grant = (request, engine.state.settings, route, outcome)
        ticket.tool_name = spec.name
        scope[_SCOPE_TICKET] = ticket
        extensions = scope.get("extensions")
        if isinstance(extensions, dict) and _PATHSEND in extensions:
            scope["extensions"] = {key: value for key, value in extensions.items() if key != _PATHSEND}
        replay_scope = scope
        if forward != body:
            replay_scope = _with_content_length(scope, len(forward))
        await self._hold_tool(
            ticket,
            replay_scope,
            _replay(forward, receive),
            send,
            notice,
            call.request_id,
        )
        return True

    def _classify_mcp(self, scope: dict[str, Any], body: bytes) -> tuple | None:
        content_types, accepts = _header_lists(scope)
        raw = list(scope.get("headers") or [])
        inspected = inspect_post(body, content_types=content_types, accepts=accepts, raw_headers=raw)
        if not isinstance(inspected, Parsed):
            inspected = _lenient_parsed(body)
            if inspected is None:
                return None
            names = _call_names(inspected)
            if not names or all(self._tool_status(name) == "free" for name in names):
                return None
        names = _call_names(inspected)
        for name in names:
            if self._tool_status(name) in {"conflict", "unbound"}:
                log.error("priced tool %r is not configured on this app. Nothing is served free.", name)
                return ("misconfigured",)
        try:
            outcome = classify(inspected, self._policy(), "tool")
        except Exception:
            if any(self._tool_status(name) != "free" for name in names):
                log.error("priced tool call could not be classified. Nothing is served free.")
                return ("misconfigured",)
            return None
        if isinstance(outcome, RpcError):
            return ("reject", outcome)
        if isinstance(outcome, FreeForward) or not isinstance(outcome, PaidCall):
            return None
        spec = self._bound.get(outcome.tool_name)
        if spec is None:
            return ("misconfigured",)
        forward = body
        has_meta = False
        meta: object = None
        if not inspected.batch:
            has_meta, meta = x402_meta_payment(inspected.messages[0])
            if has_meta:
                forward = strip_x402_payment(body)
        return ("paid", spec, outcome, forward, has_meta, meta)

    async def _hold_tool(
        self,
        ticket: _Ticket,
        scope: dict[str, Any],
        receive: Any,
        send: Any,
        notice: _Notice,
        request_id: object,
    ) -> None:
        held: dict[str, Any] | None = None
        content = bytearray()
        mode = "undecided"

        async def guarded(message: dict[str, Any]) -> None:
            nonlocal held, mode
            kind = message.get("type")
            if mode == "drop":
                return
            if mode == "undecided":
                if kind != "http.response.start":
                    await send(message)
                    return
                mode = "hold"
                held = message
                return
            if kind != "http.response.body":
                log.warning("paid tool response used %s. Nothing is charged.", kind)
                mode = "drop"
                await _send_response(_json(502, "paywall_unavailable", notice), scope, send)
                return
            if held is None or ticket.grant is None:
                raise RuntimeError("paid tool response without a payment")
            content.extend(message.get("body", b""))
            settings = ticket.grant[1]
            if len(content) > settings.max_response_bytes:
                log.warning("paid tool response too large. Nothing is charged.")
                mode = "drop"
                await _send_response(_json(502, "upstream_response_too_large", notice), scope, send)
                return
            if message.get("more_body", False):
                return
            mode = "drop"
            await self._finish_tool(ticket, held, bytes(content), scope, send, notice, request_id)

        await self.app(scope, receive, guarded)

    async def _finish_tool(
        self,
        ticket: _Ticket,
        start: dict[str, Any],
        content: bytes,
        scope: dict[str, Any],
        send: Any,
        notice: _Notice,
        request_id: object,
    ) -> None:
        if ticket.grant is None:
            raise RuntimeError("paid tool response without a payment")
        request, settings, route, admitted = ticket.grant
        # ASGI header names are bytes. mcp_tool_succeeded compares them as text.
        headers = _text_headers(start.get("headers"))
        status = int(start.get("status", 500))
        if mcp_tool_succeeded(status, headers, content, request_id):
            settled = await settle_payment(request, settings, route, admitted, notice=notice)
            if isinstance(settled, Response):
                await _send_response(settled, scope, send)
                return
            await send(_paid_start(start, settled))
        else:
            await send(start)
        await send({"type": "http.response.body", "body": content, "more_body": False})

    async def _http_route(self, ticket: _Ticket, scope: dict[str, Any], receive: Any, send: Any) -> None:
        held: dict[str, Any] | None = None
        body = bytearray()
        mode = "undecided"  # pass | hold | drop

        async def guarded(message: dict[str, Any]) -> None:
            nonlocal held, mode
            kind = message.get("type")
            if mode == "pass":
                await send(message)
                return
            if mode == "drop":
                return
            if mode == "undecided":
                if kind != "http.response.start":
                    await send(message)
                    return
                if ticket.grant is None:
                    if _misplaced(scope.get("endpoint")):
                        log.error("@paid is above the route decorator. Put @paid directly above the function.")
                        mode = "drop"
                        await _send_response(_json(500, "paywall_misconfigured"), scope, send)
                        return
                    mode = "pass"
                    await send(message)
                    return
                mode = "hold"
                held = message
                return
            if kind != "http.response.body":
                log.warning("paid response used %s. Nothing is charged.", kind)
                mode = "drop"
                await _send_response(_json(502, "paywall_unavailable"), scope, send)
                return
            if held is None or ticket.grant is None:
                raise RuntimeError("paid response without a payment")
            body.extend(message.get("body", b""))
            settings = ticket.grant[1]
            if len(body) > settings.max_response_bytes:
                log.warning("paid response too large. Nothing is charged.")
                mode = "drop"
                await _send_response(_json(502, "upstream_response_too_large"), scope, send)
                return
            if message.get("more_body", False):
                return
            mode = "drop"
            await self._finish(ticket, held, bytes(body), scope, send)

        await self.app(scope, receive, guarded)

    async def _finish(
        self, ticket: _Ticket, start: dict[str, Any], content: bytes, scope: dict[str, Any], send: Any
    ) -> None:
        if ticket.grant is None:
            raise RuntimeError("paid response without a payment")
        request, settings, route, admitted = ticket.grant
        status = int(start.get("status", 500))
        extra: tuple[tuple[str, str], ...] = ()
        if 200 <= status < 300:
            settled = await settle_payment(request, settings, route, admitted)
            if isinstance(settled, Response):
                await _send_response(settled, scope, send)
                return
            extra = settled
        await send(_paid_start(start, extra) if 200 <= status < 300 else start)
        await send({"type": "http.response.body", "body": content, "more_body": False})


async def _send_response(response: Response, scope: dict[str, Any], send: Any) -> None:
    async def nothing() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    await response(scope, nothing, send)


def _might_be_mcp(scope: dict[str, Any]) -> bool:
    if str(scope.get("method", "")).upper() != "POST":
        return False
    path = str(scope.get("path", "") or "")
    content_types, _accepts = _header_lists(scope)
    for value in content_types:
        if value.split(";", 1)[0].strip().lower() == "application/json":
            return True
    trimmed = path.rstrip("/") or "/"
    return trimmed == "/mcp" or trimmed.endswith("/mcp")


def _header_lists(scope: dict[str, Any]) -> tuple[list[str], list[str]]:
    content_types: list[str] = []
    accepts: list[str] = []
    for name, value in scope.get("headers") or []:
        key = name.decode("latin-1").lower() if isinstance(name, (bytes, bytearray)) else str(name).lower()
        text = value.decode("latin-1") if isinstance(value, (bytes, bytearray)) else str(value)
        if key == "content-type":
            content_types.append(text)
        elif key == "accept":
            accepts.append(text)
    return content_types, accepts


def _text_headers(raw: object) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for item in raw or []:
        if not isinstance(item, (tuple, list)) or len(item) < 2:
            continue
        name, value = item[0], item[1]
        if isinstance(name, (bytes, bytearray)):
            name = name.decode("latin-1")
        else:
            name = str(name)
        if isinstance(value, (bytes, bytearray)):
            value = value.decode("latin-1")
        else:
            value = str(value)
        pairs.append((name, value))
    return pairs


def _lenient_parsed(body: bytes) -> Parsed | None:
    """A JSON-RPC body when the MCP header checks do not apply. None if it is not JSON-RPC."""
    try:
        text = body.decode("utf-8")
        if text == "" or text.startswith("\ufeff"):
            return None
        parsed = json.loads(text)
    except (UnicodeError, ValueError):
        return None
    if isinstance(parsed, dict):
        ident = parsed.get("id")
        request_id = ident if isinstance(ident, (str, int)) and not isinstance(ident, bool) else None
        return Parsed(messages=(parsed,), batch=False, request_id=request_id, version=None)
    if isinstance(parsed, list) and parsed and all(isinstance(item, dict) for item in parsed):
        return Parsed(messages=tuple(parsed), batch=True, request_id=None, version=None)
    return None


def _has_header(scope: dict[str, Any], name: str) -> bool:
    for key, value in scope.get("headers") or []:
        if _header_key(key) != name:
            continue
        text = value.decode("latin-1") if isinstance(value, (bytes, bytearray)) else str(value)
        if text.strip():
            return True
    return False


def _has_l402(scope: dict[str, Any]) -> bool:
    for key, value in scope.get("headers") or []:
        if _header_key(key) != "authorization":
            continue
        text = value.decode("latin-1") if isinstance(value, (bytes, bytearray)) else str(value)
        scheme = text.split(None, 1)[0].lower() if text.split(None, 1) else ""
        if scheme in {"l402", "lsat"}:
            return True
    return False


def _call_names(parsed: Parsed) -> list[str]:
    names: list[str] = []
    for message in parsed.messages:
        if message.get("method") != "tools/call":
            continue
        params = message.get("params")
        if isinstance(params, dict) and isinstance(params.get("name"), str):
            names.append(params["name"])
    return names


def _iter_server_tools(server: Any):
    managers = []
    for attr in ("_tool_manager", "tool_manager"):
        manager = getattr(server, attr, None)
        if manager is not None:
            managers.append(manager)
    seen: set[int] = set()
    for manager in managers:
        tools = getattr(manager, "_tools", None)
        if tools is None:
            tools = getattr(manager, "tools", None)
        items: list[tuple[object, object]] = []
        if isinstance(tools, dict):
            items = list(tools.items())
        elif isinstance(tools, list):
            items = [(getattr(tool, "name", None), tool) for tool in tools]
        for name, tool in items:
            fn = None
            for attr in ("fn", "func", "function"):
                candidate = getattr(tool, attr, None)
                if callable(candidate):
                    fn = candidate
                    break
            tool_name = name if isinstance(name, str) and name else getattr(tool, "name", None)
            if not isinstance(tool_name, str) or fn is None or id(fn) in seen:
                continue
            seen.add(id(fn))
            yield tool_name, fn


def _engine_scope(scope: dict[str, Any], engine: _Engine) -> dict[str, Any]:
    copied = dict(scope)
    copied["app"] = engine
    copied["state"] = {}
    return copied


def _with_header(scope: dict[str, Any], name: str, value: str) -> dict[str, Any]:
    headers = [(key, item) for key, item in scope.get("headers") or [] if _header_key(key) != name.lower()]
    headers.append((name.lower().encode("latin-1"), value.encode("latin-1")))
    copied = dict(scope)
    copied["headers"] = headers
    return copied


def _with_content_length(scope: dict[str, Any], length: int) -> dict[str, Any]:
    headers = [(key, item) for key, item in scope.get("headers") or [] if _header_key(key) != "content-length"]
    headers.append((b"content-length", str(length).encode("ascii")))
    copied = dict(scope)
    copied["headers"] = headers
    return copied


def _header_key(name: object) -> str:
    if isinstance(name, (bytes, bytearray)):
        return name.decode("latin-1").lower()
    return str(name).lower()


async def _buffer_request(receive: Any) -> tuple[bytes, Any]:
    chunks: list[bytes] = []
    while True:
        message = await receive()
        if message.get("type") != "http.request":
            break
        chunks.append(message.get("body", b""))
        if not message.get("more_body", False):
            break
    return b"".join(chunks), _replay(b"".join(chunks), receive)


def _replay(body: bytes, receive: Any) -> Any:
    """Hand ``body`` once, then defer to the server's own ``receive``.

    That call waits until the client really disconnects. A streaming (SSE) response
    listens for it, so answering ``http.disconnect`` here would cut every MCP reply.
    """
    sent = False

    async def replayed() -> dict[str, Any]:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replayed


__all__ = ["PaidSpec", "ProtectError", "paid", "paid_tool", "protect"]
