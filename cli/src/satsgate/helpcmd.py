"""`satsgate help` and the interactive menu. One registry, no account, no files, no network."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from satsgate import __version__, invocation
from satsgate.envelope import finish
from satsgate.ui import Ui

DOCS = "https://github.com/Mike-io-hash/satsgate"
TERMS = "https://satsgate.org/terms"
AGENTS = "https://satsgate.org/AGENTS.md"
def footer_text() -> str:
    module = invocation.cli("module")
    return (
        "Commands are shown the way you started this CLI. Started with uvx, they print as uvx satsgate ...; "
        f"with pip, as {module} ...; with satsgate on PATH, as satsgate ..."
    )


FOOTER = (
    "Commands are shown the way you started this CLI. Started with uvx, they print as uvx satsgate ...; "
    "with pip, as python -m satsgate ...; with satsgate on PATH, as satsgate ..."
)


@dataclass(frozen=True)
class Entry:
    name: str
    category: str
    summary: str
    supports_json: bool = True


# The menu, `satsgate help`, and `satsgate help --json` all read this list.
ENTRIES: tuple[Entry, ...] = (
    Entry("status", "manage", "Check balance, free monthly quota, Lightning Address, terms, and proxy/routes."),
    Entry("topup", "manage", "Add prepaid balance to this account, by Lightning or USDC on Base."),
    Entry("price", "manage", "See your routes and change their prices"),
    Entry("referral", "manage", "View your referral link and referred accounts, or apply a referral code."),
    Entry("email", "manage", "Get alerts by email (recommended)"),
    Entry("site", "manage", "List or delete your hosted gate sites"),
    Entry("project", "manage", "List, create, configure, rotate keys, or delete projects"),
    Entry(
        "account",
        "manage",
        "Show the account and rotate the account key when account.env is on this machine, or this machine's key on a linked machine without account.env.",
    ),
    Entry("usdc", "manage", "Connect a wallet to accept USDC on Base, for your whole account."),
    Entry("machines", "manage", "List linked machines, or approve a link code."),
    Entry("init", "setup", "Set up a new paywall, or change this one"),
    Entry("redetect", "setup", "Detect routes or tools again from the saved service address."),
    Entry("service-url", "setup", "Change the address where this project's service runs. Accepts --project and --machine."),
    Entry("rename", "setup", "Rename this project. Accepts --project and --machine."),
    Entry("init --usdc", "setup", "Turn on USDC on Base for this project (connects a wallet first if needed)."),
    Entry("init --target fly", "setup", "Generate deploy files for Fly.io (or --target cloudflare for Workers)."),
    Entry("try", "setup", "Pay a demo paywall once, to your own Lightning Address. No API needed."),
    Entry("update", "info", "Update Satsgate and the files init wrote to the newest version."),
    Entry("help", "info", "List the satsgate commands and where to read more."),
    Entry("<command> --help", "more", "Show all flags and options for a specific command.", supports_json=False),
    Entry("--version", "more", "Print installed satsgate, satsgate-sdk, and satsgate-proxy versions.", supports_json=False),
)

# The interactive list inside a project folder. `satsgate help` and `satsgate help --json` keep ENTRIES.
PROJECT_MENU_ROWS: tuple[tuple[str, str], ...] = (
    ("status", "Check balance, free monthly quota, Lightning Address, terms, and proxy/routes for this project."),
    ("price", "See your routes and change their prices"),
    ("init", "Edit this project's paywall (Lightning, routes, USDC, mode)"),
    ("init --target fly", "Generate deploy files for Fly.io (or --target cloudflare for Workers)."),
    ("site", "List or delete your hosted gate sites"),
    ("redetect", "Detect routes again"),
    ("update", "Update Satsgate and the files init wrote in this project."),
    ("try", "Pay a demo paywall once, to your own Lightning Address. No API needed."),
    ("--version", "Print installed satsgate, satsgate-sdk, and satsgate-proxy versions."),
    ("service-url", "Change service address"),
    ("rename", "Rename this project"),
)

_SECTION = (
    ("manage", "Manage your paywall"),
    ("setup", "Set up or extend"),
    ("info", "More"),
)


def _rows(category: str) -> tuple[tuple[str, str], ...]:
    if category == "info":
        rows = [entry for entry in ENTRIES if entry.category in {"info", "more"} and entry.name != "help"]
    else:
        rows = [entry for entry in ENTRIES if entry.category == category]
    return tuple((entry.name, entry.summary) for entry in rows)


def _command(prefix: str, name: str) -> str:
    return f"{prefix} {name}"


def payload() -> dict[str, Any]:
    """One JSON object. Key order is part of the contract."""
    prefix = invocation.cli()
    commands = [
        {
            "name": entry.name,
            "category": entry.category if entry.category != "more" else "info",
            "command": _command(prefix, entry.name),
            "summary": entry.summary,
            "supports_json": entry.supports_json,
        }
        for entry in ENTRIES
        if entry.supports_json
    ]
    body = {
        "schema_version": 1,
        "ok": True,
        "exit_code": 0,
        "version": __version__,
        "invocation": prefix,
        "commands": commands,
        "links": {"docs": DOCS, "terms": TERMS, "agents_md": AGENTS},
    }
    return finish(body, status="ok")


def menu_rows() -> tuple[tuple[str, str], ...]:
    """The numbered menu, in the same order and with the same words as `satsgate help`."""
    rows: list[tuple[str, str]] = []
    for category, _title in _SECTION:
        rows.extend(_rows(category))
    return tuple(rows)


def plain_text() -> str:
    """The human list, already spelled with this run's prefix."""
    prefix = invocation.cli()

    def block(title: str, rows: tuple[tuple[str, str], ...]) -> str:
        lines = [title]
        for name, summary in rows:
            lines.append(f"  {_command(prefix, name)}")
            lines.append(f"      {summary}")
        return "\n".join(lines)

    intro = f"Satsgate CLI {__version__}: manage and configure your Lightning + USDC paywall."
    links = f"  Docs: {DOCS}\n  Terms: {TERMS}\n  Agent guide: {AGENTS}"
    parts = [intro]
    for category, title in _SECTION:
        parts.append(block(title, _rows(category)))
    parts.append(links)
    parts.append(footer_text())
    return "\n\n".join(parts) + "\n" + f"For JSON: {prefix} help --json\n"


