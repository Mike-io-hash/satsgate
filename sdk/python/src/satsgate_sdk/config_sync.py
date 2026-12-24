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
        tmp = directory / "sync-state.json.tmp"
        tmp.write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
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
    for item in document.get("routes") or []:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        path = str(item["path"])
        if path in {"/**", "*"}:
            continue
        try:
            prices[path] = int(item.get("price_sats") or 0)
        except (TypeError, ValueError):
            continue
    default = document.get("default_price_sats")
    try:
        default_sats = 0 if default is None else int(default)
    except (TypeError, ValueError):
        default_sats = 10
    payload: dict[str, Any] = {
        "version": 1,
        "kind": kind,
        "default_sats": default_sats,
        "prices": prices,
        "usdc": usdc_mode(document.get("usdc")),
    }
    payload["free"] = ["/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico"] if kind == "api" else []
    return payload


def document_from_prices(data: dict[str, Any]) -> dict[str, Any]:
    kind = "mcp" if data.get("kind") == "mcp" else "api"
    routes = []
    prices = data.get("prices") if isinstance(data.get("prices"), dict) else {}
    for path, sats in prices.items():
        try:
            routes.append({"path": str(path), "price_sats": int(sats)})
        except (TypeError, ValueError):
            continue
    try:
        default_price = int(data.get("default_sats", 10))
    except (TypeError, ValueError):
        default_price = 10
    usdc = usdc_mode(data.get("usdc"))
    return {
        "schema": 1,
        "mode": "sdk",
        "kind": kind,
        "service_url": None,
        "usdc": "on" if usdc == "live" else usdc,
        "routes": routes,
        "default_price_sats": default_price,
        "detection": "ok",
    }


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
        digest = file_digest(self.path)
        previous = read_state(self.root).get("digest")
        local_changed = bool(digest and previous and digest != previous)
        if local_changed:
            self._upload_local()
        status, body = self._request(
            "GET", f"/v1/installations/{self.installation_id}/config?since_revision={self.revision}"
        )
        if status == 0:
            log.debug("sdk config sync: Satsgate is unreachable; keeping the last applied prices")
            return False
        if status != 200:
            return False
        revision = int(body.get("revision") or 0)
        if body.get("changed") and isinstance(body.get("config"), dict) and not local_changed:
            self._apply(body["config"], revision)
        if body.get("redetect_requested_at"):
            self._redetect(body.get("config") if isinstance(body.get("config"), dict) else None)
        ack = f"/v1/installations/{self.installation_id}/config?applied_revision={self.revision}"
        if body.get("redetect_requested_at"):
            ack += "&redetect_done=1"
        self._request("GET", ack)
        return True

    def _upload_local(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or self.installation_id is None:
            return
        status, body = self._request(
            "PUT",
            f"/v1/installations/{self.installation_id}/config",
            json_body={"config": document_from_prices(data), "summary": "Saved from a local file edit"},
        )
        if status < 400:
            self.revision = int(body.get("revision") or self.revision)
            write_state(self.root, {"digest": file_digest(self.path), "revision": self.revision})

    def _apply(self, document: dict[str, Any], revision: int) -> None:
        try:
            fresh = PriceList.from_dict(prices_from_document(document))
        except PricesError:
            return
        self.table.replace_from(fresh)
        try:
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(prices_from_document(document), indent=2) + "\n", encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass
        self.revision = revision
        write_state(self.root, {"digest": file_digest(self.path), "revision": revision})

    def _redetect(self, current: dict[str, Any] | None) -> None:
        document = dict(current or {})
        document.setdefault("schema", 1)
        document.setdefault("mode", "sdk")
        document.setdefault("kind", self.table.kind)
        document.setdefault("usdc", "off")
        document.setdefault("routes", [])
        document.setdefault("default_price_sats", 20)
        document["detection"] = document.get("detection") or "ok"
        if self.installation_id is None:
            return
        status, body = self._request(
            "PUT",
            f"/v1/installations/{self.installation_id}/config",
            json_body={"config": document, "summary": "Redetected routes"},
        )
        if status < 400:
            self._apply(document, int(body.get("revision") or self.revision))


def attach_price_list(table: PriceList, path: str | os.PathLike[str], *, key: str | None = None) -> None:
    """Start background sync when an sgp_ key is available. Never raises."""
    found = installation_key(key)
    if not found:
        return
    sync = PriceSync(table, path, key=found)
    table._sync = sync
    sync.start()
