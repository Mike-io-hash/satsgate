"""`satsgate machines`: list, approve, rename, and remove linked machines."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from satsgate import account_store, files, invocation, machine_store, machines
from satsgate.closing import DASHBOARD_NAV_TEXT, emit_menu
from satsgate.context import ContextError, require_account_key
from satsgate.coreapi import ApiError
from satsgate.envelope import finish
from satsgate.coreurl import resolve_core_url
from satsgate.init import _Console, _tty, validate_api_url
from satsgate.ui import Ui

ASK_YN = "Please answer y or n."
LINK_CODE_PROMPT = "Link code (for example K7P-4QD): "
APPROVE_PROMPT = "Link this machine to your account? [y/n] "
MACHINES_PROMPT = "Pick a machine (1-{n}), a) approve a code, d) Dashboard, Enter to exit: "
MACHINES_PROMPT_EMPTY = "Choose a) approve a code, d) Dashboard, Enter to exit: "
MACHINE_PROMPT = "Pick a project (1-{n}), m) rename machine, x) remove machine, d) Dashboard, Enter to exit: "
REMOVE_PROMPT = (
    "Remove {name}? It loses access to this account. Its projects keep charging with their last applied settings until you stop them there. [y/N] "
)


@dataclass
class MachinesOptions:
    action: str = "list"
    target: str | None = None
    name: str | None = None
    new_name: str | None = None
    yes: bool = False
    json_mode: bool = False
    api_url: str | None = None
    interactive: bool = False


def _body(**kwargs: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"schema_version": 1, "ok": False, "exit_code": 1}
    base.update(kwargs)
    return finish(base)


def _fail(code: str, message: str, fix: str, exit_code: int, **extra: Any) -> dict[str, Any]:
    body = _body(status=code, exit_code=exit_code, error={"code": code, "message": message, "fix": fix})
    body.update(extra)
    return body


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
    public = {key: value for key, value in body.items() if not str(key).startswith("_")}
    stdout.write(json.dumps(public) + "\n")
    return int(body["exit_code"])


def _api_url(options: MachinesOptions) -> str:
    return resolve_core_url(options.api_url)


def _session(api_url: str, transport: Any) -> tuple[str, dict[str, Any] | None]:
    machines.maybe_register_existing(api_url, transport=transport)
    key = require_account_key()
    return key, machine_store.read_machine()


def _list_payload(api_url: str, key: str, transport: Any) -> tuple[int, dict[str, Any]]:
    return machines.keyed(api_url, "GET", "/v1/machines", key=key, transport=transport)


def _this_id() -> int | None:
    found = machine_store.read_machine()
    if found and found.get("id") is not None:
        return int(found["id"])
    return None


def _find_machine(items: list[Any], target: str) -> dict[str, Any] | None:
    wanted = target.strip()
    if wanted.isdigit():
        number = int(wanted)
        for item in items:
            if isinstance(item, dict) and int(item.get("id") or 0) == number:
                return item
    lowered = wanted.lower()
    matches = [item for item in items if isinstance(item, dict) and str(item.get("name") or "").lower() == lowered]
    if len(matches) == 1:
        return matches[0]
    return None


def _ask_yn(console: _Console, prompt: str) -> str:
    while True:
        raw = console.ask(prompt)
        if raw == "":
            raise EOFError
        answer = raw.strip().lower()
        if answer in {"y", "n"}:
            return answer
        console.say(ASK_YN)


def _render_machines(ui: Ui, payload: dict[str, Any], *, this_id: int | None) -> list[str]:
    items = payload.get("machines") if isinstance(payload.get("machines"), list) else []
    pending = payload.get("pending_links") if isinstance(payload.get("pending_links"), list) else []
    rows: list[str] = []

    def add(block: list[str]) -> None:
        if not block:
            return
        if rows and rows[-1] != "":
            rows.append("")
        rows.extend(block)

    add(ui.banner("LINKED MACHINES", tone="orange"))
    lines = [machines.machine_line(item, this_id=this_id, numbered=index) for index, item in enumerate(items, start=1) if isinstance(item, dict)]
    add(ui.card("Linked machines", lines or ["  No machines yet."], tone="orange"))
    add(
        ui.card(
            "! Linking another machine?",
            [
                "If another machine is showing a link code and waiting for approval,",
                "press a) approve a code below and enter the code shown on that machine.",
            ],
            tone="yellow",
        )
    )
    if pending:
        pending_lines = [machines.pending_line(item) for item in pending if isinstance(item, dict)]
        add(ui.card("Waiting for approval", pending_lines, tone="yellow"))
    add(ui.mini_card(DASHBOARD_NAV_TEXT, tone="orange"))
    return rows


def _plain_machines(payload: dict[str, Any], *, this_id: int | None) -> list[str]:
    items = payload.get("machines") if isinstance(payload.get("machines"), list) else []
    pending = payload.get("pending_links") if isinstance(payload.get("pending_links"), list) else []
    lines = ["MACHINES", "", "Linked machines"]
    if not items:
        lines.append("  No machines yet.")
    for index, item in enumerate(items, start=1):
        if isinstance(item, dict):
            lines.append(machines.machine_line(item, this_id=this_id, numbered=index))
    if pending:
        lines.extend(["", "Waiting for approval"])
        for item in pending:
            if isinstance(item, dict):
                lines.append(machines.pending_line(item))
    lines.extend(["", DASHBOARD_NAV_TEXT])
    return lines


def _json_list(payload: dict[str, Any], *, this_id: int | None) -> dict[str, Any]:
    items = []
    for item in payload.get("machines") or []:
        if not isinstance(item, dict):
            continue
        machine_id = int(item.get("id") or 0)
        items.append(
            {
                "id": machine_id,
                "public_id": item.get("public_id"),
                "name": item.get("name"),
                "this_machine": this_id is not None and machine_id == this_id,
                "last_seen_at": item.get("last_seen_at"),
                "installations_count": int(item.get("installations_count") or 0),
            }
        )
    pending = []
    for item in payload.get("pending_links") or []:
        if isinstance(item, dict):
            pending.append(
                {
                    "code": item.get("code"),
                    "suggested_name": item.get("suggested_name"),
                    "requested_at": item.get("requested_at") or item.get("reviewed_at"),
                    "expires_at": item.get("expires_at"),
                }
            )
    return _body(
        ok=True,
        exit_code=0,
        status="ok",
        this_machine_id=this_id,
        machines=items,
        pending_links=pending,
    )


def _approve_code(
    console: _Console,
    *,
    api_url: str,
    key: str,
    code: str,
    name: str | None,
    transport: Any,
    human: bool,
    confirm: bool,
) -> dict[str, Any]:
    status, preview = machines.keyed(
        api_url, "POST", "/v1/machine-links/preview", key=key, transport=transport, json_body={"code": code}
    )
    if status == 410 or machines.error_code(preview) == "link_code_expired":
        return _fail("link_code_expired", machines.LINK_EXPIRED, f"{invocation.cli()} machines", 3)
    if status == 404 or machines.error_code(preview) == "link_code_not_found":
        return _fail("link_code_not_found", machines.LINK_MISSING, f"{invocation.cli()} machines", 3)
    if status == 429:
        retry = preview.get("retry_after_seconds") or preview.get("retry_after") or 60
        return _fail(
            "link_attempts_limited",
            f"Too many attempts. Wait {retry} seconds and try again.",
            f"{invocation.cli()} machines",
            4,
        )
    if status >= 400:
        return _fail(machines.error_code(preview), machines.error_detail(preview, "Could not read that code."), f"{invocation.cli()} machines", 3)
    suggested = str(preview.get("suggested_name") or "machine")
    chosen = (name or "").strip() or suggested
    if human and confirm:
        typed = console.ask(f"Machine name [{suggested}]: ").strip()
        if typed:
            chosen = typed
        try:
            answer = _ask_yn(console, APPROVE_PROMPT)
        except EOFError:
            return _body(ok=True, exit_code=0, status="stopped", _lines=["Stopped. Nothing was changed."])
        except KeyboardInterrupt:
            raise
        if answer == "n":
            denied = machines.keyed(
                api_url, "POST", "/v1/machine-links/deny", key=key, transport=transport, json_body={"code": code}
            )
            if denied[0] >= 400:
                return _fail(machines.error_code(denied[1]), machines.error_detail(denied[1], "Could not deny that code."), f"{invocation.cli()} machines", 3)
            return _body(ok=True, exit_code=0, status="denied", _lines=["Denied. That machine was not linked."])
    status, approved = machines.keyed(
        api_url,
        "POST",
        "/v1/machine-links/approve",
        key=key,
        transport=transport,
        json_body={"code": code, "name": chosen},
    )
    if status >= 400:
        if status == 410:
            return _fail("link_code_expired", machines.LINK_EXPIRED, f"{invocation.cli()} machines", 3)
        return _fail(machines.error_code(approved), machines.error_detail(approved, "Could not approve that code."), f"{invocation.cli()} machines", 3)
    machine = approved.get("machine") if isinstance(approved.get("machine"), dict) else {}
    linked = str(machine.get("name") or chosen)
    return _body(
        ok=True,
        exit_code=0,
        status="approved",
        machine=machine,
        _lines=[f"✓ Approved. {linked} is now linked to your Satsgate account."],
    )


def run_machines(
    options: MachinesOptions,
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
    api_url = _api_url(options)
    problem = validate_api_url(api_url)
    if problem:
        return _emit(console, _fail("bad_api_url", problem, f"{prefix} machines --json", 2), human=human, stdout=stdout)
    try:
        key, _machine = _session(api_url, transport)
    except ContextError as exc:
        return _emit(console, _fail(exc.code, exc.message, exc.fix, exc.exit_code), human=human, stdout=stdout)
    except files.FileRefusal as exc:
        return _emit(console, _fail(exc.code, str(exc), f"{prefix} init", 3), human=human, stdout=stdout)

    action = (options.action or "list").strip().lower()
    if action in {"", "list"}:
        if human and options.interactive:
            from satsgate.navigation import run_session

            return run_session(
                "machines", stdin=stdin, stdout=stdout, stderr=stderr, transport=transport, options=options
            )
        try:
            status, payload = _list_payload(api_url, key, transport)
        except ApiError as exc:
            return _emit(console, _fail(exc.code, exc.message, f"{prefix} machines --json", 1), human=human, stdout=stdout)
        if status >= 400:
            return _emit(
                console,
                _fail(machines.error_code(payload), machines.error_detail(payload, "Could not list machines."), f"{prefix} machines --json", 1 if status >= 500 else 3),
                human=human,
                stdout=stdout,
            )
        body = _json_list(payload, this_id=_this_id())
        if human:
            lines = _plain_machines(payload, this_id=_this_id())
            if console.ui.rich:
                console._write(console.stdout, _render_machines(console.ui, payload, this_id=_this_id()))
                emit_menu(console)
                return 0
            body["_lines"] = lines
        return _emit(console, body, human=human, stdout=stdout)

    if action == "show":
        if not options.target:
            return _emit(console, _fail("invalid_arguments", "Pass a machine id or name.", f"{prefix} machines show <id|name> --json", 2), human=human, stdout=stdout)
        try:
            status, payload = _list_payload(api_url, key, transport)
        except ApiError as exc:
            return _emit(console, _fail(exc.code, exc.message, f"{prefix} machines --json", 1), human=human, stdout=stdout)
        found = _find_machine(payload.get("machines") or [], options.target)
        if found is None:
            return _emit(console, _fail("machine_not_found", "No machine with that id or name.", f"{prefix} machines list", 3), human=human, stdout=stdout)
        detail_status, detail = machines.keyed(api_url, "GET", f"/v1/machines/{int(found['id'])}", key=key, transport=transport)
        if detail_status >= 400:
            return _emit(console, _fail(machines.error_code(detail), machines.error_detail(detail, "Could not read that machine."), f"{prefix} machines list", 3), human=human, stdout=stdout)
        body = _body(ok=True, exit_code=0, status="ok", machine=detail, this_machine=_this_id() == int(found["id"]))
        if human:
            body["_lines"] = _machine_plain(detail, this_id=_this_id())
        return _emit(console, body, human=human, stdout=stdout)

    if action == "approve":
        code = (options.target or "").strip()
        if not code:
            if not human:
                return _emit(console, _fail("invalid_arguments", "Pass the link code.", f"{prefix} machines approve <code> --json", 2), human=human, stdout=stdout)
            code = console.ask(LINK_CODE_PROMPT).strip()
        if not options.yes and not human:
            return _emit(console, _fail("confirmation_required", "Pass --yes to approve that machine.", f"{prefix} machines approve {code} --yes --json", 3), human=human, stdout=stdout)
        body = _approve_code(
            console,
            api_url=api_url,
            key=key,
            code=code,
            name=options.name,
            transport=transport,
            human=human,
            confirm=human and not options.yes,
        )
        return _emit(console, body, human=human, stdout=stdout)

    if action == "deny":
        code = (options.target or "").strip()
        if not code:
            return _emit(console, _fail("invalid_arguments", "Pass the link code.", f"{prefix} machines deny <code> --json", 2), human=human, stdout=stdout)
        if not options.yes and not human:
            return _emit(console, _fail("confirmation_required", "Pass --yes to deny that code.", f"{prefix} machines deny {code} --yes --json", 3), human=human, stdout=stdout)
        preview_status, preview = machines.keyed(
            api_url, "POST", "/v1/machine-links/preview", key=key, transport=transport, json_body={"code": code}
        )
        if preview_status == 410:
            return _emit(console, _fail("link_code_expired", machines.LINK_EXPIRED, f"{prefix} machines", 3), human=human, stdout=stdout)
        if preview_status == 404:
            return _emit(console, _fail("link_code_not_found", machines.LINK_MISSING, f"{prefix} machines", 3), human=human, stdout=stdout)
        status, data = machines.keyed(api_url, "POST", "/v1/machine-links/deny", key=key, transport=transport, json_body={"code": code})
        if status >= 400:
            return _emit(console, _fail(machines.error_code(data), machines.error_detail(data, "Could not deny that code."), f"{prefix} machines", 3), human=human, stdout=stdout)
        return _emit(console, _body(ok=True, exit_code=0, status="denied", _lines=["Denied. That machine was not linked."]), human=human, stdout=stdout)

    if action == "rename":
        if not options.target or not options.new_name:
            return _emit(console, _fail("invalid_arguments", "Pass the machine and the new name.", f"{prefix} machines rename <id|name> <new-name> --json", 2), human=human, stdout=stdout)
        status, payload = _list_payload(api_url, key, transport)
        found = _find_machine(payload.get("machines") or [], options.target)
        if found is None:
            return _emit(console, _fail("machine_not_found", "No machine with that id or name.", f"{prefix} machines list", 3), human=human, stdout=stdout)
        renamed_status, renamed = machines.keyed(
            api_url, "PATCH", f"/v1/machines/{int(found['id'])}", key=key, transport=transport, json_body={"name": options.new_name}
        )
        if renamed_status >= 400:
            return _emit(console, _fail(machines.error_code(renamed), machines.error_detail(renamed, "Could not rename that machine."), f"{prefix} machines", 3), human=human, stdout=stdout)
        if _this_id() == int(found["id"]):
            machine_store.update_machine_name(str(renamed.get("name") or options.new_name))
        return _emit(
            console,
            _body(ok=True, exit_code=0, status="renamed", machine=renamed, _lines=[f"Renamed to {renamed.get('name') or options.new_name}."]),
            human=human,
            stdout=stdout,
        )

    if action == "remove":
        if not options.target:
            return _emit(console, _fail("invalid_arguments", "Pass a machine id or name.", f"{prefix} machines remove <id|name> --json", 2), human=human, stdout=stdout)
        status, payload = _list_payload(api_url, key, transport)
        found = _find_machine(payload.get("machines") or [], options.target)
        if found is None:
            return _emit(console, _fail("machine_not_found", "No machine with that id or name.", f"{prefix} machines list", 3), human=human, stdout=stdout)
        label = str(found.get("name") or options.target)
        if not options.yes:
            if not human:
                return _emit(console, _fail("confirmation_required", "Pass --yes to remove that machine.", f"{prefix} machines remove {options.target} --yes --json", 3), human=human, stdout=stdout)
            answer = console.ask(REMOVE_PROMPT.format(name=label)).strip().lower()
            if answer not in {"y", "yes"}:
                return _emit(console, _body(ok=True, exit_code=0, status="stopped", _lines=["Stopped. Nothing was changed."]), human=human, stdout=stdout)
        removed_status, removed = machines.keyed(api_url, "DELETE", f"/v1/machines/{int(found['id'])}", key=key, transport=transport)
        if removed_status >= 400:
            return _emit(console, _fail(machines.error_code(removed), machines.error_detail(removed, "Could not remove that machine."), f"{prefix} machines", 3), human=human, stdout=stdout)
        return _emit(
            console,
            _body(ok=True, exit_code=0, status="removed", machine=label, _lines=[f"Removed {label}."]),
            human=human,
            stdout=stdout,
        )

    return _emit(console, _fail("invalid_arguments", "Unknown machines action.", f"{prefix} help --json", 2), human=human, stdout=stdout)


def _usage_by_project(api_url: str, key: str, transport: Any) -> dict[str, dict[str, Any]]:
    try:
        status, payload = machines.keyed(api_url, "GET", "/v1/projects", key=key, transport=transport)
    except ApiError:
        return {}
    if status >= 400:
        return {}
    found: dict[str, dict[str, Any]] = {}
    for item in payload.get("projects") or []:
        if isinstance(item, dict) and item.get("name") and isinstance(item.get("usage"), dict):
            found[str(item["name"])] = item["usage"]
    return found


def _usage_text(usage: dict[str, Any] | None) -> str:
    if not isinstance(usage, dict):
        return ""
    free = int(usage.get("free_unlocks") or 0)
    paid = int(usage.get("paid_unlocks") or 0)
    return f"{free} free, {paid} paid this month"


def _machine_plain(
    detail: dict[str, Any],
    *,
    this_id: int | None,
    usage_by_project: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    name = str(detail.get("name") or "machine")
    installs = detail.get("installations") if isinstance(detail.get("installations"), list) else []
    count = len(installs)
    usage_by_project = usage_by_project or {}
    if this_id is not None and int(detail.get("id") or 0) == this_id:
        subtitle = f"this machine · {machines.project_count_label(count)}"
    elif detail.get("last_seen_at"):
        subtitle = f"last seen {machines.relative_when(detail.get('last_seen_at'))} · {machines.project_count_label(count)}"
    else:
        subtitle = f"not seen yet · {machines.project_count_label(count)}"
    lines = [f"MACHINE · {name}", subtitle, "", f"Projects on {name}"]
    if not installs:
        lines.append("  No projects on this machine.")
    for index, item in enumerate(installs, start=1):
        if not isinstance(item, dict):
            continue
        mode = str(item.get("mode") or "proxy")
        kind = str(item.get("kind") or "api")
        row = f"  {index}) {item.get('project')} · {account_store.mode_label(mode, kind)} · configured"
        usage = _usage_text(usage_by_project.get(str(item.get("project") or "")))
        if usage:
            row = f"{row} · {usage}"
        lines.append(row)
    lines.extend(["", DASHBOARD_NAV_TEXT])
    return lines


def machines_screen(
    *,
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    transport: Any = None,
    api_url: str | None = None,
) -> Any:
    from satsgate.navigation import Exit, Goto

    human = True
    console = _Console(stdin, stdout, stderr, human=human, ui=Ui.for_streams(stdout, stderr, human=human))
    api_url = resolve_core_url(api_url)
    try:
        key, _machine = _session(api_url, transport)
        status, payload = _list_payload(api_url, key, transport)
    except (ContextError, ApiError, files.FileRefusal) as exc:
        message = getattr(exc, "message", str(exc))
        console.show_error(str(message), getattr(exc, "fix", None))
        return Exit(3)
    if status >= 400:
        console.show_error(machines.error_detail(payload, "Could not list machines."))
        return Exit(3)
    items = [item for item in (payload.get("machines") or []) if isinstance(item, dict)]
    this_id = _this_id()
    if console.ui.rich:
        console._write(console.stdout, _render_machines(console.ui, payload, this_id=this_id))
    else:
        for line in _plain_machines(payload, this_id=this_id):
            console.say(line)
    prompt = MACHINES_PROMPT.format(n=len(items)) if items else MACHINES_PROMPT_EMPTY
    while True:
        try:
            answer = console.ask(prompt).strip().lower()
        except KeyboardInterrupt:
            return Exit(0)
        if answer in {"", "q", "quit"}:
            return Exit(0)
        if answer in {"d", "dashboard"}:
            return Goto("dashboard")
        if answer in {"a", "approve"}:
            code = console.ask(LINK_CODE_PROMPT).strip()
            try:
                body = _approve_code(
                    console,
                    api_url=api_url,
                    key=key,
                    code=code,
                    name=None,
                    transport=transport,
                    human=True,
                    confirm=True,
                )
            except KeyboardInterrupt:
                stdout.write("\n")
                return Exit(0)
            if body.get("status") == "stopped":
                for line in body.get("_lines") or []:
                    console.say(str(line))
            elif body.get("exit_code") == 0:
                for line in body.get("_lines") or []:
                    console.say(str(line))
            else:
                error = body.get("error") or {}
                console.show_error(str(error.get("message") or ""))
            return _approve_nav(console, stdin=stdin, stdout=stdout, stderr=stderr)
        if items and answer.isdigit():
            index = int(answer)
            if 1 <= index <= len(items):
                return Goto("machine", Path(str(items[index - 1]["id"])))
        note = "! That is not an option. Pick a machine number, a, or d."
        console.say(note)


def _approve_nav(console: _Console, *, stdin: TextIO, stdout: TextIO, stderr: TextIO) -> Any:
    from satsgate.navigation import Exit, Goto
    from satsgate.stdin_pending import read_line

    ui = console.ui
    raw = console._raw(stdout)
    cards = [
        ("m) Return to Linked machines", "orange"),
        (DASHBOARD_NAV_TEXT, "orange"),
    ]
    raw.write("\n")
    for text, tone in cards:
        if ui.color:
            raw.write("\n".join(ui.mini_card(text, tone=tone)) + "\n")
        else:
            stdout.write(text + "\n")
    prompt = "Choose m (Linked machines), d (Dashboard), or Enter to exit: "
    invalid = "! Type m, d, or press Enter to exit."
    while True:
        stderr.write(ui.prompt(prompt))
        stderr.flush()
        try:
            answer = read_line(stdin)
        except KeyboardInterrupt:
            stdout.write("\n")
            return Exit(0)
        picked = (answer or "").strip().lower()
        if picked in {"", "q", "quit"}:
            return Exit(0)
        if picked in {"m", "machines"}:
            return Goto("machines")
        if picked in {"d", "dashboard"}:
            return Goto("dashboard")
        if ui.rich:
            raw.write("\n".join(ui.line(invalid)) + "\n")
        else:
            stdout.write(invalid + "\n")


def machine_screen(
    machine_id: int,
    *,
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    transport: Any = None,
    api_url: str | None = None,
) -> Any:
    from satsgate.navigation import Exit, Goto

    console = _Console(stdin, stdout, stderr, human=True, ui=Ui.for_streams(stdout, stderr, human=True))
    api_url = resolve_core_url(api_url)
    try:
        key, _machine = _session(api_url, transport)
        status, detail = machines.keyed(api_url, "GET", f"/v1/machines/{int(machine_id)}", key=key, transport=transport)
    except (ContextError, ApiError, files.FileRefusal) as exc:
        console.show_error(str(getattr(exc, "message", exc)))
        return Exit(3)
    if status >= 400:
        console.show_error(machines.error_detail(detail, "Could not read that machine."))
        return Exit(3)
    this_id = _this_id()
    usage_by_project = _usage_by_project(api_url, key, transport)
    lines = _machine_plain(detail, this_id=this_id, usage_by_project=usage_by_project)
    name = str(detail.get("name") or "machine")
    installs = [item for item in (detail.get("installations") or []) if isinstance(item, dict)]
    if console.ui.rich:
        subtitle = lines[1]
        rows: list[str] = []
        rows.extend(console.ui.banner(f"MACHINE · {name}", subtitle, tone="orange"))
        rows.append("")
        project_lines = lines[4:-2] if len(lines) > 6 else ["  No projects on this machine."]
        rows.extend(console.ui.card(f"Projects on {name}", project_lines, tone="orange"))
        rows.append("")
        rows.extend(console.ui.mini_card(DASHBOARD_NAV_TEXT, tone="orange"))
        console._write(console.stdout, rows)
    else:
        for line in lines:
            console.say(line)
    prompt = MACHINE_PROMPT.format(n=len(installs) or 0)
    while True:
        try:
            answer = console.ask(prompt).strip().lower()
        except KeyboardInterrupt:
            return Exit(0)
        if answer in {"", "q", "quit"}:
            return Exit(0)
        if answer in {"d", "dashboard"}:
            return Goto("dashboard")
        if answer in {"m", "rename"}:
            new_name = console.ask("Machine name: ").strip()
            if new_name:
                renamed_status, renamed = machines.keyed(
                    api_url, "PATCH", f"/v1/machines/{int(machine_id)}", key=key, transport=transport, json_body={"name": new_name}
                )
                if renamed_status >= 400:
                    console.show_error(machines.error_detail(renamed, "Could not rename that machine."))
                else:
                    if this_id == int(machine_id):
                        machine_store.update_machine_name(str(renamed.get("name") or new_name))
                    console.say(f"Renamed to {renamed.get('name') or new_name}.")
            return Goto("machine", Path(str(machine_id)))
        if answer in {"x", "remove"}:
            confirmed = console.ask(REMOVE_PROMPT.format(name=name)).strip().lower()
            if confirmed in {"y", "yes"}:
                removed_status, removed = machines.keyed(
                    api_url, "DELETE", f"/v1/machines/{int(machine_id)}", key=key, transport=transport
                )
                if removed_status >= 400:
                    console.show_error(machines.error_detail(removed, "Could not remove that machine."))
                    return Goto("machine", Path(str(machine_id)))
                console.say(f"Removed {name}.")
                return Goto("machines")
            console.say("Stopped. Nothing was changed.")
            return Goto("machine", Path(str(machine_id)))
        if installs and answer.isdigit():
            index = int(answer)
            if 1 <= index <= len(installs):
                chosen = installs[index - 1]
                return Goto("remote_project", Path(str(chosen.get("id"))))
        console.say("! That is not an option.")
