"""`satsgate rename`: rename the chosen project."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from satsgate import invocation
from satsgate.envelope import finish
from satsgate.init import _Console, _tty
from satsgate.ui import Ui


@dataclass
class RenameOptions:
    name: str | None = None
    json_mode: bool = False
    api_url: str | None = None
    cwd: Path | None = None
    project: str | None = None
    machine: str | None = None


def run_rename(
    options: RenameOptions,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    transport: Any = None,
) -> int:
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    stdout, stderr = invocation.wrap(stdout), invocation.wrap(stderr)
    human = _tty(stdout) and _tty(stdin) and not options.json_mode
    console = _Console(stdin, stdout, stderr, human=human, ui=Ui.for_streams(stdout, stderr, human=human))
    from satsgate.remote_project import load_target_installation, rename_project

    try:
        info = load_target_installation(options.project, options.machine, api_url=options.api_url, transport=transport)
    except Exception as exc:
        message = str(getattr(exc, "message", exc))
        if options.json_mode:
            stdout.write(json.dumps(finish({"ok": False, "exit_code": 3, "status": "error", "error": {"code": "rename", "message": message}})) + "\n")
            return 3
        console.show_error(message)
        return 3
    typed = options.name
    if not typed:
        typed = console.ask(f"Project name [{info.get('project')}]: ").strip()
    if not typed:
        return 0
    try:
        saved = rename_project(info, typed, transport=transport)
    except Exception as exc:
        message = str(getattr(exc, "message", exc))
        if options.json_mode:
            stdout.write(json.dumps(finish({"ok": False, "exit_code": 1, "status": "error", "error": {"code": "rename", "message": message}})) + "\n")
            return 1
        console.show_error(message)
        return 1
    if options.json_mode:
        stdout.write(json.dumps(saved) + "\n")
        return 0
    from satsgate.remote_project import print_saved_notice

    print_saved_notice(console, info)
    return 0
