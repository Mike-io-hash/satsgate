"""Referral link and ``init --ref``. Credit is prepaid service credit, not money.

The core owns the rules. This module sends the code, prints what the core returns, and
never stops setup when a code cannot be used.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

import httpx
from satsgate_sdk import SatsgateError

from satsgate import invocation
from satsgate.closing import emit_menu
from satsgate.envelope import finish
from satsgate.ui import Ui
from satsgate import modes
from satsgate.init import (
    DEFAULT_API,
    _Console,
    _error_code,
    _quiet_http,
    _restore_http,
    _tty,
    network_message,
    validate_api_url,
)

# Same pattern as app/referrals.py CODE_RE. No Crockford substitution: a code is never rewritten into another.
CODE_RE = re.compile(r"^ref-[0-9A-HJKMNP-TV-Z]{6}$")
FIX_USE = "uvx satsgate referral --use <code>"
DISABLED_DETAIL = "The referral program is not enabled on this Satsgate server."
DISABLED_FIX = "uvx satsgate status"
MISSING_DETAIL = (
    "No account in ~/.satsgate. On the machine where your project will run, open your project folder (cd your-project-folder) "
    "and run satsgate init, or run satsgate try to test first."
)
MISSING_FIX = "uvx satsgate init"
REJECTED_DETAIL = "The account key was rejected."
REJECTED_FIX = "uvx satsgate status"
SHARE_LINK = "Share Satsgate: {link}"
SHARE_DETAIL = (
    "  When an account you refer makes its first paid top-up, you both get prepaid service credit. "
    "Details: uvx satsgate referral"
)
SHARE_POWERED = (
    'Your 402 responses include a "Powered by Satsgate" link with your referral code: '
    "every seller who installs from it earns you free credit."
)
EXPLAINER = (
    "When an account you refer makes its first paid top-up within 180 days of signing up, "
    "it gets extra prepaid credit equal to that top-up, up to 10,000 sats, and you get the same amount. "
    "Referral credit is prepaid service balance. It is not money. Up to 20 rewards in any 365 days."
)
SHARE_NOW = (
    "You can share your link now. Your part of a reward is added once this account has a paid live unlock "
    "and an accepted payout address (it waits up to 180 days)."
)
NEEDS_TERMS = "To receive referral credit, accept the newest terms: uvx satsgate status --accept-terms"


class SignupRejected(Exception):
    """POST /v1/accounts answered 422. The core is older than 0.21.0 and no account was opened."""


@dataclass
class ReferralOptions:
    api_url: str | None = None
    json_mode: bool = False
    use: str | None = None
    cwd: Path | None = None


def normalize(raw: str) -> str:
    """Strip whitespace. A ``ref-`` prefix is lowercased and the rest is uppercased."""
    text = raw.strip()
    if len(text) >= 4 and text[:4].lower() == "ref-":
        return "ref-" + text[4:].upper()
    return text


def well_formed(code: str) -> bool:
    return CODE_RE.fullmatch(code) is not None


def notice_not_found(code: str | None) -> str:
    """b1 when the code matches CODE_RE, otherwise b2 (the input is not echoed)."""
    if code and well_formed(code):
        return (
            f"Referral code {code} was not found. Setup continued without it. "
            f"If you have the right code, run before your first top-up: {FIX_USE}"
        )
    return (
        "Referral code was not found. Setup continued without it. "
        f"If you have the right code, run before your first top-up: {FIX_USE}"
    )


def notice_disabled(code: str | None) -> str:
    """b3 when the code matches CODE_RE, otherwise b2."""
    if code and well_formed(code):
        return (
            f"Referral code {code} was not used: the referral program is not enabled on this Satsgate server. "
            "Setup continued without it."
        )
    return notice_not_found(None)


def from_signup(field: object) -> dict[str, str]:
    """Map the signup ``referral`` field. Absent or unknown becomes disabled."""
    if not isinstance(field, dict):
        return {"status": "disabled"}
    status = field.get("status")
    if status == "attached":
        return {"status": "attached"}
    if status == "not_found":
        fix = field.get("fix")
        return {"status": "not_found", "fix": fix if isinstance(fix, str) and fix else FIX_USE}
    return {"status": "disabled"}


def signup_lines(referred_by: dict[str, str], code: str) -> list[str]:
    status = referred_by.get("status")
    shown = code if well_formed(code) else None
    if status == "not_found":
        return [notice_not_found(shown)]
    if status == "disabled":
        return [notice_disabled(shown)]
    return []


def create_with_code(base_url: str, code: str, transport: Any) -> dict:
    """POST /v1/accounts with a referral code. Same client rules as ``create_account``.

    422 raises ``SignupRejected`` (no account was opened). Any other failure raises
    ``SatsgateError`` the way the SDK does, so a 429 is not retried.
    """
    url = f"{base_url.rstrip('/')}/v1/accounts"
    with httpx.Client(timeout=10.0, transport=transport) as http:
        response = http.post(url, json={"referral_code": code}, headers={"Content-Type": "application/json"})
    if response.status_code == 422:
        raise SignupRejected()
    return _accept_created(response)


def _accept_created(response: httpx.Response) -> dict:
    """Accept 201 the way the SDK accepts a created account. Other statuses raise ``SatsgateError``."""
    try:
        data = response.json()
    except Exception as exc:
        raise SatsgateError(
            f"request failed ({response.status_code}): non-json response",
            status_code=response.status_code,
            data=None,
        ) from exc
    if not isinstance(data, dict):
        raise SatsgateError(
            f"request failed ({response.status_code}): non-json response",
            status_code=response.status_code,
            data=None,
        )
    if response.status_code == 201:
        return data
    code = data.get("error")
    detail = code if isinstance(code, str) else "error"
    text = data.get("detail")
    if isinstance(text, str):
        shown = text.strip()
        if len(shown) > 300:
            shown = shown[:297] + "..."
        if shown and shown != detail:
            detail = f"{detail}: {shown}"
    raise SatsgateError(
        f"request failed ({response.status_code}): {detail}",
        status_code=response.status_code,
        data=data,
        error=code if isinstance(code, str) else None,
    )


def _read_json(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _old_core(response: httpx.Response, data: dict) -> bool:
    """404 that is not a Satsgate error, or 405: a core older than 0.21.0."""
    if response.status_code == 405:
        return True
    if response.status_code == 404 and not isinstance(data.get("error"), str):
        return True
    return False


def _client_call(method: str, base_url: str, path: str, key: str, transport: Any, body: dict | None = None) -> httpx.Response:
    url = f"{base_url.rstrip('/')}{path}"
    headers = {"X-Api-Key": key, "Accept": "application/json", "Content-Type": "application/json"}
    with httpx.Client(timeout=10.0, transport=transport) as http:
        return http.request(method, url, headers=headers, json=body)


def put_code(base_url: str, key: str, code: str, transport: Any) -> dict[str, Any]:
    """PUT /v1/client/referral. Returns referred_by and the human lines. Never raises for an API answer."""
    try:
        response = _client_call("PUT", base_url, "/v1/client/referral", key, transport, {"code": code})
    except httpx.HTTPError as exc:
        raise exc
    data = _read_json(response)
    if _old_core(response, data):
        return {
            "referred_by": {"status": "disabled"},
            "lines": [notice_disabled(code)],
            "status_code": response.status_code,
        }
    if response.status_code == 200 and data.get("ok") is True:
        return {"referred_by": {"status": "attached"}, "lines": [], "body": data, "status_code": 200}
    error = data.get("error") if isinstance(data.get("error"), str) else "request_failed"
    detail = data.get("detail") if isinstance(data.get("detail"), str) else ""
    fix = data.get("fix") if isinstance(data.get("fix"), str) else ""
    return {
        "referred_by": {"status": "not_attached", "error": error, "detail": detail, "fix": fix},
        "lines": [line for line in (detail, fix) if line],
        "body": data,
        "status_code": response.status_code,
    }


def get_referral(base_url: str, key: str, transport: Any) -> httpx.Response:
    return _client_call("GET", base_url, "/v1/client/referral", key, transport)


def closing_lines(block: object, mode: str) -> list[str]:
    """a1 and a2 when the account has a link. a3 for proxy and protect."""
    if not isinstance(block, dict):
        return []
    link = block.get("link")
    if not isinstance(link, str) or not link:
        return []
    lines = [SHARE_LINK.format(link=link), SHARE_DETAIL]
    if mode in {"proxy", "protect"}:
        lines.append(SHARE_POWERED)
    return lines


def json_block(block: object, referred_by: object, *, gave_ref: bool) -> dict[str, Any] | None:
    """The init --json ``referral`` value. None when there is no block and no --ref."""
    present = isinstance(block, dict)
    if not present and not gave_ref:
        return None

    def pick(name: str) -> str | None:
        if not present:
            return None
        value = block.get(name)  # type: ignore[union-attr]
        return value if isinstance(value, str) else None

    out = {
        "code": pick("code"),
        "link": pick("link"),
        "install": pick("install"),
    }
    if pick("install_pip"):
        out["install_pip"] = pick("install_pip")
    out["referred_by"] = referred_by if gave_ref else None
    return out


def _counts(body: dict) -> dict[str, int]:
    names = ("waiting_first_topup", "pending", "rewarded", "expired", "denied")
    raw = body.get("referred_counts")
    if isinstance(raw, dict):
        return {name: int(raw.get(name) or 0) for name in names}
    found = {name: 0 for name in names}
    for item in body.get("referred") or []:
        if isinstance(item, dict) and item.get("status") in found:
            found[str(item["status"])] += 1
    return found


def _to_you(body: dict) -> int:
    value = body.get("referrer_rewarded_msat")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    total = 0
    for item in body.get("referred") or []:
        if isinstance(item, dict) and item.get("status") == "rewarded":
            amount = item.get("rewarded_msat")
            if isinstance(amount, int) and not isinstance(amount, bool):
                total += amount
    return total


def share_command(body: dict) -> str | None:
    """The install command to share, the way this CLI was started: pip + python -m, or uvx (the default)."""
    pip = body.get("install_pip")
    if invocation.style() in {"module", "script"} and isinstance(pip, str) and pip:
        return pip
    install = body.get("install")
    return install if isinstance(install, str) else None


def share_command_lines(body: dict) -> list[str]:
    """Human install steps, each command on its own line, with no ``&&``."""
    lines = ["Command to share:"]
    pip = body.get("install_pip")
    if invocation.style() in {"module", "script"} and isinstance(pip, str) and pip:
        parts = [part.strip() for part in pip.split(" && ") if part.strip()]
        shown: list[str] = []
        inserted = False
        for part in parts:
            if not inserted and " init" in f" {part}":
                shown.append("cd your-project-folder")
                inserted = True
            shown.append(invocation.rewrite_python(part) if invocation.style() is not None else part)
        if not inserted:
            shown.append("cd your-project-folder")
        lines.extend(f"  {part}" for part in shown)
        lines.append("  If python is not found, use python3 on macOS and Linux, or py on Windows.")
        return lines
    install = body.get("install")
    if isinstance(install, str) and install:
        lines.append("  cd your-project-folder")
        lines.append(f"  {install}")
    return lines


def human_lines(body: dict) -> list[str]:
    """c1–c5, then c6 or c7 when the account cannot receive a reward yet."""
    counts = _counts(body)
    lines = [
        f"Your referral link: {body.get('link')}",
        *share_command_lines(body),
        "",
        EXPLAINER,
        "",
        f"Referred accounts: {body.get('referred_total')}",
        f"  Waiting for a first paid top-up: {counts['waiting_first_topup']}",
    ]
    rewarded = counts["rewarded"]
    if rewarded:
        lines.append(f"  Rewarded: {rewarded} ({modes.format_sats(_to_you(body))} to you)")
    else:
        lines.append("  Rewarded: 0")
    if counts["pending"]:
        lines.append(f"  Pending: {counts['pending']}")
    if counts["expired"]:
        lines.append(f"  Expired: {counts['expired']}")
    if counts["denied"]:
        lines.append(f"  Not rewarded: {counts['denied']}")
    lines.append(f"Terms: {body.get('terms_url')}")
    reason = body.get("eligible_reason")
    if body.get("eligible_to_refer") is False and reason == "needs_terms":
        lines.append(NEEDS_TERMS)
    elif reason in {"needs_paid_live_unlock", "needs_payout_address"}:
        lines.append(SHARE_NOW)
    return lines


def added_line(code: str, body: dict) -> str:
    return (
        f"Referral code {code} added. Your first paid top-up before {body.get('first_topup_before')} "
        "adds extra prepaid credit equal to that top-up, up to 10,000 sats."
    )


def _envelope(core: dict, *, exit_code: int) -> dict[str, Any]:
    out: dict[str, Any] = {"schema_version": 1, "exit_code": exit_code}
    out.update(core)
    return out


def _error_body(*, exit_code: int, error: str, detail: str, fix: str) -> dict[str, Any]:
    body = {
        "schema_version": 1,
        "ok": False,
        "exit_code": exit_code,
        "error": {"code": error, "message": detail, "fix": fix},
        "detail": detail,
        "fix": fix,
    }
    return finish(body, status="error", next_steps=[fix] if fix else [])


def _emit(console: _Console, *, human_lines_out: list[str], payload: dict, exit_code: int) -> int:
    if console.human:
        if exit_code != 0:
            console.show_error("\n".join(human_lines_out))
        else:
            for line in human_lines_out:
                console.say(line)
            emit_menu(console)
    else:
        console.stdout.write(json.dumps(payload) + "\n")
    return exit_code


def _disabled_error() -> dict[str, Any]:
    return _error_body(exit_code=1, error="referrals_disabled", detail=DISABLED_DETAIL, fix=DISABLED_FIX)


def run_referral(
    options: ReferralOptions,
    *,
    transport: Any = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Show the referral link, or add a code with --use. Never prints the account key."""
    import sys

    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    stdout, stderr = invocation.wrap(stdout), invocation.wrap(stderr)
    human = _tty(stdout) and not options.json_mode
    console = _Console(stdin, stdout, stderr, human=human, ui=Ui.for_streams(stdout, stderr, human=human))
    api_url = (options.api_url or os.environ.get("SATSGATE_API_URL") or DEFAULT_API).strip()
    problem = validate_api_url(api_url)
    if problem:
        return _emit(
            console,
            human_lines_out=[problem],
            payload=_error_body(exit_code=2, error="bad_api_url", detail=problem, fix="uvx satsgate referral --api-url https://api.satsgate.org"),
            exit_code=2,
        )
    from satsgate.machine_store import read_session_key

    key = read_session_key()
    if not key:
        return _emit(
            console,
            human_lines_out=[MISSING_DETAIL],
            payload=_error_body(exit_code=2, error="missing_account", detail=MISSING_DETAIL, fix=MISSING_FIX),
            exit_code=2,
        )
    previous = _quiet_http()
    try:
        if options.use is not None:
            return _use(console, api_url, key, normalize(options.use), transport)
        return _show(console, api_url, key, transport)
    finally:
        _restore_http(previous)


