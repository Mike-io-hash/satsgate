"""Write satsgate-proxy.yaml in the same format `satsgate init` uses.

The proxy package is installed on its own, so this module does not import the CLI.
The text must stay byte-identical to `satsgate.catalog.render`.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

CHECKSUM_PREFIX = "# init-checksum: "
DEFAULT_SATS = 20
CATCH_ALL = "/**"
MCP_DEFAULT = "*"
FREE_DEFAULTS = ("/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico")
API_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]+")
_PARAM = re.compile(r"^\{[^{}/]+\}$")


def to_glob(target: str) -> str:
    if target in {"/", CATCH_ALL}:
        return target
    parts = target.split("/")[1:]
    return "/" + "/".join("*" if _PARAM.match(part) else part for part in parts)


def normalize_route_path(path: str, *, kind: str = "api") -> str:
    """Canonical stored path: OpenAPI `{id}` becomes `*`. MCP tool names stay as they are."""
    text = str(path or "")
    if kind == "mcp" or not text.startswith("/"):
        return text
    return to_glob(text)


def collapse_route_entries(routes: list[Any], *, kind: str = "api") -> tuple[list[Any], bool]:
    """Keep one entry per normalized path and per route name. Later entries win."""
    if not isinstance(routes, list):
        return [], False
    last_for_path: dict[str, int] = {}
    last_for_name: dict[str, int] = {}
    for index, item in enumerate(routes):
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        name = item.get("name")
        is_mcp = isinstance(item.get("mcp"), dict)
        # MCP shadowing is a real conflict, not a duplicate to collapse.
        if isinstance(path, str) and path and not is_mcp:
            last_for_path[normalize_route_path(path, kind=kind)] = index
        if isinstance(name, str) and name:
            last_for_name[name] = index
    keep_indexes: set[int] = set()
    for index, item in enumerate(routes):
        if not isinstance(item, dict):
            keep_indexes.add(index)
            continue
        path = item.get("path")
        name = item.get("name")
        is_mcp = isinstance(item.get("mcp"), dict)
        path_ok = True
        name_ok = True
        if isinstance(path, str) and path and not is_mcp:
            path_ok = last_for_path.get(normalize_route_path(path, kind=kind)) == index
        if isinstance(name, str) and name:
            name_ok = last_for_name.get(name) == index
        if path_ok and name_ok:
            keep_indexes.add(index)
    kept = [item for index, item in enumerate(routes) if index in keep_indexes]
    return kept, len(kept) != len(routes)


def _segments(glob: str) -> list[str]:
    return [] if glob in {"/", ""} else glob.split("/")[1:]


def _covers(prefix_glob: str, glob: str) -> bool:
    if prefix_glob == CATCH_ALL:
        return True
    head = _segments(prefix_glob)[:-1]
    body = _segments(glob)
    if body and body[-1] == "**":
        body = body[:-1]
    if len(body) < len(head):
        return False
    return all(want == "*" or want == got for want, got in zip(head, body))


def specificity(glob: str) -> tuple:
    if glob == CATCH_ALL:
        return ((3,), glob)
    rank = tuple(2 if part == "**" else 1 if part == "*" else 0 for part in _segments(glob))
    return (rank, glob)


def route_names(globs: list[str]) -> dict[str, str]:
    names: dict[str, str] = {CATCH_ALL: "default"}
    used = {"default"}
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


def checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def add_checksum(text: str) -> str:
    marker = f"{CHECKSUM_PREFIX}{checksum(text)} (edit freely; after an edit, init leaves this file alone)\n"
    head, sep, rest = text.partition("core:\n")
    return head + marker + sep + rest


def owned(text: str) -> bool:
    """True when the checksum line matches the rest of the file."""
    lines = text.splitlines(keepends=True)
    marks = [index for index, line in enumerate(lines) if line.startswith(CHECKSUM_PREFIX)]
    if len(marks) != 1:
        return False
    value = lines[marks[0]][len(CHECKSUM_PREFIX) :].split(" ", 1)[0].strip()
    rest = "".join(lines[: marks[0]] + lines[marks[0] + 1 :])
    return value == checksum(rest)


def start_from_text(text: str, config: str = "satsgate-proxy.yaml") -> str:
    for line in text.splitlines():
        if line.startswith("# Start: "):
            return line[len("# Start: ") :]
    return f"uvx satsgate-proxy --config {config}"


def _effective(kind: str, rows: list[tuple[str, int | str | None]], row: tuple[str, int | str | None]) -> int | str:
    target, price = row
    if price is not None:
        return price
    if kind == "mcp":
        for other_target, other_price in rows:
            if other_target == MCP_DEFAULT and other_price is not None:
                return other_price
        return DEFAULT_SATS
    glob = to_glob(target)
    best: tuple[int, int | str] | None = None
    for other_target, other_price in rows:
        other_glob = to_glob(other_target)
        if other_target == target or other_price is None or not other_glob.endswith("/**"):
            continue
        if _covers(other_glob, glob):
            depth = len(_segments(other_glob))
            if best is None or depth > best[0]:
                best = (depth, other_price)
    return best[1] if best else DEFAULT_SATS


def render_init_yaml(
    *,
    kind: str,
    usdc: str,
    rows: list[tuple[str, int | str | None]],
    free_rows: set[str] | None = None,
    api_url: str,
    upstream: str,
    public_base: str,
    start: str,
    mcp_path: str = "/mcp",
) -> str:
    """Render the init YAML, including the checksum line."""
    free_rows = free_rows or set()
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
    x402 = "" if usdc == "off" else f"    x402: true\n    x402_mode: {usdc}\n"
    if kind == "mcp":
        head += "# Every tool has the default price unless it is listed. Other MCP messages are free.\n"
        default_price: int | str = DEFAULT_SATS
        for target, price in rows:
            if target == MCP_DEFAULT:
                default_price = DEFAULT_SATS if price is None else price
        tools = ""
        for target, price in rows:
            if target == MCP_DEFAULT:
                continue
            value = _effective(kind, rows, (target, price))
            if value == "free" or target in free_rows:
                tools += f"        {json.dumps(target)}: free\n"
            else:
                tools += f"        {json.dumps(target)}:\n          price_sats: {int(value)}\n          access: per_request\n"
        default_text = (
            " free\n" if default_price == "free" else f"\n        price_sats: {int(default_price)}\n        access: per_request\n"
        )
        body += (
            "routes:\n"
            "  - name: mcp\n"
            "    methods: [POST, DELETE]\n"
            f"    path: {json.dumps(mcp_path)}\n"
            f"{x402}"
            "    mcp:\n"
            "      signal: in_band\n"
            f"      default:{default_text}"
            + ("      tools:\n" + tools if tools else "")
        )
    else:
        head += "# Free paths are checked first. Then the first route that matches sets the price.\n"
        free: list[str] = []
        priced: list[tuple[str, int]] = []
        free_prefixes = [
            to_glob(target) for target, price in rows if (price == "free" or target in free_rows) and to_glob(target).endswith("/**")
        ]
        priced_at: dict[str, int] = {}
        for target, price in rows:
            glob = to_glob(target)
            value = "free" if target in free_rows else _effective(kind, rows, (target, price))
            if value == "free":
                if price is None and any(_covers(prefix, glob) for prefix in free_prefixes if prefix != glob):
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
                f"{x402}"
            )
    return add_checksum(head + body)


def rows_from_yaml(data: dict[str, Any]) -> tuple[str, str, list[tuple[str, int | str | None]], set[str], str]:
    """Rebuild the init table rows from a parsed proxy YAML."""
    routes = data.get("routes") if isinstance(data.get("routes"), list) else []
    usdc = "off"
    for route in routes:
        if isinstance(route, dict) and route.get("x402"):
            usdc = str(route.get("x402_mode") or "test")
    first = routes[0] if routes and isinstance(routes[0], dict) else {}
    mcp_path = str(first.get("path") or "/mcp")
    if isinstance(first.get("mcp"), dict):
        policy = first["mcp"]
        raw_default = policy.get("default")
        default_price: int | str = "free" if raw_default == "free" else int((raw_default or {}).get("price_sats", DEFAULT_SATS))
        rows: list[tuple[str, int | str | None]] = []
        free_rows: set[str] = set()
        tools = policy.get("tools") if isinstance(policy.get("tools"), dict) else {}
        for name, value in tools.items():
            price: int | str = "free" if value == "free" else int(value.get("price_sats", DEFAULT_SATS) if isinstance(value, dict) else value)
            if price == "free":
                free_rows.add(str(name))
            rows.append((str(name), None if price == default_price else price))
        rows.append((MCP_DEFAULT, default_price))
        return "mcp", usdc, rows, free_rows, mcp_path
    rows = []
    free_rows = set()
    for glob in data.get("free_paths") or []:
        key = to_glob(str(glob))
        if key in free_rows:
            continue
        free_rows.add(key)
        rows.append((key, "free"))
    default_price_api: int | str = DEFAULT_SATS
    kept: list[tuple[str, int | str | None]] = []
    seen_globs: dict[str, int] = {}
    for route in routes:
        if not isinstance(route, dict):
            continue
        glob = to_glob(str(route.get("path")))
        price = int(route.get("price_sats", DEFAULT_SATS))
        if glob == CATCH_ALL:
            default_price_api = price
            continue
        if glob in seen_globs:
            kept[seen_globs[glob]] = (glob, price)
            for index, (target, _old) in enumerate(rows):
                if target == glob:
                    rows[index] = (glob, price)
                    break
            continue
        seen_globs[glob] = len(kept)
        kept.append((glob, price))
        rows.append((glob, price))
    rows.append((CATCH_ALL, default_price_api))
    # Match catalog.from_yaml: a listed price that equals the inherited price is stored as inherited.
    normalized: list[tuple[str, int | str | None]] = []
    for target, price in rows:
        if target == CATCH_ALL or to_glob(target).endswith("/**") or target in free_rows:
            normalized.append((target, price))
            continue
        inherited = _effective("api", [(t, None if t == target else p) for t, p in rows], (target, None))
        normalized.append((target, None if inherited == price else price))
    return "api", usdc, normalized, free_rows, mcp_path


def render_owned_yaml(data: dict[str, Any], *, start: str, config_name: str = "satsgate-proxy.yaml") -> str:
    """Render a patched owned YAML back into the init format."""
    kind, usdc, rows, free_rows, mcp_path = rows_from_yaml(data)
    core = data.get("core") if isinstance(data.get("core"), dict) else {}
    upstream = data.get("upstream") if isinstance(data.get("upstream"), dict) else {}
    server = data.get("server") if isinstance(data.get("server"), dict) else {}
    return render_init_yaml(
        kind=kind,
        usdc=usdc,
        rows=rows,
        free_rows=free_rows,
        api_url=str(core.get("base_url") or ""),
        upstream=str(upstream.get("base_url") or ""),
        public_base=str(server.get("public_base") or ""),
        start=start or f"uvx satsgate-proxy --config {config_name}",
        mcp_path=mcp_path,
    )
