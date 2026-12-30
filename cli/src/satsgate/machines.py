"""Machine registration, link codes, and installation helpers for the CLI."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import yaml

from satsgate import account_store, files, invocation, machine_store, modes
from satsgate.catalog import to_glob as price_table_glob
from satsgate.coreapi import ApiError, request
from satsgate.publicurl import http_base, old_core_public_url, omit_empty_public_url, strip_public_url

APPROVE_AT = (
    "On a machine that already has your account, open the Satsgate Dashboard and "
    "choose m) machines, then a) approve."
)
LINK_EXPIRED = "That code expired. Run init again on that machine to get a new one."
LINK_MISSING = "No machine is waiting with that code. Check the code shown on the new machine."
MACHINE_REMOVED = (
    "This machine was removed from the account. Link it again with a new link code."
)
SAVED_REMOTE = (
    "Saved in Satsgate. This change stays queued until the service starts on {machine}."
)
POLL_SECONDS = 2.5


def public_request(
    api_url: str,
    method: str,
    path: str,
    *,
    transport: Any = None,
    json_body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    return request(api_url, method, path, key="", transport=transport, json_body=json_body)


def keyed(
    api_url: str,
    method: str,
    path: str,
    *,
    key: str,
    transport: Any = None,
    json_body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    return request(api_url, method, path, key=key, transport=transport, json_body=json_body)


def error_code(data: dict[str, Any]) -> str:
    code = data.get("error")
    return str(code) if isinstance(code, str) and code else "request_failed"


def error_detail(data: dict[str, Any], fallback: str) -> str:
    detail = data.get("detail")
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    return fallback


def _installations_without_public_url(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    for item in items:
        copy = dict(item)
        config = copy.get("config")
        if isinstance(config, dict):
            copy["config"] = strip_public_url(config)
        cleaned.append(copy)
    return cleaned


def local_installations() -> list[dict[str, Any]]:
    """Current local project configs, without changing any prices."""
    found: list[dict[str, Any]] = []
    for name, folder in account_store.read_projects().items():
        path = Path(folder)
        if not path.is_dir():
            continue
        config = local_config(path)
        item: dict[str, Any] = {"project": name}
        if config is not None:
            item["config"] = config
        found.append(item)
    return found


def local_config(root: Path, *, explicit_usdc_off: bool = False) -> dict[str, Any] | None:
    recorded = None
    try:
        recorded = modes.read_mode(root)
    except Exception:
        recorded = None
    mode = str((recorded or {}).get("mode") or "proxy")
    kind = str((recorded or {}).get("kind") or "api")
    service_url = None
    usdc = "off"
    routes: list[dict[str, Any]] = []
    default_price: int | None = 10
    detection = "ok"
    detection_path = root / ".satsgate" / "detection.json"
    if detection_path.is_file() and not detection_path.is_symlink():
        try:
            saved = json.loads(files.read_text(detection_path))
        except (OSError, ValueError, files.FileRefusal):
            saved = None
        if isinstance(saved, dict) and saved.get("detection") in {"ok", "pending_unreachable", "pending_no_listing"}:
            detection = str(saved["detection"])
        if isinstance(saved, dict) and not service_url and isinstance(saved.get("service_url"), str) and saved["service_url"].strip():
            service_url = saved["service_url"].strip()
    yaml_path = root / "satsgate-proxy.yaml"
    prices_name = (recorded or {}).get("prices_file") or modes.PRICES_FILE
    prices_path = root / str(prices_name)
    public_url = ""
    if mode == "proxy" and yaml_path.is_file() and not yaml_path.is_symlink():
        try:
            data = yaml.safe_load(files.read_text(yaml_path))
        except (OSError, yaml.YAMLError, files.FileRefusal):
            data = None
        if isinstance(data, dict):
            service_url = _service_url_from_yaml(data)
            routes, default_price, usdc, kind = _routes_from_yaml(data, kind)
            public_url = http_base(str((data.get("server") or {}).get("public_base") or ""))
            if usdc == "off" and not explicit_usdc_off:
                from satsgate.syncstate import pending_usdc_mode

                pending = pending_usdc_mode(root, yaml_data=data)
                if pending == "live":
                    usdc = "on"
                elif pending == "test":
                    usdc = "test"
    elif prices_path.is_file() and not prices_path.is_symlink():
        try:
            data = json.loads(files.read_text(prices_path))
        except (OSError, ValueError, files.FileRefusal):
            data = None
        if isinstance(data, dict):
            routes, default_price, usdc = _routes_from_prices(data)
    elif mode == "gate":
        gate_path = root / "satsgate-gate.json"
        if gate_path.is_file() and not gate_path.is_symlink():
            try:
                data = json.loads(files.read_text(gate_path))
            except (OSError, ValueError, files.FileRefusal):
                data = None
            if isinstance(data, dict):
                service_url = str(data.get("public_url") or data.get("origin") or "") or None
    document = {
        "schema": 1,
        "mode": mode if mode in {"proxy", "protect", "sdk", "gate"} else "proxy",
        "kind": "mcp" if kind == "mcp" else "api",
        "service_url": service_url,
        "usdc": usdc if usdc in {"off", "on", "test"} else "off",
        "routes": routes,
        "default_price_sats": default_price,
        "detection": detection,
    }
    if public_url:
        document["public_url"] = public_url
    return document


def _service_url_from_yaml(data: dict[str, Any]) -> str | None:
    upstream = data.get("upstream")
    if isinstance(upstream, str) and upstream.strip():
        return upstream.strip()
    if isinstance(upstream, dict):
        url = upstream.get("url") or upstream.get("base_url")
        if isinstance(url, str) and url.strip():
            return url.strip()
    return None


def _routes_from_yaml(data: dict[str, Any], kind: str) -> tuple[list[dict[str, Any]], int | None, str, str]:
    routes: list[dict[str, Any]] = []
    default_price: int | None = 10
    usdc = "off"
    found_kind = kind
    for item in data.get("routes") or []:
        if not isinstance(item, dict):
            continue
        if item.get("x402"):
            usdc = "test" if str(item.get("x402_mode") or "test") == "test" else "on"
        mcp = item.get("mcp")
        if isinstance(mcp, dict):
            found_kind = "mcp"
            tools = mcp.get("tools") if isinstance(mcp.get("tools"), dict) else {}
            for name, value in tools.items():
                price = value.get("price_sats") if isinstance(value, dict) else value
                routes.append({"path": str(name), "price_sats": _price_sats(price)})
            default = mcp.get("default")
            if isinstance(default, dict):
                default_price = _price_sats(default.get("price_sats"))
            elif default == "free":
                default_price = 0
            continue
        path = item.get("path")
        if isinstance(path, str) and path:
            price = item.get("price_sats")
            if path in {"/**", "*"}:
                default_price = _price_sats(price)
            else:
                glob = price_table_glob(path)
                replaced = False
                for existing in routes:
                    if existing["path"] == glob:
                        existing["price_sats"] = _price_sats(price)
                        replaced = True
                        break
                if not replaced:
                    routes.append({"path": glob, "price_sats": _price_sats(price)})
    listed = {item["path"] for item in routes}
    for path in data.get("free_paths") or []:
        if isinstance(path, str) and path:
            glob = price_table_glob(path)
            if glob not in listed:
                routes.append({"path": glob, "price_sats": 0})
                listed.add(glob)
    return routes, default_price, usdc, found_kind


def _routes_from_prices(data: dict[str, Any]) -> tuple[list[dict[str, Any]], int | None, str]:
    routes: list[dict[str, Any]] = []
    default_price: int | None = 10
    usdc = str(data.get("usdc") or "off")
    rows = data.get("routes") or data.get("prices") or data.get("tools") or []
    if isinstance(rows, dict):
        for name, value in rows.items():
            price = value.get("price_sats") if isinstance(value, dict) else value
            if str(name) in {"/**", "*"}:
                default_price = _price_sats(price)
            else:
                routes.append({"path": str(name), "price_sats": _price_sats(price)})
    elif isinstance(rows, list):
        for item in rows:
            if not isinstance(item, dict):
                continue
            path = item.get("path") or item.get("name")
            if not path:
                continue
            if str(path) in {"/**", "*"}:
                default_price = _price_sats(item.get("price_sats"))
            else:
                routes.append({"path": str(path), "price_sats": _price_sats(item.get("price_sats"))})
    if "default_price_sats" in data:
        default_price = _price_sats(data.get("default_price_sats"))
    elif "default_sats" in data:
        default_price = _price_sats(data.get("default_sats"))
    listed = {item["path"] for item in routes}
    for path in data.get("free") or []:
        if isinstance(path, str) and path and path not in listed:
            routes.append({"path": path, "price_sats": 0})
    return routes, default_price, usdc if usdc in {"off", "on", "test"} else "off"


def _price_sats(value: Any) -> int:
    if value in {None, "free"}:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 10


def maybe_register_existing(
    api_url: str,
    *,
    transport: Any = None,
) -> dict[str, Any] | None:
    """Register a machine that still has sg_ and no machine.env. Fall back on 404 or network errors."""
    if account_store.account_file_is_read_only():
        return machine_store.read_machine()
    existing = machine_store.read_machine()
    if existing is not None:
        try:
            from satsgate.machinesync import report

            report(api_url, transport=transport)
        except Exception:
            pass
        return existing
    if account_store.read_account_key():
        try:
            from satsgate.machinesync import report

            report(api_url, transport=transport)
        except Exception:
            pass
    account_key = account_store.read_account_key()
    if not account_key or not account_key.startswith("sg_"):
        return None
    ref = machine_store.existing_machine_ref()
    body = {
        "machine_ref": ref,
        "name": machine_store.suggested_name(),
        "issue_key": True,
        "installations": local_installations(),
    }
    try:
        status, data = keyed(
            api_url,
            "POST",
            "/v1/machines/register",
            key=account_key,
            transport=transport,
            json_body=body,
        )
    except ApiError:
        return None
    if old_core_public_url(status, data):
        body["installations"] = _installations_without_public_url(body["installations"])
        try:
            status, data = keyed(
                api_url,
                "POST",
                "/v1/machines/register",
                key=account_key,
                transport=transport,
                json_body=body,
            )
        except ApiError:
            return None
    if status == 404:
        return None
    if status >= 400:
        return None
    machine = data.get("machine") if isinstance(data.get("machine"), dict) else {}
    machine_key = data.get("machine_key")
    if not isinstance(machine_key, str) or not machine_key.startswith("sgm_"):
        current = machine_store.read_machine()
        if current is not None:
            return current
        return None
    machine_store.write_machine(
        key=machine_key,
        machine_id=int(machine.get("id") or 0),
        public_id=str(machine.get("public_id") or ""),
        name=str(machine.get("name") or machine_store.suggested_name()),
        machine_ref=ref,
        core_url=api_url if api_url.rstrip("/") != account_store.DEFAULT_CORE else None,
    )
    store_local_installation_configs(api_url, machine_key, transport=transport)
    return machine_store.read_machine()


def register_new_machine(api_url: str, key: str, *, transport: Any = None) -> dict[str, Any] | None:
    ref = machine_store.existing_machine_ref()
    status, data = keyed(
        api_url,
        "POST",
        "/v1/machines/register",
        key=key,
        transport=transport,
        json_body={
            "machine_ref": ref,
            "name": machine_store.suggested_name(),
            "issue_key": True,
            "installations": local_installations(),
        },
    )
    if old_core_public_url(status, data):
        status, data = keyed(
            api_url,
            "POST",
            "/v1/machines/register",
            key=key,
            transport=transport,
            json_body={
                "machine_ref": ref,
                "name": machine_store.suggested_name(),
                "issue_key": True,
                "installations": _installations_without_public_url(local_installations()),
            },
        )
    if status >= 400:
        return None
    machine = data.get("machine") if isinstance(data.get("machine"), dict) else {}
    machine_key = data.get("machine_key")
    if not isinstance(machine_key, str) or not machine_key.startswith("sgm_"):
        return machine_store.read_machine()
    machine_store.write_machine(
        key=machine_key,
        machine_id=int(machine.get("id") or 0),
        public_id=str(machine.get("public_id") or ""),
        name=str(machine.get("name") or machine_store.suggested_name()),
        machine_ref=ref,
        core_url=api_url if api_url.rstrip("/") != account_store.DEFAULT_CORE else None,
    )
    return machine_store.read_machine()


def _installation_id_for(
    api_url: str,
    key: str,
    *,
    project: str,
    machine_id: int | None,
    transport: Any = None,
) -> int | None:
    found, _failed = _lookup_installation_id(
        api_url, key, project=project, machine_id=machine_id, transport=transport
    )
    return found


def _lookup_installation_id(
    api_url: str,
    key: str,
    *,
    project: str,
    machine_id: int | None,
    transport: Any = None,
) -> tuple[int | None, bool]:
    path = "/v1/installations"
    query = []
    if project:
        query.append(f"project={quote(project)}")
    if machine_id is not None:
        query.append(f"machine_id={int(machine_id)}")
    if query:
        path = path + "?" + "&".join(query)
    try:
        status, listed = keyed(api_url, "GET", path, key=key, transport=transport)
    except ApiError:
        return None, True
    if status >= 400:
        return None, True
    for item in listed.get("installations") or []:
        if isinstance(item, dict) and str(item.get("project") or "") == project:
            found = item.get("id")
            if found is not None:
                return int(found), False
    return None, False


@dataclass
class ConfigUploadResult:
    status: Literal["ok", "no_key", "no_installation", "old_core_public_url", "failed"]
    detail: str | None = None


def store_project_config_result(
    api_url: str,
    key: str,
    root: Path,
    *,
    installation_id: int | None = None,
    transport: Any = None,
    explicit_usdc_off: bool = False,
) -> ConfigUploadResult:
    """Write this folder's real config to Satsgate and report a precise outcome."""
    if not key:
        return ConfigUploadResult("no_key")
    document = local_config(root, explicit_usdc_off=explicit_usdc_off)
    if document is None:
        return ConfigUploadResult("failed", "no local config")
    recorded = account_store.read_project(root) or {}
    project = str(recorded.get("name") or "")
    machine = machine_store.read_machine()
    machine_id = int(machine["id"]) if machine and machine.get("id") is not None else None
    found = installation_id
    lookup_failed = False
    if found is None:
        if not project:
            return ConfigUploadResult("no_installation")
        found, lookup_failed = _lookup_installation_id(
            api_url, key, project=project, machine_id=machine_id, transport=transport
        )
    if lookup_failed:
        return ConfigUploadResult("failed", "installation lookup failed")
    if found is None:
        return ConfigUploadResult("no_installation")
    try:
        status, current = keyed(
            api_url, "GET", f"/v1/installations/{int(found)}/config", key=key, transport=transport
        )
    except ApiError as exc:
        return ConfigUploadResult("failed", str(exc))
    if status == 404:
        return ConfigUploadResult("no_installation")
    if status >= 400:
        return ConfigUploadResult("failed", error_detail(current, "Could not read stored config."))
    revision = current.get("revision")
    stored = current.get("config") if isinstance(current.get("config"), dict) else None
    from satsgate.syncstate import pending_usdc_mode, record_digest

    pending = pending_usdc_mode(root)
    if (
        not explicit_usdc_off
        and document.get("usdc") == "off"
        and pending == "unknown"
        and isinstance(stored, dict)
    ):
        stored_usdc = str(stored.get("usdc") or "off")
        if stored_usdc in {"on", "test"}:
            document["usdc"] = stored_usdc
        elif stored_usdc == "off":
            yaml_path = root / "satsgate-proxy.yaml"
            if yaml_path.is_file():
                record_digest(root, yaml_path, sync_warning="", pending_usdc_mode=None)
    document = omit_empty_public_url(document)
    if stored == document:
        yaml_path = root / "satsgate-proxy.yaml"
        if yaml_path.is_file():
            record_digest(root, yaml_path, pending_upload=False)
        return ConfigUploadResult("ok")
    try:
        put_status, body = keyed(
            api_url,
            "PUT",
            f"/v1/installations/{int(found)}/config",
            key=key,
            transport=transport,
            json_body={"config": document, "base_revision": revision, "summary": "Saved by init"},
        )
    except ApiError as exc:
        return ConfigUploadResult("failed", str(exc))
    if old_core_public_url(put_status, body) and "public_url" in document:
        try:
            put_status, body = keyed(
                api_url,
                "PUT",
                f"/v1/installations/{int(found)}/config",
                key=key,
                transport=transport,
                json_body={
                    "config": strip_public_url(document),
                    "base_revision": revision,
                    "summary": "Saved by init",
                },
            )
        except ApiError as exc:
            return ConfigUploadResult("failed", str(exc))
        if put_status < 400:
            yaml_path = root / "satsgate-proxy.yaml"
            if yaml_path.is_file():
                record_digest(root, yaml_path, pending_upload=False)
            return ConfigUploadResult("old_core_public_url")
        return ConfigUploadResult("failed", error_detail(body, "Could not save that change."))
    if put_status >= 400:
        return ConfigUploadResult("failed", error_detail(body, "Could not save that change."))
    yaml_path = root / "satsgate-proxy.yaml"
    if yaml_path.is_file():
        record_digest(root, yaml_path, pending_upload=False)
    return ConfigUploadResult("ok")


