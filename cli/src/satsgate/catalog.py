"""The price table of `satsgate init`: defaults, detection, edits, the review screen, and the YAML.

A row is a route (API) or a tool (MCP). Its price is a number of sats, ``"free"``, or ``None``.
``None`` means the row follows the most specific ``PREFIX/**`` row above it, and in the end ``/**``
(API) or ``*`` (MCP). The proxy checks free paths first and then takes the first route that
matches, so routes are written from the most specific to ``/**``.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

DEFAULT_SATS = 20
MAX_SATS = 10_000_000
CATCH_ALL = "/**"
MCP_DEFAULT = "*"
FREE_DEFAULTS = ("/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico")
API_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
GROUP_THRESHOLD = 30
MAX_DETECTED = 500
OPENAPI_PATHS = (
    "/openapi.json",
    "/swagger.json",
    "/v3/api-docs",
    "/docs/openapi.json",
    "/api/openapi.json",
    "/swagger/v1/swagger.json",
)
DETECT_TIMEOUT = 3.0
DETECT_BUDGET = 8.0
MAX_SPEC_BYTES = 5 * 1024 * 1024
MAX_TOOL_PAGES = 10
CHECKSUM_PREFIX = "# init-checksum: "
CATCH_ALL_ROUTE = "default"
_TOOL_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_PARAM = re.compile(r"^\{[^{}/]+\}$")
_SEGMENT = re.compile(r"^[A-Za-z0-9._~!$&'()+,;=:@%-]+$")
_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]+")
_SPEC_METHODS = frozenset(method.lower() for method in API_METHODS)
_MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-11-25",
}

_BATCH_WORDS = {"u", "usdc", "usdc on", "usdc off", "?", "help", "all"}


class CatalogError(ValueError):
    """A change that cannot be applied. The message says how to fix it."""


@dataclass
class Row:
    target: str
    price: int | str | None
    source: str = "default"

    @property
    def free(self) -> bool:
        return self.price == "free"


@dataclass
class Catalog:
    kind: str
    rows: list[Row] = field(default_factory=list)
    usdc: str = "off"
    detection: dict[str, Any] = field(default_factory=dict)
    public_url: str = ""
    usdc_pending: bool = False
    allow_public_url: bool = False
    infer_pending: bool = True
    usdc_unknown: bool = False

    @property
    def default_target(self) -> str:
        return MCP_DEFAULT if self.kind == "mcp" else CATCH_ALL

    def find(self, target: str) -> Row | None:
        key = identity(self.kind, target)
        for row in self.rows:
            if identity(self.kind, row.target) == key:
                return row
        return None


# ---------------------------------------------------------------- targets


def identity(kind: str, target: str) -> str:
    return to_glob(target) if kind == "api" else target


def to_glob(target: str) -> str:
    """`/items/{id}` -> `/items/*`. Other targets are returned as they are."""
    if target in {"/", CATCH_ALL}:
        return target
    parts = target.split("/")[1:]
    return "/" + "/".join("*" if _PARAM.match(part) else part for part in parts)


def check_route(target: str) -> str:
    """Return the cleaned route, or raise with the fix."""
    text = target.strip()
    if not text.startswith("/"):
        raise CatalogError(f"{text or 'A route'} must start with /, for example /weather.")
    if len(text) > 1 and text.endswith("/"):
        text = text.rstrip("/") or "/"
    if text in {"/", CATCH_ALL}:
        return text
    if any(char in text for char in "?#\\ "):
        raise CatalogError(f"{text}: a route has no spaces, ?, #, or \\. Example: /weather/today.")
    parts = text.split("/")[1:]
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        if part == "":
            raise CatalogError(f"{text} has an empty segment (//). Example: /weather/today.")
        if part == "**":
            if not last:
                raise CatalogError(f"{text}: ** only goes at the end, for example /weather/**.")
            continue
        if part == "*" or _PARAM.match(part):
            continue
        if "*" in part or "{" in part or "}" in part:
            raise CatalogError(
                f"{text}: use * or {{name}} for a whole segment and ** at the end, for example /items/{{id}} or /weather/**."
            )
        if part in {".", ".."} or not _SEGMENT.match(part):
            raise CatalogError(f"{text}: a segment uses letters, digits, and - . _ ~. Example: /weather/today.")
    return text


def check_tool(target: str) -> str:
    text = target.strip()
    if text == MCP_DEFAULT:
        return text
    if not _TOOL_NAME.fullmatch(text):
        raise CatalogError(f"{text or 'A tool name'}: a tool name uses letters, digits, _, ., or - (up to 128).")
    return text


def parse_price(value: str) -> int | str:
    text = value.strip().lower().removesuffix("sats").removesuffix("sat").strip()
    if text == "free":
        return "free"
    try:
        sats = int(text)
    except ValueError:
        raise CatalogError(f"{value.strip() or 'The price'} is not a price. Use whole sats from 1 to 10000000, or free.") from None
    if sats < 1 or sats > MAX_SATS:
        raise CatalogError("A price is whole sats from 1 to 10000000, or free.")
    return sats


def parse_flag(value: str) -> tuple[str, int | str]:
    """`--price TARGET=SATS|free`. Raises with an example."""
    target, sep, price = value.rpartition("=")
    if not sep or not target.strip():
        raise CatalogError(
            f"--price {value}: use TARGET=SATS or TARGET=free, for example --price /weather=15 or --price deep_search=25."
        )
    target = target.strip()
    if target.startswith("/"):
        target = check_route(target)
    else:
        target = check_tool(target)
    return target, parse_price(price)


def target_kind(target: str) -> str:
    return "api" if target.startswith("/") else "mcp"


def _segments(glob: str) -> list[str]:
    return [] if glob in {"/", ""} else glob.split("/")[1:]


def _covers(prefix_glob: str, glob: str) -> bool:
    """True when `PREFIX/**` covers `glob`. `*` in the prefix matches one segment."""
    if prefix_glob == CATCH_ALL:
        return True
    head = _segments(prefix_glob)[:-1]
    body = _segments(glob)
    if body and body[-1] == "**":
        body = body[:-1]
    if len(body) < len(head):
        return False
    return all(want == "*" or want == got for want, got in zip(head, body))


def _sample(glob: str) -> str:
    parts = ["check" if part in {"*", "**"} else part for part in _segments(glob)]
    return "/" + "/".join(parts)


def _glob_regex(glob: str) -> re.Pattern[str]:
    if glob == "/":
        return re.compile("^/$")
    if glob == CATCH_ALL:
        return re.compile("^/.*$")
    body = ["^"]
    for part in _segments(glob):
        if part == "**":
            body.append("(?:/.*)?")
        elif part == "*":
            body.append("/[^/]+")
        else:
            body.append("/" + re.escape(part))
    body.append("$")
    return re.compile("".join(body))


def specificity(glob: str) -> tuple:
    if glob == CATCH_ALL:
        return ((3,), glob)
    rank = tuple(2 if part == "**" else 1 if part == "*" else 0 for part in _segments(glob))
    return (rank, glob)


# ---------------------------------------------------------------- building


def new_catalog(kind: str) -> Catalog:
    catalog = Catalog(kind=kind)
    if kind == "api":
        catalog.rows = [Row(path, "free", "free_default") for path in FREE_DEFAULTS]
        catalog.rows.append(Row(CATCH_ALL, DEFAULT_SATS, "default"))
    else:
        catalog.rows = [Row(MCP_DEFAULT, DEFAULT_SATS, "default")]
    catalog.detection = {"source": "none", "url": None, "count": 0, "detail": None}
    return catalog


def add_detected(catalog: Catalog, targets: list[str], *, spec_path: str | None = None) -> None:
    for target in targets:
        if catalog.find(target) is None:
            catalog.rows.insert(_insert_at(catalog), Row(target, None, "detected"))
    if spec_path and catalog.find(spec_path) is None:
        catalog.rows.insert(_insert_at(catalog), Row(spec_path, "free", "spec"))


def _insert_at(catalog: Catalog) -> int:
    for index, row in enumerate(catalog.rows):
        if row.target == catalog.default_target:
            return index
    return len(catalog.rows)


def apply_change(
    catalog: Catalog, target: str, price: int | str | None, *, source: str, drop: bool = False
) -> Row | None:
    """Set a price (`None` with source `remove` drops or resets the row). Raises with the fix.

    `drop` is the `satsgate price` command: removal deletes the row whatever its source.
    `satsgate price` and the interactive editor pass `drop=True`.
    """
    if catalog.kind == "api":
        if not target.startswith("/"):
            raise CatalogError(
                f"{target} is a tool name. This config charges an HTTP API, so a price needs a route that starts with /, "
                "for example /search 25. For an MCP server, run satsgate init --kind mcp."
            )
        target = check_route(target)
    else:
        if target.startswith("/"):
            raise CatalogError(
                f"{target} is a route. This config charges an MCP server, so a price needs a tool name, for example deep_search 25. "
                "For an HTTP API, run satsgate init --kind api."
            )
        target = check_tool(target)
    row = catalog.find(target)
    default = catalog.default_target
    if source == "remove":
        if row is None:
            raise CatalogError(f"{target} is not in the table. Type a route with a price to add it, for example {target} 15.")
        if row.target == default:
            raise CatalogError(f"{default} is the price for everything else and stays. Set a price instead, for example {default} 10.")
        if drop or row.source not in {"detected", "kept"}:
            catalog.rows.remove(row)
        else:
            row.price = None
        return row
    if catalog.kind == "api" and identity("api", target) == CATCH_ALL and price == "free":
        raise CatalogError(
            "/** cannot be free: free paths always win in the proxy, so nothing would be charged. "
            "Mark the routes you want free one by one, for example /stats free, and keep a price on /**."
        )
    if row is None:
        row = Row(target, price, source)
        catalog.rows.insert(_insert_at(catalog), row)
    else:
        row.price = price
        row.source = source
    return row


def effective(catalog: Catalog, row: Row) -> int | str:
    if row.price is not None:
        return row.price
    if catalog.kind == "mcp":
        base = catalog.find(MCP_DEFAULT)
        return base.price if base and base.price is not None else DEFAULT_SATS
    glob = to_glob(row.target)
    best: tuple[int, int | str] | None = None
    for other in catalog.rows:
        other_glob = to_glob(other.target)
        if other is row or other.price is None or not other_glob.endswith("/**"):
            continue
        if _covers(other_glob, glob):
            depth = len(_segments(other_glob))
            if best is None or depth > best[0]:
                best = (depth, other.price)
    return best[1] if best else DEFAULT_SATS


def validate(catalog: Catalog) -> None:
    """Raise when the proxy would not charge what the table shows."""
    priced = [row for row in catalog.rows if effective(catalog, row) != "free"]
    if not priced:
        raise CatalogError(
            "Nothing has a price, so nothing would be charged. Give at least one row a price, for example "
            + ("/** 20." if catalog.kind == "api" else "* 20.")
        )
    if catalog.kind != "api":
        return
    free_globs = [to_glob(row.target) for row in catalog.rows if row.free]
    for row in catalog.rows:
        if row.price is None or row.free:
            continue
        glob = to_glob(row.target)
        if glob == CATCH_ALL:
            continue
        for free in free_globs:
            if free != glob and _glob_regex(free).fullmatch(_sample(glob)):
                raise CatalogError(
                    f"{row.target} has a price, but {free} is free and free paths always win. "
                    f"Give {free} a price, or make {row.target} free too."
                )


def apply_flags(catalog: Catalog, prices: list[tuple[str, int | str]]) -> None:
    for target, price in prices:
        apply_change(catalog, target, price, source="flag")
    validate(catalog)


# ---------------------------------------------------------------- detection


def _deadline_left(deadline: float) -> float:
    return max(0.1, min(DETECT_TIMEOUT, deadline - time.monotonic()))


def _join(base: str, path: str) -> str:
    return base.rstrip("/") + path


def detect_openapi(upstream: str, transport: Any) -> tuple[list[str], dict[str, Any]]:
    """GET the usual OpenAPI locations on the upstream. Only reads. Returns routes and a detail."""
    deadline = time.monotonic() + DETECT_BUDGET
    tried: list[str] = []
    last = "nothing answered"
    try:
        client = httpx.Client(transport=transport, follow_redirects=False, timeout=DETECT_TIMEOUT)
    except Exception:
        return [], {"source": "none", "url": None, "count": 0, "detail": "no client"}
    with client:
        for path in OPENAPI_PATHS:
            if time.monotonic() >= deadline:
                last = "the time limit was reached"
                break
            url = _join(upstream, path)
            tried.append(path)
            try:
                response = client.get(url, headers={"Accept": "application/json"}, timeout=_deadline_left(deadline))
            except httpx.ConnectError:
                last = "the connection was refused"
                break
            except httpx.TimeoutException:
                last = "it timed out"
                continue
            except httpx.HTTPError as exc:
                last = exc.__class__.__name__
                continue
            if response.status_code != 200:
                last = f"HTTP {response.status_code}"
                continue
            if len(response.content) > MAX_SPEC_BYTES:
                last = "the document is larger than 5 MB"
                continue
            try:
                document = response.json()
            except ValueError:
                last = "not JSON"
                continue
            routes, problem = routes_from_spec(document)
            if problem:
                last = problem
                continue
            detail = {"source": "openapi", "url": url, "count": len(routes), "detail": None, "spec_path": path}
            if len(routes) > MAX_DETECTED:
                detail["detail"] = f"truncated to the first {MAX_DETECTED} routes"
                routes = routes[:MAX_DETECTED]
                detail["count"] = MAX_DETECTED
            return routes, detail
    return [], {"source": "none", "url": _join(upstream, OPENAPI_PATHS[0]), "count": 0, "detail": last, "tried": tried}


def routes_from_spec(document: object) -> tuple[list[str], str | None]:
    if not isinstance(document, dict) or not ("openapi" in document or "swagger" in document):
        return [], "not an OpenAPI document"
    paths = document.get("paths")
    if not isinstance(paths, dict):
        return [], "the document has no paths"
    prefix = ""
    servers = document.get("servers")
    if isinstance(servers, list) and servers and isinstance(servers[0], dict):
        server_path = urlsplit(str(servers[0].get("url") or "")).path
        if server_path and server_path != "/" and "{" not in server_path:
            prefix = "/" + server_path.strip("/")
    base_path = document.get("basePath")
    if isinstance(base_path, str) and base_path not in {"", "/"} and not prefix:
        prefix = "/" + base_path.strip("/")
    found: list[str] = []
    seen: set[str] = set()
    for raw, operations in paths.items():
        if not isinstance(raw, str) or not raw.startswith("/"):
            continue
        if isinstance(operations, dict) and not (set(operations) & _SPEC_METHODS):
            continue
        target = _clean_spec_path(prefix + raw if raw != "/" or not prefix else prefix)
        if target is None:
            continue
        key = to_glob(target)
        if key in seen:
            continue
        seen.add(key)
        found.append(target)
    found.sort(key=lambda item: specificity(to_glob(item)))
    return found, None


def _clean_spec_path(raw: str) -> str | None:
    text = raw if raw == "/" else raw.rstrip("/")
    parts = text.split("/")[1:] if text != "/" else []
    cleaned: list[str] = []
    for part in parts:
        if part == "":
            return None
        if _PARAM.match(part):
            cleaned.append(part)
        elif "{" in part or "}" in part:
            cleaned.append("{" + re.sub(r"[^A-Za-z0-9_]", "", part) + "}" if re.sub(r"[^A-Za-z0-9_]", "", part) else "{param}")
        elif "*" in part or not _SEGMENT.match(part) or part in {".", ".."}:
            return None
        else:
            cleaned.append(part)
    return "/" + "/".join(cleaned) if cleaned else "/"


def _rpc_messages(response: httpx.Response) -> list[dict]:
    kind = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    texts: list[str] = []
    if kind == "text/event-stream":
        data: list[str] = []
        for line in response.text.splitlines():
            if line == "":
                if data:
                    texts.append("\n".join(data))
                    data = []
            elif line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
        if data:
            texts.append("\n".join(data))
    else:
        texts.append(response.text)
    messages: list[dict] = []
    for text in texts:
        try:
            value = json.loads(text)
        except ValueError:
            continue
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, dict):
                messages.append(item)
    return messages


def _rpc_result(response: httpx.Response, request_id: int) -> dict | None:
    for message in _rpc_messages(response):
        if message.get("id") == request_id and isinstance(message.get("result"), dict):
            return message["result"]
    return None


def detect_tools(url: str, transport: Any) -> tuple[list[str], dict[str, Any]]:
    """initialize, notifications/initialized, and tools/list on the upstream MCP. Calls no tool."""
    deadline = time.monotonic() + DETECT_BUDGET
    names: list[str] = []
    skipped = 0
    try:
        client = httpx.Client(transport=transport, follow_redirects=False, timeout=DETECT_TIMEOUT)
    except Exception:
        return [], {"source": "none", "url": url, "count": 0, "detail": "no client"}
    headers = dict(_MCP_HEADERS)
    with client:
        try:
            init = client.post(
                url,
                headers=headers,
                timeout=_deadline_left(deadline),
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "satsgate-init", "version": "1"},
                    },
                },
            )
            if init.status_code != 200 or _rpc_result(init, 1) is None:
                return [], {"source": "none", "url": url, "count": 0, "detail": f"initialize answered HTTP {init.status_code}"}
            session = init.headers.get("mcp-session-id")
            if session:
                headers["Mcp-Session-Id"] = session
            client.post(
                url,
                headers=headers,
                timeout=_deadline_left(deadline),
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            cursor: str | None = None
            for page in range(MAX_TOOL_PAGES):
                params: dict[str, Any] = {"cursor": cursor} if cursor else {}
                listed = client.post(
                    url,
                    headers=headers,
                    timeout=_deadline_left(deadline),
                    json={"jsonrpc": "2.0", "id": 2 + page, "method": "tools/list", "params": params},
                )
                result = _rpc_result(listed, 2 + page)
                if result is None:
                    return [], {"source": "none", "url": url, "count": 0, "detail": f"tools/list answered HTTP {listed.status_code}"}
                for tool in result.get("tools") or []:
                    name = tool.get("name") if isinstance(tool, dict) else None
                    if isinstance(name, str) and _TOOL_NAME.fullmatch(name) and name not in names:
                        names.append(name)
                    else:
                        skipped += 1
                cursor = result.get("nextCursor") if isinstance(result.get("nextCursor"), str) else None
                if not cursor or time.monotonic() >= deadline:
                    break
            if session:
                try:
                    client.delete(url, headers=headers, timeout=_deadline_left(deadline))
                except httpx.HTTPError:
                    pass
        except httpx.ConnectError:
            return [], {"source": "none", "url": url, "count": 0, "detail": "the connection was refused"}
        except httpx.TimeoutException:
            return [], {"source": "none", "url": url, "count": 0, "detail": "it timed out"}
        except httpx.HTTPError as exc:
            return [], {"source": "none", "url": url, "count": 0, "detail": exc.__class__.__name__}
    detail = {"source": "tools_list", "url": url, "count": len(names), "detail": None}
    if skipped:
        detail["detail"] = f"{skipped} tool name(s) skipped: a name uses letters, digits, _, ., or -"
    if len(names) > MAX_DETECTED:
        names = names[:MAX_DETECTED]
        detail["count"] = MAX_DETECTED
        detail["detail"] = f"truncated to the first {MAX_DETECTED} tools"
    return names, detail


# ---------------------------------------------------------------- review screen


def _price_text(value: int | str) -> str:
    return "free" if value == "free" else f"{value} sats"


def _label(catalog: Catalog, row: Row) -> str:
    if row.target == CATCH_ALL:
        return "/** (every other path)"
    if row.target == MCP_DEFAULT:
        return "* (every other tool)"
    return row.target


def _groups(catalog: Catalog) -> list[tuple[str, list[Row]]]:
    """Rows grouped by first segment. Only used above GROUP_THRESHOLD rows."""
    order: list[str] = []
    members: dict[str, list[Row]] = {}
    for row in catalog.rows:
        if row.target == CATCH_ALL:
            continue
        segments = _segments(to_glob(row.target))
        key = "/" + segments[0] if segments and segments[0] not in {"*", "**"} else row.target
        if key not in members:
            members[key] = []
            order.append(key)
        members[key].append(row)
    return [(key, members[key]) for key in order]


def needs_groups(catalog: Catalog) -> bool:
    return catalog.kind == "api" and len([row for row in catalog.rows if row.target != CATCH_ALL]) > GROUP_THRESHOLD


def effectively_pending(catalog: Catalog) -> bool:
    return bool(
        catalog.allow_public_url
        and catalog.usdc != "off"
        and not catalog.public_url
        and (catalog.usdc_pending or catalog.infer_pending)
    )


def _usdc_footer_label(catalog: Catalog) -> str:
    if effectively_pending(catalog):
        if catalog.usdc == "test":
            return "pending (test mode, needs public URL)"
        return "pending (needs public URL)"
    return {"live": "on", "test": "test (Base Sepolia)", "off": "off"}[catalog.usdc]


def _usdc_cell(catalog: Catalog, value: int | str) -> str:
    if value == "free" or catalog.usdc == "off":
        return "-"
    if effectively_pending(catalog):
        return "pending"
    return "yes"


def table_lines(catalog: Catalog, expanded: set[str] | None = None, *, numbered: bool = False) -> list[str]:
    expanded = expanded if expanded is not None else set()
    if numbered:
        return _numbered_table_lines(catalog, expanded)
    head = "Tool" if catalog.kind == "mcp" else "Route"
    usdc = _usdc_footer_label(catalog)
    lines = [f"  {head:<34} {'Price':<10} USDC"]

    def line(label: str, value: int | str) -> str:
        on = _usdc_cell(catalog, value)
        return f"  {label:<34} {_price_text(value):<10} {on}"

    default = catalog.find(catalog.default_target)
    if needs_groups(catalog) and "all" not in expanded:
        for number, (key, rows) in enumerate(_groups(catalog), start=1):
            if len(rows) == 1 or key in expanded:
                for row in rows:
                    lines.append(line(_label(catalog, row), effective(catalog, row)))
                continue
            values = {effective(catalog, row) for row in rows}
            if len(values) == 1:
                summary = _price_text(values.pop())
            else:
                numbers = sorted(value for value in values if value != "free")
                summary = f"{numbers[0]}-{numbers[-1]} sats" if numbers else "free"
                if "free" in values:
                    summary += " + free"
            lines.append(f"  [{number}] {key + '/**':<30} {len(rows):>3} routes  {summary}")
        if default is not None:
            lines.append(line(_label(catalog, default), effective(catalog, default)))
        lines.append('  Type a group number to open it, or "all" to list every route.')
    else:
        for row in catalog.rows:
            if row is default:
                continue
            lines.append(line(_label(catalog, row), effective(catalog, row)))
        if default is not None:
            lines.append(line(_label(catalog, default), effective(catalog, default)))
    defaults = [row.target for row in catalog.rows if row.source == "free_default" and effective(catalog, row) == "free"]
    if defaults:
        lines.append("  Default free paths: " + ", ".join(defaults) + " (free unless you give them a price).")
    lines.append(f"  USDC on Base: {usdc}")
    if catalog.allow_public_url and catalog.public_url:
        lines.append(f"  Public URL: {catalog.public_url}")
    elif effectively_pending(catalog):
        lines.append("  Public URL: not set")
    return lines


def _display_rows(catalog: Catalog) -> list[Row]:
    """Every row in the order the ungrouped table prints them: listed rows, then the default."""
    default = catalog.find(catalog.default_target)
    rows = [row for row in catalog.rows if row is not default]
    if default is not None:
        rows.append(default)
    return rows


def _multi_group_keys(catalog: Catalog) -> list[str]:
    """Groups that hold more than one row, in table order. [1] is the first of these."""
    return [key for key, rows in _groups(catalog) if len(rows) > 1]


def _collapsed(catalog: Catalog, expanded: set[str]) -> bool:
    return needs_groups(catalog) and "all" not in expanded


def _shown_rows(catalog: Catalog, expanded: set[str]) -> list[Row]:
    """Rows that get a row number in this view, top to bottom."""
    if not _collapsed(catalog, expanded):
        return _display_rows(catalog)
    shown: list[Row] = []
    for key, rows in _groups(catalog):
        if len(rows) == 1 or key in expanded:
            shown.extend(rows)
    default = catalog.find(catalog.default_target)
    if default is not None:
        shown.append(default)
    return shown


def _label_width(labels: list[str]) -> int:
    """34 to 64. A label longer than 62 does not widen the column, and is not cut."""
    longest = 0
    for label in labels:
        if len(label) <= 62:
            longest = max(longest, len(label))
    return min(64, max(34, longest + 2))


def _group_summary(catalog: Catalog, rows: list[Row]) -> str:
    values = {effective(catalog, row) for row in rows}
    if len(values) == 1:
        return _price_text(values.pop())
    numbers = sorted(value for value in values if value != "free")
    summary = f"{numbers[0]}-{numbers[-1]} sats" if numbers else "free"
    if "free" in values:
        summary += " + free"
    return summary


def _footer(catalog: Catalog, usdc: str) -> list[str]:
    lines: list[str] = []
    defaults = [row.target for row in catalog.rows if row.source == "free_default" and effective(catalog, row) == "free"]
    if defaults:
        lines.append("  Default free paths: " + ", ".join(defaults) + " (free unless you give them a price).")
    lines.append(f"  USDC on Base: {usdc}")
    if catalog.allow_public_url and catalog.public_url:
        lines.append(f"  Public URL: {catalog.public_url}")
    elif effectively_pending(catalog):
        lines.append("  Public URL: not set")
    return lines


def _numbered_table_lines(catalog: Catalog, expanded: set[str]) -> list[str]:
    shown = _shown_rows(catalog, expanded)
    width = _label_width([_label(catalog, row) for row in shown])
    head = "Tool" if catalog.kind == "mcp" else "Route"
    usdc = _usdc_footer_label(catalog)
    lines = [f"{'#':>4}  {head:<{width}} {'Price':<10} USDC"]

    def line(number: int, row: Row) -> str:
        value = effective(catalog, row)
        on = _usdc_cell(catalog, value)
        return f"{number:>4}  {_label(catalog, row):<{width}} {_price_text(value):<10} {on}"

    if _collapsed(catalog, expanded):
        number = 0
        group_no = 0
        for key, rows in _groups(catalog):
            if len(rows) > 1:
                group_no += 1
                if key not in expanded:
                    summary = _group_summary(catalog, rows)
                    lines.append(f"  [{group_no}] {key + '/**':<30} {len(rows):>3} routes  {summary}")
                    continue
            for row in rows:
                number += 1
                lines.append(line(number, row))
        default = catalog.find(catalog.default_target)
        if default is not None:
            number += 1
            lines.append(line(number, default))
        lines.append('  Type a group number to open it, or "all" to list every route.')
    else:
        for number, row in enumerate(shown, start=1):
            lines.append(line(number, row))
    lines.extend(_footer(catalog, usdc))
    return lines


def _route_depth(target: str) -> int:
    """How many non-empty segments a route has. `/v1/alerts` has 2; `/ping` has 1."""
    return len([part for part in target.split("/") if part])


def _listed_example(catalog: Catalog, expanded: set[str]) -> tuple[str, int] | None:
    """A listed row shown in this view, and its number in that view.

    API catalogs prefer the first eligible route with two or more segments, so the
    example shows that the full route goes before the price. MCP catalogs keep the
    first eligible tool.
    """
    first: tuple[str, int] | None = None
    for number, row in enumerate(_shown_rows(catalog, expanded), start=1):
        if row.target == catalog.default_target or row.source == "free_default":
            continue
        if first is None:
            first = (row.target, number)
        if catalog.kind == "api" and _route_depth(row.target) >= 2:
            return row.target, number
        if catalog.kind != "api":
            return row.target, number
    return first


def _suffix_matches(catalog: Catalog, new_target: str) -> list[Row]:
    """Listed API routes that the new route ends like, in table order."""
    if catalog.kind != "api":
        return []
    if not new_target.startswith("/") or new_target in {"/", catalog.default_target} or "*" in new_target:
        return []
    matches: list[Row] = []
    for row in catalog.rows:
        if row.target == catalog.default_target or row.source == "free_default":
            continue
        if row.target != new_target and row.target.endswith(new_target):
            matches.append(row)
    return matches


def _match_label(row: Row, shown: list[Row]) -> str:
    for number, item in enumerate(shown, start=1):
        if item is row or item.target == row.target:
            return f"#{number} {row.target}"
    return row.target


def _added_route_notice(catalog: Catalog, new_row: Row, expanded: set[str]) -> str | None:
    """One line after a new route that ends like a listed one. None when there is no match."""
    matches = _suffix_matches(catalog, new_row.target)
    if not matches:
        return None
    shown = _shown_rows(catalog, expanded)
    labels = [_match_label(row, shown) for row in matches]
    if len(labels) == 1:
        meant = labels[0]
    elif len(labels) == 2:
        meant = f"{labels[0]} or {labels[1]}"
    else:
        meant = f"{labels[0]}, {labels[1]}, or {len(labels) - 2} more"
    price = _price_text(effective(catalog, new_row))
    return (
        f"Added new route {new_row.target} ({price}). Did you mean {meant}? "
        f'Use "{new_row.target}=remove" to drop it.'
    )


def editor_help(catalog: Catalog, expanded: set[str] | None = None) -> str:
    """Help for the table on screen. The examples are rows from the view on screen."""
    expanded = expanded if expanded is not None else set()
    url_help = ""
    if catalog.allow_public_url and (catalog.usdc != "off" or catalog.usdc_pending):
        url_help = " `url=https://...` sets the public URL."
    tail = (
        " Separate several changes with commas. `u` turns USDC on or off."
        + url_help
        + " Press Enter on an empty line to confirm."
    )
    shown = _shown_rows(catalog, expanded)
    listed = _listed_example(catalog, expanded)
    if catalog.kind == "mcp":
        if listed is None:
            number = next(index for index, row in enumerate(shown, start=1) if row.target == MCP_DEFAULT)
            return (
                "Type a change and press Enter. Examples: "
                f'"{number}=15" or "default=15" sets the price of every other tool.' + tail
            )
        tool, number = listed
        return (
            "Type a change and press Enter. Examples: "
            f'"{tool}=25" or "{number}=25" sets a price, "{tool}=free" makes a tool free, '
            f'"{tool}=remove" drops a row, "default=15" changes the price of every other tool.' + tail
        )
    if listed is None:
        number = next(index for index, row in enumerate(shown, start=1) if row.target == CATCH_ALL)
        return (
            "Type a change and press Enter. Examples: "
            f'"{number}=15" or "default=15" sets the price of every other path, "/health=5" gives /health a price.'
            + tail
        )
    route, number = listed
    return (
        "Type a change and press Enter. Examples: "
        f'"{route}=15" or "{number}=15" sets a price, "{route}=free" makes a route free, '
        f'"{route}=remove" drops a row, "default=25" sets every other path.' + tail
    )


def _missing_price(target: str) -> str:
    return f'{target}: add a price after it, for example "{target}=15" or "{target}=free".'


def _no_row(catalog: Catalog, typed: str, count: int) -> str:
    if catalog.kind == "mcp":
        return f"There is no row {typed}. Type a number from 1 to {count}, or the tool name itself."
    return f"There is no row {typed}. Type a number from 1 to {count}, or the route itself."


def _split_item(item: str) -> tuple[str, str | None]:
    """Target and value. `=` wins when the text after the last one, stripped, has no spaces."""
    if "=" in item:
        left, _, right = item.rpartition("=")
        if " " not in right.strip():
            return left.strip(), right.strip() or None
    left, sep, right = item.rpartition(" ")
    if not sep or not left.strip():
        return item.strip(), None
    return left.strip(), right.strip() or None


def _named_tool(catalog: Catalog, target: str) -> bool:
    return catalog.kind == "mcp" and any(row.target == target for row in catalog.rows)


def _price_like(value: str) -> bool:
    text = value.strip().lower()
    if text in {"free", "remove", "delete"}:
        return True
    try:
        parse_price(value)
        return True
    except CatalogError:
        return False


def _apply_url(catalog: Catalog, item: str, say: Callable[[str], None] | None = None) -> str | None:
    """Apply url=<value> when allowed. None means this item was not a URL command."""
    if not catalog.allow_public_url:
        return None
    raw = item.strip()
    if not raw.lower().startswith("url="):
        return None
    value = raw.split("=", 1)[1]
    if _named_tool(catalog, "url") and _price_like(value):
        return None
    from satsgate.publicurl import EDITOR_HTTP_NOTE, INVALID_PUBLIC_URL, complete_public_url, http_or_loopback_note

    completed = complete_public_url(value)
    if not completed:
        return INVALID_PUBLIC_URL
    catalog.public_url = completed
    catalog.usdc_pending = False
    note = http_or_loopback_note(completed)
    if note and say is not None:
        say(EDITOR_HTTP_NOTE)
    return ""


def _apply_one(
    catalog: Catalog, item: str, expanded: set[str], *, in_batch: bool, added: list[Row] | None = None
) -> str | None:
    """Apply one price change to `catalog`. An error string means nothing in this call was applied."""
    url_error = _apply_url(catalog, item)
    if url_error is not None:
        return url_error or None
    grouped = _collapsed(catalog, expanded)
    if in_batch and (item.lower() in _BATCH_WORDS or (grouped and item.isdigit())):
        return _missing_price(item)
    target, value = _split_item(item)
    if target.isdigit() and not _named_tool(catalog, target):
        rows = _shown_rows(catalog, expanded)
        index = int(target) - 1
        if 0 <= index < len(rows):
            target = rows[index].target
        elif grouped and value is not None and 1 <= int(target) <= len(_multi_group_keys(catalog)):
            return (
                f'{target} is a group here. Type {target} to open it, or "all" to list every route; '
                "then use row numbers, or the route itself."
            )
        else:
            return _no_row(catalog, target, len(rows))
    elif not _named_tool(catalog, target) and target.lower() == "default":
        target = catalog.default_target
    if value is None:
        return _missing_price(target)
    before = {id(row) for row in catalog.rows}
    try:
        if value.lower() in {"remove", "delete"}:
            apply_change(catalog, target, None, source="remove", drop=True)
        else:
            apply_change(catalog, target, parse_price(value), source="edited")
    except CatalogError as exc:
        return str(exc)
    if added is not None:
        for row in catalog.rows:
            if id(row) not in before:
                added.append(row)
    return None


def _take_rows(catalog: Catalog, other: Catalog) -> None:
    catalog.rows = other.rows
    catalog.public_url = other.public_url
    catalog.usdc_pending = other.usdc_pending
    catalog.usdc = other.usdc


def _paint_usdc_line(line: str, ui: Any) -> str:
    if ui is None or not getattr(ui, "rich", False):
        return line
    if "Public URL:" in line:
        prefix, _, value = line.partition("Public URL:")
        value = value.strip()
        color = "yellow" if value == "not set" else "cyan"
        painted_value = ui.paint("yellow", value) if value == "not set" else value
        return prefix + ui.paint("cyan", "Public URL:") + " " + painted_value
    if "USDC on Base:" not in line:
        if line.rstrip().endswith(" pending"):
            return line[: line.rfind("pending")] + ui.paint("yellow", "pending")
        return line
    prefix, _, value = line.partition("USDC on Base:")
    value = value.strip()
    if value.startswith("pending"):
        color = "yellow"
    else:
        color = "green" if value == "on" else ("red" if value == "off" else "cyan")
    return prefix + ui.paint("cyan", "USDC on Base:") + " " + ui.paint(color, value)


def _ask_public_url(
    ask: Callable[[str], str],
    say: Callable[[str], None],
    ui: Any = None,
    *,
    remote: bool = False,
    project: str | None = None,
) -> str | None:
    """Return a completed URL, empty string to leave for later, or None when cancelled."""
    from satsgate.publicurl import (
        INVALID_PUBLIC_URL_PROMPT,
        PROMPT,
        PROMPT_LINE_1,
        PROMPT_LINE_2,
        complete_public_url,
        http_or_loopback_note,
    )

    lines = [PROMPT_LINE_1, PROMPT_LINE_2]
    if ui is not None and getattr(ui, "rich", False):
        say("\n".join(ui.card("Public URL for USDC", lines, tone="cyan")))
    else:
        say("Public URL for USDC")
        for line in lines:
            say(line)
    while True:
        try:
            typed = ask(PROMPT)
        except EOFError:
            return None
        if typed == "":
            return None
        if typed == "\n" or typed.strip() == "":
            return ""
        completed = complete_public_url(typed)
        if not completed:
            say(INVALID_PUBLIC_URL_PROMPT)
            continue
        note = http_or_loopback_note(completed)
        if note:
            from satsgate.usdcnotice import http_note_outside

            say(http_note_outside(remote=remote, project=project))
        return completed


def review(
    catalog: Catalog,
    ask: Callable[[str], str],
    say: Callable[[str], None],
    *,
    can_toggle_usdc: bool,
    usdc_on_mode: str = "live",
    ui: Any = None,
    allow_public_url: bool = False,
    prompt_public_url: bool = True,
) -> None:
    """The one review screen. Enter on an empty line confirms. Each change redraws the table."""
    catalog.allow_public_url = allow_public_url
    expanded: set[str] = set()
    before_usdc = catalog.usdc
    before_pending = catalog.usdc_pending

    def draw() -> None:
        say("\n".join(_paint_usdc_line(line, ui) for line in table_lines(catalog, expanded, numbered=True)))

    draw()
    say(editor_help(catalog, expanded))
    while True:
        say("Press Enter on an empty line to finish.")
        answer = ask("> ").strip()
        if not answer:
            try:
                validate(catalog)
            except CatalogError as exc:
                say(str(exc))
                continue
            if (
                allow_public_url
                and prompt_public_url
                and before_usdc == "off"
                and not before_pending
                and catalog.usdc != "off"
                and not catalog.public_url
            ):
                chosen = _ask_public_url(ask, say, ui)
                if chosen is None:
                    raise KeyboardInterrupt
                if chosen:
                    catalog.public_url = chosen
                    catalog.usdc_pending = False
                else:
                    catalog.usdc_pending = True
            return
        lowered = answer.lower()
        if lowered in {"?", "help"}:
            say(editor_help(catalog, expanded))
            continue
        if lowered in {"u", "usdc", "usdc on", "usdc off"}:
            if not can_toggle_usdc:
                from satsgate.invocation import cli as _cli

                say(
                    "USDC needs a connected wallet. Connect one from the Satsgate Dashboard with c) usdc "
                    f"(or run {_cli()} usdc)."
                )
                continue
            if lowered == "usdc on":
                catalog.usdc = usdc_on_mode
            elif lowered == "usdc off":
                catalog.usdc = "off"
            else:
                catalog.usdc = "off" if catalog.usdc != "off" else usdc_on_mode
            if catalog.usdc == "off":
                catalog.usdc_pending = False
            draw()
            say(editor_help(catalog, expanded))
            continue
        if lowered == "all" and needs_groups(catalog):
            expanded.add("all")
            draw()
            continue
        if lowered.isdigit() and _collapsed(catalog, expanded):
            keys = _multi_group_keys(catalog)
            index = int(lowered) - 1
            if 0 <= index < len(keys):
                expanded.symmetric_difference_update({keys[index]})
                draw()
            else:
                say(f'There is no group {lowered}. Type a number from the list, or "all".')
            continue
        trial = copy.deepcopy(catalog)
        added: list[Row] = []
        error = _apply_one(trial, answer, expanded, in_batch=False, added=added)
        if error is None:
            _take_rows(catalog, trial)
            if answer.strip().lower().startswith("url="):
                from satsgate.publicurl import EDITOR_HTTP_NOTE, http_or_loopback_note

                note = http_or_loopback_note(catalog.public_url)
                if note:
                    say(EDITOR_HTTP_NOTE)
            draw()
            for row in added:
                live = catalog.find(row.target)
                if live is None:
                    continue
                notice = _added_route_notice(catalog, live, expanded)
                if notice:
                    say(notice)
            continue
        if "," not in answer and ";" not in answer:
            say(error)
            continue
        parts = [part.strip() for part in re.split(r"[,;]", answer) if part.strip()]
        if not parts:
            say(error)
            continue
        trial = copy.deepcopy(catalog)
        added = []
        for part in parts:
            part_error = _apply_one(trial, part, expanded, in_batch=True, added=added)
            if part_error is not None:
                say(f'Nothing was changed. In "{part}", {part_error}')
                break
        else:
            _take_rows(catalog, trial)
            if any(part.strip().lower().startswith("url=") for part in parts):
                from satsgate.publicurl import EDITOR_HTTP_NOTE, http_or_loopback_note

                note = http_or_loopback_note(catalog.public_url)
                if note:
                    say(EDITOR_HTTP_NOTE)
            draw()
            for row in added:
                live = catalog.find(row.target)
                if live is None:
                    continue
                notice = _added_route_notice(catalog, live, expanded)
                if notice:
                    say(notice)


# ---------------------------------------------------------------- JSON and YAML


def to_json(catalog: Catalog) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    default = catalog.find(catalog.default_target)
    ordered = [row for row in catalog.rows if row is not default] + ([default] if default else [])
    for row in ordered:
        value = effective(catalog, row)
        entry: dict[str, Any] = {
            "target": row.target,
            "kind": "default" if row is default else ("tool" if catalog.kind == "mcp" else "route"),
            "price_sats": None if value == "free" else value,
            "free": value == "free",
            "source": row.source,
            "usdc": catalog.usdc != "off" and value != "free",
        }
        if catalog.kind == "api":
            entry["path"] = to_glob(row.target)
        items.append(entry)
    return items


def route_names(globs: list[str]) -> dict[str, str]:
    names: dict[str, str] = {CATCH_ALL: CATCH_ALL_ROUTE}
    used = {CATCH_ALL_ROUTE}
    for glob in globs:
        if glob == CATCH_ALL or glob in names:
            continue
        words = ["any" if part == "*" else "all" if part == "**" else part for part in _segments(glob)]
        base = _NAME_CHARS.sub("-", "-".join(words)).strip("-_")[:56] or "root"
        if not base[0].isalnum():
            base = "r" + base
        name = base
        counter = 2
        while name in used:
            name = f"{base}-{counter}"
            counter += 1
        used.add(name)
        names[glob] = name
    return names


def _x402_lines(catalog: Catalog, indent: str) -> str:
    if catalog.usdc == "off":
        return ""
    return f"{indent}x402: true\n{indent}x402_mode: {catalog.usdc}\n"


def render(
    catalog: Catalog,
    *,
    api_url: str,
    upstream: str,
    public_base: str,
    config: str,
    start: str,
    mcp_path: str = "/mcp",
) -> str:
    server = "server:\n  host: 127.0.0.1\n  port: 8080\n"
    if public_base.strip():
        server += f"  public_base: {json.dumps(public_base)}\n"
    head = (
        "# satsgate-proxy config written by `satsgate init`.\n"
        "# Lightning has no test network. A paid request moves real sats\n"
        "# to this merchant's Lightning Address.\n"
        f"# Start: {start}\n"
        "# Secrets live in .env (SATSGATE_API_KEY and SATSGATE_ORIGIN_SECRET).\n"
    )
    body = (
        "core:\n"
        f"  base_url: {json.dumps(api_url)}\n"
        "  api_key_env: SATSGATE_API_KEY\n"
        "upstream:\n"
        f"  base_url: {json.dumps(upstream)}\n"
        "origin:\n"
        "  secret_env: SATSGATE_ORIGIN_SECRET\n"
        f"{server}"
    )
    if catalog.kind == "mcp":
        head += "# Every tool has the default price unless it is listed. Other MCP messages are free.\n"
        default = catalog.find(MCP_DEFAULT)
        default_price = default.price if default and default.price is not None else DEFAULT_SATS
        tools = ""
        for row in catalog.rows:
            if row.target == MCP_DEFAULT:
                continue
            value = effective(catalog, row)
            if value == "free":
                tools += f"        {json.dumps(row.target)}: free\n"
            else:
                tools += f"        {json.dumps(row.target)}:\n          price_sats: {int(value)}\n          access: per_request\n"
        default_text = (
            " free\n" if default_price == "free" else f"\n        price_sats: {int(default_price)}\n        access: per_request\n"
        )
        body += (
            "routes:\n"
            "  - name: mcp\n"
            "    methods: [POST, DELETE]\n"
            f"    path: {json.dumps(mcp_path)}\n"
            f"{_x402_lines(catalog, '    ')}"
            "    mcp:\n"
            "      signal: in_band\n"
            f"      default:{default_text}"
            + ("      tools:\n" + tools if tools else "")
        )
    else:
        head += "# Free paths are checked first. Then the first route that matches sets the price.\n"
        free: list[str] = []
        priced: list[tuple[str, int]] = []
        free_prefixes = [to_glob(row.target) for row in catalog.rows if row.free and to_glob(row.target).endswith("/**")]
        priced_at: dict[str, int] = {}
        for row in catalog.rows:
            glob = to_glob(row.target)
            value = effective(catalog, row)
            if value == "free":
                if row.price is None and any(_covers(prefix, glob) for prefix in free_prefixes if prefix != glob):
                    continue
                if glob not in free:
                    free.append(glob)
            elif glob in priced_at:
                priced[priced_at[glob]] = (glob, int(value))
            else:
                priced_at[glob] = len(priced)
                priced.append((glob, int(value)))
        priced.sort(key=lambda item: specificity(item[0]))
        names = route_names([glob for glob, _price in priced])
        methods = ", ".join(API_METHODS)
        if free:
            body += "free_paths:\n" + "".join(f"  - {json.dumps(glob)}\n" for glob in free)
        body += "routes:\n"
        for glob, price in priced:
            body += (
                f"  - name: {names[glob]}\n"
                f"    methods: [{methods}]\n"
                f"    path: {json.dumps(glob)}\n"
                f"    price_sats: {price}\n"
                "    access: per_request\n"
                "    scope: route\n"
                f"{_x402_lines(catalog, '    ')}"
            )
    text = head + body
    return add_checksum(text)


def checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def add_checksum(text: str) -> str:
    marker = f"{CHECKSUM_PREFIX}{checksum(text)} (edit freely; after an edit, init leaves this file alone)\n"
    head, sep, rest = text.partition("core:\n")
    return head + marker + sep + rest


def owned(text: str) -> bool:
    """True when the file is exactly what init wrote: the checksum line matches the rest."""
    lines = text.splitlines(keepends=True)
    marks = [index for index, line in enumerate(lines) if line.startswith(CHECKSUM_PREFIX)]
    if len(marks) != 1:
        return False
    value = lines[marks[0]][len(CHECKSUM_PREFIX) :].split(" ", 1)[0].strip()
    rest = "".join(lines[: marks[0]] + lines[marks[0] + 1 :])
    return value == checksum(rest)


def from_yaml(data: dict[str, Any]) -> Catalog | None:
    """The table of a config init wrote, read back for a re-run. None when it is not that shape."""
    routes = data.get("routes")
    if not isinstance(routes, list) or not routes:
        return None
    usdc = "off"
    for route in routes:
        if isinstance(route, dict) and route.get("x402"):
            usdc = str(route.get("x402_mode") or "test")
    first = routes[0]
    if isinstance(first, dict) and isinstance(first.get("mcp"), dict):
        catalog = Catalog(kind="mcp", usdc=usdc)
        policy = first["mcp"]
        raw_default = policy.get("default")
        default_price: int | str = "free" if raw_default == "free" else int((raw_default or {}).get("price_sats", DEFAULT_SATS))
        tools = policy.get("tools") or {}
        for name, value in tools.items():
            price: int | str = "free" if value == "free" else int(value.get("price_sats", DEFAULT_SATS))
            catalog.rows.append(Row(str(name), None if price == default_price else price, "kept"))
        catalog.rows.append(Row(MCP_DEFAULT, default_price, "kept"))
        catalog.detection = {"source": "kept", "url": None, "count": len(tools), "detail": None}
        return catalog
    catalog = Catalog(kind="api", usdc=usdc)
    for glob in data.get("free_paths") or []:
        catalog.rows.append(Row(str(glob), "free", "free_default" if glob in FREE_DEFAULTS else "kept"))
    default_price_api = DEFAULT_SATS
    kept: list[Row] = []
    for route in routes:
        if not isinstance(route, dict):
            return None
        glob = str(route.get("path"))
        price = int(route.get("price_sats", DEFAULT_SATS))
        if glob == CATCH_ALL:
            default_price_api = price
            continue
        row = Row(glob, price, "kept")
        kept.append(row)
        catalog.rows.append(row)
    catalog.rows.append(Row(CATCH_ALL, default_price_api, "kept"))
    for row in kept:
        if to_glob(row.target).endswith("/**"):
            continue
        price = row.price
        row.price = None
        if effective(catalog, row) != price:
            row.price = price
    catalog.detection = {"source": "kept", "url": None, "count": len(kept), "detail": None}
    return catalog


def from_prices(raw: dict[str, Any]) -> Catalog:
    """The table a prices file holds. The reverse of `modes.prices_document`."""
    kind = raw.get("kind") if raw.get("kind") in {"api", "mcp"} else "api"
    table = Catalog(kind=str(kind), usdc=str(raw.get("usdc") or "off"))
    # PriceList treats a missing free list as the built-in free paths. An explicit list, even empty, is kept.
    if "free" in raw and raw["free"] is not None:
        free_targets = raw["free"]
    elif kind == "api":
        free_targets = FREE_DEFAULTS
    else:
        free_targets = []
    for target in free_targets:
        source = "free_default" if kind == "api" and target in FREE_DEFAULTS else "kept"
        table.rows.append(Row(str(target), "free", source))
    for target, sats in (raw.get("prices") or {}).items():
        table.rows.append(Row(str(target), int(sats), "kept"))
    default = raw.get("default_sats", DEFAULT_SATS)
    table.rows.append(Row(table.default_target, "free" if int(default) == 0 else int(default), "kept"))
    table.detection = {"source": "kept", "url": None, "count": len(raw.get("prices") or {}), "detail": None}
    return table
