"""`satsgate redetect`: detect routes or tools again on this machine."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from satsgate.init import InitOptions, run_init


@dataclass
class RedetectOptions:
    json_mode: bool = False
    api_url: str | None = None
    cwd: Path | None = None


def run_redetect(
    options: RedetectOptions,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    transport: Any = None,
) -> int:
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    init_options = InitOptions(
        json_mode=options.json_mode,
        api_url=options.api_url,
        redetect=True,
        cwd=options.cwd,
    )
    return run_init(init_options, transport=transport, stdin=stdin, stdout=stdout, stderr=stderr)


def request_remote_redetect(
    info: dict[str, Any],
    *,
    transport: Any = None,
) -> tuple[str, str]:
    """Ask another machine to redetect. Returns (kind, message) where kind is online or offline."""
    from satsgate import machines

    status, body = machines.keyed(
        info["api_url"],
        "POST",
        f"/v1/installations/{int(info['installation_id'])}/redetect",
        key=info["key"],
        transport=transport,
    )
    machine = str(info.get("machine_name") or "machine")
    if status >= 400:
        raise RuntimeError(machines.error_detail(body, "Could not request detection."))
    mode = str(info.get("mode") or "proxy")
    if machines.machine_is_online(info.get("last_seen_at")):
        noun = "Satsgate proxy" if mode == "proxy" else "service"
        return (
            "online",
            f"Detection requested on {machine}. The result appears here when the {noun} reports it.",
        )
    if mode == "proxy":
        return (
            "offline",
            f"Detection request saved in Satsgate for {info.get('project') or 'this project'} on {machine}. It will run when the Satsgate proxy starts on {machine}.",
        )
    return (
        "offline",
        f"Detection request saved in Satsgate for {info.get('project') or 'this project'} on {machine}. It will run when that service starts.",
    )
