"""`satsgate account`: the global account card and account-key rotation."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from satsgate import account_store, files, invocation, modes, projects_view
from satsgate.closing import emit_menu
from satsgate.context import ContextError, require_account_key
from satsgate.coreapi import ApiError, raise_for_status, request
from satsgate.envelope import finish
from satsgate.init import DEFAULT_API, _Console, _tty, key_preview, validate_api_url
from satsgate.ui import Ui
from satsgate_proxy.config import key_fingerprint


@dataclass
class AccountOptions:
    action: str | None = None
    yes: bool = False
    json_mode: bool = False
    api_url: str | None = None
    cwd: Path | None = None


def _account_env_location(api_url: str, key: str, transport: Any) -> dict[str, Any]:
    try:
        status, data = request(api_url, "GET", "/v1/client", key=key, transport=transport)
        if status < 400 and isinstance(data, dict):
            return {
                "account_env_machine": data.get("account_env_machine"),
                "account_env_path": data.get("account_env_path"),
            }
    except Exception:
        return {}
    return {}


def _location_card_lines(location: dict[str, Any], prefix: str) -> list[str]:
    machine = location.get("account_env_machine")
    folder = location.get("account_env_path")
    lines = [
        "Rotating the global account key requires your sg_ key in account.env,",
        "which is not on this machine.",
        "",
    ]
    if machine and folder:
        path = str(folder).rstrip("/\\")
        lines.extend(
            [
                "Where your account.env is saved:",
                f"  Machine: {machine}",
                f"  Folder:  {path}",
                f"  File:    {path}/account.env" if "\\" not in path else f"  File:    {path}\\account.env",
                "",
                f"Run this command on {machine}:",
                f"  {prefix} account rotate-key",
            ]
        )
    else:
        lines.extend(
            [
                f"Run {prefix} account rotate-key on the machine that holds",
                "~/.satsgate/account.env. Once that machine connects to Satsgate, its",
                "name and folder path will appear here automatically.",
            ]
        )
    return lines


def _whole_sat_balance(balance_msat: Any, balance_sats: Any) -> str:
    """Whole sats with a thousands separator. A fractional millisat amount stays exact."""
    if isinstance(balance_msat, int) and not isinstance(balance_msat, bool) and balance_msat % 1000 == 0:
        whole = balance_msat // 1000
        word = "sat" if abs(whole) == 1 else "sats"
        sign = "-" if whole < 0 else ""
        return f"{sign}{abs(whole):,} {word}"
    return modes.balance_text(balance_msat, balance_sats)


def _body(**kwargs: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"schema_version": 1, "ok": False, "exit_code": 1}
    base.update(kwargs)
    return finish(base)


def _emit(console: _Console, body: dict[str, Any], *, human: bool, stdout: TextIO) -> int:
    if human and body["exit_code"] == 0:
        for line in body.get("_lines") or []:
            console.say(line)
        emit_menu(console)
        return 0
    if human:
        error = body.get("error") or {}
        console.show_error(str(error.get("message") or ""), error.get("fix"))
        return int(body["exit_code"])
    public = {key: value for key, value in body.items() if key != "_lines"}
    stdout.write(json.dumps(public) + "\n")
    return int(body["exit_code"])


def _fail(code: str, message: str, fix: str, exit_code: int) -> dict[str, Any]:
    return _body(status=code, exit_code=exit_code, error={"code": code, "message": message, "fix": fix})


def run_account(
    options: AccountOptions,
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
    api_url = (options.api_url or "").strip() or DEFAULT_API
    problem = validate_api_url(api_url)
    if problem:
        return _emit(console, _fail("bad_api_url", problem, f"{prefix} account --json", 2), human=human, stdout=stdout)
    try:
        key = require_account_key()
    except ContextError as exc:
        return _emit(console, _fail(exc.code, exc.message, exc.fix, exc.exit_code), human=human, stdout=stdout)

    if options.action == "rotate-key":
        if account_store.account_file_is_read_only():
            return _emit(
                console,
                _fail(
                    "account_file_read_only",
                    "SATSGATE_ACCOUNT_FILE is read-only. Satsgate will not change that file.",
                    "Rotate the key on the computer that stores ~/.satsgate/account.env.",
                    3,
                ),
                human=human,
                stdout=stdout,
            )
        if not options.yes:
            if not human:
                return _emit(
                    console,
                    _fail(
                        "confirmation_required",
                        "Pass --yes to rotate this machine's key."
                        if (not account_store.account_path().exists() and key.startswith("sgm_"))
                        else "Pass --yes to rotate your Satsgate account key.",
                        f"{prefix} account rotate-key --yes --json",
                        3,
                    ),
                    human=human,
                    stdout=stdout,
                )
            from satsgate.account_store import key_preview as _preview

            if account_store.account_path().exists():
                sg = account_store.read_account_key() or ""
                answer = console.ask(
                    f"Rotate your Satsgate account key ({_preview(sg)} in ~/.satsgate/account.env)?\n"
                    "The old account key will stop working immediately. [y/N] "
                )
            else:
                answer = console.ask(
                    f"Rotate this machine's key ({_preview(key)})?\n"
                    "Only this machine's key will change; your other machines keep working. [y/N] "
                )
            if answer.strip().lower() not in {"y", "yes"}:
                return _emit(console, _body(ok=True, exit_code=0, status="stopped", _lines=["Stopped. Nothing was changed."]), human=human, stdout=stdout)
        from satsgate.machine_store import read_machine, update_machine_key

        machine = read_machine()
        account_here = account_store.account_path().exists() and not account_store.account_path().is_symlink()
        if account_here:
            sg = account_store.read_account_key()
            if sg and sg.startswith("sg_"):
                key = sg
        elif key.startswith("sgm_") and machine is not None:
            try:
                status, data = request(api_url, "POST", "/v1/machines/self/rotate-key", key=key, transport=transport)
                rotated = raise_for_status(status, data, fallback="Could not rotate this machine's key.")
            except ApiError as exc:
                return _emit(console, _fail(exc.code, exc.message, f"{prefix} account", 1 if exc.status >= 500 or exc.status == 0 else 3), human=human, stdout=stdout)
            new_key = rotated.get("machine_key")
            if not isinstance(new_key, str) or not new_key.startswith("sgm_"):
                return _emit(console, _fail("bad_api_key", "The core did not return a machine key.", f"{prefix} account", 1), human=human, stdout=stdout)
            update_machine_key(new_key)
            location = _account_env_location(api_url, key, transport)
            lines = ["Only this machine's key was rotated. Your other machines keep working."]
            lines.extend(_location_card_lines(location, prefix))
            body = _body(
                ok=True,
                exit_code=0,
                status="rotated",
                account_env_machine=location.get("account_env_machine"),
                account_env_path=location.get("account_env_path"),
                _lines=lines,
            )
            if human and console.ui.rich:
                console._write(console.stdout, console.ui.card("Global account key (sg_) required", _location_card_lines(location, prefix), tone="orange"))
            return _emit(console, body, human=human, stdout=stdout)
        try:
            status, data = request(api_url, "POST", "/v1/client/api-key/rotate", key=key, transport=transport)
            rotated = raise_for_status(status, data, fallback="Could not rotate the account key.")
        except ApiError as exc:
            return _emit(console, _fail(exc.code, exc.message, f"{prefix} account", 1 if exc.status >= 500 or exc.status == 0 else 3), human=human, stdout=stdout)
        new_key = rotated.get("api_key")
        if not isinstance(new_key, str) or not new_key.startswith("sg_"):
            return _emit(console, _fail("bad_api_key", "The core did not return an account key.", f"{prefix} account", 1), human=human, stdout=stdout)
        account_store.write_account_key(new_key, core_url=api_url if api_url.rstrip("/") != DEFAULT_API else None)
        folder = account_store.user_dir_display()
        body = _body(
            ok=True,
            exit_code=0,
            status="rotated",
            _lines=[f"Account key rotated and saved in {folder}account.env."],
        )
        return _emit(console, body, human=human, stdout=stdout)

    try:
        status, data = request(api_url, "GET", "/v1/client", key=key, transport=transport)
        info = raise_for_status(status, data, fallback="Could not read the account.")
    except ApiError as exc:
        return _emit(console, _fail(exc.code, exc.message, f"{prefix} account", 1), human=human, stdout=stdout)
    preview = key_preview(key)
    fingerprint = key_fingerprint(key)
    remaining = info.get("quota_remaining")
    email = info.get("alert_email") or "not set"
    email_status = info.get("alert_email_status") or ""
    msat = info.get("balance_msat")
    if isinstance(msat, int) and not isinstance(msat, bool):
        unlocks = msat // 2000
    else:
        sats = info.get("balance_sats")
        try:
            unlocks = int(sats) // 2 if sats is not None else 0
        except (TypeError, ValueError):
            unlocks = 0
    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
    mapping = account_store.read_projects()
    built = projects_view.build_rows(info.get("projects") or [], mapping, current=root)
    title = "This machine" if key.startswith("sgm_") else "Account"
    lines = [
        f"{title} {preview} (fingerprint {fingerprint})",
        f"Prepaid balance: {_whole_sat_balance(info.get('balance_msat'), info.get('balance_sats'))} (about {unlocks:,} paid unlocks)",
        f"Free unlocks left this month: {remaining}",
        f"Alerts email: {email}" + (f" ({email_status})" if email_status else ""),
        "Projects",
    ]
    if not built:
        lines.append(f"! No projects yet. To set one up in a project folder: {prefix} init")
    else:
        for index, row in enumerate(built, start=1):
            lines.extend(projects_view.format_rows(index, row))
    location = {}
    if not account_store.account_path().exists():
        location = {
            "account_env_machine": info.get("account_env_machine"),
            "account_env_path": info.get("account_env_path"),
        }
        lines.extend(_location_card_lines(location, prefix))
    body = _body(
        ok=True,
        exit_code=0,
        status="ok",
        account={"key_preview": preview, "fingerprint": fingerprint, "client_id": info.get("client_id")},
        _lines=lines,
    )
    body["balance_sats"] = info.get("balance_sats")
    body["free_unlocks_left"] = remaining if isinstance(remaining, int) and not isinstance(remaining, bool) else None
    body["projects"] = projects_view.json_rows(built)
    if location:
        body["account_env_machine"] = location.get("account_env_machine")
        body["account_env_path"] = location.get("account_env_path")
    if human:
        header = None
        if account_store.is_project(root):
            try:
                header = account_store.project_header(root, key)
            except files.FileRefusal:
                header = None
        if header:
            console.say(header)
        if console.ui.rich:
            console._write(console.stdout, console.ui.card(f"{title} {preview}", lines[1:], tone="cyan"))
            if location:
                console._write(
                    console.stdout,
                    console.ui.card("Global account key (sg_) required", _location_card_lines(location, prefix), tone="orange"),
                )
            emit_menu(console)
            return 0
    return _emit(console, body, human=human, stdout=stdout)
