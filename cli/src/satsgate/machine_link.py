"""Link a new machine to an existing Satsgate account."""

from __future__ import annotations

import time
from typing import Any

from satsgate import invocation, machine_store, machines
from satsgate.coreapi import ApiError
from satsgate.init import _Console

ACCOUNT_CARD = "This machine is not linked to a Satsgate account yet."
ACCOUNT_PROMPT = "Do you already have a Satsgate account on another machine? [y/n] "
ASK_YN = "Please answer y or n."
EXPIRED_BODY = "Run init again to get a new code, or answer n to create a new account."
DENIED_BODY = "This link was not approved. Run init again to get a new code, or answer n to create a new account."
PAYEE_CONFLICT = (
    "That Lightning Address is already linked to another Satsgate account. "
    "If that account is yours on another machine, answer y to link this machine instead of creating a new account."
)


def ask_yn(console: _Console, prompt: str) -> str:
    while True:
        raw = console.ask(prompt)
        if raw == "":
            raise EOFError
        answer = raw.strip().lower()
        if answer in {"y", "n"}:
            return answer
        console.say(ASK_YN)


def show_account_card(console: _Console) -> None:
    if console.ui.rich:
        console.stdout.write("\n")
        console._write(console.stdout, console.ui.card("Satsgate account", [ACCOUNT_CARD], tone="orange"))
    else:
        console.say(ACCOUNT_CARD)


def show_link_card(console: _Console, code: str) -> None:
    lines = [
        f"Code: {code}",
        "",
        "On a machine that already has your account, open the Satsgate Dashboard and",
        "choose m) machines, then a) approve.",
        "",
        "This code expires in 15 minutes.",
        "Waiting for approval...",
    ]
    if console.ui.rich:
        console._write(console.stdout, console.ui.card("Link this machine", lines, tone="orange"))
    else:
        console.say("Link this machine")
        for line in lines:
            console.say(line)


def show_expired(console: _Console) -> None:
    if console.ui.rich:
        console._write(console.stdout, console.ui.card("! Link code expired", [EXPIRED_BODY], tone="yellow"))
    else:
        console.say("! Link code expired")
        console.say(EXPIRED_BODY)


def show_denied(console: _Console) -> None:
    if console.ui.rich:
        console._write(console.stdout, console.ui.card("! Link not approved", [DENIED_BODY], tone="yellow"))
    else:
        console.say("! Link not approved")
        console.say(DENIED_BODY)


def announce_linked(console: _Console, name: str) -> None:
    folder = machine_store.saved_key_message()
    console.say(f"✓ This machine is linked to your Satsgate account as {name}.")
    console.say("The Dashboard on this machine shows all your machines and projects.")
    console.say(folder)


def wait_for_approval(
    console: _Console,
    api_url: str,
    *,
    code: str,
    poll_token: str,
    expires_at: int,
    transport: Any = None,
) -> dict[str, Any]:
    """Poll until approved, denied, cancelled, expired, or Ctrl-C."""
    while True:
        if int(time.time()) >= int(expires_at):
            return {"status": "expired"}
        try:
            status, payload = machines.poll_link(api_url, code, poll_token, transport=transport)
        except ApiError:
            time.sleep(machines.POLL_SECONDS)
            continue
        if status == 410 or payload.get("status") == "expired" or payload.get("error") == "link_code_expired":
            return {"status": "expired"}
        state = str(payload.get("status") or "")
        if state == "approved" and str(payload.get("machine_key") or "").startswith("sgm_"):
            return payload
        if state in {"cancelled", "denied"}:
            return {"status": state}
        if state == "delivered":
            return {"status": "cancelled"}
        if status >= 400 and payload.get("error") not in {None, "link_poll_unauthorized"}:
            if payload.get("error") == "link_code_not_found":
                return {"status": "cancelled"}
        time.sleep(machines.POLL_SECONDS)


def start_human_link(
    console: _Console,
    api_url: str,
    *,
    transport: Any = None,
) -> dict[str, Any] | None:
    link = machines.request_link_code(api_url, transport=transport)
    code = str(link.get("code") or "")
    show_link_card(console, code)
    try:
        result = wait_for_approval(
            console,
            api_url,
            code=code,
            poll_token=str(link.get("poll_token") or ""),
            expires_at=int(link.get("expires_at") or 0),
            transport=transport,
        )
    except KeyboardInterrupt:
        console.say("Stopped. Run init again to get a new code, or answer n to create a new account.")
        return None
    if result.get("status") == "approved" or str(result.get("machine_key") or "").startswith("sgm_"):
        saved = machines.save_approved_machine(api_url, result)
        announce_linked(console, str(saved.get("name") or machine_store.suggested_name()))
        return saved
    if result.get("status") == "expired":
        show_expired(console)
        return None
    show_denied(console)
    return None


def agent_link_pending(
    api_url: str,
    *,
    transport: Any = None,
) -> dict[str, Any]:
    """Resume or start a pending link. Never creates an account."""
    pending = machine_store.read_pending_link()
    if machine_store.pending_link_fresh(pending, core_url=api_url) and pending is not None:
        status, payload = machines.poll_link(
            api_url,
            str(pending.get("code") or ""),
            str(pending.get("poll_token") or ""),
            transport=transport,
        )
        state = str(payload.get("status") or "")
        if state == "approved" and str(payload.get("machine_key") or "").startswith("sgm_"):
            machines.save_approved_machine(api_url, payload, machine_ref=str(pending.get("machine_ref") or "") or None)
            return {"status": "approved"}
        if state == "pending" and status < 400:
            remaining = max(0, int(pending.get("expires_at") or 0) - int(time.time()))
            link = dict(pending)
            link["expires_in_seconds"] = remaining
            return machines.link_pending_body(link, command=machines.resume_command())
        machine_store.clear_pending_link()
    link = machines.request_link_code(api_url, transport=transport)
    stored = {
        "code": link.get("code"),
        "poll_token": link.get("poll_token"),
        "suggested_name": link.get("suggested_name") or machine_store.suggested_name(),
        "expires_at": link.get("expires_at"),
        "core_url": api_url,
        "machine_ref": machine_store.existing_machine_ref(),
    }
    machine_store.write_pending_link(stored)
    return machines.link_pending_body(link, command=f"{invocation.cli()} init --json")
