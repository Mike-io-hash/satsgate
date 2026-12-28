"""`satsgate try`: one real payment to your own Lightning Address through an in-process paywall.

Nothing listens on a port. A demo origin, the proxy, and the buyer run in this process.
The only files written are under `.satsgate/`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, TextIO

import httpx
from satsgate_proxy.app import build_app
from satsgate_proxy.config import ConfigError, key_fingerprint
from satsgate_sdk import SatsgateError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from satsgate import invocation
from satsgate.closing import emit_menu
from satsgate.envelope import finish
from satsgate.ui import Ui
from satsgate import files, guide, modes
from satsgate import terms as terms_flow
from satsgate.init import (
    DEFAULT_API,
    _MAX_ADDRESS_RETRIES,
    _account_path,
    _client,
    _Console,
    _error_code,
    _fail,
    network_message,
    _open_account,
    _quiet_http,
    _read_account_key,
    _restore_http,
    _Run,
    _set_payee,
    _split_transport,
    _tty,
    _validate_saved_key,
    _validate_yaml,
    key_preview,
    looks_like_lightning_address,
    normalize_address,
    save_last_check,
    validate_api_url,
)
from satsgate.qr import invoice_blocks

DEMO_HOST = "satsgate-try.invalid"
DEMO_PATH = "/hello"
RESOURCE = "route:try"
KEY_LABEL = "satsgate try"
MIN_SATS = 1
MAX_SATS = 1000
_MACAROON = re.compile(r'macaroon="([^"]+)"')
_PREIMAGE = re.compile(r"^[0-9a-fA-F]{64}$")
_HASH = re.compile(r"^[0-9a-fA-F]{64}$")
_PENDING_FILE = "try.json"
_DIFFERENT_WALLET = (
    "Pay from a different wallet than the one behind {address}. Some wallets cannot pay their own invoice."
)
_REAL_MONEY = "This is a real Lightning payment of {sats} sats. It goes to {address}, your own address."
_ADDRESS_PROMPT = "Lightning Address that receives the test payment (Enter if you don't have one): "
_ADDRESS_RETRY = (
    "That is not a Lightning Address. It looks like name@domain, with one @ and no spaces. Type it again."
)


def _ask_try_address(console: _Console) -> str:
    """Ask for the address. A typo is asked again, up to 3 times. Enter alone stops at once."""
    typed = ""
    for attempt in range(_MAX_ADDRESS_RETRIES):
        typed = normalize_address(console.ask(_ADDRESS_PROMPT))
        if not typed:
            return ""
        if looks_like_lightning_address(typed):
            return typed
        if attempt < _MAX_ADDRESS_RETRIES - 1:
            console.say(_ADDRESS_RETRY)
    return typed


@dataclass
class TryOptions:
    api_url: str | None = None
    lightning_address: str | None = None
    sats: int = 10
    json_mode: bool = False
    no_wait: bool = False
    wait: bool = False
    check: str | None = None
    preimage: str | None = None
    timeout: int = 600
    no_qr: bool = False
    replace_lightning_address: bool = False
    cwd: Path | None = None
    poll_seconds: float = 2.0
    accept_terms: bool = False


@dataclass
class _TryState:
    amount_sats: int = 0
    challenge: dict[str, Any] | None = None
    lud21: dict[str, Any] | None = None
    check_command: str | None = None
    paid: dict[str, Any] | None = None
    address_options: dict[str, Any] | None = None
    retry_after_seconds: int | None = None
    key_id: int | None = None
    api_key: str = ""
    extra_steps: list[str] = field(default_factory=list)
    terms: dict[str, Any] | None = None
    terms_notice: str | None = None


def demo_app() -> Starlette:
    """The origin behind the demo paywall. It only answers after the proxy confirmed the payment."""

    async def hello(request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "message": "Hello from behind the paywall.",
                "paid_sats": request.headers.get("x-satsgate-paid-sats"),
            }
        )

    return Starlette(routes=[Route(DEMO_PATH, hello, methods=["GET"])])


class _DemoTransport(httpx.AsyncBaseTransport):
    """Proxy-side transport. The demo host goes to the in-process origin. Everything else is the core."""

    def __init__(self, core: httpx.AsyncBaseTransport | None) -> None:
        self._demo = httpx.ASGITransport(app=demo_app())
        self._core = core if core is not None else httpx.AsyncHTTPTransport()
        self.demo_calls = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == DEMO_HOST:
            self.demo_calls += 1
            return await self._demo.handle_async_request(request)
        return await self._core.handle_async_request(request)

    async def aclose(self) -> None:
        await self._core.aclose()


def render_try_yaml(*, api_url: str, sats: int) -> str:
    return (
        "core:\n"
        f"  base_url: {json.dumps(api_url)}\n"
        "  api_key_env: SATSGATE_API_KEY\n"
        "upstream:\n"
        f"  base_url: {json.dumps('http://' + DEMO_HOST)}\n"
        "origin:\n"
        "  secret_env: SATSGATE_ORIGIN_SECRET\n"
        "server:\n"
        "  host: 127.0.0.1\n"
        "  port: 8080\n"
        "routes:\n"
        "  - name: try\n"
        "    methods: [GET]\n"
        f"    path: {json.dumps(DEMO_PATH)}\n"
        f"    price_sats: {int(sats)}\n"
        "    access: per_request\n"
        "    scope: route\n"
    )


_NEXT_API = "Next: put the same paywall in front of your API or MCP server with satsgate init."


def _next_human(step: str) -> str:
    """The human closing for a paid try. JSON keeps the one-line next step."""
    if step != _NEXT_API:
        return step
    prefix = invocation.cli()
    return (
        "Next: on the machine where your project will run, put the same paywall in front of your API or MCP server:\n"
        "  cd your-project-folder\n"
        f"  {prefix} init"
    )


def _payload(run: _Run, state: _TryState) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": 1,
        "ok": run.exit_code == 0,
        "status": run.status,
        "exit_code": run.exit_code,
        "api_url": run.api_url,
        "account": run.account,
        "payee_lightning_address": run.payee,
        "amount_sats": state.amount_sats or None,
        "challenge": _public(state.challenge),
        "lud21": state.lud21,
        "check_command": state.check_command,
        "paid": state.paid,
        "terms": state.terms,
        "files": run.files,
        "address_options": state.address_options,
        "next_steps": list(run.next_steps),
        "warnings": list(run.warnings),
        "error": dict(run.error) if run.error else None,
    }
    if state.retry_after_seconds is not None:
        body["retry_after_seconds"] = state.retry_after_seconds
    if run.error and "retry_after_seconds" in run.error:
        body["retry_after_seconds"] = run.error["retry_after_seconds"]
    return finish(body)


def _emit(console: _Console, run: _Run, state: _TryState, *, interrupt_command: str | None = None) -> None:
    if console.human and run.error and run.error.get("code") == "interrupted":
        command = interrupt_command or "satsgate try"
        console.say(
            "Stopped. If you already paid, the sats are in your wallet. To try again, run: " + command
        )
        payment_hash = str((state.challenge or {}).get("payment_hash") or "")
        check = payment_hash or "<hash>"
        console.say(
            f"If you already paid, confirm it with: {invocation.cli()} try --check {check} --preimage <proof of payment>"
        )
        return
    if console.human:
        if run.exit_code != 0 and run.error:
            console.show_error(run.error["message"])
        for step in run.next_steps:
            console.say(_next_human(step))
        if run.exit_code == 0:
            emit_menu(console)
        return
    console.stdout.write(json.dumps(_payload(run, state)) + "\n")


def _guide(run: _Run, state: _TryState, console: _Console, *, replace: bool = True) -> None:
    state.address_options = guide.address_options()
    if console.human:
        for line in guide.guide_lines():
            console.say(line)
    else:
        run.next_steps.append(guide.guide_step("try", replace=replace))


def _account_summary(run: _Run) -> None:
    if run.account_key:
        run.account = {
            "client_id": run.client_id,
            "key_preview": key_preview(run.account_key),
            "fingerprint": key_fingerprint(run.account_key),
            "reused": run.reused_account,
        }


def _pending_path(root: Path) -> Path:
    from satsgate.account_store import is_project, user_dir
    from satsgate.chosen import away_from_folder, current

    chosen = current()
    if chosen is not None and away_from_folder(root):
        return user_dir() / _PENDING_FILE
    if is_project(root):
        return root / ".satsgate" / _PENDING_FILE
    return user_dir() / _PENDING_FILE


def _save_pending(run: _Run, root: Path, data: dict[str, Any], path: Path | None = None) -> None:
    path = path or _pending_path(root)
    if path.parent == __import__("satsgate.account_store", fromlist=["user_dir"]).user_dir():
        from satsgate.account_store import ensure_user_dir

        ensure_user_dir()
    ok = files.atomic_write(path, json.dumps(data, sort_keys=True) + "\n", mode=0o600)
    run.files[".satsgate/" + _PENDING_FILE] = "created"
    if not ok and "permissions_not_restricted" not in run.warnings:
        run.warnings.append("permissions_not_restricted")


def _store_unlocked(run: _Run, root: Path, state: _TryState, left: int | None) -> None:
    """A --wait success records the unlock, so a later try --check does not debit again."""
    path = _pending_path(root)
    try:
        saved = json.loads(files.read_text(path)) if path.exists() else None
    except (files.FileRefusal, ValueError):
        saved = None
    if not isinstance(saved, dict) or not isinstance(state.paid, dict):
        return
    saved["unlocked"] = {
        "origin_response": state.paid.get("origin_response"),
        "free_unlocks_left": left if isinstance(left, int) else None,
        "unlocked_at": int(time.time()),
    }
    _save_pending(run, root, saved)


def check_command(payment_hash: str) -> str:
    return f"satsgate try --check {payment_hash} --json"


def _rerun(options: TryOptions, *, human: bool, lightning_address: str | None = None) -> str:
    """The exact command to run try again with the same choices. No --json for a person."""
    parts = ["satsgate", "try"] + ([] if human else ["--json"])
    if options.api_url:
        parts += ["--api-url", options.api_url]
    address = lightning_address if lightning_address is not None else options.lightning_address
    if address:
        parts += ["--lightning-address", address]
    if int(options.sats) != 10:
        parts += ["--sats", str(int(options.sats))]
    if options.wait:
        parts.append("--wait")
    if options.no_wait:
        parts.append("--no-wait")
    if int(options.timeout) != 600:
        parts += ["--timeout", str(int(options.timeout))]
    if options.no_qr:
        parts.append("--no-qr")
    if options.accept_terms:
        parts.append("--accept-terms")
    if options.replace_lightning_address:
        parts.append("--replace-lightning-address")
    return " ".join(parts)


def _address_fix(options: TryOptions, *, human: bool) -> str:
    """A runnable try command: every other flag stays, the address is the example, never the invalid value."""
    return _rerun(options, human=human, lightning_address="you@wallet.example")


async def _get(client: httpx.AsyncClient, authorization: str | None = None) -> httpx.Response:
    headers = {"Authorization": authorization} if authorization else {}
    return await client.get(DEMO_PATH, headers=headers)


def _lud21_state(api_url: str, key: str, payment_hash: str, macaroon: str, transport: Any) -> bool | None:
    """One read of the unpaid demo invoice. Same rule as `init`: never pays, never debits."""
    try:
        with httpx.Client(timeout=10.0, transport=transport) as http:
            response = http.get(
                f"{api_url.rstrip('/')}/v1/paywall/status/{payment_hash}",
                params={"expected_resource": RESOURCE, "consume": "false", "charge": "false"},
                headers={"X-Api-Key": key, "Authorization": f"L402 {macaroon}"},
            )
        body = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(body, dict):
        return None
    if response.status_code == 200 and body.get("status") == "pending":
        return True
    if response.status_code == 401 and body.get("error") == "preimage_required":
        return False
    return None


def _lud21_field(state: bool | None) -> dict[str, Any]:
    from satsgate.init import _LUD21_NO, _LUD21_UNKNOWN, _LUD21_YES

    if state is True:
        return {"supported": True, "detail": _LUD21_YES}
    if state is False:
        return {"supported": False, "detail": _LUD21_NO}
    return {"supported": None, "detail": _LUD21_UNKNOWN}


def _show_invoice(console: _Console, options: TryOptions, state: _TryState, address: str) -> None:
    challenge = state.challenge or {}
    invoice = str(challenge.get("invoice") or "")
    if not console.human:
        payment_hash = str(challenge.get("payment_hash") or "")
        expires = challenge.get("invoice_expires_at")
        event = {
            "event": "invoice",
            "invoice": invoice,
            "payment_hash": payment_hash,
            "amount_sats": int(state.amount_sats),
            "expires_at": expires if isinstance(expires, int) and not isinstance(expires, bool) else None,
            "check_command": check_command(payment_hash),
        }
        console.stderr.write(json.dumps(event) + "\n")
        return
    console.say(_REAL_MONEY.format(sats=state.amount_sats, address=address))
    console.say(_DIFFERENT_WALLET.format(address=address))
    console.say(
        "Note: two accounts at the same wallet provider (for example two Coinos accounts) usually settle "
        "between themselves without using Lightning, so the payment may not be detected. "
        "Pay from a wallet of a different provider."
    )
    console.say(invoice)
    if not options.no_qr:
        blocks = invoice_blocks(invoice)
        if blocks:
            console.stdout.write(blocks)
    expires = challenge.get("invoice_expires_at")
    if isinstance(expires, int):
        console.say(f"The invoice expires in {modes.about_expiry(expires)}.")


def _paid(run: _Run, state: _TryState, console: _Console, started: float, body: Any, address: str) -> None:
    seconds = round(time.monotonic() - started, 1)
    state.paid = {"seconds": seconds, "origin_response": body, "unlocked": True, "already_unlocked": False}
    run.status = "paid"
    run.exit_code = 0
    if console.human:
        console.say(
            f"Paid. The proxy confirmed {state.amount_sats} sats to {address} and unlocked GET {DEMO_PATH} in {seconds} s."
        )
        console.say(f"The demo origin answered: {json.dumps(body)}")
    run.next_steps.append(_NEXT_API)


async def _wait_paid(
    proxy: httpx.AsyncClient,
    run: _Run,
    state: _TryState,
    console: _Console,
    options: TryOptions,
    address: str,
    started: float,
    sleep: Callable[[float], Any],
) -> None:
    challenge = state.challenge or {}
    macaroon = str(challenge["macaroon"])
    expires = challenge.get("invoice_expires_at")
    deadline = time.time() + max(1, int(options.timeout))
    if isinstance(expires, int):
        deadline = min(deadline, float(expires))
    lud21 = (state.lud21 or {}).get("supported")
    if lud21 is True:
        if console.human:
            console.say("Waiting for the payment. Press Ctrl-C to stop.")
        while time.time() < deadline:
            response = await _get(proxy, f"L402 {macaroon}")
            if response.status_code == 200:
                _paid(run, state, console, started, _json_or_text(response), address)
                return
            body = _json_or_none(response)
            code = body.get("error") if isinstance(body, dict) else None
            if (response.status_code == 402 and code == "payment_pending") or response.status_code == 429:
                retry = body.get("retry_after_seconds") if isinstance(body, dict) else None
                wait = options.poll_seconds
                if isinstance(retry, int) and retry > 0:
                    wait = max(wait, min(float(retry), 10.0)) if options.poll_seconds else 0.0
                await sleep(wait)
                continue
            _fail(
                run,
                code=str(code or "unlock_failed"),
                step="unlock",
                message=f"The demo paywall answered HTTP {response.status_code}. Run satsgate try again.",
                exit_code=1,
                status="failed",
            )
            return
        _expired(run)
        return
    attempts = 0
    while attempts < 3:
        attempts += 1
        answer = console.ask(
            "Paste the payment preimage (64 hex characters). You find it in your wallet's payment details, "
            'often called "preimage" or "proof of payment". '
        ).strip()
        if not answer:
            run.exit_code = 0
            run.status = "unconfirmable"
            run.error = None
            if console.human:
                console.say(
                    "! The payment could not be confirmed automatically because your Lightning Address does not "
                    "support payment checks (LUD-21). Check it in your wallet."
                )
            return
        if not _PREIMAGE.fullmatch(answer):
            console.say("A preimage is 64 hex characters.")
            continue
        response = await _get(proxy, f"L402 {macaroon}:{answer.lower()}")
        if response.status_code == 200:
            _paid(run, state, console, started, _json_or_text(response), address)
            return
        console.say("That preimage did not unlock the payment.")
    _fail(
        run,
        code="preimage_needed",
        step="unlock",
        message=(
            "Not unlocked. Your Lightning Address does not advertise LUD-21 verify, so the paywall needs the "
            "preimage. If you already paid, the sats are in your wallet."
        ),
        exit_code=3,
        status="preimage_needed",
    )
    _guide(run, state, console)


def _expired(run: _Run) -> None:
    _fail(
        run,
        code="expired",
        step="unlock",
        message="The invoice was not paid in time. Nothing was charged. Run satsgate try again.",
        exit_code=3,
        status="expired",
    )


def _json_or_none(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _json_or_text(response: httpx.Response) -> Any:
    body = _json_or_none(response)
    return body if body is not None else response.text[:500]


async def _demo_session(
    settings: Any,
    proxy_transport: Any,
    run: _Run,
    state: _TryState,
    console: _Console,
    options: TryOptions,
    root: Path,
    address: str,
    sdk_transport: Any,
    sleep: Callable[[float], Any],
) -> None:
    transport = _DemoTransport(proxy_transport)
    app = build_app(settings, transport=transport)
    async with app.router.lifespan_context(app):
        asgi = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=asgi, base_url="http://satsgate-try") as proxy:
            response = await _get(proxy)
            body = _json_or_none(response)
            header = response.headers.get("www-authenticate", "")
            found = _MACAROON.search(header)
            if response.status_code != 402 or not header.startswith("L402 ") or not isinstance(body, dict) or not found:
                code = body.get("error") if isinstance(body, dict) else None
                _fail(
                    run,
                    code=str(code or "test_402"),
                    step="challenge",
                    message=f"The demo paywall answered HTTP {response.status_code} instead of 402. Nothing was paid.",
                    exit_code=1,
                    status="failed",
                )
                return
            state.challenge = {
                "invoice": body.get("invoice"),
                "payment_hash": body.get("payment_hash"),
                "invoice_expires_at": body.get("invoice_expires_at"),
                "macaroon": found.group(1),
                "resource": body.get("resource"),
            }
            if int(body.get("amount_sats") or 0) != state.amount_sats:
                _fail(
                    run,
                    code="amount_mismatch",
                    step="challenge",
                    message="The demo challenge did not match the requested amount. Nothing was paid.",
                    exit_code=1,
                    status="failed",
                )
                return
            payment_hash = str(body.get("payment_hash"))
            lud = _lud21_state(run.api_url, state.api_key, payment_hash, found.group(1), sdk_transport)
            state.lud21 = _lud21_field(lud)
            save_last_check(run, root, address, lud)
            if lud is False:
                run.warnings.append("lud21_not_supported")
            elif lud is None:
                run.warnings.append("lud21_not_checked")
            if console.human:
                console.say(str(state.lud21["detail"]))
            # A person waits as before. JSON waits only with --wait, and only when LUD-21 verify is advertised.
            wait_here = (not options.no_wait) and (console.human or (options.wait and lud is True))
            pending_record = {
                "api_url": run.api_url,
                "payment_hash": payment_hash,
                "macaroon": found.group(1),
                "resource": RESOURCE,
                "amount_sats": state.amount_sats,
                "payee_lightning_address": address,
                "invoice_expires_at": body.get("invoice_expires_at"),
                "lud21": lud,
            }
            if not wait_here:
                _save_pending(run, root, pending_record)
                state.check_command = check_command(payment_hash)
                run.status = "awaiting_payment"
                run.next_steps.append(
                    "Show the invoice to the owner. They pay it from a different wallet than the one behind "
                    f"{address}. Then run: {state.check_command}"
                )
                if lud is not True:
                    run.next_steps.append(
                        "This address does not advertise LUD-21 verify. Add --preimage with the preimage from "
                        "the payer's wallet to the check command."
                    )
                return
            if not console.human:
                # --json --wait still saves the invoice, so try --check works if the run is stopped.
                _save_pending(run, root, pending_record)
            _show_invoice(console, options, state, address)
            started = time.monotonic()
            await _wait_paid(proxy, run, state, console, options, address, started, sleep)


def _public(challenge: dict[str, Any] | None) -> dict[str, Any] | None:
    """The macaroon stays in `.satsgate/try.json`. Output shows the invoice, the hash, and the expiry."""
    if challenge is None:
        return None
    return {
        "invoice": challenge.get("invoice"),
        "payment_hash": challenge.get("payment_hash"),
        "invoice_expires_at": challenge.get("invoice_expires_at"),
    }


def _resolve_api(run: _Run, options: TryOptions) -> bool:
    raw = (options.api_url or os.environ.get("SATSGATE_API_URL") or DEFAULT_API).strip()
    run.api_url = raw
    problem = validate_api_url(raw)
    if problem:
        _fail(run, code="bad_api_url", step="validate", message=problem, exit_code=2, status="usage")
        return False
    return True


def _execute(
    options: TryOptions,
    console: _Console,
    transport: Any,
    run: _Run,
    state: _TryState,
    sleep: Callable[[float], Any],
) -> None:
    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
    sdk_transport, proxy_transport = _split_transport(transport)
    if options.wait and options.no_wait:
        _fail(
            run,
            code="wait_conflict",
            step="validate",
            message="Use --wait or --no-wait, not both.",
            exit_code=2,
            status="usage",
        )
        run.error["fix"] = "Run the command again with only one of them."
        run.next_steps.append(run.error["fix"])
        return
    if not _resolve_api(run, options):
        return
    if options.check is not None:
        _check(options, console, run, state, root, sdk_transport, proxy_transport)
        return
    if options.preimage is not None:
        _fail(run, code="usage", step="validate", message="--preimage needs --check.", exit_code=2, status="usage")
        return
    if not MIN_SATS <= int(options.sats) <= MAX_SATS:
        _fail(
            run,
            code="bad_sats",
            step="validate",
            message=f"--sats must be between {MIN_SATS} and {MAX_SATS}.",
            exit_code=2,
            status="usage",
        )
        return
    state.amount_sats = int(options.sats)
    if _account_path(root).is_symlink() or (root / ".satsgate").is_symlink():
        _fail(run, code="symlink_refused", step="validate", message=".satsgate is a symlink.", exit_code=3, status="symlink_refused")
        return
    from satsgate.machine_store import read_session_key

    saved_key = read_session_key() or (_read_account_key(_account_path(root)) if _account_path(root).exists() else None)
    stored_payee = ""
    if saved_key:
        body = _validate_saved_key(run, run.api_url, saved_key, sdk_transport)
        if run.exit_code != 0:
            return
        run.account_key = saved_key
        run.reused_account = True
        run.client_id = int((body or {}).get("client_id") or 0)
        stored_payee = str((body or {}).get("payee_lightning_address") or "").strip()
    address = (options.lightning_address or "").strip() or stored_payee
    if console.human and not address:
        address = _ask_try_address(console)
    if not address:
        _fail(
            run,
            code="missing_lightning_address",
            step="validate",
            message="A Lightning Address is required. Pass --lightning-address.",
            exit_code=2,
            status="usage",
        )
        run.error["fix"] = _address_fix(options, human=console.human)
        _guide(run, state, console, replace=False)
        return
    if not looks_like_lightning_address(address):
        _fail(
            run,
            code="invalid_lightning_address",
            step="validate",
            message="Lightning Address is not a user@domain name.",
            exit_code=2,
            status="usage",
        )
        run.error["fix"] = _address_fix(options, human=console.human)
        return
    run.payee = address
    if not saved_key:
        created = _open_account(run, run.api_url, sdk_transport, root, command="try")
        if created is None:
            return
        run.account_key = created
    client = _client(run.api_url, run.account_key, sdk_transport)
    try:
        replace = bool(options.replace_lightning_address)
        if stored_payee and stored_payee != address and not replace and console.human:
            answer = console.ask(f"The account pays {stored_payee}. Use {address} instead? [y/N] ")
            replace = answer.strip().lower() in {"y", "yes"}
        if not _set_payee(run, client, address, replace=replace or not stored_payee or stored_payee == address):
            if run.status == "payee_differs":
                run.error["message"] = (
                    "The account already has a different Lightning Address. Pass --replace-lightning-address to change it."
                )
            return
        _account_summary(run)
        if console.human:
            console.say(f"Account {run.account['key_preview']} fp {run.account['fingerprint']}")
        try:
            info = client.get_client()
        except SatsgateError:
            info = {}
        state.terms = terms_flow.settle(
            info,
            api_url=run.api_url,
            key=run.account_key,
            transport=sdk_transport,
            accept=options.accept_terms,
            ask=console.ask if console.human else None,
            say=console.say if console.human else None,
            warnings=run.warnings,
        )
        # An existing account still in grace goes on to the test payment; its notice is shown at the end.
        if state.terms and state.terms.get("next_step"):
            if state.terms["can_charge"]:
                state.terms_notice = str(state.terms["next_step"])
            else:
                run.next_steps.append(str(state.terms["next_step"]))
        if state.terms and not state.terms["can_charge"]:
            # No invoice is shown: this account cannot charge yet. Nothing was paid.
            run.status = "terms_required"
            return
        try:
            created_key = client.create_api_key(label=KEY_LABEL, resource_prefix=RESOURCE)
        except SatsgateError as exc:
            _fail(run, code=_error_code(exc), step="create_api_key", message=str(exc), exit_code=1, status="failed")
            return
        api_key = created_key.get("api_key")
        key_info = created_key.get("key") or {}
        if not isinstance(api_key, str) or not api_key.startswith("sgr_"):
            _fail(run, code="bad_api_key", step="create_api_key", message="The core did not return a restricted key.", exit_code=1, status="failed")
            return
        state.api_key = api_key
        state.key_id = int(key_info["id"]) if key_info.get("id") is not None else None
        try:
            with tempfile.TemporaryDirectory(prefix="satsgate-try-") as scratch:
                path = Path(scratch) / "try.yaml"
                path.write_text(render_try_yaml(api_url=run.api_url, sats=state.amount_sats), encoding="utf-8")
                try:
                    settings = _validate_yaml(path, api_key, secrets.token_hex(32))
                except ConfigError as exc:
                    _fail(run, code="invalid_yaml", step="config", message=str(exc), exit_code=1, status="failed")
                    return
            _run_async(
                _demo_session(settings, proxy_transport, run, state, console, options, root, address, sdk_transport, sleep)
            )
        finally:
            _revoke(client, run, state)
        if run.status == "paid" and isinstance(state.paid, dict):
            left: int | None = None
            try:
                remaining = client.get_client().get("quota_remaining")
                if isinstance(remaining, int):
                    left = remaining
            except SatsgateError:
                left = None
            state.paid["free_unlocks_left"] = left
            if options.wait and not console.human:
                _store_unlocked(run, root, state, left)
            if console.human and isinstance(left, int):
                console.say(f"Free unlocks left this month: {left}.")
    finally:
        client.close()


def _revoke(client: Any, run: _Run, state: _TryState) -> None:
    if state.key_id is None:
        return
    try:
        client.revoke_api_key(state.key_id)
    except Exception:
        run.warnings.append("try_key_not_revoked")
        run.next_steps.append(f"Revoke the restricted key labelled '{KEY_LABEL}' (id {state.key_id}).")
    state.api_key = ""


def _run_async(coro: Any) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(coro)
        return
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(lambda: asyncio.run(coro)).result()


def _check(
    options: TryOptions,
    console: _Console,
    run: _Run,
    state: _TryState,
    root: Path,
    transport: Any,
    proxy_transport: Any = None,
) -> None:
    wanted = (options.check or "").strip().lower()
    if not _HASH.fullmatch(wanted):
        _fail(run, code="bad_payment_hash", step="check", message="--check needs the 64-character payment_hash.", exit_code=2, status="usage")
        return
    preimage = (options.preimage or "").strip().lower()
    if preimage and not _PREIMAGE.fullmatch(preimage):
        _fail(run, code="bad_preimage", step="check", message="--preimage must be 64 hex characters.", exit_code=2, status="usage")
        return
    from satsgate.account_store import user_dir
    from satsgate.machine_store import read_session_key

    candidates = [_pending_path(root), root / ".satsgate" / _PENDING_FILE, user_dir() / _PENDING_FILE]
    pending = None
    found: Path | None = None
    for candidate in candidates:
        try:
            loaded = json.loads(files.read_text(candidate)) if candidate.exists() else None
        except (files.FileRefusal, ValueError):
            loaded = None
        if isinstance(loaded, dict) and str(loaded.get("payment_hash", "")).lower() == wanted:
            pending = loaded
            found = candidate
            break
    if not isinstance(pending, dict) or str(pending.get("payment_hash", "")).lower() != wanted:
        _fail(
            run,
            code="unknown_payment_hash",
            step="check",
            message="No pending try with that payment_hash in .satsgate/ or ~/.satsgate. Run satsgate try again.",
            exit_code=2,
            status="usage",
        )
        return
    key = read_session_key() or _read_account_key(_account_path(root))
    if not key:
        _fail(run, code="missing_account", step="check", message="No account key in ~/.satsgate.", exit_code=2, status="usage")
        return
    if str(pending.get("api_url") or "") != run.api_url:
        _fail(run, code="api_url_differs", step="check", message="The pending try used another API URL. Pass the same --api-url.", exit_code=2, status="usage")
        return
    state.amount_sats = int(pending.get("amount_sats") or 0)
    run.payee = str(pending.get("payee_lightning_address") or "") or None
    expires = pending.get("invoice_expires_at")
    state.challenge = {"payment_hash": wanted, "invoice_expires_at": expires}
    authorization = f"L402 {pending['macaroon']}" + (f":{preimage}" if preimage else "")
    try:
        with httpx.Client(timeout=10.0, transport=transport) as http:
            response = http.get(
                f"{run.api_url.rstrip('/')}/v1/paywall/status/{wanted}",
                params={"expected_resource": str(pending.get("resource") or RESOURCE), "consume": "false", "charge": "false"},
                headers={"X-Api-Key": key, "Authorization": authorization},
            )
        body = response.json()
    except (httpx.HTTPError, ValueError):
        _fail(run, code="network", step="check", message="The status read failed. Try again.", exit_code=1, status="failed")
        return
    if not isinstance(body, dict):
        body = {}
    if response.status_code == 200 and body.get("status") == "pending":
        if isinstance(expires, int) and time.time() > expires:
            _expired(run)
            return
        run.status = "pending"
        state.retry_after_seconds = 5
        if console.human:
            console.say("Not paid yet. Check again in a few seconds.")
        return
    if response.status_code == 200 and body.get("ok") is True:
        if _unlocked_record(pending):
            _already_unlocked(run, state, console, pending, "token_used_up")
            return
        _check_unlock(run, state, console, root, pending, key, authorization, transport, proxy_transport, pending_path=found)
        return
    code = str(body.get("error") or "")
    if response.status_code == 401 and code in {"token_used_up", "token_expired"} and body.get("settled") is True:
        used = body.get("uses_consumed")
        taken = isinstance(used, int) and not isinstance(used, bool) and used >= 1
        if code == "token_used_up" or taken:
            _already_unlocked(run, state, console, pending, code)
            return
        _fail(
            run,
            code="unlock_window_ended",
            step="check",
            message=(
                "This payment was confirmed but not unlocked within its access window. "
                "The sats are in your wallet. Run satsgate try again."
            ),
            exit_code=3,
            status="expired",
        )
        return
    if response.status_code == 401 and code == "preimage_required":
        _fail(
            run,
            code="preimage_required",
            step="check",
            message="This Lightning Address does not advertise LUD-21 verify. Pass --preimage from the payer's wallet.",
            exit_code=3,
            status="preimage_required",
        )
        _guide(run, state, console)
        return
    if response.status_code == 401:
        _fail(run, code=code or "preimage_rejected", step="check", message="The preimage did not match this payment.", exit_code=3, status="preimage_rejected")
        return
    _fail(run, code=code or "check_failed", step="check", message=f"The status read returned HTTP {response.status_code}.", exit_code=1, status="failed")


def _unlocked_record(pending: dict[str, Any]) -> dict[str, Any] | None:
    saved = pending.get("unlocked")
    return saved if isinstance(saved, dict) else None


def _say_unlocked(console: _Console, state: _TryState, run: _Run, origin: Any, left: Any) -> None:
    if not console.human:
        return
    console.say(f"Paid. The proxy confirmed {state.amount_sats} sats to {run.payee} and unlocked GET {DEMO_PATH}.")
    if origin is not None:
        console.say(f"The demo origin answered: {json.dumps(origin)}")
    if isinstance(left, int):
        console.say(f"Free unlocks left this month: {left}.")


def _already_unlocked(run: _Run, state: _TryState, console: _Console, pending: dict[str, Any], code: str) -> None:
    """The core says this payment's one use is taken. Show what the first unlock saved. No new debit."""
    saved = _unlocked_record(pending) or {}
    origin = saved.get("origin_response")
    left = saved.get("free_unlocks_left")
    run.status = "paid"
    state.paid = {
        "seconds": None,
        "origin_response": origin,
        "unlocked": True,
        "already_unlocked": True,
        "free_unlocks_left": left if isinstance(left, int) else None,
    }
    if origin is None:
        run.warnings.append("origin_response_not_saved")
    _say_unlocked(console, state, run, origin, left)
    if console.human:
        console.say("This payment was already unlocked. Nothing more was taken.")
    run.next_steps.append(_NEXT_API)


