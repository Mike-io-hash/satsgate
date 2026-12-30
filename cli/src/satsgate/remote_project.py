"""Complete Project Menu for an installation, including one that lives on another machine."""

from __future__ import annotations

import json
from typing import Any, TextIO

from satsgate import account_store, catalog as price_table, chosen, machine_store, machines
from satsgate.context import require_account_key
from satsgate.coreapi import ApiError
from satsgate.coreurl import resolve_core_url
from satsgate.helpcmd import _project_menu_plain, _project_menu_rows, rich_project_menu
from satsgate.init import _Console
from satsgate.startcard import start_card_text
from satsgate.ui import Ui

ONLINE_SECONDS = 120


def _config_mode(config: dict[str, Any] | None) -> tuple[str, str]:
    if not isinstance(config, dict):
        return "", ""
    return str(config.get("mode") or ""), str(config.get("kind") or "")


def installation_is_polling(last_seen_at: Any, *, now: int | None = None) -> bool:
    return machines.machine_is_online(last_seen_at, now=now)


def refresh_polling(info: dict[str, Any], *, transport: Any = None) -> dict[str, Any]:
    """Reload last_seen_at so a running proxy is not treated as stopped from a stale menu snapshot."""
    try:
        fresh = load_remote(int(info["installation_id"]), api_url=str(info["api_url"]), transport=transport)
    except Exception:
        return info
    info["last_seen_at"] = fresh.get("last_seen_at")
    info["last_applied_revision"] = fresh.get("last_applied_revision")
    info["last_sync_warning"] = fresh.get("last_sync_warning", info.get("last_sync_warning"))
    info["project_folder"] = fresh.get("project_folder", info.get("project_folder"))
    info["invocation_style"] = fresh.get("invocation_style", info.get("invocation_style"))
    info["python_command"] = fresh.get("python_command", info.get("python_command"))
    info["uses_docker"] = fresh.get("uses_docker", info.get("uses_docker"))
    return info


def load_remote(installation_id: int, *, api_url: str, transport: Any = None) -> dict[str, Any]:
    key = require_account_key()
    status, config_body = machines.keyed(
        api_url, "GET", f"/v1/installations/{int(installation_id)}/config", key=key, transport=transport
    )
    if status >= 400:
        raise ApiError(status, machines.error_code(config_body), machines.error_detail(config_body, "Could not read stored config."), config_body)
    listed_status, listed = machines.keyed(api_url, "GET", "/v1/installations", key=key, transport=transport)
    installation = None
    if listed_status < 400:
        for item in listed.get("installations") or []:
            if isinstance(item, dict) and int(item.get("id") or 0) == int(installation_id):
                installation = item
                break
    changes_status, changes_body = machines.keyed(
        api_url, "GET", f"/v1/installations/{int(installation_id)}/changes", key=key, transport=transport
    )
    changes = changes_body.get("changes") if changes_status < 400 and isinstance(changes_body.get("changes"), list) else []
    machine_name = str((installation or {}).get("machine_name") or "machine")
    machine_id = (installation or {}).get("machine_id")
    last_seen = (installation or {}).get("last_seen_at")
    last_applied = (installation or {}).get("last_applied_revision")
    uses_docker = (installation or {}).get("uses_docker")
    invocation_style = None
    python_command = None
    versions = None
    machine_listed = False
    if machine_id is not None:
        machine_status, machine_body = machines.keyed(
            api_url, "GET", f"/v1/machines/{int(machine_id)}", key=key, transport=transport
        )
        if machine_status < 400:
            machine_listed = True
            machine_name = str(machine_body.get("name") or machine_name)
            invocation_style = machine_body.get("invocation_style")
            python_command = machine_body.get("python_command")
            versions = machine_body.get("versions")
            for item in machine_body.get("installations") or []:
                if isinstance(item, dict) and int(item.get("id") or 0) == int(installation_id):
                    last_applied = item.get("last_applied_revision", last_applied)
                    if item.get("last_seen_at") is not None:
                        last_seen = item.get("last_seen_at")
                    break
    config = config_body.get("config") if isinstance(config_body.get("config"), dict) else None
    mode, kind = _config_mode(config)
    if not mode:
        mode = str((installation or {}).get("mode") or "")
    if not kind:
        kind = str((installation or {}).get("kind") or "")
    local = machine_store.read_machine()
    this_id = int(local["id"]) if local and local.get("id") is not None else None
    this_machine = this_id is not None and machine_id is not None and int(machine_id) == this_id
    folder = None
    project = str((installation or {}).get("project") or "project")
    mapping = account_store.read_projects()
    recorded = mapping.get(project)
    if recorded:
        from pathlib import Path

        path = Path(recorded)
        if path.is_dir() and this_machine:
            folder = path
    return {
        "installation_id": int(installation_id),
        "project": project,
        "machine_id": machine_id,
        "machine_name": machine_name,
        "last_seen_at": last_seen,
        "last_applied_revision": last_applied,
        "last_sync_warning": (installation or {}).get("last_sync_warning"),
        "project_folder": (installation or {}).get("project_folder"),
        "machine_listed": machine_listed,
        "config": config,
        "revision": config_body.get("revision"),
        "mode": mode or "proxy",
        "kind": kind or "api",
        "mode_saved": bool(mode),
        "kind_saved": bool(kind),
        "changes": changes,
        "key": key,
        "api_url": api_url,
        "this_machine": this_machine,
        "uses_docker": uses_docker if uses_docker is not None else config_body.get("uses_docker"),
        "invocation_style": invocation_style,
        "python_command": python_command,
        "versions": versions,
        "folder": folder,
        "overwrote_newer": False,
    }


def find_installations(project: str, machine: str | None, *, api_url: str, key: str, transport: Any = None) -> list[dict[str, Any]]:
    status, body = machines.keyed(api_url, "GET", "/v1/installations", key=key, transport=transport)
    if status >= 400:
        return []
    matches = []
    for item in body.get("installations") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("project") or "") != project:
            continue
        if machine and str(item.get("machine_name") or "").lower() != machine.lower():
            continue
        matches.append(item)
    return matches


def load_target_installation(
    project: str | None,
    machine: str | None,
    *,
    api_url: str | None = None,
    transport: Any = None,
) -> dict[str, Any]:
    url = resolve_core_url(api_url)
    current = chosen.current()
    if current and current.installation_id and not project:
        return load_remote(int(current.installation_id), api_url=url, transport=transport)
    key = require_account_key()
    name = project or (current.project if current else None)
    if not name:
        from pathlib import Path

        recorded = account_store.read_project(Path.cwd()) or {}
        name = str(recorded.get("name") or "")
    if not name:
        raise ApiError(2, "project_needed", "Pass --project, or open the project in the Dashboard.", {})
    matches = find_installations(name, machine or (current.machine if current else None), api_url=url, key=key, transport=transport)
    if not matches:
        raise ApiError(2, "project_not_found", f"Project '{name}' was not found in your account.", {})
    if len(matches) > 1 and not machine:
        names = [str(item.get("machine_name") or "") for item in matches]
        raise ApiError(
            2,
            "machine_needed",
            "That project is installed on more than one machine: " + ", ".join(names) + ". Repeat the command with --machine.",
            {"machines": names},
        )
    return load_remote(int(matches[0]["id"]), api_url=url, transport=transport)


