"""Outbound live config sync. Polls Satsgate; never accepts inbound connections."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlsplit

import httpx
import yaml

from satsgate_proxy.config import ConfigError, Settings, _http_base, settings_from_mapping
from satsgate_proxy.dotenv import read_dotenv
from satsgate_proxy.prices import PriceList, PricesError
from satsgate_proxy.sync_rules import carry_redetect, decide_without_digest, file_mtime
from satsgate_proxy.yaml_render import (
    collapse_route_entries,
    normalize_route_path,
    owned,
    render_owned_yaml,
    start_from_text,
    to_glob,
)

log = logging.getLogger("satsgate_proxy")

POLL_SECONDS = 5.0
STATE_FILE = Path(".satsgate") / "sync-state.json"
API_KEY_ENV = "SATSGATE_API_KEY"
API_URL_ENV = "SATSGATE_API_URL"
DEFAULT_API_URL = "https://api.satsgate.org"
USDC_NEEDS_PUBLIC_URL = "usdc_needs_public_url"
USDC_PUBLIC_URL_WARNING = (
    "config sync: applied prices and settings, but USDC (x402) is off until "
    "server.public_base is set in satsgate-proxy.yaml (your public HTTPS URL)."
)
REDETECT_BACKOFF = (60.0, 300.0, 900.0)


def installation_key() -> str | None:
    key = (os.environ.get(API_KEY_ENV) or "").strip()
    if not key:
        key = (read_dotenv(".env").get(API_KEY_ENV) or "").strip()
    if key.startswith("sgp_") and len(key) >= 12:
        return key
    return None


def api_base() -> str:
    url = (os.environ.get(API_URL_ENV) or "").strip()
    if not url:
        url = (read_dotenv(".env").get(API_URL_ENV) or "").strip()
    return (url or DEFAULT_API_URL).rstrip("/")


def file_digest(path: Path) -> str | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest()


def read_state(root: Path) -> dict[str, Any]:
    path = root / STATE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_state(root: Path, state: dict[str, Any]) -> None:
    directory = root / ".satsgate"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        current = read_state(root)
        current.update(state)
        tmp = directory / "sync-state.json.tmp"
        tmp.write_text(json.dumps(current, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(directory / "sync-state.json")
    except OSError:
        return


def origin_of(service_url: str | None) -> str | None:
    if not service_url:
        return None
    parts = urlsplit(service_url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}"


def usdc_mode(value: object) -> str:
    text = str(value or "off")
    if text in {"on", "live"}:
        return "live"
    if text == "test":
        return "test"
    return "off"


class CoreClient:
    def __init__(self, base: str, key: str, transport: httpx.BaseTransport | None = None) -> None:
        self.base = base.rstrip("/")
        self.key = key
        self.transport = transport

    def request(self, method: str, path: str, *, json_body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        try:
            with httpx.Client(timeout=10.0, transport=self.transport) as http:
                response = http.request(
                    method,
                    self.base + path,
                    headers={"X-Api-Key": self.key},
                    json=json_body,
                )
        except httpx.HTTPError:
            return 0, {}
        try:
            data = response.json()
        except ValueError:
            data = {}
        return response.status_code, data if isinstance(data, dict) else {}

    def installation_id(self) -> int | None:
        status, body = self.request("GET", "/v1/installation")
        if status != 200:
            return None
        installation = body.get("installation") if isinstance(body.get("installation"), dict) else {}
        found = installation.get("id")
        try:
            return int(found)
        except (TypeError, ValueError):
            return None


def document_from_prices(data: dict[str, Any], *, mode: str, service_url: str | None) -> dict[str, Any]:
    kind = "mcp" if data.get("kind") == "mcp" else "api"
    routes: list[dict[str, Any]] = []
    prices = data.get("prices") if isinstance(data.get("prices"), dict) else {}
    for path, sats in prices.items():
        try:
            routes.append({"path": str(path), "price_sats": int(sats)})
        except (TypeError, ValueError):
            continue
    default = data.get("default_sats", 20)
    try:
        default_price = int(default)
    except (TypeError, ValueError):
        default_price = 20
    for item in data.get("free") or []:
        if isinstance(item, str) and item and item not in prices:
            routes.append({"path": item, "price_sats": 0})
    return {
        "schema": 1,
        "mode": mode,
        "kind": kind,
        "service_url": service_url,
        "usdc": "on" if usdc_mode(data.get("usdc")) == "live" else usdc_mode(data.get("usdc")),
        "routes": routes,
        "default_price_sats": default_price,
        "detection": "ok",
    }


def prices_from_document(document: dict[str, Any]) -> dict[str, Any]:
    kind = "mcp" if document.get("kind") == "mcp" else "api"
    prices: dict[str, int] = {}
    free: list[str] = []
    for item in document.get("routes") or []:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        path = str(item["path"])
        if path in {"/**", "*"}:
            continue
        try:
            sats = int(item.get("price_sats") or 0)
        except (TypeError, ValueError):
            continue
        if sats <= 0:
            if path not in free:
                free.append(path)
            continue
        prices[path] = sats
    default = document.get("default_price_sats")
    try:
        default_sats = 0 if default is None else int(default)
    except (TypeError, ValueError):
        default_sats = 20
    payload: dict[str, Any] = {
        "version": 1,
        "kind": kind,
        "default_sats": default_sats,
        "prices": prices,
        "usdc": usdc_mode(document.get("usdc")),
    }
    if kind == "api":
        for path in ("/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico"):
            if path not in free and path not in prices:
                free.append(path)
        payload["free"] = free
    else:
        payload["free"] = free
    return payload


def _route_name(path: str, used: set[str]) -> str:
    raw = "".join(ch if ch.isalnum() else "-" for ch in path).strip("-") or "route"
    if not raw[0].isalnum():
        raw = "r" + raw
    name = raw[:56]
    counter = 2
    while name in used:
        name = f"{raw[:50]}-{counter}"
        counter += 1
    used.add(name)
    return name


def local_public_base(data: dict[str, Any] | None) -> str:
    """Non-empty server.public_base from the local YAML, if present."""
    if not isinstance(data, dict):
        return ""
    server = data.get("server") if isinstance(data.get("server"), dict) else {}
    return str(server.get("public_base") or "").strip()


def _valid_public_url(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or len(text) > 2048:
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return ""
    try:
        return _http_base(text, "public_url")
    except ConfigError:
        return ""


def old_core_public_url(status: int, body: dict[str, Any] | None) -> bool:
    payload = body if isinstance(body, dict) else {}
    return (
        status == 400
        and payload.get("error") == "invalid_config"
        and payload.get("field") == "public_url"
        and "unknown field" in str(payload.get("detail") or "").lower()
    )


def patch_yaml(data: dict[str, Any], document: dict[str, Any], *, x402_ready: bool | None = None) -> dict[str, Any]:
    updated = json.loads(json.dumps(data))
    origin = origin_of(str(document.get("service_url") or "") or None)
    if origin:
        upstream = updated.get("upstream") if isinstance(updated.get("upstream"), dict) else {}
        upstream["base_url"] = origin
        updated["upstream"] = upstream
    usdc = usdc_mode(document.get("usdc"))
    doc_url = _valid_public_url(document.get("public_url"))
    if doc_url:
        server = updated.get("server") if isinstance(updated.get("server"), dict) else {}
        server["public_base"] = doc_url
        updated["server"] = server
    effective_public = doc_url or local_public_base(updated)
    if x402_ready is None:
        x402_ready = bool(effective_public)
    apply_x402 = usdc != "off" and x402_ready
    routes = updated.get("routes") if isinstance(updated.get("routes"), list) else []
    kind_hint = "mcp" if document.get("kind") == "mcp" else "api"
    by_path: dict[str, dict[str, Any]] = {}
    for item in document.get("routes") or []:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        key = normalize_route_path(str(item.get("path")), kind=kind_hint)
        by_path[key] = item
    default = document.get("default_price_sats")
    kind = document.get("kind")
    free_paths = [str(item) for item in (updated.get("free_paths") or []) if isinstance(item, str)]
    kept: list[dict[str, Any]] = []
    seen: set[str] = set()
    used_names = {str(route.get("name")) for route in routes if isinstance(route, dict) and route.get("name")}
    catch_all: dict[str, Any] | None = None
    methods = ["GET", "POST", "PUT", "PATCH", "DELETE"]
    for route in routes:
        if not isinstance(route, dict):
            continue
        if not apply_x402:
            route.pop("x402", None)
            route.pop("x402_mode", None)
        else:
            route["x402"] = True
            route["x402_mode"] = "test" if usdc == "test" else "live"
        mcp = route.get("mcp")
        if isinstance(mcp, dict) or kind == "mcp":
            if not isinstance(mcp, dict):
                mcp = {"signal": "in_band"}
                route["mcp"] = mcp
            tools: dict[str, Any] = {}
            for name, item in by_path.items():
                if name in {"*", "/**"}:
                    continue
                try:
                    sats = int(item.get("price_sats") or 0)
                except (TypeError, ValueError):
                    continue
                tools[name] = "free" if sats <= 0 else {"price_sats": sats, "access": "per_request"}
            mcp["tools"] = tools
            if default is not None:
                mcp["default"] = (
                    "free" if int(default) <= 0 else {"price_sats": int(default), "access": "per_request"}
                )
            kept.append(route)
            continue
        path = normalize_route_path(str(route.get("path") or ""), kind="api")
        route["path"] = path
        if path in {"/**", "*"}:
            catch_all = route
            if default is not None:
                route["price_sats"] = int(default)
            continue
        if path in seen:
            continue
        if path in by_path:
            try:
                sats = int(by_path[path].get("price_sats") or 0)
            except (TypeError, ValueError):
                sats = int(route.get("price_sats") or 1)
            if sats <= 0:
                if path not in free_paths:
                    free_paths.append(path)
                seen.add(path)
                continue
            route["price_sats"] = sats
            seen.add(path)
            kept.append(route)
            continue
        kept.append(route)
        seen.add(path)
    if kind != "mcp":
        insert_at = len(kept)
        for path, item in by_path.items():
            path = normalize_route_path(path, kind="api")
            if path in seen or path in {"/**", "*"}:
                continue
            try:
                sats = int(item.get("price_sats") or 0)
            except (TypeError, ValueError):
                continue
            if sats <= 0:
                if path not in free_paths:
                    free_paths.append(path)
                continue
            kept.insert(
                insert_at,
                {
                    "name": _route_name(path, used_names),
                    "methods": methods,
                    "path": path,
                    "price_sats": sats,
                    "access": "per_request",
                    "scope": "route",
                    **({"x402": True, "x402_mode": "test" if usdc == "test" else "live"} if apply_x402 else {}),
                },
            )
            insert_at += 1
        if catch_all is None and default is not None:
            catch_all = {
                "name": "default",
                "methods": methods,
                "path": "/**",
                "price_sats": int(default),
                "access": "per_request",
                "scope": "route",
            }
        if catch_all is not None:
            kept.append(catch_all)
        if free_paths:
            updated["free_paths"] = [to_glob(path) if path.startswith("/") else path for path in free_paths]
        collapsed, _changed = collapse_route_entries(kept, kind="api")
        kept = collapsed
    updated["routes"] = kept
    return updated


def persist_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _dump_unowned(original: str, patched: dict[str, Any]) -> str:
    """Rewrite a hand-edited file without adding an init checksum."""
    comments = []
    for line in original.splitlines():
        if line.startswith("#") and not line.startswith("# init-checksum:"):
            comments.append(line)
        elif line.strip():
            break
    body = yaml.safe_dump(patched, sort_keys=False)
    prefix = ("\n".join(comments) + "\n") if comments else ""
    return prefix + body


def _mcp_messages(response: httpx.Response) -> list[dict[str, Any]]:
    kind = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    text = response.text or ""
    if kind == "text/event-stream":
        found: list[dict[str, Any]] = []
        data_lines: list[str] = []
        for line in text.splitlines():
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif not line.strip() and data_lines:
                try:
                    item = json.loads("\n".join(data_lines))
                except ValueError:
                    item = None
                if isinstance(item, dict):
                    found.append(item)
                data_lines = []
        if data_lines:
            try:
                item = json.loads("\n".join(data_lines))
            except ValueError:
                item = None
            if isinstance(item, dict):
                found.append(item)
        return found
    try:
        body = response.json()
    except ValueError:
        return []
    if isinstance(body, dict):
        return [body]
    if isinstance(body, list):
        return [item for item in body if isinstance(item, dict)]
    return []


def _mcp_result(response: httpx.Response, request_id: int) -> dict[str, Any] | None:
    for message in _mcp_messages(response):
        if message.get("id") == request_id and isinstance(message.get("result"), dict):
            return message["result"]
    return None


def _detect_mcp_tools(http: httpx.Client, probe: str) -> dict[str, Any]:
    """Streamable HTTP MCP: initialize, then tools/list. Never raises."""
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": "2025-11-25",
    }
    init = http.post(
        probe,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "satsgate-proxy", "version": "1"},
            },
        },
        headers=headers,
    )
    if init.status_code >= 500:
        return {"ok": False, "state": "pending_unreachable", "routes": []}
    if init.status_code != 200 or _mcp_result(init, 1) is None:
        # Older servers that answer a bare tools/list still work.
        listed = http.post(
            probe,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
        result = _mcp_result(listed, 1)
        tools = (result or {}).get("tools") or []
        names = [str(item.get("name")) for item in tools if isinstance(item, dict) and item.get("name")]
        if not names:
            return {"ok": False, "state": "pending_no_listing", "routes": []}
        return {"ok": True, "state": "ok", "routes": [{"path": name, "price_sats": 20} for name in names]}
    session = init.headers.get("mcp-session-id")
    if session:
        headers["Mcp-Session-Id"] = session
    http.post(probe, headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    listed = http.post(
        probe,
        headers=headers,
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    )
    result = _mcp_result(listed, 2)
    tools = (result or {}).get("tools") or []
    names = [str(item.get("name")) for item in tools if isinstance(item, dict) and item.get("name")]
    if session:
        try:
            http.delete(probe, headers=headers)
        except httpx.HTTPError:
            pass
    if not names:
        return {"ok": False, "state": "pending_no_listing", "routes": []}
    return {"ok": True, "state": "ok", "routes": [{"path": name, "price_sats": 20} for name in names]}


def detect_service(service_url: str, kind: str, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """Read-only OpenAPI or tools/list probe. Never raises."""
    url = (service_url or "").rstrip("/")
    if kind == "mcp" and not url.endswith("/mcp"):
        probe = url + "/mcp"
    else:
        probe = url
    try:
        with httpx.Client(timeout=3.0, transport=transport, follow_redirects=False) as http:
            if kind == "mcp":
                return _detect_mcp_tools(http, probe)
            for path in ("/openapi.json", "/swagger.json"):
                response = http.get(url + path, headers={"Accept": "application/json"})
                if response.status_code != 200:
                    continue
                try:
                    document = response.json()
                except ValueError:
                    continue
                paths = document.get("paths") if isinstance(document, dict) else None
                if not isinstance(paths, dict):
                    continue
                seen: set[str] = set()
                routes = []
                for item in paths:
                    raw = str(item)
                    if not raw.startswith("/"):
                        continue
                    glob = to_glob(raw)
                    if glob in seen:
                        continue
                    seen.add(glob)
                    routes.append({"path": glob, "price_sats": 20})
                return {"ok": True, "state": "ok", "routes": routes}
            ping = http.get(url + "/", headers={"Accept": "application/json"})
            if ping.status_code:
                return {"ok": False, "state": "pending_no_listing", "routes": []}
    except httpx.HTTPError:
        return {"ok": False, "state": "pending_unreachable", "routes": []}
    return {"ok": False, "state": "pending_unreachable", "routes": []}


class ProxySync:
    """Poll installation config and swap proxy settings without dropping requests."""

    def __init__(
        self,
        settings: Settings,
        *,
        config_path: Path | None,
        apply: Callable[[Settings], None],
        transport: httpx.BaseTransport | None = None,
        poll_seconds: float = POLL_SECONDS,
        root: Path | None = None,
    ) -> None:
        self.settings = settings
        self.config_path = config_path
        self.apply = apply
        self.transport = transport
        self.poll_seconds = poll_seconds
        self.root = root or Path.cwd()
        self.revision = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        key = installation_key() if settings.api_key.startswith("sgp_") else None
        self.key = key or (settings.api_key if settings.api_key.startswith("sgp_") else None)
        self.client = CoreClient(settings.core_base_url, self.key, transport) if self.key else None
        self.installation_id: int | None = None
        self.sync_warning = str(read_state(self.root).get("sync_warning") or "")
        self._logged_warning: tuple[int, str] | None = None
        self._redetect_failures = 0
        self._redetect_retry_at = 0.0
        self._backfilled_public_url = ""
        self._backfill_disabled = False
        self._backfill_attempts = 0
        self._backfill_revision: int | None = None

    def start(self) -> None:
        if self.client is None or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="satsgate-config-sync", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                log.debug("config sync poll failed", exc_info=False)
            self._stop.wait(self.poll_seconds)

    def poll_once(self) -> bool:
        if self.client is None:
            return False
        if self.installation_id is None:
            self.installation_id = self.client.installation_id()
            if self.installation_id is None:
                log.debug("config sync: installation id is not available yet")
                return False
        local_doc, unreadable = self._read_local_document()
        if unreadable:
            return False
        path = f"/v1/installations/{self.installation_id}/config?since_revision={self.revision}"
        status, body = self.client.request("GET", path)
        if status == 0:
            log.debug("config sync: Satsgate is unreachable; keeping the last applied settings")
            return False
        if status >= 400:
            return False
        if not isinstance(body.get("config"), dict) or body.get("updated_at") is None:
            full_status, full = self.client.request("GET", f"/v1/installations/{self.installation_id}/config")
            if full_status == 200:
                body = {**body, **{key: full.get(key) for key in ("config", "updated_at", "revision", "changed") if key in full}}
        revision = int(body.get("revision") or 0)
        redetect = body.get("redetect_requested_at")
        server_doc = body.get("config") if isinstance(body.get("config"), dict) else None
        state = read_state(self.root)
        recovered = False
        if state.get("pending_upload") is True:
            if server_doc is None:
                full_status, full = self.client.request("GET", f"/v1/installations/{self.installation_id}/config")
                if full_status == 200 and isinstance(full.get("config"), dict):
                    server_doc = full["config"]
                    revision = int(full.get("revision") or revision)
            uploaded = self._upload_local()
            if uploaded is None:
                return False
            uploaded_doc, new_revision = uploaded
            self._apply_document(uploaded_doc, new_revision)
            revision = new_revision
            server_doc = uploaded_doc
            recovered = True
        action = "hold" if recovered else self._local_action(local_doc, server_doc, body.get("updated_at"))
        if action == "upload" and server_doc is None:
            full_status, full = self.client.request("GET", f"/v1/installations/{self.installation_id}/config")
            if full_status == 200 and isinstance(full.get("config"), dict):
                server_doc = full["config"]
                revision = int(full.get("revision") or revision)
        if action == "upload":
            if self._held_x402_public_base_edit(local_doc, server_doc):
                if self._docs_match_except_usdc(local_doc, server_doc) and server_doc is not None:
                    self._apply_document(server_doc, revision)
                else:
                    self._upload_local(preserve_usdc=None if server_doc is None else server_doc.get("usdc"))
                    if server_doc is not None:
                        current = server_doc
                        full_status, full = self.client.request(
                            "GET", f"/v1/installations/{self.installation_id}/config"
                        )
                        if full_status == 200 and isinstance(full.get("config"), dict):
                            current = full["config"]
                            revision = int(full.get("revision") or self.revision)
                        self._apply_document(current, revision)
            else:
                self._upload_local()
        elif action == "record":
            if self.config_path is not None:
                self._write_sync_state(revision)
            self.revision = revision
        elif action == "apply" and server_doc is not None and (body.get("changed") or self.revision == 0):
            self._apply_document(server_doc, revision)
        else:
            self.revision = revision
        redetect_ok = False
        if redetect:
            if self._redetect_ready():
                current = body.get("config") if isinstance(body.get("config"), dict) else None
                if current is None:
                    full_status, full = self.client.request("GET", f"/v1/installations/{self.installation_id}/config")
                    if full_status == 200 and isinstance(full.get("config"), dict):
                        current = full["config"]
                redetect_ok = self._run_redetect(current)
                self._note_redetect(redetect_ok)
        else:
            self._note_redetect(True)
        ack = (
            f"/v1/installations/{self.installation_id}/config"
            f"?applied_revision={self.revision}&sync_warning={quote(self.sync_warning)}"
        )
        if redetect and redetect_ok:
            ack += "&redetect_done=1"
        self.client.request("GET", ack)
        return True

    def _redetect_ready(self) -> bool:
        return time.monotonic() >= self._redetect_retry_at

    def _note_redetect(self, ok: bool) -> None:
        if ok:
            self._redetect_failures = 0
            self._redetect_retry_at = 0.0
            return
        self._redetect_failures += 1
        delay = REDETECT_BACKOFF[min(self._redetect_failures, len(REDETECT_BACKOFF)) - 1]
        self._redetect_retry_at = time.monotonic() + delay

    def _log_sync_warning(self, revision: int, message: str) -> None:
        stamp = (int(revision), message)
        if self._logged_warning == stamp:
            return
        self._logged_warning = stamp
        log.warning("%s", message)

    def _read_local_document(self) -> tuple[dict[str, Any] | None, bool]:
        if self.config_path is None or not self.config_path.is_file():
            return None, False
        try:
            data = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            return None, True
        if not isinstance(data, dict):
            return None, True
        return _document_from_yaml(data), False

    def _local_action(
        self,
        local_doc: dict[str, Any] | None,
        server_doc: dict[str, Any] | None,
        updated_at: object,
    ) -> str:
        if self.config_path is None or not self.config_path.is_file() or local_doc is None:
            return "apply" if server_doc is not None else "hold"
        digest = file_digest(self.config_path)
        previous = read_state(self.root).get("digest")
        if previous:
            if digest and digest != previous:
                return "upload"
            return "apply" if server_doc is not None else "hold"
        try:
            text = self.config_path.read_text(encoding="utf-8")
        except OSError:
            return "skip"
        stamp = None
        if updated_at is not None:
            try:
                stamp = int(updated_at)
            except (TypeError, ValueError):
                stamp = None
        return decide_without_digest(
            local=local_doc,
            server=server_doc,
            owned=owned(text),
            file_mtime=file_mtime(self.config_path),
            updated_at=stamp,
        )

    def _held_x402_warning(self) -> str:
        held = str(read_state(self.root).get("sync_warning") or self.sync_warning or "")
        return held

    def _held_x402_public_base_edit(
        self,
        local_doc: dict[str, Any] | None,
        server_doc: dict[str, Any] | None,
    ) -> bool:
        if self._held_x402_warning() != USDC_NEEDS_PUBLIC_URL:
            return False
        if not isinstance(local_doc, dict) or not isinstance(server_doc, dict):
            return False
        if usdc_mode(server_doc.get("usdc")) == "off":
            return False
        if usdc_mode(local_doc.get("usdc")) != "off":
            return False
        if self.config_path is None or not self.config_path.is_file():
            return False
        try:
            raw = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            return False
        return bool(local_public_base(raw if isinstance(raw, dict) else None))

    def _docs_match_except_usdc(self, local_doc: dict[str, Any] | None, server_doc: dict[str, Any] | None) -> bool:
        if not isinstance(local_doc, dict) or not isinstance(server_doc, dict):
            return False

        def fields(doc: dict[str, Any]) -> tuple[Any, ...]:
            routes = []
            for item in doc.get("routes") or []:
                if isinstance(item, dict) and item.get("path"):
                    routes.append((str(item.get("path")), item.get("price_sats")))
            return (
                doc.get("mode"),
                doc.get("kind"),
                doc.get("service_url") or None,
                doc.get("default_price_sats"),
                tuple(sorted(routes, key=lambda row: str(row[0]))),
            )

        return fields(local_doc) == fields(server_doc)

    def _local_file_changed(self) -> bool:
        if self.config_path is None or not self.config_path.is_file():
            return False
        digest = file_digest(self.config_path)
        state = read_state(self.root)
        previous = state.get("digest")
        return bool(digest and previous and digest != previous)

    def _held_usdc_for_upload(self, data: dict[str, Any], document: dict[str, Any]) -> str | None:
        state = read_state(self.root)
        if str(state.get("sync_warning") or "") != USDC_NEEDS_PUBLIC_URL:
            return None
        if usdc_mode(document.get("usdc")) != "off":
            return None
        if local_public_base(data):
            return None
        pending = str(state.get("pending_usdc_mode") or "")
        if pending in {"live", "on"}:
            return "on"
        if pending == "test":
            return "test"
        return None

    def _put_config(self, document: dict[str, Any], summary: str, extra: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        payload: dict[str, Any] = {"config": document, "summary": summary}
        if extra:
            payload.update(extra)
        status, body = self.client.request(
            "PUT",
            f"/v1/installations/{self.installation_id}/config",
            json_body=payload,
        )
        if old_core_public_url(status, body) and "public_url" in document:
            stripped = dict(document)
            stripped.pop("public_url", None)
            payload["config"] = stripped
            status, body = self.client.request(
                "PUT",
                f"/v1/installations/{self.installation_id}/config",
                json_body=payload,
            )
        return status, body

    def _upload_local(self, preserve_usdc: object = None) -> tuple[dict[str, Any], int] | None:
        if self.client is None or self.installation_id is None or self.config_path is None:
            return None
        try:
            data = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            return None
        if not isinstance(data, dict):
            return None
        document = _document_from_yaml(data)
        held = self._held_usdc_for_upload(data, document)
        if held is not None:
            document["usdc"] = held
        elif preserve_usdc is not None and usdc_mode(preserve_usdc) != "off":
            document["usdc"] = "on" if usdc_mode(preserve_usdc) == "live" else usdc_mode(preserve_usdc)
        elif (
            str(read_state(self.root).get("sync_warning") or "") == USDC_NEEDS_PUBLIC_URL
            and usdc_mode(document.get("usdc")) == "off"
            and not local_public_base(data)
            and not str(read_state(self.root).get("pending_usdc_mode") or "")
        ):
            # Legacy 0.22.3 state: keep the server's on/test until a URL is set.
            if self.installation_id is not None:
                full_status, full = self.client.request("GET", f"/v1/installations/{self.installation_id}/config")
                stored = full.get("config") if full_status == 200 and isinstance(full.get("config"), dict) else None
                stored_usdc = usdc_mode((stored or {}).get("usdc"))
                if stored_usdc in {"live", "test"}:
                    document["usdc"] = "on" if stored_usdc == "live" else "test"
        status, body = self._put_config(document, "Saved from a local file edit")
        if status >= 400:
            return None
        self.revision = int(body.get("revision") or self.revision)
        self._write_sync_state(self.revision, pending_upload=False)
        return document, self.revision

    def _apply_document(self, document: dict[str, Any], revision: int) -> bool:
        with self._lock:
            new_settings = self.settings
            warning = ""
            pending_mode = None
            if self.config_path is not None and self.config_path.is_file():
                try:
                    current = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
                except (OSError, yaml.YAMLError):
                    current = None
                if isinstance(current, dict):
                    public_base = _valid_public_url(document.get("public_url")) or local_public_base(current)
                    usdc = usdc_mode(document.get("usdc"))
                    hold_x402 = usdc != "off" and not public_base
                    patched = patch_yaml(current, document, x402_ready=not hold_x402)
                    try:
                        original = self.config_path.read_text(encoding="utf-8")
                    except OSError:
                        original = ""
                    environ = {
                        self.settings.api_key_env: self.settings.api_key,
                        "SATSGATE_ORIGIN_SECRET": self.settings.origin_secret,
                    }
                    try:
                        loaded = settings_from_mapping(patched, environ=environ)
                    except ConfigError as exc:
                        self.sync_warning = "config_rejected"
                        self._log_sync_warning(revision, f"config sync: remote config was rejected: {exc}")
                        return False
                    try:
                        if owned(original):
                            rendered = render_owned_yaml(
                                patched,
                                start=start_from_text(original, self.config_path.name),
                                config_name=self.config_path.name,
                            )
                            persist_text(self.config_path, rendered)
                        else:
                            # A hand-edited file stays recognizable as edited: do not add a checksum.
                            persist_text(self.config_path, _dump_unowned(original, patched))
                    except OSError:
                        log.warning("config sync: could not persist %s", self.config_path)
                    new_settings = replace(
                        loaded,
                        host=self.settings.host,
                        port=self.settings.port,
                        api_key=self.settings.api_key,
                        origin_secret=self.settings.origin_secret,
                        dotenv_names=self.settings.dotenv_names,
                        key_from_dotenv=self.settings.key_from_dotenv,
                    )
                    if hold_x402:
                        warning = USDC_NEEDS_PUBLIC_URL
                        pending_mode = "test" if usdc == "test" else "live"
            else:
                origin = origin_of(str(document.get("service_url") or "") or None)
                if origin:
                    new_settings = replace(self.settings, upstream_base_url=origin)
            self.settings = new_settings
            self.revision = revision
            self.sync_warning = warning
            if warning:
                self._log_sync_warning(revision, USDC_PUBLIC_URL_WARNING)
            elif self._logged_warning is not None:
                self._logged_warning = None
            self.apply(new_settings)
            if self.config_path is not None:
                self._write_sync_state(revision, pending_usdc_mode=pending_mode)
            self._maybe_backfill_public_url(document, revision)
            return True

    def _write_sync_state(
        self,
        revision: int,
        *,
        pending_upload: bool | None = None,
        pending_usdc_mode: str | None = None,
    ) -> None:
        if self.config_path is None:
            return
        state: dict[str, Any] = {
            "digest": file_digest(self.config_path),
            "revision": revision,
            "sync_warning": self.sync_warning,
        }
        current = read_state(self.root)
        if self.sync_warning == USDC_NEEDS_PUBLIC_URL:
            pending = pending_usdc_mode or current.get("pending_usdc_mode")
            if pending in {"live", "test", "on"}:
                state["pending_usdc_mode"] = "live" if pending == "on" else pending
            elif pending:
                state["pending_usdc_mode"] = pending
        else:
            state["pending_usdc_mode"] = None
        if pending_upload is False:
            state["pending_upload"] = False
        elif pending_upload is True:
            state["pending_upload"] = True
        elif current.get("pending_upload") is True:
            state["pending_upload"] = True
        write_state(self.root, state)

    def _maybe_backfill_public_url(self, server_doc: dict[str, Any], revision: int) -> None:
        if self.config_path is None or self.client is None or self.installation_id is None:
            return
        if self._backfill_disabled:
            return
        if self._backfill_revision is not None and self._backfill_revision != revision:
            self._backfill_attempts = 0
        self._backfill_revision = revision
        if server_doc.get("public_url"):
            return
        if self._backfill_attempts >= 3:
            return
        try:
            current = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            return
        local_public = _valid_public_url(local_public_base(current if isinstance(current, dict) else None))
        if not local_public or self._backfilled_public_url == local_public:
            return
        payload = {
            "config": {**server_doc, "public_url": local_public},
            "base_revision": revision,
            "if_revision_matches": True,
            "summary": "Synced local public URL",
        }
        status, body = self.client.request(
            "PUT",
            f"/v1/installations/{self.installation_id}/config",
            json_body=payload,
        )
        if status == 422 or old_core_public_url(status, body):
            self._backfill_disabled = True
            return
        if status < 400:
            self._backfilled_public_url = local_public
            self._backfill_attempts = 0
            return
        self._backfill_attempts += 1

    def _run_redetect(self, current: dict[str, Any] | None) -> bool:
        if self.client is None or self.installation_id is None:
            return False
        document = dict(current or {})
        kind = "mcp" if document.get("kind") == "mcp" else "api"
        service = str(document.get("service_url") or self.settings.upstream_base_url)
        found = detect_service(service, kind, self.transport)
        document = carry_redetect(document, found)
        document["schema"] = 1
        document["mode"] = document.get("mode") or "proxy"
        document["kind"] = kind
        document["service_url"] = document.get("service_url") or service
        status, body = self.client.request(
            "PUT",
            f"/v1/installations/{self.installation_id}/config",
            json_body={"config": document, "summary": "Redetected routes"},
        )
        if status >= 400:
            return False
        revision = int(body.get("revision") or self.revision)
        if not self._apply_document(document, revision):
            return False
        return True


def _document_from_yaml(data: dict[str, Any]) -> dict[str, Any]:
    upstream = data.get("upstream") if isinstance(data.get("upstream"), dict) else {}
    service = upstream.get("base_url")
    routes: list[dict[str, Any]] = []
    default = 10
    usdc = "off"
    kind = "api"
    for item in data.get("routes") or []:
        if not isinstance(item, dict):
            continue
        if item.get("x402"):
            usdc = "test" if str(item.get("x402_mode") or "") == "test" else "on"
        mcp = item.get("mcp")
        if isinstance(mcp, dict):
            kind = "mcp"
            tools = mcp.get("tools") if isinstance(mcp.get("tools"), dict) else {}
            for name, value in tools.items():
                if value == "free":
                    routes.append({"path": str(name), "price_sats": 0})
                    continue
                price = value.get("price_sats") if isinstance(value, dict) else value
                try:
                    routes.append({"path": str(name), "price_sats": int(price)})
                except (TypeError, ValueError):
                    continue
            default_block = mcp.get("default")
            if default_block == "free":
                default = 0
            elif isinstance(default_block, dict):
                try:
                    default = int(default_block.get("price_sats") or default)
                except (TypeError, ValueError):
                    pass
            continue
        path = item.get("path")
        if isinstance(path, str) and path:
            try:
                price = int(item.get("price_sats") or 0)
            except (TypeError, ValueError):
                price = 10
            if path in {"/**", "*"}:
                default = price
            else:
                glob = to_glob(path)
                if any(existing["path"] == glob for existing in routes):
                    for existing in routes:
                        if existing["path"] == glob:
                            existing["price_sats"] = price
                    continue
                routes.append({"path": glob, "price_sats": price})
    listed = {item["path"] for item in routes}
    for path in data.get("free_paths") or []:
        if isinstance(path, str) and path:
            glob = to_glob(path)
            if glob not in listed:
                routes.append({"path": glob, "price_sats": 0})
                listed.add(glob)
    document = {
        "schema": 1,
        "mode": "proxy",
        "kind": kind,
        "service_url": service,
        "usdc": usdc,
        "routes": routes,
        "default_price_sats": default,
        "detection": "ok",
    }
    public_url = _valid_public_url(local_public_base(data))
    if public_url:
        document["public_url"] = public_url
    return document


class ProtectSync:
    """Live price and USDC updates for protect()."""

    def __init__(
        self,
        paywall: Any,
        *,
        prices_path: Path | None,
        transport: httpx.BaseTransport | None = None,
        poll_seconds: float = POLL_SECONDS,
        root: Path | None = None,
    ) -> None:
        self.paywall = paywall
        self.prices_path = prices_path
        self.transport = transport
        self.poll_seconds = poll_seconds
        self.root = root or Path.cwd()
        self.revision = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        key = installation_key()
        settings = getattr(paywall, "settings", None)
        base = getattr(settings, "core_base_url", None) or api_base()
        self.client = CoreClient(str(base), key, transport) if key else None
        self.installation_id: int | None = None
        self.service_url: str | None = None
        self.detection: str | None = None
        self._redetect_failures = 0
        self._redetect_retry_at = 0.0

    def start(self) -> None:
        if self.client is None or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="satsgate-protect-sync", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                log.debug("protect config sync poll failed", exc_info=False)
            self._stop.wait(self.poll_seconds)

    def poll_once(self) -> bool:
        if self.client is None:
            return False
        if self.installation_id is None:
            self.installation_id = self.client.installation_id()
            if self.installation_id is None:
                return False
        local_doc, unreadable = self._read_local_document()
        if unreadable:
            return False
        status, body = self.client.request(
            "GET", f"/v1/installations/{self.installation_id}/config?since_revision={self.revision}"
        )
        if status != 200:
            if status == 0:
                log.debug("protect config sync: Satsgate is unreachable; keeping the last applied prices")
            return False
        if not isinstance(body.get("config"), dict) or body.get("updated_at") is None:
            full_status, full = self.client.request("GET", f"/v1/installations/{self.installation_id}/config")
            if full_status == 200:
                body = {**body, **{key: full.get(key) for key in ("config", "updated_at", "revision", "changed") if key in full}}
        revision = int(body.get("revision") or 0)
        server_doc = body.get("config") if isinstance(body.get("config"), dict) else None
        action = self._local_action(local_doc, server_doc, body.get("updated_at"))
        if action == "upload":
            self._upload_local()
        elif action == "record":
            if self.prices_path is not None:
                write_state(self.root, {"digest": file_digest(self.prices_path), "revision": revision})
            self.revision = revision
        elif action == "apply" and server_doc is not None and (body.get("changed") or self.revision == 0):
            self._apply_document(server_doc, revision)
        else:
            self.revision = revision
        redetect_ok = False
        if body.get("redetect_requested_at"):
            if time.monotonic() >= self._redetect_retry_at:
                current = body.get("config") if isinstance(body.get("config"), dict) else None
                if current is None:
                    full_status, full = self.client.request("GET", f"/v1/installations/{self.installation_id}/config")
                    if full_status == 200 and isinstance(full.get("config"), dict):
                        current = full["config"]
                redetect_ok = self._run_redetect(current)
                if redetect_ok:
                    self._redetect_failures = 0
                    self._redetect_retry_at = 0.0
                else:
                    self._redetect_failures += 1
                    delay = REDETECT_BACKOFF[min(self._redetect_failures, len(REDETECT_BACKOFF)) - 1]
                    self._redetect_retry_at = time.monotonic() + delay
        else:
            self._redetect_failures = 0
            self._redetect_retry_at = 0.0
        ack = f"/v1/installations/{self.installation_id}/config?applied_revision={self.revision}"
        if body.get("redetect_requested_at") and redetect_ok:
            ack += "&redetect_done=1"
        self.client.request("GET", ack)
        return True

    def _read_local_document(self) -> tuple[dict[str, Any] | None, bool]:
        if self.prices_path is None or not self.prices_path.is_file():
            return None, False
        try:
            data = json.loads(self.prices_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, True
        if not isinstance(data, dict):
            return None, True
        return document_from_prices(data, mode="protect", service_url=self.service_url), False

    def _local_action(
        self,
        local_doc: dict[str, Any] | None,
        server_doc: dict[str, Any] | None,
        updated_at: object,
    ) -> str:
        if self.prices_path is None or not self.prices_path.is_file() or local_doc is None:
            return "apply" if server_doc is not None else "hold"
        digest = file_digest(self.prices_path)
        previous = read_state(self.root).get("digest")
        if previous:
            if digest and digest != previous:
                return "upload"
            return "apply" if server_doc is not None else "hold"
        if local_doc is not None and server_doc is not None and not local_doc.get("service_url"):
            local_doc = {**local_doc, "service_url": server_doc.get("service_url")}
        stamp = None
        if updated_at is not None:
            try:
                stamp = int(updated_at)
            except (TypeError, ValueError):
                stamp = None
        return decide_without_digest(
            local=local_doc,
            server=server_doc,
            owned=None,
            file_mtime=file_mtime(self.prices_path),
            updated_at=stamp,
        )

    def _local_file_changed(self) -> bool:
        if self.prices_path is None or not self.prices_path.is_file():
            return False
        digest = file_digest(self.prices_path)
        previous = read_state(self.root).get("digest")
        return bool(digest and previous and digest != previous)

    def _remember(self, document: dict[str, Any] | None) -> None:
        if not isinstance(document, dict):
            return
        if document.get("service_url"):
            self.service_url = str(document.get("service_url"))
        if document.get("detection"):
            self.detection = str(document.get("detection"))

    def _upload_local(self) -> None:
        if self.client is None or self.installation_id is None or self.prices_path is None:
            return
        try:
            data = json.loads(self.prices_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        status, stored = self.client.request("GET", f"/v1/installations/{self.installation_id}/config")
        if status == 200 and isinstance(stored.get("config"), dict):
            self._remember(stored["config"])
        document = document_from_prices(data, mode="protect", service_url=self.service_url)
        if self.detection:
            document["detection"] = self.detection
        status, body = self.client.request(
            "PUT",
            f"/v1/installations/{self.installation_id}/config",
            json_body={"config": document, "summary": "Saved from a local file edit"},
        )
        if status < 400:
            self.revision = int(body.get("revision") or self.revision)
            write_state(self.root, {"digest": file_digest(self.prices_path), "revision": self.revision})

    def _apply_document(self, document: dict[str, Any], revision: int) -> None:
        self._remember(document)
        payload = prices_from_document(document)
        try:
            table = PriceList.from_dict(payload)
        except PricesError:
            return
        if table.kind == "api":
            self.paywall.prices = table
        else:
            self.paywall.tool_prices = table
        self.paywall.usdc = table.usdc
        if self.prices_path is not None:
            try:
                persist_text(self.prices_path, json.dumps(payload, indent=2) + "\n")
            except OSError:
                pass
            write_state(self.root, {"digest": file_digest(self.prices_path), "revision": revision})
        self.revision = revision

    def _run_redetect(self, current: dict[str, Any] | None) -> bool:
        if self.client is None or self.installation_id is None:
            return False
        document = dict(current or {})
        kind = "mcp" if document.get("kind") == "mcp" else "api"
        service = str(document.get("service_url") or "")
        found = detect_service(service, kind, self.transport) if service else {"ok": False, "state": "pending_unreachable", "routes": []}
        document = carry_redetect(document, found)
        document["schema"] = 1
        document["mode"] = document.get("mode") or "protect"
        document["kind"] = kind
        document["service_url"] = document.get("service_url") or self.service_url
        status, body = self.client.request(
            "PUT",
            f"/v1/installations/{self.installation_id}/config",
            json_body={"config": document, "summary": "Redetected routes"},
        )
        if status >= 400:
            return False
        self._apply_document(document, int(body.get("revision") or self.revision))
        return True


def attach_price_list(table: PriceList, path: str | os.PathLike[str], *, key: str | None = None) -> None:
    """Start background sync for a prices file when an sgp_ key is available. Never raises."""
    found = key or installation_key()
    if not found:
        return

    class _Holder:
        def __init__(self) -> None:
            self.prices = table if table.kind == "api" else None
            self.tool_prices = table if table.kind == "mcp" else None
            self.usdc = table.usdc
            self.settings = None
            self._table = table

        def apply_table(self, fresh: PriceList) -> None:
            self._table.replace_from(fresh)

    holder = _Holder()
    sync = ProtectSync(holder, prices_path=Path(path))
    original_apply = sync._apply_document

    def _apply(document: dict[str, Any], revision: int) -> None:
        original_apply(document, revision)
        fresh = holder.prices or holder.tool_prices
        if isinstance(fresh, PriceList):
            table.replace_from(fresh)

    sync._apply_document = _apply  # type: ignore[method-assign]
    table._sync = sync
    sync.start()
