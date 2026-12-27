"""PR #114 correction round 2: project rotate-key --machine and queued prompt."""

from __future__ import annotations

import io
import json
import time

from satsgate import account_store, chosen
from satsgate.__main__ import run

INSTALLATIONS = [
    {
        "id": 11,
        "project": "my-api",
        "machine_id": 1,
        "machine_name": "laptop",
        "last_seen_at": int(time.time()),
        "mode": "proxy",
        "kind": "api",
    },
    {
        "id": 12,
        "project": "my-api",
        "machine_id": 2,
        "machine_name": "prod-1",
        "last_seen_at": int(time.time()),
        "mode": "proxy",
        "kind": "api",
    },
]


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def _account() -> None:
    account_store.write_account_key("sg_" + ("a" * 40))


def _fake_request(api_url, method, path, *, key=None, transport=None, json_body=None):
    del api_url, key, transport
    if method == "GET" and path == "/v1/installations":
        return 200, {"installations": INSTALLATIONS}
    if method == "GET" and path.startswith("/v1/installations/") and path.endswith("/config"):
        return 200, {"config": {"mode": "proxy", "kind": "api", "service_url": "http://127.0.0.1:3000"}}
    if method == "GET" and path.startswith("/v1/installations/") and path.endswith("/changes"):
        return 200, {"changes": []}
    if method == "GET" and path.startswith("/v1/machines/"):
        machine_id = int(path.rsplit("/", 1)[1])
        name = "prod-1" if machine_id == 2 else "laptop"
        return 200, {"id": machine_id, "name": name, "installations": INSTALLATIONS}
    if method == "POST" and path.endswith("/requests"):
        assert json_body == {"kind": "rotate_key", "no_files": False, "deploy_target": None}
        return 200, {"ok": True}
    if method == "POST" and path.endswith("/rotate-key"):
        return 200, {"api_key": "sgp_" + ("b" * 40)}
    return 404, {"error": "not_found"}


def _patch_http(monkeypatch) -> None:
    monkeypatch.setattr("satsgate.machines.request", _fake_request)
    monkeypatch.setattr("satsgate.projectcmd.request", _fake_request)


def test_rotate_key_machine_flag_queues_the_named_installation(tmp_path, monkeypatch, capsys) -> None:
    _account()
    _patch_http(monkeypatch)
    work = tmp_path / "away"
    work.mkdir()
    monkeypatch.chdir(work)
    chosen.clear()
    code = run(["project", "rotate-key", "my-api", "--machine", "prod-1", "--yes", "--json"])
    body = json.loads(capsys.readouterr().out)
    assert code == 0
    assert body.get("status") != "machine_needed"
    assert body.get("queued") is True
    assert body.get("machine") == "prod-1"
    assert body.get("project") == "my-api"

    chosen.clear()
    code = run(["project", "rotate-key", "my-api", "--machine=prod-1", "--yes", "--json"])
    body = json.loads(capsys.readouterr().out)
    assert code == 0
    assert body.get("status") != "machine_needed"
    assert body.get("queued") is True
    assert body.get("machine") == "prod-1"


def test_rotate_key_without_machine_lists_matching_machines(tmp_path, monkeypatch, capsys) -> None:
    _account()
    _patch_http(monkeypatch)
    work = tmp_path / "away"
    work.mkdir()
    monkeypatch.chdir(work)
    chosen.clear()
    code = run(["project", "rotate-key", "my-api", "--yes", "--json"])
    body = json.loads(capsys.readouterr().out)
    assert code == 2
    assert body["status"] == "machine_needed" or body["error"]["code"] == "machine_needed"
    listed = body.get("machines") or []
    text = json.dumps(body)
    assert "laptop" in text
    assert "prod-1" in text
    if listed:
        assert "laptop" in listed
        assert "prod-1" in listed


def test_rotate_key_prompt_depends_on_the_current_folder(tmp_path, monkeypatch) -> None:
    _account()
    _patch_http(monkeypatch)
    away = tmp_path / "away"
    away.mkdir()
    monkeypatch.chdir(away)
    stdin = _TTY("n\n")
    stdout = _TTY()
    stderr = _TTY()
    monkeypatch.setattr("sys.stdin", stdin)
    monkeypatch.setattr("sys.stdout", stdout)
    monkeypatch.setattr("sys.stderr", stderr)
    chosen.clear()
    code = run(["project", "rotate-key", "my-api"])
    prompt = stdout.getvalue() + stderr.getvalue()
    assert code == 0
    assert "The old key will stop working immediately." not in prompt
    assert "The rotation will be queued for the chosen installation." in prompt
    assert "Stopped. Nothing was changed." in prompt

    project = tmp_path / "my-api"
    (project / ".satsgate").mkdir(parents=True)
    account_store.write_project(project, {"name": "my-api", "id": 9, "modes": ["proxy"]})
    account_store.register_project("my-api", project)
    monkeypatch.chdir(project)
    stdin = _TTY("n\n")
    stdout = _TTY()
    stderr = _TTY()
    monkeypatch.setattr("sys.stdin", stdin)
    monkeypatch.setattr("sys.stdout", stdout)
    monkeypatch.setattr("sys.stderr", stderr)
    chosen.clear()
    code = run(["project", "rotate-key", "my-api"])
    prompt = stdout.getvalue() + stderr.getvalue()
    assert code == 0
    assert "The old key will stop working immediately." in prompt
    assert "The rotation will be queued for the chosen installation." not in prompt
