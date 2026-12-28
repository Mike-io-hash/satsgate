"""`satsgate price`: show or change what a route or tool costs, in the file init wrote. No network, no account.

One command for proxy, protect and SDK. It edits the same table `init` wrote (satsgate-proxy.yaml or the prices file),
validates it with the rules `init` uses, and says exactly how to apply it. It never edits a file you changed by hand.
"""

from __future__ import annotations

import copy
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

import yaml

from satsgate import account_store, invocation, liveprice
from satsgate.closing import emit_menu
from satsgate.envelope import finish
from satsgate.ui import Ui
from satsgate import catalog as price_table
from satsgate import cloudflare_target as cf_deploy
from satsgate import files, fly as fly_deploy, modes
from satsgate.init import (
    _Console,
    _tty,
    start_command,
)

_ADD = "price"
LIVE_SAVED = "Saved. The change applies automatically (no restart needed)."


def _project_key(root: Path) -> str | None:
    path = root / ".env"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("SATSGATE_API_KEY="):
            value = line.split("=", 1)[1].strip().strip("'\"")
            if value.startswith("sgp_"):
                return value
    return None


def _version_tuple(value: str) -> tuple[int, ...]:
    parts = []
    for piece in value.split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def _proxy_applies_live(target: _Target) -> bool | None:
    """True when the local proxy applies live or is not running. False for an older proxy. None if unknown."""
    try:
        data = yaml.safe_load(target.path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    server = data.get("server") if isinstance(data, dict) and isinstance(data.get("server"), dict) else {}
    host = str(server.get("host") or "127.0.0.1")
    if host not in {"127.0.0.1", "localhost", "::1"}:
        return None
    try:
        port = int(server.get("port") or 8080)
    except (TypeError, ValueError):
        return None
    import httpx

    url = f"http://{host}:{port}/healthz"
    try:
        with httpx.Client(timeout=1.5) as http:
            response = http.get(url)
    except httpx.HTTPError:
        return True
    if response.status_code >= 400:
        return True
    try:
        body = response.json()
    except ValueError:
        return None
    version = str(body.get("version") or "") if isinstance(body, dict) else ""
    if not version:
        return None
    return _version_tuple(version) >= (0, 22, 0)


def _reported_apply(root: Path, transport: Any) -> bool | None:
    try:
        from satsgate.coreurl import resolve_core_url
        from satsgate.machine_store import read_machine, read_session_key
        from satsgate import machines

        machine = read_machine()
        if not machine or machine.get("id") is None:
            return None
        key = read_session_key() or account_store.read_account_key()
        if not key:
            return None
        installation = machines._installation_id_for(
            resolve_core_url(),
            key,
            project=root.name,
            machine_id=int(machine["id"]),
            transport=transport,
        )
        status, body = machines.keyed(
            resolve_core_url(),
            "GET",
            f"/v1/machines/{int(machine['id'])}",
            key=key,
            transport=transport,
        )
        if status >= 400:
            return None
        for item in body.get("installations") or []:
            if not isinstance(item, dict):
                continue
            if installation is not None and int(item.get("id") or 0) != int(installation):
                continue
            if installation is None and str(item.get("project") or "") != root.name:
                continue
            return item.get("last_applied_revision") is not None
        return None
    except Exception:
        return None


def _applies_live(target: _Target, root: Path, transport: Any) -> bool:
    if target.restart == cf_deploy.DEPLOY or str(target.restart).startswith(str(cf_deploy.DEPLOY)):
        return False
    if _project_key(root) is None:
        return False
    if target.mode == "proxy":
        return _proxy_applies_live(target) is True
    # Current protect and SDK apps with a project key poll Satsgate and apply saved prices live.
    reported = _reported_apply(root, transport)
    return reported is not False


@dataclass
class PriceOptions:
    changes: list[tuple[str, int | str | None]] = field(default_factory=list)
    default: int | str | None = None
    json_mode: bool = False
    config: str = "satsgate-proxy.yaml"
    prices: str | None = None
    dry_run: bool = False
    cwd: Path | None = None
    # A TARGET=PRICE that does not parse, with --json: the agent gets the JSON object (bad_price, exit 2), not argparse text.
    usage_error: str | None = None


class _Stop(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        exit_code: int,
        status: str,
        fix: str | None = None,
        file: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code, self.message, self.exit_code, self.status, self.fix, self.file = (
            code,
            message,
            exit_code,
            status,
            fix,
            file,
        )


def parse_change(value: str) -> tuple[str, int | str | None]:
    """`TARGET=SATS`, `TARGET=free`, `TARGET=remove`. Raises CatalogError with an example."""
    target, sep, raw = value.rpartition("=")
    if not sep or not target.strip():
        raise price_table.CatalogError(
            f"{value}: use TARGET=SATS, TARGET=free or TARGET=remove, for example /weather=15 or deep_search=25."
        )
    target = target.strip()
    target = price_table.check_route(target) if target.startswith("/") else price_table.check_tool(target)
    if raw.strip().lower() == "remove":
        return target, None
    return target, price_table.parse_price(raw)


@dataclass
class _Target:
    mode: str
    kind: str
    path: Path
    table: price_table.Catalog
    write: Any  # callable(table) -> str, the new file text
    restart: str
    label: str | None = None  # the file as printed, when it is not in this folder (src/ on Cloudflare)


def _locate(root: Path, options: PriceOptions) -> _Target:
    recorded = modes.read_mode(root, options.config)
    prices_name = options.prices or (recorded or {}).get("prices_file")
    mode = (recorded or {}).get("mode")
    if options.prices or mode in {"protect", "sdk"}:
        name = prices_name or modes.PRICES_FILE
        path = root / name
        if path.is_symlink():
            raise _Stop(
                "symlink_refused",
                f"{name} is a symlink. Replace it with a regular file.",
                3,
                "symlink_refused",
                file=name,
            )
        loaded, raw, problem = modes.load_prices(root, name)
        if loaded is None or raw is None:
            raise _Stop(
                "prices_file_invalid" if path.exists() else "no_prices",
                problem or f"{name} was not found.",
                3,
                "file_invalid" if path.exists() else "not_set_up",
                fix=None if path.exists() else f"satsgate init --mode {mode or 'protect'}",
                file=name,
            )
        table = price_table.from_prices(raw)
        sdk = mode == "sdk"
        # Deployed with init --target fly: older versions still need a deploy; current apps apply live.
        on_fly = modes.recorded_target(root) == "fly" and (root / "fly.toml").is_file()
        # Deployed with init --target cloudflare: the prices file is uploaded with the Worker, so it takes a deploy.
        on_cloudflare = modes.recorded_target(root) == "cloudflare" and cf_deploy.written_by_init(root)
        return _Target(
            mode="sdk" if sdk else "protect",
            kind=table.kind,
            path=path,
            table=table,
            write=lambda t: json.dumps(modes.prices_document(t), indent=2) + "\n",
            restart=(
                fly_deploy.APP_DEPLOY
                if on_fly
                else cf_deploy.DEPLOY
                if on_cloudflare
                else "Restart your code to apply it."
                if sdk
                else f"Restart your app to apply it, for example: {modes.start_mcp() if table.kind == 'mcp' else modes.start_protect()}"
            ),
            label=name if on_cloudflare else None,
        )
    path = root / options.config
    if path.is_symlink():
        raise _Stop(
            "symlink_refused",
            f"{path.name} is a symlink. Replace it with a regular file.",
            3,
            "symlink_refused",
            file=path.name,
        )
    if not path.exists():
        if account_store.is_home(root) and not account_store.is_project(root):
            from satsgate.context import optional_account_key

            prefix = invocation.cli()
            if optional_account_key():
                message = (
                    "! You are in your home folder, not inside a project folder.\n"
                    "To pick a project, open the SATSGATE DASHBOARD:\n"
                    f"  {prefix}\n"
                    "Or, on the machine where your project lives, open your project folder and run init to add a new project:\n"
                    "  cd your-project-folder\n"
                    f"  {prefix} init"
                )
            else:
                message = (
                    "! You are in your home folder, not inside a project folder.\n"
                    "On the machine where your project lives, open your project folder and run init first:\n"
                    "  cd your-project-folder\n"
                    f"  {prefix} init"
                )
            raise _Stop(
                "no_config",
                message,
                3,
                "not_set_up",
                fix=f"On the machine where your project lives, open your project folder and run {prefix} price --json (or pass --project <name>).",
                file=path.name,
            )
        raise _Stop(
            "no_config",
            f"No prices found in this folder: there is no {options.config} and no prices file.",
            3,
            "not_set_up",
            fix="satsgate init",
            file=path.name,
        )
    text = files.read_text(path)
    try:
        data = yaml.safe_load(text)
        table = price_table.from_yaml(data) if isinstance(data, dict) and price_table.owned(text) else None
    except (yaml.YAMLError, AttributeError, KeyError, TypeError, ValueError):
        table, data = None, None
    if table is None or not isinstance(data, dict):
        raise _Stop(
            "config_edited",
            f"{path.name} was edited by hand, so satsgate price will not rewrite it. "
            "Change the price_sats of the route in the file, then restart the proxy. "
            "(To let satsgate price manage the table again, move the file aside and run satsgate init.)",
            3,
            "config_edited",
            file=path.name,
        )
    core = data.get("core") or {}
    upstream = (data.get("upstream") or {}).get("base_url") or ""
    public_base = (data.get("server") or {}).get("public_base") or ""
    mcp_path = data["routes"][0].get("path") if table.kind == "mcp" else "/mcp"
    fly_text = ""
    fly_path = root / "fly.toml"
    if fly_path.is_file() and not fly_path.is_symlink():
        try:
            fly_text = fly_path.read_text(encoding="utf-8")
        except OSError:
            fly_text = ""
    on_fly = fly_text.startswith(fly_deploy.MARKER) and fly_deploy.written_by_init(fly_text)
    restart_compose = (root / "docker-compose.satsgate.yml").exists()

    def write(t: price_table.Catalog) -> str:
        return price_table.render(
            t,
            api_url=str(core.get("base_url")),
            upstream=str(upstream),
            public_base=str(public_base),
            config=path.name,
            start=start_command(path.name),
            mcp_path=str(mcp_path),
        )

    return _Target(
        mode="proxy",
        kind=table.kind,
        path=path,
        table=table,
        write=write,
        restart=(
            "fly deploy --ha=false"
            if on_fly
            else "Restart the proxy to apply it: docker compose -f docker-compose.satsgate.yml restart"
            if restart_compose
            else f"Stop the proxy and start it again to apply it: {start_command(path.name)}"
        ),
    )


def _effective_map(table: price_table.Catalog) -> dict[str, int | str]:
    return {row.target: price_table.effective(table, row) for row in table.rows}


def _apply(table: price_table.Catalog, options: PriceOptions) -> tuple[list[dict[str, Any]], list[str]]:
    """Apply the command's changes. Removal deletes the row. `--default` pins inherited rows first.

    Returns the change list and the pinned target names, in table order.
    """
    before = _effective_map(table)
    named = {target for target, _price in options.changes}
    pinned: list[str] = []
    if options.default is not None:
        for row in list(table.rows):
            if row.target == table.default_target or row.target in named:
                continue
            if row.price is None and row.source in {"detected", "kept"}:
                row.price = price_table.effective(table, row)
                pinned.append(row.target)
    changes = list(options.changes)
    if options.default is not None:
        changes.append((table.default_target, options.default))
    for target, price in changes:
        if price is None:
            price_table.apply_change(table, target, None, source="remove", drop=True)
        else:
            price_table.apply_change(table, target, price, source=_ADD)
    price_table.validate(table)
    after = _effective_map(table)
    inherited = after.get(table.default_target, before.get(table.default_target))
    out: list[dict[str, Any]] = []
    for target in list(dict.fromkeys([t for t, _ in changes])):
        row = table.find(target)
        key = row.target if row is not None else target
        was = before.get(key, before.get(table.default_target))
        now = after.get(key, inherited)
        item: dict[str, Any] = {"target": key, "before": was, "after": now}
        if row is None and any(changed == target and price is None for changed, price in changes):
            item["removed"] = True
        out.append(item)
    return out, pinned


def _text(value: int | str | None) -> str:
    if value is None:
        return "not listed"
    return "free" if value == "free" else f"{value} sats"


def _editor_lines(before: price_table.Catalog, after: price_table.Catalog) -> list[dict[str, Any]]:
    """One item per row whose price changed, in the same shape `satsgate price` prints."""
    after_rows = {row.target: row for row in after.rows}
    before_price = _effective_map(before)
    after_price = _effective_map(after)
    inherited = after_price.get(after.default_target, before_price.get(before.default_target))
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in before.rows:
        seen.add(row.target)
        was = before_price.get(row.target)
        if row.target not in after_rows:
            now = inherited
            items.append({"target": row.target, "before": was, "after": now, "removed": True})
            continue
        if after_rows[row.target].price != row.price and was != after_price.get(row.target):
            items.append({"target": row.target, "before": was, "after": after_price.get(row.target)})
    for row in after.rows:
        if row.target in seen:
            continue
        was = before_price.get(row.target, before_price.get(before.default_target))
        now = after_price.get(row.target)
        if was != now:
            items.append({"target": row.target, "before": was, "after": now})
    return items


def _change_text(item: dict[str, Any]) -> str | None:
    label = item["target"]
    if item.get("removed") and item["before"] == item["after"]:
        return None
    if item["before"] != item["after"]:
        return f"{label}: {_text(item['before'])} -> {_text(item['after'])}"
    return f"{label}: already {_text(item['after'])}, nothing to change."


def _wants_editor(options: PriceOptions, stdout: TextIO, stdin: TextIO) -> bool:
    return (
        not options.changes
        and options.default is None
        and not options.dry_run
        and not options.json_mode
        and _tty(stdout)
        and _tty(stdin)
    )


def _paint_price_table(console: _Console, table: list[str]) -> list[str]:
    painted = []
    for line in table:
        if "USDC on Base:" in line:
            prefix, _, value = line.partition("USDC on Base:")
            value = value.strip()
            color = "green" if value == "on" else ("red" if value == "off" else "cyan")
            painted.append(prefix + console.ui.paint("cyan", "USDC on Base:") + " " + console.ui.paint(color, value))
        else:
            painted.append(line)
    return painted


def _account_wallet_connected(*, transport: Any = None) -> bool:
    """True when the account already has a verified USDC wallet."""
    try:
        from satsgate.coreurl import resolve_core_url
        from satsgate.init import _lookup_client
        from satsgate.machine_store import read_session_key

        key = read_session_key() or account_store.read_account_key()
        if not key:
            return False
        info = _lookup_client(resolve_core_url(), key, transport)
        return bool(info and info.get("payee_evm_verified"))
    except Exception:
        return False


def _upload_local_config(root: Path, *, transport: Any = None) -> None:
    """Upload this folder's config so a remote Project Menu and live sync see the change."""
    try:
        from satsgate.coreurl import resolve_core_url
        from satsgate.machine_store import read_session_key
        from satsgate.machines import store_project_config

        key = read_session_key() or account_store.read_account_key()
        if not key:
            return
        store_project_config(resolve_core_url(), key, root, transport=transport)
    except Exception:
        return


def _review_prices(target: _Target, console: _Console, stdin: TextIO, file_name: str, *, transport: Any = None) -> int:
    """Bare `satsgate price` on a terminal: the same editor as init, then save on Enter."""
    header = f"Prices in {file_name} ({target.mode}, {'MCP tools' if target.kind == 'mcp' else 'HTTP routes'}):"
    before = copy.deepcopy(target.table)
    can_toggle = target.table.usdc in {"live", "test"} or _account_wallet_connected(transport=transport)
    console.say(header)
    if target.kind == "mcp":
        tools = [row for row in target.table.rows if row.target != target.table.default_target]
        if not tools:
            console.say("No individual MCP tools have been detected yet.")
            console.say(
                "Make sure your MCP server and the Satsgate proxy are running, "
                "then run redetect (option 6) to load your tool list."
            )

    def ask(prompt: str) -> str:
        line = console.ask(prompt)
        if line == "":
            raise EOFError
        return line

    try:
        price_table.review(
            target.table,
            ask,
            console.say,
            can_toggle_usdc=can_toggle,
            usdc_on_mode=target.table.usdc if target.table.usdc in {"live", "test"} else "live",
            ui=console.ui,
        )
    except (KeyboardInterrupt, EOFError):
        console.say("Stopped. Nothing was changed.")
        emit_menu(console)
        return 130
    if target.write(before) == target.write(target.table):
        console.say(f"No changes. {file_name} was not changed.")
        emit_menu(console)
        return 0
    try:
        files.atomic_write(target.path, target.write(target.table), mode=0o644)
        from satsgate.syncstate import record_digest

        record_digest(target.path.parent, target.path)
    except files.FileRefusal as exc:
        console.show_error(str(exc))
        return 3
    changed_lines = [line for item in _editor_lines(before, target.table) if (line := _change_text(item))]
    if console.ui.rich and changed_lines:
        console._write(console.stdout, console.ui.card("Updated prices", changed_lines, tone="green"))
    else:
        for line in changed_lines:
            console.say(line)
    console.say(f"Saved in {file_name}.")
    _upload_local_config(target.path.parent)
    _warn_running(target, console, transport=None)
    if _applies_live(target, target.path.parent, None):
        console.say(LIVE_SAVED)
    else:
        command = target.restart
        console.say(
            f"Redeploy to apply it: {command}" if command.startswith(("fly deploy ", cf_deploy.DEPLOY)) else command
        )
    emit_menu(console)
    return 0


def run_price(
    options: PriceOptions,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    stdin: TextIO | None = None,
    transport: Any = None,
) -> int:
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    stdin = stdin if stdin is not None else sys.stdin
    stdout, stderr = invocation.wrap(stdout), invocation.wrap(stderr)
    human = _tty(stdout) and not options.json_mode
    console = _Console(stdin, stdout, stderr, human=human, ui=Ui.for_streams(stdout, stderr, human=human))
    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
    if human and account_store.is_project(root):
        try:
            header = account_store.project_header(root, account_store.read_account_key())
        except files.FileRefusal:
            header = None
        if header:
            console.say(header)
    pinned: list[str] = []
    if options.prices is None and (modes.read_mode(root, options.config) or {}).get("mode") == "gate":
        from satsgate import gate_price

        return gate_price.run(options, root, console, human=human, stdout=stdout, transport=transport)
    body: dict[str, Any] = {
        "schema_version": 1,
        "ok": False,
        "status": "failed",
        "exit_code": 1,
        "mode": None,
        "kind": None,
        "file": None,
        "changes": [],
        "catalog": None,
        "restart_required": False,
        "restart_command": None,
        "next_steps": [],
        "error": None,
    }
    try:
        if options.usage_error is not None:
            raise _Stop("bad_price", options.usage_error, 2, "usage")
        target = _locate(root, options)
        body.update(mode=target.mode, kind=target.kind, file=target.label or target.path.name)
        wants_change = bool(options.changes) or options.default is not None
        unknown = _undetected_routes(target.table, options.changes) if wants_change else []
        if wants_change:
            try:
                body["changes"], pinned = _apply(target.table, options)
            except price_table.CatalogError as exc:
                raise _Stop("bad_price", str(exc), 2, "usage", file=target.path.name) from None
            text = target.write(target.table)
            changed = any(item["before"] != item["after"] or item.get("removed") for item in body["changes"])
            if changed and not options.dry_run:
                files.atomic_write(target.path, text, mode=0o644)
                from satsgate.syncstate import record_digest

                record_digest(root, target.path)
                _upload_local_config(root, transport=transport)
            body["status"] = "unchanged" if not changed else ("dry_run" if options.dry_run else "updated")
            live = changed and not options.dry_run and _applies_live(target, root, transport)
            body["restart_required"] = changed and not options.dry_run and not live
            if body["restart_required"]:
                body["restart_command"] = target.restart
                body["next_steps"] = [target.restart]
            elif live:
                body["restart_command"] = None
                body["next_steps"] = []
        else:
            body["status"] = "shown"
        body["catalog"] = price_table.to_json(target.table)
        body.update(ok=True, exit_code=0)
        if unknown:
            warnings = body.setdefault("warnings", [])
            if "route_not_detected" not in warnings:
                warnings.append("route_not_detected")
            body["_route_notes"] = unknown
        if body["exit_code"] == 0 and target.mode == "proxy" and wants_change and not options.dry_run:
            _note_price_restart(body, target, transport)
    except _Stop as stop:
        body.update(status=stop.status, exit_code=stop.exit_code)
        if body["file"] is None and stop.file:
            body["file"] = stop.file
        elif body["file"] is None and stop.code in {"config_edited", "prices_file_invalid", "symlink_refused"}:
            body["file"] = options.prices or options.config
        body["error"] = {"code": stop.code, "message": stop.message}
        if stop.fix:
            body["error"]["fix"] = stop.fix
            body["next_steps"] = [stop.fix]
    except files.FileRefusal as exc:
        body.update(status=exc.code, exit_code=3)
        body["error"] = {"code": exc.code, "message": str(exc)}
    finish(body)
    if body["status"] == "unchanged":
        pinned = []
    if options.default is not None and body["exit_code"] == 0:
        body["pinned"] = pinned
    route_notes = body.pop("_route_notes", None) or []
    restart_note = body.pop("_restart_note", None)
    if not human:
        stdout.write(json.dumps(body) + "\n")
        return int(body["exit_code"])
    if body["error"]:
        message = str(body["error"]["message"])
        fix = body["error"].get("fix")
        if fix and "\n" not in message:
            message = f"{message} Run: {fix}"
        console.show_error(message)
        return int(body["exit_code"])
    if body["status"] == "shown" and _wants_editor(options, stdout, stdin):
        return _review_prices(target, console, stdin, str(body["file"]), transport=transport)
    changed = []
    for item in body["changes"]:
        label = item["target"]
        if item.get("removed") and item["before"] == item["after"]:
            continue
        if item["before"] != item["after"]:
            changed.append(f"{label}: {_text(item['before'])} -> {_text(item['after'])}")
        else:
            changed.append(f"{label}: already {_text(item['after'])}, nothing to change.")
    if body["status"] == "updated" and console.ui.rich and changed:
        console._write(console.stdout, console.ui.card("Updated prices", changed, tone="green"))
    else:
        for line in changed:
            console.say(line)
    if body["status"] == "updated":
        console.say(f"Saved in {body['file']}.")
    elif body["status"] == "dry_run":
        console.say(f"Dry run: {body['file']} was not changed.")
    shown_lines = []
    if body["status"] in {"shown", "updated", "dry_run", "unchanged"}:
        shown_lines.append(f"Prices in {body['file']} ({body['mode']}, {'MCP tools' if body['kind'] == 'mcp' else 'HTTP routes'}):")
    table = price_table.table_lines(target.table)
    if console.ui.rich:
        painted = []
        for line in table:
            if "USDC on Base:" in line:
                prefix, _, value = line.partition("USDC on Base:")
                value = value.strip()
                color = "green" if value == "on" else ("red" if value == "off" else "cyan")
                painted.append(prefix + console.ui.paint("cyan", "USDC on Base:") + " " + console.ui.paint(color, value))
            else:
                painted.append(line)
        if shown_lines:
            console._write(console.stdout, console.ui.card("Prices", shown_lines + painted, tone="cyan"))
        else:
            for line in painted:
                console.say(line)
    else:
        for line in shown_lines:
            console.say(line)
        for line in table:
            console.say(line)
    if pinned and options.default is not None:
        count = len(pinned)
        word = "route" if count == 1 else "routes"
        console.say(
            f"{count} listed {word} keep their price; only routes that are not listed now cost {options.default} sats."
        )
    if body["status"] == "updated" and not body["restart_required"] and body.get("restart_command") is None and _project_key(root):
        if _applies_live(target, root, transport):
            console.say(LIVE_SAVED)
    elif body["restart_required"]:
        command = body["restart_command"]
        console.say(
            f"Redeploy to apply it: {command}" if command.startswith(("fly deploy ", cf_deploy.DEPLOY)) else command
        )
    for route in route_notes:
        console.say(f"! {route} is not in the routes your API publishes. Saved anyway; check the spelling.")
    if restart_note:
        console.say(str(restart_note))
    emit_menu(console)
    return int(body["exit_code"])


def _known_route(target: str, pool: list[str]) -> bool:
    def covers(pattern: str, path: str) -> bool:
        if pattern == path:
            return True
        if pattern.endswith("/**"):
            prefix = pattern[:-3]
            return path == prefix or path.startswith(prefix + "/")
        return False

    return any(covers(target, item) or covers(item, target) for item in pool)


def _undetected_routes(table: price_table.Catalog, changes: list[tuple[str, int | str | None]]) -> list[str]:
    """Routes the user priced that the saved catalog never published. Empty when nothing was detected."""
    if table.kind != "api":
        return []
    pool = [
        row.target
        for row in table.rows
        if row.source not in {"default", "free_default"} and row.target != price_table.CATCH_ALL
    ]
    if not pool:
        return []
    missing: list[str] = []
    for target, price in changes:
        if price is None or not str(target).startswith("/"):
            continue
        if _known_route(str(target), pool):
            continue
        if str(target) not in missing:
            missing.append(str(target))
    return missing


def _note_price_restart(body: dict[str, Any], target: _Target, transport: Any) -> None:
    if transport is not None and not hasattr(transport, "health"):
        return
    try:
        data = yaml.safe_load(target.path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return
    server = data.get("server") if isinstance(data, dict) and isinstance(data.get("server"), dict) else {}
    host = str(server.get("host") or "127.0.0.1")
    port = int(server.get("port") or 8080)
    routes = []
    for row in target.table.rows:
        if row.target == price_table.CATCH_ALL or any(mark in row.target for mark in "*?["):
            continue
        value = price_table.effective(target.table, row)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            routes.append({"kind": "api", "path": row.target, "price_sats": value})
    health = None if transport is None else getattr(transport, "health")
    sentence = liveprice.note_mismatch(body.setdefault("warnings", []), routes, host, port, transport=health)
    if sentence:
        body["_restart_note"] = sentence


def _warn_running(target: _Target, console: _Console, transport: Any) -> None:
    holder: dict[str, Any] = {"warnings": []}
    _note_price_restart(holder, target, transport)
    if holder.get("_restart_note"):
        console.say(str(holder["_restart_note"]))