def store_project_config(
    api_url: str,
    key: str,
    root: Path,
    *,
    installation_id: int | None = None,
    transport: Any = None,
) -> bool:
    """Write this folder's real config to Satsgate so a remote Project Menu can read it."""
    result = store_project_config_result(
        api_url, key, root, installation_id=installation_id, transport=transport
    )
    return result.status in {"ok", "old_core_public_url"}


def store_local_installation_configs(api_url: str, key: str, *, transport: Any = None) -> None:
    """After an automatic machine registration, store each local project's config."""
    for name, folder in account_store.read_projects().items():
        path = Path(folder)
        if not path.is_dir():
            continue
        recorded = account_store.read_project(path) or {}
        project = str(recorded.get("name") or name)
        machine = machine_store.read_machine()
        machine_id = int(machine["id"]) if machine and machine.get("id") is not None else None
        installation_id = _installation_id_for(
            api_url, key, project=project, machine_id=machine_id, transport=transport
        )
        store_project_config(
            api_url, key, path, installation_id=installation_id, transport=transport
        )


def new_poll_token() -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return token, digest


def request_link_code(api_url: str, *, transport: Any = None) -> dict[str, Any]:
    token, digest = new_poll_token()
    status, data = public_request(
        api_url,
        "POST",
        "/v1/machine-links",
        transport=transport,
        json_body={"poll_token_hash": digest, "suggested_name": machine_store.suggested_name()},
    )
    if status >= 400:
        raise ApiError(status, error_code(data), error_detail(data, "Could not request a link code."), data)
    data = dict(data)
    data["poll_token"] = token
    return data


