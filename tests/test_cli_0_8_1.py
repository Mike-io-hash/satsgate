"""satsgate 0.8.1: first deploy and re-run of the hosted gate (receipt folder, origin check texts, free list) and the Lightning Address re-ask and fix."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from init_harness import Scripted, invoke
from satsgate import gate as gate_flow
from satsgate_sdk.receipts import MemoryReceiptStore
import test_paso_e2 as gate_tests
from test_paso_e2 import ORIGIN, _gate

ADDRESS = "merchant@pay.example"
_env = gate_tests._env  # the same environment and in-process core as the hosted gate tests
world = gate_tests.world


# ---- 1. gate_receipts makes its own .satsgate/ folder


def test_gate_receipts_makes_the_receipt_folder_owner_only(tmp_path, monkeypatch):
    from fastapi import FastAPI

    server = tmp_path / "server"
    server.mkdir()
    (server / gate_flow.GATE_FILE).write_text(json.dumps({"site": "s", "routes": {"/a": 1}}))
    monkeypatch.chdir(server)
    gate_flow.gate_receipts(FastAPI(), secret="a" * 64)
    folder = server / ".satsgate"
    assert (folder / "receipts.sqlite3").is_file()
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_gate_receipts_leaves_an_existing_folder_alone(tmp_path, monkeypatch):
    from fastapi import FastAPI

    (tmp_path / ".satsgate").mkdir(mode=0o755)
    os.chmod(tmp_path / ".satsgate", 0o755)
    (tmp_path / gate_flow.GATE_FILE).write_text(json.dumps({"site": "s", "routes": {}}))
    monkeypatch.chdir(tmp_path)
    gate_flow.gate_receipts(FastAPI(), secret="a" * 64)
    assert stat.S_IMODE((tmp_path / ".satsgate").stat().st_mode) == 0o755


def test_gate_receipts_unwritable_store_is_a_clear_machine_readable_error(tmp_path, monkeypatch):
    from fastapi import FastAPI

    (tmp_path / ".satsgate").write_text("a file, not a folder")
    (tmp_path / gate_flow.GATE_FILE).write_text(json.dumps({"site": "s", "routes": {}}))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeError) as caught:
        gate_flow.gate_receipts(FastAPI(), secret="a" * 64)
    text = str(caught.value)
    assert "cannot be opened" in text and "store=SqliteReceiptStore(" in text
    assert text.endswith("error=receipt_store_unavailable")
    assert caught.value.__cause__ is None and caught.value.__suppress_context__  # no SQLite traceback chained under it


def test_gate_receipts_with_a_store_does_not_touch_the_disk(tmp_path, monkeypatch):
    from fastapi import FastAPI

    (tmp_path / gate_flow.GATE_FILE).write_text(json.dumps({"site": "s", "routes": {}}))
    monkeypatch.chdir(tmp_path)
    gate_flow.gate_receipts(FastAPI(), store=MemoryReceiptStore(), secret="a" * 64)
    assert not (tmp_path / ".satsgate").exists()


def test_first_run_deploy_text_names_what_to_copy_and_what_not(world):
    core, origin, work = world
    _code, body, _out, _err = _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    text = "\n".join(body["next_steps"])
    assert "satsgate-gate.json in the folder your server starts from" in text
    assert "Do not copy yours: it holds your account key." in text
    # Agent/JSON path (_gate): the same words go in action_required. A person reads them in next_steps only.
    assert body["action_required"][0]["reason"] == "origin_check_needed"
    assert body["action_required"][0]["command"].startswith("satsgate init --json --mode gate")
    _code, _b, out, err = invoke(work, core.transport, upstream=origin, json_mode=False, stdin=Scripted(["\n"], tty=True), stdout_tty=True)
    assert "Action needed:" not in out + err


# ---- 2. origin check texts and codes


def _wrap_with_another_secret(origin, work: Path) -> None:
    wrapped = gate_flow.gate_receipts(origin.api, str(work / gate_flow.GATE_FILE), store=MemoryReceiptStore(), secret="0" * 64)
    origin.client = TestClient(wrapped)


def test_origin_check_failed_names_the_causes_and_the_next_step(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    _wrap_with_another_secret(origin, work)
    code, body, _out, _err = _gate(work, core, origin)
    assert code == 0 and body["status"] == "origin_check_needed"
    assert body["gate"]["origin_check"] == {"ran": True, "result": "origin_check_failed"}
    assert "origin_check_failed" in body["warnings"] and "origin_check_origin_check_failed" not in body["warnings"]
    text = "\n".join(body["next_steps"])
    assert "The origin check did not pass: your server at https://shop.example.com answered, but not with this site's secret." in text
    assert "Likely causes: it runs a different SATSGATE_ORIGIN_SECRET than .env" in text
    assert "not redeployed" in text and "is not the server you deployed" in text
    assert "Next step: give the server the SATSGATE_ORIGIN_SECRET from .env, restart or redeploy it, then run satsgate init --mode gate again." in text
    assert "from satsgate import gate_receipts" not in text  # it is installed: the snippet is not the answer
    # Agent/JSON path: action_required carries the same text. A person already has it in next_steps.
    action = body["action_required"][0]
    assert action["reason"] == "origin_check_failed" and action["command"].startswith("satsgate init --json --mode gate")
    _code, _b, out, err = invoke(work, core.transport, upstream=origin, json_mode=False, stdin=Scripted(["\n"], tty=True), stdout_tty=True)
    assert "Action needed:" not in out + err


def test_rerun_before_the_server_is_redeployed_names_the_causes(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    code, body, _out, _err = _gate(work, core, origin)
    text = "\n".join(body["next_steps"])
    assert body["gate"]["origin_check"]["result"] == "not_installed"
    assert "Not live yet: https://shop.example.com does not answer the receipt check at /.well-known/satsgate-check." in text
    assert "was not redeployed or restarted" in text and "Change it with --public-url." in text
    # Agent/JSON path only. A person already has the same words in next_steps.
    assert body["action_required"][0]["reason"] == "origin_check_needed"
    _code, _b, out, err = invoke(work, core.transport, upstream=origin, json_mode=False, stdin=Scripted(["\n"], tty=True), stdout_tty=True)
    assert "Action needed:" not in out + err


@pytest.mark.parametrize(
    ("code", "warning"),
    [("origin_check_failed", "origin_check_failed"), ("origin_unreachable", "origin_unreachable"), ("rate_limited", "origin_check_rate_limited"), ("origin_rejected", "origin_rejected")],
)
def test_origin_check_warning_has_no_repeated_prefix(code, warning):
    assert gate_flow.origin_check_warning(code) == warning


def test_origin_problem_texts_per_result():
    base = {"origin_url": "https://shop.example.com/", "created": False}
    unreachable = gate_flow.origin_problem({**base, "origin_check": {"result": "origin_unreachable"}})
    assert "could not reach https://shop.example.com over https" in unreachable[0]
    assert gate_flow.origin_problem({**base, "origin_check": {"result": "rate_limited"}})[0].startswith("The origin check ran 5 times")
    assert gate_flow.origin_problem({**base, "origin_check": {"result": "origin_rejected"}})[0].startswith("The origin check did not pass (origin_rejected).")
    assert gate_flow.origin_problem({**base, "created": True, "origin_check": {"result": "not_installed"}}) == []
    assert gate_flow.origin_problem({**base, "origin_check": {"result": "ok"}}) == []


def test_live_site_has_no_origin_action_and_no_warning(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    origin.install(work)
    code, body, _out, _err = _gate(work, core, origin)
    assert body["status"] == "ready" and not [w for w in body["warnings"] if w.startswith("origin")] and body["action_required"] == []


# ---- 3. a re-run keeps the free list and the summary


def _summary(body: dict) -> str:
    return next(line for line in body["next_steps"] if line.startswith("The hosted gate sells"))


def test_rerun_keeps_the_free_list_and_the_same_summary(world):
    core, origin, work = world
    _c, first, _o, _e = _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    saved = json.loads((work / gate_flow.GATE_FILE).read_text())
    assert "/health" in saved["free"] and saved["free_found"] == ["/health"]
    code, again, _o, _e = _gate(work, core, origin)
    assert code == 0
    assert _summary(again) == _summary(first)
    assert "sells 2 routes and leaves 1 free" in _summary(again)
    assert again["gate"]["free"] == first["gate"]["free"]
    assert json.loads((work / gate_flow.GATE_FILE).read_text()) == saved  # byte for byte what the first run wrote


def test_rerun_keeps_the_free_list_after_the_server_goes_live(world):
    core, origin, work = world
    _c, first, _o, _e = _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    origin.install(work)
    _c, live, _o, _e = _gate(work, core, origin)
    assert live["gate"]["live"] is True and _summary(live) == _summary(first)
    assert json.loads((work / gate_flow.GATE_FILE).read_text())["free"] == first["gate"]["free"]


def test_rerun_from_a_0_8_0_file_with_an_empty_free_list_gets_the_defaults_back(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    path = work / gate_flow.GATE_FILE
    old = json.loads(path.read_text())
    old["free"] = []
    del old["free_found"]  # what 0.8.0 wrote after a re-run
    path.write_text(json.dumps(old, indent=2) + "\n")
    _c, body, _o, _e = _gate(work, core, origin)
    assert body["gate"]["free"] == ["/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico"]
    assert _summary(body).startswith("The hosted gate sells 2 routes (list: satsgate price).")  # nothing to say it left one free


def test_price_flags_on_a_rerun_move_paths_in_and_out_of_the_free_list(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    _c, body, _o, _e = _gate(work, core, origin, prices=[("/health", 5), ("/weather", "free")])
    free = body["gate"]["free"]
    assert "/health" not in free and "/weather" not in free
    saved = json.loads((work / gate_flow.GATE_FILE).read_text())
    assert saved["free_found"] == []  # /health is sold now
    assert saved["routes"]["/health"] == 5 and "/weather" in saved["routes"]  # the gate keeps selling what it sells; satsgate price /weather=remove drops it


def test_redetect_reads_the_api_again(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True)
    _c, body, _o, _e = _gate(work, core, origin, redetect=True)
    assert "leaves 1 free" in _summary(body) and body["gate"]["free"][0] == "/health"


# ---- 4. a mistyped Lightning Address is asked again for a person, and stays exit 2 with a fix for an agent


def _human(work, core, origin, lines):
    return invoke(work, core.transport, upstream=origin, json_mode=False, stdin=Scripted(lines, tty=True), stdout_tty=True, mode=None, lightning_address=None)


def test_person_who_types_the_mode_number_at_the_address_is_asked_again(world):
    core, origin, work = world
    code, _body, out, err = _human(work, core, origin, ["4\n", "4\n", "merchant@pay.example\n", "y\n", "y\n", "https://shop.example.com\n", "\n", "\n", "n\n"])
    assert code == 0, (out, err)
    text = out + err
    assert text.count("Lightning Address (Enter if you don't have one): ") == 2
    assert "That is not a Lightning Address. It looks like name@domain, with one @ and no spaces. Type it again or press Enter if you don't have one." in text


def test_three_wrong_tries_end_with_exit_2_and_the_exact_flag(world):
    core, origin, work = world
    code, _body, out, err = _human(work, core, origin, ["4\n", "a\n", "b b@x.com\n", "c\n"])
    assert code == 2
    assert "Lightning Address is not a user@domain name (one @, no spaces)." in out + err
    assert (err + out).count("That is not a Lightning Address.") == 2  # told twice, then the usual stop


def test_saved_address_is_kept_with_enter_after_a_typo(world):
    core, origin, work = world
    _gate(work, core, origin, public_url=ORIGIN, accept_terms=True, lightning_address=ADDRESS)
    code, _body, out, err = _human(work, core, origin, ["oops\n", "\n"])
    assert code == 0, (out, err)
    assert f"Payout: {ADDRESS}" in out
    assert "Mode gate" in out
    assert "Hosted gate: site shop-api not live yet" in out
    assert "status to see what is left." in out
    assert "Ready." not in out


def test_agent_with_a_bad_address_still_exits_2_and_gets_a_fix(world):
    core, origin, work = world
    code, body, _out, _err = _gate(work, core, origin, public_url=ORIGIN, accept_terms=True, lightning_address="not-an-address")
    assert code == 2 and body["error"]["code"] == "invalid_lightning_address"
    fix = body["error"]["fix"]  # the test core adds --api-url; a real run does not
    assert "not-an-address" not in fix and "lightning-address 4" not in fix
    assert "--lightning-address you@wallet.example" in fix
    assert fix.startswith("satsgate init --json --mode gate --public-url https://shop.example.com")
    assert fix.endswith("--lightning-address you@wallet.example --accept-terms")
    assert core.transport.requests == []


def test_person_with_a_bad_flag_value_is_not_asked_and_gets_the_fix(world):
    core, origin, work = world
    code, body, out, err = invoke(work, core.transport, upstream=origin, json_mode=False, stdin=Scripted([], tty=True), stdout_tty=True, mode="gate", lightning_address="nope")
    assert code == 2 and "not a user@domain name" in out + err
    # Agent path: the same bad flag, the fix must not echo it, and must not invent --accept-terms.
    code, body, _o, _e = invoke(work, core.transport, upstream=origin, json_mode=True, mode="gate", lightning_address="nope")
    assert code == 2
    fix = body["error"]["fix"]
    assert "nope" not in fix and "--lightning-address you@wallet.example" in fix
    assert "--accept-terms" not in fix


def test_agent_missing_address_gets_a_runnable_fix(world):
    core, origin, work = world
    code, body, _out, _err = _gate(
        work, core, origin, public_url=ORIGIN, accept_terms=True, lightning_address=None, usdc="test"
    )
    assert code == 2 and body["error"]["code"] == "missing_lightning_address"
    assert body["error"]["message"] == (
        "Lightning Address is required. Pass --lightning-address, for example --lightning-address you@wallet.example."
    )
    fix = body["error"]["fix"]
    assert fix.startswith("satsgate init --json --mode gate --public-url https://shop.example.com")
    assert "--lightning-address you@wallet.example" in fix
    assert "--accept-terms" in fix and "--usdc=test" in fix
    assert fix.count("lightning-address") == 1
    assert core.transport.requests == []


def test_agent_missing_address_fix_does_not_invent_flags(world):
    core, origin, work = world
    code, body, _out, _err = _gate(work, core, origin, public_url=ORIGIN, lightning_address=None)
    assert code == 2
    fix = body["error"]["fix"]
    assert "--lightning-address you@wallet.example" in fix
    assert "--accept-terms" not in fix and "--usdc" not in fix
