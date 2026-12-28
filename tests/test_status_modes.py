"""satsgate status for protect, the SDK, the proxy, and the hosted gate."""

from __future__ import annotations

from account_home import account_key

import json
import socket
from pathlib import Path

import pytest

from init_harness import invoke
from satsgate import guide, modes
from satsgate.status import _human_lines
from try_harness import Core, Health, status

PRICES = [("/weather", 15), ("/forecast/*", 12)]
MCP_PRICES = [("search", 25), ("summarize", 40), ("ping", "free")]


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


def _lines(body: dict) -> list[str]:
    return _human_lines(body)


def test_balance_text_spells_the_amount() -> None:
    rows = (
        (0, "0.000", "0 sats"),
        (1000, "1.000", "1 sat"),
        (1152248, "1152.248", "1152.248 sats (1152 sats and 248 millisats)"),
        (1001, "1.001", "1.001 sats (1 sat and 1 millisat)"),
        (1500, "1.500", "1.5 sats (1 sat and 500 millisats)"),
        (999, "0.999", "0.999 sats (0 sats and 999 millisats)"),
        (1, "0.001", "0.001 sats (0 sats and 1 millisat)"),
        (12345678, "12345.678", "12345.678 sats (12345 sats and 678 millisats)"),
    )
    for msat, sats, text in rows:
        assert modes.balance_text(msat, sats) == text
        assert modes.balance_text(None, sats) == text
    assert modes.balance_text(None, None) == "not available"
    assert modes.balance_text(False, None) == "not available"
    assert modes.balance_text(None, "nope") == "not available"
    assert modes.balance_text(None, "1.0001") == "not available"
    assert modes.balance_text(-1500, "-1.500") == "-1.5 sats (-1 sat and 500 millisats)"
    assert modes.balance_text(-1000, "-1.000") == "-1 sat"
    assert "," not in modes.format_sats(12345678)


def test_status_protect_api_mcp_and_sdk(core: Core, work: Path) -> None:
    code, _body, _out, _err = invoke(work, core.transport, mode="protect", prices=PRICES, usdc="off")
    assert code == 0
    code, body, _out, _err = status(work, core)
    assert code == 0, body
    lines = _lines(body)
    assert "Prepaid balance: 0 sats" in lines
    assert "0.000 sats" not in "\n".join(lines)
    assert "Mode: protect (inside your Python app)" in lines
    assert "Prices: 2 routes with their own price, every other route 20 sats, 5 free paths. USDC off." in lines
    assert "  /weather                15 sats" in lines
    assert "  /forecast/*             12 sats" in lines
    assert "Your app: status cannot see it from here. Start it and make an unpaid request to a priced route: it must answer 402." in lines
    assert "Proxy config: not found" not in lines
    assert body["mode"] == "protect" and body["kind"] == "api"
    assert isinstance(body["balance_msat"], int) and body["balance_msat"] == 0
    assert body["balance_sats"] == "0.000"
    assert body["prices"]["readable"] is True
    assert body["prices"]["file"] == "satsgate-prices.json"
    assert body["prices"]["prices"] == {"/weather": 15, "/forecast/*": 12}
    assert body["prices"]["free"] == ["/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico"]
    assert body["prices"]["usdc"] == "off"
    assert "lud21_not_supported" in body["warnings"]
    guide_line = guide.guide_step("init", replace=True)
    assert guide_line in body["next_steps"]
    assert guide_line not in lines
    assert any("does not support automatic payment checks (LUD-21)" in line for line in lines)
    assert any(line.startswith("To fix it:") for line in lines)
    mcp = work / "mcp"
    mcp.mkdir()
    assert invoke(mcp, core.transport, mode="protect", kind="mcp", prices=MCP_PRICES, usdc="off", lightning_address="mcp@pay.example")[0] == 0
    code, body, _out, _err = status(mcp, core)
    lines = _lines(body)
    assert "Mode: protect (inside your Python app), MCP server" in lines
    assert "Prices: 2 tools with their own price, every other tool 20 sats, 1 free tool. USDC off." in lines
    assert "  search                  25 sats" in lines
    assert "  summarize               40 sats" in lines
    assert "  ping                    free" in lines
    assert "unpaid call to a priced tool" in "\n".join(lines)
    sdk = work / "sdk"
    sdk.mkdir()
    assert invoke(sdk, core.transport, mode="sdk", prices=PRICES, usdc="off", lightning_address="sdk@pay.example")[0] == 0
    code, body, _out, _err = status(sdk, core)
    lines = _lines(body)
    assert "Mode: SDK (your own code)" in lines
    assert 'Your code: price = PriceList.load("satsgate-prices.json").lookup(method, path) gives the price of a request, or None when it is free.' in lines
    missing = work / "missing"
    missing.mkdir()
    assert invoke(missing, core.transport, mode="protect", prices=PRICES, usdc="off", lightning_address="missing@pay.example")[0] == 0
    (missing / "satsgate-prices.json").unlink()
    code, body, _out, _err = status(missing, core)
    assert "prices_file_unreadable" in body["warnings"]
    assert "satsgate-prices.json was not found in this folder. Run satsgate init --mode protect to write it." in "\n".join(_lines(body))
    assert "Proxy config: not found" not in _lines(body)
    broken = work / "broken"
    broken.mkdir()
    assert invoke(broken, core.transport, mode="protect", usdc="off", lightning_address="broken@pay.example")[0] == 0
    (broken / "satsgate-prices.json").write_text("{", encoding="utf-8")
    code, body, _out, _err = status(broken, core)
    assert "prices_file_unreadable" in body["warnings"]
    assert any(line.startswith("Prices: satsgate-prices.json cannot be used:") for line in _lines(body))


