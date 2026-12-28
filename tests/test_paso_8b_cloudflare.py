"""Step 8b: init --target cloudflare (protect, API and MCP), satsgate.cloudflare, and the protect fixes in proxy 0.20.0."""

from __future__ import annotations

import asyncio
import functools
import json
import sys
import types
from pathlib import Path

import httpx
import pytest

import satsgate_proxy.protect as protect_module
from init_harness import Scripted, invoke
from satsgate import cloudflare_target as cf
from satsgate import modes
from satsgate.price import PriceOptions, run_price
from satsgate_proxy import macaroon as mac
from satsgate_proxy.protect import protect
from test_init_paid_tool import ScriptedCore
from try_harness import Core

ADDRESS = "you@wallet.example"
API = "http://127.0.0.1:9"
KEY = "sgr_test_only_8b01"
DEPLOY = "grep -E '^SATSGATE_API_KEY=' .env | uvx --from workers-py pywrangler deploy --secrets-file /dev/stdin"
PAID_URL = "https://dash.cloudflare.com/?to=/:account/workers/plans"
FASTAPI_SERVER = 'from fastapi import FastAPI\nfrom satsgate import protect\n\napp = FastAPI()\napp = protect(app, prices="satsgate-prices.json")\n'
_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture(autouse=True)
def _free_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")


@pytest.fixture()
def core(tmp_path: Path):
    started = Core(tmp_path / "core")
    try:
        yield started
    finally:
        started.close()


def _folder(base: Path, files: dict[str, str]) -> Path:
    work = base / "my-api"
    work.mkdir(parents=True)
    for name, text in files.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(text, encoding="utf-8")
    return work


def _cf(work: Path, core: Core, **overrides: object):
    values: dict[str, object] = {"target": "cloudflare", "accept_terms": True, "lightning_address": ADDRESS, "framework": None}
    values.update(overrides)
    return invoke(work, core.transport, **values)


# --- init --target cloudflare: agent ---


def test_8b_api_json_writes_the_worker_files_and_one_command(tmp_path: Path, core: Core) -> None:
    work = _folder(tmp_path, {"src/server.py": FASTAPI_SERVER})
    code, body, out, err = _cf(work, core)
    assert code == 0, out + err
    assert body["mode"] == "protect" and body["kind"] == "api"
    for name in ("wrangler.jsonc", "src/worker.py", "pyproject.toml", "src/satsgate-prices.json"):
        assert body["files"][name] == "created", name
    assert not (work / "satsgate-prices.json").exists()
    target = body["target"]
    assert list(target) == ["platform", "worker_name", "requires", "commands", "check", "known_errors", "notes"]
    assert target["platform"] == "cloudflare" and target["worker_name"] == "my-api-satsgate"
    assert target["requires"] == [
        "uv and Node.js installed",
        "wrangler signed in (npx wrangler whoami)",
        "Workers Paid plan (5 USD a month) to take payments",
    ]
    assert target["commands"] == [DEPLOY]
    assert target["notes"][0].startswith("Taking payments needs Workers Paid (5 USD a month)") and PAID_URL in target["notes"][0]
    matches = [item["match"] for item in target["known_errors"]]
    assert "The following required secrets have not been set: SATSGATE_API_KEY" in matches
    assert "You are not authenticated. Please run `wrangler login`." in matches
    assert "You need to register a workers.dev subdomain" in matches
    assert all(set(item) == {"match", "meaning", "fix"} for item in target["known_errors"])
    assert body["next_steps"][0] == "Deploy to Cloudflare: run target.commands."
    assert body["snippet"] == 'from satsgate import protect\napp = protect(app, prices="satsgate-prices.json")'
    assert body["start_command"] == "uvx --from workers-py pywrangler dev"
    assert any(step.endswith("then redeploy with uvx --from workers-py pywrangler deploy.") for step in body["next_steps"])
    assert not any("uvicorn" in step for step in body["next_steps"])
    assert json.loads((work / ".satsgate" / "mode.json").read_text())["target"] == "cloudflare"
    assert modes.recorded_target(work) == "cloudflare"