def format_stored_config(config: dict[str, Any] | None) -> list[str]:
    """Ordered human lines. Never a Python dict repr."""
    if not isinstance(config, dict) or not config:
        return ["Nothing is stored yet."]
    mode = str(config.get("mode") or "proxy")
    kind = str(config.get("kind") or "api")
    service = config.get("service_url") or "none"
    default = config.get("default_price_sats")
    default_text = "none" if default is None else f"{default} sats"
    lines = [
        f"Mode: {account_store.mode_label(mode, kind)}",
        f"Service URL: {service}",
        f"Default price: {default_text}",
        "Routes:",
    ]
    routes = config.get("routes") if isinstance(config.get("routes"), list) else []
    if not routes:
        lines.append("  none")
    for item in routes:
        if not isinstance(item, dict):
            continue
        path = item.get("path") or ""
        price = item.get("price_sats")
        price_text = "free" if price in {0, "free"} else f"{price} sats"
        lines.append(f"  {path} · {price_text}")
    return lines


def _base_config(info: dict[str, Any]) -> dict[str, Any]:
    stored = info.get("config") if isinstance(info.get("config"), dict) else None
    if stored:
        config = dict(stored)
        routes = [dict(item) if isinstance(item, dict) else item for item in (config.get("routes") or [])]
        config["routes"] = routes
        return config
    return {
        "schema": 1,
        "mode": info["mode"],
        "kind": info["kind"],
        "service_url": None,
        "usdc": "off",
        "routes": [],
        "default_price_sats": None,
        "detection": "ok",
    }


def _save_config(info: dict[str, Any], config: dict[str, Any], summary: str, *, transport: Any = None) -> dict[str, Any]:
    from satsgate.publicurl import old_core_public_url, omit_empty_public_url, strip_public_url

    info["old_core_public_url"] = False
    payload = omit_empty_public_url(config)
    status, body = machines.keyed(
        info["api_url"],
        "PUT",
        f"/v1/installations/{int(info['installation_id'])}/config",
        key=info["key"],
        transport=transport,
        json_body={"config": payload, "base_revision": info.get("revision"), "summary": summary},
    )
    if old_core_public_url(status, body) and payload.get("public_url"):
        info["old_core_public_url"] = True
        status, body = machines.keyed(
            info["api_url"],
            "PUT",
            f"/v1/installations/{int(info['installation_id'])}/config",
            key=info["key"],
            transport=transport,
            json_body={
                "config": strip_public_url(payload),
                "base_revision": info.get("revision"),
                "summary": summary,
            },
        )
    if status >= 400:
        raise ApiError(status, machines.error_code(body), machines.error_detail(body, "Could not save that change."), body)
    info["overwrote_newer"] = bool(body.get("overwrote_newer"))
    return body


def change_result(info: dict[str, Any], *, status: str = "saved") -> dict[str, Any]:
    polling = installation_is_polling(info.get("last_seen_at"))
    pending = _remote_usdc_pending(info)
    next_steps: list[str] = []
    if pending:
        from satsgate.usdcnotice import next_step_command

        next_steps = [next_step_command(remote=True, project=str(info.get("project") or ""))]
    config = info.get("config") if isinstance(info.get("config"), dict) else {}
    return {
        "schema_version": 1,
        "ok": True,
        "exit_code": 0,
        "status": status,
        "project": info.get("project"),
        "machine": info.get("machine_name"),
        "installation_id": info.get("installation_id"),
        "config": info.get("config"),
        "applied_on_machine": polling,
        "overwrote_newer": bool(info.get("overwrote_newer")),
        "next_steps": next_steps,
        "public_url": (config or {}).get("public_url"),
        "usdc_pending_public_url": pending,
    }


def apply_remote_price(
    info: dict[str, Any],
    target: str,
    price: str,
    *,
    transport: Any = None,
) -> dict[str, Any]:
    config = _base_config(info)
    routes = list(config.get("routes") or [])
    sats = 0 if price.lower() == "free" else int(price)
    replaced = False
    for item in routes:
        if isinstance(item, dict) and item.get("path") == target:
            item["price_sats"] = sats
            replaced = True
    if not replaced:
        routes.append({"path": target, "price_sats": sats})
    config["routes"] = routes
    saved = _save_config(info, config, f"{sats} sats on {target}", transport=transport)
    info["config"] = config
    info["revision"] = saved.get("revision", info.get("revision"))
    return change_result(info)


def change_service_url(info: dict[str, Any], url: str, *, transport: Any = None) -> dict[str, Any]:
    config = _base_config(info)
    config["service_url"] = url or None
    saved = _save_config(info, config, f"service_url {url}", transport=transport)
    info["config"] = config
    info["revision"] = saved.get("revision", info.get("revision"))
    if info.get("folder") is not None:
        _write_local_service_url(info["folder"], url)
    return change_result(info)


def _write_local_service_url(folder: Any, url: str) -> None:
    from pathlib import Path

    import yaml

    from satsgate import files

    path = Path(folder) / "satsgate-proxy.yaml"
    if not path.is_file() or path.is_symlink():
        return
    try:
        data = yaml.safe_load(files.read_text(path))
    except Exception:
        return
    if not isinstance(data, dict):
        return
    upstream = data.get("upstream") if isinstance(data.get("upstream"), dict) else {}
    upstream["base_url"] = url
    data["upstream"] = upstream
    files.atomic_write(path, yaml.safe_dump(data, sort_keys=False), mode=0o644)


def rename_project(info: dict[str, Any], name: str, *, transport: Any = None) -> dict[str, Any]:
    status, body = machines.keyed(
        info["api_url"],
        "PATCH",
        f"/v1/projects/{info['project']}",
        key=info["key"],
        transport=transport,
        json_body={"name": name},
    )
    if status >= 400:
        raise ApiError(status, machines.error_code(body), machines.error_detail(body, "Could not rename that project."), body)
    mapping = account_store.read_projects()
    if info["project"] in mapping:
        folder = mapping.pop(info["project"])
        mapping[name] = folder
        account_store.write_projects(mapping)
        from pathlib import Path

        recorded = account_store.read_project(Path(folder)) or {}
        recorded["name"] = name
        account_store.write_project(Path(folder), recorded)
    info["project"] = name
    chosen.update_project(name)
    return change_result(info)


def _remote_usdc_pending(info: dict[str, Any]) -> bool:
    from satsgate.usdcnotice import proxy_supports_public_url

    if str(info.get("mode") or "proxy") != "proxy":
        return False
    config = info.get("config") if isinstance(info.get("config"), dict) else {}
    usdc = str((config or {}).get("usdc") or "off")
    if usdc not in {"on", "live", "test"}:
        return False
    if (config or {}).get("public_url"):
        return False
    if info.get("last_sync_warning") == "usdc_needs_public_url":
        return True
    return proxy_supports_public_url(info) is True


def _usdc_public_url_note(info: dict[str, Any]) -> str | None:
    return None


def stopped_status_lines(info: dict[str, Any]) -> list[str]:
    machine = str(info.get("machine_name") or "the machine")
    lines: list[str] = []
    revision = info.get("revision")
    applied = info.get("last_applied_revision")
    try:
        waiting = revision is not None and applied is not None and int(revision) > int(applied)
    except (TypeError, ValueError):
        waiting = False
    if waiting:
        lines.append(f"Saved changes are waiting to apply when the Satsgate proxy starts on {machine}.")
        lines.append("")
    lines.extend(start_card_text(info) or [])
    return lines


