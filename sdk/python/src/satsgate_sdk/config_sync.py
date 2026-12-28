"""Outbound live config sync for PriceList.load. Never accepts inbound connections."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

import httpx

from satsgate_sdk.prices import PriceList, PricesError

log = logging.getLogger("satsgate_sdk")

POLL_SECONDS = 5.0
API_KEY_ENV = "SATSGATE_API_KEY"
API_URL_ENV = "SATSGATE_API_URL"
DEFAULT_API_URL = "https://api.satsgate.org"
STATE_FILE = Path(".satsgate") / "sync-state.json"


def _dotenv() -> dict[str, str]:
    path = Path(".env")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return {}
    found: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        name, _, value = line.partition("=")
        found[name.strip()] = value.strip().strip("'\"")
    return found


def installation_key(explicit: str | None = None) -> str | None:
    key = (explicit or "").strip() or (os.environ.get(API_KEY_ENV) or "").strip()
    if not key:
        key = (_dotenv().get(API_KEY_ENV) or "").strip()
    if key.startswith("sgp_") and len(key) >= 12:
        return key
    return None


def api_base() -> str:
    url = (os.environ.get(API_URL_ENV) or "").strip() or (_dotenv().get(API_URL_ENV) or "").strip()
    return (url or DEFAULT_API_URL).rstrip("/")


def file_digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def read_state(root: Path) -> dict[str, Any]:
    try:
        data = json.loads((root / STATE_FILE).read_text(encoding="utf-8"))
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


def usdc_mode(value: object) -> str:
    text = str(value or "off")
    if text in {"on", "live"}:
        return "live"
    if text == "test":
        return "test"
    return "off"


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


def document_from_prices(data: dict[str, Any], *, service_url: str | None = None) -> dict[str, Any]:
    kind = "mcp" if data.get("kind") == "mcp" else "api"
    routes = []
    prices = data.get("prices") if isinstance(data.get("prices"), dict) else {}
    for path, sats in prices.items():
        try:
            routes.append({"path": str(path), "price_sats": int(sats)})
        except (TypeError, ValueError):
            continue
    for item in data.get("free") or []:
        if isinstance(item, str) and item and item not in prices:
            routes.append({"path": item, "price_sats": 0})
    try:
        default_price = int(data.get("default_sats", 20))
    except (TypeError, ValueError):
        default_price = 20
    usdc = usdc_mode(data.get("usdc"))
    return {
        "schema": 1,
        "mode": "sdk",
        "kind": kind,
        "service_url": service_url,
        "usdc": "on" if usdc == "live" else usdc,
        "routes": routes,
        "default_price_sats": default_price,
        "detection": "ok",
    }


def detect_service(service_url: str, kind: str, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """Read-only OpenAPI or tools/list probe. Never raises."""
    url = (service_url or "").rstrip("/")
    if kind == "mcp" and url and not url.endswith("/mcp"):
        probe = url + "/mcp"
    else:
        probe = url
    try:
        with httpx.Client(timeout=3.0, transport=transport, follow_redirects=False) as http:
            if kind == "mcp":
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
                            "clientInfo": {"name": "satsgate-sdk", "version": "1"},
                        },
                    },
                    headers=headers,
                )
                if init.status_code >= 500:
                    return {"ok": False, "state": "pending_unreachable", "routes": []}
                session = init.headers.get("mcp-session-id")
                if session:
                    headers["Mcp-Session-Id"] = session
                if init.status_code == 200:
                    http.post(probe, headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
                    listed = http.post(
                        probe,
                        headers=headers,
                        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                    )
                else:
                    listed = http.post(
                        probe,
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                        headers={"Accept": "application/json", "Content-Type": "application/json"},
                    )
                try:
                    body = listed.json()
                except ValueError:
                    return {"ok": False, "state": "pending_no_listing", "routes": []}
                tools = ((body.get("result") or {}) if isinstance(body, dict) else {}).get("tools") or []
                names = [str(item.get("name")) for item in tools if isinstance(item, dict) and item.get("name")]
                if not names:
                    return {"ok": False, "state": "pending_no_listing", "routes": []}
                return {"ok": True, "state": "ok", "routes": [{"path": name, "price_sats": 20} for name in names]}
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
                    parts = raw.split("/")[1:]
                    glob = "/" + "/".join("*" if part.startswith("{") and part.endswith("}") else part for part in parts)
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


class PriceSync:
    def __init__(
        self,
        table: PriceList,
        path: str | os.PathLike[str],
        *,
        key: str,
        transport: httpx.BaseTransport | None = None,
        poll_seconds: float = POLL_SECONDS,
    ) -> None:
        self.table = table
        self.path = Path(path)
        self.key = key
        self.transport = transport
        self.poll_seconds = poll_seconds
        self.root = self.path.parent if self.path.parent != Path("") else Path.cwd()
        self.revision = 0
        self.service_url: str | None = None
        self.detection: str | None = None
        self.installation_id: int | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.base = api_base()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="satsgate-sdk-sync", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._thread = None

    def _request(self, method: str, path: str, *, json_body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        try:
            with httpx.Client(timeout=10.0, transport=self.transport) as http:
                response = http.request(method, self.base + path, headers={"X-Api-Key": self.key}, json=json_body)
        except httpx.HTTPError:
            return 0, {}
        try:
            data = response.json()
        except ValueError:
            data = {}
        return response.status_code, data if isinstance(data, dict) else {}

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                log.debug("sdk config sync poll failed", exc_info=False)
            self._stop.wait(self.poll_seconds)

    def poll_once(self) -> bool:
        if self.installation_id is None:
            status, body = self._request("GET", "/v1/installation")
            if status != 200:
                return False
            installation = body.get("installation") if isinstance(body.get("installation"), dict) else {}
            try:
                self.installation_id = int(installation.get("id"))
            except (TypeError, ValueError):
                return False
        local_doc, unreadable = self._read_local_document()
        if unreadable:
            return False
        status, body = self._request(
            "GET", f"/v1/installations/{self.installation_id}/config?since_revision={self.revision}"
        )
        if status == 0:
            log.debug("sdk config sync: Satsgate is unreachable; keeping the last applied prices")
            return False
        if status != 200:
            return False
        if not isinstance(body.get("config"), dict) or body.get("updated_at") is None:
            full_status, full = self._request("GET", f"/v1/installations/{self.installation_id}/config")
            if full_status == 200:
                body = {**body, **{key: full.get(key) for key in ("config", "updated_at", "revision", "changed") if key in full}}
        revision = int(body.get("revision") or 0)
        server_doc = body.get("config") if isinstance(body.get("config"), dict) else None
        action = self._local_action(local_doc, server_doc, body.get("updated_at"))
        if action == "upload":
            self._upload_local()
        elif action == "record":
            write_state(self.root, {"digest": file_digest(self.path), "revision": revision})
            self.revision = revision
        elif action == "apply" and server_doc is not None and (body.get("changed") or self.revision == 0):
            self._apply(server_doc, revision)
        else:
            self.revision = revision
        redetect_ok = False
        if body.get("redetect_requested_at"):
            current = body.get("config") if isinstance(body.get("config"), dict) else None
            if current is None:
                full_status, full = self._request("GET", f"/v1/installations/{self.installation_id}/config")
                if full_status == 200 and isinstance(full.get("config"), dict):
                    current = full["config"]
            redetect_ok = self._redetect(current)
        ack = f"/v1/installations/{self.installation_id}/config?applied_revision={self.revision}"
        if body.get("redetect_requested_at") and redetect_ok:
            ack += "&redetect_done=1"
        self._request("GET", ack)
        return True

    def _read_local_document(self) -> tuple[dict[str, Any] | None, bool]:
        if not self.path.is_file():
            return None, False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, True
        if not isinstance(data, dict):
            return None, True
        return document_from_prices(data, service_url=self.service_url), False

    def _local_action(
        self,
        local_doc: dict[str, Any] | None,
        server_doc: dict[str, Any] | None,
        updated_at: object,
    ) -> str:
        if not self.path.is_file() or local_doc is None:
            return "apply" if server_doc is not None else "hold"
        digest = file_digest(self.path)
        previous = read_state(self.root).get("digest")
        if previous:
            if digest and digest != previous:
                return "upload"
            return "apply" if server_doc is not None else "hold"
        if server_doc is not None and not local_doc.get("service_url"):
            local_doc = {**local_doc, "service_url": server_doc.get("service_url")}
        stamp = None
        if updated_at is not None:
            try:
                stamp = int(updated_at)
            except (TypeError, ValueError):
                stamp = None
        try:
            mtime = int(self.path.stat().st_mtime)
        except OSError:
            mtime = None
        return decide_without_digest(local=local_doc, server=server_doc, file_mtime=mtime, updated_at=stamp)

    def _upload_local(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or self.installation_id is None:
            return
        status, stored = self._request("GET", f"/v1/installations/{self.installation_id}/config")
        if status == 200 and isinstance(stored.get("config"), dict):
            if stored["config"].get("service_url"):
                self.service_url = str(stored["config"].get("service_url"))
            if stored["config"].get("detection"):
                self.detection = str(stored["config"].get("detection"))
        document = document_from_prices(data, service_url=self.service_url)
        if self.detection:
            document["detection"] = self.detection
        status, body = self._request(
            "PUT",
            f"/v1/installations/{self.installation_id}/config",
            json_body={"config": document, "summary": "Saved from a local file edit"},
        )
        if status < 400:
            self.revision = int(body.get("revision") or self.revision)
            write_state(self.root, {"digest": file_digest(self.path), "revision": self.revision})

    def _apply(self, document: dict[str, Any], revision: int) -> None:
        try:
            fresh = PriceList.from_dict(prices_from_document(document))
        except PricesError:
            return
        if document.get("service_url"):
            self.service_url = str(document.get("service_url"))
        if document.get("detection"):
            self.detection = str(document.get("detection"))
        self.table.replace_from(fresh)
        try:
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(prices_from_document(document), indent=2) + "\n", encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass
        self.revision = revision
        write_state(self.root, {"digest": file_digest(self.path), "revision": revision})

    def _redetect(self, current: dict[str, Any] | None) -> bool:
        if self.installation_id is None:
            return False
        document = dict(current or {})
        kind = "mcp" if document.get("kind") == "mcp" else self.table.kind
        service = str(document.get("service_url") or "")
        found = detect_service(service, kind, self.transport) if service else {"ok": False, "state": "pending_unreachable", "routes": []}
        document = carry_redetect(document, found)
        document["schema"] = 1
        document["mode"] = document.get("mode") or "sdk"
        document["kind"] = kind
        document["service_url"] = document.get("service_url") or self.service_url
        status, body = self._request(
            "PUT",
            f"/v1/installations/{self.installation_id}/config",
            json_body={"config": document, "summary": "Redetected routes"},
        )
        if status >= 400:
            return False
        self._apply(document, int(body.get("revision") or self.revision))
        return True


ALWAYS_FREE = ("/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico")


def _origin(value: object) -> str:
    text = str(value or "").rstrip("/")
    if "://" not in text:
        return text
    from urllib.parse import urlsplit

    parts = urlsplit(text)
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return text


def fingerprint(document: dict[str, Any] | None) -> tuple[Any, ...] | None:
    if not isinstance(document, dict):
        return None
    routes: list[tuple[str, int]] = []
    for item in document.get("routes") or []:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        try:
            price = int(item.get("price_sats") or 0)
        except (TypeError, ValueError):
            continue
        routes.append((str(item["path"]), price))
    routes.sort()
    default = document.get("default_price_sats")
    try:
        default_price = 20 if default is None else int(default)
    except (TypeError, ValueError):
        default_price = 20
    return (
        str(document.get("kind") or "api"),
        _origin(document.get("service_url")),
        usdc_mode(document.get("usdc")),
        default_price,
        tuple(routes),
    )


def decide_without_digest(
    *,
    local: dict[str, Any] | None,
    server: dict[str, Any] | None,
    file_mtime: int | None,
    updated_at: int | None,
) -> str:
    if local is None:
        return "skip"
    if server is None or fingerprint(local) == fingerprint(server):
        return "record"
    if file_mtime is None or updated_at is None or file_mtime >= int(updated_at):
        return "upload"
    return "apply"


def carry_redetect(document: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
    updated = dict(document)
    if not found.get("ok"):
        updated["detection"] = str(found.get("state") or "pending_unreachable")
        return updated
    default = document.get("default_price_sats")
    try:
        default_price = 20 if default is None else int(default)
    except (TypeError, ValueError):
        default_price = 20
    kind = "mcp" if document.get("kind") == "mcp" else "api"

    def _norm(path: str) -> str:
        if kind == "mcp" or not path.startswith("/"):
            return path
        parts = path.split("/")[1:]
        return "/" + "/".join("*" if part.startswith("{") and part.endswith("}") else part for part in parts)

    old: dict[str, int] = {}
    for item in document.get("routes") or []:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        try:
            old[_norm(str(item["path"]))] = int(item.get("price_sats") or 0)
        except (TypeError, ValueError):
            continue
    published: set[str] = set()
    routes: list[dict[str, Any]] = []
    for item in found.get("routes") or []:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        path = _norm(str(item["path"]))
        if path in published:
            continue
        published.add(path)
        if path in old:
            price = old[path]
        elif kind == "api" and path in ALWAYS_FREE:
            price = 0
        else:
            price = default_price
        routes.append({"path": path, "price_sats": price})
    for path, price in old.items():
        if price <= 0 and path not in published and path not in ALWAYS_FREE:
            routes.append({"path": path, "price_sats": 0})
    updated["routes"] = routes
    updated["default_price_sats"] = default_price
    updated["detection"] = "ok"
    updated["usdc"] = document.get("usdc") or "off"
    updated["service_url"] = document.get("service_url")
    updated["mode"] = document.get("mode")
    updated["kind"] = kind
    return updated


def attach_price_list(table: PriceList, path: str | os.PathLike[str], *, key: str | None = None) -> None:
    """Start background sync when an sgp_ key is available. Never raises."""
    found = installation_key(key)
    if not found:
        return
    sync = PriceSync(table, path, key=found)
    table._sync = sync
    sync.start()
