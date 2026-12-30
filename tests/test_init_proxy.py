"""Proxy config, unpaid 402, snippets, and the connect link (T-C.3, T-C.4, T-C.5.9)."""

from __future__ import annotations

import base64
import importlib.util
import json
import logging
import os
import sqlite3
import stat
from pathlib import Path

import httpx
import pytest
import yaml
from eth_account import Account
from fastapi.testclient import TestClient
from starlette.testclient import TestClient as ProxyClient

from satsgate.init import START_COMMAND, x402_offer_problem
from satsgate_proxy.app import build_app
from satsgate_proxy.config import load_settings
from satsgate_sdk import SatsgateClient
from test_x402 import _load_app, _verify_payee

from init_harness import RecordingSync, Scripted, invoke, posts

ROOT = Path(__file__).resolve().parents[1]
_SNIPPETS = ("fastapi_verify.py", "express_verify.js", "nginx_verify.js", "nginx.conf", "Caddyfile")


@pytest.fixture(autouse=True)
def _restore_free_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")


def _core(tmp_path: Path, **env: str):
    env.setdefault("SATSGATE_FREE_QUOTA", "500")
    module = _load_app(tmp_path, **env)
    http = TestClient(module.app)
    http.__enter__()
    return module, http, RecordingSync(http)


def _close(http: TestClient) -> None:
    http.__exit__(None, None, None)


def _debits() -> tuple:
    with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(delta_credits), 0) FROM ledger WHERE reason = 'paywall_verify'"
        ).fetchone()
    return (int(row[0]), int(row[1]))


def _compose_service(text: str) -> dict:
    loaded = yaml.safe_load(text)
    return loaded["services"]["satsgate-proxy"]


def _assert_compose_service(text: str, source: str) -> None:
    """A short volume line, or a host port on every interface, fails here."""
    service = _compose_service(text)
    assert service["volumes"] == [
        {
            "type": "bind",
            "source": source,
            "target": "/etc/satsgate/proxy.yaml",
            "read_only": True,
        }
    ]
    assert "build" not in service
    assert service["image"] == "ghcr.io/mike-io-hash/satsgate-proxy:0.22.3"
    assert service["ports"] == ["127.0.0.1:8080:8080"]
    assert service["read_only"] is True
    assert service["user"] == "65532:65532"
    assert service["restart"] == "unless-stopped"


