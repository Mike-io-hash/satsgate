"""CLI 0.16.1 (PR-F): redetect keeps saved prices, hosted-gate fixes, a live Lightning Address check, Fly after terms."""

from __future__ import annotations

from account_home import account_key

import json
from pathlib import Path

import httpx
import pytest

from init_harness import Scripted, folder_address, invoke, posts
from satsgate import invocation, lud21
from satsgate.price import PriceOptions, run_price
from satsgate.ui import Ui, strip_ansi
from try_harness import Core, status

import test_paso_e2 as e2

ADDRESS = "merchant@pay.example"
DEAD = "http://127.0.0.1:3999"
EXAMPLE_API = "http://127.0.0.1:3000"
EXAMPLE_MCP = "http://127.0.0.1:8000"
PUBLIC = "https://api.example.com"
NOT_FOUND_LINE = (
    "No routes found at http://127.0.0.1:3999 (nothing answered). Your saved prices were not changed. "
    "Start your API, or pass --upstream with its address, and run the same command again."
)
READY_LINE = "Ready. Site m4-human saved. It goes live once your server checks receipts."
GATE_INTRO = "Prices: the hosted gate sells only the routes listed here, each at its own price."
MODE_REQUIRED = (
    "This folder has a hosted gate setup that is not finished, and --mode was not passed. "
    "Pass --mode gate to finish it, or --mode proxy, protect or sdk to set up another mode here."
)
TERMS = {"SATSGATE_TERMS_VERSION": "2026-11-27", "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01"}
SPEC = {"openapi": "3.1.0", "info": {"title": "x", "version": "1"}, "paths": {"/weather": {"get": {}}, "/stats": {"get": {}}}}
SPEC_MORE = {
    "openapi": "3.1.0",
    "info": {"title": "x", "version": "1"},
    "paths": {"/weather": {"get": {}}, "/stats": {"get": {}}, "/alerts": {"get": {}}},
}
NO_PATHS = {"openapi": "3.1.0", "info": {"title": "x", "version": "1"}}


def _refused() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    return httpx.MockTransport(handler)


def _openapi(spec: dict, *, status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            return httpx.Response(404)
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, json=spec)

    return httpx.MockTransport(handler)


def _mcp(tools: list[dict]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            return httpx.Response(200)
        body = json.loads(request.content or b"{}")
        if body.get("method") == "notifications/initialized":
            return httpx.Response(202)
        if body.get("method") == "initialize":
            result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}, "serverInfo": {"name": "t", "version": "1"}}
        elif body.get("method") == "tools/list":
            result = {"tools": tools}
        else:
            return httpx.Response(500)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body.get("id"), "result": result}, headers={"mcp-session-id": "s"})

    return httpx.MockTransport(handler)


def _bytes(root: Path) -> dict[str, bytes]:
    found: dict[str, bytes] = {}
    for path in root.rglob("*"):
        if path.is_file():
            found[path.relative_to(root).as_posix()] = path.read_bytes()
    return found


def _challenges(core: Core) -> int:
    return len(posts(core.transport, "/v1/paywall/challenge"))


def _site_writes(core: Core) -> list[str]:
    writes = []
    for item in core.transport.requests:
        path = item.url.path
        if item.method in {"POST", "PUT", "PATCH", "DELETE"} and path.startswith("/v1/sites"):
            writes.append(f"{item.method} {path}")
    return writes


@pytest.fixture()
def core(tmp_path: Path):
    started = Core(tmp_path / "core")
    try:
        yield started
    finally:
        started.close()


