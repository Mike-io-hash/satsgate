"""PR 2B, pass 1: one command style per run (uvx / python -m / satsgate), Windows .env, Ready. last, no API found, uvicorn, SDK."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from init_harness import Scripted, invoke
from satsgate import catalog as price_table
from satsgate import files, gate, invocation, modes, referral
from try_harness import Core

PRICES = [("/weather", 15)]
MCP_PRICES = [("deep_search", 25)]
OTHER = {"uvx": ("python -m satsgate", "satsgate_proxy"), "module": ("uvx satsgate", "uvx "), "script": ("uvx satsgate", "python -m satsgate")}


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


@pytest.fixture()
def style(monkeypatch: pytest.MonkeyPatch):
    def use(name: str | None) -> None:
        monkeypatch.setattr(invocation, "_style", name)

    return use


# ---- detection


def test_detect_module_uvx_script_and_the_fallback(tmp_path: Path) -> None:
    script = tmp_path / "bin" / "satsgate"
    script.parent.mkdir()
    script.write_text("", encoding="utf-8")
    none = lambda _name: None  # noqa: E731
    found = lambda _name: str(script)  # noqa: E731
    assert invocation.detect(argv0="/x/satsgate/__main__.py", orig_argv=["python", "-m", "satsgate", "init"], prefix="/v", environ={}, which=none) == "module"
    assert invocation.detect(argv0="/x/satsgate/__main__.py", orig_argv=[], prefix="/v", environ={}, which=none) == "module"
    cache = str(Path("/home/u/.cache/uv/archive-v0/abc"))
    assert invocation.detect(argv0=cache + "/bin/satsgate", orig_argv=[], prefix=cache, environ={}, which=none) == "uvx"
    assert invocation.detect(argv0="/t/bin/satsgate", orig_argv=[], prefix="/t", environ={"UV": "/usr/bin/uv"}, which=none) == "uvx"
    assert invocation.detect(argv0=str(script), orig_argv=[], prefix="/v", environ={}, which=found) == "script"
    # pip with satsgate.exe off PATH (Microsoft Store Python): python -m satsgate always works.
    assert invocation.detect(argv0=str(script), orig_argv=[], prefix="/v", environ={}, which=none) == "module"


def test_without_a_style_texts_are_unchanged_and_streams_are_not_wrapped(style) -> None:
    style(None)
    text = "Run satsgate init --usdc, then uvx satsgate-proxy --config satsgate-proxy.yaml."
    assert invocation.localize(text) == text
    buf = io.StringIO()
    assert invocation.wrap(buf) is buf
    assert invocation.cli() == "uvx satsgate" and invocation.proxy() == "uvx satsgate-proxy"


@pytest.mark.parametrize(
    "name,cli,proxy",
    [
        ("uvx", "uvx satsgate", "uvx satsgate-proxy"),
        ("module", "python -m satsgate", "python -m satsgate_proxy"),
        ("script", "satsgate", "satsgate-proxy"),
    ],
)
def test_localize_spells_every_command_one_way(name: str, cli: str, proxy: str) -> None:
    text = (
        "Run satsgate init --usdc. Or uvx satsgate status --accept-terms. Or python -m satsgate price /a=5. "
        "Start it: uvx --env-file .env satsgate-proxy --config satsgate-proxy.yaml. "
        "Or: python -m satsgate_proxy --config satsgate-proxy.yaml. Details: satsgate referral."
    )
    got = invocation.localize(text, name)
    assert got.count(f"{cli} init --usdc") == 1
    assert f"{cli} status --accept-terms" in got and f"{cli} price /a=5" in got and f"{cli} referral." in got
    assert got.count(f"{proxy} --config satsgate-proxy.yaml") == 2
    assert "--env-file" not in got
    for other in {"uvx satsgate", "python -m satsgate"} - {cli}:
        assert other not in got.replace(proxy, "")


@pytest.mark.parametrize("name", invocation.STYLES)
def test_localize_keeps_install_pip_pywrangler_urls_and_package_names(name: str) -> None:
    keep = [
        "pip install satsgate && python -m satsgate init --ref ref-TEST12",
        "uvx --from workers-py pywrangler deploy",
        "https://gate.satsgate.org/shop/ and https://satsgate.org",
        "pip install satsgate-sdk, satsgate 0.16.0, satsgate-proxy 0.21.1",
        "from satsgate import protect",
    ]
    for text in keep:
        assert invocation.localize(text, name) == text


def test_wrapped_stream_localizes_and_forwards_isatty(style) -> None:
    style("module")
    inner = Scripted([], tty=True)
    sink: list[str] = []
    inner.write = sink.append  # type: ignore[attr-defined]
    stream = invocation.wrap(inner)  # type: ignore[arg-type]
    stream.write("Then run: satsgate init --json\n")
    assert sink == ["Then run: python -m satsgate init --json\n"]
    assert stream.isatty() is True
    assert invocation.wrap(stream) is stream


# ---- whole runs never mix the two ways


@pytest.mark.parametrize("name", invocation.STYLES)
@pytest.mark.parametrize("mode", ["proxy", "protect", "sdk"])
@pytest.mark.parametrize("human", [False, True])
def test_init_output_uses_one_command_style(core: Core, work: Path, style, name: str, mode: str, human: bool) -> None:
    style(name)
    extra = {"json_mode": False, "stdout_tty": True, "stdin": Scripted(["\n", "n\n"], tty=True)} if human else {}
    code, _body, out, err = invoke(work, core.transport, mode=mode, kind="api", prices=PRICES, usdc="off", accept_terms=True, **extra)
    assert code == 0, out + err
    text = out + err
    cli = invocation.CLI[name]
    assert f"{cli} init" in text
    if name == "uvx":
        assert "python -m satsgate" not in text
    else:
        assert "uvx satsgate" not in text
    if name == "script":
        assert "python -m satsgate" not in text
    if mode == "proxy":
        assert f"{invocation.PROXY[name]} --config satsgate-proxy.yaml" in text
        assert "--env-file .env satsgate-proxy" not in text


@pytest.mark.parametrize("name,expected", [("uvx", "uvx satsgate init --ref ref-ABC"), ("module", "pip install satsgate && python -m satsgate init --ref ref-ABC"), ("script", "pip install satsgate && python -m satsgate init --ref ref-ABC"), (None, "uvx satsgate init --ref ref-ABC")])
def test_referral_share_command_follows_the_style(style, name, expected) -> None:
    style(name)
    body = {"link": "https://satsgate.org/?ref=ref-ABC", "install": "uvx satsgate init --ref ref-ABC",
            "install_pip": "pip install satsgate && python -m satsgate init --ref ref-ABC"}
    assert referral.share_command(body) == expected
    assert referral.share_command({"install": "uvx satsgate init --ref ref-ABC"}) == "uvx satsgate init --ref ref-ABC"


# ---- Windows: .env cannot be locked to the owner


@pytest.mark.parametrize("mode,kind,prices", [("proxy", "api", PRICES), ("protect", "api", PRICES), ("sdk", "api", PRICES), ("protect", "mcp", MCP_PRICES)])
def test_windows_env_gets_no_question_no_warning_and_no_chmod(core: Core, work: Path, monkeypatch: pytest.MonkeyPatch, mode, kind, prices) -> None:
    env = work / ".env"
    env.write_text("", encoding="utf-8")
    env.chmod(0o666)  # what a POSIX check would read as group readable
    monkeypatch.setattr(files, "permissions_restricted", lambda: False)
    asked: list[str] = []
    stdin = Scripted(["\n", "n\n", "n\n", "n\n"], tty=True)
    code, _body, out, err = invoke(work, core.transport, mode=mode, kind=kind, prices=prices, usdc="off", accept_terms=True,
                                   json_mode=False, stdout_tty=True, stdin=stdin)
    asked.append(err)
    assert code == 0, out + err
    assert "Restrict .env to owner-only?" not in err
    assert "chmod 600" not in out + err
    code, body, out, err = invoke(work, core.transport, mode=mode, kind=kind, prices=prices, usdc="off", accept_terms=True)
    assert code == 0, body
    assert "env_is_group_readable" not in body["warnings"]
    assert not any("chmod 600" in step for step in body["next_steps"])
    assert not any(item["reason"] == "env_is_group_readable" for item in body["action_required"])


def test_posix_group_readable_env_says_chmod_once(core: Core, work: Path) -> None:
    env = work / ".env"
    env.write_text("", encoding="utf-8")
    env.chmod(0o644)
    code, _body, out, err = invoke(work, core.transport, mode="protect", kind="api", prices=PRICES, usdc="off", accept_terms=True,
                                   json_mode=False, stdout_tty=True, stdin=Scripted(["n\n", "\n", "n\n"], tty=True))
    assert code == 0, out + err
    assert out.count("chmod 600 .env") == 1


# ---- closing order, no API found, uvicorn, SDK


@pytest.mark.parametrize("mode,kind,prices", [("protect", "api", PRICES), ("sdk", "api", PRICES), ("protect", "mcp", MCP_PRICES)])
def test_ready_is_the_last_line(core: Core, work: Path, mode, kind, prices) -> None:
    code, body, out, err = invoke(work, core.transport, mode=mode, kind=kind, prices=prices, usdc="off", accept_terms=True)
    assert code == 0, body
    assert body["next_steps"][-1] == "Ready."
    assert not any(step.startswith("Ready. ") for step in body["next_steps"])
    human = work.parent / f"person-{mode}-{kind}"
    human.mkdir()
    code, _b, out, err = invoke(human, core.transport, mode=mode, kind=kind, prices=prices, usdc="off", accept_terms=True,
                                json_mode=False, stdout_tty=True, stdin=Scripted(["\n", "n\n"], tty=True))
    assert code == 0, out + err
    assert [line for line in out.splitlines() if line.strip()][-1] == "Ready."


@pytest.mark.parametrize("mode", ["protect", "sdk"])
def test_no_api_found_is_an_action_for_agents(core: Core, work: Path, mode: str) -> None:
    code, body, _out, err = invoke(work, core.transport, mode=mode, kind="api", usdc="off", accept_terms=True)
    assert code == 0, body
    assert "catalog_not_detected" in body["warnings"]
    action = next(item for item in body["action_required"] if item["reason"] == "catalog_not_detected")
    assert action["command"].startswith(f"satsgate init --json --mode {mode}") and action["command"].endswith(" --redetect")
    assert "Start your API (or pass --upstream URL)" in action["detail"]


def test_person_hears_the_api_must_be_running_before_the_read(core: Core, work: Path) -> None:
    code, _b, out, err = invoke(work, core.transport, mode="protect", kind="api", usdc="off", accept_terms=True,
                                json_mode=False, stdout_tty=True, stdin=Scripted(["\n", "n\n", "\n"], tty=True))
    assert code == 0, out + err
    assert "Your API must be running for this (or pass --upstream URL)." in out


def test_table_names_the_default_free_paths() -> None:
    table = price_table.new_catalog("api")
    lines = price_table.table_lines(table)
    note = next(line for line in lines if "Default free paths:" in line)
    assert "/health" in note and "/docs" in note and note.endswith("(free unless you give them a price).")
    assert lines[-1].startswith("  USDC on Base:")


def test_uvicorn_hints_run_through_python() -> None:
    assert modes.START_PROTECT == "python -m uvicorn main:app"
    assert modes.START_MCP == "python -m uvicorn server:app"
    lines = modes.closing_lines("protect", "api", "x.")
    assert "    python -m uvicorn main:app  (use your own file and app names)" in lines


def test_sdk_closing_installs_the_sdk_and_needs_no_arguments() -> None:
    lines = modes.closing_lines("sdk", "api", "x.")
    assert "Install the SDK where your code runs: pip install -U satsgate-sdk (or, in a uv project: uv add satsgate-sdk)" in lines
    assert "    sg = SatsgateClient()  # SATSGATE_API_KEY from the environment or ./.env" in lines
    assert "import os" not in modes.SNIPPET_SDK and "base_url" not in modes.SNIPPET_SDK
    compile(modes.SNIPPET_SDK, "paste.py", "exec")


# ---- hosted gate


def test_gate_fix_keeps_site_and_public_url_but_never_moves_another_site() -> None:
    options = SimpleNamespace(site="shop-api", public_url="https://api.example.com")
    assert gate.keep_flags("satsgate init --mode gate --price /weather=15", options) == (
        "satsgate init --mode gate --price /weather=15 --site shop-api --public-url https://api.example.com"
    )
    assert gate.keep_flags("satsgate init --mode gate --site other", options) == "satsgate init --mode gate --site other"
    assert gate.keep_flags("Unset one of them.", options) == "Unset one of them."
    assert gate.keep_flags("satsgate init --mode gate", SimpleNamespace(site=None, public_url=None)) == "satsgate init --mode gate"


@pytest.mark.parametrize("answers,routes", [(["/weather 15", ""], {"/weather": 15}), ([""], {})])
def test_gate_person_adds_a_route_instead_of_a_stop(monkeypatch: pytest.MonkeyPatch, answers, routes) -> None:
    from satsgate import init as setup

    monkeypatch.setattr(setup, "_build_table", lambda *a, **k: price_table.new_catalog("api"))
    said: list[str] = []
    replies = list(answers)
    console = SimpleNamespace(human=True, say=said.append, ask=lambda _p: replies.pop(0) if replies else "", step=said.append)
    run = SimpleNamespace(found_routes=[], catalog=None, detection=None)
    plan = gate._table_plan(run, SimpleNamespace(redetect=False), console, None, None, {})
    assert plan is not None and plan.routes == routes
    assert gate.NO_ROUTES_REVIEW in said
    if not routes:
        with pytest.raises(gate.GateError) as stop:
            gate.check_limit(plan)
        assert stop.value.code == "no_routes"
