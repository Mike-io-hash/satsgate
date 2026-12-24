"""Correction round 1 for CLI 0.19.0 machines and core 0.23.1."""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import os
import pty
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient

from init_harness import ADDRESS, Bound, RecordingSync, invoke, options
from satsgate import account_store, invocation, machine_store
from satsgate.init import _show_headless_usdc, run_init
from satsgate.machine_link import announce_linked
from satsgate.machines import maybe_register_existing, pending_line
from satsgate.machinescmd import MachinesOptions, machine_screen, machines_screen, run_machines
from satsgate.projectcmd import ProjectOptions, run_project
from satsgate.remote_project import apply_remote_price, load_remote, remote_project_screen
from satsgate.status import StatusOptions, run_status
from satsgate.ui import Ui, strip_ansi
from test_x402 import _load_app

ROOT = Path(__file__).resolve().parents[1]


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class _Lines:
    def __init__(self, lines: list[str], *, tty: bool = True) -> None:
        self.lines = list(lines)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty

    def readline(self) -> str:
        if not self.lines:
            return ""
        return self.lines.pop(0)


class _Eof:
    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        return ""


def _core(tmp_path: Path, **env: str):
    env.setdefault("SATSGATE_SITE_SECRET_KEY", "11" * 32)
    env.setdefault("SATSGATE_FREE_QUOTA", "500")
    module = _load_app(tmp_path, **env)
    http = TestClient(module.app)
    http.__enter__()
    return module, http, RecordingSync(http)


def _init_project(tmp_path: Path, transport: RecordingSync, name: str = "freight-api") -> Path:
    work = tmp_path / name
    work.mkdir()
    code, body, _out, err = invoke(
        work,
        transport,
        accept_terms=True,
        usdc="off",
        origin_url="http://127.0.0.1:8001",
        prices=[("/weather", 15)],
        project=name,
    )
    assert code == 0, err or body
    return work


def _remote_installation(http: TestClient, project: str = "mcp-quotes") -> tuple[int, int]:
    account = account_store.read_account_key()
    assert account
    created = http.post("/v1/projects", headers={"X-Api-Key": account}, json={"name": project})
    assert created.status_code == 201, created.text
    registered = http.post(
        "/v1/machines/register",
        headers={"X-Api-Key": account},
        json={"machine_ref": "srv-fletes-0123456789ab", "name": "srv-fletes", "issue_key": True},
    )
    assert registered.status_code in {200, 201}, registered.text
    machine_id = registered.json()["machine"]["id"]
    installed = http.post(
        "/v1/installations",
        headers={"X-Api-Key": account},
        json={"project": project, "machine_id": machine_id, "copy_config": False, "reissue_key": True},
    )
    assert installed.status_code in {200, 201}, installed.text
    installation_id = installed.json()["installation"]["id"]
    saved = http.put(
        f"/v1/installations/{installation_id}/config",
        headers={"X-Api-Key": account},
        json={
            "config": {
                "schema": 1,
                "mode": "proxy",
                "kind": "mcp",
                "service_url": "http://127.0.0.1:8002",
                "usdc": "off",
                "routes": [{"path": "/mcp", "price_sats": 10}, {"path": "/quote", "price_sats": 12}],
                "default_price_sats": 10,
                "detection": "ok",
            },
            "summary": "seed",
        },
    )
    assert saved.status_code == 200, saved.text
    return installation_id, machine_id