def saved_notice_lines(info: dict[str, Any]) -> list[str]:
    info.pop("_saved_extra", None)
    project = str(info.get("project") or "this project")
    machine = str(info.get("machine_name") or "the machine")
    mode = str(info.get("mode") or "proxy")
    polling = installation_is_polling(info.get("last_seen_at"))
    if polling:
        if mode == "proxy":
            return _remote_proxy_saved_lines(info, machine)
        return [f"Saved in Satsgate. This change applies automatically while {project} is running on {machine}."]
    if mode == "proxy":
        lines = [
            f"Saved in Satsgate. This change will apply automatically when the Satsgate proxy starts on {machine}.",
            "",
        ]
    else:
        lines = [
            f"Saved in Satsgate. This change stays queued until {project} starts on {machine}.",
            "",
        ]
    start = start_card_text(info) or []
    lines.extend(start)
    if _remote_usdc_pending(info):
        from satsgate.usdcnotice import pending_hint

        config = info.get("config") if isinstance(info.get("config"), dict) else {}
        info["_saved_extra"] = [
            pending_hint(
                test_mode=str((config or {}).get("usdc") or "") == "test",
                remote=True,
                project=str(info.get("project") or ""),
            )
        ]
    return lines


def _remote_proxy_saved_lines(info: dict[str, Any], machine: str) -> list[str]:
    from satsgate.usdcnotice import pending_hint, proxy_supports_public_url, update_cmd_for_machine

    config = info.get("config") if isinstance(info.get("config"), dict) else {}
    pending = _remote_usdc_pending(info)
    url_changed = bool(info.get("_public_url_changed"))
    extra: list[str] = []
    if info.get("old_core_public_url") and url_changed:
        extra.append(
            f"This Satsgate server does not support syncing a public URL remotely yet. Prices were saved; set server.public_base in satsgate-proxy.yaml on {machine}."
        )
        return extra[:1]
    support = proxy_supports_public_url(info)
    url_changed = bool(info.get("_public_url_changed"))
    if url_changed and support is not True:
        versions = info.get("versions") if isinstance(info.get("versions"), dict) else {}
        ver = versions.get("satsgate-proxy") if isinstance(versions, dict) else None
        cmd = update_cmd_for_machine(info)
        if support is False and ver:
            extra.append(
                f"Saved in Satsgate. {machine} is running satsgate-proxy {ver}, which does not sync public URLs remotely yet. Run {cmd} on {machine} and restart the proxy to apply it (or set server.public_base in satsgate-proxy.yaml there)."
            )
        else:
            extra.append(
                "Saved in Satsgate. If "
                + machine
                + " is running satsgate-proxy 0.22.4 or later, it applies automatically. Otherwise up"
                + "date Satsgate on "
                + machine
                + " (or set server.public_base in satsgate-proxy.yaml there)."
            )
        return extra[:1]
    if pending:
        extra.append(
            pending_hint(
                test_mode=str((config or {}).get("usdc") or "") == "test",
                remote=True,
                project=str(info.get("project") or ""),
            )
        )
        info["_saved_extra"] = extra
        return [f"Saved in Satsgate. Lightning prices apply automatically on {machine}."]
    return [
        f"Saved in Satsgate. This change applies automatically while the Satsgate proxy is running on {machine}."
    ]


def print_saved_notice(console: _Console, info: dict[str, Any], *, transport: Any = None) -> None:
    refresh_polling(info, transport=transport)
    lines = saved_notice_lines(info)
    ui = console.ui
    raw = console._raw(console.stdout)
    mode = str(info.get("mode") or "proxy")
    stopped_title = "! Proxy not running" if mode == "proxy" else "! Service not running"
    if not installation_is_polling(info.get("last_seen_at")) and ui.rich:
        raw.write("\n".join(ui.card(stopped_title, lines, tone="yellow")) + "\n")
    else:
        for line in lines:
            if not line:
                continue
            yellow = line.startswith("This Satsgate server") or (
                line.startswith("Saved in Satsgate.")
                and ("does not sync public URLs remotely yet" in line or "0.22.4 or later" in line)
            )
            if yellow and ui.rich:
                raw.write(ui.paint("yellow", line) + "\n")
            else:
                console.say(line)
    extra = info.pop("_saved_extra", None) or []
    info.pop("_public_url_changed", None)
    for line in extra:
        if line in lines:
            continue
        if ui.rich:
            raw.write(ui.paint("yellow", line) + "\n")
        else:
            console.say(line)
    if info.get("overwrote_newer"):
        change = machines.last_change_line(info.get("changes") or []) or "Last change: unknown"
        warn = ["This save replaced a newer change made from another machine.", change]
        if ui.rich:
            raw.write("\n".join(ui.card("! Replaced a newer change", warn, tone="yellow")) + "\n")
        else:
            console.say("! Replaced a newer change")
            for line in warn:
                console.say(line)


def _catalog_from_config(info: dict[str, Any]) -> price_table.Catalog:
    config = _base_config(info)
    kind = "mcp" if info.get("kind") == "mcp" else "api"
    catalog = price_table.new_catalog(kind)
    default = config.get("default_price_sats")
    if default is not None:
        row = catalog.find(catalog.default_target)
        if row is not None:
            row.price = default
    for item in config.get("routes") or []:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "")
        if not path:
            continue
        price = item.get("price_sats")
        existing = catalog.find(path)
        if existing is None:
            catalog.rows.insert(price_table._insert_at(catalog), price_table.Row(path, price, "saved"))
        else:
            existing.price = price
    usdc = str(config.get("usdc") or "off")
    catalog.usdc = "live" if usdc == "on" else usdc
    catalog.public_url = str(config.get("public_url") or "")
    catalog.allow_public_url = str(info.get("mode") or "proxy") == "proxy"
    from satsgate.usdcnotice import proxy_supports_public_url

    catalog.infer_pending = proxy_supports_public_url(info) is True
    catalog.usdc_pending = _remote_usdc_pending(info)
    return catalog


def _save_catalog(info: dict[str, Any], catalog: price_table.Catalog, *, transport: Any = None) -> None:
    config = _base_config(info)
    routes = []
    default = None
    for row in catalog.rows:
        if row.target == catalog.default_target:
            default = 0 if row.price == "free" else row.price
            continue
        if row.price in {None, "free"} and row.target in price_table.FREE_DEFAULTS:
            continue
        price = 0 if row.price == "free" else row.price
        if price is None:
            continue
        routes.append({"path": row.target, "price_sats": price})
    config["routes"] = routes
    config["default_price_sats"] = default
    config["usdc"] = "on" if catalog.usdc in {"live", "on"} else catalog.usdc
    previous_url = str((_base_config(info).get("public_url") or ""))
    submitted_url = str(catalog.public_url or "")
    if submitted_url:
        config["public_url"] = submitted_url
    else:
        config.pop("public_url", None)
    info["_public_url_changed"] = previous_url != submitted_url
    saved = _save_config(info, config, "Updated prices", transport=transport)
    if info.get("old_core_public_url"):
        from satsgate.publicurl import strip_public_url

        info["config"] = strip_public_url(config)
    else:
        info["config"] = config
    info["revision"] = saved.get("revision", info.get("revision"))


