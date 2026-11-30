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
import sys
from datetime import datetime, timezone
from dataclasses import dataclass, field
from importlib.resources import files as resource_files
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit

import httpx
import yaml
from satsgate_proxy import __version__ as proxy_version
from satsgate_proxy.app import build_app
from satsgate_proxy.config import ConfigError, Settings, key_fingerprint, load_settings
from satsgate_sdk import SatsgateClient, SatsgateError, create_account

from satsgate import files, guide

DEFAULT_API = "https://api.satsgate.org"
_LOCAL_HTTP = frozenset({"localhost", "127.0.0.1", "::1"})
_HTTP_LOGGERS = ("httpx", "httpcore", "httpx2", "httpcore2")
_MACAROON = re.compile(r'macaroon="([^"]+)"')
_LUD21_TIMEOUT = 10.0
_LUD21_YES = "The Lightning Address advertises LUD-21 verify. A person can pay the QR from any Lightning wallet."
_LUD21_NO = (
    "The Lightning Address does not advertise LUD-21 verify. Agents can still pay: they send the preimage. "
    "A person who pays the QR from a wallet that does not show the preimage cannot finish. "
    "To accept those payments, use a Lightning Address that advertises LUD-21 verify."
)
_LUD21_UNKNOWN = "LUD-21 verify could not be checked. Nothing was paid. Run satsgate init again to check."
_API_UPSTREAM = "http://127.0.0.1:3000"
_MCP_UPSTREAM = "http://127.0.0.1:8000"
_MCP_ROUTE = "mcp"
_PLACEHOLDER_TOOL = "example_tool"
_PLACEHOLDER_SATS = 10
_TOOL_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_LAST_CHECK = "last-check.json"
_MAX_ADDRESS_RETRIES = 3


def start_command(config: str = "satsgate-proxy.yaml") -> str:
    return f"uvx --env-file .env satsgate-proxy --config {config}"


START_COMMAND = start_command()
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
    """Flags for one `satsgate init` run. `want_usdc` None means the human is asked."""

    api_url: str | None = None
    lightning_address: str | None = None
    want_usdc: bool | None = None
    json_mode: bool = False
    docker: bool = False
    framework: str | None = None
    path: str = "/paid/**"
    upstream: str | None = None
    public_url: str = "http://127.0.0.1:8080"
    yaml_out: str | None = None
    new_account: bool = False
    replace_lightning_address: bool = False
    replace_api_key: bool = False
    cwd: Path | None = None
    kind: str | None = None
    mcp_path: str = "/mcp"
    paid_tools: list[tuple[str, int]] = field(default_factory=list)


@dataclass
class _Run:
    api_url: str = ""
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
    kind: str = "api"
    address_options: dict[str, Any] | None = None


class _Console:
    def __init__(self, stdin: TextIO, stdout: TextIO, stderr: TextIO, *, human: bool) -> None:
        self.stdin = stdin
        self.stdout = stdout
        self.stderr = stderr
        self.human = human

    def say(self, text: str) -> None:
        stream = self.stdout if self.human else self.stderr
        stream.write(text.rstrip("\n") + "\n")

    def ask(self, prompt: str) -> str:
        self.stderr.write(prompt)
        self.stderr.flush()
        return self.stdin.readline()


def looks_like_lightning_address(addr: str) -> bool:
    """Same shape the core accepts in `_looks_like_lightning_address`."""
    if not addr or "@" not in addr or "://" in addr or "/" in addr:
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


def key_preview(value: str) -> str:
    if value.startswith("sgr_"):
        prefix = "sgr_"
    elif value.startswith("sg_"):
        prefix = "sg_"
    else:
        prefix = ""
    return f"{prefix}…{value[-4:]}"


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
        logger.setLevel(logging.WARNING)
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


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _fail(run: _Run, *, code: str, step: str, message: str, exit_code: int, status: str | None = None) -> None:
    run.exit_code = exit_code
    run.status = status or ("failed" if exit_code == 1 else "usage" if exit_code == 2 else code)
    run.error = {"code": code, "step": step, "message": message}
    if exit_code == 4:
        run.status = "rate_limited"


