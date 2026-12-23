"""Resolve the core API URL the same way for every CLI command."""

from __future__ import annotations

import os

from satsgate.account_store import DEFAULT_CORE, read_core_url


def resolve_core_url(explicit: str | None = None) -> str:
    """`--api-url`, then `SATSGATE_API_URL`, then the saved core URL, then the public default."""
    chosen = (explicit or "").strip()
    if chosen:
        return chosen
    env = (os.environ.get("SATSGATE_API_URL") or "").strip()
    if env:
        return env
    try:
        from satsgate.machine_store import read_machine

        machine = read_machine()
    except Exception:
        machine = None
    if machine and machine.get("core_url"):
        saved_machine = str(machine["core_url"]).strip()
        if saved_machine:
            return saved_machine
    saved = read_core_url()
    if saved:
        return saved
    return DEFAULT_CORE
