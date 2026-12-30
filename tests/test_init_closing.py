"""Human closing text of satsgate init, and the two additive route fields."""

from __future__ import annotations

import socket
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from init_harness import Scripted, invoke
from satsgate.terms import DECLARATION
from test_paso_e2 import ORIGIN, Origin
from try_harness import Core

LISTEN = (
    "The proxy listens on 127.0.0.1:8080. Put your public domain in front of it so buyers can reach it. Guide: "
    "https://github.com/Mike-io-hash/satsgate/blob/main/docs/deploy-anywhere.md"
)
LISTEN_DOCKER = (
    "The proxy listens on port 8080 on this machine. Put your public domain in front of it so buyers can reach it. Guide: "
    "https://github.com/Mike-io-hash/satsgate/blob/main/docs/deploy-anywhere.md"
)
OLD_USDC = "Also accept USDC on Base? You need to connect a wallet (about 2 minutes). [y/N] "
TERMS = (
    "By accepting, you declare that you are not in Cuba, Iran, North Korea, or the Crimea, Donetsk, or Luhansk "
    "regions of Ukraine, that you are not on a sanctions list, and that you are not collecting for anyone who is. "
    "You also agree not to get around the region block with a VPN, a proxy, or Tor."
)


def _core(tmp_path: Path, name: str = "core") -> Core:
    root = tmp_path / name
    root.mkdir()
    return Core(
        root,
        terms_env={
            "SATSGATE_REFERRALS": "1",
            "SATSGATE_TERMS_VERSION": "2026-12-10",
            "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01",
        },
    )


