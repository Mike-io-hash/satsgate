"""Regression tests for PR #114 correction round 1."""

from __future__ import annotations

import io
import json
from pathlib import Path

from satsgate import account_store, chosen, keylabel
from satsgate.accountcmd import AccountOptions, _location_card_lines, run_account
from satsgate.chosen import Chosen, set_chosen
from satsgate.helpcmd import _project_menu_rows
from satsgate.keylabel import rejected_message
from satsgate.projectcmd import ProjectOptions, run_project
from satsgate.trial import _pending_path
from satsgate.usdccmd import _connected_lines

ROOT = Path(__file__).resolve().parents[1]


def test_location_card_uses_saved_prefix_and_both_when_unknown() -> None:
    known = "\n".join(
        _location_card_lines(
            {
                "account_env_machine": "laptop",
                "account_env_path": "/home/alice/.satsgate",
                "invocation_style": "module",
                "python_command": "python3",
            }
        )
    )
    assert "python3 -m satsgate account rotate-key" in known
    assert "uvx satsgate account rotate-key" not in known

    unknown = "\n".join(
        _location_card_lines(
            {"account_env_machine": "laptop", "account_env_path": "C:\\Users\\alice\\.satsgate"}
        )
    )
    assert "With uvx:" in unknown
    assert "With pip (use python3 if python is not found):" in unknown
    assert "uvx satsgate account rotate-key" in unknown
    assert "python -m satsgate account rotate-key" in unknown


def test_landing_python_note_is_inside_html() -> None:
    text = (ROOT / "web" / "landing" / "template.html").read_text(encoding="utf-8")
    assert text.rstrip().endswith("</html>")
    assert "If <code>python</code> is not found, use <code>python3</code> on macOS and Linux, or <code>py</code> on Windows." in text
    assert "</html>\n\nIf" not in text
    main = text.split("<main>", 1)[1].split("</main>", 1)[0]
    assert "<code>python3</code>" in main


