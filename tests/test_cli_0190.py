"""CLI 0.19.0: machine keys, link codes, global Dashboard, and headless USDC."""

from __future__ import annotations

import io
import json
import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from account_home import save_account
from init_harness import ADDRESS, Closed, RecordingSync, Scripted, invoke, options
from satsgate import account_store, machine_store
from satsgate.browser import has_local_browser
from satsgate.helpcmd import PROJECT_MENU_ROWS, payload, run_help
from satsgate.init import run_init
from satsgate.machinescmd import MachinesOptions, run_machines
from satsgate.status import StatusOptions, _dashboard_plain, run_status
from satsgate.ui import Ui, strip_ansi
from test_x402 import _load_app


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def _core(tmp_path: Path, **env: str):
    env.setdefault("SATSGATE_SITE_SECRET_KEY", "11" * 32)
    env.setdefault("SATSGATE_FREE_QUOTA", "500")
    module = _load_app(tmp_path, **env)
    http = TestClient(module.app)
    http.__enter__()
    return module, http, RecordingSync(http)


def test_machine_env_permissions_symlink_and_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    machine_store.write_machine(
        key="sgm_machine_key_value_xxxx",
        machine_id=7,
        public_id="mch_public",
        name="notebook",
        machine_ref="notebook-0123456789abcdef",
    )
    path = machine_store.machine_path()
    assert path.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    save_account("sg_account_key_value_xxxx")
    assert machine_store.read_session_key() == "sgm_machine_key_value_xxxx"
    override = tmp_path / "override.env"
    override.write_text("SATSGATE_ACCOUNT_KEY=sg_override_key_value\n", encoding="utf-8")
    monkeypatch.setenv("SATSGATE_ACCOUNT_FILE", str(override))
    assert machine_store.read_session_key() == "sg_override_key_value"
    with pytest.raises(account_store.AccountFileReadOnly):
        machine_store.write_machine(
            key="sgm_other",
            machine_id=1,
            public_id="x",
            name="n",
            machine_ref="notebook-0123456789abcdef",
        )
    monkeypatch.delenv("SATSGATE_ACCOUNT_FILE")
    path.unlink()
    target = tmp_path / "real.env"
    target.write_text("SATSGATE_MACHINE_KEY=sgm_symlink\n", encoding="utf-8")
    path.symlink_to(target)
    with pytest.raises(Exception) as caught:
        machine_store.read_machine()
    assert "symlink" in str(caught.value).lower() or getattr(caught.value, "code", "") == "symlink_refused"


def test_existing_account_registers_machine_and_reissues_installation_key(tmp_path: Path) -> None:
    module, http, transport = _core(tmp_path)
    try:
        work = tmp_path / "freight-api"
        work.mkdir()
        code, body, _out, err = invoke(work, transport, accept_terms=True, usdc="off")
        assert code == 0, err or body
        assert account_store.read_account_key().startswith("sg_")
        saved = machine_store.read_machine()
        assert saved is not None and str(saved["key"]).startswith("sgm_")
        listed = http.get("/v1/machines", headers={"X-Api-Key": saved["key"]})
        assert listed.status_code == 200
        assert listed.json()["machines"]
        again = invoke(work, transport, accept_terms=True, usdc="off", new_account=False)
        assert again[0] == 0
        assert machine_store.read_machine()["key"] == saved["key"]
    finally:
        http.__exit__(None, None, None)
        del module


def test_init_json_on_new_machine_returns_link_pending_without_creating_account(tmp_path: Path) -> None:
    module, http, transport = _core(tmp_path)
    try:
        work = tmp_path / "fresh-api"
        work.mkdir()
        code, body, out, err = invoke(
            work,
            transport,
            new_account=False,
            lightning_address=ADDRESS,
            accept_terms=True,
            usdc="off",
        )
        assert code == 0, err or out
        assert body["status"] == "link_pending"
        assert body["link"]["code"]
        assert "m) machines" in body["link"]["approve_at"]
        assert body["action_required"][0]["reason"] == "machine_link_pending"
        assert account_store.read_account_key() is None
        assert machine_store.read_pending_link() is not None
        pending_path = machine_store.pending_link_path()
        if os.name != "nt":
            assert stat.S_IMODE(pending_path.stat().st_mode) == 0o600
    finally:
        http.__exit__(None, None, None)
        del module


