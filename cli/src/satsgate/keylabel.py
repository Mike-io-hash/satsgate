"""Labels for the active Satsgate key. A machine key is never called an account key."""

from __future__ import annotations

from satsgate.account_store import key_preview


def is_machine_key(key: str | None) -> bool:
    return bool(key) and str(key).startswith("sgm_")


def key_title(key: str | None) -> str:
    preview = key_preview(key) if key else "sg_…"
    if is_machine_key(key):
        return f"This machine {preview}"
    return f"Account {preview}"


def key_inline(key: str | None) -> str:
    preview = key_preview(key) if key else "sg_…"
    if is_machine_key(key):
        return f"this machine {preview}"
    return f"account {preview}"


def rejected_message(key: str | None, *, saved: bool = False) -> str:
    if is_machine_key(key):
        return "This machine's key was rejected."
    if saved:
        return "The saved account key was rejected."
    return "The account key was rejected."


def missing_key_message() -> str:
    return (
        "This command needs your Satsgate account key or a linked machine, "
        "and neither is on this computer. Link this machine, or run it where ~/.satsgate is saved."
    )


def missing_key_fix() -> str:
    from satsgate import invocation

    return f"{invocation.cli()} init"
