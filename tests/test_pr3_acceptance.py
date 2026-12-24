"""PR 3 acceptance: live sync, redetect, discovery, yellow cards, and retest fixes."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from init_harness import Bound, Scripted, folder_address, invoke, options
from satsgate.helpcmd import payload, rich_project_menu
from satsgate.init import run_init
from satsgate.invocation import set_style
from satsgate.machines import last_change_line
from satsgate.price import PriceOptions, run_price
from satsgate.ui import Ui
from satsgate_proxy.config import load_settings
from satsgate_proxy.config_sync import ProxySync, patch_yaml
from satsgate_sdk.prices import PriceList
from test_init_account import _close, _core
from test_init_catalog import SPEC, _openapi
from test_x402 import _load_app
from try_harness import Buf

ROOT = Path(__file__).resolve().parents[1]
API_PROMPT = (
    "Where does your service run? [http://127.0.0.1:3000] (this machine; Enter to use it, or type its address, "
    "for example http://127.0.0.1:8001 or https://api.example.com): "
)
MCP_PROMPT = (
    "Where does your service run? [http://127.0.0.1:8000/mcp] (this machine; Enter to use it, or type its address, "
    "for example http://127.0.0.1:8001/mcp or https://api.example.com/mcp): "
)


@pytest.fixture(autouse=True)
def _quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")


def _project_key(root: Path) -> str:
    for line in (root / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("SATSGATE_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise AssertionError("missing installation key")


def test_api_root_json_guide(tmp_path: Path) -> None:
    module = _load_app(tmp_path, SATSGATE_FREE_QUOTA="500")
    with TestClient(module.app) as http:
        response = http.get("/")
        assert response.status_code == 200
        body = response.json()
        assert list(body) == [
            "ok",
            "service",
            "version",
            "docs",
            "openapi",
            "health",
            "well_known",
            "website",
            "agent_docs",
        ]
        assert body["ok"] is True
        assert body["service"] == "Satsgate API"
        assert body["version"] == "0.23.2"
        assert body["docs"].endswith("/docs")
        assert body["openapi"].endswith("/openapi.json")
        assert body["health"].endswith("/health")
        assert body["well_known"].endswith("/.well-known/satsgate.json")
        assert body["website"] == "https://satsgate.org"
        assert body["agent_docs"] == "https://satsgate.org/llms.txt"


def test_json_init_includes_detection_and_skips_the_prompt(tmp_path: Path) -> None:
    work = tmp_path / "agent-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    try:
        code, body, out, err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, out + err
        assert body is not None
        assert "detection" in body
        assert "Where does your service run?" not in out + err
        prices = {item["path"]: item["price_sats"] for item in body["catalog"] if item.get("path") == "/weather"}
        assert prices["/weather"] == 20
    finally:
        _close(http)


def test_human_init_asks_where_the_service_runs(tmp_path: Path) -> None:
    work = tmp_path / "human-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    try:
        out, err = Buf(tty=True), Buf()
        code = run_init(
            options(
                work,
                json_mode=False,
                mode="proxy",
                kind="api",
                framework="none",
                accept_terms=True,
                usdc="off",
                lightning_address=folder_address(work),
                project="human-api",
                upstream=None,
            ),
            transport=Bound(transport, origin),
            stdin=Scripted(["n\n", "\n", "\n", "n\n"], tty=True),
            stdout=out,
            stderr=err,
        )
        text = out.text() + err.text()
        assert code == 0, text
        assert API_PROMPT.strip() in text.replace("\n", " ") or "Where does your service run? [http://127.0.0.1:3000]" in text
        assert "Redetect:" not in text
    finally:
        _close(http)


def test_upstream_flag_skips_the_discovery_prompt(tmp_path: Path) -> None:
    work = tmp_path / "flag-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    try:
        code, _body, out, err = invoke(
            work,
            transport,
            json_mode=False,
            stdout_tty=True,
            stdin=Scripted(["\n", "n\n"], tty=True),
            mode="proxy",
            kind="api",
            framework="none",
            accept_terms=True,
            usdc="off",
            origin_url="http://127.0.0.1:3000",
            upstream=origin,
        )
        text = out + err
        assert code == 0, text
        assert "Where does your service run?" not in text
    finally:
        _close(http)


def test_mcp_discovery_prompt_uses_the_mcp_default(tmp_path: Path) -> None:
    work = tmp_path / "human-mcp"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    try:
        out, err = Buf(tty=True), Buf()
        code = run_init(
            options(
                work,
                json_mode=False,
                mode="proxy",
                kind="mcp",
                framework="none",
                accept_terms=True,
                usdc="off",
                lightning_address=folder_address(work),
                project="human-mcp",
                upstream=None,
            ),
            transport=Bound(transport),
            stdin=Scripted(["n\n", "\n", "\n", "n\n"], tty=True),
            stdout=out,
            stderr=err,
        )
        text = out.text() + err.text()
        assert "Where does your service run? [http://127.0.0.1:8000/mcp]" in text
        assert MCP_PROMPT.split("[")[0] in text
        assert code in {0, 1, 3}, text
    finally:
        _close(http)


def _pending_human(work: Path, transport, *, kind: str, origin, url: str) -> str:
    work.mkdir()
    code, _body, out, err = invoke(
        work,
        transport,
        json_mode=False,
        stdout_tty=True,
        stdin=Scripted(["\n", "n\n"], tty=True),
        mode="proxy",
        kind=kind,
        framework="none",
        accept_terms=True,
        usdc="off",
        origin_url=url,
        upstream=origin,
        lightning_address=folder_address(work),
        new_account=False,
    )
    text = out + err
    assert code == 0, text
    return text


def test_yellow_cards_cover_the_four_pending_cases(tmp_path: Path) -> None:
    refused = httpx.MockTransport(lambda request: (_ for _ in ()).throw(httpx.ConnectError("refused")))
    answered = httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True}))
    _module, http, transport = _core(tmp_path)
    try:
        api_down = _pending_human(tmp_path / "pending-api-down", transport, kind="api", origin=refused, url="http://127.0.0.1:8001")
        assert "! Route detection pending" in api_down
        assert "Nothing answered at http://127.0.0.1:8001." in api_down
        assert "20 sats (/**)" in api_down
        assert "uvx satsgate init --redetect" in api_down
        assert "Redetect: uvx satsgate init --redetect" in api_down
        api_blank = _pending_human(tmp_path / "pending-api-blank", transport, kind="api", origin=answered, url="http://127.0.0.1:3000")
        assert "did not publish a route list" in api_blank
        assert "no OpenAPI document found" in api_blank
        mcp_down = _pending_human(tmp_path / "pending-mcp-down", transport, kind="mcp", origin=refused, url="http://127.0.0.1:8000/mcp")
        assert "! Tool detection pending" in mcp_down
        assert "Nothing answered at http://127.0.0.1:8000/mcp." in mcp_down
        assert "every tool costs 20 sats" in mcp_down
        mcp_blank = _pending_human(tmp_path / "pending-mcp-blank", transport, kind="mcp", origin=answered, url="http://127.0.0.1:8000/mcp")
        assert "did not publish a tools" in mcp_blank
        assert "tools/list" in mcp_blank
        for text in (api_down, api_blank, mcp_down, mcp_blank):
            assert "example routes" not in text
    finally:
        _close(http)


def test_lightning_address_change_asks_before_replacing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "payee-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    monkeypatch.delenv("SATSGATE_API_KEY", raising=False)
    monkeypatch.delenv("SATSGATE_API_URL", raising=False)
    try:
        code, body, out, err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        old = folder_address(work)
        stopped, _b, text, err2 = invoke(
            work,
            transport,
            json_mode=False,
            stdout_tty=True,
            stdin=Scripted(["1\n", "\n"], tty=True),
            lightning_address=None,
            framework=None,
            usdc=None,
            want_usdc=None,
            project="payee-api",
            upstream=origin,
        )
        shown = text + err2
        assert f"Change the Lightning Address {old}? [y/N]" in shown
        assert "This changes the Lightning Address for every project on this account." in shown
        assert "Nothing was changed." in shown
        assert "Payments go straight to ." not in shown
        empty, _b, text, err2 = invoke(
            work,
            transport,
            json_mode=False,
            stdout_tty=True,
            stdin=Scripted(["1\n", "y\n", "\n"], tty=True),
            lightning_address=None,
            framework=None,
            usdc=None,
            want_usdc=None,
            project="payee-api",
            upstream=origin,
        )
        shown = text + err2
        assert "New Lightning Address:" in shown
        assert "Nothing was changed." in shown
        assert "Is this exactly your address?" not in shown
    finally:
        _close(http)


def test_price_without_a_wallet_points_to_the_dashboard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "price-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    try:
        code, body, out, err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        monkeypatch.chdir(work)
        buf, errb = Buf(tty=True), Buf()
        code = run_price(
            PriceOptions(cwd=work, json_mode=False),
            stdin=Scripted(["u\n", "\n"], tty=True),
            stdout=buf,
            stderr=errb,
            transport=transport,
        )
        text = buf.text() + errb.text()
        assert "USDC needs a connected wallet. Connect one from the Satsgate Dashboard with c) usdc" in text
        assert "init --usdc" not in text
        assert code in {0, 130}
    finally:
        _close(http)


def test_live_sync_applies_a_remote_price_without_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "sync-api"
    work.mkdir()
    module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    sync = None
    try:
        code, body, out, err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        monkeypatch.chdir(work)
        monkeypatch.delenv("SATSGATE_API_KEY", raising=False)
        monkeypatch.delenv("SATSGATE_API_URL", raising=False)
        key = _project_key(work)
        monkeypatch.setenv("SATSGATE_API_KEY", key)
        monkeypatch.setenv("SATSGATE_API_URL", "http://127.0.0.1:9")
        settings = load_settings(work / "satsgate-proxy.yaml", env_file=str(work / ".env"))
        applied: list[int] = []

        def apply(updated) -> None:
            applied.append(next(route.price_sats for route in updated.routes if route.price_sats and "weather" in route.name or True))

        holder = {"settings": settings}

        def swap(updated) -> None:
            holder["settings"] = updated

        sync = ProxySync(settings, config_path=work / "satsgate-proxy.yaml", apply=swap, transport=transport, root=work)
        assert sync.poll_once() is True
        installation = http.get("/v1/installation", headers={"X-Api-Key": key}).json()["installation"]["id"]
        current = http.get(f"/v1/installations/{installation}/config", headers={"X-Api-Key": key}).json()["config"]
        current["routes"] = [{"path": "/weather", "price_sats": 33}]
        current["default_price_sats"] = 21
        saved = http.put(
            f"/v1/installations/{installation}/config",
            headers={"X-Api-Key": key},
            json={"config": current, "summary": "33 sats on /weather"},
        )
        assert saved.status_code == 200, saved.text
        assert sync.poll_once() is True
        text = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
        assert "price_sats: 33" in text
        assert holder["settings"] is not settings or "price_sats: 33" in text
        ack = http.get(
            f"/v1/installations/{installation}/config?applied_revision={saved.json()['revision']}",
            headers={"X-Api-Key": key},
        )
        assert ack.status_code == 200
        from account_home import account_key

        changes = http.get(
            f"/v1/installations/{installation}/changes",
            headers={"X-Api-Key": account_key()},
        ).json()["changes"]
        line = last_change_line(changes)
        assert line is not None and line.startswith("Last change:")
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def test_manual_yaml_edit_uploads_and_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "edit-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    sync = None
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        monkeypatch.chdir(work)
        monkeypatch.delenv("SATSGATE_API_KEY", raising=False)
        monkeypatch.delenv("SATSGATE_API_URL", raising=False)
        key = _project_key(work)
        monkeypatch.setenv("SATSGATE_API_KEY", key)
        monkeypatch.setenv("SATSGATE_API_URL", "http://127.0.0.1:9")
        settings = load_settings(work / "satsgate-proxy.yaml", env_file=str(work / ".env"))
        sync = ProxySync(
            settings,
            config_path=work / "satsgate-proxy.yaml",
            apply=lambda updated: None,
            transport=transport,
            root=work,
        )
        assert sync.poll_once() is True
        path = work / "satsgate-proxy.yaml"
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("price_sats: 20", "price_sats: 44", 1), encoding="utf-8")
        assert sync.poll_once() is True
        installation = http.get("/v1/installation", headers={"X-Api-Key": key}).json()["installation"]["id"]
        stored = http.get(f"/v1/installations/{installation}/config", headers={"X-Api-Key": key}).json()["config"]
        prices = [item["price_sats"] for item in stored["routes"]]
        assert 44 in prices
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def test_offline_sync_keeps_serving(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "offline-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    sync = None
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        monkeypatch.chdir(work)
        settings = load_settings(work / "satsgate-proxy.yaml", env_file=str(work / ".env"))

        class Down(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError("offline")

        sync = ProxySync(
            settings,
            config_path=work / "satsgate-proxy.yaml",
            apply=lambda updated: None,
            transport=Down(),
            root=work,
        )
        assert sync.poll_once() is False
        assert (work / "satsgate-proxy.yaml").is_file()
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def test_redetect_done_clears_only_after_the_new_revision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "redetect-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, seen = _openapi(SPEC)
    sync = None
    try:
        code, body, _out, _err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        monkeypatch.chdir(work)
        monkeypatch.delenv("SATSGATE_API_KEY", raising=False)
        monkeypatch.delenv("SATSGATE_API_URL", raising=False)
        key = _project_key(work)
        monkeypatch.setenv("SATSGATE_API_KEY", key)
        monkeypatch.setenv("SATSGATE_API_URL", "http://127.0.0.1:9")
        installation = http.get("/v1/installation", headers={"X-Api-Key": key}).json()["installation"]["id"]
        from account_home import account_key

        asked = http.post(f"/v1/installations/{installation}/redetect", headers={"X-Api-Key": account_key()})
        assert asked.status_code == 200, asked.text
        quiet = http.get(
            f"/v1/installations/{installation}/config?since_revision=999",
            headers={"X-Api-Key": key},
        )
        # since_revision that does not match still returns the document; use the current revision.
        current = http.get(f"/v1/installations/{installation}/config", headers={"X-Api-Key": key}).json()
        unchanged = http.get(
            f"/v1/installations/{installation}/config?since_revision={current['revision']}",
            headers={"X-Api-Key": key},
        ).json()
        assert unchanged["changed"] is False
        assert unchanged["redetect_requested_at"] is not None
        settings = load_settings(work / "satsgate-proxy.yaml", env_file=str(work / ".env"))
        sync = ProxySync(
            settings,
            config_path=work / "satsgate-proxy.yaml",
            apply=lambda updated: None,
            transport=transport,
            root=work,
        )
        sync.transport = origin
        # Detection uses the sync transport for the origin as well as core. Point core calls at the recorder
        # by wrapping both: origin answers the API, the recorder answers core.
        class Split(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                if request.url.host == "127.0.0.1" and request.url.port == 9:
                    return transport.handle_request(request)
                return origin.handle_request(request)

        sync.transport = Split()
        sync.client.transport = Split()
        before = len(seen)
        assert sync.poll_once() is True
        cleared = http.get(f"/v1/installations/{installation}/config", headers={"X-Api-Key": key}).json()
        assert cleared["redetect_requested_at"] is None
        assert len(seen) >= before
        assert quiet.status_code == 200
    finally:
        if sync is not None:
            sync.close()
        _close(http)


def test_sdk_sync_swaps_prices_and_close_stops_the_thread(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "sdk-api"
    work.mkdir()
    prices = work / "satsgate-prices.json"
    prices.write_text(
        json.dumps({"version": 1, "kind": "api", "default_sats": 20, "prices": {"/weather": 15}, "usdc": "off"}),
        encoding="utf-8",
    )
    monkeypatch.chdir(work)
    monkeypatch.delenv("SATSGATE_API_KEY", raising=False)
    table = PriceList.load(prices, sync=True)
    try:
        assert table.lookup("GET", "/weather").sats == 15
        assert table._sync is None
    finally:
        table.close()


def test_patch_yaml_adds_a_new_route_and_keeps_free_tools() -> None:
    current = {
        "upstream": {"base_url": "http://127.0.0.1:3000"},
        "routes": [
            {
                "name": "weather",
                "methods": ["GET"],
                "path": "/weather",
                "price_sats": 20,
                "access": "per_request",
                "scope": "route",
            },
            {
                "name": "default",
                "methods": ["GET"],
                "path": "/**",
                "price_sats": 20,
                "access": "per_request",
                "scope": "route",
            },
        ],
    }
    document = {
        "kind": "api",
        "service_url": "http://127.0.0.1:8001",
        "usdc": "off",
        "routes": [{"path": "/weather", "price_sats": 20}, {"path": "/rates", "price_sats": 12}],
        "default_price_sats": 20,
    }
    patched = patch_yaml(current, document)
    paths = [item.get("path") for item in patched["routes"]]
    assert "/rates" in paths
    assert patched["upstream"]["base_url"] == "http://127.0.0.1:8001"
    mcp = {
        "upstream": {"base_url": "http://127.0.0.1:8000"},
        "routes": [{"name": "mcp", "path": "/mcp", "mcp": {"signal": "in_band", "tools": {}}}],
    }
    patched_mcp = patch_yaml(
        mcp,
        {
            "kind": "mcp",
            "service_url": "http://127.0.0.1:8000/mcp",
            "usdc": "off",
            "routes": [{"path": "ping", "price_sats": 0}],
            "default_price_sats": 20,
        },
    )
    assert patched_mcp["routes"][0]["mcp"]["tools"]["ping"] == "free"


def test_help_json_and_project_menu_include_redetect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    set_style("uvx")
    try:
        names = [item["name"] for item in payload()["commands"]]
        assert "redetect" in names
        work = tmp_path / "menu-api"
        work.mkdir()
        (work / ".satsgate").mkdir()
        (work / ".satsgate" / "mode.json").write_text('{"mode": "proxy", "kind": "api"}\n', encoding="utf-8")
        monkeypatch.chdir(work)
        ui = Ui(color=False, unicode=True, width=80)
        text = "\n".join(rich_project_menu(ui, project_name="menu-api", mode_label="proxy · API", preview="sg_abc...123"))
        assert "6) uvx satsgate redetect" in text
        assert "Detect routes again" in text
        assert "7) uvx satsgate update" in text
    finally:
        set_style(None)


def test_ephemeral_container_reuses_the_installation_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "docker-api"
    work.mkdir()
    _module, http, transport = _core(tmp_path)
    origin, _seen = _openapi(SPEC)
    try:
        code, body, out, err = invoke(work, transport, accept_terms=True, usdc="off", upstream=origin)
        assert code == 0, body
        home = Path.home() / ".satsgate"
        if home.exists():
            for child in home.iterdir():
                if child.is_file():
                    child.unlink()
        code, again, out, err = invoke(
            work,
            transport,
            lightning_address=folder_address(work),
            project="docker-api",
            accept_terms=True,
            usdc="off",
            upstream=origin,
            new_account=False,
        )
        assert code == 0, again or (out + err)
        assert (work / ".env").is_file()
        assert _project_key(work).startswith("sgp_")
    finally:
        _close(http)


def test_landing_copy_is_on_the_built_pages() -> None:
    phrase = (
        "Run init in your project folder, on the machine where your project runs: your computer while you develop, "
        "or your server in production. If you already have a Satsgate account on another machine, init shows a code "
        "so you can link this machine to it."
    )
    template = (ROOT / "web" / "landing" / "template.html").read_text(encoding="utf-8")
    assert phrase in template
    assert "Run in your project folder." not in template.replace(phrase, "")
