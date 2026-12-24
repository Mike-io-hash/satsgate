"""In-process core for satsgate init tests. Refuses the public hosts."""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from satsgate.init import InitOptions, run_init

API = "http://127.0.0.1:9"
ADDRESS = "merchant@pay.example"
_FORBIDDEN = frozenset({"api.satsgate.org", "gate.satsgate.org"})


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
            return await self._core.handle_async_request(request)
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
        response = self._app.request(request.method, url, headers=headers, content=request.content)
        return httpx.Response(
            status_code=response.status_code,
            headers=dict(response.headers),
            content=response.content,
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


class _PromptWatch:
    """Remember the latest prompt so older human tests can skip the new discovery question."""

    def __init__(self, inner: object) -> None:
        self.inner = inner
        self.last = ""

    def write(self, text: str) -> int:
        self.last = (self.last + text)[-400:]
        return self.inner.write(text)  # type: ignore[union-attr]

    def flush(self) -> None:
        flush = getattr(self.inner, "flush", None)
        if flush is not None:
            flush()

    def isatty(self) -> bool:
        check = getattr(self.inner, "isatty", None)
        return bool(check()) if check is not None else False


class _AnswerDiscovery:
    def __init__(self, inner: object, watchers: list[_PromptWatch]) -> None:
        self.inner = inner
        self.watchers = watchers

    def isatty(self) -> bool:
        check = getattr(self.inner, "isatty", None)
        return bool(check()) if check is not None else False

    def readline(self) -> str:
        blob = "".join(item.last for item in self.watchers)
        if "Where does your service run?" in blob.splitlines()[-1] if blob else False:
            for item in self.watchers:
                item.last = ""
            return "\n"
        tail = blob[-240:]
        if "Where does your service run?" in tail and tail.rstrip().endswith(":"):
            for item in self.watchers:
                item.last = ""
            return "\n"
        return self.inner.readline()  # type: ignore[union-attr]

    def read(self, n: int = -1) -> str:
        return self.inner.read(n)  # type: ignore[union-attr]


def folder_address(root: Path) -> str:
    """Lightning Address for the account opened in this folder.

    The parent directory is included because several tests nest every
    account folder under the same name. A rerun in the same folder sends
    the same address. Pass ``lightning_address`` to choose another.
    """
    path = Path(root)
    parent = path.parent.name.lower()
    raw = f"{parent}-{path.name.lower()}" if parent not in {"", ".", "/"} else path.name.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")
    if not slug or not slug[0].isalnum():
        slug = "shop"
    return f"{slug[:48]}@pay.example"


def options(root: Path, **overrides: object) -> InitOptions:
    values: dict[str, object] = {
        "api_url": API,
        "lightning_address": folder_address(root),
        "want_usdc": False,
        "json_mode": True,
        "framework": "none",
        "cwd": root,
    }
    values.update(overrides)
    if "new_account" not in values:
        from satsgate.machine_store import read_session_key

        try:
            linked = bool(read_session_key())
        except Exception:
            linked = False
        if values.get("adopt_folder_account") or values.get("use_global_account") or linked:
            values["new_account"] = False
        elif values.get("json_mode", True) is False:
            values["new_account"] = False
        else:
            values["new_account"] = True
    return InitOptions(**values)  # type: ignore[arg-type]


def invoke(root: Path, transport: RecordingSync, **overrides: object):
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    stdout_tty = bool(overrides.pop("stdout_tty", False))
    json_mode = overrides.get("json_mode", True)
    if json_mode is False and "project" not in overrides:
        from satsgate.account_store import folder_slug

        overrides["project"] = folder_slug(root)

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
    json_mode_flag = overrides.get("json_mode", True)
    if json_mode_flag is False:
        from satsgate.machine_store import read_session_key

        try:
            linked = bool(read_session_key())
        except Exception:
            linked = False
        if not linked and isinstance(stdin, Scripted):
            stdin.lines.insert(0, "n\n")
    upstream = overrides.pop("upstream", None)
    lnurl = overrides.pop("lnurl", None)
    # `upstream` above is the detection transport. `origin_url` is the --upstream flag.
    origin_url = overrides.pop("origin_url", None)
    if origin_url is not None:
        overrides["upstream"] = origin_url
    stdout = _Buf(stdout_lines, tty=stdout_tty)
    stderr = _Buf(stderr_lines, tty=False)
    ask_service = bool(overrides.pop("ask_service", False))
    if json_mode_flag is False and not ask_service and origin_url is None and overrides.get("upstream") is None:
        out_watch = _PromptWatch(stdout)
        err_watch = _PromptWatch(stderr)
        stdout, stderr = out_watch, err_watch
        stdin = _AnswerDiscovery(stdin, [out_watch, err_watch])
    code = run_init(options(root, **overrides), transport=Bound(transport, upstream, lnurl), stdin=stdin, stdout=stdout, stderr=stderr)
    out = "".join(stdout_lines)
    err = "".join(stderr_lines)
    body = json.loads(out) if out.strip().startswith("{") else None
    return code, body, out, err


def posts(transport: RecordingSync, path: str) -> list[httpx.Request]:
    return [item for item in transport.requests if item.method == "POST" and item.url.path == path]
