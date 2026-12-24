"""The compact Go to Satsgate Dashboard line at the end of a normal human run."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from pathlib import Path

from satsgate import invocation

DASHBOARD_NAV_TEXT = "d) Go to Satsgate Dashboard (account, all projects, topup, email, referral)"

_MENU_SUPPRESSED: ContextVar[bool] = ContextVar("satsgate_menu_suppressed", default=False)


def menu_text() -> str:
    cli = invocation.cli()
    inside = False
    try:
        from satsgate.account_store import is_project

        inside = is_project(Path.cwd())
    except Exception:
        inside = False
    if inside:
        return (
            f"Go to Satsgate Dashboard: run {cli} outside a project folder\n"
            f"(inside this folder, {cli} opens the Project Menu, then press d)."
        )
    return f"Go to Satsgate Dashboard: {cli}"


def menu_suppressed() -> bool:
    return _MENU_SUPPRESSED.get()


@contextmanager
def suppress_menu() -> Iterator[None]:
    token = _MENU_SUPPRESSED.set(True)
    try:
        yield
    finally:
        _MENU_SUPPRESSED.reset(token)


def emit_menu(console: object) -> None:
    """An orange card on a color terminal, otherwise one plain line. Never in JSON mode."""
    if menu_suppressed():
        return
    if not getattr(console, "human", False):
        return
    text = menu_text()
    ui = getattr(console, "ui", None)
    if ui is not None and getattr(ui, "color", False):
        rows = [""] + ui.mini_card(text, tone="orange")
        writer = getattr(console, "_write", None)
        if callable(writer):
            writer(console.stdout, rows)
            return
        plain_write = getattr(console, "write", None)
        if callable(plain_write):
            plain_write(rows)
            return
    say = getattr(console, "say", None)
    if callable(say):
        say(text)
