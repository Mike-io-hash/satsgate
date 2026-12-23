"""Project Menu for an installation that lives on another machine."""

from __future__ import annotations

from typing import Any, TextIO

from satsgate import account_store, invocation, machines
from satsgate.closing import DASHBOARD_NAV_TEXT
from satsgate.context import require_account_key
from satsgate.coreapi import ApiError
from satsgate.init import DEFAULT_API, _Console
from satsgate.ui import Ui

REMOTE_ROWS = (
    ("status", "Check balance, free monthly quota, Lightning Address, and stored config."),
    ("price", "See routes and change their prices (saved in Satsgate)."),
    ("service-url", "Change service address"),
    ("rename", "Rename this project"),
)


def _config_mode(config: dict[str, Any] | None) -> tuple[str, str]:
    if not isinstance(config, dict):
        return "proxy", "api"
    return str(config.get("mode") or "proxy"), str(config.get("kind") or "api")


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
    last_seen = None
    if machine_id is not None:
        machine_status, machine_body = machines.keyed(
            api_url, "GET", f"/v1/machines/{int(machine_id)}", key=key, transport=transport
        )
        if machine_status < 400:
            last_seen = machine_body.get("last_seen_at")
            machine_name = str(machine_body.get("name") or machine_name)
    config = config_body.get("config") if isinstance(config_body.get("config"), dict) else None
    mode, kind = _config_mode(config)
    return {
        "installation_id": int(installation_id),
        "project": str((installation or {}).get("project") or "project"),
        "machine_id": machine_id,
        "machine_name": machine_name,
        "last_seen_at": last_seen,
        "config": config,
        "revision": config_body.get("revision"),
        "mode": mode,
        "kind": kind,
        "changes": changes,
        "key": key,
        "api_url": api_url,
    }


def _header_lines(info: dict[str, Any]) -> tuple[str, str, str | None]:
    title = f"PROJECT MENU · {info['project']} · {info['machine_name']}"
    seen = info.get("last_seen_at")
    if seen:
        subtitle = f"Mode {account_store.mode_label(info['mode'], info['kind'])} · remote machine (last seen {machines.relative_when(seen)})"
    else:
        subtitle = f"Mode {account_store.mode_label(info['mode'], info['kind'])} · remote machine"
    change = machines.last_change_line(info.get("changes") or [])
    return title, subtitle, change


def render_remote(ui: Ui, info: dict[str, Any]) -> list[str]:
    prefix = invocation.cli()
    title, subtitle, change = _header_lines(info)
    rows: list[str] = []
    rows.extend(ui.banner(title, subtitle, tone="cyan"))
    if change:
        rows.append(change)
    rows.append("")
    service = ""
    config = info.get("config") if isinstance(info.get("config"), dict) else {}
    if isinstance(config, dict) and config.get("service_url"):
        service = f" [{config.get('service_url')}]"
    lines = [
        f"1) {prefix} status",
        "    Check balance, free monthly quota, Lightning Address, and stored config.",
        f"2) {prefix} price",
        "    See routes and change their prices (saved in Satsgate).",
        "3) service-url",
        f"    Change service address{service}",
        "4) rename",
        "    Rename this project",
    ]
    rows.extend(ui.card("Project", lines, tone="cyan"))
    rows.append("")
    start = "uvx satsgate-proxy --config satsgate-proxy.yaml"
    if info.get("mode") == "protect" or info.get("mode") == "sdk":
        start = "start your app"
    elif info.get("mode") == "gate":
        start = "the hosted gate already reads Satsgate"
    local_lines = [
        f"  Start proxy:   {start}" if info.get("mode") == "proxy" else f"  Start:         {start}",
        f"  Update CLI:    {prefix} update",
        f"  Deploy files:  {prefix} init --target fly",
    ]
    rows.extend(ui.card(f"Run on {info['machine_name']}", local_lines, tone="cyan"))
    rows.append("")
    rows.extend(ui.mini_card(DASHBOARD_NAV_TEXT, tone="orange"))
    return rows


def plain_remote(info: dict[str, Any]) -> list[str]:
    prefix = invocation.cli()
    title, subtitle, change = _header_lines(info)
    lines = [title, subtitle]
    if change:
        lines.append(change)
    lines.append("")
    config = info.get("config") if isinstance(info.get("config"), dict) else {}
    service = f" [{config.get('service_url')}]" if isinstance(config, dict) and config.get("service_url") else ""
    lines.extend(
        [
            f"  1) {prefix} status",
            "      Check balance, free monthly quota, Lightning Address, and stored config.",
            f"  2) {prefix} price",
            "      See routes and change their prices (saved in Satsgate).",
            "  3) service-url",
            f"      Change service address{service}",
            "  4) rename",
            "      Rename this project",
            "",
            f"Run on {info['machine_name']}",
            "  Start proxy:   uvx satsgate-proxy --config satsgate-proxy.yaml",
            f"  Update CLI:    {prefix} update",
            f"  Deploy files:  {prefix} init --target fly",
            "",
            f"  {DASHBOARD_NAV_TEXT}",
        ]
    )
    return lines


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
    return body


