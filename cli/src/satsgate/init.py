"""`satsgate init`. The console script parses arguments and calls `run_init`."""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import json
import logging
import os
import re
import secrets
import ssl
import sys
import time
from types import SimpleNamespace
from datetime import datetime, timezone
import dataclasses
from dataclasses import dataclass, field
from importlib.resources import files as resource_files
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit

import httpx
import yaml
from satsgate_proxy import __version__ as proxy_version
from satsgate_proxy.app import build_app
from satsgate_proxy.config import ConfigError, Settings, _http_base, key_fingerprint, load_settings
from satsgate_proxy.match import match_request
from satsgate_sdk import PriceList, PricesError, SatsgateClient, SatsgateError, create_account

from satsgate import invocation
from satsgate.closing import emit_menu, menu_text
from satsgate.envelope import finish
from satsgate.ui import Ui
from satsgate import account_store
from satsgate import catalog as price_table
from satsgate import liveprice
from satsgate import cloudflare_target as cf_deploy
from satsgate import files, fly as fly_deploy, guide, modes
from satsgate import gate as gate_flow
from satsgate import lud21 as lud21_flow
from satsgate import terms as terms_flow

DEFAULT_API = "https://api.satsgate.org"
_LOCAL_HTTP = frozenset({"localhost", "127.0.0.1", "::1"})
_HTTP_LOGGERS = ("httpx", "httpcore", "httpx2", "httpcore2", "satsgate_proxy")
_MACAROON = re.compile(r'macaroon="([^"]+)"')
_LUD21_TIMEOUT = 10.0
_LUD21_YES = "The Lightning Address advertises LUD-21 verify. A person can pay the QR from any Lightning wallet."
_LUD21_NO = (
    "The Lightning Address does not advertise LUD-21 verify. Agents can still pay: they send the preimage. "
    "A person who pays the QR from a wallet that does not show the preimage cannot finish. "
    "To accept those payments, use a Lightning Address that advertises LUD-21 verify."
)
_LUD21_UNKNOWN = "LUD-21 verify could not be checked. Nothing was paid. Run satsgate init again to check."
_LUD21_LINE_YES = "LUD-21: your Lightning Address supports automatic QR payments."
_LUD21_LINE_NO = "! Your Lightning Address does not support automatic QR checks (LUD-21); agents can still pay with a preimage."
_API_UPSTREAM = "http://127.0.0.1:3000"
_MCP_UPSTREAM = "http://127.0.0.1:8000"
_MCP_ROUTE = "mcp"
_PLACEHOLDER_TOOL = "example_tool"
_PLACEHOLDER_SATS = 20
_TOOL_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_LAST_CHECK = "last-check.json"
_MAX_ADDRESS_RETRIES = 3
_LEGACY_PATH = "/paid/**"
_DEFAULT_PUBLIC_URL = "http://127.0.0.1:8080"
_MCP_CHECK_TOOL = "satsgate_check"
_CONNECT_POLL_SECONDS = 3.0
_CONNECT_WAIT_SECONDS = 600
_NETWORKS = {"test": "eip155:84532", "live": "eip155:8453"}


def start_command(config: str = "satsgate-proxy.yaml") -> str:
    return f"uvx satsgate-proxy --config {config}"


START_COMMAND = start_command()
DOCKER_COMMAND = "docker compose -f docker-compose.satsgate.yml up"
_SNIPPETS = {
    "fastapi": (("satsgate_fastapi_verify.py", "fastapi_verify.py"),),
    "express": (("satsgate_express_verify.js", "express_verify.js"),),
    "nginx": (
        ("satsgate_nginx_verify.js", "nginx_verify.js"),
        ("satsgate_nginx.conf", "nginx.conf"),
    ),
}


@dataclass
class InitOptions:
    """Flags for one `satsgate init` run.

    `path` set means the single-route config of satsgate 0.4 (one route, 10 sats). `usdc` is
    live, test, off, or None (decided by the wallet). `want_usdc` is the old name of usdc=test.
    """

    api_url: str | None = None
    lightning_address: str | None = None
    want_usdc: bool | None = None
    json_mode: bool = False
    docker: bool = False
    framework: str | None = None
    path: str | None = None
    upstream: str | None = None
    public_url: str | None = None
    yaml_out: str | None = None
    new_account: bool = False
    replace_lightning_address: bool = False
    replace_api_key: bool = False
    cwd: Path | None = None
    kind: str | None = None
    mcp_path: str = "/mcp"
    paid_tools: list[tuple[str, int]] = field(default_factory=list)
    usdc: str | None = None
    prices: list[tuple[str, int | str]] = field(default_factory=list)
    accept_terms: bool = False
    redetect: bool = False
    mode: str | None = None
    prices_out: str | None = None
    site: str | None = None
    rotate_secret: bool = False
    target: str | None = None
    app_name: str | None = None
    ref: str | None = None
    project: str | None = None
    adopt_folder_account: bool = False
    use_global_account: bool = False
    inherited_prices_out: bool = False
    inherited_yaml_out: bool = False


@dataclass
class _Run:
    api_url: str = ""
    options: Any = None
    exit_code: int = 0
    status: str = "ready"
    warnings: list[str] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)
    account: dict[str, Any] | None = None
    payee: str | None = None
    error: dict[str, Any] | None = None
    restricted: bool = True
    client_id: int | None = None
    account_key: str = ""
    api_key: str = ""
    origin_secret: str = ""
    reused_account: bool = False
    replacing_account: bool = False
    terms_url: str | None = None
    evm_verified: bool = False
    payee_flagged: bool = False
    x402: bool = False
    kept_usdc: bool = False
    connect_url: str = ""
    connect_file: str | None = None
    connect_expires: int | None = None
    route: dict[str, Any] | None = None
    test_402: dict[str, Any] | None = None
    lud21: dict[str, Any] | None = None
    probe_payment_hash: str = ""
    probe_macaroon: str = ""
    start_command: str | None = None
    next_steps: list[str] = field(default_factory=list)
    step_groups: list[str] = field(default_factory=list)
    kind: str = "api"
    address_options: dict[str, Any] | None = None
    usdc_mode: str | None = None
    usdc_status: str = "off"
    usdc_pending_public_url: bool = False
    usdc_pending_mode: str | None = None
    catalog: list[dict[str, Any]] | None = None
    detection: dict[str, Any] | None = None
    detection_state: str = ""
    config_state: str = "new"
    terms: dict[str, Any] | None = None
    referral_lines: list[str] = field(default_factory=list)
    referred_by: Any = None
    client_referral: dict[str, Any] | None = None
    action_required: list[dict[str, str]] = field(default_factory=list)
    project_lightning: str | None = None  # set when a new project uses its own Lightning Address
    lud21_shown: str | None = None  # the LUD-21 detail already printed, so it is not repeated
    lud21_offered: bool = False  # "Try another Lightning Address?" was already asked when the address was typed
    kept_edited: bool = False
    human: bool = False
    table_kept: bool = False
    mode: str = "proxy"
    prices_file: str | None = None
    snippet: str | None = None
    kind_locked: bool = False
    key_other_account: int = 0  # client_id that owns the .env key, when it is not this account's
    kind_detected_note: str | None = None
    error_spoken: bool = False  # the person already saw this error, so the closing prints only the fix
    gate: dict[str, Any] | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    found_routes: list[str] = field(default_factory=list)  # what detection listed; not in the JSON
    target_block: dict[str, Any] | None = None
    fix: str | None = None
    config_backup: str | None = None
    on_fly: bool = False
    fly_implied: bool = False
    on_cloudflare: bool = False
    fly_app: str | None = None
    fly_person: list[str] = field(default_factory=list)
    explicit_public: str | None = None
    focused: str | None = None  # a short sub-flow: it prints only its own section
    from_focused: bool = False  # the focused summary already ran in this invocation
    prior_mode: str | None = None
    prior_kind: str | None = None
    prior_prices: str | None = None
    carry_mode: str | None = None  # the mode whose saved table is the price source after a switch
    machine: dict[str, Any] | None = None
    installation_id: int | None = None
    key_scope: str | None = None
    link_pending: dict[str, Any] | None = None
    link_prompt_done: bool = False
    sdk_transport: Any = None


class _Console:
    def __init__(self, stdin: TextIO, stdout: TextIO, stderr: TextIO, *, human: bool, ui: Ui | None = None) -> None:
        self.stdin = stdin
        self.stdout = stdout
        self.stderr = stderr
        self.human = human
        self.ui = ui if ui is not None else Ui()
        self.rich_init = False
        self.address_from_flag = False
        self._intro_done = False
        self._opened: set[str] = set()
        self.closing: list[tuple[str, str]] | None = None

    def _raw(self, stream: TextIO) -> TextIO:
        if isinstance(stream, invocation._Localized):
            return stream._stream
        return stream

    def _write(self, stream: TextIO, rows: list[str]) -> None:
        if not rows:
            return
        target = self._raw(stream) if self.ui.rich else stream
        target.write("\n".join(rows) + "\n")

    def say(self, text: str) -> None:
        stream = self.stdout if self.human else self.stderr
        if self.closing is not None:
            self.closing.append(("plain", text.rstrip("\n")))
            return
        if not self.human or not self.ui.rich:
            plain = "\n".join(self.ui._plain_bad(row) for row in text.rstrip("\n").split("\n"))
            stream.write(plain + "\n")
            return
        plain = invocation.localize(text.rstrip("\n"))
        self._write(stream, self._decorate(plain))

    def show_error(self, message: str, fix: str | None = None) -> None:
        """An error for a person: a red card on a real terminal, the same lines otherwise."""
        parts = message.split("\n") if message else []
        if fix:
            parts.append(fix)
        if not parts:
            return
        stream = self.stdout if self.human else self.stderr
        if not self.human or not self.ui.rich:
            for line in parts:
                self.say(line)
            return
        lines = [invocation.localize(line) for line in parts]
        self._write(stream, self.ui.card("Error", lines, tone="red", icon=self.ui.bad))

    _pending: dict[str, Any] | None = None

    def ask(self, prompt: str) -> str:
        if self.human and self.ui.rich:
            shown = invocation.localize(prompt)
            staged = self._stage_rows(shown)
            if staged:
                self._write(self.stdout, staged)
            self._raw(self.stderr).write(self.ui.prompt(shown))
        else:
            self.stderr.write(prompt)
        self.stderr.flush()
        from satsgate.stdin_pending import read_line

        return read_line(self.stdin)

    def read_in_background(self) -> dict[str, Any]:
        """Start one stdin read without blocking. The next `ask` returns that line if it is still unread."""
        from satsgate.stdin_pending import pending_holder, read_in_background

        existing = pending_holder(self.stdin)
        if existing is not None:
            self._pending = existing
            return existing
        holder = read_in_background(self.stdin)
        self._pending = holder
        return holder

    def take(self, holder: dict[str, Any]) -> str:
        from satsgate.stdin_pending import drop_pending

        drop_pending(self.stdin, holder)
        if self._pending is holder:
            self._pending = None
        holder["done"].wait()
        error = holder.get("error")
        if isinstance(error, BaseException):
            raise error
        return str(holder["line"])

    def step(self, text: str) -> None:
        """One line of context for a person. Agents get the same facts in the JSON."""
        if self.human:
            self.say(text)

    def _stage_rows(self, text: str) -> list[str]:
        """Numbered bars for init, in the order the stages actually happen. [] for every other command."""
        if not self.rich_init or not self._intro_done or not text:
            return []
        first = text.split("\n", 1)[0]
        rows: list[str] = []

        def open_stage(name: str, tone: str = "cyan") -> None:
            if name in self._opened:
                return
            self._opened.add(name)
            rows.extend(self.ui.stage(name, tone=tone))

        if first.startswith("How will you charge?"):
            open_stage("Mode")
        if "Account & payout" not in self._opened:
            if (
                first.startswith("Account:")
                or first.startswith("Lightning Address: where buyers pay.")
                or first.startswith("Lightning Address: buyers pay ")
                or (self.address_from_flag and first.startswith("Terms:"))
            ):
                open_stage("Account & payout")
        if "Routes" not in self._opened and (
            first.startswith("Routes: reading the route list") or first.startswith("Prices: keeping the table")
        ):
            open_stage("Routes")
        if "USDC" not in self._opened and (
            first.startswith("USDC: buyers can also pay in USDC on Base") or first.startswith("Also accept USDC on Base?")
        ):
            open_stage("USDC")
        table = self.ui.split_table(text)
        if "Prices" not in self._opened and (
            first.startswith("Prices: every request costs") or first.startswith("Prices: every tool costs") or table is not None
        ):
            open_stage("Prices")
        if "Check" not in self._opened and first.startswith("Check: one unpaid request"):
            open_stage("Check")
        return rows

    def _decorate(self, text: str) -> list[str]:
        """Color, and the init cards. The words stay the words; a heading that became a title is not repeated."""
        if text.startswith("Satsgate puts a paywall in front of your API or MCP server."):
            self._intro_done = True
            return self.ui.card("Satsgate", [text])
        rows = self._stage_rows(text)
        if text.startswith("Terms: ") and terms_flow.DECLARATION in text:
            rows.extend(self.ui.card("Terms", [text[len("Terms: ") :]]))
            return rows
        if text.startswith("Before you start: "):
            rows.extend(self.ui.card("! Workers Paid", [text[len("Before you start: ") :]], tone="yellow"))
            return rows
        split = self.ui.split_table(text)
        if split is not None:
            table, rest = split
            rows.extend(self.ui.card("Prices", table, tone="cyan"))
            if rest:
                rows.append("")
                for line in rest:
                    rows.extend(self.ui.line(line))
            return rows
        rows.extend(self.ui.line(text))
        return rows


def normalize_address(addr: str | None) -> str:
    """Trim it and drop a `lightning:` or `⚡` prefix a wallet may copy along."""
    value = (addr or "").strip()
    for prefix in ("lightning:", "\u26a1"):
        if value.lower().startswith(prefix):
            value = value[len(prefix):].strip()
    return value


def _ask_address(console: "_Console", prompt: str, keep: str) -> str:
    """Ask for the Lightning Address. A typo is asked again (3 tries), so a stray key does not end the run.

    Enter alone keeps the saved address, or is "I don't have one". After 3 tries the last text goes on to the
    usual check, which stops with exit 2 and the exact flag.
    """
    typed = ""
    for attempt in range(_MAX_ADDRESS_RETRIES):
        typed = normalize_address(console.ask(prompt))
        if not typed:
            return keep
        if looks_like_lightning_address(typed):
            return typed
        if attempt < _MAX_ADDRESS_RETRIES - 1:
            console.say("That is not a Lightning Address. It looks like name@domain, with one @ and no spaces. Type it again" + (" or press Enter to keep the saved one." if keep else " or press Enter if you don't have one."))
    return typed


def looks_like_lightning_address(addr: str) -> bool:
    """The shape the core accepts in `_looks_like_lightning_address`, plus no spaces and one @."""
    if not addr or "@" not in addr or "://" in addr or "/" in addr:
        return False
    if addr.count("@") != 1 or any(ch.isspace() for ch in addr):
        return False
    user, domain = addr.split("@", 1)
    return bool(user and domain and "." in domain)


def validate_api_url(url: str) -> str | None:
    parts = urlsplit(url.strip())
    host = parts.hostname
    if parts.username or parts.password or parts.query or parts.fragment:
        return "API URL must be https, or http on localhost"
    if parts.path not in {"", "/"}:
        return "API URL must be https, or http on localhost"
    if parts.scheme == "https" and host:
        return None
    if parts.scheme == "http" and host in _LOCAL_HTTP:
        return None
    return "API URL must be https, or http on localhost"


_API_URL_FIX = " Example: --api-url https://api.satsgate.org, or leave it out for the public API."


def key_preview(value: str) -> str:
    return account_store.key_preview(value)


def _tty(stream: TextIO) -> bool:
    isatty = getattr(stream, "isatty", None)
    if not callable(isatty):
        return False
    try:
        return bool(isatty())
    except Exception:
        return False


def _quiet_http() -> dict[str, int]:
    previous: dict[str, int] = {}
    for name in _HTTP_LOGGERS:
        logger = logging.getLogger(name)
        previous[name] = logger.level
        logger.setLevel(logging.ERROR if name == "satsgate_proxy" else logging.WARNING)
    return previous


def _restore_http(previous: dict[str, int]) -> None:
    for name, level in previous.items():
        logging.getLogger(name).setLevel(level)


def _split_transport(transport: Any) -> tuple[Any, Any]:
    if transport is None:
        return None, None
    sdk = getattr(transport, "sdk", None)
    proxy = getattr(transport, "proxy", None)
    if sdk is None and proxy is None:
        return transport, None
    return sdk, proxy


class _NoUpstream(httpx.BaseTransport):
    """An injected transport without `upstream` never reaches a real server during detection."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no upstream in this run", request=request)


class _NoLnurl(httpx.BaseTransport):
    """An injected transport without `lnurl` is not a provider. The answer is not LNURL-pay, so init is not stopped."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "ERROR", "reason": "no LNURL server in this run"})


def _lnurl_transport(transport: Any) -> Any:
    """The address's own LNURL-pay server.

    An injected transport without `lnurl` answers `not_lnurl_pay` (not checked, not a stop).
    Production (`transport` is None) talks to the provider. Tests that need "no answer" inject
    `lnurl=httpx.MockTransport(...)` that raises `ConnectError`.
    """
    if transport is None:
        return None
    lnurl = getattr(transport, "lnurl", None)
    return lnurl if lnurl is not None else _NoLnurl()


def _upstream_transport(transport: Any) -> Any:
    if transport is None:
        return None
    upstream = getattr(transport, "upstream", None)
    return upstream if upstream is not None else _NoUpstream()


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _network_failure(exc: BaseException) -> bool:
    """A failure of the connection itself. A local bug (PermissionError, KeyError, ...) is not one."""
    return isinstance(exc, (httpx.HTTPError, ConnectionError, TimeoutError, ssl.SSLError))


def network_message(url: str, exc: BaseException) -> str:
    """What a person reads when a command stops on an exception. The class name stays in parentheses."""
    name = type(exc).__name__
    if _network_failure(exc) and isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return f"Satsgate at {url} took too long to answer ({name}). Wait a minute, then run the same command again."
    if _network_failure(exc):
        return f"Satsgate at {url} did not answer ({name}). Check your internet connection, then run the same command again."
    return (
        f"Unexpected error ({name}). Run the same command again; if it keeps failing, "
        "see https://github.com/Mike-io-hash/satsgate/issues"
    )


def _fail(run: _Run, *, code: str, step: str, message: str, exit_code: int, status: str | None = None) -> None:
    run.exit_code = exit_code
    run.status = status or ("failed" if exit_code == 1 else "usage" if exit_code == 2 else code)
    run.error = {"code": code, "step": step, "message": message}
    if exit_code == 4:
        run.status = "rate_limited"


def _absolute_http_url(url: str) -> bool:
    """True for an absolute http or https URL that has a host. No other rule."""
    parts = urlsplit((url or "").strip())
    return parts.scheme in {"http", "https"} and bool(parts.hostname)


def _upstream_example(options: InitOptions) -> str:
    return _MCP_UPSTREAM if options.kind == "mcp" else _API_UPSTREAM


def _command_with_upstream(options: InitOptions, example: str, *, human: bool, redetect: bool) -> str:
    """The same init command, with `example` in place of any --upstream, and --redetect when asked.

    `_rerun` drops the default addresses and never adds --redetect, so both are appended here.
    The value that failed is never copied in.
    """
    command = _rerun(
        dataclasses.replace(options, upstream=None),
        human=human,
        usdc=options.usdc,
        accept_terms=options.accept_terms,
    )
    command += f" --upstream {example}"
    if redetect:
        command += " --redetect"
    return command


_NO_ANSWER_DETAILS = frozenset(
    {
        "nothing answered",
        "the connection was refused",
        "it timed out",
        "the time limit was reached",
        "no client",
    }
)


def _catalog_reason(detail: str | None) -> str:
    """`nothing answered` when no HTTP answer came back. Otherwise the detection detail, as worded."""
    text = (detail or "").strip()
    if not text or text in _NO_ANSWER_DETAILS:
        return "nothing answered"
    if text.isidentifier() and text[:1].isupper():
        return "nothing answered"
    return text


def _empty_catalog_message(kind: str, url: str, reason: str) -> str:
    if kind == "mcp":
        return (
            f"No tools found at {url} ({reason}). Your saved prices were not changed. "
            "Start your MCP server, or pass --upstream with its address, and run the same command again."
        )
    return (
        f"No routes found at {url} ({reason}). Your saved prices were not changed. "
        "Start your API, or pass --upstream with its address, and run the same command again."
    )


def _redetect_fix(options: InitOptions, *, human: bool) -> str:
    """The same command again with --redetect.

    The hosted gate reads the public URL, so its fix never adds --upstream (a 127.0.0.1 example would
    send the agent round the same failure). Other modes replace a bad or dead --upstream with the example.
    """
    if options.mode == "gate":
        command = _rerun(
            dataclasses.replace(options, upstream=None),
            human=human,
            usdc=options.usdc,
            accept_terms=options.accept_terms,
        )
        return command + " --redetect"
    return _command_with_upstream(options, _upstream_example(options), human=human, redetect=True)


def _fail_redetect(run: _Run, options: InitOptions, *, kind: str, url: str, reason: str, human: bool) -> None:
    """--redetect found nothing and a saved table exists. Nothing is written."""
    message = _empty_catalog_message(kind, url, reason)
    _fail(run, code="catalog_not_detected", step="validate", message=message, exit_code=1, status="redetect_failed")
    run.config_state = "kept"
    run.fix = _redetect_fix(options, human=human)