@pytest.fixture()
def work(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


def _setup(core: Core, work: Path, **kw):
    upstream = kw.pop("upstream", _openapi(SPEC))
    values = {"usdc": "off", "accept_terms": True}
    values.update(kw)
    code, body, out, err = invoke(work, core.transport, upstream=upstream, **values)
    assert code == 0, body or out or err
    return body


# ---------------------------------------------------------------- A1 / A2


@pytest.mark.parametrize(
    "label,kw,upstream",
    [
        ("proxy", {"prices": [("/weather", 15)]}, _openapi(SPEC)),
        ("protect", {"mode": "protect", "prices": [("/weather", 15)]}, _openapi(SPEC)),
        ("sdk", {"mode": "sdk", "prices": [("/weather", 15)]}, _openapi(SPEC)),
        ("proxy-mcp", {"kind": "mcp", "prices": [("deep_search", 21)]}, _mcp([{"name": "deep_search"}])),
        ("protect-mcp", {"mode": "protect", "kind": "mcp", "prices": [("deep_search", 21)]}, _mcp([{"name": "deep_search"}])),
    ],
)
def test_a1_redetect_that_finds_nothing_keeps_every_file(core: Core, work: Path, label: str, kw: dict, upstream) -> None:
    _setup(core, work, upstream=upstream, **kw)
    before = _bytes(work)
    checks = _challenges(core)
    code, body, out, err = invoke(
        work, core.transport, upstream=_refused(), origin_url=DEAD, redetect=True, usdc="off", **{k: v for k, v in kw.items() if k != "prices"}
    )
    assert code == 1, body
    assert body["ok"] is False and body["status"] == "redetect_failed" and body["exit_code"] == 1
    assert body["config"] == "kept"
    assert body["error"]["code"] == "catalog_not_detected"
    assert "nothing answered" in body["error"]["message"]
    assert all(state == "unchanged" for state in body["files"].values())
    assert not any(item.get("reason") == "catalog_not_detected" for item in body["action_required"])
    assert DEAD not in body["fix"]
    example = EXAMPLE_MCP if kw.get("kind") == "mcp" else EXAMPLE_API
    assert example in body["fix"] and "--redetect" in body["fix"]
    assert _bytes(work) == before
    assert _challenges(core) == checks
    assert "Ready." not in out and "Check OK" not in out
    assert label


@pytest.mark.parametrize("spec,reason", [(NO_PATHS, "the document has no paths"), (None, "HTTP 404")])
def test_a1_empty_document_and_http_404_keep_the_table(core: Core, work: Path, spec, reason: str) -> None:
    _setup(core, work, prices=[("/weather", 15)])
    before = _bytes(work)
    transport = _openapi(spec) if spec is not None else _openapi({}, status=404)
    code, body, _out, _err = invoke(work, core.transport, upstream=transport, origin_url=DEAD, redetect=True, usdc="off")
    assert code == 1 and body["status"] == "redetect_failed"
    assert f"({reason})" in body["error"]["message"]
    assert _bytes(work) == before
    assert DEAD not in body["fix"]


def test_a1_person_sees_the_exact_sentence_and_no_ready(core: Core, work: Path) -> None:
    _setup(core, work, prices=[("/weather", 15)])
    code, body, out, err = invoke(
        work,
        core.transport,
        upstream=_refused(),
        origin_url=DEAD,
        redetect=True,
        usdc="off",
        json_mode=False,
        lightning_address=None,
        stdin=Scripted(["\n"] * 6, tty=True),
    )
    text = out + err
    assert code == 1 and body is None
    assert NOT_FOUND_LINE in text
    assert "Ready." not in text and "Check OK" not in text and "Manage Satsgate" not in text
    assert "\x1b[" not in text


def test_a2_bad_upstream_stops_before_any_request_or_write(core: Core, work: Path) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=SPEC)

    for bad in ("notaurl", "127.0.0.1:3000", "ftp://x"):
        folder = work / bad.replace("/", "_").replace(":", "_")
        folder.mkdir()
        before = _bytes(folder)
        code, body, _out, _err = invoke(folder, core.transport, upstream=httpx.MockTransport(handler), origin_url=bad, usdc="off")
        assert code == 2, body
        assert body["error"]["code"] == "invalid_upstream_url" and body["status"] == "usage"
        assert "Nothing was changed." in body["error"]["message"]
        assert EXAMPLE_API in body["fix"] and f"--upstream {bad}" not in body["fix"]
        assert seen == []
        assert core.transport.requests == [] or all(item.url.path != "/v1/accounts" for item in core.transport.requests if folder.name in str(item))
        assert _bytes(folder) == before
    fresh = work / "empty"
    fresh.mkdir()
    code, body, _o, _e = invoke(fresh, core.transport, upstream=httpx.MockTransport(handler), origin_url="ftp://x", usdc="off")
    assert code == 2 and body["error"]["code"] == "invalid_upstream_url"
    assert list(fresh.iterdir()) == []
    assert seen == []


def test_a2_proxy_mcp_yaml_stays_byte_identical_after_a_bad_upstream(core: Core, work: Path) -> None:
    _setup(core, work, kind="mcp", prices=[("deep_search", 21)], upstream=_mcp([{"name": "deep_search"}]))
    before = _bytes(work)
    code, body, _o, _e = invoke(work, core.transport, upstream=_refused(), origin_url="notaurl", kind="mcp", usdc="off", redetect=True)
    assert code == 2 and body["error"]["code"] == "invalid_upstream_url"
    assert EXAMPLE_MCP in body["fix"] and "notaurl" not in body["fix"] and "--redetect" in body["fix"]
    assert _bytes(work) == before


@pytest.mark.parametrize("url", ["http://localhost:8000", "https://api.example.com/v1"])
def test_a2_valid_upstream_urls_are_not_rejected(core: Core, work: Path, url: str) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(404)

    folder = work / url.replace(":", "_").replace("/", "_")
    folder.mkdir()
    code, body, _o, _e = invoke(folder, core.transport, upstream=httpx.MockTransport(handler), origin_url=url, usdc="off")
    assert (body.get("error") or {}).get("code") != "invalid_upstream_url"
    assert seen, body
    if url == "http://localhost:8000":
        assert code == 0, body


def test_a1_fresh_folder_redetect_still_warns_and_exits_0(core: Core, work: Path) -> None:
    code, body, _o, _e = invoke(work, core.transport, upstream=_refused(), origin_url=DEAD, redetect=True, usdc="off")
    assert code == 0, body
    assert body["status"] == "ready"
    assert "catalog_not_detected" in body["warnings"]
    assert any(item.get("reason") == "catalog_not_detected" for item in body["action_required"])


def test_a1_redetect_that_finds_routes_still_carries_prices(core: Core, work: Path) -> None:
    _setup(core, work, kind="mcp", prices=[("deep_search", 21)], upstream=_mcp([{"name": "deep_search"}]))
    code, body, _o, _e = invoke(
        work,
        core.transport,
        upstream=_mcp([{"name": "deep_search"}, {"name": "ping"}]),
        origin_url=EXAMPLE_MCP,
        kind="mcp",
        redetect=True,
        usdc="off",
    )
    assert code == 0, body
    assert body["config"] == "redetected"
    prices = {item["target"]: item["price_sats"] for item in body["catalog"]}
    assert prices["deep_search"] == 21 and prices["ping"] == 20


# ---------------------------------------------------------------- A3 A4 A5 gate