def test_project_status_without_name_asks_for_the_project(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(account_store, "user_dir", lambda: tmp_path / ".satsgate")
    (tmp_path / ".satsgate").mkdir()
    account_store.write_account_key("sg_" + ("a" * 40))
    stdout = io.StringIO()
    code = run_project(
        ProjectOptions(action="status", json_mode=True, cwd=tmp_path),
        stdout=stdout,
        stderr=io.StringIO(),
        stdin=io.StringIO(),
    )
    body = json.loads(stdout.getvalue())
    assert code == 2
    assert "Dashboard" in body["error"]["message"]
    assert "not a Satsgate project" not in body["error"]["message"]


def test_usdc_copy_points_at_the_project_menu() -> None:
    lines = _connected_lines({"payee_evm_verified": True, "payee_evm_address": "0x" + "ab" * 20})
    joined = "\n".join(lines)
    assert "Project Menu" in joined
    assert "option 2" in joined
    assert "open that project's folder" not in joined


def test_rejected_machine_key_is_not_called_an_account_key() -> None:
    assert rejected_message("sgm_example", saved=True) == "This machine's key was rejected."
    assert "account.env" not in rejected_message("sgm_example")
    assert keylabel.rejected_message("sg_example", saved=True) == "The saved account key was rejected."


def test_try_pending_path_uses_user_dir_when_cwd_is_another_project(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(account_store, "user_dir", lambda: tmp_path / ".satsgate")
    project_a = tmp_path / "project-a"
    project_b = tmp_path / "project-b"
    for folder, name in ((project_a, "alpha"), (project_b, "beta")):
        (folder / ".satsgate").mkdir(parents=True)
        account_store.write_project(folder, {"name": name, "id": 1, "modes": ["proxy"]})
    set_chosen(Chosen(project="beta", folder=project_b, remote=False))
    try:
        path = _pending_path(project_a)
        assert path == tmp_path / ".satsgate" / "try.json"
        assert not (project_a / ".satsgate" / "try.json").exists()
    finally:
        chosen.clear()


def test_remote_redetect_row_uses_chosen_service_url(tmp_path, monkeypatch) -> None:
    project_a = tmp_path / "project-a"
    (project_a / ".satsgate").mkdir(parents=True)
    account_store.write_project(project_a, {"name": "alpha", "modes": ["proxy"]})
    (project_a / "satsgate-proxy.yaml").write_text("service_url: http://localhost:8000\n", encoding="utf-8")
    monkeypatch.chdir(project_a)
    rows = dict(
        _project_menu_rows(
            {
                "kind": "api",
                "config": {"service_url": "http://localhost:9000"},
            }
        )
    )
    assert "[http://localhost:9000]" in rows["redetect"]
    assert "localhost:8000" not in rows["redetect"]


def test_install_pip_stays_machine_parseable() -> None:
    source = (ROOT / "app" / "referrals.py").read_text(encoding="utf-8")
    assert 'return f"pip install -U satsgate && python -m satsgate init --ref {code}"' in source
    assert "def install_pip_human" in source
    assert "install_pip_human(code)" in source
    referral = (ROOT / "cli" / "src" / "satsgate" / "referral.py").read_text(encoding="utf-8")
    assert "If python is not found, use python3 on macOS and Linux, or py on Windows." in referral


def test_account_rotate_on_linked_machine_uses_new_key(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(account_store, "user_dir", lambda: home / ".satsgate")
    (home / ".satsgate").mkdir()
    from satsgate import machine_store

    machine_store.write_machine(
        key="sgm_" + ("b" * 40),
        machine_id=2,
        public_id="pub",
        name="office",
        machine_ref="office-0123456789abcdef",
    )
    seen: list[str] = []

    def fake_request(api_url, method, path, *, key=None, transport=None, json_body=None):
        seen.append(f"{method} {path} {key}")
        if path == "/v1/machines/self/rotate-key":
            return 200, {"machine_key": "sgm_" + ("c" * 40)}
        if path == "/v1/client":
            return 200, {"account_env_machine": "laptop", "account_env_path": "/home/alice/.satsgate"}
        if path == "/v1/machines":
            return 200, {
                "machines": [
                    {"name": "laptop", "invocation_style": "module", "python_command": "python3"},
                ]
            }
        return 404, {}

    monkeypatch.setattr("satsgate.accountcmd.request", fake_request)
    stdout = io.StringIO()
    code = run_account(
        AccountOptions(action="rotate-key", yes=True, json_mode=True),
        stdout=stdout,
        stderr=io.StringIO(),
        stdin=io.StringIO(),
    )
    body = json.loads(stdout.getvalue())
    assert code == 0
    assert body["account_env_machine"] == "laptop"
    assert body["account_env_path"] == "/home/alice/.satsgate"
    assert any(item.startswith("GET /v1/client sgm_" + ("c" * 40)) for item in seen)
    assert not any(item.startswith("GET /v1/client sgm_" + ("b" * 40)) for item in seen)


def test_sg_sync_backfills_account_env_location(tmp_path) -> None:
    from fastapi.testclient import TestClient
    from test_x402 import _load_app

    module = _load_app(tmp_path, SATSGATE_SITE_SECRET_KEY="11" * 32, SATSGATE_FREE_QUOTA="500")
    http = TestClient(module.app)
    http.__enter__()
    try:
        key = http.post("/v1/accounts", json={}).json()["api_key"]
        synced = http.post(
            "/v1/machines/self/sync",
            headers={"X-Api-Key": key},
            json={"account_env_machine": "laptop", "account_env_path": "/home/alice/.satsgate"},
        )
        assert synced.status_code == 200, synced.text
        client = http.get("/v1/client", headers={"X-Api-Key": key}).json()
        assert client["account_env_machine"] == "laptop"
        assert client["account_env_path"] == "/home/alice/.satsgate"
        assert "sg_" not in str(client)
    finally:
        http.__exit__(None, None, None)
    del module


def test_linked_home_init_does_not_offer_mkdir(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(account_store, "user_dir", lambda: home / ".satsgate")
    (home / ".satsgate").mkdir()
    from satsgate.machine_store import write_machine
    from satsgate.init import InitOptions, run_init

    write_machine(
        key="sgm_" + ("d" * 40),
        machine_id=3,
        public_id="pub",
        name="office",
        machine_ref="office-0123456789abcdef",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()
    code = run_init(InitOptions(json_mode=True, cwd=home), stdout=stdout, stderr=stderr, stdin=io.StringIO())
    body = json.loads(stdout.getvalue())
    assert code == 2
    assert "mkdir" not in json.dumps(body)
    assert "Your Satsgate account is saved here" not in json.dumps(body)
    assert "project folder" in body["error"]["message"]


def test_remote_version_does_not_print_local_versions() -> None:
    from satsgate.init import _Console
    from satsgate.remote_project import _dispatch_chosen
    from satsgate.ui import Ui

    stdout = io.StringIO()
    stderr = io.StringIO()
    console = _Console(io.StringIO(), stdout, stderr, human=False, ui=Ui.for_streams(stdout, stderr, human=False))
    _dispatch_chosen(
        "--version",
        {"this_machine": False, "machine_name": "laptop", "versions": None, "project": "freight-api"},
        console,
        stdout=stdout,
        json_mode=False,
        transport=None,
    )
    text = stdout.getvalue() + stderr.getvalue()
    assert "laptop has not reported its installed Satsgate versions yet." in text
    assert "satsgate 0.19.2" not in text


def test_remote_deploy_preview_prints_generated_files() -> None:
    from satsgate.init import _Console
    from satsgate.remote_project import _print_deploy_preview
    from satsgate.ui import Ui

    stdout = io.StringIO()
    stderr = io.StringIO()
    console = _Console(io.StringIO(), stdout, stderr, human=False, ui=Ui.for_streams(stdout, stderr, human=False))
    info = {"project": "freight-api", "machine_name": "laptop", "folder": None, "mode": "proxy", "kind": "api", "config": {}}
    _print_deploy_preview(console, info, "fly")
    fly = stdout.getvalue() + stderr.getvalue()
    assert "--- fly.toml ---" in fly
    assert "freight-api" in fly
    assert "Deployment is run in the freight-api folder on laptop." in fly
    stdout = io.StringIO()
    stderr = io.StringIO()
    console = _Console(io.StringIO(), stdout, stderr, human=False, ui=Ui.for_streams(stdout, stderr, human=False))
    _print_deploy_preview(console, info, "cloudflare")
    cf = stdout.getvalue() + stderr.getvalue()
    assert "--- wrangler.jsonc ---" in cf
    assert "--- src/worker.py ---" in cf


def test_rename_json_error_is_structured(monkeypatch) -> None:
    from satsgate.renamecmd import RenameOptions, run_rename

    def boom(*_args, **_kwargs):
        raise RuntimeError("nope")

    monkeypatch.setattr("satsgate.remote_project.load_target_installation", boom)
    stdout = io.StringIO()
    code = run_rename(RenameOptions(name="new-name", json_mode=True), stdout=stdout, stderr=io.StringIO(), stdin=io.StringIO())
    body = json.loads(stdout.getvalue())
    assert code == 3
    assert body["error"]["message"] == "nope"


def test_project_create_outside_folder_does_not_write_env(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(account_store, "user_dir", lambda: home / ".satsgate")
    (home / ".satsgate").mkdir()
    account_store.write_account_key("sg_" + ("e" * 40))

    def fake_request(api_url, method, path, *, key=None, transport=None, json_body=None):
        return 200, {"api_key": "sgp_" + ("f" * 40), "project": {"id": 9, "name": "freight-api"}}

    monkeypatch.setattr("satsgate.projectcmd.request", fake_request)
    stdout = io.StringIO()
    code = run_project(
        ProjectOptions(action="create", name="freight-api", write_env=True, json_mode=True, cwd=home),
        stdout=stdout,
        stderr=io.StringIO(),
        stdin=io.StringIO(),
    )
    body = json.loads(stdout.getvalue())
    assert code == 3
    assert body["error"]["code"] == "folder_needed"
    assert not (home / ".env").exists()
    assert not (home / ".satsgate" / "project.env").exists()