def _same_address(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return False
    return normalize_address(left).lower() == normalize_address(right).lower()


def _last_check_address(root: Path) -> str:
    """The address in `.satsgate/last-check.json`, or "" when the file is missing, unreadable, or not one."""
    path = root / ".satsgate" / _LAST_CHECK
    if path.is_symlink() or not path.is_file():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    raw = data.get("lightning_address")
    return normalize_address(raw) if isinstance(raw, str) else ""


def _address_is_saved(address: str, stored: str, last_check: str) -> bool:
    return _same_address(address, stored) or _same_address(address, last_check)


def _payload(run: _Run) -> dict[str, Any]:
    error = dict(run.error) if run.error else None
    if error is not None and run.fix and getattr(run.options, "target", None) == "fly" and "fix" not in error:
        error["fix"] = run.fix
    body: dict[str, Any] = {
        "schema_version": 1,
        "ok": run.exit_code == 0,
        "status": run.status,
        "exit_code": run.exit_code,
        "api_url": run.api_url,
        "mode": run.mode,
        "kind": run.kind,
        "account": run.account,
        "payee_lightning_address": run.payee,
        "usdc": {
            "enabled": run.x402,
            "connect_link_file": run.connect_file,
            "expires_at": run.connect_expires,
            "expires_at_iso": _iso(run.connect_expires),
            "status": run.usdc_status,
            "mode": run.usdc_mode,
            "wallet_verified": run.evm_verified,
            "payee_flagged": run.payee_flagged,
        },
        "files": run.files,
        "route": run.route,
        "config": run.config_state,
        "catalog": run.catalog,
        "detection": run.detection,
        "test_402": run.test_402,
        "lud21": run.lud21,
        "terms": run.terms,
        "referral": _referral_json(run),
        "address_options": run.address_options,
        "start_command": run.start_command,
        "help_command": f"{invocation.cli()} help --json",
        "target": run.target_block,
        "next_steps": list(run.next_steps),
        "action_required": [dict(item) for item in run.action_required],
        "warnings": list(run.warnings),
        "error": error,
    }
    if run.machine:
        body["machine"] = {
            "id": run.machine.get("id"),
            "public_id": run.machine.get("public_id"),
            "name": run.machine.get("name"),
        }
    if run.installation_id is not None:
        body["installation_id"] = run.installation_id
    if run.key_scope:
        body["key_scope"] = run.key_scope
    if run.link_pending:
        body.update(run.link_pending)
        body["status"] = "link_pending"
        body["ok"] = True
        body["exit_code"] = 0
    if run.target_block is None:
        body.pop("target", None)
    if run.events:
        body["events"] = [dict(item) for item in run.events]
    if run.fix:
        body["fix"] = run.fix
    elif run.status == "terms_required":
        command = next((a["command"] for a in run.action_required if a.get("reason") == "terms_not_accepted"), None)
        if command:
            body["fix"] = command
    if run.mode in {"protect", "sdk", "gate"}:
        body["prices_file"] = run.prices_file
        body["snippet"] = run.snippet
    if run.mode == "gate":
        body["gate"] = run.gate
    if error and "retry_after_seconds" in error:
        body["retry_after_seconds"] = error["retry_after_seconds"]
    if run.config_backup:
        body["config_backup"] = run.config_backup
    if error and isinstance(error.get("options"), list):
        body["options"] = list(error["options"])
    prefix = invocation.cli()
    body["change_commands"] = {
        "lightning_address": f"{prefix} init --lightning-address",
        "redetect": f"{prefix} init --redetect",
        "usdc": f"{prefix} init --usdc",
        "mode": f"{prefix} init --mode",
    }
    return body


def _referral_code(run: _Run) -> str | None:
    raw = getattr(run.options, "ref", None)
    if not isinstance(raw, str) or not raw.strip():
        return None
    from satsgate.referral import normalize

    return normalize(raw)


def _remember_referral(run: _Run, info: dict[str, Any]) -> None:
    block = info.get("referral")
    run.client_referral = block if isinstance(block, dict) else None


def _referral_json(run: _Run) -> dict[str, Any] | None:
    from satsgate.referral import json_block

    return json_block(run.client_referral, run.referred_by, gave_ref=_referral_code(run) is not None)


def _referral_closing(run: _Run) -> list[str]:
    from satsgate.referral import closing_lines

    return closing_lines(run.client_referral, run.mode)


def _apply_referral(run: _Run, api_url: str, key: str, transport: Any) -> None:
    """Existing account: ``init --ref`` does what ``satsgate referral --use`` does. It never opens another account."""
    code = _referral_code(run)
    if code is None:
        return
    from satsgate.referral import FIX_USE, notice_not_found, put_code, well_formed

    if not well_formed(code):
        run.referred_by = {"status": "not_found", "fix": FIX_USE}
        run.referral_lines = [notice_not_found(None)]
        return

    try:
        outcome = put_code(api_url, key, code, transport)
    except httpx.HTTPError as exc:
        run.referred_by = {"status": "not_attached", "error": "network", "detail": exc.__class__.__name__, "fix": FIX_USE}
        run.referral_lines = [network_message(api_url, exc), FIX_USE]
        return
    run.referred_by = outcome["referred_by"]
    run.referral_lines = list(outcome.get("lines") or [])


def _keep_ref(run: _Run) -> None:
    """A stop before the account exists: the fix keeps --ref, so the referral is not lost. After it, a re-run needs none."""
    ref = getattr(run.options, "ref", None) if run.options is not None else None
    if not ref or run.account_key:
        return
    for holder, key in ((run.error, "fix"), (run, "fix")):
        value = holder.get(key) if isinstance(holder, dict) else getattr(holder, key, None)
        if isinstance(value, str) and value.startswith("satsgate init") and "--ref" not in value:
            value = f"{value} --ref {ref}"
            if isinstance(holder, dict):
                holder[key] = value
            else:
                setattr(holder, key, value)


def _show_manage(run: _Run) -> bool:
    """The Go to Satsgate Dashboard line is human-only, and only on a normal successful closing."""
    return run.exit_code == 0 and run.status != "terms_required"


def _wants_cards(run: _Run) -> bool:
    """Grouped proxy (including Fly), and protect / sdk / gate, on a color terminal."""
    if run.mode == "proxy":
        return len(run.step_groups) == len(run.next_steps)
    return run.mode in {"protect", "sdk", "gate"}


def _out(console: _Console, role: str, text: str) -> None:
    if console.closing is not None:
        console.closing.append((role, text.rstrip("\n")))
        return
    console.say(text)


def _emit_manage(console: _Console) -> None:
    from satsgate.closing import menu_suppressed

    if menu_suppressed():
        return
    text = menu_text()
    if console.closing is not None:
        console.closing.append(("menu", text))
        return
    emit_menu(console)


def _live_line(text: str) -> bool:
    return text.startswith("Live:") or text.startswith("Not live yet")


def _info_role(line: str) -> str:
    if line.startswith("Prices:") or line.startswith("Point MCP clients"):
        return "saved"
    return "plain"


def _flush_closing(console: _Console, run: _Run) -> None:
    """Draw the buffered closing as cards. Plain runs never buffer, so they keep today's lines."""
    items = console.closing or []
    console.closing = None
    ui = console.ui
    buckets: dict[str, list[str]] = {}
    for role, text in items:
        buckets.setdefault(role, []).append(text)
    rows: list[str] = []
    gate_live = run.mode == "gate" and bool((run.gate or {}).get("live"))
    if run.status != "terms_required" and (run.mode != "gate" or gate_live):
        rows.extend(ui.stage("Ready", tone="green"))

    def emit_lines(texts: list[str]) -> None:
        if not texts:
            return
        if rows and rows[-1] != "":
            rows.append("")
        for text in texts:
            rows.extend(ui.line(invocation.localize(text)))

    def emit_card(title: str, texts: list[str], *, tone: str = "dim") -> None:
        if not texts:
            return
        if rows and rows[-1] != "":
            rows.append("")
        rows.extend(ui.card(title, [invocation.localize(text) for text in texts], tone=tone))

    emit_lines(buckets.get("pre") or [])
    saved = list(buckets.get("saved") or [])
    if run.mode == "gate":
        saved.extend(buckets.get("steps") or [])
    emit_card("Saved", saved)
    emit_card("Where your service runs", _where_service_runs_lines(run), tone="cyan")
    emit_lines(buckets.get("plain") or [])
    if run.mode == "proxy":
        start_lines = list(buckets.get("start") or [])
        command = str(run.start_command or start_command())
        localized_command = invocation.localize(command).strip()
        cleaned = []
        for line in start_lines:
            text = str(line).strip()
            localized = invocation.localize(text).strip()
            if text.startswith("Start the proxy:") or localized.startswith("Start the proxy:"):
                continue
            if text in {command.strip(), f"- {command.strip()}"} or localized in {localized_command, f"- {localized_command}"}:
                continue
            cleaned.append(line)
        start_lines = [
            "On the machine where your project lives, open a separate terminal window (not this menu), go to your project folder, and run:",
            f"  {command}",
            *cleaned,
        ]
        emit_card("To start charging", start_lines)
        if getattr(run, "usdc_pending_public_url", False):
            from satsgate.usdcnotice import pending_hint

            hint = pending_hint(
                test_mode=getattr(run, "usdc_pending_mode", None) == "test",
                remote=False,
            )
            if console.ui.rich:
                emit_lines([])
                rows.append(console.ui.paint("yellow", hint))
            else:
                emit_lines([hint])
        emit_card("Optional", buckets.get("opt") or [])
    elif run.mode != "gate":
        emit_lines(buckets.get("steps") or [])
    share = buckets.get("share") or []
    if share:
        body: list[str] = []
        for index, text in enumerate(share):
            loc = invocation.localize(text)
            if index == 0 and loc.startswith("Share Satsgate:"):
                body.append(loc.split(": ", 1)[1].strip())
            else:
                body.append(loc.removeprefix("  "))
        emit_card("Share Satsgate", body)
    emit_lines(buckets.get("gate_ready") or [])
    menu = buckets.get("menu") or []
    if menu:
        if rows and rows[-1] != "":
            rows.append("")
        from satsgate.closing import inside_project_folder, next_card_lines

        if inside_project_folder(getattr(run, "root", None)):
            rows.extend(ui.card("Next", next_card_lines(), tone="orange"))
        else:
            rows.extend(ui.mini_card(menu[-1], tone="orange"))
    emit_lines(buckets.get("ready") or [])
    emit_lines(buckets.get("live") or [])
    emit_lines(buckets.get("tail") or [])
    console._write(console.stdout, rows)


def _emit(console: _Console, run: _Run) -> None:
    _keep_ref(run)
    if run.focused and console.human:
        if run.exit_code != 0 and run.error:
            if run.error.get("code") == "interrupted":
                console.say(str(run.error["message"]))
                emit_menu(console)
                return
            fix = _person_fix(run.fix, run.options) if run.fix else None
            if run.error_spoken:
                if fix:
                    console.say(fix)
                emit_menu(console)
                return
            console.show_error(run.error["message"], fix)
            emit_menu(console)
            return
        if run.exit_code == 0:
            emit_menu(console)
        return
    if console.human:
        # Proxy (and Fly in proxy mode): the referral lines, then Ready. or the terms line, so that is last.
        # Protect, sdk and gate print those lines inside the closing block instead, exactly once.
        if run.exit_code == 0 and run.mode not in {"protect", "sdk", "gate"}:
            for line in _referral_closing(run):
                _out(console, "share", line)
        if run.exit_code == 0 and run.status == "terms_required" and run.terms:
            command = next((a["command"] for a in run.action_required if a.get("reason") == "terms_not_accepted"), None)
            if command and run.mode != "gate":
                _out(console, "tail", f"Not accepted, so nothing is charged yet. To accept and finish: {command}")
            else:
                _out(console, "tail", str(run.terms["next_step"]))
        elif run.exit_code == 0 and run.mode not in {"protect", "sdk", "gate"}:
            if _show_manage(run):
                _emit_manage(console)
            _out(console, "ready", "Ready.")
        elif run.error:
            if console.closing is not None:
                console.closing = None
            if run.error.get("code") == "interrupted":
                console.say(str(run.error["message"]))
                emit_menu(console)
                return
            fix = _person_fix(run.fix, run.options) if run.fix else None
            console.show_error(run.error["message"], fix)
            emit_menu(console)
            return
        if console.closing is not None:
            _flush_closing(console, run)
        return
    console.stdout.write(json.dumps(finish(_payload(run))) + "\n")


def _mark(run: _Run, root: Path, path: Path, state: str, *, restricted: bool) -> None:
    run.files[_rel(root, path)] = state
    if not restricted:
        if "permissions_not_restricted" not in run.warnings:
            run.warnings.append("permissions_not_restricted")
        run.restricted = False


def _account_path(root: Path) -> Path:
    del root
    return account_store.account_path()


def _yaml_path(root: Path, options: InitOptions) -> Path:
    name = options.yaml_out or "satsgate-proxy.yaml"
    path = Path(name)
    if not path.is_absolute():
        path = root / path
    return path


def render_yaml(
    *,
    api_url: str,
    upstream: str,
    route_path: str,
    x402: bool = False,
    public_base: str = "",
    config: str = "satsgate-proxy.yaml",
    mcp_tools: tuple[tuple[str, int], ...] | None = None,
    x402_mode: str = "test",
) -> str:
    """The single-route config of satsgate 0.2 to 0.4, byte for byte. `--path` still writes it.

    A re-run recognises a file in this shape and keeps it. `mcp_tools` writes an MCP route instead.
    """
    server = "server:\n  host: 127.0.0.1\n  port: 8080\n"
    if x402:
        server += f"  public_base: {json.dumps(public_base)}\n"
    extra = f"    x402: true\n    x402_mode: {x402_mode}\n" if x402 else ""
    if mcp_tools is not None:
        tools = "".join(
            f"        {json.dumps(name)}:\n          price_sats: {int(price)}\n          access: per_request\n"
            for name, price in mcp_tools
        )
        route = (
            f"  - name: {_MCP_ROUTE}\n"
            "    methods: [POST, DELETE]\n"
            f"    path: {json.dumps(route_path)}\n"
            f"{extra}"
            "    mcp:\n"
            "      signal: in_band\n"
            "      default: free\n"
            "      tools:\n"
            f"{tools}"
        )
    else:
        route = (
            "  - name: first\n"
            "    methods: [GET]\n"
            f"    path: {json.dumps(route_path)}\n"
            "    price_sats: 10\n"
            "    access: per_request\n"
            "    scope: route\n"
            f"{extra}"
        )
    return (
        "# satsgate-proxy config written by `satsgate init`.\n"
        "# Lightning has no test network. A paid request moves real sats\n"
        "# to this merchant's Lightning Address.\n"
        f"# Start: {start_command(config)}\n"
        "# Secrets live in .env (SATSGATE_API_KEY and SATSGATE_ORIGIN_SECRET).\n"
        "core:\n"
        f"  base_url: {json.dumps(api_url)}\n"
        "  api_key_env: SATSGATE_API_KEY\n"
        "upstream:\n"
        f"  base_url: {json.dumps(upstream)}\n"
        "origin:\n"
        "  secret_env: SATSGATE_ORIGIN_SECRET\n"
        f"{server}"
        "routes:\n"
        f"{route}"
    )


def _mcp_tools(options: InitOptions) -> tuple[tuple[str, int], ...] | None:
    if options.kind != "mcp":
        return None
    if options.paid_tools:
        return tuple(options.paid_tools)
    return ((_PLACEHOLDER_TOOL, _PLACEHOLDER_SATS),)


def _route_path(options: InitOptions) -> str:
    return options.mcp_path if options.kind == "mcp" else (options.path or _LEGACY_PATH)


def _public_url(options: InitOptions) -> str:
    return options.public_url or _DEFAULT_PUBLIC_URL


def _render(options: InitOptions, api_url: str, *, x402: bool = False, x402_mode: str = "test") -> str:
    """The 0.4 single-route YAML from the options (`--path`, or a config kept from 0.4)."""
    return render_yaml(
        api_url=api_url,
        upstream=options.upstream or _API_UPSTREAM,
        route_path=_route_path(options),
        x402=x402,
        public_base=_public_url(options),
        config=options.yaml_out or "satsgate-proxy.yaml",
        mcp_tools=_mcp_tools(options),
        x402_mode=x402_mode,
    )


def _render_table(options: InitOptions, api_url: str, table: price_table.Catalog) -> str:
    config = options.yaml_out or "satsgate-proxy.yaml"
    if table.usdc == "off":
        public_base = (options.public_url or "").strip()
    else:
        public_base = _public_url(options)
    return price_table.render(
        table,
        api_url=api_url,
        upstream=options.upstream or (_MCP_UPSTREAM if table.kind == "mcp" else _API_UPSTREAM),
        public_base=public_base,
        config=config,
        start=start_command(config),
        mcp_path=options.mcp_path,
    )


def parse_paid_tool(value: str) -> tuple[str, int] | None:
    """`name=sats`. None when the shape, the name, or the price is not valid for the proxy."""
    name, sep, price = value.partition("=")
    name = name.strip()
    if not sep or not _TOOL_NAME.fullmatch(name):
        return None
    try:
        sats = int(price.strip())
    except ValueError:
        return None
    if sats < 1 or sats > 10_000_000:
        return None
    return name, sats


def save_last_check(run: _Run, root: Path, address: str, supported: bool | None) -> None:
    """Cache the LUD-21 answer for `satsgate status`. It is a cache, not an output, so it is not in `files`."""
    directory = root / ".satsgate"
    if directory.is_symlink() or not directory.is_dir():
        return
    data = {
        "lightning_address": address,
        "lud21": supported,
        "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    try:
        files.atomic_write(directory / _LAST_CHECK, json.dumps(data, sort_keys=True) + "\n", mode=0o600)
    except (OSError, files.FileRefusal):
        if "last_check_not_saved" not in run.warnings:
            run.warnings.append("last_check_not_saved")


def _compose_source(root: Path, yaml_path: Path) -> str:
    try:
        relative = yaml_path.resolve().relative_to(root.resolve())
        return "./" + relative.as_posix()
    except ValueError:
        return yaml_path.resolve().as_posix()


_PROXY_IMAGE_TAG = re.compile(r"ghcr\.io/mike-io-hash/satsgate-proxy:\d+\.\d+\.\d+")


def _normalize_proxy_image_tag(text: str) -> str:
    return _PROXY_IMAGE_TAG.sub("ghcr.io/mike-io-hash/satsgate-proxy:TAG", text)


def render_compose(yaml_path: Path, root: Path, *, include_restart: bool = True) -> str:
    """Compose a merchant can build outside this repo. Secrets stay in env_file."""
    image = f"ghcr.io/mike-io-hash/satsgate-proxy:{proxy_version}"
    source = _compose_source(root, yaml_path)
    service: dict[str, Any] = {
        "image": image,
        "env_file": ".env",
        "read_only": True,
        "user": "65532:65532",
        "ports": ["127.0.0.1:8080:8080"],
        # Linux needs this name; Docker Desktop has it already.
        "extra_hosts": ["host.docker.internal:host-gateway"],
        "tmpfs": ["/tmp"],  # nosec B108 - tmpfs mount target inside the read-only container, not a host temp file
        "volumes": [
            {
                "type": "bind",
                "source": source,
                "target": "/etc/satsgate/proxy.yaml",
                "read_only": True,
            }
        ],
        "entrypoint": [
            "/bin/sh",
            "-c",
            "cp /etc/satsgate/proxy.yaml /tmp/proxy.yaml\n"
            "sed -i 's/host: 127.0.0.1/host: 0.0.0.0/' /tmp/proxy.yaml\n"
            "sed -i -E 's#(base_url: \"?http://)(127\\.0\\.0\\.1|localhost)([:/\"])#\\1host.docker.internal\\3#' /tmp/proxy.yaml\n"
            "exec satsgate-proxy --config /tmp/proxy.yaml\n",
        ],
    }
    if include_restart:
        service["restart"] = "unless-stopped"
    document = {"services": {"satsgate-proxy": service}}
    header = (
        "# satsgate-proxy for this project. Secrets are read from .env.\n"
        f"# The image is public on GHCR: {image}\n"
        "# To build it yourself, use proxy/Dockerfile from the repo.\n"
        "# The merchant YAML keeps 127.0.0.1 for local uvx. This service rewrites\n"
        "# the listen address to 0.0.0.0 so the published port works, and any\n"
        "# base_url on 127.0.0.1 or localhost to host.docker.internal, the host.\n"
        "# The app on the host must listen on an address Docker can reach\n"
        "# (for example 0.0.0.0). Other hosts are left as they are.\n"
    )
    return header + yaml.safe_dump(document, sort_keys=False, width=4096)


def probe_path(route_path: str) -> str:
    if route_path.endswith("/**"):
        prefix = route_path[:-3]
        if not prefix.endswith("/"):
            prefix += "/"
        return prefix + "check"
    return route_path


def _read_account_key(path: Path) -> str | None:
    if not path.exists():
        return None
    values = files.parse_env(files.read_text(path))
    value = values.get(files.ACCOUNT_KEY, "").strip()
    return value or None


def _write_account(run: _Run, root: Path, key: str, *, state: str = "created") -> bool:
    directory = root / ".satsgate"
    files.refuse_symlink(directory)
    dir_ok = files.ensure_dir(directory, 0o700)
    ignore = directory / ".gitignore"
    ignore_text = "*\n"
    if ignore.exists() and not ignore.is_symlink() and ignore.read_text(encoding="utf-8") == ignore_text:
        _mark(run, root, ignore, "unchanged", restricted=dir_ok)
    else:
        ignore_ok = files.atomic_write(ignore, ignore_text, mode=0o600)
        _mark(run, root, ignore, "created", restricted=dir_ok and ignore_ok)
    core_url = run.api_url if run.api_url and run.api_url.rstrip("/") != DEFAULT_API else None
    ok = account_store.write_account_key(key, core_url=core_url)
    run.files[account_store.user_dir_display() + "account.env"] = state
    if not (dir_ok and ok):
        run.restricted = False
        if "permissions_not_restricted" not in run.warnings:
            run.warnings.append("permissions_not_restricted")
    return bool(ok)


def _client(api_url: str, key: str, transport: Any) -> SatsgateClient:
    return SatsgateClient(base_url=api_url, api_key=key, transport=transport)


def _error_code(exc: SatsgateError) -> str:
    data = exc.data or {}
    code = data.get("error")
    if isinstance(code, str) and code:
        return code
    return "request_failed"


def _validate_saved_key(run: _Run, api_url: str, key: str, transport: Any) -> dict | None:
    client = _client(api_url, key, transport)
    try:
        return client.get_client()
    except SatsgateError as exc:
        if exc.status_code in {401, 403}:
            _fail(
                run,
                code="account_key_rejected",
                step="read_account",
                message=(
                    "This machine's key was rejected. Refusing to open another account."
                    if str(key).startswith("sgm_")
                    else "The saved account key was rejected. Refusing to open another account."
                ),
                exit_code=3,
                status="account_key_rejected",
            )
            return None
        _fail(run, code=_error_code(exc), step="read_account", message=str(exc), exit_code=1, status="failed")
        return None
    finally:
        client.close()


def _lookup_client(api_url: str, key: str, transport: Any) -> dict | None:
    client = _client(api_url, key, transport)
    try:
        return client.get_client()
    except SatsgateError:
        return None
    finally:
        client.close()


def _backup_account(run: _Run, root: Path, key: str, transport: Any, api_url: str) -> bool:
    """Copy the saved account key aside before a new account replaces it. Never print it."""
    path = _account_path(root)
    try:
        text = files.read_text(path)
    except files.FileRefusal as exc:
        _fail(run, code=exc.code, step="backup_account", message=str(exc), exit_code=3, status=exc.code)
        return False
    info = _lookup_client(api_url, key, transport)
    client_id = str(int(info["client_id"])) if info and info.get("client_id") is not None else "unknown"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    directory = account_store.user_dir()
    account_store.ensure_user_dir()
    backup = directory / f"account.{client_id}.{stamp}.env"
    suffix = 0
    while backup.exists():
        suffix += 1
        backup = directory / f"account.{client_id}.{stamp}-{suffix}.env"
    if backup.is_symlink():
        _fail(
            run,
            code="symlink_refused",
            step="backup_account",
            message=f"{backup.name} is a symlink and was not written.",
            exit_code=3,
            status="symlink_refused",
        )
        return False
    ok = files.atomic_write(backup, text, mode=0o600)
    _mark(run, root, backup, "created", restricted=ok)
    if not ok:
        _fail(
            run,
            code="backup_failed",
            step="backup_account",
            message="The saved account key could not be copied aside. No new account was opened.",
            exit_code=1,
            status="failed",
        )
        return False
    return True


def _open_account_body(api_url: str, transport: Any, code: str | None) -> dict:
    """Open the account. A well-formed code is sent once; 422 retries once with an empty body."""
    from satsgate.referral import SignupRejected, create_with_code, well_formed

    if code and well_formed(code):
        try:
            return create_with_code(api_url, code, transport)
        except SignupRejected:
            return create_account(base_url=api_url, transport=transport)
    return create_account(base_url=api_url, transport=transport)


def _open_account(
    run: _Run, api_url: str, transport: Any, root: Path, *, state: str = "created", command: str = "init"
) -> str | None:
    code = _referral_code(run)
    try:
        opened = _open_account_body(api_url, transport, code)
    except SatsgateError as exc:
        if exc.status_code == 429:
            data = exc.data or {}
            retry = data.get("retry_after_seconds")
            _fail(
                run,
                code=_error_code(exc),
                step="create_account",
                message=f"Signup is rate-limited. Wait and run satsgate {command} again. It was not retried.",
                exit_code=4,
            )
            if run.error is not None:
                run.error["retry_after_seconds"] = retry
            return None
        _fail(run, code=_error_code(exc), step="create_account", message=str(exc), exit_code=1, status="failed")
        return None
    except Exception as exc:
        _fail(run, code="network", step="create_account", message=network_message(api_url, exc), exit_code=1, status="failed")
        return None
    key = str(opened["api_key"])
    if code is not None:
        from satsgate.referral import FIX_USE, from_signup, notice_not_found, signup_lines, well_formed

        if well_formed(code):
            run.referred_by = from_signup(opened.get("referral"))
            run.referral_lines = signup_lines(run.referred_by, code)
        else:
            run.referred_by = {"status": "not_found", "fix": FIX_USE}
            run.referral_lines = [notice_not_found(None)]
    run.client_id = int(opened["client_id"])
    terms = opened.get("terms_url")
    if isinstance(terms, str) and terms:
        run.terms_url = terms
    _write_account(run, root, key, state=state)
    return key


def _confirm_new_account(console: _Console, options: InitOptions, exists: bool) -> bool:
    if not exists:
        return True
    if not options.new_account:
        console.step(
            f"Account: using the account saved in {account_store.user_dir_display()}. "
            "To open another one, run satsgate init --new-account."
        )
    return bool(options.new_account)


def _fail_payee_taken(run: _Run, *, step: str, lead: str) -> None:
    from satsgate.machine_store import read_machine_key, read_session_key

    created_here = run.reused_account is False and read_session_key() == run.account_key
    del read_machine_key
    message = lead
    if created_here:
        message += (
            f" Your new account ({key_preview(run.account_key)}) is saved and will be reused. "
            "Run satsgate init again and type a different Lightning Address."
        )
    else:
        message += " Run satsgate init again and type a different Lightning Address."
    _fail(
        run,
        code="payee_in_other_account",
        step=step,
        message=message,
        exit_code=3,
        status="payee_in_other_account",
    )
    if read_session_key() == run.account_key and run.error is not None:
        run.error["account_saved"] = True
    if not run.human and run.options is not None:
        run.fix = (
            _rerun(dataclasses.replace(run.options, lightning_address=None), human=False)
            + " --lightning-address you@wallet.example"
        )


def _set_payee(run: _Run, client: SatsgateClient, address: str, *, replace: bool) -> bool:
    try:
        body = client.get_client()
    except SatsgateError as exc:
        _fail(run, code=_error_code(exc), step="set_payee", message=str(exc), exit_code=1, status="failed")
        return False
    current = (body.get("payee_lightning_address") or "").strip()
    run.client_id = int(body.get("client_id") or run.client_id or 0)
    if current == address:
        run.payee = current
        return True
    if current and not replace:
        _fail(
            run,
            code="payee_differs",
            step="set_payee",
            message=f"The account already has a different Lightning Address ({current}). To use {address} instead, "
            f"run satsgate init --lightning-address {address} --replace-lightning-address.",
            exit_code=3,
            status="payee_differs",
        )
        run.payee = current
        return False
    try:
        saved = client.set_payee(address)
    except SatsgateError as exc:
        code = _error_code(exc)
        if exc.status_code == 409 and code == "payee_in_other_account":
            _fail_payee_taken(
                run,
                step="set_payee",
                lead=(
                    "That Lightning Address is already linked to another Satsgate account. "
                    "If that account is yours on another machine, answer y to link this machine instead of creating a new account."
                ),
            )
            run.payee = current or None
            return False
        _fail(run, code=code, step="set_payee", message=str(exc), exit_code=1, status="failed")
        run.payee = current or None
        return False
    run.payee = str(saved.get("payee_lightning_address") or address)
    return True


def _resolve_api_key(
    run: _Run,
    client: SatsgateClient,
    current: str | None,
    transport: Any,
    *,
    allow_replace: bool,
    must_mint: bool = False,
    label: str = "satsgate-init proxy",
    replace_other: bool = False,
) -> str | None:
    """Keep a working key of this account. A key of another account is kept and named (api_key_other_account),
    unless replace_other (--replace-api-key): then this account gets its own key."""
    if current and not must_mint:
        probe = _client(client.base_url, current, transport)
        try:
            owner = probe.balance()
            owner_id = int((owner or {}).get("client_id") or 0)
            other = bool(owner_id and run.client_id and owner_id != run.client_id)
            if not (other and replace_other):
                if other:
                    run.key_other_account = owner_id
                return current
        except SatsgateError as exc:
            if exc.status_code not in {401, 403}:
                _fail(run, code=_error_code(exc), step="create_api_key", message=str(exc), exit_code=1, status="failed")
                return None
            if not allow_replace:
                _fail(
                    run,
                    code="env_conflict",
                    step="write_env",
                    message="SATSGATE_API_KEY in .env does not work with this API. It was not changed. "
                    "Run satsgate init --replace-api-key to replace it, or remove that line from .env.",
                    exit_code=3,
                    status="env_conflict",
                )
                return None
        finally:
            probe.close()
    try:
        created = client.create_api_key(label=label, resource_prefix="route:")
    except SatsgateError as exc:
        _fail(run, code=_error_code(exc), step="create_api_key", message=str(exc), exit_code=1, status="failed")
        return None
    key = created.get("api_key")
    if not isinstance(key, str) or not (key.startswith("sgr_") or key.startswith("sgp_")):
        _fail(
            run,
            code="bad_api_key",
            step="create_api_key",
            message="The core did not return a project key.",
            exit_code=1,
            status="failed",
        )
        return None
    return key


def _project_name_for(options: InitOptions, console: _Console, root: Path, *, reused_account: bool) -> str | None:
    if options.project:
        cleaned = account_store.normalize_project_name(options.project)
        if cleaned is None:
            return None
        return cleaned
    existing = account_store.read_project(root)
    if existing and isinstance(existing.get("name"), str):
        return str(existing["name"])
    slug = account_store.folder_slug(root)
    if console.human and reused_account:
        typed = console.ask(f"Project name [{slug}] (Enter to keep the folder name): ").strip()
        if typed:
            cleaned = account_store.normalize_project_name(typed)
            return cleaned
        return slug
    return slug


def _ensure_project(run: _Run, options: InitOptions, console: _Console, root: Path, transport: Any) -> str | None:
    """Create or reuse the project for this folder and return its sgp_ key."""
    name = _project_name_for(options, console, root, reused_account=run.reused_account)
    if name is None:
        _fail(
            run,
            code="invalid_project",
            step="project",
            message=account_store.INVALID_PROJECT,
            exit_code=2,
            status="usage",
        )
        run.error["fix"] = f"{invocation.cli()} project list"
        return None
    existing_key = account_store.read_project_key(root)
    info = account_store.read_project(root)
    if (
        existing_key
        and existing_key.startswith("sgp_")
        and info
        and info.get("name") == name
        and not options.new_account
        and not run.replacing_account
    ):
        run.api_key = existing_key
        return existing_key
    from satsgate.coreapi import ApiError, raise_for_status, request

    try:
        status, data = request(run.api_url, "GET", "/v1/projects", key=run.account_key, transport=transport)
        listed = raise_for_status(status, data, fallback="Could not list projects.")
    except ApiError as exc:
        _fail(run, code=exc.code, step="project", message=exc.message, exit_code=1 if exc.status >= 500 or exc.status == 0 else 3, status="failed")
        return None
    projects = listed.get("projects") if isinstance(listed.get("projects"), list) else []
    found = next((item for item in projects if isinstance(item, dict) and item.get("name") == name), None)
    api_key = None
    project_id = None
    if found is None:
        try:
            status, data = request(
                run.api_url,
                "POST",
                "/v1/projects",
                key=run.account_key,
                transport=transport,
                json_body=(
                    {"name": name, "payee_lightning_address": run.project_lightning}
                    if run.project_lightning
                    else {"name": name}
                ),
            )
            if status == 451:
                _fail(
                    run,
                    code="region_unavailable",
                    step="project",
                    message="Satsgate is not available in this region.",
                    exit_code=3,
                    status="region_unavailable",
                )
                return None
            if status == 409 and data.get("error") == "project_limit":
                _fail(
                    run,
                    code="project_limit",
                    step="project",
                    message=str(data.get("detail") or "This account cannot create another project right now."),
                    exit_code=3,
                    status="project_limit",
                )
                run.error["fix"] = f"{invocation.cli()} project list"
                return None
            created = raise_for_status(status, data, fallback="Could not create the project.")
        except ApiError as exc:
            if exc.code == "payee_in_other_account":
                _fail_payee_taken(run, step="project", lead=exc.message.rstrip())
                return None
            _fail(run, code=exc.code, step="project", message=exc.message, exit_code=3 if exc.status in {401, 403, 409, 451} else 1, status="failed")
            return None
        api_key = created.get("api_key")
        project = created.get("project") if isinstance(created.get("project"), dict) else {}
        project_id = project.get("id")
        from satsgate.machine_store import read_machine
        from satsgate.machines import ensure_installation_key

        machine = read_machine() or run.machine or {}
        machine_id = machine.get("id") if isinstance(machine, dict) else None
        if machine_id:
            inst_status, inst_data = ensure_installation_key(
                run.api_url,
                run.account_key,
                project=name,
                machine_id=int(machine_id),
                copy_config=False,
                reissue_key=True,
                transport=transport,
                project_folder=root,
            )
            if inst_status < 400:
                created_install = inst_data.get("installation") if isinstance(inst_data.get("installation"), dict) else {}
                if created_install.get("id"):
                    run.installation_id = int(created_install["id"])
                if isinstance(inst_data.get("installation_key"), str):
                    api_key = inst_data["installation_key"]
    else:
        project_id = found.get("id")
        if existing_key and existing_key.startswith("sgp_"):
            api_key = existing_key
        else:
            from satsgate.machine_store import read_machine
            from satsgate.machines import ensure_installation_key

            machine = read_machine() or run.machine or {}
            machine_id = machine.get("id") if isinstance(machine, dict) else None
            try:
                status, data = ensure_installation_key(
                    run.api_url,
                    run.account_key,
                    project=name,
                    machine_id=int(machine_id) if machine_id else None,
                    copy_config=True,
                    reissue_key=True,
                    transport=transport,
                    project_folder=root,
                )
                if status >= 400:
                    status, data = request(
                        run.api_url,
                        "POST",
                        f"/v1/projects/{name}/rotate-key",
                        key=run.account_key,
                        transport=transport,
                    )
                created_install = data.get("installation") if isinstance(data.get("installation"), dict) else {}
                if created_install.get("id"):
                    run.installation_id = int(created_install["id"])
                api_key = data.get("installation_key") or data.get("api_key")
                if not api_key:
                    rotated = raise_for_status(status, data, fallback="Could not issue a project key.")
                    api_key = rotated.get("api_key")
            except ApiError as exc:
                _fail(run, code=exc.code, step="project", message=exc.message, exit_code=3, status="failed")
                return None
    if not isinstance(api_key, str) or not api_key.startswith("sgp_"):
        _fail(run, code="bad_api_key", step="project", message="The core did not return a project key.", exit_code=1, status="failed")
        return None
    fingerprint = ""
    try:
        from satsgate_proxy.config import key_fingerprint

        fingerprint = key_fingerprint(run.account_key)
    except Exception:
        fingerprint = ""
    mode = options.mode or run.mode or "proxy"
    account_store.write_project(
        root,
        {
            "name": name,
            "id": project_id,
            "account_fingerprint": fingerprint,
            "modes": [mode],
        },
    )
    account_store.write_project_key(root, api_key)
    account_store.ensure_mode_dir(root, str(mode))
    account_store.register_project(name, root)
    run.api_key = api_key
    run.files[".satsgate/project.json"] = "created"
    run.files[".satsgate/project.env"] = "created"
    return api_key


def _prepare_env(
    run: _Run,
    root: Path,
    console: _Console,
    api_key: str,
    origin_secret: str | None,
    *,
    force_replace: set[str] | None = None,
    extra: dict[str, str] | None = None,
) -> bool:
    path = root / ".env"
    files.refuse_symlink(path)
    updates = {files.API_KEY: api_key}
    if origin_secret is not None:
        updates[files.ORIGIN_SECRET] = origin_secret
    if extra:
        updates.update(extra)
    existing = ""
    created = not path.exists()
    previous_mode = 0o600
    if path.exists():
        existing = files.read_text(path)
        previous_mode = files.mode_of(path)
        # Windows cannot lock a file to the owner (files.permissions_restricted), so it gets no question and no chmod.
        if files.permissions_restricted() and previous_mode & 0o077:
            if "env_is_group_readable" not in run.warnings:
                run.warnings.append("env_is_group_readable")
            if console.human:
                answer = console.ask("Restrict .env to owner-only? [y/N] ")
                if answer.strip().lower() in {"y", "yes"}:
                    previous_mode = 0o600
                    run.warnings.remove("env_is_group_readable")
    replace: set[str] = set(force_replace or ())
    conflicts_first = files.merge_env(existing, updates, replace=replace)[1]
    if conflicts_first:
        if not console.human:
            _fail(
                run,
                code="env_conflict",
                step="write_env",
                message=_env_conflict_message(conflicts_first),
                exit_code=3,
                status="env_conflict",
            )
            return False
        for key in conflicts_first:
            answer = console.ask(f"Replace {key} in .env? [y/N] ")
            if answer.strip().lower() not in {"y", "yes"}:
                _fail(
                    run,
                    code="env_conflict",
                    step="write_env",
                    message=f"{key} in .env differs. It was not changed.",
                    exit_code=3,
                    status="env_conflict",
                )
                return False
            replace.add(key)
    merged, conflicts = files.merge_env(existing, updates, replace=replace)
    if conflicts:
        _fail(run, code="env_conflict", step="write_env", message="A SATSGATE_* value in .env differs.", exit_code=3, status="env_conflict")
        return False
    if merged == existing and not created:
        _mark(run, root, path, "unchanged", restricted=True)
        return True
    mode = 0o600 if created else previous_mode
    ok = files.atomic_write(path, merged, mode=mode)
    state = "created" if created else "updated"
    _mark(run, root, path, state, restricted=ok if created else True)
    if created and not ok:
        run.restricted = False
    return True


def _git_warning(run: _Run, root: Path, console: _Console) -> None:
    if not files.inside_work_tree(root) or files.env_is_ignored(root):
        return
    if "env_not_gitignored" not in run.warnings:
        run.warnings.append("env_not_gitignored")
    if not console.human:
        return
    answer = console.ask("Append .env to .gitignore? [y/N] ")
    if answer.strip().lower() not in {"y", "yes"}:
        return
    path = root / ".gitignore"
    files.refuse_symlink(path)
    current = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = {line.strip() for line in current.splitlines()}
    if ".env" in lines:
        return
    text = current + ("" if current.endswith("\n") or not current else "\n") + ".env\n"
    files.atomic_write(path, text, mode=0o644)
    _mark(run, root, path, "updated" if current else "created", restricted=True)


def _record_config_digest(root: Path, path: Path) -> None:
    if path.name != "satsgate-proxy.yaml" and path.suffix != ".json":
        return
    from satsgate.syncstate import record_digest

    record_digest(root, path)


def _place_file(
    run: _Run,
    root: Path,
    path: Path,
    console: _Console,
    text: str,
    *,
    step: str,
    mode: int = 0o644,
    allow_update_from: str | None = None,
    prices_mode: str | None = None,
) -> Path | None:
    files.refuse_symlink(path)
    if path.exists():
        current = files.read_text(path)
        if current == text:
            _mark(run, root, path, "unchanged", restricted=True)
            _record_config_digest(root, path)
            return path
        if allow_update_from is not None and (
            current == allow_update_from
            or (
                path.name == "docker-compose.satsgate.yml"
                and _normalize_proxy_image_tag(current)
                in {_normalize_proxy_image_tag(allow_update_from), _normalize_proxy_image_tag(text)}
            )
        ):
            files.atomic_write(path, text, mode=mode)
            _mark(run, root, path, "updated", restricted=True)
            _record_config_digest(root, path)
            return path
        if prices_mode:
            prompt = modes.PRICES_EXISTS_PROMPT.format(name=path.name)
            exists_message = modes.PRICES_EXISTS_ERROR.format(name=path.name, mode=prices_mode, alt="my-prices.json")
        else:
            prompt = f"{path.name} exists and will not be overwritten. New path, or empty to stop: "
            exists_message = f"{path.name} already exists and was not overwritten."
        if not console.human:
            _fail(run, code="file_exists", step=step, message=exists_message, exit_code=3, status="file_exists")
            return None
        answer = console.ask(prompt)
        chosen = answer.strip()
        if not chosen:
            _fail(run, code="file_exists", step=step, message=exists_message, exit_code=3, status="file_exists")
            return None
        return _place_file(
            run,
            root,
            Path(chosen) if Path(chosen).is_absolute() else root / chosen,
            console,
            text,
            step=step,
            mode=mode,
            prices_mode=prices_mode,
        )
    files.atomic_write(path, text, mode=mode)
    _mark(run, root, path, "created", restricted=True)
    _record_config_digest(root, path)
    return path


def _validate_yaml(path: Path, api_key: str, origin_secret: str) -> Settings:
    previous = {name: os.environ.get(name) for name in (files.API_KEY, files.ORIGIN_SECRET)}
    os.environ[files.API_KEY] = api_key
    os.environ[files.ORIGIN_SECRET] = origin_secret
    try:
        return load_settings(path)
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _show_headless_usdc(console: _Console, url: str) -> None:
    lines = [
        "No browser on this machine. Copy the link below and open it on your",
        "computer or phone, where your USDC wallet is. Do not share it with",
        "anyone.",
    ]
    if console.ui.rich:
        console._write(console.stdout, console.ui.card("! Connect USDC wallet", lines, tone="yellow"))
        raw = console._raw(console.stdout)
        raw.write("\n")
        painted = console.ui.paint("cyan", url) if console.ui.color else url
        raw.write(painted + "\n\n")
        raw.write("This terminal detects the connection automatically when you finish.\n")
    else:
        console.say(
            "No browser on this machine. Copy the link below and open it on your computer or phone, where your USDC wallet is. Do not share it with anyone."
        )
        console.say("")
        console.stdout.write(url + "\n")
        console.say("")
        console.say("This terminal detects the connection automatically when you finish.")


def _deliver_connect(run: _Run, root: Path, console: _Console, url: str, expires: int) -> None:
    """Human TTY prints the link once. Every other mode writes a 0600 file and does not print it."""
    run.connect_expires = int(expires)
    if console.human and _tty(console.stdout):
        from satsgate.browser import has_local_browser

        if not has_local_browser():
            _show_headless_usdc(console, url)
        else:
            console.say(
                "Open this link in your browser and follow the steps to connect your USDC wallet on Base. "
                "Do not share it with anyone."
            )
            console.say(url)
            answer = console.ask("Open the connect link in a browser? [y/N] ")
            if answer.strip().lower() in {"y", "yes"}:
                import webbrowser

                webbrowser.open(url)
    path = root / ".satsgate" / "connect-link.txt"
    files.refuse_symlink(path)
    ok = files.atomic_write(path, url if url.endswith("\n") else url + "\n", mode=0o600)
    run.connect_file = _rel(root, path)
    _mark(run, root, path, "created", restricted=ok)


def x402_offer_problem(header: str, mode: str = "test") -> tuple[str, str] | None:
    """None when the offer is on the network of `mode` (test: Base Sepolia, live: Base). Empty is missing."""
    if not header:
        return ("x402_offer_missing", "The core returned no USDC offer.")
    try:
        document = json.loads(base64.b64decode(header))
        network = document["accepts"][0]["network"]
    except (ValueError, KeyError, IndexError, TypeError):
        return ("x402_offer_missing", "The core returned no USDC offer.")
    if network != _NETWORKS.get(mode, _NETWORKS["test"]):
        if mode == "live":
            return ("x402_network", "The USDC offer was not on Base.")
        return ("x402_network", "The USDC test offer was not on Base Sepolia.")
    return None


def mcp_probe_body(tool: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {}}}


_MCP_PROBE_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-11-25",
}


