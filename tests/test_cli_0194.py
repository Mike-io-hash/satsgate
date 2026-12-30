"""CLI 0.19.4: post-0.19.3 test adjustments."""

from __future__ import annotations

from pathlib import Path

import pytest

from satsgate import invocation
from satsgate.closing import menu_text, next_card_lines
from satsgate.remote_project import render_remote_status, stopped_status_lines
from satsgate.session_ui import come_back_later_dashboard
from satsgate.startcard import start_card_text
from satsgate.status import _add_project_lines, _dashboard_plain, _render_dashboard
from satsgate.ui import Ui, strip_ansi

ORANGE = "\x1b[1;38;5;208m"
CYAN = "\x1b[1;36m"
YELLOW = "\x1b[1;33m"


def _body() -> dict:
    return {
        "account": {"alert_email": None},
        "payee_lightning_address": "pay@example.com",
        "usdc": {},
        "quota": {"free_unlocks_left": 499, "resets_at": 1798761600},
        "balance_sats": 10,
        "projects": [],
        "_machines": [{"id": 1, "name": "notebook", "installations_count": 1}],
        "_this_machine_id": 1,
    }


@pytest.mark.parametrize("python_bin", ["python", "python3"])
def test_r1_d208_block_stays_python_then_python3(monkeypatch: pytest.MonkeyPatch, python_bin: str) -> None:
    monkeypatch.setattr("satsgate.session_ui.viewing_machine_name", lambda: "notebook")
    invocation.set_style("module")
    invocation.set_python_bin(python_bin)
    try:
        lines = _add_project_lines()
        assert lines[2] == f"  {python_bin} -m satsgate init"
        assert lines[5:] == [
            "  pip install -U satsgate",
            "  cd your-project-folder",
            "  python -m satsgate init",
            "  If python is not found, use: python3 -m satsgate init",
        ]
        rich = strip_ansi("\n".join(_render_dashboard(Ui(color=True, unicode=True, width=80), _body())))
        assert "python -m satsgate init" in rich
        assert "If python is not found, use: python3 -m satsgate init" in rich
        painted = "\n".join(_render_dashboard(Ui(color=True, unicode=True, width=80), _body()))
        assert ORANGE in painted
    finally:
        invocation.set_style(None)
        invocation.set_python_bin(None)


@pytest.mark.parametrize(
    ("style", "python_bin", "prefix"),
    [("module", "python", "python -m satsgate"), ("module", "python3", "python3 -m satsgate"), ("uvx", "python", "uvx satsgate")],
)
def test_r2_come_back_sentence_is_orange(style: str, python_bin: str, prefix: str) -> None:
    invocation.set_style(style)
    invocation.set_python_bin(python_bin)
    try:
        sentence = come_back_later_dashboard()
        assert sentence == f"To come back later, open a terminal and run {prefix}."
        ui = Ui(color=True, unicode=True, width=80)
        painted = ui.paint("orange", sentence)
        assert painted.startswith(ORANGE)
        assert prefix in strip_ansi(painted)
        plain = "\n".join(_dashboard_plain(_body()))
        assert sentence in plain
        assert "\x1b[" not in plain
        rich = "\n".join(_render_dashboard(ui, _body()))
        assert f"{ORANGE}{sentence}\x1b[0m" in rich
    finally:
        invocation.set_style(None)
        invocation.set_python_bin(None)


def test_r5_next_card_inside_project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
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
        lines = next_card_lines()
        ui = Ui(color=True, unicode=True, width=80)
        rows = ui.card("Next", lines, tone="orange")
        text = strip_ansi("\n".join(rows))
        assert "Next" in text
        inside = [strip_ansi(row) for row in rows]
        top = next(i for i, row in enumerate(inside) if "Next" in row)
        bottom = next(i for i, row in enumerate(inside) if row.startswith("╰") or row.startswith("+"))
        body = "\n".join(inside[top + 1 : bottom])
        assert "python3 -m satsgate" in body
        assert "cd ~" in body
        painted = "\n".join(rows)
        assert f"{ORANGE}python3 -m satsgate\x1b[0m" in painted
        assert f"{ORANGE}d\x1b[0m" in painted
        assert f"{ORANGE}cd ~\x1b[0m" in painted
        assert f"{ORANGE}python3 -m satsgate\x1b[0m" in painted.split("cd ~", 1)[1]
    finally:
        invocation.set_style(None)
        invocation.set_python_bin(None)


