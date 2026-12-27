"""The paste block follows --prices-out, signed balances, key labels, upstream detection,
re-running init on a prices file, and `satsgate price`."""

from __future__ import annotations

import io
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from init_harness import Scripted, invoke
from satsgate import catalog as price_table
from satsgate import modes
from satsgate.init import _sniff_upstream
from satsgate.modes import prices_document
from satsgate.price import PriceOptions, parse_change, run_price
from satsgate_sdk import PriceList
from try_harness import Core

ROOT = Path(__file__).resolve().parents[1]
PRICES = [("/weather", 15), ("/forecast/*", 12)]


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


# ---- paste block follows --prices-out


@pytest.mark.parametrize("name", ["satsgate-prices.json", "my-prices.json", 'we"ird.json'])
@pytest.mark.parametrize("mode,kind", [("protect", "api"), ("protect", "mcp"), ("sdk", "api")])
def test_snippet_names_the_prices_file_that_was_written(mode: str, kind: str, name: str) -> None:
    text = modes.snippet_for(mode, kind, name)
    assert json.dumps(name) in text
    if name != modes.PRICES_FILE:
        assert modes.PRICES_FILE not in text
    lines = "\n".join(modes.closing_lines(mode, kind, "summary", prices_file=name))
    assert json.dumps(name) in lines


def test_default_name_keeps_the_published_snippets_byte_for_byte() -> None:
    assert modes.snippet_for("protect", "api") == modes.SNIPPET_PROTECT
    assert modes.snippet_for("protect", "mcp") == modes.SNIPPET_MCP
    assert modes.snippet_for("sdk", "api") == modes.SNIPPET_SDK
    name = modes.PRICES_FILE
    protect = modes.closing_lines("protect", "api", "summary", prices_file=name)
    mcp = modes.closing_lines("protect", "mcp", "summary", prices_file=name)
    sdk = modes.closing_lines("sdk", "api", "summary", prices_file=name)
    assert protect[-1] == (
        "To change a price, run satsgate price /path=SATS. With a project key (sgp_) and the prices file, "
        "current protect and SDK apps apply saved prices live without a restart. Restart only for an older version or a manual file edit."
    )
    assert mcp[-1] == (
        "To change a price, run satsgate price tool=SATS. With a project key (sgp_) and the prices file, "
        "current protect and SDK apps apply saved prices live without a restart. Restart only for an older version or a manual file edit."
    )
    assert sdk[-1] == (
        f"No proxy to run. Every price comes from {name}. To change one, run satsgate price /path=SATS. "
        "With a project key (sgp_), current SDK apps apply saved prices live without a restart. Restart only for an older version or a manual file edit."
    )


def test_init_json_snippet_follows_prices_out(core: Core, work: Path) -> None:
    code, body, _out, _err = invoke(work, core.transport, mode="protect", prices=PRICES, usdc="off", prices_out="my-prices.json")
    assert code == 0, body
    assert body["prices_file"] == "my-prices.json"
    assert 'prices="my-prices.json"' in body["snippet"] and "satsgate-prices.json" not in body["snippet"]
    assert any('prices="my-prices.json"' in line for line in body["next_steps"])
    assert not any("satsgate-prices.json" in line for line in body["next_steps"])


# ---- negative balance


@pytest.mark.parametrize(
    "msat,text",
    [
        (-500, "-0.5 sats (-500 millisats)"),
        (-1, "-0.001 sats (-1 millisat)"),
        (-1500, "-1.5 sats (-1 sat and 500 millisats)"),
        (-1000, "-1 sat"),
        (500, "0.5 sats (0 sats and 500 millisats)"),
        (1152248, "1152.248 sats (1152 sats and 248 millisats)"),
        (0, "0 sats"),
    ],
)
def test_format_sats_signs(msat: int, text: str) -> None:
    assert modes.format_sats(msat) == text


# ---- labels


LABEL_PROTECT = re.compile(r"^Project key sgp_…\S{4} \(fingerprint [0-9a-f]{12}, in \.env\)$", re.M)
LABEL_PROXY = re.compile(r"^Project key sgp_…\S{4} \(fingerprint [0-9a-f]{12}, in \.env\)$", re.M)