def _payload(run: _Run) -> dict[str, Any]:
    error = dict(run.error) if run.error else None
    body: dict[str, Any] = {
        "schema_version": 1,
        "ok": run.exit_code == 0,
        "status": run.status,
        "exit_code": run.exit_code,
        "api_url": run.api_url,
        "kind": run.kind,
        "account": run.account,
        "payee_lightning_address": run.payee,
        "usdc": {
            "enabled": run.x402,
            "connect_link_file": run.connect_file,
            "expires_at": run.connect_expires,
        },
        "files": run.files,
        "route": run.route,
        "test_402": run.test_402,
        "lud21": run.lud21,
        "address_options": run.address_options,
        "start_command": run.start_command,
        "next_steps": list(run.next_steps),
        "warnings": list(run.warnings),
        "error": error,
    }
    if error and "retry_after_seconds" in error:
        body["retry_after_seconds"] = error["retry_after_seconds"]
    return body


def _emit(console: _Console, run: _Run) -> None:
    if console.human:
        if run.exit_code == 0:
            console.say("Ready.")
        elif run.error:
            console.say(run.error["message"])
        return
    console.stdout.write(json.dumps(_payload(run)) + "\n")


def _mark(run: _Run, root: Path, path: Path, state: str, *, restricted: bool) -> None:
    run.files[_rel(root, path)] = state
    if not restricted:
        if "permissions_not_restricted" not in run.warnings:
            run.warnings.append("permissions_not_restricted")
        run.restricted = False


def _account_path(root: Path) -> Path:
    return root / ".satsgate" / "account.env"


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
) -> str:
    """Template for the proxy config. Secrets stay in .env. `mcp_tools` writes an MCP route instead."""
    server = "server:\n  host: 127.0.0.1\n  port: 8080\n"
    if x402:
        server += f"  public_base: {json.dumps(public_base)}\n"
    extra = "    x402: true\n    x402_mode: test\n" if x402 else ""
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
    return options.mcp_path if options.kind == "mcp" else options.path


def _render(options: InitOptions, api_url: str, *, x402: bool = False) -> str:
    """The YAML this run owns, from the options. Every caller goes through here."""
    return render_yaml(
        api_url=api_url,
        upstream=options.upstream or _API_UPSTREAM,
        route_path=_route_path(options),
        x402=x402,
        public_base=options.public_url,
        config=options.yaml_out or "satsgate-proxy.yaml",
        mcp_tools=_mcp_tools(options),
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


def render_compose(yaml_path: Path, root: Path) -> str:
    """Compose a merchant can build outside this repo. Secrets stay in env_file."""
    image = f"ghcr.io/mike-io-hash/satsgate-proxy:{proxy_version}"
    source = _compose_source(root, yaml_path)
    document = {
        "services": {
            "satsgate-proxy": {
                "image": image,
                "env_file": ".env",
                "read_only": True,
                "user": "65532:65532",
                "ports": ["127.0.0.1:8080:8080"],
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
                    "exec satsgate-proxy --config /tmp/proxy.yaml\n",
                ],
            }
        }
    }
    header = (
        "# satsgate-proxy for this project. Secrets are read from .env.\n"
        f"# The image is public on GHCR: {image}\n"
        "# To build it yourself, use proxy/Dockerfile from the repo.\n"
        "# upstream.base_url 127.0.0.1 is this container, not the merchant app.\n"
        "# Use host.docker.internal when the app runs on the host.\n"
        "# The merchant YAML keeps host 127.0.0.1 for local uvx. This service\n"
        "# rewrites that listen address to 0.0.0.0 so the published port works.\n"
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


def _write_account(run: _Run, root: Path, key: str, *, state: str = "created") -> None:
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
    path = directory / "account.env"
    text = f"{files.ACCOUNT_KEY}={key}\n"
    ok = files.atomic_write(path, text, mode=0o600)
    _mark(run, root, path, state, restricted=dir_ok and ok)
    if not dir_ok:
        run.restricted = False
        if "permissions_not_restricted" not in run.warnings:
            run.warnings.append("permissions_not_restricted")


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
                message="The saved account key was rejected. Refusing to open another account.",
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
    directory = root / ".satsgate"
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


def _open_account(
    run: _Run, api_url: str, transport: Any, root: Path, *, state: str = "created", command: str = "init"
) -> str | None:
    try:
        opened = create_account(base_url=api_url, transport=transport)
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
        _fail(run, code="network", step="create_account", message=exc.__class__.__name__, exit_code=1, status="failed")
        return None
    key = str(opened["api_key"])
    run.client_id = int(opened["client_id"])
    terms = opened.get("terms_url")
    if isinstance(terms, str) and terms:
        run.terms_url = terms
    _write_account(run, root, key, state=state)
    return key


def _confirm_new_account(console: _Console, options: InitOptions, exists: bool) -> bool:
    if not exists:
        return True
    if not options.new_account and console.human:
        answer = console.ask("An account key is already saved. Open a new account? [y/N] ")
        return answer.strip().lower() in {"y", "yes"}
    return bool(options.new_account)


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
            message="The account already has a different Lightning Address.",
            exit_code=3,
            status="payee_differs",
        )
        run.payee = current
        return False
    try:
        saved = client.set_payee(address)
    except SatsgateError as exc:
        _fail(run, code=_error_code(exc), step="set_payee", message=str(exc), exit_code=1, status="failed")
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
) -> str | None:
    if current and not must_mint:
        probe = _client(client.base_url, current, transport)
        try:
            probe.balance()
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
                    message="SATSGATE_API_KEY in .env does not match a usable key.",
                    exit_code=3,
                    status="env_conflict",
                )
                return None
        finally:
            probe.close()
    try:
        created = client.create_api_key(label="satsgate-init proxy", resource_prefix="route:")
    except SatsgateError as exc:
        _fail(run, code=_error_code(exc), step="create_api_key", message=str(exc), exit_code=1, status="failed")
        return None
    key = created.get("api_key")
    if not isinstance(key, str) or not key.startswith("sgr_"):
        _fail(
            run,
            code="bad_api_key",
            step="create_api_key",
            message="The core did not return a restricted key.",
            exit_code=1,
            status="failed",
        )
        return None
    return key