def test_8b_files_have_the_measured_contents(tmp_path: Path, core: Core) -> None:
    work = _folder(tmp_path, {"src/server.py": FASTAPI_SERVER})
    code, _body, out, err = _cf(work, core)
    assert code == 0, out + err
    wrangler = (work / "wrangler.jsonc").read_text()
    assert wrangler.startswith(cf.MARKER)
    assert '"main": "src/worker.py"' in wrangler and '"compatibility_flags": ["python_workers"]' in wrangler
    assert '"secrets": { "required": ["SATSGATE_API_KEY"] }' in wrangler
    assert '"globs": ["**/satsgate-prices.json"]' in wrangler
    assert "sgr_" not in wrangler and "sg_" not in wrangler
    assert 'Default = entrypoint("server:app")' in (work / "src/worker.py").read_text()
    pyproject = (work / "pyproject.toml").read_text()
    assert f'"satsgate=={cf.__version__}"' in pyproject and '"httpx==0.28.1"' in pyproject and '"fastapi"' in pyproject
    for name in ("wrangler.jsonc", "src/worker.py", "pyproject.toml", "src/satsgate-prices.json"):
        assert "sgr_" not in (work / name).read_text(), name


def test_8b_mcp_json_check_and_pyproject(tmp_path: Path, core: Core) -> None:
    work = _folder(tmp_path, {"src/server.py": "mcp = None\n"})
    code, body, out, err = _cf(work, core, kind="mcp")
    assert code == 0, out + err
    assert body["kind"] == "mcp"
    assert body["target"]["check"] == "Open the URL wrangler prints plus /mcp; a tools/call without payment gets the 402 payment notice."
    assert body["snippet"].endswith('app = protect(mcp, prices="satsgate-prices.json")')
    assert '"mcp",' in (work / "pyproject.toml").read_text()
    assert 'entrypoint("server:app")' in (work / "src/worker.py").read_text()


def test_8b_rerun_leaves_the_files_unchanged(tmp_path: Path, core: Core) -> None:
    work = _folder(tmp_path, {"src/server.py": FASTAPI_SERVER})
    assert _cf(work, core)[0] == 0
    before = {name: (work / name).read_text() for name in ("wrangler.jsonc", "src/worker.py", "pyproject.toml")}
    code, body, out, err = _cf(work, core)
    assert code == 0, out + err
    for name, text in before.items():
        assert body["files"][name] == "unchanged"
        assert (work / name).read_text() == text


def test_8b_app_name_names_the_worker(tmp_path: Path, core: Core) -> None:
    work = _folder(tmp_path, {"src/server.py": FASTAPI_SERVER})
    code, body, out, err = _cf(work, core, app_name="shop-paid")
    assert code == 0, out + err
    assert body["target"]["worker_name"] == "shop-paid"
    assert '"name": "shop-paid"' in (work / "wrangler.jsonc").read_text()


def test_8b_preflight_app_outside_src_and_existing_pyproject_not_edited(tmp_path: Path, core: Core) -> None:
    own = '[project]\nname = "my-api"\nversion = "1.0.0"\ndependencies = ["fastapi"]\n'
    work = _folder(tmp_path, {"server.py": FASTAPI_SERVER, "pyproject.toml": own})
    code, body, out, err = _cf(work, core)
    assert code == 0, out + err
    codes = [item["code"] for item in body["target"]["preflight"]]
    assert codes == ["cloudflare_app_outside_src", "cloudflare_pyproject_deps"]
    assert body["target"]["preflight"][0]["fix"] == "mkdir -p src && mv server.py src/server.py"
    assert {"cloudflare_app_outside_src", "cloudflare_pyproject_deps"} <= set(body["warnings"])
    assert (work / "pyproject.toml").read_text() == own
    assert "pyproject.toml" not in body["files"]
    assert list(body["target"])[:4] == ["platform", "worker_name", "requires", "preflight"]


def test_8b_a_wrangler_file_init_did_not_write_is_kept(tmp_path: Path, core: Core) -> None:
    own = '{ "name": "mine", "main": "src/entry.py" }\n'
    work = _folder(tmp_path, {"src/server.py": FASTAPI_SERVER, "wrangler.jsonc": own})
    code, body, out, err = _cf(work, core)
    assert code == 0, out + err
    assert (work / "wrangler.jsonc").read_text() == own
    assert "cloudflare_wrangler_kept" in [item["code"] for item in body["target"]["preflight"]]


def test_8b_windows_gets_the_secrets_file_command(tmp_path: Path, core: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cf, "on_windows", lambda: True)
    work = _folder(tmp_path, {"src/server.py": FASTAPI_SERVER})
    code, body, out, err = _cf(work, core)
    assert code == 0, out + err
    assert body["target"]["commands"] == ["uvx --from workers-py pywrangler deploy --secrets-file .env"]


