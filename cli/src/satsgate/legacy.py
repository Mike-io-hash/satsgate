"""Clean cut for folders that still keep one account in the project folder."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from satsgate import account_store, files, invocation
from satsgate.init import _Console, key_preview


LEGACY_MESSAGE = (
    "This folder uses the old Satsgate format (one account per folder). "
    "Satsgate now uses one account for all your projects."
)


def options_for_agent(root: Path) -> list[str]:
    prefix = invocation.cli()
    global_key = None
    try:
        global_key = account_store.read_account_key()
    except files.FileRefusal:
        global_key = None
    choices: list[str] = []
    if not global_key and not account_store.account_file_is_read_only():
        choices.append(f"{prefix} init --adopt-folder-account --json")
    if global_key:
        choices.append(f"{prefix} init --use-global-account --json")
    return choices


def json_body() -> dict[str, Any]:
    from satsgate.envelope import finish

    prefix = invocation.cli()
    body = {
        "schema_version": 1,
        "ok": False,
        "status": "legacy_folder_format",
        "exit_code": 3,
        "error": {
            "code": "legacy_folder_format",
            "message": LEGACY_MESSAGE,
            "fix": options_for_agent(Path.cwd())[0] if options_for_agent(Path.cwd()) else f"{prefix} init",
        },
        "options": options_for_agent(Path.cwd()),
    }
    return finish(body)


def archive_legacy(root: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    source = root / ".satsgate"
    dest = source / f"legacy-{stamp}"
    files.refuse_symlink(source)
    dest.mkdir(parents=True, exist_ok=True)
    if not source.is_dir():
        return dest
    for child in list(source.iterdir()):
        if child.name.startswith("legacy-"):
            continue
        if child.name in {"project.json", "project.env"} or child.name.startswith("mode_"):
            continue
        target = dest / child.name
        if target.exists():
            continue
        shutil.move(str(child), str(target))
    return dest


def prompt_choice(console: _Console, root: Path) -> str | None:
    folder_key = account_store.folder_legacy_key(root) or ""
    folder_preview = key_preview(folder_key) if folder_key else "sg_…"
    global_key = None
    try:
        global_key = account_store.read_account_key()
    except files.FileRefusal:
        global_key = None
    can_adopt = not global_key and not account_store.account_file_is_read_only()
    can_use_global = bool(global_key)
    console.say(f"! {LEGACY_MESSAGE}")
    mapping: dict[str, str] = {}
    number = 1
    if can_adopt:
        console.say(f"  {number}) Make this folder's account ({folder_preview}) your Satsgate account")
        mapping[str(number)] = "adopt"
        number += 1
    if can_use_global:
        preview = key_preview(global_key or "")
        console.say(f"  {number}) Start this project under your Satsgate account ({preview})")
        mapping[str(number)] = "global"
        number += 1
    console.say(f"  {number}) Stop")
    mapping[str(number)] = "stop"
    try:
        answer = console.ask("Choice: ").strip()
    except KeyboardInterrupt:
        console.say("Stopped. Nothing was changed.")
        return None
    picked = mapping.get(answer)
    if picked in {None, "stop"}:
        console.say("Stopped. Nothing was changed.")
        return None
    return picked


def emit_json(stdout: TextIO) -> int:
    stdout.write(json.dumps(json_body()) + "\n")
    return 3
