"""The prices file, ``satsgate-prices.json``: what each route or tool costs.

``protect(app, prices=...)``, ``protect(mcp, prices=...)`` and the SDK's ``PriceList`` read
the same file with the same rules as the proxy YAML: free paths first, then the most
specific priced path, then ``default_sats`` for everything else. This module has no
dependencies, so ``satsgate-proxy`` and ``satsgate-sdk`` ship the same file byte for byte.
"""

from __future__ import annotations

import difflib
import json
import os
import re
from dataclasses import dataclass
from typing import Any

FORMAT_VERSION = 1
DEFAULT_FILE = "satsgate-prices.json"
DEFAULT_SATS = 10
MAX_SATS = 10_000_000
FREE_DEFAULTS = ("/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico")
# HEAD is charged like GET: it runs the same handler and returns the same headers.
PAID_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})
DEFAULT_ROUTE = "default"
KINDS = ("api", "mcp")
USDC_MODES = ("off", "test", "live")
_KEYS = frozenset({"version", "kind", "default_sats", "free", "prices", "usdc"})
_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]+")
_TOOL = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_MAX_ENTRIES = 5000


class PricesError(ValueError):
    """The prices file cannot be used. The message names the field and the fix."""


@dataclass(frozen=True)
class Price:
    """What one request or tool call costs. ``resource`` is what the buyer's token is bound to.

    ``explicit`` is True for an entry listed in ``prices`` and False for ``default_sats``.
    """

    sats: int
    name: str
    explicit: bool

    @property
    def resource(self) -> str:
        return f"route:{self.name}"


def compile_glob(pattern: str) -> re.Pattern[str]:
    """``*`` is one segment. A trailing ``/**`` matches the prefix and anything under it."""
    if not isinstance(pattern, str) or not pattern.startswith("/"):
        raise PricesError(f"path must start with /: {pattern!r}")
    if pattern == "/":
        return re.compile("^/$")
    if pattern == "/**":
        return re.compile("^/.*$")
    parts = pattern.split("/")
    if any(part == "" for part in parts[1:]):
        raise PricesError(f"empty path segment in {pattern!r}")
    body = ["^"]
    for index, part in enumerate(parts[1:], start=1):
        if part == "**":
            if index != len(parts) - 1:
                raise PricesError(f"** is only allowed as the last segment: {pattern!r}")
            body.append("(?:/.*)?")
        elif part == "*":
            body.append("/[^/]+")
        elif "*" in part or "?" in part:
            raise PricesError(f"only a whole-segment * and a trailing /** are supported: {pattern!r}")
        else:
            body.append("/" + re.escape(part))
    body.append("$")
    return re.compile("".join(body))


def _segments(glob: str) -> list[str]:
    return [part for part in glob.split("/") if part]


def _specificity(glob: str) -> tuple:
    return (tuple(2 if part == "**" else 1 if part == "*" else 0 for part in _segments(glob)), glob)


def route_name(glob: str, used: set[str]) -> str:
    """The name ``satsgate init`` gives the same glob in the proxy YAML, so tokens bind the same way."""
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
    return name


def _sats(value: object, where: str, *, allow_zero: bool = False) -> int:
    low = 0 if allow_zero else 1
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= MAX_SATS:
        raise PricesError(f"{where} must be a whole number of sats from {low} to {MAX_SATS}, or put the entry under free")
    return value


