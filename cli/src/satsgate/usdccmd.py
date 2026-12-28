"""`satsgate usdc`: connect a wallet to accept USDC on Base for the whole account."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from satsgate_sdk import SatsgateError

from satsgate import account_store, files, invocation
from satsgate.closing import emit_menu
from satsgate.context import ContextError, require_account_key
from satsgate.envelope import finish
from satsgate.init import (
    DEFAULT_API,
    _BLOCKED_NEXT_STEP,
    _Console,
    _client,
    _error_code,
    _split_transport,
    _tty,
    _utc,
    _wait_for_wallet,
    network_message,
    validate_api_url,
)
from satsgate.status import _short_evm, _usdc_plain
from satsgate.ui import Ui

_JSON_NEXT = (
    "To turn USDC on or off for one project, open that project's complete Project Menu from the Dashboard "
    "and use option 2, or run satsgate price --project <name>."
)


@dataclass
class UsdcOptions:
    check: bool = False
    replace: bool = False
    api_url: str | None = None
    json_mode: bool = False
    cwd: Path | None = None


def _usdc_fields(info: dict[str, Any] | None) -> dict[str, Any]:
    info = info or {}
    address = info.get("payee_evm_address")
    return {
        "payee_verified": bool(info.get("payee_evm_verified")),
        "payee_flagged": bool(info.get("payee_flagged")),
        "payee_evm_address": address if isinstance(address, str) else None,
    }


def _body(**kwargs: Any) -> dict[str, Any]:
    trailing = {
        key: kwargs.pop(key)
        for key in ("error", "next_steps", "action_required", "warnings")
        if key in kwargs
    }
    base: dict[str, Any] = {
        "schema_version": 1,
        "ok": False,
        "exit_code": 1,
        "status": "",
        "already_connected": False,
        "usdc": {"payee_verified": False, "payee_flagged": False, "payee_evm_address": None},
        "connect_link_file": None,
        "connect_expires_at": None,
    }
    base.update(kwargs)
    finish(base)
    for key in ("error", "next_steps", "action_required", "warnings"):
        if key in trailing:
            base[key] = trailing[key]
    return base


def _fail(code: str, message: str, fix: str, exit_code: int, *, status: str | None = None, **extra: Any) -> dict[str, Any]:
    return _body(
        status=status or code,
        exit_code=exit_code,
        error={"code": code, "message": message, "fix": fix},
        **extra,
    )


def _emit(console: _Console, body: dict[str, Any], *, human: bool, stdout: TextIO, lines: list[str] | None = None) -> int:
    if human and body["exit_code"] == 0:
        for line in lines or []:
            console.say(line)
        emit_menu(console)
        return 0
    if human:
        error = body.get("error") or {}
        if error.get("code") == "payee_flagged":
            console.show_error(str(error.get("message") or _BLOCKED_NEXT_STEP), "satsgate status")
        else:
            console.show_error(str(error.get("message") or ""), error.get("fix"))
        return int(body["exit_code"])
    stdout.write(json.dumps(body) + "\n")
    return int(body["exit_code"])


def _link_path() -> Path:
    return account_store.user_dir() / "connect-link.txt"


def _link_display() -> str:
    return account_store.user_dir_display() + "connect-link.txt"


def _drop_link() -> None:
    path = _link_path()
    try:
        if path.is_symlink() or not path.exists():
            return
        path.unlink()
    except OSError:
        return


def _save_link(url: str) -> bool:
    try:
        account_store.ensure_user_dir()
        path = _link_path()
        files.refuse_symlink(path)
        files.atomic_write(path, url if url.endswith("\n") else url + "\n", mode=0o600)
        return True
    except (OSError, files.FileRefusal):
        return False


def _connected_lines(info: dict[str, Any]) -> list[str]:
    prefix = invocation.cli()
    body = {"usdc": _usdc_fields(info)}
    return [
        _usdc_plain(body),
        f"This wallet is connected to your whole account. To use a different wallet, run: {prefix} usdc --replace",
        (
            "To turn USDC on or off for one project, open that project's complete Project Menu from the Dashboard "
            f"and use option 2, or run {prefix} price --project <name>."
        ),
    ]


def _read_account(client: Any) -> dict[str, Any]:
    return client.get_client()


def run_usdc(
    options: UsdcOptions,
    *,
    transport: Any = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    stdout, stderr = invocation.wrap(stdout), invocation.wrap(stderr)
    human = _tty(stdout) and _tty(stdin) and not options.json_mode
    console = _Console(stdin, stdout, stderr, human=human, ui=Ui.for_streams(stdout, stderr, human=human))
    prefix = invocation.cli()
    api_url = (options.api_url or os.environ.get("SATSGATE_API_URL") or DEFAULT_API).strip()
    problem = validate_api_url(api_url)
    if problem:
        return _emit(
            console,
            _fail("bad_api_url", problem, f"{prefix} usdc --json", 2, status="usage"),
            human=human,
            stdout=stdout,
        )
    if options.check and options.replace:
        return _emit(
            console,
            _fail(
                "usage",
                "--check and --replace cannot be used together.",
                f"{prefix} usdc --check --json",
                2,
                status="usage",
            ),
            human=human,
            stdout=stdout,
        )
    try:
        key = require_account_key()
    except ContextError as exc:
        return _emit(console, _fail(exc.code, exc.message, exc.fix, exc.exit_code), human=human, stdout=stdout)

    sdk_transport, _proxy = _split_transport(transport)
    client = _client(api_url, key, sdk_transport)
    try:
        try:
            info = _read_account(client)
        except SatsgateError as exc:
            if exc.status_code in {401, 403}:
                return _emit(
                    console,
                    _fail(
                        "account_key_rejected",
                        __import__("satsgate.keylabel", fromlist=["rejected_message"]).rejected_message(key, saved=True),
                        f"{prefix} init",
                        3,
                        status="attention",
                    ),
                    human=human,
                    stdout=stdout,
                )
            return _emit(
                console,
                _fail(_error_code(exc), str(exc), f"{prefix} usdc --json", 1, status="failed"),
                human=human,
                stdout=stdout,
            )
        except Exception as exc:
            return _emit(
                console,
                _fail("network", network_message(api_url, exc), f"{prefix} usdc --json", 1, status="failed"),
                human=human,
                stdout=stdout,
            )

        usdc = _usdc_fields(info)
        if usdc["payee_flagged"]:
            return _emit(
                console,
                _fail(
                    "payee_flagged",
                    _BLOCKED_NEXT_STEP,
                    "satsgate status",
                    3,
                    status="payee_flagged",
                    usdc=usdc,
                ),
                human=human,
                stdout=stdout,
            )

        verified = bool(usdc["payee_verified"])
        if verified:
            _drop_link()
        if verified and not options.replace:
            body = _body(
                ok=True,
                exit_code=0,
                status="connected",
                already_connected=True,
                usdc=usdc,
                next_steps=[invocation.localize(_JSON_NEXT)],
            )
            return _emit(console, body, human=human, stdout=stdout, lines=_connected_lines(info))

        if options.check:
            body = _body(
                ok=True,
                exit_code=0,
                status="not_connected",
                already_connected=False,
                usdc=usdc,
                action_required=[
                    {
                        "reason": "usdc_not_connected",
                        "detail": "No wallet is connected yet.",
                        "command": f"{prefix} usdc --json",
                    }
                ],
            )
            lines = [
                "USDC on Base: off",
                f"No wallet is connected yet. To connect one, run: {prefix} usdc",
            ]
            return _emit(console, body, human=human, stdout=stdout, lines=lines)

        if verified and options.replace and human:
            short = _short_evm(str(usdc["payee_evm_address"] or ""))
            answer = console.ask(f"A wallet is already connected ({short}). Replace it with a different one? [y/N] ")
            if answer.strip().lower() not in {"y", "yes"}:
                return _emit(
                    console,
                    _body(ok=True, exit_code=0, status="stopped", already_connected=True, usdc=usdc),
                    human=True,
                    stdout=stdout,
                    lines=["Stopped. Nothing was changed."],
                )

        try:
            link = client.create_connect_link()
        except SatsgateError as exc:
            if exc.status_code in {401, 403}:
                return _emit(
                    console,
                    _fail(
                        "account_key_rejected",
                        __import__("satsgate.keylabel", fromlist=["rejected_message"]).rejected_message(key, saved=True),
                        f"{prefix} init",
                        3,
                        status="attention",
                        usdc=usdc,
                    ),
                    human=human,
                    stdout=stdout,
                )
            return _emit(
                console,
                _fail(_error_code(exc), str(exc), f"{prefix} usdc --json", 1, status="failed", usdc=usdc),
                human=human,
                stdout=stdout,
            )
        except Exception as exc:
            return _emit(
                console,
                _fail("network", network_message(api_url, exc), f"{prefix} usdc --json", 1, status="failed", usdc=usdc),
                human=human,
                stdout=stdout,
            )

        url = str(link.get("connect_url") or "")
        expires = int(link.get("expires_at") or 0)
        saved = _save_link(url)
        if not saved and not human:
            return _emit(
                console,
                _fail(
                    "connect_link_not_saved",
                    "The connect link could not be saved.",
                    f"{prefix} usdc --json",
                    1,
                    status="failed",
                    usdc=usdc,
                ),
                human=human,
                stdout=stdout,
            )

        if not human:
            when = _utc(expires)
            body = _body(
                ok=True,
                exit_code=0,
                status="pending",
                already_connected=False,
                usdc=usdc,
                connect_link_file=_link_display(),
                connect_expires_at=expires,
                action_required=[
                    {
                        "reason": "usdc_pending",
                        "detail": (
                            "USDC is not on yet. The wallet owner opens the link in "
                            f"{_link_display()} in a browser and connects the wallet before {when}. "
                            "Lightning works meanwhile."
                        ),
                        "command": f"{prefix} usdc --check --json",
                    }
                ],
            )
            return _emit(console, body, human=False, stdout=stdout)

        from satsgate.browser import has_local_browser
        from satsgate.init import _show_headless_usdc

        if not has_local_browser():
            _show_headless_usdc(console, url)
        else:
            console.say(
                "Open this link in your browser and follow the steps to connect your USDC wallet on Base. "
                "Do not share it with anyone."
            )
            console.say(url)
            if saved:
                console.say(
                    f"The link is also saved in {_link_display()} (only you can read it) until it expires at {_utc(expires)}."
                )
            answer = console.ask("Open it in your browser? [Y/n] ")
            if answer.strip().lower() not in {"n", "no"}:
                import webbrowser

                try:
                    webbrowser.open(url)
                except Exception:
                    pass
        connected = _wait_for_wallet(
            console,
            client,
            expires,
            retry_command="satsgate usdc",
            connected_message="Wallet connected.",
        )
        if not connected:
            try:
                latest = _read_account(client)
            except Exception:
                latest = {}
            if latest.get("payee_flagged"):
                return 3
            emit_menu(console)
            return 0
        try:
            latest = _read_account(client)
        except Exception:
            latest = info
        _drop_link()
        short = ""
        address = latest.get("payee_evm_address")
        if isinstance(address, str) and address:
            short = _short_evm(address)
        ready = f"Ready. USDC on Base: on ({short})" if short else "Ready. USDC on Base: on"
        console.say(ready)
        console.say(
            "To turn USDC on or off for one project, open that project's complete Project Menu from the Dashboard "
            f"and use option 2, or run {prefix} price --project <name>."
        )
        emit_menu(console)
        return 0
    finally:
        client.close()
