"""No-browser USDC connect flow at the three human connect points."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from account_home import account_key, save_account
from eth_account import Account
from init_harness import Bound, RecordingSync, options
from satsgate.init import InitOptions, run_init
from satsgate.ui import Ui, strip_ansi
from satsgate.usdccmd import UsdcOptions, run_usdc
from test_cli_017 import _gate_folder
from test_x402 import _load_app, _verify_payee

ROOT = Path(__file__).resolve().parents[1]
API = "https://api.test"
KEY = "sg_test_account_key_value"
ADDR = "0xA3B0123456789064ae"
LINK = "https://connect.example/one-time-wallet-link"
HEADLESS_LINE = (
    "No browser on this machine. Copy this link and open it on your computer or "
    "phone, where your USDC wallet is. Do not share it with anyone."
)
DETECT_LINE = "This terminal detects the connection automatically when you finish."
BROWSER_PROMPTS = (
    "Open it in your browser? [Y/n]",
    "Open the connect link in a browser? [y/N]",
)


class _TTY(io.StringIO):
    def __init__(self, text: str = "", *, tty: bool = True) -> None:
        super().__init__(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


class _Hold(_TTY):
    """Stay open so the wallet poll can finish without an Enter."""

    def readline(self) -> str:
        time.sleep(30)
        return "\n"


class _AnswerThenHold(_TTY):
    """Answer the first prompt, then wait until the test releases later reads."""

    def __init__(self, first: str = "n\n") -> None:
        super().__init__("")
        self._first = first
        self._reads = 0
        self._release = threading.Event()

    def readline(self) -> str:
        self._reads += 1
        if self._reads == 1:
            return self._first
        if self._reads == 2:
            return "\n"
        self._release.wait(timeout=30)
        return "\n"

    def release(self) -> None:
        self._release.set()


def _plain_headless(text: str, url: str) -> None:
    assert HEADLESS_LINE in text
    assert url in text
    assert DETECT_LINE in text
    for prompt in BROWSER_PROMPTS:
        assert prompt not in text


def _rich_headless(text: str, url: str) -> None:
    plain = strip_ansi(text)
    assert "! Connect USDC wallet" in plain
    assert "No browser on this machine. Copy this link and open it on your computer or" in plain
    assert "phone, where your USDC wallet is. Do not share it with anyone." in plain
    compact = "".join(plain.split())
    assert "".join(url.split()) in compact or url.split("#")[0] in plain
    assert DETECT_LINE in plain
    for prompt in BROWSER_PROMPTS:
        assert prompt not in plain


def _usdc_handler(*, verified_later: bool = True):
    state = {"gets": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/payee/evm/connect"):
            return httpx.Response(
                200,
                json={"ok": True, "connect_url": LINK, "expires_at": int(time.time()) + 3600},
            )
        if request.url.path.endswith("/v1/client"):
            state["gets"] += 1
            verified = verified_later and state["gets"] > 1
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "client_id": 7,
                    "payee_lightning_address": "merchant@pay.example",
                    "payee_evm_verified": verified,
                    "payee_flagged": False,
                    "payee_evm_address": ADDR if verified else None,
                    "suspended": False,
                    "quota_remaining": 420,
                    "quota_resets_at": "2027-01-01T00:00:00Z",
                    "balance_sats": 1400,
                    "balance_msat": 1_400_000,
                    "projects": [],
                },
            )
        return httpx.Response(404, json={"ok": False, "error": "missing"})

    return handler


def _force_rich(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "satsgate.ui.Ui.for_streams",
        lambda *args, **kwargs: Ui(color=True, unicode=True, width=80),
    )


@pytest.mark.parametrize("rich", [False, True])
def test_usdc_command_headless_connect(
    monkeypatch: pytest.MonkeyPatch, no_local_browser: str, rich: bool
) -> None:
    save_account(KEY)
    monkeypatch.setattr("satsgate.init._CONNECT_POLL_SECONDS", 0.01)
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda url, *_a, **_k: opened.append(str(url)))
    if rich:
        _force_rich(monkeypatch)
    stdout = _TTY()
    stderr = _TTY()
    code = run_usdc(
        UsdcOptions(api_url=API),
        transport=httpx.MockTransport(_usdc_handler()),
        stdin=_Hold(),
        stdout=stdout,
        stderr=stderr,
    )
    text = stdout.getvalue() + stderr.getvalue()
    assert code == 0, text
    if rich:
        _rich_headless(text, LINK)
    else:
        _plain_headless(text, LINK)
    assert opened == []
    assert "Wallet connected." in text
    assert "Ready. USDC on Base: on" in text
    assert no_local_browser in {"no-display", "ssh"}


@pytest.mark.parametrize("rich", [False, True])
def test_init_usdc_headless_connect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_local_browser: str, rich: bool
) -> None:
    folder = tmp_path / "my-api"
    folder.mkdir()
    _gate_folder(folder, routes={"/weather": 15})
    monkeypatch.setattr("satsgate.init._CONNECT_POLL_SECONDS", 0.01)
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda url, *_a, **_k: opened.append(str(url)))
    if rich:
        _force_rich(monkeypatch)
    stdout = _TTY()
    stderr = _TTY()
    code = run_init(
        InitOptions(cwd=folder, api_url=API, usdc="live"),
        transport=httpx.MockTransport(_usdc_handler()),
        stdin=_Hold(),
        stdout=stdout,
        stderr=stderr,
    )
    text = stdout.getvalue() + stderr.getvalue()
    assert code == 0, text
    if rich:
        _rich_headless(text, LINK)
    else:
        _plain_headless(text, LINK)
    assert opened == []
    assert "Wallet connected. USDC is on." in text
    assert "Ready." in text
    assert no_local_browser in {"no-display", "ssh"}


@pytest.mark.parametrize("rich", [False, True])
def test_init_connect_headless_while_setting_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_local_browser: str, rich: bool
) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")
    module = _load_app(tmp_path, SATSGATE_FREE_QUOTA="500")
    from fastapi.testclient import TestClient

    http = TestClient(module.app)
    http.__enter__()
    transport = RecordingSync(http)
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda url, *_a, **_k: opened.append(str(url)))
    monkeypatch.setattr("satsgate.init._CONNECT_POLL_SECONDS", 0.01)
    if rich:
        _force_rich(monkeypatch)
    work = tmp_path / "my-api"
    work.mkdir()
    stdout = _TTY()
    stderr = _TTY()
    result: dict[str, int] = {}
    stdin = _AnswerThenHold("n\n")

    def run() -> None:
        result["code"] = run_init(
            options(
                work,
                json_mode=False,
                new_account=False,
                lightning_address="merchant@pay.example",
                project="my-api",
                framework="none",
                usdc="test",
                mode="proxy",
                kind="api",
                accept_terms=True,
            ),
            transport=Bound(transport),
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )

    thread = threading.Thread(target=run, daemon=True)
    try:
        thread.start()
        deadline = time.time() + 15
        text = ""
        while time.time() < deadline:
            text = stdout.getvalue() + stderr.getvalue()
            if HEADLESS_LINE.split(".")[0] in text or "No browser on this machine." in text:
                break
            time.sleep(0.05)
        else:
            raise AssertionError(text)
        urls = []
        for line in strip_ansi(text).splitlines():
            if "https://" in line:
                start = line.find("https://")
                urls.append(line[start:].split()[0].strip("│| "))
        assert urls, text
        url = urls[0]
        if rich:
            _rich_headless(text, url)
        else:
            _plain_headless(text, url)
        assert opened == []
        _verify_payee(http, account_key(), Account.create())
        deadline = time.time() + 10
        while time.time() < deadline:
            text = stdout.getvalue() + stderr.getvalue()
            if "Wallet connected. USDC is on." in text:
                break
            time.sleep(0.05)
        else:
            raise AssertionError(text)
        stdin.release()
        thread.join(timeout=15)
        assert not thread.is_alive(), stdout.getvalue() + stderr.getvalue()
        assert result.get("code") == 0, stdout.getvalue() + stderr.getvalue()
        assert "Ready." in stdout.getvalue() + stderr.getvalue()
        assert no_local_browser in {"no-display", "ssh"}
    finally:
        stdin.release()
        thread.join(timeout=2)
        http.__exit__(None, None, None)


def test_interactive_usdc_tests_exit_without_a_display() -> None:
    env = os.environ.copy()
    env.pop("DISPLAY", None)
    env.pop("WAYLAND_DISPLAY", None)
    env["CI"] = "true"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_cli_0183.py::test_one_d_after_wallet_connect_returns_to_the_dashboard",
            "tests/test_cli_0183.py::test_one_enter_after_wallet_connect_exits",
            "tests/test_cli_0183.py::test_one_p_after_init_wallet_wait_returns_to_the_project_menu",
        ],
        cwd=str(ROOT),
        env=env,
        timeout=90,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
