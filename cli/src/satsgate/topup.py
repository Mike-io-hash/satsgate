"""`satsgate topup`: add prepaid balance for the account.

Lightning for a person (a QR) or an agent (`--json`). USDC on Base is two steps
for an agent or a wallet that signs x402 payments. This command never signs,
never reads a private key, and never prints the account key or a payment secret.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, NoReturn, TextIO

import httpx
from satsgate_proxy.config import key_fingerprint

from satsgate import account_store, invocation
from satsgate.closing import emit_menu
from satsgate.ui import Ui
from satsgate import files, modes
from satsgate.init import (
    DEFAULT_API,
    _Console,
    _quiet_http,
    _restore_http,
    _split_transport,
    _tty,
    key_preview,
    network_message,
    validate_api_url,
)
from satsgate.qr import invoice_blocks

_PENDING = "topup.json"
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
_SATS = re.compile(r"^[0-9]+$")
_USD = re.compile(r"^\d+(\.\d{1,6})?$")
_SIGNATURE_LIMIT = 16 * 1024
_OFFER_MISMATCH = frozenset(
    {
        "not_found",
        "amount_mismatch",
        "network_mismatch",
        "payto_mismatch",
        "asset_mismatch",
        "resource_mismatch",
        "bad_signature",
    }
)
_PREIMAGE_REJECTED = frozenset(
    {"lud21_not_settled", "lud21_mismatch", "preimage does not match payment_hash"}
)
_INVOICE_502 = frozenset({"payee_fetch_failed", "payee_destination_rejected", "invoice_rejected"})
_EXAMPLE_PREIMAGE = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"
_JSON_KEYS = (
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
)


class _Stop(Exception):
    """The run already recorded its result."""


@dataclass
class TopupOptions:
    api_url: str | None = None
    sats: str | int | None = None
    usd: str | None = None
    json_mode: bool = False
    no_wait: bool = False
    wait: bool = False
    check: str | None = None
    preimage: str | None = None
    timeout: int = 600
    no_qr: bool = False
    new: bool = False
    account_env: str | None = None
    payment_signature_file: str | None = None
    cwd: Path | None = None
    poll_seconds: float = 2.0


@dataclass
class _Outcome:
    exit_code: int = 1
    status: str = "failed"
    api_url: str = ""
    method: str | None = None
    client_id: Any = None
    key_preview: str | None = None
    fingerprint: str | None = None
    balance_msat: Any = None
    balance_sats: Any = None
    free_unlocks: Any = None
    amount: dict[str, Any] | None = None
    invoice: dict[str, Any] | None = None
    offer: dict[str, Any] | None = None
    paid: dict[str, Any] | None = None
    options: Any = None
    check_command: str | None = None
    next_command: str | None = None
    retry_after_seconds: int | None = None
    next_steps: list[str] = field(default_factory=list)
    action_required: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None
    error_fix: str | None = None
    spoken: bool = False
    invoice_created: bool = False
    account_key: str = ""


def _payload(result: _Outcome) -> dict[str, Any]:
    account = None
    if result.client_id is not None and result.fingerprint:
        account = {
            "client_id": result.client_id,
            "key_preview": result.key_preview,
            "fingerprint": result.fingerprint,
        }
    balance = None
    if result.balance_msat is not None or result.balance_sats is not None or result.free_unlocks is not None:
        if result.client_id is not None:
            balance = {
                "balance_msat": result.balance_msat,
                "balance_sats": result.balance_sats,
                "free_unlocks_left": result.free_unlocks,
            }
    error = None
    if result.error_code:
        error = {"code": result.error_code, "message": result.error_message, "fix": result.error_fix}
    body = {
        "schema_version": 1,
        "ok": result.exit_code == 0,
        "status": result.status,
        "exit_code": result.exit_code,
        "api_url": result.api_url,
        "method": result.method,
        "account": account,
        "amount": result.amount,
        "invoice": result.invoice,
        "offer": result.offer,
        "paid": result.paid,
        "balance": balance,
        "options": result.options,
        "check_command": result.check_command,
        "next_command": result.next_command,
        "retry_after_seconds": result.retry_after_seconds,
        "next_steps": list(result.next_steps),
        "action_required": list(result.action_required),
        "warnings": list(result.warnings),
        "error": error,
        "menu_command": f"{invocation.cli()} help --json",
    }
    return {key: body[key] for key in _JSON_KEYS}


def _check_command(human: bool) -> str:
    return "satsgate topup --check" if human else "satsgate topup --check --json"


def _sats_fix(sats: int, *, json_mode: bool) -> str:
    return "satsgate topup --sats " + str(int(sats)) + (" --json" if json_mode else "")


def _usd_atomic(text: str) -> int:
    whole, _, frac = text.partition(".")
    return int(whole) * 1_000_000 + int((frac + "000000")[:6])


def _usd_text(atomic: int) -> str:
    whole, frac = divmod(abs(int(atomic)), 1_000_000)
    # This value can be pasted back into --usd. Never round below the minimum.
    digits = f"{frac:06d}".rstrip("0").ljust(2, "0")
    return f"{whole}.{digits}"


def _whole_sats(msat: int) -> str:
    whole, rem = divmod(abs(int(msat)), 1000)
    if rem == 0:
        return f"{whole:,}"
    return f"{whole:,}.{rem:03d}".rstrip("0").rstrip(".")


def _balance_sats_text(msat: int) -> str:
    return f"{int(msat) // 1000}.{int(msat) % 1000:03d}"


def _bonus_pct_number(bps: int) -> int | float:
    pct = int(bps) / 100
    return int(pct) if pct == int(pct) else pct


def _fail(
    result: _Outcome,
    console: _Console,
    *,
    code: str,
    message: str,
    fix: str,
    exit_code: int,
    status: str | None = None,
    speak: bool = True,
) -> NoReturn:
    result.exit_code = exit_code
    result.status = status or {2: "usage", 3: "attention", 130: "interrupted"}.get(exit_code, "failed")
    result.error_code = code
    result.error_message = message
    result.error_fix = fix
    if speak and console.human and not result.spoken:
        console.show_error(message, fix)
        result.spoken = True
    raise _Stop()


def _request(
    transport: Any,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
) -> httpx.Response:
    with httpx.Client(transport=transport, timeout=30.0) as http:
        return http.request(method, url, headers=headers, json=payload)


def _json_body(response: httpx.Response) -> dict[str, Any] | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _leaked_account_key(body: dict[str, Any] | None) -> bool:
    return isinstance(body, dict) and bool(body.get("api_key"))


def _retry_after(response: httpx.Response, body: dict[str, Any] | None) -> float | None:
    header = response.headers.get("retry-after")
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    if isinstance(body, dict):
        value = body.get("retry_after_seconds")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


def _sleep_for(seconds: float, poll_seconds: float, sleep: Callable[[float], Any]) -> None:
    if not poll_seconds:
        return
    sleep(seconds)


def _plans(api_url: str, transport: Any) -> dict[str, Any] | None:
    try:
        response = _request(transport, "GET", f"{api_url.rstrip('/')}/v1/plans")
        body = _json_body(response)
    except httpx.HTTPError:
        return None
    if response.status_code != 200 or not isinstance(body, dict):
        return None
    if not isinstance(body.get("topup_min_sats"), int) or isinstance(body.get("topup_min_sats"), bool):
        return None
    return body


def _suggestions(plans: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    """Menu amounts from /v1/plans: the minimum, ten times that, then each bonus tier."""
    if not isinstance(plans, dict):
        return None
    try:
        minimum = int(plans["topup_min_sats"])
    except (KeyError, TypeError, ValueError):
        return None
    if minimum < 1:
        return None
    entries: list[dict[str, Any]] = []
    index: dict[int, int] = {}

    def add(sats: int, bonus_pct: int | float, *, is_bonus: bool) -> None:
        if sats in index:
            current = entries[index[sats]]
            if is_bonus and bonus_pct and not current["bonus_pct"]:
                current["bonus_pct"] = bonus_pct
            return
        index[sats] = len(entries)
        entries.append({"sats": int(sats), "bonus_pct": bonus_pct if is_bonus else 0})

    add(minimum, 0, is_bonus=False)
    add(minimum * 10, 0, is_bonus=False)
    tiers = []
    for tier in plans.get("bonus_tiers") or []:
        if not isinstance(tier, dict):
            continue
        try:
            bps = int(tier.get("bonus_bps") or 0)
            floor = int(tier.get("min_principal_sats") or 0)
        except (TypeError, ValueError):
            continue
        if bps > 0 and floor > 0:
            tiers.append((floor, bps))
    for floor, bps in sorted(tiers):
        add(floor, _bonus_pct_number(bps), is_bonus=True)
    return entries


def _amount_options(plans: dict[str, Any] | None) -> dict[str, Any] | None:
    suggested = _suggestions(plans)
    if suggested is None or not isinstance(plans, dict):
        return None
    atomic = plans.get("topup_min_usd_atomic")
    if not isinstance(atomic, int) or isinstance(atomic, bool):
        return None
    return {
        "methods": ["lightning", "usdc"],
        "min_sats": int(plans["topup_min_sats"]),
        "min_usd": _usd_text(atomic),
        "any_amount_above_min": True,
        "suggested_sats": suggested,
    }


def _known_minimum(plans: dict[str, Any] | None) -> int:
    if isinstance(plans, dict) and isinstance(plans.get("topup_min_sats"), int):
        return int(plans["topup_min_sats"])
    return 1000


def _choose_prompt(count: int) -> str:
    if count <= 1:
        return "Choose 1 [1]: "
    if count == 2:
        return "Choose 1 or 2 [1]: "
    head = ", ".join(str(number) for number in range(1, count))
    return f"Choose {head} or {count} [1]: "


def _pending_path(root: Path) -> Path:
    del root
    from satsgate.account_store import user_dir

    return user_dir() / _PENDING


def _read_pending(root: Path) -> dict[str, Any] | None:
    path = _pending_path(root)
    if path.is_symlink() or not path.exists():
        legacy = root / ".satsgate" / _PENDING
        if legacy.is_symlink() or not legacy.exists():
            return None
        path = legacy
    if path.is_symlink() or not path.exists():
        return None
    try:
        data = json.loads(files.read_text(path))
    except (ValueError, files.FileRefusal, OSError):
        return None
    return data if isinstance(data, dict) else None


def _usable(record: dict[str, Any] | None, *, api_url: str, client_id: Any, now: float) -> bool:
    if not isinstance(record, dict):
        return False
    if record.get("api_url") != api_url or record.get("client_id") != client_id:
        return False
    if not record.get("payment_hash") or not record.get("invoice") or not record.get("macaroon"):
        return False
    expires = record.get("expires_at")
    if isinstance(expires, int) and not isinstance(expires, bool):
        return now < float(expires)
    created = record.get("created_at")
    if isinstance(created, int) and not isinstance(created, bool):
        return now < float(created) + 86400
    return False


def _save_pending(result: _Outcome, root: Path, data: dict[str, Any]) -> None:
    result.invoice_created = True
    path = _pending_path(root)
    directory = path.parent
    if directory.is_symlink() or path.is_symlink():
        raise files.FileRefusal("symlink_refused", f"{path.name} is a symlink")
    from satsgate.account_store import ensure_user_dir

    ensure_user_dir()
    ok = files.atomic_write(path, json.dumps(data, sort_keys=True) + "\n", mode=0o600)
    if not ok and "permissions_not_restricted" not in result.warnings:
        result.warnings.append("permissions_not_restricted")


def _remove_pending(root: Path) -> None:
    path = _pending_path(root)
    if path.is_symlink() or not path.exists():
        return
    path.unlink()


def _public_invoice(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "invoice": record.get("invoice"),
        "payment_hash": record.get("payment_hash"),
        "expires_at": record.get("expires_at"),
        "msat_credit": record.get("msat_credit"),
        "sats": record.get("sats"),
    }


def _announce(console: _Console, result: _Outcome) -> None:
    if not console.human or result.spoken:
        return
    lines = [
        f"Account {result.key_preview or result.client_id} (fingerprint {result.fingerprint})",
        f"Prepaid balance: {modes.balance_text(result.balance_msat, result.balance_sats)}. Free unlocks left this month: {result.free_unlocks}.",
    ]
    if console.ui.rich:
        console._write(console.stdout, console.ui.card("Account", lines, tone="cyan"))
    else:
        for line in lines:
            console.say(line)


def _about_expiry(expires_at: Any) -> str:
    if not isinstance(expires_at, int) or isinstance(expires_at, bool):
        return "about 24 hours"
    return modes.about_expiry(int(expires_at))


def _bonus_line(sats: int, msat_credit: Any) -> str | None:
    base = int(sats) * 1000
    if not isinstance(msat_credit, int) or isinstance(msat_credit, bool) or msat_credit <= base or base <= 0:
        return None
    pct = (msat_credit - base) * 100 / base
    pct_text = str(int(pct)) if pct == int(pct) else f"{pct:g}"
    return f"Your balance grows by {_whole_sats(msat_credit)} sats (+{pct_text}% bonus)."


def _show_invoice(console: _Console, options: TopupOptions, record: dict[str, Any], *, waiting: bool) -> None:
    if not console.human:
        return
    sats = int(record["sats"])
    console.say(f"Pay {sats:,} sats with any Lightning wallet. Scan the QR or copy the invoice.")
    bonus = _bonus_line(sats, record.get("msat_credit"))
    if bonus:
        console.say(bonus)
    invoice = str(record.get("invoice") or "")
    console.say(invoice)
    if not options.no_qr:
        blocks = invoice_blocks(invoice)
        if blocks:
            console.stdout.write(blocks if blocks.endswith("\n") else blocks + "\n")
    console.say(f"The invoice expires in {_about_expiry(record.get('expires_at'))}.")
    if waiting:
        console.say("Waiting for the payment. Press Ctrl-C to stop.")
    else:
        console.say("To check it later: satsgate topup --check")


def _paid_sentence(msat_added: int, balance_msat: int) -> str:
    added = _whole_sats(msat_added)
    balance = _whole_sats(balance_msat)
    unlocks = int(balance_msat) // 2000
    line = f"Paid. {added} sats added. Prepaid balance: {balance} sats"
    if unlocks > 0:
        word = "unlock" if unlocks == 1 else "unlocks"
        line += f" (about {unlocks:,} paid {word} at the standard 2-sat rate)"
    return line + "."


def _validate_flags(options: TopupOptions, result: _Outcome, console: _Console) -> None:
    checking = options.check is not None
    if options.wait and options.no_wait:
        _fail(
            result,
            console,
            code="wait_conflict",
            message="Use --wait or --no-wait, not both.",
            fix="Run the command again with only one of them.",
            exit_code=2,
        )
    has_sats = options.sats is not None and str(options.sats) != ""
    has_usd = options.usd is not None and str(options.usd) != ""
    if has_sats and has_usd:
        _fail(
            result,
            console,
            code="method_conflict",
            message="Choose one: --sats for Lightning or --usd for USDC.",
            fix="satsgate topup --sats 1000",
            exit_code=2,
        )
    if options.preimage is not None and not checking:
        _fail(
            result,
            console,
            code="usage",
            message="--preimage needs --check.",
            fix=f"satsgate topup --check --preimage {_EXAMPLE_PREIMAGE}",
            exit_code=2,
        )
    if options.payment_signature_file is not None and not has_usd:
        _fail(
            result,
            console,
            code="usage",
            message="--payment-signature-file needs --usd.",
            fix="satsgate topup --usd 1.00 --payment-signature-file signed-payment.txt",
            exit_code=2,
        )
    if checking and (has_sats or has_usd or options.new):
        _fail(
            result,
            console,
            code="usage",
            message="--check does not take an amount or --new.",
            fix="satsgate topup --check",
            exit_code=2,
        )
    if has_sats and (not _SATS.fullmatch(str(options.sats).strip()) or int(str(options.sats).strip()) < 1):
        _fail(
            result,
            console,
            code="bad_amount",
            message="The amount must be a whole number of sats, at least 1.",
            fix="satsgate topup --sats 1000",
            exit_code=2,
        )
    if has_usd:
        text = str(options.usd).strip()
        if _USD.fullmatch(text) is None or _usd_atomic(text) <= 0:
            _fail(
                result,
                console,
                code="bad_amount",
                message="The amount must be a USDC value with up to 6 decimals, greater than zero.",
                fix="satsgate topup --usd 1.00",
                exit_code=2,
            )
    try:
        timeout = int(options.timeout)
    except (TypeError, ValueError):
        timeout = 0
    if timeout < 1:
        _fail(
            result,
            console,
            code="bad_timeout",
            message="The timeout must be a whole number of seconds, at least 1.",
            fix="satsgate topup --timeout 600",
            exit_code=2,
        )
    if options.preimage is not None and _HEX64.fullmatch(options.preimage.strip()) is None:
        _fail(
            result,
            console,
            code="bad_preimage",
            message="A preimage is 64 hex characters.",
            fix=f"satsgate topup --check --preimage {_EXAMPLE_PREIMAGE}",
            exit_code=2,
        )
    if options.check:
        if _HEX64.fullmatch(options.check.strip()) is None:
            _fail(
                result,
                console,
                code="bad_payment_hash",
                message="A payment hash is 64 hex characters.",
                fix="satsgate topup --check",
                exit_code=2,
            )


def _account_file(options: TopupOptions, root: Path) -> Path:
    if options.account_env:
        path = Path(options.account_env)
        if not path.is_absolute():
            path = root / path
        return path
    from satsgate.account_store import account_path

    return account_path()


def _load_account(options: TopupOptions, result: _Outcome, console: _Console, root: Path) -> str:
    path = _account_file(options, root)
    directory = root / ".satsgate"
    if not options.account_env and directory.is_symlink():
        _fail(result, console, code="symlink_refused", message=f"{directory.name} is a symlink.", fix="satsgate init", exit_code=3)
    if path.is_symlink():
        _fail(result, console, code="symlink_refused", message=f"{path.name} is a symlink.", fix="satsgate init", exit_code=3)
    if not path.exists():
        from satsgate.account_store import read_project_key
        from satsgate.machine_store import read_machine_key

        machine = read_machine_key()
        if machine and not options.account_env:
            return machine
        project = read_project_key(root) or ""
        if project.startswith("sgp_") and not options.account_env:
            return project
        if options.account_env:
            message = f"No SATSGATE_ACCOUNT_KEY in {options.account_env}."
        else:
            message = (
                "No account in ~/.satsgate. On the machine where your project will run, open your project folder (cd your-project-folder) "
                "and run satsgate init, or run satsgate try to test first."
            )
        _fail(result, console, code="missing_account", message=message, fix="satsgate init", exit_code=2)
    try:
        values = files.parse_env(files.read_text(path))
    except files.FileRefusal as exc:
        _fail(result, console, code="symlink_refused", message=str(exc), fix="satsgate init", exit_code=3)
    key = values.get(files.ACCOUNT_KEY, "").strip()
    if not key:
        from satsgate.account_store import read_project_key

        project = read_project_key(root) or ""
        if project.startswith("sgp_") and not options.account_env:
            return project
    if not key and values.get(files.API_KEY, "").strip():
        _fail(
            result,
            console,
            code="restricted_key",
            message="That is a restricted key (sgr_). It cannot top up. Use the account key (sg_) saved in ~/.satsgate/account.env, or this machine's key.",
            fix="satsgate topup --account-env ~/.satsgate/account.env",
            exit_code=2,
        )
    if not key:
        if options.account_env:
            message = f"No SATSGATE_ACCOUNT_KEY in {options.account_env}."
        else:
            message = (
                "No account in ~/.satsgate. On the machine where your project will run, open your project folder (cd your-project-folder) "
                "and run satsgate init, or run satsgate try to test first."
            )
        _fail(result, console, code="missing_account", message=message, fix="satsgate init", exit_code=2)
    if key.startswith("sgr_"):
        _fail(
            result,
            console,
            code="restricted_key",
            message="That is a restricted key (sgr_). It cannot top up. Use the account key (sg_) saved in ~/.satsgate/account.env, or this machine's key.",
            fix="satsgate topup --account-env ~/.satsgate/account.env",
            exit_code=2,
        )
    return key


def _validate_client(result: _Outcome, console: _Console, transport: Any, api_url: str, key: str) -> None:
    """The core treats an unknown key as a new account. Confirm this key first."""
    if key.startswith("sgp_"):
        from satsgate.coreapi import request

        status, body = request(api_url, "GET", "/v1/project", key=key, transport=transport)
        if status in {401, 403}:
            _fail(
                result,
                console,
                code="key_rejected",
                message="The project key was rejected, so nothing was created.",
                fix="satsgate init",
                exit_code=3,
            )
        if status != 200:
            _fail(
                result,
                console,
                code="network",
                message=f"The account check failed (HTTP {status}).",
                fix="satsgate topup --sats 1000",
                exit_code=1,
            )
        result.client_id = None
        result.key_preview = key_preview(key)
        result.fingerprint = key_fingerprint(key)
        result.balance_msat = None
        result.balance_sats = None
        result.free_unlocks = (body.get("quota") or {}).get("free_remaining") if isinstance(body.get("quota"), dict) else None
        return
    try:
        response = _request(transport, "GET", f"{api_url.rstrip('/')}/v1/client", headers={"X-Api-Key": key})
    except httpx.HTTPError as exc:
        _fail(
            result,
            console,
            code="network",
            message=f"The account check failed ({exc.__class__.__name__}).",
            fix="satsgate topup --sats 1000",
            exit_code=1,
        )
    body = _json_body(response)
    if response.status_code in {401, 403}:
        _fail(
            result,
            console,
            code="key_rejected",
            message=(
                "This machine's key was rejected, so nothing was created."
                if str(key).startswith("sgm_")
                else "The account key was rejected, so nothing was created."
            ),
            fix=(
                "Link this machine again, or run satsgate machines."
                if str(key).startswith("sgm_")
                else "Check the key in ~/.satsgate/account.env, or run satsgate init to open an account."
            ),
            exit_code=3,
        )
    if response.status_code != 200 or not isinstance(body, dict):
        _fail(
            result,
            console,
            code="network",
            message=f"The account check failed (HTTP {response.status_code}).",
            fix="satsgate topup --sats 1000",
            exit_code=1,
        )
    result.client_id = body.get("client_id")
    result.key_preview = key_preview(key)
    result.fingerprint = key_fingerprint(key)
    result.balance_msat = body.get("balance_msat")
    result.balance_sats = body.get("balance_sats")
    result.free_unlocks = body.get("quota_remaining")
    result.account_key = key
    if body.get("suspended") is True:
        _fail(
            result,
            console,
            code="account_suspended",
            message="This account is suspended.",
            fix="See SUPPORT.md in the Satsgate repository.",
            exit_code=3,
        )


def _reject_unexpected_key(result: _Outcome, console: _Console, body: dict[str, Any] | None) -> None:
    if _leaked_account_key(body):
        _fail(
            result,
            console,
            code="unexpected_account_key",
            message="The API answered with a new account key. This command never expects one. Nothing was saved.",
            fix="satsgate topup --sats 1000",
            exit_code=1,
        )


def _map_create_error(
    result: _Outcome,
    console: _Console,
    response: httpx.Response,
    body: dict[str, Any] | None,
    *,
    method: str,
    plans: dict[str, Any] | None,
    options: TopupOptions,
    root: Path,
    usd: str | None = None,
) -> None:
    code = str((body or {}).get("error") or "request_failed")
    status = response.status_code
    minimum = _known_minimum(plans)
    if code == "amount_too_small":
        if method == "usdc" or (body or {}).get("min_usd_atomic"):
            atomic = (body or {}).get("min_usd_atomic")
            if not isinstance(atomic, int) and isinstance(plans, dict):
                atomic = plans.get("topup_min_usd_atomic")
            shown = _usd_text(int(atomic)) if isinstance(atomic, int) else "1.00"
            message = f"The minimum is US${shown}."
            fix = f"satsgate topup --usd {shown}" + (" --json" if options.json_mode else "")
        else:
            min_sats = (body or {}).get("min_sats")
            if not isinstance(min_sats, int):
                min_sats = minimum if plans else None
            if isinstance(min_sats, int):
                message = f"The minimum is {int(min_sats)} sats."
                fix = _sats_fix(int(min_sats), json_mode=options.json_mode or not console.human)
            else:
                message = "The amount is below the minimum."
                fix = _sats_fix(1000, json_mode=options.json_mode or not console.human)
        _fail(result, console, code="amount_too_small", message=message, fix=fix, exit_code=2)
    if code == "account_suspended":
        _fail(
            result,
            console,
            code="account_suspended",
            message="This account is suspended.",
            fix="See SUPPORT.md in the Satsgate repository.",
            exit_code=3,
        )
    if code == "paid_service_paused":
        hint = str((body or {}).get("hint") or "Paid service is paused for this account, and credit top-ups are paused.")
        _fail(result, console, code="paid_service_paused", message=hint, fix="See SUPPORT.md in the Satsgate repository.", exit_code=3)
    if code == "region_unavailable":
        detail = str((body or {}).get("detail") or (body or {}).get("hint") or "Requests from this region or from Tor aren't accepted.")
        _fail(
            result,
            console,
            code="region_unavailable",
            message=detail,
            fix="See the terms: https://satsgate.org/terms",
            exit_code=3,
        )
    if code == "geoblock_unavailable":
        result.retry_after_seconds = 60
        _fail(
            result,
            console,
            code="geoblock_unavailable",
            message="The region check is not available right now. Try again in a minute.",
            fix="satsgate topup --sats " + str(minimum),
            exit_code=1,
        )
    if code == "too_many_pending_topups":
        if _pending_path(root).exists() and not _pending_path(root).is_symlink():
            fix = "satsgate topup --check"
        else:
            fix = "Wait for them to expire (about a day) or pay one of them."
        _fail(
            result,
            console,
            code="too_many_pending_topups",
            message="Too many unpaid invoices are pending from this network.",
            fix=fix,
            exit_code=3,
        )
    if code == "rate_limited" or (status == 429 and code not in {"too_many_pending_topups"}):
        retry = _retry_after(response, body)
        seconds = int(retry) if retry is not None else 1
        result.retry_after_seconds = seconds
        _fail(
            result,
            console,
            code="rate_limited",
            message=f"Too many requests. Try again in {seconds} seconds.",
            fix="satsgate topup --sats " + str(minimum),
            exit_code=1,
        )
    if method == "lightning" and code in _INVOICE_502:
        _fail(
            result,
            console,
            code=code,
            message="The invoice could not be made right now. Try again in a minute.",
            fix="satsgate topup --sats " + str(minimum),
            exit_code=1,
        )
    if code == "x402_replay":
        _fail(result, console, code="x402_replay", message="This payment was already used.", fix="satsgate topup --usd " + str(usd or "1.00") + " --json", exit_code=3)
    if code == "x402_in_progress":
        result.retry_after_seconds = 5
        _fail(
            result,
            console,
            code="x402_in_progress",
            message="The payment is being processed. Check your balance in a few seconds with satsgate status.",
            fix="satsgate status",
            exit_code=1,
        )
    if code == "expired" and method == "usdc":
        _fail(
            result,
            console,
            code="expired",
            message="The offer expired. It lasts about 60 seconds.",
            fix=f"Run step 1 again, then sign and run step 2 within the offer time: satsgate topup --usd {usd or '1.00'} --json",
            exit_code=3,
            status="expired",
        )
    if code in _OFFER_MISMATCH:
        _fail(
            result,
            console,
            code=code,
            message="The signed payment does not match a current offer.",
            fix=f"Run step 1 again, then sign and run step 2 within the offer time: satsgate topup --usd {usd or '1.00'} --json",
            exit_code=3,
        )
    if code == "x402_rejected" or (method == "usdc" and status == 502):
        _fail(
            result,
            console,
            code=code if code else "x402_rejected",
            message="The payment could not be completed right now. Try again in a minute, or pay by Lightning.",
            fix="satsgate topup --sats " + str(minimum),
            exit_code=1,
        )
    if code == "rate_unavailable":
        _fail(
            result,
            console,
            code="rate_unavailable",
            message="The BTC/USD rate is not available right now. Try again in a minute, or pay by Lightning.",
            fix="satsgate topup --sats " + str(minimum if plans else 1000),
            exit_code=1,
        )
    if code == "x402_topup_disabled":
        _fail(
            result,
            console,
            code="x402_topup_disabled",
            message="USDC top-ups are not available on this server.",
            fix="satsgate topup --sats " + str(minimum if plans else 1000),
            exit_code=3,
        )
    if status in {401, 403} or code == "api_key_required":
        _fail(
            result,
            console,
            code="key_rejected",
            message=(
                "This machine's key was rejected, so nothing was created."
                if str(result.account_key).startswith("sgm_")
                else "The account key was rejected, so nothing was created."
            ),
            fix=(
                "Link this machine again, or run satsgate machines."
                if str(result.account_key).startswith("sgm_")
                else "Check the key in ~/.satsgate/account.env, or run satsgate init to open an account."
            ),
            exit_code=3,
        )
    exit_code = 1 if status >= 500 else 3
    _fail(
        result,
        console,
        code=code,
        message="The top-up could not be completed. Run the command again, or pay by Lightning.",
        fix="satsgate topup --sats " + str(minimum if plans else 1000),
        exit_code=exit_code,
    )


def _finish_paid(
    result: _Outcome,
    console: _Console,
    root: Path,
    body: dict[str, Any],
    *,
    method: str,
    clear_pending: bool = True,
) -> None:
    _reject_unexpected_key(result, console, body)
    balance_msat = body.get("balance_msat")
    if not isinstance(balance_msat, int) or isinstance(balance_msat, bool):
        balance_msat = 0
    balance_sats = body.get("balance_sats")
    if method == "usdc" or not isinstance(balance_sats, str):
        balance_sats = _balance_sats_text(balance_msat)
    msat_added = body.get("msat_added") if isinstance(body.get("msat_added"), int) else 0
    tx = body.get("tx") if method == "usdc" and isinstance(body.get("tx"), str) else None
    result.method = method
    result.paid = {
        "msat_added": int(msat_added),
        "balance_msat": int(balance_msat),
        "balance_sats": balance_sats,
        "tx": tx,
    }
    result.balance_msat = result.paid["balance_msat"]
    result.balance_sats = result.paid["balance_sats"]
    result.status = "paid"
    result.exit_code = 0
    result.error_code = None
    if clear_pending:
        _remove_pending(root)
    if console.human:
        console.say(_paid_sentence(int(msat_added), int(balance_msat)))
        console.say("Ready.")
        result.spoken = True
    raise _Stop()


def _finish_expired(result: _Outcome, console: _Console, root: Path, sats: int) -> None:
    _remove_pending(root)
    result.method = "lightning"
    result.status = "expired"
    result.exit_code = 3
    result.error_code = "expired"
    result.error_message = "The invoice expired and was not paid. Nothing was charged."
    result.error_fix = f"satsgate topup --sats {int(sats)} --json"
    if console.human and not result.spoken:
        console.say("The invoice expired and was not paid. Nothing was charged.")
        console.say("To create a new one: satsgate topup")
        result.spoken = True
    raise _Stop()


def _finish_pending(result: _Outcome, console: _Console, *, human: bool) -> None:
    result.status = "pending"
    result.exit_code = 0
    result.retry_after_seconds = 5
    result.check_command = _check_command(human)
    result.next_steps = [result.check_command]
    result.error_code = None
    if console.human and not result.spoken:
        console.say("Not paid yet. Check again in a few seconds.")
        result.spoken = True
    raise _Stop()


def _poll(
    result: _Outcome,
    console: _Console,
    options: TopupOptions,
    transport: Any,
    api_url: str,
    root: Path,
    record: dict[str, Any],
    sleep: Callable[[float], Any],
    *,
    once: bool,
) -> None:
    payment_hash = str(record["payment_hash"])
    macaroon = str(record["macaroon"])
    preimage = options.preimage.strip().lower() if options.preimage else None
    authorization = f"L402 {macaroon}" + (f":{preimage}" if preimage else "")
    expires = record.get("expires_at")
    expiry_at = float(expires) if isinstance(expires, int) and not isinstance(expires, bool) else None
    if expiry_at is None and isinstance(record.get("created_at"), int):
        expiry_at = float(record["created_at"]) + 86400
    deadline = time.time() + max(1, int(options.timeout))
    if expiry_at is not None:
        deadline = min(deadline, expiry_at)
    url = f"{api_url.rstrip('/')}/v1/topup/status/{payment_hash}"
    transient = 0
    while True:
        now = time.time()
        if expiry_at is not None and now >= expiry_at:
            _finish_expired(result, console, root, int(record.get("sats") or 0))
        if not once and now >= deadline:
            result.check_command = _check_command(console.human)
            result.next_steps = [result.check_command]
            _fail(
                result,
                console,
                code="timeout",
                message=f"Still waiting after {int(options.timeout)} seconds. The invoice is still valid and nothing was added yet.",
                fix=result.check_command,
                exit_code=3,
                status="attention",
            )
        try:
            response = _request(transport, "GET", url, headers={"Authorization": authorization})
        except httpx.HTTPError as exc:
            transient += 1
            if once or transient >= 5:
                result.check_command = _check_command(console.human)
                _fail(
                    result,
                    console,
                    code="status_unavailable" if transient >= 5 else "network",
                    message=(
                        "The status check keeps failing. Your invoice is still valid. Check it later: satsgate topup --check"
                        if transient >= 5
                        else f"The status check failed ({exc.__class__.__name__})."
                    ),
                    fix="satsgate topup --check",
                    exit_code=1,
                )
            _sleep_for(options.poll_seconds, options.poll_seconds, sleep)
            continue
        body = _json_body(response)
        _reject_unexpected_key(result, console, body)
        code = str(body.get("error")) if isinstance(body, dict) and body.get("error") else ""
        retry = _retry_after(response, body)
        if response.status_code == 200 and isinstance(body, dict) and body.get("settled") is True:
            _finish_paid(result, console, root, body, method="lightning")
        if response.status_code == 200 and isinstance(body, dict) and body.get("status") == "pending":
            transient = 0
            if once:
                _finish_pending(result, console, human=console.human)
            wait = options.poll_seconds
            if retry is not None:
                wait = max(options.poll_seconds, min(float(retry), 10.0))
            _sleep_for(wait, options.poll_seconds, sleep)
            continue
        if response.status_code in {502, 503}:
            transient += 1
            if once or transient >= 5:
                result.check_command = _check_command(console.human)
                _fail(
                    result,
                    console,
                    code="status_unavailable",
                    message="The status check keeps failing. Your invoice is still valid. Check it later: satsgate topup --check",
                    fix="satsgate topup --check",
                    exit_code=1,
                )
            wait = options.poll_seconds
            if retry is not None:
                wait = max(options.poll_seconds, min(float(retry), 10.0))
            _sleep_for(wait, options.poll_seconds, sleep)
            continue
        if response.status_code == 429:
            transient = 0
            if once:
                seconds = int(retry) if retry is not None else 5
                result.retry_after_seconds = max(1, seconds)
                _fail(
                    result,
                    console,
                    code="rate_limited",
                    message=f"Too many requests. Try again in {result.retry_after_seconds} seconds.",
                    fix="satsgate topup --check",
                    exit_code=1,
                )
            wait = options.poll_seconds
            if retry is not None:
                wait = max(options.poll_seconds, min(float(retry), 10.0))
            _sleep_for(wait if retry is not None else options.poll_seconds, options.poll_seconds, sleep)
            continue
        transient = 0
        if response.status_code == 401 and code in {"invoice expired", "token expired"}:
            _finish_expired(result, console, root, int(record.get("sats") or 0))
        if response.status_code == 401 and code == "preimage_required":
            _fail(
                result,
                console,
                code="preimage_required",
                message="Your wallet did not report the payment, so it cannot be confirmed here. After paying, run: satsgate topup --check --preimage <the preimage from your wallet>",
                fix="satsgate topup --check --preimage <the preimage from your wallet>",
                exit_code=3,
            )
        if preimage and response.status_code == 401 and code in _PREIMAGE_REJECTED:
            _fail(
                result,
                console,
                code="preimage_rejected",
                message="That preimage does not match this invoice.",
                fix="satsgate topup --check --preimage <the preimage from your wallet>",
                exit_code=3,
            )
        if response.status_code == 404 and code == "topup_not_found":
            _remove_pending(root)
            _fail(
                result,
                console,
                code="topup_not_found",
                message="This top-up was not found.",
                fix="satsgate topup --new",
                exit_code=3,
            )
        exit_code = 1 if response.status_code >= 500 else 3
        _fail(
            result,
            console,
            code=code or "request_failed",
            message=f"The status check failed (HTTP {response.status_code}).",
            fix="satsgate topup --check",
            exit_code=exit_code,
        )


def _read_signature(options: TopupOptions, console: _Console, result: _Outcome, stdin: TextIO) -> str:
    path = options.payment_signature_file or ""
    try:
        if path == "-":
            raw = stdin.read()
        else:
            file = Path(path)
            if not file.is_absolute():
                root = Path(options.cwd) if options.cwd is not None else Path.cwd()
                file = root / file
            if file.is_symlink():
                _fail(result, console, code="symlink_refused", message=f"{file.name} is a symlink.", fix="satsgate topup --usd 1.00 --json", exit_code=3)
            raw = files.read_text(file)
    except files.FileRefusal as exc:
        _fail(result, console, code=exc.code, message=str(exc), fix="satsgate topup --usd 1.00 --json", exit_code=3)
    except OSError:
        _fail(
            result,
            console,
            code="usage",
            message="The signed payment file could not be read.",
            fix="satsgate topup --usd 1.00 --payment-signature-file signed-payment.txt --json",
            exit_code=2,
        )
    if len(raw.encode("utf-8")) > _SIGNATURE_LIMIT:
        _fail(
            result,
            console,
            code="usage",
            message="The signed payment file is larger than 16 KB.",
            fix="satsgate topup --usd 1.00 --payment-signature-file signed-payment.txt --json",
            exit_code=2,
        )
    value = raw.strip()
    if not value:
        _fail(
            result,
            console,
            code="usage",
            message="The signed payment file is empty.",
            fix="satsgate topup --usd 1.00 --payment-signature-file signed-payment.txt --json",
            exit_code=2,
        )
    return value


def _usdc(
    result: _Outcome,
    console: _Console,
    options: TopupOptions,
    transport: Any,
    api_url: str,
    plans: dict[str, Any] | None,
    stdin: TextIO,
) -> None:
    text = str(options.usd).strip()
    result.method = "usdc"
    result.amount = {"usd": text, "usd_atomic": _usd_atomic(text)}
    if isinstance(plans, dict) and isinstance(plans.get("topup_min_usd_atomic"), int):
        if _usd_atomic(text) < int(plans["topup_min_usd_atomic"]):
            shown = _usd_text(int(plans["topup_min_usd_atomic"]))
            _fail(
                result,
                console,
                code="amount_too_small",
                message=f"The minimum is US${shown}.",
                fix=f"satsgate topup --usd {shown}" + (" --json" if options.json_mode or not console.human else ""),
                exit_code=2,
            )
    headers = {"X-Api-Key": result.account_key}
    if options.payment_signature_file is not None:
        headers["PAYMENT-SIGNATURE"] = _read_signature(options, console, result, stdin)
    try:
        response = _request(
            transport,
            "POST",
            f"{api_url.rstrip('/')}/v1/topup/usdc",
            headers=headers,
            payload={"usd": text},
        )
    except httpx.HTTPError as exc:
        _fail(
            result,
            console,
            code="network",
            message=f"The top-up could not be started ({exc.__class__.__name__}).",
            fix="satsgate topup --sats " + str(_known_minimum(plans)),
            exit_code=1,
        )
    body = _json_body(response)
    _reject_unexpected_key(result, console, body)
    if options.payment_signature_file is not None and response.status_code == 200 and isinstance(body, dict) and body.get("ok") is True:
        _announce(console, result)
        _finish_paid(
            result,
            console,
            Path(options.cwd) if options.cwd is not None else Path.cwd(),
            body,
            method="usdc",
            clear_pending=False,
        )
    if options.payment_signature_file is None and response.status_code == 402 and isinstance(body, dict):
        _reject_unexpected_key(result, console, body)
        x402 = body.get("x402") if isinstance(body.get("x402"), dict) else {}
        expires_at = body.get("expires_at")
        expires_in = 0
        if isinstance(expires_at, int) and not isinstance(expires_at, bool):
            expires_in = max(0, int(expires_at) - int(time.time()))
        offer = {
            "usd": text,
            "usd_atomic": body.get("usd_atomic"),
            "network": x402.get("network"),
            "asset": x402.get("asset"),
            "pay_to": x402.get("payTo"),
            "expires_at": expires_at,
            "expires_in_seconds": expires_in,
            "payment_required": body.get("payment_required"),
            "sats": body.get("sats"),
            "msat_credit": body.get("msat_credit"),
            "bonus_bps": body.get("bonus_bps"),
            "testing": bool(body.get("testing")),
            "x402_mode": body.get("x402_mode"),
        }
        if offer["testing"] and "usdc_test_network" not in result.warnings:
            result.warnings.append("usdc_test_network")
        result.offer = offer
        result.amount = {"usd": text, "usd_atomic": body.get("usd_atomic")}
        command = f"satsgate topup --usd {text} --payment-signature-file signed-payment.txt"
        if not console.human:
            command += " --json"
        result.next_command = command
        result.action_required = [
            {
                "reason": "sign_x402_payment",
                "detail": "Sign the x402 payment in offer.payment_required within offer.expires_in_seconds seconds, save the signed value to signed-payment.txt, then run next_command.",
                "command": command,
            }
        ]
        result.next_steps = [command]
        result.status = "awaiting_signature"
        result.exit_code = 0
        result.error_code = None
        if console.human:
            _announce(console, result)
            console.say(
                "USDC on Base is paid by a wallet or an agent that signs x402 payments; this command does not sign anything."
            )
            if offer["testing"]:
                console.say("This is a test network. The balance is not credited for real USDC.")
            console.say(f"Sign the x402 payment within {expires_in} seconds, save the signed value to signed-payment.txt, then run:")
            console.say(command)
            if offer.get("payment_required"):
                console.say(str(offer["payment_required"]))
            result.spoken = True
        raise _Stop()
    _map_create_error(
        result,
        console,
        response,
        body,
        method="usdc",
        plans=plans,
        options=options,
        root=Path(options.cwd) if options.cwd is not None else Path.cwd(),
        usd=text,
    )


def _ask_menu(console: _Console, result: _Outcome, prompt: str, count: int) -> str | None:
    for _attempt in range(3):
        answer = console.ask(prompt).strip()
        if answer == "":
            return "1"
        if answer.isdigit() and 1 <= int(answer) <= count:
            return answer
        console.say(f"Choose a number from 1 to {count}.")
    return None


def _ask_sats(console: _Console, result: _Outcome, plans: dict[str, Any] | None, options: TopupOptions) -> int:
    suggested = _suggestions(plans)
    if suggested is None:
        for _attempt in range(3):
            answer = console.ask("Amount in sats: ").strip().replace(",", "")
            if _SATS.fullmatch(answer) and int(answer) >= 1:
                return int(answer)
            console.say("Enter a whole number of sats, at least 1.")
        _fail(
            result,
            console,
            code="bad_amount",
            message="The amount must be a whole number of sats, at least 1.",
            fix="satsgate topup --sats 1000",
            exit_code=2,
        )
    minimum = int(suggested[0]["sats"])
    console.say("Amount:")
    for index, item in enumerate(suggested, start=1):
        notes: list[str] = []
        if item["sats"] == minimum:
            notes.append("minimum")
        if item["bonus_pct"]:
            notes.append(f"+{item['bonus_pct']}% bonus")
        label = f"{item['sats']:,} sats"
        if notes:
            label += f" ({', '.join(notes)})"
        line = f"  {index}) {label}"
        if index == 1:
            line += "  [Enter]"
        console.say(line)
    other = len(suggested) + 1
    console.say(f"  {other}) Other amount")
    choice = _ask_menu(console, result, _choose_prompt(other), other)
    if choice is None:
        _fail(
            result,
            console,
            code="bad_amount",
            message=f"The amount must be a whole number of sats, at least {minimum}.",
            fix=_sats_fix(minimum, json_mode=False),
            exit_code=2,
        )
    if int(choice) == other:
        for _attempt in range(3):
            answer = console.ask(f"Amount in sats (minimum {minimum:,}): ").strip().replace(",", "")
            if _SATS.fullmatch(answer) and int(answer) >= minimum:
                return int(answer)
            console.say(f"Enter a whole number of sats, at least {minimum:,}.")
        _fail(
            result,
            console,
            code="bad_amount",
            message=f"The amount must be a whole number of sats, at least {minimum}.",
            fix=_sats_fix(minimum, json_mode=False),
            exit_code=2,
        )
    return int(suggested[int(choice) - 1]["sats"])


def _ask_method(console: _Console, result: _Outcome, plans: Callable[[], dict[str, Any] | None]) -> str:
    console.say("How do you want to top up?")
    console.say("  1) Lightning  [Enter]")
    console.say("  2) USDC on Base")
    choice = _ask_menu(console, result, _choose_prompt(2), 2)
    if choice is None:
        _fail(result, console, code="usage", message="Choose 1 for Lightning or 2 for USDC.", fix="satsgate topup --sats 1000", exit_code=2)
    if choice == "2":
        console.say(
            "USDC on Base is paid by a wallet or an agent that signs x402 payments; this command does not sign anything. "
            "Lightning needs only any Lightning wallet and adds to the same balance."
        )
        for _attempt in range(3):
            answer = console.ask("Pay by Lightning instead? [Y/n/? for USDC help] ").strip().lower()
            if answer in {"", "y", "yes"}:
                return "lightning"
            if answer in {"n", "no", "?"}:
                minimum = (plans() or {}).get("topup_min_usd_atomic")
                if isinstance(minimum, int) and not isinstance(minimum, bool) and 0 < minimum <= 10**15:
                    amount = _usd_text(minimum)
                    console.say(f"The server minimum is US${amount}.")
                else:
                    console.say("The minimum is unavailable. The amount below is an example.")
                    amount = "1.00"
                if answer == "?":
                    console.say(
                        "The command below requests an offer. Check offer.network first.\n"
                        "Base Sepolia (84532) uses test tokens only. Never fund it with real USDC.\n"
                        "For live Base (8453), fund your own x402 wallet with native USDC. "
                        "Never send a swap or bridge directly to the payment address.\n"
                        "Optional Bitpont quotes for live Base only (fees apply)\n"
                        "  Swap ETH on Base     https://www.bitpont.com/swap/base/eth/usdc/\n"
                        "  Bridge Arbitrum USDC https://www.bitpont.com/bridge/arbitrum/usdc/base/usdc/\n"
                        "  Bridge Ethereum USDC https://www.bitpont.com/bridge/ethereum/usdc/base/usdc/\n"
                        "  Bridge Optimism USDC https://www.bitpont.com/bridge/optimism/usdc/base/usdc/\n"
                        "  Bridge Polygon USDC https://www.bitpont.com/bridge/polygon/usdc/base/usdc/\n"
                        "  Bridge Avalanche USDC https://www.bitpont.com/bridge/avalanche/usdc/base/usdc/\n"
                        "  Bridge Solana USDC https://www.bitpont.com/bridge/solana/usdc/base/usdc/\n"
                        "  Bridge Binance-Peg USDC on BNB Smart Chain https://www.bitpont.com/bridge/evm-56/usdc/base/usdc/\n"
                        "Check the minimum received, gas and extra fees. After funding, request a fresh offer."
                    )
                console.say(f"For USDC, from a wallet or agent that signs x402: satsgate topup --usd {amount} --json")
                result.exit_code = 0
                result.status = "pending"
                result.error_code = None
                result.spoken = True
                raise _Stop()
            console.say("Enter Y, n or ?.")
        _fail(result, console, code="usage", message="Choose Lightning or the USDC command.", fix="satsgate topup --sats 1000", exit_code=2)
    return "lightning"


def _minutes_left(record: dict[str, Any]) -> int:
    expires = record.get("expires_at")
    if not isinstance(expires, int) or isinstance(expires, bool):
        created = record.get("created_at")
        expires = int(created) + 86400 if isinstance(created, int) else int(time.time()) + 60
    return max(1, int((int(expires) - time.time()) // 60))


def _create_lightning(
    result: _Outcome,
    console: _Console,
    options: TopupOptions,
    transport: Any,
    api_url: str,
    root: Path,
    plans: dict[str, Any] | None,
    sats: int,
    sleep: Callable[[float], Any],
) -> None:
    result.method = "lightning"
    result.amount = {"sats": int(sats)}
    if isinstance(plans, dict) and int(sats) < int(plans["topup_min_sats"]):
        minimum = int(plans["topup_min_sats"])
        _fail(
            result,
            console,
            code="amount_too_small",
            message=f"The minimum is {minimum} sats.",
            fix=_sats_fix(minimum, json_mode=options.json_mode or not console.human),
            exit_code=2,
        )
    try:
        response = _request(
            transport,
            "POST",
            f"{api_url.rstrip('/')}/v1/topup/lightning",
            headers={"X-Api-Key": result.account_key},
            payload={"sats": int(sats)},
        )
    except httpx.HTTPError as exc:
        _fail(
            result,
            console,
            code="network",
            message=f"The invoice could not be made ({exc.__class__.__name__}).",
            fix=_sats_fix(_known_minimum(plans), json_mode=options.json_mode or not console.human),
            exit_code=1,
        )
    body = _json_body(response)
    _reject_unexpected_key(result, console, body)
    if response.status_code != 402 or not isinstance(body, dict) or not body.get("invoice"):
        _map_create_error(result, console, response, body, method="lightning", plans=plans, options=options, root=root)
    record = {
        "version": 1,
        "payment_hash": body.get("payment_hash"),
        "macaroon": body.get("macaroon"),
        "invoice": body.get("invoice"),
        "sats": body.get("sats"),
        "msat_credit": body.get("msat_credit"),
        "expires_at": body.get("expires_at"),
        "api_url": api_url,
        "client_id": result.client_id,
        "created_at": int(time.time()),
    }
    try:
        _save_pending(result, root, record)
    except files.FileRefusal as exc:
        _fail(result, console, code="symlink_refused", message=str(exc), fix="satsgate topup --sats " + str(sats), exit_code=3)
    result.invoice = _public_invoice(record)
    result.amount = {"sats": int(record["sats"])}
    if options.no_wait:
        _show_invoice(console, options, record, waiting=False)
        result.status = "pending"
        result.exit_code = 0
        result.retry_after_seconds = 5
        result.check_command = _check_command(console.human)
        result.next_steps = [result.check_command]
        result.error_code = None
        result.spoken = True
        raise _Stop()
    _show_invoice(console, options, record, waiting=True)
    _poll(result, console, options, transport, api_url, root, record, sleep, once=False)


def _resume(
    result: _Outcome,
    console: _Console,
    options: TopupOptions,
    transport: Any,
    api_url: str,
    root: Path,
    record: dict[str, Any],
    sleep: Callable[[float], Any],
) -> None:
    result.method = "lightning"
    result.amount = {"sats": int(record["sats"])}
    result.invoice = _public_invoice(record)
    if console.human:
        console.say(
            f"You have an unpaid invoice of {int(record['sats']):,} sats "
            f"(it expires in {modes.about_minutes(_minutes_left(record))}). "
            "Resuming it. To start over, run satsgate topup --new."
        )
    if options.no_wait:
        _show_invoice(console, options, record, waiting=False)
        result.status = "pending"
        result.exit_code = 0
        result.retry_after_seconds = 5
        result.check_command = _check_command(console.human)
        result.next_steps = [result.check_command]
        result.error_code = None
        result.spoken = True
        raise _Stop()
    _show_invoice(console, options, record, waiting=True)
    _poll(result, console, options, transport, api_url, root, record, sleep, once=False)


def _effective_no_wait(options: TopupOptions, console: _Console) -> bool:
    """JSON returns at once unless --wait. A person on a terminal waits unless --no-wait."""
    return bool(options.no_wait or (not options.wait and not console.human))


def _execute(
    options: TopupOptions,
    console: _Console,
    transport: Any,
    result: _Outcome,
    stdin: TextIO,
    sleep: Callable[[float], Any],
) -> None:
    _validate_flags(options, result, console)
    options.no_wait = _effective_no_wait(options, console)
    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
    api_url = (options.api_url or os.environ.get("SATSGATE_API_URL") or DEFAULT_API).strip()
    result.api_url = api_url
    problem = validate_api_url(api_url)
    if problem:
        _fail(
            result,
            console,
            code="bad_api_url",
            message=problem,
            fix="satsgate topup --api-url https://api.satsgate.org",
            exit_code=2,
        )
    key = _load_account(options, result, console, root)
    _validate_client(result, console, transport, api_url, key)
    plans_box: dict[str, Any] = {}

    def plans() -> dict[str, Any] | None:
        if "loaded" not in plans_box:
            plans_box["loaded"] = True
            plans_box["value"] = _plans(api_url, transport)
        return plans_box.get("value")

    if options.usd is not None and str(options.usd).strip():
        _usdc(result, console, options, transport, api_url, plans(), stdin)
        return
    if options.check is not None:
        record = _read_pending(root)
        ignored = isinstance(record, dict) and not _usable(record, api_url=api_url, client_id=result.client_id, now=time.time())
        if ignored and record and (record.get("api_url") != api_url or record.get("client_id") != result.client_id):
            if "pending_other_account" not in result.warnings:
                result.warnings.append("pending_other_account")
            record = None
        if not isinstance(record, dict) or not record.get("payment_hash"):
            known = plans()
            fix_sats = _known_minimum(known) if known else 1000
            _fail(
                result,
                console,
                code="no_pending_topup",
                message="There is no unpaid top-up saved in ~/.satsgate.",
                fix=_sats_fix(fix_sats, json_mode=True) if not console.human else f"{invocation.cli()} topup",
                exit_code=2,
            )
        wanted = options.check.strip().lower()
        if wanted and wanted != str(record.get("payment_hash") or "").lower():
            _fail(
                result,
                console,
                code="unknown_payment_hash",
                message="That payment hash is not the unpaid top-up saved in ~/.satsgate.",
                fix="satsgate topup --check",
                exit_code=2,
            )
        result.method = "lightning"
        result.amount = {"sats": record.get("sats")}
        result.invoice = _public_invoice(record)
        _announce(console, result)
        _poll(result, console, options, transport, api_url, root, record, sleep, once=True)
        return
    if options.new:
        path = _pending_path(root)
        if path.exists() and not path.is_symlink():
            path.unlink()
    record = _read_pending(root)
    now = time.time()
    if isinstance(record, dict) and not _usable(record, api_url=api_url, client_id=result.client_id, now=now):
        if record.get("api_url") != api_url or record.get("client_id") != result.client_id:
            if "pending_other_account" not in result.warnings:
                result.warnings.append("pending_other_account")
        record = None
    usable = isinstance(record, dict)
    has_sats = options.sats is not None and str(options.sats).strip() != ""
    if has_sats:
        sats = int(str(options.sats).strip())
        if usable and int(record.get("sats") or -1) != sats:
            _fail(
                result,
                console,
                code="pending_exists",
                message=f"An unpaid invoice of {int(record['sats'])} sats is still pending. Pay it, or drop it with --new.",
                fix=f"satsgate topup --new --sats {sats}",
                exit_code=3,
            )
        _announce(console, result)
        if usable and int(record.get("sats") or -1) == sats:
            _resume(result, console, options, transport, api_url, root, record, sleep)
            return
        _create_lightning(result, console, options, transport, api_url, root, plans(), sats, sleep)
        return
    if usable:
        _announce(console, result)
        _resume(result, console, options, transport, api_url, root, record, sleep)
        return
    if not console.human:
        loaded = plans()
        built = _amount_options(loaded)
        result.options = built
        fix_sats = int(built["min_sats"]) if built else 1000
        _fail(
            result,
            console,
            code="amount_required",
            message="Say how much to add.",
            fix=_sats_fix(fix_sats, json_mode=True),
            exit_code=2,
        )
    _announce(console, result)
    _ask_method(console, result, plans)
    sats = _ask_sats(console, result, plans(), options)
    _create_lightning(result, console, options, transport, api_url, root, plans(), sats, sleep)


def run_topup(
    options: TopupOptions,
    *,
    transport: Any = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    sleep: Callable[[float], Any] | None = None,
) -> int:
    import sys

    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    stdout, stderr = invocation.wrap(stdout), invocation.wrap(stderr)
    human = _tty(stdin) and _tty(stdout) and not options.json_mode
    console = _Console(stdin, stdout, stderr, human=human, ui=Ui.for_streams(stdout, stderr, human=human))
    root = Path(options.cwd) if getattr(options, "cwd", None) is not None else Path.cwd()
    if human and account_store.is_project(root):
        try:
            header = account_store.project_header(root, account_store.read_account_key())
        except files.FileRefusal:
            header = None
        if header:
            console.say(header)
    sdk_transport, _proxy = _split_transport(transport)
    result = _Outcome()
    waiter = sleep if sleep is not None else time.sleep
    previous = _quiet_http()
    try:
        try:
            _execute(options, console, sdk_transport, result, stdin, waiter)
        except _Stop:
            pass
        except KeyboardInterrupt:
            result.exit_code = 130
            if not result.invoice_created:
                result.status = "cancelled"
                result.error_code = "cancelled"
                result.error_message = "Cancelled. Nothing was created."
                result.error_fix = None
                if human and not result.spoken:
                    console.say("Cancelled. Nothing was created.")
                    result.spoken = True
            else:
                result.status = "interrupted"
                result.error_code = "interrupted"
                result.error_message = "Stopped. The invoice is still valid, and nothing was added yet."
                result.error_fix = "satsgate topup --check"
                result.check_command = _check_command(human)
                result.next_steps = [result.check_command]
                if human and not result.spoken:
                    console.say("Stopped. The invoice is still valid, and nothing was added yet.")
                    console.say("To check it later: satsgate topup --check")
                    result.spoken = True
        except Exception as exc:
            result.exit_code = 1
            result.status = "failed"
            result.error_code = "failed"
            url = result.api_url or (options.api_url or os.environ.get("SATSGATE_API_URL") or DEFAULT_API).strip()
            result.error_message = network_message(url, exc)
            result.error_fix = "satsgate topup --sats 1000"
            if human and not result.spoken:
                console.show_error(result.error_message)
                result.spoken = True
    finally:
        _restore_http(previous)
    if not human:
        stdout.write(json.dumps(_payload(result)) + "\n")
    elif result.error_code and not result.spoken:
        console.show_error(result.error_message or "", result.error_fix)
    elif result.exit_code == 0:
        emit_menu(console)
    return int(result.exit_code)