def _env_value(work: Path, name: str) -> str:
    for line in (work / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith(name + "="):
            return line.split("=", 1)[1]
    raise AssertionError(name)


def _account_key(work: Path) -> str:
    del work
    from account_home import account_key

    return account_key()


def test_t_c_3_1_yaml_loads_and_has_no_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """--path keeps the single-route config of satsgate 0.4 byte for byte."""
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, _out, _err = invoke(work, transport, path="/paid/**")
    finally:
        _close(http)
    assert code == 0, body
    text = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    secret = _env_value(work, "SATSGATE_ORIGIN_SECRET")
    api_key = _env_value(work, "SATSGATE_API_KEY")
    assert secret not in text
    assert api_key not in text
    assert _account_key(work) not in text
    monkeypatch.setenv("SATSGATE_API_KEY", api_key)
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", secret)
    settings = load_settings(work / "satsgate-proxy.yaml")
    assert len(settings.routes) == 1
    route = settings.routes[0]
    assert route.price_sats == 10
    assert route.access.kind == "per_request"
    assert route.resource == "route:first"
    assert route.x402 is False


def test_t_c_3_2_test_402_does_not_debit(tmp_path: Path) -> None:
    """A verify or a mock payment during init would add a paywall_verify row or a pay request."""
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    before = _debits()
    try:
        code, body, _out, _err = invoke(work, transport)
        key = _account_key(work)
        balance = http.get("/v1/balance", headers={"X-Api-Key": key}).json()
    finally:
        _close(http)
    assert code == 0, body
    assert body["test_402"] == {"ok": True, "rail_lightning": True, "rail_x402": False, "debited": False}
    assert balance["balance_msat"] == 0
    assert balance["free_unlocks_remaining"] == 500
    assert _debits() == before == (0, 0)
    paths = [item.url.path for item in transport.requests]
    paths += [item.url.path for item in transport.async_transport.core_requests]
    assert not any(path.startswith("/dev/mock/pay") for path in paths)
    assert not any(path.endswith("/verify") or path.endswith("/settle") for path in paths)


def test_t_c_3_3_paid_retry_reaches_the_origin_and_the_signature_checks(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, _out, _err = invoke(work, transport)
        assert code == 0, body
        secret = _env_value(work, "SATSGATE_ORIGIN_SECRET")
        os.environ["SATSGATE_API_KEY"] = _env_value(work, "SATSGATE_API_KEY")
        os.environ["SATSGATE_ORIGIN_SECRET"] = secret
        seen: list[httpx.Request] = []

        def origin(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, content=b"unlocked")

        transport.async_transport.origin = origin
        settings = load_settings(work / "satsgate-proxy.yaml")
        with ProxyClient(build_app(settings, transport=transport.async_transport)) as proxy:
            challenge = proxy.get("/paid/check")
            assert challenge.status_code == 402, challenge.text
            payload = challenge.json()
            preimage = http.get(f"/dev/mock/pay/{payload['payment_hash']}").json()["preimage"]
            served = proxy.get(
                "/paid/check",
                headers={"Authorization": f"L402 {payload['macaroon']}:{preimage}"},
            )
        assert served.status_code == 200, served.text
        assert served.content == b"unlocked"
        assert len(seen) == 1
        header = seen[0].headers["x-satsgate-signature"]
        payment_hash = seen[0].headers["x-satsgate-payment-hash"]
        spec = importlib.util.spec_from_file_location(
            "fastapi_verify_under_test",
            ROOT / "proxy" / "snippets" / "fastapi_verify.py",
        )
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        assert module.verify_origin_signature(
            secret=secret,
            header=header,
            method=seen[0].method,
            target=seen[0].url.path,
            payment_hash=payment_hash,
            now=int(__import__("time").time()),
        )
    finally:
        os.environ.pop("SATSGATE_API_KEY", None)
        os.environ.pop("SATSGATE_ORIGIN_SECRET", None)
        _close(http)


def test_t_c_3_4_unreachable_origin_still_returns_402(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    called: list[str] = []

    def origin(request: httpx.Request) -> httpx.Response:
        called.append(str(request.url))
        raise httpx.ConnectError("origin down")

    transport.async_transport.origin = origin
    try:
        code, body, _out, _err = invoke(work, transport)
    finally:
        _close(http)
    assert code == 0, body
    assert body["test_402"]["ok"] is True
    assert called == []
    assert transport.async_transport.origin_requests == []


def test_t_c_3_5_core_failure_is_explained_by_one_diagnostic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module, http, transport = _core(tmp_path)
    module.config.WALLET_MODE = "lnaddr"
    work = tmp_path / "work"
    work.mkdir()

    def _skip_payee(self: SatsgateClient, address: str) -> dict:
        return {"ok": True, "payee_lightning_address": address}

    monkeypatch.setattr(SatsgateClient, "set_payee", _skip_payee)
    try:
        code, body, _out, _err = invoke(work, transport)
    finally:
        _close(http)
    assert code == 1
    assert body["error"]["step"] == "test_402"
    assert body["error"]["code"] == "client_payee_not_set"
    diagnostic = [
        item
        for item in transport.requests
        if item.method == "POST" and item.url.path == "/v1/paywall/challenge"
    ]
    assert len(diagnostic) == 1


def test_t_c_3_6_x402_turns_on_only_after_the_evm_payee_is_verified(tmp_path: Path) -> None:
    """Enabling x402 just because the payee is verified fails the second run."""
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, _out, _err = invoke(work, transport)
        text = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
        assert code == 0, body
        assert "x402" not in text
        assert "public_base" not in text
        _verify_payee(http, _account_key(work), Account.create())
        again, again_body, _out2, _err2 = invoke(work, transport)
        still = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
        chosen, chosen_body, _out3, _err3 = invoke(work, transport, want_usdc=True)
        updated = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    finally:
        _close(http)
    assert again == 0, again_body
    assert still == text
    assert again_body["usdc"]["enabled"] is False
    assert again_body["test_402"]["rail_x402"] is False
    assert chosen == 0, chosen_body
    assert "x402: true" in updated
    assert "x402_mode: test" in updated
    assert "public_base" in updated
    assert chosen_body["test_402"]["rail_x402"] is True
    assert chosen_body["test_402"]["debited"] is False
    assert chosen_body["usdc"]["enabled"] is True


def test_n1_rerun_without_want_usdc_keeps_the_x402_config(tmp_path: Path) -> None:
    """Treating the owned USDC config as a foreign file fails this test."""
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, _out, _err = invoke(work, transport, path="/paid/**")
        assert code == 0, body
        _verify_payee(http, _account_key(work), Account.create())
        turned, turned_body, _out2, _err2 = invoke(work, transport, path="/paid/**", want_usdc=True)
        kept_text = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
        again, again_body, _out3, _err3 = invoke(work, transport, path="/paid/**")
        still = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    finally:
        _close(http)
    assert turned == 0, turned_body
    assert "x402: true" in kept_text
    assert again == 0, again_body
    assert still == kept_text
    assert again_body["files"]["satsgate-proxy.yaml"] == "unchanged"
    assert again_body["usdc"]["enabled"] is True
    assert again_body.get("error") is None
    statement = [step for step in again_body["next_steps"] if "stays on" in step]
    assert statement == [
        "USDC test mode stays on in the existing config. This run does not turn it off. "
        "To turn it off, delete the YAML and run init again with --usdc=off. It is regenerated and the keys are reused. "
        "Manual edits to the YAML are lost. To keep them, remove the route's `x402` and `x402_mode` "
        "lines and restart the proxy instead."
    ]


def test_i4_the_usdc_off_instruction_works_when_followed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The next step says to delete the YAML and run init again. Doing that turns test mode off."""
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, _out, _err = invoke(work, transport, path="/paid/**")
        assert code == 0, body
        _verify_payee(http, _account_key(work), Account.create())
        turned, turned_body, _out2, _err2 = invoke(work, transport, path="/paid/**", want_usdc=True)
        assert turned == 0, turned_body
        kept, kept_body, _out3, _err3 = invoke(work, transport, path="/paid/**")
        assert kept == 0, kept_body
        instruction = next(step for step in kept_body["next_steps"] if "turn it off" in step)
        assert "delete the YAML and run init again" in instruction
        assert "x402: false" not in instruction
        env_before = (work / ".env").read_text(encoding="utf-8")
        # Follow the instruction literally.
        (work / "satsgate-proxy.yaml").unlink()
        again, again_body, _out4, _err4 = invoke(work, transport, path="/paid/**", usdc="off")
    finally:
        _close(http)
    assert again == 0, again_body
    assert (work / ".env").read_text(encoding="utf-8") == env_before
    for line in env_before.splitlines():
        key, value = line.split("=", 1)
        monkeypatch.setenv(key, value)
    settings = load_settings(work / "satsgate-proxy.yaml")
    assert settings.routes
    assert all(not route.x402 for route in settings.routes)
    assert "x402" not in (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")


def test_n6_removing_the_x402_lines_loads_without_running_init(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The warning says to delete the two x402 lines and restart. That loads with USDC off."""
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, _out, _err = invoke(work, transport, path="/paid/**")
        assert code == 0, body
        _verify_payee(http, _account_key(work), Account.create())
        turned, turned_body, _out2, _err2 = invoke(work, transport, path="/paid/**", want_usdc=True)
        assert turned == 0, turned_body
        kept, kept_body, _out3, _err3 = invoke(work, transport, path="/paid/**")
        assert kept == 0, kept_body
        instruction = next(step for step in kept_body["next_steps"] if "turn it off" in step)
        assert "Manual edits to the YAML are lost." in instruction
        assert "remove the route's `x402` and `x402_mode` lines" in instruction
        path = work / "satsgate-proxy.yaml"
        kept_lines = [line for line in path.read_text(encoding="utf-8").splitlines() if "x402" not in line]
        path.write_text("\n".join(kept_lines) + "\n", encoding="utf-8")
        env_text = (work / ".env").read_text(encoding="utf-8")
    finally:
        _close(http)
    for line in env_text.splitlines():
        key, value = line.split("=", 1)
        monkeypatch.setenv(key, value)
    settings = load_settings(path)
    assert settings.routes
    assert all(not route.x402 and not route.x402_mode for route in settings.routes)


def test_t_c_3_7_start_command_and_docker_compose_keep_secrets_out(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, out, _err = invoke(work, transport, docker=True)
    finally:
        _close(http)
    assert code == 0, body
    assert body["start_command"] == "docker compose -f docker-compose.satsgate.yml up"
    assert body["next_steps"][0] == "Start the proxy: docker compose -f docker-compose.satsgate.yml up"
    assert START_COMMAND not in out
    compose = (work / "docker-compose.satsgate.yml").read_text(encoding="utf-8")
    assert "env_file: .env" in compose
    assert "satsgate-proxy:0.22.3" in compose
    assert "ghcr.io/mike-io-hash/satsgate-proxy:0.22.3" in compose
    assert "dockerfile:" not in compose
    assert "Until that image is published" not in compose
    assert "Do not publish from this repo" not in compose
    assert "proxy/Dockerfile" in compose
    assert "host: 0.0.0.0" in compose
    _assert_compose_service(compose, "./satsgate-proxy.yaml")
    assert _env_value(work, "SATSGATE_API_KEY") not in compose
    assert _env_value(work, "SATSGATE_ORIGIN_SECRET") not in compose
    assert "docker compose -f docker-compose.satsgate.yml up" in body["next_steps"][0]
    assert "From a checkout, until the packages are published" not in "\n".join(body["next_steps"])
    assert not (work / "Dockerfile.satsgate-proxy").exists()
    written = (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    assert "host: 127.0.0.1" in written
    assert "host: 0.0.0.0" not in written


def test_m5_probe_does_not_import_starlette_testclient(tmp_path: Path) -> None:
    """Importing starlette.testclient in init fails this test, even when httpx2 hides the warning."""
    source = (ROOT / "cli" / "src" / "satsgate" / "init.py").read_text(encoding="utf-8")
    assert "starlette.testclient" not in source
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, _out, err = invoke(work, transport)
    finally:
        _close(http)
    assert code == 0, body
    assert "starlette.testclient" not in err
    assert "httpx2" not in err


def test_m4_missing_usdc_offer_is_not_the_wrong_network() -> None:
    """Calling a missing offer 'not on Base Sepolia' fails this test."""
    code, message = x402_offer_problem("")
    assert code == "x402_offer_missing"
    assert "no USDC offer" in message
    assert "Base Sepolia" not in message
    wrong = base64.b64encode(json.dumps({"accepts": [{"network": "eip155:1"}]}).encode()).decode()
    code, message = x402_offer_problem(wrong)
    assert code == "x402_network"
    assert "Base Sepolia" in message
    good = base64.b64encode(json.dumps({"accepts": [{"network": "eip155:84532"}]}).encode()).decode()
    assert x402_offer_problem(good) is None


def test_m3_start_command_uses_yaml_out(tmp_path: Path) -> None:
    """A start command that still names satsgate-proxy.yaml fails this test."""
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, _out, _err = invoke(work, transport, yaml_out="alt.yaml")
    finally:
        _close(http)
    assert code == 0, body
    assert body["next_steps"][0].startswith("Start the proxy:")
    assert "alt.yaml" in body["next_steps"][0]
    assert "satsgate-proxy.yaml" not in body["next_steps"][0]
    assert "alt.yaml" in body["start_command"]
    assert "satsgate-proxy.yaml" not in body["start_command"]
    text = (work / "alt.yaml").read_text(encoding="utf-8")
    assert "# Start: " in text
    assert "alt.yaml" in text
    assert "satsgate-proxy.yaml" not in text
    assert "until the packages are published" not in "\n".join(body["next_steps"])


def test_i3_docker_mounts_the_yaml_out_path(tmp_path: Path) -> None:
    """A compose file with a build key, a public port, or the default mount name fails."""
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, _out, _err = invoke(work, transport, docker=True, yaml_out="alt.yaml")
    finally:
        _close(http)
    assert code == 0, body
    compose = (work / "docker-compose.satsgate.yml").read_text(encoding="utf-8")
    _assert_compose_service(compose, "./alt.yaml")
    assert "satsgate-proxy.yaml" not in compose
    assert "build:" not in compose
    assert "proxy/Dockerfile" in compose
    assert "host: 0.0.0.0" in compose
    assert "host.docker.internal" in compose
    written = (work / "alt.yaml").read_text(encoding="utf-8")
    assert "host: 127.0.0.1" in written
    assert "host: 0.0.0.0" not in written


def test_i3_docker_quotes_a_yaml_path_with_spaces(tmp_path: Path) -> None:
    """A volume entry that YAML cannot parse fails before the path is checked."""
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    name = "my route #1.yaml"
    try:
        code, body, _out, _err = invoke(work, transport, docker=True, yaml_out=name)
    finally:
        _close(http)
    assert code == 0, body
    compose = (work / "docker-compose.satsgate.yml").read_text(encoding="utf-8")
    _assert_compose_service(compose, "./my route #1.yaml")
    assert (work / name).is_file()


def test_t_c_3_8_packaged_snippets_match_the_proxy_sources() -> None:
    """Editing one packaged copy makes this comparison fail."""
    packaged = ROOT / "cli" / "src" / "satsgate" / "snippets"
    for name in _SNIPPETS:
        assert (packaged / name).read_bytes() == (ROOT / "proxy" / "snippets" / name).read_bytes()


def test_t_c_3_9_init_tests_do_not_call_the_public_hosts(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, _out, _err = invoke(work, transport)
    finally:
        _close(http)
    assert code == 0, body
    hosts = {item.url.host for item in transport.requests}
    hosts.update(item.url.host for item in transport.async_transport.core_requests)
    hosts.update(item.url.host for item in transport.async_transport.origin_requests)
    assert "api.satsgate.org" not in hosts
    assert "gate.satsgate.org" not in hosts
    forbidden = httpx.Request("GET", "https://api." + "satsgate.org/v1/client")
    with pytest.raises(AssertionError):
        transport.handle_request(forbidden)


def test_t_c_3_10_framework_snippets_are_copied_and_not_overwritten(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        for framework, filename, source in (
            ("fastapi", "satsgate_fastapi_verify.py", "fastapi_verify.py"),
            ("express", "satsgate_express_verify.js", "express_verify.js"),
            ("nginx", "satsgate_nginx_verify.js", "nginx_verify.js"),
        ):
            work = tmp_path / framework
            work.mkdir()
            code, body, _out, _err = invoke(work, transport, framework=framework, lightning_address="merchant@pay.example")
            assert code == 0, body
            written = (work / filename).read_bytes()
            assert written == (ROOT / "proxy" / "snippets" / source).read_bytes()
        blocked = tmp_path / "blocked"
        blocked.mkdir()
        target = blocked / "satsgate_fastapi_verify.py"
        target.write_text("keep this snippet\n", encoding="utf-8")
        opened = len(posts(transport, "/v1/accounts"))
        code, body, _out, _err = invoke(blocked, transport, framework="fastapi")
    finally:
        _close(http)
    assert code == 3
    assert body["status"] == "file_exists"
    assert target.read_text(encoding="utf-8") == "keep this snippet\n"
    assert len(posts(transport, "/v1/accounts")) == opened
    assert not (blocked / ".satsgate" / "account.env").exists()


def test_t_c_4_1_agent_connect_link_stays_out_of_json_and_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Putting the URL in the JSON object fails the search below."""
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    caplog.set_level(logging.DEBUG)
    try:
        code, body, out, err = invoke(work, transport, want_usdc=True)
    finally:
        _close(http)
    assert code == 0, body
    link = work / ".satsgate" / "connect-link.txt"
    url = link.read_text(encoding="utf-8").strip()
    assert url.startswith("https://")
    assert "#t=" in url
    assert stat.S_IMODE(link.stat().st_mode) == 0o600
    assert body["usdc"]["connect_link_file"].endswith("connect-link.txt")
    assert isinstance(body["usdc"]["expires_at"], int)
    assert any(
        "Open the link in .satsgate/connect-link.txt" in step and "--usdc=test" in step
        for step in body["next_steps"]
    )
    assert not any("To also accept USDC on Base" in step for step in body["next_steps"])
    blob = out + err + caplog.text + json.dumps(body)
    assert url not in blob


def test_t_c_4_2_human_tty_prints_the_link_once_and_both_save_the_file(tmp_path: Path, local_browser: bool) -> None:
    assert local_browser is True
    _module, http, transport = _core(tmp_path)
    tty_dir = tmp_path / "tty"
    pipe_dir = tmp_path / "pipe"
    tty_dir.mkdir()
    pipe_dir.mkdir()
    # kind, address, open-in-browser (tty only), Enter to stop waiting for the wallet, Enter on the price table, LUD-21 retry.
    tty_in = Scripted(["\n", "\n", "merchant@pay.example\n", "y\n", "n\n", "\n", "\n", "n\n"], tty=True)
    pipe_in = Scripted(["\n", "\n", "merchant@pay.example\n", "y\n", "\n", "\n", "n\n"], tty=True)
    try:
        tty_code, _tty_body, tty_out, tty_err = invoke(
            tty_dir,
            transport,
            stdin=tty_in,
            json_mode=False,
            lightning_address=None,
            want_usdc=True,
            framework=None,
            stdout_tty=True,
        )
        pipe_code, pipe_body, pipe_out, pipe_err = invoke(
            pipe_dir,
            transport,
            stdin=pipe_in,
            json_mode=False,
            lightning_address=None,
            want_usdc=True,
            framework=None,
            stdout_tty=False,
        )
    finally:
        _close(http)
    assert tty_code == 0, tty_out
    url = [line for line in tty_out.splitlines() if line.startswith("https://") and "#t=" in line]
    assert url == [url[0]]
    assert url[0] not in tty_err
    saved = tty_dir / ".satsgate" / "connect-link.txt"
    assert saved.read_text(encoding="utf-8").strip() == url[0]
    assert saved.stat().st_mode & 0o777 == 0o600
    assert "The link is also saved in" in tty_out
    assert pipe_code == 0, pipe_body
    stored = (pipe_dir / ".satsgate" / "connect-link.txt").read_text(encoding="utf-8").strip()
    assert stored.startswith("https://")
    assert stored not in pipe_out
    assert stored not in pipe_err


def test_t_c_5_9_next_steps_name_the_buyer_path_only_when_usdc_is_on(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        code, body, _out, _err = invoke(work, transport)
        assert code == 0, body
        _verify_payee(http, _account_key(work), Account.create())
        again, again_body, _out2, _err2 = invoke(work, transport)
        chosen, chosen_body, _out3, _err3 = invoke(work, transport, want_usdc=True)
    finally:
        _close(http)
    assert any("satsgate init --usdc" in step for step in body["next_steps"])
    assert not any("Base Sepolia" in step for step in body["next_steps"])
    assert again == 0, again_body
    assert any("satsgate init --usdc" in step for step in again_body["next_steps"])
    assert not any("Base Sepolia" in step for step in again_body["next_steps"])
    assert chosen == 0, chosen_body
    assert any("Base Sepolia" in step and "satsgate-mcp-pay" in step for step in chosen_body["next_steps"])
    assert not any("--want-usdc" in step for step in chosen_body["next_steps"])