def poll_link(api_url: str, code: str, poll_token: str, *, transport: Any = None) -> tuple[int, dict[str, Any]]:
    return public_request(
        api_url,
        "POST",
        "/v1/machine-links/poll",
        transport=transport,
        json_body={"code": code, "poll_token": poll_token},
    )


def save_approved_machine(api_url: str, payload: dict[str, Any], *, machine_ref: str | None = None) -> dict[str, Any]:
    machine = payload.get("machine") if isinstance(payload.get("machine"), dict) else {}
    key = str(payload.get("machine_key") or "")
    ref = machine_ref or machine_store.existing_machine_ref()
    machine_store.write_machine(
        key=key,
        machine_id=int(machine.get("id") or 0),
        public_id=str(machine.get("public_id") or ""),
        name=str(machine.get("name") or machine_store.suggested_name()),
        machine_ref=ref,
        core_url=api_url if api_url.rstrip("/") != account_store.DEFAULT_CORE else None,
    )
    machine_store.clear_pending_link()
    return machine_store.read_machine() or {}


def ensure_installation_key(
    api_url: str,
    key: str,
    *,
    project: str,
    machine_id: int | None,
    copy_config: bool,
    reissue_key: bool,
    transport: Any = None,
    project_folder: Path | str | None = None,
) -> tuple[int, dict[str, Any]]:
    body: dict[str, Any] = {
        "project": project,
        "copy_config": copy_config,
        "reissue_key": reissue_key,
    }
    if machine_id is not None:
        body["machine_id"] = int(machine_id)
    try:
        body["project_folder"] = str(Path.cwd() if project_folder is None else project_folder)
    except Exception:
        pass
    status, payload = keyed(api_url, "POST", "/v1/installations", key=key, transport=transport, json_body=body)
    if status >= 400 and "project_folder" in body:
        body.pop("project_folder", None)
        return keyed(api_url, "POST", "/v1/installations", key=key, transport=transport, json_body=body)
    return status, payload