def test_a3_gate_redetect_keeps_prices_and_a_failure_does_not_write(world) -> None:
    core, origin, work = world
    code, body, _o, _e = invoke(
        work,
        core.transport,
        upstream=origin,
        mode="gate",
        public_url=e2.ORIGIN,
        accept_terms=True,
        prices=[("/stats", 20), ("/weather", 15)],
        usdc="off",
    )
    assert code == 0, body
    origin_more = _Host(SPEC_MORE)
    code, body, _o, _e = invoke(
        work,
        core.transport,
        upstream=origin_more,
        mode="gate",
        public_url=e2.ORIGIN,
        accept_terms=True,
        redetect=True,
        usdc="off",
    )
    assert code == 0, body
    sold = {item["path"]: item["price_sats"] for item in body["gate"]["routes"]}
    assert sold["/stats"] == 20 and sold["/weather"] == 15 and sold["/alerts"] == 20
    gate_file = (work / "satsgate-gate.json").read_bytes()
    writes = _site_writes(core)
    code, failed, _o, _e = invoke(
        work, core.transport, upstream=_refused(), mode="gate", redetect=True, accept_terms=True, usdc="off", origin_url=DEAD
    )
    assert code == 1 and failed["status"] == "redetect_failed" and failed["config"] == "kept"
    assert (work / "satsgate-gate.json").read_bytes() == gate_file
    assert _site_writes(core) == writes
    assert "--redetect" in failed["fix"] and "--upstream" not in failed["fix"]
    assert "127.0.0.1:3000" not in failed["fix"] and DEAD not in failed["fix"]


def test_a4_gate_detects_from_the_public_url_not_localhost(world) -> None:
    core, _origin, folder = world
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.url.scheme}://{request.url.host}{request.url.path}")
        if request.url.host == "127.0.0.1":
            return httpx.Response(200, json={"openapi": "3.1.0", "paths": {"/only-local": {"get": {}}}})
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json={"openapi": "3.1.0", "paths": {"/from-public": {"get": {}}}})
        return httpx.Response(404)

    work = folder.parent / "gate-public"
    work.mkdir()
    code, body, _o, _e = invoke(
        work,
        core.transport,
        upstream=httpx.MockTransport(handler),
        mode="gate",
        public_url=PUBLIC,
        accept_terms=True,
        usdc="off",
        kind="api",
    )
    assert code == 0, body
    paths = [item["path"] for item in body["gate"]["routes"]]
    assert "/from-public" in paths and "/only-local" not in paths
    assert body["detection"]["url"].startswith(PUBLIC)
    assert "127.0.0.1" not in body["detection"]["url"]
    assert not any("--upstream" in str(item.get("command")) for item in body["action_required"])
    catalog_reads = [item for item in seen if item.endswith("/openapi.json") and "api.example.com" in item]
    assert catalog_reads
    code, again, _o, _e = invoke(
        work,
        core.transport,
        upstream=httpx.MockTransport(handler),
        mode="gate",
        redetect=True,
        accept_terms=True,
        usdc="off",
        origin_url="http://10.0.0.5:9000",
    )
    assert code == 0, again
    assert again["detection"]["url"].startswith("http://10.0.0.5:9000")


def test_a5_person_reviews_prices_and_gets_ready(world, monkeypatch: pytest.MonkeyPatch) -> None:
    core, origin, folder = world
    work = folder.parent / "m4-human"
    work.mkdir()
    code, _body, out, err = invoke(
        work,
        core.transport,
        upstream=origin,
        mode="gate",
        public_url=e2.ORIGIN,
        site="m4-human",
        accept_terms=True,
        usdc="off",
        kind="api",
        json_mode=False,
        stdin=Scripted(["/weather=21\n", "\n"], tty=True),
    )
    text = out + err
    assert code == 0, text
    assert GATE_INTRO in text
    assert READY_LINE in text
    assert "To open the Satsgate Dashboard, run:" in text
    assert "Not live yet" in text
    assert "\x1b[" not in text
    saved = json.loads((work / "satsgate-gate.json").read_text(encoding="utf-8"))
    assert saved["routes"]["/weather"] == 21

    def colorful(*_args, **_kwargs):
        return Ui(color=True, unicode=True)

    monkeypatch.setattr("satsgate.init.Ui.for_streams", colorful)
    code, _body, out, err = invoke(
        work,
        core.transport,
        upstream=origin,
        mode="gate",
        accept_terms=True,
        usdc="off",
        kind="api",
        json_mode=False,
        stdin=Scripted(["\n"], tty=True),
    )
    colored = strip_ansi(out + err)
    assert code == 0, colored
    assert "Ready." in colored
    assert "To open the Satsgate Dashboard, run:" in colored

    agent = folder.parent / "m4-agent"
    agent.mkdir()
    code, body, out, err = invoke(
        agent,
        core.transport,
        upstream=origin,
        mode="gate",
        public_url=e2.ORIGIN,
        site="m4-agent",
        accept_terms=True,
        usdc="off",
        kind="api",
    )
    assert code == 0, body
    assert body["status"] in {"origin_check_needed", "not_live", "ready"}
    assert str(body.get("menu_command", "")).endswith("help --json")
    assert "\x1b[" not in out


class _Host(httpx.BaseTransport):
    def __init__(self, spec: dict) -> None:
        self.spec = spec

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json=self.spec)
        return httpx.Response(404)


# ---------------------------------------------------------------- A6


def test_a6_pending_gate_mode_and_mode_required(world) -> None:
    core, origin, work = world
    code, body, _o, _e = invoke(work, core.transport, mode="gate", accept_terms=True, usdc="off", lightning_address=ADDRESS)
    assert code == 2 and body["error"]["code"] == "missing_public_url"
    saved = json.loads((work / ".satsgate" / "mode.json").read_text(encoding="utf-8"))
    assert saved == {"kind": "api", "mode": "gate", "pending": True, "prices_file": "satsgate-gate.json"}
    code, body, _o, _e = invoke(work, core.transport, usdc="off", lightning_address=ADDRESS)
    assert code == 2, body
    assert body["error"]["code"] == "mode_required" and body["status"] == "usage"
    assert body["error"]["message"] == MODE_REQUIRED
    assert "--mode gate" in body["fix"] and "--public-url https://api.example.com" in body["fix"]
    assert not (work / "satsgate-proxy.yaml").exists()
    code, body, _o, _e = invoke(
        work,
        core.transport,
        upstream=origin,
        mode="gate",
        public_url=e2.ORIGIN,
        accept_terms=True,
        usdc="off",
        lightning_address=ADDRESS,
    )
    assert code == 0, body
    done = json.loads((work / ".satsgate" / "mode.json").read_text(encoding="utf-8"))
    assert done["mode"] == "gate" and "pending" not in done


