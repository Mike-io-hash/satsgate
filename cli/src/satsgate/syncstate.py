"""Record the digest of the config file init, price, and live sync last wrote."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from satsgate.publicurl import http_base

_UNSET = object()


def read_state(root: Path) -> dict[str, Any]:
    path = root / ".satsgate" / "sync-state.json"
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def record_digest(
    root: Path,
    path: Path,
    revision: int | None = None,
    *,
    sync_warning: Any = _UNSET,
    pending_usdc_mode: Any = _UNSET,
    pending_upload: Any = _UNSET,
) -> None:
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
    if sync_warning is not _UNSET:
        state["sync_warning"] = sync_warning
    if pending_usdc_mode is not _UNSET:
        if pending_usdc_mode is None:
            state.pop("pending_usdc_mode", None)
        else:
            state["pending_usdc_mode"] = pending_usdc_mode
    if pending_upload is not _UNSET:
        if pending_upload:
            state["pending_upload"] = True
        else:
            state.pop("pending_upload", None)
    tmp = directory / "sync-state.json.tmp"
    try:
        tmp.write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(state_path)
    except OSError:
        return


def _yaml_has_live_usdc(yaml_data: dict[str, Any] | None) -> bool:
    if not isinstance(yaml_data, dict):
        return False
    server = yaml_data.get("server") if isinstance(yaml_data.get("server"), dict) else {}
    if http_base(str(server.get("public_base") or "")):
        return True
    for route in yaml_data.get("routes") or []:
        if isinstance(route, dict) and route.get("x402"):
            return True
    return False


def pending_usdc_mode(root: Path, *, yaml_data: dict[str, Any] | None = None) -> str | None:
    if yaml_data is None:
        yaml_path = root / "satsgate-proxy.yaml"
        if yaml_path.is_file() and not yaml_path.is_symlink():
            try:
                import yaml

                loaded = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, yaml.YAMLError):
                loaded = None
            yaml_data = loaded if isinstance(loaded, dict) else None
    if _yaml_has_live_usdc(yaml_data):
        return None
    state = read_state(root)
    if state.get("sync_warning") != "usdc_needs_public_url":
        return None
    stored = str(state.get("pending_usdc_mode") or "")
    if stored in {"live", "on"}:
        return "live"
    if stored == "test":
        return "test"
    return "unknown"


def is_usdc_pending(root: Path, *, yaml_data: dict[str, Any] | None = None) -> bool:
    return pending_usdc_mode(root, yaml_data=yaml_data) is not None


def pending_upload(root: Path) -> bool:
    return read_state(root).get("pending_upload") is True