def _prepare_env(
    run: _Run,
    root: Path,
    console: _Console,
    api_key: str,
    origin_secret: str,
    *,
    force_replace: set[str] | None = None,
) -> bool:
    path = root / ".env"
    files.refuse_symlink(path)
    updates = {files.API_KEY: api_key, files.ORIGIN_SECRET: origin_secret}
    existing = ""
    created = not path.exists()
    previous_mode = 0o600
    if path.exists():
        existing = files.read_text(path)
        previous_mode = files.mode_of(path)
        if previous_mode & 0o077:
            if "env_is_group_readable" not in run.warnings:
                run.warnings.append("env_is_group_readable")
            if console.human:
                answer = console.ask("Restrict .env to owner-only? [y/N] ")
                if answer.strip().lower() in {"y", "yes"}:
                    previous_mode = 0o600
    replace: set[str] = set(force_replace or ())
    conflicts_first = files.merge_env(existing, updates, replace=replace)[1]
    if conflicts_first:
        if not console.human:
            _fail(
                run,
                code="env_conflict",
                step="write_env",
                message="A SATSGATE_* value in .env differs. It was not changed.",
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
) -> Path | None:
    files.refuse_symlink(path)
    if path.exists():
        current = files.read_text(path)
        if current == text:
            _mark(run, root, path, "unchanged", restricted=True)
            return path
        if allow_update_from is not None and current == allow_update_from:
            files.atomic_write(path, text, mode=mode)
            _mark(run, root, path, "updated", restricted=True)
            return path
        if not console.human:
            _fail(
                run,
                code="file_exists",
                step=step,
                message=f"{path.name} already exists and was not overwritten.",
                exit_code=3,
                status="file_exists",
            )
            return None
        answer = console.ask(f"{path.name} exists and will not be overwritten. New path, or empty to stop: ")
        chosen = answer.strip()
        if not chosen:
            _fail(
                run,
                code="file_exists",
                step=step,
                message=f"{path.name} already exists and was not overwritten.",
                exit_code=3,
                status="file_exists",
            )
            return None
        return _place_file(run, root, Path(chosen) if Path(chosen).is_absolute() else root / chosen, console, text, step=step, mode=mode)
    files.atomic_write(path, text, mode=mode)
    _mark(run, root, path, "created", restricted=True)
    return path


def _place_yaml(
    run: _Run,
    root: Path,
    options: InitOptions,
    console: _Console,
    text: str,
    *,
    plain: str,
    x402_text: str,
) -> Path | None:
    path = _yaml_path(root, options)
    if path.exists() and not path.is_symlink() and files.read_text(path) == x402_text and text != x402_text:
        # The merchant already turned USDC on. Leaving it on is the idempotent re-run.
        # Turning it off is a separate decision and is not done here.
        _mark(run, root, path, "unchanged", restricted=True)
        run.x402 = True
        run.kept_usdc = True
        return path
    placed = _place_file(
        run,
        root,
        path,
        console,
        text,
        step="write_yaml",
        allow_update_from=plain if plain != text else None,
    )
    if placed is None and console.human and run.exit_code == 0:
        return None
    return placed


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


