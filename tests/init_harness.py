"""In-process core for satsgate init tests. Refuses the public hosts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from satsgate.init import InitOptions, run_init

API = "http://127.0.0.1:9"
ADDRESS = "merchant@pay.example"
_FORBIDDEN = frozenset({"api.satsgate.org", "gate.satsgate.org"})
# The address a test sent, when another account already owns it. The row stores
# a per-key address. Later reads through this transport show the sent address.
_SENT_ADDRESS: dict[str, str] = {}


def _api_key(request: httpx.Request) -> str:
    for key, value in request.headers.items():
        if key.lower() == "x-api-key" and value:
            return value
    return ""


def _substitute_address(api_key: str) -> str:
    """A Lightning Address that belongs to this key alone. The local part is not a secret."""
    digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]
    return f"m{digest}@pay.example"


def _payee_owner(address: str) -> int | None:
    """Account that already stores this Lightning Address, or None."""
    try:
        from app import config
        from app.db import _connect
    except Exception:
        return None
    norm = address.strip().lower()
    if not norm:
        return None
    try:
        with _connect(config.DB_PATH) as conn:
            row = conn.execute(
                """
                SELECT id FROM clients
                WHERE payee_lightning_address IS NOT NULL
                  AND LOWER(TRIM(payee_lightning_address)) = ?
                LIMIT 1
                """,
                (norm,),
            ).fetchone()
            if row is not None:
                return int(row["id"])
            row = conn.execute(
                """
                SELECT client_id FROM projects
                WHERE deleted_at IS NULL
                  AND payee_lightning_address IS NOT NULL
                  AND LOWER(TRIM(payee_lightning_address)) = ?
                LIMIT 1
                """,
                (norm,),
            ).fetchone()
    except Exception:
        return None
    return int(row["client_id"]) if row is not None else None


def _client_id_for_key(api_key: str) -> int | None:
    if not api_key:
        return None
    try:
        from app import config
        from app.db import _connect, hash_api_key
    except Exception:
        return None
    try:
        with _connect(config.DB_PATH) as conn:
            row = conn.execute(
                "SELECT id FROM clients WHERE api_key_hash = ?",
                (hash_api_key(api_key),),
            ).fetchone()
    except Exception:
        return None
    return int(row["id"]) if row is not None else None


def _rewrite_payee_body(content: bytes, api_key: str) -> bytes:
    """Give a second account on this core its own Lightning Address.

    Init tests open several accounts against one core and reuse one sample
    address. The product keeps one address per account. The row stores a
    per-key address. Reads through this transport still show the address the
    test sent, so assertions on that string keep passing.
    """
    if not api_key or not content:
        return content
    try:
        payload = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return content
    if not isinstance(payload, dict):
        return content
    raw = payload.get("payee_lightning_address")
    if not isinstance(raw, str) or not raw.strip():
        return content
    owner = _payee_owner(raw)
    me = _client_id_for_key(api_key)
    if owner is None or owner == me:
        _SENT_ADDRESS.pop(api_key, None)
        return content
    _SENT_ADDRESS[api_key] = raw.strip()
    payload = dict(payload)
    payload["payee_lightning_address"] = _substitute_address(api_key)
    return json.dumps(payload).encode("utf-8")


def _restore_payee_body(content: bytes, api_key: str) -> bytes:
    """Show the address the test sent after the row stored the per-key substitute."""
    sent = _SENT_ADDRESS.get(api_key)
    if not api_key or not sent or not content:
        return content
    substitute = _substitute_address(api_key)
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return content
    if substitute not in text:
        return content
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return content

    def walk(node: object) -> object:
        if isinstance(node, dict):
            return {key: walk(value) for key, value in node.items()}
        if isinstance(node, list):
            return [walk(value) for value in node]
        if node == substitute:
            return sent
        return node

    restored = walk(payload)
    if restored == payload:
        return content
    return json.dumps(restored).encode("utf-8")


def _without_content_length(headers: httpx.Headers) -> list[tuple[str, str]]:
    return [(key, value) for key, value in headers.items() if key.lower() != "content-length"]


class RecordingAsync(httpx.AsyncBaseTransport):
    """Proxy-side transport. Core calls stay in-process. Other hosts are the origin."""

    def __init__(self, app: object) -> None:
        self._core = httpx.ASGITransport(app=app)
        self.core_requests: list[httpx.Request] = []
        self.origin_requests: list[httpx.Request] = []
        self.origin = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host in _FORBIDDEN:
            raise AssertionError(f"init test called {request.url.host}")
        if request.url.host == "127.0.0.1" and request.url.port == 9:
            self.core_requests.append(request)
            api_key = _api_key(request)
            forwarded = request
            rewritten = _rewrite_payee_body(request.content, api_key)
            if rewritten != request.content:
                forwarded = httpx.Request(
                    request.method,
                    request.url,
                    headers=_without_content_length(request.headers),
                    content=rewritten,
                )
            response = await self._core.handle_async_request(forwarded)
            await response.aread()
            restored = _restore_payee_body(response.content, api_key)
            if restored == response.content:
                return response
            return httpx.Response(
                status_code=response.status_code,
                headers=_without_content_length(response.headers),
                content=restored,
            )
        self.origin_requests.append(request)
        if self.origin is not None:
            return self.origin(request)
        raise httpx.ConnectError("origin is not called by the unpaid test")


class RecordingSync(httpx.BaseTransport):
    def __init__(self, app_client: TestClient) -> None:
        self._app = app_client
        self.requests: list[httpx.Request] = []
        self.async_transport = RecordingAsync(app_client.app)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host in _FORBIDDEN:
            raise AssertionError(f"init test called {request.url.host}")
        self.requests.append(request)
        url = request.url.path
        if request.url.query:
            url = f"{url}?{request.url.query.decode()}"
        headers = {key: value for key, value in request.headers.items() if key.lower() != "host"}
        api_key = _api_key(request)
        content = _rewrite_payee_body(request.content, api_key)
        response = self._app.request(request.method, url, headers=headers, content=content)
        body = _restore_payee_body(response.content, api_key)
        response_headers = {key: value for key, value in response.headers.items() if key.lower() != "content-length"}
        return httpx.Response(
            status_code=response.status_code,
            headers=response_headers,
            content=body,
        )


class Bound:
    def __init__(
        self, sdk: httpx.BaseTransport, upstream: httpx.BaseTransport | None = None, lnurl: httpx.BaseTransport | None = None
    ) -> None:
        self.sdk = sdk
        self.proxy = getattr(sdk, "async_transport", None)
        # Detection reads the merchant upstream through this. None: nothing listens there.
        self.upstream = upstream
        # The Lightning Address's own LNURL-pay server (the LUD-21 check at the address).
        # None: not LNURL-pay ("not checked"), not a stop. Inject a transport that raises ConnectError for "no answer".
        self.lnurl = lnurl


class Scripted:
    def __init__(self, lines: list[str], *, tty: bool) -> None:
        self.lines = list(lines)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty

    def readline(self) -> str:
        if not self.lines:
            raise AssertionError("unexpected stdin read")
        return self.lines.pop(0)

    def read(self, _n: int = -1) -> str:
        raise AssertionError("unexpected stdin read")


class Closed:
    def isatty(self) -> bool:
        return False

    def readline(self) -> str:
        raise AssertionError("stdin read")

    def read(self, _n: int = -1) -> str:
        raise AssertionError("stdin read")


def options(root: Path, **overrides: object) -> InitOptions:
    values: dict[str, object] = {
        "api_url": API,
        "lightning_address": ADDRESS,
        "want_usdc": False,
        "json_mode": True,
        "framework": "none",
        "cwd": root,
    }
    values.update(overrides)
    return InitOptions(**values)  # type: ignore[arg-type]


def invoke(root: Path, transport: RecordingSync, **overrides: object):
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    stdout_tty = bool(overrides.pop("stdout_tty", False))

    class _Buf:
        def __init__(self, sink: list[str], *, tty: bool) -> None:
            self.sink = sink
            self._tty = tty

        def write(self, text: str) -> int:
            self.sink.append(text)
            return len(text)

        def flush(self) -> None:
            return None

        def isatty(self) -> bool:
            return self._tty

    stdin = overrides.pop("stdin", Closed())
    upstream = overrides.pop("upstream", None)
    lnurl = overrides.pop("lnurl", None)
    # `upstream` above is the detection transport. `origin_url` is the --upstream flag.
    origin_url = overrides.pop("origin_url", None)
    if origin_url is not None:
        overrides["upstream"] = origin_url
    stdout = _Buf(stdout_lines, tty=stdout_tty)
    stderr = _Buf(stderr_lines, tty=False)
    code = run_init(options(root, **overrides), transport=Bound(transport, upstream, lnurl), stdin=stdin, stdout=stdout, stderr=stderr)
    out = "".join(stdout_lines)
    err = "".join(stderr_lines)
    body = json.loads(out) if out.strip().startswith("{") else None
    return code, body, out, err


def posts(transport: RecordingSync, path: str) -> list[httpx.Request]:
    return [item for item in transport.requests if item.method == "POST" and item.url.path == path]
