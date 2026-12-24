"""satsgate init modes: proxy, protect, and the SDK."""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest

from init_harness import Scripted, invoke
from satsgate import modes
from satsgate.modes import (
    KIND_DETECTED_PROMPT,
    KIND_DETECTED_WARNING,
    MODE_PROMPT,
    MODE_QUESTION,
    PRICES_EXISTS_ERROR,
    PRICES_EXISTS_PROMPT,
    SNIPPET_MCP,
    SNIPPET_PROTECT,
    SNIPPET_SDK,
    START_MCP,
    START_PROTECT,
)
from satsgate_sdk import PriceList, PricesError, SatsgateClient
from try_harness import Core

PRICES = [("/weather", 15), ("/forecast/*", 12)]
MCP_PRICES = [("search", 25), ("summarize", 40), ("ping", "free")]
OLD_APP = "start the app with it loaded, for example uvicorn app:app --env-file .env."
OLD_MCP = "start the app with it loaded, for example uvicorn server:app --env-file .env."
NEW_APP = "protect reads SATSGATE_API_KEY from the environment or from ./.env: start the app from this folder, for example python -m uvicorn app:app."
NEW_MCP = "or from ./.env: start the app from this folder, for example python -m uvicorn server:app."
NEEDS_MODE = "--prices-out needs --mode protect or --mode sdk"
PROXY_ONLY = "--docker and --framework are for the proxy. With --mode protect or sdk there is no proxy to run."
YAML_ONLY = "--yaml-out is for the proxy. With --mode protect or sdk, use --prices-out."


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


class _Eof:
    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        return ""


def _env(root: Path) -> str:
    return (root / ".env").read_text(encoding="utf-8")


def _closing(out: str, lines: list[str]) -> None:
    got = out.splitlines()
    for index in range(len(got)):
        if got[index : index + len(lines)] == lines:
            return
    raise AssertionError(f"closing block missing from:\n{out}")


def test_fresh_human_hears_the_mode_question_and_enter_stays_on_the_proxy(core: Core, work: Path) -> None:
    stdin = Scripted(["\n", "\n", "merchant@pay.example\n", "y\n", "n\n", "\n", "n\n"], tty=True)
    code, _body, out, err = invoke(
        work,
        core.transport,
        stdin=stdin,
        json_mode=False,
        lightning_address=None,
        want_usdc=None,
        framework=None,
    )
    assert code == 0, out + err
    assert stdin.lines == []
    assert out.index("Satsgate puts a paywall") < out.index(MODE_QUESTION)
    assert MODE_QUESTION in out
    assert "Account: a new free Satsgate account was created" in out
    assert out.index(MODE_QUESTION) < out.index("Account: a new free Satsgate account was created")
    assert err.index(MODE_PROMPT) < err.index("What are you charging for? [api/mcp] (Enter for api): ")
    assert (work / "satsgate-proxy.yaml").is_file()
    assert not (work / "satsgate-prices.json").exists()
    assert not (work / ".satsgate" / "mode.json").exists()
    assert "SATSGATE_ORIGIN_SECRET" in _env(work)
    assert NEW_APP in out and OLD_APP not in out


def test_human_picks_protect_or_sdk_and_an_invalid_answer_is_asked_again(core: Core, work: Path) -> None:
    protect_dir = work / "protect"
    sdk_dir = work / "sdk"
    protect_dir.mkdir()
    sdk_dir.mkdir()
    protect_in = Scripted(["nope\n", "2\n", "\n", "merchant@pay.example\n", "y\n", "n\n", "\n", "n\n"], tty=True)
    code, _body, out, err = invoke(
        protect_dir,
        core.transport,
        stdin=protect_in,
        json_mode=False,
        lightning_address=None,
        want_usdc=None,
        framework=None,
        prices=PRICES,
    )
    assert code == 0, out + err
    assert protect_in.lines == []
    assert err.count(MODE_PROMPT) == 2
    loaded = PriceList.load(protect_dir / "satsgate-prices.json", sync=False)
    summary = modes.prices_summary(loaded, "satsgate-prices.json", "off")
    _closing(out, modes.closing_lines("protect", "api", summary))
    assert not (protect_dir / "satsgate-proxy.yaml").exists()
    sdk_in = Scripted(["3\n", "\n", "shop@pay.example\n", "y\n", "n\n", "\n", "n\n"], tty=True)
    code, _body, out, err = invoke(
        sdk_dir,
        core.transport,
        stdin=sdk_in,
        json_mode=False,
        lightning_address=None,
        want_usdc=None,
        framework=None,
        prices=PRICES,
    )
    assert code == 0, out + err
    summary = modes.prices_summary(PriceList.load(sdk_dir / "satsgate-prices.json", sync=False), "satsgate-prices.json", "off")
    _closing(out, modes.closing_lines("sdk", "api", summary))