def _deliver_connect(run: _Run, root: Path, console: _Console, url: str, expires: int) -> None:
    """Human TTY prints the link once. Every other mode writes a 0600 file and does not print it."""
    run.connect_expires = int(expires)
    if console.human and _tty(console.stdout):
        console.say(url)
        answer = console.ask("Open the connect link in a browser? [y/N] ")
        if answer.strip().lower() in {"y", "yes"}:
            import webbrowser

            webbrowser.open(url)
        return
    path = root / ".satsgate" / "connect-link.txt"
    files.refuse_symlink(path)
    ok = files.atomic_write(path, url if url.endswith("\n") else url + "\n", mode=0o600)
    run.connect_file = _rel(root, path)
    _mark(run, root, path, "created", restricted=ok)


def x402_offer_problem(header: str) -> tuple[str, str] | None:
    """None when the offer is on Base Sepolia. An empty header is a missing offer."""
    if not header:
        return ("x402_offer_missing", "The core returned no USDC offer.")
    try:
        document = json.loads(base64.b64decode(header))
        network = document["accepts"][0]["network"]
    except (ValueError, KeyError, IndexError, TypeError):
        return ("x402_offer_missing", "The core returned no USDC offer.")
    if network != "eip155:84532":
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


def _probe(
    run: _Run,
    settings: Settings,
    proxy_transport: Any,
    sdk_transport: Any,
    route_path: str,
    *,
    mcp_tool: str | None = None,
    price_sats: int = 10,
) -> bool:
    """One unpaid 402 through the in-memory proxy. No verify, no settle, no payment."""
    app = build_app(settings, transport=proxy_transport)
    if mcp_tool is not None:
        return _probe_mcp(run, _probe_post_mcp(app, route_path, mcp_tool), price_sats)
    response = _probe_get(app, route_path)
    challenge = response.headers.get("www-authenticate", "")
    if response.status_code == 402 and challenge.startswith("L402 "):
        amount = response.json().get("amount_sats")
        if int(amount) != 10:
            _fail(run, code="test_402", step="test_402", message="The test challenge was not 10 sats.", exit_code=1, status="failed")
            return False
        rail_x402 = False
        if run.x402:
            problem = x402_offer_problem(response.headers.get("payment-required", ""))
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
        diagnostic = _client(settings.core_base_url, settings.api_key, sdk_transport)
        try:
            try:
                diagnostic.paywall_challenge(resource="route:first", amount_sats=10)
                code = "paywall_unavailable"
            except SatsgateError as exc:
                code = _error_code(exc)
        finally:
            diagnostic.close()
        run.test_402 = {"ok": False, "rail_lightning": False, "rail_x402": False, "debited": False}
        _fail(
            run,
            code=code,
            step="test_402",
            message="The test 402 failed. No payment was sent.",
            exit_code=1,
            status="failed",
        )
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
        run.warnings.append("lud21_not_supported")
        return
    run.lud21 = {"supported": None, "detail": _LUD21_UNKNOWN}
    run.warnings.append("lud21_not_checked")


def _block_existing_outputs(
    run: _Run,
    root: Path,
    options: InitOptions,
    framework: str,
    api_url: str,
    *,
    allow_x402: bool,
) -> bool:
    """Refuse a foreign YAML or snippet before an account or a key is created."""
    owned = {_render(options, api_url)}
    if allow_x402:
        owned.add(_render(options, api_url, x402=True))
    yaml_path = _yaml_path(root, options)
    if yaml_path.exists() and not yaml_path.is_symlink() and files.read_text(yaml_path) not in owned:
        _fail(
            run,
            code="file_exists",
            step="write_yaml",
            message=f"{yaml_path.name} already exists and was not overwritten.",
            exit_code=3,
            status="file_exists",
        )
        return False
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
                message=f"{path.name} already exists and was not overwritten.",
                exit_code=3,
                status="file_exists",
            )
            return False
    return True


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


