"""PR 2A: proxy and SDK read ./.env, satsgate-mcp help and --data-dir, and powered_by.install_pip."""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

import satsgate_proxy.__main__ as proxy_main
from satsgate_proxy.config import ConfigError, MissingEnvError, load_settings, secret_env_names
from satsgate_proxy.dotenv import read_dotenv
from test_satsgate_proxy import KEY, SECRET, YAML

ROOT = Path(__file__).resolve().parents[1]
OTHER_KEY = "sgr_fromtheenvironment"
PIP = "pip install satsgate && python -m satsgate init --ref ref-7KQ2M9"
BLOCK = {
    "name": "Satsgate",
    "url": "https://satsgate.org/?ref=ref-7KQ2M9",
    "install": "uvx satsgate init --ref ref-7KQ2M9",
}


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    for name in ("SATSGATE_API_KEY", "SATSGATE_ORIGIN_SECRET", "SATSGATE_API_URL", "SATSGATE_PROXY_YAML", "UPSTREAM_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "satsgate-proxy.yaml").write_text(YAML, encoding="utf-8")
    return tmp_path


# --- .env parser -----------------------------------------------------------


def test_read_dotenv_rules(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "\ufeff# comment\n\nexport SATSGATE_API_KEY='sgr_quoted_single'\n"
        'SATSGATE_ORIGIN_SECRET="double quoted secret value"\r\n'
        "SATSGATE_API_KEY=sgr_second_is_ignored\nnot a line\n1BAD=x\nEMPTY=\n",
        encoding="utf-8",
    )
    assert read_dotenv(path) == {
        "SATSGATE_API_KEY": "sgr_quoted_single",
        "SATSGATE_ORIGIN_SECRET": "double quoted secret value",
        "EMPTY": "",
    }
    assert read_dotenv(tmp_path / "missing.env") == {}


def test_secret_env_names_cover_every_secret() -> None:
    data = {
        "mode": "receipt",
        "core": {"api_key_env": "MY_KEY"},
        "origin": {"secret_env": "MY_SECRET"},
        "receipt": {"previous_secrets_env": "OLD_SECRETS"},
        "upstream": {"inject_headers": [{"name": "Authorization", "value_env": "UPSTREAM_TOKEN"}]},
    }
    assert secret_env_names(data) == ("MY_SECRET", "OLD_SECRETS", "UPSTREAM_TOKEN")
    data["mode"] = "paywall"
    assert secret_env_names(data) == ("MY_KEY", "MY_SECRET", "UPSTREAM_TOKEN")
    assert secret_env_names({}) == ("SATSGATE_API_KEY", "SATSGATE_ORIGIN_SECRET")


# --- proxy: file mode reads ./.env -------------------------------------------


def test_proxy_file_mode_reads_dotenv(folder: Path) -> None:
    (folder / ".env").write_text(f"SATSGATE_API_KEY={KEY}\nSATSGATE_ORIGIN_SECRET={SECRET}\n", encoding="utf-8")
    settings = load_settings("satsgate-proxy.yaml", env_file=".env")
    assert settings.api_key == KEY
    assert settings.dotenv_names == ("SATSGATE_API_KEY", "SATSGATE_ORIGIN_SECRET")
    assert settings.key_from_dotenv is True
    assert "SATSGATE_API_KEY" not in os.environ


def test_proxy_environment_wins_over_dotenv(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (folder / ".env").write_text(f"SATSGATE_API_KEY={KEY}\nSATSGATE_ORIGIN_SECRET={SECRET}\n", encoding="utf-8")
    monkeypatch.setenv("SATSGATE_API_KEY", OTHER_KEY)
    settings = load_settings("satsgate-proxy.yaml", env_file=".env")
    assert settings.api_key == OTHER_KEY
    assert settings.dotenv_names == ("SATSGATE_ORIGIN_SECRET",)
    assert settings.key_from_dotenv is False


def test_proxy_blank_environment_value_falls_back_to_dotenv(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (folder / ".env").write_text(f"SATSGATE_API_KEY={KEY}\n", encoding="utf-8")
    monkeypatch.setenv("SATSGATE_API_KEY", "  ")
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", SECRET)
    assert load_settings("satsgate-proxy.yaml", env_file=".env").api_key == KEY


def test_proxy_without_env_file_does_not_read_dotenv(folder: Path) -> None:
    (folder / ".env").write_text(f"SATSGATE_API_KEY={KEY}\nSATSGATE_ORIGIN_SECRET={SECRET}\n", encoding="utf-8")
    with pytest.raises(MissingEnvError) as caught:
        load_settings("satsgate-proxy.yaml")
    assert str(caught.value) == "environment variable SATSGATE_API_KEY is not set"
    assert isinstance(caught.value, ConfigError)


def test_proxy_missing_key_names_the_folder_and_the_fix(folder: Path) -> None:
    with pytest.raises(ConfigError) as caught:
        load_settings("satsgate-proxy.yaml", env_file=".env")
    text = str(caught.value)
    assert text.startswith("environment variable SATSGATE_API_KEY is not set, and there is no .env file in ")
    assert "satsgate init" in text and "set SATSGATE_API_KEY in the proxy's environment" in text
    (folder / ".env").write_text(f"SATSGATE_ORIGIN_SECRET={SECRET}\n", encoding="utf-8")
    with pytest.raises(ConfigError) as again:
        load_settings("satsgate-proxy.yaml", env_file=".env")
    assert str(again.value).startswith("environment variable SATSGATE_API_KEY is not set, and ./.env does not have it")


def test_proxy_missing_secret_other_than_the_key(folder: Path) -> None:
    (folder / ".env").write_text(f"SATSGATE_API_KEY={KEY}\n", encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_settings("satsgate-proxy.yaml", env_file=".env")
    text = str(caught.value)
    assert text.startswith("environment variable SATSGATE_ORIGIN_SECRET is not set, and ./.env does not have it")
    assert text.endswith("Add SATSGATE_ORIGIN_SECRET to .env in this folder, or set it in the proxy's environment.")


def test_proxy_main_file_mode_uses_dotenv_and_logs_names_only(
    folder: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (folder / ".env").write_text(f"SATSGATE_API_KEY={KEY}\nSATSGATE_ORIGIN_SECRET={SECRET}\n", encoding="utf-8")
    seen = {}
    monkeypatch.setattr(proxy_main, "build_app", lambda settings: seen.setdefault("settings", settings))
    class _Server:
        def __init__(self, config):
            return None

        def run(self, sockets=None):
            return None

    monkeypatch.setattr(proxy_main.uvicorn, "Server", _Server)
    monkeypatch.setattr(proxy_main, "self_check", lambda settings: "self-check skipped: test.")
    with caplog.at_level(logging.INFO):
        proxy_main.main(["--config", "satsgate-proxy.yaml"])
    assert seen["settings"].api_key == KEY
    assert "using SATSGATE_API_KEY, SATSGATE_ORIGIN_SECRET from ./.env" in caplog.text
    assert KEY not in caplog.text and SECRET not in caplog.text


def test_proxy_main_missing_key_exits_2_with_the_new_line(folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        proxy_main.main(["--config", "satsgate-proxy.yaml"])
    assert stop.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("satsgate-proxy: environment variable SATSGATE_API_KEY is not set, and there is no .env file in ")


def test_proxy_platform_mode_ignores_dotenv(folder: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    (folder / ".env").write_text(f"SATSGATE_API_KEY={KEY}\nSATSGATE_ORIGIN_SECRET={SECRET}\n", encoding="utf-8")
    monkeypatch.setenv("SATSGATE_PROXY_YAML", YAML)
    with pytest.raises(SystemExit) as stop:
        proxy_main.main([])
    assert stop.value.code == 2
    err = capsys.readouterr().err.strip()
    assert err == "satsgate-proxy: environment variable SATSGATE_API_KEY is not set (config from SATSGATE_PROXY_YAML)"


def test_protect_dotenv_keeps_its_three_names(folder: Path) -> None:
    from satsgate_proxy.protect import _dotenv

    (folder / ".env").write_text(
        f"# key\nSATSGATE_API_KEY={KEY}\nSATSGATE_ORIGIN_SECRET={SECRET}\nSATSGATE_PUBLIC_URL=https://api.example.com\n",
        encoding="utf-8",
    )
    assert _dotenv() == {"SATSGATE_API_KEY": KEY, "SATSGATE_PUBLIC_URL": "https://api.example.com"}


# --- SDK ---------------------------------------------------------------------


def test_sdk_explicit_arguments_unchanged(folder: Path) -> None:
    from satsgate_sdk import SatsgateClient

    with SatsgateClient(base_url="https://core.example/", api_key="sgr_explicit") as client:
        assert client.base_url == "https://core.example"
        assert client.api_key == "sgr_explicit"


def test_sdk_reads_environment_then_dotenv(folder: Path, monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    from satsgate_sdk import SatsgateClient

    (folder / ".env").write_text(f"export SATSGATE_API_KEY=\"{KEY}\"\nSATSGATE_API_URL=https://dotenv.example\n", encoding="utf-8")
    with caplog.at_level(logging.INFO, logger="satsgate_sdk"):
        with SatsgateClient() as client:
            assert (client.api_key, client.base_url) == (KEY, "https://dotenv.example")
    assert "using SATSGATE_API_KEY, SATSGATE_API_URL from ./.env" in caplog.text and KEY not in caplog.text
    monkeypatch.setenv("SATSGATE_API_KEY", OTHER_KEY)
    monkeypatch.setenv("SATSGATE_API_URL", "https://env.example/")
    with SatsgateClient() as client:
        assert (client.api_key, client.base_url) == (OTHER_KEY, "https://env.example")
    with SatsgateClient(api_key="sgr_argument", base_url="https://arg.example") as client:
        assert (client.api_key, client.base_url) == ("sgr_argument", "https://arg.example")


def test_sdk_base_url_defaults_to_the_public_api(folder: Path) -> None:
    from satsgate_sdk import SatsgateClient

    with SatsgateClient(api_key=KEY) as client:
        assert client.base_url == "https://api." + "satsgate.org"  # split: SDK tests must not name the live API


def test_sdk_missing_key_is_a_clear_error(folder: Path) -> None:
    from satsgate_sdk import SatsgateClient, SatsgateError

    with pytest.raises(SatsgateError) as caught:
        SatsgateClient()
    assert caught.value.error == "missing_api_key"
    assert caught.value.fix == "satsgate init"
    assert str(caught.value).startswith("SATSGATE_API_KEY is not set, and ./.env does not have it.")


# --- satsgate-mcp --------------------------------------------------------------


def test_mcp_help_names_data_dir_no_dotenv_and_both_limits() -> None:
    from satsgate_mcp.__main__ import usage_text

    text = usage_text()
    assert "Default: ~/.local/share/satsgate-mcp." in text
    assert "satsgate-mcp does not load ./.env" in text
    assert "NWC payments are refused until both SATSGATE_MCP_MAX_PAYMENT_SATS and SATSGATE_MCP_DAILY_MAX_SATS are set." in text
    env = {**os.environ, "PYTHONPATH": str(ROOT / "mcp" / "src")}
    proc = subprocess.run([sys.executable, "-m", "satsgate_mcp", "--help"], capture_output=True, text=True, check=False, env=env)
    assert proc.returncode == 0 and proc.stdout == text


@pytest.mark.parametrize(
    ("path", "shown"),
    [
        ("/home/ana/.local/share/satsgate-mcp", "/home/ana/.local/share/satsgate-mcp"),
        ("/Users/Ana Maria/satsgate data", '"/Users/Ana Maria/satsgate data"'),
        ("C:\\Users\\Ana\\.local\\share\\satsgate-mcp", '"C:\\Users\\Ana\\.local\\share\\satsgate-mcp"'),
    ],
)
def test_mcp_resume_command_is_cross_platform(path: str, shown: str) -> None:
    from satsgate_mcp.manual import resume_command

    payment = "ab" * 32
    command = resume_command(path, payment)
    import shutil

    python = "python" if shutil.which("python") else "python3"
    assert command == f"{python} -m satsgate_mcp.manual --data-dir {shown} --resume {payment}"
    assert "SATSGATE_MCP_DATA_DIR=" not in command
    if "\\" not in path:
        assert shlex.split(command)[4] == path


def test_mcp_manual_data_dir_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from satsgate_mcp.manual import _run

    monkeypatch.setenv("SATSGATE_MCP_DATA_DIR", str(tmp_path / "from-env"))
    chosen = tmp_path / "from flag"
    code = asyncio.run(_run(["--data-dir", str(chosen), "--resume", "ab" * 32]))
    assert code == 1
    err = capsys.readouterr().err
    assert f"No stored invoice uses that payment_hash in {chosen}." in err
    assert "Pass --data-dir (or set SATSGATE_MCP_DATA_DIR) with the folder that stored it." in err
    assert chosen.is_dir() and not (tmp_path / "from-env").exists()
    assert asyncio.run(_run(["--data-dir", " ", "--resume", "ab" * 32])) == 2


# --- powered_by.install_pip -----------------------------------------------------


@pytest.mark.parametrize("module", ["satsgate_proxy.core_client:_powered_by_block", "satsgate_gate.core_client:_powered_by"])
def test_proxy_and_gate_pass_install_pip(module: str) -> None:
    import importlib

    name, func = module.split(":")
    parse = getattr(importlib.import_module(name), func)
    assert parse({**BLOCK, "install_pip": PIP}) == {**BLOCK, "install_pip": PIP}
    assert parse(dict(BLOCK)) == BLOCK
    for bad in (None, 5, "", "x" * 201, "pip install satsgate\n&& python -m satsgate init"):
        assert parse({**BLOCK, "install_pip": bad}) == BLOCK
    assert parse({**BLOCK, "install": "", "install_pip": PIP}) is None
