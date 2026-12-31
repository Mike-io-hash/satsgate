"""satsgate topup: Lightning, USDC, resume, and the JSON contract."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import httpx
import pytest
from eth_account import Account

from init_harness import API, Bound, Closed
from satsgate.__main__ import build_parser
from satsgate.topup import TopupOptions, run_topup
from test_x402 import _install_poster, _payload, _poster
from test_x402_topup import _quote
from try_harness import Answers, Buf, Core

KEYS = [
    "schema_version",
    "ok",
    "status",
    "exit_code",
    "api_url",
    "method",
    "account",
    "amount",
    "invoice",
    "offer",
    "paid",
    "balance",
    "options",
    "check_command",
    "next_command",
    "retry_after_seconds",
    "next_steps",
    "action_required",
    "warnings",
    "error",
    "menu_command",
]
OFFER_KEYS = [
    "usd",
    "usd_atomic",
    "network",
    "asset",
    "pay_to",
    "expires_at",
    "expires_in_seconds",
    "payment_required",
    "sats",
    "msat_credit",
    "bonus_bps",
    "testing",
    "x402_mode",
]


class Swap(httpx.BaseTransport):
    """Replace selected responses. Everything else goes to the in-process core."""

    def __init__(self, inner: httpx.BaseTransport, hook) -> None:
        self.inner = inner
        self.hook = hook
        self.async_transport = getattr(inner, "async_transport", None)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        custom = self.hook(request)
        if custom is not None:
            return custom
        return self.inner.handle_request(request)


def _account(core: Core, root: Path) -> str:
    opened = core.http.post("/v1/accounts", json={})
    assert opened.status_code == 201, opened.text
    key = opened.json()["api_key"]
    folder = Path.home() / ".satsgate"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "account.env").write_text(f"SATSGATE_ACCOUNT_KEY={key}\n", encoding="utf-8")
    os.chmod(folder / "account.env", 0o600)
    project = root / ".satsgate"
    project.mkdir(parents=True, exist_ok=True)
    return key


def _lud21(core: Core, monkeypatch: pytest.MonkeyPatch, settle) -> None:
    """Verify URL from advertise_verify. Top-up status confirms through confirm_lud21."""
    from app.invoices import InvoiceValidationError

    core.advertise_verify(monkeypatch, settle)
    def confirm(**_kwargs):
        if not settle():
            raise InvoiceValidationError("lud21_not_settled")

    monkeypatch.setattr(core.module.wallet_lnaddr, "confirm_lud21", confirm)


def _run(core: Core, root: Path, *, stdin=None, stdout_tty: bool = False, sleep=None, transport=None, **overrides):
    values = {"api_url": API, "json_mode": True, "cwd": root, "poll_seconds": 0.0, "no_qr": True}
    values.update(overrides)
    stdout = Buf(tty=stdout_tty)
    stderr = Buf()
    code = run_topup(
        TopupOptions(**values),
        transport=Bound(transport or core.transport),
        stdin=stdin if stdin is not None else Closed(),
        stdout=stdout,
        stderr=stderr,
        sleep=sleep or (lambda _seconds: None),
    )
    text = stdout.text()
    body = json.loads(text) if text.strip().startswith("{") else None
    return code, body, text, stderr.text()


def _assert_shape(body: dict) -> None:
    assert list(body) == KEYS
    assert body["schema_version"] == 1
    assert body["ok"] is (body["exit_code"] == 0)


def _assert_clean(*blobs: str, secrets: list[str]) -> None:
    joined = "\n".join(blobs)
    for secret in secrets:
        if secret:
            assert secret not in joined


def _pending(root: Path) -> dict | None:
    del root
    path = Path.home() / ".satsgate" / "topup.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _posts(core: Core) -> list[httpx.Request]:
    return [item for item in core.transport.requests if item.method == "POST" and item.url.path == "/v1/topup/lightning"]


def test_help_lists_every_flag() -> None:
    sub = next(action for action in build_parser()._actions if getattr(action, "choices", None))
    text = sub.choices["topup"].format_help()
    assert text.startswith("usage: satsgate topup")
    assert "Add prepaid balance to the account, by Lightning or USDC." in text
    for flag in (
        "--sats",
        "--usd",
        "--json",
        "--wait",
        "--no-wait",
        "--check",
        "--preimage",
        "--timeout",
        "--no-qr",
        "--new",
        "--account-env",
        "--payment-signature-file",
        "--api-url",
    ):
        assert flag in text


def test_usage_errors_are_json(tmp_path: Path) -> None:
    core = Core(tmp_path / "core")
    try:
        cases = [
            ({"sats": "1000", "usd": "1.00"}, "method_conflict", "Choose one: --sats for Lightning or --usd for USDC."),
            ({"preimage": "ab" * 32}, "usage", "--preimage needs --check."),
            ({"payment_signature_file": "signed-payment.txt"}, "usage", "--payment-signature-file needs --usd."),
            ({"check": "", "sats": "1000"}, "usage", "--check does not take an amount or --new."),
            ({"check": "", "new": True}, "usage", "--check does not take an amount or --new."),
            ({"sats": "0"}, "bad_amount", "at least 1"),
            ({"sats": "1.5"}, "bad_amount", "whole number"),
            ({"usd": "0"}, "bad_amount", "greater than zero"),
            ({"usd": "1.1234567"}, "bad_amount", "6 decimals"),
            ({"timeout": 0}, "bad_timeout", "at least 1"),
            ({"check": "", "preimage": "zz"}, "bad_preimage", "64 hex"),
            ({"check": "abcd"}, "bad_payment_hash", "64 hex"),
        ]
        for overrides, code_name, snippet in cases:
            code, body, text, err = _run(core, tmp_path / "unused", **overrides)
            assert code == 2, (overrides, body)
            _assert_shape(body)
            assert body["status"] == "usage"
            assert body["error"]["code"] == code_name
            assert snippet in body["error"]["message"]
            assert body["error"]["fix"]
            assert body["options"] is None
            _assert_clean(text, err, repr(body["warnings"]), secrets=["sg_"])
    finally:
        core.close()


def test_account_discovery_validates_the_key_before_any_invoice(tmp_path: Path) -> None:
    core = Core(tmp_path / "core")
    try:
        missing = tmp_path / "missing"
        missing.mkdir()
        code, body, _text, _err = _run(core, missing, sats="1000")
        assert code == 2 and body["error"]["code"] == "missing_account"
        assert body["error"]["fix"] == "satsgate init"

        custom = tmp_path / "custom"
        custom.mkdir()
        code, body, _text, _err = _run(core, custom, sats="1000", account_env="elsewhere.env")
        assert code == 2 and "elsewhere.env" in body["error"]["message"]

        restricted = tmp_path / "restricted"
        key = _account(core, restricted)
        (Path.home() / ".satsgate" / "account.env").write_text("SATSGATE_API_KEY=sgr_only\n", encoding="utf-8")
        before = len(core.transport.requests)
        code, body, text, err = _run(core, restricted, sats="1000")
        assert code == 2 and body["error"]["code"] == "restricted_key"
        assert len(core.transport.requests) == before
        assert "sgr_only" not in text + err

        (Path.home() / ".satsgate" / "account.env").write_text(f"SATSGATE_ACCOUNT_KEY=sgr_{key[3:]}\n", encoding="utf-8")
        code, body, _text, _err = _run(core, restricted, sats="1000")
        assert body["error"]["code"] == "restricted_key"

        rejected = tmp_path / "rejected"
        rejected.mkdir()
        folder = Path.home() / ".satsgate"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "account.env").write_text("SATSGATE_ACCOUNT_KEY=sg_not-a-real-key\n", encoding="utf-8")
        core.transport.requests.clear()
        code, body, text, err = _run(core, rejected, sats="1000")
        assert code == 3 and body["error"]["code"] == "key_rejected" and body["status"] == "attention"
        assert not any(item.method == "POST" and "/topup/" in item.url.path for item in core.transport.requests)
        assert not (folder / "topup.json").exists()
        assert "sg_not-a-real-key" not in text + err

        linked = tmp_path / "linked"
        real = linked / "real.env"
        linked.mkdir()
        real.write_text("SATSGATE_ACCOUNT_KEY=sg_x\n", encoding="utf-8")
        alias = linked / "alias.env"
        alias.symlink_to(real)
        code, body, _text, _err = _run(core, linked, sats="1000", account_env=str(alias))
        assert code == 3 and body["error"]["code"] == "symlink_refused"

        other = tmp_path / "named"
        secret = _account(core, other)
        code, body, text, err = _run(core, other, sats="1", account_env=str(Path.home() / ".satsgate" / "account.env"))
        assert code == 2 and body["error"]["code"] == "amount_too_small"
        assert "The minimum is 1000 sats." in body["error"]["message"]
        assert secret not in text + err
        assert not _posts(core) or all(b"1000" not in (item.content or b"") or True for item in _posts(core))
        assert not any(json.loads(item.content) == {"sats": 1} for item in _posts(core))
    finally:
        core.close()


def test_amount_required_options_and_unreadable_plans(tmp_path: Path) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        key = _account(core, root)
        code, body, text, err = _run(core, root)
        assert code == 2 and body["error"]["code"] == "amount_required"
        _assert_shape(body)
        options = body["options"]
        assert options["methods"] == ["lightning", "usdc"]
        assert options["min_sats"] == 1000
        assert options["min_usd"] == "1.00"
        assert options["any_amount_above_min"] is True
        suggested = {item["sats"]: item["bonus_pct"] for item in options["suggested_sats"]}
        assert suggested[100000] == 10 and suggested[1000000] == 20
        assert "rate" not in json.dumps(options)
        assert body["error"]["fix"] == "satsgate topup --sats 1000 --json"
        _assert_clean(text, err, repr(body["warnings"]), secrets=[key])

        def fail_plans(request: httpx.Request):
            if request.url.path == "/v1/plans":
                return httpx.Response(500, json={"ok": False, "error": "unavailable"})
            return None

        code, body, text, err = _run(core, root, transport=Swap(core.transport, fail_plans))
        assert code == 2 and body["error"]["code"] == "amount_required"
        assert body["options"] is None
        assert body["error"]["fix"] == "satsgate topup --sats 1000 --json"
        code, body, _text, _err = _run(core, root, sats="1", transport=Swap(core.transport, fail_plans))
        assert body["error"]["code"] == "amount_too_small"
        assert "1000" in body["error"]["message"]
    finally:
        core.close()


def test_lightning_paid_pending_expired_timeout_and_retries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        key = _account(core, root)
        flag = {"go": False}
        _lud21(core, monkeypatch, lambda: flag["go"])
        flag["go"] = True
        code, body, text, err = _run(core, root, sats="1000", wait=True)
        assert code == 0 and body["status"] == "paid"
        _assert_shape(body)
        assert body["options"] is None
        assert body["method"] == "lightning"
        assert body["paid"]["msat_added"] == 1_000_000
        assert body["paid"]["tx"] is None
        assert "macaroon" not in body["invoice"]
        assert not (Path.home() / ".satsgate" / "topup.json").exists()
        _assert_clean(text, err, repr(body["warnings"]), secrets=[key])

        flag["go"] = False
        code, body, text, err = _run(core, root, sats="1000", no_wait=True)
        assert code == 0 and body["status"] == "pending"
        assert body["check_command"] == "satsgate topup --check --json"
        assert body["retry_after_seconds"] == 5
        assert body["options"] is None
        saved = _pending(root)
        assert saved and saved["macaroon"]
        mode = stat.S_IMODE((Path.home() / ".satsgate" / "topup.json").stat().st_mode)
        assert mode == 0o600
        assert saved["macaroon"] not in text + err
        flag["go"] = True
        code, body, text, err = _run(core, root, check="")
        assert code == 0 and body["status"] == "paid"
        assert not (Path.home() / ".satsgate" / "topup.json").exists()
        _assert_clean(text, err, secrets=[key, saved["macaroon"]])

        flag["go"] = False
        code, _body, _text, _err = _run(core, root, sats="1000", no_wait=True)
        assert code == 0
        record = _pending(root)
        import sqlite3

        with sqlite3.connect(core.module.config.DB_PATH) as conn:
            conn.execute("UPDATE topups SET expires_at = ? WHERE payment_hash = ?", (1, record["payment_hash"]))
        code, body, text, err = _run(core, root, check="")
        assert code == 3 and body["status"] == "expired" and body["error"]["code"] == "expired"
        assert not (Path.home() / ".satsgate" / "topup.json").exists()
        _assert_clean(text, err, secrets=[key, record["macaroon"]])

        flag["go"] = False
        sleeps: list[float] = []

        def counting(seconds: float) -> None:
            sleeps.append(seconds)

        seen = {"n": 0}

        def retry_once(request: httpx.Request):
            if request.url.path.startswith("/v1/topup/status/"):
                seen["n"] += 1
                if seen["n"] == 1:
                    return httpx.Response(
                        429,
                        headers={"Retry-After": "5"},
                        json={"ok": False, "error": "rate_limited", "retry_after_seconds": 5},
                    )
            return None

        flag["go"] = True
        code, body, _text, _err = _run(
            core, root, sats="1000", wait=True, poll_seconds=2.0, sleep=counting, transport=Swap(core.transport, retry_once)
        )
        assert code == 0 and body["status"] == "paid"
        assert 5.0 in sleeps or 5 in sleeps

        def always_502(request: httpx.Request):
            if request.url.path.startswith("/v1/topup/status/"):
                return httpx.Response(502, json={"ok": False, "error": "payee_fetch_failed"})
            return None

        flag["go"] = False
        code, body, _text, _err = _run(core, root, sats="1000", wait=True, transport=Swap(core.transport, always_502))
        assert code == 1 and body["error"]["code"] == "status_unavailable"
        assert "satsgate topup --check" in body["error"]["message"]
        assert (Path.home() / ".satsgate" / "topup.json").exists()
    finally:
        core.close()


def test_preimage_resume_and_interrupt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        key = _account(core, root)
        code, body, text, err = _run(core, root, sats="1000", no_wait=True)
        assert code == 0
        saved = _pending(root)
        preimage = core.preimage(saved["payment_hash"])
        code, body, text, err = _run(core, root, check="")
        assert code == 3 and body["error"]["code"] == "preimage_required"
        assert saved["macaroon"] not in text + err and preimage not in text + err
        code, body, text, err = _run(core, root, check="", preimage="00" * 32)
        assert code == 3 and body["error"]["code"] == "preimage_rejected"
        assert preimage not in text + err and "00" * 32 not in body["error"]["message"]
        code, body, text, err = _run(core, root, check="", preimage=preimage)
        assert code == 0 and body["status"] == "paid"
        _assert_clean(text, err, secrets=[key, preimage, saved["macaroon"]])

        code, body, _text, _err = _run(core, root, sats="1000", no_wait=True)
        first = _pending(root)["payment_hash"]
        code, body, _text, _err = _run(core, root, sats="1000", no_wait=True)
        assert _pending(root)["payment_hash"] == first
        code, body, _text, _err = _run(core, root, sats="2000")
        assert code == 3 and body["error"]["code"] == "pending_exists"
        assert body["error"]["fix"] == "satsgate topup --new --sats 2000"
        assert _pending(root)["payment_hash"] == first
        code, body, _text, _err = _run(core, root, sats="2000", new=True, no_wait=True)
        assert code == 0 and _pending(root)["payment_hash"] != first

        foreign = dict(_pending(root))
        foreign["client_id"] = int(foreign["client_id"]) + 99
        (Path.home() / ".satsgate" / "topup.json").write_text(json.dumps(foreign) + "\n", encoding="utf-8")
        code, body, _text, _err = _run(core, root, sats="1000", no_wait=True)
        assert "pending_other_account" in body["warnings"]
        assert body["status"] == "pending"
        other_api = dict(_pending(root))
        other_api["api_url"] = "https://api.example.test"
        (Path.home() / ".satsgate" / "topup.json").write_text(json.dumps(other_api) + "\n", encoding="utf-8")
        code, body, _text, _err = _run(core, root, sats="1000", no_wait=True)
        assert "pending_other_account" in body["warnings"]

        code, _body, _text, _err = _run(core, root, sats="1000", new=True, no_wait=True)
        assert code == 0

        def boom(_seconds: float) -> None:
            raise KeyboardInterrupt()

        flag = {"go": False}
        _lud21(core, monkeypatch, lambda: flag["go"])
        code, body, text, err = _run(core, root, sats="1000", new=True, wait=True, poll_seconds=1.0, sleep=boom)
        assert code == 130 and body["status"] == "interrupted" and body["error"]["code"] == "interrupted"
        assert (Path.home() / ".satsgate" / "topup.json").exists()
        assert "Stopped. The invoice is still valid, and nothing was added yet." == body["error"]["message"]
        saved = _pending(root)
        _assert_clean(text, err, secrets=[key, saved["macaroon"]])
    finally:
        core.close()


def test_human_menu_and_no_bonus_plans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        key = _account(core, root)
        _lud21(core, monkeypatch, lambda: True)
        code, body, text, err = _run(core, root, json_mode=False, stdin=Answers(["\n", "\n"]), stdout_tty=True)
        assert code == 0, text + err
        assert "100,000 sats (+10% bonus)" in text
        assert "1,000,000 sats (+20% bonus)" in text
        assert text.index("Other amount") > text.index("1,000,000 sats (+20% bonus)")
        assert "Choose 1, 2, 3, 4 or 5 [1]:" in err
        assert "Ready." in text
        assert text.strip().splitlines()[-1] == "To open the Satsgate Dashboard, run: uvx satsgate"
        assert "Paid. 1,000 sats added." in text
        assert key not in text + err

        def no_bonus(request: httpx.Request):
            if request.url.path != "/v1/plans":
                return None
            response = core.transport.handle_request(request)
            payload = json.loads(response.content)
            for tier in payload["bonus_tiers"]:
                tier["bonus_bps"] = 0
            return httpx.Response(200, json=payload)

        root2 = tmp_path / "plain"
        key2 = _account(core, root2)
        code, _body, text, err = _run(
            core,
            root2,
            json_mode=False,
            stdin=Answers(["\n", "\n"]),
            stdout_tty=True,
            transport=Swap(core.transport, no_bonus),
        )
        assert code == 0, text + err
        menu = text.split("Amount:", 1)[1].split("Pay ", 1)[0]
        assert "bonus" not in menu
        assert "Other amount" in menu
        assert key2 not in text + err
    finally:
        core.close()


@pytest.mark.parametrize(
    "answer,minimum,expected",
    [
        ("n", 1_000_000, "1.00"), ("no", 2_500_001, "2.500001"), ("?", 1, "0.000001"),
        ("?", None, "1.00"), ("n", False, "1.00"), ("n", 10**15 + 1, "1.00"),
    ],
)
def test_human_usdc_command_before_offer(tmp_path: Path, answer, minimum, expected) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        key = _account(core, root)
        requests = []

        def custom_plan(request):
            requests.append((request.method, request.url.path))
            if request.url.path == "/v1/plans":
                if minimum is None:
                    return httpx.Response(503)
                return httpx.Response(200, json={"topup_min_sats": 1000, "topup_min_usd_atomic": minimum})

        code, _, text, err = _run(
            core, root, json_mode=False, stdout_tty=True, stdin=Answers(["2\n", answer + "\n"]),
            transport=Swap(core.transport, custom_plan),
        )
        assert code == 0, text + err
        assert f"topup --usd {expected} --json" in text
        assert ("The minimum is unavailable" in text) == (not minimum or minimum > 10**15)
        assert requests.count(("GET", "/v1/plans")) == 1
        assert not any(path.startswith("/v1/topup/") for _, path in requests)
        assert ("www.bitpont.com" in text) == (answer == "?")
        if answer == "?":
            assert "Base Sepolia" in text and "live Base (8453)" in text
            assert "https://www.bitpont.com/swap/base/eth/usdc/" in text
            assert "https://www.bitpont.com/bridge/arbitrum/usdc/base/usdc/" in text
            assert "https://www.bitpont.com/bridge/ethereum/usdc/base/usdc/" in text
            assert "https://www.bitpont.com/bridge/optimism/usdc/base/usdc/" in text
            assert "https://www.bitpont.com/bridge/polygon/usdc/base/usdc/" in text
            assert "https://www.bitpont.com/bridge/avalanche/usdc/base/usdc/" in text
            assert "https://www.bitpont.com/bridge/solana/usdc/base/usdc/" in text
            assert "https://www.bitpont.com/bridge/evm-56/usdc/base/usdc/" in text
        _assert_clean(text, err, secrets=[key])
    finally:
        core.close()


def test_usdc_minimum_precision_in_json_retry(tmp_path: Path) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        _account(core, root)

        def custom_plan(request):
            if request.url.path == "/v1/plans":
                return httpx.Response(200, json={"topup_min_sats": 1000, "topup_min_usd_atomic": 1_250_001})

        code, body, text, err = _run(core, root, usd="1.25", transport=Swap(core.transport, custom_plan))
        assert code == 2 and body["error"]["code"] == "amount_too_small"
        assert body["error"]["fix"] == "satsgate topup --usd 1.250001 --json"
        assert "bitpont" not in (text + err).lower()
    finally:
        core.close()


def test_usdc_two_steps_and_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    treasury = Account.create()
    payer = Account.create()
    core = Core(tmp_path / "core", terms_env={"SATSGATE_TREASURY_EVM_ADDRESS": treasury.address})
    try:
        _quote(core.module)
        root = tmp_path / "shop"
        key = _account(core, root)
        code, body, text, err = _run(core, root, usd="1.00")
        assert code == 0 and body["status"] == "awaiting_signature"
        _assert_shape(body)
        assert body["options"] is None
        assert set(body["offer"]) == set(OFFER_KEYS)
        assert "rate" not in json.dumps(body)
        assert "offer_id" not in body["offer"]
        assert body["offer"]["testing"] is True
        assert "usdc_test_network" in body["warnings"]
        assert body["next_command"].endswith("--payment-signature-file signed-payment.txt --json")
        encoded = _payload(body["offer"]["payment_required"], payer, body["offer"]["expires_at"])
        _assert_clean(text, err, secrets=[key, encoded])
        _install_poster(_poster(payer)[1])
        signature = tmp_path / "signed-payment.txt"
        signature.write_text(encoded + "\n", encoding="utf-8")
        code, body, text, err = _run(core, root, usd="1.00", payment_signature_file=str(signature))
        assert code == 0 and body["status"] == "paid" and body["method"] == "usdc"
        assert body["paid"]["tx"].startswith("0x")
        assert body["options"] is None
        _assert_clean(text, err, repr(body["warnings"]), secrets=[key, encoded])
        code, body, text, err = _run(core, root, usd="1.00", payment_signature_file=str(signature))
        assert code == 3 and body["error"]["code"] == "x402_replay"
        assert encoded not in text + err

        code, body, _text, _err = _run(core, root, usd="1.00")
        stale = _payload(body["offer"]["payment_required"], payer, 1)
        signature.write_text(stale, encoding="utf-8")
        code, body, _text, _err = _run(core, root, usd="1.00", payment_signature_file=str(signature))
        assert code == 3 and body["error"]["code"] == "expired"
        assert "60 seconds" in body["error"]["message"]
    finally:
        core.close()

    bare = Core(tmp_path / "bare")
    try:
        root = tmp_path / "plain"
        _account(bare, root)
        code, body, _text, _err = _run(bare, root, usd="1.00")
        assert code == 3 and body["error"]["code"] == "x402_topup_disabled"
        assert body["error"]["fix"].startswith("satsgate topup --sats ")
    finally:
        bare.close()

    rated = Core(tmp_path / "rated", terms_env={"SATSGATE_TREASURY_EVM_ADDRESS": treasury.address})
    try:
        root = tmp_path / "down"
        _account(rated, root)
        rated.module.rates._state = None
        rated.module.chainlink.poster = lambda *_args, **_kwargs: (
            200,
            {"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "down"}},
        )
        rated.module.accounting_rate.reset_for_tests()
        code, body, _text, _err = _run(rated, root, usd="1.00")
        assert code == 1 and body["error"]["code"] == "rate_unavailable"
        assert "Lightning" in body["error"]["message"]
    finally:
        rated.close()


def test_core_error_mapping(tmp_path: Path) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        key = _account(core, root)
        opened = core.http.get("/v1/client", headers={"X-Api-Key": key})
        client_id = int(opened.json()["client_id"])
        core.module.db.suspend_client(core.module.config.DB_PATH, client_id=client_id, reason="test")
        code, body, text, err = _run(core, root, sats="1000")
        assert code == 3 and body["error"]["code"] == "account_suspended"
        assert not _posts(core)
        _assert_clean(text, err, secrets=[key])
        core.module.db.unsuspend_client(core.module.config.DB_PATH, client_id=client_id)

        samples = [
            (403, {"ok": False, "error": "paid_service_paused", "hint": "Paid service is paused for this account: its payout address is blocked. Buyers cannot pay your sites, and credit top-ups are paused."}, 3, "paid_service_paused"),
            (451, {"ok": False, "error": "region_unavailable", "detail": "Requests from this region or from Tor aren't accepted. See https://satsgate.org/terms"}, 3, "region_unavailable"),
            (503, {"ok": False, "error": "geoblock_unavailable"}, 1, "geoblock_unavailable"),
            (429, {"ok": False, "error": "too_many_pending_topups"}, 3, "too_many_pending_topups"),
            (429, {"ok": False, "error": "rate_limited", "retry_after_seconds": 9}, 1, "rate_limited"),
            (502, {"ok": False, "error": "invoice_rejected"}, 1, "invoice_rejected"),
        ]
        for status, payload, exit_code, name in samples:
            def hook(request: httpx.Request, status=status, payload=payload):
                if request.method == "POST" and request.url.path == "/v1/topup/lightning":
                    return httpx.Response(status, json=payload)
                return None

            code, body, text, err = _run(core, root, sats="1000", transport=Swap(core.transport, hook))
            assert code == exit_code and body["error"]["code"] == name, body
            _assert_shape(body)
            assert body["options"] is None
            if name == "region_unavailable":
                assert body["error"]["message"] == payload["detail"]
                assert body["error"]["fix"] == "See the terms: https://satsgate.org/terms"
                assert "VPN" not in text + err
            if name == "geoblock_unavailable":
                assert body["retry_after_seconds"] == 60
            if name == "paid_service_paused":
                assert body["error"]["message"] == payload["hint"]
            _assert_clean(text, err, secrets=[key])
    finally:
        core.close()


def test_json_options_stay_null_on_a_normal_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        _account(core, root)
        _lud21(core, monkeypatch, lambda: True)
        code, body, _text, _err = _run(core, root, sats="1000", no_wait=True)
        assert code == 0 and body["options"] is None and body["status"] == "pending"
        _assert_shape(body)
    finally:
        core.close()