@pytest.mark.parametrize(
    ("overrides", "code", "message", "fix"),
    [
        ({"mode": "proxy"}, "target_mode_unsupported", cf.MSG_PROXY, "satsgate init --target fly"),
        ({"mode": "sdk"}, "target_mode_unsupported", cf.MSG_SDK, "satsgate init --target cloudflare --mode protect"),
        ({"mode": "gate"}, "target_mode_unsupported", "The hosted gate runs on Satsgate", None),
        ({"app_name": "My_API"}, "app_name_invalid", cf.MSG_NAME, cf.FIX_NAME),
        ({"docker": True}, "target_flag_conflict", cf.MSG_DOCKER, "satsgate init --target cloudflare"),
    ],
)
def test_8b_errors_have_a_fix(tmp_path: Path, core: Core, overrides: dict, code: str, message: str, fix: str | None) -> None:
    work = _folder(tmp_path, {"src/server.py": FASTAPI_SERVER})
    exit_code, body, out, err = _cf(work, core, **overrides)
    assert exit_code == 2, out + err
    assert body["error"]["code"] == code
    assert body["error"]["message"].startswith(message)
    if fix:
        assert body["fix"] == fix
    assert not (work / "wrangler.jsonc").exists()


def test_8b_missing_address_fix_does_not_add_implied_flags(tmp_path: Path, core: Core) -> None:
    work = _folder(tmp_path, {"src/server.py": FASTAPI_SERVER})
    exit_code, body, out, err = _cf(work, core, lightning_address=None)
    assert exit_code == 2, out + err
    fix = body["error"]["fix"]
    assert fix.startswith("satsgate init --json --target cloudflare --api-url")
    assert "--mode" not in fix and "--prices-out" not in fix


# --- init --target cloudflare: person ---


def test_8b_person_hears_about_workers_paid_first_and_before_the_command(tmp_path: Path, core: Core) -> None:
    work = _folder(tmp_path, {"src/server.py": FASTAPI_SERVER})
    answers = ["\n", "\n", ADDRESS + "\n", "y\n", "\n"] + ["\n"] * 8
    code, _body, out, err = _cf(work, core, json_mode=False, lightning_address=None, stdin=Scripted(answers, tty=True), stdout_tty=True)
    text = out + err
    assert code == 0, text
    paid = text.index("Before you start: taking payments on Cloudflare needs the Workers Paid plan (5 USD a month).")
    assert paid < text.index("What are you charging for?") < text.index("Lightning Address (Enter if you don't have one)")
    assert text.index(cf.MODE_LINE) < paid
    reminder = text.index("Plan: switch to Workers Paid (5 USD a month) before you take payments")
    assert reminder < text.index(f"    {DEPLOY}")
    assert "Sepolia" not in text
    assert "Cloudflare Workers: wrote wrangler.jsonc (Worker my-api-satsgate), src/worker.py, pyproject.toml and src/satsgate-prices.json." in text
    assert "Deploy to Cloudflare:" not in text
    assert "uvicorn" not in text
    assert "Add this to src/server.py, after you create your app:" in text


# --- satsgate price on a Cloudflare folder ---


def test_8b_price_edits_src_prices_and_says_redeploy(tmp_path: Path, core: Core) -> None:
    work = _folder(tmp_path, {"src/server.py": FASTAPI_SERVER})
    assert _cf(work, core)[0] == 0
    out: list[str] = []

    class Sink:
        def __init__(self, tty: bool) -> None:
            self.tty = tty

        def write(self, text: str) -> int:
            out.append(text)
            return len(text)

        def flush(self) -> None:
            pass

        def isatty(self) -> bool:
            return self.tty

    assert run_price(PriceOptions(changes=[("/hello", 15)], json_mode=False, cwd=work), stdout=Sink(True), stderr=Sink(False)) == 0
    text = "".join(out)
    assert "Saved in src/satsgate-prices.json." in text
    assert "Redeploy to apply it: uvx --from workers-py pywrangler deploy" in text
    assert text.rstrip().endswith("To open the Satsgate Dashboard, run: uvx satsgate")
    assert json.loads((work / "src/satsgate-prices.json").read_text())["prices"]["/hello"] == 15
    out.clear()
    assert run_price(PriceOptions(changes=[("/hello", 20)], json_mode=True, cwd=work), stdout=Sink(False), stderr=Sink(False)) == 0
    body = json.loads("".join(out))
    assert body["file"] == "src/satsgate-prices.json"
    assert body["restart_command"] == "uvx --from workers-py pywrangler deploy"