class _AccountNoThenEof:
    def __init__(self) -> None:
        self._answered = False

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        if not self._answered:
            self._answered = True
            return "n\n"
        return ""


def test_eof_on_the_mode_question_is_the_proxy(core: Core, work: Path) -> None:
    code, _body, out, err = invoke(
        work,
        core.transport,
        stdin=_AccountNoThenEof(),
        json_mode=False,
        usdc="off",
        framework=None,
    )
    assert code == 0, out + err
    assert (work / "satsgate-proxy.yaml").is_file()
    assert not (work / ".satsgate" / "mode.json").exists()
    assert MODE_QUESTION in out


def test_a_proxy_folder_and_a_recorded_mode_are_not_asked_again(core: Core, work: Path) -> None:
    code, body, _out, _err = invoke(work, core.transport)
    assert code == 0 and body["mode"] == "proxy"
    assert "prices_file" not in body and "snippet" not in body
    stdin = Scripted(["\n", "\n", "\n", "\n"], tty=True)
    again, _body, out, err = invoke(work, core.transport, stdin=stdin, json_mode=False, lightning_address=None, framework=None)
    assert again == 0, out + err
    assert MODE_PROMPT not in err and MODE_QUESTION not in out
    recorded = work / "recorded"
    recorded.mkdir()
    code, _body, _out, _err = invoke(recorded, core.transport, mode="protect", prices=PRICES, usdc="off")
    assert code == 0
    human = Scripted(["\n", "\n", "\n", "\n"], tty=True)
    again, _body, out, err = invoke(
        recorded,
        core.transport,
        stdin=human,
        json_mode=False,
        lightning_address=None,
        framework=None,
        usdc="off",
        prices=PRICES,
    )
    assert again == 0, out + err
    assert MODE_PROMPT not in err
    saved = json.loads((recorded / ".satsgate" / "mode.json").read_text(encoding="utf-8"))
    assert saved["mode"] == "protect"


def test_json_protect_and_sdk_write_the_prices_file_and_not_a_proxy(core: Core, work: Path) -> None:
    code, body, _out, _err = invoke(work, core.transport, mode="protect", prices=PRICES, usdc="off")
    assert code == 0, body
    assert body["mode"] == "protect"
    assert body["kind"] == "api"
    assert body["prices_file"] == "satsgate-prices.json"
    assert body["snippet"] == SNIPPET_PROTECT
    assert body["start_command"] == START_PROTECT
    assert body["test_402"] == {"ok": True, "rail_lightning": True, "rail_x402": False, "debited": False}
    assert body["files"]["satsgate-prices.json"] == "created"
    assert "satsgate-proxy.yaml" not in body["files"]
    assert not (work / "satsgate-proxy.yaml").exists()
    assert not (work / "docker-compose.satsgate.yml").exists()
    env = _env(work)
    assert "SATSGATE_API_KEY=" in env
    assert "SATSGATE_ORIGIN_SECRET" not in env
    assert "SATSGATE_PUBLIC_URL" not in env
    assert "SATSGATE_API_URL=http://127.0.0.1:9" in env
    loaded = PriceList.load(work / "satsgate-prices.json", sync=False)
    assert loaded.kind == "api" and loaded.default_sats == 20 and loaded.usdc == "off"
    assert dict(loaded.prices) == {"/weather": 15, "/forecast/*": 12}
    assert list(loaded.free) == ["/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico"]
    saved = json.loads((work / ".satsgate" / "mode.json").read_text(encoding="utf-8"))
    assert saved == {"kind": "api", "mode": "protect", "prices_file": "satsgate-prices.json"}
    assert body["route"]["resource"].startswith("route:")
    assert body["route"]["price_sats"] == 15
    mcp = work / "mcp"
    mcp.mkdir()
    code, body, _out, _err = invoke(mcp, core.transport, mode="protect", kind="mcp", prices=MCP_PRICES, usdc="off")
    assert code == 0, body
    assert body["snippet"] == SNIPPET_MCP and body["start_command"] == START_MCP
    sdk = work / "sdk"
    sdk.mkdir()
    code, body, _out, _err = invoke(sdk, core.transport, mode="sdk", prices=PRICES, usdc="off")
    assert code == 0, body
    assert body["mode"] == "sdk" and body["snippet"] == SNIPPET_SDK and body["start_command"] is None
    assert "SATSGATE_ORIGIN_SECRET" not in _env(sdk)


