"""Onboarding polish (satsgate 0.5.3, satsgate-proxy 0.17.2, satsgate-sdk 0.10.3): re-runs, fixes, and clear next steps."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from init_harness import RecordingSync, Scripted, invoke, posts
from test_x402 import _load_app
from try_harness import Core

SPEC = {"openapi": "3.1.0", "paths": {"/weather": {"get": {}}, "/stats": {"get": {}}}}
SPEC_MORE = {"openapi": "3.1.0", "paths": {"/weather": {"get": {}}, "/stats": {"get": {}}, "/forecast": {"get": {}}}}
V = "2020-01-01"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")
    monkeypatch.setenv("SATSGATE_TERMS_VERSION", "")
    monkeypatch.setenv("SATSGATE_TERMS_GRACE_UNTIL", "")


@pytest.fixture()
def core(tmp_path: Path):
    module = _load_app(tmp_path, SATSGATE_FREE_QUOTA="500")
    http = TestClient(module.app)
    http.__enter__()
    try:
        yield RecordingSync(http)
    finally:
        http.__exit__(None, None, None)


@pytest.fixture()
def work(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


def _openapi(spec: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json=spec)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _targets(body: dict) -> dict:
    return {item["target"]: item["price_sats"] for item in body["catalog"]}


def test_6c_1_human_rerun_uses_the_saved_account_and_keeps_the_address_with_enter(core, work: Path) -> None:
    code, body, _out, _err = invoke(work, core, upstream=_openapi(SPEC), lightning_address="merchant@pay.example")
    assert code == 0, body
    stdin = Scripted(["\n"] * 12, tty=True)
    again, _body, out, err = invoke(
        work, core, upstream=_openapi(SPEC), stdin=stdin, json_mode=False, lightning_address=None, framework=None
    )
    assert again == 0, out + err
    assert "Open a new account?" not in out + err
    assert "using the account saved in .satsgate/" in out
    assert "Lightning Address [merchant@pay.example] (Press Enter to keep it)" in err
    assert "Keep these prices? [Y/n, or e to edit]" in err
    assert len(posts(core, "/v1/accounts")) == 1


def test_6c_2_agent_rerun_without_an_address_keeps_the_saved_one(core, work: Path) -> None:
    code, body, _out, _err = invoke(work, core, path="/paid/**", lightning_address="merchant@pay.example")
    assert code == 0, body
    again, again_body, _out, _err = invoke(work, core, lightning_address=None)
    assert again == 0, again_body
    assert again_body["payee_lightning_address"] == "merchant@pay.example"
    assert len(posts(core, "/v1/accounts")) == 1


def test_6c_3_a_table_with_no_listed_routes_is_read_again(core, work: Path) -> None:
    code, body, _out, _err = invoke(work, core)
    assert code == 0, body
    assert "/weather" not in _targets(body)
    again, again_body, _out, _err = invoke(work, core, upstream=_openapi(SPEC))
    assert again == 0, again_body
    assert again_body["config"] == "redetected"
    assert _targets(again_body)["/weather"] == 10
    assert "/weather" in (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")


def test_6c_4_redetect_adds_new_routes_and_keeps_owner_prices(core, work: Path) -> None:
    code, body, _out, _err = invoke(work, core, upstream=_openapi(SPEC), prices=[("/weather", 15), ("/stats", "free")])
    assert code == 0, body
    kept, kept_body, _out, _err = invoke(work, core, upstream=_openapi(SPEC_MORE))
    assert kept == 0 and kept_body["config"] == "kept"
    assert "/forecast" not in _targets(kept_body)
    again, again_body, _out, _err = invoke(work, core, upstream=_openapi(SPEC_MORE), redetect=True)
    assert again == 0, again_body
    assert again_body["config"] == "redetected"
    targets = _targets(again_body)
    assert targets["/weather"] == 15 and targets["/forecast"] == 10
    document = yaml.safe_load((work / "satsgate-proxy.yaml").read_text(encoding="utf-8"))
    assert "/stats" in document["free_paths"]


def _payee_down(transport: RecordingSync, code: str = "payee_fetch_failed") -> None:
    original_async = transport.async_transport.handle_async_request
    original_sync = transport.handle_request

    def _down(request: httpx.Request) -> bool:
        return str(request.url.path).endswith("/v1/paywall/challenge")

    async def crafted(request: httpx.Request) -> httpx.Response:
        if _down(request):
            return httpx.Response(502, json={"ok": False, "error": code})
        return await original_async(request)

    def crafted_sync(request: httpx.Request) -> httpx.Response:
        if _down(request):
            return httpx.Response(502, json={"ok": False, "error": code})
        return original_sync(request)

    transport.async_transport.handle_async_request = crafted
    transport.handle_request = crafted_sync  # type: ignore[method-assign]


@pytest.mark.parametrize(("code", "words"), [("payee_fetch_failed", "did not respond"), ("payee_destination_rejected", "rejected the request")])
def test_6c_5_a_failing_address_provider_names_the_cause_and_the_fix(core, work: Path, code: str, words: str) -> None:
    _payee_down(core, code)
    failed, body, _out, _err = invoke(work, core, upstream=_openapi(SPEC), lightning_address="merchant@pay.example")
    assert failed == 1, body
    message = body["error"]["message"]
    assert words in message and "merchant@pay.example" in message
    assert "satsgate init --lightning-address NEW --replace-lightning-address" in message
    assert "Run satsgate status to check the account" not in message
    assert body["catalog"] and _targets(body)["/weather"] == 10
    assert body["detection"] is not None
    assert body["next_steps"] == [message]


def test_6c_6_proxy_log_and_self_check_name_the_fix() -> None:
    from satsgate_proxy.__main__ import self_check
    from satsgate_proxy.core_client import fix_command, seller_fix

    assert "Lightning Address provider did not respond" in seller_fix("payee_fetch_failed")
    assert "--replace-lightning-address" not in seller_fix("payee_fetch_failed")
    assert "--replace-lightning-address" in fix_command("payee_fetch_failed")
    assert "--replace-lightning-address" in fix_command("payee_destination_rejected")
    assert "status --accept-terms" not in seller_fix("terms_not_accepted")
    assert "status --accept-terms" in fix_command("terms_not_accepted")
    assert seller_fix("rate_limited") == ""
    route = SimpleNamespace(mcp=None, price_sats=10, resource="weather", name="weather")
    settings = SimpleNamespace(routes=[route], mode="paywall", api_key="sgr_test_only", core_base_url="http://core.test")
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(502, json={"ok": False, "error": "payee_fetch_failed"})

    line = self_check(settings, httpx.MockTransport(handler))
    assert seen == ["/v1/paywall/challenge"]
    assert line == (
        "self-check failed: buyers get a 502 because the Lightning Address provider did not respond. "
        "Check the address with its provider, or change it. "
        'error=payee_fetch_failed fix="satsgate init --lightning-address NEW --replace-lightning-address"'
    )
    assert line.count("payee_fetch_failed") == 1
    assert line.count("satsgate init --lightning-address NEW --replace-lightning-address") == 1
    ok = self_check(settings, httpx.MockTransport(lambda _r: httpx.Response(200, json={"ok": True})))
    assert ok == "self-check ok: Satsgate answered route weather with an unpaid 402. Nothing was paid."
    free = SimpleNamespace(routes=[SimpleNamespace(mcp=None, price_sats=0, resource="x", name="x")], mode="paywall", api_key="k", core_base_url="http://core.test")
    assert self_check(free).startswith("self-check skipped")


def test_6c_7_docker_reaches_the_app_on_the_host(core, work: Path) -> None:
    code, body, _out, _err = invoke(work, core, docker=True)
    assert code == 0, body
    assert body["start_command"] == "docker compose -f docker-compose.satsgate.yml up"
    assert body["next_steps"][0] == "Start the proxy: docker compose -f docker-compose.satsgate.yml up"
    compose = (work / "docker-compose.satsgate.yml").read_text(encoding="utf-8")
    service = next(iter(yaml.safe_load(compose)["services"].values()))
    assert service["extra_hosts"] == ["host.docker.internal:host-gateway"]
    script = "\n".join(service["entrypoint"])
    assert "host.docker.internal" in script
    rewrite = next(line for line in script.splitlines() if "host.docker.internal" in line)
    import subprocess

    sample = work / "sample.yaml"
    sample.write_text('upstream:\n  base_url: http://127.0.0.1:8000\nother:\n  base_url: "http://localhost:9000/x"\nkeep: http://api.example:80\n')
    subprocess.run(["sh", "-c", rewrite.replace("/tmp/proxy.yaml", str(sample))], check=True)
    text = sample.read_text()
    assert "base_url: http://host.docker.internal:8000" in text
    assert 'base_url: "http://host.docker.internal:9000/x"' in text
    assert "keep: http://api.example:80" in text


def test_6c_8_action_required_lists_what_only_the_owner_can_finish(tmp_path: Path) -> None:
    terms_core = Core(tmp_path / "core", terms_env={"SATSGATE_TERMS_VERSION": V, "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01"})
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, _out, _err = invoke(work, terms_core.transport, path="/paid/**", usdc="test")
    finally:
        terms_core.close()
    assert code == 0, body
    assert body["status"] == "terms_required"
    reasons = [item["reason"] for item in body["action_required"]]
    assert reasons[:2] == ["terms_not_accepted", "usdc_pending"]
    terms = body["action_required"][0]
    assert terms["command"].startswith("satsgate init --json") and terms["command"].endswith("--accept-terms")
    usdc = body["action_required"][1]
    assert ".satsgate/connect-link.txt" in usdc["detail"] and "--usdc=test" in usdc["command"]
    assert body["usdc"]["expires_at_iso"].endswith("Z") and "T" in body["usdc"]["expires_at_iso"]


def test_6c_9_lightning_address_is_trimmed_and_spaces_are_refused(core, work: Path) -> None:
    from satsgate.init import looks_like_lightning_address, normalize_address

    assert normalize_address("  lightning:merchant@pay.example ") == "merchant@pay.example"
    assert not looks_like_lightning_address("merchant@pay exa.com")
    assert not looks_like_lightning_address("a@b@pay.example")
    code, body, _out, _err = invoke(work, core, lightning_address="me@exa mple.com")
    assert code == 2 and body["error"]["code"] == "invalid_lightning_address"
    assert posts(core, "/v1/accounts") == []


def test_6c_10_group_readable_env_gets_a_fix_step(core, work: Path) -> None:
    code, body, _out, _err = invoke(work, core, path="/paid/**")
    assert code == 0, body
    os.chmod(work / ".env", 0o640)
    again, again_body, _out, _err = invoke(work, core)
    assert again == 0, again_body
    assert "env_is_group_readable" in again_body["warnings"]
    # Once, in action_required (a person reads it as "Action needed: ... Then run: chmod 600 .env"), not twice.
    assert not any(step.endswith("chmod 600 .env") for step in again_body["next_steps"])
    assert {"reason": "env_is_group_readable", "command": "chmod 600 .env"}.items() <= next(
        item for item in again_body["action_required"] if item["reason"] == "env_is_group_readable"
    ).items()


def test_6c_11_a_refused_env_key_stops_before_any_account_and_replace_fixes_it(core, work: Path) -> None:
    (work / ".env").write_text("SATSGATE_API_KEY=sgr_not_a_real_key_for_tests\n", encoding="utf-8")
    os.chmod(work / ".env", 0o600)
    code, body, _out, _err = invoke(work, core, path="/paid/**")
    assert code == 3 and body["error"]["code"] == "env_conflict"
    assert "satsgate init --replace-api-key" in body["error"]["message"]
    assert posts(core, "/v1/accounts") == []
    fixed, fixed_body, _out, _err = invoke(work, core, path="/paid/**", replace_api_key=True)
    assert fixed == 0, fixed_body
    assert "sgr_not_a_real_key_for_tests" not in (work / ".env").read_text(encoding="utf-8")


def test_6c_12_status_lud21_is_a_warning_and_ends_with_a_summary_line(tmp_path: Path) -> None:
    from satsgate.status import _human_lines
    from try_harness import Health, status

    status_core = Core(tmp_path / "core")
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, _body, _out, _err = invoke(work, status_core.transport, path="/paid/**")
        assert code == 0
        code, body, _out, _err = status(work, status_core, health=Health(True))
    finally:
        status_core.close()
    assert code == 0 and body["status"] == "ok" and "lud21_not_supported" in body["warnings"]
    lines = _human_lines(body)
    assert lines[0].startswith("Account ") and "(fingerprint " in lines[0]
    assert lines[-1] == "Status: OK. Warnings: lud21_not_supported."


def test_6c_13_sdk_accept_terms_and_errors_carry_the_detail() -> None:
    from satsgate_sdk import SatsgateClient, SatsgateError

    seen: list[tuple[str, str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, body))
        if request.url.path == "/v1/client" and request.method == "GET":
            return httpx.Response(200, json={"ok": True, "terms_version": V, "terms_accepted": False, "terms_can_charge": False, "terms_url": "https://satsgate.org/terms"})
        if request.url.path == "/v1/client/terms":
            return httpx.Response(200, json={"ok": True, "terms_version": V, "terms_accepted": True})
        if request.url.path == "/v1/paywall/challenge":
            if body["amount_sats"] == 0:
                return httpx.Response(422, json={"detail": [{"loc": ["body", "amount_sats"], "msg": "Input should be greater than 0"}]})
            return httpx.Response(403, json={"ok": False, "error": "terms_not_accepted", "detail": "Run satsgate status --accept-terms."})
        return httpx.Response(404, json={"ok": False, "error": "not_found"})

    client = SatsgateClient(base_url="http://core.test", api_key="sg_test_only", transport=httpx.MockTransport(handler))
    assert client.terms()["terms_version"] == V
    assert client.accept_terms()["terms_accepted"] is True
    assert ("POST", "/v1/client/terms", {"accept_terms": V}) in seen
    with pytest.raises(SatsgateError) as terms:
        client.paywall_challenge(resource="r", amount_sats=10)
    assert "terms_not_accepted: Run satsgate status --accept-terms." in str(terms.value)
    assert "accept_terms()" in str(terms.value)
    with pytest.raises(SatsgateError) as invalid:
        client.paywall_challenge(resource="r", amount_sats=0)
    assert "amount_sats: Input should be greater than 0" in str(invalid.value)


def test_6c_14_buyer_502_is_generic_everywhere(caplog: pytest.LogCaptureFixture) -> None:
    from satsgate_proxy.app import SELLER_SETUP_DETAIL, _json

    response = _json(502, "paywall_unavailable")
    data = json.loads(response.body)
    assert data == {"ok": False, "error": "paywall_unavailable", "detail": SELLER_SETUP_DETAIL}
    assert "@" not in SELLER_SETUP_DETAIL and "address" not in SELLER_SETUP_DETAIL.lower()
    assert logging.getLogger("satsgate_proxy") is not None


def test_6c_15_price_summary_counts_free_routes_the_owner_chose(core, work: Path) -> None:
    code, body, _out, _err = invoke(work, core, upstream=_openapi(SPEC), prices=[("/stats", "free")])
    assert code == 0, body
    line = next(step for step in body["next_steps"] if step.startswith("Prices:"))
    assert line.startswith("Prices: 2 routes listed (1 paid, 1 free), every other path 10 sats.")
    assert "Free by your choice: /stats." in line and "Always free: /health" in line