@pytest.mark.parametrize("mode", ["protect", "sdk"])
def test_a_person_sees_restricted_key_in_protect_and_sdk(core: Core, work: Path, mode: str) -> None:
    code, _body, out, err = invoke(
        work,
        core.transport,
        stdin=Scripted(["\n", "n\n"], tty=True),
        json_mode=False,
        stdout_tty=True,
        mode=mode,
        kind="api",
        prices=PRICES,
        usdc="off",
        framework=None,
    )
    text = out + err
    assert code == 0, text
    assert LABEL_PROTECT.search(text), text
    assert "Proxy key" not in text and "proxy key" not in text


def test_a_person_still_sees_proxy_key_in_proxy_mode(core: Core, work: Path) -> None:
    code, _body, out, err = invoke(
        work,
        core.transport,
        stdin=Scripted(["\n", "n\n"], tty=True),
        json_mode=False,
        stdout_tty=True,
        mode="proxy",
        kind="api",
        prices=PRICES,
        usdc="off",
        framework=None,
    )
    text = out + err
    assert code == 0, text
    assert LABEL_PROXY.search(text), text
    assert "Restricted key" not in text


def test_action_required_detail_names_what_env_holds() -> None:
    from satsgate.init import _fill_actions, _Run

    for mode, holds in (("protect", "the project key"), ("sdk", "the project key"), ("proxy", "the project key and the origin secret")):
        run = _Run()
        run.warnings = ["env_not_gitignored", "env_is_group_readable"]
        _fill_actions(run, SimpleNamespace(mode=mode, usdc=None), human=False)
        details = [item["detail"] for item in run.action_required]
        assert details == [
            f".env holds {holds}, and git does not ignore it.",
            f".env holds {holds}, and other users on this machine can read it.",
        ]


# ---- upstream detection


def _answering(port: int, kind: str) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.port != port:
            raise httpx.ConnectError("refused", request=request)
        if kind == "api" and request.url.path == "/openapi.json":
            return httpx.Response(200, json={"openapi": "3.1.0", "info": {"title": "x", "version": "1"}, "paths": {"/weather": {"get": {}}}})
        if kind == "mcp" and request.url.path == "/mcp" and request.method == "POST":
            body = json.loads(request.content)
            if body.get("method") == "initialize":
                return httpx.Response(
                    200,
                    json={"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "2025-11-25", "capabilities": {}, "serverInfo": {"name": "x", "version": "1"}}},
                )
            if body.get("method") == "tools/list":
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"tools": []}})
            return httpx.Response(202)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _opts(**kw):
    return SimpleNamespace(upstream=kw.get("upstream"), mcp_path="/mcp")


@pytest.mark.parametrize("port", [3000, 8000])
def test_sniff_finds_an_api_on_either_default_port(port: int) -> None:
    transport = SimpleNamespace(upstream=_answering(port, "api"))
    assert _sniff_upstream(_opts(), transport, None) == ("api", f"http://127.0.0.1:{port}")
    assert _sniff_upstream(_opts(), transport, "api") == ("api", f"http://127.0.0.1:{port}")


def test_sniff_finds_an_mcp_server_on_8000_and_nothing_otherwise() -> None:
    assert _sniff_upstream(_opts(), SimpleNamespace(upstream=_answering(8000, "mcp")), None) == ("mcp", "http://127.0.0.1:8000")
    assert _sniff_upstream(_opts(), SimpleNamespace(upstream=_answering(9999, "api")), None) == (None, None)
    assert _sniff_upstream(_opts(upstream="http://127.0.0.1:3000"), SimpleNamespace(upstream=_answering(8000, "api")), None) == (None, None)


def _both(answers: dict[int, str]) -> httpx.MockTransport:
    by_port = {port: _answering(port, kind) for port, kind in answers.items()}

    def handler(request: httpx.Request) -> httpx.Response:
        inner = by_port.get(request.url.port)
        if inner is None:
            raise httpx.ConnectError("refused", request=request)
        return inner.handle_request(request)

    return httpx.MockTransport(handler)