def test_init_json_resumes_after_approval_and_new_account_flag_creates_account(tmp_path: Path) -> None:
    module, http, transport = _core(tmp_path)
    try:
        first = tmp_path / "notebook-api"
        first.mkdir()
        code, body, _out, err = invoke(first, transport, accept_terms=True, usdc="off")
        assert code == 0, err or body
        account = account_store.read_account_key()
        machine = machine_store.read_machine()
        second = tmp_path / "server-api"
        second.mkdir()
        # Pretend this is a new machine: drop local keys, keep the account only on the core.
        machine_store.machine_path().unlink()
        account_store.account_path().unlink()
        pending_code, pending, _o, _e = invoke(
            second, transport, new_account=False, lightning_address="server@pay.example", accept_terms=True, usdc="off"
        )
        assert pending_code == 0 and pending["status"] == "link_pending"
        link_code = pending["link"]["code"]
        preview = http.post(
            "/v1/machine-links/preview",
            headers={"X-Api-Key": machine["key"]},
            json={"code": link_code},
        )
        assert preview.status_code == 200, preview.text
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
        assert machine_store.read_machine()["name"] == "srv-fletes"
        third = tmp_path / "other-api"
        third.mkdir()
        machine_store.machine_path().unlink()
        created = invoke(third, transport, new_account=True, lightning_address="other@pay.example", accept_terms=True, usdc="off")
        assert created[0] == 0, created[3] or created[1]
        assert account_store.read_account_key()
        assert account_store.read_account_key() != account
    finally:
        http.__exit__(None, None, None)
        del module


def test_human_init_strict_yn_and_link_card(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module, http, transport = _core(tmp_path)
    try:
        work = tmp_path / "human-api"
        work.mkdir()
        from init_harness import Bound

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
                mode="proxy",
            ),
            transport=Bound(transport),
            stdin=Scripted(["\n", "maybe\n", "n\n", "\n", "\n", "\n"], tty=True),
            stdout=stdout,
            stderr=stderr,
        )
        text = stdout.getvalue() + stderr.getvalue()
        assert "Please answer y or n." in text
        assert "Do you already have a Satsgate account on another machine? [y/n]" in text
        assert code == 0, text
    finally:
        http.__exit__(None, None, None)
        del module


def test_dashboard_lists_machines_and_opens_remote_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    save_account("sg_test_account_key_value")
    body = {
        "error": None,
        "scope": "account",
        "account": {"key_preview": "sgm_…test", "alert_email": "owner@example.com", "alert_email_status": "confirmed"},
        "payee_lightning_address": "merchant@pay.example",
        "balance_msat": 1_400_000,
        "balance_sats": 1400,
        "quota": {"free_unlocks_left": 420, "resets_at": "2027-01-01T00:00:00Z"},
        "usdc": {"payee_verified": True, "payee_flagged": False, "payee_evm_address": "0xA3B0123456789064ae"},
        "projects": [
            {
                "name": "mcp-quotes",
                "modes": ["proxy"],
                "kind": "mcp",
                "path": None,
                "usage": {"free_unlocks": 0, "paid_unlocks": 0},
                "installation_id": 9,
                "remote": True,
                "on_machine": "srv-fletes",
            }
        ],
        "_panel_rows": [
            {
                "name": "mcp-quotes",
                "modes": ["proxy"],
                "kind": "mcp",
                "path": None,
                "usage": {"free_unlocks": 0, "paid_unlocks": 0},
                "installation_id": 9,
                "remote": True,
                "on_machine": "srv-fletes",
            }
        ],
        "_machines": [
            {"id": 1, "name": "notebook", "installations_count": 1, "last_seen_at": None},
            {"id": 2, "name": "srv-fletes", "installations_count": 2, "last_seen_at": 1},
        ],
        "_pending_links": [{"code": "K7P-4QD"}],
        "_this_machine_id": 1,
        "exit_code": 0,
    }
    plain = "\n".join(_dashboard_plain(body))
    assert "Machines" in plain
    assert "notebook · this machine · 1 project" in plain
    assert "on srv-fletes" in plain
    assert "! 1 machine waiting for approval — press m" in plain
    assert "m) machines  Manage linked machines or approve a link code" in plain
    monkeypatch.setattr("satsgate.status._collect", lambda *args, **kwargs: dict(body))
    seen: list[int] = []

    def fake_remote(installation_id, **kwargs):
        seen.append(int(installation_id))
        from satsgate.navigation import Exit

        return Exit(0)

    monkeypatch.setattr("satsgate.remote_project.remote_project_screen", fake_remote)
    code = run_status(StatusOptions(), stdout=_TTY(), stderr=_TTY(), stdin=_TTY("1\n"))
    assert code == 0
    assert seen == [9]