def test_r8_dashboard_refresh_card() -> None:
    plain = "\n".join(_dashboard_plain(_body()))
    assert "Dashboard actions" in plain
    assert "f) refresh   Reload machines and projects from Satsgate" in plain
    ui = Ui(color=True, unicode=True, width=80)
    rich = "\n".join(_render_dashboard(ui, _body()))
    visible = strip_ansi(rich)
    assert "Dashboard actions" in visible
    for key in ("m)", "t)", "e)", "r)", "u)", "a)", "s)", "c)", "f)"):
        assert f"{ORANGE}{key}\x1b[0m" in rich
        assert key in visible


def test_r9_stopped_status_uses_real_folder() -> None:
    info = {
        "project": "satsgate_freight_api",
        "machine_name": "server_freight_API",
        "mode": "proxy",
        "kind": "api",
        "last_seen_at": 0,
        "revision": 6,
        "last_applied_revision": 2,
        "last_sync_warning": "usdc_needs_public_url",
        "invocation_style": "module",
        "python_command": "python3",
        "uses_docker": False,
        "project_folder": "/home/ubuntu/satsgate-freight-api",
        "this_machine": False,
        "config": {
            "mode": "proxy",
            "kind": "api",
            "service_url": "http://127.0.0.1:3000",
            "usdc": "on",
            "default_price_sats": 15,
            "routes": [],
        },
    }
    lines = stopped_status_lines(info)
    text = "\n".join(lines)
    assert "Saved in Satsgate" not in text
    assert "cd /home/ubuntu/satsgate-freight-api" in text
    assert text.count("open a new terminal tab") == 1
    ui = Ui(color=True, unicode=True, width=80)
    body = {
        "payee_lightning_address": "pay@example.com",
        "usdc": {},
        "quota": {"free_unlocks_left": 499, "resets_at": 1798761600},
        "balance_sats": 10,
        "account": {},
    }
    rendered = "\n".join(render_remote_status(ui, info, body))
    visible = strip_ansi(rendered)
    assert "Sync: prices applied · USDC waiting for a public URL" in visible
    assert "(server.public_base)" in visible
    assert YELLOW in rendered
    assert "Applied revision:" not in visible
    card = ui.card("! Proxy not running", lines, tone="yellow")
    painted = "\n".join(card)
    assert f"{CYAN}cd /home/ubuntu/satsgate-freight-api\x1b[0m" in painted
    assert f"{CYAN}python3 -m satsgate_proxy --config satsgate-proxy.yaml\x1b[0m" in painted


def test_r10_rotate_key_is_fully_orange() -> None:
    ui = Ui(color=True, unicode=True, width=80)
    for command in (
        "python -m satsgate account rotate-key",
        "python3 -m satsgate account rotate-key",
        "uvx satsgate account rotate-key",
    ):
        painted = ui.inline(command, accent="orange")
        assert strip_ansi(painted) == command
        assert f"{ORANGE}{command}\x1b[0m" in painted


def test_r15_update_wrap_aligns_at_80_cols() -> None:
    ui = Ui(color=True, unicode=True, width=80)
    line = "  u) update    Update Satsgate on this machine (to update another machine, open a project menu on that machine)"
    rows = ui.card("Account actions", [line], tone="orange")
    visible = [strip_ansi(row) for row in rows]
    continuation = next(row for row in visible if "open a project menu on that machine" in row)
    inner = continuation.split("│", 1)[1]
    assert inner.startswith(" " * 16)
    assert inner[16:].startswith("open a project menu")