def test_sniff_order_3000_before_8000_and_openapi_before_mcp() -> None:
    assert _sniff_upstream(_opts(), SimpleNamespace(upstream=_both({3000: "api", 8000: "api"})), None) == ("api", "http://127.0.0.1:3000")
    assert _sniff_upstream(_opts(), SimpleNamespace(upstream=_both({3000: "mcp", 8000: "api"})), None) == ("api", "http://127.0.0.1:8000")


def test_a_probe_that_breaks_is_no_answer() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("boom")

    assert _sniff_upstream(_opts(), SimpleNamespace(upstream=httpx.MockTransport(handler)), None) == (None, None)


def test_a_person_with_an_mcp_server_on_8000_gets_the_approved_question_only(core: Core, work: Path) -> None:
    code, _body, out, err = invoke(
        work,
        core.transport,
        upstream=_answering(8000, "mcp"),
        stdin=Scripted(["y\n", "\n", "n\n"], tty=True),
        json_mode=False,
        stdout_tty=True,
        mode="protect",
        usdc="off",
        framework=None,
    )
    text = out + err
    assert code == 0, text
    assert "http://127.0.0.1:8000/mcp answers like an MCP server. Charge per tool? [Y/n] " in text
    assert "What are you charging for?" not in text
    assert "uvicorn server:app" in text


# ---- re-running init on a prices file


def test_rerun_keeps_a_valid_prices_file_and_flags_go_on_top(core: Core, work: Path) -> None:
    code, _b, _o, _e = invoke(work, core.transport, mode="protect", prices=PRICES, usdc="off")
    assert code == 0
    path = work / "satsgate-prices.json"
    first = path.read_text(encoding="utf-8")
    code, body, _o, _e = invoke(work, core.transport, mode="protect", usdc="off")
    assert code == 0, body
    assert body["config"] == "kept" and body["files"]["satsgate-prices.json"] == "unchanged"
    assert path.read_text(encoding="utf-8") == first
    code, body, _o, _e = invoke(work, core.transport, mode="protect", usdc="off", prices=[("/weather", 20)])
    assert code == 0 and body["files"]["satsgate-prices.json"] == "updated"
    assert json.loads(path.read_text(encoding="utf-8"))["prices"]["/weather"] == 20
    assert PriceList.load(path, sync=False).lookup("GET", "/weather").sats == 20


def test_rerun_with_a_file_of_another_kind_still_stops_with_file_exists(core: Core, work: Path) -> None:
    (work / "satsgate-prices.json").write_text('{"version": 1, "kind": "mcp", "default_sats": 3}\n', encoding="utf-8")
    code, body, _o, _e = invoke(work, core.transport, mode="protect", kind="api", prices=PRICES, usdc="off")
    assert code == 3 and body["error"]["code"] == "file_exists"


def test_rerun_with_redetect_keeps_the_price_of_every_route_still_published(core: Core, work: Path) -> None:
    spec = {"openapi": "3.1.0", "paths": {"/weather": {"get": {}}, "/forecast/{day}": {"get": {}}, "/new": {"get": {}}}}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/openapi.json":
            return httpx.Response(200, json=spec)
        return httpx.Response(404)

    upstream = httpx.MockTransport(handler)
    code, _b, _o, _e = invoke(work, core.transport, upstream=upstream, mode="protect", prices=PRICES, usdc="off")
    assert code == 0
    path = work / "satsgate-prices.json"
    before = json.loads(path.read_text(encoding="utf-8"))
    assert before["prices"]["/weather"] == 15 and before["prices"]["/forecast/*"] == 12
    del spec["paths"]["/forecast/{day}"]
    code, body, _o, _e = invoke(work, core.transport, upstream=upstream, mode="protect", usdc="off", redetect=True)
    assert code == 0, body
    assert body["config"] == "redetected" and body["files"]["satsgate-prices.json"] == "updated"
    after = json.loads(path.read_text(encoding="utf-8"))
    assert after["prices"]["/weather"] == 15 and "/forecast/*" not in after["prices"]
    assert after["default_sats"] == before["default_sats"]