async def _unlock_once(settings: Any, proxy_transport: Any, authorization: str) -> httpx.Response:
    transport = _DemoTransport(proxy_transport)
    app = build_app(settings, transport=transport)
    async with app.router.lifespan_context(app):
        asgi = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=asgi, base_url="http://satsgate-try") as proxy:
            response = await _get(proxy, authorization)
            await response.aread()
            return response


def _check_unlock(
    run: _Run,
    state: _TryState,
    console: _Console,
    root: Path,
    pending: dict[str, Any],
    key: str,
    authorization: str,
    transport: Any,
    proxy_transport: Any,
    pending_path: Path | None = None,
) -> None:
    """Paid: finish like interactive mode. One request through the in-process proxy, one free unlock."""
    started = time.monotonic()
    client = _client(run.api_url, key, transport)
    holder: dict[str, Any] = {}
    try:
        try:
            created_key = client.create_api_key(label=KEY_LABEL, resource_prefix=RESOURCE)
        except SatsgateError as exc:
            _fail(run, code=_error_code(exc), step="create_api_key", message=str(exc), exit_code=1, status="failed")
            return
        api_key = created_key.get("api_key")
        key_info = created_key.get("key") or {}
        if not isinstance(api_key, str) or not api_key.startswith("sgr_"):
            _fail(run, code="bad_api_key", step="create_api_key", message="The core did not return a restricted key.", exit_code=1, status="failed")
            return
        state.api_key = api_key
        state.key_id = int(key_info["id"]) if key_info.get("id") is not None else None
        try:
            with tempfile.TemporaryDirectory(prefix="satsgate-try-") as scratch:
                path = Path(scratch) / "try.yaml"
                path.write_text(render_try_yaml(api_url=run.api_url, sats=state.amount_sats), encoding="utf-8")
                try:
                    settings = _validate_yaml(path, api_key, secrets.token_hex(32))
                except ConfigError as exc:
                    _fail(run, code="invalid_yaml", step="config", message=str(exc), exit_code=1, status="failed")
                    return

            async def go() -> None:
                holder["response"] = await _unlock_once(settings, proxy_transport, authorization)

            _run_async(go())
        finally:
            _revoke(client, run, state)
        response = holder.get("response")
        if response is None:
            _fail(run, code="unlock_failed", step="unlock", message="The demo paywall did not answer. Run the check again.", exit_code=1, status="failed")
            return
        if response.status_code != 200:
            body = _json_or_none(response)
            code = body.get("error") if isinstance(body, dict) else None
            if response.status_code == 402 and code == "payment_pending":
                run.status = "pending"
                state.retry_after_seconds = 5
                return
            _fail(
                run,
                code=str(code or "unlock_failed"),
                step="unlock",
                message=f"The demo paywall answered HTTP {response.status_code}. Run the check again.",
                exit_code=1,
                status="failed",
            )
            return
        origin = _json_or_text(response)
        seconds = round(time.monotonic() - started, 1)
        left: int | None = None
        try:
            remaining = client.get_client().get("quota_remaining")
            left = remaining if isinstance(remaining, int) else None
        except SatsgateError:
            left = None
        state.paid = {
            "seconds": seconds,
            "origin_response": origin,
            "unlocked": True,
            "already_unlocked": False,
            "free_unlocks_left": left,
        }
        run.status = "paid"
        saved = dict(pending)
        saved["unlocked"] = {"origin_response": origin, "free_unlocks_left": left, "unlocked_at": int(time.time())}
        _save_pending(run, root, saved, path=pending_path)
        _say_unlocked(console, state, run, origin, left)
        run.next_steps.append(_NEXT_API)
    finally:
        client.close()