def test_human_closing_blocks_match_the_mode_text(core: Core, work: Path) -> None:
    cases = (
        ("protect", "api", PRICES, "satsgate-prices.json"),
        ("protect", "mcp", MCP_PRICES, "satsgate-prices.json"),
        ("sdk", "api", PRICES, "satsgate-prices.json"),
    )
    for mode, kind, prices, name in cases:
        folder = work / f"{mode}-{kind}"
        folder.mkdir()
        stdin = Scripted(["\n", "n\n"], tty=True)
        code, _body, out, err = invoke(
            folder,
            core.transport,
            stdin=stdin,
            json_mode=False,
            mode=mode,
            kind=kind,
            prices=prices,
            usdc="off",
            framework=None,
        )
        assert code == 0, out + err
        loaded = PriceList.load(folder / name, sync=False)
        summary = modes.prices_summary(loaded, name, "off")
        _closing(out, modes.closing_lines(mode, kind, summary, prices_file=name))
        assert ("\n" + out).count("\nReady.\n") == 1 and out.rstrip().endswith("Ready.")  # Ready. is last, once


def test_prices_out_and_an_existing_prices_file(core: Core, work: Path) -> None:
    code, body, _out, _err = invoke(work, core.transport, mode="sdk", prices=PRICES, usdc="off", prices_out="other.json")
    assert code == 0, body
    assert body["prices_file"] == "other.json"
    assert PriceList.load(work / "other.json", sync=False).default_sats == 20
    taken = work / "taken"
    taken.mkdir()
    # A prices file of the other kind is not this run's table, so init still never overwrites it. (A file of the same kind is
    # kept like satsgate-proxy.yaml: see tests/test_paso_e.py.)
    (taken / "satsgate-prices.json").write_text('{"version": 1, "kind": "mcp", "default_sats": 3}\n', encoding="utf-8")
    code, body, _out, _err = invoke(taken, core.transport, mode="protect", prices=PRICES, usdc="off")
    assert code == 3 and body["status"] == "file_exists" and body["error"]["code"] == "file_exists"
    assert body["error"]["message"] == PRICES_EXISTS_ERROR.format(name="satsgate-prices.json", mode="protect", alt="my-prices.json")
    same = work / "same"
    same.mkdir()
    code, first, _out, _err = invoke(same, core.transport, mode="protect", prices=PRICES, usdc="off")
    assert code == 0
    text = (same / "satsgate-prices.json").read_text(encoding="utf-8")
    code, body, _out, _err = invoke(same, core.transport, mode="protect", prices=PRICES, usdc="off")
    assert code == 0, body
    assert body["files"]["satsgate-prices.json"] == "unchanged"
    assert (same / "satsgate-prices.json").read_text(encoding="utf-8") == text
    assert first["account"]["fingerprint"] == body["account"]["fingerprint"]
    human = work / "human"
    human.mkdir()
    (human / "satsgate-prices.json").write_text(text.replace('"api"', '"mcp"'), encoding="utf-8")
    typed = Scripted(["\n", "alt.json\n", "n\n"], tty=True)
    code, _body, out, err = invoke(
        human,
        core.transport,
        stdin=typed,
        json_mode=False,
        mode="protect",
        kind="api",
        prices=PRICES,
        usdc="off",
        framework=None,
    )
    assert code == 0, out + err
    assert PRICES_EXISTS_PROMPT.format(name="satsgate-prices.json") in err
    assert PriceList.load(human / "alt.json", sync=False).default_sats == 20
    assert '"mcp"' in (human / "satsgate-prices.json").read_text(encoding="utf-8")
    stopped = work / "stop"
    stopped.mkdir()
    (stopped / "satsgate-prices.json").write_text('{"version": 1, "kind": "mcp", "default_sats": 4}\n', encoding="utf-8")
    code, _body, out, err = invoke(
        stopped,
        core.transport,
        stdin=Scripted(["\n", "\n"], tty=True),
        json_mode=False,
        mode="sdk",
        kind="api",
        prices=PRICES,
        usdc="off",
        framework=None,
    )
    assert code == 3
    assert "default_sats\": 4" in (stopped / "satsgate-prices.json").read_text(encoding="utf-8") or '"default_sats": 4' in (
        stopped / "satsgate-prices.json"
    ).read_text(encoding="utf-8")
    assert PRICES_EXISTS_ERROR.format(name="satsgate-prices.json", mode="sdk", alt="my-prices.json") in out