def rich_rows(ui: Ui) -> list[str]:
    prefix = invocation.cli()
    intro = f"Satsgate CLI {__version__}: manage and configure your Lightning + USDC paywall."

    def entries(rows: tuple[tuple[str, str], ...]) -> list[str]:
        words = max(ui.width - 8, 20)
        lines: list[str] = []
        for name, summary in rows:
            lines.append(_command(prefix, name))
            wrapped = ui.wrap(summary, words, "")
            lines.extend(f"    {piece}" for piece in wrapped)
        return lines

    blocks = [ui.card("Satsgate", [intro], tone="cyan")]
    for category, title in _SECTION:
        lines = entries(_rows(category))
        if category == "info":
            lines.append("")
            lines.extend((f"Docs: {DOCS}", f"Terms: {TERMS}", f"Agent guide: {AGENTS}"))
        blocks.append(ui.card(title, lines, tone="cyan"))
    rows: list[str] = []
    for index, block in enumerate(blocks):
        if index and rows and rows[-1] != "":
            rows.append("")
        rows.extend(block)
    if rows and rows[-1] != "":
        rows.append("")
    for line in ui.wrap(footer_text(), ui.width, ""):
        rows.append(ui.paint("dim", line))
    return rows


def rich_menu(ui: Ui) -> list[str]:
    """The numbered menu with the same cards as `satsgate help`. Plain output does not use this."""
    prefix = invocation.cli()
    blocks = [ui.card("Satsgate", [f"Satsgate CLI {__version__}"], tone="cyan")]
    number = 1
    words = max(ui.width - 8, 20)
    for category, title in _SECTION:
        lines: list[str] = []
        for name, summary in _rows(category):
            lines.append(f"{number}) {_command(prefix, name)}")
            wrapped = ui.wrap(summary, words, "")
            lines.extend(f"    {piece}" for piece in wrapped)
            number += 1
        blocks.append(ui.card(title, lines, tone="cyan"))
    rows: list[str] = []
    for index, block in enumerate(blocks):
        if index and rows and rows[-1] != "":
            rows.append("")
        rows.extend(block)
    return rows


