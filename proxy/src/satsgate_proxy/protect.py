"""Charge for endpoints of a Starlette or FastAPI app from inside the app.

``@paid(sats=10)`` wraps one endpoint. ``protect(app)`` adds a middleware that
gives the wrapper what it needs. A paid endpoint answers 402 until the request
carries a payment the Satsgate API accepts. Then the endpoint runs, and the payment
is charged only after its response is 2xx. The app's router picks the endpoint, so
``include_router``, mounts and prefixes need nothing special.

Requests to endpoints without ``@paid`` are not changed, not buffered, and cost
no network call.
"""

from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import functools
import inspect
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
from starlette.responses import Response

from satsgate_proxy.app import Admitted, _json, admit_payment, settle_payment
from satsgate_proxy.config import (
    DEFAULT_RESPONSE_BYTES,
    MAX_PRICE_SATS,
    ConfigError,
    Route,
    Settings,
    _description,
    _parse_access,
    _routes,
    settings_from_mapping,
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
) -> Any:
    """Charge for the ``@paid`` endpoints of a Starlette or FastAPI app. Returns the same app.

    Reads the restricted key from ``SATSGATE_API_KEY`` (``satsgate init`` writes it
    to ``.env``) and raises here, before the app serves anything, when it is missing
    or is not a restricted ``sgr_`` key. ``enabled=False`` serves paid endpoints for
    free, for local development only.

    ``usdc``: ``off`` (default), ``test`` (Base Sepolia) or ``live`` (Base). USDC needs
    the app's public URL (``public_url`` or ``SATSGATE_PUBLIC_URL``). ``api_url``
    defaults to ``SATSGATE_API_URL``, then the public Satsgate API. A paid response
    is held in memory until it is charged: ``max_response_bytes`` caps it.
    ``transport`` carries the calls to the Satsgate API (tests).
    """
    if not isinstance(getattr(app, "user_middleware", None), list) or not hasattr(getattr(app, "router", None), "routes"):
        raise TypeError("protect() takes a Starlette or FastAPI app")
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
    app.user_middleware.append(Middleware(_Paywall, settings=settings, usdc=usdc, transport=transport))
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
    ) -> None:
        self.app = app
        self.settings = settings
        self.usdc = usdc
        self.transport = transport
        self._engines: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, _Engine] = weakref.WeakKeyDictionary()
        self._routes: dict[PaidSpec, Route] = {}
        self._owners: dict[str, tuple[str, str]] = {}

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

    async def _http(self, ticket: _Ticket, scope: dict[str, Any], receive: Any, send: Any) -> None:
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


__all__ = ["PaidSpec", "ProtectError", "paid", "protect"]