def test_mode_flag_usage_errors(core: Core, work: Path) -> None:
    cases = (
        ({"mode": "proxy", "prices_out": "x.json"}, NEEDS_MODE),
        ({"mode": "protect", "docker": True}, PROXY_ONLY),
        ({"mode": "sdk", "framework": "fastapi"}, PROXY_ONLY),
        ({"mode": "protect", "yaml_out": "proxy.yaml"}, YAML_ONLY),
        ({"prices_out": "x.json"}, NEEDS_MODE),
    )
    for overrides, message in cases:
        folder = work / str(len(list(work.iterdir())))
        folder.mkdir()
        code, body, _out, _err = invoke(folder, core.transport, **overrides)
        assert code == 2, body
        assert body["error"]["code"] == "bad_mode_flags" and body["status"] == "usage"
        assert body["error"]["message"] == message
        assert not (folder / ".env").exists()
        if overrides.get("mode") is None:
            continue  # a person is asked first; the next test covers that
        human = folder / "human"
        human.mkdir()
        human_flags = {"json_mode": False, "stdin": Scripted([], tty=True)}
        human_flags.update(overrides)
        human_flags.setdefault("framework", None)
        code, _body, out, err = invoke(human, core.transport, **human_flags)
        assert code == 2, out + err
        assert message in out + err


def test_prices_out_without_mode_waits_for_a_person_and_proxy_is_the_error(core: Core, work: Path) -> None:
    code, _body, out, err = invoke(
        work,
        core.transport,
        stdin=Scripted(["1\n"], tty=True),
        json_mode=False,
        prices_out="x.json",
        framework=None,
    )
    assert code == 2
    assert NEEDS_MODE in out + err
    assert not (work / "x.json").exists()


def _mcp_upstream(spec: dict | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            if spec is not None and request.url.path == "/openapi.json":
                return httpx.Response(200, json=spec)
            return httpx.Response(404)
        body = json.loads(request.content or b"{}")
        method = body.get("method")
        if method == "tools/call":
            raise AssertionError("a tool was called")
        if method == "initialize":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "result": {"protocolVersion": "2025-11-25", "capabilities": {}, "serverInfo": {"name": "demo", "version": "1"}},
                },
            )
        if method == "tools/list":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body.get("id"), "result": {"tools": [{"name": "search"}]}})
        return httpx.Response(202)

    return httpx.MockTransport(handler)


def test_an_mcp_server_is_priced_per_tool_when_kind_was_not_chosen(core: Core, work: Path) -> None:
    upstream = _mcp_upstream()
    code, body, _out, _err = invoke(work, core.transport, mode="protect", usdc="off", upstream=upstream)
    assert code == 0, body
    assert body["kind"] == "mcp"
    assert "kind_detected_mcp" in body["warnings"]
    url = "http://127.0.0.1:3000/mcp"
    assert KIND_DETECTED_WARNING.format(url=url) in body["next_steps"]
    loaded = PriceList.load(work / "satsgate-prices.json", sync=False)
    assert loaded.kind == "mcp"
    forced = work / "forced"
    forced.mkdir()
    code, body, _out, _err = invoke(forced, core.transport, mode="protect", kind="api", usdc="off", upstream=_mcp_upstream())
    assert code == 0, body
    assert body["kind"] == "api" and "kind_detected_mcp" not in body["warnings"]
    documented = work / "documented"
    documented.mkdir()
    code, body, _out, _err = invoke(
        documented,
        core.transport,
        mode="proxy",
        usdc="off",
        upstream=_mcp_upstream({"openapi": "3.1.0", "paths": {"/weather": {"get": {}}}}),
    )
    assert code == 0, body
    assert body["kind"] == "api" and "kind_detected_mcp" not in body["warnings"]
    kept = work / "kept"
    kept.mkdir()
    code, _body, _out, _err = invoke(kept, core.transport, kind="api", usdc="off")
    assert code == 0
    code, body, _out, _err = invoke(kept, core.transport, usdc="off", upstream=_mcp_upstream())
    assert code == 0, body
    assert body["kind"] == "api" and "kind_detected_mcp" not in body["warnings"]
    human = work / "human"
    human.mkdir()
    yes = Scripted(["y\n", "\n", "n\n"], tty=True)
    code, _body, out, err = invoke(
        human,
        core.transport,
        stdin=yes,
        json_mode=False,
        mode="sdk",
        usdc="off",
        framework=None,
        upstream=_mcp_upstream(),
    )
    assert code == 0, out + err
    assert KIND_DETECTED_PROMPT.format(url=url) in err
    assert json.loads((human / ".satsgate" / "mode.json").read_text(encoding="utf-8"))["kind"] == "mcp"
    no = work / "no"
    no.mkdir()
    code, _body, out, err = invoke(
        no,
        core.transport,
        stdin=Scripted(["n\n", "\n", "n\n"], tty=True),
        json_mode=False,
        mode="protect",
        usdc="off",
        framework=None,
        upstream=_mcp_upstream(),
    )
    assert code == 0, out + err
    assert json.loads((no / ".satsgate" / "mode.json").read_text(encoding="utf-8"))["kind"] == "api"