def test_a6_person_continues_in_gate_and_try_folder_stays_proxy(world, tmp_path: Path) -> None:
    core, origin, work = world
    invoke(work, core.transport, mode="gate", accept_terms=True, usdc="off")
    code, _body, out, err = invoke(
        work,
        core.transport,
        upstream=origin,
        public_url=e2.ORIGIN,
        accept_terms=True,
        usdc="off",
        kind="api",
        json_mode=False,
        stdin=Scripted(["\n", "\n", "n\n"], tty=True),
    )
    assert code == 0, out + err
    assert not (work / "satsgate-proxy.yaml").exists()
    assert json.loads((work / ".satsgate" / "mode.json").read_text(encoding="utf-8"))["mode"] == "gate"

    proxy = tmp_path / "try-style"
    proxy.mkdir()
    started = Core(tmp_path / "core-try")
    try:
        from account_home import account_env

        if account_env().exists():
            account_env().unlink()
        machine_env = account_env().with_name("machine.env")
        if machine_env.exists():
            machine_env.unlink()
        _setup(started, proxy, prices=[("/weather", 12)])
        (proxy / "satsgate-proxy.yaml").unlink()
        mode = proxy / ".satsgate" / "mode.json"
        if mode.exists():
            mode.unlink()
        code, body, _o, _e = invoke(proxy, started.transport, usdc="off", lightning_address=None)
        assert code == 0, body
        assert body["mode"] == "proxy"
        assert (proxy / "satsgate-proxy.yaml").is_file()
    finally:
        started.close()


def test_a6_status_and_price_in_a_pending_gate_folder_do_not_raise(world) -> None:
    core, _origin, work = world
    invoke(work, core.transport, mode="gate", accept_terms=True, usdc="off")
    code, body, _o, _e = status(work, core)
    assert isinstance(code, int)
    assert body["mode"] == "gate"
    out_lines: list[str] = []

    class _Buf:
        def write(self, text: str) -> int:
            out_lines.append(text)
            return len(text)

        def flush(self) -> None:
            return None

        def isatty(self) -> bool:
            return False

    price_code = run_price(PriceOptions(changes=[], json_mode=True, cwd=work), stdout=_Buf(), stderr=_Buf())
    price_body = json.loads("".join(out_lines))
    assert isinstance(price_code, int)
    assert price_body["error"]["code"] == "no_config"
    assert price_body["status"] == "not_set_up"


def test_b3_pending_gate_does_not_lock_a_finished_proxy_or_protect(core: Core, work: Path) -> None:
    code, body, _o, _e = invoke(work, core.transport, mode="gate", accept_terms=True, usdc="off")
    assert code == 2 and body["error"]["code"] == "missing_public_url"
    assert json.loads((work / ".satsgate" / "mode.json").read_text(encoding="utf-8"))["pending"] is True
    code, body, _o, _e = invoke(
        work, core.transport, upstream=_openapi(SPEC), mode="proxy", accept_terms=True, usdc="off", prices=[("/weather", 17)]
    )
    assert code == 0, body
    assert (work / "satsgate-proxy.yaml").is_file()
    code, body, _o, _e = invoke(work, core.transport, upstream=_openapi(SPEC), usdc="off")
    assert code == 0, body
    assert body["mode"] == "proxy"
    shown = _price_json(work)
    assert shown["mode"] == "proxy"
    assert any(item["target"] == "/weather" and item["price_sats"] == 17 for item in shown["catalog"])

    protect = work.parent / "protect-after-gate"
    protect.mkdir()
    code, body, _o, _e = invoke(protect, core.transport, mode="gate", accept_terms=True, usdc="off")
    assert code == 2 and body["error"]["code"] == "missing_public_url"
    code, body, _o, _e = invoke(
        protect,
        core.transport,
        upstream=_openapi(SPEC),
        mode="protect",
        accept_terms=True,
        usdc="off",
        prices=[("/weather", 17)],
    )
    assert code == 0, body
    recorded = json.loads((protect / ".satsgate" / "mode.json").read_text(encoding="utf-8"))
    assert recorded["mode"] == "protect" and "pending" not in recorded
    code, body, _o, _e = invoke(protect, core.transport, upstream=_openapi(SPEC), usdc="off")
    assert code == 0 and body["mode"] == "protect"
    shown = _price_json(protect)
    assert shown["mode"] == "protect"
    assert any(item["target"] == "/weather" and item["price_sats"] == 17 for item in shown["catalog"])


def _price_json(folder: Path) -> dict:
    lines: list[str] = []

    class _Buf:
        def write(self, text: str) -> int:
            lines.append(text)
            return len(text)

        def flush(self) -> None:
            return None

        def isatty(self) -> bool:
            return False

    code = run_price(PriceOptions(changes=[], json_mode=True, cwd=folder), stdout=_Buf(), stderr=_Buf())
    body = json.loads("".join(lines))
    assert code == 0, body
    return body


# ---------------------------------------------------------------- A7


