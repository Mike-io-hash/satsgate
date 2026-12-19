"""`satsgate price` in a folder set up with `satsgate init --mode gate`: the prices live on the hosted gate.

A change is one call to the core. It applies at once: no file to edit by hand and nothing to restart.
satsgate-gate.json is rewritten so the receipt check on your server knows the paths it sells.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, TextIO

from satsgate import catalog as price_table
from satsgate import invocation
from satsgate.closing import emit_menu
from satsgate import gate as gate_flow


def _catalog(routes: dict[str, int]) -> list[dict[str, Any]]:
    return [
        {"target": path, "kind": "route", "path": path, "price_sats": sats, "free": False, "source": "gate", "usdc": False}
        for path, sats in sorted(routes.items())
    ]


def _text(value: int | None) -> str:
    return "not sold" if value is None else f"{value} sats"


def run(options: Any, root: Path, console: Any, *, human: bool, stdout: TextIO, transport: Any = None) -> int:
    from satsgate.init import DEFAULT_API

    body: dict[str, Any] = {
        "schema_version": 1,
        "ok": False,
        "status": "failed",
        "exit_code": 1,
        "mode": "gate",
        "kind": "api",
        "file": gate_flow.GATE_FILE,
        "changes": [],
        "catalog": None,
        "restart_required": False,
        "restart_command": None,
        "next_steps": [],
        "gate": None,
        "error": None,
    }
    api = None
    routes: dict[str, int] = {}
    try:
        if options.usage_error is not None:
            raise gate_flow.GateError("bad_price", options.usage_error, exit_code=2, status="usage")
        doc = gate_flow.read_gate_file(root)
        if doc is None:
            raise gate_flow.GateError(
                "no_config",
                f"{gate_flow.GATE_FILE} was not found in this folder, so satsgate price does not know the site.",
                status="not_set_up",
                fix="satsgate init --mode gate",
            )
        from satsgate.account_store import read_account_key, read_project_key

        key = read_account_key() or read_project_key(root)
        if not key:
            raise gate_flow.GateError(
                "no_account",
                "There is no saved account in .satsgate/account.env, so satsgate price cannot reach the site.",
                status="not_set_up",
                fix="satsgate init --mode gate",
            )
        if options.default is not None:
            raise gate_flow.GateError(
                "gate_no_default",
                "The hosted gate has no default price: it sells only the routes it lists. "
                "Price each route, or a group, for example satsgate price '/reports/**=20'.",
                exit_code=2,
                status="usage",
                fix="satsgate price '/reports/**=20'",
            )
        wanted: list[tuple[str, str, int | None]] = []
        for target, price in options.changes:
            if not target.startswith("/"):
                raise gate_flow.GateError(
                    "gate_api_only", "The hosted gate prices HTTP routes, not MCP tools.", exit_code=2, status="usage"
                )
            path = gate_flow.gate_path(target)
            if path is None:
                raise gate_flow.GateError(
                    "pattern_not_supported",
                    f"The hosted gate sells exact paths and /prefix/* groups, not {target}. Example: satsgate price '/reports/**=20'.",
                    exit_code=2,
                    status="usage",
                )
            wanted.append((target, path, None if price in (None, "free") else int(price)))
        api_url = (os.environ.get("SATSGATE_API_URL") or doc.get("api_url") or DEFAULT_API).strip()
        api = gate_flow.SitesApi(api_url, key, transport)
        slug = str(doc["site"])
        site = next((s for s in api.mine() if s.get("slug") == slug), None)
        if site is None:
            raise gate_flow.GateError(
                "site_not_found",
                f"The site {slug} is not on this account any more.",
                fix="satsgate init --mode gate",
            )
        current = {str(r["path"]): r for r in site.get("routes") or []}
        changed_set = False
        for target, path, sats in wanted:
            have = current.get(path)
            before = int(have["price_sats"]) if have and have.get("price_sats") else None
            body["changes"].append({"target": path, "before": before, "after": sats})
            if before == sats or options.dry_run:
                continue
            if sats is None:
                api.remove_route(slug, int(have["id"]))
                changed_set = True
            elif have is None:
                try:
                    api.add_route(slug, path, sats)
                except gate_flow.GateError as exc:
                    if exc.code == "route_limit":
                        raise gate_flow.GateError(
                            "route_limit",
                            f"The site {slug} already sells {len(current)} routes, the most a site can have. "
                            "Remove one with satsgate price /route=remove, or price a group such as '/reports/**=20'.",
                            fix="satsgate price /route=remove",
                        ) from None
                    raise
                changed_set = True
            else:
                api.set_price(slug, int(have["id"]), sats)
        fresh = next((s for s in api.mine() if s.get("slug") == slug), site)
        routes = {str(r["path"]): int(r["price_sats"]) for r in fresh.get("routes") or [] if r.get("price_sats")}
        if not options.dry_run and body["changes"]:
            document = {**doc, "routes": dict(sorted(routes.items()))}
            gate_flow.write_gate_file(root, document)
        live, reasons = gate_flow.activation_lines(fresh)
        body["gate"] = {"site": slug, "gate_url": fresh.get("gate_url"), "live": live}
        changed = any(c["before"] != c["after"] for c in body["changes"])
        body["status"] = "shown" if not wanted else ("unchanged" if not changed else ("dry_run" if options.dry_run else "updated"))
        if body["status"] == "updated":
            if live:
                body["next_steps"] = ["Live on the hosted gate now. Nothing to restart."]
            else:
                body["next_steps"] = ["Saved on the site. It goes live once the origin check passes."]
            if changed_set:
                body["next_steps"].append(
                    f"{gate_flow.GATE_FILE} lists the new set of paths. If your server runs from another copy of this folder, "
                    f"deploy {gate_flow.GATE_FILE} there; your server reads it again by itself."
                )
        body["catalog"] = _catalog(routes)
        body.update(ok=True, exit_code=0)
        if human and not wanted and not options.dry_run and getattr(console.stdin, "isatty", lambda: False)():
            return _edit_gate_prices(console, api, slug, routes, doc, root)
    except gate_flow.GateError as stop:
        body.update(ok=False, status=stop.status, exit_code=stop.exit_code)
        body["error"] = {"code": stop.code, "message": stop.message}
        if stop.fix:
            body["error"]["fix"] = stop.fix
            body["next_steps"] = [stop.fix]
    except price_table.CatalogError as exc:
        body.update(ok=False, status="usage", exit_code=2)
        body["error"] = {"code": "bad_price", "message": str(exc)}
    finally:
        if api is not None:
            api.close()
    body["menu_command"] = f"{invocation.cli()} help --json"
    if not human:
        stdout.write(json.dumps(body) + "\n")
        return int(body["exit_code"])
    if body["error"]:
        console.say(body["error"]["message"] + (f" Run: {body['error']['fix']}" if body["error"].get("fix") else ""))
        return int(body["exit_code"])
    for item in body["changes"]:
        if item["before"] != item["after"]:
            console.say(f"{item['target']}: {_text(item['before'])} -> {_text(item['after'])}")
        else:
            console.say(f"{item['target']}: already {_text(item['after'])}, nothing to change.")
    if body["status"] == "dry_run":
        console.say("Dry run: nothing was changed on the hosted gate.")
    gate = body["gate"]
    console.say(f"Prices on the hosted gate, site {gate['site']} ({'live' if gate['live'] else 'not live yet'}):")
    width = max([len(p) for p in routes] + [4])
    for path, sats in sorted(routes.items()):
        console.say(f"  {path.ljust(width)}  {sats} sats")
    console.say("  Paths not listed are not sold.")
    for step in body["next_steps"]:
        console.say(step)
    emit_menu(console)
    return int(body["exit_code"])


def _edit_gate_prices(console: Any, api: Any, slug: str, routes: dict[str, int], doc: dict, root: Path) -> int:
    """Bare `satsgate price` on a terminal in a hosted-gate folder."""
    table = price_table.new_catalog("api")
    for path, sats in sorted(routes.items()):
        price_table.apply_change(table, path, sats, source="edited")
    before = dict(routes)

    def ask(prompt: str) -> str:
        line = console.ask(prompt)
        if line == "":
            raise EOFError
        return line

    try:
        price_table.review(table, ask, console.say, can_toggle_usdc=False, ui=console.ui)
    except (KeyboardInterrupt, EOFError):
        console.say("Stopped. Nothing was changed.")
        emit_menu(console)
        return 130
    after: dict[str, int] = {}
    for row in table.rows:
        if row.target == price_table.CATCH_ALL or row.source == "free_default":
            continue
        value = price_table.effective(table, row)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            after[row.target] = value
    if after == before:
        console.say("No changes. Nothing was changed on the hosted gate.")
        emit_menu(console)
        return 0
    site = next((item for item in api.mine() if item.get("slug") == slug), None) or {}
    current = {str(item["path"]): item for item in site.get("routes") or [] if isinstance(item, dict)}
    for path, sats in after.items():
        have = current.get(path)
        if have is None:
            api.add_route(slug, path, sats)
        elif int(have.get("price_sats") or 0) != sats:
            api.set_price(slug, int(have["id"]), sats)
    for path, have in current.items():
        if path not in after and have.get("id") is not None:
            api.remove_route(slug, int(have["id"]))
    fresh = next((item for item in api.mine() if item.get("slug") == slug), site)
    saved = {str(item["path"]): int(item["price_sats"]) for item in fresh.get("routes") or [] if item.get("price_sats")}
    document = {**doc, "routes": dict(sorted(saved.items()))}
    gate_flow.write_gate_file(root, document)
    live, _reasons = gate_flow.activation_lines(fresh)
    console.say(f"Prices on the hosted gate, site {slug} ({'live' if live else 'not live yet'}):")
    for path, sats in sorted(saved.items()):
        console.say(f"  {path}  {sats} sats")
    console.say("Live on the hosted gate now. Nothing to restart." if live else "Saved on the site. It goes live once the origin check passes.")
    emit_menu(console)
    return 0
