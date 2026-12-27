"""`satsgate email`: an optional alert address on the account."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

import httpx

from satsgate import invocation
from satsgate.closing import emit_menu
from satsgate.envelope import finish
from satsgate.init import (
    DEFAULT_API,
    _Console,
    _tty,
    network_message,
    validate_api_url,
)
from satsgate.ui import Ui

_PUT = "/v1/client/alert-email"


@dataclass
class EmailOptions:
    address: str | None = None
    remove: bool = False
    api_url: str | None = None
    json_mode: bool = False
    cwd: Path | None = None


def _fix(address: str | None = None) -> str:
    if address:
        return f"{invocation.cli()} email {address} --json"
    return f"{invocation.cli()} email you@example.com --json"


def _body(**kwargs: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schema_version": 1,
        "ok": False,
        "exit_code": 1,
        "email": None,
    }
    base.update(kwargs)
    return finish(base)


def _emit(console: _Console, body: dict[str, Any], *, human: bool, stdout: TextIO) -> int:
    if human and body["exit_code"] == 0:
        for line in body.get("_lines") or []:
            if console.ui.rich and line.startswith("Alerts for low or zero balance"):
                console._write(console.stdout, [console.ui.paint("yellow", line)])
            elif console.ui.rich and line.startswith("We sent a confirmation link to "):
                first, _, rest = line.partition(". ")
                painted = console.ui.paint("green", console.ui.ok) + " " + console.ui.paint("green", first + ".")
                if rest:
                    painted += " " + rest
                console._write(console.stdout, [painted])
            else:
                console.say(line)
        if body["status"] == "removed":
            console.say("Ready. Alert email removed.")
        else:
            console.say("! Waiting for confirmation.")
        emit_menu(console)
        return 0
    if human:
        message = (body.get("error") or {}).get("message") or ""
        fix = (body.get("error") or {}).get("fix")
        console.show_error(message, fix)
        return int(body["exit_code"])
    public = {key: value for key, value in body.items() if key != "_lines"}
    stdout.write(json.dumps(public) + "\n")
    return int(body["exit_code"])


def _account_key(root: Path) -> str | None:
    del root
    from satsgate.machine_store import read_session_key

    return read_session_key()


def run_email(
    options: EmailOptions,
    *,
    transport: Any = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    stdout, stderr = invocation.wrap(stdout), invocation.wrap(stderr)
    human = _tty(stdout) and _tty(stdin) and not options.json_mode
    console = _Console(stdin, stdout, stderr, human=human, ui=Ui.for_streams(stdout, stderr, human=human))
    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
    api_url = (options.api_url or os.environ.get("SATSGATE_API_URL") or DEFAULT_API).strip()
    problem = validate_api_url(api_url)
    if problem:
        body = _body(status="usage", exit_code=2, error={"code": "bad_api_url", "message": problem, "fix": _fix()})
        return _emit(console, body, human=human, stdout=stdout)
    key = _account_key(root)
    if not key:
        from satsgate.account_store import read_project_key

        if read_project_key(root):
            body = _body(
                status="account_key_needed",
                exit_code=3,
                error={
                    "code": "account_key_needed",
                    "message": "This command needs your Satsgate account key or a linked machine, and neither is on this computer.",
                    "fix": "Link this machine, or run it where ~/.satsgate is saved.",
                },
            )
            return _emit(console, body, human=human, stdout=stdout)
        body = _body(
            status="not_set_up",
            exit_code=3,
            error={"code": "no_account", "message": "There is no key saved in ~/.satsgate.", "fix": f"{invocation.cli()} init"},
        )
        return _emit(console, body, human=human, stdout=stdout)
    address = (options.address or "").strip()
    if not address and not options.remove:
        if human:
            prompt = "Alert email address (Enter to cancel): "
            if console.ui.rich:
                prompt = console.ui.paint("cyan", prompt)
            address = console.ask(prompt).strip()
            if not address:
                console.say("Stopped. Nothing was changed.")
                emit_menu(console)
                return 0
        else:
            body = _body(
                status="usage",
                exit_code=2,
                error={
                    "code": "usage",
                    "message": "Pass an email address, or --remove.",
                    "fix": _fix(),
                },
            )
            return _emit(console, body, human=human, stdout=stdout)
    try:
        with httpx.Client(timeout=20.0, transport=transport) as http:
            if options.remove:
                response = http.delete(f"{api_url.rstrip('/')}{_PUT}", headers={"X-Api-Key": key})
            else:
                response = http.put(
                    f"{api_url.rstrip('/')}{_PUT}",
                    headers={"X-Api-Key": key, "Content-Type": "application/json"},
                    json={"email": address},
                )
            try:
                data = response.json()
            except ValueError:
                data = {}
    except httpx.HTTPError as exc:
        body = _body(
            status="failed",
            exit_code=1,
            error={"code": "network", "message": network_message(api_url, exc), "fix": _fix(address or None)},
        )
        return _emit(console, body, human=human, stdout=stdout)
    if response.status_code == 429:
        body = _body(
            status="rate_limited",
            exit_code=4,
            error={
                "code": "rate_limited",
                "message": "The API is limiting requests. Wait a minute and run the same command again.",
                "fix": _fix(address or None),
            },
        )
        return _emit(console, body, human=human, stdout=stdout)
    if response.status_code in {401, 403}:
        body = _body(
            status="attention",
            exit_code=3,
            error={"code": "account_key_rejected", "message": __import__("satsgate.keylabel", fromlist=["rejected_message"]).rejected_message(key, saved=True), "fix": f"{invocation.cli()} init"},
        )
        return _emit(console, body, human=human, stdout=stdout)
    if response.status_code >= 400:
        code = str(data.get("error") or "request_failed") if isinstance(data, dict) else "request_failed"
        detail = data.get("detail") if isinstance(data, dict) and isinstance(data.get("detail"), str) else ""
        message = detail or f"The API refused the alert email ({code})."
        body = _body(status="failed", exit_code=3 if response.status_code < 500 else 1, error={"code": code, "message": message, "fix": _fix(address or None)})
        return _emit(console, body, human=human, stdout=stdout)
    if options.remove:
        body = _body(ok=True, exit_code=0, status="removed", email=None)
        return _emit(console, body, human=human, stdout=stdout)
    saved = address
    if isinstance(data, dict) and isinstance(data.get("email"), str):
        saved = data["email"]
    lines = [
        "Alerts for low or zero balance, payout address changes, account key rotation, alert email changes, referral rewards and webhook problems.",
        (
            f"We sent a confirmation link to {saved}. Open it within 24 hours to turn alerts on. "
            "Until then, no alerts are sent to this address."
        ),
    ]
    if isinstance(data, dict) and data.get("alert_email"):
        lines.append("Your current alert email keeps receiving alerts until the new one is confirmed.")
    body = _body(ok=True, exit_code=0, status="pending_confirmation", email=saved, _lines=lines)
    body["confirmed"] = False
    body["next_step"] = f"Open the confirmation link sent to {saved} within 24 hours."
    return _emit(console, body, human=human, stdout=stdout)
