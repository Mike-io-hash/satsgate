"""satsgate-proxy 0.20.1: platform mode (SATSGATE_PROXY_YAML + PORT) and nothing else changes.

A platform with no file to mount gives the whole config in SATSGATE_PROXY_YAML and the port in PORT.
PORT and 0.0.0.0 count only in that mode. With a config file, PORT is ignored, as before.
"""

from __future__ import annotations

import json
import logging
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
import yaml

from satsgate_proxy import __main__ as entry
from test_satsgate_proxy import KEY, SECRET, YAML

ROOT = Path(__file__).resolve().parents[1]
LISTEN_FORM = YAML.replace("  host: 127.0.0.1\n  port: 8080\n", "  listen: 127.0.0.1:8080\n")
PORT_ERROR = "satsgate-proxy: PORT must be an integer from 1 to 65535"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("SATSGATE_API_KEY", KEY)
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", SECRET)
    monkeypatch.delenv("SATSGATE_PROXY_YAML", raising=False)
    monkeypatch.delenv("SATSGATE_PROXY_CONFIG", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.delenv("FLY_APP_NAME", raising=False)
    monkeypatch.chdir(tmp_path)


def _run(monkeypatch: pytest.MonkeyPatch, argv: list[str] | None = None) -> dict:
    """Call main() with uvicorn and the self-check stubbed; return the listen address."""
    seen: dict = {}

    class _Server:
        def __init__(self, config):
            seen["host"] = config.host
            seen["port"] = config.port

        def run(self, sockets=None):
            seen["sockets"] = sockets

    monkeypatch.setattr(entry.uvicorn, "Server", _Server)
    monkeypatch.setattr(entry, "self_check", lambda _settings: "self-check skipped")
    entry.main(argv or [])
    return seen


def _file(tmp_path: Path, text: str = YAML) -> str:
    path = tmp_path / "satsgate-proxy.yaml"
    path.write_text(text, encoding="utf-8")
    return str(path)


# A config file: PORT is ignored, whatever it holds (compose with PORT in .env, pip with PORT exported).
@pytest.mark.parametrize("port", [None, "3000", "abc", "70000", ""])
def test_file_config_ignores_port(monkeypatch, tmp_path, port):
    if port is not None:
        monkeypatch.setenv("PORT", port)
    seen = _run(monkeypatch, ["--config", _file(tmp_path)])
    assert (seen["host"], seen["port"]) == ("127.0.0.1", 8080)


def test_file_config_through_the_environment_ignores_port(monkeypatch, tmp_path):
    monkeypatch.setenv("SATSGATE_PROXY_CONFIG", _file(tmp_path))
    monkeypatch.setenv("PORT", "3000")
    assert _run(monkeypatch)["port"] == 8080


# Platform mode.
def test_platform_mode_without_port_keeps_the_yaml_address(monkeypatch):
    monkeypatch.setenv("SATSGATE_PROXY_YAML", YAML)
    seen = _run(monkeypatch)
    assert (seen["host"], seen["port"]) == ("127.0.0.1", 8080)


@pytest.mark.parametrize("text", [YAML, LISTEN_FORM], ids=["host-port", "listen"])
def test_platform_mode_with_port_listens_on_all_interfaces(monkeypatch, text):
    monkeypatch.setenv("SATSGATE_PROXY_YAML", text)
    monkeypatch.setenv("PORT", "10000")
    seen = _run(monkeypatch)
    assert (seen["host"], seen["port"]) == ("0.0.0.0", 10000)  # nosec B104


@pytest.mark.parametrize(
    ("server", "host"),
    [
        ("host: 0.0.0.0", "0.0.0.0"),
        ("host: 10.1.2.3", "10.1.2.3"),
        ('host: "::"', "::"),
        ("host: localhost", "0.0.0.0"),
        ('host: "::1"', "0.0.0.0"),
        ("host: 127.0.0.2", "0.0.0.0"),
        ("listen: 192.168.1.5:9", "192.168.1.5"),
    ],
)
def test_platform_mode_keeps_a_host_that_is_not_loopback(monkeypatch, server, host):
    text = re.sub(r"  host: 127.0.0.1\n  port: 8080\n", f"  {server}\n", YAML)
    monkeypatch.setenv("SATSGATE_PROXY_YAML", text)
    monkeypatch.setenv("PORT", "4321")
    seen = _run(monkeypatch)
    assert (seen["host"], seen["port"]) == (host, 4321)


@pytest.mark.parametrize("port", ["abc", "70000", "65536", "0", "-1", "8080.5", "1e3", " ", "+80", "８０"])
def test_platform_mode_with_an_invalid_port_stops_with_code_2(monkeypatch, capsys, port):
    monkeypatch.setenv("SATSGATE_PROXY_YAML", YAML)
    monkeypatch.setenv("PORT", port)
    started: list[object] = []

    class _Server:
        def __init__(self, config):
            started.append(config)

        def run(self, sockets=None):
            return None

    monkeypatch.setattr(entry.uvicorn, "Server", _Server)
    if port.strip():
        with pytest.raises(SystemExit) as stop:
            entry.main([])
        assert stop.value.code == 2
        assert capsys.readouterr().err.strip() == PORT_ERROR
        assert not started
    else:  # a blank PORT counts as not set
        monkeypatch.setattr(entry, "self_check", lambda _s: "skipped")
        entry.main([])
        assert started


def test_a_port_with_spaces_around_it_is_read(monkeypatch):
    monkeypatch.setenv("SATSGATE_PROXY_YAML", YAML)
    monkeypatch.setenv("PORT", " 10000 ")
    assert _run(monkeypatch)["port"] == 10000


# The variable wins over the file, with a visible line.
def test_the_variable_wins_over_the_file_and_the_log_says_so(monkeypatch, tmp_path, caplog):
    other = YAML.replace("/blog/**", "/other/**")
    monkeypatch.setenv("SATSGATE_PROXY_YAML", YAML)
    monkeypatch.setenv("SATSGATE_PROXY_CONFIG", _file(tmp_path, other))
    with caplog.at_level(logging.INFO, logger="satsgate_proxy"):
        _run(monkeypatch, ["--config", _file(tmp_path, other)])
    assert "config from SATSGATE_PROXY_YAML" in caplog.text
    assert "SATSGATE_PROXY_YAML is set, so --config" in caplog.text
    assert "config from file" not in caplog.text


def test_the_image_default_config_path_does_not_trigger_the_warning(monkeypatch, caplog):
    monkeypatch.setenv("SATSGATE_PROXY_YAML", YAML)
    monkeypatch.setenv("SATSGATE_PROXY_CONFIG", "/etc/satsgate/proxy.yaml")  # set by the image
    with caplog.at_level(logging.INFO, logger="satsgate_proxy"):
        _run(monkeypatch)
    assert "config from SATSGATE_PROXY_YAML" in caplog.text
    assert "so --config" not in caplog.text


@pytest.mark.parametrize("blank", ["", "   ", "\n\n"])
def test_a_blank_variable_is_not_platform_mode(monkeypatch, tmp_path, caplog, blank):
    monkeypatch.setenv("SATSGATE_PROXY_YAML", blank)
    monkeypatch.setenv("PORT", "3000")
    with caplog.at_level(logging.INFO, logger="satsgate_proxy"):
        seen = _run(monkeypatch, ["--config", _file(tmp_path)])
    assert seen["port"] == 8080
    assert "config from file" in caplog.text


def test_json_is_accepted_in_the_variable(monkeypatch):
    one_line = json.dumps(yaml.safe_load(YAML), separators=(",", ":"))
    assert "\n" not in one_line
    monkeypatch.setenv("SATSGATE_PROXY_YAML", one_line)
    monkeypatch.setenv("PORT", "10000")
    seen = _run(monkeypatch)
    assert (seen["host"], seen["port"]) == ("0.0.0.0", 10000)  # nosec B104


# Startup log: the existing line is unchanged and a new line says where the config came from.
def test_startup_log_lines(monkeypatch, tmp_path, caplog):
    with caplog.at_level(logging.INFO, logger="satsgate_proxy"):
        _run(monkeypatch, ["--config", _file(tmp_path)])
    assert re.search(r"satsgate-proxy 0\.21\.5 listen 127\.0\.0\.1:8080 core http://core\.test key fp ", caplog.text)
    assert "config from file" in caplog.text and "config from SATSGATE_PROXY_YAML" not in caplog.text
    caplog.clear()
    monkeypatch.setenv("SATSGATE_PROXY_YAML", YAML)
    monkeypatch.setenv("PORT", "10000")
    with caplog.at_level(logging.INFO, logger="satsgate_proxy"):
        _run(monkeypatch)
    assert "satsgate-proxy 0.21.5 listen 0.0.0.0:10000 core http://core.test" in caplog.text
    assert "config from SATSGATE_PROXY_YAML" in caplog.text
    assert KEY not in caplog.text and SECRET not in caplog.text


# Invalid content in the variable: exit 2, and the message names the variable.
def _stops(monkeypatch, capsys, text: str) -> str:
    monkeypatch.setenv("SATSGATE_PROXY_YAML", text)
    with pytest.raises(SystemExit) as stop:
        entry.main([])
    assert stop.value.code == 2
    return capsys.readouterr().err.strip()


def test_invalid_yaml_in_the_variable_names_the_variable(monkeypatch, capsys):
    assert _stops(monkeypatch, capsys, "core: [unclosed\n") == "satsgate-proxy: SATSGATE_PROXY_YAML is not valid YAML"


def test_a_single_value_in_the_variable_names_the_variable(monkeypatch, capsys):
    message = _stops(monkeypatch, capsys, "Y29yZTogewo=")  # base64 of a config, not the config
    assert message == (
        "satsgate-proxy: SATSGATE_PROXY_YAML must hold the content of satsgate-proxy.yaml, not a single value"
    )


def test_a_config_error_in_the_variable_names_the_variable(monkeypatch, capsys):
    message = _stops(monkeypatch, capsys, YAML.replace("free_paths:", "nonsense: 1\nfree_paths:"))
    assert message.startswith("satsgate-proxy: ") and message.endswith("(config from SATSGATE_PROXY_YAML)")
    assert "nonsense" in message


def test_no_secret_is_printed_on_a_config_error(monkeypatch, capsys):
    monkeypatch.delenv("SATSGATE_API_KEY")
    message = _stops(monkeypatch, capsys, YAML)
    assert "SATSGATE_API_KEY" in message and KEY not in message and SECRET not in message


# Compose, Dockerfile and fly.toml never enable platform mode.
def _service(text: str) -> dict:
    return yaml.safe_load(text)["services"]["satsgate-proxy"]


def test_the_compose_that_init_writes_stays_in_file_mode(monkeypatch, tmp_path):
    from satsgate.init import render_compose

    config = tmp_path / "satsgate-proxy.yaml"
    config.write_text(YAML, encoding="utf-8")
    compose = render_compose(config, tmp_path)
    service = _service(compose)
    assert service["env_file"] == ".env" and "environment" not in service
    assert "SATSGATE_PROXY_YAML" not in compose and "PORT" not in compose.replace("--port", "")
    assert service["ports"] == ["127.0.0.1:8080:8080"]
    # The container starts with this file and an explicit --config, and a .env with PORT=3000 reaches it:
    assert service["entrypoint"][-1].rstrip().endswith("exec satsgate-proxy --config /tmp/proxy.yaml")
    inside = YAML.replace("host: 127.0.0.1", "host: 0.0.0.0")  # what the entrypoint's sed leaves
    monkeypatch.setenv("PORT", "3000")
    seen = _run(monkeypatch, ["--config", _file(tmp_path, inside)])
    assert (seen["host"], seen["port"]) == ("0.0.0.0", 8080)  # nosec B104


def test_no_compose_file_in_the_repo_and_no_dockerfile_enables_platform_mode():
    for rel in ("proxy/docker-compose.yml", "docker-compose.yml"):
        path = ROOT / rel
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        assert "SATSGATE_PROXY_YAML" not in text, rel
        for service in yaml.safe_load(text)["services"].values():
            env = service.get("environment") or {}
            names = set(env) if isinstance(env, dict) else {item.split("=", 1)[0] for item in env}
            assert "PORT" not in names and "SATSGATE_PROXY_YAML" not in names, rel
    dockerfile = (ROOT / "proxy" / "Dockerfile").read_text(encoding="utf-8")
    assert "SATSGATE_PROXY_YAML" not in dockerfile
    assert not re.search(r"^\s*(ENV|ARG)\s+.*\bPORT\b", dockerfile, re.M)


def test_the_fly_toml_stays_in_file_mode():
    from satsgate import fly

    toml = fly.render_fly_toml("my-api-satsgate-3fa9c1", "0.20.1")
    assert "SATSGATE_PROXY_YAML" not in toml and "[[files]]" in toml and "--config /tmp/proxy.yaml" in toml


# A real process, a real socket: the platform case, end to end.
def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _real_env(port: str, text: str) -> dict:
    return {
        "PATH": "/usr/bin:/bin",
        "PYTHONPATH": str(ROOT / "proxy" / "src"),
        "SATSGATE_API_KEY": KEY,
        "SATSGATE_ORIGIN_SECRET": SECRET,
        "SATSGATE_PROXY_YAML": text,
        "PORT": port,
    }


def test_a_real_process_answers_healthz_on_port(tmp_path):
    port = _free_port()
    env = _real_env(str(port), YAML.replace("http://core.test", "http://127.0.0.1:9"))
    proc = subprocess.Popen(  # noqa: S603  # nosec B603
        [sys.executable, "-m", "satsgate_proxy"],
        env=env,
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        body = None
        railway = None
        for _ in range(100):
            if proc.poll() is not None:
                break
            try:
                body = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1.0).json()
                # Railway's healthcheck calls from this host name: the proxy must not filter by host.
                railway = httpx.get(
                    f"http://127.0.0.1:{port}/healthz",
                    headers={"Host": "healthcheck.railway.app"},
                    timeout=1.0,
                )
                break
            except httpx.HTTPError:
                time.sleep(0.1)
        assert body == {"ok": True, "component": "satsgate-proxy", "version": "0.21.5"}, proc.poll()
        assert railway is not None and railway.status_code == 200
    finally:
        proc.terminate()
        output, _ = proc.communicate(timeout=10)
    assert f"listen 0.0.0.0:{port} " in output and "config from SATSGATE_PROXY_YAML" in output
    assert KEY not in output and SECRET not in output


def test_a_real_process_stops_with_code_2_on_a_bad_port(tmp_path):
    done = subprocess.run(  # noqa: S603  # nosec B603
        [sys.executable, "-m", "satsgate_proxy"],
        env=_real_env("http", YAML),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 2
    assert done.stderr.strip().splitlines()[-1] == PORT_ERROR and done.stdout == ""