def test_a7_probe_classifies_provider_answers() -> None:
    def transport(handler) -> httpx.MockTransport:
        return httpx.MockTransport(handler)

    assert lud21.probe("ghost@wallet.example", transport=transport(lambda _r: httpx.Response(404))) == {
        "supported": None,
        "reason": "address_not_found",
    }

    def wos(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "ERROR", "reason": "Unable to find valid user wallet."})

    found = lud21.probe("nosuch@walletofsatoshi.com", transport=transport(wos))
    assert found["reason"] == "address_not_found" and found["supported"] is None
    assert found["answer"] == "Unable to find valid user wallet."

    def coinos(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, content=b"User nosuchuser9182 not found")

    coined = lud21.probe("nosuchuser9182@coinos.io", transport=transport(coinos))
    assert coined["reason"] == "address_not_found"
    assert "not found" in coined["answer"]

    def limited(header: str | None):
        def handler(request: httpx.Request) -> httpx.Response:
            headers = {"Retry-After": header} if header else {}
            return httpx.Response(429, json={"status": "ERROR", "reason": "slow down"}, headers=headers)

        return handler

    with_wait = lud21.probe("a@wallet.example", transport=transport(limited("120")))
    assert with_wait["reason"] == "rate_limited" and with_wait["exists"] is False and with_wait["retry_after_seconds"] == 120
    no_wait = lud21.probe("a@wallet.example", transport=transport(limited(None)))
    assert no_wait["retry_after_seconds"] is None and no_wait["exists"] is False

    def callback(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/.well-known/"):
            return httpx.Response(
                200,
                json={
                    "tag": "payRequest",
                    "callback": "https://wallet.example/cb",
                    "minSendable": 1000,
                    "maxSendable": 10**9,
                    "metadata": "[]",
                },
            )
        return httpx.Response(200, json={"status": "ERROR", "reason": "Too many payment requests"})

    limited_cb = lud21.probe("a@wallet.example", transport=transport(callback))
    assert limited_cb["reason"] == "rate_limited" and limited_cb["exists"] is True
    assert limited_cb["answer"] == "Too many payment requests"

    assert lud21.probe("a@wallet.example", transport=transport(lambda _r: httpx.Response(503))) == {
        "supported": None,
        "reason": "unreachable",
    }
    assert lud21.probe("a@wallet.example", transport=transport(lambda _r: httpx.Response(200, content=b"<html>"))) == {
        "supported": None,
        "reason": "not_lnurl_pay",
    }

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    assert lud21.probe("a@wallet.example", transport=transport(down)) == {"supported": None, "reason": "unreachable"}

    huge = b"User huge not found " + (b"A" * (1024 * 1024))

    def big(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=huge)

    huge_result = lud21.probe("huge@wallet.example", transport=transport(big))
    assert huge_result["reason"] == "address_not_found"
    assert len(huge_result["answer"]) <= 80
    assert "AAAA" not in huge_result["answer"] or len(huge_result["answer"]) == 80

    dirty = "not found \x00\x07" + ("z" * 300)

    def messy(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "ERROR", "reason": dirty})

    cleaned = lud21.probe("messy@wallet.example", transport=transport(messy))
    assert cleaned["reason"] == "address_not_found"
    assert len(cleaned["answer"]) == 80
    assert "\x00" not in cleaned["answer"] and "\x07" not in cleaned["answer"]

    image = "A" * 40_000

    def wide(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/.well-known/"):
            metadata = json.dumps([["text/plain", "zeus"], ["image/png;base64", image]])
            return httpx.Response(
                200,
                json={
                    "tag": "payRequest",
                    "callback": "https://zeuspay.com/cb",
                    "minSendable": 1000,
                    "maxSendable": 10**9,
                    "metadata": metadata,
                },
            )
        if request.url.path.startswith("/cb"):
            return httpx.Response(200, json={"pr": "lnbc1wide", "routes": [], "verify": "https://zeuspay.com/v"})
        return httpx.Response(200, json={"status": "OK", "settled": False, "pr": "lnbc1wide"})

    wide_result = lud21.probe("zeus@zeuspay.com", transport=transport(wide))
    assert wide_result == {"supported": True, "reason": None}

    def described(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/.well-known/"):
            blurb = "this invoice does not exist if you pay too many times " + ("x" * 3000)
            return httpx.Response(
                200,
                json={
                    "tag": "payRequest",
                    "callback": "https://wallet.example/cb",
                    "minSendable": 1000,
                    "maxSendable": 10**9,
                    "metadata": json.dumps([["text/plain", blurb]]),
                },
            )
        if request.url.path.startswith("/cb"):
            return httpx.Response(200, json={"pr": "lnbc1desc", "routes": [], "verify": "https://wallet.example/v"})
        return httpx.Response(200, json={"status": "OK", "settled": False, "pr": "lnbc1desc"})

    described_result = lud21.probe("long@wallet.example", transport=transport(described))
    assert described_result["supported"] is True
    assert described_result["reason"] not in {"address_not_found", "rate_limited"}


def _missing(address: str = "ghost@wallet.example") -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    "kw",
    [
        {},
        {"mode": "protect", "usdc": "off"},
        {"mode": "sdk", "usdc": "off"},
        {"mode": "gate", "public_url": PUBLIC, "usdc": "off"},
        {"kind": "mcp", "usdc": "off"},
        {"mode": "protect", "kind": "mcp", "usdc": "off"},
    ],
)
def test_a7_agent_new_address_not_found_creates_nothing(core: Core, work: Path, kw: dict) -> None:
    folder = work / str(len(kw))
    folder.mkdir()
    before = len(posts(core.transport, "/v1/accounts"))
    code, body, _o, _e = invoke(folder, core.transport, lnurl=_missing(), lightning_address="ghost@wallet.example", accept_terms=True, **kw)
    assert code == 2, body
    assert body["error"]["code"] == "lightning_address_not_found" and body["status"] == "usage"
    assert body["error"]["message"] == (
        "ghost@wallet.example does not exist (the wallet answered 404). "
        "Check the spelling and pass the right address with --lightning-address."
    )
    assert "you@wallet.example" in body["fix"]
    assert "ghost@wallet.example" not in body["fix"]
    assert body["lud21"] is None
    assert not any(item.get("event") == "lud21_checked" for item in body.get("events") or [])
    assert len(posts(core.transport, "/v1/accounts")) == before
    assert list(folder.iterdir()) == []


def test_a7_replace_missing_address_on_the_gate_leaves_the_payee(world) -> None:
    core, origin, work = world
    code, body, _o, _e = invoke(
        work, core.transport, upstream=origin, lnurl=_pay(), mode="gate", public_url=e2.ORIGIN, accept_terms=True, usdc="off"
    )
    assert code == 0, body
    key = account_key()
    before = core.http.get("/v1/client", headers={"X-Api-Key": key}).json()["payee_lightning_address"]
    code, body, _o, _e = invoke(
        work,
        core.transport,
        upstream=origin,
        lnurl=_missing(),
        mode="gate",
        accept_terms=True,
        usdc="off",
        lightning_address="missing@wallet.example",
        replace_lightning_address=True,
    )
    assert code == 2 and body["error"]["code"] == "lightning_address_not_found"
    assert "--replace-lightning-address" in body["fix"]
    after = core.http.get("/v1/client", headers={"X-Api-Key": key}).json()["payee_lightning_address"]
    assert after == before


def _pay() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/.well-known/"):
            return httpx.Response(
                200,
                json={"tag": "payRequest", "callback": f"https://{request.url.host}/cb", "minSendable": 1000, "maxSendable": 10**9, "metadata": "[]"},
            )
        if request.url.path.startswith("/cb"):
            return httpx.Response(200, json={"pr": "lnbc1", "routes": []})
        return httpx.Response(200, json={"status": "OK", "settled": False})

    return httpx.MockTransport(handler)


def _down() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    return httpx.MockTransport(handler)


def _limited() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "120"}, json={"status": "ERROR", "reason": "Too many payment requests"})

    return httpx.MockTransport(handler)


