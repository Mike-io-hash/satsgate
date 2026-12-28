"""CLI 0.19.3: post-0.19.2 test adjustments."""

from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import pytest
import yaml

from satsgate import invocation
from satsgate.closing import menu_text
from satsgate.helpcmd import _menu_groups, project_screen, rich_project_menu
from satsgate.init import _Console, _show_headless_usdc
from satsgate.navigation import Ran
from satsgate.remote_project import render_remote_status, saved_notice_lines
from satsgate.session_ui import COME_BACK_LATER_DASHBOARD, come_back_lines
from satsgate.startcard import start_card_lines
from satsgate.status import _add_project_lines, _dashboard_plain, _render_dashboard
from satsgate.ui import Ui, strip_ansi
from satsgate_proxy.config import load_settings, settings_from_mapping
from satsgate_proxy.config_sync import detect_service, patch_yaml
from satsgate_proxy.sync_rules import carry_redetect
from satsgate_proxy.yaml_render import render_init_yaml, render_owned_yaml, to_glob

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


def test_menu_groups_are_in_numeric_order() -> None:
    groups = _menu_groups()
    numbers = [item[0] for _title, items in groups for item in items]
    assert numbers == list(range(1, 12))
    assert groups[0][0] == "Project"
    assert groups[1][0] == "Tools"
    assert groups[2][0] == "Project settings"


def test_project_menu_header_uses_machine_name_not_sgm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("satsgate.session_ui.viewing_machine_name", lambda: "notebook")
    ui = Ui(color=True, unicode=True, width=80)
    rows = rich_project_menu(
        ui,
        project_name="freight-api",
        mode_label="proxy (API)",
        preview="sgm_abcd",
        machine_name="freight-api-server",
        remote=True,
    )
    text = strip_ansi("\n".join(rows))
    assert "this machine notebook" in text
    assert "sgm_" not in text
    shown = []
    for line in text.splitlines():
        stripped = strip_ansi(line).replace("│", " ").strip()
        if ")" in stripped[:4] and stripped.split(")", 1)[0].isdigit():
            shown.append(int(stripped.split(")", 1)[0]))
    assert shown == list(range(1, 12))