def _fill_next_steps(run: _Run, options: InitOptions) -> None:
    config = options.yaml_out or "satsgate-proxy.yaml"
    steps = [
        f"Start the proxy: {start_command(config)}",
        "Add the origin check. Set SATSGATE_ORIGIN_SECRET on the origin from .env. "
        "A client that can reach the origin directly must fail closed.",
        "The packaged Caddy snippet is a note. It does not check the signature by itself.",
    ]
    if options.kind != "mcp":
        steps.append(
            "A FastAPI or Starlette app can skip the proxy: put @paid(sats=10) under the route decorator of "
            "each priced route and add app = protect(app). Both come from satsgate. protect reads "
            "SATSGATE_API_KEY from the environment."
        )
    if options.kind == "mcp":
        tools = _mcp_tools(options) or ()
        priced = ", ".join(f"{name} ({price} sats)" for name, price in tools)
        steps.insert(
            1,
            f"Point MCP clients at http://127.0.0.1:8080{options.mcp_path}. Paid tools: {priced}. "
            "Every other MCP message is forwarded free.",
        )
        if not options.paid_tools:
            if "example_tool_placeholder" not in run.warnings:
                run.warnings.append("example_tool_placeholder")
            steps.insert(
                2,
                f"{_PLACEHOLDER_TOOL} is a placeholder. Delete the YAML and run satsgate init --kind mcp "
                "--paid-tool NAME=SATS with the tool you charge for. The keys are reused.",
            )
        steps.append(
            "A FastMCP or MCP Python server can charge a tool in process, with no proxy: "
            "put @paid_tool(sats=10) under @mcp.tool() and add app = protect(mcp.streamable_http_app()). "
            "Both come from satsgate. Unmarked tools stay free. protect reads SATSGATE_API_KEY from the environment."
        )
    if run.lud21 and run.lud21.get("supported") is False:
        steps.append(guide.guide_step("init", replace=True))
    if run.x402:
        if run.kept_usdc:
            steps.append(
                "USDC test mode stays on in the existing config. This run does not turn it off. "
                "To turn it off, delete the YAML and run init again. It is regenerated and the keys are reused. "
                "Manual edits to the YAML are lost. To keep them, remove the route's `x402` and `x402_mode` "
                "lines and restart the proxy instead."
            )
        steps.append(
            "Pay once on Base Sepolia from a buyer agent (for example satsgate-mcp-pay, "
            "with the key on the buyer's machine). Test mode is free."
        )
        steps.append(f"Buyers need a public URL. server.public_base is {options.public_url}.")
    elif run.connect_expires is not None:
        steps.append(
            "Open the connect link, connect the wallet, then run satsgate init again with --want-usdc."
        )
    else:
        steps.append("To also accept USDC on Base, run satsgate init again with --want-usdc.")
    if run.terms_url:
        steps.append(f"Terms: {run.terms_url}")
    if options.docker:
        steps.append("docker compose -f docker-compose.satsgate.yml up")
    run.next_steps = steps
    run.start_command = start_command(config)


def _finish_success(run: _Run, console: _Console) -> None:
    if run.account_key:
        run.account = {
            "client_id": run.client_id,
            "key_preview": key_preview(run.account_key),
            "fingerprint": key_fingerprint(run.account_key),
            "reused": run.reused_account,
        }
    if console.human and run.account:
        console.say(f"Account {run.account['key_preview']} fp {run.account['fingerprint']}")
        if run.api_key:
            console.say(f"Proxy key {key_preview(run.api_key)} fp {key_fingerprint(run.api_key)}")
        if run.payee:
            console.say(f"Lightning Address {run.payee}")
        if run.lud21:
            console.say(str(run.lud21["detail"]))
        if run.terms_url:
            console.say(f"Terms {run.terms_url}")
        for step in run.next_steps:
            console.say(step)


def _address_guide(run: _Run, console: _Console) -> None:
    run.address_options = guide.address_options()
    if console.human:
        for line in guide.guide_lines():
            console.say(line)
    else:
        run.next_steps.append(guide.guide_step())


