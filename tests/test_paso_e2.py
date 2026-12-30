"""satsgate init --mode gate, satsgate price on the hosted gate, and status in gate mode (satsgate 0.8.0).

The core is in-process. The seller's origin is a FastAPI app wrapped with gate_receipts, reached through an injected
transport (the CLI preflight) and through a patched safe_get_response (the core's origin check).
"""

from __future__ import annotations


import io
import json
import socket
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from init_harness import Scripted, folder_address, invoke
from satsgate import gate as gate_flow
from satsgate.price import PriceOptions, run_price
from satsgate_sdk.receipts import MemoryReceiptStore
from try_harness import Core, status

V = "2026-11-27"
ORIGIN = "https://shop.example.com"
SPEC = {
    "openapi": "3.1.0",
    "info": {"title": "x", "version": "1"},
    "paths": {"/weather": {"get": {}}, "/forecast/{day}": {"get": {}}, "/health": {"get": {}}},
}


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")
    monkeypatch.setenv("SATSGATE_TERMS_VERSION", "")
    monkeypatch.setenv("SATSGATE_TERMS_GRACE_UNTIL", "")
    monkeypatch.setenv("SATSGATE_SITES_AUTO_APPROVE", "0")
    monkeypatch.delenv("SATSGATE_API_URL", raising=False)


def _api() -> FastAPI:
    app = FastAPI()

    @app.get("/weather")
    def weather():
        return {"temp": 21}

    @app.get("/forecast/{day}")
    def forecast(day: str):
        return {"day": day}

    @app.get("/health")
    def health():
        return {"ok": True}

    return app


class Origin(httpx.BaseTransport):
    """The seller: before install it is the plain API; after install it is wrapped with gate_receipts."""

    def __init__(self) -> None:
        self.api = _api()
        self.client = TestClient(self.api)
        self.calls: list[str] = []

    def install(self, root: Path) -> None:
        secret = gate_flow.env_secret(root)
        wrapped = gate_flow.gate_receipts(self.api, str(root / gate_flow.GATE_FILE), store=MemoryReceiptStore(), secret=secret)
        self.client = TestClient(wrapped)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.url.host}{request.url.path}")
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json=SPEC)
        headers = {k: v for k, v in request.headers.items() if k.lower() != "host"}
        response = self.client.request(request.method, request.url.path, headers=headers)
        return httpx.Response(response.status_code, headers=dict(response.headers), content=response.content)


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "core"
    root.mkdir()
    core = Core(root, terms_env={"SATSGATE_TERMS_VERSION": V, "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01", "SATSGATE_SITES_AUTO_APPROVE": "1"})
    module = core.module

    def fake_dns(host, port, family=0, socktype=0, proto=0, flags=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port))]

    monkeypatch.setattr(module.ssrf.socket, "getaddrinfo", fake_dns)
    origin = Origin()

    def check(url, *, headers, resolver=None, timeout=5.0, max_bytes=4096):
        response = origin.client.get(urlsplit(url).path, headers=headers)
        return response.status_code, response.content

    import importlib

    monkeypatch.setattr(importlib.import_module("app.origin_check"), "safe_get_response", check)
    work = tmp_path / "shop-api"
    work.mkdir()
    try:
        yield core, origin, work
    finally:
        core.close()


def _gate(work: Path, core: Core, origin: Origin, **kw):
    kw.setdefault("mode", "gate")
    return invoke(work, core.transport, upstream=origin, **kw)


def _price(work: Path, core: Core, *changes, default=None, dry_run=False):
    out = io.StringIO()
    code = run_price(
        PriceOptions(changes=list(changes), default=default, json_mode=True, cwd=work, dry_run=dry_run),
        stdout=out,
        stderr=io.StringIO(),
        transport=core.transport,
    )
    return code, json.loads(out.getvalue())


def _sites(core: Core, work: Path) -> list[dict]:
    key = core.account_key(work)
    return core.http.get("/v1/sites/mine", headers={"X-Api-Key": key}).json()["sites"]


# ---- terms first: nothing is created without them