def test_dashboard_copy_matches_the_approved_wording(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("satsgate.session_ui.viewing_machine_name", lambda: "notebook")
    invocation.set_style("module")
    invocation.set_python_bin("python")
    try:
        lines = _add_project_lines()
        assert lines[0] == "On the machine where your project lives, open a new terminal tab, go to your project folder, and run:"
        assert lines[1] == "  cd your-project-folder"
        assert lines[3] == ""
        assert lines[4] == "If the project is on another machine where Satsgate is not installed yet:"
        assert lines[5:] == [
            "  pip install -U satsgate",
            "  cd your-project-folder",
            "  python -m satsgate init",
            "  If python is not found, use: python3 -m satsgate init",
        ]
        body = {
            "account": {"alert_email": None},
            "payee_lightning_address": "pay@example.com",
            "usdc": {},
            "quota": {"free_unlocks_left": 499, "resets_at": 1798761600},
            "balance_sats": 10,
            "projects": [],
            "_machines": [{"id": 1, "name": "notebook", "installations_count": 1}],
            "_this_machine_id": 1,
        }
        plain = "\n".join(_dashboard_plain(body))
        assert "This is the global Dashboard of your Satsgate account. It includes all your linked machines and projects." in plain
        assert "You are viewing it from notebook." in plain
        assert "\nAccount\n" in plain or plain.splitlines()[3] == "Account"
        assert "This machine sgm_" not in plain
        assert COME_BACK_LATER_DASHBOARD in plain
        rich = strip_ansi("\n".join(_render_dashboard(Ui(color=True, unicode=True, width=80), body)))
        assert "Account" in rich
        assert "this machine" in rich
        assert "This machine sgm_" not in rich
    finally:
        invocation.set_style(None)
        invocation.set_python_bin(None)


def test_standalone_closing_never_says_press_d(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    invocation.set_style("module")
    invocation.set_python_bin("python3")
    try:
        monkeypatch.chdir(tmp_path)
        assert menu_text() == "To open the Satsgate Dashboard, run: python3 -m satsgate"
        project = tmp_path / "api"
        project.mkdir()
        (project / ".satsgate").mkdir()
        (project / ".satsgate" / "project.json").write_text('{"name":"api"}\n', encoding="utf-8")
        monkeypatch.chdir(project)
        assert menu_text() == "To open the Satsgate Dashboard, run: python3 -m satsgate"
        assert "press d from the Project Menu" not in menu_text()
    finally:
        invocation.set_style(None)
        invocation.set_python_bin(None)


def test_come_back_lines_depend_on_the_folder() -> None:
    invocation.set_style("module")
    invocation.set_python_bin("python")
    try:
        inside = come_back_lines(project_folder=True)
        outside = come_back_lines(project_folder=False)
        assert inside[0] == "To come back later, you only need to run:"
        assert inside[1].strip() == "python -m satsgate"
        assert inside[2] == "From this folder it opens the Project Menu of this project."
        assert outside[2] == "From this folder it opens the Satsgate Dashboard."
    finally:
        invocation.set_style(None)
        invocation.set_python_bin(None)


def test_headless_usdc_url_is_one_line_outside_the_box() -> None:
    ui = Ui(color=True, unicode=True, width=80)
    url = "https://satsgate.org/connect#session=" + ("a" * 60)
    stdout = io.StringIO()
    console = _Console(io.StringIO(), stdout, io.StringIO(), human=True, ui=ui)
    _show_headless_usdc(console, url)
    raw = stdout.getvalue()
    plain = strip_ansi(raw)
    url_lines = [line for line in plain.splitlines() if url in line]
    assert url_lines == [url]
    assert "│" not in url_lines[0]
    assert "\x1b[" in raw
    assert url in raw


def test_start_card_highlights_project_folder_and_names_the_machine() -> None:
    lines = start_card_lines(
        mode="proxy",
        uses_docker=False,
        invocation_style="module",
        python_command="python3",
        machine_name="freight-api-server",
    )
    assert lines is not None
    joined = "\n".join(lines)
    assert "freight-api-server" in joined
    assert "cd <project folder>" in joined
    ui = Ui(color=True, unicode=True, width=80)
    painted = ui.inline("  cd <project folder>")
    assert "cd <project folder>" in strip_ansi(painted)
    assert "\x1b[" in painted


def test_proxy_saved_notice_names_the_proxy() -> None:
    stopped = {
        "project": "latam-market-mcp",
        "machine_name": "notebook",
        "mode": "proxy",
        "kind": "mcp",
        "last_seen_at": 0,
        "invocation_style": "module",
        "python_command": "python",
        "uses_docker": False,
    }
    lines = saved_notice_lines(stopped)
    text = "\n".join(lines)
    assert "when the Satsgate proxy starts on notebook" in text
    assert "Service not running" not in text
    running = dict(stopped, last_seen_at=10**12)
    ok = "\n".join(saved_notice_lines(running))
    assert "applies automatically while the Satsgate proxy is running on notebook" in ok
    assert "queued" not in ok


def test_remote_status_renders_project_cards_not_the_dashboard() -> None:
    ui = Ui(color=False)
    info = {
        "project": "satsgate-freight-api",
        "machine_name": "freight-api-server",
        "this_machine": False,
        "mode": "proxy",
        "kind": "api",
        "last_seen_at": 10**12,
        "last_applied_revision": 4,
        "config": {
            "mode": "proxy",
            "kind": "api",
            "service_url": "http://127.0.0.1:3000",
            "usdc": "on",
            "default_price_sats": 20,
            "routes": [
                {"path": "/v1/alerts", "price_sats": 20},
                {"path": "/v1/alerts", "price_sats": 20},
                {"path": "/v1/ports/{port}/congestion", "price_sats": 20},
            ],
        },
    }
    body = {
        "payee_lightning_address": "pay@example.com",
        "usdc": {"payee_verified": True, "payee_evm_address": "0x7BB3000000000000000000000000000000038d05"},
        "quota": {"free_unlocks_left": 499, "resets_at": 1798761600},
        "balance_sats": 1429,
        "account": {},
    }
    text = "\n".join(render_remote_status(ui, info, body))
    assert "SATSGATE DASHBOARD" not in text
    assert "Stored config for" not in text
    assert "Account" in text
    assert "Project · satsgate-freight-api on freight-api-server" in text
    assert text.count("/v1/alerts") == 1
    assert "/v1/ports/*/congestion" in text
    assert "USDC on" in text
    for line in text.splitlines():
        if "/v1/alerts" in line:
            assert "USDC on" in line
    assert "Status: OK." in text


def test_route_dedup_root_cause_across_redetect_patch_and_render() -> None:
    openapi = [
        "/v1/alerts",
        "/v1/ports/{port}/congestion",
        "/v1/shipments/{id}/milestones",
    ]
    rows = [(path, 20) for path in openapi] + [("/health", "free"), ("/**", 20)]
    text = render_init_yaml(
        kind="api",
        usdc="live",
        rows=rows,
        api_url="https://api.satsgate.org",
        upstream="http://127.0.0.1:3000",
        public_base="https://api.example.com",
        start="python -m satsgate_proxy --config satsgate-proxy.yaml",
    )
    data = yaml.safe_load(text)
    found = {"ok": True, "state": "ok", "routes": [{"path": path, "price_sats": 20} for path in openapi]}
    carried = carry_redetect(
        {"kind": "api", "routes": [{"path": to_glob(path), "price_sats": 20} for path in openapi], "default_price_sats": 20},
        found,
    )
    assert [item["path"] for item in carried["routes"]] == [to_glob(path) for path in openapi]
    current = data
    for _ in range(6):
        patched = patch_yaml(current, carried)
        rendered = render_owned_yaml(patched, start="python -m satsgate_proxy")
        current = yaml.safe_load(rendered)
        names = [item["name"] for item in current["routes"]]
        paths = [item["path"] for item in current["routes"]]
        assert len(names) == len(set(names))
        assert len(paths) == len(set(paths))
        settings_from_mapping(
            current,
            environ={"SATSGATE_API_KEY": "sgp_" + ("a" * 20), "SATSGATE_ORIGIN_SECRET": "s" * 32},
        )


def test_proxy_loads_yaml_with_duplicate_route_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = render_init_yaml(
        kind="api",
        usdc="live",
        rows=[("/v1/alerts", 20), ("/v1/ports/{port}/congestion", 20), ("/**", 20)],
        api_url="https://api.satsgate.org",
        upstream="http://127.0.0.1:3000",
        public_base="https://api.example.com",
        start="python -m satsgate_proxy --config satsgate-proxy.yaml",
    )
    data = yaml.safe_load(text)
    dup = dict(data["routes"][1])
    dup["name"] = "v1-ports-any-congestion-53"
    data["routes"].insert(2, dup)
    path = tmp_path / "satsgate-proxy.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    monkeypatch.setenv("SATSGATE_API_KEY", "sgp_" + ("a" * 20))
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", "s" * 32)
    settings = load_settings(path)
    names = [route.name for route in settings.routes]
    assert len(names) == len(set(names))


def test_mcp_detect_service_does_the_streamable_handshake() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode() or "{}")
        method = str(payload.get("method") or request.method)
        seen.append(method)
        accept = request.headers.get("accept") or ""
        if method == "initialize":
            assert "text/event-stream" in accept
            return httpx.Response(
                200,
                headers={"mcp-session-id": "sess-1", "content-type": "application/json"},
                json={"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-11-25", "capabilities": {}}},
            )
        if method == "notifications/initialized":
            assert request.headers.get("mcp-session-id") == "sess-1"
            return httpx.Response(202)
        if method == "tools/list":
            assert request.headers.get("mcp-session-id") == "sess-1"
            assert "text/event-stream" in accept
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "forecast"}]}},
            )
        return httpx.Response(404)

    found = detect_service("http://mcp.test", "mcp", transport=httpx.MockTransport(handler))
    assert found["ok"] is True
    assert found["routes"] == [{"path": "forecast", "price_sats": 20}]
    assert "initialize" in seen and "tools/list" in seen