def relative_when(stamp: Any, *, now: int | None = None) -> str:
    try:
        value = int(stamp)
    except (TypeError, ValueError):
        return "unknown"
    current = int(time.time() if now is None else now)
    delta = max(0, current - value)
    if delta < 45:
        return "just now"
    if delta < 90:
        return "1 min ago"
    if delta < 3600:
        return f"{delta // 60} min ago"
    if delta < 5400:
        return "1 hour ago"
    if delta < 86400:
        return f"{delta // 3600} hours ago"
    if delta < 172800:
        return "1 day ago"
    if delta < 7 * 86400:
        return f"{delta // 86400} days ago"
    return time.strftime("%d %b %Y", time.gmtime(value))


def expires_in(stamp: Any, *, now: int | None = None) -> str:
    try:
        value = int(stamp)
    except (TypeError, ValueError):
        return "soon"
    current = int(time.time() if now is None else now)
    left = max(0, value - current)
    if left < 60:
        return "less than 1 min"
    minutes = max(1, left // 60)
    if minutes == 1:
        return "1 min"
    return f"{minutes} min"


def project_count_label(count: int) -> str:
    return "1 project" if count == 1 else f"{count} projects"


def machine_line(machine: dict[str, Any], *, this_id: int | None, numbered: int | None = None) -> str:
    name = str(machine.get("name") or "machine")
    count = int(machine.get("installations_count") or 0)
    prefix = f"{numbered}) " if numbered is not None else ""
    if this_id is not None and int(machine.get("id") or 0) == int(this_id):
        seen = "this machine"
    elif machine.get("last_seen_at"):
        seen = f"last seen {relative_when(machine.get('last_seen_at'))}"
    else:
        seen = "not seen yet"
    return f"  {prefix}{name} · {seen} · {project_count_label(count)}"


def pending_line(item: dict[str, Any]) -> str:
    code = str(item.get("code") or "")
    suggested = str(item.get("suggested_name") or "machine")
    requested = relative_when(item.get("requested_at") or item.get("reviewed_at"))
    expiry = expires_in(item.get("expires_at"))
    return f"  {code} · suggested: {suggested} · requested {requested} · expires in {expiry}"


def last_change_line(changes: list[Any]) -> str | None:
    if not changes:
        return None
    first = changes[0] if isinstance(changes[0], dict) else None
    if not first:
        return None
    summary = str(first.get("summary") or "updated")
    stamp = first.get("changed_at")
    try:
        when = time.strftime("%d %b %H:%M", time.gmtime(int(stamp)))
    except (TypeError, ValueError, OSError):
        when = "unknown"
    machine = str(first.get("changed_by_machine_name") or "unknown")
    return f"Last change: {summary} · {when} · from {machine}"


SAVED_REMOTE_ONLINE = "Saved in Satsgate. This change applies automatically while the service is running on {machine}."
ONLINE_SECONDS = 120


def applied_on_machine(mode: str) -> bool:
    return mode in {"proxy", "protect", "sdk", "gate"}


def machine_is_online(last_seen_at: Any, *, now: int | None = None) -> bool:
    try:
        seen = int(last_seen_at)
    except (TypeError, ValueError):
        return False
    current = int(time.time() if now is None else now)
    return current - seen <= ONLINE_SECONDS


def remote_saved_notice(
    machine: str,
    mode: str,
    *,
    online: bool = False,
    last_applied_revision: object = None,
    this_machine: bool = False,
) -> str | None:
    if this_machine:
        return None
    applies_live = mode == "gate" or (
        mode in {"proxy", "protect", "sdk"} and last_applied_revision is not None
    )
    if applied_on_machine(mode) and online and applies_live:
        return SAVED_REMOTE_ONLINE.format(machine=machine)
    return SAVED_REMOTE.format(machine=machine)


def link_pending_body(link: dict[str, Any], *, command: str) -> dict[str, Any]:
    code = str(link.get("code") or "")
    expires_at = int(link.get("expires_at") or 0)
    remaining = max(0, expires_at - int(time.time()))
    return {
        "schema_version": 1,
        "ok": True,
        "exit_code": 0,
        "status": "link_pending",
        "link": {
            "code": code,
            "suggested_name": str(link.get("suggested_name") or machine_store.suggested_name()),
            "approve_at": APPROVE_AT,
            "expires_at": expires_at,
            "expires_in_seconds": remaining or int(link.get("expires_in_seconds") or 900),
        },
        "action_required": [
            {
                "reason": "machine_link_pending",
                "detail": (
                    f"Approve code {code} on a machine that already has your Satsgate account "
                    "(Dashboard -> m) machines -> a) approve), then re-run init. "
                    "Or pass --new-account to create a separate account."
                ),
                "command": command,
            }
        ],
    }


def resume_command() -> str:
    return f"{invocation.cli()} init --json"