def test_machines_cli_json_and_human_errors(tmp_path: Path) -> None:
    module, http, transport = _core(tmp_path)
    try:
        work = tmp_path / "cli-api"
        work.mkdir()
        code, body, _out, err = invoke(work, transport, accept_terms=True, usdc="off")
        assert code == 0, err or body
        stdout = io.StringIO()
        listed = run_machines(
            MachinesOptions(json_mode=True, api_url="http://127.0.0.1:9"),
            transport=transport,
            stdout=stdout,
            stderr=io.StringIO(),
            stdin=Closed(),
        )
        assert listed == 0
        payload_json = json.loads(stdout.getvalue())
        assert payload_json["status"] == "ok"
        assert payload_json["machines"]
        missing = io.StringIO()
        denied = run_machines(
            MachinesOptions(action="approve", target="K7P-4QD", yes=True, json_mode=True, api_url="http://127.0.0.1:9"),
            transport=transport,
            stdout=missing,
            stderr=io.StringIO(),
            stdin=Closed(),
        )
        assert denied == 3
        error = json.loads(missing.getvalue())
        assert error["error"]["message"] == "No machine is waiting with that code. Check the code shown on the new machine."
    finally:
        http.__exit__(None, None, None)
        del module


def test_account_rotate_machine_key(tmp_path: Path) -> None:
    module, http, transport = _core(tmp_path)
    try:
        work = tmp_path / "rotate-api"
        work.mkdir()
        code, body, _out, err = invoke(work, transport, accept_terms=True, usdc="off")
        assert code == 0, err or body
        old = machine_store.read_machine()["key"]
        from satsgate.accountcmd import AccountOptions, run_account

        stdout = io.StringIO()
        rotated = run_account(
            AccountOptions(action="rotate-key", yes=True, json_mode=True, api_url="http://127.0.0.1:9"),
            transport=transport,
            stdout=stdout,
            stderr=io.StringIO(),
            stdin=Closed(),
        )
        assert rotated == 0, stdout.getvalue()
        from satsgate.account_store import read_account_key

        # This machine has account.env, so rotate-key rotates the global sg_ key.
        assert read_account_key() is not None
        assert read_account_key().startswith("sg_")
        assert machine_store.read_machine()["key"] == old
    finally:
        http.__exit__(None, None, None)
        del module


def test_help_lists_machines_and_project_menu_has_redetect() -> None:
    names = [entry["name"] for entry in payload()["commands"]]
    assert "machines" in names
    joined = " ".join(name for name, _summary in PROJECT_MENU_ROWS)
    assert "redetect" in joined
    stdout = io.StringIO()
    run_help(stdout=stdout, stderr=io.StringIO())
    assert "machines" in stdout.getvalue()


def test_ui_highlights_link_codes_and_json_has_no_ansi() -> None:
    ui = Ui(color=True, unicode=True, width=80)
    painted = ui.inline("Code: K7P-4QD")
    assert "K7P-4QD" in strip_ansi(painted)
    assert "\x1b[" in painted
    plain = Ui(color=False)
    assert "\x1b[" not in "\n".join(plain.card("Link this machine", ["Code: K7P-4QD"], tone="orange"))
    body = payload()
    dumped = json.dumps(body)
    assert "\x1b[" not in dumped


def test_headless_browser_detects_ssh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSH_CONNECTION", "1 2 3 4")
    assert has_local_browser() is False
    monkeypatch.delenv("SSH_CONNECTION")
    monkeypatch.setenv("SSH_TTY", "/dev/pts/0")
    assert has_local_browser() is False


def test_init_closing_card_where_service_runs(tmp_path: Path) -> None:
    module, http, transport = _core(tmp_path)
    try:
        work = tmp_path / "close-api"
        work.mkdir()
        code, _body, out, err = invoke(
            work,
            transport,
            json_mode=False,
            lightning_address=ADDRESS,
            accept_terms=True,
            usdc="off",
            kind="api",
            mode="proxy",
            stdout_tty=True,
            stdin=Scripted(["\n", "\n", "\n"], tty=True),
        )
        text = out + err
        assert code == 0, text
        assert "Where your service runs" in text or "On this machine: start the proxy here." in text
        assert "On another server: run init in the project folder on that server." in text
        assert "satsgate-proxy.yaml and .env" not in text
        body = invoke(work, transport, accept_terms=True, usdc="off", new_account=False)[1]
        assert "machine" in body
        assert "installation_id" in body or body.get("machine")
        assert "key_scope" in body
    finally:
        http.__exit__(None, None, None)
        del module