def _nonempty(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def test_terms_declaration_is_unchanged() -> None:
    assert DECLARATION == TERMS


def test_proxy_json_adds_only_the_listen_step_and_the_table_route_fields(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        table = tmp_path / "table"
        table.mkdir()
        code, body, _out, err = invoke(table, core.transport, accept_terms=True, kind="api", framework="none")
        assert code == 0, err
        assert body["status"] == "ready" and body["exit_code"] == 0
        assert body["next_steps"][1] == LISTEN
        assert body["next_steps"][0].startswith("Start the proxy:")
        assert body["route"]["scope"] == "default"
        assert body["route"]["prices_in"] == "catalog"
        assert body["route"]["path"] == "/**"
        assert isinstance(body["catalog"], list) and body["files"] and body["config"]

        single = tmp_path / "single"
        single.mkdir()
        code, body, _out, err = invoke(
            single, core.transport, accept_terms=True, kind="api", framework="none", path="/paid/**"
        )
        assert code == 0, err
        assert body["next_steps"][1] == LISTEN
        assert "scope" not in body["route"] and "prices_in" not in body["route"]
        assert body["files"] and body["exit_code"] == 0

        mcp = tmp_path / "mcp"
        mcp.mkdir()
        code, body, _out, err = invoke(mcp, core.transport, accept_terms=True, kind="mcp", framework="none")
        assert code == 0, err
        assert body["next_steps"][1] == LISTEN
        assert body["route"]["kind"] == "mcp"
        assert "scope" not in body["route"]

        docker = tmp_path / "docker"
        docker.mkdir()
        code, body, _out, err = invoke(
            docker, core.transport, accept_terms=True, kind="api", framework="none", path="/paid/**", docker=True
        )
        assert code == 0, err
        assert body["next_steps"][1] == LISTEN_DOCKER
    finally:
        core.close()


def test_proxy_human_closing_is_grouped_and_ends_with_ready(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        work = tmp_path / "shop"
        work.mkdir()
        code, _body, out, err = invoke(
            work,
            core.transport,
            accept_terms=True,
            kind="api",
            framework="none",
            mode="proxy",
            json_mode=False,
            stdout_tty=True,
            stdin=Scripted(["n\n", "\n", "n\n"], tty=True),
        )
        assert code == 0, out + err
        assert out.count("Wrote:") == 1
        assert out.index("Wrote:") < out.index("Account ")
        assert out.index("Wrote:") < out.index("To start charging:")
        charging = out.split("To start charging:", 1)[1].split("Optional:", 1)[0]
        assert "Start the proxy:" not in charging
        assert charging.count("uvx satsgate-proxy --config satsgate-proxy.yaml") + charging.count("satsgate_proxy --config") + charging.count("docker compose") >= 1
        assert LISTEN in out
        assert "Behind Caddy:" in out.split("Optional:", 1)[1]
        assert OLD_USDC not in out + err
        assert "turn it on or off with u" in err
        assert "USDC: buyers can also pay in USDC on Base, straight to your own wallet. Lightning works without it." in out
        assert _nonempty(out)[-1] == "Ready."
        assert out.index("Share Satsgate:") < out.index("Ready.")
    finally:
        core.close()


def test_protect_and_sdk_human_referral_comes_before_the_closing(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        runs = (
            ("protect", "api", [("/weather", 15)], "Prices are in"),
            ("protect", "mcp", [("deep_search", 25)], "Prices are in"),
            ("sdk", "api", [("/weather", 15)], "Prices are in"),
        )
        for mode, kind, prices, marker in runs:
            work = tmp_path / f"{mode}-{kind}"
            work.mkdir()
            code, body, out, err = invoke(
                work,
                core.transport,
                accept_terms=True,
                mode=mode,
                kind=kind,
                usdc="off",
                prices=prices,
                json_mode=True,
            )
            assert code == 0, out + err
            assert body["files"] and body["exit_code"] == 0
            assert "scope" not in (body.get("route") or {})
            assert not any("listens on" in step for step in body["next_steps"])
            human = tmp_path / f"person-{mode}-{kind}"
            human.mkdir()
            code, _body, out, err = invoke(
                human,
                core.transport,
                accept_terms=True,
                mode=mode,
                kind=kind,
                usdc="off",
                prices=prices,
                json_mode=False,
                stdout_tty=True,
                stdin=Scripted(["\n", "n\n"], tty=True),
            )
            assert code == 0, out + err
            assert out.count("Wrote:") == 1
            assert out.index("Wrote:") < out.index("Account ")
            assert out.index("Share Satsgate:") < out.index(marker)
            assert _nonempty(out)[-1] == "Ready."
            assert marker in out
    finally:
        core.close()


@pytest.fixture
def gate_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    core = Core(
        tmp_path / "core",
        terms_env={
            "SATSGATE_TERMS_VERSION": "2026-12-10",
            "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01",
            "SATSGATE_SITES_AUTO_APPROVE": "1",
            "SATSGATE_REFERRALS": "1",
        },
    )
    monkeypatch.setattr(
        core.module.ssrf.socket,
        "getaddrinfo",
        lambda host, port, family=0, socktype=0, proto=0, flags=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port))
        ],
    )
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


def test_gate_json_and_human_closing(gate_world) -> None:
    core, origin, work = gate_world
    code, body, out, err = invoke(
        work, core.transport, upstream=origin, mode="gate", public_url=ORIGIN, accept_terms=True
    )
    assert code == 0, out + err
    assert body["route"] is None
    assert body["exit_code"] == 0
    assert not any(isinstance(step, str) and "listens on" in step for step in body["next_steps"])
    assert "Ready." not in "\n".join(body["next_steps"])

    person = work.parent / "person-gate"
    person.mkdir()
    code, _body, out, err = invoke(
        person,
        core.transport,
        upstream=origin,
        mode="gate",
        public_url="https://person-gate.example.com",
        accept_terms=True,
        json_mode=False,
        stdout_tty=True,
        stdin=Scripted(["\n", "\n", "n\n"], tty=True),
    )
    assert code == 0, out + err
    assert any(line.startswith("Ready. Site ") for line in _nonempty(out))
    assert out.count("Wrote:") == 1
    assert out.index("Share Satsgate:") < out.index("Site ")
    assert _nonempty(out)[-1].startswith("Deploy it with two things:") or _nonempty(out)[-1].startswith("Live:") or _nonempty(out)[-1].startswith("Not live yet")