def test_protect_env_rules(core: Core, work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_API_URL", "http://127.0.0.1:9")
    code, body, out, err = invoke(work, core.transport, mode="protect", prices=PRICES, usdc="off", api_url=None)
    assert code == 0, body
    env = _env(work)
    assert "SATSGATE_API_URL" not in env and "SATSGATE_PUBLIC_URL" not in env
    assert "sgr_test_only" not in out + err
    conflict = work / "conflict"
    conflict.mkdir()
    (conflict / ".env").write_text("SATSGATE_API_KEY=sgr_test_only_0001\nSATSGATE_API_URL=https://api.example\n", encoding="utf-8")
    code, body, out, err = invoke(conflict, core.transport, mode="sdk", prices=PRICES, usdc="off")
    assert code == 3 and body["error"]["code"] == "env_conflict"
    assert "sgr_test_only_0001" not in out + err
    assert "https://api.example" not in out + err
    assert (conflict / ".env").read_text(encoding="utf-8").count("sgr_test_only_0001") == 1


def _challenge_error(core: Core, code: str, status: int) -> None:
    original_async = core.transport.async_transport.handle_async_request
    original_sync = core.transport.handle_request

    def hit(request: httpx.Request) -> bool:
        return request.url.path.endswith("/v1/paywall/challenge")

    async def crafted(request: httpx.Request) -> httpx.Response:
        if hit(request):
            return httpx.Response(status, json={"ok": False, "error": code})
        return await original_async(request)

    def crafted_sync(request: httpx.Request) -> httpx.Response:
        if hit(request):
            return httpx.Response(status, json={"ok": False, "error": code})
        return original_sync(request)

    core.transport.async_transport.handle_async_request = crafted  # type: ignore[method-assign]
    core.transport.handle_request = crafted_sync  # type: ignore[method-assign]


@pytest.mark.parametrize(
    ("code", "status"),
    [("invalid_api_key", 401), ("terms_not_accepted", 403), ("payee_fetch_failed", 502), ("payee_flagged", 403)],
)
def test_in_app_402_errors_match_the_proxy(core: Core, work: Path, code: str, status: int) -> None:
    _challenge_error(core, code, status)
    proxy = work / "proxy"
    app = work / "app"
    proxy.mkdir()
    app.mkdir()
    proxy_code, proxy_body, _out, _err = invoke(proxy, core.transport, usdc="off")
    app_code, app_body, _out, _err = invoke(app, core.transport, mode="protect", usdc="off")
    assert app_code == proxy_code == 1
    assert app_body["error"]["code"] == proxy_body["error"]["code"] == code
    assert app_body["test_402"]["debited"] is False


def test_in_app_402_ok_debits_nothing(core: Core, work: Path) -> None:
    before = len([item for item in core.transport.requests if item.url.path.endswith("/charge")])
    code, body, _out, _err = invoke(work, core.transport, mode="sdk", prices=PRICES, usdc="off")
    assert code == 0 and body["test_402"]["debited"] is False and body["test_402"]["ok"] is True
    after = [item for item in core.transport.requests if item.url.path.endswith("/charge") or item.url.path.endswith("/verify")]
    assert len(after) == before


def test_prices_file_is_loaded_before_ready(core: Core, work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_path):
        raise PricesError("the prices file must be a JSON object")

    monkeypatch.setattr(PriceList, "load", boom)
    code, body, _out, _err = invoke(work, core.transport, mode="protect", usdc="off")
    assert code == 1
    assert body["error"]["code"] == "prices_file_invalid"
    assert "JSON object" in body["error"]["message"]


def test_sdk_snippet_runs_against_a_fake_core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SATSGATE_API_KEY", "sgr_test_only_0001")
    (tmp_path / "satsgate-prices.json").write_text(
        json.dumps(
            {
                "version": 1,
                "kind": "api",
                "default_sats": 10,
                "free": ["/health"],
                "prices": {"/weather": 15},
                "usdc": "test",
            }
        ),
        encoding="utf-8",
    )
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        body = json.loads(request.content or b"{}")
        if request.url.path.endswith("/challenge"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "resource": body["resource"],
                    "amount_sats": body["amount_sats"],
                    "macaroon": "bWFj",
                    "invoice": "lnbc1",
                    "payment_hash": "cd" * 32,
                    "valid_until": 1,
                    "www_authenticate": 'L402 macaroon="bWFj", invoice="lnbc1"',
                    "payment_required": "cmVx" if body.get("x402") else None,
                    "x402": {"scheme": "exact"} if body.get("x402") else None,
                },
            )
        if request.url.path.endswith("/verify") and "x402" not in request.url.path:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "client_id": 1,
                    "resource": body["expected_resource"],
                    "payment_hash": "cd" * 32,
                    "charged_credits": 0,
                    "new_balance": 0,
                    "valid_until": 1,
                    "amount_sats": 15,
                },
            )
        if request.url.path.endswith("/x402/verify"):
            return httpx.Response(200, json={"ok": True, "serve": True, "amount_usd_atomic": 1, "nonce": "ab"})
        return httpx.Response(500, json={"ok": False, "error": "unexpected"})

    namespace: dict = {}
    exec(SNIPPET_SDK, namespace)  # noqa: S102 - the snippet is the product
    namespace["sg"] = SatsgateClient(base_url="http://127.0.0.1:9", api_key="sgr_test_only_0001", transport=httpx.MockTransport(handler))
    paywall = namespace["paywall"]
    assert paywall("GET", "/health", "http://localhost/health", {}, "127.0.0.1") is None
    assert seen == []
    status, headers = paywall("GET", "/weather", "http://localhost/weather", {}, "127.0.0.1")
    assert status == 402 and headers["WWW-Authenticate"].startswith("L402 ")
    import hashlib

    preimage = os.urandom(32)
    digest = hashlib.sha256(preimage).hexdigest()
    token = json.dumps({"v": 2, "ph": digest, "res": "route:weather"}).encode() + b".sig"
    import base64

    macaroon = base64.b64encode(token).decode()
    paid = paywall(
        "GET",
        "/weather",
        "http://localhost/weather",
        {"Authorization": f"L402 {macaroon}:{preimage.hex()}"},
        "127.0.0.1",
    )
    assert paid is None
    usdc = paywall(
        "GET",
        "/weather",
        "http://localhost/weather",
        {"PAYMENT-SIGNATURE": "c2ln"},
        "127.0.0.1",
    )
    assert usdc is None
    head = paywall("HEAD", "/weather", "http://localhost/weather", {}, "127.0.0.1")
    assert head[0] == 402


def test_proxy_hints_no_longer_require_env_file(core: Core, work: Path) -> None:
    code, body, _out, _err = invoke(work, core.transport, framework="fastapi")
    assert code == 0, body
    steps = "\n".join(body["next_steps"])
    assert NEW_APP in steps and OLD_APP not in steps
    assert OLD_MCP not in steps
    assert steps.count("python-dotenv") == 1
    assert "uvicorn app:app --env-file .env, which needs pip install python-dotenv" in steps
    mcp = work / "mcp"
    mcp.mkdir()
    code, body, _out, _err = invoke(mcp, core.transport, kind="mcp")
    assert code == 0, body
    assert NEW_MCP in "\n".join(body["next_steps"])
    assert OLD_MCP not in "\n".join(body["next_steps"])
