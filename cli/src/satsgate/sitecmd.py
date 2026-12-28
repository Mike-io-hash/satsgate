"""`satsgate site`: list or delete hosted gate sites on the account."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from urllib.parse import quote

import httpx

from satsgate import invocation
from satsgate.closing import emit_menu
from satsgate.envelope import finish
from satsgate.gate import GateError, check_slug
from satsgate.init import (
    DEFAULT_API,
    _Console,
    _tty,
    network_message,
    validate_api_url,
)
from satsgate.ui import Ui

_GATE_FILE = "satsgate-gate.json"


@dataclass
class SiteOptions:
    action: str = "list"
    slug: str | None = None
    yes: bool = False
    api_url: str | None = None
    json_mode: bool = False
    cwd: Path | None = None


def _body(**kwargs: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"schema_version": 1, "ok": False, "exit_code": 1}
    base.update(kwargs)
    return finish(base)


def _emit(
    console: _Console,
    body: dict[str, Any],
    *,
    human: bool,
    stdout: TextIO,
    lines: list[str] | None = None,
    card_title: str | None = None,
) -> int:
    if human and body["exit_code"] == 0:
        if card_title and console.ui.color:
            console._write(console.stdout, console.ui.card(card_title, lines or [], tone="cyan"))
        else:
            for line in lines or []:
                console.say(line)
        emit_menu(console)
        return 0
    if human:
        error = body.get("error") or {}
        console.show_error(str(error.get("message") or ""), error.get("fix"))
        return int(body["exit_code"])
    stdout.write(json.dumps(body) + "\n")
    return int(body["exit_code"])


def _key(root: Path) -> str | None:
    from satsgate.account_store import read_project_key
    from satsgate.machine_store import read_session_key

    return read_session_key() or read_project_key(root)


def _live(site: dict[str, Any]) -> bool:
    activation = site.get("activation") if isinstance(site.get("activation"), dict) else {}
    return bool(activation.get("live") or site.get("live"))


def _routes(site: dict[str, Any]) -> int:
    routes = site.get("routes")
    return len(routes) if isinstance(routes, list) else 0


def _line(site: dict[str, Any]) -> str:
    state = "live" if _live(site) else "not live yet"
    count = _routes(site)
    word = "route" if count == 1 else "routes"
    return f"{site.get('slug')}  {state}  {site.get('gate_url')}  ({count} {word})"


def _local_mentions(root: Path, slug: str) -> bool:
    path = root / _GATE_FILE
    if not path.is_file() or path.is_symlink():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("site") == slug


def run_site(
    options: SiteOptions,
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
    root = Path(options.cwd) if options.cwd is not None else Path.cwd()
    api_url = (options.api_url or os.environ.get("SATSGATE_API_URL") or DEFAULT_API).strip()
    problem = validate_api_url(api_url)
    if problem:
        return _emit(console, _body(status="usage", exit_code=2, error={"code": "bad_api_url", "message": problem, "fix": f"{invocation.cli()} site list --json"}), human=human, stdout=stdout)
    key = _key(root)
    if not key:
        return _emit(
            console,
            _body(
                status="not_set_up",
                exit_code=3,
                error={"code": "no_account", "message": "There is no key saved in ~/.satsgate.", "fix": f"{invocation.cli()} init --mode gate"},
            ),
            human=human,
            stdout=stdout,
        )
    action = options.action or "list"
    if action == "delete" and not options.slug:
        return _emit(
            console,
            _body(
                status="usage",
                exit_code=2,
                error={"code": "usage", "message": "Pass the site slug to delete.", "fix": f"{invocation.cli()} site delete SLUG --yes --json"},
            ),
            human=human,
            stdout=stdout,
        )
    slug = options.slug or ""
    if action == "delete":
        try:
            slug = check_slug(slug)
        except GateError as stop:
            return _emit(
                console,
                _body(
                    ok=False,
                    status="usage",
                    exit_code=2,
                    error={"code": stop.code, "message": stop.message, "fix": f"{invocation.cli()} site list"},
                ),
                human=human,
                stdout=stdout,
            )
    if action == "delete" and not options.yes and not human:
        return _emit(
            console,
            _body(
                ok=False,
                status="confirmation_needed",
                exit_code=2,
                site=slug,
                error={
                    "code": "confirmation_needed",
                    "message": "Deleting a hosted gate site requires --yes in non-interactive mode.",
                    "fix": f"{invocation.cli()} site delete {slug} --yes --json",
                },
            ),
            human=human,
            stdout=stdout,
        )
    if action == "delete" and human and not options.yes:
        prompt = f"! Delete hosted gate site {slug}? Its routes will stop charging immediately. [y/N] "
        if console.ui.color:
            console.say(prompt.rstrip())
            answer = console.ask("")
        else:
            answer = console.ask(prompt)
        if answer.strip().lower() not in {"y", "yes"}:
            return _emit(console, _body(ok=True, status="stopped", exit_code=0, site=slug), human=True, stdout=stdout, lines=["Stopped. Nothing was changed."])
    try:
        with httpx.Client(timeout=20.0, transport=transport, headers={"X-Api-Key": key}) as http:
            if action == "delete":
                response = http.delete(f"{api_url.rstrip('/')}/v1/sites/{quote(slug, safe='')}")
            else:
                response = http.get(f"{api_url.rstrip('/')}/v1/sites/mine")
            try:
                data = response.json()
            except ValueError:
                data = {}
    except httpx.HTTPError as exc:
        return _emit(
            console,
            _body(status="failed", exit_code=1, error={"code": "network", "message": network_message(api_url, exc), "fix": f"{invocation.cli()} site list --json"}),
            human=human,
            stdout=stdout,
        )
    if response.status_code == 404 and action == "delete":
        return _emit(
            console,
            _body(
                status="site_not_found",
                exit_code=3,
                error={"code": "site_not_found", "message": f"No hosted gate site named {slug} is on this account.", "fix": f"{invocation.cli()} site list"},
            ),
            human=human,
            stdout=stdout,
        )
    if response.status_code == 429:
        return _emit(
            console,
            _body(status="rate_limited", exit_code=4, error={"code": "rate_limited", "message": "The API is limiting requests. Wait a minute and run the same command again.", "fix": f"{invocation.cli()} site list --json"}),
            human=human,
            stdout=stdout,
        )
    if response.status_code in {401, 403}:
        return _emit(
            console,
            _body(status="attention", exit_code=3, error={"code": "account_key_rejected", "message": __import__("satsgate.keylabel", fromlist=["rejected_message"]).rejected_message(key, saved=True), "fix": f"{invocation.cli()} init --mode gate"}),
            human=human,
            stdout=stdout,
        )
    if response.status_code >= 400 or not isinstance(data, dict):
        code = str(data.get("error") or "request_failed") if isinstance(data, dict) else "request_failed"
        return _emit(
            console,
            _body(status="failed", exit_code=1, error={"code": code, "message": f"The API answered {code}.", "fix": f"{invocation.cli()} site list --json"}),
            human=human,
            stdout=stdout,
        )
    if action == "delete":
        lines = [f"Ready. Site {slug} deleted."]
        if _local_mentions(root, slug):
            lines.append(f"{_GATE_FILE} in this folder still names {slug}.")
        return _emit(console, _body(ok=True, exit_code=0, status="deleted", site=slug), human=human, stdout=stdout, lines=lines)
    sites = [item for item in data.get("sites") or [] if isinstance(item, dict)]
    public = []
    for site in sites:
        public.append(
            {
                "slug": site.get("slug"),
                "gate_url": site.get("gate_url"),
                "live": _live(site),
                "routes": _routes(site),
            }
        )
    lines = [_line(site) for site in sites]
    card_title = None
    if not lines:
        prefix = invocation.cli()
        lines = [
            "No hosted gate sites on this account.",
            "To set one up, on the machine where your project will run, open a project folder and run:",
            "  cd your-project-folder",
            f"  {prefix} init --mode gate",
        ]
        card_title = "Hosted gate sites"
    return _emit(
        console,
        _body(ok=True, exit_code=0, status="shown", count=len(public), sites=public),
        human=human,
        stdout=stdout,
        lines=lines,
        card_title=card_title,
    )
