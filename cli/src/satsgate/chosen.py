"""The project and installation chosen for this command or Project Menu."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class Chosen:
    project: str | None = None
    machine: str | None = None
    installation_id: int | None = None
    folder: Path | None = None
    remote: bool = False
    info: dict[str, Any] | None = None


_CURRENT: ContextVar[Chosen | None] = ContextVar("satsgate_chosen", default=None)


def current() -> Chosen | None:
    return _CURRENT.get()


def set_chosen(chosen: Chosen | None) -> None:
    _CURRENT.set(chosen)


def clear() -> None:
    _CURRENT.set(None)


def update_project(name: str) -> None:
    chosen = current()
    if chosen is None:
        return
    chosen.project = name
    if isinstance(chosen.info, dict):
        chosen.info["project"] = name


def folder_or_cwd(cwd: Path | None = None) -> Path:
    chosen = current()
    if chosen and chosen.folder is not None:
        return chosen.folder
    return Path(cwd) if cwd is not None else Path.cwd()


def away_from_folder(cwd: Path | None = None) -> bool:
    chosen = current()
    here = Path(cwd) if cwd is not None else Path.cwd()
    if chosen is None:
        return False
    if chosen.remote or chosen.folder is None:
        return True
    try:
        return chosen.folder.resolve() != here.resolve()
    except OSError:
        return True
