"""T-INIT: `satsgate init` asks API or MCP, probes an MCP route with tools/call, and guides the address."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from test_x402 import _load_app

from init_harness import RecordingSync, Scripted, invoke
from satsgate import guide
from satsgate.__main__ import build_parser, run
from satsgate.init import _LUD21_NO, parse_paid_tool, render_yaml


@pytest.fixture(autouse=True)
def _free_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")


@pytest.fixture()
def core(tmp_path: Path):
    module = _load_app(tmp_path, SATSGATE_FREE_QUOTA="500")
    http = TestClient(module.app)
    http.__enter__()
    try:
        yield module, http, RecordingSync(http)
    finally:
        http.__exit__(None, None, None)


@pytest.fixture()
def work(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


def _challenges(transport: RecordingSync) -> list:
    return [item for item in transport.async_transport.core_requests if item.url.path == "/v1/paywall/challenge"]


def test_init_1_1_mcp_with_paid_tools_writes_the_route_and_probes_tools_call(core, work: Path) -> None:
    _module, _http, transport = core
    code, body, _out, _err = invoke(
        work, transport, kind="mcp", paid_tools=[("deep_search", 21), ("summarize", 5)]
    )
    assert code == 0, body
    assert body["kind"] == "mcp"
    route = body["route"]
    assert route["name"] == "mcp"
    assert route["path"] == "/mcp"
    assert route["tools"] == {"deep_search": 21, "summarize": 5}
    assert route["resource"] == "route:mcp:deep_search"
    assert body["test_402"] == {
        "ok": True,
        "rail_lightning": True,
        "rail_x402": False,
        "debited": False,
        "signal": "in_band",
    }
    document = yaml.safe_load((work / "satsgate-proxy.yaml").read_text(encoding="utf-8"))
    assert document["upstream"]["base_url"] == "http://127.0.0.1:8000"
    mcp_route = document["routes"][0]
    assert mcp_route["methods"] == ["POST", "DELETE"]
    assert mcp_route["mcp"] == {
        "signal": "in_band",
        "default": {"price_sats": 10, "access": "per_request"},
        "tools": {
            "deep_search": {"price_sats": 21, "access": "per_request"},
            "summarize": {"price_sats": 5, "access": "per_request"},
        },
    }
    issued = _challenges(transport)
    assert len(issued) == 1
    sent = json.loads(issued[0].content)
    assert sent["resource"] == "route:mcp:deep_search"
    assert sent["amount_sats"] == 21
    assert body["lud21"] == {"supported": False, "detail": _LUD21_NO}
    status_calls = [item for item in transport.requests if item.url.path.startswith("/v1/paywall/status/")]
    assert dict(status_calls[0].url.params)["expected_resource"] == "route:mcp:deep_search"
    assert "example_tool_placeholder" not in body["warnings"]
    assert any("http://127.0.0.1:8080/mcp" in step and "Every other tool: 10 sats." in step for step in body["next_steps"])


def test_init_1_2_mcp_without_tools_charges_every_tool_10_sats(core, work: Path) -> None:
    """No placeholder any more: the default price covers every tool, and the check calls an unlisted name."""
    _module, _http, transport = core
    code, body, _out, _err = invoke(work, transport, kind="mcp")
    assert code == 0, body
    assert body["route"]["tools"] == {}
    assert body["route"]["default"] == 10
    assert body["route"]["resource"] == "route:mcp:satsgate_check"
    assert "example_tool_placeholder" not in body["warnings"]
    assert "catalog_not_detected" in body["warnings"]


def test_init_1_3_mcp_rerun_is_idempotent(core, work: Path) -> None:
    _module, _http, transport = core
    first, _body, _out, _err = invoke(work, transport, kind="mcp", paid_tools=[("deep_search", 21)])
    again, body, _out, _err = invoke(work, transport, kind="mcp", paid_tools=[("deep_search", 21)])
    assert first == 0
    assert again == 0, body
    assert body["files"]["satsgate-proxy.yaml"] == "unchanged"


def test_init_1_4_api_is_the_agent_default_and_keeps_the_route(core, work: Path) -> None:
    _module, _http, transport = core
    code, body, _out, _err = invoke(work, transport)
    assert code == 0, body
    assert body["kind"] == "api"
    assert body["route"]["name"] == "default"
    assert body["route"]["kind"] == "api"
    assert body["route"]["path"] == "/**"
    assert body["route"]["resource"] == "route:default"
    assert body["test_402"] == {"ok": True, "rail_lightning": True, "rail_x402": False, "debited": False}


def test_init_1_5_human_mcp_asks_kind_tool_and_price(core, work: Path) -> None:
    _module, _http, transport = core
    stdin = Scripted(["\n", "mcp\n", "merchant@pay.example\n", "y\n", "n\n", "deep_search 21\n", "\n", "n\n"], tty=True)
    code, body, out, _err = invoke(
        work, transport, stdin=stdin, json_mode=False, lightning_address=None, want_usdc=None, framework=None
    )
    assert code == 0, out
    assert body is None
    assert stdin.lines == []
    document = yaml.safe_load((work / "satsgate-proxy.yaml").read_text(encoding="utf-8"))
    assert document["routes"][0]["mcp"]["tools"] == {"deep_search": {"price_sats": 21, "access": "per_request"}}


def test_init_1_6_human_asks_usdc_once_with_its_cost_and_not_the_snippet(core, work: Path) -> None:
    """The one USDC question says what it takes (a wallet, about 2 minutes). The snippet stays a flag."""
    _module, _http, transport = core
    stdin = Scripted(["\n", "\n", "merchant@pay.example\n", "y\n", "n\n", "\n", "n\n"], tty=True)
    code, _body, out, err = invoke(
        work, transport, stdin=stdin, json_mode=False, lightning_address=None, want_usdc=None, framework=None
    )
    assert code == 0, out
    assert stdin.lines == []
    assert err.count(
        "Also accept USDC on Base? You need to connect a wallet (about 2 minutes). "
        "The price table below can turn it on or off with u. [y/N] "
    ) == 1
    assert "Origin snippet" not in err
    assert not (work / "satsgate_fastapi_verify.py").exists()


def test_init_1_7_missing_address_shows_the_dated_guide(core, work: Path) -> None:
    _module, _http, transport = core
    code, body, _out, _err = invoke(work, transport, lightning_address=None)
    assert code == 2
    assert body["error"]["code"] == "missing_lightning_address"
    assert body["address_options"] == guide.address_options()
    assert any("--lightning-address" in step for step in body["next_steps"])
    stdin = Scripted(["\n", "\n", "\n"], tty=True)
    human_code, _b, out, _e = invoke(
        work, transport, stdin=stdin, json_mode=False, lightning_address=None, want_usdc=None, framework=None
    )
    assert human_code == 2
    for line in guide.guide_lines():
        assert line in out.splitlines()


def test_init_1_8_lud21_false_in_agent_mode_adds_the_options(core, work: Path) -> None:
    _module, _http, transport = core
    code, body, _out, _err = invoke(work, transport)
    assert code == 0
    assert body["lud21"]["supported"] is False
    assert body["address_options"] == guide.address_options()
    assert any(guide.providers()["checked_on"] in step for step in body["next_steps"])
    assert any(
        "satsgate init --lightning-address YOUR_NEW_LIGHTNING_ADDRESS --replace-lightning-address" in step for step in body["next_steps"]
    )


def test_init_1_9_human_tries_another_address_and_rechecks(core, work: Path, monkeypatch) -> None:
    module, _http, transport = core
    import dataclasses

    original = module.WALLET.create_invoice
    state = {"verify": False}

    def maybe_verify(**kwargs):
        invoice = original(**kwargs)
        if state["verify"]:
            return dataclasses.replace(invoice, verify_url=f"https://verify.invalid/v/{invoice.payment_hash}")
        return invoice

    monkeypatch.setattr(module.WALLET, "create_invoice", maybe_verify)
    monkeypatch.setattr(module, "_paywall_lud21", lambda **_kw: "pending")

    def other() -> str:
        state["verify"] = True
        return "other@pay.example\n"

    class _Answers(Scripted):
        def readline(self) -> str:
            item = self.lines.pop(0)
            return item() if callable(item) else item

    stdin = _Answers(["\n", "\n", "merchant@pay.example\n", "y\n", "n\n", "\n", "y\n", other], tty=True)
    code, _body, out, _err = invoke(
        work, transport, stdin=stdin, json_mode=False, lightning_address=None, want_usdc=None, framework=None
    )
    assert code == 0, out
    assert stdin.lines == []
    assert "Lightning Address other@pay.example" in out
    assert "The Lightning Address advertises LUD-21 verify." in out
    cached = json.loads((work / ".satsgate" / "last-check.json").read_text(encoding="utf-8"))
    assert cached == {"checked_at": cached["checked_at"], "lightning_address": "other@pay.example", "lud21": True}


def test_init_1_10_paid_tool_parsing() -> None:
    assert parse_paid_tool("deep_search=21") == ("deep_search", 21)
    assert parse_paid_tool("a.b-c=1") == ("a.b-c", 1)
    for bad in ("deep_search", "=21", "deep search=21", "x=0", "x=10000001", "x=abc", "x/y=2"):
        assert parse_paid_tool(bad) is None, bad


def test_init_1_11_cli_flags_reach_the_options(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def fake(options):
        seen["options"] = options
        return 0

    monkeypatch.setattr("satsgate.__main__.run_init", fake)
    assert run(["init", "--kind", "mcp", "--paid-tool", "deep_search=21", "--paid-tool", "x=2", "--mcp-path", "/rpc"]) == 0
    options = seen["options"]
    assert options.kind == "mcp"
    assert options.paid_tools == [("deep_search", 21), ("x", 2)]
    assert options.mcp_path == "/rpc"
    assert options.upstream is None
    with pytest.raises(SystemExit):
        run(["init", "--paid-tool", "deep_search=21"])
    with pytest.raises(SystemExit):
        run(["init", "--kind", "mcp", "--paid-tool", "deep_search"])
    help_text = build_parser().format_help()
    assert "try" in help_text and "status" in help_text


def test_init_1_12_render_yaml_mcp_is_valid_for_the_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate_proxy.config import load_settings

    text = render_yaml(
        api_url="https://api.example",
        upstream="http://127.0.0.1:8000",
        route_path="/mcp",
        mcp_tools=(("deep_search", 21),),
    )
    path = tmp_path / "proxy.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv("SATSGATE_API_KEY", "sgr_" + "a" * 40)
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", "b" * 64)
    settings = load_settings(path)
    assert settings.routes[0].mcp is not None
    assert settings.routes[0].resource == "route:mcp"

def test_init_1_13_usdc_off_names_base_in_next_steps(core, work: Path) -> None:
    """T-INIT.1.13: when USDC is off, next steps name USDC on Base and --usdc."""
    usdc_off = "To also accept USDC on Base, run satsgate init --usdc. It gives you a link to connect a wallet."
    _module, _http, transport = core
    code, body, _out, _err = invoke(work, transport)
    assert code == 0, body
    assert usdc_off in body["next_steps"]
    assert not any("Base Sepolia" in step for step in body["next_steps"])

    human = work.parent / "human"
    human.mkdir()
    stdin = Scripted(["\n", "\n", "merchant@pay.example\n", "y\n", "n\n", "\n", "n\n"], tty=True)
    human_code, _b, out, _e = invoke(
        human, transport, stdin=stdin, json_mode=False, lightning_address=None, want_usdc=None, framework=None
    )
    assert human_code == 0, out
    assert any(usdc_off in line for line in out.splitlines())

    linked = work.parent / "linked"
    linked.mkdir()
    linked_code, linked_body, _o3, _e3 = invoke(linked, transport, want_usdc=True)
    assert linked_code == 0, linked_body
    assert usdc_off not in linked_body["next_steps"]
    assert any(
        "Open the link in .satsgate/connect-link.txt" in step and "--usdc=test" in step
        for step in linked_body["next_steps"]
    )