class PriceList:
    """A checked prices file. ``lookup`` answers what a request costs, or ``None`` when it is free."""

    def __init__(
        self,
        *,
        kind: str,
        default_sats: int,
        free: tuple[str, ...],
        prices: tuple[tuple[str, int], ...],
        usdc: str,
    ) -> None:
        self.kind = kind
        self.default_sats = default_sats
        self.free = free
        self.usdc = usdc
        self.prices = tuple(sorted(prices, key=lambda item: _specificity(item[0]))) if kind == "api" else prices
        used = {DEFAULT_ROUTE}
        if kind == "api":
            self._free = tuple(compile_glob(glob) for glob in free)
            self._routes = tuple(
                (compile_glob(glob), Price(sats, route_name(glob, used), True)) for glob, sats in self.prices
            )
            self._tools: dict[str, Price] = {}
        else:
            self._free = ()
            self._routes = ()
            self._tools = {tool: Price(sats, tool, True) for tool, sats in self.prices}

    @classmethod
    def load(cls, path: str | os.PathLike[str] = DEFAULT_FILE, *, sync: bool = True) -> PriceList:
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except FileNotFoundError:
            raise PricesError(
                f"{os.fspath(path)} was not found in the folder where the app starts. "
                f"Check the file name, or pass the right path to prices=. The usual name is {DEFAULT_FILE}. The format is in the README."
            ) from None
        except OSError as exc:
            raise PricesError(f"{os.fspath(path)} could not be read ({exc.__class__.__name__})") from None
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise PricesError(f"{os.fspath(path)} is not valid JSON (line {getattr(exc, 'lineno', '?')})") from None
        table = cls.from_dict(data)
        table._source_path = os.fspath(path)
        table._sync = None
        if sync:
            try:
                from .config_sync import attach_price_list

                attach_price_list(table, path)
            except Exception:
                table._sync = None
        return table

    def close(self) -> None:
        """Stop live config sync. Safe to call more than once."""
        sync = getattr(self, "_sync", None)
        if sync is not None:
            sync.close()
            self._sync = None

    def replace_from(self, other: "PriceList") -> None:
        """Atomically swap this table with another checked price list."""
        rebuilt = PriceList(
            kind=other.kind,
            default_sats=other.default_sats,
            free=other.free,
            prices=other.prices,
            usdc=other.usdc,
        )
        self.kind = rebuilt.kind
        self.default_sats = rebuilt.default_sats
        self.free = rebuilt.free
        self.usdc = rebuilt.usdc
        self.prices = rebuilt.prices
        self._free = rebuilt._free
        self._routes = rebuilt._routes
        self._tools = rebuilt._tools

    @classmethod
    def from_dict(cls, data: Any) -> PriceList:
        if not isinstance(data, dict):
            raise PricesError("the prices file must be a JSON object")
        unknown = sorted(str(key) for key in data if key not in _KEYS)
        if unknown:
            close = difflib.get_close_matches(unknown[0], sorted(_KEYS), n=1)
            hint = f" Did you mean {close[0]!r}?" if close else ""
            raise PricesError(
                f"unknown field {unknown[0]!r} in the prices file.{hint} Allowed fields: {', '.join(sorted(_KEYS))}"
            )
        if data.get("version", FORMAT_VERSION) != FORMAT_VERSION:
            raise PricesError(f"version must be {FORMAT_VERSION}. Update satsgate to read a newer prices file")
        kind = data.get("kind", "api")
        if kind not in KINDS:
            raise PricesError('kind must be "api" or "mcp"')
        usdc = data.get("usdc", "off")
        if usdc not in USDC_MODES:
            raise PricesError('usdc must be "off", "test" or "live"')
        default = _sats(data.get("default_sats", DEFAULT_SATS), "default_sats", allow_zero=True)
        raw_free = data.get("free", list(FREE_DEFAULTS) if kind == "api" else [])
        if not isinstance(raw_free, list) or not all(isinstance(item, str) for item in raw_free):
            raise PricesError("free must be a list of paths (api) or tool names (mcp)")
        raw_prices = data.get("prices", {})
        if not isinstance(raw_prices, dict):
            raise PricesError('prices must be an object, for example {"/weather": 15}')
        if len(raw_free) + len(raw_prices) > _MAX_ENTRIES:
            raise PricesError(f"the prices file has more than {_MAX_ENTRIES} entries. Use a prefix like /reports/** instead")
        prices: list[tuple[str, int]] = []
        for target, value in raw_prices.items():
            if kind == "api":
                if target in {"/**", "*"}:
                    raise PricesError(f"{target!r} is the rest of the API. Set default_sats instead")
                compile_glob(target)
            elif not _TOOL.fullmatch(target) or target == "*":
                raise PricesError(f"{target!r} is not a tool name. Set default_sats for every other tool")
            prices.append((target, _sats(value, f"the price of {target}")))
        for target in raw_free:
            if kind == "api":
                compile_glob(target)
            elif not _TOOL.fullmatch(target):
                raise PricesError(f"{target!r} in free is not a tool name")
            if target in raw_prices:
                raise PricesError(f"{target!r} is both free and priced. Keep it in one place")
        return cls(kind=kind, default_sats=default, free=tuple(raw_free), prices=tuple(prices), usdc=usdc)

    @classmethod
    def flat(cls, sats: int, *, kind: str = "api") -> PriceList:
        """Every route (or tool) at ``sats``, except the usual free paths."""
        return cls.from_dict({"version": FORMAT_VERSION, "kind": kind, "default_sats": _sats(sats, "sats")})

    def lookup(self, method: str, path: str) -> Price | None:
        """The price of one HTTP request, or ``None`` when it is free. API price lists only."""
        if self.kind != "api":
            raise PricesError("this is an MCP price list. Use lookup_tool(name)")
        if method.upper() not in PAID_METHODS:
            return None
        if self.is_free(path):
            return None
        for pattern, price in self._routes:
            if pattern.match(path):
                return price
        if self.default_sats > 0:
            return Price(self.default_sats, DEFAULT_ROUTE, False)
        return None

    def listed(self) -> tuple[Price, ...]:
        """The entries listed under ``prices``, most specific first for an API."""
        if self.kind == "api":
            return tuple(price for _pattern, price in self._routes)
        return tuple(self._tools.values())

    def is_free(self, path: str) -> bool:
        """True when ``path`` is listed under ``free``. API price lists only."""
        return self.kind == "api" and any(pattern.match(path) for pattern in self._free)

    def lookup_tool(self, tool: str) -> Price | None:
        """The price of one MCP tool call, or ``None`` when it is free. MCP price lists only."""
        if self.kind != "mcp":
            raise PricesError("this is an API price list. Use lookup(method, path)")
        if tool in self.free:
            return None
        explicit = self._tools.get(tool)
        if explicit is not None:
            return explicit
        if self.default_sats > 0 and _TOOL.fullmatch(tool):
            return Price(self.default_sats, tool, False)
        return None

    def ready_clause(self, source: str | None = None) -> str:
        """The prices part of the protect startup line. ``source`` is the file path, if one was passed."""
        unit = "tool" if self.kind == "mcp" else "route"
        units = unit + "s"
        free_unit = "tool" if self.kind == "mcp" else "path"
        n_free = len(self.free)
        free = f"{n_free} free {free_unit if n_free == 1 else free_unit + 's'}"
        if self.default_sats:
            others = f"every other {unit} {self.default_sats} sats" if self.prices else f"every {unit} {self.default_sats} sats"
        else:
            others = f"every other {unit} free" if self.prices else f"every {unit} free"
        n = len(self.prices)
        if n == 0:
            return f"{others}, {free}"
        own = "its own price" if n == 1 else "their own price"
        where = f" in {source}" if source else ""
        word = unit if n == 1 else units
        return f"{n} {word} with {own}{where}, {others}, {free}"

    def summary(self) -> str:
        rest = f"the rest {self.default_sats} sats" if self.default_sats else "the rest free"
        listed = ("tool" if self.kind == "mcp" else "route") + ("" if len(self.prices) == 1 else "s")
        return f"{len(self.prices)} {listed} listed, {rest}, {len(self.free)} free, USDC {self.usdc}"