def _run_remote_price(console: _Console, info: dict[str, Any], *, transport: Any = None) -> int:
    catalog = _catalog_from_config(info)
    if str(info.get("kind") or "") == "mcp":
        tools = [row for row in catalog.rows if row.target != catalog.default_target]
        if not tools:
            machine = str(info.get("machine_name") or "this machine")
            console.say("No individual MCP tools have been detected yet.")
            if installation_is_polling(info.get("last_seen_at")):
                console.say(
                    f"Make sure your MCP server and the Satsgate proxy are running on {machine}, "
                    "then run redetect (option 6) to load your tool list."
                )
            else:
                console.say(
                    f"The Satsgate proxy is not running on {machine}. Start it, make sure your MCP server is running, "
                    "then run redetect (option 6) to load your tool list."
                )
    before = (
        json.dumps(price_table.to_json(catalog), sort_keys=True),
        catalog.public_url,
        catalog.usdc_pending,
        catalog.usdc,
    )

    def ask(prompt: str) -> str:
        line = console.ask(prompt)
        if line == "":
            raise EOFError
        return line

    try:
        price_table.review(
            catalog,
            ask,
            console.say,
            can_toggle_usdc=True,
            usdc_on_mode="live",
            ui=console.ui,
            allow_public_url=str(info.get("mode") or "proxy") == "proxy",
            prompt_public_url=True,
        )
    except (KeyboardInterrupt, EOFError):
        console.say("Stopped. Nothing was changed.")
        return 130
    after = (
        json.dumps(price_table.to_json(catalog), sort_keys=True),
        catalog.public_url,
        catalog.usdc_pending,
        catalog.usdc,
    )
    if before == after:
        console.say("No changes.")
        return 0
    _save_catalog(info, catalog, transport=transport)
    print_saved_notice(console, info, transport=transport)
    return 0


def _usdc_word(config: dict[str, Any] | None, *, pending: bool = False) -> str:
    usdc = str((config or {}).get("usdc") or "off")
    if pending and usdc in {"on", "live"}:
        return "USDC pending"
    if pending and usdc == "test":
        return "USDC test pending"
    if usdc in {"on", "live"}:
        return "USDC on"
    if usdc == "test":
        return "USDC test"
    return "USDC off"


def _route_status_lines(info: dict[str, Any]) -> list[str]:
    from satsgate.catalog import to_glob

    config = info.get("config") if isinstance(info.get("config"), dict) else {}
    kind = str(info.get("kind") or (config or {}).get("kind") or "api")
    pending = _remote_usdc_pending(info)
    usdc = _usdc_word(config if isinstance(config, dict) else None, pending=pending)
    routes = (config or {}).get("routes") if isinstance((config or {}).get("routes"), list) else []
    seen: set[str] = set()
    lines: list[str] = []
    for item in routes:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "")
        if not path or path in {"*", "/**"}:
            continue
        key = path if kind == "mcp" or not path.startswith("/") else to_glob(path)
        if key in seen:
            continue
        seen.add(key)
        price = item.get("price_sats")
        price_text = "free" if price in {0, "free"} else f"{price} sats"
        lines.append(f"{key}  {price_text} · {usdc}")
    if not lines:
        if kind == "mcp":
            lines.append("No individual MCP tools have been detected yet.")
        else:
            lines.append("No routes have been detected yet.")
    return lines


def _relative_seen(last_seen_at: Any) -> str:
    try:
        seen = int(last_seen_at)
    except (TypeError, ValueError):
        return "not seen yet"
    import time

    delta = max(0, int(time.time()) - seen)
    if delta < 60:
        return f"{delta} s ago"
    minutes = delta // 60
    if minutes == 1:
        return "1 min ago"
    return f"{minutes} min ago"


def warning_value(line: str) -> str:
    inner = line[len("Sync: warning (") :]
    return inner[:-1] if inner.endswith(")") else inner


def _sync_status_line(info: dict[str, Any]) -> str | None:
    warning = str(info.get("last_sync_warning") or "")
    pending = _remote_usdc_pending(info)
    applied = info.get("last_applied_revision")
    revision = info.get("revision")
    if pending:
        try:
            applied_n = int(applied) if applied is not None else None
            revision_n = int(revision) if revision is not None else None
        except (TypeError, ValueError):
            applied_n = revision_n = None
        if applied_n is not None and revision_n is not None and applied_n >= revision_n:
            return "Sync: prices applied · USDC pending"
        return "Sync: waiting for proxy · USDC pending"
    if warning:
        return f"Sync: warning ({warning})"
    applied = info.get("last_applied_revision")
    revision = info.get("revision")
    if applied is None or revision is None:
        return None
    try:
        applied_n = int(applied)
        revision_n = int(revision)
    except (TypeError, ValueError):
        return None
    if applied_n >= revision_n:
        return "Sync: up to date"
    if installation_is_polling(info.get("last_seen_at")):
        return "Sync: applying latest changes…"
    return "Sync: changes waiting for proxy to start"