def _use(console: _Console, api_url: str, key: str, code: str, transport: Any) -> int:
    try:
        outcome = put_code(api_url, key, code, transport)
    except httpx.HTTPError as exc:
        return _network(console, exc, api_url)
    except SatsgateError as exc:
        return _rejected_or_error(console, exc, key)
    status_code = int(outcome.get("status_code") or 0)
    if status_code == 401:
        return _rejected(console, outcome.get("body") or {}, key)
    if status_code == 403:
        data = outcome.get("body") or {}
        error = data.get("error") if isinstance(data.get("error"), str) else "request_failed"
        detail = data.get("detail") if isinstance(data.get("detail"), str) else ""
        sent = data.get("fix")
        fix = sent if isinstance(sent, str) and sent else REJECTED_FIX
        return _emit(
            console,
            human_lines_out=[line for line in (detail, fix) if line],
            payload=_error_body(exit_code=1, error=error, detail=detail, fix=fix),
            exit_code=1,
        )
    referred = outcome["referred_by"]
    if referred.get("status") == "attached":
        body = outcome.get("body") or {}
        line = added_line(code, body)
        return _emit(
            console,
            human_lines_out=[line],
            payload=finish(_envelope(body, exit_code=0), status="updated"),
            exit_code=0,
        )
    if referred.get("status") == "disabled":
        return _emit(console, human_lines_out=[DISABLED_DETAIL, DISABLED_FIX], payload=_disabled_error(), exit_code=1)
    return _emit(
        console,
        human_lines_out=list(outcome.get("lines") or []),
        payload=_error_body(
            exit_code=1,
            error=str(referred.get("error") or ""),
            detail=str(referred.get("detail") or ""),
            fix=str(referred.get("fix") or ""),
        ),
        exit_code=1,
    )