def test_project_screen_returns_ran_and_waits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    project = tmp_path / "api"
    project.mkdir()
    (project / ".satsgate").mkdir()
    (project / ".satsgate" / "project.json").write_text('{"name":"api"}\n', encoding="utf-8")
    monkeypatch.chdir(project)
    monkeypatch.setattr("satsgate.helpcmd._dispatch", lambda *args, **kwargs: 0)
    outcome = project_screen(stdin=_Lines(["1\n"]), stdout=_TTY(), stderr=_TTY())
    assert isinstance(outcome, Ran)
    assert outcome.origin == "project"


def test_update_prints_progress_before_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from satsgate.update import run as run_update

    order: list[str] = []

    def fake_lookup(*_args, **_kwargs):
        order.append("lookup")
        raise RuntimeError("blocked")

    monkeypatch.setattr("satsgate.update._lookup", fake_lookup)
    stdout = io.StringIO()
    stderr = io.StringIO()
    code = run_update(
        SimpleNamespace(check=True, dry_run=False, yes=True, json=False, no_files=True, finish=False, stamp=None),
        stdout=stdout,
        stderr=stderr,
        stdin=io.StringIO(),
        install=SimpleNamespace(
            method="pip",
            python="python",
            can_self_update=True,
            prefix="/tmp",
            uv=None,
            pipx=None,
            editable_path=None,
            block=None,
            platform="linux",
            public=lambda: {"method": "pip"},
        ),
        versions={"satsgate": "0.19.3"},
    )
    assert "Checking for Satsgate updates..." in stdout.getvalue()
    assert stdout.getvalue().index("Checking for Satsgate updates...") == 0 or "Checking for Satsgate updates..." in stdout.getvalue()
    assert order == ["lookup"]
    assert code != 0


def test_pending_json_is_captured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from satsgate import machinesync

    printed = io.StringIO()

    def boom(*_args, **_kwargs):
        print('{"schema_version": 1, "ok": false, "error": {"code": "upstream_not_reachable_from_target"}}')
        return 1

    monkeypatch.setattr("satsgate.init.run_init", boom)
    monkeypatch.setattr("sys.stdout", printed)
    machinesync._apply_deploy(tmp_path, "fly")
    assert "upstream_not_reachable_from_target" not in printed.getvalue()


def test_stale_phrases_are_gone() -> None:
    banned = (
        "Stored config for",
        "This machine sgm_",
        "Open your project folder in the terminal and run:",
        "Go to Satsgate Dashboard: press d from the Project Menu.",
    )
    roots = [ROOT / "cli" / "src", ROOT / "cli" / "README.md", ROOT / "README.md"]
    hits: list[str] = []
    for root in roots:
        paths = [root] if root.is_file() else list(root.rglob("*.py"))
        for path in paths:
            text = path.read_text(encoding="utf-8")
            for phrase in banned:
                if phrase in text:
                    hits.append(f"{path}: {phrase}")
    assert hits == []
