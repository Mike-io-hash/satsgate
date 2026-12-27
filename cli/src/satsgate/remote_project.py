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
    status, body = machines.keyed(
        info["api_url"],
        "PUT",
        f"/v1/installations/{int(info['installation_id'])}/config",
        key=info["key"],
        transport=transport,
        json_body={"config": config, "base_revision": info.get("revision"), "summary": summary},
    )
    if status >= 400:
        raise ApiError(status, machines.error_code(body), machines.error_detail(body, "Could not save that change."), body)
    info["overwrote_newer"] = bool(body.get("overwrote_newer"))
    return body


def change_result(info: dict[str, Any], *, status: str = "saved") -> dict[str, Any]:
    polling = installation_is_polling(info.get("last_seen_at"))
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
    data["upstream"] = url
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
    return change_result(info)


def saved_notice_lines(info: dict[str, Any]) -> list[str]:
    project = str(info.get("project") or "this project")
    machine = str(info.get("machine_name") or "the machine")
    if installation_is_polling(info.get("last_seen_at")):
        return [f"Saved in Satsgate. This change applies automatically while {project} is running on {machine}."]
    lines = [
        f"Saved in Satsgate. This change stays queued until {project} starts on {machine}.",
        "",
    ]
    start = start_card_text(info) or []
    lines.extend(start)
    return lines


def print_saved_notice(console: _Console, info: dict[str, Any]) -> None:
    lines = saved_notice_lines(info)
    ui = console.ui
    raw = console._raw(console.stdout)
    if not installation_is_polling(info.get("last_seen_at")) and ui.rich:
        raw.write("\n".join(ui.card("! Service not running", lines, tone="yellow")) + "\n")
    else:
        for line in lines:
            if line:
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
    saved = _save_config(info, config, "Updated prices", transport=transport)
    info["config"] = config
    info["revision"] = saved.get("revision", info.get("revision"))


def _run_remote_price(console: _Console, info: dict[str, Any], *, transport: Any = None) -> None:
    catalog = _catalog_from_config(info)
    before = json.dumps(price_table.to_json(catalog), sort_keys=True)

    def ask(prompt: str) -> str:
        line = console.ask(prompt)
        if line == "":
            raise EOFError
        return line

    try:
        price_table.review(catalog, ask, console.say, can_toggle_usdc=True, usdc_on_mode="live", ui=console.ui)
    except (KeyboardInterrupt, EOFError):
        console.say("Stopped. Nothing was changed.")
        return
    after = json.dumps(price_table.to_json(catalog), sort_keys=True)
    if before == after:
        console.say("No changes.")
        return
    _save_catalog(info, catalog, transport=transport)
    print_saved_notice(console, info)


def _run_remote_status(console: _Console, info: dict[str, Any], *, stdout: TextIO, json_mode: bool, transport: Any = None) -> None:
    if json_mode:
        stdout.write(json.dumps(change_result(info, status="ok")) + "\n")
        return
    # Full account cards, then stored routes for this installation. Never inspect the local proxy.
    from satsgate.status import StatusOptions, _collect, _human_lines, _render_status

    body = _collect(StatusOptions(account_scope=True), transport)
    if console.ui.rich:
        console._write(console.stdout, _render_status(console.ui, body))
    else:
        for line in _human_lines(body):
            console.say(line)
    console.say(f"Stored config for {info['project']} on {info['machine_name']}:")
    for line in format_stored_config(info.get("config") if isinstance(info.get("config"), dict) else None):
        console.say(line)
    if not installation_is_polling(info.get("last_seen_at")):
        console.say(f"{info['project']} is not polling Satsgate on {info['machine_name']}.")
        start = start_card_text(info) or []
        for line in start:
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
    from satsgate.navigation import Exit, Goto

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
            stderr.write(ui.prompt("Choose an option (1-11, command name, d for Dashboard, Enter to exit): "))
            stderr.flush()
        try:
            answer = stdin.readline()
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
            note = "! That is not an option. Type 1-11, a command name, or d for the Satsgate Dashboard."
            if ui.rich:
                raw.write("\n".join(ui.line(note)) + "\n")
            else:
                stdout.write(note + "\n")
            continue
        command = rows[index][0]
        try:
            _dispatch_chosen(command, info, console, stdout=stdout, json_mode=json_mode, transport=transport)
        except KeyboardInterrupt:
            stdout.write("\n")
            chosen.clear()
            return Exit(0)
        except Exception as exc:
            console.show_error(str(getattr(exc, "message", exc)))
        info = load_remote(installation_id, api_url=url, transport=transport)
        change = machines.last_change_line(info.get("changes") or [])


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
        prompt = f"Service address on {machine} [{current}]: " if current else f"Service address on {machine}: "
        typed = console.ask(prompt).strip() or current
        if typed:
            change_service_url(info, typed, transport=transport)
            print_saved_notice(console, info)
        return
    if command == "rename":
        typed = console.ask(f"Project name [{info.get('project')}]: ").strip()
        if typed:
            rename_project(info, typed, transport=transport)
            print_saved_notice(console, info)
        return
    if command == "redetect":
        from satsgate.redetect import request_remote_redetect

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
        title = "Redetection requested" if kind == "online" else "! Service not running"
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
            f"{label} deploy files for {info['project']} are queued and will be written the",
            f"next time Satsgate is run on {machine}.",
            "",
            "You can also copy the generated files below and deploy from the",
            f"{info['project']} folder on {machine}:",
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
    from satsgate import __version__ as cli_version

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
    files = [("fly.toml", fly_deploy.render_fly_toml(app, cli_version))]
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
                console.say(f"--- {name} ---")
                console.say(path.read_text(encoding="utf-8"))
                printed = True
    if not printed:
        for name, text in _generated_deploy_files(info, target):
            console.say(f"--- {name} ---")
            console.say(text)
    console.say(f"Deployment is run in the {info['project']} folder on {info['machine_name']}.")


def _remote_init_edit(console: _Console, info: dict[str, Any], *, transport: Any = None) -> None:
    config = _base_config(info)
    machine = str(info.get("machine_name") or "that machine")
    current = str(config.get("service_url") or "")
    typed = console.ask(
        f"Where does your service run on {machine}? [{current}]: " if current else f"Where does your service run on {machine}? "
    ).strip() or current
    if typed:
        config["service_url"] = typed
    lightning = console.ask("Lightning Address (Enter to keep the saved one): ").strip()
    _save_config(info, config, "Edited paywall", transport=transport)
    info["config"] = config
    if lightning:
        machines.keyed(
            info["api_url"],
            "POST",
            "/v1/client/payee",
            key=info["key"],
            transport=transport,
            json_body={"lightning_address": lightning},
        )
    print_saved_notice(console, info)
