"""The compact Go to Main Menu line at the end of a normal human run."""

from __future__ import annotations

from satsgate import invocation


def menu_text() -> str:
    return f"Go to Main Menu: {invocation.cli()}"


def emit_menu(console: object) -> None:
    """A rounded card on a color terminal, otherwise one plain line. Never in JSON mode."""
    if not getattr(console, "human", False):
        return
    text = menu_text()
    ui = getattr(console, "ui", None)
    if ui is not None and getattr(ui, "color", False):
        rows = [""] + ui.mini_card(text)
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
