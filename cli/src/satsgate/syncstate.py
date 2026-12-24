"""Record the digest of the config file init, price, and live sync last wrote."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def record_digest(root: Path, path: Path, revision: int | None = None) -> None:
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return
    directory = root / ".satsgate"
    if directory.is_symlink() or path.is_symlink():
        return
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    state_path = directory / "sync-state.json"
    state: dict[str, object] = {}
    if state_path.is_file() and not state_path.is_symlink():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            loaded = {}
        if isinstance(loaded, dict):
            state = loaded
    state["digest"] = digest
    if revision is not None:
        state["revision"] = int(revision)
    elif "revision" not in state:
        state["revision"] = 0
    tmp = directory / "sync-state.json.tmp"
    try:
        tmp.write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(state_path)
    except OSError:
        return
