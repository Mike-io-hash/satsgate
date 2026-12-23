"""E2: gate_receipts reads both secret names (D8), and the hosted gate is HTTP APIs only (D10)."""

from __future__ import annotations

from account_home import account_env

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from init_harness import Bound, Scripted, invoke, options
from satsgate import files, gate as gate_flow, modes
from satsgate.init import run_init
from satsgate_sdk.receipts import MemoryReceiptStore
from test_paso_e2 import ORIGIN
from test_paso_e2_terms import Stream
from try_harness import Core
import test_paso_e2 as e2

world = e2.world
_env = e2._env
V = e2.V


def _app() -> FastAPI:
    app = FastAPI()

    @app.get("/weather")
    def weather():
        return {"ok": True}

    return app


def _wrap(work: Path, secret: str | None = None):
    return gate_flow.gate_receipts(
        _app(), str(work / gate_flow.GATE_FILE), store=MemoryReceiptStore(), secret=secret
    )


def _gate_file(work: Path) -> None:
    (work / gate_flow.GATE_FILE).write_text(
        '{"site":"shop-api","origin_url":"https://shop.example.com","gate_url":"https://gate.satsgate.org/shop-api","routes":{"/weather":10},"mount_prefix":""}\n',
        encoding="utf-8",
    )


# ---- D8


def test_gate_receipts_accepts_the_documented_name_and_the_alias(tmp_path, monkeypatch):
    work = tmp_path / "shop"
    work.mkdir()
    _gate_file(work)
    monkeypatch.delenv("SATSGATE_ORIGIN_SECRET", raising=False)
    monkeypatch.delenv("SATSGATE_SITE_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="SATSGATE_ORIGIN_SECRET is not set"):
        _wrap(work)
    monkeypatch.setenv("SATSGATE_SITE_SECRET", "alias-only-secret")
    wrapped = _wrap(work)
    assert wrapped is not None
    monkeypatch.delenv("SATSGATE_SITE_SECRET")
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", "origin-only-secret")
    assert _wrap(work) is not None
    monkeypatch.setenv("SATSGATE_SITE_SECRET", "origin-only-secret")  # same value
    assert _wrap(work) is not None


def test_gate_receipts_refuses_when_the_two_names_differ(tmp_path, monkeypatch):
    work = tmp_path / "shop"
    work.mkdir()
    _gate_file(work)
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", "one")
    monkeypatch.setenv("SATSGATE_SITE_SECRET", "two")
    with pytest.raises(RuntimeError, match="error=origin_secret_conflict") as caught:
        _wrap(work)
    assert "they differ" in str(caught.value)
    assert "SATSGATE_ORIGIN_SECRET" in str(caught.value)


def test_env_secret_reads_the_alias_and_refuses_a_conflict(tmp_path):
    work = tmp_path
    (work / ".env").write_text("SATSGATE_SITE_SECRET=only-alias\n", encoding="utf-8")
    assert gate_flow.env_secret(work) == "only-alias"
    (work / ".env").write_text("SATSGATE_ORIGIN_SECRET=a\nSATSGATE_SITE_SECRET=b\n", encoding="utf-8")
    with pytest.raises(files.FileRefusal) as caught:
        gate_flow.env_secret(work)
    assert caught.value.code == "origin_secret_conflict"


def test_init_stops_when_env_has_two_different_secrets(world):
    core, origin, work = world
    code, body, _out, _err = invoke(
        work, core.transport, upstream=origin, mode="gate", public_url=ORIGIN, accept_terms=True
    )
    assert code == 0, body
    secret = gate_flow.env_secret(work)
    (work / ".env").write_text(f"SATSGATE_ORIGIN_SECRET={secret}\nSATSGATE_SITE_SECRET=other\n", encoding="utf-8")
    code, body, out, err = invoke(work, core.transport, upstream=origin, mode="gate")
    assert code == 3 and body["error"]["code"] == "origin_secret_conflict"
    assert "they differ" in body["error"]["message"]


# ---- D10


def test_mode_question_says_http_apis_only():
    assert "HTTP APIs only." in modes.MODE_QUESTION
    assert modes.MODE_QUESTION.count("4)") == 1


def test_agent_kind_mcp_on_gate_gets_the_protect_command(world):
    core, origin, work = world
    code, body, out, err = invoke(
        work, core.transport, upstream=origin, mode="gate", public_url=ORIGIN, kind="mcp", accept_terms=True
    )
    assert code == 2 and body["error"]["code"] == "gate_api_only"
    fix = body["error"]["fix"]
    assert fix.startswith("satsgate init --json --mode protect") and "--kind mcp" in fix
    assert "--mode gate" not in fix
    assert "Then run:" in body["next_steps"][0] and "--mode protect" in body["next_steps"][0]
    assert "--mode proxy" in body["next_steps"][0]
    assert not account_env().exists()


def _mcp_upstream():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(404)
        body = __import__("json").loads(request.content or b"{}")
        method = body.get("method")
        if method == "initialize":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "result": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "serverInfo": {"name": "demo", "version": "1"},
                    },
                },
            )
        if method == "tools/list":
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": body.get("id"), "result": {"tools": [{"name": "search"}]}}
            )
        return httpx.Response(202)

    return httpx.MockTransport(handler)


