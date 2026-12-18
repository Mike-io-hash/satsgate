"""server.platform: the buyer address behind Fly.io's proxy (Fly-Client-IP), and nothing else changes."""

from __future__ import annotations

import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from satsgate_proxy import client_ip
from satsgate_proxy.config import ConfigError, load_settings

FLY_PEER = "172.19.4.9"  # inside 172.16.0.0/12, where Fly's proxy reaches the machine
OTHER_PEER = "198.51.100.40"
BUYER = "203.0.113.20"
BUYER6 = "2001:db8::20"
SPOOF = "192.0.2.99"


def _settings(tmp_path, monkeypatch, *, server_extra: str = "", fly: bool = True):
    from test_satsgate_proxy import KEY, SECRET, YAML, _write

    monkeypatch.setenv("SATSGATE_API_KEY", KEY)
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", SECRET)
    if fly:
        monkeypatch.setenv("FLY_APP_NAME", "my-api-satsgate-3fa9c1")
    else:
        monkeypatch.delenv("FLY_APP_NAME", raising=False)
    text = YAML.replace("  pending_retry_after_seconds: 2\n", "  pending_retry_after_seconds: 2\n" + server_extra)
    return load_settings(_write(tmp_path, text))


def _seen_buyer(tmp_path, monkeypatch, *, peer: str, headers: dict[str, str], server_extra: str = "", fly: bool = True):
    from satsgate_proxy.app import build_app

    seen: list[str | None] = []

    def core(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("x-satsgate-buyer-ip"))
        return httpx.Response(451, json={"ok": False, "error": "buyer_region_unavailable", "detail": "x"})

    settings = _settings(tmp_path, monkeypatch, server_extra=server_extra, fly=fly)
    with TestClient(build_app(settings, transport=httpx.MockTransport(core)), client=(peer, 50000)) as http:
        response = http.get("/blog/one", headers=headers)
    assert response.status_code == 451, response.text
    assert response.json()["error"] == "region_unavailable"
    assert seen, "the core was not called"
    return seen[0]


# --- the rule, as a pure function ---------------------------------------------


def test_fly_client_ip_only_from_fly_proxy_and_only_a_valid_ip():
    assert client_ip.fly_client_ip(peer=FLY_PEER, header=BUYER) == BUYER
    assert client_ip.fly_client_ip(peer=FLY_PEER, header=" 2001:DB8:0::20 ") == BUYER6
    assert client_ip.fly_client_ip(peer="::ffff:" + FLY_PEER, header=BUYER) == BUYER
    assert client_ip.fly_client_ip(peer=FLY_PEER, header="::ffff:" + BUYER) == BUYER
    for peer in (OTHER_PEER, "10.0.0.5", "172.32.0.1", "fdaa:0:1::2", "unknown", "", None):
        assert client_ip.fly_client_ip(peer=peer, header=BUYER) is None, peer
    for header in (None, "", "not-an-ip", f"{BUYER}, {SPOOF}", f"{BUYER}:443", "x" * 80):
        assert client_ip.fly_client_ip(peer=FLY_PEER, header=header) is None, header


def test_source_explicit_trusted_proxies_wins_then_fly_then_peer():
    fly = {"FLY_APP_NAME": "my-api"}
    assert client_ip.client_ip_source("auto", "10.0.0.1", fly) == "trusted_proxies"
    assert client_ip.client_ip_source("auto", "", fly) == "fly"
    assert client_ip.client_ip_source("off", "", fly) == "peer"
    assert client_ip.client_ip_source("auto", "", {}) == "peer"
    assert client_ip.client_ip_source("auto", "", {"FLY_APP_NAME": "  "}) == "peer"


def test_the_start_lines_are_fixed():
    assert client_ip.CLIENT_IP_LINES == {
        "fly": "client ip: fly (Fly-Client-IP from the Fly proxy)",
        "trusted_proxies": "client ip: trusted_proxies (X-Forwarded-For from the listed proxies)",
        "peer": "client ip: peer",
    }


# --- config -----------------------------------------------------------------


def test_platform_defaults_to_auto_and_only_takes_auto_or_off(tmp_path, monkeypatch):
    settings = _settings(tmp_path, monkeypatch)
    assert (settings.platform, settings.client_ip_source) == ("auto", "fly")
    off = _settings(tmp_path, monkeypatch, server_extra='  platform: "off"\n')
    assert (off.platform, off.client_ip_source) == ("off", "peer")
    away = _settings(tmp_path, monkeypatch, fly=False)
    assert (away.platform, away.client_ip_source) == ("auto", "peer")
    with pytest.raises(ConfigError, match="server.platform must be auto or off"):
        _settings(tmp_path, monkeypatch, server_extra="  platform: fly\n")