def test_status_proxy_hosted_gate_and_an_empty_folder(core: Core, work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, _body, _out, _err = invoke(work, core.transport, path="/weather")
    assert code == 0
    text = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8").replace("host: 127.0.0.1", "host: localhost", 1)
    (work / "satsgate-proxy.yaml").write_text(text, encoding="utf-8")
    code, body, _out, _err = status(work, core, health=Health(True))
    lines = _lines(body)
    assert "Prepaid balance: 0 sats" in lines
    assert "Proxy localhost:8080: running" in lines
    assert any("/weather" in line and "10 sats" in line and "USDC off" in line for line in lines)
    assert "Mode:" not in "\n".join(lines)
    assert body["mode"] == "proxy"
    assert body["balance_sats"] == "0.000"
    empty = work / "empty"
    empty.mkdir()
    (empty / ".satsgate").mkdir()
    (empty / ".satsgate" / "project.json").write_text(
        '{"name": "empty-folder", "id": 1, "account_fingerprint": "", "modes": ["proxy"]}\n', encoding="utf-8"
    )
    (empty / ".satsgate" / "last-check.json").write_text(
        (work / ".satsgate" / "last-check.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    code, body, _out, _err = status(empty, core)
    assert "Proxy config: not found" in _lines(body)
    assert body["mode"] is None

    def _resolve(host, port, family=0, socktype=0, proto=0, flags=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port))]

    monkeypatch.setattr(core.module.ssrf.socket, "getaddrinfo", _resolve)
    key = account_key()
    created = core.http.post(
        "/v1/sites",
        headers={"X-Api-Key": key},
        json={"slug": "my-shop", "display_name": "My Shop", "origin_url": "https://origin.example", "listed": False},
    )
    assert created.status_code == 200, created.text
    code, body, _out, _err = status(empty, core)
    joined = "\n".join(_lines(body))
    assert "Proxy config: not found" not in joined
    assert "Hosted gate: 1 site, 0 live" in joined
    assert "my-shop: not live yet. On this server an operator approves new sites. Nothing else is needed from you." in joined
    assert body["sites"]["items"][0]["slug"] == "my-shop"
    assert "items" in body["sites"]


def test_status_json_keeps_balance_sats_and_adds_balance_msat(core: Core, work: Path) -> None:
    assert invoke(work, core.transport, mode="sdk", prices=PRICES, usdc="off")[0] == 0
    code, body, out, _err = status(work, core)
    assert code == 0
    parsed = json.loads(out)
    assert parsed["balance_sats"] == "0.000"
    assert parsed["balance_msat"] == 0
    assert parsed["mode"] == "sdk" and parsed["kind"] == "api"
    assert parsed["prices"]["summary"].startswith("2 routes")
    assert isinstance(parsed["balance_sats"], str)
    assert isinstance(parsed["balance_msat"], int)