def _mcp_options(run: _Run, options: InitOptions, console: _Console) -> bool:
    path = (options.mcp_path or "").strip()
    if not path.startswith("/") or "*" in path or "?" in path or "#" in path:
        _fail(run, code="bad_mcp_path", step="validate", message="--mcp-path must start with / and has no *.", exit_code=2, status="usage")
        return False
    options.mcp_path = path
    if options.paid_tools or not console.human:
        names = [name for name, _price in options.paid_tools]
        if len(set(names)) != len(names):
            _fail(run, code="bad_paid_tool", step="validate", message="Each --paid-tool name can appear once.", exit_code=2, status="usage")
            return False
        return True
    name = console.ask(f"Tool to charge for (Enter for {_PLACEHOLDER_TOOL}): ").strip()
    if not name:
        return True
    price_text = console.ask(f"Price in sats for {name} [{_PLACEHOLDER_SATS}]: ").strip() or str(_PLACEHOLDER_SATS)
    parsed = parse_paid_tool(f"{name}={price_text}")
    if parsed is None:
        _fail(
            run,
            code="bad_paid_tool",
            step="validate",
            message="A tool name uses letters, digits, '_', '.', or '-', and the price is 1 to 10000000 sats.",
            exit_code=2,
            status="usage",
        )
        return False
    options.paid_tools = [parsed]
    return True


def _offer_other_address(run: _Run, console: _Console, client: SatsgateClient, probe_and_check: Any) -> bool:
    """Human mode only. After a `false` LUD-21 answer, offer another address. The YAML does not change."""
    tries = 0
    while console.human and run.lud21 and run.lud21.get("supported") is False and tries < _MAX_ADDRESS_RETRIES:
        console.say("This address works for agents. A person paying the QR may not be able to finish.")
        for line in guide.guide_lines()[1:]:
            console.say(line)
        answer = console.ask("Try another Lightning Address? [y/N] ")
        if answer.strip().lower() not in {"y", "yes"}:
            return True
        new = console.ask("Lightning Address: ").strip()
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


