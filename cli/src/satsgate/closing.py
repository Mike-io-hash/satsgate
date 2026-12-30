"""The compact Go to Satsgate Dashboard line at the end of a normal human run."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator

from satsgate import invocation

DASHBOARD_NAV_TEXT = "d) Go to Satsgate Dashboard (account, all projects, topup, email, referral)"

_MENU_SUPPRESSED: ContextVar[bool] = ContextVar("satsgate_menu_suppressed", default=False)
_IN_PROJECT_MENU: ContextVar[bool] = ContextVar("satsgate_in_project_menu", default=False)


def in_project_menu() -> bool:
    return _IN_PROJECT_MENU.get()


@contextmanager
def project_menu_scope() -> Iterator[None]:
    token = _IN_PROJECT_MENU.set(True)
    try:
        yield
    finally:
        _IN_PROJECT_MENU.reset(token)


def inside_project_folder(root: Path | None = None) -> bool:
    try:
        from satsgate.account_store import is_project, same_folder

        cwd = Path.cwd()
        if is_project(cwd):
            return True
        if root is not None and same_folder(root, cwd) and is_project(root):
            return True
    except Exception:
        return False
    return False


def next_card_lines(prefix: str | None = None) -> list[str]:
    cli = prefix or invocation.cli()
    return [
        f"From this project folder, {cli} opens this project's Menu (press d there for the Satsgate Dashboard).",
        "To open the Satsgate Dashboard directly, go to your home folder and run:",
        "  cd ~",
        f"  {cli}",
    ]


def menu_text() -> str:
    cli = invocation.cli()
    if inside_project_folder():
        return "\n".join(next_card_lines(cli))
    return f"To open the Satsgate Dashboard, run: {cli}"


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
        if inside_project_folder():
            rows = [""] + ui.card("Next", next_card_lines(), tone="orange")
        else:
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