def test_dashboard_opens_remote_project_menu(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        _init_project(tmp_path, transport)
        _remote_installation(http)
        stdout = _TTY()
        stderr = _TTY()
        code = run_status(
            StatusOptions(api_url="http://127.0.0.1:9"),
            transport=transport,
            stdout=stdout,
            stderr=stderr,
            stdin=_Lines(["2\n", "\n"]),
        )
        text = stdout.getvalue() + stderr.getvalue()
        assert code == 0, text
        assert "PROJECT MENU · mcp-quotes · srv-fletes" in text
        assert "has no folder recorded" not in text
    finally:
        http.__exit__(None, None, None)


def test_machines_and_project_list_honor_satsgate_api_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        _init_project(tmp_path, transport)
        installation_id, machine_id = _remote_installation(http)
        monkeypatch.setenv("SATSGATE_API_URL", "http://127.0.0.1:9")
        transport.requests.clear()
        stdout = _TTY()
        stderr = _TTY()
        machines_screen(stdin=_Lines(["\n"]), stdout=stdout, stderr=stderr, transport=transport)
        machine_screen(machine_id, stdin=_Lines(["\n"]), stdout=_TTY(), stderr=_TTY(), transport=transport)
        remote_project_screen(
            installation_id, stdin=_Lines(["\n"]), stdout=_TTY(), stderr=_TTY(), transport=transport
        )
        listed = io.StringIO()
        code = run_project(
            ProjectOptions(action="list", json_mode=True),
            transport=transport,
            stdout=listed,
            stderr=io.StringIO(),
            stdin=_Eof(),
        )
        assert code == 0, listed.getvalue()
        hosts = {request.url.host for request in transport.requests}
        assert hosts == {"127.0.0.1"}
        assert all(request.url.port == 9 for request in transport.requests)
        assert "api.satsgate.org" not in "".join(str(request.url) for request in transport.requests)
        dash_out = _TTY()
        dash_err = _TTY()
        run_status(
            StatusOptions(),
            transport=transport,
            stdout=dash_out,
            stderr=dash_err,
            stdin=_Lines(["m\n", "\n"]),
        )
        assert "Could not list machines." not in dash_out.getvalue() + dash_err.getvalue()
        assert all(request.url.host != "api.satsgate.org" for request in transport.requests)
    finally:
        http.__exit__(None, None, None)


def test_init_stores_installation_config_and_remote_price_keeps_other_fields(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        work = _init_project(tmp_path, transport)
        machine = machine_store.read_machine()
        listed = http.get("/v1/installations", headers={"X-Api-Key": machine["key"]})
        assert listed.status_code == 200, listed.text
        installation_id = listed.json()["installations"][0]["id"]
        stored = http.get(
            f"/v1/installations/{installation_id}/config",
            headers={"X-Api-Key": machine["key"]},
        )
        assert stored.status_code == 200, stored.text
        config = stored.json()["config"]
        assert config is not None
        assert config["service_url"] == "http://127.0.0.1:8001"
        paths = {item["path"]: item["price_sats"] for item in config["routes"]}
        assert paths.get("/weather") == 15
        default_price = config["default_price_sats"]
        info = load_remote(installation_id, api_url="http://127.0.0.1:9", transport=transport)
        apply_remote_price(info, "/weather", "20", transport=transport)
        again = http.get(
            f"/v1/installations/{installation_id}/config",
            headers={"X-Api-Key": machine["key"]},
        ).json()["config"]
        assert again["service_url"] == "http://127.0.0.1:8001"
        assert again["default_price_sats"] == default_price
        again_paths = {item["path"]: item["price_sats"] for item in again["routes"]}
        assert again_paths["/weather"] == 20
        for path, price in paths.items():
            if path != "/weather":
                assert again_paths[path] == price
        assert work.is_dir()
    finally:
        http.__exit__(None, None, None)


def test_auto_register_stores_local_installation_config(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        work = _init_project(tmp_path, transport)
        account = account_store.read_account_key()
        assert account
        machine_store.machine_path().unlink()
        registered = maybe_register_existing("http://127.0.0.1:9", transport=transport)
        assert registered and registered.get("key")
        listed = http.get("/v1/installations", headers={"X-Api-Key": registered["key"]})
        installation_id = listed.json()["installations"][0]["id"]
        stored = http.get(
            f"/v1/installations/{installation_id}/config",
            headers={"X-Api-Key": registered["key"]},
        ).json()["config"]
        assert stored is not None
        assert stored["service_url"] == "http://127.0.0.1:8001"
        assert work.is_dir()
    finally:
        http.__exit__(None, None, None)


def test_eof_on_link_approval_does_not_deny(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        _init_project(tmp_path, transport)
        token = os.urandom(32).hex()
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        created = http.post("/v1/machine-links", json={"poll_token_hash": digest, "suggested_name": "prod-eu-1"})
        assert created.status_code in {200, 201}, created.text
        code = created.json()["code"]
        transport.requests.clear()
        stdout = io.StringIO()
        from satsgate.init import _Console
        from satsgate.machinescmd import _approve_code

        console = _Console(_Lines(["\n", ""]), stdout, io.StringIO(), human=True, ui=Ui())
        body = _approve_code(
            console,
            api_url="http://127.0.0.1:9",
            key=machine_store.read_machine()["key"],
            code=code,
            name=None,
            transport=transport,
            human=True,
            confirm=True,
        )
        text = stdout.getvalue()
        assert body.get("status") == "stopped"
        assert "Denied." not in text
        methods = [(item.method, item.url.path) for item in transport.requests]
        assert ("POST", "/v1/machine-links/deny") not in methods
        assert ("POST", "/v1/machine-links/approve") not in methods
        poll = http.post("/v1/machine-links/poll", json={"code": code, "poll_token": token})
        assert poll.status_code == 200, poll.text
        assert poll.json()["status"] == "pending"
    finally:
        http.__exit__(None, None, None)


def test_eof_on_init_account_question_creates_no_account(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        work = tmp_path / "eof-api"
        work.mkdir()
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = run_init(
            options(
                work,
                json_mode=False,
                new_account=False,
                lightning_address=ADDRESS,
                accept_terms=True,
                usdc="off",
                kind="api",
            ),
            transport=Bound(transport),
            stdin=_Eof(),
            stdout=stdout,
            stderr=stderr,
        )
        text = stdout.getvalue() + stderr.getvalue()
        assert code == 3, text
        assert "Stopped. No account was created." in text
        assert "How should buyers reach" not in text and "proxy" not in text.lower().split("stopped")[0]
        assert "1) proxy" not in text
        assert account_store.read_account_key() is None
        assert machine_store.read_machine() is None
    finally:
        http.__exit__(None, None, None)


def test_init_closing_card_prints_where_service_runs_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "satsgate.init.Ui.for_streams",
        classmethod(lambda cls, *args, **kwargs: Ui(color=True, unicode=True, width=80)),
    )
    module, http, transport = _core(
        tmp_path,
        SATSGATE_SITES_AUTO_APPROVE="1",
        SATSGATE_TERMS_VERSION="2026-12-10",
        SATSGATE_TERMS_GRACE_UNTIL="2099-01-01",
    )
    monkeypatch.setattr(
        module.ssrf.socket,
        "getaddrinfo",
        lambda host, port, family=0, socktype=0, proto=0, flags=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port))
        ],
    )

    def check(url, *, headers, resolver=None, timeout=5.0, max_bytes=4096):
        return 200, b'{"ok": true}'

    monkeypatch.setattr(importlib.import_module("app.origin_check"), "safe_get_response", check)
    try:
        for mode in ("proxy", "protect", "sdk", "gate"):
            work = tmp_path / f"close-{mode}"
            work.mkdir()
            extra: dict[str, object] = {
                "mode": mode,
                "kind": "api",
                "lightning_address": f"{mode}@pay.example",
            }
            if mode == "gate":
                extra["public_url"] = "https://person-gate.example.com"
                extra["prices"] = [("/weather", 15)]
            stdout = _TTY()
            stderr = io.StringIO()
            code = run_init(
                options(
                    work,
                    json_mode=False,
                    new_account=True,
                    accept_terms=True,
                    usdc="off",
                    upstream=None if mode == "gate" else "http://127.0.0.1:3000",
                    **extra,
                ),
                transport=Bound(transport),
                stdin=_Lines(["n\n"] + ["\n"] * 16, tty=True),
                stdout=stdout,
                stderr=stderr,
            )
            text = strip_ansi(stdout.getvalue() + stderr.getvalue())
            assert code == 0, text
            assert text.count("On this machine:") == 1, text
            machine_store.machine_path().unlink(missing_ok=True)
            if account_store.account_path().exists():
                account_store.account_path().unlink()
    finally:
        http.__exit__(None, None, None)
        del module


def test_link_success_lines_start_with_check_mark(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        _init_project(tmp_path, transport)
        from satsgate.init import _Console
        from satsgate.ui import Ui

        stdout = io.StringIO()
        announce_linked(_Console(io.StringIO(), stdout, io.StringIO(), human=True, ui=Ui()), "srv-fletes")
        assert stdout.getvalue().splitlines()[0].startswith("✓ ")
        token = os.urandom(32).hex()
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        created = http.post("/v1/machine-links", json={"poll_token_hash": digest, "suggested_name": "prod-eu-1"})
        code = created.json()["code"]
        approved_out = _TTY()
        approved = run_machines(
            MachinesOptions(action="approve", target=code, name="prod-eu-1", yes=True, api_url="http://127.0.0.1:9"),
            transport=transport,
            stdout=approved_out,
            stderr=_TTY(),
            stdin=_TTY(),
        )
        assert approved == 0, approved_out.getvalue()
        assert "✓ Approved. prod-eu-1 is now linked to your Satsgate account." in approved_out.getvalue()
    finally:
        http.__exit__(None, None, None)


def test_pending_line_keeps_expires_phrase_together() -> None:
    ui = Ui(color=True, unicode=True, width=80)
    line = pending_line(
        {
            "code": "K7P-4QD",
            "suggested_name": "production-machine-in-europe-west-1",
            "requested_at": int(time.time()) - 60,
            "expires_at": int(time.time()) + 14 * 60,
        }
    )
    rendered = "\n".join(ui.card("Waiting for approval", [line], tone="yellow"))
    plain = strip_ansi(rendered)
    assert "expires in 14 min" in plain.replace("\n", " ")
    for row in plain.splitlines():
        if "expires" in row:
            assert "expires in" in row
            assert "in 14 min" in row or row.rstrip().endswith("expires in")


def test_remote_status_is_not_a_python_dict(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        _init_project(tmp_path, transport)
        installation_id, _machine_id = _remote_installation(http)
        stdout = _TTY()
        remote_project_screen(
            installation_id,
            stdin=_Lines(["1\n", "\n"]),
            stdout=stdout,
            stderr=_TTY(),
            transport=transport,
            api_url="http://127.0.0.1:9",
        )
        text = stdout.getvalue()
        assert "{'" not in text
        assert "Service URL:" in text
        empty_id, _ = _remote_installation(http, project="empty-quotes")
        http.put(
            f"/v1/installations/{empty_id}/config",
            headers={"X-Api-Key": account_store.read_account_key()},
            json={
                "config": {
                    "schema": 1,
                    "mode": "proxy",
                    "kind": "api",
                    "service_url": None,
                    "usdc": "off",
                    "routes": [],
                    "default_price_sats": None,
                    "detection": "ok",
                }
            },
        )
        # A never-saved installation prints a clear empty state.
        created = http.post(
            "/v1/projects",
            headers={"X-Api-Key": account_store.read_account_key()},
            json={"name": "bare-api"},
        )
        machine_id = http.post(
            "/v1/machines/register",
            headers={"X-Api-Key": account_store.read_account_key()},
            json={"machine_ref": "bare-machine-0123456789", "name": "bare-box", "issue_key": True},
        ).json()["machine"]["id"]
        bare = http.post(
            "/v1/installations",
            headers={"X-Api-Key": account_store.read_account_key()},
            json={"project": "bare-api", "machine_id": machine_id},
        ).json()["installation"]["id"]
        bare_out = _TTY()
        remote_project_screen(
            bare,
            stdin=_Lines(["1\n", "\n"]),
            stdout=bare_out,
            stderr=_TTY(),
            transport=transport,
            api_url="http://127.0.0.1:9",
        )
        assert "Nothing is stored yet." in bare_out.getvalue()
        assert "{'" not in bare_out.getvalue()
        assert created.status_code == 201
    finally:
        http.__exit__(None, None, None)


def test_machine_screen_shows_monthly_usage(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        _init_project(tmp_path, transport)
        machine_id = machine_store.read_machine()["id"]
        stdout = _TTY()
        machine_screen(
            int(machine_id),
            stdin=_Lines(["\n"]),
            stdout=stdout,
            stderr=_TTY(),
            transport=transport,
            api_url="http://127.0.0.1:9",
        )
        assert "free," in stdout.getvalue()
        assert "paid this month" in stdout.getvalue()
    finally:
        http.__exit__(None, None, None)


def test_remote_menu_uses_python_m_satsgate(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    previous = invocation.style()
    try:
        _init_project(tmp_path, transport)
        installation_id, _machine_id = _remote_installation(http)
        invocation.set_style("module")
        stdout = _TTY()
        remote_project_screen(
            installation_id,
            stdin=_Lines(["\n"]),
            stdout=stdout,
            stderr=_TTY(),
            transport=transport,
            api_url="http://127.0.0.1:9",
        )
        text = stdout.getvalue()
        assert "1) python -m satsgate status" in text
        assert "2) python -m satsgate price" in text
        assert "uvx satsgate status" not in text
    finally:
        invocation.set_style(previous)
        http.__exit__(None, None, None)


def test_remote_change_json_includes_applied_on_machine(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        _init_project(tmp_path, transport)
        installation_id, _machine_id = _remote_installation(http)
        stdout = io.StringIO()
        remote_project_screen(
            installation_id,
            stdin=_Lines(["2\n", "/quote\n", "20\n", "\n"]),
            stdout=stdout,
            stderr=io.StringIO(),
            transport=transport,
            api_url="http://127.0.0.1:9",
            json_mode=True,
        )
        payload = json.loads(stdout.getvalue().strip().splitlines()[-1])
        assert payload["applied_on_machine"] is True
        account = account_store.read_account_key()
        gate_project = http.post("/v1/projects", headers={"X-Api-Key": account}, json={"name": "gate-api"})
        assert gate_project.status_code == 201
        machine_id = http.post(
            "/v1/machines/register",
            headers={"X-Api-Key": account},
            json={"machine_ref": "gate-machine-0123456789", "name": "gate-box", "issue_key": True},
        ).json()["machine"]["id"]
        gate_id = http.post(
            "/v1/installations",
            headers={"X-Api-Key": account},
            json={"project": "gate-api", "machine_id": machine_id},
        ).json()["installation"]["id"]
        http.put(
            f"/v1/installations/{gate_id}/config",
            headers={"X-Api-Key": account},
            json={
                "config": {
                    "schema": 1,
                    "mode": "gate",
                    "kind": "api",
                    "service_url": "https://api.example.com",
                    "usdc": "off",
                    "routes": [{"path": "/pay", "price_sats": 10}],
                    "default_price_sats": 10,
                    "detection": "ok",
                }
            },
        )
        gate_out = io.StringIO()
        remote_project_screen(
            gate_id,
            stdin=_Lines(["2\n", "/pay\n", "12\n", "\n"]),
            stdout=gate_out,
            stderr=io.StringIO(),
            transport=transport,
            api_url="http://127.0.0.1:9",
            json_mode=True,
        )
        gate_payload = json.loads(gate_out.getvalue().strip().splitlines()[-1])
        assert gate_payload["applied_on_machine"] is True
    finally:
        http.__exit__(None, None, None)


def test_init_json_omits_missing_account_env(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        first = tmp_path / "notebook-api"
        first.mkdir()
        code, body, _out, err = invoke(first, transport, accept_terms=True, usdc="off")
        assert code == 0, err or body
        machine = machine_store.read_machine()
        second = tmp_path / "server-api"
        second.mkdir()
        machine_store.machine_path().unlink()
        account_store.account_path().unlink()
        pending = invoke(
            second, transport, new_account=False, lightning_address="server@pay.example", accept_terms=True, usdc="off"
        )[1]
        link_code = pending["link"]["code"]
        http.post("/v1/machine-links/preview", headers={"X-Api-Key": machine["key"]}, json={"code": link_code})
        approved = http.post(
            "/v1/machine-links/approve",
            headers={"X-Api-Key": machine["key"]},
            json={"code": link_code, "name": "srv-fletes"},
        )
        assert approved.status_code == 200, approved.text
        resumed = invoke(
            second, transport, new_account=False, lightning_address="server@pay.example", accept_terms=True, usdc="off"
        )
        assert resumed[0] == 0, resumed[3] or resumed[1]
        files = resumed[1]["files"]
        account_keys = [key for key in files if key.endswith("account.env")]
        assert account_keys == [] or all(files[key] != "unchanged" for key in account_keys)
        assert not account_store.account_path().exists()
    finally:
        http.__exit__(None, None, None)


def test_local_installation_subtitle_is_not_remote(tmp_path: Path) -> None:
    _module, http, transport = _core(tmp_path)
    try:
        _init_project(tmp_path, transport)
        machine = machine_store.read_machine()
        listed = http.get("/v1/installations", headers={"X-Api-Key": machine["key"]}).json()["installations"]
        installation_id = listed[0]["id"]
        stdout = _TTY()
        machine_screen(
            int(machine["id"]),
            stdin=_Lines(["1\n", "\n"]),
            stdout=stdout,
            stderr=_TTY(),
            transport=transport,
            api_url="http://127.0.0.1:9",
        )
        # machine_screen returns after drawing; open the installation menu directly.
        menu = _TTY()
        remote_project_screen(
            int(installation_id),
            stdin=_Lines(["\n"]),
            stdout=menu,
            stderr=_TTY(),
            transport=transport,
            api_url="http://127.0.0.1:9",
        )
        text = menu.getvalue()
        assert "PROJECT MENU" in text
        assert "remote machine" not in text
        assert "this machine" in text
    finally:
        http.__exit__(None, None, None)


def test_usdc_headless_card_keeps_aligned_borders() -> None:
    ui = Ui(color=True, unicode=True, width=80)
    url = "https://satsgate.org/connect/" + ("a" * 48)
    from satsgate.init import _Console

    stdout = io.StringIO()
    console = _Console(io.StringIO(), stdout, io.StringIO(), human=True, ui=ui)
    _show_headless_usdc(console, url)
    lines = [strip_ansi(line) for line in stdout.getvalue().splitlines() if line.strip()]
    widths = {len(line) for line in lines}
    assert len(widths) == 1, lines
    assert widths.pop() == 80


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def _wait_until_stdin_read(pid: int, timeout: float = 8.0) -> None:
    """Wait until the child is blocked in read() on stdin.

    The approval prompt can appear on the pty before the child enters that read.
    Ctrl-C sent in that window can be echoed and still leave the child blocked.
    """
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            last = Path(f"/proc/{pid}/syscall").read_text(encoding="utf-8").strip()
        except OSError:
            return
        # Linux syscall 0 is read. The first argument 0 is stdin.
        if last.startswith("0 0x0 ") or last.startswith("0 0 "):
            return
        time.sleep(0.01)
    raise AssertionError(f"child did not block reading stdin: {last}")


def test_ctrl_c_on_approval_exits_cleanly(tmp_path: Path) -> None:
    module, http, transport = _core(tmp_path)
    server = None
    thread = None
    master = None
    proc = None
    try:
        _init_project(tmp_path, transport)
        digest = hashlib.sha256(os.urandom(32)).hexdigest()
        created = http.post("/v1/machine-links", json={"poll_token_hash": digest, "suggested_name": "prod-eu-1"})
        code = created.json()["code"]
        port = _free_port()
        config = uvicorn.Config(module.app, host="127.0.0.1", port=port, log_level="error")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.time() + 10
        while time.time() < deadline and not server.started:
            time.sleep(0.05)
        assert server.started
        env = os.environ.copy()
        env["SATSGATE_API_URL"] = f"http://127.0.0.1:{port}"
        env["PYTHONPATH"] = os.pathsep.join(
            [str(ROOT / "cli" / "src"), str(ROOT / "sdk" / "python" / "src"), str(ROOT / "proxy" / "src"), env.get("PYTHONPATH", "")]
        )
        master, slave = pty.openpty()
        # The parent already has the uvicorn thread, so do not use preexec_fn.
        # This fresh interpreter owns the pty, then execs the real CLI entry point.
        launcher = (
            "import fcntl, os, sys, termios\n"
            "os.setsid()\n"
            "fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
            "os.execv(sys.executable, [sys.executable, '-m', 'satsgate', 'machines'])\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", launcher],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            cwd=str(tmp_path),
        )
        os.close(slave)
        output = b""

        def _read_until(needle: bytes, timeout: float = 8.0) -> bytes:
            nonlocal output
            end = time.time() + timeout
            while time.time() < end:
                ready, _, _ = select.select([master], [], [], 0.2)
                if master in ready:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    output += chunk
                    if needle in output:
                        return output
            raise AssertionError(output.decode("utf-8", "replace"))

        _read_until(b"approve")
        os.write(master, b"a\n")
        _read_until(b"Link code")
        os.write(master, code.encode() + b"\n")
        _read_until(b"Machine name")
        os.write(master, b"\n")
        _read_until(b"[y/n]")
        _wait_until_stdin_read(proc.pid)
        # The child owns this pty as its controlling terminal, so ETX is a real Ctrl-C.
        os.write(master, b"\x03")
        deadline = time.time() + 8
        while proc.poll() is None and time.time() < deadline:
            ready, _, _ = select.select([master], [], [], 0.2)
            if master not in ready:
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:
                # The slave can close while the child is still exiting. Keep waiting.
                continue
            if chunk:
                output += chunk
        if proc.poll() is None:
            proc.send_signal(signal.SIGKILL)
            proc.wait(timeout=3)
            try:
                output += os.read(master, 8192)
            except OSError:
                pass
            raise AssertionError(output.decode("utf-8", "replace"))
        proc.wait(timeout=3)
        try:
            output += os.read(master, 8192)
        except OSError:
            pass
        text = output.decode("utf-8", "replace")
        assert "Traceback" not in text
        poll = http.post("/v1/machine-links/preview", headers={"X-Api-Key": machine_store.read_machine()["key"]}, json={"code": code})
        assert poll.status_code == 200, poll.text
    finally:
        if proc is not None and proc.poll() is None:
            proc.send_signal(signal.SIGKILL)
        if master is not None:
            os.close(master)
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=5)
        http.__exit__(None, None, None)
