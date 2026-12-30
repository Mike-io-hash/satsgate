"""`satsgate status`: one screen with the account, the address check, the quota, and the local proxy.

It reads existing endpoints only. It never prints a key and never pays.
"""

from __future__ import annotations

import ipaddress
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import quote

import httpx
import yaml
from satsgate_proxy.config import key_fingerprint
from satsgate_sdk import SatsgateError

from satsgate import account_store, invocation, liveprice, projects_view
from satsgate.closing import emit_menu
from satsgate.envelope import finish
from satsgate.ui import Ui
from satsgate import files, guide, modes
from satsgate import terms as terms_flow
from satsgate.init import (
    _LAST_CHECK,
    DEFAULT_API,
    _client,
    _Console,
    _error_code,
    _quiet_http,
    _restore_http,
    _Run,
    _split_transport,
    _tty,
    key_preview,
    network_message,
    save_last_check,
    validate_api_url,
)

_CHECK_RESOURCE = "route:status-check"


@dataclass
class StatusOptions:
    api_url: str | None = None
    json_mode: bool = False
    config: str = "satsgate-proxy.yaml"
    check_address: bool = False
    cwd: Path | None = None
    accept_terms: bool = False
    # Set when the Project Menu asks for the global screen. Not a CLI flag.
    account_scope: bool = False


def _read_last_check(root: Path) -> dict[str, Any] | None:
    path = root / ".satsgate" / _LAST_CHECK
    if not path.exists() or path.is_symlink():
        return None
    try:
        data = json.loads(files.read_text(path))
    except (ValueError, files.FileRefusal):
        return None
    return data if isinstance(data, dict) else None


def _yaml_summary(root: Path, config: str) -> dict[str, Any] | None:
    path = Path(config)
    if not path.is_absolute():
        path = root / path
    if not path.exists() or path.is_symlink():
        return None
    try:
        data = yaml.safe_load(files.read_text(path))
    except (yaml.YAMLError, files.FileRefusal):
        return {"config": config, "readable": False}
    if not isinstance(data, dict):
        return {"config": config, "readable": False}
    server = data.get("server") if isinstance(data.get("server"), dict) else {}
    host = str(server.get("host") or "127.0.0.1")
    port = server.get("port") or 8080
    routes = []
    seen_paths: set[str] = set()
    seen_names: set[str] = set()
    from satsgate.catalog import to_glob

    for item in data.get("routes") or []:
        if not isinstance(item, dict):
            continue
        raw_path = str(item.get("path") or "")
        path = to_glob(raw_path) if raw_path.startswith("/") else raw_path
        name = str(item.get("name") or "")
        if path in seen_paths or (name and name in seen_names):
            # Keep the latest duplicate: drop the earlier copy.
            routes = [row for row in routes if row.get("path") != path and row.get("name") != name]
        seen_paths.add(path)
        if name:
            seen_names.add(name)
        entry: dict[str, Any] = {"name": item.get("name"), "path": path or item.get("path"), "usdc": bool(item.get("x402"))}
        if item.get("x402"):
            entry["usdc_mode"] = str(item.get("x402_mode") or "test")
        if isinstance(item.get("mcp"), dict):
            tools = item["mcp"].get("tools") if isinstance(item["mcp"].get("tools"), dict) else {}
            entry["kind"] = "mcp"
            entry["tools"] = {
                str(name): value.get("price_sats") for name, value in tools.items() if isinstance(value, dict)
            }
            default = item["mcp"].get("default")
            entry["default"] = default.get("price_sats") if isinstance(default, dict) else "free"
            entry["free_tools"] = [str(name) for name, value in tools.items() if value == "free"]
        else:
            entry["kind"] = "api"
            entry["price_sats"] = item.get("price_sats")
        routes.append(entry)
    free = [to_glob(str(item)) if str(item).startswith("/") else str(item) for item in data.get("free_paths") or []]
    public_base = str(server.get("public_base") or "")
    return {
        "config": config,
        "readable": True,
        "host": host,
        "port": port,
        "routes": routes,
        "free_paths": free,
        "public_base": public_base,
    }


def _local_target(host: str) -> str | None:
    """Where to reach a proxy that listens on `host` from this machine. None when it is not local."""
    if host == "localhost":
        return "127.0.0.1"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    if address.is_unspecified:
        return "127.0.0.1" if address.version == 4 else "::1"
    return host if address.is_loopback else None


def _proxy_health(summary: dict[str, Any] | None, transport: Any) -> dict[str, Any] | None:
    if summary is None or not summary.get("readable"):
        return None
    host = str(summary["host"])
    out: dict[str, Any] = {"listen": f"{host}:{summary['port']}", "running": None, "version": None}
    target = _local_target(host)
    if target is None:
        return out
    url_host = f"[{target}]" if ":" in target else target
    try:
        with httpx.Client(timeout=1.0, transport=transport) as http:
            response = http.get(f"http://{url_host}:{summary['port']}/healthz")
        body = response.json()
        out["running"] = response.status_code == 200 and body.get("component") == "satsgate-proxy"
        out["version"] = body.get("version") if out["running"] else None
    except (httpx.HTTPError, ValueError, AttributeError):
        out["running"] = False
    return out


def _prices_block(root: Path, name: str | None, warnings: list[str]) -> dict[str, Any]:
    prices, raw, problem = modes.load_prices(root, name)
    file_name = name or modes.PRICES_FILE
    if prices is None or raw is None:
        warnings.append("prices_file_unreadable")
        return {"file": file_name, "readable": False, "problem": problem}
    usdc = str(raw.get("usdc") or "off")
    return {
        "file": file_name,
        "readable": True,
        "summary": modes.prices_summary(prices, file_name, usdc),
        "default_sats": raw.get("default_sats", 0),
        "prices": raw.get("prices") or {},
        "free": raw.get("free") if raw.get("free") is not None else list(prices.free),
        "usdc": usdc,
    }


def _live_check(api_url: str, key: str, transport: Any) -> bool | None:
    """Mint one unpaid challenge with the account key and read its status once. Nothing is paid or debited."""
    client = _client(api_url, key, transport)
    try:
        challenge = client.paywall_challenge(resource=_CHECK_RESOURCE, amount_sats=1)
    except SatsgateError:
        return None
    finally:
        client.close()
    try:
        with httpx.Client(timeout=10.0, transport=transport) as http:
            response = http.get(
                f"{api_url.rstrip('/')}/v1/paywall/status/{challenge.payment_hash}",
                params={"expected_resource": _CHECK_RESOURCE, "consume": "false", "charge": "false"},
                headers={"X-Api-Key": key, "Authorization": f"L402 {challenge.macaroon}"},
            )
        body = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if response.status_code == 200 and body.get("status") == "pending":
        return True
    if response.status_code == 401 and body.get("error") == "preimage_required":
        return False
    return None


def _sites(api_url: str, key: str, transport: Any) -> dict[str, Any] | None:
    try:
        with httpx.Client(timeout=10.0, transport=transport) as http:
            response = http.get(f"{api_url.rstrip('/')}/v1/sites/mine", headers={"X-Api-Key": key})
        body = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if response.status_code != 200 or not isinstance(body, dict):
        return None
    sites = body.get("sites") or []
    live = [s for s in sites if isinstance(s, dict) and (s.get("activation") or {}).get("live")]
    items = []
    for site in sites:
        if not isinstance(site, dict):
            continue
        activation = site.get("activation") or {}
        reasons = [r for r in activation.get("reasons") or [] if isinstance(r, dict)]
        items.append(
            {
                "slug": site.get("slug"),
                "gate_url": site.get("gate_url"),
                "live": bool(activation.get("live")),
                "why_not_live": [{"code": r.get("code"), "detail": r.get("detail")} for r in reasons],
            }
        )
    return {"count": len(sites), "live": len(live), "items": items}


