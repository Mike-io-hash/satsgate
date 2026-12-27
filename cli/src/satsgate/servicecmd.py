"""`satsgate service-url`: change the saved service address."""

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
class ServiceUrlOptions:
    url: str | None = None
    json_mode: bool = False
    api_url: str | None = None
    cwd: Path | None = None
    project: str | None = None
    machine: str | None = None


def run_service_url(
    options: ServiceUrlOptions,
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
    from satsgate.remote_project import change_service_url, load_target_installation

    try:
        info = load_target_installation(options.project, options.machine, api_url=options.api_url, transport=transport)
    except Exception as exc:
        message = str(getattr(exc, "message", exc))
        if options.json_mode:
            stdout.write(json.dumps(finish({"ok": False, "exit_code": 3, "status": "error", "error": {"code": "service_url", "message": message}})) + "\n")
            return 3
        console.show_error(message)
        return 3
    config = info.get("config") if isinstance(info.get("config"), dict) else {}
    current = str((config or {}).get("service_url") or "")
    machine = str(info.get("machine_name") or "this machine")
    typed = options.url
    if typed is None:
        prompt = f"Service address on {machine} [{current}]: " if current else f"Service address on {machine}: "
        typed = console.ask(prompt).strip() or current
    if not typed:
        return 0
    try:
        saved = change_service_url(info, typed, transport=transport)
    except Exception as exc:
        message = str(getattr(exc, "message", exc))
        if options.json_mode:
            stdout.write(json.dumps(finish({"ok": False, "exit_code": 1, "status": "error", "error": {"code": "service_url", "message": message}})) + "\n")
            return 1
        console.show_error(message)
        return 1
    if options.json_mode:
        stdout.write(json.dumps(saved) + "\n")
        return 0
    from satsgate.remote_project import print_saved_notice

    print_saved_notice(console, info)
    return 0
