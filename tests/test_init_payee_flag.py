"""satsgate 0.5.1: status and init say paid service is paused for a flagged account."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import threading
import time

from init_harness import invoke
from satsgate.init import _Console, _wait_for_wallet
from satsgate.status import _human_lines
from try_harness import Core, status

PAUSED = "Paid service is paused for this account"
NEXT = "Next step: contact Satsgate support"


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


def _flag_all(core: Core) -> None:
    with sqlite3.connect(core.module.config.DB_PATH) as conn:
        conn.execute("UPDATE clients SET payee_flagged_at = 1")
        conn.commit()


def test_status_says_paid_service_is_paused(core: Core, work: Path) -> None:
    code, _body, _out, _err = invoke(work, core.transport, path="/paid/**")
    assert code == 0
    _flag_all(core)
    code, body, _out, _err = status(work, core)
    assert code == 3
    assert body["usdc"]["payee_flagged"] is True
    assert "usdc_payee_flagged" in body["warnings"]
    joined = "\n".join(body["next_steps"])
    assert PAUSED in joined and NEXT in joined
    lines = "\n".join(_human_lines(body))
    assert "Paid service: paused for this account (Lightning and USDC)." in lines
    assert "USDC on" not in lines
    assert "sanction" not in lines.lower()


def test_init_rerun_on_a_flagged_account_shows_the_paused_step(core: Core, work: Path) -> None:
    code, _body, _out, _err = invoke(work, core.transport, path="/paid/**")
    assert code == 0
    _flag_all(core)
    code, body, out, err = invoke(work, core.transport, path="/paid/**")
    error = body.get("error")
    error_text = error.get("message", "") if isinstance(error, dict) else ""
    text = "\n".join(body.get("next_steps") or []) + error_text + out + err
    assert PAUSED in text, body
    assert NEXT in text
    assert body["usdc"]["payee_flagged"] is True
    assert "USDC is on" not in text


def test_init_wallet_wait_ends_when_the_account_is_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("satsgate.init._CONNECT_POLL_SECONDS", 0.01)

    release = threading.Event()

    class _NeverEnter:
        def isatty(self) -> bool:
            return True

        def readline(self) -> str:
            release.wait(5)
            return "\n"

    class _Client:
        def get_client(self) -> dict:
            return {"payee_evm_verified": False, "payee_flagged": True}

    class _Run:
        payee_flagged = False

    said: list[str] = []
    console = _Console(_NeverEnter(), None, None, human=True)  # type: ignore[arg-type]
    console.say = said.append  # type: ignore[method-assign]
    run = _Run()
    assert _wait_for_wallet(console, _Client(), int(time.time()) + 60, run=run) is False  # type: ignore[arg-type]
    assert run.payee_flagged is True
    assert any(PAUSED in line and NEXT in line for line in said)
    assert "Wallet connected" not in "\n".join(said)
    assert "sanction" not in "\n".join(said).lower()
    release.set()
