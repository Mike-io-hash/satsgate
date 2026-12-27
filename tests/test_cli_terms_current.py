"""status --accept-terms can move an account that already charges onto the current terms.

init and try keep today's meaning: --accept-terms accepts only when nothing is accepted yet.
A 2026-12-05 acceptance that still counts is never replaced unless status is asked.
"""

from __future__ import annotations

from account_home import account_env

import importlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from init_harness import invoke
from try_harness import Buf, Core, Health, StatusBound, run as run_try
from try_harness import status as status_cmd

from satsgate.status import StatusOptions, run_status

OLD = "2026-12-05"
NEW = "2026-12-10"
ENV = {
    "SATSGATE_TERMS_VERSION": NEW,
    "SATSGATE_TERMS_MIN_VERSION": OLD,
    "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01",
    "SATSGATE_REFERRALS": "1",
}
LINE = "Referral credit needs the newer terms. Accept them: uvx satsgate status --accept-terms"


def _core(tmp_path: Path, **extra: str) -> Core:
    env = dict(ENV)
    env.update(extra)
    root = tmp_path / "core"
    root.mkdir(exist_ok=True)
    return Core(root, terms_env=env)


def _account(core: Core, root: Path) -> str:
    opened = core.http.post("/v1/accounts", json={})
    assert opened.status_code == 201, opened.text
    key = opened.json()["api_key"]
    client_id = int(core.http.get("/v1/client", headers={"X-Api-Key": key}).json()["client_id"])
    created = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())
    with sqlite3.connect(core.module.config.DB_PATH) as conn:
        conn.execute("UPDATE clients SET created_at = ? WHERE id = ?", (created, client_id))
    importlib.import_module("app.terms").record(client_id, OLD, via="api")
    from account_home import save_account

    save_account(key, root)
    return key


def _posts(core: Core) -> list[dict]:
    found = []
    for request in core.transport.requests:
        if request.method == "POST" and request.url.path == "/v1/client/terms":
            found.append(json.loads(request.content))
    return found


def _status(root: Path, core: Core, *, human: bool = False, accept: bool = False):
    stdout = Buf(tty=human)
    code = run_status(
        StatusOptions(api_url="http://127.0.0.1:9", json_mode=not human, cwd=root, accept_terms=accept),
        transport=StatusBound(core.transport, Health(False)),
        stdin=Buf(),
        stdout=stdout,
        stderr=Buf(),
    )
    return code, stdout.text()


def test_status_accept_terms_records_the_current_version(tmp_path: Path) -> None:
    core = _core(tmp_path)
    root = tmp_path / "shop"
    root.mkdir()
    try:
        _account(core, root)
        core.transport.requests.clear()
        _code, text = _status(root, core, human=True, accept=True)
        assert _posts(core) == [{"accept_terms": NEW}]
        assert "Terms accepted (version 2026-12-10)." in text
        _coded, raw = _status(root, core, accept=True)
        body = json.loads(raw)
        assert body["terms"]["current_version"] == NEW
        assert body["terms"]["current_accepted"] is True
        assert "referral_needs_terms" in body["terms"]
    finally:
        core.close()


def test_status_without_the_flag_records_nothing_and_mentions_the_current_terms(tmp_path: Path) -> None:
    core = _core(tmp_path)
    root = tmp_path / "shop"
    root.mkdir()
    try:
        _account(core, root)
        core.transport.requests.clear()
        _code, text = _status(root, core, human=True, accept=False)
        assert _posts(core) == []
        assert LINE in text
        assert "Terms accepted (version 2026-12-10)." not in text
        core.module.config.REFERRALS = False
        _code, quiet = _status(root, core, human=True, accept=False)
        assert LINE not in quiet
    finally:
        core.module.config.REFERRALS = True
        core.close()


def test_without_min_the_terms_object_stays_the_old_shape(tmp_path: Path) -> None:
    core = _core(tmp_path, SATSGATE_TERMS_MIN_VERSION="", SATSGATE_REFERRALS="0")
    root = tmp_path / "shop"
    root.mkdir()
    try:
        opened = core.http.post("/v1/accounts", json={})
        key = opened.json()["api_key"]
        (root / ".satsgate").mkdir()
        account_env().parent.mkdir(parents=True, exist_ok=True)
        account_env().write_text(f"SATSGATE_ACCOUNT_KEY={key}\n", encoding="utf-8")
        from account_home import save_account

        save_account(key, root)
        _code, body, out, err = status_cmd(root, core, accept_terms=True)
        assert body is not None, out + err
        assert set(body["terms"]) == {"version", "accepted", "can_charge", "grace_until", "next_step"}
        assert body["terms"]["version"] == NEW
        assert body["terms"]["accepted"] is True
    finally:
        core.close()