def run_status(
    options: StatusOptions,
    *,
    transport: Any = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    stdout, stderr = invocation.wrap(stdout), invocation.wrap(stderr)
    human = _tty(stdout) and not options.json_mode
    console = _Console(stdin, stdout, stderr, human=human, ui=Ui.for_streams(stdout, stderr, human=human))
    previous = _quiet_http()
    try:
        body = _collect(options, transport, say=console.say if human else None)
    finally:
        _restore_http(previous)
    has_referral = bool(body.pop("_referral_block", False))
    if human:
        if not body.get("error") and body.get("scope") == "account" and _tty(stdin):
            from dataclasses import replace

            from satsgate.navigation import run_session

            return run_session(
                "dashboard",
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
                options=replace(options, account_scope=True),
                transport=transport,
                first_body=body,
            )
        root = Path(options.cwd) if options.cwd is not None else Path.cwd()
        header = None
        if body.get("scope") != "account":
            try:
                header = account_store.project_header(root, account_store.read_account_key())
            except files.FileRefusal:
                header = None
        if header:
            console.say(header)
        if console.ui.rich:
            console._write(console.stdout, _render_status(console.ui, body, has_referral=has_referral))
        else:
            _emit_plain_lines(console, _human_lines(body, has_referral=has_referral))
        if not body.get("error") and body.get("scope") == "account":
            return int(body["exit_code"])
        if not body.get("error"):
            emit_menu(console)
    else:
        body.pop("_notes", None)
        body.pop("_config", None)
        body.pop("_human_follow", None)
        body.pop("_panel_rows", None)
        body.pop("_machines", None)
        body.pop("_pending_links", None)
        body.pop("_this_machine_id", None)
        stdout.write(json.dumps(finish(body)) + "\n")
    return int(body["exit_code"])


def _collect_account_scope(
    options: StatusOptions, body: dict[str, Any], key: str, api_url: str, sdk_transport: Any
) -> dict[str, Any]:
    client = _client(api_url, key, sdk_transport)
    try:
        info = client.get_client()
    except SatsgateError as exc:
        code = _error_code(exc)
        from satsgate.keylabel import rejected_message

        message = rejected_message(key) if exc.status_code in {401, 403} else str(exc)
        body["error"] = {"code": code, "message": message}
        if exc.status_code in {401, 403}:
            body.update(status="attention", exit_code=3)
        return body
    except Exception as exc:
        body["error"] = {"code": "network", "message": network_message(api_url, exc)}
        return body
    finally:
        client.close()
    body["payee_lightning_address"] = info.get("payee_lightning_address")
    body["usdc"] = {
        "payee_verified": bool(info.get("payee_evm_verified")),
        "payee_flagged": bool(info.get("payee_flagged")),
        "payee_evm_address": info.get("payee_evm_address"),
    }
    mapping = account_store.read_projects()
    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
    built = projects_view.build_rows(info.get("projects") or [], mapping, current=root)
    from satsgate import machine_store
    from satsgate.coreapi import request as core_request

    machines_payload: dict[str, Any] = {"machines": [], "pending_links": []}
    installations: list[dict[str, Any]] = []
    try:
        status_code, listed = core_request(api_url, "GET", "/v1/machines", key=key, transport=sdk_transport)
        if status_code == 200 and isinstance(listed, dict):
            machines_payload = listed
        inst_status, inst_body = core_request(api_url, "GET", "/v1/installations", key=key, transport=sdk_transport)
        if inst_status == 200 and isinstance(inst_body.get("installations"), list):
            installations = [item for item in inst_body["installations"] if isinstance(item, dict)]
    except Exception:
        machines_payload = {"machines": [], "pending_links": []}
    this_id = None
    local_machine = machine_store.read_machine()
    if local_machine and local_machine.get("id") is not None:
        this_id = int(local_machine["id"])
    expanded: list[dict[str, Any]] = []
    seen_projects: set[str] = set()
    by_name = {str(row.get("name") or ""): row for row in built}
    for item in installations:
        name = str(item.get("project") or "")
        if not name:
            continue
        seen_projects.add(name)
        base = dict(by_name.get(name) or {"name": name, "modes": [], "live": False, "path": None, "usage": {}, "kind": None})
        row = dict(base)
        row["installation_id"] = item.get("id")
        row["machine_id"] = item.get("machine_id")
        row["machine_name"] = item.get("machine_name")
        row["on_machine"] = item.get("machine_name")
        saved_mode = item.get("mode")
        saved_kind = item.get("kind")
        if saved_mode:
            row["modes"] = [saved_mode]
            row["mode_saved"] = True
        else:
            row["modes"] = []
            row["mode_saved"] = False
        if saved_kind:
            row["kind"] = saved_kind
        path = row.get("path")
        local = bool(path and Path(str(path)).is_dir())
        row["remote"] = this_id is not None and int(item.get("machine_id") or 0) != this_id
        if not local:
            row["path"] = path if local else None
        expanded.append(row)
    for row in built:
        name = str(row.get("name") or "")
        if name and name not in seen_projects:
            copy = dict(row)
            copy["modes"] = []
            copy["kind"] = None
            copy["not_installed"] = True
            expanded.append(copy)
    built = expanded
    body["_panel_rows"] = built
    body["_machines"] = machines_payload.get("machines") if isinstance(machines_payload.get("machines"), list) else []
    body["_pending_links"] = (
        machines_payload.get("pending_links") if isinstance(machines_payload.get("pending_links"), list) else []
    )
    body["_this_machine_id"] = this_id
    projects = [
        {
            "name": row["name"],
            "modes": row["modes"],
            "live": row["live"],
            "path": row["path"],
            "usage": row["usage"],
            "kind": row["kind"],
            "installation_id": row.get("installation_id"),
            "machine_id": row.get("machine_id"),
            "machine_name": row.get("machine_name"),
            "remote": row.get("remote"),
            "on_machine": row.get("on_machine"),
        }
        for row in built
    ]
    body["account"] = {
        "client_id": info.get("client_id"),
        "key_preview": key_preview(key),
        "fingerprint": key_fingerprint(key),
        "suspended": bool(info.get("suspended")),
        "terms_url": info.get("terms_url"),
        "alert_email": info.get("alert_email"),
        "alert_email_status": info.get("alert_email_status"),
    }
    body["quota"] = {"free_unlocks_left": info.get("quota_remaining"), "resets_at": info.get("quota_resets_at")}
    body["balance_sats"] = info.get("balance_sats")
    body["balance_msat"] = info.get("balance_msat") if isinstance(info.get("balance_msat"), int) else None
    body["projects"] = projects
    body["machines"] = body.get("_machines") or []
    body["pending_links"] = body.get("_pending_links") or []
    body["this_machine_id"] = body.get("_this_machine_id")
    body["scope"] = "account"
    body.update(ok=True, status="ok", exit_code=0)
    return body


def _collect(options: StatusOptions, transport: Any, *, say: Any = None) -> dict[str, Any]:
    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
    sdk_transport, _proxy = _split_transport(transport)
    health_transport = getattr(transport, "health", None)
    api_url = (options.api_url or os.environ.get("SATSGATE_API_URL") or DEFAULT_API).strip()
    body: dict[str, Any] = {
        "schema_version": 1,
        "ok": False,
        "status": "failed",
        "exit_code": 1,
        "api_url": api_url,
        "account": None,
        "payee_lightning_address": None,
        "lud21": None,
        "quota": None,
        "balance_sats": None,
        "balance_msat": None,
        "balance_advice": None,
        "low_balance": False,
        "mode": None,
        "kind": None,
        "prices": None,
        "usage_24h": None,
        "usdc": None,
        "proxy": None,
        "routes": None,
        "free_paths": None,
        "sites": None,
        "terms": None,
        "address_options": None,
        "next_steps": [],
        "action_required": [],
        "warnings": [],
        "error": None,
        "public_url": None,
        "usdc_pending_public_url": False,
    }
    body["_config"] = options.config
    problem = validate_api_url(api_url)
    if problem:
        body.update(status="usage", exit_code=2, error={"code": "bad_api_url", "message": problem})
        return body
    if account_store.is_legacy_folder(root):
        from satsgate.legacy import LEGACY_MESSAGE, options_for_agent

        body.update(
            status="legacy_folder_format",
            exit_code=3,
            error={"code": "legacy_folder_format", "message": LEGACY_MESSAGE, "fix": (options_for_agent(root) or [f"{invocation.cli()} init"])[0]},
        )
        body["options"] = options_for_agent(root)
        if say is not None:
            from satsgate.legacy import human_status_lines

            body["_human_follow"] = human_status_lines(root)
        return body
    try:
        key = _status_account_key(root)
    except files.FileRefusal as exc:
        message = str(exc)
        if not message.endswith("."):
            message += "."
        body.update(status=exc.code, exit_code=3, error={"code": exc.code, "message": message})
        return body
    project_key = account_store.read_project_key(root)
    if not key and project_key:
        key = project_key
    if not key:
        body.update(
            status="usage",
            exit_code=2,
            error={"code": "missing_account", "message": _missing_account_message(root)},
        )
        return body
    if (options.account_scope or not account_store.is_project(root)) and key.startswith(("sg_", "sgm_")):
        from satsgate.machines import maybe_register_existing

        registered = maybe_register_existing(api_url, transport=sdk_transport)
        if registered and registered.get("key"):
            key = str(registered["key"])
        return _collect_account_scope(options, body, key, api_url, sdk_transport)
    if key.startswith("sgp_"):
        from satsgate.coreapi import request

        status_code, payload = request(api_url, "GET", "/v1/project", key=key, transport=sdk_transport)
        if status_code != 200:
            body.update(status="attention", exit_code=3, error={"code": str(payload.get("error") or "request_failed"), "message": "The project key was rejected."})
            return body
        project = payload.get("project") if isinstance(payload.get("project"), dict) else {}
        quota = payload.get("quota") if isinstance(payload.get("quota"), dict) else {}
        info = {
            "client_id": None,
            "payee_lightning_address": project.get("payee_lightning_address"),
            "payee_evm_verified": project.get("payee_evm_verified"),
            "payee_flagged": payload.get("payee_flagged"),
            "suspended": payload.get("suspended"),
            "quota_remaining": quota.get("free_remaining"),
            "quota_resets_at": quota.get("resets_at_utc"),
            "balance_sats": None,
            "balance_msat": None,
            "terms_url": payload.get("terms_url"),
        }
        usage = {"summary": {}}
        client = None
    else:
        client = _client(api_url, key, sdk_transport)
    try:
        if client is not None:
            info = client.get_client()
            usage = client.usage_summary(since_hours=24)
    except SatsgateError as exc:
        code = _error_code(exc)
        from satsgate.keylabel import rejected_message

        message = rejected_message(key) if exc.status_code in {401, 403} else str(exc)
        body["error"] = {"code": code, "message": message}
        if exc.status_code in {401, 403}:
            body.update(status="attention", exit_code=3)
        return body
    except Exception as exc:
        body["error"] = {"code": "network", "message": network_message(api_url, exc)}
        return body
    finally:
        if client is not None:
            client.close()
    body["account"] = {
        "client_id": info.get("client_id"),
        "key_preview": key_preview(key),
        "fingerprint": key_fingerprint(key),
        "suspended": bool(info.get("suspended")),
        "terms_url": info.get("terms_url"),
    }
    payee = (info.get("payee_lightning_address") or "").strip() or None
    body["payee_lightning_address"] = payee
    if isinstance(info.get("referral"), dict):
        body["_referral_block"] = True
    body["terms"] = terms_flow.settle(
        info,
        api_url=api_url,
        key=key,
        transport=sdk_transport,
        accept=options.accept_terms,
        warnings=body["warnings"],
        upgrade=True,
        say=say,
    )
    body["quota"] = {"free_unlocks_left": info.get("quota_remaining"), "resets_at": info.get("quota_resets_at")}
    body["balance_sats"] = info.get("balance_sats")
    body["balance_msat"] = info.get("balance_msat") if isinstance(info.get("balance_msat"), int) else None
    recorded = modes.read_mode(root, options.config)
    if recorded is not None:
        body["mode"], body["kind"] = recorded["mode"], recorded["kind"]
        if recorded["mode"] in {"protect", "sdk"}:
            body["prices"] = _prices_block(root, recorded["prices_file"], body["warnings"])
    summary = usage.get("summary") if isinstance(usage, dict) else None
    if isinstance(summary, dict):
        body["usage_24h"] = {"paid_unlocks": summary.get("verify_events"), "credits_out": summary.get("credits_out")}
    attention: list[str] = []
    cached = _read_last_check(root)
    lud21: dict[str, Any] | None = None
    if options.check_address and payee:
        state = _live_check(api_url, key, sdk_transport)
        scratch = _Run()
        save_last_check(scratch, root, payee, state)
        body["warnings"].extend(scratch.warnings)
        saved = _read_last_check(root) or {}
        lud21 = {"supported": state, "checked_at": saved.get("checked_at"), "source": "live"}
    elif cached and payee and cached.get("lightning_address") == payee:
        lud21 = {"supported": cached.get("lud21"), "checked_at": cached.get("checked_at"), "source": "cache"}
    elif payee:
        lud21 = {"supported": None, "checked_at": None, "source": None}
        body["next_steps"].append("Run satsgate status --check-address to check the Lightning Address now.")
    body["lud21"] = lud21
    if payee is None:
        attention.append("no_lightning_address")
        body["next_steps"].append(guide.guide_step("try"))
        body["address_options"] = guide.address_options()
    elif lud21 and lud21["supported"] is False:
        # A warning, not attention: agents pay with the preimage. Same exit code as init (0).
        body["warnings"].append("lud21_not_supported")
        body["next_steps"].append(guide.guide_step("init", replace=True))
        body["address_options"] = guide.address_options()
    if body["account"]["suspended"]:
        attention.append("account_suspended")
    terms = body["terms"]
    if terms is not None and terms.get("next_step"):
        body["next_steps"].insert(0, str(terms["next_step"]))
    if terms is not None and not terms["can_charge"]:
        attention.append("terms_not_accepted")
        body["action_required"].append(
            {
                "reason": "terms_not_accepted",
                "detail": f"This account cannot charge buyers until the owner accepts the Satsgate terms (version {terms['version']}).",
                "command": "satsgate status --accept-terms",
            }
        )
    summary_yaml = _yaml_summary(root, options.config)
    if summary_yaml is not None and summary_yaml.get("readable"):
        body["routes"] = summary_yaml["routes"]
        body["free_paths"] = summary_yaml.get("free_paths")
        if any(isinstance(route, dict) and route.get("kind") == "mcp" for route in body["routes"] or []):
            body["kind"] = "mcp"
    elif summary_yaml is not None:
        body["warnings"].append("config_not_readable")
    body["proxy"] = _proxy_health(summary_yaml, health_transport)
    if body["proxy"] is not None and body["proxy"]["running"] is False:
        body["next_steps"].append(
            f"The proxy is not answering. Start it: {invocation.proxy()} --config {options.config}"
        )
    if (
        isinstance(body.get("proxy"), dict)
        and body["proxy"].get("running") is True
        and summary_yaml
        and summary_yaml.get("readable")
    ):
        sentence = liveprice.note_mismatch(
            body["warnings"],
            summary_yaml.get("routes"),
            str(summary_yaml.get("host") or "127.0.0.1"),
            int(summary_yaml.get("port") or 8080),
            transport=health_transport,
        )
        if sentence:
            body.setdefault("_notes", {})["restart_to_apply"] = sentence
    usdc_routes = [r["name"] for r in body["routes"] or [] if r.get("usdc")]
    body["usdc"] = {
        "payee_verified": bool(info.get("payee_evm_verified")),
        "payee_flagged": bool(info.get("payee_flagged")),
        "routes": usdc_routes,
    }
    from satsgate.publicurl import http_base
    from satsgate.syncstate import is_usdc_pending, pending_upload
    from satsgate.usdcnotice import next_step_command, yaml_owned

    public = ""
    if summary_yaml and summary_yaml.get("readable"):
        public = http_base(str(summary_yaml.get("public_base") or ""))
    pending = False
    if body.get("mode") == "proxy" or (summary_yaml and summary_yaml.get("readable")):
        pending = is_usdc_pending(root)
        if not pending and usdc_routes and not public:
            pending = True
    body["public_url"] = public or None
    body["usdc_pending_public_url"] = bool(pending)
    body["_pending_upload"] = pending_upload(root)
    if pending and yaml_owned(root, options.config):
        step = next_step_command(remote=False)
        if step not in body["next_steps"]:
            body["next_steps"].append(step)
    if body["usdc"]["payee_flagged"]:
        attention.append("usdc_payee_flagged")
        body["next_steps"].append(
            "Paid service is paused for this account: its payout address is blocked. Buyers cannot pay your sites, and credit top-ups are paused. Your credit balance is kept. Next step: contact Satsgate support (see SUPPORT.md in the repository)."
        )
    elif usdc_routes and not body["usdc"]["payee_verified"]:
        attention.append("usdc_payee_not_verified")
    body["sites"] = _sites(api_url, key, sdk_transport)
    if body.get("mode") == "gate":
        body["gate"] = _gate_block(root, body["sites"], api_url, key, sdk_transport, body)
    _apply_balance_warning(body, info, api_url, sdk_transport, attention)
    body["warnings"].extend(attention)
    if attention:
        body.update(ok=False, status="attention", exit_code=3)
    else:
        body.update(ok=True, status="ok", exit_code=0)
    return body


def _read_plans(api_url: str, transport: Any) -> dict[str, Any] | None:
    try:
        with httpx.Client(timeout=10.0, transport=transport) as http:
            response = http.get(f"{api_url.rstrip('/')}/v1/plans")
        body = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if response.status_code != 200 or not isinstance(body, dict):
        return None
    return body


def _topup_command(plans: dict[str, Any] | None) -> str:
    minimum = plans.get("topup_min_sats") if isinstance(plans, dict) else None
    if isinstance(minimum, int) and not isinstance(minimum, bool):
        return f"satsgate topup --sats {minimum}"
    return "satsgate topup"


def _balance_detail(reason: str, advice: dict[str, Any] | None, info: dict[str, Any], plans: dict[str, Any] | None) -> str:
    if reason == "balance_zero":
        return "Prepaid balance is zero and this month's free unlocks are used: buyers cannot pay until you top up."
    if reason == "balance_low":
        estimate = advice.get("paid_unlocks_estimate") if isinstance(advice, dict) else None
        if isinstance(estimate, int) and not isinstance(estimate, bool):
            return f"Low balance: about {estimate} paid unlocks left at the standard 2-sat rate."
        return "Low balance: top up soon so buyers can keep paying."
    remaining = info.get("quota_remaining")
    quota = plans.get("quota") if isinstance(plans, dict) else None
    return (
        f"Free quota running low: {remaining} of {quota} free unlocks left this month. "
        "Buyers keep paying until they run out."
    )


def _apply_balance_warning(
    body: dict[str, Any], info: dict[str, Any], api_url: str, transport: Any, attention: list[str]
) -> None:
    """Server advice is used as sent. The free-quota line is the only case this command judges itself."""
    advice = info.get("advice") if isinstance(info.get("advice"), dict) else None
    body["balance_advice"] = advice
    code = advice.get("code") if advice else None
    reason: str | None = None
    plans: dict[str, Any] | None = None
    if code == "balance_zero":
        attention.append("balance_zero")
        reason = "balance_zero"
    elif code == "balance_low":
        body["warnings"].append("balance_low")
        reason = "balance_low"
    elif advice is None and info.get("balance_msat") == 0:
        remaining = info.get("quota_remaining")
        # A full free allowance is not low, and a new account must not call /v1/plans.
        # Read plans only when the remainder is already small enough to be at most
        # 10% of the public monthly quota (500). The plans quota is what decides.
        if isinstance(remaining, int) and not isinstance(remaining, bool) and 0 < remaining <= 50:
            plans = _read_plans(api_url, transport)
            quota = plans.get("quota") if isinstance(plans, dict) else None
            if isinstance(quota, int) and not isinstance(quota, bool) and remaining * 10 <= quota:
                body["warnings"].append("free_quota_low")
                reason = "free_quota_low"
    if reason is None:
        body["low_balance"] = False
        return
    if reason != "free_quota_low":
        plans = _read_plans(api_url, transport)
    command = _topup_command(plans)
    body["action_required"].append(
        {"reason": reason, "detail": _balance_detail(reason, advice, info, plans), "command": command}
    )
    body["low_balance"] = True


def _gate_block(root: Path, sites: dict[str, Any] | None, api_url: str, key: str, transport: Any, body: dict[str, Any]) -> dict[str, Any]:
    """Mode gate: the site this folder sells on, its routes, and whether .env holds its secret."""
    from satsgate import gate as gate_flow

    doc = gate_flow.read_gate_file(root) or {}
    slug = doc.get("site")
    item = next((i for i in (sites or {}).get("items") or [] if i.get("slug") == slug), None)
    try:
        secret = gate_flow.env_secret(root)
    except files.FileRefusal as exc:
        body["warnings"].append(exc.code)
        body["next_steps"].append(str(exc))
        secret = ""
    block: dict[str, Any] = {
        "site": slug,
        "gate_url": doc.get("gate_url"),
        "routes": len(doc.get("routes") or {}),
        "live": bool(item and item.get("live")),
        "found": item is not None,
        "secret_in_env": bool(secret),
        "secret_matches": None,
    }
    if item is not None and secret:
        try:
            with httpx.Client(timeout=10.0, transport=transport) as http:
                response = http.get(
                    f"{api_url.rstrip('/')}/v1/sites/{quote(str(slug), safe='')}", headers={"X-Api-Key": key}
                )
            fp = ((response.json() or {}).get("site") or {}).get("secret_fingerprint")
            block["secret_matches"] = None if not fp else fp == gate_flow.fingerprint(secret)
        except (httpx.HTTPError, ValueError, AttributeError):
            pass
    if item is None:
        body["next_steps"].append(f"The site {slug} is not on this account. Run satsgate init --mode gate to set it up again.")
    elif block["secret_matches"] is False or not secret:
        body["warnings"].append("gate_secret_not_in_env" if not secret else "gate_secret_mismatch")
        body["next_steps"].append(
            "SATSGATE_ORIGIN_SECRET in .env is not this site's secret. Run satsgate init --mode gate --rotate-secret, "
            "then give your server the new value."
        )
    elif not block["live"] and any(r.get("code") in {"origin_not_verified", "recheck_needed"} for r in item.get("why_not_live") or []):
        body["next_steps"].append(
            "When your server checks receipts (satsgate init --mode gate printed the two lines), run satsgate init --mode gate: "
            "it runs the origin check and turns the site on."
        )
    return block


def _mode_lines(body: dict[str, Any]) -> list[str]:
    mode, kind, prices = body["mode"], body["kind"] or "api", body.get("prices") or {}
    label = {"protect": "protect (inside your Python app)", "sdk": "SDK (your own code)"}[mode]
    lines = [f"Mode: {label}" + (", MCP server" if kind == "mcp" and mode == "protect" else "")]
    if not prices.get("readable"):
        lines.append(f"Prices: {prices.get('problem')}")
        return lines
    lines.append(f"Prices: {prices['summary']}")
    for target, sats in (prices.get("prices") or {}).items():
        lines.append(f"  {target:<24}{sats} sats")
    for target in prices.get("free") or []:
        if kind == "mcp":
            lines.append(f"  {target:<24}free")
    if mode == "protect":
        if kind == "mcp":
            check = "Start it and make an unpaid call to a priced tool: it must answer 402."
        else:
            check = "Start it and make an unpaid request to a priced route: it must answer 402."
        lines.append(f"Your app: status cannot see it from here. {check}")
    else:
        lines.append(
            f"Your code: price = PriceList.load(\"{prices['file']}\").lookup(method, path) gives the price "
            "of a request, or None when it is free."
        )
    return lines


def _status_account_key(root: Path) -> str | None:
    """The session key, or None when no account or machine key is saved. A symlink is refused."""
    del root
    from satsgate import machine_store

    return machine_store.read_session_key()


def _account_line(line: str) -> bool:
    return line.startswith(
        (
            "Account ",
            "The account is suspended.",
            "Lightning Address:",
            "Terms:",
            "To receive referral credit",
            "Referral credit needs",
            "Paid service:",
            "LUD-21:",
            "Free unlocks left this month:",
            "Prepaid balance:",
            "Paid unlocks in the last 24 h:",
        )
    )


def _proxy_line(line: str) -> bool:
    return line.startswith(
        (
            "Mode:",
            "Prices:",
            "Your app:",
            "Your code:",
            "Proxy ",
            "Proxy config:",
            "Public URL:",
            "Sync:",
            "Note: public URL",
            "Route ",
            "Free paths:",
            "Hosted gate:",
            "Site secret:",
            "  ",
        )
    )


def _route_human_line(route: dict[str, Any], *, usdc_word: str | None) -> str:
    route_usdc = usdc_word or ("on" if route.get("usdc") else "off")
    if route.get("kind") == "mcp":
        tools = ", ".join(f"{name} {price} sats" for name, price in (route.get("tools") or {}).items())
        default = route.get("default")
        other = "other tools free" if default == "free" else f"other tools {default} sats"
        free = route.get("free_tools") or []
        listed = ", ".join(part for part in (tools, other, ("free: " + ", ".join(free)) if free else "") if part)
        return f"Route {route['name']} {route['path']}: MCP, {listed}, USDC {route_usdc}"
    usdc_label = {"on": "USDC on", "off": "USDC off", "paused": "USDC paused"}.get(route_usdc, f"USDC {route_usdc}")
    if route.get("usdc") and route.get("usdc_mode") == "test" and route_usdc == "on":
        usdc_label = "USDC test"
    path = str(route.get("path") or route.get("name") or "")
    price = route.get("price_sats")
    price_text = "free" if price in {0, "free"} else f"{price} sats"
    return f"{path}  {price_text} · {usdc_label}"


def _route_human_lines(body: dict[str, Any]) -> list[str]:
    mode = body.get("mode")
    if mode in {"protect", "sdk", "gate"}:
        return []
    usdc_word = "paused" if (body.get("usdc") or {}).get("payee_flagged") else None
    pending = bool(body.get("usdc_pending_public_url"))
    lines = []
    for route in body.get("routes") or []:
        if not isinstance(route, dict):
            continue
        line = _route_human_line(route, usdc_word=usdc_word)
        if pending and route.get("usdc"):
            if route.get("kind") == "mcp":
                line = line.replace("USDC on", "USDC pending").replace("USDC test", "USDC test pending")
                if "USDC pending" not in line and "USDC test pending" not in line:
                    line = line.rsplit(", USDC ", 1)[0] + ", USDC pending"
            else:
                if route.get("usdc_mode") == "test":
                    line = line.replace("USDC test", "USDC test pending").replace("USDC on", "USDC test pending")
                else:
                    line = line.replace("USDC on", "USDC pending")
        lines.append(line)
    return lines


def _status_warning(line: str, body: dict[str, Any]) -> bool:
    if line.startswith(
        (
            "Low balance:",
            "Prepaid balance is zero",
            "Free quota running low:",
            "The proxy is not answering.",
        )
    ):
        return True
    for action in body.get("action_required") or []:
        detail = action.get("detail") or ""
        if detail and detail in line:
            return True
    return False


def _human_sections(body: dict[str, Any], *, has_referral: bool = False) -> dict[str, Any]:
    """The same lines as `_human_lines`, grouped for the rich look. The list itself does not change."""
    lines = _human_lines(body, has_referral=has_referral)
    if body.get("error"):
        return {"error": lines, "account": [], "projects": [], "proxy": [], "extra": [], "warnings": [], "status": None}
    account: list[str] = []
    projects: list[str] = []
    proxy: list[str] = []
    extra: list[str] = []
    warnings: list[str] = []
    status: str | None = None
    route_lines = set(_route_human_lines(body))
    for line in lines:
        if line.startswith("Status:") or line.startswith("! Status:"):
            if status is None:
                status = line
            else:
                extra.append(line)
        elif _status_warning(line, body):
            warnings.append(line)
        elif line.startswith("Projects") or line.startswith("  ") and body.get("scope") == "account":
            projects.append(line)
        elif _account_line(line):
            account.append(line)
        elif _proxy_line(line) or line in route_lines:
            proxy.append(line)
        else:
            extra.append(line)
    return {
        "error": [],
        "account": account,
        "projects": projects,
        "proxy": proxy,
        "extra": extra,
        "warnings": warnings,
        "status": status,
    }


def _proxy_card_title(body: dict[str, Any]) -> str:
    mode = body.get("mode")
    if mode == "gate":
        return "Hosted gate"
    if mode in {"protect", "sdk"}:
        return "App and prices"
    return "Proxy and routes"


def _shown(line: str) -> str:
    """Spell commands the way this CLI was started, before any color is applied."""
    return invocation.localize(line)


_MISSING_ACCOUNT = (
    "No account in ~/.satsgate. On the machine where your project will run, open your project folder (cd your-project-folder) "
    "and run satsgate init, or run satsgate try to test first."
)
_DASHBOARD_ACTIONS = (
    "  m) machines  Manage linked machines or approve a link code",
    "  t) topup     Add prepaid balance (Lightning or USDC on Base)",
    "  e) email     Set or change alerts email",
    "  r) referral  View your referral link or apply a referral code",
    "  u) update    Update Satsgate on this machine (to update another machine, open a project menu on that machine)",
    "  a) account   View account details or rotate this machine's key",
    "  s) site      List or delete hosted gate sites",
    "  c) usdc      Connect a wallet to accept USDC on Base",
)
_DASHBOARD_REFRESH = ("  f) refresh   Reload machines and projects from Satsgate",)
_D208_START = "If the project is on another machine where Satsgate is not installed yet:"


def _missing_account_message(root: Path) -> str:
    """The same recovery in every folder. Home holds the account file, not a project."""
    if account_store.is_home(root) or not account_store.is_project(root):
        return _MISSING_ACCOUNT
    return _MISSING_ACCOUNT


def _short_evm(addr: str) -> str:
    if len(addr) > 14:
        return f"{addr[:6]}…{addr[-5:]}"
    return addr


def _lightning_address(body: dict[str, Any]) -> str:
    addr = body.get("payee_lightning_address")
    if isinstance(addr, str) and addr.strip():
        return addr.strip()
    return "not set"


def _usdc_plain(body: dict[str, Any]) -> str:
    usdc = body.get("usdc") if isinstance(body.get("usdc"), dict) else {}
    flagged = bool(usdc.get("payee_flagged"))
    verified = bool(usdc.get("payee_verified"))
    raw = usdc.get("payee_evm_address")
    addr = raw.strip() if isinstance(raw, str) else ""
    if flagged:
        return "USDC on Base: paused"
    if verified and addr:
        return f"USDC on Base: on ({_short_evm(addr)})"
    if verified:
        return "USDC on Base: on"
    return "USDC on Base: off"


def _paint_usdc(ui: Ui, line: str) -> str:
    for word, style in (("paused", "yellow"), ("off", "red"), ("on", "green")):
        token = f": {word}"
        if token in line:
            return line.replace(token, ": " + ui.paint(style, word), 1)
    return line


def _panel_sats(body: dict[str, Any]) -> tuple[int, int]:
    balance_msat = body.get("balance_msat")
    sats = 0
    if isinstance(balance_msat, int) and not isinstance(balance_msat, bool):
        sats = balance_msat // 1000
    else:
        raw = body.get("balance_sats")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            sats = int(raw or 0)
    return sats, sats // 2


def _account_body_lines(body: dict[str, Any]) -> list[str]:
    sats, unlocks = _panel_sats(body)
    quota = body.get("quota") or {}
    left = quota.get("free_unlocks_left")
    used = max(0, 500 - left) if isinstance(left, int) and not isinstance(left, bool) else 0
    reset = terms_flow.human_day(quota.get("resets_at")) or str(quota.get("resets_at") or "")
    account = body.get("account") or {}
    email = account.get("alert_email")
    email_status = account.get("alert_email_status")
    if email:
        email_line = f"Alerts email: {email}" + (f" ({email_status})" if email_status else "")
    else:
        email_line = "Alerts email: not set"
    return [
        f"Lightning Address: {_lightning_address(body)}",
        _usdc_plain(body),
        f"Prepaid balance: {sats:,} sats (about {unlocks:,} paid unlocks)",
        f"Free unlocks this month: {used} of 500 used (resets on {reset})",
        email_line,
    ]


def _add_project_lines() -> list[str]:
    prefix = invocation.cli()
    return [
        "On the machine where your project lives, open a new terminal tab, go to your project folder, and run:",
        "  cd your-project-folder",
        f"  {prefix} init",
        "",
        "If the project is on another machine where Satsgate is not installed yet:",
        "  pip install -U satsgate",
        "  cd your-project-folder",
        "  python -m satsgate init",
        "  If python is not found, use: python3 -m satsgate init",
    ]


def _machine_row_lines(body: dict[str, Any]) -> list[str]:
    from satsgate import machines as machines_mod

    items = body.get("_machines") if isinstance(body.get("_machines"), list) else body.get("machines")
    items = items if isinstance(items, list) else []
    this_id = body.get("_this_machine_id")
    if this_id is None:
        this_id = body.get("this_machine_id")
    lines = [
        machines_mod.machine_line(item, this_id=int(this_id) if this_id is not None else None)
        for item in items
        if isinstance(item, dict)
    ]
    pending = body.get("_pending_links") if isinstance(body.get("_pending_links"), list) else body.get("pending_links")
    pending = pending if isinstance(pending, list) else []
    if pending:
        count = len(pending)
        noun = "machine" if count == 1 else "machines"
        lines.append(f"! {count} {noun} waiting for approval — press m")
    return lines or ["  No machines yet."]


def _project_row_lines(body: dict[str, Any]) -> list[str]:
    projects = body.get("_panel_rows") if isinstance(body.get("_panel_rows"), list) else body.get("projects")
    projects = projects if isinstance(projects, list) else []
    lines: list[str] = []
    for index, item in enumerate(projects, start=1):
        if isinstance(item, dict):
            lines.extend(projects_view.format_rows(index, item))
    return lines or ["! No projects yet."]


def _dashboard_framing_lines() -> list[str]:
    from satsgate.session_ui import viewing_machine_name

    return [
        "This is the global Dashboard of your Satsgate account. It includes all your linked machines and projects.",
        f"You are viewing it from {viewing_machine_name()}.",
    ]


def _emit_plain_lines(console: _Console, lines: list[str]) -> None:
    """Write Dashboard lines, keeping the other-machine install block verbatim."""
    hold = False
    raw = console._raw(console.stdout)
    for line in lines:
        if line == _D208_START:
            hold = True
        if hold and line:
            raw.write(line + "\n")
        else:
            console.say(line)
        if hold and line == "":
            hold = False


def _dashboard_plain(body: dict[str, Any]) -> list[str]:
    from satsgate.session_ui import come_back_later_dashboard

    return [
        "SATSGATE DASHBOARD",
        *_dashboard_framing_lines(),
        "",
        "Account",
        *_account_body_lines(body),
        "",
        "Machines",
        *_machine_row_lines(body),
        "",
        "Projects",
        *_project_row_lines(body),
        "",
        "Add a new project",
        *_add_project_lines(),
        "",
        "Account actions",
        *_DASHBOARD_ACTIONS,
        "",
        "Dashboard actions",
        *_DASHBOARD_REFRESH,
        "",
        come_back_later_dashboard(),
    ]


def _render_dashboard(ui: Ui, body: dict[str, Any]) -> list[str]:
    account_lines = [_shown(line) for line in _account_body_lines(body)]
    if ui.color and len(account_lines) > 1:
        account_lines[1] = _paint_usdc(ui, account_lines[1])
    rows: list[str] = []

    def add(block: list[str]) -> None:
        if not block:
            return
        if rows and rows[-1] != "":
            rows.append("")
        rows.extend(block)

    add(ui.banner("SATSGATE DASHBOARD", tone="orange"))
    for line in _dashboard_framing_lines():
        rows.append(line)
    add(ui.card("Account", account_lines, tone="orange"))
    machine_lines = []
    for line in _machine_row_lines(body):
        shown = _shown(line)
        if ui.color and " · this machine · " in shown:
            shown = shown.replace(" · this machine · ", " · " + ui.paint("green", "this machine") + " · ", 1)
        machine_lines.append(shown)
    add(ui.card("Machines", machine_lines, tone="orange"))
    add(ui.card("Projects", [_shown(line) for line in _project_row_lines(body)], tone="orange"))
    add_lines = _add_project_lines()
    shown_add: list[str] = []
    hold = False
    for line in add_lines:
        if line == _D208_START:
            hold = True
        shown_add.append(line if hold else _shown(line))
    add(ui.card("Add a new project", shown_add, tone="orange"))
    add(ui.card("Account actions", list(_DASHBOARD_ACTIONS), tone="orange"))
    add(ui.card("Dashboard actions", list(_DASHBOARD_REFRESH), tone="orange"))
    from satsgate.session_ui import come_back_later_dashboard

    sentence = come_back_later_dashboard()
    rows.append("")
    rows.append(ui.paint("orange", sentence) if ui.color else sentence)
    return rows


def dashboard_screen(
    options: StatusOptions,
    *,
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    transport: Any = None,
    body: dict[str, Any] | None = None,
) -> Any:
    """Render the Dashboard and return an outcome for the session loop."""
    from dataclasses import replace

    from satsgate.closing import suppress_menu
    from satsgate.navigation import Exit, Goto, Ran

    human = True
    console = _Console(stdin, stdout, stderr, human=human, ui=Ui.for_streams(stdout, stderr, human=human))
    if body is None:
        previous = _quiet_http()
        try:
            body = _collect(replace(options, account_scope=True), transport, say=console.say)
        finally:
            _restore_http(previous)
        body.pop("_referral_block", None)
    if body.get("error"):
        if console.ui.rich:
            console._write(console.stdout, _render_status(console.ui, body))
        else:
            for line in _human_lines(body):
                console.say(line)
        return Exit(int(body.get("exit_code") or 1))
    if console.ui.rich:
        console._write(console.stdout, _render_status(console.ui, body))
    else:
        _emit_plain_lines(console, _human_lines(body))
    projects = body.get("projects") if isinstance(body.get("projects"), list) else []
    while True:
        prompt = (
            f"Pick a project (1-{len(projects)}), or m/t/e/r/u/a/s/c/f (Enter to exit): "
            if projects
            else "Choose m/t/e/r/u/a/s/c/f, or press Enter to exit: "
        )
        try:
            answer = console.ask(prompt).strip()
        except KeyboardInterrupt:
            return Exit(0)
        picked = answer.lower()
        if picked in {"", "q", "quit"}:
            return Exit(0)
        if picked in {"m", "machines"}:
            return Goto("machines")
        if picked in {"f", "refresh"}:
            return Goto("dashboard")
        if projects and picked.isdigit():
            index = int(picked)
            if 1 <= index <= len(projects):
                chosen = projects[index - 1]
                if not isinstance(chosen, dict):
                    chosen = {}
                installation_id = chosen.get("installation_id")
                if not installation_id:
                    panel = body.get("_panel_rows") if isinstance(body.get("_panel_rows"), list) else []
                    if 1 <= index <= len(panel) and isinstance(panel[index - 1], dict):
                        installation_id = panel[index - 1].get("installation_id")
                        chosen = panel[index - 1]
                if installation_id:
                    return Goto("remote_project", Path(str(installation_id)))
                path = chosen.get("path")
                if path and Path(str(path)).is_dir():
                    return Goto("project", Path(str(path)))
                name = chosen.get("name") if isinstance(chosen, dict) else ""
                prefix = invocation.cli()
                lines = [
                    f"{name} is in your account, but it is not installed on any machine yet.",
                    "To install it, open its folder on the machine where it will run and run:",
                    f"  {prefix} init",
                ]
                if console.ui.rich:
                    console._write(console.stdout, console.ui.card("Project not installed yet", lines, tone="cyan"))
                else:
                    console.say("Project not installed yet")
                    for line in lines:
                        console.say(line)
                continue
        try:
            with suppress_menu():
                dispatched = _dashboard_dispatch(picked, stdin=stdin, stdout=stdout, stderr=stderr)
        except KeyboardInterrupt:
            stdout.write("\n")
            return Exit(0)
        if dispatched is not None:
            return Ran(dispatched, "dashboard")
        note = "! That is not an option. Pick a project number or one of m, t, e, r, u, a, s, c, f."
        if console.ui.rich:
            console._write(console.stdout, console.ui.line(note))
        else:
            console.say(note)


def _dashboard_dispatch(picked: str, *, stdin: TextIO, stdout: TextIO, stderr: TextIO) -> int | None:
    if picked in {"m", "machines"}:
        from satsgate.machinescmd import MachinesOptions, run_machines

        return run_machines(MachinesOptions(interactive=True), stdin=stdin, stdout=stdout, stderr=stderr)
    if picked in {"t", "topup"}:
        from satsgate.topup import TopupOptions, run_topup

        return run_topup(TopupOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if picked in {"e", "email"}:
        from satsgate.emailcmd import EmailOptions, run_email

        return run_email(EmailOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if picked in {"r", "referral"}:
        from satsgate.referral import ReferralOptions, run_referral

        return run_referral(ReferralOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if picked in {"u", "update"}:
        from types import SimpleNamespace

        from satsgate.update import run as run_update

        args = SimpleNamespace(check=False, dry_run=False, yes=False, json=False, no_files=True, finish=False, stamp=None)
        return run_update(args, stdin=stdin, stdout=stdout, stderr=stderr)
    if picked in {"a", "account"}:
        from satsgate.accountcmd import AccountOptions, run_account

        return run_account(AccountOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if picked in {"s", "site"}:
        from satsgate.sitecmd import SiteOptions, run_site

        return run_site(SiteOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if picked in {"c", "usdc"}:
        from satsgate.usdccmd import UsdcOptions, run_usdc

        return run_usdc(UsdcOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    return None


def _render_status(ui: Ui, body: dict[str, Any], *, has_referral: bool = False) -> list[str]:
    if body.get("scope") == "account" and not body.get("error"):
        return _render_dashboard(ui, body)
    sections = _human_sections(body, has_referral=has_referral)
    if sections["error"]:
        return ui.card("Error", [_shown(str(line)) for line in sections["error"]], tone="red", icon=ui.bad)
    rows: list[str] = []

    def add(block: list[str]) -> None:
        if not block:
            return
        if rows and rows[-1] != "":
            rows.append("")
        rows.extend(block)

    if sections["account"]:
        marked = []
        for line in sections["account"]:
            line = _shown(line)
            if line.startswith("Terms: accepted") or line.startswith("LUD-21: advertises LUD-21 verify"):
                marked.append(f"{ui.ok} {line}")
            else:
                marked.append(line)
        add(ui.card("Account", marked, tone="cyan"))
    if sections.get("projects"):
        add(ui.card("Projects", [_shown(line) for line in sections["projects"]], tone="cyan"))
    if sections["proxy"]:
        painted_proxy = []
        for line in sections["proxy"]:
            shown = _shown(line)
            if shown == "Public URL: not set":
                painted_proxy.append("Public URL: " + ui.paint("yellow", "not set"))
            elif shown.startswith("Sync: ") and "USDC pending" in shown:
                painted_proxy.append("Sync: " + ui.paint("yellow", shown[len("Sync: ") :]))
            elif "USDC pending" in shown or "USDC test pending" in shown:
                painted_proxy.append(
                    shown.replace("USDC test pending", ui.paint("yellow", "USDC test pending")).replace(
                        "USDC pending", ui.paint("yellow", "USDC pending")
                    )
                )
            elif shown.startswith("Note: public URL"):
                painted_proxy.append(ui.paint("yellow", shown))
            else:
                painted_proxy.append(shown)
        add(ui.card(_proxy_card_title(body), painted_proxy, tone="cyan"))
    for line in sections["extra"]:
        shown = _shown(line)
        if shown.startswith("USDC ") or shown.startswith("Status: Lightning OK"):
            add([ui.paint("yellow", shown)])
        else:
            add(ui.line(shown))
    for line in sections["warnings"]:
        add(ui.card("! Warning", [_shown(line)], tone="yellow"))
    if sections["status"]:
        status = _shown(str(sections["status"]))
        if "USDC pending" in status:
            add([ui.paint("yellow", status)])
        elif sections["warnings"] and not status.startswith("! "):
            add([ui.paint("yellow", ui.warn) + " " + ui.inline(status)])
        else:
            add(ui.line(status))
    proxy = body.get("proxy") if isinstance(body.get("proxy"), dict) else None
    if body.get("mode") not in {"protect", "sdk", "gate"} and proxy is not None and proxy.get("running") is False:
        from satsgate.startcard import proxy_run_location_lines

        config = body.get("_config") or "satsgate-proxy.yaml"
        add(
            ui.card(
                "To start charging",
                [
                    "Proxy is not running yet.",
                    *proxy_run_location_lines(f"{invocation.proxy()} --config {config}"),
                ],
                tone="cyan",
            )
        )
    return rows


def _human_lines(body: dict[str, Any], *, has_referral: bool = False) -> list[str]:
    if body["error"]:
        lines = [str(body["error"]["message"])]
        follow = body.get("_human_follow")
        if isinstance(follow, list):
            lines.extend(str(item) for item in follow)
        elif body["error"].get("fix"):
            lines.append(str(body["error"]["fix"]))
        return lines
    if body.get("scope") == "account":
        return _dashboard_plain(body)
    lines: list[str] = []
    account = body["account"] or {}
    preview = str(account.get("key_preview") or "")
    title = "Account"
    lines.append(f"{title} {preview} (fingerprint {account.get('fingerprint')})")
    if account.get("suspended"):
        lines.append("The account is suspended.")
    lines.append(f"Lightning Address: {body['payee_lightning_address'] or 'not set'}")
    terms = body.get("terms")
    if terms is not None:
        if terms["accepted"]:
            lines.append(f"Terms: accepted (version {terms['version']})")
            if has_referral and terms.get("referral_needs_terms") is True:
                lines.append(f"Referral credit needs the newer terms. Accept them: {invocation.cli()} status --accept-terms")
        elif terms["can_charge"]:
            lines.append(
                f"Terms: not accepted yet (version {terms['version']}). {terms_flow.grace_sentence(terms['grace_until'])}"
            )
        else:
            lines.append(f"Terms: not accepted (version {terms['version']}). Buyers cannot pay until you accept.")
    if (body.get("usdc") or {}).get("payee_flagged"):
        lines.append("Paid service: paused for this account (Lightning and USDC).")
    lud21 = body["lud21"]
    if lud21 is not None:
        if lud21["supported"] is False:
            lines.append("LUD-21: not supported by your Lightning Address")
        else:
            state = {True: "advertises LUD-21 verify", None: "not checked"}[lud21["supported"]]
            when = _checked_phrase(lud21.get("checked_at"))
            lines.append(f"LUD-21: {state}{when}")
    quota = body["quota"] or {}
    lines.append(f"Free unlocks left this month: {quota.get('free_unlocks_left')} ({_reset_phrase(quota.get('resets_at'))})")
    lines.append(_balance_line(body))
    for action in body.get("action_required") or []:
        reason = action.get("reason")
        if reason == "balance_low":
            lines.append(f"{action['detail']} Top up: {action['command']}")
        elif reason == "balance_zero":
            lines.append(f"{action['detail']} Run: {action['command']}")
        elif reason == "free_quota_low":
            lines.append(f"{action['detail']} Top up: {action['command']}")
    usage = body["usage_24h"]
    if usage:
        lines.append(f"Paid unlocks in the last 24 h: {usage.get('paid_unlocks')}")
    mode = body.get("mode")
    if mode == "gate":
        gate = body.get("gate") or {}
        lines.append(
            f"Mode: hosted gate, site {gate.get('site')}, {gate.get('routes')} "
            f"{'route' if gate.get('routes') == 1 else 'routes'} sold (list or change them: {invocation.cli()} price)"
        )
        secret = {True: "in .env, matches the site", False: "in .env, does not match the site", None: "in .env"}[gate.get("secret_matches")]
        lines.append(f"Site secret: {secret if gate.get('secret_in_env') else 'not in .env'}")
    if mode in {"protect", "sdk"}:
        lines.extend(_mode_lines(body))
        proxy = None
    else:
        proxy = body["proxy"]
    if mode in {"protect", "sdk", "gate"}:
        pass
    elif proxy is None:
        if not (body["sites"] and body["sites"]["count"]):  # a hosted-gate-only folder has no proxy by design
            lines.append("Proxy config: not found")
    else:
        running = {True: "running", False: "not running", None: "not checked"}[proxy["running"]]
        lines.append(f"Proxy {proxy['listen']}: {running}")
        public = body.get("public_url")
        pending = bool(body.get("usdc_pending_public_url"))
        if public:
            lines.append(f"Public URL: {public}")
        elif pending:
            lines.append("Public URL: not set")
        if pending:
            proxy_running = proxy.get("running") is True and not body.get("_pending_upload")
            sync = "Sync: prices applied · USDC pending" if proxy_running else "Sync: waiting for proxy · USDC pending"
            lines.append(sync)
        from satsgate.publicurl import http_or_loopback_note

        note = http_or_loopback_note(str(public)) if public and not pending else None
        if note and any(isinstance(route, dict) and route.get("usdc") for route in body.get("routes") or []):
            lines.append(note)
    lines.extend(_route_human_lines(body))
    if body.get("free_paths") and mode not in {"protect", "sdk"}:
        lines.append("Free paths: " + ", ".join(body["free_paths"]))
    sites = body["sites"]
    if sites and sites["count"]:
        lines.append(f"Hosted gate: {sites['count']} {'site' if sites['count'] == 1 else 'sites'}, {sites['live']} live")
        for item in sites.get("items") or []:
            if item["live"]:
                lines.append(f"  {item['slug']}: live at {item['gate_url']}")
            else:
                why = (item["why_not_live"] or [{}])[0]
                if mode == "gate" and why.get("code") in {"origin_not_verified", "recheck_needed"}:
                    lines.append(f"  {item['slug']}: not live yet. The origin check has not passed.")
                    continue
                lines.append(
                    f"  {item['slug']}: not live yet. {why.get('detail') or f'Ask for the reason with {invocation.cli()} status --json.'}"
                )
    lud21_unsupported = bool(lud21 and lud21.get("supported") is False)
    guide_fix = guide.guide_step("init", replace=True)
    pending_step = None
    if body.get("usdc_pending_public_url"):
        from satsgate.usdcnotice import next_step_command

        pending_step = next_step_command(remote=False)
    for step in body["next_steps"]:
        if lud21_unsupported and step == guide_fix:
            continue
        if _proxy_down(body) and str(step).startswith("The proxy is not answering."):
            continue
        if pending_step and step == pending_step:
            continue
        lines.append(step)
    lud21_said = False
    for code in body.get("warnings") or []:
        if not code:
            continue
        if str(code) == "lud21_not_supported":
            if not lud21_said:
                lines.extend(_lud21_fix_lines())
                lud21_said = True
            continue
        sentence = _warning_sentence(str(code), body)
        if sentence and sentence not in lines:
            lines.append(sentence)
    lines.append(_status_line(body))
    hint = _pending_status_hint(body)
    if hint and hint != lines[-1]:
        lines.append(hint)
    return lines


def _reset_phrase(raw: Any) -> str:
    day = terms_flow.human_day(raw)
    if day is None:
        return f"resets {raw}"
    return f"resets on {day}"


def _checked_phrase(raw: Any) -> str:
    day = terms_flow.human_day(raw)
    if day is None:
        return ""
    return f" (checked on {day})"


def _proxy_down(body: dict[str, Any]) -> bool:
    mode = body.get("mode")
    proxy = body.get("proxy") if isinstance(body.get("proxy"), dict) else None
    return mode not in {"protect", "sdk", "gate"} and proxy is not None and proxy.get("running") is False


def _lud21_fix_lines() -> list[str]:
    data = guide.providers()
    names = ", ".join(data["providers"])
    command = (
        f"{invocation.cli()} init --lightning-address YOUR_NEW_LIGHTNING_ADDRESS --replace-lightning-address"
    )
    return [
        (
            "! Your Lightning Address does not support automatic payment checks (LUD-21). "
            "Buyers can still pay, but agents must send the payment proof (preimage) by hand."
        ),
        f"To fix it: get a Lightning Address that supports LUD-21, then run: {command}",
        (
            f"Providers that supported it on {terms_flow.human_day(data['checked_on']) or data['checked_on']}: {names}. "
            "Satsgate checks your own address, and that check is what counts."
        ),
    ]


def _address_not_checked(body: dict[str, Any]) -> bool:
    return any(str(step).startswith("Run satsgate status --check-address") for step in body.get("next_steps") or [])


def _balance_line(body: dict[str, Any]) -> str:
    text = f"Prepaid balance: {modes.balance_text(body.get('balance_msat'), body.get('balance_sats'))}"
    balance_msat = body.get("balance_msat")
    if not isinstance(balance_msat, int) or isinstance(balance_msat, bool):
        sats = body.get("balance_sats")
        balance_msat = sats * 1000 if isinstance(sats, int) and not isinstance(sats, bool) else None
    if isinstance(balance_msat, int) and not isinstance(balance_msat, bool):
        unlocks = balance_msat // 2000
        if unlocks > 0:
            word = "unlock" if unlocks == 1 else "unlocks"
            text += f" (about {unlocks:,} paid {word} at the standard 2-sat rate)"
    return text


def _warning_sentence(code: str, body: dict[str, Any]) -> str:
    notes = body.get("_notes") if isinstance(body.get("_notes"), dict) else {}
    custom = notes.get(code) if isinstance(notes, dict) else None
    if isinstance(custom, str) and custom:
        return custom
    known = {
        "lud21_not_supported": (
            "! Your Lightning Address does not support automatic payment checks (LUD-21). Agents can still pay with a preimage."
        ),
        "config_not_readable": "! The proxy config could not be read.",
        "prices_file_unreadable": "! The prices file could not be read.",
        "restart_to_apply": "! The running proxy still charges a different price than the file. Restart it to apply.",
        "no_lightning_address": "! No Lightning Address is set.",
        "account_suspended": "! The account is suspended.",
        "terms_not_accepted": "! The terms are not accepted, so buyers cannot pay yet.",
        "usdc_payee_flagged": "! Paid service is paused because the payout address is blocked.",
        "usdc_payee_not_verified": "! USDC is on for a route, but the wallet is not connected.",
        "balance_zero": "! Prepaid balance is zero and this month's free unlocks are used.",
        "balance_low": "! Prepaid balance is low.",
        "free_quota_low": "! Free quota is running low.",
        "terms_not_recorded": "! The terms acceptance could not be recorded.",
    }
    if code in known:
        return known[code]
    words = code.replace("_", " ")
    return f"! {words[:1].upper()}{words[1:]}."


def _status_line(body: dict[str, Any]) -> str:
    if body.get("exit_code") != 0:
        return f"! Status: needs attention ({body.get('status')})."
    mode = body.get("mode")
    proxy = body.get("proxy") if isinstance(body.get("proxy"), dict) else None
    if mode not in {"protect", "sdk", "gate"} and proxy is not None and proxy.get("running") is False:
        config = body.get("_config") or "satsgate-proxy.yaml"
        command = f"{invocation.proxy()} --config {config}"
        return (
            "! Status: not charging. The proxy is not running yet. "
            "Open a separate terminal window (not this menu), go to the project folder, and run: "
            f"{command}"
        )
    if mode in {"protect", "sdk"}:
        return "! Status: app not checked"
    sites = body.get("sites") if isinstance(body.get("sites"), dict) else None
    gate = body.get("gate") if isinstance(body.get("gate"), dict) else None
    if mode == "gate" and (not gate or not gate.get("live") or (sites and sites.get("live") == 0 and sites.get("count"))):
        return "! Status: site not live yet"
    if body.get("usdc_pending_public_url") and body.get("exit_code") == 0 and not _proxy_down(body):
        from satsgate.usdcnotice import pending_status_line, yaml_owned

        return pending_status_line(
            remote=False,
            owned_yaml=yaml_owned(Path.cwd(), str(body.get("_config") or "satsgate-proxy.yaml")),
        )
    if _address_not_checked(body):
        return "Status: OK. Lightning Address not checked yet."
    return "Status: OK."


def _pending_status_hint(body: dict[str, Any]) -> str | None:
    if not body.get("usdc_pending_public_url"):
        return None
    from satsgate.usdcnotice import pending_hint, pending_status_line, yaml_owned

    root = Path.cwd()
    owned_yaml = yaml_owned(root, str(body.get("_config") or "satsgate-proxy.yaml"))
    if body.get("exit_code") == 0 and not _proxy_down(body):
        return pending_status_line(remote=False, owned_yaml=owned_yaml)
    test_mode = any(
        isinstance(route, dict) and route.get("usdc_mode") == "test" for route in body.get("routes") or []
    )
    return pending_hint(test_mode=test_mode, remote=False, owned_yaml=owned_yaml)