def test_8b_record_mode_keeps_the_cloudflare_target(tmp_path: Path) -> None:
    modes.record_mode(tmp_path, "protect", "api", "src/satsgate-prices.json", target="cloudflare")
    modes.record_mode(tmp_path, "protect", "api", "src/satsgate-prices.json")
    assert modes.recorded_target(tmp_path) == "cloudflare"


# --- proxy 0.20.0: sats= with mcp= prices the tools ---


def _mcp_server():
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        return None
    return MCPServer("demo")


def _call(http, name: str):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": {}}}
    return http.post("/mcp", json=body, headers=_HEADERS)


@pytest.fixture()
def _protect_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("SATSGATE_API_KEY", KEY)
    monkeypatch.setenv("SATSGATE_API_URL", API)
    monkeypatch.chdir(tmp_path)
    protect_module._TOOLS.clear()
    yield
    protect_module._TOOLS.clear()


@pytest.mark.usefixtures("_protect_env")
def test_8b_sats_with_mcp_server_charges_the_tools() -> None:
    server = _mcp_server()
    if server is None:
        pytest.skip("MCP Python SDK 2 is not installed")

    @server.tool()
    def lookup() -> str:
        return "look"

    app = server.streamable_http_app(json_response=True, stateless_http=True)
    core = ScriptedCore()
    protect(app, mcp=server, sats=12, transport=core, api_url=API)
    from starlette.testclient import TestClient

    with TestClient(app, base_url=API, raise_server_exceptions=False) as http:
        offered = _call(http, "lookup")
    assert offered.status_code == 200 and offered.json()["result"]["isError"] is True
    assert [(b["resource"], b["amount_sats"]) for path, b in core.calls if path.endswith("/challenge")] == [("route:lookup", 12)]


@pytest.mark.usefixtures("_protect_env")
def test_8b_sats_with_mcp_keeps_the_route_price() -> None:
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route
    from starlette.testclient import TestClient

    server = _mcp_server()
    if server is None:
        pytest.skip("MCP Python SDK 2 is not installed")
    app = Starlette(routes=[Route("/weather", lambda request: PlainTextResponse("sunny"))])
    core = ScriptedCore()
    protect(app, mcp=server, sats=12, transport=core, api_url=API)
    with TestClient(app, base_url=API, raise_server_exceptions=False) as http:
        assert http.get("/weather").status_code == 402
    assert [(b["resource"], b["amount_sats"]) for path, b in core.calls if path.endswith("/challenge")][0][1] == 12


# --- proxy 0.20.0: MCP inside a Cloudflare Worker (Pyodide) ---


