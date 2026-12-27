"""Install modes (proxy, protect, SDK), what ``init`` prints for each, and amounts shown to people.

Every text a seller reads about a mode lives here, so ``init``, ``status`` and the docs say the same thing.
"""

from __future__ import annotations

import json
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from satsgate_sdk import PriceList, PricesError

from satsgate import catalog as price_table

MODES = ("proxy", "protect", "sdk", "gate")
MODE_FILE = "mode.json"
PRICES_FILE = "satsgate-prices.json"

MODE_QUESTION = (
    "How will you charge?\n"
    "  1) A proxy in front of your API. No code changes; you run one extra process.  [Enter]\n"
    "  2) Inside your Python app (FastAPI, Starlette or an MCP server): one line, protect().\n"
    "  3) From your own code, with the Python SDK.\n"
    "  4) On the hosted gate: buyers pay at gate.satsgate.org, your app checks a receipt. Needs a public https URL. HTTP APIs only."
)
MODE_PROMPT = "Choose 1, 2, 3 or 4 [1]: "
MODE_INVALID = "{choice} is not one of the options. Type 1, 2, 3 or 4, or press Enter for 1."
GATE_MCP_PROTECT_PROMPT = (
    "The hosted gate sells HTTP routes, not MCP tools. Switch to option 2 (inside your Python app, protect())? [Y/n] "
)
GATE_MCP_PROXY_PROMPT = "Use option 1 (a proxy in front of your server) instead? [Y/n] "
GATE_API_ONLY = (
    "The hosted gate prices HTTP routes, not MCP tools: it does not read request bodies. "
    "Use --mode protect or the proxy for an MCP server."
)

KIND_DETECTED_PROMPT = "{url} answers like an MCP server. Charge per tool? [Y/n] "
KIND_DETECTED_WARNING = (
    "{url} answered like an MCP server, so init priced it per tool. "
    "To price HTTP routes instead, run satsgate init --kind api. "
    'error=kind_detected_mcp fix="satsgate init --kind api"'
)
PRICES_EXISTS_PROMPT = (
    "{name} already exists, so init will not overwrite it. "
    "Type another file name to write there instead, or press Enter to stop and keep it: "
)
PRICES_EXISTS_ERROR = (
    "{name} already exists and was not overwritten. "
    "Write the new prices to another file, or delete {name} to start over. "
    'error=file_exists fix="satsgate init --mode {mode} --prices-out {alt}"'
)