def _execute(options: InitOptions, console: _Console, transport: Any, run: _Run) -> None:
    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
    sdk_transport, proxy_transport = _split_transport(transport)
    raw_url = (options.api_url or os.environ.get("SATSGATE_API_URL") or DEFAULT_API).strip()
    problem = validate_api_url(raw_url)
    run.api_url = raw_url
    if problem:
        _fail(run, code="bad_api_url", step="validate", message=problem, exit_code=2, status="usage")
        return
    for path in (_account_path(root), root / ".env", _yaml_path(root, options)):
        if path.is_symlink():
            _fail(
                run,
                code="symlink_refused",
                step="validate",
                message=f"{path.name} is a symlink and was not written.",
                exit_code=3,
                status="symlink_refused",
            )
            return
    kind = options.kind
    if kind is None and console.human:
        kind = console.ask("What are you charging for? [api/mcp] (Enter for api): ").strip().lower() or "api"
    kind = kind or "api"
    if kind not in {"api", "mcp"}:
        _fail(run, code="bad_kind", step="validate", message="--kind must be api or mcp.", exit_code=2, status="usage")
        return
    options.kind = kind
    run.kind = kind
    if kind == "mcp" and not _mcp_options(run, options, console):
        return
    if options.upstream is None:
        options.upstream = _MCP_UPSTREAM if kind == "mcp" else _API_UPSTREAM
    address = (options.lightning_address or "").strip()
    if console.human and not address:
        address = console.ask("Lightning Address (Enter if you don't have one): ").strip()
    if not address:
        _fail(
            run,
            code="missing_lightning_address",
            step="validate",
            message="Lightning Address is required. Pass --lightning-address.",
            exit_code=2,
            status="usage",
        )
        _address_guide(run, console)
        return
    if not looks_like_lightning_address(address):
        _fail(
            run,
            code="invalid_lightning_address",
            step="validate",
            message="Lightning Address is not a user@domain name.",
            exit_code=2,
            status="usage",
        )
        return
    run.payee = address
    # USDC test mode and the origin snippet are flags only. Human mode no longer asks.
    want = bool(options.want_usdc)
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
    options.want_usdc = want

    account_file = _account_path(root)
    saved_key = _read_account_key(account_file) if account_file.exists() else None
    if not _block_existing_outputs(
        run,
        root,
        options,
        framework,
        raw_url,
        allow_x402=saved_key is not None,
    ):
        return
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
        body = _validate_saved_key(run, raw_url, saved_key_use, sdk_transport)
        if run.exit_code != 0:
            return
        run.account_key = saved_key_use
        run.client_id = int((body or {}).get("client_id") or 0)
        _mark(run, root, account_file, "unchanged", restricted=True)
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

    replace_payee = bool(options.replace_lightning_address)
    client = _client(raw_url, run.account_key, sdk_transport)
    try:
        peeked = client.get_client()
        terms = peeked.get("terms_url")
        if isinstance(terms, str) and terms:
            run.terms_url = terms
        run.evm_verified = bool(peeked.get("payee_evm_verified"))
        run.x402 = bool(options.want_usdc) and run.evm_verified
        stored = (peeked.get("payee_lightning_address") or "").strip()
        if stored and stored != address and not replace_payee and console.human:
            answer = console.ask("Replace the saved Lightning Address? [y/N] ")
            replace_payee = answer.strip().lower() in {"y", "yes"}
        if not _set_payee(run, client, address, replace=replace_payee or not stored or stored == address):
            return
        env_path = root / ".env"
        current_env = files.parse_env(files.read_text(env_path)) if env_path.exists() and not env_path.is_symlink() else {}
        existing_api = current_env.get(files.API_KEY) or None
        api_key = _resolve_api_key(
            run,
            client,
            existing_api,
            sdk_transport,
            allow_replace=console.human or options.replace_api_key,
            must_mint=run.replacing_account,
        )
        if api_key is None:
            return
        run.api_key = api_key
        origin = current_env.get(files.ORIGIN_SECRET, "").strip()
        if not origin:
            origin = secrets.token_hex(32)
        run.origin_secret = origin
        forced = {files.API_KEY} if run.replacing_account else None
        if not _prepare_env(run, root, console, api_key, origin, force_replace=forced):
            return
        _git_warning(run, root, console)
        if options.want_usdc and not run.evm_verified:
            try:
                link = client.create_connect_link()
            except SatsgateError as exc:
                _fail(run, code=_error_code(exc), step="connect", message=str(exc), exit_code=1, status="failed")
                return
            _deliver_connect(run, root, console, str(link["connect_url"]), int(link["expires_at"]))
        plain = _render(options, raw_url)
        yaml_text = _render(options, raw_url, x402=run.x402)
        x402_text = _render(options, raw_url, x402=True)
        yaml_path = _place_yaml(run, root, options, console, yaml_text, plain=plain, x402_text=x402_text)
        if yaml_path is None:
            return
        try:
            settings = _validate_yaml(yaml_path, api_key, origin)
        except ConfigError as exc:
            _fail(run, code="invalid_yaml", step="write_yaml", message=str(exc), exit_code=1, status="failed")
            return
        tools = _mcp_tools(options)
        probe_tool = tools[0] if tools else None
        resource = f"route:{_MCP_ROUTE}:{probe_tool[0]}" if probe_tool else "route:first"

        def probe_and_check() -> bool:
            if not _probe(
                run,
                settings,
                proxy_transport,
                sdk_transport,
                _route_path(options),
                mcp_tool=probe_tool[0] if probe_tool else None,
                price_sats=probe_tool[1] if probe_tool else 10,
            ):
                return False
            _check_lud21(run, settings, sdk_transport, resource)
            save_last_check(run, root, run.payee or address, (run.lud21 or {}).get("supported"))
            return True

        if not probe_and_check():
            return
        if not _offer_other_address(run, console, client, probe_and_check):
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
            )
            if compose is None:
                return
        if tools is not None:
            run.route = {
                "name": _MCP_ROUTE,
                "kind": "mcp",
                "path": options.mcp_path,
                "signal": "in_band",
                "default": "free",
                "tools": {name: price for name, price in tools},
                "resource": resource,
                "x402": run.x402,
                "key_preview": key_preview(api_key),
                "fingerprint": key_fingerprint(api_key),
            }
        else:
            run.route = {
                "name": "first",
                "kind": "api",
                "path": options.path,
                "price_sats": 10,
                "access": "per_request",
                "resource": "route:first",
                "x402": run.x402,
                "key_preview": key_preview(api_key),
                "fingerprint": key_fingerprint(api_key),
            }
        _fill_next_steps(run, options)
        _finish_success(run, console)
    finally:
        client.close()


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
    human = _tty(stdin) and not options.json_mode
    console = _Console(stdin, stdout, stderr, human=human)
    run = _Run()
    previous = _quiet_http()
    try:
        _execute(options, console, transport, run)
    except files.FileRefusal as exc:
        _fail(run, code=exc.code, step="write", message=str(exc), exit_code=3, status=exc.code)
    except Exception as exc:
        if run.exit_code == 0:
            _fail(run, code="failed", step="init", message=exc.__class__.__name__, exit_code=1, status="failed")
    finally:
        _restore_http(previous)
    _emit(console, run)
    return run.exit_code