def test_init_and_try_do_not_upgrade_an_account_that_already_charges(tmp_path: Path) -> None:
    core = _core(tmp_path)
    root = tmp_path / "shop"
    root.mkdir()
    try:
        _account(core, root)
        core.transport.requests.clear()
        code, _body, out, err = invoke(
            root,
            core.transport,
            accept_terms=True,
            path="/paid/**",
            framework="none",
            mode="proxy",
        )
        assert code == 0, out + err
        assert all(item.get("accept_terms") != NEW for item in _posts(core))
        try_root = tmp_path / "trial"
        try_root.mkdir()
        _account(core, try_root)
        machine = Path.home() / ".satsgate" / "machine.env"
        if machine.exists():
            machine.unlink()
        core.transport.requests.clear()
        tcode, _tbody, tout, terr = run_try(try_root, core, accept_terms=True, no_wait=True)
        assert tcode == 0, tout + terr
        assert all(item.get("accept_terms") != NEW for item in _posts(core))
    finally:
        core.close()


def test_gate_new_site_needs_the_current_terms(tmp_path: Path) -> None:
    """Decision 3 (CLI only): a new site on the hosted gate needs the current version, and only with --accept-terms."""
    core = _core(tmp_path)
    root = tmp_path / "shop"
    root.mkdir()
    try:
        _account(core, root)
        args = dict(
            mode="gate",
            public_url="https://shop.example.com",
            site="my-shop",
            framework="none",
            prices=[("/weather", 15)],
            lightning_address="merchant@pay.example",
        )
        code, body, out, err = invoke(root, core.transport, accept_terms=False, **args)
        assert code == 0, out + err
        assert body["status"] == "terms_required"
        action = next(item for item in body["action_required"] if item["reason"] == "terms_not_accepted")
        assert action["command"] == (
            "satsgate init --json --mode gate --public-url https://shop.example.com --site my-shop --api-url http://127.0.0.1:9 "
            "--lightning-address merchant@pay.example --price /weather=15 --accept-terms"
        )
        assert f"version {NEW}" in action["detail"] and f"version {OLD}" in action["detail"]
        site_posts = [r for r in core.transport.requests if r.method == "POST" and r.url.path == "/v1/sites"]
        assert site_posts == []
        assert _posts(core) == []
        core.transport.requests.clear()
        code, body, out, err = invoke(root, core.transport, accept_terms=True, **args)
        assert code in {0, 3}, out + err
        site_posts = [r for r in core.transport.requests if r.method == "POST" and r.url.path == "/v1/sites"]
        assert len(site_posts) == 1 and json.loads(site_posts[0].content)["accept_terms"] == NEW
        assert _posts(core) == []  # recorded by the core with the site, never through /v1/client/terms
    finally:
        core.close()


def test_a_person_is_not_asked_about_the_current_terms(tmp_path: Path) -> None:
    core = _core(tmp_path)
    root = tmp_path / "shop"
    root.mkdir()

    class _Stdin:
        def isatty(self) -> bool:
            return True

        def readline(self) -> str:
            raise AssertionError("status asked a question")

    try:
        _account(core, root)
        stdout = Buf(tty=True)
        run_status(
            StatusOptions(api_url="http://127.0.0.1:9", json_mode=False, cwd=root, accept_terms=False),
            transport=StatusBound(core.transport, Health(False)),
            stdin=_Stdin(),
            stdout=stdout,
            stderr=Buf(),
        )
        assert "Accept the Satsgate terms" not in stdout.text()
        assert "Terms accepted (version 2026-12-10)." not in stdout.text()
    finally:
        core.close()


def test_new_account_accepts_the_version_it_is_shown(tmp_path: Path) -> None:
    core = _core(tmp_path, SATSGATE_REFERRALS="0")
    root = tmp_path / "shop"
    root.mkdir()
    try:
        code, body, out, err = invoke(root, core.transport, accept_terms=True, path="/paid/**", framework="none")
        assert code == 0, out + err
        assert body["terms"]["accepted"] is True
        assert body["terms"]["version"] == NEW
        assert _posts(core) == [{"accept_terms": NEW}]
    finally:
        core.close()


def test_only_terms_record_and_the_guarded_gate_update_send_a_version() -> None:
    root = Path(__file__).resolve().parents[1] / "cli" / "src" / "satsgate"
    posters = []
    senders = []
    for path in sorted(root.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "/v1/client/terms" in text:
            posters.append(path.name)
        if 'body["accept_terms"]' in text or "accept_terms=accepted" in text:
            senders.append(path.name)
    assert posters == ["terms.py"]
    assert senders == ["gate.py"]
    gate = (root / "gate.py").read_text(encoding="utf-8")
    assert "accept_terms=None" in gate
    assert "accept_terms=accepted" in gate
    assert "accept_terms=new_terms" in gate  # a new site, only after a yes or --accept-terms
    assert "terms_current_version" not in gate