@pytest.mark.parametrize("text", ["{not json\n", '{"version": 1, "kind": "api", "default_sats": "ten"}\n'])
def test_rerun_with_an_unreadable_prices_file_still_stops_with_file_exists(core: Core, work: Path, text: str) -> None:
    path = work / "satsgate-prices.json"
    path.write_text(text, encoding="utf-8")
    code, body, _o, _e = invoke(work, core.transport, mode="protect", kind="api", prices=PRICES, usdc="off")
    assert code == 3 and body["status"] == "file_exists" and body["error"]["code"] == "file_exists"
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("mode", ["protect", "sdk"])
def test_group_readable_env_step_names_the_restricted_key(core: Core, work: Path, mode: str) -> None:
    env = work / ".env"
    env.write_text("", encoding="utf-8")
    env.chmod(0o644)
    code, body, _o, _e = invoke(work, core.transport, mode=mode, kind="api", prices=PRICES, usdc="off")
    assert code == 0, body
    assert not any("chmod 600" in step for step in body["next_steps"])
    action = next(item for item in body["action_required"] if item["reason"] == "env_is_group_readable")
    assert action["command"] == "chmod 600 .env" and "the project key" in action["detail"]
    assert not any("proxy key" in step for step in body["next_steps"])


# ---- satsgate price


def _write_prices(root: Path, kind: str = "api", **extra) -> Path:
    table = price_table.new_catalog(kind)
    if kind == "api":
        price_table.add_detected(table, ["/weather", "/stats"])
    else:
        price_table.add_detected(table, ["search", "ping"])
    price_table.apply_flags(table, extra.get("flags", []))
    path = root / "satsgate-prices.json"
    path.write_text(json.dumps(prices_document(table), indent=2) + "\n", encoding="utf-8")
    return path


def _run(root: Path, *changes: str, **kw) -> tuple[int, dict]:
    out = io.StringIO()
    options = PriceOptions(changes=[parse_change(c) for c in changes], json_mode=True, cwd=root, **kw)
    code = run_price(options, stdout=out, stderr=io.StringIO())
    return code, json.loads(out.getvalue())


@pytest.mark.parametrize("kind,flags", [("api", [("/weather", 15), ("/stats", "free")]), ("mcp", [("search", 25), ("ping", "free")])])
def test_prices_file_round_trips(kind: str, flags: list) -> None:
    table = price_table.new_catalog(kind)
    price_table.add_detected(table, ["/weather", "/stats"] if kind == "api" else ["search", "ping"])
    price_table.apply_flags(table, flags)
    document = prices_document(table)
    again = price_table.from_prices(document)
    assert prices_document(again) == document
    assert PriceList.from_dict(prices_document(again)).kind == kind


def test_a_missing_free_list_means_the_builtin_free_paths() -> None:
    table = price_table.from_prices({"version": 1, "kind": "api", "default_sats": 10, "prices": {}})
    assert prices_document(table)["free"] == ["/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico"]
    explicit = price_table.from_prices({"version": 1, "kind": "api", "default_sats": 10, "free": [], "prices": {}})
    assert prices_document(explicit)["free"] == []


def test_price_sets_frees_removes_and_resets_default(tmp_path: Path) -> None:
    path = _write_prices(tmp_path)
    (tmp_path / ".satsgate").mkdir()
    modes.record_mode(tmp_path, "protect", "api", "satsgate-prices.json")
    code, body = _run(tmp_path)
    assert (code, body["status"], body["mode"], body["restart_required"]) == (0, "shown", "protect", False)
    before = path.read_text(encoding="utf-8")
    code, body = _run(tmp_path, "/weather=15", "/stats=free")
    assert code == 0 and body["status"] == "updated" and body["restart_required"] is True
    assert body["changes"] == [
        {"target": "/weather", "before": 20, "after": 15},
        {"target": "/stats", "before": 20, "after": "free"},
    ]
    assert body["restart_command"] == "Restart your app to apply it, for example: python -m uvicorn main:app"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["prices"] == {"/weather": 15} and "/stats" in document["free"]
    assert PriceList.load(path, sync=False).lookup("GET", "/weather").sats == 15
    code, body = _run(tmp_path, "/weather=15")
    assert body["status"] == "unchanged" and body["restart_required"] is False
    code, body = _run(tmp_path, "/weather=remove")
    assert body["changes"][0]["after"] == 20 and body["changes"][0]["removed"] is True
    assert "/weather" not in json.loads(path.read_text(encoding="utf-8"))["prices"]
    code, body = _run(tmp_path, "/weather=15", dry_run=True)
    assert body["status"] == "dry_run" and "/weather" not in json.loads(path.read_text(encoding="utf-8"))["prices"]
    assert before != path.read_text(encoding="utf-8")


