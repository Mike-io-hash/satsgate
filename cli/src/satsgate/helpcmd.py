"""`satsgate help`. Lists every command. No account, no files, no network."""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from satsgate import __version__, invocation
from satsgate.envelope import finish
from satsgate.ui import Ui

DOCS = "https://github.com/Mike-io-hash/satsgate"
TERMS = "https://satsgate.org/terms"
AGENTS = "https://satsgate.org/AGENTS.md"
FOOTER = (
    "Commands are shown the way you started this CLI. Started with uvx, they print as uvx satsgate ...; "
    "with satsgate on PATH, as satsgate ..."
)

_MANAGE = (
    ("status", "Check balance, free monthly quota, Lightning Address, terms, and proxy/routes."),
    ("topup", "Add prepaid balance to this account, by Lightning or USDC on Base."),
    ("price", "View or update route and tool prices in your config."),
    ("referral", "View your referral link and referred accounts, or apply a referral code."),
)
_SETUP = (
    ("init", "Set up a paywall (proxy, FastAPI/Starlette/MCP, SDK, or hosted gate) or reconfigure."),
    ("init --usdc", "Get a link to connect a wallet to also accept USDC on Base."),
    ("init --target fly", "Generate deploy files for Fly.io (or --target cloudflare for Workers)."),
    ("try", "Pay a demo paywall once, to your own Lightning Address. No API needed."),
)
_MORE = (
    ("update", "Update Satsgate and the files init wrote to the newest version."),
    ("<command> --help", "Show all flags and options for a specific command."),
    ("--version", "Print installed satsgate, satsgate-sdk, and satsgate-proxy versions."),
)


def _command(prefix: str, name: str) -> str:
    return f"{prefix} {name}"


def payload() -> dict[str, Any]:
    """One JSON object. Key order is part of the contract."""
    prefix = invocation.cli()
    commands = [
        {
            "name": "status",
            "category": "manage",
            "command": _command(prefix, "status"),
            "summary": _MANAGE[0][1],
            "supports_json": True,
        },
        {
            "name": "topup",
            "category": "manage",
            "command": _command(prefix, "topup"),
            "summary": _MANAGE[1][1],
            "supports_json": True,
        },
        {
            "name": "price",
            "category": "manage",
            "command": _command(prefix, "price"),
            "summary": _MANAGE[2][1],
            "supports_json": True,
        },
        {
            "name": "referral",
            "category": "manage",
            "command": _command(prefix, "referral"),
            "summary": _MANAGE[3][1],
            "supports_json": True,
        },
        {
            "name": "init",
            "category": "setup",
            "command": _command(prefix, "init"),
            "summary": _SETUP[0][1],
            "supports_json": True,
        },
        {
            "name": "init --usdc",
            "category": "setup",
            "command": _command(prefix, "init --usdc"),
            "summary": _SETUP[1][1],
            "supports_json": True,
        },
        {
            "name": "init --target fly",
            "category": "setup",
            "command": _command(prefix, "init --target fly"),
            "summary": _SETUP[2][1],
            "supports_json": True,
        },
        {
            "name": "try",
            "category": "setup",
            "command": _command(prefix, "try"),
            "summary": _SETUP[3][1],
            "supports_json": True,
        },
        {
            "name": "update",
            "category": "info",
            "command": _command(prefix, "update"),
            "summary": "Update Satsgate and the files init wrote to the newest version.",
            "supports_json": True,
        },
        {
            "name": "help",
            "category": "info",
            "command": _command(prefix, "help"),
            "summary": "List the satsgate commands and where to read more.",
            "supports_json": True,
        },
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
    more = block("More", _MORE) + "\n\n" + links
    body = "\n\n".join((intro, block("Manage your paywall", _MANAGE), block("Set up or extend", _SETUP), more, FOOTER))
    return body + "\n" + f"For JSON: {prefix} help --json\n"


def rich_rows(ui: Ui) -> list[str]:
    prefix = invocation.cli()
    intro = f"Satsgate CLI {__version__}: manage and configure your Lightning + USDC paywall."

    def entries(rows: tuple[tuple[str, str], ...]) -> list[str]:
        # The card's inner width is width - 4. Four spaces mark the description column, so the
        # words wrap inside what is left and a continuation line starts in that same column.
        words = max(ui.width - 8, 20)
        lines: list[str] = []
        for name, summary in rows:
            lines.append(_command(prefix, name))
            wrapped = ui.wrap(summary, words, "")
            lines.extend(f"    {piece}" for piece in wrapped)
        return lines

    more = entries(_MORE)
    more.append("")
    more.extend((f"Docs: {DOCS}", f"Terms: {TERMS}", f"Agent guide: {AGENTS}"))
    blocks = [
        ui.card("Satsgate", [intro]),
        ui.card("Manage your paywall", entries(_MANAGE)),
        ui.card("Set up or extend", entries(_SETUP)),
        ui.card("More", more),
    ]
    rows: list[str] = []
    for index, block in enumerate(blocks):
        if index and rows and rows[-1] != "":
            rows.append("")
        rows.extend(block)
    if rows and rows[-1] != "":
        rows.append("")
    for line in ui.wrap(FOOTER, ui.width, ""):
        rows.append(ui.paint("dim", line))
    return rows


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