def test_a_bare_yaml_off_means_off(tmp_path, monkeypatch):
    # YAML 1.1 reads a bare off as false; a seller who types `platform: off` gets "off".
    settings = _settings(tmp_path, monkeypatch, server_extra="  platform: off\n")
    assert (settings.platform, settings.client_ip_source) == ("off", "peer")
    with pytest.raises(ConfigError, match="server.platform must be auto or off"):
        _settings(tmp_path, monkeypatch, server_extra="  platform: on\n")


# --- the proxy, end to end ----------------------------------------------------


def test_on_fly_the_core_gets_fly_client_ip_never_x_forwarded_for(tmp_path, monkeypatch):
    headers = {"Fly-Client-IP": BUYER, "X-Forwarded-For": f"{SPOOF}, {BUYER}, 198.51.100.1"}
    assert _seen_buyer(tmp_path, monkeypatch, peer=FLY_PEER, headers=headers) == BUYER
    assert _seen_buyer(tmp_path, monkeypatch, peer=FLY_PEER, headers={"Fly-Client-IP": BUYER6}) == BUYER6


def test_on_fly_a_peer_outside_the_fly_block_or_a_bad_header_falls_back_to_the_peer(tmp_path, monkeypatch):
    assert _seen_buyer(tmp_path, monkeypatch, peer=OTHER_PEER, headers={"Fly-Client-IP": SPOOF}) == OTHER_PEER
    assert _seen_buyer(tmp_path, monkeypatch, peer=FLY_PEER, headers={"Fly-Client-IP": "nope"}) == FLY_PEER
    assert _seen_buyer(tmp_path, monkeypatch, peer=FLY_PEER, headers={"X-Forwarded-For": SPOOF}) == FLY_PEER


def test_off_or_not_on_fly_is_the_0_18_2_behavior(tmp_path, monkeypatch):
    headers = {"Fly-Client-IP": BUYER, "X-Forwarded-For": SPOOF}
    off = '  platform: "off"\n'
    assert _seen_buyer(tmp_path, monkeypatch, peer=FLY_PEER, headers=headers, server_extra=off) == FLY_PEER
    assert _seen_buyer(tmp_path, monkeypatch, peer=FLY_PEER, headers=headers, fly=False) == FLY_PEER


def test_explicit_trusted_proxies_wins_over_the_preset(tmp_path, monkeypatch):
    trusted = f'  trusted_proxies: ["{FLY_PEER}"]\n'
    headers = {"Fly-Client-IP": SPOOF, "X-Forwarded-For": BUYER}
    assert _seen_buyer(tmp_path, monkeypatch, peer=FLY_PEER, headers=headers, server_extra=trusted) == BUYER


def test_the_proxy_logs_where_the_buyer_address_comes_from(tmp_path, monkeypatch, caplog):
    from satsgate_proxy import __main__ as entry

    settings = _settings(tmp_path, monkeypatch)
    monkeypatch.setattr(entry, "load_settings", lambda _path, **_kwargs: settings)
    class _Server:
        def __init__(self, config):
            return None

        def run(self, sockets=None):
            return None

    monkeypatch.setattr(entry.uvicorn, "Server", _Server)
    monkeypatch.setattr(entry, "self_check", lambda _s: "self-check ok")
    with caplog.at_level(logging.INFO, logger="satsgate_proxy"):
        entry.main(["--config", "unused.yaml"])
    assert "client ip: fly (Fly-Client-IP from the Fly proxy)" in caplog.text
    assert "sgr_" not in caplog.text


def test_protect_takes_platform_and_reads_fly_app_name(monkeypatch):
    from satsgate_proxy import protect as protect_module

    monkeypatch.setenv("SATSGATE_API_KEY", "sgr_testkeyvalue")
    monkeypatch.setenv("FLY_APP_NAME", "my-api")
    base = dict(public_url=None, api_url="http://core.test", trusted_proxies=None, max_response_bytes=1024, usdc="off")
    assert protect_module._base_settings(**base).client_ip_source == "fly"
    assert protect_module._base_settings(**base, platform="off").client_ip_source == "peer"
    assert protect_module._base_settings(**{**base, "trusted_proxies": ["10.0.0.1"]}).client_ip_source == "trusted_proxies"
    monkeypatch.delenv("FLY_APP_NAME")
    assert protect_module._base_settings(**base).client_ip_source == "peer"
    with pytest.raises(Exception, match="server.platform must be auto or off"):
        protect_module._base_settings(**base, platform="fly")


def test_the_compose_file_does_not_pass_fly_app_name(tmp_path):
    from satsgate.init import render_compose

    yaml_path = tmp_path / "satsgate-proxy.yaml"
    yaml_path.write_text("x: 1\n", encoding="utf-8")
    text = render_compose(yaml_path, tmp_path)
    assert "FLY_APP_NAME" not in text and "env_file: .env" in text
