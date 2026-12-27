"""Global Satsgate account files, the local project map, and the per-folder project layout.

The account key lives in the user folder. A project folder never holds that key.
`projects.json` only maps names to folders on this computer; the API is the source of
truth for which projects exist.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from satsgate import files

PROJECT_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
INVALID_PROJECT = "Project names must be 1 to 32 lowercase letters, digits, or hyphens, starting with a letter or digit."
ACCOUNT_FILE_ENV = "SATSGATE_ACCOUNT_FILE"
PROJECT_KEY = "SATSGATE_PROJECT_KEY"
CORE_URL = "SATSGATE_CORE_URL"
DEFAULT_CORE = "https://api.satsgate.org"
MODE_DIRS = {
    "proxy": "mode_proxy",
    "protect": "mode_protect",
    "sdk": "mode_sdk",
    "gate": "mode_gate",
}


class AccountFileReadOnly(files.FileRefusal):
    def __init__(self) -> None:
        super().__init__(
            "account_file_read_only",
            "SATSGATE_ACCOUNT_FILE is read-only. Satsgate will not change that file.",
        )


def user_dir() -> Path:
    return Path.home() / ".satsgate"


def same_folder(left: Path, right: Path) -> bool:
    """True when both paths resolve to the same folder. A path that cannot be resolved is not a match."""
    try:
        return left.resolve() == right.resolve()
    except OSError:
        return False


def is_home(root: Path) -> bool:
    """True when `root` is the home folder. A path that cannot be resolved is not home."""
    try:
        return same_folder(root, Path.home())
    except (OSError, RuntimeError):
        return False


def user_dir_display() -> str:
    text = str(user_dir())
    sep = "\\" if os.name == "nt" else "/"
    return text if text.endswith(sep) else text + sep


def account_file_override() -> Path | None:
    raw = os.environ.get(ACCOUNT_FILE_ENV, "").strip()
    if not raw:
        return None
    return Path(raw)


def account_file_is_read_only() -> bool:
    return account_file_override() is not None


def _refuse_tree(root: Path) -> None:
    files.refuse_symlink(root)
    if not root.exists():
        return
    if not root.is_dir():
        raise files.FileRefusal("symlink_refused", f"{root.name} is not a folder")
    for path in root.rglob("*"):
        if path.is_symlink():
            raise files.FileRefusal("symlink_refused", f"{path.name} is a symlink")


def ensure_user_dir() -> bool:
    root = user_dir()
    _refuse_tree(root)
    return files.ensure_dir(root, 0o700)


def account_path() -> Path:
    override = account_file_override()
    if override is not None:
        files.refuse_symlink(override)
        return override
    _refuse_tree(user_dir())
    return user_dir() / "account.env"


def projects_path() -> Path:
    _refuse_tree(user_dir())
    return user_dir() / "projects.json"


def read_account_key() -> str | None:
    path = account_path()
    if path.is_symlink():
        raise files.FileRefusal("symlink_refused", f"{path.name} is a symlink")
    if not path.exists():
        return None
    values = files.parse_env(files.read_text(path))
    value = (values.get(files.ACCOUNT_KEY) or "").strip()
    return value or None


def read_core_url() -> str | None:
    path = account_path()
    if not path.exists() or path.is_symlink():
        return None
    values = files.parse_env(files.read_text(path))
    value = (values.get(CORE_URL) or "").strip()
    return value or None


def write_account_key(key: str, *, core_url: str | None = None) -> bool:
    if account_file_is_read_only():
        raise AccountFileReadOnly()
    ensure_user_dir()
    path = user_dir() / "account.env"
    files.refuse_symlink(path)
    lines = [f"{files.ACCOUNT_KEY}={key}"]
    url = (core_url or "").strip()
    if url and url.rstrip("/") != DEFAULT_CORE:
        lines.append(f"{CORE_URL}={url}")
    return files.atomic_write(path, "\n".join(lines) + "\n", mode=0o600)


def read_projects() -> dict[str, str]:
    path = projects_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(files.read_text(path))
    except (OSError, ValueError, files.FileRefusal):
        return {}
    if not isinstance(data, dict):
        return {}
    found: dict[str, str] = {}
    for name, folder in data.items():
        if isinstance(name, str) and isinstance(folder, str) and name and folder:
            found[name] = folder
    return found


def write_projects(mapping: dict[str, str]) -> bool:
    ensure_user_dir()
    path = user_dir() / "projects.json"
    files.refuse_symlink(path)
    payload = {name: mapping[name] for name in sorted(mapping)}
    return files.atomic_write(path, json.dumps(payload, indent=2, sort_keys=True) + "\n", mode=0o600)


def register_project(name: str, folder: Path) -> None:
    mapping = read_projects()
    mapping[name] = str(folder.resolve())
    write_projects(mapping)


def forget_project(name: str) -> None:
    mapping = read_projects()
    if name in mapping:
        mapping.pop(name)
        write_projects(mapping)


def normalize_project_name(name: str) -> str | None:
    cleaned = name.strip().lower()
    if PROJECT_NAME.fullmatch(cleaned) is None:
        return None
    return cleaned


def folder_slug(root: Path) -> str:
    raw = re.sub(r"[^a-z0-9]+", "-", root.name.lower()).strip("-")
    if raw and PROJECT_NAME.fullmatch(raw[:32].rstrip("-") or "x"):
        slug = raw[:32].rstrip("-")
        if PROJECT_NAME.fullmatch(slug):
            return slug
    return "my-project"


def project_json_path(root: Path) -> Path:
    return root / ".satsgate" / "project.json"


def project_env_path(root: Path) -> Path:
    return root / ".satsgate" / "project.env"


def is_project(root: Path) -> bool:
    path = project_json_path(root)
    return path.is_file() and not path.is_symlink()


def read_project(root: Path) -> dict[str, Any] | None:
    path = project_json_path(root)
    if not path.exists() or path.is_symlink():
        return None
    try:
        data = json.loads(files.read_text(path))
    except (OSError, ValueError, files.FileRefusal):
        return None
    return data if isinstance(data, dict) else None


def write_project(root: Path, payload: dict[str, Any]) -> bool:
    directory = root / ".satsgate"
    files.refuse_symlink(directory)
    files.ensure_dir(directory, 0o700)
    path = project_json_path(root)
    return files.atomic_write(path, json.dumps(payload, indent=2, sort_keys=True) + "\n", mode=0o600)


def read_project_key(root: Path) -> str | None:
    path = project_env_path(root)
    if path.exists() and not path.is_symlink():
        values = files.parse_env(files.read_text(path))
        value = (values.get(PROJECT_KEY) or values.get(files.API_KEY) or "").strip()
        if value:
            return value
    env = root / ".env"
    if env.exists() and not env.is_symlink():
        values = files.parse_env(files.read_text(env))
        value = (values.get(files.API_KEY) or "").strip()
        if value.startswith("sgp_"):
            return value
    return None


def write_project_key(root: Path, key: str) -> bool:
    directory = root / ".satsgate"
    files.refuse_symlink(directory)
    files.ensure_dir(directory, 0o700)
    return files.atomic_write(project_env_path(root), f"{PROJECT_KEY}={key}\n", mode=0o600)


def mode_dir(root: Path, mode: str) -> Path:
    name = MODE_DIRS.get(mode, f"mode_{mode}")
    return root / ".satsgate" / name


def ensure_mode_dir(root: Path, mode: str) -> Path:
    directory = mode_dir(root, mode)
    files.refuse_symlink(root / ".satsgate")
    files.ensure_dir(root / ".satsgate", 0o700)
    files.refuse_symlink(directory)
    files.ensure_dir(directory, 0o700)
    return directory


def legacy_account_path(root: Path) -> Path:
    return root / ".satsgate" / "account.env"


def folder_legacy_key(root: Path) -> str | None:
    path = legacy_account_path(root)
    if path.exists() and not path.is_symlink():
        values = files.parse_env(files.read_text(path))
        value = (values.get(files.ACCOUNT_KEY) or "").strip()
        if value.startswith("sg_"):
            return value
    env = root / ".env"
    if env.exists() and not env.is_symlink():
        values = files.parse_env(files.read_text(env))
        for key_name in (files.ACCOUNT_KEY, files.API_KEY):
            value = (values.get(key_name) or "").strip()
            if value.startswith("sg_"):
                return value
    return None


def is_legacy_folder(root: Path) -> bool:
    if is_project(root):
        return False
    # The home folder holds the global account in `.satsgate/`. That is not an old-format project.
    try:
        if root.resolve() == Path.home().resolve():
            return False
    except OSError:
        return False
    return folder_legacy_key(root) is not None


def key_preview(value: str) -> str:
    if value.startswith("sgp_"):
        prefix = "sgp_"
    elif value.startswith("sgr_"):
        prefix = "sgr_"
    elif value.startswith("sgm_"):
        prefix = "sgm_"
    elif value.startswith("sg_"):
        prefix = "sg_"
    else:
        prefix = ""
    tail = value[-4:] if len(value) >= 4 else value
    return f"{prefix}…{tail}"


def mode_label(mode: str, kind: str = "api") -> str:
    word = "MCP" if kind == "mcp" else "API"
    if mode == "gate":
        return "gate (API)"
    return f"{mode} ({word})"


def project_header(root: Path, account_key: str | None = None) -> str | None:
    info = read_project(root)
    if not info:
        return None
    name = str(info.get("name") or root.name)
    modes = info.get("modes") if isinstance(info.get("modes"), list) else []
    mode = str(modes[0]) if modes else "proxy"
    kind = "api"
    recorded = None
    try:
        from satsgate import modes as modes_mod

        recorded = modes_mod.read_mode(root)
    except Exception:
        recorded = None
    if recorded:
        mode = str(recorded.get("mode") or mode)
        kind = str(recorded.get("kind") or "api")
    if not account_key:
        try:
            from satsgate.machine_store import read_session_key

            account_key = read_session_key()
        except Exception:
            account_key = None
    preview = key_preview(account_key) if account_key else "sg_…"
    label = "this machine" if account_key and str(account_key).startswith("sgm_") else "account"
    return f"Project {name} · {label} {preview} · Mode {mode_label(mode, kind)}"
