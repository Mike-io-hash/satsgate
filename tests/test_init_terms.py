"""Terms acceptance in `satsgate init`, `satsgate try`, and `satsgate status` (satsgate 0.5.2).

The core decides who may charge. The CLI reads the account's terms fields, asks a person once,
records `--accept-terms` for an agent, and never asks or records anything when the server does not ask.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from init_harness import invoke
from try_harness import Answers, Core, run, status

V = "2020-01-01"
OPEN = {"SATSGATE_TERMS_VERSION": V, "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01"}
OVER = {"SATSGATE_TERMS_VERSION": V, "SATSGATE_TERMS_GRACE_UNTIL": "2020-01-15"}
HOW = f'Run satsgate status --accept-terms, or POST /v1/client/terms with {{"accept_terms": "{V}"}}. See https://satsgate.org/terms'
NEW_TEXT = f"This account cannot charge buyers until you accept the Satsgate terms (version {V}). {HOW}"
GRACE_TEXT = f"Accept the Satsgate terms (version {V}) by the end of 2099-01-01 UTC to keep charging. {HOW}"
PAUSED_TEXT = (
    f"Charging is paused until you accept the Satsgate terms (version {V}). It turns back on as soon as you accept. {HOW}"
)
QUESTION = f"Accept the Satsgate terms (version {V})? [y/N]"


@pytest.fixture(autouse=True)
def _free_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")
    # The core loader writes os.environ. Start each test with terms off and restore afterwards.
    monkeypatch.setenv("SATSGATE_TERMS_VERSION", "")
    monkeypatch.setenv("SATSGATE_TERMS_GRACE_UNTIL", "")


def _core(tmp_path: Path, env: dict[str, str]) -> Core:
    root = tmp_path / "core"
    root.mkdir(exist_ok=True)
    return Core(root, terms_env=env)


def _work(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir(exist_ok=True)
    return path


def _accept_posts(core: Core) -> list:
    return [r for r in core.transport.requests if r.method == "POST" and r.url.path == "/v1/client/terms"]


def _probe_calls(core: Core) -> list:
    return [r for r in core.transport.requests if r.url.path.startswith("/v1/paywall/status/") or r.url.path == "/v1/paywall/challenge"]


def _rows(core: Core) -> list[tuple[str, str]]:
    path = core.module.config.DB_PATH
    with sqlite3.connect(path) as conn:
        return [(r[0], r[1]) for r in conn.execute("SELECT terms_version, via FROM terms_acceptances")]


def _make_existing(core: Core) -> None:
    with sqlite3.connect(core.module.config.DB_PATH) as conn:
        conn.execute("UPDATE clients SET created_at = 1500000000")


def test_server_that_does_not_ask_changes_nothing(tmp_path: Path) -> None:
    core = _core(tmp_path, {})
    try:
        code, body, out, err = invoke(_work(tmp_path), core.transport, path="/paid/**")
        assert code == 0, out + err
        assert body["status"] == "ready"
        assert body["terms"] is None
        code, sbody, out, err = status(_work(tmp_path), core)
        assert sbody["terms"] is None
        assert _accept_posts(core) == []
    finally:
        core.close()


def test_agent_init_without_accept_terms_ends_terms_required_and_skips_the_402(tmp_path: Path) -> None:
    core = _core(tmp_path, OPEN)
    try:
        code, body, out, err = invoke(_work(tmp_path), core.transport, path="/paid/**")
        assert code == 0, out + err
        assert body["status"] == "terms_required"
        assert body["terms"] == {
            "version": V,
            "accepted": False,
            "can_charge": False,
            "grace_until": None,
            "next_step": NEW_TEXT,
        }
        assert body["next_steps"][0] == NEW_TEXT
        assert _probe_calls(core) == []
        assert _accept_posts(core) == []
        assert _rows(core) == []
    finally:
        core.close()


def test_agent_init_with_accept_terms_records_and_runs_the_402(tmp_path: Path) -> None:
    core = _core(tmp_path, OPEN)
    try:
        code, body, out, err = invoke(_work(tmp_path), core.transport, path="/paid/**", accept_terms=True)
        assert code == 0, out + err
        assert body["status"] == "ready"
        assert body["terms"]["accepted"] is True and body["terms"]["can_charge"] is True
        assert body["terms"]["next_step"] is None
        assert len(_accept_posts(core)) == 1
        assert _rows(core) == [(V, "api")]
        assert _probe_calls(core) != []
    finally:
        core.close()


def test_person_is_asked_once_and_records_only_on_yes(tmp_path: Path) -> None:
    from satsgate import terms as terms_flow

    info = {
        "terms_version": V,
        "terms_accepted": False,
        "terms_can_charge": False,
        "terms_grace_until": None,
        "terms_next_step": NEW_TEXT,
        "terms_url": "https://satsgate.org/terms",
    }
    core = _core(tmp_path, OPEN)
    try:
        key = core.http.post("/v1/accounts").json()["api_key"]
        said: list[str] = []
        asked: list[str] = []

        def ask_no(prompt: str) -> str:
            asked.append(prompt)
            return "\n"

        view = terms_flow.settle(
            info, api_url="http://127.0.0.1:9", key=key, transport=core.transport, accept=False, ask=ask_no, say=said.append
        )
        assert asked == [QUESTION + " "]
        assert said[0].startswith("Terms: By accepting, you declare")
        assert said[1] == "Read the terms: https://satsgate.org/terms"
        assert view["accepted"] is False and view["next_step"] == NEW_TEXT
        assert _rows(core) == []

        said.clear()
        view = terms_flow.settle(
            info, api_url="http://127.0.0.1:9", key=key, transport=core.transport, accept=False, ask=lambda _p: "y\n", say=said.append
        )
        assert view["accepted"] is True and view["can_charge"] is True
        assert said[-1] == f"Terms accepted (version {V})."
        assert _rows(core) == [(V, "api")]

        # Already accepted: no question, no second row.
        asked.clear()
        accepted_info = {**info, "terms_accepted": True, "terms_can_charge": True, "terms_next_step": None}
        terms_flow.settle(
            accepted_info, api_url="http://127.0.0.1:9", key=key, transport=core.transport, accept=False, ask=asked.append, say=said.append
        )
        assert asked == []
    finally:
        core.close()


def test_existing_account_in_grace_still_runs_the_402_and_shows_the_date(tmp_path: Path) -> None:
    core = _core(tmp_path, OPEN)
    try:
        work = _work(tmp_path)
        code, body, out, err = invoke(work, core.transport, path="/paid/**", accept_terms=True)
        assert code == 0
        _make_existing(core)
        with sqlite3.connect(core.module.config.DB_PATH) as conn:
            conn.execute("DELETE FROM terms_acceptances")
        code, sbody, out, err = status(work, core)
        assert sbody["terms"] == {
            "version": V,
            "accepted": False,
            "can_charge": True,
            "grace_until": "2099-01-01",
            "next_step": GRACE_TEXT,
        }
        assert sbody["next_steps"][0] == GRACE_TEXT
        assert "terms_not_accepted" not in sbody["warnings"]
    finally:
        core.close()


def test_status_accept_terms_records_and_clears_the_attention(tmp_path: Path) -> None:
    core = _core(tmp_path, OVER)
    try:
        work = _work(tmp_path)
        code, body, out, err = invoke(work, core.transport, path="/paid/**")
        assert body["status"] == "terms_required"
        code, sbody, out, err = status(work, core)
        assert code == 3
        assert sbody["status"] == "attention"
        assert "terms_not_accepted" in sbody["warnings"]
        assert sbody["terms"]["next_step"] == NEW_TEXT
        code, sbody, out, err = status(work, core, accept_terms=True)
        assert sbody["terms"]["accepted"] is True
        assert "terms_not_accepted" not in sbody["warnings"]
        assert _rows(core) == [(V, "api")]
    finally:
        core.close()


def test_paused_existing_account_in_status(tmp_path: Path) -> None:
    core = _core(tmp_path, OVER)
    try:
        work = _work(tmp_path)
        code, body, out, err = invoke(work, core.transport, path="/paid/**")
        _make_existing(core)
        code, sbody, out, err = status(work, core)
        assert sbody["terms"]["can_charge"] is False
        assert sbody["terms"]["next_step"] == PAUSED_TEXT
        assert "terms_not_accepted" in sbody["warnings"]
    finally:
        core.close()


def test_agent_try_without_accept_terms_shows_no_invoice(tmp_path: Path) -> None:
    core = _core(tmp_path, OPEN)
    try:
        code, body, out, err = run(_work(tmp_path), core)
        assert code == 0, out + err
        assert body["status"] == "terms_required"
        assert body["terms"]["can_charge"] is False
        assert body["challenge"] is None
        assert NEW_TEXT in body["next_steps"]
        assert _accept_posts(core) == []
    finally:
        core.close()


def test_agent_try_with_accept_terms_goes_on_to_the_invoice(tmp_path: Path) -> None:
    core = _core(tmp_path, OPEN)
    try:
        code, body, out, err = run(_work(tmp_path), core, accept_terms=True)
        assert body["status"] != "terms_required", out + err
        assert body["terms"]["accepted"] is True
        assert _rows(core) == [(V, "api")]
    finally:
        core.close()


def test_person_try_is_asked_once(tmp_path: Path) -> None:
    core = _core(tmp_path, OPEN)
    try:
        answers = Answers(["\n"])
        code, body, out, err = run(_work(tmp_path), core, stdin=answers, stdout_tty=True, json_mode=False)
        assert code == 0, out + err
        assert QUESTION in out + err
        assert answers.prompts_read == 1
        assert NEW_TEXT in out
    finally:
        core.close()
