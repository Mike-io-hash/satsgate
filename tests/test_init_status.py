"""T-ST: `satsgate status` reads existing endpoints, the saved address check, and the local proxy."""

from __future__ import annotations

from account_home import account_env

import json
from pathlib import Path

import httpx
import pytest

from init_harness import invoke
from satsgate import guide
from satsgate.status import _human_lines
from try_harness import Core, Health, run, status


@pytest.fixture(autouse=True)
def _free_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")


@pytest.fixture()
def core(tmp_path: Path):
    started = Core(tmp_path)
    try:
        yield started
    finally:
        started.close()


@pytest.fixture()
def work(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


def _writes(core: Core) -> list[str]:
    return [f"{item.method} {item.url.path}" for item in core.transport.requests if item.method != "GET"]


def test_st_1_1_after_init_reports_account_address_quota_and_routes(core: Core, work: Path) -> None:
    code, _body, _out, _err = invoke(work, core.transport, path="/paid/**", lightning_address="merchant@pay.example")
    assert code == 0
    before = len(core.transport.requests)
    health = Health(True)
    code, body, out, err = status(work, core, health=health)
    assert code == 0, body
    assert body["status"] == "ok"
    assert "lud21_not_supported" in body["warnings"]
    assert body["payee_lightning_address"] == "merchant@pay.example"
    assert body["lud21"]["supported"] is False
    assert body["lud21"]["source"] == "cache"
    assert body["quota"]["free_unlocks_left"] == 500
    assert body["routes"] == [{"name": "first", "path": "/paid/**", "usdc": False, "kind": "api", "price_sats": 10}]
    assert body["proxy"] == {"listen": "127.0.0.1:8080", "running": True, "version": "0.15.1"}
    assert str(health.requests[0].url) == "http://127.0.0.1:8080/healthz"
    assert body["usdc"] == {"payee_verified": False, "payee_flagged": False, "routes": []}
    assert body["sites"] == {"count": 0, "live": 0, "items": []}  # the gate list is added, the old fields stay
    assert body["address_options"] == guide.address_options()
    new = core.transport.requests[before:]
    assert {item.method for item in new} == {"GET"}
    assert {item.url.path for item in new} == {"/v1/client", "/v1/usage/summary", "/v1/sites/mine"}
    key = core.account_key(work)
    env = (work / ".env").read_text(encoding="utf-8")
    proxy_key = next(line.split("=", 1)[1] for line in env.splitlines() if line.startswith("SATSGATE_API_KEY="))
    assert key not in out + err
    assert proxy_key not in out + err


def test_st_1_2_lud21_true_and_proxy_down_is_ok_with_a_start_hint(core: Core, work: Path, monkeypatch) -> None:
    core.advertise_verify(monkeypatch, lambda: False)
    invoke(work, core.transport)
    code, body, _out, _err = status(work, core, health=Health(False))
    assert code == 0, body
    assert body["status"] == "ok"
    assert body["lud21"]["supported"] is True
    assert body["proxy"]["running"] is False
    assert any("satsgate-proxy --config satsgate-proxy.yaml" in step for step in body["next_steps"])


def test_st_1_3_no_account_is_usage(core: Core, work: Path) -> None:
    code, body, _out, _err = status(work, core)
    assert code == 2
    assert body["error"]["code"] == "missing_account"
    assert core.transport.requests == []


def test_st_1_4_check_address_reads_live_without_a_charge(core: Core, work: Path, monkeypatch) -> None:
    run(work, core, no_wait=True)
    invoke(work, core.transport, path="/paid/**", accept_terms=True)
    core.advertise_verify(monkeypatch, lambda: False)
    code, body, _out, _err = status(work, core, check_address=True)
    assert code == 0, body
    assert body["lud21"]["source"] == "live"
    assert body["lud21"]["supported"] is True
    cached = json.loads((work / ".satsgate" / "last-check.json").read_text(encoding="utf-8"))
    assert cached["lud21"] is True
    summary = core.http.get("/v1/usage/summary", headers={"X-Api-Key": core.account_key(work)}).json()["summary"]
    assert summary["verify_events"] == 0
    assert body["proxy"]["running"] is False


def test_st_1_5_cache_for_another_address_is_not_used(core: Core, work: Path) -> None:
    run(work, core, no_wait=True)
    invoke(work, core.transport, path="/paid/**", accept_terms=True)
    path = work / ".satsgate" / "last-check.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["lightning_address"] = "old@pay.example"
    path.write_text(json.dumps(data), encoding="utf-8")
    code, body, _out, _err = status(work, core)
    assert code == 0
    assert body["lud21"] == {"supported": None, "checked_at": None, "source": None}
    assert any("--check-address" in step for step in body["next_steps"])


def test_st_1_6_mcp_routes_and_usdc_are_listed(core: Core, work: Path) -> None:
    invoke(work, core.transport, kind="mcp", paid_tools=[("deep_search", 21)])
    path = work / "satsgate-proxy.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("    mcp:\n", "    x402: true\n    mcp:\n"), encoding="utf-8")
    code, body, _out, _err = status(work, core)
    assert code == 3
    # 0.5.0 adds usdc_mode, default, and free_tools. The 0.4 keys keep their values.
    assert body["routes"] == [
        {
            "name": "mcp",
            "path": "/mcp",
            "usdc": True,
            "kind": "mcp",
            "tools": {"deep_search": 21},
            "usdc_mode": "test",
            "default": 20,
            "free_tools": [],
        }
    ]
    assert "usdc_payee_not_verified" in body["warnings"]


def test_st_1_7_rejected_key_is_attention(core: Core, work: Path) -> None:
    run(work, core, no_wait=True)
    account_env().write_text("SATSGATE_ACCOUNT_KEY=sg_" + "x" * 40 + "\n", encoding="utf-8")
    code, body, _out, _err = status(work, core)
    assert code == 3
    assert body["error"]["message"] == "The account key was rejected."


def test_st_1_8_core_down_is_exit_1(core: Core, work: Path) -> None:
    run(work, core, no_wait=True)

    class _Down(httpx.BaseTransport):
        async_transport = None

        def handle_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down")

    core.transport = _Down()
    code, body, _out, _err = status(work, core)
    assert code == 1
    assert body["status"] == "failed"


def test_st_1_9_status_never_writes_to_the_core(core: Core, work: Path) -> None:
    invoke(work, core.transport)
    before = _writes(core)
    status(work, core)
    assert _writes(core) == before


def test_st_1_10_only_a_local_listen_address_is_probed() -> None:
    from satsgate.status import _local_target

    assert _local_target("127.0.0.1") == "127.0.0.1"
    assert _local_target("localhost") == "127.0.0.1"
    assert _local_target("::1") == "::1"
    assert _local_target("0.0.0.0") == "127.0.0.1"
    assert _local_target("::") == "::1"
    assert _local_target("10.0.0.5") is None
    assert _local_target("proxy.example") is None


def test_6b_10_status_reads_the_price_table(core: Core, work: Path) -> None:
    """T-6B.10: free paths, the catch-all route, and an MCP default show up in status."""
    code, _body, _out, _err = invoke(work, core.transport, prices=[("/weather", 15)])
    assert code == 0
    code, body, _out, _err = status(work, core, health=Health(True))
    assert body["free_paths"] == ["/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico"]
    assert [(route["path"], route["price_sats"]) for route in body["routes"]] == [("/weather", 15), ("/**", 20)]
    assert "Free paths: /health, /docs, /openapi.json, /robots.txt, /favicon.ico" in _human_lines(body)
    mcp = work.parent / "mcp"
    mcp.mkdir()
    code, _body, _out, _err = invoke(mcp, core.transport, kind="mcp", prices=[("ping", "free"), ("deep_search", 21)])
    assert code == 0
    code, body, _out, _err = status(mcp, core, health=Health(True))
    route = body["routes"][0]
    assert route["default"] == 20 and route["free_tools"] == ["ping"] and route["tools"] == {"deep_search": 21}
    assert any("deep_search 21 sats, other tools 20 sats, free: ping" in line for line in _human_lines(body))