def _show(console: _Console, api_url: str, key: str, transport: Any) -> int:
    try:
        response = get_referral(api_url, key, transport)
    except httpx.HTTPError as exc:
        return _network(console, exc, api_url)
    data = _read_json(response)
    if response.status_code in {401, 403}:
        return _rejected(console, data, key)
    if _old_core(response, data):
        return _emit(console, human_lines_out=[DISABLED_DETAIL, DISABLED_FIX], payload=_disabled_error(), exit_code=1)
    if response.status_code == 200 and data.get("ok") is True:
        return _emit(
            console,
            human_lines_out=human_lines(data),
            payload=finish(_envelope(data, exit_code=0), status="shown"),
            exit_code=0,
        )
    error = data.get("error") if isinstance(data.get("error"), str) else "request_failed"
    detail = data.get("detail") if isinstance(data.get("detail"), str) else ""
    fix = data.get("fix") if isinstance(data.get("fix"), str) else ""
    lines = [line for line in (detail, fix) if line]
    return _emit(
        console,
        human_lines_out=lines,
        payload=_error_body(exit_code=1, error=error, detail=detail, fix=fix),
        exit_code=1,
    )


def _network(console: _Console, exc: BaseException, api_url: str) -> int:
    detail = exc.__class__.__name__
    return _emit(
        console,
        human_lines_out=[network_message(api_url, exc)],
        payload=_error_body(exit_code=1, error="network", detail=detail, fix="uvx satsgate referral"),
        exit_code=1,
    )


def _rejected(console: _Console, data: dict, key: str | None = None) -> int:
    from satsgate.keylabel import rejected_message

    error = data.get("error") if isinstance(data.get("error"), str) else "request_failed"
    detail = rejected_message(key) if key else REJECTED_DETAIL
    return _emit(
        console,
        human_lines_out=[detail],
        payload=_error_body(exit_code=3, error=error, detail=detail, fix=REJECTED_FIX),
        exit_code=3,
    )


def _rejected_or_error(console: _Console, exc: SatsgateError, key: str | None = None) -> int:
    if exc.status_code in {401, 403}:
        return _rejected(console, exc.data or {}, key)
    return _emit(
        console,
        human_lines_out=[str(exc)],
        payload=_error_body(exit_code=1, error=_error_code(exc), detail=str(exc), fix="uvx satsgate referral"),
        exit_code=1,
    )
