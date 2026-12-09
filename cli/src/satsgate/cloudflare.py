"""Run a protected app on a Cloudflare Python Worker: ``Default = entrypoint("server:app")``.

``satsgate init --target cloudflare`` writes a ``src/worker.py`` with that one line. Your code does not
change: ``app = protect(app, prices="satsgate-prices.json")`` (or ``protect(mcp, ...)``) works as it does on
your machine or on Fly. This module does what a Worker needs, measured on Cloudflare in December 2026:

- your file is imported at the first request of each Worker instance, not when Cloudflare deploys it
  (an MCP server created at deploy time exceeds the startup limit, and the key is not available then);
- ``SATSGATE_API_KEY`` is copied from the Worker's secrets (``env``) into ``os.environ`` just before, so
  ``protect`` finds it as anywhere else; it is never printed;
- the working folder becomes the folder of ``worker.py``, so ``prices="satsgate-prices.json"`` is found;
- the buyer address comes from ``CF-Connecting-IP`` (the ASGI scope of a Worker has no client address,
  and the region rules need the buyer's address, not Cloudflare's);
- the app's lifespan (where an MCP server starts its session manager) is entered once per instance:
  Cloudflare's ASGI bridge runs a lifespan on every request, and the MCP SDK can start only once;
- errors answer JSON with ``error`` and ``fix``, never with the key.

Import this module only in a Worker: ``workers`` exists only there.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import os
import re
import sys
from typing import Any

__all__ = ["entrypoint"]

API_KEY = "SATSGATE_API_KEY"
_TARGET = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")
_KEYISH = re.compile(r"sg[a-z]?_[A-Za-z0-9_-]+")
DEPLOY = "uvx --from workers-py pywrangler deploy"
SECRET_FIX = f"grep -E '^{API_KEY}=' .env | {DEPLOY} --secrets-file /dev/stdin"


def _error(code: str, message: str, fix: str) -> tuple[int, bytes]:
    body = {"ok": False, "error": code, "detail": _KEYISH.sub("<key>", message)[:600], "fix": fix}
    return 500, (json.dumps(body) + "\n").encode("utf-8")


class _Loaded:
    """One per Worker instance: the protected app, opened once, or the error that stopped it."""

    def __init__(self, target: str, folder: str) -> None:
        self.target = target
        self.folder = folder
        self.app: Any = None
        self.failure: tuple[int, bytes] | None = None
        self.stack: contextlib.AsyncExitStack | None = None
        self.lock = asyncio.Lock()

    async def ensure(self, env: Any) -> None:
        async with self.lock:
            if self.app is not None or self.failure is not None:
                return
            key = getattr(env, API_KEY, None) if env is not None else None
            if not key:
                self.failure = _error(
                    "api_key_missing",
                    f"The Worker has no {API_KEY} secret.",
                    SECRET_FIX,
                )
                return
            os.environ[API_KEY] = str(key)
            os.chdir(self.folder)
            if self.folder not in sys.path:
                sys.path.insert(0, self.folder)
            module_name, _, attr = self.target.partition(":")
            try:
                module = importlib.import_module(module_name)
            except SystemExit as exc:  # protect stops a plain start with exit 3; its message has error= and fix=
                self.failure = _error("app_did_not_start", str(exc), "npx wrangler tail, then fix what the message names")
                return
            except Exception as exc:
                self.failure = _error(
                    "entrypoint_import_failed",
                    f"{type(exc).__name__}: {exc}",
                    "npx wrangler tail, then fix the error in your file; keep it inside src/",
                )
                return
            app = getattr(module, attr, None)
            if app is None:
                self.failure = _error(
                    "entrypoint_target_not_found",
                    f"src/{module_name.replace('.', '/')}.py has no {attr}.",
                    f'change "{self.target}" in src/worker.py to your file and object, for example "server:app"',
                )
                return
            if not callable(app):
                self.failure = _error(
                    "entrypoint_target_not_app",
                    f"{self.target} is not an ASGI app. Use the app that protect() returns.",
                    'app = protect(app, prices="satsgate-prices.json")',
                )
                return
            router = getattr(app, "router", None)
            lifespan = getattr(router, "lifespan_context", None)
            if lifespan is not None:
                stack = contextlib.AsyncExitStack()
                try:
                    await stack.enter_async_context(lifespan(app))
                except Exception as exc:
                    self.failure = _error("app_startup_failed", f"{type(exc).__name__}: {exc}", "npx wrangler tail")
                    return
                self.stack = stack  # kept open for the life of the instance
            self.app = app


def _with_buyer_address(scope: dict[str, Any]) -> dict[str, Any]:
    if scope.get("type") != "http" or scope.get("client"):
        return scope
    for name, value in scope.get("headers") or []:
        if name == b"cf-connecting-ip":
            text = value.decode("latin-1").strip()
            if text and len(text) <= 64:
                return {**scope, "client": (text, 0)}
            break
    return scope


def _asgi(loaded: _Loaded) -> Any:
    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            # The bridge sends a lifespan on every request. The real one was entered once, in ensure().
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        await loaded.app(_with_buyer_address(scope), receive, send)

    return app


def _warm_imports() -> None:
    """Heavy, safe imports at deploy time, so each new instance does not pay them in CPU.

    Nothing with native code: a failed native import at deploy time leaves the Worker answering 1105.
    """
    for name in (
        "httpx",
        "satsgate_proxy.protect",
        "fastapi",
        "mcp.server",
        "mcp.server.streamable_http_manager",
        "mcp.server.mcpserver",
    ):
        try:
            importlib.import_module(name)
        except Exception:  # noqa: S112 - optional: an app without MCP has no mcp package
            continue


def entrypoint(target: str) -> Any:
    """The ``Default`` class for a Cloudflare Python Worker that serves ``module:object`` from ``src/``."""
    if not isinstance(target, str) or not _TARGET.fullmatch(target):
        raise ValueError('entrypoint() takes "file:object", for example entrypoint("server:app")')
    from workers import Response, WorkerEntrypoint, asgi  # only in a Worker

    frame = sys._getframe(1)
    folder = os.path.dirname(os.path.abspath(frame.f_globals.get("__file__") or os.getcwd()))
    loaded = _Loaded(target, folder)
    handler = _asgi(loaded)
    _warm_imports()

    class Default(WorkerEntrypoint):  # type: ignore[misc, valid-type]
        async def fetch(self, request: Any) -> Any:
            await loaded.ensure(self.env)
            if loaded.failure is not None:
                status, body = loaded.failure
                return Response(body.decode("utf-8"), status=status, headers={"content-type": "application/json"})
            return await asgi.fetch(handler, request, self.env, self.ctx)

    return Default
