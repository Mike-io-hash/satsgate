"""`satsgate project`: list, create, inspect, payee, rotate, and delete projects."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from satsgate import account_store, files, invocation, projects_view
from satsgate.closing import emit_menu
from satsgate.context import ContextError, optional_account_key, require_account_key
from satsgate.coreapi import ApiError, raise_for_status, request
from satsgate.envelope import finish
from satsgate.coreurl import resolve_core_url
from satsgate.init import _Console, _tty, validate_api_url
from satsgate.ui import Ui


@dataclass
class ProjectOptions:
    action: str = "list"
    name: str | None = None
    lightning: str | None = None
    inherit: bool = False
    usdc: bool = False
    write_env: bool = False
    yes: bool = False
    json_mode: bool = False
    api_url: str | None = None
    cwd: Path | None = None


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


def _map_http(status: int, data: dict[str, Any], prefix: str) -> dict[str, Any] | None:
    if status == 451:
        return _fail("region_unavailable", "Satsgate is not available in this region.", f"{prefix} project list", 3)
    if status == 409 and data.get("error") == "project_limit":
        return _fail(
            "project_limit",
            str(data.get("detail") or "This account cannot create another project right now."),
            f"{prefix} project list",
            3,
        )
    if status == 404 or data.get("error") == "project_not_found":
        name = data.get("name") or ""
        return _fail("project_not_found", f"Project '{name}' was not found in your account.", f"{prefix} project list", 2)
    return None


def _require_name(raw: str | None, prefix: str) -> tuple[str | None, dict[str, Any] | None]:
    if raw is None or not str(raw).strip():
        return None, _fail("invalid_project", account_store.INVALID_PROJECT, f"{prefix} project list", 2)
    cleaned = account_store.normalize_project_name(str(raw))
    if cleaned is None:
        return None, _fail("invalid_project", account_store.INVALID_PROJECT, f"{prefix} project list", 2)
    return cleaned, None


def _payee_line(project: dict[str, Any]) -> str:
    lightning = project.get("payee_lightning_address") or "not set"
    inherited = "inherited" if project.get("payee_lightning_inherited") else "custom"
    usdc = project.get("payee_evm_address") or "not set"
    usdc_how = "inherited" if project.get("payee_evm_inherited") else "custom"
    return f"Lightning {lightning} ({inherited}); USDC {usdc} ({usdc_how})"


def _project_next(prefix: str) -> str:
    return (
        f"Next: {prefix} project create <name> | status [name] | payee <name> --lightning … | "
        f"rotate-key <name> | delete <name>"
    )


def _paint_next(ui: Ui, line: str) -> list[str]:
    """Color the whole command after ``Next:``, and keep the plain text exact once ANSI is stripped."""
    command = line[len("Next: ") :] if line.startswith("Next: ") else line
    plain = f"Next: {command}"
    wrapped = ui.wrap(plain, ui.width, "       ")
    rows: list[str] = []
    for index, row in enumerate(wrapped):
        if index == 0 and row.startswith("Next: "):
            rows.append(ui.paint("bold", "Next:") + " " + ui.paint("cyan", row[len("Next: ") :]))
        else:
            rows.append(ui.paint("cyan", row))
    return rows


def _usage_line(project: dict[str, Any]) -> str:
    usage = project.get("usage") if isinstance(project.get("usage"), dict) else {}
    free = int(usage.get("free_unlocks") or 0)
    paid = int(usage.get("paid_unlocks") or 0)
    return f"{free} free, {paid} paid this month"


def run_project(
    options: ProjectOptions,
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
    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
    if human and account_store.is_project(root):
        try:
            header = account_store.project_header(root, account_store.read_account_key())
        except files.FileRefusal:
            header = None
        if header:
            console.say(header)
    api_url = resolve_core_url(options.api_url)
    problem = validate_api_url(api_url)
    if problem:
        return _emit(console, _fail("bad_api_url", problem, f"{prefix} project list --json", 2), human=human, stdout=stdout)
    action = options.action or "list"
    if action in {"list", "ls"}:
        try:
            key = require_account_key()
        except ContextError as exc:
            return _emit(console, _fail(exc.code, exc.message, exc.fix, exc.exit_code), human=human, stdout=stdout)
        try:
            status, data = request(api_url, "GET", "/v1/projects", key=key, transport=transport)
            mapped = _map_http(status, data, prefix)
            if mapped:
                return _emit(console, mapped, human=human, stdout=stdout)
            listed = raise_for_status(status, data, fallback="Could not list projects.")
        except ApiError as exc:
            return _emit(console, _fail(exc.code, exc.message, f"{prefix} project list", 1), human=human, stdout=stdout)
        projects = listed.get("projects") if isinstance(listed.get("projects"), list) else []
        mapping = account_store.read_projects()
        built = projects_view.build_rows(projects, mapping, current=root)
        lines = ["Projects"]
        rows = []
        by_name = {str(item.get("name") or ""): item for item in projects if isinstance(item, dict)}
        for index, row in enumerate(built, start=1):
            lines.extend(projects_view.format_rows(index, row))
            item = by_name.get(str(row.get("name") or ""), {})
            lines.append("     " + _payee_line(item if isinstance(item, dict) else {}))
            raw = by_name.get(str(row.get("name") or ""), {})
            rows.append({**raw, "path": row.get("path") or None})
        if not projects:
            lines = [f"! No projects yet. To set one up in a project folder: {prefix} init"]
        elif human:
            lines.append(_project_next(prefix))
        body = _body(ok=True, exit_code=0, status="ok", projects=rows, _lines=lines)
        if human and console.ui.rich:
            shown = lines[1:] or lines
            next_line = shown[-1] if shown and str(shown[-1]).startswith("Next: ") else None
            if next_line is not None:
                shown = shown[:-1]
            console._write(console.stdout, console.ui.card("Projects", shown, tone="cyan"))
            if next_line is not None:
                console._write(console.stdout, _paint_next(console.ui, str(next_line)))
            emit_menu(console)
            return 0
        return _emit(console, body, human=human, stdout=stdout)

    if action == "status":
        name = options.name
        project_key = account_store.read_project_key(root)
        account_key = optional_account_key()
        if name:
            cleaned, err = _require_name(name, prefix)
            if err:
                return _emit(console, err, human=human, stdout=stdout)
            key = account_key or project_key
            if not key:
                return _emit(
                    console,
                    _fail(
                        "account_key_needed",
                        "This command needs your Satsgate account key, which is not on this computer.",
                        "Run it on the computer that has your Satsgate account.",
                        3,
                    ),
                    human=human,
                    stdout=stdout,
                )
            path = f"/v1/projects/{cleaned}"
        else:
            if not account_store.is_project(root) and not project_key:
                err = ContextError(2, "not_a_project", f"! This folder is not a Satsgate project. To set one up here: {prefix} init", f"{prefix} init")
                return _emit(console, _fail(err.code, err.message, err.fix, err.exit_code), human=human, stdout=stdout)
            key = project_key or account_key
            if not key:
                return _emit(console, _fail("not_a_project", f"! This folder is not a Satsgate project. To set one up here: {prefix} init", f"{prefix} init", 2), human=human, stdout=stdout)
            path = "/v1/project" if project_key and not account_key else f"/v1/projects/{(account_store.read_project(root) or {}).get('name')}"
            if path.endswith("/None"):
                path = "/v1/project"
        try:
            status, data = request(api_url, "GET", path, key=key, transport=transport)
            mapped = _map_http(status, data, prefix)
            if mapped:
                return _emit(console, mapped, human=human, stdout=stdout)
            payload = raise_for_status(status, data, fallback="Could not read the project.")
        except ApiError as exc:
            return _emit(console, _fail(exc.code, exc.message, f"{prefix} project list", 1), human=human, stdout=stdout)
        project = payload.get("project") if isinstance(payload.get("project"), dict) else payload
        quota = payload.get("quota") if isinstance(payload.get("quota"), dict) else {}
        lines = [
            f"Project {project.get('name')}",
            _payee_line(project if isinstance(project, dict) else {}),
            _usage_line(project if isinstance(project, dict) else {}),
            f"Shared free unlocks left this month: {quota.get('free_remaining')}",
        ]
        body = _body(ok=True, exit_code=0, status="ok", project=project, quota=quota, _lines=lines)
        if human and console.ui.rich:
            console._write(console.stdout, console.ui.card("Project", lines, tone="cyan"))
            emit_menu(console)
            return 0
        return _emit(console, body, human=human, stdout=stdout)

    if action in {"create", "payee", "rotate-key", "delete"}:
        cleaned, err = _require_name(options.name, prefix)
        if err:
            return _emit(console, err, human=human, stdout=stdout)
    else:
        cleaned = None

    try:
        key = require_account_key()
    except ContextError as exc:
        return _emit(console, _fail(exc.code, exc.message, exc.fix, exc.exit_code), human=human, stdout=stdout)

    if action == "create":
        body_json: dict[str, Any] = {"name": cleaned}
        if options.lightning:
            body_json["payee_lightning_address"] = options.lightning
        try:
            status, data = request(api_url, "POST", "/v1/projects", key=key, transport=transport, json_body=body_json)
            mapped = _map_http(status, data, prefix)
            if mapped:
                if mapped["error"]["code"] == "project_not_found":
                    mapped["error"]["message"] = f"Project '{cleaned}' was not found in your account."
                return _emit(console, mapped, human=human, stdout=stdout)
            created = raise_for_status(status, data, fallback="Could not create the project.")
        except ApiError as exc:
            return _emit(console, _fail(exc.code, exc.message, f"{prefix} project list", 1), human=human, stdout=stdout)
        api_key = created.get("api_key")
        project = created.get("project") if isinstance(created.get("project"), dict) else {}
        write = options.write_env
        if human and not write:
            answer = console.ask("Write the project key to this folder? [y/N] ").strip().lower()
            write = answer in {"y", "yes"}
        if write and isinstance(api_key, str):
            account_store.write_project(
                root,
                {
                    "name": cleaned,
                    "id": project.get("id"),
                    "account_fingerprint": "",
                    "modes": ["proxy"],
                },
            )
            account_store.write_project_key(root, api_key)
            env = root / ".env"
            text = files.read_text(env) if env.exists() and not env.is_symlink() else ""
            merged, _conflicts = files.merge_env(text, {files.API_KEY: api_key}, replace={files.API_KEY})
            files.atomic_write(env, merged, mode=0o600)
            account_store.register_project(cleaned, root)
        body = _body(ok=True, exit_code=0, status="created", project=project, _lines=[f"Project '{cleaned}' created."])
        return _emit(console, body, human=human, stdout=stdout)

    if action == "payee":
        if options.usdc:
            try:
                status, data = request(api_url, "POST", f"/v1/projects/{cleaned}/payee/evm/connect", key=key, transport=transport)
                mapped = _map_http(status, data, prefix)
                if mapped:
                    mapped["error"]["message"] = f"Project '{cleaned}' was not found in your account." if mapped["error"]["code"] == "project_not_found" else mapped["error"]["message"]
                    return _emit(console, mapped, human=human, stdout=stdout)
                payload = raise_for_status(status, data, fallback="Could not open the connect page.")
            except ApiError as exc:
                return _emit(console, _fail(exc.code, exc.message, f"{prefix} project payee {cleaned} --usdc", 1), human=human, stdout=stdout)
            url = payload.get("connect_url")
            body = _body(ok=True, exit_code=0, status="ok", connect_url=url, _lines=[f"Open this link to connect a wallet: {url}"])
            return _emit(console, body, human=human, stdout=stdout)
        lightning = None if options.inherit else options.lightning
        try:
            status, data = request(
                api_url,
                "POST",
                f"/v1/projects/{cleaned}/payee",
                key=key,
                transport=transport,
                json_body={"payee_lightning_address": lightning},
            )
            mapped = _map_http(status, data, prefix)
            if mapped:
                if mapped["error"]["code"] == "project_not_found":
                    mapped["error"]["message"] = f"Project '{cleaned}' was not found in your account."
                return _emit(console, mapped, human=human, stdout=stdout)
            payload = raise_for_status(status, data, fallback="Could not set the payout address.")
        except ApiError as exc:
            return _emit(console, _fail(exc.code, exc.message, f"{prefix} project list", 1), human=human, stdout=stdout)
        body = _body(ok=True, exit_code=0, status="ok", project=payload.get("project"), _lines=[f"Payout address saved for '{cleaned}'."])
        return _emit(console, body, human=human, stdout=stdout)

    if action == "rotate-key":
        if not options.yes:
            if not human:
                return _emit(
                    console,
                    _fail("confirmation_required", f"Pass --yes to rotate the project key for '{cleaned}'.", f"{prefix} project rotate-key {cleaned} --yes --json", 3),
                    human=human,
                    stdout=stdout,
                )
            answer = console.ask(f"Rotate the project key for '{cleaned}'? The old key will stop working immediately. [y/N] ")
            if answer.strip().lower() not in {"y", "yes"}:
                return _emit(console, _body(ok=True, exit_code=0, status="stopped", _lines=["Stopped. Nothing was changed."]), human=human, stdout=stdout)
        try:
            status, data = request(api_url, "POST", f"/v1/projects/{cleaned}/rotate-key", key=key, transport=transport)
            mapped = _map_http(status, data, prefix)
            if mapped:
                if mapped["error"]["code"] == "project_not_found":
                    mapped["error"]["message"] = f"Project '{cleaned}' was not found in your account."
                return _emit(console, mapped, human=human, stdout=stdout)
            rotated = raise_for_status(status, data, fallback="Could not rotate the project key.")
        except ApiError as exc:
            return _emit(console, _fail(exc.code, exc.message, f"{prefix} project list", 1), human=human, stdout=stdout)
        new_key = rotated.get("api_key")
        info = account_store.read_project(root)
        if isinstance(new_key, str) and info and info.get("name") == cleaned:
            account_store.write_project_key(root, new_key)
            env = root / ".env"
            if env.exists() and not env.is_symlink():
                text = files.read_text(env)
                merged, _c = files.merge_env(text, {files.API_KEY: new_key}, replace={files.API_KEY})
                files.atomic_write(env, merged, mode=0o600)
        body = _body(
            ok=True,
            exit_code=0,
            status="rotated",
            _lines=[f"Project key rotated for '{cleaned}'. Restart any running proxy or server that uses the old key."],
        )
        return _emit(console, body, human=human, stdout=stdout)

    if action == "delete":
        if not options.yes:
            if not human:
                return _emit(
                    console,
                    _fail("confirmation_required", f"Pass --yes to delete project '{cleaned}'.", f"{prefix} project delete {cleaned} --yes --json", 3),
                    human=human,
                    stdout=stdout,
                )
            answer = console.ask(f"Delete project '{cleaned}'? Its project key will stop working immediately. [y/N] ")
            if answer.strip().lower() not in {"y", "yes"}:
                return _emit(console, _body(ok=True, exit_code=0, status="stopped", _lines=["Stopped. Nothing was changed."]), human=human, stdout=stdout)
        try:
            status, data = request(api_url, "DELETE", f"/v1/projects/{cleaned}", key=key, transport=transport)
            mapped = _map_http(status, data, prefix)
            if mapped:
                if mapped["error"]["code"] == "project_not_found":
                    mapped["error"]["message"] = f"Project '{cleaned}' was not found in your account."
                return _emit(console, mapped, human=human, stdout=stdout)
            raise_for_status(status, data, fallback="Could not delete the project.")
        except ApiError as exc:
            return _emit(console, _fail(exc.code, exc.message, f"{prefix} project list", 1), human=human, stdout=stdout)
        account_store.forget_project(cleaned)
        body = _body(ok=True, exit_code=0, status="deleted", _lines=[f"Project '{cleaned}' deleted."])
        return _emit(console, body, human=human, stdout=stdout)

    return _emit(console, _fail("usage", "Unknown project command.", f"{prefix} help", 2), human=human, stdout=stdout)