def _print_saved(console: _Console, info: dict[str, Any], saved_message: str) -> None:
    console.say(saved_message)
    notice = machines.remote_saved_notice(str(info["machine_name"]), str(info["mode"]))
    if notice:
        console.say(notice)


def remote_project_screen(
    installation_id: int,
    *,
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    transport: Any = None,
    api_url: str | None = None,
) -> Any:
    from satsgate.navigation import Exit, Goto

    console = _Console(stdin, stdout, stderr, human=True, ui=Ui.for_streams(stdout, stderr, human=True))
    url = (api_url or DEFAULT_API).strip()
    try:
        machines.maybe_register_existing(url, transport=transport)
        info = load_remote(installation_id, api_url=url, transport=transport)
    except Exception as exc:
        console.show_error(str(getattr(exc, "message", exc)))
        return Exit(3)
    ui = console.ui
    raw = console._raw(stdout)
    while True:
        if ui.rich:
            raw.write("\n".join(render_remote(ui, info)) + "\n")
        else:
            stdout.write("\n".join(plain_remote(info)) + "\n")
        stderr.write(ui.prompt("Choose an option (1-4, d for Dashboard, Enter to exit): "))
        stderr.flush()
        try:
            answer = stdin.readline()
        except KeyboardInterrupt:
            stdout.write("\n")
            return Exit(0)
        if not answer:
            return Exit(0)
        picked = answer.strip().lower()
        if picked in {"", "q", "quit"}:
            return Exit(0)
        if picked in {"d", "dashboard"}:
            return Goto("dashboard")
        if picked in {"1", "status"}:
            config = info.get("config") or {}
            console.say(f"Stored config for {info['project']} on {info['machine_name']}:")
            console.say(str(config))
            change = machines.last_change_line(info.get("changes") or [])
            if change:
                console.say(change)
            continue
        if picked in {"2", "price"}:
            target = console.ask("Route or tool: ").strip()
            price = console.ask("Price in sats, or free: ").strip()
            config = dict(info.get("config") or {})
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
            config.setdefault("schema", 1)
            config.setdefault("mode", info["mode"])
            config.setdefault("kind", info["kind"])
            config.setdefault("usdc", "off")
            config.setdefault("detection", "ok")
            try:
                saved = _save_config(info, config, f"{sats} sats on {target}", transport=transport)
            except (ApiError, ValueError) as exc:
                console.show_error(str(getattr(exc, "message", exc)))
                continue
            info["config"] = config
            info["revision"] = saved.get("revision", info.get("revision"))
            _print_saved(console, info, "Saved.")
            continue
        if picked in {"3", "service-url"}:
            typed = console.ask("Service address: ").strip()
            config = dict(info.get("config") or {})
            config["service_url"] = typed or None
            config.setdefault("schema", 1)
            config.setdefault("mode", info["mode"])
            config.setdefault("kind", info["kind"])
            config.setdefault("usdc", "off")
            config.setdefault("routes", [])
            config.setdefault("detection", "ok")
            try:
                saved = _save_config(info, config, f"service_url {typed}", transport=transport)
            except ApiError as exc:
                console.show_error(exc.message)
                continue
            info["config"] = config
            info["revision"] = saved.get("revision", info.get("revision"))
            _print_saved(console, info, "Saved.")
            continue
        if picked in {"4", "rename"}:
            typed = console.ask("Project name: ").strip()
            if not typed:
                continue
            status, body = machines.keyed(
                info["api_url"],
                "PATCH",
                f"/v1/projects/{info['project']}",
                key=info["key"],
                transport=transport,
                json_body={"name": typed},
            )
            if status >= 400:
                console.show_error(machines.error_detail(body, "Could not rename that project."))
                continue
            mapping = account_store.read_projects()
            if info["project"] in mapping:
                folder = mapping.pop(info["project"])
                mapping[typed] = folder
                account_store.write_projects(mapping)
            info["project"] = typed
            _print_saved(console, info, "Saved.")
            continue
        note = "! That is not an option. Type 1-4, or d for the Satsgate Dashboard."
        if ui.rich:
            raw.write("\n".join(ui.line(note)) + "\n")
        else:
            stdout.write(note + "\n")
