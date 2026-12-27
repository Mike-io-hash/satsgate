"""Shared project rows for the account panel, `satsgate account`, and `satsgate project`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from satsgate import account_store, modes


def build_rows(
    items: list[Any],
    mapping: dict[str, str] | None = None,
    *,
    current: Path | None = None,
) -> list[dict[str, Any]]:
    """Rows from the core project list, the local folder map, and the mode recorded in each folder."""
    mapping = mapping if mapping is not None else account_store.read_projects()
    rows: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        folder = mapping.get(name)
        recorded = None
        if folder and Path(folder).is_dir():
            recorded = modes.read_mode(Path(folder))
        mode = (recorded or {}).get("mode") or ("" if not (folder and Path(folder).is_dir()) else "proxy")
        kind = (recorded or {}).get("kind") or ("" if not mode else "api")
        usage = item.get("usage") if isinstance(item.get("usage"), dict) else {}
        live = int(item.get("live_sites_count") or 0) > 0
        path = mapping.get(name)
        this_folder = False
        if current is not None and path:
            this_folder = account_store.same_folder(Path(path), current)
        elif current is not None and account_store.is_project(current):
            info = account_store.read_project(current) or {}
            this_folder = str(info.get("name") or "") == name
        rows.append(
            {
                "name": name,
                "modes": [mode],
                "live": live,
                "path": path,
                "usage": {
                    "free_unlocks": int(usage.get("free_unlocks") or 0),
                    "paid_unlocks": int(usage.get("paid_unlocks") or 0),
                },
                "kind": kind,
                "this_folder": this_folder,
                "item": item,
            }
        )
    return rows


def status_label(item: dict[str, Any]) -> str:
    """Human status. `live` / `not live` is only for a hosted gate. No network call."""
    mode = str((item.get("modes") or ["proxy"])[0])
    if mode == "gate":
        return "live" if item.get("live") else "not live"
    if mode == "proxy":
        running = item.get("proxy_running")
        if running is True:
            return "proxy running"
        if running is False:
            return "proxy stopped"
        return "configured"
    return "configured"


def format_rows(index: int, item: dict[str, Any]) -> list[str]:
    """Summary on line 1, folder path on an indented second line when one is recorded."""
    modes = item.get("modes") if isinstance(item.get("modes"), list) else []
    mode = str(modes[0]) if modes else ""
    kind = str(item.get("kind") or "")
    usage = item.get("usage") or {}
    mark = " (this folder)" if item.get("this_folder") else ""
    machine = str(item.get("machine_name") or item.get("on_machine") or "")
    title = f"{item.get('name')}{mark}"
    if machine:
        title = f"{title} · {machine}"
    free = int(usage.get("free_unlocks") or 0)
    paid = int(usage.get("paid_unlocks") or 0)
    if item.get("not_installed") or not mode:
        summary = f"  {index}) {title} · not installed yet" if item.get("not_installed") else f"  {index}) {title} · config not saved yet"
    else:
        label = account_store.mode_label(mode, kind or "api")
        summary = f"  {index}) {title} · {label} · {status_label(item)}"
    usage_text = f"{free} free, {paid} paid this month"
    # An 80-column card has 76 characters inside the border. Keep the usage phrase on one line.
    combined = f"{summary} · {usage_text}"
    rows = [combined] if len(combined) <= 76 else [summary, f"     {usage_text}"]
    path = item.get("path") or ""
    if item.get("on_machine") and (item.get("remote") or not path):
        rows.append(f"     on {item.get('on_machine')}")
    elif path:
        rows.append(f"     {path}")
    return rows


def format_row(index: int, item: dict[str, Any]) -> str:
    """The summary line. The folder path, when present, is the next line from `format_rows`."""
    return format_rows(index, item)[0]


def json_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The JSON shape appended to `satsgate account --json`."""
    return [
        {
            "name": row.get("name"),
            "modes": list(row.get("modes") or ["proxy"]),
            "live": bool(row.get("live")),
            "usage": dict(row.get("usage") or {}),
            "path": row.get("path"),
            "kind": row.get("kind") or "api",
        }
        for row in rows
    ]