def _probe_get(app: Any, route_path: str) -> httpx.Response:
    return _probe_send(app, "GET", probe_path(route_path))


def _probe_post_mcp(app: Any, route_path: str, tool: str) -> httpx.Response:
    return _probe_send(app, "POST", route_path, json_body=mcp_probe_body(tool), headers=_MCP_PROBE_HEADERS)


def _probe_send(
    app: Any, method: str, path: str, *, json_body: Any = None, headers: dict[str, str] | None = None
) -> httpx.Response:
    async def once() -> httpx.Response:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://satsgate-proxy") as client:
                return await client.request(method, path, json=json_body, headers=headers)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(once())
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(once())).result()


def _fail_probe(run: _Run, code: str) -> None:
    """The unpaid check failed. Same codes and sentences for the proxy probe and the in-app challenge."""
    run.test_402 = {"ok": False, "rail_lightning": False, "rail_x402": False, "debited": False}
    message = (
        _PROBE_FIX.get(code)
        or _payee_message(code, run.payee)
        or f"The test 402 failed ({code}). No payment was sent. Run satsgate status to check the account."
    )
    if run.payee_flagged:
        message = "The test 402 failed. No payment was sent. " + _BLOCKED_NEXT_STEP
    _fail(run, code=code, step="test_402", message=message, exit_code=1, status="failed")


def _probe(
    run: _Run,
    settings: Settings,
    proxy_transport: Any,
    sdk_transport: Any,
    route_path: str,
    *,
    mcp_tool: str | None = None,
    price_sats: int = 10,
    resource: str = "route:first",
) -> bool:
    """One unpaid 402 through the in-memory proxy. No verify, no settle, no payment."""
    app = build_app(settings, transport=proxy_transport)
    if mcp_tool is not None:
        return _probe_mcp(run, _probe_post_mcp(app, route_path, mcp_tool), price_sats)
    response = _probe_get(app, route_path)
    challenge = response.headers.get("www-authenticate", "")
    if response.status_code == 402 and challenge.startswith("L402 "):
        amount = response.json().get("amount_sats")
        if int(amount) != price_sats:
            _fail(
                run,
                code="test_402",
                step="test_402",
                message=f"The test challenge was not {price_sats} sats.",
                exit_code=1,
                status="failed",
            )
            return False
        rail_x402 = False
        if run.x402:
            problem = x402_offer_problem(response.headers.get("payment-required", ""), run.usdc_mode or "test")
            if problem is not None:
                code, message = problem
                _fail(run, code=code, step="test_402", message=message, exit_code=1, status="failed")
                return False
            rail_x402 = True
        run.test_402 = {"ok": True, "rail_lightning": True, "rail_x402": rail_x402, "debited": False}
        found = _MACAROON.search(challenge)
        try:
            payment_hash = response.json().get("payment_hash")
        except ValueError:
            payment_hash = None
        if found and isinstance(payment_hash, str):
            run.probe_macaroon = found.group(1)
            run.probe_payment_hash = payment_hash
        return True
    if response.status_code == 502:
        _fail_probe(run, _diagnose(run, settings, sdk_transport, resource, price_sats))
        return False
    _fail(
        run,
        code="test_402",
        step="test_402",
        message=f"The test request returned HTTP {response.status_code}.",
        exit_code=1,
        status="failed",
    )
    return False


_CHANGE_ADDRESS = "satsgate init --lightning-address YOUR_NEW_LIGHTNING_ADDRESS --replace-lightning-address"


def _payee_message(code: str, address: str | None) -> str | None:
    """The test 402 failed on the payee side: say so and give the exact command."""
    who = f"the Lightning Address provider for {address}" if address else "the Lightning Address provider"
    if code == "payee_provider_rate_limited":
        return (
            "! Your wallet provider is limiting requests right now. Your address exists. "
            "Wait a few minutes and run the same command again."
        )
    if code in {"payee_fetch_failed", "lnurl_provider_error", "lnurl_invalid_response"}:
        return (
            f"The test 402 failed: {who} did not respond. No payment was sent. Your setup is saved. "
            f"Check the address with its provider and run satsgate init again, or change it: {_CHANGE_ADDRESS}"
        )
    if code == "payee_destination_rejected" or code == "invoice_rejected" or code.startswith("lnurl_"):
        return (
            f"The test 402 failed: {who} rejected the request or sent an unusable invoice. No payment was sent. "
            f"Your setup is saved. Change the address: {_CHANGE_ADDRESS}"
        )
    return None