def test_person_who_picks_gate_for_an_mcp_server_can_switch_to_protect(tmp_path):
    root = tmp_path / "core"
    root.mkdir()
    core = Core(root, terms_env={"SATSGATE_TERMS_VERSION": V, "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01"})
    work = tmp_path / "work"
    work.mkdir()
    try:
        tape: list[str] = []

        class Typist:
            def isatty(self):
                return True

            def read(self, _n=-1):
                raise AssertionError("read")

            def readline(self):
                tail = "".join(tape).rsplit("\n", 1)[-1]
                if "Choose 1, 2, 3 or 4" in tail:
                    answer = "4"
                elif "Charge per tool" in tail or "answers like an MCP" in tail:
                    answer = "y"
                elif "Switch to option 2" in tail:
                    answer = "y"
                elif "Use option 1" in tail:
                    raise AssertionError("should not ask about the proxy after protect was accepted")
                elif tail.startswith("Accept the Satsgate terms"):
                    answer = "y"
                elif "Is this exactly your address?" in tail:
                    answer = "y"
                elif "Do you already have a Satsgate account on another machine?" in tail or "Please answer y or n." in tail:
                    answer = "n"
                elif "Lightning Address" in tail:
                    answer = "merchant@pay.example"
                elif "USDC" in tail or tail.startswith(">") or "Framework" in tail or "Keep these prices" in tail:
                    answer = "n" if "USDC" in tail or "Keep these" in tail else ""
                    if "Keep these" in tail:
                        answer = "y"
                else:
                    raise AssertionError(f"unknown prompt: {tail!r}")
                tape.append(answer + "\n")
                return answer + "\n"

        code = run_init(
            options(work, mode=None, json_mode=False, lightning_address=None, want_usdc=None, framework=None, accept_terms=True),
            transport=Bound(core.transport, _mcp_upstream()),
            stdin=Typist(),
            stdout=Stream(tape, True),
            stderr=Stream(tape, False),
        )
        out = "".join(tape)
        assert code == 0, out
        assert "HTTP APIs only." in out
        assert modes.GATE_MCP_PROTECT_PROMPT in out
        assert "Charging from inside your Python app (protect), per tool." in out
        assert (work / "satsgate-prices.json").exists() or (work / ".satsgate" / "mode.json").exists()
        saved = __import__("json").loads((work / ".satsgate" / "mode.json").read_text())
        assert saved["mode"] == "protect" and saved["kind"] == "mcp"
    finally:
        core.close()


def test_person_who_declines_both_switches_gets_the_command(tmp_path):
    root = tmp_path / "core"
    root.mkdir()
    core = Core(root, terms_env={"SATSGATE_TERMS_VERSION": V, "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01"})
    work = tmp_path / "work"
    work.mkdir()
    try:
        stdin = Scripted(["4\n", "y\n", "n\n", "n\n"], tty=True)
        code, body, out, err = invoke(
            work,
            core.transport,
            upstream=_mcp_upstream(),
            stdin=stdin,
            json_mode=False,
            stdout_tty=True,
            mode=None,
            lightning_address="merchant@pay.example",
            accept_terms=True,
        )
        text = out + err
        assert code == 2, text
        assert modes.GATE_MCP_PROTECT_PROMPT in text
        assert modes.GATE_MCP_PROXY_PROMPT in text
        assert modes.GATE_API_ONLY in text
        assert "satsgate init --mode protect" in text and "--kind mcp" in text
    finally:
        core.close()