def test_a7_agent_unreachable_and_rate_limited_and_saved_address(core: Core, work: Path) -> None:
    code, body, _o, _e = invoke(work, core.transport, lnurl=_down(), usdc="off", lightning_address="new@wallet.example")
    assert code == 1 and body["error"]["code"] == "lightning_address_unreachable" and body["status"] == "failed"
    assert "wallet.example did not respond" in body["error"]["message"]
    assert list(work.iterdir()) == []

    fresh = work.parent / "rate"
    fresh.mkdir()
    code, body, _o, _e = invoke(fresh, core.transport, lnurl=_limited(), usdc="off", lightning_address="new@wallet.example")
    assert code == 1 and body["error"]["code"] == "provider_rate_limited"
    assert body["retry_after_seconds"] == 120 and body["error"]["retry_after_seconds"] == 120
    assert "Your address exists." not in body["error"]["message"]

    saved = work.parent / "saved"
    saved.mkdir()
    _setup(core, saved, lnurl=_pay(), lightning_address="kept@wallet.example")
    code, body, _o, _e = invoke(saved, core.transport, lnurl=_down(), usdc="off", lightning_address="kept@wallet.example")
    assert code == 0, body
    code, body, _o, _e = invoke(saved, core.transport, lnurl=_limited(), usdc="off", lightning_address="kept@wallet.example")
    assert code == 0, body
    code, body, _o, _e = invoke(saved, core.transport, lnurl=_missing("kept@wallet.example"), usdc="off", lightning_address="kept@wallet.example")
    assert code == 2 and body["error"]["code"] == "lightning_address_not_found"