def test_h1_docs_and_compose(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    anywhere = (root / "docs" / "deploy-anywhere.md").read_text(encoding="utf-8")
    assert "## Without Docker (systemd)" in anywhere
    assert "WorkingDirectory=/path/to/your-project-folder" in anywhere
    assert "ghcr.io/mike-io-hash/satsgate-proxy:0.22.3" in anywhere
    assert "0.21.2" not in anywhere
    readme = (root / "cli" / "README.md").read_text(encoding="utf-8")
    assert "docker compose -f docker-compose.satsgate.yml up -d" in readme
    from satsgate.init import render_compose

    text = render_compose(tmp_path / "satsgate-proxy.yaml", tmp_path)
    assert "restart: unless-stopped" in text
    legacy = render_compose(tmp_path / "satsgate-proxy.yaml", tmp_path, include_restart=False)
    assert "restart:" not in legacy


def test_b2_usdc_note_respects_off_and_first_enable() -> None:
    from satsgate.remote_project import _usdc_public_url_note

    note = (
        "Note: Lightning prices apply right away. USDC on the proxy also needs "
        "server.public_base (your public HTTPS URL) in satsgate-proxy.yaml."
    )
    assert (
        _usdc_public_url_note(
            {
                "mode": "proxy",
                "config": {"usdc": "off"},
                "last_sync_warning": "usdc_needs_public_url",
            }
        )
        is None
    )
    assert (
        _usdc_public_url_note(
            {
                "mode": "proxy",
                "config": {"usdc": "on"},
                "last_applied_revision": 2,
                "revision": 3,
                "last_sync_warning": None,
            }
        )
        == note
    )


def test_m1_d208_plain_output_is_not_localized() -> None:
    import io

    from satsgate.init import _Console
    from satsgate.status import _emit_plain_lines

    invocation.set_style("module")
    invocation.set_python_bin("python3")
    try:
        raw = io.StringIO()
        stdout = invocation.wrap(raw)
        console = _Console(io.StringIO(), stdout, io.StringIO(), human=True, ui=Ui(color=False))
        _emit_plain_lines(console, _dashboard_plain(_body()))
        text = raw.getvalue()
        assert "  python -m satsgate init\n" in text
        assert "  If python is not found, use: python3 -m satsgate init\n" in text
        assert "  python3 -m satsgate init\n" in text
    finally:
        invocation.set_style(None)
        invocation.set_python_bin(None)


def test_b3_place_file_updates_legacy_compose_and_protects_edits(tmp_path: Path) -> None:
    import io

    from satsgate.init import _Console, _Run, _place_file, render_compose

    yaml_path = tmp_path / "satsgate-proxy.yaml"
    yaml_path.write_text("routes: []\n", encoding="utf-8")
    compose = tmp_path / "docker-compose.satsgate.yml"
    legacy = render_compose(yaml_path, tmp_path, include_restart=False).replace(
        "ghcr.io/mike-io-hash/satsgate-proxy:0.22.3",
        "ghcr.io/mike-io-hash/satsgate-proxy:0.22.2",
    )
    compose.write_text(legacy, encoding="utf-8")
    run = _Run()
    console = _Console(io.StringIO(), io.StringIO(), io.StringIO(), human=False)
    placed = _place_file(
        run,
        tmp_path,
        compose,
        console,
        render_compose(yaml_path, tmp_path),
        step="write_compose",
        allow_update_from=render_compose(yaml_path, tmp_path, include_restart=False),
    )
    assert placed == compose
    assert run.files["docker-compose.satsgate.yml"] == "updated"
    updated = compose.read_text(encoding="utf-8")
    assert "0.22.3" in updated
    assert "restart: unless-stopped" in updated

    edited = updated.replace("127.0.0.1:8080:8080", "127.0.0.1:9090:8080")
    compose.write_text(edited, encoding="utf-8")
    run = _Run()
    placed = _place_file(
        run,
        tmp_path,
        compose,
        console,
        render_compose(yaml_path, tmp_path),
        step="write_compose",
        allow_update_from=render_compose(yaml_path, tmp_path, include_restart=False),
    )
    assert placed is None
    assert run.error is not None
    assert run.error.get("code") == "file_exists"
    assert compose.read_text(encoding="utf-8") == edited


def test_start_card_falls_back_without_folder() -> None:
    lines = start_card_text(
        {
            "mode": "proxy",
            "uses_docker": False,
            "invocation_style": "module",
            "python_command": "python",
            "machine_name": "notebook",
        }
    )
    assert lines is not None
    assert "  cd <project folder>" in lines
