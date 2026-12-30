"""PR 3: live config sync, redetect, discovery, 20-sat default, and retest fixes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from satsgate.catalog import DEFAULT_SATS
from satsgate.closing import menu_text
from satsgate.helpcmd import PROJECT_MENU_ROWS, payload
from satsgate.invocation import set_style
from satsgate.machines import SAVED_REMOTE, SAVED_REMOTE_ONLINE, applied_on_machine, remote_saved_notice
from satsgate.trial import TryOptions
from satsgate_proxy.core_client import _powered_by_block
from satsgate_gate.core_client import _powered_by
from satsgate_sdk.prices import PriceList


ROOT = Path(__file__).resolve().parents[1]


def test_default_price_is_20_and_try_stays_10() -> None:
    assert DEFAULT_SATS == 20
    assert TryOptions().sats == 10


def test_project_menu_has_redetect_and_help_json_lists_it() -> None:
    names = [name for name, _summary in PROJECT_MENU_ROWS]
    assert names[5] == "redetect"
    assert names[6:] == ["update", "try", "--version", "service-url", "rename"]
    commands = [item["name"] for item in payload()["commands"]]
    assert "redetect" in commands


def test_applied_on_machine_covers_live_modes() -> None:
    for mode in ("proxy", "protect", "sdk", "gate"):
        assert applied_on_machine(mode) is True
    assert "applies automatically while the service is running" in remote_saved_notice(
        "prod-server", "proxy", online=True, last_applied_revision=3
    )
    assert remote_saved_notice("prod-server", "proxy", online=True, last_applied_revision=None) == SAVED_REMOTE.format(
        machine="prod-server"
    )
    assert remote_saved_notice("prod-server", "proxy", online=False, last_applied_revision=3) == SAVED_REMOTE.format(
        machine="prod-server"
    )
    assert remote_saved_notice("prod-server", "gate", online=True) == SAVED_REMOTE_ONLINE.format(machine="prod-server")
    assert remote_saved_notice("prod-server", "gate", online=False) == SAVED_REMOTE.format(machine="prod-server")
    assert remote_saved_notice("prod-server", "proxy", online=True, last_applied_revision=3, this_machine=True) is None
    assert SAVED_REMOTE_ONLINE.format(machine="prod-server").startswith("Saved in Satsgate.")


def test_dashboard_card_inside_and_outside_a_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    set_style("uvx")
    try:
        monkeypatch.chdir(tmp_path)
        assert menu_text() == "To open the Satsgate Dashboard, run: uvx satsgate"
        project = tmp_path / "freight-api"
        project.mkdir()
        (project / ".satsgate").mkdir()
        (project / ".satsgate" / "project.json").write_text('{"name": "freight-api"}\n', encoding="utf-8")
        monkeypatch.chdir(project)
        text = menu_text()
        assert "From this project folder, uvx satsgate opens this project's Menu" in text
        assert "cd ~" in text
    finally:
        set_style(None)


def test_price_list_load_without_key_starts_no_thread(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SATSGATE_API_KEY", raising=False)
    path = tmp_path / "satsgate-prices.json"
    path.write_text(json.dumps({"version": 1, "kind": "api", "default_sats": 20, "prices": {"/weather": 15}}), encoding="utf-8")
    table = PriceList.load(path, sync=False)
    try:
        assert table.lookup("GET", "/weather") is not None
        assert table.lookup("GET", "/weather").sats == 15
        assert getattr(table, "_sync", None) is None
    finally:
        table.close()


def test_powered_by_forwards_new_fields_and_keeps_old_blocks() -> None:
    old = {
        "name": "Satsgate",
        "url": "https://satsgate.org/?ref=ref-7KQ2M9",
        "install": "uvx satsgate init --ref ref-7KQ2M9",
        "install_pip": "pip install -U satsgate && python -m satsgate init --ref ref-7KQ2M9",
    }
    new = {
        **old,
        "run_in": "Run in your project folder, on your own computer or on the server where your project lives. Agents: add --json.",
        "referral_bonus": "Installing with this --ref command adds matching prepaid service credit on your first paid top-up within 180 days, up to 10,000 sats. Referral credit is not money.",
        "agent_docs": "https://satsgate.org/llms.txt",
    }
    assert _powered_by_block(old) == old
    assert _powered_by(old) == old
    assert _powered_by_block(new)["agent_docs"] == "https://satsgate.org/llms.txt"
    assert _powered_by(new)["run_in"].startswith("Run in your project folder")
    bad = {**new, "agent_docs": "http://satsgate.org/llms.txt"}
    assert "agent_docs" not in _powered_by_block(bad)


def test_stale_strings_are_gone() -> None:
    banned = (
        "No example routes are written.",
        "Run in your project folder.",
        "USDC needs a connected wallet. Run satsgate init --usdc to get the connect link.",
    )
    skip = {".git", "CHANGELOG.md"}
    for path in ROOT.rglob("*"):
        if not path.is_file() or any(part in skip or part.startswith(".") for part in path.parts):
            continue
        if path.suffix not in {".py", ".md", ".html", ".txt"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for phrase in banned:
            if path.name in {"test_pr3_live_config.py", "test_pr3_acceptance.py"}:
                continue
            assert phrase not in text, f"{phrase} in {path}"


def test_pending_helpers_and_project_name_prompt() -> None:
    from satsgate.init import _pending_detection_state

    assert _pending_detection_state("the connection was refused") == "pending_unreachable"
    assert _pending_detection_state("HTTP 404") == "pending_no_listing"
    source = (ROOT / "cli" / "src" / "satsgate" / "init.py").read_text(encoding="utf-8")
    assert "Project name [{slug}] (Enter to keep the folder name):" in source
    assert "Change the Lightning Address {old}? [y/N]" in source
    assert "Where does your service run?" in source