def render_remote_status(ui: Any, info: dict[str, Any], account_body: dict[str, Any]) -> list[str]:
    from satsgate.status import _account_body_lines, _paint_usdc, _shown

    project = str(info.get("project") or "project")
    machine = str(info.get("machine_name") or "machine")
    config = info.get("config") if isinstance(info.get("config"), dict) else {}
    mode = str(info.get("mode") or (config or {}).get("mode") or "proxy")
    kind = str(info.get("kind") or (config or {}).get("kind") or "api")
    service = (config or {}).get("service_url") or "none"
    default = (config or {}).get("default_price_sats")
    default_text = "none" if default is None else f"{default} sats"
    polling = installation_is_polling(info.get("last_seen_at"))
    title = f"STATUS · {project} · {machine}"
    if not info.get("this_machine"):
        title += " · remote"
    rows: list[str] = []

    def add(block: list[str]) -> None:
        if not block:
            return
        if rows and rows[-1] != "":
            rows.append("")
        rows.extend(block)

    if ui.rich:
        add(ui.banner(title, tone="cyan"))
    else:
        rows.append(title)
        rows.append("")
    account_lines = [_shown(line) for line in _account_body_lines(account_body)]
    if ui.color and len(account_lines) > 1:
        account_lines[1] = _paint_usdc(ui, account_lines[1])
    add(ui.card("Account", account_lines, tone="cyan") if ui.rich else ["Account", *account_lines])
    proxy_state = (
        f"running (last seen {_relative_seen(info.get('last_seen_at'))})"
        if polling
        else "not running"
    )
    public = (config or {}).get("public_url") if isinstance(config, dict) else None
    pending = _remote_usdc_pending(info)
    project_lines = [
        f"Mode: {account_store.mode_label(mode, kind)}",
        f"Service address: {service}",
    ]
    if mode == "proxy" and public:
        project_lines.append(f"Public URL: {public}")
    elif pending:
        project_lines.append("Public URL: not set")
    project_lines.extend(
        [
            f"{'Proxy' if mode == 'proxy' else 'Service'}: {proxy_state}",
            f"Default price: {default_text}",
        ]
    )
    sync_line = _sync_status_line(info)
    if sync_line:
        project_lines.append(sync_line)
    if ui.rich:
        painted = []
        for line in project_lines:
            if line.startswith("Sync: prices applied · ") or line.startswith("Sync: waiting for proxy · "):
                painted.append("Sync: " + ui.paint("yellow", line[len("Sync: ") :]))
            elif line.startswith("Sync: warning ("):
                painted.append("Sync: warning (" + ui.paint("yellow", warning_value(line)) + ")")
            elif line == "Public URL: not set":
                painted.append("Public URL: " + ui.paint("yellow", "not set"))
            else:
                painted.append(line)
        add(ui.card(f"Project · {project} on {machine}", painted, tone="cyan"))
    else:
        add([f"Project · {project} on {machine}", *project_lines])
    route_title = "Tools" if kind == "mcp" else "Routes"
    route_lines = _route_status_lines(info)
    if ui.rich and pending:
        painted_routes = []
        for line in route_lines:
            if "USDC pending" in line or "USDC test pending" in line:
                painted_routes.append(line.replace("USDC test pending", ui.paint("yellow", "USDC test pending")).replace("USDC pending", ui.paint("yellow", "USDC pending")))
            else:
                painted_routes.append(line)
        add(ui.card(route_title, painted_routes, tone="cyan"))
    else:
        add(ui.card(route_title, route_lines, tone="cyan") if ui.rich else [route_title, *route_lines])
    from satsgate.publicurl import http_or_loopback_note
    from satsgate.usdcnotice import pending_hint, pending_status_line

    usdc_on = str((config or {}).get("usdc") or "off") in {"on", "live", "test"}
    note = http_or_loopback_note(str(public)) if public and usdc_on and mode == "proxy" else None
    if polling:
        rows.append("")
        if pending:
            status_line = pending_status_line(remote=True, project=project)
            rows.append(ui.paint("yellow", status_line) if ui.rich else status_line)
        else:
            rows.append("Status: OK.")
        if note:
            rows.append(ui.paint("yellow", note) if ui.rich else note)
    else:
        warn = stopped_status_lines(info)
        add(ui.card("! Proxy not running" if mode == "proxy" else "! Service not running", warn, tone="yellow") if ui.rich else warn)
        if pending:
            hint = pending_hint(
                test_mode=str((config or {}).get("usdc") or "") == "test",
                remote=True,
                project=project,
            )
            rows.append(ui.paint("yellow", hint) if ui.rich else hint)
        if note:
            rows.append(ui.paint("yellow", note) if ui.rich else note)
    return rows


def _run_remote_status(console: _Console, info: dict[str, Any], *, stdout: TextIO, json_mode: bool, transport: Any = None) -> None:
    if json_mode:
        stdout.write(json.dumps(change_result(info, status="ok")) + "\n")
        return
    from satsgate.status import StatusOptions, _collect

    refresh_polling(info, transport=transport)
    body = _collect(StatusOptions(account_scope=True), transport)
    rows = render_remote_status(console.ui, info, body)
    if console.ui.rich:
        console._write(console.stdout, rows)
    else:
        for line in rows:
            console.say(line)


def _queue_request(info: dict[str, Any], kind: str, *, deploy_target: str | None = None, no_files: bool = False, transport: Any = None) -> dict[str, Any]:
    status, body = machines.keyed(
        info["api_url"],
        "POST",
        f"/v1/installations/{int(info['installation_id'])}/requests",
        key=info["key"],
        transport=transport,
        json_body={"kind": kind, "no_files": no_files, "deploy_target": deploy_target},
    )
    if status >= 400:
        raise ApiError(status, machines.error_code(body), machines.error_detail(body, "Could not queue that request."), body)
    return body


def remote_project_screen(
    installation_id: int,
    *,
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    transport: Any = None,
    api_url: str | None = None,
    json_mode: bool = False,
) -> Any:
    from satsgate.closing import suppress_menu
    from satsgate.navigation import Exit, Goto, Ran
    from satsgate.stdin_pending import read_line

    console = _Console(stdin, stdout, stderr, human=not json_mode, ui=Ui.for_streams(stdout, stderr, human=not json_mode))
    url = resolve_core_url(api_url)
    try:
        machines.maybe_register_existing(url, transport=transport)
        info = load_remote(installation_id, api_url=url, transport=transport)
    except Exception as exc:
        console.show_error(str(getattr(exc, "message", exc)))
        return Exit(3)
    chosen.set_chosen(
        chosen.Chosen(
            project=str(info["project"]),
            machine=str(info["machine_name"]),
            installation_id=int(info["installation_id"]),
            folder=info.get("folder"),
            remote=not bool(info.get("this_machine")),
            info=info,
        )
    )
    ui = console.ui
    raw = console._raw(stdout)
    preview = account_store.key_preview(info["key"])
    mode_label = (
        account_store.mode_label(info["mode"], info["kind"])
        if info.get("mode_saved")
        else "not saved yet"
    )
    start_lines = start_card_text(info)
    rows = _project_menu_rows(info)
    names = {name.lower(): index for index, (name, _summary) in enumerate(rows)}
    change = machines.last_change_line(info.get("changes") or [])
    while True:
        if not json_mode:
            if ui.rich:
                raw.write(
                    "\n".join(
                        rich_project_menu(
                            ui,
                            project_name=str(info["project"]),
                            mode_label=mode_label,
                            preview=preview,
                            machine_name=str(info["machine_name"]),
                            remote=not bool(info.get("this_machine")),
                            last_change=change,
                            start_lines=start_lines,
                            info=info,
                        )
                    )
                    + "\n"
                )
            else:
                stdout.write(
                    "\n".join(
                        _project_menu_plain(
                            str(info["project"]),
                            mode_label,
                            preview,
                            str(info["machine_name"]),
                            remote=not bool(info.get("this_machine")),
                            last_change=change,
                            start_lines=start_lines,
                            info=info,
                        )
                    )
                    + "\n"
                )
            stderr.write(ui.prompt("Choose an option (1-11, command name, f to refresh, d for Dashboard, Enter to exit): "))
            stderr.flush()
        try:
            answer = read_line(stdin)
        except KeyboardInterrupt:
            stdout.write("\n")
            chosen.clear()
            return Exit(0)
        if not answer:
            chosen.clear()
            return Exit(0)
        picked = answer.strip().lower()
        if picked in {"", "q", "quit"}:
            chosen.clear()
            return Exit(0)
        if picked in {"d", "dashboard"}:
            chosen.clear()
            return Goto("dashboard")
        if picked in {"f", "refresh"}:
            return Goto("remote_project")
        index: int | None = None
        if picked.isdigit():
            number = int(picked)
            if 1 <= number <= len(rows):
                index = number - 1
        elif picked in names:
            index = names[picked]
        elif picked in {"init --target fly", "init --target cloudflare"}:
            index = 3
        if index is None:
            note = "! That is not an option. Type 1-11, a command name, f to refresh, or d for the Satsgate Dashboard."
            if ui.rich:
                raw.write("\n".join(ui.line(note)) + "\n")
            else:
                stdout.write(note + "\n")
            continue
        command = rows[index][0]
        try:
            from satsgate.closing import project_menu_scope

            with suppress_menu(), project_menu_scope():
                _dispatch_chosen(command, info, console, stdout=stdout, json_mode=json_mode, transport=transport)
            return Ran(0, "remote_project")
        except KeyboardInterrupt:
            stdout.write("\n")
            chosen.clear()
            return Exit(0)
        except Exception as exc:
            console.show_error(str(getattr(exc, "message", exc)))
            return Ran(1, "remote_project")