def _raw_stream(stream: TextIO) -> TextIO:
    if isinstance(stream, invocation._Localized):
        return stream._stream  # type: ignore[attr-defined]
    return stream


def _tty(stream: TextIO) -> bool:
    isatty = getattr(stream, "isatty", None)
    if not callable(isatty):
        return False
    try:
        return bool(isatty())
    except Exception:
        return False


def run_help(
    *,
    json_mode: bool = False,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    stdout, stderr = invocation.wrap(stdout), invocation.wrap(stderr)
    if json_mode:
        stdout.write(json.dumps(payload()) + "\n")
        return 0
    ui = Ui.for_streams(stdout, stderr, human=True)
    if ui.rich:
        raw = stdout._stream if isinstance(stdout, invocation._Localized) else stdout  # type: ignore[attr-defined]
        raw.write("\n".join(rich_rows(ui)) + "\n")
        return 0
    stdout.write(plain_text())
    return 0


def _dispatch(name: str, *, stdin: TextIO, stdout: TextIO, stderr: TextIO) -> int:
    if name == "status":
        from satsgate.status import StatusOptions, run_status

        return run_status(StatusOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "topup":
        from satsgate.topup import TopupOptions, run_topup

        return run_topup(TopupOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "price":
        from satsgate.price import PriceOptions, run_price

        return run_price(PriceOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "referral":
        from satsgate.referral import ReferralOptions, run_referral

        return run_referral(ReferralOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "email":
        from satsgate.emailcmd import EmailOptions, run_email

        return run_email(EmailOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "site":
        from satsgate.sitecmd import SiteOptions, run_site

        return run_site(SiteOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "project":
        from satsgate.projectcmd import ProjectOptions, run_project

        return run_project(ProjectOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "account":
        from satsgate.accountcmd import AccountOptions, run_account

        return run_account(AccountOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "redetect":
        from satsgate.redetect import RedetectOptions, run_redetect

        return run_redetect(RedetectOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "service-url":
        from satsgate.servicecmd import ServiceUrlOptions, run_service_url

        return run_service_url(ServiceUrlOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "rename":
        from satsgate.renamecmd import RenameOptions, run_rename

        return run_rename(RenameOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "init":
        from satsgate.init import InitOptions, run_init

        return run_init(InitOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "init --target fly":
        from satsgate.init import InitOptions, run_init

        return run_init(InitOptions(target="fly"), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "try":
        from satsgate.trial import TryOptions, run_try

        return run_try(TryOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "update":
        from types import SimpleNamespace

        from satsgate.update import run as run_update

        args = SimpleNamespace(check=False, dry_run=False, yes=False, json=False, no_files=False, finish=False, stamp=None)
        return run_update(args, stdin=stdin, stdout=stdout, stderr=stderr)
    if name == "<command> --help":
        stdout.write(f"Add --help after a command. Example: {invocation.cli()} init --help\n")
        return 0
    if name == "--version":
        from satsgate.__main__ import version_line

        stdout.write(version_line())
        return 0
    return 2


def _welcome_lines() -> list[str]:
    prefix = invocation.cli()
    return [
        "No Satsgate account is set up yet.",
        "",
        "To put a paywall on your API or MCP server, on the machine where your project lives, open your project folder and run init:",
        "  cd your-project-folder",
        f"  {prefix} init",
        "",
        "Or try a demo paywall first (no API needed):",
        f"  {prefix} try",
    ]


def _show_welcome(ui: Ui, stdout: TextIO) -> None:
    lines = _welcome_lines()
    if ui.rich:
        _raw_stream(stdout).write("\n".join(ui.card("Welcome to Satsgate", lines, tone="orange")) + "\n")
        return
    stdout.write("\n".join(lines) + "\n")


def _project_identity(cwd: Any) -> tuple[str, str, str]:
    from satsgate import account_store, modes

    info = account_store.read_project(cwd) or {}
    name = str(info.get("name") or cwd.name)
    recorded = None
    try:
        recorded = modes.read_mode(cwd)
    except Exception:
        recorded = None
    mode = str((recorded or {}).get("mode") or "proxy")
    kind = str((recorded or {}).get("kind") or "api")
    try:
        from satsgate.machine_store import read_session_key

        key = read_session_key()
    except Exception:
        key = None
    preview = account_store.key_preview(key) if key else "sg_…"
    machine_name = None
    try:
        from satsgate.machine_store import read_machine

        found = read_machine()
        if found and found.get("name"):
            machine_name = str(found["name"])
    except Exception:
        machine_name = None
    label = account_store.mode_label(mode, kind)
    return name, label, preview if not machine_name else f"{preview}|{machine_name}"


def _redetect_summary() -> str:
    from satsgate import machines, modes

    cwd = Path.cwd()
    recorded = None
    try:
        recorded = modes.read_mode(cwd)
    except Exception:
        recorded = None
    kind = str((recorded or {}).get("kind") or "api")
    config = None
    try:
        config = machines.local_config(cwd)
    except Exception:
        config = None
    url = ""
    if isinstance(config, dict) and config.get("service_url"):
        url = str(config["service_url"])
        if kind == "mcp" and not url.rstrip("/").endswith("/mcp"):
            url = url.rstrip("/") + "/mcp"
    verb = "Detect tools again" if kind == "mcp" else "Detect routes again"
    return f"{verb} [{url}]" if url else verb


def _project_menu_rows(info: dict | None = None) -> tuple[tuple[str, str], ...]:
    rows = []
    service = ""
    if isinstance(info, dict):
        config = info.get("config") if isinstance(info.get("config"), dict) else {}
        url = str((config or {}).get("service_url") or "")
        if url:
            service = f" [{url}]"
    for name, summary in PROJECT_MENU_ROWS:
        if name == "redetect":
            if isinstance(info, dict):
                kind = str(info.get("kind") or ((info.get("config") or {}) if isinstance(info.get("config"), dict) else {}).get("kind") or "")
                verb = "Detect tools again" if kind == "mcp" else "Detect routes again"
                rows.append((name, f"{verb}{service}"))
            else:
                rows.append((name, _redetect_summary()))
        elif name == "service-url":
            rows.append((name, f"Change service address{service}"))
        else:
            rows.append((name, summary))
    return tuple(rows)


def _local_last_change() -> str | None:
    try:
        from satsgate import account_store, machines
        from satsgate.coreurl import resolve_core_url
        from satsgate.machine_store import read_machine, read_session_key

        key = read_session_key()
        if not key:
            return None
        recorded = account_store.read_project(Path.cwd()) or {}
        project = str(recorded.get("name") or "")
        machine = read_machine()
        machine_id = int(machine["id"]) if machine and machine.get("id") is not None else None
        installation_id = machines._installation_id_for(
            resolve_core_url(), key, project=project, machine_id=machine_id
        )
        if installation_id is None:
            return None
        status, body = machines.keyed(
            resolve_core_url(), "GET", f"/v1/installations/{int(installation_id)}/changes", key=key
        )
        if status >= 400:
            return None
        changes = body.get("changes") if isinstance(body.get("changes"), list) else []
        return machines.last_change_line(changes)
    except Exception:
        return None


def _menu_groups(info: dict | None = None) -> tuple[tuple[str, tuple[tuple[int, str, str], ...]], ...]:
    rows = _project_menu_rows(info)
    numbered = [(index, name, summary) for index, (name, summary) in enumerate(rows, start=1)]
    project = tuple(item for item in numbered if item[0] <= 6)
    tools = tuple(item for item in numbered if 7 <= item[0] <= 9)
    settings = tuple(item for item in numbered if item[0] >= 10)
    return (("Project", project), ("Tools", tools), ("Project settings", settings))


def rich_project_menu(
    ui: Ui,
    *,
    project_name: str,
    mode_label: str,
    preview: str,
    machine_name: str | None = None,
    remote: bool = False,
    last_change: str | None = None,
    start_lines: list[str] | None = None,
    info: dict | None = None,
) -> list[str]:
    """Cyan project menu: the project commands, then the orange Dashboard shortcut."""
    from satsgate.closing import DASHBOARD_NAV_TEXT
    from satsgate.keylabel import is_machine_key

    prefix = invocation.cli()
    rows: list[str] = []
    title = f"PROJECT MENU · {project_name}"
    if machine_name:
        title += f" · {machine_name}"
    if remote:
        title += " · remote"
    from satsgate.session_ui import viewing_machine_name

    machine_here = viewing_machine_name()
    rows.extend(ui.banner(title, tone="cyan"))
    mode_bit = ui.paint("dim", f"Mode {mode_label} · ")
    here_bit = ui.paint("cyan", f"this machine {machine_here}")
    rows.append(mode_bit + here_bit)
    change = last_change if last_change is not None else _local_last_change()
    if change:
        rows.append(change)
    words = max(ui.width - 8, 20)
    for card_title, items in _menu_groups(info):
        lines: list[str] = []
        for number, name, summary in items:
            lines.append(f"{number}) {_command(prefix, name)}")
            wrapped = ui.wrap(summary, words, "")
            lines.extend(f"    {piece}" for piece in wrapped)
        if rows and rows[-1] != "":
            rows.append("")
        rows.extend(ui.card(card_title, lines, tone="cyan"))
    if start_lines:
        rows.append("")
        rows.extend(ui.card("Start service (if stopped)", start_lines, tone="cyan"))
    rows.append("")
    rows.extend(ui.mini_card(DASHBOARD_NAV_TEXT, tone="orange"))
    tip = "Tip: run any command with --help for flags, or --json for scripts and agents."
    rows.append(ui.paint("dim", tip))
    del is_machine_key
    return rows


def _project_menu_plain(
    project_name: str,
    mode_label: str,
    preview: str,
    machine_name: str | None = None,
    *,
    remote: bool = False,
    last_change: str | None = None,
    start_lines: list[str] | None = None,
    info: dict | None = None,
) -> list[str]:
    from satsgate.closing import DASHBOARD_NAV_TEXT

    prefix = invocation.cli()
    title = f"PROJECT MENU · {project_name}"
    if machine_name:
        title += f" · {machine_name}"
    if remote:
        title += " · remote"
    from satsgate.session_ui import viewing_machine_name

    lines = [
        title,
        f"Mode {mode_label} · this machine {viewing_machine_name()}",
    ]
    change = last_change if last_change is not None else _local_last_change()
    if change:
        lines.append(change)
    lines.append("")
    for index, (name, summary) in enumerate(_project_menu_rows(info), start=1):
        lines.append(f"  {index}) {prefix} {name}")
        lines.append(f"      {summary}")
    if start_lines:
        lines.append("")
        lines.append("Start service (if stopped)")
        lines.extend(f"  {line}" for line in start_lines)
    lines.append("")
    lines.append(f"  {DASHBOARD_NAV_TEXT}")
    lines.append("  Tip: run any command with --help for flags, or --json for scripts and agents.")
    lines.append("")
    return lines


def project_screen(*, stdin: TextIO, stdout: TextIO, stderr: TextIO) -> Any:
    """Render the Project Menu for Path.cwd() and return an outcome for the session loop."""
    from satsgate.closing import suppress_menu
    from satsgate.navigation import Exit, Goto, Ran

    cwd = Path.cwd()
    project_name, mode_label, preview = _project_identity(cwd)
    machine_name = None
    if "|" in preview:
        preview, machine_name = preview.split("|", 1)
    from satsgate import modes
    from satsgate.startcard import start_card_lines

    recorded = None
    try:
        recorded = modes.read_mode(cwd)
    except Exception:
        recorded = None
    mode = str((recorded or {}).get("mode") or "proxy")
    from satsgate.session_ui import viewing_machine_name

    start_lines = start_card_lines(
        mode=mode,
        uses_docker=(cwd / "docker-compose.satsgate.yml").is_file(),
        invocation_style=invocation.style() or invocation.detect(),
        python_command=invocation.python_bin(),
        machine_name=machine_name or viewing_machine_name(),
    )
    rows = _project_menu_rows()
    names = {name.lower(): index for index, (name, _summary) in enumerate(rows)}
    ui = Ui.for_streams(stdout, stderr, human=True)
    raw = _raw_stream(stdout)
    while True:
        if ui.rich:
            raw.write(
                "\n".join(
                    rich_project_menu(
                        ui,
                        project_name=project_name,
                        mode_label=mode_label,
                        preview=preview,
                        machine_name=machine_name,
                        start_lines=start_lines,
                    )
                )
                + "\n"
            )
        else:
            stdout.write(
                "\n".join(
                    _project_menu_plain(
                        project_name, mode_label, preview, machine_name=machine_name, start_lines=start_lines
                    )
                )
                + "\n"
            )
        stderr.write(ui.prompt("Choose an option (1-11, command name, d for Dashboard, Enter to exit): "))
        stderr.flush()
        try:
            from satsgate.stdin_pending import read_line

            answer = read_line(stdin)
        except KeyboardInterrupt:
            stdout.write("\n")
            return Exit(0)
        if not answer:
            return Exit(0)
        picked = answer.strip().lower()
        if picked in {"", "q", "quit"}:
            return Exit(0)
        if picked in {"d", "dashboard"}:
            return Goto("dashboard")
        index: int | None = None
        if picked.isdigit():
            number = int(picked)
            if 1 <= number <= len(rows):
                index = number - 1
        elif picked in names:
            index = names[picked]
        if index is None:
            note = "! That is not an option. Type 1-11, a command name, or d for the Satsgate Dashboard."
            if ui.rich:
                raw.write("\n".join(ui.line(note)) + "\n")
            else:
                stdout.write(note + "\n")
            continue
        try:
            from satsgate.closing import project_menu_scope

            with suppress_menu(), project_menu_scope():
                code = _dispatch(rows[index][0], stdin=stdin, stdout=stdout, stderr=stderr)
            return Ran(code, "project")
        except KeyboardInterrupt:
            stdout.write("\n")
            return Exit(0)


def run_menu(
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Project Menu on a terminal, or a welcome card when there is no account yet.

    Enter, q, or Ctrl-C leaves with exit 0. A terminal outside a project, with an account, opens the Dashboard.
    """
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    stderr = stderr if stderr is not None else sys.stderr
    if not (_tty(stdout) and _tty(stdin)):
        return run_help(stdout=stdout, stderr=stderr)
    from pathlib import Path

    from satsgate.account_store import is_project
    from satsgate.machine_store import read_session_key

    cwd = Path.cwd()
    try:
        account_key = read_session_key()
    except Exception:
        account_key = None
    ui = Ui.for_streams(stdout, stderr, human=True)
    if not is_project(cwd) and not account_key:
        _show_welcome(ui, stdout)
        return 0
    if not is_project(cwd):
        from satsgate.status import StatusOptions, run_status

        return run_status(StatusOptions(), stdin=stdin, stdout=stdout, stderr=stderr)
    from satsgate.navigation import run_session

    return run_session("project", stdin=stdin, stdout=stdout, stderr=stderr, project_path=cwd)
