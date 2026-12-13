"""`satsgate price`: show or change what a route or tool costs, in the file init wrote. No network, no account.

One command for proxy, protect and SDK. It edits the same table `init` wrote (satsgate-proxy.yaml or the prices file),
validates it with the rules `init` uses, and says exactly how to apply it. It never edits a file you changed by hand.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

import yaml

from satsgate import invocation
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
        # Deployed with init --target fly: the prices file is in the image, so it takes a deploy.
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
                else f"Restart your app to apply it, for example: {modes.START_MCP if table.kind == 'mcp' else modes.START_PROTECT}"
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


def run_price(
    options: PriceOptions,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    transport: Any = None,
) -> int:
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    stdout, stderr = invocation.wrap(stdout), invocation.wrap(stderr)
    human = _tty(stdout) and not options.json_mode
    console = _Console(sys.stdin, stdout, stderr, human=human, ui=Ui.for_streams(stdout, stderr, human=human))
    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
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
        if wants_change:
            try:
                body["changes"], pinned = _apply(target.table, options)
            except price_table.CatalogError as exc:
                raise _Stop("bad_price", str(exc), 2, "usage", file=target.path.name) from None
            text = target.write(target.table)
            changed = any(item["before"] != item["after"] or item.get("removed") for item in body["changes"])
            if changed and not options.dry_run:
                files.atomic_write(target.path, text, mode=0o644)
            body["status"] = "unchanged" if not changed else ("dry_run" if options.dry_run else "updated")
            body["restart_required"] = changed and not options.dry_run
            if body["restart_required"]:
                body["restart_command"] = target.restart
                body["next_steps"] = [target.restart]
        else:
            body["status"] = "shown"
        body["catalog"] = price_table.to_json(target.table)
        body.update(ok=True, exit_code=0)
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
    if not human:
        stdout.write(json.dumps(body) + "\n")
        return int(body["exit_code"])
    if body["error"]:
        console.show_error(body["error"]["message"] + (f" Run: {body['error']['fix']}" if body["error"].get("fix") else ""))
        return int(body["exit_code"])
    for item in body["changes"]:
        label = item["target"]
        if item.get("removed") and item["before"] == item["after"]:
            continue
        if item["before"] != item["after"]:
            console.say(f"{label}: {_text(item['before'])} -> {_text(item['after'])}")
        else:
            console.say(f"{label}: already {_text(item['after'])}, nothing to change.")
    if body["status"] == "updated":
        console.say(f"Saved in {body['file']}.")
    elif body["status"] == "dry_run":
        console.say(f"Dry run: {body['file']} was not changed.")
    if body["status"] in {"shown", "updated", "dry_run", "unchanged"}:
        console.say(f"Prices in {body['file']} ({body['mode']}, {'MCP tools' if body['kind'] == 'mcp' else 'HTTP routes'}):")
    for line in price_table.table_lines(target.table):
        console.say(line)
    if pinned and options.default is not None:
        count = len(pinned)
        word = "route" if count == 1 else "routes"
        console.say(
            f"{count} listed {word} keep their price; only routes that are not listed now cost {options.default} sats."
        )
    if body["restart_required"]:
        command = body["restart_command"]
        console.say(
            f"Redeploy to apply it: {command}" if command.startswith(("fly deploy ", cf_deploy.DEPLOY)) else command
        )
    return int(body["exit_code"])
