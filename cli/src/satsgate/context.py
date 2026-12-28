"""Resolve the folder, the account key, and the project key for one CLI run."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from satsgate import account_store, files, invocation


class ContextError(Exception):
    def __init__(self, exit_code: int, code: str, message: str, fix: str, extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.code = code
        self.message = message
        self.fix = fix
        self.extra = extra or {}


def resolve_root(cwd: Path | None, project: str | None) -> Path:
    root = Path(cwd) if cwd is not None else Path.cwd()
    if not project:
        return root
    name = account_store.normalize_project_name(project)
    prefix = invocation.cli()
    if name is None:
        raise ContextError(
            2,
            "invalid_project",
            account_store.INVALID_PROJECT,
            f"{prefix} project list",
        )
    mapping = account_store.read_projects()
    folder = mapping.get(name)
    if folder:
        path = Path(folder)
        if path.is_dir():
            return path
        raise ContextError(
            3,
            "project_folder_unknown",
            f"Project '{name}' has no folder recorded on this computer.",
            "On the machine where it will run, open its folder and run:\n  cd your-project-folder\n  " + f"{prefix} init --project {name}",
        )
    raise ContextError(
        2,
        "project_not_found",
        f"Project '{name}' was not found in your account.",
        f"{prefix} project list",
    )


def require_account_key() -> str:
    from satsgate import machine_store

    try:
        key = machine_store.read_session_key()
    except files.FileRefusal as exc:
        raise ContextError(3, exc.code, str(exc), f"{invocation.cli()} init") from exc
    if key and key.startswith(("sg_", "sgm_")):
        return key
    raise ContextError(
        3,
        "account_key_needed",
        "This command needs your Satsgate account key or a linked machine, and neither is on this computer.",
        "Link this machine, or run it where ~/.satsgate is saved.",
    )


def optional_account_key() -> str | None:
    from satsgate import machine_store

    try:
        key = machine_store.read_session_key()
    except files.FileRefusal:
        return None
    if key and key.startswith(("sg_", "sgm_")):
        return key
    return None


def project_key(root: Path) -> str | None:
    return account_store.read_project_key(root)


def not_a_project() -> ContextError:
    prefix = invocation.cli()
    return ContextError(
        2,
        "not_a_project",
        f"! This folder is not a Satsgate project. To set one up here: {prefix} init",
        f"{prefix} init",
    )
