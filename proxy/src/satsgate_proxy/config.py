"""YAML config. Secrets are read from the environment and are not logged."""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from satsgate_proxy.client_ip import PLATFORMS, client_ip_source
from satsgate_proxy.match import MatchError, compile_glob, compile_regex

log = logging.getLogger("satsgate_proxy")


def key_fingerprint(api_key: str) -> str:
    """Short SHA-256 id for logs. Not a prefix of the key and not reversible from the log line."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ROUTE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_TOOL_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_RESOURCE_MAX = 200
_HEADER_NAME = re.compile(r"^[!#$%&'*+\-.0-9A-Z^_`a-z|~]+$")
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
_FORBIDDEN_PROXIES = frozenset({"*", "0.0.0.0/0", "::/0"})
_TOP_LEVEL = frozenset(
    {
        "core",
        "upstream",
        "origin",
        "pricing",
        "server",
        "limits",
        "free_paths",
        "routes",
        "mode",
        "receipt",
        "powered_by",
    }
)
_RECEIPT_KEYS = frozenset({"site", "gate_base", "store", "previous_secrets_env"})
_CORE_KEYS = frozenset({"base_url", "api_key_env", "timeout_seconds"})
_UPSTREAM_KEYS = frozenset({"base_url", "timeout_seconds", "inject_headers"})
_ORIGIN_KEYS = frozenset({"secret_env", "max_skew_seconds"})
_PRICING_KEYS = frozenset({"sats_per_credit"})
_SERVER_KEYS = frozenset(
    {"host", "port", "listen", "trusted_proxies", "pending_retry_after_seconds", "public_base", "platform"}
)
_LIMIT_KEYS = frozenset({"max_request_bytes", "max_response_bytes"})
_ROUTE_KEYS = frozenset(
    {
        "name",
        "methods",
        "path",
        "path_regex",
        "price_sats",
        "access",
        "scope",
        "description",
        "x402",
        "x402_mode",
        "mcp",
    }
)
_MCP_KEYS = frozenset({"signal", "default", "tools"})
_TOOL_PRICE_KEYS = frozenset({"price_sats", "access", "description"})
_INJECT_KEYS = frozenset({"name", "value_env"})
_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)

MAX_PAYWALL_USES = 100_000
MAX_ACCESS_SECONDS = 604_800
MAX_PRICE_SATS = 10_000_000
MAX_REQUEST_BYTES = 32 * 1024 * 1024
MAX_RESPONSE_BYTES = 64 * 1024 * 1024
DEFAULT_REQUEST_BYTES = 1024 * 1024
DEFAULT_RESPONSE_BYTES = 10 * 1024 * 1024
MEMO_MAX = 250


class ConfigError(ValueError):
    pass


class MissingEnvError(ConfigError):
    """An environment variable the config names is not set. ``name`` is the variable."""

    def __init__(self, name: str) -> None:
        super().__init__(f"environment variable {name} is not set")
        self.name = name


@dataclass(frozen=True)
class Access:
    kind: str
    n: int | None

    def policy(self) -> tuple[int | None, int | None]:
        if self.kind == "per_request":
            return 1, None
        if self.kind == "uses":
            return self.n, None
        return None, self.n

    def label(self) -> str:
        if self.kind == "per_request":
            return "per_request"
        if self.kind == "uses":
            return f"uses:{self.n}"
        return f"pass:{self.n}"


@dataclass(frozen=True)
class Route:
    name: str
    methods: frozenset[str]
    pattern: re.Pattern[str]
    price_sats: int
    access: Access
    scope: str
    resource: str
    description: str | None
    x402: bool = False
    x402_mode: str = ""
    mcp: McpPolicy | None = None

    def __repr__(self) -> str:
        return f"Route({self.name} {self.access.label()} {self.price_sats}sats {self.scope})"


@dataclass(frozen=True)
class ToolPrice:
    """A free tool, or a price the buyer must pay before that tool runs."""

    free: bool
    price_sats: int
    access: Access | None
    description: str | None


@dataclass(frozen=True)
class McpPolicy:
    """Per-tool prices for one MCP route. The route ``price_sats`` field is not used."""

    signal: str
    default: ToolPrice
    tools: tuple[tuple[str, ToolPrice], ...]
    paid: tuple[tuple[str, Route], ...]
    literal_path: str

    def tool(self, name: str) -> ToolPrice | None:
        for key, entry in self.tools:
            if key == name:
                return entry
        return None

    def paid_route(self, name: str) -> Route | None:
        for key, route in self.paid:
            if key == name:
                return route
        return None


@dataclass(frozen=True)
class Settings:
    core_base_url: str
    api_key: str = field(repr=False)
    core_timeout: float
    upstream_base_url: str
    upstream_timeout: float
    inject_headers: tuple[tuple[str, str], ...] = field(repr=False)
    origin_secret: str = field(repr=False)
    max_skew_seconds: int
    host: str
    port: int
    trusted_proxies: str
    pending_retry_after: int
    max_request_bytes: int
    max_response_bytes: int
    free_patterns: tuple[re.Pattern[str], ...]
    routes: tuple[Route, ...]
    warnings: tuple[str, ...]
    public_base: str = ""
    mode: str = "paywall"
    receipt_site: str = ""
    receipt_gate_base: str = "https://gate.satsgate.org"
    receipt_store: str = ""
    previous_secrets: tuple[str, ...] = ()
    # Where the restricted key came from, so a log line can name the real source.
    api_key_env: str = "SATSGATE_API_KEY"
    key_from_dotenv: bool = False
    # Names (never values) taken from ./.env because the environment did not have them.
    dotenv_names: tuple[str, ...] = ()
    # server.platform and where the buyer address comes from ("fly", "trusted_proxies" or "peer").
    platform: str = "auto"
    client_ip_source: str = "peer"
    # Ask the API for a Powered by Satsgate link on 402 responses. Off leaves them unchanged.
    powered_by: bool = True

    def __repr__(self) -> str:
        return (
            f"Settings(core={self.core_base_url}, upstream={self.upstream_base_url}, "
            f"routes={len(self.routes)})"
        )


def _mapping(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f"{label} must be a mapping")
    return value


def _reject_unknown(data: dict, allowed: frozenset[str], label: str) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ConfigError(f"unknown {label} key: {unknown[0]}")


def _require(data: dict, key: str, label: str) -> object:
    if key not in data or data[key] is None:
        raise ConfigError(f"{label} is required")
    return data[key]


def _as_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{label} must be a string")
    return value.strip()


def _as_int(value: object, label: str, *, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{label} must be an integer")
    if value < lo or value > hi:
        raise ConfigError(f"{label} must be from {lo} to {hi}")
    return value


def _as_float(value: object, label: str, *, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{label} must be a number")
    number = float(value)
    if number < lo or number > hi:
        raise ConfigError(f"{label} must be from {lo} to {hi}")
    return number


def _env_name(value: object, label: str) -> str:
    name = _as_str(value, label)
    if not _ENV_NAME.fullmatch(name):
        raise ConfigError(f"{label} is not an environment variable name")
    return name


def _env_value(name: str, environ: Mapping[str, str] | None = None) -> str:
    raw = (os.environ if environ is None else environ).get(name)
    if raw is None or not raw.strip():
        raise MissingEnvError(name)
    return raw.strip()


def _http_base(value: object, label: str) -> str:
    text = _as_str(value, label)
    parts = urlsplit(text)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ConfigError(f"{label} must be an http(s) URL")
    if parts.username or parts.password:
        raise ConfigError(f"{label} must not include userinfo")
    if parts.query or parts.fragment:
        raise ConfigError(f"{label} must not include a query or fragment")
    if parts.path not in {"", "/"}:
        raise ConfigError(f"{label} must not include a path")
    return f"{parts.scheme}://{parts.netloc}"


def _parse_access(value: object) -> Access:
    text = _as_str(value, "access")
    if text == "per_request":
        return Access("per_request", None)
    kind, sep, raw = text.partition(":")
    if sep != ":" or kind not in {"uses", "pass"}:
        raise ConfigError("access must be per_request, uses:N, or pass:<seconds>")
    try:
        n = int(raw)
    except ValueError as exc:
        raise ConfigError("access must be per_request, uses:N, or pass:<seconds>") from exc
    if kind == "uses":
        if n < 1 or n > MAX_PAYWALL_USES:
            raise ConfigError(f"uses must be from 1 to {MAX_PAYWALL_USES}")
        return Access("uses", n)
    if n < 1 or n > MAX_ACCESS_SECONDS:
        raise ConfigError(f"pass seconds must be from 1 to {MAX_ACCESS_SECONDS}")
    return Access("pass", n)


def _parse_listen(value: str) -> tuple[str, int]:
    if value.startswith("["):
        end = value.find("]")
        if end == -1 or not value[end:].startswith("]:"):
            raise ConfigError("listen must be host:port")
        host = value[1:end]
        port_text = value[end + 2 :]
    else:
        if value.count(":") != 1:
            raise ConfigError("listen must be host:port")
        host, port_text = value.rsplit(":", 1)
    if not host:
        raise ConfigError("listen host is empty")
    try:
        port = int(port_text)
    except ValueError as exc:
        raise ConfigError("listen port must be an integer") from exc
    if port < 1 or port > 65535:
        raise ConfigError("listen port must be from 1 to 65535")
    return host, port


def _trusted_proxies(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",") if part.strip()]
    elif isinstance(value, list):
        items = []
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ConfigError("trusted_proxies entries must be strings")
            items.append(item.strip())
    else:
        raise ConfigError("trusted_proxies must be a list or a string")
    if any(item in _FORBIDDEN_PROXIES for item in items):
        raise ConfigError("trusted_proxies must list specific addresses, not the whole internet")
    return ",".join(items)


def _api_key(env_name: str, environ: Mapping[str, str] | None = None) -> str:
    key = _env_value(env_name, environ)
    if not (key.startswith("sgr_") or key.startswith("sgp_")) or len(key) < 12:
        raise ConfigError("core api key must be a project sgp_ key or a restricted sgr_ key")
    return key


def _origin_secret(env_name: str, environ: Mapping[str, str] | None = None) -> tuple[str, str | None]:
    secret = _env_value(env_name, environ)
    if len(secret) < 16:
        raise ConfigError("origin secret must be at least 16 characters")
    warning = None
    if len(secret) < 32:
        warning = "origin secret is shorter than 32 characters; use a long random value"
    return secret, warning


def _inject_headers(value: object, environ: Mapping[str, str] | None = None) -> tuple[tuple[str, str], ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ConfigError("inject_headers must be a list")
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in value:
        data = _mapping(item, "inject_headers entry")
        _reject_unknown(data, _INJECT_KEYS, "inject_headers")
        name = _as_str(_require(data, "name", "inject header name"), "inject header name")
        if not _HEADER_NAME.fullmatch(name):
            raise ConfigError("inject header name is not a valid header name")
        lower = name.lower()
        if lower.startswith("x-satsgate-") or lower in _HOP:
            raise ConfigError(f"inject header {name} is reserved")
        if lower in seen:
            raise ConfigError(f"inject header {name} is listed twice")
        seen.add(lower)
        env_name = _env_name(_require(data, "value_env", "inject value_env"), "inject value_env")
        out.append((name, _env_value(env_name, environ)))
    return tuple(out)


def _description(value: object) -> str | None:
    if value is None:
        return None
    text = _as_str(value, "description")
    cleaned = " ".join(text.split())
    if not cleaned:
        return None
    return cleaned[:MEMO_MAX]


def tool_resource(route_name: str, tool: str) -> str:
    return f"route:{route_name}:{tool}"


def _check_tool_resource(route_name: str, tool: str) -> None:
    if len(tool_resource(route_name, tool)) > _RESOURCE_MAX:
        raise ConfigError(f"route {route_name} resource too long")


def _parse_x402(data: dict, name: str) -> tuple[bool, str]:
    if "x402" in data and data["x402"] is not None and not isinstance(data["x402"], bool):
        raise ConfigError(f"route {name} x402 must be true or false")
    x402_on = bool(data.get("x402", False))
    raw_mode = data.get("x402_mode")
    if raw_mode is not None and not x402_on:
        raise ConfigError(f"route {name} x402_mode requires x402: true")
    if x402_on:
        if raw_mode is None:
            mode = "test"
        elif raw_mode in {"test", "live"}:
            mode = str(raw_mode)
        else:
            raise ConfigError(f"route {name} x402_mode must be test or live")
    else:
        mode = ""
    return x402_on, mode


def _parse_tool_price(value: object, label: str) -> ToolPrice:
    if value == "free":
        return ToolPrice(free=True, price_sats=0, access=None, description=None)
    if not isinstance(value, dict):
        raise ConfigError(f"{label} must be free or a price mapping")
    unknown = sorted(set(value) - _TOOL_PRICE_KEYS)
    if unknown:
        raise ConfigError(f"{label}: unknown key {unknown[0]}")
    price = _as_int(
        _require(value, "price_sats", f"{label} price_sats"),
        f"{label} price_sats",
        lo=1,
        hi=MAX_PRICE_SATS,
    )
    access_value = _require(value, "access", f"{label} access")
    try:
        access = _parse_access(access_value)
    except ConfigError as exc:
        raise ConfigError(f"{label}: {exc}") from exc
    try:
        description = _description(value["description"]) if "description" in value else None
    except ConfigError as exc:
        raise ConfigError(f"{label}: {exc}") from exc
    return ToolPrice(free=False, price_sats=price, access=access, description=description)


def _parse_tool_table(value: object, route_name: str) -> tuple[tuple[str, ToolPrice], ...]:
    if not isinstance(value, dict):
        raise ConfigError(f"route {route_name} mcp tools must be a mapping")
    items: list[tuple[str, ToolPrice]] = []
    for key, raw in value.items():
        if not isinstance(key, str):
            raise ConfigError(f"route {route_name} mcp tool name must be a string")
        if not _TOOL_NAME.fullmatch(key):
            raise ConfigError(f"route {route_name} mcp tool name is invalid: {key}")
        _check_tool_resource(route_name, key)
        items.append((key, _parse_tool_price(raw, f"route {route_name} tool {key}")))
    return tuple(items)


def _paid_tool_route(
    *,
    name: str,
    methods: frozenset[str],
    pattern: re.Pattern[str],
    x402: bool,
    x402_mode: str,
    route_description: str | None,
    tool: str,
    entry: ToolPrice,
) -> Route:
    if entry.free or entry.access is None:
        raise ConfigError(f"route {name} tool {tool} has no price")
    description = entry.description if entry.description is not None else route_description
    return Route(
        name=name,
        methods=methods,
        pattern=pattern,
        price_sats=entry.price_sats,
        access=entry.access,
        scope="route",
        resource=tool_resource(name, tool),
        description=description,
        x402=x402,
        x402_mode=x402_mode,
    )


def derived_route(parent: Route, tool: str) -> Route:
    """Paid route for one tool. A listed tool is reused. A paid default is built on each call."""

    policy = parent.mcp
    if policy is None:
        raise ConfigError(f"route {parent.name} is not an mcp route")
    listed = policy.paid_route(tool)
    if listed is not None:
        return listed
    if policy.default.free:
        raise ConfigError(f"route {parent.name} tool {tool} is free")
    _check_tool_resource(parent.name, tool)
    return _paid_tool_route(
        name=parent.name,
        methods=parent.methods,
        pattern=parent.pattern,
        x402=parent.x402,
        x402_mode=parent.x402_mode,
        route_description=parent.description,
        tool=tool,
        entry=policy.default,
    )


def _mcp_policy(
    raw: object,
    *,
    name: str,
    methods: frozenset[str],
    pattern: re.Pattern[str],
    x402: bool,
    x402_mode: str,
    route_description: str | None,
    literal_path: str,
) -> McpPolicy:
    data = _mapping(raw, f"route {name} mcp")
    unknown = sorted(set(data) - _MCP_KEYS)
    if unknown:
        raise ConfigError(f"route {name} mcp: unknown key {unknown[0]}")
    if "default" not in data or data["default"] is None:
        raise ConfigError(f"route {name} mcp default is required")
    if "signal" not in data:
        signal = "in_band"
    elif isinstance(data["signal"], str) and data["signal"] in {"in_band", "http_402"}:
        signal = data["signal"]
    else:
        raise ConfigError(f"route {name} mcp signal must be in_band or http_402")
    default = _parse_tool_price(data["default"], f"route {name} mcp default")
    if "tools" in data and data["tools"] is not None:
        tools = _parse_tool_table(data["tools"], name)
    elif "tools" in data:
        raise ConfigError(f"route {name} mcp tools must be a mapping")
    else:
        tools = ()
    paid: list[tuple[str, Route]] = []
    for tool, entry in tools:
        if entry.free:
            continue
        paid.append(
            (
                tool,
                _paid_tool_route(
                    name=name,
                    methods=methods,
                    pattern=pattern,
                    x402=x402,
                    x402_mode=x402_mode,
                    route_description=route_description,
                    tool=tool,
                    entry=entry,
                ),
            )
        )
    return McpPolicy(signal=signal, default=default, tools=tools, paid=tuple(paid), literal_path=literal_path)


def _mcp_route(data: dict, name: str, methods: set[str], x402: bool, x402_mode: str) -> Route:
    if "POST" not in methods or any(method not in {"POST", "DELETE"} for method in methods):
        raise ConfigError(f"route {name} mcp methods must be POST and DELETE")
    has_path = "path" in data and data["path"] is not None
    has_regex = "path_regex" in data and data["path_regex"] is not None
    if has_regex:
        raise ConfigError(f"route {name} cannot use path_regex on an mcp route")
    if not has_path:
        raise ConfigError(f"route {name} mcp route needs path")
    path_text = _as_str(data["path"], f"route {name} path")
    if "*" in path_text:
        raise ConfigError(f"route {name} mcp path cannot contain *")
    if "price_sats" in data and data["price_sats"] is not None:
        raise ConfigError(f"route {name} cannot set price_sats on an mcp route")
    if "access" in data and data["access"] is not None:
        raise ConfigError(f"route {name} cannot set access on an mcp route")
    if "scope" in data and data["scope"] is not None:
        scope = _as_str(data["scope"], f"route {name} scope")
        if scope != "route":
            raise ConfigError(f"route {name} scope must be route")
    try:
        pattern = compile_glob(path_text)
    except MatchError as exc:
        raise ConfigError(f"route {name}: {exc}") from exc
    try:
        description = _description(data.get("description"))
    except ConfigError as exc:
        raise ConfigError(f"route {name}: {exc}") from exc
    policy = _mcp_policy(
        data["mcp"],
        name=name,
        methods=frozenset(methods),
        pattern=pattern,
        x402=x402,
        x402_mode=x402_mode,
        route_description=description,
        literal_path=path_text,
    )
    return Route(
        name=name,
        methods=frozenset(methods),
        pattern=pattern,
        price_sats=0,
        access=Access("per_request", None),
        scope="route",
        resource=f"route:{name}",
        description=description,
        x402=x402,
        x402_mode=x402_mode,
        mcp=policy,
    )


def _reject_mcp_shadows(routes: tuple[Route, ...], free_patterns: tuple[re.Pattern[str], ...]) -> None:
    for index, route in enumerate(routes):
        if route.mcp is None:
            continue
        path = route.mcp.literal_path
        for pattern in free_patterns:
            if pattern.fullmatch(path):
                raise ConfigError(f"route {route.name} is shadowed by a free path")
        for earlier in routes[:index]:
            if earlier.pattern.fullmatch(path):
                raise ConfigError(f"route {route.name} is shadowed by route {earlier.name}")


def _file_digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _repair_empty_public_base(
    data: dict[str, object], raw_text: str, config_path: Path
) -> dict[str, object] | None:
    """Heal an owned YAML that enabled x402 with an empty public_base so the proxy can start."""
    if config_path.is_symlink():
        return None
    from satsgate_proxy.yaml_render import owned, render_owned_yaml, start_from_text

    if not owned(raw_text):
        return None
    server = data.get("server") if isinstance(data.get("server"), dict) else {}
    public_base = str(server.get("public_base") or "").strip() if isinstance(server, dict) else ""
    routes = data.get("routes") if isinstance(data.get("routes"), list) else []
    x402_on = any(isinstance(route, dict) and route.get("x402") for route in routes)
    if public_base or not x402_on:
        return None
    mode = "test" if any(
        isinstance(route, dict) and route.get("x402") and str(route.get("x402_mode") or "") == "test"
        for route in routes
    ) else "live"
    updated = json_copy(data)
    new_server = dict(updated.get("server") or {}) if isinstance(updated.get("server"), dict) else {}
    new_server.pop("public_base", None)
    updated["server"] = new_server
    new_routes = []
    for route in updated.get("routes") or []:
        if not isinstance(route, dict):
            new_routes.append(route)
            continue
        copy = dict(route)
        copy.pop("x402", None)
        copy.pop("x402_mode", None)
        new_routes.append(copy)
    updated["routes"] = new_routes
    try:
        text = render_owned_yaml(
            updated,
            start=start_from_text(raw_text, config_path.name),
            config_name=config_path.name,
        )
        tmp = config_path.with_name(config_path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(config_path)
    except OSError:
        log.warning("could not rewrite %s while pausing USDC without a public URL", config_path)
        return None
    _record_healed_pending(config_path, raw_text, mode)
    log.warning(
        "Recovered satsgate-proxy.yaml: USDC was enabled without a public URL, so x402 is paused until a public HTTPS URL is set."
    )
    return updated


def json_copy(data: dict[str, object]) -> dict[str, object]:
    import json

    return json.loads(json.dumps(data))


def _record_healed_pending(config_path: Path, raw_text: str, mode: str) -> None:
    state_path = config_path.parent / ".satsgate" / "sync-state.json"
    if not state_path.is_file() or state_path.is_symlink():
        return
    import json

    try:
        loaded = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        loaded = {}
    state = loaded if isinstance(loaded, dict) else {}
    previous = state.get("digest")
    pre_digest = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    state["sync_warning"] = "usdc_needs_public_url"
    state["pending_usdc_mode"] = mode
    if previous == pre_digest:
        after = _file_digest(config_path)
        if after:
            state["digest"] = after
    tmp = state_path.with_name("sync-state.json.tmp")
    try:
        tmp.write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(state_path)
    except OSError:
        return


def _repair_duplicate_routes(data: dict[str, object]) -> dict[str, object] | None:
    routes = data.get("routes")
    if not isinstance(routes, list):
        return None
    collapsed = _collapse_loaded_routes(routes)
    if collapsed == routes:
        return None
    updated = dict(data)
    updated["routes"] = collapsed
    return updated


def _collapse_loaded_routes(value: object) -> object:
    """Drop duplicate paths or names so an already-affected YAML can start."""
    if not isinstance(value, list):
        return value
    from satsgate_proxy.yaml_render import collapse_route_entries, normalize_route_path

    kind = "mcp" if any(isinstance(item, dict) and isinstance(item.get("mcp"), dict) for item in value) else "api"
    collapsed, changed = collapse_route_entries(value, kind=kind)
    if changed:
        log.warning("collapsed duplicate routes in the proxy config so it can start")
    normalized: list[object] = []
    for item in collapsed:
        if isinstance(item, dict) and isinstance(item.get("path"), str) and kind != "mcp":
            copy = dict(item)
            copy["path"] = normalize_route_path(str(item["path"]), kind=kind)
            normalized.append(copy)
        else:
            normalized.append(item)
    return normalized


def _routes(value: object) -> tuple[Route, ...]:
    value = _collapse_loaded_routes(value)
    if not isinstance(value, list) or not value:
        raise ConfigError("routes must be a non-empty list")
    routes: list[Route] = []
    names: set[str] = set()
    site: tuple[int, Access] | None = None
    for item in value:
        data = _mapping(item, "route")
        _reject_unknown(data, _ROUTE_KEYS, "route")
        name = _as_str(_require(data, "name", "route name"), "route name")
        if not _ROUTE_NAME.fullmatch(name):
            raise ConfigError(f"route name is invalid: {name}")
        if name in names:
            raise ConfigError(f"duplicate route name: {name}")
        names.add(name)
        methods_raw = _require(data, "methods", f"route {name} methods")
        if not isinstance(methods_raw, list) or not methods_raw:
            raise ConfigError(f"route {name} methods must be a non-empty list")
        methods: set[str] = set()
        for method in methods_raw:
            if not isinstance(method, str):
                raise ConfigError(f"route {name} method must be a string")
            upper = method.strip().upper()
            if upper not in _METHODS:
                raise ConfigError(f"route {name} method is not supported: {upper}")
            methods.add(upper)
        x402_on, mode = _parse_x402(data, name)
        if "mcp" in data:
            if data["mcp"] is None:
                raise ConfigError(f"route {name} mcp must be a mapping")
            routes.append(_mcp_route(data, name, methods, x402_on, mode))
            continue
        has_path = "path" in data and data["path"] is not None
        has_regex = "path_regex" in data and data["path_regex"] is not None
        if has_path == has_regex:
            raise ConfigError(f"route {name} needs exactly one of path or path_regex")
        try:
            if has_path:
                pattern = compile_glob(_as_str(data["path"], f"route {name} path"))
            else:
                pattern = compile_regex(_as_str(data["path_regex"], f"route {name} path_regex"))
        except MatchError as exc:
            raise ConfigError(str(exc)) from exc
        price = _as_int(_require(data, "price_sats", f"route {name} price_sats"), f"route {name} price_sats", lo=1, hi=MAX_PRICE_SATS)
        access = _parse_access(_require(data, "access", f"route {name} access"))
        scope = _as_str(_require(data, "scope", f"route {name} scope"), f"route {name} scope")
        if scope not in {"route", "site"}:
            raise ConfigError(f"route {name} scope must be route or site")
        if scope == "site":
            if site is None:
                site = (price, access)
            elif site != (price, access):
                raise ConfigError("site-scoped routes must share price_sats and access")
        resource = "site" if scope == "site" else f"route:{name}"
        routes.append(
            Route(
                name=name,
                methods=frozenset(methods),
                pattern=pattern,
                price_sats=price,
                access=access,
                scope=scope,
                resource=resource,
                description=_description(data.get("description")),
                x402=x402_on,
                x402_mode=mode,
            )
        )
    return tuple(routes)


def _free_patterns(value: object) -> tuple[re.Pattern[str], ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ConfigError("free_paths must be a list")
    compiled: list[re.Pattern[str]] = []
    for item in value:
        try:
            compiled.append(compile_glob(_as_str(item, "free path")))
        except MatchError as exc:
            raise ConfigError(str(exc)) from exc
    return tuple(compiled)


def _redact(secrets: list[str]) -> None:
    logger = logging.getLogger("satsgate_proxy")
    logger.filters = [item for item in logger.filters if not isinstance(item, _Redact)]
    logger.addFilter(_Redact([item for item in secrets if len(item) >= 8]))


class _Redact(logging.Filter):
    def __init__(self, secrets: list[str]) -> None:
        super().__init__()
        self.secrets = secrets

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        redacted = message
        for secret in self.secrets:
            if secret in redacted:
                redacted = redacted.replace(secret, "[redacted]")
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


def secret_env_names(data: Mapping[str, object]) -> tuple[str, ...]:
    """Every environment variable name the config reads a secret from, in config order.

    Best effort on a config that is not valid yet: ``settings_from_mapping`` reports the problem.
    """
    names: list[str] = []

    def add(value: object) -> None:
        if isinstance(value, str) and _ENV_NAME.fullmatch(value) and value not in names:
            names.append(value)

    core = data.get("core")
    mode = str(data.get("mode") or "paywall").strip()
    if mode != "receipt":
        add(core.get("api_key_env", "SATSGATE_API_KEY") if isinstance(core, Mapping) else "SATSGATE_API_KEY")
    origin = data.get("origin")
    add(origin.get("secret_env", "SATSGATE_ORIGIN_SECRET") if isinstance(origin, Mapping) else "SATSGATE_ORIGIN_SECRET")
    receipt = data.get("receipt")
    if mode == "receipt" and isinstance(receipt, Mapping):
        add(receipt.get("previous_secrets_env"))
    upstream = data.get("upstream")
    inject = upstream.get("inject_headers") if isinstance(upstream, Mapping) else None
    if isinstance(inject, list):
        for item in inject:
            if isinstance(item, Mapping):
                add(item.get("value_env"))
    return tuple(names)


def _missing_env_message(name: str, env_path: Path, api_key_env: str) -> str:
    folder = env_path.resolve().parent
    if env_path.is_file():
        where = f"environment variable {name} is not set, and ./.env does not have it (folder {folder})."
    else:
        where = f"environment variable {name} is not set, and there is no .env file in {folder}."
    if name == api_key_env:
        return (
            f"{where} Start satsgate-proxy from the folder where satsgate init wrote .env, "
            f"run satsgate init in this folder to create the key, or set {name} in the proxy's environment."
        )
    return f"{where} Add {name} to .env in this folder, or set it in the proxy's environment."


def load_settings(path: str | Path, *, env_file: str | Path | None = None) -> Settings:
    """Settings from a YAML file. Secrets come from the process environment.

    With ``env_file`` (the command line passes ``.env``), a secret the config names and the
    environment lacks (unset or blank) is taken from that file. The environment always wins,
    and ``os.environ`` is never changed.
    """
    config_path = Path(path)
    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config {config_path}") from exc
    try:
        loaded = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError("config is not valid YAML") from exc
    data = _mapping(loaded, "config")
    repaired = _repair_duplicate_routes(data)
    if repaired is not None:
        data = repaired
        try:
            from satsgate_proxy.yaml_render import owned, render_owned_yaml, start_from_text

            if owned(raw_text):
                text = render_owned_yaml(
                    data,
                    start=start_from_text(raw_text, config_path.name),
                    config_name=config_path.name,
                )
            else:
                text = yaml.safe_dump(data, sort_keys=False)
            tmp = config_path.with_name(config_path.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(config_path)
        except OSError:
            log.warning("collapsed duplicate routes in memory; could not rewrite %s", config_path)
    healed = _repair_empty_public_base(data, raw_text, config_path)
    if healed is not None:
        data = healed
    if env_file is None:
        return settings_from_mapping(data)
    from satsgate_proxy.dotenv import read_dotenv

    env_path = Path(env_file)
    dotenv = read_dotenv(env_path)
    environ = dict(os.environ)
    used: list[str] = []
    for name in secret_env_names(data):
        if not (environ.get(name) or "").strip() and (dotenv.get(name) or "").strip():
            environ[name] = dotenv[name]
            used.append(name)
    try:
        settings = settings_from_mapping(data, environ=environ)
    except MissingEnvError as exc:
        core = data.get("core")
        key_env = core.get("api_key_env", "SATSGATE_API_KEY") if isinstance(core, Mapping) else "SATSGATE_API_KEY"
        raise ConfigError(_missing_env_message(exc.name, env_path, str(key_env))) from exc
    if not used:
        return settings
    return replace(settings, dotenv_names=tuple(used), key_from_dotenv=settings.api_key_env in used)


# Platform mode: a platform with no file to mount (Render, Railway, Cloud Run) gives the whole
# config in this variable and the listen port in PORT. PORT is read only in this mode.
PLATFORM_YAML_ENV = "SATSGATE_PROXY_YAML"


def settings_from_yaml_text(text: str, *, source: str) -> Settings:
    """Settings from YAML (or JSON, which is YAML) held in an environment variable.

    Same checks as a file. Every error names ``source`` so a platform log says where to look.
    """
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{source} is not valid YAML") from exc
    if not isinstance(loaded, Mapping):
        raise ConfigError(f"{source} must hold the content of satsgate-proxy.yaml, not a single value")
    try:
        return settings_from_mapping(loaded)
    except ConfigError as exc:
        raise ConfigError(f"{exc} (config from {source})") from exc


def apply_platform_port(settings: Settings, raw_port: str | None) -> Settings:
    """Platform mode only: listen on PORT, and on every interface when the config says loopback.

    A host that is not loopback (for example 0.0.0.0 or a private address) is kept. An empty or
    missing PORT changes nothing. A PORT that is not a port is an error.
    """
    value = (raw_port or "").strip()
    if not value:
        return settings
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
        raise ConfigError("PORT must be an integer from 1 to 65535")
    host = settings.host
    if host == "localhost" or _is_loopback(host):
        host = "0.0.0.0"  # nosec B104 - platform mode: the platform's router must reach the container
    return replace(settings, host=host, port=int(value))


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def settings_from_mapping(data: Mapping[str, object], *, environ: Mapping[str, str] | None = None) -> Settings:
    """Settings from an already parsed config, with the same checks as a YAML file.

    Secrets are read from ``environ`` (default: the process environment) by the names in the config.
    """
    if not isinstance(data, Mapping):
        raise ConfigError("config must be a mapping")
    data = dict(data)
    _reject_unknown(data, _TOP_LEVEL, "config")

    core = _mapping(_require(data, "core", "core"), "core")
    _reject_unknown(core, _CORE_KEYS, "core")
    upstream = _mapping(_require(data, "upstream", "upstream"), "upstream")
    _reject_unknown(upstream, _UPSTREAM_KEYS, "upstream")
    origin = _mapping(_require(data, "origin", "origin"), "origin")
    _reject_unknown(origin, _ORIGIN_KEYS, "origin")
    pricing = _mapping(data.get("pricing") or {}, "pricing")
    _reject_unknown(pricing, _PRICING_KEYS, "pricing")
    server = _mapping(data.get("server") or {}, "server")
    _reject_unknown(server, _SERVER_KEYS, "server")
    limits = _mapping(data.get("limits") or {}, "limits")
    _reject_unknown(limits, _LIMIT_KEYS, "limits")

    mode = str(data.get("mode") or "paywall").strip()
    if mode not in {"paywall", "receipt"}:
        raise ConfigError("mode must be paywall or receipt")
    if "powered_by" not in data:
        powered_by = True
    elif isinstance(data["powered_by"], bool):
        powered_by = data["powered_by"]
    else:
        raise ConfigError("powered_by must be true or false")
    receipt_site = ""
    receipt_gate_base = "https://gate.satsgate.org"
    receipt_store = ""
    previous_secrets: tuple[str, ...] = ()
    if mode == "receipt":
        receipt = _mapping(data.get("receipt") or {}, "receipt")
        _reject_unknown(receipt, _RECEIPT_KEYS, "receipt")
        receipt_site = _as_str(_require(receipt, "site", "receipt.site"), "receipt.site")
        if receipt.get("gate_base"):
            receipt_gate_base = _http_base(receipt["gate_base"], "receipt.gate_base")
        receipt_store = str(receipt.get("store") or "").strip()
        if receipt.get("previous_secrets_env"):
            raw_previous = _env_value(_env_name(receipt["previous_secrets_env"], "previous_secrets_env"), environ)
            previous_secrets = tuple(part for part in raw_previous.split(",") if part)
        api_key = ""
        api_key_env = "SATSGATE_API_KEY"
    else:
        api_key_env = _env_name(core.get("api_key_env", "SATSGATE_API_KEY"), "api_key_env")
        api_key = _api_key(api_key_env, environ)
    secret, secret_warning = _origin_secret(
        _env_name(origin.get("secret_env", "SATSGATE_ORIGIN_SECRET"), "secret_env"), environ
    )
    inject = _inject_headers(upstream.get("inject_headers"), environ)
    routes = _routes(_require(data, "routes", "routes"))
    if mode == "receipt" and any(route.mcp is not None for route in routes):
        named = next(route.name for route in routes if route.mcp is not None)
        raise ConfigError(f"route {named}: mcp routes need mode: paywall")
    if "sats_per_credit" in pricing:
        log.info("pricing.sats_per_credit is ignored (pricing changed)")

    if "listen" in server and ("host" in server or "port" in server):
        raise ConfigError("set listen or host and port, not both")
    if "listen" in server:
        host, port = _parse_listen(_as_str(server["listen"], "listen"))
    else:
        host = _as_str(server.get("host", "127.0.0.1"), "host")
        port = _as_int(server.get("port", 8080), "port", lo=1, hi=65535)

    raw_platform = server.get("platform", "auto")
    # YAML reads a bare `off` as false: take it as "off".
    platform = "off" if raw_platform is False else str(raw_platform).strip()
    if platform not in PLATFORMS:
        raise ConfigError("server.platform must be auto or off")
    trusted = _trusted_proxies(server.get("trusted_proxies"))
    ip_source = client_ip_source(platform, trusted, os.environ if environ is None else environ)

    public_base = ""
    if server.get("public_base"):
        public_base = _http_base(server["public_base"], "public_base")
    if any(route.x402 for route in routes) and not public_base:
        raise ConfigError("server.public_base is required when a route sets x402: true")
    free_patterns = _free_patterns(data.get("free_paths"))
    _reject_mcp_shadows(routes, free_patterns)

    warnings: list[str] = []
    if secret_warning:
        warnings.append(secret_warning)
    for warning in warnings:
        log.warning("%s", warning)

    _redact([api_key, secret, *previous_secrets, *[value for _name, value in inject]])
    return Settings(
        core_base_url=_http_base(_require(core, "base_url", "core.base_url"), "core.base_url"),
        api_key=api_key,
        core_timeout=_as_float(core.get("timeout_seconds", 20), "core.timeout_seconds", lo=0.1, hi=120),
        upstream_base_url=_http_base(_require(upstream, "base_url", "upstream.base_url"), "upstream.base_url"),
        upstream_timeout=_as_float(upstream.get("timeout_seconds", 30), "upstream.timeout_seconds", lo=0.1, hi=120),
        inject_headers=inject,
        origin_secret=secret,
        max_skew_seconds=_as_int(origin.get("max_skew_seconds", 300), "max_skew_seconds", lo=1, hi=3600),
        host=host,
        port=port,
        trusted_proxies=trusted,
        pending_retry_after=_as_int(
            server.get("pending_retry_after_seconds", 2),
            "pending_retry_after_seconds",
            lo=1,
            hi=60,
        ),
        max_request_bytes=_as_int(
            limits.get("max_request_bytes", DEFAULT_REQUEST_BYTES),
            "max_request_bytes",
            lo=1,
            hi=MAX_REQUEST_BYTES,
        ),
        max_response_bytes=_as_int(
            limits.get("max_response_bytes", DEFAULT_RESPONSE_BYTES),
            "max_response_bytes",
            lo=1,
            hi=MAX_RESPONSE_BYTES,
        ),
        free_patterns=free_patterns,
        routes=routes,
        warnings=tuple(warnings),
        public_base=public_base,
        mode=mode,
        receipt_site=receipt_site,
        receipt_gate_base=receipt_gate_base,
        receipt_store=receipt_store,
        previous_secrets=previous_secrets,
        platform=platform,
        client_ip_source=ip_source,
        api_key_env=api_key_env,
        powered_by=powered_by,
    )