def test_agent_without_accept_terms_creates_nothing(world):
    core, origin, work = world
    code, body, _out, _err = _gate(work, core, origin, public_url=ORIGIN)
    assert code == 0 and body["status"] == "terms_required"
    assert body["action_required"][0]["reason"] == "terms_not_accepted"
    command = body["action_required"][0]["command"]
    assert "--mode gate --public-url https://shop.example.com" in command and command.endswith("--accept-terms")
    assert not [r for r in core.transport.requests if r.url.path == "/v1/sites"]
    assert not (work / gate_flow.GATE_FILE).exists()


# ---- the first run


def test_agent_creates_site_saves_secret_first_and_sells_detected_routes(world):
    core, origin, work = world
    code, body, _out, _err = _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    assert code == 0, body
    gate = body["gate"]
    assert gate["site"] == "shop-api" and gate["created"] and gate["secret"] == "saved"
    assert gate["gate_url"] == "https://gate.satsgate.org/shop-api/"
    assert {r["path"]: r["price_sats"] for r in gate["routes"]} == {"/weather": 20, "/forecast/*": 20}
    assert gate["live"] is False and gate["origin_check"]["result"] == "not_installed"
    assert body["status"] == "origin_check_needed"
    assert body["snippet"] == gate_flow.SNIPPET
    paths = [r.url.path for r in core.transport.requests]
    create = paths.index("/v1/sites")
    # The secret is in .env before the first route call.
    assert paths.index("/v1/sites/shop-api/routes") > create
    secret = gate_flow.env_secret(work)
    assert len(secret) == 64 and secret not in json.dumps(body)
    assert oct((work / ".env").stat().st_mode & 0o777) == "0o600"
    env = {}
    for line in (work / ".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            env[key.strip()] = value.strip().strip("'\"")
    assert env["SATSGATE_API_KEY"].startswith("sgp_")
    assert not env["SATSGATE_API_KEY"].startswith("sg_")
    assert "SATSGATE_ACCOUNT_KEY" not in env
    doc = json.loads((work / gate_flow.GATE_FILE).read_text())
    assert doc["site"] == "shop-api" and doc["routes"] == {"/forecast/*": 20, "/weather": 20}
    assert secret not in (work / gate_flow.GATE_FILE).read_text()
    assert json.loads((work / ".satsgate" / "mode.json").read_text())["mode"] == "gate"


def test_rerun_after_install_runs_origin_check_and_goes_live(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    before = len(_sites(core, work))
    origin.install(work)
    code, body, _out, _err = _gate(work, core, origin)
    assert code == 0, body
    assert body["gate"]["origin_check"] == {"ran": True, "result": "ok"}
    assert body["gate"]["live"] is True and body["status"] == "ready"
    assert body["gate"]["created"] is False and body["gate"]["secret"] == "kept"
    assert len(_sites(core, work)) == before == 1
    # The receipt check now guards the sold paths only.
    assert origin.client.get("/weather").status_code == 402
    assert origin.client.get("/forecast/mon").status_code == 402
    assert origin.client.get("/health").status_code == 200


def test_rerun_is_idempotent(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    env_before = (work / ".env").read_text()
    calls = len(core.transport.requests)
    code, body, _out, _err = _gate(work, core, origin)
    assert code == 0
    new = [r for r in core.transport.requests[calls:] if r.method != "GET"]
    assert [r.url.path for r in new] == []  # no create, no route call, no verify (origin not installed)
    assert (work / ".env").read_text() == env_before
    assert body["gate"]["added"] == [] and body["gate"]["updated"] == []


def test_rerun_from_a_fresh_folder_finds_the_site_by_public_url(world, tmp_path):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    other = tmp_path / "copy"
    (other / ".satsgate").mkdir(parents=True)
    code, body, _out, _err = _gate(other, core, origin, public_url=ORIGIN, lightning_address=folder_address(work))
    assert code == 3 and body["error"]["code"] == "origin_secret_missing"
    assert body["error"]["fix"] == f"satsgate init --mode gate --rotate-secret --public-url {ORIGIN}"
    assert len(_sites(core, work)) == 1
    code, body, _out, _err = _gate(
        other, core, origin, public_url=ORIGIN, rotate_secret=True, lightning_address=folder_address(work)
    )
    assert code == 0 and body["gate"]["secret"] == "rotated"
    assert gate_flow.env_secret(other) != gate_flow.env_secret(work)


def test_price_flags_and_group_rows(world):
    core, origin, work = world
    code, body, _out, _err = _gate(
        work, core, origin, public_url=ORIGIN, accept_terms=True, prices=[("/weather", 15), ("/forecast/**", 12)]
    )
    assert code == 0, body
    assert {r["path"]: r["price_sats"] for r in body["gate"]["routes"]} == {"/weather": 15, "/forecast/*": 12}


def test_mcp_is_refused(world):
    core, origin, work = world
    code, body, _out, _err = _gate(work, core, origin, public_url=ORIGIN, accept_terms=True, kind="mcp")
    assert code == 2 and body["error"]["code"] == "gate_api_only"


def test_missing_and_bad_public_url(world):
    core, origin, work = world
    code, body, _out, _err = _gate(work, core, origin, accept_terms=True)
    assert code == 2 and body["error"]["code"] == "missing_public_url"
    assert body["next_steps"] == ["satsgate init --mode gate --public-url https://api.example.com"]
    code, body, _out, _err = _gate(work, core, origin, accept_terms=True, public_url="http://shop.example.com")
    assert code == 2 and body["error"]["code"] == "invalid_origin"


def test_site_limit_is_machine_readable_and_creates_nothing(world, tmp_path):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    key = core.account_key(work)
    for name in ("second-shop", "third-shop"):
        core.http.post("/v1/sites", headers={"X-Api-Key": key}, json={"slug": name, "display_name": name, "origin_url": ORIGIN})
    fresh = tmp_path / "fourth"
    (fresh / ".satsgate").mkdir(parents=True)
    code, body, _out, _err = _gate(
        fresh, core, origin, public_url="https://four.example.com", lightning_address=folder_address(work)
    )
    assert code == 3 and body["error"]["code"] == "site_limit"
    assert body["error"]["fix"] == "satsgate init --mode gate --site second-shop"
    assert "sg_" not in ((fresh / ".env").read_text() if (fresh / ".env").exists() else "")


def test_route_limit_stops_before_the_site_exists(world, monkeypatch):
    core, origin, work = world
    monkeypatch.setattr(gate_flow, "MAX_ROUTES", 1)
    code, body, _out, _err = _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    assert code == 3 and body["error"]["code"] == "route_limit"
    assert "--price '/reports/**=20'" in body["error"]["fix"]
    assert not [r for r in core.transport.requests if r.method == "POST" and r.url.path == "/v1/sites"]


def test_slug_taken_suggests_another(world, tmp_path):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    stranger = tmp_path / "stranger" / "shop-api"
    stranger.mkdir(parents=True)
    code, body, _out, _err = invoke(
        stranger, core.transport, upstream=origin, mode="gate", public_url="https://b.example.com", accept_terms=True,
        lightning_address="other@pay.example",
    )
    assert code == 3 and body["error"]["code"] == "slug_taken"
    assert body["error"]["fix"].startswith("satsgate init --mode gate --site shop-api-")
    assert "sg_" not in ((stranger / ".env").read_text() if (stranger / ".env").exists() else "")


def test_env_with_another_secret_is_not_overwritten(world):
    core, origin, work = world
    (work / ".env").write_text("SATSGATE_ORIGIN_SECRET=from-a-proxy\n")
    code, body, _out, _err = _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    assert code == 3 and body["error"]["code"] == "env_conflict"
    assert "SATSGATE_ORIGIN_SECRET=from-a-proxy" in (work / ".env").read_text()
    assert "sg_" not in (work / ".env").read_text()
    assert not [r for r in core.transport.requests if r.method == "POST" and r.url.path == "/v1/sites"]


def test_gate_flags_are_checked(world):
    core, origin, work = world
    code, body, _out, _err = _gate(work, core, origin, public_url=ORIGIN, docker=True)
    assert code == 2 and body["error"]["code"] == "bad_mode_flags"
    code, body, _out, _err = invoke(work, core.transport, upstream=origin, mode="protect", site="x-shop")
    assert code == 2 and body["error"]["code"] == "bad_mode_flags"


def test_human_mode_question_has_the_gate_and_asks_url_and_name(world):
    core, origin, work = world
    answers = Scripted(["4\n", "y\n", "https://shop.example.com\n", "\n", "\n", "n\n"], tty=True)  # site name, price editor, USDC on Base
    code, body, out, err = invoke(work, core.transport, upstream=origin, json_mode=False, stdin=answers, stdout_tty=True, mode=None)
    assert code == 0, (out, err)
    assert "4) On the hosted gate" in out + err
    assert "Site name, the part after gate.satsgate.org/ [shop-api]" in err
    assert "from satsgate import gate_receipts" in out


# ---- satsgate price on the gate


def test_price_changes_apply_on_the_gate_with_no_restart(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    code, body = _price(work, core, ("/weather", 25))
    assert code == 0 and body["status"] == "updated" and body["mode"] == "gate"
    assert body["changes"] == [{"target": "/weather", "before": 20, "after": 25}]
    assert body["restart_required"] is False
    assert body["next_steps"][0] in {
        "Live on the hosted gate now. Nothing to restart.",
        "Saved on the site. It goes live once the origin check passes.",
    }
    assert body["next_steps"][0] == (
        "Live on the hosted gate now. Nothing to restart."
        if body["gate"]["live"]
        else "Saved on the site. It goes live once the origin check passes."
    )
    sold = {r["path"]: r["price_sats"] for r in _sites(core, work)[0]["routes"]}
    assert sold["/weather"] == 25
    assert json.loads((work / gate_flow.GATE_FILE).read_text())["routes"]["/weather"] == 25


def test_price_add_and_remove_rewrite_the_gate_file(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    code, body = _price(work, core, ("/reports/**", 20))
    assert code == 0 and body["changes"][0] == {"target": "/reports/*", "before": None, "after": 20}
    assert len(body["next_steps"]) == 2
    code, body = _price(work, core, ("/weather", None))
    assert code == 0 and body["changes"][0]["after"] is None
    doc = json.loads((work / gate_flow.GATE_FILE).read_text())
    assert doc["routes"] == {"/forecast/*": 20, "/reports/*": 20}


def test_price_dry_run_and_unchanged(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    code, body = _price(work, core, ("/weather", 30), dry_run=True)
    assert code == 0 and body["status"] == "dry_run"
    assert {r["path"]: r["price_sats"] for r in _sites(core, work)[0]["routes"]}["/weather"] == 20
    code, body = _price(work, core, ("/weather", 20))
    assert body["status"] == "unchanged"


def test_price_refuses_what_the_gate_cannot_do(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    code, body = _price(work, core, default=5)
    assert code == 2 and body["error"]["code"] == "gate_no_default"
    code, body = _price(work, core, ("/a/*/b", 5))
    assert code == 2 and body["error"]["code"] == "pattern_not_supported"
    code, body = _price(work, core, ("deep_search", 5))
    assert code == 2 and body["error"]["code"] == "gate_api_only"


def test_price_route_limit_from_the_core(world, monkeypatch):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    monkeypatch.setattr(core.module.config, "SITES_MAX_ROUTES", 2)
    code, body = _price(work, core, ("/extra", 5))
    assert code == 3 and body["error"]["code"] == "route_limit"
    assert body["error"]["fix"] == "satsgate price /route=remove"


def test_gate_receipts_reloads_the_file_without_restart(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    origin.install(work)
    assert origin.client.get("/health").status_code == 200
    _price(work, core, ("/health", 3))
    import time as _t

    _t.sleep(2.1)
    assert origin.client.get("/health").status_code == 402


# ---- plan rules


def test_plan_maps_globs_and_skips_free_and_default():
    from satsgate import catalog as price_table

    table = price_table.new_catalog("api")
    price_table.add_detected(table, ["/weather", "/items/{id}", "/items/{id}/reviews", "/reports/a"])
    price_table.apply_flags(table, [("/reports/**", 20)])
    plan = gate_flow.plan_routes(table)
    assert plan.routes == {"/weather": 20, "/items/*": 20, "/reports/*": 20}
    assert [n["target"] for n in plan.not_sold] == ["/items/{id}/reviews"]
    assert "--price /items/**=20" in plan.not_sold[0]["detail"]
    assert "/health" in plan.free and plan.default_sats == 20


# ---- status


def test_status_in_gate_mode(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    code, body, _out, _err = status(work, core)
    assert body["mode"] == "gate"
    assert body["gate"]["site"] == "shop-api" and body["gate"]["routes"] == 2
    assert body["gate"]["secret_in_env"] is True and body["gate"]["secret_matches"] is True
    assert any("run satsgate init --mode gate: it runs the origin check" in s for s in body["next_steps"])


def test_flagged_payee_gets_no_site_change(world):
    import sqlite3

    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    with sqlite3.connect(core.module.config.DB_PATH) as conn:
        conn.execute("UPDATE clients SET payee_flagged_at = 1")
    calls = len(core.transport.requests)
    code, body, _out, _err = _gate(work, core, origin, prices=[("/weather", 99)])
    assert code == 3 and body["error"]["code"] == "payee_flagged"
    assert "contact Satsgate support" in body["error"]["message"]
    assert not [r for r in core.transport.requests[calls:] if r.url.path.startswith("/v1/sites")]


def test_catalog_in_gate_mode_is_what_the_gate_sells(world):
    core, origin, work = world
    code, body, _out, _err = _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    assert [c["path"] for c in body["catalog"]] == ["/forecast/*", "/weather"]


def test_human_rerun_without_mode_flag_uses_the_recorded_gate(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    origin.install(work)
    code, body, out, err = invoke(work, core.transport, upstream=origin, json_mode=False, stdin=Scripted([], tty=True), stdout_tty=True)
    assert code == 0, (out, err)
    assert "Live: the origin check passed" in out


def test_terms_applied_to_the_site_is_said_out_loud(world):
    core, origin, work = world
    code, body, _out, _err = _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    assert body["gate"]["terms_applied"] == {"version": V, "site": "shop-api"}
    assert any(s.startswith(f"Terms: the version this account accepted ({V}) also covers site shop-api.") for s in body["next_steps"])
    code, body, _out, _err = _gate(work, core, origin)
    assert body["gate"]["terms_applied"] is None  # nothing to apply on a re-run


def test_closing_line_counts_the_free_routes(world):
    """Found 3 routes, sold 2: the third (/health) is free, and the line says so."""
    core, origin, work = world
    code, body, _out, _err = _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    assert code == 0 and "/health" in body["gate"]["free"]
    assert "The hosted gate sells 2 routes and leaves 1 free (list: satsgate price). " in "\n".join(body["next_steps"])


def test_closing_line_without_free_routes_is_unchanged():
    lines = gate_flow.closing_lines(
        {"site": "s", "gate_url": "https://gate.example/s", "routes": [{"path": "/a", "price_sats": 5}], "free": ["/docs"]},
        human=True,
    )
    assert lines[1] == (
        "The hosted gate sells 1 route (list: satsgate price). "
        "Paths not listed are not sold, and your server serves them as it does today."
    )


def test_route_limit_with_groups_explains_the_count(world, monkeypatch):
    core, origin, work = world
    monkeypatch.setattr(gate_flow, "MAX_ROUTES", 1)
    code, body, _out, _err = _gate(
        work, core, origin, public_url=ORIGIN, accept_terms=True, prices=[("/reports/**", 20), ("/reports/daily", 30)]
    )
    assert code == 3 and body["error"]["code"] == "route_limit"
    message = body["error"]["message"]
    assert "(1 group and 3 exact paths; a path inside a group that has a price of its own counts as one more route)" in message
    assert body["error"]["fix"] == f"satsgate init --mode gate --price '/reports/**=20' --site shop-api --public-url {ORIGIN}"


def test_route_limit_without_groups_keeps_the_text(world, monkeypatch):
    core, origin, work = world
    monkeypatch.setattr(gate_flow, "MAX_ROUTES", 1)
    _code, body, _out, _err = _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    assert body["error"]["message"].startswith(
        "The hosted gate sells up to 1 route per site and this table lists 2. Price a group with one row"
    )


def test_price_help_names_the_hosted_gate():
    from satsgate.__main__ import build_parser

    text = build_parser()._subparsers._group_actions[0].choices["price"].format_help()
    assert "hosted gate" in " ".join(text.split()) or "stored configuration in Satsgate" in " ".join(text.split())