def _dispatch_chosen(
    command: str,
    info: dict[str, Any],
    console: _Console,
    *,
    stdout: TextIO,
    json_mode: bool,
    transport: Any,
) -> None:
    import os
    from pathlib import Path

    folder = info.get("folder")
    local = bool(info.get("this_machine") and folder is not None)
    if command == "status":
        if local:
            from satsgate.status import StatusOptions, run_status

            previous = Path.cwd()
            try:
                os.chdir(folder)
                run_status(StatusOptions(), stdin=console.stdin, stdout=console.stdout, stderr=console.stderr, transport=transport)
            finally:
                os.chdir(previous)
            return
        _run_remote_status(console, info, stdout=stdout, json_mode=json_mode, transport=transport)
        return
    if command == "price":
        if local:
            from satsgate.price import PriceOptions, run_price

            previous = Path.cwd()
            try:
                os.chdir(folder)
                run_price(PriceOptions(), stdin=console.stdin, stdout=console.stdout, stderr=console.stderr, transport=transport)
            finally:
                os.chdir(previous)
            return
        _run_remote_price(console, info, transport=transport)
        return
    if command == "service-url":
        config = info.get("config") if isinstance(info.get("config"), dict) else {}
        current = str((config or {}).get("service_url") or "")
        machine = str(info.get("machine_name") or "this machine")
        prompt = (
            f"Service address on {machine} [{current}] (Enter to keep the saved one): "
            if current
            else f"Service address on {machine}: "
        )
        typed = console.ask(prompt).strip() or current
        if not typed or typed == current:
            console.say("No changes.")
            return
        change_service_url(info, typed, transport=transport)
        print_saved_notice(console, info, transport=transport)
        return
    if command == "rename":
        current_name = str(info.get("project") or "")
        typed = console.ask(f"Project name [{info.get('project')}]: ").strip()
        if not typed or typed == current_name:
            console.say("No changes.")
            return
        rename_project(info, typed, transport=transport)
        print_saved_notice(console, info, transport=transport)
        return
    if command == "redetect":
        from satsgate.redetect import request_remote_redetect

        refresh_polling(info, transport=transport)
        kind, message = request_remote_redetect(info, transport=transport)
        status = "requested" if kind == "online" else "service_not_running"
        if json_mode:
            stdout.write(
                json.dumps(
                    {
                        "ok": True,
                        "status": status,
                        "project": info.get("project"),
                        "machine": info.get("machine_name"),
                        "message": message,
                    }
                )
                + "\n"
            )
            return
        stopped = "! Proxy not running" if str(info.get("mode") or "proxy") == "proxy" else "! Service not running"
        title = "Redetection requested" if kind == "online" else stopped
        tone = "cyan" if kind == "online" else "yellow"
        if console.ui.rich:
            lines = [message]
            if kind != "online":
                lines.append("")
                lines.extend(start_card_text(info) or [])
            console._raw(console.stdout).write("\n".join(console.ui.card(title, lines, tone=tone)) + "\n")
        else:
            console.say(message)
        return
    if command == "update":
        if local:
            from types import SimpleNamespace

            from satsgate.update import run as run_update

            previous = Path.cwd()
            try:
                os.chdir(folder)
                run_update(SimpleNamespace(check=False, dry_run=False, yes=False, json=False, no_files=False, finish=False, stamp=None), stdin=console.stdin, stdout=console.stdout, stderr=console.stderr)
            finally:
                os.chdir(previous)
            return
        answer = console.ask(f"Update Satsgate for {info['project']} on {info['machine_name']}? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            console.say("Stopped. Nothing was changed.")
            return
        _queue_request(info, "update", transport=transport)
        machine = str(info["machine_name"])
        lines = [
            f"Update confirmed for {info['project']} on {machine}.",
            f"Satsgate and the files init wrote for {info['project']} will be updated",
            f"automatically the next time Satsgate is run on {machine}",
            "(no second confirmation needed).",
        ]
        if console.ui.rich:
            console._raw(console.stdout).write("\n".join(console.ui.card(f"Update queued for {machine}", lines, tone="cyan")) + "\n")
        else:
            for line in lines:
                console.say(line)
        return
    if command == "init --target fly":
        target = console.ask("Generate deploy files for fly or cloudflare [fly]: ").strip().lower() or "fly"
        if target not in {"fly", "cloudflare"}:
            target = "fly"
        _queue_request(info, "deploy", deploy_target=target, transport=transport)
        machine = str(info["machine_name"])
        label = "Fly.io" if target == "fly" else "Cloudflare"
        lines = [
            f"{label} deploy files for {info['project']} are queued and will be written the next time Satsgate is run on {machine}.",
            "",
            f"You can also copy the generated files below and deploy from the {info['project']} folder on {machine}:",
        ]
        if console.ui.rich:
            console._raw(console.stdout).write("\n".join(console.ui.card(f"Deploy files queued for {machine}", lines, tone="cyan")) + "\n")
        else:
            for line in lines:
                console.say(line)
        _print_deploy_preview(console, info, target)
        return
    if command in {"init", "try", "site", "--version"}:
        if command == "--version":
            versions = info.get("versions") if isinstance(info.get("versions"), dict) else None
            if not info.get("this_machine"):
                if versions:
                    for name in ("satsgate", "satsgate-sdk", "satsgate-proxy", "satsgate-mcp"):
                        if versions.get(name):
                            console.say(f"{name} {versions[name]}")
                    return
                console.say(f"{info['machine_name']} has not reported its installed Satsgate versions yet.")
                return
            from satsgate.__main__ import version_line

            stdout.write(version_line())
            return
        if local:
            from satsgate.helpcmd import _dispatch

            previous = Path.cwd()
            try:
                os.chdir(folder)
                _dispatch(command, stdin=console.stdin, stdout=console.stdout, stderr=console.stderr)
            finally:
                os.chdir(previous)
            return
        if command == "init":
            _remote_init_edit(console, info, transport=transport)
            return
        if command == "try":
            from satsgate.trial import TryOptions, run_try

            run_try(TryOptions(), stdin=console.stdin, stdout=console.stdout, stderr=console.stderr, transport=transport)
            return
        if command == "site":
            from satsgate.sitecmd import SiteOptions, run_site

            run_site(SiteOptions(), stdin=console.stdin, stdout=console.stdout, stderr=console.stderr, transport=transport)
            return
    console.say(f"Unknown option {command}.")


def _generated_deploy_files(info: dict[str, Any], target: str) -> list[tuple[str, str]]:
    from satsgate import cloudflare_target as cf
    from satsgate import fly as fly_deploy
    from satsgate_proxy import __version__ as proxy_version

    project = str(info.get("project") or "project")
    config = info.get("config") if isinstance(info.get("config"), dict) else {}
    mode = str((config or {}).get("mode") or info.get("mode") or "proxy")
    kind = str((config or {}).get("kind") or info.get("kind") or "api")
    if target == "cloudflare":
        worker = cf.worker_name_from(project) if hasattr(cf, "worker_name_from") else f"{project}-satsgate"
        return [
            ("wrangler.jsonc", cf.render_wrangler(worker)),
            ("src/worker.py", cf.render_worker()),
            ("pyproject.toml", cf.render_pyproject(worker, kind)),
        ]
    app = project
    files = [("fly.toml", fly_deploy.render_fly_toml(app, proxy_version))]
    if mode in {"protect", "sdk"}:
        files.append(("Dockerfile", "# Add a Dockerfile that starts your app, then deploy from the project folder.\n"))
    return files


def _print_deploy_preview(console: _Console, info: dict[str, Any], target: str) -> None:
    folder = info.get("folder")
    printed = False
    if folder is not None:
        from pathlib import Path

        names = ["fly.toml", "Dockerfile"] if target == "fly" else ["wrangler.jsonc", "src/worker.py", "pyproject.toml"]
        for name in names:
            path = Path(folder) / name
            if path.is_file():
                _write_raw_preview(console, f"--- {name} ---")
                _write_raw_preview(console, path.read_text(encoding="utf-8"))
                printed = True
    if not printed:
        for name, text in _generated_deploy_files(info, target):
            _write_raw_preview(console, f"--- {name} ---")
            _write_raw_preview(console, text)
    console.say(f"Deployment is run in the {info['project']} folder on {info['machine_name']}.")


def _write_raw_preview(console: _Console, text: str) -> None:
    raw = console._raw(console.stdout)
    raw.write(text if text.endswith("\n") else text + "\n")


def _normalized_config(config: dict[str, Any]) -> dict[str, Any]:
    from satsgate.catalog import to_glob

    kind = "mcp" if config.get("kind") == "mcp" else "api"
    routes = []
    seen: set[str] = set()
    for item in config.get("routes") or []:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        path = str(item["path"])
        key = path if kind == "mcp" or not path.startswith("/") else to_glob(path)
        if key in seen:
            routes = [row for row in routes if row.get("path") != key]
        seen.add(key)
        routes.append({"path": key, "price_sats": item.get("price_sats")})
    return {
        "mode": config.get("mode"),
        "kind": config.get("kind"),
        "service_url": config.get("service_url") or None,
        "usdc": config.get("usdc") or "off",
        "default_price_sats": config.get("default_price_sats"),
        "routes": routes,
        "public_url": config.get("public_url") or None,
    }


def _account_client(info: dict[str, Any], *, transport: Any = None) -> dict[str, Any]:
    """The account snapshot used for Lightning Address and USDC wallet status."""
    for _attempt in range(2):
        try:
            status, body = machines.keyed(
                info["api_url"],
                "GET",
                "/v1/client",
                key=info["key"],
                transport=transport,
            )
        except Exception:
            continue
        if status >= 400 or not isinstance(body, dict):
            continue
        return body
    return {}


def _saved_lightning_address(info: dict[str, Any], *, transport: Any = None) -> str:
    """The Lightning Address currently saved for the account, as status shows it."""
    return str(_account_client(info, transport=transport).get("payee_lightning_address") or "").strip()


def _remote_init_edit(console: _Console, info: dict[str, Any], *, transport: Any = None) -> None:
    config = _base_config(info)
    before = _normalized_config(config)
    machine = str(info.get("machine_name") or "that machine")
    current = str(config.get("service_url") or "")
    typed = console.ask(
        f"Where does your service run on {machine}? [{current}] (Enter to keep the saved one): "
        if current
        else f"Where does your service run on {machine}? "
    ).strip() or current
    if typed:
        config["service_url"] = typed
    if typed and ("127.0.0.1" in typed or "localhost" in typed) and not info.get("this_machine"):
        if typed == current:
            console.say(f"Kept {typed} for {machine}. It can only be checked on {machine}.")
        else:
            console.say(f"Saved {typed} for {machine}. It can only be checked on {machine}.")
    lightning = console.ask("Lightning Address (Enter to keep the saved one): ").strip()
    client_body = _account_client(info, transport=transport)
    saved_lightning = str(client_body.get("payee_lightning_address") or "").strip()
    lightning_changed = bool(lightning) and lightning != saved_lightning
    default = config.get("default_price_sats")
    default_text = "free" if default in {0, "free"} else ("" if default is None else str(default))
    typed_default = console.ask(
        f"Default price in sats (or free) [{default_text}]: " if default_text else "Default price in sats (or free): "
    ).strip()
    if typed_default:
        config["default_price_sats"] = 0 if typed_default.lower() == "free" else int(typed_default)
    edit_routes = console.ask("Edit route or tool prices? [y/N] ").strip().lower()
    catalog = _catalog_from_config(info)
    if config.get("default_price_sats") is not None:
        row = catalog.find(catalog.default_target)
        if row is not None:
            row.price = config.get("default_price_sats")
    if edit_routes in {"y", "yes"}:
        def ask(prompt: str) -> str:
            line = console.ask(prompt)
            if line == "":
                raise EOFError
            return line

        try:
            price_table.review(
                catalog,
                ask,
                console.say,
                can_toggle_usdc=True,
                usdc_on_mode="live",
                ui=console.ui,
                allow_public_url=str(info.get("mode") or config.get("mode") or "proxy") == "proxy",
                prompt_public_url=False,
            )
            if catalog.public_url:
                config["public_url"] = catalog.public_url
        except (KeyboardInterrupt, EOFError):
            console.say("Stopped. Nothing was changed.")
            return
        routes = []
        default_price = config.get("default_price_sats")
        for row in catalog.rows:
            if row.target == catalog.default_target:
                default_price = 0 if row.price == "free" else row.price
                continue
            price = 0 if row.price == "free" else row.price
            if price is None:
                continue
            routes.append({"path": row.target, "price_sats": price})
        config["routes"] = routes
        config["default_price_sats"] = default_price
        config["usdc"] = "on" if catalog.usdc in {"live", "on"} else catalog.usdc
    current_usdc = str(config.get("usdc") or "off")
    usdc_answer = console.ask(
        f"USDC on Base (on/test/off) [{current_usdc}]: "
    ).strip().lower()
    if usdc_answer in {"on", "live", "yes"}:
        config["usdc"] = "on"
    elif usdc_answer in {"test"}:
        config["usdc"] = "test"
    elif usdc_answer in {"off", "no"}:
        config["usdc"] = "off"
    if config.get("usdc") in {"on", "live", "test"}:
        wallet_on = bool(client_body.get("payee_evm_verified"))
        if not wallet_on:
            console.say("If a USDC wallet is not connected yet, connect it from the Satsgate Dashboard with c) usdc.")
    mode = str(info.get("mode") or config.get("mode") or "proxy")
    if (
        mode == "proxy"
        and str(before.get("usdc") or "off") == "off"
        and config.get("usdc") in {"on", "test"}
        and not config.get("public_url")
    ):
        from satsgate.catalog import _ask_public_url

        try:
            chosen_url = _ask_public_url(
                console.ask,
                console.say,
                console.ui,
                remote=True,
                project=str(info.get("project") or ""),
            )
        except (KeyboardInterrupt, EOFError):
            console.say("Stopped. Nothing was changed.")
            return
        if chosen_url is None:
            console.say("Stopped. Nothing was changed.")
            return
        if chosen_url:
            config["public_url"] = chosen_url
    after = _normalized_config(config)
    if after == before and not lightning_changed:
        console.say("No changes.")
        return
    previous_url = str(before.get("public_url") or "")
    submitted_url = str(config.get("public_url") or "")
    info["_public_url_changed"] = previous_url != submitted_url
    _save_config(info, config, "Edited paywall", transport=transport)
    if info.get("old_core_public_url"):
        from satsgate.publicurl import strip_public_url

        info["config"] = strip_public_url(config)
    else:
        info["config"] = config
    if lightning_changed:
        machines.keyed(
            info["api_url"],
            "POST",
            "/v1/client/payee",
            key=info["key"],
            transport=transport,
            json_body={"lightning_address": lightning},
        )
    print_saved_notice(console, info, transport=transport)


def _remote_price_error(
    *,
    json_mode: bool,
    human: bool,
    stdout: TextIO,
    console: _Console,
    code: str,
    message: str,
    exit_code: int,
    status: str,
) -> int:
    import json

    body = {
        "schema_version": 1,
        "ok": False,
        "exit_code": exit_code,
        "status": status,
        "error": {"code": code, "message": message},
        "next_steps": [],
        "public_url": None,
        "usdc_pending_public_url": False,
    }
    if json_mode or not human:
        stdout.write(json.dumps(body) + "\n")
    else:
        console.show_error(message)
    return exit_code


def _project_catalog_config(info: dict[str, Any], catalog: price_table.Catalog) -> dict[str, Any]:
    config = _base_config(info)
    routes = []
    default = None
    for row in catalog.rows:
        if row.target == catalog.default_target:
            default = 0 if row.price == "free" else row.price
            continue
        if row.price in {None, "free"} and row.target in price_table.FREE_DEFAULTS:
            continue
        price = 0 if row.price == "free" else row.price
        if price is None:
            continue
        routes.append({"path": row.target, "price_sats": price})
    config["routes"] = routes
    config["default_price_sats"] = default
    config["usdc"] = "on" if catalog.usdc in {"live", "on"} else catalog.usdc
    if catalog.public_url:
        config["public_url"] = catalog.public_url
    else:
        config.pop("public_url", None)
    return config


def run_remote_price_command(
    options: Any,
    info: dict[str, Any],
    *,
    stdout: TextIO,
    stderr: TextIO,
    stdin: TextIO,
    transport: Any = None,
) -> int:
    """Remote `satsgate price --project`: table, editor, route changes, and --public-url."""
    import json

    from satsgate.init import _Console, _tty
    from satsgate.price import _apply, _change_text, _editor_lines
    from satsgate.publicurl import INVALID_PUBLIC_URL, complete_public_url
    from satsgate.ui import Ui

    json_mode = bool(getattr(options, "json_mode", False))
    human = _tty(stdout) and not json_mode
    console = _Console(stdin, stdout, stderr, human=human, ui=Ui.for_streams(stdout, stderr, human=human))
    mode = str(info.get("mode") or "proxy")
    if getattr(options, "usage_error", None) is not None:
        return _remote_price_error(
            json_mode=json_mode,
            human=human,
            stdout=stdout,
            console=console,
            code="bad_price",
            message=str(options.usage_error),
            exit_code=2,
            status="usage",
        )
    if getattr(options, "public_url", None) is not None and mode != "proxy":
        return _remote_price_error(
            json_mode=json_mode,
            human=human,
            stdout=stdout,
            console=console,
            code="public_url_proxy_only",
            message="--public-url only applies to proxy mode.",
            exit_code=2,
            status="usage",
        )
    if mode == "gate" and options.default is not None:
        return _remote_price_error(
            json_mode=json_mode,
            human=human,
            stdout=stdout,
            console=console,
            code="gate_no_default",
            message=(
                "The hosted gate has no default price: it sells only the routes it lists. "
                "Price each route, or a group, for example satsgate price '/reports/**=20'."
            ),
            exit_code=2,
            status="usage",
        )
    catalog = _catalog_from_config(info)
    before_catalog = _catalog_from_config(info)
    wants_editor = (
        not options.changes
        and options.default is None
        and options.public_url is None
        and not options.dry_run
        and not json_mode
        and _tty(stdout)
        and _tty(stdin)
    )
    if wants_editor:
        try:
            return _run_remote_price(console, info, transport=transport)
        except ApiError as exc:
            return _remote_price_error(
                json_mode=json_mode,
                human=human,
                stdout=stdout,
                console=console,
                code=exc.code,
                message=exc.message,
                exit_code=3,
                status="failed",
            )
    if getattr(options, "public_url", None) is not None:
        completed = complete_public_url(str(options.public_url))
        if not completed:
            return _remote_price_error(
                json_mode=json_mode,
                human=human,
                stdout=stdout,
                console=console,
                code="invalid_public_url",
                message=INVALID_PUBLIC_URL,
                exit_code=2,
                status="usage",
            )
        catalog.public_url = completed
        catalog.usdc_pending = False
    wants_change = bool(options.changes) or options.default is not None or options.public_url is not None
    if wants_change:
        try:
            if options.changes or options.default is not None:
                _apply(catalog, options)
        except Exception as exc:
            return _remote_price_error(
                json_mode=json_mode,
                human=human,
                stdout=stdout,
                console=console,
                code="bad_price",
                message=str(exc),
                exit_code=2,
                status="usage",
            )
        projected = dict(info)
        projected["config"] = _project_catalog_config(info, catalog)
        if options.dry_run:
            body = change_result(projected, status="dry_run")
            body["catalog"] = price_table.to_json(catalog)
            if json_mode or not human:
                stdout.write(json.dumps(body) + "\n")
                return 0
            for item in _editor_lines(before_catalog, catalog):
                line = _change_text(item)
                if line:
                    console.say(line)
            console.say("Dry run: nothing was saved.")
            return 0
        try:
            _save_catalog(info, catalog, transport=transport)
        except ApiError as exc:
            return _remote_price_error(
                json_mode=json_mode,
                human=human,
                stdout=stdout,
                console=console,
                code=exc.code,
                message=exc.message,
                exit_code=3,
                status="failed",
            )
        if json_mode or not human:
            stdout.write(json.dumps(change_result(info, status="saved")) + "\n")
            return 0
        for item in _editor_lines(before_catalog, catalog):
            line = _change_text(item)
            if line:
                console.say(line)
        print_saved_notice(console, info, transport=transport)
        if options.public_url is not None and catalog.public_url:
            from satsgate.publicurl import http_or_loopback_note
            from satsgate.usdcnotice import http_note_outside

            if http_or_loopback_note(catalog.public_url):
                note = http_note_outside(remote=True, project=str(info.get("project") or ""))
                if console.ui.rich:
                    console._raw(console.stdout).write(console.ui.paint("yellow", note) + "\n")
                else:
                    console.say(note)
        return 0
    if json_mode or not human:
        body = change_result(info, status="shown")
        body["catalog"] = price_table.to_json(catalog)
        stdout.write(json.dumps(body) + "\n")
        return 0
    for line in price_table.table_lines(catalog):
        console.say(line)
    return 0