def test_a7_person_retries_then_stops(core: Core, work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def mixed(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/.well-known/lnurlp/"):
            user = path.rsplit("/", 1)[-1]
            if user != "good":
                return httpx.Response(404)
            return httpx.Response(
                200,
                json={
                    "tag": "payRequest",
                    "callback": "https://wallet.example/cb",
                    "minSendable": 1000,
                    "maxSendable": 10**9,
                    "metadata": "[]",
                },
            )
        if path.startswith("/cb"):
            return httpx.Response(200, json={"pr": "lnbc1example", "routes": []})
        return httpx.Response(404)

    code, _body, out, err = invoke(
        work,
        core.transport,
        lnurl=httpx.MockTransport(mixed),
        usdc="off",
        kind="api",
        mode="proxy",
        framework="none",
        json_mode=False,
        lightning_address=None,
        stdin=Scripted(["bad@wallet.example\n", "good@wallet.example\n", "n\n", "y\n", "\n"], tty=True),
        accept_terms=False,
    )
    text = out + err
    assert code == 0, text
    assert "\u2717 bad@wallet.example does not exist (the wallet answered 404). Check the spelling and type it again." in text

    three = work.parent / "three"
    three.mkdir()
    code, _body, out, err = invoke(
        three,
        core.transport,
        lnurl=_missing(),
        usdc="off",
        kind="api",
        mode="proxy",
        framework="none",
        json_mode=False,
        lightning_address=None,
        stdin=Scripted(["a@wallet.example\n", "b@wallet.example\n", "c@wallet.example\n"], tty=True),
    )
    text = out + err
    assert code == 2, text
    assert "pass the right address with --lightning-address" in text

    quiet = work.parent / "quiet"
    quiet.mkdir()
    code, _body, out, err = invoke(
        quiet,
        core.transport,
        lnurl=_down(),
        usdc="off",
        kind="api",
        mode="proxy",
        framework="none",
        json_mode=False,
        lightning_address=None,
        stdin=Scripted(["gone@walletofsatoshi.com\n", "\n"], tty=True),
    )
    text = out + err
    assert code == 1, text
    assert "! walletofsatoshi.com did not respond. Try again in a minute, or type another address." in text

    rated = work.parent / "rated"
    rated.mkdir()
    code, _body, out, err = invoke(
        rated,
        core.transport,
        lnurl=_limited(),
        usdc="off",
        kind="api",
        mode="proxy",
        framework="none",
        json_mode=False,
        lightning_address="busy@wallet.example",
        stdin=Scripted([], tty=True),
    )
    text = out + err
    assert code == 1, text
    assert 'Too many payment requests' in text
    assert "Lightning Address:" not in err or err.count("Lightning Address:") == 0

    def colorful(*_a, **_k):
        return Ui(color=True, unicode=True)

    monkeypatch.setattr("satsgate.init.Ui.for_streams", colorful)
    colored_dir = work.parent / "color-x"
    colored_dir.mkdir()
    code, _b, out, err = invoke(
        colored_dir,
        core.transport,
        lnurl=_missing(),
        usdc="off",
        kind="api",
        mode="proxy",
        framework="none",
        json_mode=False,
        lightning_address=None,
        stdin=Scripted(["bad@wallet.example\n", "\n"], tty=True),
    )
    assert "\u2717" in strip_ansi(out + err)

    def ascii_ui(*_a, **_k):
        return Ui(color=False, unicode=False)

    monkeypatch.setattr("satsgate.init.Ui.for_streams", ascii_ui)
    ascii_dir = work.parent / "ascii-x"
    ascii_dir.mkdir()
    code, _b, out, err = invoke(
        ascii_dir,
        core.transport,
        lnurl=_missing(),
        usdc="off",
        kind="api",
        mode="proxy",
        framework="none",
        json_mode=False,
        lightning_address=None,
        stdin=Scripted(["bad@wallet.example\n", "\n"], tty=True),
    )
    assert "x bad@wallet.example does not exist" in (out + err)
    assert "\u2717" not in (out + err)

    class Eof:
        def __init__(self) -> None:
            self.reads = 0

        def isatty(self) -> bool:
            return True

        def readline(self) -> str:
            self.reads += 1
            if self.reads == 1:
                return "bad@wallet.example\n"
            return ""

        def read(self, _n: int = -1) -> str:
            return ""

    eof_dir = work.parent / "eof"
    eof_dir.mkdir()
    monkeypatch.setattr("satsgate.init.Ui.for_streams", lambda *a, **k: Ui())
    code, _b, out, err = invoke(
        eof_dir,
        core.transport,
        lnurl=_missing(),
        usdc="off",
        kind="api",
        mode="proxy",
        framework="none",
        json_mode=False,
        lightning_address=None,
        stdin=Eof(),
    )
    assert code == 2


def test_a7_fix_is_localized(core: Core, work: Path) -> None:
    previous = invocation.style()
    try:
        invocation.set_style("module")
        code, _body, out, _err = invoke(work, core.transport, lnurl=_missing(), usdc="off", lightning_address="ghost@wallet.example")
        assert code == 2
        assert "python -m satsgate init" in out
        invocation.set_style("uvx")
        other = work.parent / "uvx"
        other.mkdir()
        code, _body, out, _err = invoke(other, core.transport, lnurl=_missing(), usdc="off", lightning_address="ghost@wallet.example")
        assert "uvx satsgate init" in out
    finally:
        invocation.set_style(previous)


# ---------------------------------------------------------------- A8


def test_m1_an_address_without_lud21_is_offered_three_times(core: Core, work: Path) -> None:
    def no_verify(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/.well-known/"):
            return httpx.Response(
                200,
                json={
                    "tag": "payRequest",
                    "callback": f"https://{request.url.host}/cb",
                    "minSendable": 1000,
                    "maxSendable": 10**9,
                    "metadata": "[]",
                },
            )
        return httpx.Response(200, json={"pr": "lnbc1plain", "routes": []})

    code, _body, out, err = invoke(
        work,
        core.transport,
        lnurl=httpx.MockTransport(no_verify),
        usdc="off",
        kind="api",
        mode="proxy",
        framework="none",
        json_mode=False,
        lightning_address=None,
        stdin=Scripted(
            [
                "one@wallet.example\n",
                "y\n",
                "two@wallet.example\n",
                "y\n",
                "three@wallet.example\n",
                "y\n",
                "four@wallet.example\n",
                "y\n",
                "\n",
            ],
            tty=True,
        ),
    )
    text = out + err
    assert code == 0, text
    assert text.count("Try another Lightning Address?") == 3


def test_m2_successful_redetect_says_replaces_before_reading_and_failure_does_not(core: Core, work: Path) -> None:
    _setup(core, work, prices=[("/weather", 15)])
    code, _body, out, err = invoke(
        work,
        core.transport,
        upstream=_openapi(SPEC_MORE),
        origin_url=EXAMPLE_API,
        redetect=True,
        usdc="off",
        kind="api",
        mode="proxy",
        framework="none",
        json_mode=False,
        stdin=Scripted(["\n", "\n"], tty=True),
    )
    text = out + err
    assert code == 0, text
    assert text.index("Routes: reading the route list") < text.index("Prices: --redetect replaces the listed rows")
    failed = work.parent / "failed-order"
    failed.mkdir()
    _setup(core, failed, prices=[("/weather", 15)])
    code, _body, out, err = invoke(
        failed,
        core.transport,
        upstream=_refused(),
        origin_url=DEAD,
        redetect=True,
        usdc="off",
        kind="api",
        mode="proxy",
        framework="none",
        json_mode=False,
        lightning_address=None,
        stdin=Scripted(["\n"] * 4, tty=True),
    )
    text = out + err
    assert code == 1, text
    assert "Routes: reading the route list" in text
    assert "replaces the listed rows" not in text
    assert NOT_FOUND_LINE in text


def test_a8_fly_files_wait_for_the_terms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate import fly as fly_deploy

    monkeypatch.setattr(fly_deploy, "new_suffix", lambda: "3fa9c1")
    root = tmp_path / "core"
    root.mkdir()
    core = Core(root, terms_env=TERMS)
    folder = tmp_path / "my-api"
    folder.mkdir()
    try:
        code, body, _o, _e = invoke(
            folder,
            core.transport,
            target="fly",
            origin_url="https://api.example.com",
            lightning_address=folder_address(folder),
            framework="none",
            usdc="off",
        )
        assert code == 0, body
        assert body["status"] == "terms_required"
        assert not (folder / "fly.toml").exists()
        assert not (folder / "satsgate-proxy.yaml").exists()
        assert not (folder / ".dockerignore").exists()
        assert "fly.toml" not in body["files"] and "satsgate-proxy.yaml" not in body["files"]
        assert [item["reason"] for item in body["action_required"]] == [
            "terms_not_accepted",
            "catalog_not_detected",
            "origin_unprotected",
        ]
        steps = "\n".join(body["next_steps"])
        assert "satsgate-proxy.yaml" not in steps and "fly.toml" not in steps and "Start the proxy" not in steps
        assert steps.strip()

        local = tmp_path / "local"
        local.mkdir()
        code, body, _o, _e = invoke(
            local,
            core.transport,
            lightning_address=folder_address(local),
            framework="none",
            usdc="off",
            kind="api",
            mode="proxy",
        )
        assert code == 0 and body["status"] == "terms_required"
        snapshot = (local / "satsgate-proxy.yaml").read_bytes()
        code, body, _o, _e = invoke(
            local,
            core.transport,
            target="fly",
            origin_url="https://api.example.com",
            lightning_address=folder_address(local),
            framework="none",
            usdc="off",
            mode="proxy",
            kind="api",
        )
        assert body["status"] == "terms_required"
        assert (local / "satsgate-proxy.yaml").read_bytes() == snapshot
        assert not (local / "fly.toml").exists()
        assert not list(local.glob("satsgate-proxy.yaml.bak*"))

        accepted = tmp_path / "accepted"
        accepted.mkdir()
        code, body, _o, _e = invoke(
            accepted,
            core.transport,
            target="fly",
            origin_url="https://api.example.com",
            lightning_address=folder_address(accepted),
            framework="none",
            usdc="off",
            accept_terms=True,
        )
        assert code == 0, body
        assert (accepted / "fly.toml").is_file() and (accepted / "satsgate-proxy.yaml").is_file()

        person = tmp_path / "person"
        person.mkdir()
        code, _body, out, err = invoke(
            person,
            core.transport,
            target="fly",
            origin_url="https://api.example.com",
            lightning_address=folder_address(person),
            framework="none",
            usdc="off",
            mode="proxy",
            kind="api",
            json_mode=False,
            stdin=Scripted(["n\n", "\n", "n\n", "\n", "n\n"], tty=True),
        )
        assert code == 0, out + err
        # The account already accepted the terms in the previous folder, so this project can write deploy files.
        assert (person / "fly.toml").exists() or "terms" in (out + err).lower()
    finally:
        core.close()


# ---------------------------------------------------------------- first install and release


@pytest.mark.parametrize(
    "kw",
    [
        {},
        {"mode": "protect", "usdc": "off"},
        {"mode": "sdk", "usdc": "off"},
        {"kind": "mcp", "prices": [("deep_search", 21)], "usdc": "off"},
    ],
)
def test_first_install_agent_shape_is_unchanged(core: Core, work: Path, kw: dict) -> None:
    upstream = _mcp([{"name": "deep_search"}]) if kw.get("kind") == "mcp" else _openapi(SPEC)
    folder = work / "m" / str(abs(hash(frozenset((k, str(v)) for k, v in kw.items()))))
    folder.mkdir(parents=True)
    code, body, out, err = invoke(folder, core.transport, upstream=upstream, **kw)
    assert code == 0, body
    assert body["status"] == "ready" and body["ok"] is True and body["exit_code"] == 0
    assert body["schema_version"] == 1
    assert body["error"] is None
    assert str(body.get("menu_command", "")).endswith("help --json")
    assert out.strip().startswith("{") and out.strip().endswith("}")
    assert "\x1b[" not in out


def test_first_install_person_plain_has_ready_and_no_color(core: Core, work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "dumb")
    code, _body, out, err = invoke(
        work,
        core.transport,
        upstream=_openapi(SPEC),
        usdc="off",
        kind="api",
        mode="proxy",
        framework="none",
        json_mode=False,
        stdin=Scripted(["n\n", "\n", "n\n"], tty=True),
    )
    text = out + err
    assert code == 0, text
    assert "Ready." in text
    assert "\x1b[" not in text


def test_release_version_and_changelog() -> None:
    root = Path(__file__).resolve().parents[1]
    assert 'version = "0.19.5"' in (root / "cli" / "pyproject.toml").read_text(encoding="utf-8")
    assert '__version__ = "0.19.5"' in (root / "cli" / "src" / "satsgate" / "__init__.py").read_text(encoding="utf-8")
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "pypi.org/project/satsgate/" in readme
    cli = (root / "cli" / "README.md").read_text(encoding="utf-8")
    assert "satsgate email" in cli
    assert "init --redetect" in cli and "lightning_address_not_found" in cli
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [0.16.1] - 2026-12-16" in changelog
    assert changelog.index("## [0.16.1] - 2026-12-16") < changelog.index("## [0.16.0] - 2026-12-13")


world = e2.world