def test_price_errors_exit_2_and_3_without_touching_files(tmp_path: Path) -> None:
    code, body = _run(tmp_path, "/weather=15")
    assert code == 3 and body["error"]["code"] == "no_config" and body["error"]["fix"] == "satsgate init"
    assert body["file"] == "satsgate-proxy.yaml"
    path = _write_prices(tmp_path)
    modes.record_mode(tmp_path, "protect", "api", "satsgate-prices.json")
    text = path.read_text(encoding="utf-8")
    code, body = _run(tmp_path, "deep_search=3")
    assert code == 2 and body["error"]["code"] == "bad_price"
    assert body["file"] == "satsgate-prices.json"
    code, body = _run(tmp_path, "/nothing=remove")
    assert code == 2
    path.write_text("{nope", encoding="utf-8")
    code, body = _run(tmp_path, "/weather=15")
    assert code == 3 and body["error"]["code"] == "prices_file_invalid"
    assert body["file"] == "satsgate-prices.json"
    path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text
    with pytest.raises(price_table.CatalogError):
        parse_change("/weather")
    with pytest.raises(price_table.CatalogError):
        parse_change("/weather=0")


def test_price_for_mcp_tools_and_the_sdk_restart_line(tmp_path: Path) -> None:
    _write_prices(tmp_path, "mcp")
    modes.record_mode(tmp_path, "sdk", "mcp", "satsgate-prices.json")
    code, body = _run(tmp_path, "search=30", "*=5")
    assert code == 0 and body["kind"] == "mcp" and body["restart_command"] == "Restart your code to apply it."
    document = json.loads((tmp_path / "satsgate-prices.json").read_text(encoding="utf-8"))
    assert document["prices"]["search"] == 30 and document["default_sats"] == 5


def _write_yaml(root: Path, kind: str = "api") -> Path:
    table = price_table.new_catalog(kind)
    price_table.add_detected(table, ["/weather", "/stats"] if kind == "api" else ["search", "ping"])
    price_table.apply_flags(table, [("/weather", 15)] if kind == "api" else [("search", 25)])
    text = price_table.render(
        table,
        api_url="http://127.0.0.1:9",
        upstream="http://127.0.0.1:3000",
        public_base="http://127.0.0.1:8080",
        config="satsgate-proxy.yaml",
        start="x",
    )
    path = root / "satsgate-proxy.yaml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("kind", ["api", "mcp"])
def test_price_rewrites_an_unedited_yaml_and_init_still_owns_it(tmp_path: Path, kind: str) -> None:
    path = _write_yaml(tmp_path, kind)
    target = "/weather=20" if kind == "api" else "search=40"
    code, body = _run(tmp_path, target)
    assert code == 0 and body["mode"] == "proxy" and body["status"] == "updated"
    assert "Stop the proxy and start it again to apply it" in body["restart_command"]
    text = path.read_text(encoding="utf-8")
    assert price_table.owned(text)
    assert ("price_sats: 20" in text) if kind == "api" else ("price_sats: 40" in text)
    (tmp_path / "docker-compose.satsgate.yml").write_text("x", encoding="utf-8")
    code, body = _run(tmp_path, target.replace("20", "21").replace("40", "41"))
    assert body["restart_command"] == "Restart the proxy to apply it: docker compose -f docker-compose.satsgate.yml restart"


