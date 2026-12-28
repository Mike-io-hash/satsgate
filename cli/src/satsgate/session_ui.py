"""Shared interactive-session helpers: machine name, come-back card, folder instructions."""

from __future__ import annotations

from pathlib import Path
from typing import TextIO

from satsgate import invocation
from satsgate.ui import Ui

COME_BACK_LATER_DASHBOARD = (
    "To come back later, open a terminal and run python -m satsgate. "
    "If python is not found, use python3 on macOS and Linux, or py on Windows."
)
FOLDER_ON_MACHINE = (
    "On the machine where your project lives, open a new terminal tab, go to your project folder, and run:"
)


def viewing_machine_name() -> str:
    """The name of the machine this terminal is running on. Never an sgm_ key preview."""
    try:
        from satsgate.machine_store import hostname_slug, read_machine

        found = read_machine()
        if found and found.get("name"):
            name = str(found["name"]).strip()
            if name and not name.startswith("sgm_"):
                return name
        return hostname_slug()
    except Exception:
        try:
            import socket

            host = socket.gethostname().split(".")[0].strip()
            return host or "this computer"
        except Exception:
            return "this computer"


def folder_instruction(machine_name: str | None = None) -> str:
    if machine_name:
        return (
            f"On {machine_name} (the machine where this project lives), open a new terminal tab, "
            "go to your project folder, and run:"
        )
    return FOLDER_ON_MACHINE


def come_back_lines(*, project_folder: bool) -> list[str]:
    command = invocation.cli()
    opens = (
        "From this folder it opens the Project Menu of this project."
        if project_folder
        else "From this folder it opens the Satsgate Dashboard."
    )
    return [
        "To come back later, you only need to run:",
        f"  {command}",
        opens,
    ]


def emit_come_back(ui: Ui, stdout: TextIO, *, project_folder: bool) -> None:
    lines = come_back_lines(project_folder=project_folder)
    raw = stdout
    localized = getattr(stdout, "_stream", None)
    if localized is not None:
        raw = localized
    if ui.color:
        raw.write("\n" + "\n".join(ui.card("Come back later", lines, tone="orange")) + "\n")
        return
    stdout.write("\n".join(lines) + "\n")


def standing_in_project(cwd: Path | None = None) -> bool:
    try:
        from satsgate.account_store import is_project

        return is_project(cwd or Path.cwd())
    except Exception:
        return False