def _unit(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def about_minutes(minutes: int) -> str:
    """A time left for a person: about 15 minutes, about 2 hours, about 1 day, about 30 days."""
    minutes = max(1, int(minutes))
    if minutes < 120:
        return f"about {_unit(minutes, 'minute', 'minutes')}"
    if minutes < 24 * 60:
        return f"about {_unit(minutes // 60, 'hour', 'hours')}"
    return f"about {_unit(max(1, round(minutes / (24 * 60))), 'day', 'days')}"


def about_expiry(expires_at: int, now: float | None = None) -> str:
    """about_minutes until a Unix time (never less than one minute)."""
    now = time.time() if now is None else now
    return about_minutes(max(1, int((int(expires_at) - now) // 60)))


def format_sats(balance_msat: int) -> str:
    """An amount for a person: ``0 sats``, ``1 sat``, ``1152.248 sats (1152 sats and 248 millisats)``.

    The API keeps ``balance_msat`` (whole number) and ``balance_sats`` (3 decimals). The dot there is a
    decimal point, which some readers take for a thousands separator, so the parentheses spell the
    amount out. No thousands separator is ever added.
    """
    sign = "-" if balance_msat < 0 else ""
    whole, millis = divmod(abs(int(balance_msat)), 1000)
    whole_text = _unit(whole, "sat", "sats")
    if millis == 0:
        return f"{sign}{whole_text}"
    decimal = f"{whole}.{millis:03d}".rstrip("0")
    millis_text = _unit(millis, "millisat", "millisats")
    # A negative amount under one sat spells out just the millisats: "-0.5 sats (-500 millisats)", never "-0 sats and
    # 500 millisats". Positive amounts keep the 0.6.0 text byte for byte.
    spelled = millis_text if (whole == 0 and sign) else f"{whole_text} and {millis_text}"
    return f"{sign}{decimal} sats ({sign}{spelled})"


def balance_text(balance_msat: Any = None, balance_sats: Any = None) -> str:
    """``Prepaid balance`` value. Prefers the exact whole number; falls back to the 3-decimal string."""
    msat: int | None = None
    if isinstance(balance_msat, int) and not isinstance(balance_msat, bool):
        msat = balance_msat
    elif balance_sats is not None:
        try:
            exact = Decimal(str(balance_sats)) * 1000
        except (InvalidOperation, ValueError):
            exact = None
        if exact is not None and exact.is_finite() and exact == exact.to_integral_value():
            msat = int(exact)
    return "not available" if msat is None else format_sats(msat)


def mode_state_dir(root: Path, mode: str) -> Path:
    return root / ".satsgate" / f"mode_{mode}"


def mode_file_path(root: Path, mode: str | None = None) -> Path:
    """Where this folder records its mode. New folders use `.satsgate/mode_<mode>/mode.json`."""
    if mode in MODES:
        current = mode_state_dir(root, mode) / MODE_FILE
        if current.is_file() and not current.is_symlink():
            return current
        legacy = root / ".satsgate" / MODE_FILE
        if legacy.is_file() and not legacy.is_symlink():
            return legacy
        return current
    # `record_mode` always writes `.satsgate/mode.json` as well as `mode_<mode>/mode.json`,
    # so the legacy file is the most recently written record when it is present.
    legacy = root / ".satsgate" / MODE_FILE
    if legacy.is_file() and not legacy.is_symlink():
        return legacy
    for name in MODES:
        current = mode_state_dir(root, name) / MODE_FILE
        if current.is_file() and not current.is_symlink():
            return current
    return legacy


def record_mode(
    root: Path, mode: str, kind: str, prices_file: str | None, *, target: str | None = None, pending: bool = False
) -> None:
    directory = mode_state_dir(root, mode)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / MODE_FILE
    previous_path = path if path.is_file() and not path.is_symlink() else root / ".satsgate" / MODE_FILE
    if target is None and previous_path.is_file() and not previous_path.is_symlink():
        try:
            previous = json.loads(previous_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
        if isinstance(previous, dict) and previous.get("target") in TARGETS:
            target = previous["target"]
    payload: dict[str, Any] = {"mode": mode, "kind": kind, "prices_file": prices_file}
    if target:
        payload["target"] = target
    if pending:
        payload["pending"] = True
    previous_detection = None
    if previous_path.is_file() and not previous_path.is_symlink():
        try:
            previous_doc = json.loads(previous_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous_doc = None
        if isinstance(previous_doc, dict) and previous_doc.get("detection") in {
            "ok",
            "pending_unreachable",
            "pending_no_listing",
        }:
            previous_detection = previous_doc.get("detection")
    if previous_detection:
        payload["detection"] = previous_detection
    text = json.dumps(payload, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8")
    legacy = root / ".satsgate" / MODE_FILE
    if not legacy.is_symlink():
        legacy.write_text(text, encoding="utf-8")


def save_detection(root: Path, state: str, service_url: str | None = None) -> None:
    """Remember whether route or tool detection succeeded, for config upload."""
    if state not in {"ok", "pending_unreachable", "pending_no_listing"}:
        return
    directory = root / ".satsgate"
    if directory.is_symlink():
        return
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "detection.json"
    if path.is_symlink():
        return
    payload: dict[str, str] = {"detection": state}
    previous_url = None
    if path.is_file():
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
        if isinstance(previous, dict) and isinstance(previous.get("service_url"), str):
            previous_url = previous["service_url"]
    url = (service_url or previous_url or "").strip()
    if url:
        payload["service_url"] = url
    path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")


def _read_mode_file(path: Path, root: Path, config: str) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("mode") in MODES:
            # A pending gate note does not describe a folder that already has a proxy config.
            config_path = root / config
            pending_gate = data.get("mode") == "gate" and data.get("pending") is True
            if pending_gate and config_path.exists() and not config_path.is_symlink():
                return {"mode": "proxy", "kind": "api", "prices_file": None}
            found = {"mode": data["mode"], "kind": data.get("kind") or "api", "prices_file": data.get("prices_file")}
            if data.get("target") in TARGETS:
                found["target"] = data["target"]
            if data.get("pending") is True:
                found["pending"] = True
            return found
    except (OSError, ValueError):
        return None
    return None


def read_mode(root: Path, config: str = "satsgate-proxy.yaml") -> dict[str, Any] | None:
    """The recorded mode, else what the files in this folder show, else None.

    `record_mode` always writes `.satsgate/mode.json` as well as `mode_<mode>/mode.json`,
    so the legacy file is the most recently written record when it is valid.
    """
    path = root / ".satsgate" / MODE_FILE
    found = _read_mode_file(path, root, config) if path.is_file() and not path.is_symlink() else None
    if found is not None:
        return found
    for name in MODES:
        current = mode_state_dir(root, name) / MODE_FILE
        if current.is_file() and not current.is_symlink():
            found = _read_mode_file(current, root, config)
            if found is not None:
                return found
    if (root / config).exists():
        kind = "api"
        try:
            text = (root / config).read_text(encoding="utf-8")
        except OSError:
            text = ""
        if "signal: in_band" in text:
            kind = "mcp"
        return {"mode": "proxy", "kind": kind, "prices_file": None}
    return None


TARGETS = ("fly", "cloudflare")


def recorded_target(root: Path) -> str | None:
    """Where init said this folder deploys ("fly" or "cloudflare"), else None."""
    path = mode_file_path(root)
    if path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    target = data.get("target") if isinstance(data, dict) else None
    return target if target in TARGETS else None


def load_prices(root: Path, name: str | None) -> tuple[PriceList | None, dict[str, Any] | None, str | None]:
    """The prices file as a list, its raw JSON, and a problem sentence when it cannot be read."""
    target = root / (name or PRICES_FILE)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        return PriceList.from_dict(raw), raw, None
    except OSError:
        return None, None, f"{target.name} was not found in this folder. Run satsgate init --mode protect to write it."
    except (PricesError, ValueError) as exc:
        return None, None, f"{target.name} cannot be used: {exc}."


def prices_summary(prices: PriceList, name: str, usdc: str) -> str:
    # The file name is already in "Prices are in {name}:" / the status Prices line, so do not repeat it here.
    return f"{prices.ready_clause()}. USDC {usdc}."


SNIPPET_PROTECT = 'from satsgate import protect\napp = protect(app, prices="satsgate-prices.json")'
SNIPPET_MCP = 'from satsgate import protect\napp = protect(mcp, prices="satsgate-prices.json")'


def _named(snippet: str, prices_file: str) -> str:
    """The paste block with the prices file this run really wrote (--prices-out), as a Python string literal."""
    if prices_file == PRICES_FILE:
        return snippet
    return snippet.replace(json.dumps(PRICES_FILE), json.dumps(prices_file))


def snippet_for(mode: str, kind: str, prices_file: str = PRICES_FILE) -> str:
    if mode == "sdk":
        return _named(SNIPPET_SDK, prices_file)
    return _named(SNIPPET_MCP if kind == "mcp" else SNIPPET_PROTECT, prices_file)


def _python_start(module_line: str) -> str:
    try:
        from satsgate.invocation import python_bin

        python = python_bin()
    except Exception:
        python = "python"
    return f"{python} -m {module_line}"


def start_protect() -> str:
    return _python_start("uvicorn main:app")


def start_mcp() -> str:
    return _python_start("uvicorn server:app")


# Historical names. Printed start commands use start_protect() / start_mcp() so python3 is shown when python is missing.
START_PROTECT = "python -m uvicorn main:app"
START_MCP = "python -m uvicorn server:app"
MCP_TWO_WAYS = [
    "Two ways to price MCP tools with protect():",
    '- protect(mcp, prices="satsgate-prices.json"): every price comes from the prices file init wrote. '
    "Change one with satsgate price tool=SATS.",
    "- @paid_tool(sats=25) under @mcp.tool(), then app = protect(mcp.streamable_http_app()): each price lives next to its "
    "tool in your code. Both come from satsgate.",
]
SDK_INSTALL = "pip install -U satsgate-sdk (or, in a uv project: uv add satsgate-sdk)"
READY = "Ready."

SNIPPET_SDK = '''from satsgate_sdk import PriceList, SatsgateClient, SatsgateError

prices = PriceList.load("satsgate-prices.json")
sg = SatsgateClient()  # SATSGATE_API_KEY from the environment or ./.env


def paywall(method, path, url, headers, buyer_ip):
    """None: serve the request. Otherwise (402, headers): answer the buyer with this."""
    price = prices.lookup(method, path)
    if price is None:
        return None  # free path
    usdc = None if prices.usdc == "off" else prices.usdc
    if headers.get("Authorization"):  # Lightning: paid, buyer retries
        try:
            sg.paywall_verify(
                authorization_header=headers["Authorization"],
                expected_resource=price.resource,
                buyer_ip=buyer_ip,
            )
            return None
        except SatsgateError:
            pass  # not paid yet: send a fresh 402
    if usdc and headers.get("PAYMENT-SIGNATURE"):  # USDC: verify, serve, settle
        args = dict(
            payment_signature=headers["PAYMENT-SIGNATURE"],
            expected_resource=price.resource,
            resource_url=url,
            buyer_ip=buyer_ip,
        )
        if sg.x402_verify(**args).ok:
            return None  # after your 2xx response, call sg.x402_settle(**args)
    ch = sg.paywall_challenge(
        resource=price.resource,
        amount_sats=price.sats,
        usdc=usdc,
        resource_url=url,
        buyer_ip=buyer_ip,
    )
    return 402, ch.headers()
'''


def _price_arg(kind: str) -> str:
    """What `satsgate price` takes: a route for an API, a tool name for an MCP server."""
    return "tool=SATS" if kind == "mcp" else "/path=SATS"


def closing_lines(
    mode: str, kind: str, summary: str, *, prices_file: str = PRICES_FILE, cloudflare: bool = False
) -> list[str]:
    """What ``init`` prints last for ``protect`` and ``sdk``. One thing to paste, one command to run.

    ``cloudflare``: init --target cloudflare. The app is in src/ next to the prices file, and the Worker is
    started by the deploy command printed above, so there is no start command here.
    """
    if mode == "protect" and cloudflare:
        what = "your MCP server object (mcp)" if kind == "mcp" else "your app"
        return [
            f"Prices are in {prices_file}: {summary}",
            "",
            f"Add this to src/server.py, after you create {what}:",
            "",
            *[f"    {line}" for line in snippet_for("protect", kind).splitlines()],
            "",
            (
                "No proxy to run. A call without payment to a priced tool gets a 402 that carries a Lightning invoice. "
                "Free tools are untouched."
                if kind == "mcp"
                else "No proxy to run. A request without payment to a priced route gets a 402 that carries a Lightning "
                "invoice. Free routes are untouched."
            ),
            f"To change a price, run satsgate price {_price_arg(kind)}. With a project key (sgp_) and the prices file, current protect and SDK apps apply saved prices live without a restart. Restart only for an older version or a manual file edit.",
        ]
    if mode == "protect":
        snippet = snippet_for("protect", kind, prices_file)
        what = "your MCP server object (mcp)" if kind == "mcp" else "your app"
        start = start_mcp() if kind == "mcp" else start_protect()
        install = "pip install mcp" if kind == "mcp" else "pip install fastapi"
        lines = [
            f"Prices are in {prices_file}: {summary}",
            "",
            f"Add this to your code, after you create {what}:",
            "",
            *[f"    {line}" for line in snippet.splitlines()],
            "",
            "Start it from this folder. protect reads the key from .env by itself, so there is no --env-file:",
            "",
            f"    {start}  (use your own file and app names)",
            "",
            f"Your app also needs its own packages, for example: {install}",
            *(MCP_TWO_WAYS if kind == "mcp" else []),
            (
                "No proxy to run. A call without payment to a priced tool gets a 402 that carries a Lightning invoice. "
                "Free tools are untouched."
                if kind == "mcp"
                else "No proxy to run. A request without payment to a priced route gets a 402 that carries a Lightning "
                "invoice. Free routes are untouched."
            ),
            f"To change a price, run satsgate price {_price_arg(kind)}. With a project key (sgp_) and the prices file, current protect and SDK apps apply saved prices live without a restart. Restart only for an older version or a manual file edit.",
        ]
        return lines
    return [
        f"Prices are in {prices_file}: {summary}",
        "",
        f"Install the SDK where your code runs: {SDK_INSTALL}",
        "SatsgateClient() reads SATSGATE_API_KEY from the environment or from ./.env, so start your code from this folder.",
        "",
        "Paste this into your code. It is the whole flow: free paths, Lightning and USDC.",
        "Call paywall() before you answer a request, and answer with its 402 when it returns one:",
        "",
        *[f"    {line}" if line else "" for line in snippet_for("sdk", kind, prices_file).rstrip().splitlines()],
        "",
        f"No proxy to run. Every price comes from {prices_file}. To change one, run satsgate price {_price_arg(kind)}. With a project key (sgp_), current SDK apps apply saved prices live without a restart. Restart only for an older version or a manual file edit.",
    ]


def prices_document(table: price_table.Catalog) -> dict[str, Any]:
    """The prices file: version 1, the kind, the default, free paths or tools, listed prices, USDC."""
    free: list[str] = []
    prices: dict[str, int] = {}
    default = price_table.DEFAULT_SATS
    for row in table.rows:
        value = price_table.effective(table, row)
        if row.target == table.default_target:
            default = 0 if value == "free" else int(value)
            continue
        if value == "free":
            target = price_table.to_glob(row.target) if table.kind == "api" else row.target
            if target not in free:
                free.append(target)
        elif row.price is not None or row.source == "detected":
            # A detected row is listed at the price that is charged. A kept row is listed when it has a price.
            target = price_table.to_glob(row.target) if table.kind == "api" else row.target
            prices[target] = int(value)
    usdc = table.usdc if table.usdc in {"off", "test", "live"} else "off"
    return {
        "version": 1,
        "kind": table.kind,
        "default_sats": default,
        "free": free,
        "prices": prices,
        "usdc": usdc,
    }