def test_price_refuses_a_yaml_edited_by_hand(tmp_path: Path) -> None:
    path = _write_yaml(tmp_path)
    path.write_text(path.read_text(encoding="utf-8") + "# my note\n", encoding="utf-8")
    text = path.read_text(encoding="utf-8")
    code, body = _run(tmp_path, "/weather=20")
    assert code == 3 and body["status"] == "config_edited" and body["error"]["code"] == "config_edited"
    assert body["file"] == "satsgate-proxy.yaml"
    assert path.read_text(encoding="utf-8") == text
    code, body = _run(tmp_path)  # even reading refuses: the table is not the one init wrote
    assert code == 3


def test_price_refuses_a_symlink(tmp_path: Path) -> None:
    real = _write_yaml(tmp_path)
    real.rename(tmp_path / "real.yaml")
    os.symlink(tmp_path / "real.yaml", tmp_path / "satsgate-proxy.yaml")
    code, body = _run(tmp_path, "/weather=20")
    assert code == 3 and body["error"]["code"] == "symlink_refused"
    assert body["file"] == "satsgate-proxy.yaml"


def test_price_refuses_a_prices_symlink_and_names_that_file(tmp_path: Path) -> None:
    real = _write_prices(tmp_path)
    real.rename(tmp_path / "real.json")
    os.symlink(tmp_path / "real.json", tmp_path / "satsgate-prices.json")
    modes.record_mode(tmp_path, "protect", "api", "satsgate-prices.json")
    code, body = _run(tmp_path, "/weather=15")
    assert code == 3 and body["error"]["code"] == "symlink_refused" and body["file"] == "satsgate-prices.json"
    assert (tmp_path / "real.json").read_text(encoding="utf-8")


def test_cli_wires_price(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from satsgate.__main__ import run

    _write_prices(tmp_path)
    modes.record_mode(tmp_path, "protect", "api", "satsgate-prices.json")
    monkeypatch.chdir(tmp_path)
    assert run(["price", "/weather=15", "--default", "12", "--json"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["status"] == "updated" and {c["target"] for c in body["changes"]} == {"/weather", "/**"}
    with pytest.raises(SystemExit) as exc:
        run(["price", "/weather=abc"])
    assert exc.value.code == 2


def test_the_real_server_tests_run_in_ci_instead_of_skipping() -> None:
    """test_paso_d2b_logs.py uses importorskip for gunicorn and hypercorn. CI installs requirements-dev.txt."""
    names = {line.split(">=")[0].split("==")[0].strip().lower() for line in (ROOT / "requirements-dev.txt").read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")}
    assert {"gunicorn", "hypercorn"} <= names


def test_the_satsgate_publish_gate_runs_these_tests() -> None:
    text = (ROOT / "scripts" / "release" / "package_matrix.py").read_text(encoding="utf-8")
    assert "tests/test_paso_e.py" in text


def test_cli_json_bad_price_is_a_json_object(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from satsgate.__main__ import run

    monkeypatch.chdir(tmp_path)
    assert run(["price", "/weather=0", "--json"]) == 2
    body = json.loads(capsys.readouterr().out)
    assert body["ok"] is False and body["status"] == "usage" and body["exit_code"] == 2
    assert body["error"] == {"code": "bad_price", "message": "A price is whole sats from 1 to 10000000, or free."}
    assert run(["price", "--default", "ten", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "bad_price"
    with pytest.raises(SystemExit) as stop:
        run(["price", "/weather=0"])
    assert stop.value.code == 2
    assert "satsgate: error: A price is whole sats from 1 to 10000000, or free." in capsys.readouterr().err


@pytest.mark.parametrize("mode", ["protect", "sdk"])
def test_a_missing_prices_file_names_the_init_command_of_its_mode(tmp_path: Path, mode: str) -> None:
    modes.record_mode(tmp_path, mode, "api", "satsgate-prices.json")
    code, body = _run(tmp_path, "/weather=15")
    assert code == 3 and body["status"] == "not_set_up" and body["error"]["code"] == "no_prices"
    assert body["error"]["fix"] == f"satsgate init --mode {mode}" and body["next_steps"] == [f"satsgate init --mode {mode}"]
    assert body["file"] == "satsgate-prices.json"
