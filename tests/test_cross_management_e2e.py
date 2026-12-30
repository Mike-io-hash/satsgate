"""Bidirectional cross-project management: Linux HTTP API and Windows MCP."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from satsgate import chosen, invocation
from satsgate.accountcmd import _enrich_account_projects
from satsgate.navigation import Goto, Ran
from satsgate.remote_project import _dispatch_chosen, remote_project_screen, render_remote_status
from satsgate.ui import Ui

ROOT = Path(__file__).resolve().parents[1]


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True

    def fileno(self) -> int:
        raise OSError("not a real terminal")


class _Lines:
    def __init__(self, lines: list[str]) -> None:
        self.lines = list(lines)

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        if not self.lines:
            return ""
        return self.lines.pop(0)


DIRECTIONS = (
    {
        "name": "linux-http-from-windows",
        "project": "satsgate_freight_api",
        "machine": "server_freight_API",
        "kind": "api",
        "viewer_python": "python",
        "owner_python": "python3",
        "folder": "/home/ubuntu/satsgate-freight-api",
        "price": 15,
    },
    {
        "name": "windows-mcp-from-linux",
        "project": "latam_market_mcp",
        "machine": "notebook",
        "kind": "mcp",
        "viewer_python": "python3",
        "owner_python": "python",
        "folder": r"C:\Users\joelo\latam-market-mcp",
        "price": 30,
    },
)


def _info(direction: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    info = {
        "installation_id": 7,
        "project": direction["project"],
        "machine_id": 2,
        "machine_name": direction["machine"],
        "last_seen_at": 0,
        "last_applied_revision": 2,
        "last_sync_warning": "usdc_needs_public_url",
        "project_folder": direction["folder"],
        "machine_listed": True,
        "config": {
            "schema": 1,
            "mode": "proxy",
            "kind": direction["kind"],
            "service_url": "http://127.0.0.1:3000",
            "usdc": "on",
            "routes": [{"path": "/weather" if direction["kind"] == "api" else "forecast", "price_sats": 20}],
            "default_price_sats": 20,
            "detection": "ok",
        },
        "revision": 6,
        "mode": "proxy",
        "kind": direction["kind"],
        "mode_saved": True,
        "kind_saved": True,
        "changes": [],
        "key": "sg_test_account_key_value",
        "api_url": "http://127.0.0.1:9",
        "this_machine": False,
        "uses_docker": False,
        "invocation_style": "module",
        "python_command": direction["owner_python"],
        "versions": {"satsgate": "0.19.4", "satsgate-proxy": "0.22.3"},
        "folder": None,
        "overwrote_newer": False,
    }
    info.update(overrides)
    return info


def _account_body() -> dict[str, Any]:
    return {
        "error": None,
        "scope": "account",
        "account": {"key_preview": "sg_…test", "fingerprint": "abc", "suspended": False, "alert_email": None},
        "payee_lightning_address": "pay@example.com",
        "quota": {"free_unlocks_left": 500, "resets_at": "2027-01-01T00:00:00Z"},
        "balance_sats": 0,
        "balance_msat": 0,
        "usdc": {"payee_verified": True},
        "projects": [],
        "machines": [],
        "pending_links": [],
    }


def _stub(monkeypatch: pytest.MonkeyPatch, info: dict[str, Any]) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr("satsgate.machines.maybe_register_existing", lambda *a, **k: None)
    monkeypatch.setattr("satsgate.remote_project.load_remote", lambda *a, **k: dict(info))
    monkeypatch.setattr("satsgate.remote_project.refresh_polling", lambda current, transport=None: current)
    monkeypatch.setattr("satsgate.status._collect", lambda *a, **k: _account_body())

    def fake_keyed(api_url, method, path, **kwargs):
        calls.append((method, str(path)))
        if path == "/v1/client":
            return 200, {"payee_lightning_address": "pay@example.com", "payee_evm_verified": True, "client_id": 1}
        if str(path).endswith("/config"):
            return 200, {"revision": 7, "overwrote_newer": False, "config": info["config"]}
        if str(path).startswith("/v1/projects/"):
            return 200, {"ok": True}
        if str(path).endswith("/requests") or str(path).endswith("/redetect"):
            return 200, {"ok": True, "status": "queued"}
        if path == "/v1/installations":
            return 200, {
                "installations": [
                    {
                        "id": 7,
                        "project": info["project"],
                        "machine_name": info["machine_name"],
                        "machine_id": 2,
                        "mode": "proxy",
                        "kind": info["kind"],
                        "project_folder": info["project_folder"],
                    }
                ]
            }
        return 200, {"ok": True}

    monkeypatch.setattr("satsgate.machines.keyed", fake_keyed)
    monkeypatch.setattr("satsgate.accountcmd.request", lambda *a, **k: fake_keyed(a[0] if a else "", a[1] if len(a) > 1 else "GET", a[2] if len(a) > 2 else "", **k))
    return calls


def _save_account() -> None:
    folder = Path.home() / ".satsgate"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "account.env").write_text("SATSGATE_ACCOUNT_KEY=sg_test_account_key_value\n", encoding="utf-8")


@pytest.mark.parametrize("direction", DIRECTIONS, ids=[item["name"] for item in DIRECTIONS])
def test_remote_status_price_init_fly_and_settings(monkeypatch: pytest.MonkeyPatch, direction: dict[str, Any]) -> None:
    invocation.set_style("module")
    invocation.set_python_bin(direction["viewer_python"])
    info = _info(direction)
    calls = _stub(monkeypatch, info)
    _save_account()
    try:
        ui = Ui(color=False)
        status = "\n".join(render_remote_status(ui, info, _account_body()))
        assert "Sync: prices applied · USDC waiting for a public URL (server.public_base)" in status
        assert "Saved in Satsgate" not in status
        assert f"cd {direction['folder']}" in status
        assert status.count("open a new terminal tab") == 1
        assert f"{direction['owner_python']} -m satsgate_proxy --config satsgate-proxy.yaml" in status

        from satsgate.init import _Console
        from satsgate.remote_project import _remote_init_edit

        stdout = io.StringIO()
        stderr = io.StringIO()
        answers = _Lines(["\n", "\n", "\n", "n\n", "\n"])
        console = _Console(answers, stdout, stderr, human=True, ui=Ui(color=False))
        _remote_init_edit(console, dict(info), transport=None)
        text = stdout.getvalue() + stderr.getvalue()
        assert "(Enter to keep the saved one)" in text
        assert f"Kept http://127.0.0.1:3000 for {direction['machine']}. It can only be checked on {direction['machine']}." in text
        assert "If a USDC wallet is not connected yet" not in text
        assert "server.public_base" in text
        assert "No changes." in text

        writes_before = [item for item in calls if item[0] in {"PUT", "PATCH"}]
        price_out = io.StringIO()
        console = _Console(_Lines(["\n"]), price_out, io.StringIO(), human=True, ui=Ui(color=False))
        _dispatch_chosen("price", dict(info), console, stdout=price_out, json_mode=False, transport=None)
        assert "No changes." in price_out.getvalue()
        assert [item for item in calls if item[0] in {"PUT", "PATCH"}] == writes_before
        target = "/weather" if direction["kind"] == "api" else "forecast"
        price_out = io.StringIO()
        console = _Console(_Lines([f"{target}={direction['price']}\n", "\n"]), price_out, io.StringIO(), human=True, ui=Ui(color=False))
        changed = dict(info)
        changed["config"] = dict(info["config"])
        changed["config"]["routes"] = [dict(item) for item in info["config"]["routes"]]
        _dispatch_chosen("price", changed, console, stdout=price_out, json_mode=False, transport=None)
        assert ("PUT", "/v1/installations/7/config") in calls
        redetect_out = io.StringIO()
        console = _Console(_Lines([]), redetect_out, io.StringIO(), human=True, ui=Ui(color=False))
        _dispatch_chosen("redetect", dict(info), console, stdout=redetect_out, json_mode=False, transport=None)
        assert ("POST", "/v1/installations/7/redetect") in calls
        writes_before = [item for item in calls if item[0] in {"PUT", "PATCH"}]
        console = _Console(_Lines(["\n"]), io.StringIO(), io.StringIO(), human=True, ui=Ui(color=False))
        _dispatch_chosen("service-url", dict(info), console, stdout=console.stdout, json_mode=False, transport=None)
        assert "No changes." in console.stdout.getvalue()
        console = _Console(_Lines(["\n"]), io.StringIO(), io.StringIO(), human=True, ui=Ui(color=False))
        _dispatch_chosen("rename", dict(info), console, stdout=console.stdout, json_mode=False, transport=None)
        assert "No changes." in console.stdout.getvalue()
        writes_after = [item for item in calls if item[0] in {"PUT", "PATCH"}]
        assert writes_after == writes_before

        renamed = dict(info)
        chosen.set_chosen(chosen.Chosen(project=direction["project"], machine=direction["machine"], installation_id=7, remote=True, info=renamed))
        console = _Console(_Lines(["new-name\n"]), io.StringIO(), io.StringIO(), human=True, ui=Ui(color=False))
        _dispatch_chosen("rename", renamed, console, stdout=console.stdout, json_mode=False, transport=None)
        assert chosen.current() is not None
        assert chosen.current().project == "new-name"

        fly_out = io.StringIO()
        console = _Console(_Lines(["fly\n"]), fly_out, io.StringIO(), human=True, ui=Ui(color=False))
        _dispatch_chosen("init --target fly", dict(info), console, stdout=fly_out, json_mode=False, transport=None)
        fly_text = fly_out.getvalue()
        assert "ghcr.io/mike-io-hash/satsgate-proxy:0.22.3" in fly_text
        assert "exec satsgate-proxy --config /tmp/proxy.yaml" in fly_text
        assert "python -m satsgate_proxy" not in fly_text
        assert "python3 -m satsgate_proxy" not in fly_text

        rows = _enrich_account_projects(
            [{"name": direction["project"], "modes": [], "live": False, "path": None, "usage": {}, "kind": None}],
            "http://127.0.0.1:9",
            "sg_test",
            None,
        )
        assert rows[0]["modes"] == ["proxy"]
        assert rows[0]["kind"] == direction["kind"]
    finally:
        chosen.clear()
        invocation.set_style(None)
        invocation.set_python_bin(None)


@pytest.mark.parametrize("direction", DIRECTIONS, ids=[item["name"] for item in DIRECTIONS])
def test_remote_menu_refresh_and_navigation(monkeypatch: pytest.MonkeyPatch, direction: dict[str, Any]) -> None:
    info = _info(direction, last_seen_at=10**12, last_sync_warning=None, last_applied_revision=6)
    _stub(monkeypatch, info)
    _save_account()
    stdout = _TTY()
    stderr = _TTY()
    outcome = remote_project_screen(7, stdin=_Lines(["f\n"]), stdout=stdout, stderr=stderr, api_url="http://127.0.0.1:9")
    assert isinstance(outcome, Goto)
    assert outcome.kind == "remote_project"
    text = stdout.getvalue() + stderr.getvalue()
    assert "f to refresh" in text
    chosen.clear()

    stdout = _TTY()
    stderr = _TTY()
    outcome = remote_project_screen(7, stdin=_Lines(["1\n"]), stdout=stdout, stderr=stderr, api_url="http://127.0.0.1:9")
    assert isinstance(outcome, Ran)
    chosen.clear()


def test_dashboard_f_refresh_returns_goto(monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate.status import StatusOptions, dashboard_screen

    body = _account_body()
    body["projects"] = []
    monkeypatch.setattr("satsgate.status._collect", lambda *a, **k: dict(body))
    outcome = dashboard_screen(
        StatusOptions(account_scope=True),
        stdin=_Lines(["f\n"]),
        stdout=_TTY(),
        stderr=_TTY(),
        body=body,
    )
    assert isinstance(outcome, Goto)
    assert outcome.kind == "dashboard"


def test_approve_stays_on_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    from satsgate.machinescmd import machines_screen

    monkeypatch.setattr("satsgate.machinescmd._session", lambda *a, **k: ("sg_test", {"id": 1}))
    monkeypatch.setattr(
        "satsgate.machinescmd._list_payload",
        lambda *a, **k: (200, {"ok": True, "machines": [], "pending_links": []}),
    )
    monkeypatch.setattr(
        "satsgate.machinescmd._approve_code",
        lambda *a, **k: {
            "status": "approved",
            "exit_code": 0,
            "_lines": ["✓ Approved. server_freight_API is now linked to your Satsgate account."],
        },
    )
    stdout = _TTY()
    stderr = _TTY()
    outcome = machines_screen(
        stdin=_Lines(["a\n", "PRQ-2A2\n", "m\n"]),
        stdout=stdout,
        stderr=stderr,
        api_url="http://127.0.0.1:9",
    )
    text = stdout.getvalue() + stderr.getvalue()
    assert "Approved. server_freight_API is now linked" in text
    assert "m) Return to Linked machines" in text
    assert "Choose m (Linked machines), d (Dashboard), or Enter to exit: " in stderr.getvalue()
    assert isinstance(outcome, Goto)
    assert outcome.kind == "machines"
    assert text.count("LINKED MACHINES") <= 1
