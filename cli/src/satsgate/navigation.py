"""One loop for the Project Menu and the Satsgate Dashboard. Screens return; they do not call each other."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from satsgate.closing import DASHBOARD_NAV_TEXT
from satsgate.ui import Ui


@dataclass(frozen=True)
class Exit:
    code: int


@dataclass(frozen=True)
class Goto:
    kind: str
    path: Path | None = None


@dataclass(frozen=True)
class Ran:
    code: int
    origin: str


def _raw(stream: TextIO) -> TextIO:
    from satsgate import invocation

    if isinstance(stream, invocation._Localized):
        return stream._stream  # type: ignore[attr-defined]
    return stream


def _project_name(path: Path) -> str:
    from satsgate.helpcmd import _project_identity

    name, _mode, _preview = _project_identity(path)
    return name


def _write_cards(ui: Ui, stdout: TextIO, lines: list[tuple[str, str]]) -> None:
    raw = _raw(stdout)
    raw.write("\n")
    for text, tone in lines:
        if ui.color:
            raw.write("\n".join(ui.mini_card(text, tone=tone)) + "\n")
        else:
            stdout.write(text + "\n")


def _ask(ui: Ui, stdin: TextIO, stdout: TextIO, stderr: TextIO, prompt: str) -> str | None:
    """The typed line, or None on Ctrl-C. EOF is an empty string."""
    stderr.write(ui.prompt(prompt))
    stderr.flush()
    try:
        from satsgate.stdin_pending import read_line

        answer = read_line(stdin)
    except KeyboardInterrupt:
        stdout.write("\n")
        return None
    if not answer:
        return ""
    return answer


def _navigate(
    ran: Ran,
    *,
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    project_path: Path | None,
) -> Exit | Goto:
    ui = Ui.for_streams(stdout, stderr, human=True)
    if ran.origin in {"project", "remote_project"}:
        from satsgate import chosen

        managed = chosen.current()
        name = (managed.project if managed and managed.project else None) or _project_name(project_path or Path.cwd())
        cards = [
            (f"p) Return to Project Menu ({name})", "cyan"),
            (DASHBOARD_NAV_TEXT, "orange"),
        ]
        prompt = "Choose p (Project Menu), d (Dashboard), or Enter to exit: "
        invalid = "! Type p, d, or press Enter to exit."
        allow_project = True
    else:
        cards = [(DASHBOARD_NAV_TEXT, "orange")]
        prompt = "Choose d (Dashboard), or Enter to exit: "
        invalid = "! Type d, or press Enter to exit."
        allow_project = False
    _write_cards(ui, stdout, cards)
    raw = _raw(stdout)
    while True:
        answer = _ask(ui, stdin, stdout, stderr, prompt)
        if answer is None:
            return Exit(0)
        picked = answer.strip().lower()
        if picked in {"", "q", "quit"}:
            return Exit(ran.code)
        if allow_project and picked == "p":
            if ran.origin == "remote_project":
                return Goto("remote_project")
            return Goto("project", project_path)
        if picked in {"d", "dashboard"}:
            return Goto("dashboard")
        if ui.rich:
            raw.write("\n".join(ui.line(invalid)) + "\n")
        else:
            stdout.write(invalid + "\n")


def run_session(
    start: str,
    *,
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    options: Any = None,
    transport: Any = None,
    first_body: dict[str, Any] | None = None,
    project_path: Path | None = None,
) -> int:
    """Drive Dashboard and Project Menu screens until the person leaves. Restores the starting folder."""
    home_cwd = Path.cwd()
    screen = start
    current_project = Path(project_path) if project_path is not None else (home_cwd if start == "project" else None)
    current_machine: int | None = None
    current_installation: int | None = None
    reuse = first_body
    api_url = getattr(options, "api_url", None) if options is not None else None
    try:
        while True:
            if screen == "project":
                if current_project is not None:
                    os.chdir(current_project)
                from satsgate.helpcmd import project_screen

                outcome = project_screen(stdin=stdin, stdout=stdout, stderr=stderr)
            elif screen == "machines":
                os.chdir(home_cwd)
                from satsgate.machinescmd import machines_screen

                outcome = machines_screen(
                    stdin=stdin, stdout=stdout, stderr=stderr, transport=transport, api_url=api_url
                )
            elif screen == "machine" and current_machine is not None:
                os.chdir(home_cwd)
                from satsgate.machinescmd import machine_screen

                outcome = machine_screen(
                    current_machine,
                    stdin=stdin,
                    stdout=stdout,
                    stderr=stderr,
                    transport=transport,
                    api_url=api_url,
                )
            elif screen == "remote_project" and current_installation is not None:
                os.chdir(home_cwd)
                from satsgate.remote_project import remote_project_screen

                outcome = remote_project_screen(
                    current_installation,
                    stdin=stdin,
                    stdout=stdout,
                    stderr=stderr,
                    transport=transport,
                    api_url=api_url,
                )
            else:
                os.chdir(home_cwd)
                from satsgate.status import StatusOptions, dashboard_screen

                dash_options = options if options is not None else StatusOptions(account_scope=True)
                outcome = dashboard_screen(
                    dash_options,
                    stdin=stdin,
                    stdout=stdout,
                    stderr=stderr,
                    transport=transport,
                    body=reuse,
                )
                reuse = None
            if isinstance(outcome, Exit):
                _leave_interactive(stdout, stderr, home_cwd, outcome.code)
                return outcome.code
            if isinstance(outcome, Goto):
                if outcome.kind == "project" and outcome.path is not None:
                    current_project = Path(outcome.path)
                    screen = "project"
                elif outcome.kind == "machines":
                    screen = "machines"
                elif outcome.kind == "machine" and outcome.path is not None:
                    current_machine = int(str(outcome.path))
                    screen = "machine"
                elif outcome.kind == "remote_project" and outcome.path is not None:
                    current_installation = int(str(outcome.path))
                    screen = "remote_project"
                elif outcome.kind == "remote_project":
                    screen = "remote_project"
                elif outcome.kind == "project_menu" and outcome.path is not None:
                    current_installation = int(str(outcome.path))
                    screen = "remote_project"
                else:
                    screen = "dashboard"
                continue
            if isinstance(outcome, Ran):
                nav = _navigate(
                    outcome,
                    stdin=stdin,
                    stdout=stdout,
                    stderr=stderr,
                    project_path=current_project,
                )
                if isinstance(nav, Exit):
                    _leave_interactive(stdout, stderr, home_cwd, nav.code)
                    return nav.code
                if nav.kind == "remote_project":
                    screen = "remote_project"
                elif nav.kind == "project" and nav.path is not None:
                    current_project = Path(nav.path)
                    screen = "project"
                elif nav.kind == "project" and outcome.origin == "remote_project":
                    screen = "remote_project"
                else:
                    screen = "dashboard"
                continue
            return 0
    except KeyboardInterrupt:
        stdout.write("\n")
        return 0
    finally:
        try:
            os.chdir(home_cwd)
        except OSError:
            pass


def _leave_interactive(stdout: TextIO, stderr: TextIO, home_cwd: Path, code: int) -> None:
    """Print the come-back card from the folder restored at exit. Never in JSON mode."""
    del code
    try:
        os.chdir(home_cwd)
    except OSError:
        pass
    from satsgate.session_ui import emit_come_back, standing_in_project

    ui = Ui.for_streams(stdout, stderr, human=True)
    emit_come_back(ui, stdout, project_folder=standing_in_project(home_cwd))