def run_try(
    options: TryOptions,
    *,
    transport: Any = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    sleep: Callable[[float], Any] | None = None,
) -> int:
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    stdout, stderr = invocation.wrap(stdout), invocation.wrap(stderr)
    human = _tty(stdin) and not options.json_mode and not options.no_wait
    console = _Console(stdin, stdout, stderr, human=human, ui=Ui.for_streams(stdout, stderr, human=human))
    run = _Run(status="ready")
    state = _TryState()
    previous = _quiet_http()
    try:
        _execute(options, console, transport, run, state, sleep or asyncio.sleep)
    except KeyboardInterrupt:
        _fail(run, code="interrupted", step="try", message="Stopped. If you already paid, the sats are in your wallet.", exit_code=130, status="interrupted")
    except files.FileRefusal as exc:
        _fail(run, code=exc.code, step="write", message=str(exc), exit_code=3, status=exc.code)
    except Exception as exc:
        if run.exit_code == 0:
            url = run.api_url or (options.api_url or os.environ.get("SATSGATE_API_URL") or DEFAULT_API).strip()
            _fail(run, code="failed", step="try", message=network_message(url, exc), exit_code=1, status="failed")
    finally:
        _restore_http(previous)
    if state.terms_notice:
        run.next_steps.append(state.terms_notice)
    again = _rerun(options, human=True) if run.error and run.error.get("code") == "interrupted" else None
    _emit(console, run, state, interrupt_command=again)
    return run.exit_code
