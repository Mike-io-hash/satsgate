"""T-TRY: `satsgate try` pays an in-process demo paywall once, to the merchant's own address."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import time
from pathlib import Path

import httpx
import pytest
import segno

from account_home import account_env
from init_harness import Closed
from satsgate import guide
from satsgate.qr import invoice_blocks
from try_harness import ADDRESS, Answers, Core, run


def _try_pending(work: Path) -> Path:
    local = work / ".satsgate" / "try.json"
    if local.exists():
        return local
    return Path.home() / ".satsgate" / "try.json"

_BLOCKS = set("█▀▄ \n")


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


def _demo_calls(core: Core) -> list[httpx.Request]:
    return [item for item in core.transport.requests if item.url.path.startswith("/v1/paywall/status/")]


def _written(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def test_try_1_1_human_lud21_payment_unlocks_and_revokes_the_key(core: Core, work: Path, monkeypatch) -> None:
    paid = {"done": False}

    async def pay_while_waiting(_seconds: float) -> None:
        paid["done"] = True

    core.advertise_verify(monkeypatch, lambda: paid["done"])
    code, body, out, err = run(work, core, stdin=Answers([]), stdout_tty=True, json_mode=False, sleep=pay_while_waiting)
    assert code == 0, out + err
    assert body is None
    assert "This is a real Lightning payment of 10 sats. It goes to merchant@pay.example, your own address." in out
    assert "Pay from a different wallet than the one behind merchant@pay.example." in out
    assert "Paid. The proxy confirmed 10 sats to merchant@pay.example and unlocked GET /hello in" in out
    assert '"paid_sats": "10"' in out
    assert "Free unlocks left this month: 499." in out
    assert "To open the Satsgate Dashboard, run:" in out.splitlines()[-1]
    assert any("satsgate init" in line for line in out.splitlines())
    keys = core.keys(work)
    assert len(keys) == 1
    assert keys[0]["label"] == "satsgate try"
    assert keys[0]["resource_prefix"] == "route:try"
    assert keys[0]["revoked_at"] is not None
    assert _written(work) == {".satsgate/.gitignore", ".satsgate/last-check.json"}
    assert account_env().is_file()
    cached = json.loads((work / ".satsgate" / "last-check.json").read_text(encoding="utf-8"))
    assert cached["lightning_address"] == ADDRESS
    assert cached["lud21"] is True


def test_try_1_2_human_qr_is_drawn_with_blocks_not_digits(core: Core, work: Path, monkeypatch) -> None:
    paid = {"done": False}

    async def pay_while_waiting(_seconds: float) -> None:
        paid["done"] = True

    core.advertise_verify(monkeypatch, lambda: paid["done"])
    code, _body, out, _err = run(work, core, stdin=Answers([]), stdout_tty=True, json_mode=False, sleep=pay_while_waiting)
    assert code == 0
    qr_lines = [line for line in out.splitlines() if line and set(line) <= set("█▀▄ ")]
    assert len(qr_lines) > 10
    assert not any(set(line) <= set("01") for line in out.splitlines() if line)
    paid["done"] = False
    code_no_qr, _b, out_no_qr, _e = run(
        work, core, stdin=Answers([]), stdout_tty=True, json_mode=False, sleep=pay_while_waiting, no_qr=True
    )
    assert code_no_qr == 0
    assert not [line for line in out_no_qr.splitlines() if line and set(line) <= set("█▀▄ ")]


def test_try_1_3_qr_text_rebuilds_the_segno_matrix() -> None:
    invoice = "lnbc100n1p" + "q" * 200
    text = invoice_blocks(invoice)
    assert text is not None
    assert set(text) <= _BLOCKS
    matrix = segno.make(invoice.upper(), error="l").matrix
    size = len(matrix) + 4
    light = [[True] * size for _ in range(size)]
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            light[y + 2][x + 2] = not dark
    rebuilt: list[list[bool]] = []
    for line in text.splitlines():
        top = [char in "█▀" for char in line]
        bottom = [char in "█▄" for char in line]
        rebuilt.extend([top, bottom])
    assert rebuilt[:size] == light
    assert invoice_blocks("") is None
    assert invoice_blocks("x" * 4097) is None
    other = "not-a-bolt11-invoice"
    other_text = invoice_blocks(other)
    assert other_text is not None
    other_matrix = segno.make(other, error="m").matrix
    other_size = len(other_matrix) + 4
    other_light = [[True] * other_size for _ in range(other_size)]
    for y, row in enumerate(other_matrix):
        for x, dark in enumerate(row):
            other_light[y + 2][x + 2] = not dark
    other_rebuilt: list[list[bool]] = []
    for line in other_text.splitlines():
        other_rebuilt.extend([[char in "█▀" for char in line], [char in "█▄" for char in line]])
    assert other_rebuilt[:other_size] == other_light


def test_try_1_4_human_without_lud21_takes_the_preimage(core: Core, work: Path) -> None:
    def preimage() -> str:
        pending = [item for item in core.transport.requests if item.url.path.startswith("/v1/paywall/status/")]
        payment_hash = pending[-1].url.path.rsplit("/", 1)[1]
        return core.preimage(payment_hash) + "\n"

    stdin = Answers([preimage])
    code, _body, out, err = run(work, core, stdin=stdin, stdout_tty=True, json_mode=False)
    assert code == 0, out + err
    assert "does not advertise LUD-21 verify" in out
    assert "Paid. The proxy confirmed 10 sats" in out
    assert core.keys(work)[0]["revoked_at"] is not None
    cached = json.loads((work / ".satsgate" / "last-check.json").read_text(encoding="utf-8"))
    assert cached["lud21"] is False


def test_try_1_5_skipping_the_preimage_is_exit_0_without_a_guide(core: Core, work: Path) -> None:
    code, _body, out, err = run(work, core, stdin=Answers(["\n"]), stdout_tty=True, json_mode=False)
    assert code == 0, out + err
    assert "does not support payment checks (LUD-21)" in out
    assert "To open the Satsgate Dashboard, run:" in out
    assert core.keys(work)[0]["revoked_at"] is not None


def test_try_1_6_agent_no_wait_returns_the_invoice_and_keeps_the_macaroon_local(core: Core, work: Path) -> None:
    code, body, out, err = run(work, core, no_wait=True)
    assert code == 0, body
    assert body["status"] == "awaiting_payment"
    challenge = body["challenge"]
    assert set(challenge) == {"invoice", "payment_hash", "invoice_expires_at"}
    assert challenge["invoice"].startswith("lnmock10sats:")
    assert body["check_command"] == f"satsgate try --check {challenge['payment_hash']} --json"
    assert body["amount_sats"] == 10
    assert body["lud21"]["supported"] is False
    assert "lud21_not_supported" in body["warnings"]
    assert any("--preimage" in step for step in body["next_steps"])
    assert any("different wallet" in step for step in body["next_steps"])
    pending_path = _try_pending(work)
    pending = json.loads(pending_path.read_text(encoding="utf-8"))
    assert stat.S_IMODE(pending_path.stat().st_mode) == 0o600
    assert pending["payment_hash"] == challenge["payment_hash"]
    blob = out + err
    assert pending["macaroon"] not in blob
    assert core.account_key(work) not in blob
    assert core.keys(work)[0]["revoked_at"] is not None


def test_try_1_7_check_reads_pending_then_paid_with_the_preimage(core: Core, work: Path) -> None:
    _code, body, _out, _err = run(work, core, no_wait=True)
    payment_hash = body["challenge"]["payment_hash"]
    code, pending, _out, _err = run(work, core, check=payment_hash, lightning_address=None)
    assert code == 3
    assert pending["status"] == "preimage_required"
    assert pending["address_options"]["providers"] == guide.providers()["providers"]
    preimage = core.preimage(payment_hash)
    code, paid, out, err = run(work, core, check=payment_hash, preimage=preimage, lightning_address=None)
    assert code == 0, paid
    assert paid["status"] == "paid"
    assert preimage not in out + err
    code, wrong, _out, _err = run(work, core, check=payment_hash, preimage="00" * 32, lightning_address=None)
    assert code == 3
    assert wrong["status"] == "preimage_rejected"


def test_try_1_8_check_with_lud21_is_pending_then_paid(core: Core, work: Path, monkeypatch) -> None:
    paid = {"done": False}
    core.advertise_verify(monkeypatch, lambda: paid["done"])
    code, body, _out, _err = run(work, core, no_wait=True)
    assert code == 0
    assert body["lud21"]["supported"] is True
    payment_hash = body["challenge"]["payment_hash"]
    code, pending, _out, _err = run(work, core, check=payment_hash, lightning_address=None)
    assert code == 0
    assert pending["status"] == "pending"
    assert pending["retry_after_seconds"] == 5
    paid["done"] = True
    code, done, out, err = run(work, core, check=payment_hash, lightning_address=None)
    assert code == 0, done
    assert done["status"] == "paid"
    assert done["paid"]["origin_response"]["message"] == "Hello from behind the paywall."
    assert done["paid"]["unlocked"] is True and done["paid"]["already_unlocked"] is False
    assert done["paid"]["free_unlocks_left"] == 499
    headers = {"X-Api-Key": core.account_key(work)}
    assert core.http.get("/v1/client", headers=headers).json()["quota_remaining"] == 499
    assert all(item["revoked_at"] is not None for item in core.keys(work))
    checks = [item for item in core.transport.requests if item.url.path == f"/v1/paywall/status/{payment_hash}"]
    assert {dict(item.url.params)["charge"] for item in checks} == {"false"}
    pending = json.loads((_try_pending(work)).read_text(encoding="utf-8"))
    blob = out + err
    assert pending["macaroon"] not in blob
    assert core.account_key(work) not in blob
    assert "sgr_" not in blob
    assert pending["unlocked"]["origin_response"] == done["paid"]["origin_response"]
    assert stat.S_IMODE((_try_pending(work)).stat().st_mode) == 0o600


def test_try_1_9_agent_json_waits_when_lud21_is_on(core: Core, work: Path, monkeypatch) -> None:
    paid = {"done": False}

    async def pay_while_waiting(_seconds: float) -> None:
        paid["done"] = True

    core.advertise_verify(monkeypatch, lambda: paid["done"])
    code, body, _out, err = run(work, core, wait=True, sleep=pay_while_waiting)
    assert code == 0, body
    assert body["status"] == "paid"
    assert body["paid"]["origin_response"]["paid_sats"] == "10"
    assert body["paid"]["unlocked"] is True
    assert body["paid"]["already_unlocked"] is False
    assert body["paid"]["free_unlocks_left"] == 499
    invoice = json.loads(err)
    assert invoice["event"] == "invoice" and invoice["invoice"].startswith("lnmock10sats:")
    saved = json.loads((_try_pending(work)).read_text(encoding="utf-8"))
    assert saved["unlocked"]["origin_response"]["paid_sats"] == "10"
    assert saved["unlocked"]["free_unlocks_left"] == 499


def test_try_1_10_missing_address_is_exit_2_with_the_dated_guide(core: Core, work: Path) -> None:
    code, body, _out, _err = run(work, core, lightning_address=None)
    assert code == 2
    assert body["error"]["code"] == "missing_lightning_address"
    data = guide.providers()
    assert body["address_options"]["checked_on"] == data["checked_on"]
    assert body["address_options"]["providers"] == sorted(data["providers"], key=str.lower)
    assert any("--lightning-address" in step for step in body["next_steps"])
    assert core.transport.requests == []
    assert not (work / ".satsgate").exists()


def test_try_1_11_sats_out_of_range_is_usage_before_any_call(core: Core, work: Path) -> None:
    for value in (0, 1001):
        code, body, _out, _err = run(work, core, sats=value)
        assert code == 2
        assert body["error"]["code"] == "bad_sats"
    assert core.transport.requests == []


def test_try_1_12_payee_differs_needs_the_replace_flag(core: Core, work: Path) -> None:
    first, _body, _out, _err = run(work, core, no_wait=True)
    assert first == 0
    code, body, _out, _err = run(work, core, no_wait=True, lightning_address="other@pay.example")
    assert code == 3
    assert body["status"] == "payee_differs"
    assert "--replace-lightning-address" in body["error"]["message"]
    code, body, _out, _err = run(
        work, core, no_wait=True, lightning_address="other@pay.example", replace_lightning_address=True
    )
    assert code == 0, body
    assert body["payee_lightning_address"] == "other@pay.example"


def test_try_1_13_second_run_reuses_the_account_and_leaves_no_live_key(core: Core, work: Path) -> None:
    run(work, core, no_wait=True)
    code, body, _out, _err = run(work, core, no_wait=True, lightning_address=None)
    assert code == 0, body
    assert body["account"]["reused"] is True
    assert body["payee_lightning_address"] == ADDRESS
    assert core.keys(work, include_revoked=False) == []
    assert len(core.keys(work)) == 2


def test_try_1_14_failed_challenge_is_exit_1_and_still_revokes(core: Core, work: Path) -> None:
    inner = core.transport.async_transport

    class _Down(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/paywall/challenge":
                return httpx.Response(503, json={"ok": False, "error": "down"})
            return await inner.handle_async_request(request)

    core.transport.async_transport = _Down()
    code, body, _out, _err = run(work, core, no_wait=True)
    assert code == 1
    assert body["error"]["step"] == "challenge"
    assert body["challenge"] is None
    assert core.keys(work)[0]["revoked_at"] is not None


def test_try_1_15_expired_wait_is_exit_3_and_nothing_is_charged(core: Core, work: Path, monkeypatch) -> None:
    core.advertise_verify(monkeypatch, lambda: False)
    clock = {"now": 1_000.0}

    class _Time:
        @staticmethod
        def time() -> float:
            return clock["now"]

        @staticmethod
        def monotonic() -> float:
            return clock["now"]

    async def tick(_seconds: float) -> None:
        clock["now"] += 30

    monkeypatch.setattr("satsgate.trial.time", _Time)
    code, body, _out, _err = run(work, core, wait=True, sleep=tick, timeout=120)
    assert code == 3
    assert body["status"] == "expired"
    assert "Nothing was charged" in body["error"]["message"]
    assert core.keys(work)[0]["revoked_at"] is not None


def test_try_1_16_agent_mode_never_reads_stdin(core: Core, work: Path) -> None:
    code, body, _out, _err = run(work, core, stdin=Closed(), no_wait=True)
    assert code == 0, body


def test_try_1_17_rate_limited_signup_names_try(core: Core, work: Path) -> None:
    inner = core.transport

    class _Limited(httpx.BaseTransport):
        def __init__(self) -> None:
            self.requests = inner.requests
            self.async_transport = inner.async_transport

        def handle_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/accounts":
                return httpx.Response(429, json={"ok": False, "error": "rate_limited", "retry_after_seconds": 60})
            return inner.handle_request(request)

    core.transport = _Limited()
    code, body, _out, _err = run(work, core, no_wait=True)
    assert code == 4
    assert "satsgate try again" in body["error"]["message"]
    assert body["retry_after_seconds"] == 60


def test_try_1_18_files_are_owner_only(core: Core, work: Path) -> None:
    run(work, core, no_wait=True)
    if os.name == "nt":
        pytest.skip("POSIX modes")
    pending = _try_pending(work)
    assert pending.is_file()
    assert stat.S_IMODE(pending.stat().st_mode) == 0o600
    assert stat.S_IMODE(account_env().stat().st_mode) == 0o600
    last = work / ".satsgate" / "last-check.json"
    if last.exists():
        assert stat.S_IMODE(last.stat().st_mode) == 0o600


def test_try_1_19_ctrl_c_while_waiting_is_exit_130_and_revokes(core: Core, work: Path, monkeypatch) -> None:
    core.advertise_verify(monkeypatch, lambda: False)

    async def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    code, _body, out, _err = run(work, core, stdin=Answers([]), stdout_tty=True, json_mode=False, sleep=interrupt)
    assert code == 130
    assert "If you already paid, the sats are in your wallet." in out
    assert "If you already paid, confirm it with:" in out
    assert "try --check" in out and "--preimage" in out
    assert core.keys(work)[0]["revoked_at"] is not None


def test_try_1_20_rate_limited_poll_waits_instead_of_failing(core: Core, work: Path, monkeypatch) -> None:
    paid = {"done": False, "limited": 0}
    core.advertise_verify(monkeypatch, lambda: paid["done"])
    inner = core.transport.async_transport
    original = inner.handle_async_request

    async def limited_once(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/v1/paywall/status/") and dict(request.url.params).get("consume") == "true":
            if paid["limited"] == 0:
                paid["limited"] += 1
                return httpx.Response(429, json={"ok": False, "error": "rate_limited", "retry_after_seconds": 1})
        return await original(request)

    inner.handle_async_request = limited_once

    async def pay_later(_seconds: float) -> None:
        if paid["limited"]:
            paid["done"] = True

    code, body, _out, _err = run(work, core, wait=True, sleep=pay_later)
    assert code == 0, body
    assert paid["limited"] == 1
    assert body["status"] == "paid"


def test_try_1_21_no_wait_never_prompts_even_on_a_terminal(core: Core, work: Path) -> None:
    code, body, _out, _err = run(work, core, stdin=Answers([]), json_mode=False, no_wait=True)
    assert code == 0, body
    assert body["status"] == "awaiting_payment"


def _quota(core: Core, work: Path) -> int:
    headers = {"X-Api-Key": core.account_key(work)}
    return int(core.http.get("/v1/client", headers=headers).json()["quota_remaining"])


def _set_access_until(core: Core, payment_hash: str, when: int = 1) -> None:
    with sqlite3.connect(core.module.config.DB_PATH) as conn:
        conn.execute(
            "UPDATE paywall_challenges SET access_until = ? WHERE payment_hash = ?",
            (when, payment_hash),
        )


def _key_ids(core: Core, work: Path) -> list[int]:
    return [int(item["id"]) for item in core.keys(work)]


def test_try_1_22_repeat_check_after_unlock_does_not_debit_again(core: Core, work: Path, monkeypatch) -> None:
    core.advertise_verify(monkeypatch, lambda: True)
    _code, body, _out, _err = run(work, core, no_wait=True)
    payment_hash = body["challenge"]["payment_hash"]
    code, first, _out, _err = run(work, core, check=payment_hash, lightning_address=None)
    assert code == 0, first
    ids = _key_ids(core, work)
    for _ in range(2):
        code, again, out, err = run(work, core, check=payment_hash, lightning_address=None)
        assert code == 0, again
        assert again["status"] == "paid"
        assert again["paid"]["already_unlocked"] is True
        assert again["paid"]["unlocked"] is True
        assert again["paid"]["origin_response"] == first["paid"]["origin_response"]
        assert again["paid"]["free_unlocks_left"] == 499
        blob = out + err
        assert json.loads((_try_pending(work)).read_text(encoding="utf-8"))["macaroon"] not in blob
        assert core.account_key(work) not in blob
        assert "sgr_" not in blob
    assert _quota(core, work) == 499
    assert _key_ids(core, work) == ids


def test_try_1_23_check_without_saved_response_still_reports_unlocked(core: Core, work: Path, monkeypatch) -> None:
    core.advertise_verify(monkeypatch, lambda: True)
    _code, body, _out, _err = run(work, core, no_wait=True)
    payment_hash = body["challenge"]["payment_hash"]
    path = _try_pending(work)
    before = path.read_text(encoding="utf-8")
    run(work, core, check=payment_hash, lightning_address=None)
    path.write_text(before, encoding="utf-8")
    code, again, _out, _err = run(work, core, check=payment_hash, lightning_address=None)
    assert code == 0, again
    assert again["paid"]["already_unlocked"] is True
    assert again["paid"]["origin_response"] is None
    assert again["paid"]["free_unlocks_left"] is None
    assert "origin_response_not_saved" in again["warnings"]
    assert _quota(core, work) == 499


def test_try_1_24_preimage_check_unlocks_and_debits_once(core: Core, work: Path) -> None:
    _code, body, _out, _err = run(work, core, no_wait=True)
    payment_hash = body["challenge"]["payment_hash"]
    preimage = core.preimage(payment_hash)
    code, paid, out, err = run(work, core, check=payment_hash, preimage=preimage, lightning_address=None)
    assert code == 0, paid
    assert paid["paid"]["origin_response"]["message"] == "Hello from behind the paywall."
    assert paid["paid"]["unlocked"] is True and paid["paid"]["already_unlocked"] is False
    blob = out + err
    assert preimage not in blob
    assert core.account_key(work) not in blob
    assert "sgr_" not in blob
    forwarded = [
        item
        for item in core.transport.async_transport.core_requests
        if preimage in (item.headers.get("authorization") or "")
    ]
    assert forwarded
    assert any(item.url.path == "/v1/paywall/verify" for item in forwarded)
    ids = _key_ids(core, work)
    code, again, _out, _err = run(work, core, check=payment_hash, preimage=preimage, lightning_address=None)
    assert code == 0, again
    assert again["paid"]["already_unlocked"] is True
    assert again["paid"]["origin_response"] == paid["paid"]["origin_response"]
    assert _quota(core, work) == 499
    assert _key_ids(core, work) == ids


def test_try_1_25_human_check_prints_the_unlock_lines(core: Core, work: Path, monkeypatch) -> None:
    core.advertise_verify(monkeypatch, lambda: True)
    _code, body, _out, _err = run(work, core, no_wait=True)
    payment_hash = body["challenge"]["payment_hash"]
    code, parsed, out, err = run(
        work, core, stdin=Answers([]), stdout_tty=True, json_mode=False, check=payment_hash, lightning_address=None
    )
    assert code == 0, out + err
    assert parsed is None
    assert "Paid. The proxy confirmed 10 sats to merchant@pay.example and unlocked GET /hello." in out
    assert 'The demo origin answered: {"message": "Hello from behind the paywall.", "paid_sats": "10"}' in out
    assert "Free unlocks left this month: 499." in out
    assert "This payment was already unlocked" not in out
    assert "Next: on the machine where your project will run, put the same paywall in front of your API or MCP server:" in out
    assert "cd your-project-folder" in out
    assert "&&" not in out
    assert out.splitlines()[-1].startswith("To open the Satsgate Dashboard, run:")
    code, _parsed, again, _err = run(
        work, core, stdin=Answers([]), stdout_tty=True, json_mode=False, check=payment_hash, lightning_address=None
    )
    assert code == 0, again
    assert "Paid. The proxy confirmed 10 sats to merchant@pay.example and unlocked GET /hello." in again
    assert "Hello from behind the paywall." in again
    assert "Free unlocks left this month: 499." in again
    assert "This payment was already unlocked. Nothing more was taken." in again
    assert _quota(core, work) == 499


def test_try_1_26_pending_check_mints_no_key_and_does_not_debit(core: Core, work: Path, monkeypatch) -> None:
    core.advertise_verify(monkeypatch, lambda: False)
    code, body, _out, _err = run(work, core, no_wait=True)
    assert code == 0, body
    payment_hash = body["challenge"]["payment_hash"]
    before = _key_ids(core, work)
    code, pending, out, err = run(work, core, check=payment_hash, lightning_address=None)
    assert code == 0, pending
    assert pending["status"] == "pending"
    assert pending["retry_after_seconds"] == 5
    assert pending["paid"] is None
    assert _key_ids(core, work) == before
    assert _quota(core, work) == 500
    assert "sgr_" not in out + err


def test_try_1_27_expired_check_is_unchanged_and_mints_no_key(core: Core, work: Path, monkeypatch) -> None:
    core.advertise_verify(monkeypatch, lambda: False)
    code, body, _out, _err = run(work, core, no_wait=True)
    assert code == 0, body
    payment_hash = body["challenge"]["payment_hash"]
    path = _try_pending(work)
    pending = json.loads(path.read_text(encoding="utf-8"))
    pending["invoice_expires_at"] = int(time.time()) - 5
    path.write_text(json.dumps(pending) + "\n", encoding="utf-8")
    before = _key_ids(core, work)
    code, expired, _out, _err = run(work, core, check=payment_hash, lightning_address=None)
    assert code == 3, expired
    assert expired["status"] == "expired"
    assert "Nothing was charged" in expired["error"]["message"]
    assert _key_ids(core, work) == before
    assert _quota(core, work) == 500


def test_try_1_28_old_try_file_unlocks_after_a_confirm_only_read(core: Core, work: Path, monkeypatch) -> None:
    paid = {"done": False}
    core.advertise_verify(monkeypatch, lambda: paid["done"])
    _code, body, _out, _err = run(work, core, no_wait=True)
    payment_hash = body["challenge"]["payment_hash"]
    path = _try_pending(work)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert "unlocked" not in stored
    paid["done"] = True
    confirmed = core.http.get(
        f"/v1/paywall/status/{payment_hash}",
        params={"expected_resource": stored["resource"], "consume": "false", "charge": "false"},
        headers={"X-Api-Key": core.account_key(work), "Authorization": f"L402 {stored['macaroon']}"},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["ok"] is True
    assert _quota(core, work) == 500
    paid["done"] = False
    code, done, out, err = run(work, core, check=payment_hash, lightning_address=None)
    assert code == 0, done
    assert done["paid"]["origin_response"]["message"] == "Hello from behind the paywall."
    assert done["paid"]["unlocked"] is True and done["paid"]["already_unlocked"] is False
    assert done["paid"]["free_unlocks_left"] == 499
    assert _quota(core, work) == 499
    assert stored["macaroon"] not in out + err
    assert all(item["revoked_at"] is not None for item in core.keys(work))


def test_try_1_29_confirmed_payment_past_the_window_is_not_unlocked(core: Core, work: Path, monkeypatch) -> None:
    paid = {"done": False}
    core.advertise_verify(monkeypatch, lambda: paid["done"])
    _code, body, _out, _err = run(work, core, no_wait=True)
    payment_hash = body["challenge"]["payment_hash"]
    stored = json.loads((_try_pending(work)).read_text(encoding="utf-8"))
    paid["done"] = True
    confirmed = core.http.get(
        f"/v1/paywall/status/{payment_hash}",
        params={"expected_resource": stored["resource"], "consume": "false", "charge": "false"},
        headers={"X-Api-Key": core.account_key(work), "Authorization": f"L402 {stored['macaroon']}"},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["ok"] is True
    _set_access_until(core, payment_hash)
    before = _key_ids(core, work)
    code, again, out, err = run(work, core, check=payment_hash, lightning_address=None)
    assert code == 3, again
    assert again["status"] == "expired"
    assert again["error"]["code"] == "unlock_window_ended"
    assert again["error"]["message"] == (
        "This payment was confirmed but not unlocked within its access window. "
        "The sats are in your wallet. Run satsgate try again."
    )
    assert again["paid"] is None
    assert _key_ids(core, work) == before
    assert _quota(core, work) == 500
    assert stored["macaroon"] not in out + err


def test_try_1_30_unlocked_payment_past_the_window_stays_already_unlocked(core: Core, work: Path, monkeypatch) -> None:
    core.advertise_verify(monkeypatch, lambda: True)
    _code, body, _out, _err = run(work, core, no_wait=True)
    payment_hash = body["challenge"]["payment_hash"]
    code, first, _out, _err = run(work, core, check=payment_hash, lightning_address=None)
    assert code == 0, first
    saved = first["paid"]["origin_response"]
    _set_access_until(core, payment_hash)
    ids = _key_ids(core, work)
    code, again, out, err = run(work, core, check=payment_hash, lightning_address=None)
    assert code == 0, again
    assert again["status"] == "paid"
    assert again["paid"]["already_unlocked"] is True
    assert again["paid"]["unlocked"] is True
    assert again["paid"]["origin_response"] == saved
    assert again["paid"]["seconds"] is None
    assert _quota(core, work) == 499
    assert _key_ids(core, work) == ids
    assert json.loads((_try_pending(work)).read_text(encoding="utf-8"))["macaroon"] not in out + err


def test_try_1_31_interactive_quota_failure_sets_free_unlocks_left_null(core: Core, work: Path, monkeypatch) -> None:
    paid = {"done": False}

    async def pay_while_waiting(_seconds: float) -> None:
        paid["done"] = True

    core.advertise_verify(monkeypatch, lambda: paid["done"])
    inner = core.transport
    original = inner.handle_request
    seen = {"n": 0}

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/client":
            seen["n"] += 1
            if seen["n"] > 1:
                return httpx.Response(503, json={"ok": False, "error": "down"})
        return original(request)

    inner.handle_request = handle
    code, body, _out, _err = run(work, core, wait=True, sleep=pay_while_waiting)
    assert code == 0, body
    assert seen["n"] > 1
    assert body["status"] == "paid"
    assert body["paid"]["free_unlocks_left"] is None
    assert body["paid"]["unlocked"] is True
    assert body["paid"]["already_unlocked"] is False
    assert body["paid"]["origin_response"]["message"] == "Hello from behind the paywall."
    assert set(body["paid"]) == {"seconds", "origin_response", "unlocked", "already_unlocked", "free_unlocks_left"}
    assert _quota(core, work) == 499


def test_try_1_10b_missing_address_fix_is_runnable_and_keeps_flags(core: Core, work: Path) -> None:
    code, body, _out, _err = run(
        work, core, lightning_address=None, sats=25, no_wait=True, accept_terms=True, no_qr=True, timeout=30
    )
    assert code == 2 and body["error"]["code"] == "missing_lightning_address"
    assert body["error"]["message"] == "A Lightning Address is required. Pass --lightning-address."
    fix = body["error"]["fix"]
    assert fix.startswith("satsgate try --json")
    assert "--lightning-address you@wallet.example" in fix
    assert "--sats 25" in fix and "--no-wait" in fix and "--accept-terms" in fix and "--no-qr" in fix and "--timeout 30" in fix
    assert "lightning-address None" not in fix and fix.count("lightning-address") == 1
    assert core.transport.requests == []
    assert not (work / ".satsgate").exists()


def test_try_1_10c_invalid_address_fix_does_not_echo_the_bad_value(core: Core, work: Path) -> None:
    code, body, _out, _err = run(work, core, lightning_address="4", sats=25, accept_terms=True)
    assert code == 2 and body["error"]["code"] == "invalid_lightning_address"
    assert body["error"]["message"] == "Lightning Address is not a user@domain name."
    fix = body["error"]["fix"]
    assert "lightning-address 4" not in fix and " 4" not in fix.split("lightning-address")[-1][:4]
    assert "--lightning-address you@wallet.example" in fix
    assert "--sats 25" in fix and "--accept-terms" in fix
    assert "--no-wait" not in fix  # not passed
    assert core.transport.requests == []