def _iso(epoch: int | None) -> str | None:
    """The same instant as an ISO 8601 UTC string, for agents. None when unknown."""
    if not epoch:
        return None
    return datetime.fromtimestamp(int(epoch), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc(epoch: int | None) -> str:
    if not epoch:
        return "an unknown time"
    return datetime.fromtimestamp(int(epoch), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


_BLOCKED_NEXT_STEP = (
    "Paid service is paused for this account: its payout address is blocked. Buyers cannot pay your sites, and credit top-ups are paused. Your credit balance is kept. Next step: contact Satsgate support (see SUPPORT.md in the repository)."
)

_PROBE_FIX = {
    "x402_mainnet_disabled": (
        "The test 402 failed: this Satsgate API does not take real USDC. No payment was sent. "
        "Run satsgate init --usdc=test for Base Sepolia, or satsgate init --usdc=off for Lightning only."
    ),
    "terms_not_accepted": (
        "The test 402 failed: this account cannot charge buyers until you accept the Satsgate terms. "
        "No payment was sent. Run satsgate status --accept-terms."
    ),
    "payee_evm_not_verified": (
        "The test 402 failed: the USDC wallet is not verified. No payment was sent. "
        "Run satsgate init --usdc to get a connect link, or satsgate init --usdc=off for Lightning only."
    ),
}


def _diagnose(run: _Run, settings: Settings, sdk_transport: Any, resource: str, price_sats: int) -> str:
    """Ask the core directly why the proxy got no challenge. Nothing is paid."""
    if run.x402:
        body = {
            "resource": resource,
            "amount_sats": price_sats,
            "x402": True,
            "x402_mode": run.usdc_mode or "test",
            "resource_url": _public_url_from(settings) + "/satsgate-check",
        }
        try:
            with httpx.Client(timeout=_LUD21_TIMEOUT, transport=sdk_transport) as http:
                answer = http.post(
                    f"{settings.core_base_url.rstrip('/')}/v1/paywall/challenge",
                    headers={"X-Api-Key": settings.api_key},
                    json=body,
                )
            data = answer.json() if answer.status_code >= 400 else {}
        except (httpx.HTTPError, ValueError):
            data = {}
        code = data.get("error") if isinstance(data, dict) else None
        if isinstance(code, str) and code:
            return code
    diagnostic = _client(settings.core_base_url, settings.api_key, sdk_transport)
    try:
        try:
            diagnostic.paywall_challenge(resource=resource, amount_sats=price_sats)
            return "paywall_unavailable"
        except SatsgateError as exc:
            return _error_code(exc)
    finally:
        diagnostic.close()


def _public_url_from(settings: Settings) -> str:
    return (settings.public_base or _DEFAULT_PUBLIC_URL).rstrip("/")


def _probe_mcp(run: _Run, response: httpx.Response, price_sats: int) -> bool:
    """The in-band price notice: HTTP 200, a tool result with isError and the Lightning offer."""
    try:
        body = response.json()
    except ValueError:
        body = None
    result = body.get("result") if isinstance(body, dict) else None
    structured = result.get("structuredContent") if isinstance(result, dict) else None
    lightning = structured.get("lightning") if isinstance(structured, dict) else None
    if (
        response.status_code == 200
        and isinstance(structured, dict)
        and structured.get("error") == "payment_required"
        and isinstance(lightning, dict)
    ):
        if lightning.get("amount_sats") != price_sats:
            _fail(
                run,
                code="test_402",
                step="test_402",
                message=f"The test price notice was not {price_sats} sats.",
                exit_code=1,
                status="failed",
            )
            return False
        rail_x402 = bool(run.x402 and structured.get("accepts"))
        if run.x402 and not rail_x402:
            _fail(run, code="x402_offer_missing", step="test_402", message="The core returned no USDC offer.", exit_code=1, status="failed")
            return False
        run.test_402 = {"ok": True, "rail_lightning": True, "rail_x402": rail_x402, "debited": False, "signal": "in_band"}
        macaroon = lightning.get("macaroon")
        payment_hash = lightning.get("payment_hash")
        if isinstance(macaroon, str) and isinstance(payment_hash, str):
            run.probe_macaroon = macaroon
            run.probe_payment_hash = payment_hash
        return True
    code = structured.get("error") if isinstance(structured, dict) else None
    run.test_402 = {"ok": False, "rail_lightning": False, "rail_x402": False, "debited": False, "signal": "in_band"}
    _fail(
        run,
        code=str(code or "test_402"),
        step="test_402",
        message=f"The test tools/call did not return a price notice (HTTP {response.status_code}). No payment was sent.",
        exit_code=1,
        status="failed",
    )
    return False


def _check_lud21(run: _Run, settings: Settings, transport: Any, resource: str = "route:first") -> None:
    """One status read of the unpaid test challenge. It never pays, never debits, and never fails init."""
    state: bool | None = None
    if run.probe_payment_hash and run.probe_macaroon:
        try:
            with httpx.Client(timeout=_LUD21_TIMEOUT, transport=transport) as http:
                response = http.get(
                    f"{settings.core_base_url.rstrip('/')}/v1/paywall/status/{run.probe_payment_hash}",
                    params={"expected_resource": resource, "consume": "false", "charge": "false"},
                    headers={"X-Api-Key": settings.api_key, "Authorization": f"L402 {run.probe_macaroon}"},
                )
            body = response.json()
        except (httpx.HTTPError, ValueError):
            body = None
        if isinstance(body, dict):
            if response.status_code == 200 and body.get("status") == "pending":
                state = True
            elif response.status_code == 401 and body.get("error") == "preimage_required":
                state = False
    run.probe_macaroon = ""
    if state is True:
        run.lud21 = {"supported": True, "detail": _LUD21_YES}
        return
    if state is False:
        run.lud21 = {"supported": False, "detail": _LUD21_NO}
        _warn_once(run, "lud21_not_supported")
        return
    if run.lud21 and run.lud21.get("supported") is not None:
        return  # The check at the address already answered; an unreadable test challenge does not undo it.
    run.lud21 = {"supported": None, "detail": _LUD21_UNKNOWN}
    _warn_once(run, "lud21_not_checked")


def _warn_once(run: _Run, code: str) -> None:
    if code not in run.warnings:
        run.warnings.append(code)


def _wallet_words(result: dict[str, Any]) -> str:
    answer = result.get("answer")
    if isinstance(answer, str) and answer:
        return f'the wallet answered "{answer}"'
    return "the wallet answered 404"


def _not_found_message(address: str, result: dict[str, Any], *, again: bool) -> str:
    tail = (
        "Check the spelling and type it again."
        if again
        else "Check the spelling and pass the right address with --lightning-address."
    )
    return f"{address} does not exist ({_wallet_words(result)}). {tail}"


def _unreachable_message(address: str, *, again: bool) -> str:
    domain = address.partition("@")[2]
    if again:
        return f"{domain} did not respond. Try again in a minute, or type another address."
    return f"{domain} did not respond. Try again in a minute, or pass another address with --lightning-address."


def _rate_message(result: dict[str, Any]) -> str:
    answer = result.get("answer")
    quote = f' ("{answer}")' if isinstance(answer, str) and answer else ""
    exists = "Your address exists. " if result.get("exists") else ""
    return f"Your wallet provider is limiting requests right now{quote}. {exists}Wait a few minutes and run the same command again."


def _address_blocks(result: dict[str, Any], address: str, stored: str, last_check: str) -> bool:
    """address_not_found always. unreachable and rate_limited only for a new or changed address."""
    reason = result.get("reason")
    if reason == "address_not_found":
        return True
    if reason in {"unreachable", "rate_limited"} and not _address_is_saved(address, stored, last_check):
        return True
    return False


def _stop_address(run: _Run, options: InitOptions, result: dict[str, Any], address: str, *, human: bool) -> None:
    """The three probe results that stop. No lud21 object and no lud21_checked event."""
    reason = result.get("reason")
    if reason == "address_not_found":
        fix = _address_fix(options, human=human)
        if options.replace_lightning_address and "--replace-lightning-address" not in fix:
            fix += " --replace-lightning-address"
        _fail(
            run,
            code="lightning_address_not_found",
            step="validate",
            message=_not_found_message(address, result, again=False),
            exit_code=2,
            status="usage",
        )
        run.fix = fix
        return
    if reason == "rate_limited":
        _fail(
            run,
            code="provider_rate_limited",
            step="validate",
            message=_rate_message(result),
            exit_code=1,
            status="failed",
        )
        seconds = result.get("retry_after_seconds")
        if isinstance(seconds, int) and not isinstance(seconds, bool):
            run.error["retry_after_seconds"] = seconds
        run.fix = _rerun(options, human=human, usdc=options.usdc, accept_terms=options.accept_terms)
        return
    _fail(
        run,
        code="lightning_address_unreachable",
        step="validate",
        message=_unreachable_message(address, again=False),
        exit_code=1,
        status="failed",
    )
    run.fix = _rerun(options, human=human, usdc=options.usdc, accept_terms=options.accept_terms)


def _last_check_data(root: Path | None) -> dict[str, Any]:
    if root is None:
        return {}
    path = root / ".satsgate" / _LAST_CHECK
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _accepted_non_lud21(root: Path | None, address: str, stored: str) -> bool:
    """The saved address was already accepted without LUD-21, so a re-run does not ask again."""
    if not stored or not _same_address(address, stored):
        return False
    data = _last_check_data(root)
    saved = data.get("lightning_address")
    return data.get("lud21") is False and isinstance(saved, str) and _same_address(saved, address)


def _confirm_new_address(console: _Console, address: str) -> bool:
    """Facts only. Empty and anything other than yes means no."""
    console.say(f"! Payments go straight to {address}. Satsgate never holds them,")
    answer = console.ask("  so a payment to a wrong address cannot be undone. Is this exactly your address? [y/N] ")
    return answer.strip().lower() in {"y", "yes"}


def _stop_address_choice(run: _Run, console: _Console) -> None:
    run.exit_code = 0
    run.status = "stopped"
    run.focused = "stopped"
    if console.human:
        console.say("Stopped. Nothing was changed.")


def _show_lud21_line(run: _Run, console: _Console, *, supported: bool) -> None:
    line = _LUD21_LINE_YES if supported else _LUD21_LINE_NO
    if run.lud21_shown == line:
        return
    if supported:
        console.step(line)
    else:
        console.say(line)
    run.lud21_shown = line


def _lud21_at_address(
    run: _Run,
    console: _Console,
    options: InitOptions,
    address: str,
    transport: Any,
    *,
    stored: str = "",
    last_check: str = "",
    root: Path | None = None,
) -> str | None:
    """The LUD-21 check when the address is typed, before any account or route. Returns the address to use.

    A person sees the answer at once and can type another address. An agent gets a `lud21_checked` event.
    None: this run already stopped (the address does not exist, or a new address got no answer or a rate limit).
    For the address already saved, a provider that does not answer is not a stop."""
    failed = 0
    offers = 0
    confirms = 0

    def accept(current: str) -> str | None:
        """Confirm a new or changed address in human mode. None stops. The same string means ask again."""
        nonlocal confirms, address
        force = run.focused == "address"
        needs = console.human and not _same_address(current, stored) and (force or not console.address_from_flag)
        if not needs:
            return current
        if _confirm_new_address(console, current):
            return current
        confirms += 1
        if confirms >= _MAX_ADDRESS_RETRIES:
            _stop_address_choice(run, console)
            return None
        new = _ask_address(console, "Lightning Address: ", "")
        if not new:
            _stop_address_choice(run, console)
            return None
        if not looks_like_lightning_address(new):
            console.say("That is not a user@domain name. Nothing was changed.")
            _stop_address_choice(run, console)
            return None
        address = new
        return ""

    while True:
        result = lud21_flow.probe(address, transport=_lnurl_transport(transport))
        if _address_blocks(result, address, stored, last_check):
            failed += 1
            reason = result.get("reason")
            if console.human and reason == "rate_limited":
                console.say("! " + _rate_message(result))
            elif console.human and reason != "rate_limited" and failed < _MAX_ADDRESS_RETRIES:
                if reason == "address_not_found":
                    console.say("\u2717 " + _not_found_message(address, result, again=True))
                else:
                    console.say("! " + _unreachable_message(address, again=True))
                new = _ask_address(console, "Lightning Address: ", "")
                if not new:
                    _stop_address(run, options, result, address, human=True)
                    return None
                if not looks_like_lightning_address(new):
                    return new
                address = new
                continue
            _stop_address(run, options, result, address, human=console.human)
            return None
        state = result["supported"]
        for code in ("lud21_not_supported", "lud21_not_checked"):
            if code in run.warnings:
                run.warnings.remove(code)
        if state is None:
            run.lud21 = None
            if options.mode == "gate":
                run.lud21 = {"supported": None, "detail": _LUD21_UNKNOWN, "checked": "at_address", "reason": result["reason"]}
                _warn_once(run, "lud21_not_checked")
            chosen = accept(address)
            if chosen == "":
                continue
            return chosen
        detail = _LUD21_YES if state else _LUD21_NO
        run.lud21 = {"supported": state, "detail": detail, "checked": "at_address"}
        if not state:
            _warn_once(run, "lud21_not_supported")
        event = {"event": "lud21_checked", "lightning_address": address, "supported": state, "detail": detail}
        run.events.append(event)
        if not console.human:
            console.stderr.write(json.dumps(event) + "\n")
            console.stderr.flush()
            return address
        if state:
            _show_lud21_line(run, console, supported=True)
            run.lud21_offered = False  # a later "no" from the core about this address still gets the offer
            chosen = accept(address)
            if chosen == "":
                continue
            return chosen
        _show_lud21_line(run, console, supported=False)
        run.lud21_offered = True
        if _accepted_non_lud21(root, address, stored):
            chosen = accept(address)
            if chosen == "":
                continue
            return chosen
        # Three offers, as in 0.16.0. This counter is not the not-found retry count.
        if offers >= _MAX_ADDRESS_RETRIES:
            chosen = accept(address)
            if chosen == "":
                continue
            return chosen
        answer = console.ask("Try another Lightning Address? [y/N] ")
        if answer.strip().lower() not in {"y", "yes"}:
            chosen = accept(address)
            if chosen == "":
                continue
            return chosen
        new = normalize_address(console.ask("Lightning Address: "))
        if not looks_like_lightning_address(new):
            console.say("That is not a user@domain name. The current address stays.")
            chosen = accept(address)
            if chosen == "":
                continue
            return chosen
        offers += 1
        address = new


@dataclass
class _Existing:
    """What is already at the YAML path. `own`: a table init wrote, unedited. `legacy`: the 0.2-0.4 file."""

    state: str = "none"
    kind: str | None = None
    table: price_table.Catalog | None = None
    legacy_mode: str = "off"
    upstream: str | None = None
    public_base: str | None = None
    path: str | None = None
    tools: tuple[tuple[str, int], ...] | None = None


def _existing_yaml(root: Path, options: InitOptions, api_url: str) -> _Existing:
    path = _yaml_path(root, options)
    if not path.exists() or path.is_symlink():
        return _Existing()
    text = files.read_text(path)
    try:
        data = yaml.safe_load(text)
        if not isinstance(data, dict):
            return _Existing(state="foreign")
        core = data.get("core") if isinstance(data.get("core"), dict) else {}
        if core.get("base_url") != api_url:
            return _Existing(state="foreign")
        upstream = (data.get("upstream") or {}).get("base_url")
        public_base = (data.get("server") or {}).get("public_base")
        if price_table.owned(text):
            table = price_table.from_yaml(data)
            if table is None:
                return _Existing(state="foreign")
            public_base_text = str(public_base or "").strip()
            x402_on = any(isinstance(route, dict) and route.get("x402") for route in (data.get("routes") or []))
            if x402_on and not public_base_text:
                mode = "test" if table.usdc == "test" else "live"
                table.usdc = mode
                table.usdc_pending = True
            route = data["routes"][0]
            return _Existing(
                state="own",
                kind=table.kind,
                table=table,
                upstream=upstream,
                public_base=public_base,
                path=route.get("path") if table.kind == "mcp" else None,
            )
        return _legacy(text, data, options, api_url, upstream, public_base)
    except (yaml.YAMLError, AttributeError, KeyError, TypeError, ValueError):
        return _Existing(state="foreign")


def _legacy(
    text: str, data: dict, options: InitOptions, api_url: str, upstream: object, public_base: object
) -> _Existing:
    routes = data.get("routes")
    if not isinstance(routes, list) or len(routes) != 1 or not isinstance(routes[0], dict):
        return _Existing(state="foreign")
    route = routes[0]
    kind = "mcp" if isinstance(route.get("mcp"), dict) else "api"
    if options.upstream is not None and options.upstream != upstream:
        return _Existing(state="foreign")
    if kind == "api" and options.path is not None and options.path != route.get("path"):
        return _Existing(state="foreign")
    mode = str(route.get("x402_mode") or "test") if route.get("x402") else "off"
    tools = None
    if kind == "mcp":
        tools = tuple((str(name), int(value["price_sats"])) for name, value in (route["mcp"].get("tools") or {}).items())
    expected = render_yaml(
        api_url=api_url,
        upstream=str(upstream),
        route_path=str(route.get("path")),
        x402=mode != "off",
        public_base=str(public_base or _DEFAULT_PUBLIC_URL),
        config=options.yaml_out or "satsgate-proxy.yaml",
        mcp_tools=tools,
        x402_mode=mode if mode != "off" else "test",
    )
    if expected != text:
        return _Existing(state="foreign")
    return _Existing(
        state="legacy",
        kind=kind,
        legacy_mode=mode,
        upstream=str(upstream),
        public_base=str(public_base) if public_base else None,
        path=str(route.get("path")),
        tools=tools,
    )


def _edited_data(root: Path, options: InitOptions) -> dict:
    try:
        data = yaml.safe_load(files.read_text(_yaml_path(root, options)))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _edited_kind(root: Path, options: InitOptions) -> str:
    routes = _edited_data(root, options).get("routes")
    if isinstance(routes, list) and any(isinstance(r, dict) and isinstance(r.get("mcp"), dict) for r in routes):
        return "mcp"
    return options.kind or "api"


def _edited_yaml_problem(root: Path, options: InitOptions, name: str) -> str | None:
    """None when this run can leave the edited YAML alone. Otherwise the message, with what to paste."""
    data = _edited_data(root, options)
    if not isinstance(data.get("upstream"), dict) or not isinstance(data.get("routes"), list):
        # Not a proxy config (another tool's file, or unreadable): never build on it.
        return _foreign_message(name)
    upstream = (data.get("upstream") or {}).get("base_url") if isinstance(data.get("upstream"), dict) else None
    wanted: list[str] = []
    for target, sats in _all_prices(options):
        if str(target).startswith("/") and sats == "free":
            wanted.append(f'free route {target}: add the line - "{target}" under free_paths:')
        elif str(target).startswith("/"):
            wanted.append(
                f'route {target}: add these lines under routes:, above the "/**" route: '
                f'- name: {str(target).strip("/").replace("/", "-").replace("*", "x") or "root"} / '
                f'methods: [GET, POST, PUT, PATCH, DELETE] / path: "{target}" / price_sats: {sats} / access: per_request / scope: route'
            )
        else:
            price = "free" if sats == "free" else f"price_sats: {sats}"
            wanted.append(f"tool {target}: add {target}: with {price} under tools: in the mcp: block")
    if options.usdc is not None or options.want_usdc:
        wanted.append("USDC: connect the wallet first, then set x402: true and x402_mode: live (or test) on each route and server.public_base to your public URL")
    if options.upstream is not None and upstream is not None and options.upstream.rstrip("/") != str(upstream).rstrip("/"):
        wanted.append(f"upstream: set upstream.base_url to {options.upstream}")
    if options.public_url is not None:
        wanted.append(f"public URL: set server.public_base to {options.public_url}")
    if options.path is not None or options.redetect or options.mcp_path != "/mcp":
        wanted.append("--path, --redetect, and --mcp-path rewrite the file, so they need it moved aside")
    if not wanted:
        return None
    return (
        f"{name} was edited by hand, so init does not change it. Nothing else was changed either. "
        + "This run needs it changed. Edit it yourself: " + "; ".join(wanted) + ". Then restart the proxy. "
        f"Or move it aside (mv {name} {name}.bak) and run the same command again: init writes a new one, the keys are reused, "
        "and manual edits to the YAML are lost."
    )


def _env_conflict_message(keys: list[str]) -> str:
    """Name the differing keys and the exact way out for each kind."""
    text = f"{', '.join(keys)} in .env differs. It was not changed."
    if files.API_KEY in keys:
        text += " Run satsgate init --replace-api-key to replace SATSGATE_API_KEY."
    others = [key for key in keys if key != files.API_KEY]
    if others:
        text += (
            f" To let init write {', '.join(others)}, remove that line from .env and run satsgate init again"
            " (a new SATSGATE_ORIGIN_SECRET must also go to your server)."
            if others == ["SATSGATE_ORIGIN_SECRET"]
            else f" To let init write {', '.join(others)}, remove those lines from .env and run satsgate init again."
        )
    return text


def _env_key_ok(run: _Run, root: Path, console: _Console, options: InitOptions, api_url: str, transport: Any) -> bool:
    """Called when .satsgate/account.env is missing, before an account is opened.

    A SATSGATE_API_KEY in .env that this API refuses stops here (as before). One that works belongs to an account
    this folder cannot manage: init asks (a person) or stops with a way out (an agent). It never opens an account
    and keeps that key in silence.
    """
    env_path = root / ".env"
    if not env_path.exists() or env_path.is_symlink():
        return True
    current = files.parse_env(files.read_text(env_path)).get(files.API_KEY) or None
    if not current:
        return True
    if options.replace_api_key:
        return True  # _resolve_api_key gives this account its own key if the one in .env is another account's
    owner: dict | None = None
    if current.startswith("sgp_"):
        from satsgate.coreapi import request

        status, payload = request(api_url, "GET", "/v1/project", key=current, transport=transport)
        if status == 200:
            client_id = payload.get("client_id")
            if not client_id:
                try:
                    saved = account_store.read_account_key()
                except files.FileRefusal:
                    saved = None
                if saved:
                    info = _lookup_client(api_url, saved, transport) or {}
                    client_id = info.get("client_id")
            owner = {"client_id": client_id}
        elif status not in {401, 403}:
            return True
    else:
        probe = _client(api_url, current, transport)
        try:
            owner = probe.balance()
        except SatsgateError as exc:
            if exc.status_code not in {401, 403}:
                return True
        finally:
            probe.close()
    if owner is not None:
        client_id = int(owner.get("client_id") or 0)
        what = (
            f"SATSGATE_API_KEY in .env belongs to Satsgate account {client_id}, but ~/.satsgate/account.env is not in the user folder, "
            "so init cannot manage that account."
        )
        kept = (
            "No account was opened and nothing was changed. "
            "To keep that account, restore its account key (the sg_ key that was in ~/.satsgate/account.env) as SATSGATE_ACCOUNT_KEY=... in ~/.satsgate/account.env and run the same command again."
        )
        if console.human:
            message = f"{kept} To open a new account and replace the key in .env, run:"
            console.step(f"Account: {what}")
            answer = console.ask("Open a NEW account and replace SATSGATE_API_KEY in .env with a key for it? [y/N] ")
            if answer.strip().lower() in {"y", "yes"}:
                options.replace_api_key = True
                return True
        else:
            message = f"{what} {kept} Or open a new account and replace the key in .env: run the command in fix."
        _fail(run, code="account_key_missing", step="read_account", message=message, exit_code=3, status="account_key_missing")
        run.error["account_id"] = client_id
        run.fix = _rerun(options, human=console.human, usdc=options.usdc, accept_terms=options.accept_terms) + " --replace-api-key"
        return False
    if console.human:
        answer = console.ask("SATSGATE_API_KEY in .env does not work with this API. Replace it with a new key? [y/N] ")
        if answer.strip().lower() in {"y", "yes"}:
            options.replace_api_key = True
            return True
    _fail(
        run,
        code="env_conflict",
        step="write_env",
        message="SATSGATE_API_KEY in .env does not work with this API. No account was opened and nothing was changed. "
        "Run satsgate init --replace-api-key to replace it, or remove that line from .env.",
        exit_code=3,
        status="env_conflict",
    )
    return False


def _terms_event(run: _Run, options: InitOptions, console: _Console, point: str) -> None:
    """The terms are still not accepted at this point. An agent gets a machine-readable event; init goes on."""
    terms = run.terms or {}
    command = _rerun(options, human=console.human, accept_terms=True)
    if terms.get("can_charge") and terms.get("grace_until"):
        effect = f"{terms_flow.grace_sentence(terms['grace_until'])} Accept before then to keep charging."
    else:
        effect = "Nothing is charged until the owner accepts."
    event = {
        "event": "action_required",
        "reason": "terms_not_accepted",
        "point": point,
        "terms_version": terms.get("version"),
        "terms_url": run.terms_url or terms_flow.DEFAULT_URL,
        "detail": f"The Satsgate terms (version {terms.get('version')}) are not accepted. {effect} Read them, then add --accept-terms.",
        "command": command,
        "will_ask_again": point == "after_account",
    }
    run.events.append(event)
    if console.human:
        if point == "after_account":
            later = "before your site is created" if options.mode == "gate" else "before the check"
            console.say(f"Not accepted yet. Setup goes on, and you will be asked once more {later}.")
    else:
        console.stderr.write(json.dumps(event) + "\n")
        console.stderr.flush()


def _terms_point(
    run: _Run, options: InitOptions, console: _Console, peeked: dict, transport: Any, api_url: str, point: str
) -> None:
    """One of the two places init asks for the terms: right after the account (after_account) and again before the
    first thing that charges or creates (before_check, or before_site on the hosted gate)."""
    if run.terms is not None and run.terms.get("accepted"):
        return
    run.terms = terms_flow.settle(
        peeked,
        api_url=api_url,
        key=run.account_key,
        transport=transport,
        accept=options.accept_terms,
        ask=console.ask if console.human else None,
        say=console.say if console.human else None,
        warnings=run.warnings,
        again=point != "after_account",
    )
    if run.terms is not None and not run.terms.get("accepted"):
        _terms_event(run, options, console, point)


def _check_ok_text(price: Any, tool: bool, *, mode: str = "proxy") -> str:
    if tool:
        text = (
            f"Check OK: your Lightning Address works and an unpaid tool call got the {price} sats 402 "
            "(the in-band payment notice of MCP). Nothing was paid."
        )
    else:
        text = f"Check OK: your Lightning Address works and an unpaid request got the {price} sats 402. Nothing was paid."
    if mode in {"protect", "sdk"}:
        action = "tool call" if tool else "request"
        text += f" Your app was not checked from here; start it and make one unpaid {action}."
    return text


def _finish_kept_edited(
    run: _Run, options: InitOptions, console: _Console, root: Path, peeked: dict, transport: Any, existing: _Existing
) -> None:
    """The YAML was edited by hand: it stays as it is. Account, address, .env, terms, and snippets are done."""
    yaml_path = _yaml_path(root, options)
    _mark(run, root, yaml_path, "unchanged", restricted=True)
    console.step(f"Prices: {yaml_path.name} was edited by hand and is kept as it is.")
    _terms_point(run, options, console, peeked, transport, run.api_url, "before_check")
    run.warnings.append("config_kept_edited")
    if not _copy_snippets(run, root, console, options.framework or "none"):
        return
    if options.docker:
        compose = _place_file(
            run,
            root,
            root / "docker-compose.satsgate.yml",
            console,
            render_compose(yaml_path, root),
            step="write_compose",
            allow_update_from=render_compose(yaml_path, root, include_restart=False),
        )
        if compose is None:
            return
    if not (options.target == "fly" and run.terms is not None and not run.terms.get("can_charge")):
        if not _attach_fly_proxy(run, options, root, None):
            return
    _fill_next_steps(run, options, None, existing)
    # A person gets the exact command in "Action needed" and in the last line; the core text names other ways.
    if run.terms and run.terms.get("next_step") and not console.human:
        run.next_steps.insert(0, str(run.terms["next_step"]))
    if run.terms is not None and not run.terms["can_charge"]:
        run.status = "terms_required"
    _fill_actions(run, options, human=console.human)
    _finish_success(run, console)


def _foreign_message(name: str) -> str:
    return (
        f"{name} already exists and was not overwritten. It was edited by hand or written by another tool. "
        f"Keep it and start the proxy with it, or move it aside (mv {name} {name}.bak) and run satsgate init again. "
        "The keys are reused."
    )


def _block_snippets(run: _Run, root: Path, framework: str) -> bool:
    """Refuse a foreign snippet before an account or a key is created."""
    for dest_name, source_name in _SNIPPETS.get(framework, ()):
        path = root / dest_name
        if not path.exists() or path.is_symlink():
            continue
        expected = (resource_files("satsgate") / "snippets" / source_name).read_text(encoding="utf-8")
        if files.read_text(path) != expected:
            _fail(
                run,
                code="file_exists",
                step="snippet",
                message=f"{path.name} already exists and was not overwritten. Move it aside, or leave out --framework.",
                exit_code=3,
                status="file_exists",
            )
            return False
    return True


_CF_UPSTREAM_PROMPT = (
    "Where does your API run while you set this up? Press Enter to skip. (for example http://127.0.0.1:8000)"
)


def _prices_already_listed(root: Path, options: InitOptions) -> bool:
    """True when the saved prices file already lists routes, so a re-run does not detect again."""
    _loaded, raw, _problem = modes.load_prices(root, options.prices_out)
    if not isinstance(raw, dict):
        return False
    try:
        table = price_table.from_prices(raw)
    except (TypeError, ValueError):
        return False
    return _has_listed_rows(table)


def _ask_cloudflare_upstream(console: _Console, options: InitOptions, root: Path) -> None:
    """A person on Cloudflare can point at the API. Enter skips. Agents are not asked.

    A re-run that already has listed routes, and is not `--redetect`, does not read the API again, so it does not ask.
    """
    if options.target != "cloudflare" or not console.human or options.upstream:
        return
    if not options.redetect and _prices_already_listed(root, options):
        return
    for _attempt in range(3):
        typed = console.ask(_CF_UPSTREAM_PROMPT).strip()
        if not typed:
            return
        try:
            options.upstream = _http_base(typed, "upstream.base_url")
        except ConfigError as exc:
            console.say(str(exc))
            continue
        return


def _fresh_backup_name(path: Path) -> str:
    first = path.name + ".bak"
    if not (path.parent / first).exists():
        return first
    index = 1
    while (path.parent / f"{path.name}.bak.{index}").exists():
        index += 1
    return f"{path.name}.bak.{index}"


def _backup_local_yaml_for_fly(
    run: _Run, console: _Console, root: Path, path: Path, existing: _Existing, options: InitOptions, new_text: str
) -> None:
    """Copy an init-owned local proxy config before Fly replaces it. Never overwrite a backup."""
    if run.config_backup or options.target != "fly" or (options.mode or run.mode) != "proxy":
        return
    if existing.state != "own":
        return
    saved = existing.upstream or ""
    if not saved or fly_deploy.upstream_reachable(str(saved)):
        return
    if not path.exists() or path.is_symlink():
        return
    try:
        current = files.read_text(path)
    except files.FileRefusal:
        return
    if current == new_text:
        return
    name = _fresh_backup_name(path)
    dest = path.parent / name
    dest.write_bytes(path.read_bytes())
    _mark(run, root, dest, "created", restricted=True)
    run.config_backup = name
    notice = f"Backed up the existing {path.name} to {name} and updated it for Fly."
    run.warnings.append(f"local_config_replaced: {notice}")
    if console.human:
        console.step(notice + " To use the local setup again, restore the backup.")


def _write_yaml(run: _Run, root: Path, path: Path, text: str) -> Path:
    """Write a YAML this run owns: new, or one init wrote and nobody edited."""
    files.refuse_symlink(path)
    if path.exists():
        if files.read_text(path) == text:
            _mark(run, root, path, "unchanged", restricted=True)
            return path
        files.atomic_write(path, text, mode=0o644)
        _mark(run, root, path, "updated", restricted=True)
        from satsgate.syncstate import record_digest

        record_digest(root, path)
        return path
    files.atomic_write(path, text, mode=0o644)
    _mark(run, root, path, "created", restricted=True)
    from satsgate.syncstate import record_digest

    record_digest(root, path)
    return path


def _copy_snippets(run: _Run, root: Path, console: _Console, framework: str) -> bool:
    pairs = _SNIPPETS.get(framework, ())
    planned: list[tuple[Path, str]] = []
    for dest_name, source_name in pairs:
        text = (resource_files("satsgate") / "snippets" / source_name).read_text(encoding="utf-8")
        planned.append((root / dest_name, text))
    for path, text in planned:
        if path.is_symlink():
            _fail(run, code="symlink_refused", step="snippet", message=f"{path.name} is a symlink.", exit_code=3, status="symlink_refused")
            return False
        if path.exists() and files.read_text(path) != text:
            _fail(
                run,
                code="file_exists",
                step="snippet",
                message=f"{path.name} already exists and was not overwritten.",
                exit_code=3,
                status="file_exists",
            )
            return False
    for path, text in planned:
        if _place_file(run, root, path, console, text, step="snippet") is None:
            return False
    return True


def _usdc_request(run: _Run, options: InitOptions) -> tuple[bool, str | None]:
    """The USDC choice from the flags: live, test, off, or None. `--want-usdc` is the old name of test."""
    usdc = options.usdc
    if usdc is not None and usdc not in {"live", "test", "off"}:
        _fail(run, code="bad_usdc", step="validate", message="--usdc takes live, test, or off. Example: --usdc=test.", exit_code=2, status="usage")
        return False, None
    if options.want_usdc:
        if usdc not in {None, "test"}:
            _fail(
                run,
                code="bad_usdc",
                step="validate",
                message=f"--want-usdc means --usdc=test, and --usdc={usdc} was also passed. Keep one of them.",
                exit_code=2,
                status="usage",
            )
            return False, None
        if "want_usdc_renamed" not in run.warnings:
            run.warnings.append("want_usdc_renamed")
        return True, "test"
    return True, usdc


def _wait_for_wallet(
    console: _Console,
    client: SatsgateClient,
    expires: int,
    run: _Run | None = None,
    *,
    retry_command: str = "satsgate init --usdc",
    connected_message: str = "Wallet connected. USDC is on.",
) -> bool:
    """Poll the wallet check while the person connects. Enter continues without USDC."""
    seconds = max(0.0, min(float(_CONNECT_WAIT_SECONDS), float(expires) - time.time()))
    limit = time.monotonic() + seconds
    console.say("Waiting for the wallet. This continues by itself once it is connected. Press Enter to go on without USDC.")
    holder = console.read_in_background()
    while time.monotonic() < limit:
        if holder["done"].wait(timeout=_CONNECT_POLL_SECONDS):
            console.take(holder)
            console.say(
                "Going on without USDC for now. After you connect the wallet with the saved link, run "
                f"{retry_command}."
            )
            return False
        try:
            body = client.get_client()
        except SatsgateError:
            continue
        if body.get("payee_flagged"):
            if run is not None:
                run.payee_flagged = True
            console.say(_BLOCKED_NEXT_STEP)
            # A listed address is not saved. The wait ends so the next-steps
            # block can say paid service is paused; USDC is not connected.
            return False
        if body.get("payee_evm_verified"):
            console.say(connected_message)
            return True
    console.say(
        "The wallet was not connected in time. Going on without USDC. To add it later, run "
        f"{retry_command}."
    )
    return False


def _rerun_command(options: InitOptions, usdc: str) -> str:
    return _rerun(options, human=False, usdc=usdc)


def _decide_usdc(
    run: _Run,
    root: Path,
    console: _Console,
    client: SatsgateClient,
    options: InitOptions,
    request: str | None,
    current: str,
    *,
    automatic: bool,
) -> str | None:
    """Return the USDC mode for this config (live, test, off), or None on a failure already recorded.

    `current` is the mode of a kept config. `automatic` allows turning USDC on with no flag (new or own tables).
    """
    if request is not None:
        desired = request
    elif current != "off":
        desired = current
    elif automatic and run.evm_verified:
        desired = "live"
    else:
        desired = "off"
    if desired == "off" and request is None and automatic and console.human and not run.evm_verified:
        console.step("USDC: buyers can also pay in USDC on Base, straight to your own wallet. Lightning works without it.")
        answer = console.ask(
            "Also accept USDC on Base? You need to connect a wallet (about 2 minutes). "
            "The price table below can turn it on or off with u. [y/N] "
        )
        if answer.strip().lower() in {"y", "yes"}:
            desired = "live"
    if desired == "off" or run.evm_verified:
        return desired
    try:
        link = client.create_connect_link()
    except SatsgateError as exc:
        _fail(
            run,
            code=_error_code(exc),
            step="connect",
            message=f"{exc} The connect link could not be made. Run satsgate init --usdc=off to go on with Lightning only.",
            exit_code=1,
            status="failed",
        )
        return None
    _deliver_connect(run, root, console, str(link["connect_url"]), int(link["expires_at"]))
    if console.human:
        if run.connect_file:
            console.say(f"The link is also saved in {run.connect_file} (only you can read it) until it expires at {_utc(run.connect_expires)}.")
        if _wait_for_wallet(console, client, int(link["expires_at"]), run=run):
            run.evm_verified = True
            return desired
    run.usdc_status = "pending"
    run.usdc_mode = desired
    return "off"


_LISTEN_LOCAL = (
    "The proxy listens on 127.0.0.1:8080. Put your public domain in front of it so buyers can reach it. Guide: "
    "https://github.com/Mike-io-hash/satsgate/blob/main/docs/deploy-anywhere.md"
)
_LISTEN_DOCKER = (
    "The proxy listens on port 8080 on this machine. Put your public domain in front of it so buyers can reach it. Guide: "
    "https://github.com/Mike-io-hash/satsgate/blob/main/docs/deploy-anywhere.md"
)


def _fill_next_steps(run: _Run, options: InitOptions, table: price_table.Catalog | None, existing: _Existing) -> None:
    config = options.yaml_out or "satsgate-proxy.yaml"
    run.start_command = DOCKER_COMMAND if options.docker else start_command(config)
    steps: list[str] = []
    groups: list[str] = []

    def add(text: str, group: str) -> None:
        steps.append(text)
        groups.append(group)

    if run.on_fly:
        add("Deploy to Fly: run target.commands in order, then target.check.", "start")
    else:
        add(f"Start the proxy: {run.start_command}", "start")
        if run.mode == "proxy" and options.target != "cloudflare":
            add(_LISTEN_DOCKER if options.docker else _LISTEN_LOCAL, "start")
            if not run.on_fly:
                if run.kind == "mcp":
                    add(
                        "The proxy is the charging process in front of your MCP server. Run it wherever your MCP server runs: "
                        "as a background service on your server, or in its own terminal window while you test. Saved changes apply while it runs.",
                        "start",
                    )
                else:
                    add(
                        "The proxy is the charging process in front of your API. Run it wherever your API runs: "
                        "as a background service on your server, or in its own terminal window while you test. Saved changes apply while it runs.",
                        "start",
                    )
    if "env_not_gitignored" in run.warnings:
        add("Add .env to .gitignore so the keys are not committed: echo .env >> .gitignore", "start")
    if run.lud21 and run.lud21.get("supported") is False:
        add(guide.guide_step("init", replace=True), "start")
    if run.kept_edited:
        add(
            f"{config} was edited by hand, so init kept it as it is and did not run the 402 check. "
            "Restart the proxy after an edit, then run satsgate status --check-address.",
            "start",
        )
    elif table is not None:
        summary = _price_summary(table, options)
        if run.on_fly:
            summary = summary.replace("restart the proxy.", "saved prices apply while the current proxy is running.")
            if "saved prices apply" not in summary:
                summary += " With the current version and project key, saved prices apply live. Redeploy with fly deploy --ha=false only for an older version or a manual file edit."
        add(summary, "info")
    elif existing.state == "legacy":
        add(
            f"{config} was written by an earlier satsgate and is kept as it is. For the price table "
            f"(every path at 10 sats, free /health and /docs, your routes listed), move it aside "
            f"(mv {config} {config}.bak) and run satsgate init again. The keys are reused.",
            "start",
        )
    framework = options.framework or "none"
    if framework == "none" and run.on_fly and fly_deploy.upstream_is_public(options.upstream):
        add(
            f"Protect the origin: {options.upstream} is public, so a request that skips the proxy is not charged. "
            "In this folder run satsgate init --framework fastapi (or express, nginx) to copy a check that refuses it, "
            "and give your server SATSGATE_ORIGIN_SECRET from .env.",
            "start",
        )
    elif framework == "none":
        add(
            "Protect the origin: requests that skip the proxy are not charged. Run satsgate init --framework fastapi "
            "(or express, nginx) to copy a check that refuses them, and give your server SATSGATE_ORIGIN_SECRET from .env.",
            "start",
        )
    else:
        copied = ", ".join(name for name, _source in _SNIPPETS[framework])
        add(
            f"Protect the origin: {copied} was copied next to the config. Use it in your server so requests that skip "
            "the proxy are refused, and give the server SATSGATE_ORIGIN_SECRET from .env "
            f"(for example {modes._python_start('uvicorn app:app')} --env-file .env, which needs pip install python-dotenv).",
            "start",
        )
    if not run.on_fly:
        add(
            "Behind Caddy: the packaged Caddy snippet forwards requests but does not check the proxy signature. "
            "Pair it with one of the checks above.",
            "optional",
        )
    elif run.mode == "proxy":
        add(f"To try it on this machine first: {start_command(config)}", "start")
    if options.kind != "mcp":
        add(
            "A FastAPI or Starlette app can skip the proxy: put @paid(sats=10) under the route decorator of "
            "each priced route and add app = protect(app). Both come from satsgate. protect reads "
            f"SATSGATE_API_KEY from the environment or from ./.env: start the app from this folder, for example {modes._python_start('uvicorn app:app')}.",
            "optional",
        )
    else:
        add(
            "An MCP Python server (MCPServer in mcp 2.x, FastMCP in mcp 1.x) can charge a tool in process, with no proxy: "
            "put @paid_tool(sats=10) under @mcp.tool() and add app = protect(mcp.streamable_http_app()). "
            "Both come from satsgate. Unmarked tools stay free. protect reads SATSGATE_API_KEY from the environment "
            f"or from ./.env: start the app from this folder, for example {modes._python_start('uvicorn server:app')}.",
            "optional",
        )
    for step in _usdc_steps(run, options):
        add(step, "optional")
    if run.terms_url:
        add(_terms_line(run), "optional")
    if run.kind_detected_note:
        add(run.kind_detected_note, "info")
    run.next_steps = steps
    run.step_groups = groups


def _terms_line(run: _Run) -> str:
    """Terms: the accepted version, and the current one when it is newer and not accepted yet."""
    if not (run.terms and run.terms.get("accepted")):
        return f"Terms: {run.terms_url}"
    current = run.terms.get("current_version")
    if run.terms.get("current_accepted") is False and isinstance(current, str) and current and current != run.terms["version"]:
        return (
            f"Terms: accepted (version {run.terms['version']}). The current version is {current}; "
            f"to accept it, run satsgate status --accept-terms. {run.terms_url}"
        )
    return f"Terms: accepted (version {run.terms['version']}). {run.terms_url}"


def _address_fix(options: InitOptions, *, human: bool) -> str:
    """A runnable init command: every other flag stays, the address is the example, never the invalid value."""
    return _rerun(
        dataclasses.replace(options, lightning_address="you@wallet.example"),
        human=human,
        usdc=options.usdc,
        accept_terms=options.accept_terms,
    )


def _rerun(options: InitOptions, *, human: bool, usdc: str | None = None, accept_terms: bool = False) -> str:
    """The exact command to run init again with the same choices. No --json for a person."""
    parts = ["satsgate", "init"] + ([] if human else ["--json"])
    if options.target:
        parts += ["--target", options.target]
    if options.app_name:
        parts += ["--app-name", options.app_name]
    if options.target == "cloudflare":
        # --target cloudflare implies --mode protect and writes the prices in src/.
        if options.prices_out and options.prices_out != cf_deploy.PRICES:
            parts += ["--prices-out", options.prices_out]
    elif options.mode in {"protect", "sdk", "gate"}:
        parts += ["--mode", str(options.mode)]
        if options.mode != "gate" and options.prices_out:
            parts += ["--prices-out", options.prices_out]
    if options.mode == "gate":
        if options.public_url:
            parts += ["--public-url", options.public_url]
        if options.site:
            parts += ["--site", options.site]
    if options.api_url:
        parts += ["--api-url", options.api_url]
    if options.lightning_address:
        parts += ["--lightning-address", normalize_address(options.lightning_address)]
    if options.kind == "mcp":
        parts += ["--kind", "mcp"]
        if options.mcp_path != "/mcp":
            parts += ["--mcp-path", options.mcp_path]
    if options.path:
        parts += ["--path", options.path]
    if options.upstream and options.upstream not in {_API_UPSTREAM, _MCP_UPSTREAM}:
        parts += ["--upstream", options.upstream]
    if options.yaml_out:
        parts += ["--yaml-out", options.yaml_out]
    if usdc is not None:
        parts.append("--usdc" if usdc == "live" else f"--usdc={usdc}")
    if accept_terms:
        parts.append("--accept-terms")
    return " ".join(parts)


def _fill_actions(run: _Run, options: InitOptions, *, human: bool) -> None:
    """Things only the owner can finish. Exit codes do not change; agents read this list."""
    actions: list[dict[str, str]] = []
    if run.key_other_account:
        actions.append(
            {
                "reason": "api_key_other_account",
                "detail": f"SATSGATE_API_KEY in .env belongs to Satsgate account {run.key_other_account}, not to the account saved in "
                "this folder, so payments go to that account's Lightning Address. To use the account saved here instead, replace the key.",
                "command": _rerun(options, human=human, usdc=options.usdc, accept_terms=options.accept_terms) + " --replace-api-key",
            }
        )
    if run.terms is not None and not run.terms.get("can_charge"):
        actions.append(
            {
                "reason": "terms_not_accepted",
                "detail": f"This account cannot charge buyers until the owner accepts the Satsgate terms (version {run.terms['version']}). "
                f"Read them first: {run.terms_url or terms_flow.DEFAULT_URL}",
                "command": _rerun(options, human=human, usdc=options.usdc, accept_terms=True),
            }
        )
    if run.usdc_status == "pending":
        where = run.connect_file or ".satsgate/connect-link.txt"
        actions.append(
            {
                "reason": "usdc_pending",
                "detail": f"USDC is not on yet. The wallet owner opens the link in {where} in a browser and connects the wallet "
                f"before {_utc(run.connect_expires)}. Lightning works meanwhile.",
                "command": _rerun(options, human=human, usdc=run.usdc_mode or "live"),
            }
        )
    holds = (
        "the project key"
        if options.mode in {"protect", "sdk"}
        else "the site secret" if options.mode == "gate" else "the project key and the origin secret"
    )
    if "env_not_gitignored" in run.warnings:
        actions.append(
            {
                "reason": "env_not_gitignored",
                "detail": f".env holds {holds}, and git does not ignore it.",
                "command": "echo .env >> .gitignore",
            }
        )
    if "env_is_group_readable" in run.warnings:
        actions.append(
            {
                "reason": "env_is_group_readable",
                "detail": f".env holds {holds}, and other users on this machine can read it.",
                "command": "chmod 600 .env",
            }
        )
    if (
        not human
        and "catalog_not_detected" in run.warnings
        and options.mode != "gate"
        and (options.mode in {"protect", "sdk", "proxy"} or options.kind == "mcp")
    ):
        what = "tools" if options.kind == "mcp" else "routes"
        server = "MCP server" if options.kind == "mcp" else "API"
        where = (run.detection or {}).get("url") or options.upstream or (_MCP_UPSTREAM if options.kind == "mcp" else _API_UPSTREAM)
        actions.append(
            {
                "reason": "catalog_not_detected",
                "detail": f"No {what} list was found at {where}, so every {'tool' if options.kind == 'mcp' else 'path'} costs "
                f"{price_table.DEFAULT_SATS} sats except the free ones. Start your {server} (or pass --upstream URL), then run "
                f"init again to read its {what}."
                " If it listens on another port, add --upstream, for example --upstream http://127.0.0.1:8000.",
                "command": _rerun(options, human=False, usdc=options.usdc, accept_terms=options.accept_terms) + " --redetect",
            }
        )
    if run.on_fly and run.mode == "proxy" and (options.framework or "none") == "none" and fly_deploy.upstream_is_public(options.upstream):
        actions.append(
            {
                "reason": "origin_unprotected",
                "detail": f"{options.upstream} is public, so a request that skips the proxy is not charged.",
                "command": "satsgate init --json --framework fastapi",
            }
        )
    run.action_required = actions


def _price_summary(table: price_table.Catalog, options: InitOptions) -> str:
    default = table.find(table.default_target)
    default_value = price_table.effective(table, default) if default else price_table.DEFAULT_SATS
    rows = [row for row in table.rows if row is not default]
    free = [row.target for row in rows if price_table.effective(table, row) == "free"]
    priced = [row for row in rows if price_table.effective(table, row) != "free"]
    default_free = [row.target for row in rows if price_table.effective(table, row) == "free" and row.source == "free_default"]
    chosen_free = [row.target for row in rows if price_table.effective(table, row) == "free" and row.source != "free_default"]
    if table.kind == "mcp":
        head = f"Point MCP clients at http://127.0.0.1:8080{options.mcp_path}. "
        rest = "Every other tool" if priced or free else "Every tool"
        text = head + f"{rest}: {price_table._price_text(default_value)}."
        if priced:
            text += f" Listed tools: {len(priced)}."
        if free:
            text += " Free tools: " + ", ".join(free[:10]) + (" and more." if len(free) > 10 else ".")
        return text + " initialize, tools/list, and other MCP messages stay free. Change prices with satsgate price."
    if not priced and not chosen_free:
        if (table.detection or {}).get("source") == "kept":
            lead = "Prices: no routes are listed in the table"
        else:
            url = (table.detection or {}).get("url")
            lead = "Prices: no routes were found in an OpenAPI document" + (f" at {url}" if url else "")
        text = f"{lead}, so every path costs {price_table._price_text(default_value)} unless it is free."
        if free:
            text += " Free: " + ", ".join(free[:10]) + (" and more." if len(free) > 10 else ".")
        return text + (
            " To price one route, run satsgate init again and type /route SATS on the price table, "
            "or run satsgate init --price /route=SATS. Change prices with satsgate price."
        )
    free_names = list(dict.fromkeys([*chosen_free, *default_free]))
    free_count = len(free_names)
    n_priced = len(priced)
    route_word = "route" if n_priced == 1 else "routes"
    path_word = "path" if free_count == 1 else "paths"
    return (
        f"Prices: {n_priced} priced {route_word}, {free_count} free {path_word}, "
        f"every other path {price_table._price_text(default_value)}."
    )


def _usdc_steps(run: _Run, options: InitOptions) -> list[str]:
    if run.payee_flagged:
        return [_BLOCKED_NEXT_STEP]
    if run.x402:
        steps: list[str] = []
        if run.kept_usdc and run.config_state == "kept":
            steps.append(
                "USDC stays on in this config. This run does not turn it off. To turn it off, run satsgate init --usdc=off."
            )
        elif run.kept_usdc:
            label = "USDC test mode" if run.usdc_mode == "test" else "USDC"
            steps.append(
                f"{label} stays on in the existing config. This run does not turn it off. "
                "To turn it off, delete the YAML and run init again with --usdc=off. It is regenerated and the keys are reused. "
                "Manual edits to the YAML are lost. To keep them, remove the route's `x402` and `x402_mode` "
                "lines and restart the proxy instead."
            )
        if run.usdc_mode == "test":
            steps.append(
                "USDC is in test mode (Base Sepolia). Pay once from a buyer agent (for example satsgate-mcp-pay, "
                "with the key on the buyer's machine). Test mode is free. For real USDC, run satsgate init --usdc."
            )
        else:
            steps.append("USDC on Base is on. Buyers pay your verified wallet directly.")
        if (options.mode or run.mode) == "proxy":
            steps.append(
                f"Buyers need a public URL. server.public_base is {_public_url(options)}. Run satsgate init with "
                "--public-url https://your-api.example to change it."
            )
        return steps
    if run.usdc_status == "pending":
        where = f"Open the link in {run.connect_file}" if run.connect_file else "Open the connect link"
        return [f"{where}, connect the wallet, then run: {_rerun(options, human=run.human, usdc=run.usdc_mode or 'live')}"]
    return ["To also accept USDC on Base, run satsgate init --usdc. It gives you a link to connect a wallet."]


_WROTE_SKIP = {
    ".satsgate/.gitignore",
    ".satsgate/mode.json",
    ".satsgate/last-check.json",
    ".satsgate/connect-link.txt",
    ".satsgate/try.json",
    ".satsgate/topup.json",
}
_ORIGIN_SNIPPETS = {name for pairs in _SNIPPETS.values() for name, _source in pairs}


def _file_label(path: str, run: _Run) -> str | None:
    name = path.rsplit("/", 1)[-1]
    if path == ".satsgate/account.env" or path.endswith("/.satsgate/account.env"):
        return "account key"
    if path == ".env":
        return "keys"
    if name == "satsgate-gate.json":
        return "gate routes"
    if name == "docker-compose.satsgate.yml":
        return "compose file"
    prices = run.prices_file or ""
    if prices and (path == prices or path.endswith("/" + prices.lstrip("./"))):
        return "prices"
    if name in _ORIGIN_SNIPPETS:
        return "origin check"
    if name.endswith((".yaml", ".yml")):
        return "proxy config"
    return None


def _wrote_line(run: _Run) -> str | None:
    wrote: list[str] = []
    unchanged: list[str] = []
    for path, state in run.files.items():
        if path in _WROTE_SKIP:
            continue
        label = _file_label(path, run)
        shown = f"{path} ({label})" if label else path
        if state in {"created", "updated"}:
            wrote.append(shown)
        else:
            unchanged.append(shown)
    parts: list[str] = []
    if wrote:
        parts.append("Wrote: " + ", ".join(wrote) + ".")
    if unchanged:
        parts.append("Unchanged: " + ", ".join(unchanged) + ".")
    if not parts:
        return None
    return " ".join(parts)


def _print_proxy_groups(console: _Console, run: _Run) -> bool:
    """Human proxy closing, grouped. Other modes, Fly, and a mismatched list keep the plain lines."""
    steps = list(run.next_steps)
    groups = list(run.step_groups)
    if run.mode != "proxy" or run.on_fly or len(groups) != len(steps):
        return False
    guide_line = guide.guide_step("init", replace=True)
    visible: list[tuple[str, str]] = []
    for step, group in zip(steps, groups):
        if run.lud21_shown is not None and step == guide_line:
            continue
        if run.fly_person and step.startswith(("Deploy to Fly:", "Deploy to Cloudflare:")):
            continue
        visible.append((step, group))
    for heading, group in (("info", "info"), ("To start charging:", "start"), ("Optional:", "optional")):
        lines = [step for step, item in visible if item == group]
        if group == "start":
            rewritten = []
            for step in lines:
                if str(step).startswith("Start the proxy:"):
                    rewritten.append(str(step).split("Start the proxy:", 1)[1].strip())
                else:
                    rewritten.append(step)
            lines = rewritten
        if not lines:
            continue
        if heading != "info":
            _out(console, "start_head" if group == "start" else "opt_head", heading)
            lines = [f"- {line}" for line in lines]
            role = "start" if group == "start" else "opt"
        else:
            role = ""
        for line in lines:
            _out(console, role or _info_role(line), line)
    return True


def _pending_detection_state(reason: str) -> str:
    text = (reason or "").lower()
    unreachable = (
        "connection was refused",
        "timed out",
        "nothing answered",
        "no client",
        "time limit",
        "connecterror",
        "name or service not known",
        "nodename nor servname",
    )
    if any(token in text for token in unreachable) or not text:
        return "pending_unreachable"
    return "pending_no_listing"


def _service_display_url(options: InitOptions, kind: str) -> str:
    upstream = (options.upstream or (_MCP_UPSTREAM if kind == "mcp" else _API_UPSTREAM)).rstrip("/")
    if kind == "mcp":
        path = options.mcp_path or "/mcp"
        if not upstream.endswith(path):
            return upstream + path
    return upstream


def _show_pending_detection(console: _Console, options: InitOptions, kind: str, url: str, reason: str) -> None:
    state = _pending_detection_state(reason)
    service = url or _service_display_url(options, kind)
    command = f"{invocation.cli()} init --redetect"
    proxy_line = f"The proxy sends requests to {service}."
    if kind == "mcp":
        title = "! Tool detection pending"
        if state == "pending_unreachable":
            lines = [
                f"Nothing answered at {service}.",
                "Setup continues, and detection stays pending.",
                proxy_line,
                "",
                "Until tools are detected, every tool call costs 20 sats.",
                "",
                "If that address is wrong, change it with option 10) service-url in the",
                f"Project Menu (or run {invocation.cli()} init --upstream <url>).",
                "If the address is right, start your service and run option 6) redetect",
                f"in the Project Menu (or {command} in the",
                "project folder).",
            ]
        else:
            lines = [
                f"{service} answered, but it did not publish a tools",
                "list.",
                "Setup continues, and detection stays pending.",
                proxy_line,
                "",
                "Until tools are detected, every tool costs 20 sats.",
                "",
                "Make sure your MCP server answers tools/list at this address.",
                "Then run this in your project folder:",
                f"  {command}",
                "You can also add tools by hand with "
                + f"{invocation.cli()} price, or detect",
                "tools later from the Project Menu.",
            ]
    else:
        title = "! Route detection pending"
        if state == "pending_unreachable":
            lines = [
                f"Nothing answered at {service}.",
                "Setup continues, and detection stays pending.",
                proxy_line,
                "",
                "Until routes are detected, every path costs",
                "20 sats (/**).",
                "",
                "If that address is wrong, change it with option 10) service-url in the",
                f"Project Menu (or run {invocation.cli()} init --upstream <url>).",
                "If the address is right, start your service and run option 6) redetect",
                f"in the Project Menu (or {command} in the",
                "project folder).",
            ]
        else:
            lines = [
                f"{service} answered, but it did not publish a route list",
                "(no OpenAPI document found).",
                "Setup continues, and detection stays pending.",
                proxy_line,
                "",
                "Until routes are detected, every path costs 20 sats (/**).",
                "",
                "To publish the list, make your API serve its OpenAPI document,",
                "usually at /openapi.json. Then run this in your project folder:",
                f"  {command}",
                "You can also add routes by hand with "
                + f"{invocation.cli()} price, or detect",
                "routes later from the Project Menu.",
            ]
    if console.human and console.ui.rich:
        console._write(console.stdout, console.ui.card(title, lines, tone="yellow"))
        return
    if console.human:
        console.say(title)
    for line in lines:
        if line:
            console.say(line)


def _ask_service_url(console: _Console, options: InitOptions) -> None:
    kind = options.kind or "api"
    if options.upstream:
        default = options.upstream.rstrip("/")
        if kind == "mcp" and not default.endswith(options.mcp_path or "/mcp"):
            default = default + (options.mcp_path or "/mcp")
    elif kind == "mcp":
        default = "http://127.0.0.1:8000/mcp"
    else:
        default = _API_UPSTREAM
    if kind == "mcp":
        prompt = (
            f"Where does your service run? [{default}] (this machine; Enter to use it, or type its address, "
            "for example http://127.0.0.1:8001/mcp or https://api.example.com/mcp): "
        )
    else:
        prompt = (
            f"Where does your service run? [{default}] (this machine; Enter to use it, or type its address, "
            "for example http://127.0.0.1:8001 or https://api.example.com): "
        )
    typed = ""
    while True:
        typed = console.ask(prompt).strip() or default
        if typed.startswith("http://") or typed.startswith("https://"):
            break
        console.say("Type an http:// or https:// address, or press Enter to use the default.")
    if kind == "mcp" and typed.rstrip("/").endswith(options.mcp_path or "/mcp"):
        options.upstream = typed.rstrip("/")[: -(len(options.mcp_path or "/mcp"))] or typed
    else:
        options.upstream = typed.rstrip("/")


def _where_service_runs_lines(run: _Run) -> list[str]:
    prefix = invocation.cli()
    options = run.options
    if run.mode == "gate":
        first = "On this machine: your hosted gate is live."
        command = (run.gate or {}).get("url") or "https://gate.satsgate.org/"
    elif getattr(options, "target", None) == "fly" or run.on_fly:
        first = "On this machine: deploy to Fly."
        command = fly_deploy.APP_DEPLOY
    elif getattr(options, "target", None) == "cloudflare" or run.on_cloudflare:
        first = "On this machine: deploy to Cloudflare."
        command = "uvx --from workers-py pywrangler deploy"
    elif run.mode in {"protect", "sdk"}:
        first = "On this machine: start your server here."
        command = run.start_command or modes.start_mcp()
    elif getattr(options, "docker", False):
        first = "On this machine: start the proxy here."
        command = DOCKER_COMMAND
    else:
        first = "On this machine: start the proxy here."
        command = run.start_command or start_command()
    from satsgate.startcard import proxy_run_location_lines

    proxy_here = run.mode not in {"protect", "sdk", "gate"} and not (
        getattr(options, "target", None) in {"fly", "cloudflare"} or run.on_fly or run.on_cloudflare
    )
    lines = [
        first,
        *(proxy_run_location_lines(str(command)) if proxy_here else [f"  {command}"]),
        "",
        "On another server: run init in the project folder on that server.",
        "If you already have a Satsgate account, init will show a code to link that",
        "server.",
        "",
        "Manage this project from any linked machine: open the Satsgate Dashboard.",
        f"  Status: {prefix} status",
        f"  Prices: {prefix} price",
    ]
    detection = str(getattr(run, "detection_state", "") or "")
    if not detection and isinstance(run.detection, dict) and run.detection.get("source") == "none":
        detection = _pending_detection_state(str(run.detection.get("detail") or ""))
    if detection in {"pending_unreachable", "pending_no_listing"}:
        lines.append(f"  Redetect: {prefix} init --redetect")
    return lines


def _store_installation_config(run: _Run) -> None:
    if not run.api_url or not run.account_key:
        return
    root = Path(run.options.cwd) if run.options is not None and run.options.cwd is not None else Path.cwd()
    try:
        state = ""
        if isinstance(run.detection, dict):
            state = str(run.detection.get("state") or "")
            if not state and run.detection.get("source") == "none":
                state = _pending_detection_state(str(run.detection.get("detail") or ""))
            elif not state and run.detection.get("source") not in {None, "none"}:
                state = "ok"
        if state:
            saved_url = None
            if run.options is not None:
                saved_url = run.options.upstream
            modes.save_detection(root, state, saved_url)
        from satsgate.machines import store_project_config_result

        explicit_off = bool(
            run.options is not None
            and getattr(run.options, "usdc", None) == "off"
            and not getattr(run, "usdc_pending_public_url", False)
        )
        result = store_project_config_result(
            run.api_url,
            run.account_key,
            root,
            installation_id=run.installation_id,
            transport=run.sdk_transport,
            explicit_usdc_off=explicit_off,
        )
        run._upload_result = result
        if getattr(result, "status", "") == "failed" and (run.mode or "proxy") == "proxy":
            pending = bool(getattr(run, "usdc_pending_public_url", False))
            previous = str(getattr(run, "explicit_public", None) or "")
            current = str((run.options.public_url if run.options is not None else None) or "")
            url_changed = bool(current) and current != previous
            turned_off = explicit_off
            if pending or url_changed or turned_off:
                _record_init_upload_failure(
                    root,
                    pending=pending,
                    url_changed=url_changed,
                    turned_off=turned_off,
                    mode=getattr(run, "usdc_pending_mode", None),
                )
    except Exception:
        run._upload_result = None
        return


def _finish_success(run: _Run, console: _Console) -> None:
    _store_installation_config(run)
    result = getattr(run, "_upload_result", None)
    if result is not None and (run.mode or "proxy") == "proxy":
        previous = str(getattr(run, "explicit_public", None) or "")
        current = str((run.options.public_url if run.options is not None else None) or "")
        _print_init_upload_notice(
            console,
            result,
            pending=bool(getattr(run, "usdc_pending_public_url", False)),
            url_changed=bool(current) and current != previous,
            turned_off=bool(run.options is not None and getattr(run.options, "usdc", None) == "off"),
            test_mode=getattr(run, "usdc_pending_mode", None) == "test",
        )
    if run.account_key:
        run.account = {
            "client_id": run.client_id,
            "key_preview": key_preview(run.account_key),
            "fingerprint": key_fingerprint(run.account_key),
            "reused": run.reused_account,
        }
    if console.human and console.ui.rich and _wants_cards(run):
        console.closing = []
    if console.human:
        for line in run.referral_lines:
            _out(console, "pre", line)
        wrote = _wrote_line(run)
        if wrote:
            _out(console, "saved", wrote)
    if console.human and run.account:
        _out(
            console,
            "saved",
            f"Account {run.account['key_preview']} (fingerprint {run.account['fingerprint']}, the key itself is in {account_store.user_dir_display()})",
        )
        if run.api_key:
            label = "Project key"
            _out(console, "saved", f"{label} {key_preview(run.api_key)} (fingerprint {key_fingerprint(run.api_key)}, in .env)")
        if run.payee:
            _out(console, "saved", f"Lightning Address {run.payee}")
        if run.lud21 and run.lud21_shown != str(run.lud21["detail"]):
            _out(console, "saved", str(run.lud21["detail"]))
        for line in run.fly_person:
            _out(console, "plain", line)
        for action in run.action_required:
            if action.get("reason") == "origin_unprotected":
                continue
            _out(console, "plain", f"Action needed: {action['detail']} Then run: {action['command']}")
        if run.mode in {"protect", "sdk", "gate"}:
            for line in _referral_closing(run):
                _out(console, "share", line)
        if console.human and console.closing is None:
            for line in _where_service_runs_lines(run):
                _out(console, "plain", line)
        if _print_proxy_groups(console, run):
            return
        guide_line = guide.guide_step("init", replace=True)
        manage_done = False
        seen_live = False
        for step in run.next_steps:
            if run.lud21_shown is not None and step == guide_line:
                continue
            if run.fly_person and step.startswith(("Deploy to Fly:", "Deploy to Cloudflare:")):
                continue
            if step == modes.READY:
                if _show_manage(run):
                    _emit_manage(console)
                    manage_done = True
                _out(console, "ready", step)
                continue
            if run.mode == "gate" and (seen_live or _live_line(step)):
                if not seen_live and not (run.gate or {}).get("live"):
                    slug = (run.gate or {}).get("site") or ""
                    _out(
                        console,
                        "gate_ready",
                        f"Ready. Site {slug} saved. It goes live once your server checks receipts.",
                    )
                seen_live = True
                if _show_manage(run) and not manage_done:
                    _emit_manage(console)
                    manage_done = True
                _out(console, "live", step)
                continue
            _out(console, "steps", step)
        if _show_manage(run) and not manage_done and run.mode != "proxy":
            _emit_manage(console)


def _address_guide(run: _Run, console: _Console) -> None:
    run.address_options = guide.address_options()
    if console.human:
        for line in guide.guide_lines():
            console.say(line)
    else:
        run.next_steps.append(guide.guide_step())


def _offer_other_address(run: _Run, console: _Console, client: SatsgateClient, probe_and_check: Any) -> bool:
    """Human mode only. After a `false` LUD-21 answer, offer another address. The YAML does not change."""
    tries = 0
    if run.lud21_offered and run.lud21 and run.lud21.get("supported") is False:
        return True  # Already offered when the address was typed; the test 402 says the same.
    while console.human and run.lud21 and run.lud21.get("supported") is False and tries < _MAX_ADDRESS_RETRIES:
        if run.lud21_shown != str(run.lud21["detail"]):
            console.say(str(run.lud21["detail"]))
        if run.lud21_shown is None:
            console.say("This address works for agents. A person paying the QR may not be able to finish.")
            for line in guide.guide_lines()[1:]:
                console.say(line)
        run.lud21_shown = str(run.lud21["detail"])
        answer = console.ask("Try another Lightning Address? [y/N] ")
        if answer.strip().lower() not in {"y", "yes"}:
            return True
        new = normalize_address(console.ask("Lightning Address: "))
        if not looks_like_lightning_address(new):
            console.say("That is not a user@domain name. The current address stays.")
            return True
        tries += 1
        if not _set_payee(run, client, new, replace=True):
            return False
        for code in ("lud21_not_supported", "lud21_not_checked"):
            if code in run.warnings:
                run.warnings.remove(code)
        run.lud21 = None
        if not probe_and_check():
            return False
    return True


def _mcp_options(run: _Run, options: InitOptions) -> bool:
    path = (options.mcp_path or "").strip()
    if not path.startswith("/") or "*" in path or "?" in path or "#" in path:
        _fail(
            run,
            code="bad_mcp_path",
            step="validate",
            message="--mcp-path must start with / and has no *. Example: --mcp-path /mcp.",
            exit_code=2,
            status="usage",
        )
        return False
    options.mcp_path = path
    names = [name for name, _price in options.paid_tools]
    if len(set(names)) != len(names):
        _fail(run, code="bad_paid_tool", step="validate", message="Each --paid-tool name can appear once.", exit_code=2, status="usage")
        return False
    return True


def _all_prices(options: InitOptions) -> list[tuple[str, int | str]]:
    """`--paid-tool NAME=SATS` is the old spelling of `--price NAME=SATS`."""
    return [(name, sats) for name, sats in options.paid_tools] + list(options.prices)


def _check_prices(run: _Run, options: InitOptions, kind: str) -> bool:
    prices = _all_prices(options)
    if not prices:
        return True
    if kind == "api" and options.path is not None:
        _fail(
            run,
            code="bad_price",
            step="validate",
            message="--path writes the single-route config of satsgate 0.4, so --price does not apply. "
            "Drop --path and use --price, for example --price /weather=15.",
            exit_code=2,
            status="usage",
        )
        return False
    try:
        price_table.apply_flags(price_table.new_catalog(kind), prices)
    except price_table.CatalogError as exc:
        _fail(run, code="bad_price", step="validate", message=str(exc), exit_code=2, status="usage")
        return False
    return True


def _build_table(
    run: _Run,
    options: InitOptions,
    console: _Console,
    existing: _Existing,
    transport: Any,
    *,
    detect_from: str | None = None,
) -> price_table.Catalog | None:
    """The table for a new config (defaults + detection) or a kept one, with the --price flags on top.

    `detect_from` is read instead of `options.upstream` (the hosted gate passes the public URL and does not
    store it on `options.upstream`, so a later fix does not gain `--upstream`).
    """
    kind = options.kind or "api"
    config = options.yaml_out or "satsgate-proxy.yaml"
    kept = existing.state == "own" and existing.table is not None
    proxy_words = (options.mode or "proxy") == "proxy"
    if kept and not options.redetect and _has_listed_rows(existing.table):
        table = existing.table
        run.table_kept = True
        again = "your MCP server" if table.kind == "mcp" else "your API"
        console.step(f"Prices: keeping the table in {config}. To read {again} again, run satsgate init --redetect.")
    else:
        if kept and proxy_words and not options.redetect:
            noun = "tools" if kind == "mcp" else "routes"
            source = "your MCP server" if kind == "mcp" else "your API"
            console.step(f"Prices: {config} lists no {noun} yet, so init reads {source} again.")
        table = price_table.new_catalog(kind)
        upstream = detect_from or options.upstream or (_MCP_UPSTREAM if kind == "mcp" else _API_UPSTREAM)
        # A saved proxy table being re-read: say "replaces" before "reading", and only when the read finds
        # something. A failure prints nothing extra; the error card already says the prices were kept.
        redetect_saved = kept and proxy_words and options.redetect
        if kind == "mcp":
            url = upstream.rstrip("/") + options.mcp_path
            reading = (
                f"Tools: reading tools/list from {url}, so you review prices instead of typing them. "
                "Your MCP server must be running for this (or pass --upstream URL)."
            )
            console.step(reading)
            found, detail = price_table.detect_tools(url, _upstream_transport(transport))
            what = "tools"
            publishes = "your MCP server"
        else:
            reading = (
                f"Routes: reading the route list your API publishes at {upstream}, so you review prices instead of typing them. "
                "Your API must be running for this (or pass --upstream URL)."
            )
            console.step(reading)
            found, detail = price_table.detect_openapi(upstream, _upstream_transport(transport))
            what = "routes"
            publishes = "your API"
            if _switch_to_detected_mcp(run, options, console, existing, transport, detail):
                return _build_table(run, options, console, existing, transport, detect_from=detect_from)
        if kept and existing.table is not None and options.redetect and not found:
            where = url if kind == "mcp" else upstream
            raw_detail = detail.get("detail")
            _fail_redetect(
                run,
                options,
                kind=kind,
                url=where,
                reason=_catalog_reason(raw_detail if isinstance(raw_detail, str) else None),
                human=console.human,
            )
            return None
        if redetect_saved and found:
            console.step(f"Prices: --redetect replaces the listed rows of {config} with what {publishes} publishes now.")
        price_table.add_detected(table, found, spec_path=detail.get("spec_path"))
        detail.pop("tried", None)
        if found:
            detail["state"] = "ok"
        else:
            detail["state"] = _pending_detection_state(str(detail.get("detail") or ""))
        table.detection = detail
        if kept and existing.table is not None:
            if not found and not options.redetect:
                # Still nothing to list: keep the saved table exactly as it is.
                table = existing.table
                run.table_kept = True
                console.step(f"Prices: still no {what} found, so {config} stays as it is.")
            else:
                run.config_state = "redetected"
                _carry_prices(table, existing.table)
        if found:
            run.found_routes = list(found)
            console.step(f"Found {len(found)} {what} at {detail['url']}.")
            if detail.get("detail"):
                run.warnings.append("catalog_truncated" if "truncated" in str(detail["detail"]) else "catalog_names_skipped")
        else:
            run.warnings.append("catalog_not_detected")
            url = detail.get("url")
            reason = detail.get("detail")
            _show_pending_detection(
                console,
                options,
                kind,
                _service_display_url(options, kind),
                str(reason or ""),
            )
    table = _apply_mode_carry(run, options, console, table)
    try:
        price_table.apply_flags(table, _all_prices(options))
    except price_table.CatalogError as exc:
        _fail(run, code="bad_price", step="validate", message=str(exc), exit_code=2, status="usage")
        return None
    run.catalog = price_table.to_json(table)
    detection = dict(table.detection)
    state = str(detection.pop("state", "") or "")
    if not state:
        state = "ok" if detection.get("source") not in {None, "none"} else _pending_detection_state(
            str(detection.get("detail") or "")
        )
    run.detection = detection
    run.detection_state = state
    try:
        root = Path(options.cwd) if options.cwd is not None else Path.cwd()
        modes.save_detection(root, state, options.upstream)
    except Exception:
        pass
    return table


def _carry_prices(table: price_table.Catalog, old: price_table.Catalog) -> None:
    """A re-read keeps USDC, the default price, owner-made free paths, and the price of every route still published."""
    table.usdc = old.usdc
    for row in table.rows:
        if row.source == "free_default":
            continue
        before = old.find(row.target)
        if before is not None and before.source != "free_default" and before.price is not None:
            row.price = before.price
            if row.target != table.default_target:
                row.source = "kept"
    for before in old.rows:
        # A path the owner made free stays free even if the API stopped publishing it.
        if before.free and before.source == "kept" and table.find(before.target) is None:
            table.rows.insert(price_table._insert_at(table), price_table.Row(before.target, "free", "kept"))


def _has_listed_rows(table: price_table.Catalog | None) -> bool:
    """A kept table with no row of its own (only the default and the always-free paths) is detected again."""
    if table is None:
        return False
    return any(row.target != table.default_target and row.source != "free_default" for row in table.rows)


def _prices_intro(table: price_table.Catalog) -> str:
    detected = any(row.source == "detected" for row in table.rows)
    if table.kind == "mcp":
        if detected:
            return (
                "Prices: every tool costs 20 sats unless the table says otherwise. "
                "MCP does not publish prices, so detected tools start at 20 sats; change them below. "
                "initialize and tools/list stay free."
            )
        return "Prices: every tool costs 20 sats unless the table says otherwise. initialize and tools/list stay free."
    if detected:
        return (
            "Prices: every request costs 20 sats unless the table says otherwise. "
            "OpenAPI does not include prices, so detected routes start at 20 sats; change them below. "
            "Free paths never charge."
        )
    return "Prices: every request costs 20 sats unless the table says otherwise. Free paths never charge."


def _source_table_for_mode(
    root: Path, options: InitOptions, mode: str, api_url: str, prior_prices: str | None = None
) -> tuple[price_table.Catalog | None, str]:
    if mode == "proxy":
        existing = _existing_yaml(root, options, api_url)
        name = _yaml_path(root, options).name
        if existing.state == "own" and existing.table is not None and _has_listed_rows(existing.table):
            return existing.table, name
        return None, name
    recorded = modes.read_mode(root) or {}
    name = options.prices_out or prior_prices or recorded.get("prices_file") or modes.PRICES_FILE
    _loaded, raw, _problem = modes.load_prices(root, str(name) if name else None)
    if isinstance(raw, dict):
        table = price_table.from_prices(raw)
        if _has_listed_rows(table):
            return table, Path(str(name)).name
    return None, Path(str(name or modes.PRICES_FILE)).name


def _seed_listed_rows(table: price_table.Catalog, source: price_table.Catalog) -> None:
    for row in source.rows:
        if row.target == source.default_target or row.source == "free_default":
            continue
        if table.find(row.target) is None:
            table.rows.insert(price_table._insert_at(table), price_table.Row(row.target, row.price, "kept"))


def _carry_counts(table: price_table.Catalog, source: price_table.Catalog) -> tuple[int, int]:
    kept = 0
    new = 0
    for row in table.rows:
        if row.target == table.default_target or row.source == "free_default":
            continue
        before = source.find(row.target)
        if before is not None and before.source != "free_default" and row.source == "kept":
            kept += 1
        elif row.source == "detected":
            new += 1
    return kept, new


def _carry_line(kind: str, kept: int, new: int, file_name: str) -> str | None:
    if kept <= 0:
        return None
    price_word = "price" if kept == 1 else "prices"
    line = f"Prices: kept {kept} {price_word} from {file_name}."
    if new <= 0:
        return line
    if kind == "mcp":
        noun = "tool" if new == 1 else "tools"
        verb = "starts" if new == 1 else "start"
    else:
        noun = "route" if new == 1 else "routes"
        verb = "starts" if new == 1 else "start"
    return line + f" {new} new {noun} {verb} at {price_table.DEFAULT_SATS} sats; change them below."


def _apply_mode_carry(
    run: _Run, options: InitOptions, console: _Console, table: price_table.Catalog
) -> price_table.Catalog:
    if not run.carry_mode:
        return table
    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
    source, file_name = _source_table_for_mode(root, options, run.carry_mode, run.api_url, run.prior_prices)
    if source is None or source.kind != table.kind:
        return table
    found = bool(run.found_routes) or (table.detection or {}).get("source") not in {None, "none"}
    if not found:
        _seed_listed_rows(table, source)
    _carry_prices(table, source)
    kept, new = _carry_counts(table, source)
    line = _carry_line(table.kind, kept, new, file_name)
    if line:
        console.step(line)
    return table


def _note_mode_switch(run: _Run, options: InitOptions) -> None:
    current = options.mode or run.mode
    prior = run.prior_mode
    if not prior or not current or prior == current:
        return
    if prior not in {"proxy", "protect", "sdk"} or current not in {"proxy", "protect", "sdk"}:
        return
    kind = options.kind or run.kind or "api"
    if run.prior_kind and kind != run.prior_kind:
        return
    run.carry_mode = prior


def _record_proxy_if_needed(run: _Run, root: Path, options: InitOptions) -> None:
    if (options.mode or run.mode) != "proxy":
        return
    recorded = modes.read_mode(root)
    if recorded and recorded.get("mode") in {"protect", "sdk"}:
        modes.record_mode(root, "proxy", options.kind or run.kind or "api", None)


_PRICES_OUT_NEEDS_MODE = "--prices-out needs --mode protect or --mode sdk"
_PROXY_ONLY_FLAGS = (
    "--docker and --framework are for the proxy. With --mode protect or sdk there is no proxy to run."
)
_YAML_OUT_APP = "--yaml-out is for the proxy. With --mode protect or sdk, use --prices-out."
_GATE_FLAGS = (
    "--docker, --framework, --yaml-out, --prices-out and --path are not used with --mode gate: "
    "the hosted gate holds the prices and init writes satsgate-gate.json."
)
_GATE_ONLY_FLAGS = "--site and --rotate-secret are for the hosted gate. Add --mode gate."


def _prices_path(root: Path, options: InitOptions) -> Path:
    name = options.prices_out or modes.PRICES_FILE
    path = Path(name)
    if not path.is_absolute():
        path = root / path
    return path


def _mode_flag_problem(options: InitOptions) -> str | None:
    if options.prices_out and options.mode == "proxy":
        return _PRICES_OUT_NEEDS_MODE
    if options.mode == "gate" and (
        options.docker or options.framework not in {None, "none"} or options.yaml_out or options.prices_out or options.path
    ):
        return _GATE_FLAGS
    if options.mode in {"protect", "sdk"}:
        if options.docker or options.framework not in {None, "none"}:
            return _PROXY_ONLY_FLAGS
        if options.yaml_out:
            return _YAML_OUT_APP
    if options.mode not in {"gate", None} and (options.site or options.rotate_secret):
        return _GATE_ONLY_FLAGS
    return None


def _reject_mode_flags(run: _Run, options: InitOptions, console: _Console) -> bool:
    if options.prices_out and options.mode is None and not console.human:
        _fail(run, code="bad_mode_flags", step="validate", message=_PRICES_OUT_NEEDS_MODE, exit_code=2, status="usage")
        return False
    problem = _mode_flag_problem(options)
    if problem:
        _fail(run, code="bad_mode_flags", step="validate", message=problem, exit_code=2, status="usage")
        return False
    return True


_MODE_REQUIRED = (
    "This folder has a hosted gate setup that is not finished, and --mode was not passed. "
    "Pass --mode gate to finish it, or --mode proxy, protect or sdk to set up another mode here."
)


def _take_recorded_mode(options: InitOptions, run: _Run, root: Path, console: _Console) -> None:
    """A previous protect or sdk run recorded the mode. A proxy folder is recognized from its YAML."""
    if options.mode is not None:
        return
    path = modes.mode_file_path(root)
    if path.is_file() and not path.is_symlink():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        yaml_path = _yaml_path(root, options)
        proxy_yaml = yaml_path.exists() and not yaml_path.is_symlink()
        # A pending gate record never wins over a proxy config that is already here.
        if isinstance(data, dict) and data.get("mode") == "gate" and data.get("pending") is True and proxy_yaml:
            options.mode = "proxy"
            return
        if isinstance(data, dict) and data.get("mode") == "gate" and data.get("pending") is True and not console.human:
            _fail(run, code="mode_required", step="validate", message=_MODE_REQUIRED, exit_code=2, status="usage")
            fix = _rerun(
                dataclasses.replace(options, mode="gate"),
                human=False,
                usdc=options.usdc,
                accept_terms=options.accept_terms,
            )
            if not options.public_url:
                fix += " --public-url https://api.example.com"
            run.fix = fix
            return
        if isinstance(data, dict) and data.get("mode") in modes.MODES:
            options.mode = str(data["mode"])
            if options.kind is None and data.get("kind") in {"api", "mcp"}:
                options.kind = str(data["kind"])
                run.kind_locked = True
            saved_prices = data.get("prices_file")
            if options.mode == "gate":
                return  # the gate file is not a --prices-out file
            if options.prices_out is None and isinstance(saved_prices, str) and saved_prices:
                options.prices_out = saved_prices
                options.inherited_prices_out = True
            return
    yaml_path = _yaml_path(root, options)
    if yaml_path.exists() and not yaml_path.is_symlink():
        options.mode = "proxy"


def _ask_mode(console: _Console) -> str:
    """Enter or 1 is the proxy. EOF is the proxy. Anything else is asked again."""
    while True:
        raw = console.ask(modes.MODE_PROMPT)
        if raw == "":
            return "proxy"
        choice = raw.strip().lower()
        if choice in {"", "1"}:
            return "proxy"
        if choice == "2":
            return "protect"
        if choice == "3":
            return "sdk"
        if choice == "4":
            return "gate"
        console.say(modes.MODE_INVALID.format(choice=raw.strip()))


_UPSTREAM_CANDIDATES = (_API_UPSTREAM, _MCP_UPSTREAM)



def _mcp_rerun(options: InitOptions, *, human: bool, mode: str) -> str:
    saved, site, rotate = options.mode, options.site, options.rotate_secret
    options.mode, options.site, options.rotate_secret = mode, None, False
    try:
        command = _rerun(options, human=human)
        # Proxy is the default, so _rerun omits --mode; spell it out when this is the alternative to the gate.
        if mode == "proxy" and "--mode " not in command:
            command = (
                command.replace("init --json ", "init --json --mode proxy ", 1)
                if " init --json " in f" {command} "
                else command.replace("init ", "init --mode proxy ", 1)
            )
        return command
    finally:
        options.mode, options.site, options.rotate_secret = saved, site, rotate


def _yes(raw: str, *, default_yes: bool) -> bool | None:
    text = raw.strip().lower()
    if text == "":
        return default_yes
    if text in {"y", "yes"}:
        return True
    if text in {"n", "no"}:
        return False
    return None


def _offer_gate_mcp(run: _Run, options: InitOptions, console: _Console) -> bool:
    """The hosted gate does not price MCP tools. A person can switch to protect or the proxy; an agent gets the command."""
    protect = _mcp_rerun(options, human=console.human, mode="protect")
    proxy = _mcp_rerun(options, human=console.human, mode="proxy")
    if console.human:
        while True:
            answer = _yes(console.ask(modes.GATE_MCP_PROTECT_PROMPT), default_yes=True)
            if answer is True:
                options.mode, options.site, options.rotate_secret = "protect", None, False
                console.step("Charging from inside your Python app (protect), per tool.")
                return True
            if answer is False:
                break
        while True:
            answer = _yes(console.ask(modes.GATE_MCP_PROXY_PROMPT), default_yes=True)
            if answer is True:
                options.mode, options.site, options.rotate_secret = "proxy", None, False
                console.step("Charging with a proxy in front of your MCP server, per tool.")
                return True
            if answer is False:
                break
    message = f"{modes.GATE_API_ONLY} Then run: {protect}  (or the proxy: {proxy})"
    _fail(run, code="gate_api_only", step="validate", message=message, exit_code=2, status="usage")
    run.error["fix"] = protect
    run.next_steps = [message]
    return False


def _sniff_upstream(options: InitOptions, transport: Any, kind: str | None) -> tuple[str | None, str | None]:
    """What answers on this machine: (kind, base URL). OpenAPI wins over MCP. (None, None): nothing answered.

    Without --upstream init reads the two default ports, 3000 (Node) and 8000 (uvicorn, FastAPI, MCP servers), in that order,
    so the first run finds an app on either. Nothing is written or paid; each probe is the one detection already makes.
    """
    candidates = (options.upstream,) if options.upstream else _UPSTREAM_CANDIDATES
    up = _upstream_transport(transport)
    if kind in {None, "api"}:
        for base in candidates:
            try:
                _found, detail = price_table.detect_openapi(base, up)
            except Exception:  # a probe that cannot finish is not an answer
                continue
            if detail.get("source") == "openapi":
                return "api", base
    if kind in {None, "mcp"}:
        mcp_first = (_MCP_UPSTREAM, _API_UPSTREAM)
        for base in candidates if (kind is None or options.upstream) else mcp_first:
            url = base.rstrip("/") + (options.mcp_path or "/mcp")
            try:
                _found, detail = price_table.detect_tools(url, up)
            except Exception:
                continue
            if _mcp_initialize_answered(detail):
                return "mcp", base
    return None, None


def _ask_charge_per_tool(console: _Console, url: str) -> bool:
    prompt = modes.KIND_DETECTED_PROMPT.format(url=url)
    while True:
        raw = console.ask(prompt)
        if raw == "":
            return True
        choice = raw.strip().lower()
        if choice in {"", "y", "yes"}:
            return True
        if choice in {"n", "no"}:
            return False


def _mcp_initialize_answered(detail: dict[str, Any]) -> bool:
    """``detect_tools`` got past initialize. It lists tools; it does not call one."""
    if detail.get("source") == "tools_list":
        return True
    return str(detail.get("detail") or "").startswith("tools/list")


def _switch_to_detected_mcp(
    run: _Run,
    options: InitOptions,
    console: _Console,
    existing: _Existing,
    transport: Any,
    openapi: dict[str, Any],
) -> bool:
    """True when the upstream spoke MCP initialize and this run will price tools instead of routes."""
    if run.kind_locked or options.kind == "mcp" or existing.state in {"own", "legacy"}:
        return False
    if openapi.get("source") == "openapi":
        return False
    upstream = options.upstream or _API_UPSTREAM
    url = upstream.rstrip("/") + (options.mcp_path or "/mcp")
    try:
        _found, detail = price_table.detect_tools(url, _upstream_transport(transport))
    except Exception:
        # A probe that cannot be completed is not an MCP server. Init keeps pricing HTTP routes.
        return False
    if not _mcp_initialize_answered(detail):
        return False
    if console.human:
        switch = _ask_charge_per_tool(console, url)
    else:
        switch = True
        if "kind_detected_mcp" not in run.warnings:
            run.warnings.append("kind_detected_mcp")
        run.kind_detected_note = modes.KIND_DETECTED_WARNING.format(url=url)
    if not switch:
        run.kind_locked = True
        return False
    options.kind = "mcp"
    run.kind = "mcp"
    run.kind_locked = True
    return True


def _priced_target(options: InitOptions, table: price_table.Catalog, price_list: PriceList) -> dict[str, Any]:
    """The first priced route or tool the unpaid challenge asks for."""
    if table.kind == "mcp":
        for row in table.rows:
            if row.target == price_table.MCP_DEFAULT:
                continue
            value = price_table.effective(table, row)
            if value == "free":
                continue
            looked = price_list.lookup_tool(row.target)
            return {
                "path": options.mcp_path,
                "tool": row.target,
                "price": int(value),
                "resource": looked.resource if looked is not None else f"route:{row.target}",
            }
        looked = price_list.lookup_tool(_MCP_CHECK_TOOL)
        return {
            "path": options.mcp_path,
            "tool": _MCP_CHECK_TOOL,
            "price": looked.sats if looked is not None else price_list.default_sats,
            "resource": looked.resource if looked is not None else f"route:{_MCP_CHECK_TOOL}",
        }
    for row in table.rows:
        if row.target == price_table.CATCH_ALL:
            continue
        value = price_table.effective(table, row)
        if value == "free":
            continue
        sample = price_table._sample(price_table.to_glob(row.target))
        looked = price_list.lookup("GET", sample)
        return {
            "path": sample,
            "tool": None,
            "price": int(value),
            "resource": looked.resource if looked is not None else "route:default",
        }
    looked = price_list.lookup("GET", "/satsgate-check")
    return {
        "path": "/satsgate-check",
        "tool": None,
        "price": looked.sats if looked is not None else price_list.default_sats,
        "resource": looked.resource if looked is not None else "route:default",
    }


def _app_route(
    options: InitOptions, table: price_table.Catalog, price_list: PriceList, target: dict[str, Any], api_key: str
) -> dict[str, Any]:
    keys = {
        "x402": price_list.usdc != "off",
        "key_preview": key_preview(api_key),
        "fingerprint": key_fingerprint(api_key),
        "x402_mode": price_list.usdc if price_list.usdc != "off" else None,
    }
    if table.kind == "mcp":
        tools: dict[str, int | str] = {}
        default: int | str = price_list.default_sats
        for row in table.rows:
            if row.target == price_table.MCP_DEFAULT:
                value = price_table.effective(table, row)
                default = "free" if value == "free" else int(value)
                continue
            value = price_table.effective(table, row)
            if row.price is None and value != "free":
                continue
            tools[row.target] = "free" if value == "free" else int(value)
        return {
            "name": _MCP_ROUTE,
            "kind": "mcp",
            "path": options.mcp_path,
            "default": default,
            "tools": tools,
            "resource": target["resource"],
            **keys,
        }
    return {
        "name": str(target["resource"]).removeprefix("route:"),
        "kind": "api",
        "path": target["path"],
        "price_sats": target["price"],
        "access": "per_request",
        "resource": target["resource"],
        **keys,
        "routes": len(price_list.prices) + 1,
        "free_paths": len(price_list.free),
        "methods": sorted(price_table.API_METHODS),
    }


def _probe_in_app(run: _Run, client: SatsgateClient, options: InitOptions, target: dict[str, Any]) -> bool:
    """One unpaid challenge from the SDK. Nothing is paid or charged."""
    kwargs: dict[str, Any] = {"resource": target["resource"], "amount_sats": target["price"]}
    if run.x402:
        kwargs["usdc"] = run.usdc_mode or "test"
        kwargs["resource_url"] = _public_url(options).rstrip("/") + str(target["path"])
    try:
        challenge = client.paywall_challenge(**kwargs)
    except SatsgateError as exc:
        _fail_probe(run, _error_code(exc))
        return False
    if int(challenge.amount_sats) != int(target["price"]):
        _fail(
            run,
            code="test_402",
            step="test_402",
            message=f"The test challenge was not {target['price']} sats.",
            exit_code=1,
            status="failed",
        )
        return False
    rail_x402 = False
    if run.x402 and challenge.usdc_offered:
        problem = x402_offer_problem(challenge.payment_required or "", run.usdc_mode or "test")
        if problem is not None:
            code, message = problem
            _fail(run, code=code, step="test_402", message=message, exit_code=1, status="failed")
            return False
        rail_x402 = True
    run.test_402 = {"ok": True, "rail_lightning": True, "rail_x402": rail_x402, "debited": False}
    if challenge.macaroon and challenge.payment_hash:
        run.probe_macaroon = challenge.macaroon
        run.probe_payment_hash = challenge.payment_hash
    return True


def _remember_mode(run: _Run, root: Path, mode: str, kind: str, prices_file: str, *, target: str | None = None) -> None:
    modes.record_mode(root, mode, kind, prices_file, target=target)
    path = modes.mode_file_path(root, mode)
    existed = path.exists() and not path.is_symlink()
    # A pending gate record written earlier in this run is still "created": the final write clears pending.
    prior = run.files.get(_rel(root, path))
    state = "created" if prior == "created" else ("updated" if existed else "created")
    _mark(run, root, path, state, restricted=True)


def _remember_pending_gate(run: _Run, root: Path, options: InitOptions) -> None:
    """A gate attempt records the mode as soon as the account file exists, before the site does.

    A later command without --mode then stays on the gate. A mode another setup already recorded is left alone.
    """
    if options.mode != "gate":
        return
    account = _account_path(root)
    if not account.is_file() or account.is_symlink():
        return
    mode_path = modes.mode_file_path(root, "gate")
    if mode_path.is_symlink():
        return
    if mode_path.is_file():
        try:
            data = json.loads(mode_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict) and data.get("mode") in modes.MODES:
            return
    yaml_path = _yaml_path(root, options)
    if yaml_path.exists() and not yaml_path.is_symlink():
        return
    modes.record_mode(root, "gate", "api", gate_flow.GATE_FILE, pending=True)
    _mark(run, root, mode_path, "created", restricted=True)


def _cloudflare_steps(steps: list[str]) -> list[str]:
    """Workers has no local server command. Blank lines and uvicorn hints do not apply."""
    return [step for step in steps if step.strip() and "uvicorn" not in step]


def _fill_app_steps(run: _Run, options: InitOptions, price_list: PriceList, prices_name: str) -> None:
    summary = modes.prices_summary(price_list, prices_name, price_list.usdc)
    on_cloudflare = options.target == "cloudflare"
    usdc_followup = (
        on_cloudflare
        and run.table_kept
        and not options.redetect
        and not _all_prices(options)
        and (options.usdc is not None or bool(options.want_usdc))
    )
    if usdc_followup:
        steps: list[str] = []
    else:
        steps = modes.closing_lines(
            options.mode or run.mode, run.kind, summary, prices_file=prices_name, cloudflare=on_cloudflare
        )
        if "env_not_gitignored" in run.warnings:
            steps.append("Add .env to .gitignore so the keys are not committed: echo .env >> .gitignore")
        if run.lud21 and run.lud21.get("supported") is False:
            steps.append(guide.guide_step("init", replace=True))
    steps.extend(_usdc_steps(run, options))
    if not usdc_followup:
        if run.terms_url:
            steps.append(_terms_line(run))
        if run.kind_detected_note:
            steps.append(run.kind_detected_note)
        if not (run.terms is not None and not run.terms.get("can_charge")):
            steps.append(modes.READY)  # last, as in the proxy closing; terms_required ends with the terms line instead
    if on_cloudflare:
        steps = _cloudflare_steps(steps)
    run.next_steps = steps
    run.prices_file = prices_name
    # On Cloudflare the app runs from src/, next to the prices file.
    run.snippet = modes.snippet_for(options.mode or run.mode, run.kind, modes.PRICES_FILE if on_cloudflare else prices_name)
    if options.mode == "sdk":
        run.start_command = None
    elif run.kind == "mcp":
        run.start_command = modes.start_mcp()
    else:
        run.start_command = modes.start_protect()


def _finish_in_app(
    run: _Run,
    options: InitOptions,
    console: _Console,
    root: Path,
    account: SatsgateClient,
    peeked: dict[str, Any],
    sdk_transport: Any,
    transport: Any,
    existing: _Existing,
    request: str | None,
    raw_url: str,
) -> None:
    """Protect and SDK: the same account and price table, then a prices file instead of a proxy."""
    _kept_prices, kept_raw, _prices_problem = modes.load_prices(root, options.prices_out)
    kept_prices = _kept_prices is not None and isinstance(kept_raw, dict)
    kept_text: str | None = None
    kept_table = price_table.from_prices(kept_raw) if kept_prices and isinstance(kept_raw, dict) else None
    if (
        kept_prices
        and not options.redetect
        and isinstance(kept_raw, dict)
        and kept_raw.get("kind", "api") == (options.kind or "api")
        and _has_listed_rows(kept_table)
    ):
        # A prices file that loads is a table, like satsgate-proxy.yaml: a re-run keeps it, with the --price flags on top.
        table = price_table.from_prices(kept_raw)
        run.table_kept = True
        run.config_state = "kept"
        kept_text = files.read_text(_prices_path(root, options))
        name = _prices_path(root, options).name
        again = "your MCP server" if (options.kind or "api") == "mcp" else "your API"
        noun = "tool=SATS" if (options.kind or "api") == "mcp" else "/route=SATS"
        console.step(
            f"Prices: keeping the table in {name}. To change a price, run satsgate price {noun}. To read {again} again, run satsgate init --redetect."
        )
        table = _apply_mode_carry(run, options, console, table)
        try:
            price_table.apply_flags(table, _all_prices(options))
        except price_table.CatalogError as exc:
            _fail(run, code="bad_price", step="validate", message=str(exc), exit_code=2, status="usage")
            return
        run.catalog = price_table.to_json(table)
        run.detection = {key: value for key, value in dict(table.detection).items() if key != "state"}
    else:
        probe_existing = existing
        if (
            kept_prices
            and options.redetect
            and kept_table is not None
            and isinstance(kept_raw, dict)
            and kept_raw.get("kind", "api") == (options.kind or "api")
        ):
            probe_existing = _Existing(state="own", table=kept_table, kind=kept_table.kind)
        table = _build_table(run, options, console, probe_existing, transport)
        if table is None:
            if run.status == "redetect_failed":
                _mark(run, root, _prices_path(root, options), "unchanged", restricted=True)
            return
        if kept_prices and (options.redetect or not _has_listed_rows(kept_table)) and kept_raw.get("kind", "api") == table.kind:
            _carry_prices(table, price_table.from_prices(kept_raw))
            kept_text = files.read_text(_prices_path(root, options))
            run.config_state = "redetected"
    if kept_prices and kept_raw.get("usdc") in {"off", "test", "live"}:
        table.usdc = str(kept_raw["usdc"])
    mode = _decide_usdc(
        run,
        root,
        console,
        account,
        options,
        request,
        table.usdc,
        automatic=not kept_prices or request is not None,
    )
    if mode is None:
        return
    table.usdc = mode
    if console.human:
        console.step(_prices_intro(table))
        price_table.review(
            table,
            console.ask,
            console.say,
            can_toggle_usdc=run.evm_verified,
            usdc_on_mode=request if request in {"live", "test"} else (mode if mode != "off" else "live"),
            ui=console.ui,
        )
        mode = table.usdc
    run.x402 = mode != "off"
    if run.x402:
        run.usdc_mode = mode
        run.usdc_status = "on"
        if not _prepare_env(
            run, root, console, run.api_key, None, extra={"SATSGATE_PUBLIC_URL": _public_url(options)}
        ):
            return
    elif run.usdc_status != "pending":
        run.usdc_mode = None
        run.usdc_status = "off"
    document = modes.prices_document(table)
    text = json.dumps(document, indent=2) + "\n"
    prices_path = _place_file(
        run,
        root,
        _prices_path(root, options),
        console,
        text,
        step="write_prices",
        prices_mode=options.mode or run.mode,
        allow_update_from=kept_text,
    )
    if prices_path is None:
        return
    try:
        price_list = PriceList.load(prices_path)
    except PricesError as exc:
        _fail(run, code="prices_file_invalid", step="write_prices", message=str(exc), exit_code=1, status="failed")
        return
    prices_name = _rel(root, prices_path)
    _terms_point(run, options, console, peeked, sdk_transport, raw_url, "before_check")
    charge_ok = run.terms is None or bool(run.terms["can_charge"])
    target = _priced_target(options, table, price_list)
    probe = _client(raw_url, run.api_key, sdk_transport)

    def probe_and_check() -> bool:
        if not _probe_in_app(run, probe, options, target):
            return False
        console.step(_check_ok_text(target["price"], bool(target.get("tool")), mode=options.mode or run.mode))
        settings = SimpleNamespace(core_base_url=raw_url, api_key=run.api_key)
        _check_lud21(run, settings, sdk_transport, target["resource"])
        save_last_check(run, root, run.payee or "", (run.lud21 or {}).get("supported"))
        return True

    try:
        if charge_ok:
            console.step("Check: one unpaid request, to see the 402 a buyer gets. Nothing is paid.")
        if charge_ok and not probe_and_check():
            if not (
                run.error
                and run.error.get("code") == "x402_mainnet_disabled"
                and request is None
                and existing.state != "own"
            ):
                return
            run.exit_code, run.status, run.error, run.test_402 = 0, "ready", None, None
            run.warnings.append("usdc_live_unavailable")
            table.usdc = "off"
            run.x402, run.usdc_mode, run.usdc_status = False, None, "off"
            document = modes.prices_document(table)
            text = json.dumps(document, indent=2) + "\n"
            files.atomic_write(prices_path, text, mode=0o644)
            from satsgate.syncstate import record_digest

            record_digest(root, prices_path)
            _mark(run, root, prices_path, "updated", restricted=True)
            price_list = PriceList.load(prices_path)
            target = _priced_target(options, table, price_list)
            if not probe_and_check():
                return
        if charge_ok and not _offer_other_address(run, console, account, probe_and_check):
            return
    finally:
        probe.close()
    if run.lud21 and run.lud21.get("supported") is False and not console.human:
        run.address_options = guide.address_options()
    run.route = _app_route(options, table, price_list, target, run.api_key)
    run.catalog = price_table.to_json(table)
    run.detection = {key: value for key, value in dict(table.detection).items() if key != "state"}
    _fill_app_steps(run, options, price_list, prices_name)
    if options.target == "fly":
        if not _write_dockerignore(run, root):
            return
        run.on_fly = True
        launch_app, existing_app, ignored = _fly_app_for_code(run, root, options)
        # Only the first time: with a fly.toml here, the seller's Dockerfile or build is already chosen.
        checks = fly_deploy.preflight(root) if launch_app else []
        for item in checks:
            _warn_once(run, item["code"])
        run.target_block = fly_deploy.protect_target(
            folder=root.name, app=launch_app, existing_app=existing_app, preflight=checks
        )
        run.fly_person = fly_deploy.app_person_lines(
            app=launch_app, existing_app=existing_app, ignored_name=ignored, preflight=checks
        )
        # Current Fly apps with a project key apply saved prices live; older versions still redeploy.
        run.next_steps = [_fly_price_step(step) for step in run.next_steps]
        run.next_steps.insert(0, "Deploy to Fly: run target.commands in order.")
    elif options.target == "cloudflare":
        if not _cloudflare_files(run, root, options, table):
            return
    # A person gets the exact command in "Action needed" and in the last line; the core text names other ways.
    if run.terms and run.terms.get("next_step") and not console.human:
        run.next_steps.insert(0, str(run.terms["next_step"]))
    if not charge_ok:
        run.status = "terms_required"
    _fill_actions(run, options, human=console.human)
    _remember_mode(
        run,
        root,
        options.mode or run.mode,
        run.kind,
        prices_name,
        target=options.target if options.target in {"fly", "cloudflare"} else None,
    )
    _finish_success(run, console)


def _cloudflare_files(run: _Run, root: Path, options: InitOptions, table: price_table.Catalog) -> bool:
    """--target cloudflare: wrangler.jsonc, src/worker.py and pyproject.toml, then the target block and person lines.

    A file that is already here is not edited (a re-run leaves init's own files as they are); preflight says
    what a file that init did not write still needs.
    """
    run.on_cloudflare = True
    checks = cf_deploy.preflight(root)
    name = options.app_name or _cloudflare_worker_name(root)
    written: list[str] = []
    for relative, text, marker in (
        (cf_deploy.WRANGLER, cf_deploy.render_wrangler(name), cf_deploy.MARKER),
        (cf_deploy.WORKER, cf_deploy.render_worker(), cf_deploy.WORKER_MARKER),
        (cf_deploy.PYPROJECT, cf_deploy.render_pyproject(name, run.kind), cf_deploy.PYPROJECT_MARKER),
    ):
        path = root / relative
        if path.is_symlink():
            _fail(
                run,
                code="symlink_refused",
                step="write",
                message=f"{relative} is a symlink. Replace it with a regular file.",
                exit_code=3,
                status="symlink_refused",
            )
            return False
        if path.exists():
            current = cf_deploy.read_text(path)
            if current is not None and current.startswith(marker):
                _mark(run, root, path, "unchanged", restricted=True)  # init's own file: a re-run leaves it as it is
            continue
        files.atomic_write(path, text, mode=0o644)
        _mark(run, root, path, "created", restricted=True)
        written.append(relative)
    if written:
        written.append(run.prices_file or cf_deploy.PRICES)
    for item in checks:
        _warn_once(run, item["code"])
    windows = cf_deploy.on_windows()
    path = fly_deploy.check_path(table) if run.kind == "api" else "/mcp"
    run.target_block = cf_deploy.target_block(name=name, kind=run.kind, path=path, preflight=checks, windows=windows)
    run.fly_person = cf_deploy.person_lines(
        name=name, written=written, kind=run.kind, path=path, preflight=checks, windows=windows
    )
    run.start_command = cf_deploy.DEV
    run.next_steps = _cloudflare_steps([cf_deploy.price_step(step) for step in run.next_steps])
    run.next_steps.insert(0, "Deploy to Cloudflare: run target.commands.")
    return True


def _cloudflare_worker_name(root: Path) -> str:
    """The name in init's own wrangler.jsonc when it is here, so a re-run prints the same Worker."""
    text = cf_deploy.read_text(root / cf_deploy.WRANGLER)
    if text and text.startswith(cf_deploy.MARKER):
        found = re.search(r'"name"\s*:\s*"([a-z0-9-]+)"', text)
        if found:
            return found.group(1)
    return cf_deploy.worker_name_from(root.name)


def _fly_price_step(step: str) -> str:
    """protect and sdk on Fly: current apps apply saved prices live; older versions redeploy."""
    if "satsgate price" not in step:
        return step
    live = "With a project key (sgp_) and the prices file, current protect and SDK apps apply saved prices live without a restart. Restart only for an older version or a manual file edit."
    sdk_live = "With a project key (sgp_), current SDK apps apply saved prices live without a restart. Restart only for an older version or a manual file edit."
    fly_live = (
        "With the current version and project key (sgp_), saved prices apply live in memory. "
        f"Redeploy with {fly_deploy.APP_DEPLOY} only for an older version or a manual file edit."
    )
    if live in step:
        return step.replace(live, fly_live)
    if sdk_live in step:
        return step.replace(sdk_live, fly_live)
    for ending in ("then restart your app.", "then restart your code."):
        if step.endswith(ending):
            return step[: -len(ending)] + fly_live
    return step


def _fly_app_for_code(run: _Run, root: Path, options: InitOptions) -> tuple[str | None, str | None, str | None]:
    """Protect and SDK on Fly: (name for fly launch, name read from fly.toml, --app-name that was not used).

    A fly.toml here means the app exists or the seller manages it: no fly launch, the file is not touched.
    Without one, --app-name wins; else the folder name plus 6 hex characters that a re-run repeats.
    """
    current = fly_deploy.read_text(root / "fly.toml")
    if current is not None or (root / "fly.toml").is_symlink():
        app, _image = fly_deploy.parse_fly_toml(current or "")
        existing = app if app and fly_deploy.valid_app_name(app) else None
        ignored = options.app_name if options.app_name and options.app_name != existing else None
        if ignored:
            _warn_once(run, "app_name_ignored")
        return None, existing, ignored
    if options.app_name:
        return options.app_name, None, None
    seed = f"{root.resolve()}|{key_fingerprint(run.account_key) if run.account_key else ''}"
    name = fly_deploy.app_name_from(root.name, fly_deploy.stable_suffix(seed))
    return name, None, None


_EXAMPLE_FLAGS = (
    " --json",
    " --lightning-address you@wallet.example",
)


def _person_fix(fix: str, options: InitOptions | None = None) -> str:
    """A person is asked for what an agent must pass: drop --json and the example values from a fixed command.

    A --public-url the person typed stays; only the example https://api.example.com of the fixed commands is dropped.
    """
    for flag in _EXAMPLE_FLAGS:
        fix = fix.replace(flag, "")
    if options is None or options.public_url != "https://api.example.com":
        fix = fix.replace(" --public-url https://api.example.com", "")
    return fix


def _fail_fix(run: _Run, *, code: str, message: str, fix: str) -> None:
    _fail(run, code=code, step="validate", message=message, exit_code=2, status="error")
    run.fix = fix


def _reject_fly_flags(run: _Run, options: InitOptions) -> bool:
    """Flag combinations that cannot deploy. True when init may continue."""
    if not options.target:
        return True
    if options.target == "cloudflare":
        return _reject_cloudflare_flags(run, options)
    if options.docker:
        _fail_fix(run, code="target_flag_conflict", message=fly_deploy.MSG_DOCKER, fix=fly_deploy.FIX_UPSTREAM)
        return False
    if options.mode == "gate":
        _fail_fix(run, code="target_mode_unsupported", message=fly_deploy.MSG_GATE, fix=fly_deploy.FIX_GATE)
        return False
    if options.app_name and not fly_deploy.valid_app_name(options.app_name):
        _fail_fix(run, code="app_name_invalid", message=fly_deploy.MSG_APP, fix=fly_deploy.FIX_APP)
        return False
    if options.upstream and not fly_deploy.upstream_reachable(options.upstream):
        _fail_fix(
            run,
            code="upstream_not_reachable_from_target",
            message=fly_deploy.unreachable_message(options.upstream),
            fix=fly_deploy.FIX_UPSTREAM,
        )
        return False
    if options.mode is None:
        options.mode = "proxy"
        run.fly_implied = True
    return True


def _reject_cloudflare_flags(run: _Run, options: InitOptions) -> bool:
    """--target cloudflare: protect only (API or MCP). True when init may continue."""
    if options.docker:
        _fail_fix(run, code="target_flag_conflict", message=cf_deploy.MSG_DOCKER, fix=cf_deploy.FIX_DOCKER)
        return False
    if options.mode == "gate":
        _fail_fix(run, code="target_mode_unsupported", message=fly_deploy.MSG_GATE, fix=fly_deploy.FIX_GATE)
        return False
    if options.mode == "proxy":
        _fail_fix(run, code="target_mode_unsupported", message=cf_deploy.MSG_PROXY, fix=cf_deploy.FIX_PROXY)
        return False
    if options.mode == "sdk":
        _fail_fix(run, code="target_mode_unsupported", message=cf_deploy.MSG_SDK, fix=cf_deploy.FIX_SDK)
        return False
    if options.app_name and not cf_deploy.valid_worker_name(options.app_name):
        _fail_fix(run, code="app_name_invalid", message=cf_deploy.MSG_NAME, fix=cf_deploy.FIX_NAME)
        return False
    options.mode = "protect"
    if not options.prices_out:
        # Cloudflare uploads only src/, so the prices file lives there, next to src/worker.py.
        options.prices_out = cf_deploy.PRICES
    return True


def _fly_app_name(root: Path, options: InitOptions) -> tuple[str | None, bool]:
    """The app name, and whether it is invalid. An existing fly.toml wins, and is not rewritten."""
    current = fly_deploy.read_text(root / "fly.toml")
    if current is not None:
        app, _image = fly_deploy.parse_fly_toml(current)
        if app and fly_deploy.valid_app_name(app):
            return app, False
        return None, True
    if options.app_name:
        return options.app_name, False
    name = fly_deploy.app_name_from(root.name, fly_deploy.new_suffix())
    if not fly_deploy.valid_app_name(name):
        return None, True
    return name, False


def _apply_fly_public_base(run: _Run, options: InitOptions, existing: _Existing, usdc_on: bool) -> None:
    """USDC on Fly, with no --public-url, pays at https://<app>.fly.dev. The YAML host stays 127.0.0.1."""
    if not usdc_on or options.target != "fly" or options.mode != "proxy" or not run.fly_app:
        return
    if run.explicit_public is not None or existing.public_base:
        return
    options.public_url = fly_deploy.public_url(run.fly_app)


def _place_fly_toml(run: _Run, root: Path, app: str, version: str) -> tuple[str, str, bool] | None:
    """Write fly.toml once. An existing file is kept, including one `fly launch` rewrote. None on a symlink."""
    path = root / "fly.toml"
    if path.is_symlink():
        _fail(
            run,
            code="symlink_refused",
            step="write_fly",
            message=f"{path.name} is a symlink and was not written. Replace it with a regular file.",
            exit_code=3,
            status="symlink_refused",
        )
        return None
    text = fly_deploy.render_fly_toml(app, version)
    current = fly_deploy.read_text(path)
    image = fly_deploy.image_ref(version)
    created = False
    if current is None:
        files.atomic_write(path, text, mode=0o644)
        _mark(run, root, path, "created", restricted=True)
        created = True
    else:
        parsed, parsed_image = fly_deploy.parse_fly_toml(current)
        if current != text and parsed and fly_deploy.valid_app_name(parsed):
            app = parsed
            if parsed_image:
                image = parsed_image
        _mark(run, root, path, "unchanged", restricted=True)
    return app, image, created


def _attach_fly_proxy(run: _Run, options: InitOptions, root: Path, table: price_table.Catalog | None) -> bool:
    """Record the Fly block. With --target, place fly.toml. A later init finds the marker and keeps the block."""
    marker = fly_deploy.read_text(root / "fly.toml")
    marker_hit = bool(marker) and fly_deploy.written_by_init(marker)
    if options.target != "fly" and not marker_hit:
        return True
    if options.mode not in {None, "proxy"} and options.target != "fly":
        return True
    app = run.fly_app
    image = fly_deploy.image_ref(proxy_version)
    created = False
    if options.target == "fly" and (options.mode or run.mode) == "proxy":
        if not app:
            app, bad = _fly_app_name(root, options)
            if bad or not app:
                _fail_fix(run, code="app_name_invalid", message=fly_deploy.MSG_APP, fix=fly_deploy.FIX_APP)
                return False
        placed = _place_fly_toml(run, root, app, proxy_version)
        if placed is None:
            return False
        app, image, created = placed
        run.fly_app = app
    elif marker:
        parsed, parsed_image = fly_deploy.parse_fly_toml(marker)
        if not parsed:
            return True
        app = parsed
        run.fly_app = app
        if parsed_image:
            image = parsed_image
        _mark(run, root, root / "fly.toml", "unchanged", restricted=True)
    else:
        return True
    run.on_fly = True
    path = fly_deploy.check_path(table)
    run.target_block = fly_deploy.proxy_target(
        app=app,
        image=image,
        path=path,
        upstream=options.upstream or "",
        address=run.payee or options.lightning_address or "you@wallet.example",
        folder=root.name,
        kind=run.kind,
    )
    public = str(run.target_block["public_url"])
    run.fly_person = fly_deploy.person_lines(created=created, app=app, image=image, public=public, path=path)
    return True


def _write_dockerignore(run: _Run, root: Path) -> bool:
    path = root / ".dockerignore"
    if path.is_symlink():
        _fail(
            run,
            code="symlink_refused",
            step="write_dockerignore",
            message=f"{path.name} is a symlink and was not written. Replace it with a regular file.",
            exit_code=3,
            status="symlink_refused",
        )
        return False
    current = path.read_text(encoding="utf-8") if path.exists() else None
    text, changed = fly_deploy.dockerignore_text(current)
    if current is None:
        files.atomic_write(path, text, mode=0o644)
        _mark(run, root, path, "created", restricted=True)
    elif changed:
        files.atomic_write(path, text, mode=0o644)
        _mark(run, root, path, "updated", restricted=True)
    else:
        _mark(run, root, path, "unchanged", restricted=True)
    return True


def _in_home(root: Path) -> bool:
    """True when init is running in the home folder. A path we cannot resolve is not home."""
    return account_store.is_home(root)


def _literal_route_path(route: Any) -> str | None:
    """A concrete HTTP path, or None for a wildcard or a path_regex route.

    A glob compiled by the proxy escapes a literal ``+ ( | {`` and never writes a
    shorthand such as ``\\d``. A hand-written ``path_regex`` that still has those
    marks is not a single path, so it is skipped.
    """
    compiled = getattr(route, "pattern", None)
    pattern = getattr(compiled, "pattern", None)
    if not isinstance(pattern, str) or not pattern.startswith("^/") or not pattern.endswith("$"):
        return None
    if any(token in pattern for token in ("[^/]", "(?:", ".*", "[", "?", "*")):
        return None
    body = pattern[1:-1]
    out: list[str] = []
    index = 0
    while index < len(body):
        char = body[index]
        if char == "\\":
            if index + 1 >= len(body):
                return None
            escaped = body[index + 1]
            if escaped in "dwsDWS":
                return None
            out.append(escaped)
            index += 2
            continue
        if char in "+(|{":
            return None
        out.append(char)
        index += 1
    text = "".join(out)
    if not text.startswith("/") or any(mark in text for mark in "*?["):
        return None
    return text


def _proxy_route_rows(settings: Settings) -> list[dict[str, Any]]:
    """Route rows for the live-price check. ``Route`` has no ``path`` field; wildcards are skipped."""
    rows: list[dict[str, Any]] = []
    for route in getattr(settings, "routes", ()) or ():
        policy = getattr(route, "mcp", None)
        if policy is not None:
            path = getattr(policy, "literal_path", None)
            if isinstance(path, str) and path.startswith("/") and not any(mark in path for mark in "*?["):
                rows.append({"kind": "mcp", "path": path})
            continue
        path = _literal_route_path(route)
        if path is None:
            continue
        row: dict[str, Any] = {"kind": "api", "path": path}
        price = getattr(route, "price_sats", None)
        if isinstance(price, int) and not isinstance(price, bool):
            row["price_sats"] = price
        rows.append(row)
    return rows


def _note_running_price(run: _Run, console: _Console, settings: Settings, transport: Any) -> None:
    """Warn when a proxy that is already running still charges the old price. Best-effort.

    A warning never fails the command that asked. Any problem here is ignored.
    """
    try:
        if transport is not None and not hasattr(transport, "health"):
            return
        health = None if transport is None else getattr(transport, "health")
        note = liveprice.note_mismatch(
            run.warnings, _proxy_route_rows(settings), settings.host, int(settings.port), transport=health
        )
        if note:
            console.step(note)
    except Exception:
        return


def _session_or_account_key(root: Path) -> str:
    from satsgate.machine_store import read_session_key

    return read_session_key() or _read_account_key(_account_path(root)) or ""


def _folder_configured(root: Path, options: InitOptions, existing: _Existing) -> bool:
    if not account_store.is_project(root):
        return False
    if not _session_or_account_key(root):
        return False
    mode = options.mode or "proxy"
    if mode == "gate":
        return (root / gate_flow.GATE_FILE).is_file()
    if mode in {"protect", "sdk"}:
        return _prices_path(root, options).is_file()
    return existing.state in {"own", "legacy"}


def _is_reconfig(
    options: InitOptions, *, supplied_mode: str | None, supplied_upstream: str | None, supplied_public: str | None, recorded: str | None
) -> bool:
    if options.redetect or options.new_account or options.target or options.prices or options.paid_tools or options.path:
        return True
    if supplied_upstream or supplied_public or options.rotate_secret:
        return True
    if supplied_mode and supplied_mode != (recorded or options.mode):
        return True
    return False


def _saved_check(run: _Run, options: InitOptions, console: _Console, root: Path, transport: Any, existing: _Existing) -> None:
    """One unpaid check against the saved proxy config, when this folder has one."""
    if (options.mode or run.mode) != "proxy" or existing.state not in {"own", "legacy"}:
        if (options.mode or run.mode) in {"protect", "sdk"}:
            action = "tool call" if (options.kind or run.kind) == "mcp" else "request"
            console.step(f"Check: your app was not checked from here; start it and make one unpaid {action}.")
        return
    sdk_transport, proxy_transport = _split_transport(transport)
    try:
        settings = load_settings(_yaml_path(root, options), env_file=str(root / ".env"))
    except (ConfigError, OSError) as exc:
        console.step(f"! The saved proxy config could not be checked ({exc}).")
        return
    target = _probe_target(options, settings, existing.table)
    console.step(
        "Check: one unpaid request through a temporary in-memory copy of your proxy config, "
        "to see the 402 a buyer gets. Your real proxy is not touched. Nothing is paid."
    )
    if not _probe(
        run,
        settings,
        proxy_transport,
        sdk_transport,
        target["path"],
        mcp_tool=target["tool"],
        price_sats=target["price"],
        resource=target["resource"],
    ):
        return
    console.step(_check_ok_text(target["price"], bool(target["tool"]), mode="proxy"))
    _note_running_price(run, console, settings, transport)


def _focused_address(
    options: InitOptions, console: _Console, transport: Any, run: _Run, root: Path, existing: _Existing
) -> bool:
    run.focused = "address"
    sdk_transport, _proxy = _split_transport(transport)
    key = _session_or_account_key(root)
    info = _validate_saved_key(run, run.api_url, key, sdk_transport)
    if run.exit_code != 0 or not isinstance(info, dict):
        return True
    run.account_key = key
    run.reused_account = True
    run.client_id = int(info.get("client_id") or 0)
    old = normalize_address(info.get("payee_lightning_address"))
    if old:
        console.step(f"Lightning Address: buyers pay {old}, saved on this account.")
    if console.human and old:
        console.say("This changes the Lightning Address for every project on this account.")
        confirm = console.ask(f"Change the Lightning Address {old}? [y/N] ").strip().lower()
        if confirm not in {"y", "yes"}:
            console.say("Nothing was changed.")
            run.focused = "stopped"
            run.status = "stopped"
            return True
        typed = console.ask("New Lightning Address: ").strip()
        if not typed:
            console.say("Nothing was changed.")
            run.focused = "stopped"
            run.status = "stopped"
            return True
        options.lightning_address = typed
    checked = _lud21_at_address(
        run,
        console,
        options,
        normalize_address(options.lightning_address),
        transport,
        stored=old,
        last_check=_last_check_address(root),
        root=root,
    )
    if checked is None or run.exit_code != 0:
        return True
    client = _client(run.api_url, key, sdk_transport)
    try:
        if not _set_payee(run, client, checked, replace=True):
            return True
    finally:
        client.close()
    run.payee = checked
    options.lightning_address = checked
    _saved_check(run, options, console, root, transport, existing)
    if run.exit_code == 0:
        console.say(f"Ready. Lightning Address changed: {old} -> {checked}")
    return True


def _hosted_gate_prices_line(doc: dict[str, Any] | None) -> str | None:
    """Prices for a hosted gate: only the routes and free paths saved in this folder.

    A path that is not listed is not sold. The proxy's default free paths do not apply here.
    """
    if not isinstance(doc, dict):
        return None
    routes = doc.get("routes") if isinstance(doc.get("routes"), dict) else {}
    paid: list[str] = []
    free_in_routes: list[str] = []
    for path, sats in routes.items():
        if not isinstance(path, str) or not path:
            continue
        if isinstance(sats, str) and sats.strip().lower() == "free":
            free_in_routes.append(path)
            continue
        if isinstance(sats, int) and not isinstance(sats, bool):
            paid.append(path)
    saved = doc.get("free")
    listed = [str(path) for path in saved if isinstance(path, str) and path] if isinstance(saved, list) else []
    paid_set = set(paid)
    free = [path for path in listed if path not in paid_set]
    seen = set(free)
    for path in free_in_routes:
        if path not in seen and path not in paid_set:
            free.append(path)
            seen.add(path)
    paid_count, free_count = len(paid), len(free)
    if paid_count == 0 and free_count == 0:
        return None
    route_word = "route" if paid_count == 1 else "routes"
    command = f"{invocation.cli()} price"
    if free_count == 0:
        return f"Prices: {paid_count} paid {route_word}. Paths not listed are not sold. Full list: {command}"
    path_word = "path" if free_count == 1 else "paths"
    return (
        f"Prices: {paid_count} paid {route_word}, {free_count} free {path_word}. "
        f"Paths not listed are not sold. Full list: {command}"
    )


def _summarize_hosted_gate(
    options: InitOptions, console: _Console, transport: Any, run: _Run, root: Path, key: str
) -> None:
    """One line for the site in this folder, plus its prices. A lookup that fails does not fail the run."""
    doc = gate_flow.read_gate_file(root)
    slug: str | None = None
    if isinstance(doc, dict):
        raw = doc.get("site")
        if isinstance(raw, str):
            try:
                slug = gate_flow.check_slug(raw)
            except gate_flow.GateError:
                slug = None
    state = "missing"
    if slug:
        from satsgate.status import _sites

        looked = _sites(run.api_url, key, transport)
        if looked is None:
            state = "unknown"
        else:
            item = next((row for row in looked.get("items") or [] if row.get("slug") == slug), None)
            if item is None:
                slug = None
                state = "missing"
            else:
                state = "live" if item.get("live") else "waiting"
    if state == "live":
        line = f"Hosted gate: site {slug} is live"
        run.gate = {"site": slug, "live": True}
    elif state == "waiting":
        line = f"Hosted gate: site {slug} not live yet"
        run.gate = {"site": slug, "live": False}
    elif state == "unknown":
        line = f"Hosted gate: site {slug} (could not check right now)"
        run.gate = {"site": slug, "live": None}
    else:
        line = f"Hosted gate: no site set up in this folder. Run {invocation.cli()} init --mode gate to set it up."
        run.gate = {"site": None, "live": None}
    if not console.human:
        return
    console.say(line)
    if state in {"live", "waiting", "unknown"}:
        prices = _hosted_gate_prices_line(doc)
        if prices:
            console.say(prices)
    if state == "live" and run.exit_code == 0:
        console.say("Ready.")
    else:
        console.say(f"Run {invocation.cli()} status to see what is left.")


def _print_init_upload_notice(
    console: _Console | None,
    result: Any,
    *,
    pending: bool,
    url_changed: bool,
    turned_off: bool,
    test_mode: bool,
) -> None:
    if console is None or not console.human:
        return
    from satsgate.publicurl import OLD_CORE_LOCAL, UPLOAD_FAIL_OFF, UPLOAD_FAIL_PENDING, UPLOAD_FAIL_URL
    from satsgate.usdcnotice import pending_hint

    status = getattr(result, "status", "ok")
    if status == "failed":
        if pending:
            console.say(UPLOAD_FAIL_PENDING)
            console.say(pending_hint(test_mode=test_mode, remote=False))
        elif url_changed:
            console.say(UPLOAD_FAIL_URL)
        elif turned_off:
            console.say(UPLOAD_FAIL_OFF)
        return
    if status == "old_core_public_url" and url_changed:
        console.say(OLD_CORE_LOCAL)


def _record_init_upload_failure(root: Path, *, pending: bool, url_changed: bool, turned_off: bool, mode: str | None) -> None:
    from satsgate.syncstate import record_digest

    yaml_path = root / "satsgate-proxy.yaml"
    if not yaml_path.is_file():
        return
    if pending:
        kwargs: dict[str, Any] = {"sync_warning": "usdc_needs_public_url", "pending_upload": True}
        if mode in {"live", "test"}:
            kwargs["pending_usdc_mode"] = mode
        record_digest(root, yaml_path, **kwargs)
    elif url_changed or turned_off:
        record_digest(root, yaml_path, sync_warning="", pending_usdc_mode=None, pending_upload=True)


def _upload_after_usdc(
    run: _Run,
    root: Path,
    *,
    explicit_off: bool = False,
    console: _Console | None = None,
    pending: bool = False,
    url_changed: bool = False,
    turned_off: bool = False,
    mode: str | None = None,
) -> None:
    if not run.api_url or not run.account_key:
        return
    from satsgate.machines import store_project_config_result

    try:
        result = store_project_config_result(
            run.api_url,
            run.account_key,
            root,
            installation_id=run.installation_id,
            transport=run.sdk_transport,
            explicit_usdc_off=explicit_off,
        )
    except Exception:
        result = None
    if result is None or getattr(result, "status", "") == "failed":
        if (run.options is None or (run.options.mode or run.mode or "proxy") == "proxy") and (
            pending or url_changed or turned_off
        ):
            _record_init_upload_failure(root, pending=pending, url_changed=url_changed, turned_off=turned_off, mode=mode)
            _print_init_upload_notice(
                console,
                result or type("R", (), {"status": "failed"})(),
                pending=pending,
                url_changed=url_changed,
                turned_off=turned_off,
                test_mode=mode == "test",
            )
        return
    _print_init_upload_notice(
        console,
        result,
        pending=pending,
        url_changed=url_changed,
        turned_off=turned_off,
        test_mode=mode == "test",
    )


def _prompt_focused_public_url(
    options: InitOptions,
    console: _Console,
    run: _Run,
    root: Path,
    existing: _Existing,
    request: str,
    *,
    wallet_just_connected: bool,
) -> str | None:
    """Return 'saved', 'pending', or None when the user stopped."""
    if not (
        console.human
        and (options.mode or run.mode or "proxy") == "proxy"
        and not options.public_url
        and not existing.public_base
    ):
        return "saved"
    from satsgate.catalog import _ask_public_url

    try:
        chosen_url = _ask_public_url(console.ask, console.say, console.ui)
    except (KeyboardInterrupt, EOFError):
        chosen_url = None
    if chosen_url is None:
        if wallet_just_connected:
            console.say("Stopped. Your wallet is connected, and the proxy config was not changed.")
        else:
            console.say("Stopped. Nothing was changed.")
        return None
    if chosen_url:
        options.public_url = chosen_url
        return "saved"
    from satsgate.syncstate import record_digest
    from satsgate.usdcnotice import pending_hint

    run.x402 = False
    run.usdc_status = "off"
    run.usdc_mode = None
    run.usdc_pending_public_url = True
    run.usdc_pending_mode = request
    yaml_path = _yaml_path(root, options)
    if yaml_path.is_file():
        record_digest(
            root,
            yaml_path,
            sync_warning="usdc_needs_public_url",
            pending_usdc_mode=request,
        )
    _upload_after_usdc(run, root, console=console, pending=True, mode=request)
    console.say(pending_hint(test_mode=request == "test", remote=False))
    console.say("Ready.")
    return "pending"


def _store_usdc_mode(options: InitOptions, root: Path, existing: _Existing, api_url: str, mode: str) -> None:
    """Turn USDC on or off in the saved price file. A mode that is already saved is left as it is."""
    if options.mode in {"protect", "sdk"}:
        _loaded, raw, _problem = modes.load_prices(root, options.prices_out)
        if not isinstance(raw, dict):
            return
        table = price_table.from_prices(raw)
        if table is None or table.usdc == mode:
            return
        table.usdc = mode
        files.atomic_write(_prices_path(root, options), json.dumps(modes.prices_document(table), indent=2) + "\n", mode=0o644)
        from satsgate.syncstate import record_digest

        record_digest(root, _prices_path(root, options))
        return
    if existing.table is None or existing.table.usdc == mode:
        return
    existing.table.usdc = mode
    text = _render_table(options, api_url, existing.table)
    files.atomic_write(_yaml_path(root, options), text, mode=0o644)
    from satsgate.syncstate import record_digest

    record_digest(root, _yaml_path(root, options))


def _focused_usdc(
    options: InitOptions, console: _Console, transport: Any, run: _Run, root: Path, existing: _Existing
) -> bool:
    run.focused = "usdc"
    sdk_transport, _proxy = _split_transport(transport)
    key = _session_or_account_key(root)
    info = _validate_saved_key(run, run.api_url, key, sdk_transport)
    if run.exit_code != 0 or not isinstance(info, dict):
        return True
    run.account_key = key
    run.client_id = int(info.get("client_id") or 0)
    run.reused_account = True
    request = options.usdc or "live"
    client = _client(run.api_url, key, sdk_transport)
    try:
        if request == "off":
            _store_usdc_mode(options, root, existing, run.api_url, "off")
            from satsgate.syncstate import record_digest

            yaml_path = _yaml_path(root, options)
            if yaml_path.is_file():
                record_digest(root, yaml_path, sync_warning="", pending_usdc_mode=None)
            _upload_after_usdc(run, root, explicit_off=True, console=console, turned_off=True, mode="off")
            console.say("USDC is off.")
            console.say("Ready.")
            return True
        if info.get("payee_evm_verified"):
            run.evm_verified = True
            outcome = _prompt_focused_public_url(
                options, console, run, root, existing, request, wallet_just_connected=False
            )
            if outcome is None:
                return True
            if outcome == "pending":
                return True
            run.usdc_status = "on"
            run.usdc_mode = request
            run.x402 = True
            _store_usdc_mode(options, root, existing, run.api_url, request)
            _upload_after_usdc(
                run,
                root,
                console=console,
                url_changed=bool(options.public_url) and options.public_url != existing.public_base,
                mode=request,
            )
            console.say("Wallet connected. USDC is on.")
            console.say("Ready.")
            return True
        try:
            link = client.create_connect_link()
        except SatsgateError as exc:
            _fail(run, code=_error_code(exc), step="connect", message=str(exc), exit_code=1, status="failed")
            return True
        url = str(link.get("connect_url") or "")
        from satsgate.browser import has_local_browser

        if not has_local_browser():
            _show_headless_usdc(console, url)
        else:
            console.say(
                "Open this link in your browser and follow the steps to connect your USDC wallet on Base. "
                "Do not share it with anyone."
            )
            console.say(url)
            answer = console.ask("Open it in your browser? [Y/n] ")
            if answer.strip().lower() not in {"n", "no"}:
                import webbrowser

                try:
                    webbrowser.open(url)
                except Exception:
                    pass
        if _wait_for_wallet(console, client, int(link.get("expires_at") or 0), run=run):
            run.evm_verified = True
            outcome = _prompt_focused_public_url(
                options, console, run, root, existing, request, wallet_just_connected=True
            )
            if outcome is None:
                return True
            if outcome == "pending":
                return True
            run.usdc_status = "on"
            run.usdc_mode = request
            run.x402 = True
            _store_usdc_mode(options, root, existing, run.api_url, request)
            _upload_after_usdc(
                run,
                root,
                console=console,
                url_changed=bool(options.public_url) and options.public_url != existing.public_base,
                mode=request,
            )
            console.say("Ready.")
        elif run.payee_flagged:
            run.error_spoken = True
            _fail(
                run,
                code="payee_flagged",
                step="usdc",
                message=_BLOCKED_NEXT_STEP,
                exit_code=3,
                status="payee_flagged",
            )
            run.fix = f"{invocation.cli()} status"
            if run.error is not None:
                run.error["fix"] = run.fix
        else:
            run.usdc_status = "pending"
            run.usdc_mode = request
            run.x402 = False
    finally:
        client.close()
    return True


def _focused_summary(
    options: InitOptions, console: _Console, transport: Any, run: _Run, root: Path, existing: _Existing
) -> bool:
    run.focused = "summary"
    sdk_transport, _proxy = _split_transport(transport)
    key = _session_or_account_key(root)
    info = _validate_saved_key(run, run.api_url, key, sdk_transport)
    if run.exit_code != 0 or not isinstance(info, dict):
        return True
    run.account_key = key
    run.reused_account = True
    run.client_id = int(info.get("client_id") or 0)
    address = normalize_address(info.get("payee_lightning_address")) or "not set"
    run.payee = address if address != "not set" else None
    mode = options.mode or "proxy"
    kind = options.kind or existing.kind or "api"
    run.mode = mode
    run.kind = kind
    kind_word = "MCP" if kind == "mcp" else "API"
    header = account_store.project_header(root, key)
    title = "This machine" if str(key).startswith("sgm_") else "Account"
    console.say(header or f"{title} {key_preview(key)} · Payout: {address} · Mode {mode} ({kind_word})")
    if mode == "proxy":
        host, port = "127.0.0.1", 8080
        if existing.state in {"own", "legacy"}:
            try:
                settings = load_settings(_yaml_path(root, options), env_file=str(root / ".env"))
                host, port = settings.host, int(settings.port)
            except (ConfigError, OSError):
                pass
        health = None if transport is None else getattr(transport, "health", None)
        running = False
        if transport is None or hasattr(transport, "health"):
            try:
                shown = f"[{host}]" if ":" in host else host
                with httpx.Client(timeout=1.0, transport=health) as http:
                    response = http.get(f"http://{shown}:{port}/healthz")
                body = response.json()
                running = response.status_code == 200 and isinstance(body, dict) and body.get("component") == "satsgate-proxy"
            except (httpx.HTTPError, ValueError, OSError, TypeError):
                running = False
        console.say(f"Proxy {host}:{port}: {'running' if running else 'not running'}")
        if not running:
            yaml_name = options.yaml_out or "satsgate-proxy.yaml"
            console.say(f"Start it: {invocation.proxy()} --config {yaml_name}")
    elif mode == "gate":
        _summarize_hosted_gate(options, console, sdk_transport, run, root, key)
        return True
    elif mode == "protect":
        console.say("App: not checked from here")
    else:
        console.say("SDK: not checked from here")
    if existing.table is not None:
        console.say(f"{_price_summary(existing.table, options)} Full list: {invocation.cli()} price")
    elif mode in {"protect", "sdk"}:
        _loaded, raw, _problem = modes.load_prices(root, options.prices_out)
        table = price_table.from_prices(raw) if isinstance(raw, dict) else None
        if table is not None:
            console.say(f"{_price_summary(table, options)} Full list: {invocation.cli()} price")
    _saved_check(run, options, console, root, transport, existing)
    if run.exit_code == 0:
        console.say("Ready.")
        if console.human:
            console.say("Change anything?")
            console.say("  1) Lightning Address")
            console.say("  2) Re-detect routes")
            console.say("  3) USDC on Base")
            console.say("  4) Mode")
            console.say("  Enter) Nothing, keep as is")
            choice = console.ask("Choice [Enter]: ").strip()
            if choice == "1":
                options.replace_lightning_address = True
                return _focused_address(options, console, transport, run, root, existing)
            if choice == "2":
                options.redetect = True
                run.focused = None
                run.from_focused = True
                return False
            if choice == "3":
                options.usdc = "live"
                return _focused_usdc(options, console, transport, run, root, existing)
            if choice == "4":
                previous = options.mode or run.mode or "proxy"
                console.say(modes.MODE_QUESTION)
                options.mode = _ask_mode(console)
                if options.mode == "proxy" and options.inherited_prices_out:
                    options.prices_out = None
                    options.inherited_prices_out = False
                if options.mode in {"protect", "sdk"} and options.inherited_yaml_out:
                    options.yaml_out = None
                    options.inherited_yaml_out = False
                run.mode = options.mode
                run.focused = None
                run.from_focused = True
                if previous != options.mode:
                    run.carry_mode = previous if previous in {"proxy", "protect", "sdk"} else None
                return False
    return True


def _maybe_focused(
    options: InitOptions,
    console: _Console,
    transport: Any,
    run: _Run,
    root: Path,
    existing: _Existing,
    *,
    supplied_mode: str | None,
    supplied_upstream: str | None,
    supplied_public: str | None,
) -> bool:
    """Human re-runs of an installed folder: one section, then Ready. Agents keep the full init JSON."""
    if not console.human or not _folder_configured(root, options, existing):
        return False
    recorded = (modes.read_mode(root, options.yaml_out or "satsgate-proxy.yaml") or {}).get("mode")
    if _is_reconfig(
        options,
        supplied_mode=supplied_mode,
        supplied_upstream=supplied_upstream,
        supplied_public=supplied_public,
        recorded=str(recorded) if recorded else None,
    ):
        return False
    if options.replace_lightning_address and normalize_address(options.lightning_address) and options.usdc is None:
        return _focused_address(options, console, transport, run, root, existing)
    if options.usdc is not None and not options.replace_lightning_address:
        return _focused_usdc(options, console, transport, run, root, existing)
    if options.usdc is None and not options.replace_lightning_address and not normalize_address(options.lightning_address):
        return _focused_summary(options, console, transport, run, root, existing)
    return False


def _recognize_ephemeral_installation(run: _Run, root: Path, api_url: str, transport: Any) -> bool:
    """A container with a valid sgp_ and no ~/.satsgate keeps that installation."""
    from satsgate.coreapi import request
    from satsgate.machine_store import read_session_key

    if read_session_key():
        return False
    key = account_store.read_project_key(root)
    if not key or not key.startswith("sgp_"):
        env = root / ".env"
        if env.exists() and not env.is_symlink():
            key = (files.parse_env(files.read_text(env)).get(files.API_KEY) or "").strip()
    if not key or not str(key).startswith("sgp_"):
        return False
    status, payload = request(api_url, "GET", "/v1/installation", key=str(key), transport=transport)
    if status != 200:
        return False
    installation = payload.get("installation") if isinstance(payload.get("installation"), dict) else {}
    machine = payload.get("machine") if isinstance(payload.get("machine"), dict) else {}
    run.api_key = str(key)
    run.installation_id = int(installation.get("id") or 0) or None
    run.key_scope = "installation"
    if machine:
        run.machine = machine
    run.reused_account = True
    return True


def _link_or_create_account(
    run: _Run,
    options: InitOptions,
    console: _Console,
    root: Path,
    api_url: str,
    transport: Any,
) -> bool:
    """Return False when init must stop (link pending, expired, or denied)."""
    from satsgate import machine_link
    from satsgate.machine_store import read_session_key

    if _recognize_ephemeral_installation(run, root, api_url, transport):
        return True
    env_key = None
    env_path = root / ".env"
    if env_path.exists() and not env_path.is_symlink():
        env_key = (files.parse_env(files.read_text(env_path)).get(files.API_KEY) or "").strip() or None
    copied_other = bool(env_key and env_key.startswith("sgp_"))
    if console.human:
        machine_link.show_account_card(console)
        try:
            answer = machine_link.ask_yn(console, machine_link.ACCOUNT_PROMPT)
        except EOFError:
            console.say("Stopped. No account was created. Run init again and answer y or n.")
            run.exit_code = 3
            run.status = "stopped"
            run.error = {
                "code": "stopped",
                "message": "Stopped. No account was created. Run init again and answer y or n.",
            }
            return False
        if answer == "y":
            saved = machine_link.start_human_link(console, api_url, transport=transport)
            if saved is None:
                run.exit_code = 3
                run.status = "link_failed"
            return saved is not None
        if copied_other and not options.replace_api_key:
            console.say("This folder has a project key from another account. A new account will need --replace-api-key.")
        return True
    if options.new_account:
        return True
    pending = machine_link.agent_link_pending(api_url, transport=transport)
    if pending.get("status") == "approved" or read_session_key():
        return True
    run.link_pending = pending
    run.status = "link_pending"
    run.exit_code = 0
    run.action_required = list(pending.get("action_required") or [])
    return False


def _execute(options: InitOptions, console: _Console, transport: Any, run: _Run) -> None:
    supplied_mode = options.mode
    supplied_upstream = options.upstream
    supplied_public = options.public_url
    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
    sdk_transport, proxy_transport = _split_transport(transport)
    run.sdk_transport = sdk_transport
    raw_url = (options.api_url or os.environ.get("SATSGATE_API_URL") or DEFAULT_API).strip()
    problem = validate_api_url(raw_url)
    run.api_url = raw_url
    if problem:
        _fail(run, code="bad_api_url", step="validate", message=problem + "." + _API_URL_FIX, exit_code=2, status="usage")
        return
    if options.upstream is not None and not _absolute_http_url(options.upstream):
        example = _upstream_example(options)
        _fail(
            run,
            code="invalid_upstream_url",
            step="validate",
            message=f"--upstream must be an http or https URL, for example --upstream {example}. Nothing was changed.",
            exit_code=2,
            status="usage",
        )
        run.fix = _command_with_upstream(options, example, human=console.human, redetect=options.redetect)
        return
    if options.public_url:
        from satsgate.publicurl import complete_public_url

        completed = complete_public_url(options.public_url)
        if completed:
            options.public_url = completed
        elif "://" not in options.public_url:
            _fail(
                run,
                code="invalid_public_url",
                step="validate",
                message="--public-url must be an http or https origin with no path, for example --public-url https://api.example.com. Nothing was changed.",
                exit_code=2,
                status="usage",
            )
            return
    run.explicit_public = options.public_url
    if not _reject_fly_flags(run, options):
        return
    if options.target == "fly" and options.mode == "proxy":
        app_name, bad_name = _fly_app_name(root, options)
        if bad_name or not app_name:
            _fail_fix(run, code="app_name_invalid", message=fly_deploy.MSG_APP, fix=fly_deploy.FIX_APP)
            return
        run.fly_app = app_name
    if options.mode:
        run.mode = options.mode
    if options.kind is not None:
        run.kind_locked = True
    if _in_home(root) and not account_store.is_project(root):
        prefix = invocation.cli()
        from satsgate.machine_store import read_machine_key

        linked = bool(read_machine_key()) and not account_store.read_account_key()
        if account_store.read_account_key() or linked:
            saved = (
                "Satsgate files are saved in ~/.satsgate, so this folder cannot also be a project."
                if linked
                else "Your Satsgate account is saved here, so this folder cannot also be a project."
            )
            human_message = (
                f"! You are in your home folder. {saved}\n"
                "To manage your existing projects, open the SATSGATE DASHBOARD:\n"
                f"  {prefix}\n"
                "To add a new project, on the machine where your project lives, open its folder and run init there:\n"
                "  cd your-project-folder\n"
                f"  {prefix} init"
            )
        else:
            human_message = (
                "! You are in your home folder. Your Satsgate account is saved here, so this folder cannot also be a project.\n"
                "On the machine where your project lives, open your project folder and run init there. If you do not have one yet:\n"
                "  mkdir my-api\n"
                "  cd my-api\n"
                "  satsgate init"
            )
        json_message = (
            "You are in your home folder. "
            + (
                "Satsgate files are saved in ~/.satsgate, so this folder cannot also be a project. "
                if linked
                else "Your Satsgate account is saved here, so this folder cannot also be a project. "
            )
            + "On the machine where your project lives, open your project folder and run init there."
        )
        _fail(
            run,
            code="home_folder_not_a_project",
            step="validate",
            message=human_message if console.human else json_message,
            exit_code=2,
            status="usage",
        )
        if not console.human:
            run.fix = f"On the machine where your project lives, open your project folder, then run: {prefix} init --json"
        return
    prior = modes.read_mode(root)
    if prior:
        run.prior_mode = str(prior.get("mode") or "") or None
        run.prior_kind = str(prior.get("kind") or "api")
        saved_prices = prior.get("prices_file")
        run.prior_prices = str(saved_prices) if isinstance(saved_prices, str) and saved_prices else None
    if not _reject_mode_flags(run, options, console):
        return
    _take_recorded_mode(options, run, root, console)
    if run.exit_code != 0:
        return
    if options.mode:
        run.mode = options.mode
    if not _reject_mode_flags(run, options, console):
        return
    if account_store.is_legacy_folder(root):
        from satsgate import legacy as legacy_flow

        if options.adopt_folder_account or options.use_global_account:
            if options.adopt_folder_account:
                folder_key = account_store.folder_legacy_key(root)
                if not folder_key:
                    _fail(run, code="legacy_folder_format", step="legacy", message=legacy_flow.LEGACY_MESSAGE, exit_code=3, status="legacy_folder_format")
                    return
                if account_store.account_file_is_read_only():
                    _fail(
                        run,
                        code="account_file_read_only",
                        step="legacy",
                        message="SATSGATE_ACCOUNT_FILE is read-only. Satsgate will not change that file.",
                        exit_code=3,
                        status="account_file_read_only",
                    )
                    return
                account_store.write_account_key(folder_key, core_url=raw_url if raw_url.rstrip("/") != DEFAULT_API else None)
            elif not account_store.read_account_key():
                _fail(run, code="legacy_folder_format", step="legacy", message=legacy_flow.LEGACY_MESSAGE, exit_code=3, status="legacy_folder_format")
                run.error["options"] = legacy_flow.options_for_agent(root)
                return
            legacy_flow.archive_legacy(root)
        elif console.human:
            choice = legacy_flow.prompt_choice(console, root)
            if choice is None:
                run.exit_code = 0
                run.status = "stopped"
                run.focused = "legacy_stop"
                return
            if choice == "adopt":
                folder_key = account_store.folder_legacy_key(root)
                if folder_key:
                    account_store.write_account_key(folder_key, core_url=raw_url if raw_url.rstrip("/") != DEFAULT_API else None)
            legacy_flow.archive_legacy(root)
        else:
            _fail(
                run,
                code="legacy_folder_format",
                step="legacy",
                message=legacy_flow.LEGACY_MESSAGE,
                exit_code=3,
                status="legacy_folder_format",
            )
            run.error["options"] = legacy_flow.options_for_agent(root)
            run.error["fix"] = (legacy_flow.options_for_agent(root) or [f"{invocation.cli()} init"])[0]
            return
    checked = [_account_path(root), root / ".env"]
    if options.mode == "gate":
        checked.append(root / gate_flow.GATE_FILE)
    else:
        checked.append(_prices_path(root, options) if options.mode in {"protect", "sdk"} else _yaml_path(root, options))
    for path in checked:
        if path.is_symlink():
            _fail(
                run,
                code="symlink_refused",
                step="validate",
                message=f"{path.name} is a symlink and was not written. Replace it with a regular file, or pass --yaml-out.",
                exit_code=3,
                status="symlink_refused",
            )
            return
    ok, request = _usdc_request(run, options)
    if not ok:
        return
    app_mode = options.mode in {"protect", "sdk", "gate"}
    existing = _Existing() if app_mode else _existing_yaml(root, options, raw_url)
    yaml_name = _yaml_path(root, options).name
    if existing.state == "foreign":
        problem = _edited_yaml_problem(root, options, yaml_name)
        if problem:
            _fail(run, code="file_exists", step="write_yaml", message=problem, exit_code=3, status="file_exists")
            return
        run.kept_edited = True
        run.config_state = "kept_edited"
        options.kind = _edited_kind(root, options)
        run.kind_locked = True
    if existing.state in {"own", "legacy"}:
        if options.kind is not None and options.kind != existing.kind:
            _fail(
                run,
                code="kind_conflict",
                step="validate",
                message=f"{yaml_name} is for {'an MCP server' if existing.kind == 'mcp' else 'an HTTP API'}. "
                f"Drop --kind {options.kind}, or move the file aside (mv {yaml_name} {yaml_name}.bak) and run satsgate init again.",
                exit_code=2,
                status="usage",
            )
            return
        if existing.state == "own" and options.path is not None:
            _fail(
                run,
                code="path_conflict",
                step="validate",
                message=f"{yaml_name} has a price table, and --path writes the single-route config of satsgate 0.4. "
                f"Drop --path to keep the table, or move the file aside (mv {yaml_name} {yaml_name}.bak) and run init again.",
                exit_code=2,
                status="usage",
            )
            return
        options.kind = existing.kind
        run.kind_locked = True
        run.config_state = "kept" if existing.state == "own" else "kept_legacy"
        if options.upstream is None:
            saved_upstream = existing.upstream
            ignore_saved = (
                console.human
                and options.target == "fly"
                and options.mode == "proxy"
                and existing.state == "own"
                and bool(saved_upstream)
                and not fly_deploy.upstream_reachable(str(saved_upstream))
            )
            if not ignore_saved:
                options.upstream = saved_upstream
        if options.public_url is None and existing.public_base:
            options.public_url = existing.public_base
            run.explicit_public = existing.public_base
        if existing.state == "own" and existing.kind == "mcp" and existing.path:
            options.mcp_path = existing.path
        if existing.state == "legacy":
            if existing.kind == "api":
                options.path = existing.path
            else:
                options.mcp_path = existing.path or options.mcp_path
                options.paid_tools = list(existing.tools or ())
    if (
        console.human
        and options.target == "fly"
        and options.mode == "proxy"
        and existing.state == "foreign"
        and not options.upstream
    ):
        edited_upstream = _edited_data(root, options).get("upstream")
        saved = edited_upstream.get("base_url") if isinstance(edited_upstream, dict) else None
        if isinstance(saved, str) and saved and fly_deploy.upstream_reachable(saved):
            options.upstream = saved
            console.step(f"Fly will use the upstream already in satsgate-proxy.yaml: {saved}")
    if options.target == "fly" and options.mode == "proxy" and not console.human and not options.upstream:
        _fail_fix(run, code="upstream_required_for_target", message=fly_deploy.MSG_UPSTREAM_REQUIRED, fix=fly_deploy.FIX_UPSTREAM)
        return
    if (
        options.target == "fly"
        and options.mode == "proxy"
        and options.upstream
        and not fly_deploy.upstream_reachable(options.upstream)
    ):
        _fail_fix(
            run,
            code="upstream_not_reachable_from_target",
            message=fly_deploy.unreachable_message(options.upstream),
            fix=fly_deploy.FIX_UPSTREAM,
        )
        return
    console.address_from_flag = bool(normalize_address(options.lightning_address))
    if _maybe_focused(
        options,
        console,
        transport,
        run,
        root,
        existing,
        supplied_mode=supplied_mode,
        supplied_upstream=supplied_upstream,
        supplied_public=supplied_public,
    ):
        return
    if run.from_focused:
        app_mode = options.mode in {"protect", "sdk", "gate"}
        existing = _Existing() if app_mode else _existing_yaml(root, options, raw_url)
        yaml_name = _yaml_path(root, options).name
    if console.human and _in_home(root) and account_store.is_project(root):
        console.step(
            "! Your home folder is set up as a project, so Satsgate files in ~/.satsgate and project files share one folder. "
            "To keep them apart, set up new projects in their own folders."
        )
    if not run.from_focused:
        console.step(
            "Satsgate puts a paywall in front of your API or MCP server. Buyers pay your Lightning Address directly. "
            "No KYC and non-custodial."
        )
    if run.fly_implied and console.human:
        console.step(fly_deploy.MODE_LINE)
    if options.target == "cloudflare" and console.human:
        console.step(cf_deploy.MODE_LINE)
        console.step(cf_deploy.PAID_LINE)
    if console.human and not options.new_account:
        from satsgate.machine_store import read_session_key as _session_key

        if not _session_key():
            linked = _link_or_create_account(run, options, console, root, raw_url, sdk_transport)
            run.link_prompt_done = True
            if linked is False:
                return
    if options.mode is None and console.human:
        console.step(modes.MODE_QUESTION)
        options.mode = _ask_mode(console)
    elif options.mode is None:
        options.mode = "proxy"
    run.mode = options.mode
    _note_mode_switch(run, options)
    if not _reject_mode_flags(run, options, console):
        return
    if options.mode in {"protect", "sdk", "gate"} and not app_mode:
        # The answer came after the proxy-config read. A fresh folder has no config to keep.
        existing = _Existing()
        app_mode = True
    kind = options.kind
    _ask_cloudflare_upstream(console, options, root)
    sniffed_upstream: str | None = None
    saved_service = existing.upstream
    if not saved_service:
        yaml_path = _yaml_path(root, options)
        if yaml_path.is_file() and not yaml_path.is_symlink():
            try:
                data = yaml.safe_load(files.read_text(yaml_path))
            except (OSError, yaml.YAMLError, files.FileRefusal):
                data = None
            if isinstance(data, dict):
                upstream = data.get("upstream")
                if isinstance(upstream, dict) and isinstance(upstream.get("base_url"), str):
                    saved_service = upstream.get("base_url")
                elif isinstance(upstream, str) and upstream.strip():
                    saved_service = upstream.strip()
    if not saved_service:
        detection_path = root / ".satsgate" / "detection.json"
        if detection_path.is_file() and not detection_path.is_symlink():
            try:
                saved = json.loads(files.read_text(detection_path))
            except (OSError, ValueError, files.FileRefusal):
                saved = None
            if isinstance(saved, dict) and isinstance(saved.get("service_url"), str) and saved["service_url"].strip():
                saved_service = saved["service_url"].strip()
    if options.upstream is None and saved_service and options.target not in {"fly", "cloudflare"}:
        options.upstream = saved_service
    if options.target != "fly" and (options.upstream is None or (kind is None and console.human)):
        seen_kind, seen_upstream = _sniff_upstream(options, transport, kind)
        if seen_upstream is not None and options.upstream is None and options.mode != "gate":
            options.upstream = seen_upstream
        elif seen_upstream is not None and options.mode == "gate":
            # The gate does not sell from a local port. Kind sniff still ran; the URL is kept only if
            # this run leaves the gate (the offer below can switch to protect or the proxy).
            sniffed_upstream = seen_upstream
        if kind is None and seen_kind == "mcp" and console.human:
            # The approved question of 0.6.0, asked only when something answered like an MCP server.
            url = (options.upstream or _API_UPSTREAM).rstrip("/") + (options.mcp_path or "/mcp")
            if _ask_charge_per_tool(console, url):
                kind = "mcp"
            else:
                kind = "api"
            run.kind_locked = True
        elif kind is None and seen_kind == "api" and console.human:
            kind = "api"
    if kind is None and console.human and options.mode != "gate":  # the hosted gate sells HTTP routes only
        typed = console.ask("What are you charging for? [api/mcp] (Enter for api): ")
        if typed == "":
            kind = "api"
        else:
            kind = typed.strip().lower() or "api"
            if typed.strip():
                run.kind_locked = True
    kind = kind or "api"
    if kind not in {"api", "mcp"}:
        _fail(run, code="bad_kind", step="validate", message="--kind must be api or mcp. Example: --kind mcp.", exit_code=2, status="usage")
        return
    options.kind = kind
    run.kind = kind
    if (
        console.human
        and supplied_upstream is None
        and not saved_service
        and options.mode != "gate"
        and options.target not in {"fly", "cloudflare"}
        and not options.redetect
    ):
        _ask_service_url(console, options)
    if kind == "mcp" and options.upstream:
        mcp_path = options.mcp_path or "/mcp"
        trimmed = options.upstream.rstrip("/")
        if trimmed.endswith(mcp_path):
            options.upstream = trimmed[: -len(mcp_path)] or trimmed
    if kind == "mcp" and options.mode == "gate":
        if not _offer_gate_mcp(run, options, console):
            return
    if kind == "mcp" and not _mcp_options(run, options):
        return
    if existing.state != "legacy" and not _check_prices(run, options, kind):
        return
    legacy_single = existing.state == "legacy" or (kind == "api" and options.path is not None)
    if options.target == "fly" and options.mode == "proxy" and options.upstream is None and console.human:
        console.step(
            "Fly runs the proxy on the internet, so it needs your API's public https address (not 127.0.0.1). "
            "No public address yet? Press Enter to stop; your local setup is unchanged."
        )
        typed_upstream = ""
        for _attempt in range(3):
            typed_upstream = console.ask(fly_deploy.UPSTREAM_PROMPT).strip()
            if not typed_upstream:
                console.say("Stopped. Your local setup is unchanged.")
                run.focused = "fly_stop"
                run.exit_code = 0
                run.status = "stopped"
                return
            if fly_deploy.upstream_reachable(typed_upstream):
                break
            console.say(fly_deploy.unreachable_message(typed_upstream))
            typed_upstream = ""
        if not typed_upstream:
            _fail_fix(
                run,
                code="upstream_not_reachable_from_target",
                message=fly_deploy.MSG_UPSTREAM_REQUIRED,
                fix=fly_deploy.FIX_UPSTREAM,
            )
            return
        options.upstream = typed_upstream
        if existing.state == "foreign":
            problem = _edited_yaml_problem(root, options, yaml_name)
            if problem:
                _fail(run, code="file_exists", step="write_yaml", message=problem, exit_code=3, status="file_exists")
                return
    if options.target == "fly" and options.mode == "proxy":
        if not options.upstream:
            _fail_fix(run, code="upstream_required_for_target", message=fly_deploy.MSG_UPSTREAM_REQUIRED, fix=fly_deploy.FIX_UPSTREAM)
            return
        if not fly_deploy.upstream_reachable(options.upstream):
            _fail_fix(
                run,
                code="upstream_not_reachable_from_target",
                message=fly_deploy.unreachable_message(options.upstream),
                fix=fly_deploy.FIX_UPSTREAM,
            )
            return
    if options.mode != "gate" and options.upstream is None and sniffed_upstream:
        options.upstream = sniffed_upstream
    if options.upstream is None and options.mode != "gate":
        options.upstream = _MCP_UPSTREAM if kind == "mcp" else _API_UPSTREAM
    address = normalize_address(options.lightning_address)
    from satsgate.machine_store import read_machine, read_session_key
    from satsgate.machines import maybe_register_existing

    saved_key = read_session_key()
    if saved_key and saved_key.startswith("sg_"):
        registered = maybe_register_existing(raw_url, transport=sdk_transport)
        if registered and registered.get("key"):
            saved_key = str(registered["key"])
            run.machine = registered
            run.key_scope = "machine"
        else:
            run.key_scope = "account"
    elif saved_key and saved_key.startswith("sgm_"):
        run.machine = read_machine()
        run.key_scope = "machine"
    stored_address = ""
    if not address and saved_key and not options.new_account:
        stored_address = normalize_address((_lookup_client(raw_url, saved_key, sdk_transport) or {}).get("payee_lightning_address"))
    if console.human and not address:
        if stored_address:
            console.step(f"Lightning Address: buyers pay {stored_address}, saved on this account.")
            address = _ask_address(console, f"Lightning Address [{stored_address}] (Press Enter to keep it): ", stored_address)
        else:
            console.step("Lightning Address: where buyers pay. Payments go straight to it; Satsgate never holds them.")
            address = _ask_address(console, "Lightning Address (Enter if you don't have one): ", "")
    elif not address:
        address = stored_address
    if not address:
        _fail(
            run,
            code="missing_lightning_address",
            step="validate",
            message=(
                "A Lightning Address is required to receive payments. Get one from the list above, then run satsgate init again and type it."
                if console.human
                else "Lightning Address is required. Pass --lightning-address, for example --lightning-address you@wallet.example."
            ),
            exit_code=2,
            status="usage",
        )
        run.error["fix"] = _address_fix(options, human=console.human)
        _address_guide(run, console)
        return
    if not looks_like_lightning_address(address):
        _fail(
            run,
            code="invalid_lightning_address",
            step="validate",
            message="Lightning Address is not a user@domain name (one @, no spaces). Example: --lightning-address you@wallet.example.",
            exit_code=2,
            status="usage",
        )
        run.error["fix"] = _address_fix(options, human=console.human)
        return
    # LUD-21 right after the address, before any account, key, route or site (all modes and MCP).
    address = _lud21_at_address(
        run,
        console,
        options,
        address,
        transport,
        stored=stored_address,
        last_check=_last_check_address(root),
        root=root,
    )
    if address is None or run.exit_code != 0:
        return
    if not looks_like_lightning_address(address):
        _fail(
            run,
            code="invalid_lightning_address",
            step="validate",
            message="Lightning Address is not a user@domain name (one @, no spaces). Example: --lightning-address you@wallet.example.",
            exit_code=2,
            status="usage",
        )
        run.error["fix"] = _address_fix(options, human=console.human)
        return
    options.lightning_address = options.lightning_address and address
    run.payee = address
    framework = options.framework or "none"
    if framework not in {"fastapi", "express", "nginx", "none"}:
        _fail(
            run,
            code="bad_framework",
            step="validate",
            message="--framework must be fastapi, express, nginx, or none.",
            exit_code=2,
            status="usage",
        )
        return
    options.framework = framework

    if not _block_snippets(run, root, framework):
        return
    if not account_store.is_project(root) and not _env_key_ok(run, root, console, options, raw_url, sdk_transport):
        return
    if saved_key and saved_key.startswith("sgm_") and run.machine is None:
        run.machine = read_machine()
        run.key_scope = "machine"
    elif run.key_scope == "installation" and not saved_key:
        saved_key = run.api_key
    if not saved_key and not run.link_prompt_done:
        linked = _link_or_create_account(run, options, console, root, raw_url, sdk_transport)
        if linked is False:
            return
        saved_key = read_session_key()
        if saved_key and saved_key.startswith("sgm_"):
            run.machine = read_machine()
            run.key_scope = "machine"
        elif run.key_scope == "installation":
            saved_key = run.api_key
    open_new = _confirm_new_account(console, options, saved_key is not None)
    if saved_key and not open_new:
        saved_key_use: str | None = saved_key
        run.reused_account = True
    else:
        saved_key_use = None

    if saved_key and open_new:
        env_path = root / ".env"
        existing_api = None
        if env_path.exists() and not env_path.is_symlink():
            existing_api = files.parse_env(files.read_text(env_path)).get(files.API_KEY) or None
        if existing_api and not options.replace_api_key:
            if console.human:
                answer = console.ask("Replace SATSGATE_API_KEY in .env for the new account? [y/N] ")
                if answer.strip().lower() in {"y", "yes"}:
                    options.replace_api_key = True
            if not options.replace_api_key:
                _fail(
                    run,
                    code="env_conflict",
                    step="write_env",
                    message="SATSGATE_API_KEY belongs to the saved account. Pass --replace-api-key to mint a key for the new account.",
                    exit_code=3,
                    status="env_conflict",
                )
                return
        if not _backup_account(run, root, saved_key, sdk_transport, raw_url):
            return
        run.replacing_account = True

    if saved_key_use:
        if run.key_scope == "installation":
            run.account_key = saved_key_use
            run.reused_account = True
            body = {}
        else:
            body = _validate_saved_key(run, raw_url, saved_key_use, sdk_transport)
            if run.exit_code != 0:
                return
            run.account_key = saved_key_use
            run.client_id = int((body or {}).get("client_id") or 0)
            _apply_referral(run, raw_url, saved_key_use, sdk_transport)
        if run.key_scope != "installation" and account_store.account_path().exists():
            run.files[account_store.user_dir_display() + "account.env"] = "unchanged"
        ignore = root / ".satsgate" / ".gitignore"
        if ignore.exists():
            _mark(run, root, ignore, "unchanged", restricted=True)
    else:
        created = _open_account(
            run,
            raw_url,
            sdk_transport,
            root,
            state="updated" if run.replacing_account else "created",
        )
        if created is None:
            return
        run.account_key = created
        run.reused_account = False
        if account_store.read_account_key() == created:
            folder = account_store.user_dir_display()
            console.step(
                f"Account: a new free Satsgate account was created (500 free unlocks a month), saved in your user folder ({folder})."
            )
            console.step(f"Your Satsgate account key is saved in {folder} (never in a project folder or on a server).")
            from satsgate.machines import register_new_machine

            registered = register_new_machine(raw_url, created, transport=sdk_transport)
            if registered and registered.get("key"):
                run.account_key = str(registered["key"])
                run.machine = registered
                run.key_scope = "machine"
                from satsgate.machine_store import saved_key_message

                console.step(saved_key_message())

    _remember_pending_gate(run, root, options)

    replace_payee = bool(options.replace_lightning_address)
    client = _client(raw_url, run.account_key, sdk_transport)
    try:
        try:
            peeked = client.get_client()
        except SatsgateError:
            if run.key_scope != "installation":
                raise
            peeked = {}
        _remember_referral(run, peeked)
        terms = peeked.get("terms_url")
        if isinstance(terms, str) and terms:
            run.terms_url = terms
        run.evm_verified = bool(peeked.get("payee_evm_verified"))
        run.payee_flagged = bool(peeked.get("payee_flagged"))
        stored = (peeked.get("payee_lightning_address") or "").strip()
        new_project = bool(saved_key_use) and not account_store.is_project(root)
        project_payee = ""
        if account_store.is_project(root):
            project_key = account_store.read_project_key(root) or ""
            if project_key.startswith("sgp_"):
                from satsgate.coreapi import request as project_request

                status_code, payload = project_request(raw_url, "GET", "/v1/project", key=project_key, transport=sdk_transport)
                project = payload.get("project") if isinstance(payload.get("project"), dict) else {}
                if status_code == 200:
                    project_payee = str(project.get("payee_lightning_address") or "").strip()
        if project_payee and project_payee == address and not replace_payee:
            run.payee = address
        elif new_project and stored and stored != address and not replace_payee:
            # A second project can pay a different address without changing the account.
            run.payee = address
            run.project_lightning = address
        else:
            if stored and stored != address and not replace_payee and console.human:
                answer = console.ask("Replace the saved Lightning Address? [y/N] ")
                replace_payee = answer.strip().lower() in {"y", "yes"}
            if not _set_payee(run, client, address, replace=replace_payee or not stored or stored == address):
                return
        # First ask: right after the account exists, in every mode. The second ask is where init first charges or creates.
        _terms_point(run, options, console, peeked, sdk_transport, raw_url, "after_account")
        api_key = _ensure_project(run, options, console, root, sdk_transport)
        if api_key is None:
            return
        if options.mode == "gate":
            env_path = root / ".env"
            current_env = files.parse_env(files.read_text(env_path)) if env_path.exists() and not env_path.is_symlink() else {}
            if not _prepare_env(run, root, console, api_key, current_env.get(files.ORIGIN_SECRET) or None, force_replace={files.API_KEY}):
                return
            gate_flow.finish(run, options, console, root, peeked, sdk_transport, transport, raw_url)
            return
        env_path = root / ".env"
        current_env = files.parse_env(files.read_text(env_path)) if env_path.exists() and not env_path.is_symlink() else {}
        existing_api = current_env.get(files.API_KEY) or None
        run.api_key = api_key
        replace_old = bool(existing_api and (existing_api.startswith("sgr_") or existing_api.startswith("sg_")))
        forced = {files.API_KEY} if replace_old or options.replace_api_key or run.replacing_account else None
        if existing_api and existing_api != api_key and forced is None:
            if console.human:
                answer = console.ask("Replace SATSGATE_API_KEY in .env with this project's key? [y/N] ")
                if answer.strip().lower() in {"y", "yes"}:
                    forced = {files.API_KEY}
            if forced is None:
                _fail(
                    run,
                    code="env_conflict",
                    step="write_env",
                    message="SATSGATE_API_KEY in .env differs. It was not changed. Run satsgate init --replace-api-key to replace SATSGATE_API_KEY.",
                    exit_code=3,
                    status="env_conflict",
                )
                return
        if options.mode in {"protect", "sdk"}:
            extra: dict[str, str] = {}
            if options.api_url:
                extra["SATSGATE_API_URL"] = options.api_url
            if not _prepare_env(run, root, console, api_key, None, force_replace=forced, extra=extra):
                return
        else:
            origin = current_env.get(files.ORIGIN_SECRET, "").strip()
            if not origin:
                origin = secrets.token_hex(32)
            run.origin_secret = origin
            if not _prepare_env(run, root, console, api_key, origin, force_replace=forced):
                return
        _git_warning(run, root, console)
        if options.mode in {"protect", "sdk"}:
            _finish_in_app(run, options, console, root, client, peeked, sdk_transport, transport, existing, request, raw_url)
            return
        if run.kept_edited:
            _finish_kept_edited(run, options, console, root, peeked, sdk_transport, existing)
            return

        table: price_table.Catalog | None = None
        if legacy_single:
            current = existing.legacy_mode if existing.state == "legacy" else "off"
            if current != "off":
                mode: str | None = current
                run.kept_usdc = request in {None, "off"} or request == current
                if request in {"live", "test"} and request != current and run.evm_verified:
                    mode = request
                    run.kept_usdc = False
            else:
                mode = _decide_usdc(run, root, console, client, options, request, "off", automatic=False)
                if mode is None:
                    return
            if existing.state == "legacy":
                console.step(f"Prices: {yaml_name} from an earlier satsgate is kept as it is.")
            _apply_fly_public_base(run, options, existing, mode != "off")
            yaml_text = _render(options, raw_url, x402=mode != "off", x402_mode=mode if mode != "off" else "test")
        else:
            table = _build_table(run, options, console, existing, transport)
            if table is None:
                if run.status == "redetect_failed":
                    _mark(run, root, _yaml_path(root, options), "unchanged", restricted=True)
                return
            pending_existing = None
            yaml_now = None
            try:
                from satsgate.syncstate import pending_usdc_mode

                yaml_path_now = _yaml_path(root, options)
                if yaml_path_now.is_file():
                    yaml_now = yaml.safe_load(files.read_text(yaml_path_now))
                pending_existing = pending_usdc_mode(root, yaml_data=yaml_now if isinstance(yaml_now, dict) else None)
            except Exception:
                pending_existing = None
            if pending_existing == "unknown":
                try:
                    from satsgate.price import _resolve_unknown_pending

                    resolved = _resolve_unknown_pending(root, transport=transport)
                except Exception:
                    resolved = None
                if resolved in {"live", "test"}:
                    pending_existing = resolved
                elif resolved == "off":
                    pending_existing = None
            current_usdc = table.usdc
            if request is None and pending_existing in {"live", "test"}:
                current_usdc = pending_existing
            mode = _decide_usdc(
                run, root, console, client, options, request, current_usdc, automatic=existing.state != "own" or request is not None
            )
            if mode is None:
                return
            table.usdc = mode
            table.public_url = (options.public_url or existing.public_base or "") or ""
            run.kept_usdc = existing.state == "own" and request is None and mode != "off"
            if pending_existing == "unknown" and request is None:
                table.usdc_unknown = True
                table.usdc_pending = True
            elif pending_existing in {"live", "test"} and mode in {"live", "test"}:
                table.usdc_pending = True
            fly_proxy = options.target == "fly" and (options.mode or run.mode) == "proxy"
            if console.human:
                console.step(_prices_intro(table))
                edit = True
                if run.table_kept:
                    console.say("\n".join(price_table.table_lines(table, set())))
                    answer = console.ask("Keep these prices? [Y/n, or e to edit] ").strip().lower()
                    edit = answer in {"e", "edit", "n", "no"}
                if edit:
                    price_table.review(
                        table,
                        console.ask,
                        console.say,
                        can_toggle_usdc=run.evm_verified,
                        usdc_on_mode=request if request in {"live", "test"} else (mode if mode != "off" else "live"),
                        ui=console.ui,
                        allow_public_url=not fly_proxy,
                        prompt_public_url=False,
                    )
                mode = table.usdc
                if table.public_url:
                    options.public_url = table.public_url
            _apply_fly_public_base(run, options, existing, mode != "off")
            if (
                console.human
                and mode in {"live", "test"}
                and not fly_proxy
                and not options.public_url
                and not existing.public_base
                and not table.usdc_pending
            ):
                from satsgate.catalog import _ask_public_url

                try:
                    chosen_url = _ask_public_url(console.ask, console.say, console.ui)
                except EOFError:
                    raise KeyboardInterrupt
                if chosen_url is None:
                    raise KeyboardInterrupt
                if chosen_url:
                    options.public_url = chosen_url
                    table.public_url = chosen_url
                    table.usdc_pending = False
                else:
                    table.usdc = "off"
                    table.usdc_pending = True
                    run.usdc_pending_public_url = True
                    run.usdc_pending_mode = mode
                    mode = "off"
            elif table.usdc_pending and mode in {"live", "test"} and not options.public_url:
                run.usdc_pending_public_url = True
                run.usdc_pending_mode = None if getattr(table, "usdc_unknown", False) else mode
                table.usdc = "off"
                mode = "off"
            yaml_text = _render_table(options, raw_url, table)
        run.x402 = mode != "off"
        if run.x402:
            run.usdc_mode = mode
            run.usdc_status = "on"
        elif run.usdc_status != "pending":
            run.usdc_mode = None
            run.usdc_status = "off"
        yaml_path = _yaml_path(root, options)
        fly_proxy = options.target == "fly" and (options.mode or run.mode) == "proxy"
        if fly_proxy:
            # Terms before any Fly file. A "no" writes no satsgate-proxy.yaml, fly.toml, or .dockerignore.
            _terms_point(run, options, console, peeked, sdk_transport, raw_url, "before_check")
            if run.terms is not None and not run.terms.get("can_charge"):
                # No proxy file was written, so the closing must not name one or tell anyone to start it.
                # on_fly is set only so action_required still lists origin_unprotected, as in 0.16.0.
                run.on_fly = True
                run.next_steps = [str(run.terms["next_step"])] if (run.terms.get("next_step") and not console.human) else []
                run.status = "terms_required"
                _fill_actions(run, options, human=console.human)
                _finish_success(run, console)
                return
        _backup_local_yaml_for_fly(run, console, root, yaml_path, existing, options, yaml_text)
        yaml_path = _write_yaml(run, root, yaml_path, yaml_text)
        if getattr(run, "usdc_pending_public_url", False):
            from satsgate.syncstate import record_digest

            pending_mode = getattr(run, "usdc_pending_mode", None)
            if pending_mode in {"live", "test"}:
                record_digest(
                    root,
                    yaml_path,
                    sync_warning="usdc_needs_public_url",
                    pending_usdc_mode=pending_mode,
                )
            else:
                record_digest(root, yaml_path, sync_warning="usdc_needs_public_url")
        elif mode == "off" and not getattr(run, "usdc_pending_public_url", False):
            from satsgate.syncstate import record_digest

            record_digest(root, yaml_path, sync_warning="", pending_usdc_mode=None)
        elif options.public_url:
            from satsgate.syncstate import record_digest

            record_digest(root, yaml_path, sync_warning="", pending_usdc_mode=None)
        try:
            settings = _validate_yaml(yaml_path, api_key, origin)
        except ConfigError as exc:
            _fail(
                run,
                code="invalid_yaml",
                step="write_yaml",
                message=f"{exc}. Move {yaml_name} aside and run satsgate init again.",
                exit_code=1,
                status="failed",
            )
            return
        target = _probe_target(options, settings, table)
        if not fly_proxy:
            _terms_point(run, options, console, peeked, sdk_transport, raw_url, "before_check")
        # Without accepted terms a new account cannot charge: the setup is saved, the 402 check is skipped.
        charge_ok = run.terms is None or bool(run.terms["can_charge"])
        if charge_ok:
            console.step(
                "Check: one unpaid request through a temporary in-memory copy of your proxy config, "
                "to see the 402 a buyer gets. Your real proxy is not touched. Nothing is paid."
            )

        def probe_and_check() -> bool:
            if not _probe(
                run,
                settings,
                proxy_transport,
                sdk_transport,
                target["path"],
                mcp_tool=target["tool"],
                price_sats=target["price"],
                resource=target["resource"],
            ):
                return False
            console.step(_check_ok_text(target["price"], bool(target["tool"]), mode=options.mode or run.mode))
            if (options.mode or run.mode) == "proxy":
                _note_running_price(run, console, settings, transport)
            _check_lud21(run, settings, sdk_transport, target["resource"])
            save_last_check(run, root, run.payee or address, (run.lud21 or {}).get("supported"))
            return True

        if charge_ok and not probe_and_check():
            if not (
                run.error
                and run.error.get("code") == "x402_mainnet_disabled"
                and request is None
                and table is not None
                and existing.state != "own"
            ):
                return
            # USDC came on by itself and this API does not take real USDC: go on with Lightning only.
            run.exit_code, run.status, run.error, run.test_402 = 0, "ready", None, None
            run.warnings.append("usdc_live_unavailable")
            table.usdc = "off"
            run.x402, run.usdc_mode, run.usdc_status = False, None, "off"
            first_state = run.files.get(_rel(root, yaml_path))
            yaml_path = _write_yaml(run, root, yaml_path, _render_table(options, raw_url, table))
            if first_state == "created":
                run.files[_rel(root, yaml_path)] = "created"
            settings = _validate_yaml(yaml_path, api_key, origin)
            target = _probe_target(options, settings, table)
            if not probe_and_check():
                return
        if charge_ok and not _offer_other_address(run, console, client, probe_and_check):
            return
        if run.lud21 and run.lud21.get("supported") is False and not console.human:
            run.address_options = guide.address_options()
        if not _copy_snippets(run, root, console, options.framework or "none"):
            return
        if options.docker:
            compose = _place_file(
                run,
                root,
                root / "docker-compose.satsgate.yml",
                console,
                render_compose(yaml_path, root),
                step="write_compose",
                allow_update_from=render_compose(yaml_path, root, include_restart=False),
            )
            if compose is None:
                return
        run.route = _route_summary(options, settings, table, target, api_key)
        if table is not None:
            run.catalog = price_table.to_json(table)
            run.detection = {key: value for key, value in dict(table.detection).items() if key != "state"}
        if not _attach_fly_proxy(run, options, root, table):
            return
        _fill_next_steps(run, options, table, existing)
        if run.terms and run.terms.get("next_step") and not console.human:
            run.next_steps.insert(0, str(run.terms["next_step"]))
        if not charge_ok:
            run.status = "terms_required"
        _fill_actions(run, options, human=console.human)
        _record_proxy_if_needed(run, root, options)
        _finish_success(run, console)
    finally:
        client.close()


def _probe_target(options: InitOptions, settings: Settings, table: price_table.Catalog | None) -> dict[str, Any]:
    """The path (or tool) the unpaid check asks for, and the price and resource it must see."""
    if options.kind == "mcp":
        route = settings.routes[0]
        policy = route.mcp
        tool = _MCP_CHECK_TOOL
        price = 10
        if policy is not None:
            listed = [name for name, entry in policy.tools if not entry.free]
            if listed:
                tool = listed[0]
                price = policy.tool(tool).price_sats  # type: ignore[union-attr]
            elif not policy.default.free:
                price = policy.default.price_sats
        return {"path": options.mcp_path, "tool": tool, "price": price, "resource": f"route:{_MCP_ROUTE}:{tool}"}
    if table is None:
        route = settings.routes[0]
        return {"path": _route_path(options), "tool": None, "price": route.price_sats, "resource": route.resource}
    globs = [price_table.to_glob(row.target) for row in table.rows if row.target != price_table.CATCH_ALL]
    for glob in globs + [price_table.CATCH_ALL]:
        path = price_table._sample(glob)
        found = match_request(settings.routes, settings.free_patterns, "GET", path)
        if found.kind == "route" and found.route is not None:
            route = found.route
            return {"path": path, "tool": None, "price": route.price_sats, "resource": route.resource}
    route = settings.routes[-1]
    return {"path": "/satsgate-check", "tool": None, "price": route.price_sats, "resource": route.resource}


def _route_summary(
    options: InitOptions, settings: Settings, table: price_table.Catalog | None, target: dict[str, Any], api_key: str
) -> dict[str, Any]:
    keys = {"x402": bool(settings.routes and settings.routes[0].x402), "key_preview": key_preview(api_key), "fingerprint": key_fingerprint(api_key)}
    if options.kind == "mcp":
        route = settings.routes[0]
        policy = route.mcp
        default: int | str = "free"
        tools: dict[str, int | str] = {}
        if policy is not None:
            default = "free" if policy.default.free else policy.default.price_sats
            tools = {name: ("free" if entry.free else entry.price_sats) for name, entry in policy.tools}
        return {
            "name": _MCP_ROUTE,
            "kind": "mcp",
            "path": options.mcp_path,
            "signal": "in_band",
            "default": default,
            "tools": tools,
            "resource": target["resource"],
            **keys,
            "x402_mode": route.x402_mode or None,
        }
    route = settings.routes[-1] if table is not None else settings.routes[0]
    path = price_table.CATCH_ALL if table is not None else _route_path(options)
    summary = {
        "name": route.name,
        "kind": "api",
        "path": path,
        "price_sats": route.price_sats,
        "access": "per_request",
        "resource": route.resource,
        **keys,
        "x402_mode": route.x402_mode or None,
        "routes": len(settings.routes),
        "free_paths": len(settings.free_patterns),
        "methods": sorted(route.methods),
    }
    if table is not None:
        summary["scope"] = "default"
        summary["prices_in"] = "catalog"
    return summary


def _init_has_explicit_action(options: InitOptions) -> bool:
    return bool(
        options.json_mode
        or options.redetect
        or options.usdc is not None
        or options.want_usdc
        or options.target
        or options.lightning_address
        or options.mode
        or getattr(options, "yes", False)
        or options.replace_lightning_address
        or options.prices
        or options.upstream
        or options.kind
    )


def _maybe_open_installed_screen(
    options: InitOptions,
    *,
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    human: bool,
) -> int | None:
    """Bare human `init` on an already-installed folder opens the menu or Dashboard."""
    from satsgate.closing import menu_suppressed

    if not human or _init_has_explicit_action(options) or menu_suppressed():
        return None
    from satsgate.ui import _real_terminal

    if not (_real_terminal(stdin) and _real_terminal(stdout)):
        return None
    from satsgate.account_store import is_project, read_account_key
    from satsgate.machine_store import read_machine_key, read_session_key

    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
    if is_project(root):
        from satsgate.navigation import run_session

        return run_session("project", stdin=stdin, stdout=stdout, stderr=stderr, project_path=root)
    try:
        home = account_store.is_home(root)
    except Exception:
        home = False
    if home and (read_account_key() or read_machine_key() or read_session_key()):
        from satsgate.navigation import run_session
        from satsgate.status import StatusOptions

        return run_session(
            "dashboard",
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            options=StatusOptions(account_scope=True),
        )
    return None


def run_init(
    options: InitOptions,
    *,
    transport: Any = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Run init. `transport` is injected into every HTTP client this function creates."""
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    stdout, stderr = invocation.wrap(stdout), invocation.wrap(stderr)
    human = _tty(stdin) and not options.json_mode
    redirected = _maybe_open_installed_screen(options, stdin=stdin, stdout=stdout, stderr=stderr, human=human)
    if redirected is not None:
        return redirected
    console = _Console(stdin, stdout, stderr, human=human, ui=Ui.for_streams(stdout, stderr, human=human))
    console.rich_init = True
    run = _Run(human=human)
    run.options = options
    previous = _quiet_http()
    try:
        _execute(options, console, transport, run)
    except KeyboardInterrupt:
        message = "Stopped. Files already written stay as they are. To continue: satsgate init"
        if human:
            console.say(message)
            emit_menu(console)
            _restore_http(previous)
            return 130
        _fail(run, code="interrupted", step="init", message=message, exit_code=130, status="interrupted")
    except files.FileRefusal as exc:
        _fail(run, code=exc.code, step="write", message=str(exc), exit_code=3, status=exc.code)
    except Exception as exc:
        if run.exit_code == 0:
            url = run.api_url or (options.api_url or os.environ.get("SATSGATE_API_URL") or DEFAULT_API).strip()
            _fail(run, code="failed", step="init", message=network_message(url, exc), exit_code=1, status="failed")
    finally:
        _restore_http(previous)
    if run.exit_code != 0 and run.error and not run.next_steps:
        # A failed run still tells an agent what to do next, in the same words as the error.
        run.next_steps = [str(run.error["message"])]
    _emit(console, run)
    return run.exit_code