@pytest.mark.usefixtures("_protect_env")
def test_8b_protect_mcp_on_workers_is_stateless_and_skips_the_host_check(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _mcp_server()
    if server is None:
        pytest.skip("MCP Python SDK 2 is not installed")

    @server.tool()
    def lookup() -> str:
        return "look"

    monkeypatch.setattr(protect_module, "_on_workers", lambda: True)
    seen: list[dict] = []
    real_opener = server.streamable_http_app

    @functools.wraps(real_opener)  # same signature, so protect sees the options it accepts
    def spy(**kwargs):
        seen.append(kwargs)
        return real_opener(**kwargs)

    monkeypatch.setattr(server, "streamable_http_app", spy)
    core = ScriptedCore()
    app = protect(server, sats=9, transport=core, api_url=API)
    from starlette.testclient import TestClient

    with TestClient(app, base_url="https://my-api-satsgate.example.workers.dev", raise_server_exceptions=False) as http:
        offered = _call(http, "lookup")
        again = _call(http, "lookup")  # no session id: stateless
    assert offered.status_code == 200, offered.text
    assert offered.headers["content-type"].startswith("application/json")
    assert offered.json()["result"]["isError"] is True and again.status_code == 200
    assert seen and seen[0]["stateless_http"] is True and seen[0]["json_response"] is True
    assert seen[0]["transport_security"].enable_dns_rebinding_protection is False


def test_8b_workers_options_only_what_the_opener_accepts() -> None:
    def old_opener() -> None:
        return None

    class Settings:
        stateless_http = False
        json_response = False

    server = types.SimpleNamespace(settings=Settings())
    assert protect_module._workers_options(server, old_opener) == {}
    assert server.settings.stateless_http is True and server.settings.json_response is True

    def new_opener(stateless_http: bool = False, json_response: bool = False, transport_security: object = None) -> None:
        return None

    chosen = protect_module._workers_options(types.SimpleNamespace(), new_opener)
    assert chosen["stateless_http"] is True and chosen["json_response"] is True
    try:
        import mcp.server.transport_security  # noqa: F401
    except ImportError:  # the init-py310 job installs no MCP SDK: only the two flags exist
        assert "transport_security" not in chosen
    else:
        assert chosen["transport_security"].enable_dns_rebinding_protection is False


def test_8b_on_workers_is_false_here() -> None:
    assert protect_module._on_workers() is False


# --- proxy 0.20.0: pure-Python macaroon reader ---


def _macaroons(padding: int = 0):
    pymacaroons = pytest.importorskip("pymacaroons")
    tokens = []
    for version in (pymacaroons.MACAROON_V1, pymacaroons.MACAROON_V2):
        made = pymacaroons.Macaroon(location="satsgate", identifier="id-1", key="k" * 32, version=version)
        made.add_first_party_caveat("ph=" + "AB" * 32)
        made.add_first_party_caveat("resource=route:hello")
        made.add_first_party_caveat("no-equals-sign")
        if padding:
            made.add_first_party_caveat("pad=" + "x" * padding)
        tokens.append(made.serialize())
    return tokens


def test_8b_pure_reader_matches_pymacaroons() -> None:
    for token in _macaroons():
        with_lib = mac.macaroon_fields(token)
        assert with_lib == {"ph": "ab" * 32, "resource": "route:hello"}
        pure = {}
        for raw in mac._pure_caveats(token):
            key, sep, value = raw.decode().partition("=")
            if sep:
                pure[key] = value
        assert dict(pure, ph=pure["ph"].lower()) == with_lib


def test_8b_reader_without_pymacaroons(monkeypatch: pytest.MonkeyPatch) -> None:
    tokens = _macaroons()
    big = _macaroons(padding=17000)
    monkeypatch.setitem(sys.modules, "pymacaroons", None)
    for token in tokens:
        assert mac.macaroon_fields(token) == {"ph": "ab" * 32, "resource": "route:hello"}
    for broken in ("", "!!!", "AgEIc2F0c2dhdGU", tokens[0][:20], "A" * 20000):
        assert mac.macaroon_fields(broken) is None
    assert mac.macaroon_fields(big[1]) is None  # over 16 KB: not parsed


# --- satsgate.cloudflare: the Worker entry point ---


class _Env:
    def __init__(self, key: str | None) -> None:
        if key is not None:
            self.SATSGATE_API_KEY = key


def _fake_workers(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """`workers` as a Worker has it. asgi.fetch runs the bridge: a lifespan first, then the request."""
    lifespans: list[str] = []

    class Response:
        def __init__(self, body: str, status: int = 200, headers: dict | None = None) -> None:
            self.body, self.status, self.headers = body, status, headers or {}

    async def fetch(app, request, env, ctx):
        queue = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]

        async def receive():
            return queue.pop(0)

        async def send(message):
            lifespans.append(message["type"])

        await app({"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send)
        transport = httpx.ASGITransport(app=app, client=None)
        async with httpx.AsyncClient(transport=transport, base_url="https://w.example") as http:
            got = await http.get(request["path"], headers=request.get("headers", {}))
        return Response(got.text, got.status_code, dict(got.headers))

    module = types.ModuleType("workers")
    module.Response = Response
    module.WorkerEntrypoint = type("WorkerEntrypoint", (), {"__init__": lambda self, env=None, ctx=None: setattr(self, "env", env) or setattr(self, "ctx", ctx)})
    module.asgi = types.SimpleNamespace(fetch=fetch)
    monkeypatch.setitem(sys.modules, "workers", module)
    return lifespans


SERVER = '''
import os
from contextlib import asynccontextmanager
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

STARTS = []
STOPS = []
KEY_SEEN = os.environ.get("SATSGATE_API_KEY")


@asynccontextmanager
async def lifespan(app):
    STARTS.append(1)
    yield
    STOPS.append(1)


async def who(request):
    return JSONResponse({"client": request.client.host if request.client else None, "cwd": os.getcwd(),
                         "prices": os.path.exists("satsgate-prices.json"), "starts": len(STARTS)})

app = Starlette(routes=[Route("/who", who)], lifespan=lifespan)
'''


def _worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str = "server:app", server: str = SERVER):
    from satsgate import cloudflare as helper

    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    (src / "server.py").write_text(server)
    (src / "satsgate-prices.json").write_text("{}")
    monkeypatch.syspath_prepend(str(src))
    monkeypatch.delitem(sys.modules, "server", raising=False)
    monkeypatch.setenv("SATSGATE_API_KEY", "")
    monkeypatch.delenv("SATSGATE_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    lifespans = _fake_workers(monkeypatch)
    namespace = {"__file__": str(src / "worker.py"), "entrypoint": helper.entrypoint}
    exec(f'Default = entrypoint("{target}")', namespace)  # noqa: S102 - the line init writes
    return namespace["Default"], lifespans


def test_8b_entrypoint_loads_at_first_request_with_key_folder_and_buyer_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    default, lifespans = _worker(tmp_path, monkeypatch)
    assert "server" not in sys.modules  # nothing of the seller's code runs at deploy time
    worker = default(_Env(KEY), None)
    first = asyncio.run(worker.fetch({"path": "/who", "headers": {"CF-Connecting-IP": "203.0.113.7"}}))
    second = asyncio.run(worker.fetch({"path": "/who", "headers": {"CF-Connecting-IP": "203.0.113.8"}}))
    body = json.loads(first.body)
    assert first.status == 200
    assert body["client"] == "203.0.113.7" and body["prices"] is True and body["cwd"] == str(tmp_path / "src")
    assert sys.modules["server"].KEY_SEEN == KEY
    assert json.loads(second.body)["client"] == "203.0.113.8"
    assert json.loads(second.body)["starts"] == 1  # the app's lifespan runs once per instance
    assert sys.modules["server"].STOPS == []  # and stays open
    assert lifespans.count("lifespan.startup.complete") == 2  # the bridge's own lifespans are answered


def test_8b_entrypoint_without_the_secret_says_how_to_deploy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    default, _ = _worker(tmp_path, monkeypatch)
    got = asyncio.run(default(_Env(None), None).fetch({"path": "/who"}))
    body = json.loads(got.body)
    assert got.status == 500 and body["error"] == "api_key_missing" and "--secrets-file" in body["fix"]


def test_8b_entrypoint_target_not_found_never_shows_the_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    default, _ = _worker(tmp_path, monkeypatch, target="server:application")
    got = asyncio.run(default(_Env(KEY), None).fetch({"path": "/who"}))
    body = json.loads(got.body)
    assert body["error"] == "entrypoint_target_not_found" and "server:app" in body["fix"]
    assert KEY not in got.body


def test_8b_entrypoint_import_error_hides_the_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    default, _ = _worker(tmp_path, monkeypatch, server='import os\nraise RuntimeError("bad key " + os.environ["SATSGATE_API_KEY"])\n')
    got = asyncio.run(default(_Env(KEY), None).fetch({"path": "/who"}))
    body = json.loads(got.body)
    assert body["error"] == "entrypoint_import_failed" and KEY not in got.body and "<key>" in body["detail"]


def test_8b_entrypoint_rejects_a_bad_target() -> None:
    from satsgate import cloudflare as helper

    with pytest.raises(ValueError, match='entrypoint\\("server:app"\\)'):
        helper.entrypoint("server.py")


def test_8b_buyer_address_only_when_missing() -> None:
    from satsgate.cloudflare import _with_buyer_address

    scope = {"type": "http", "client": None, "headers": [(b"cf-connecting-ip", b"198.51.100.4")]}
    assert _with_buyer_address(scope)["client"] == ("198.51.100.4", 0)
    kept = {"type": "http", "client": ("10.0.0.1", 5), "headers": [(b"cf-connecting-ip", b"198.51.100.4")]}
    assert _with_buyer_address(kept) is kept
    assert _with_buyer_address({"type": "http", "client": None, "headers": []})["client"] is None


def test_8b_importing_satsgate_does_not_import_workers() -> None:
    import satsgate.cloudflare  # noqa: F401

    assert "workers" not in sys.modules or getattr(sys.modules["workers"], "__file__", None) is None
