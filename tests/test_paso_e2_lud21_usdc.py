"""E2 (satsgate 0.8.0): the LUD-21 check right after the address is typed (every mode, before any account),
and USDC on Base on the hosted gate (same question and flags as the other modes)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from eth_account import Account

import test_paso_e2 as e2
from init_harness import Bound, invoke, options
from satsgate import lud21
from satsgate.init import _LUD21_NO, _LUD21_UNKNOWN, run_init
from test_paso_e2 import ORIGIN, _sites
from test_paso_e2_terms import MODES, Stream
from test_x402 import _verify_payee
from try_harness import Core

world = e2.world
_env = e2._env

GOOD = "good@lud.example"  # advertises LUD-21 verify
PLAIN = "plain@nolud.example"  # an invoice, no verify
TRY = "Try another Lightning Address? [y/N]"
USDC_Q = (
    "Also accept USDC on Base? You need to connect a wallet (about 2 minutes). "
    "The price table below can turn it on or off with u. [y/N]"
)


def wallet(seen: list[str] | None = None, *, min_sendable: int = 1000) -> httpx.MockTransport:
    """The LNURL-pay servers of the two example providers."""
    seen = seen if seen is not None else []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        host, path = request.url.host, request.url.path
        if path.startswith("/.well-known/lnurlp/"):
            user = path.rsplit("/", 1)[1]
            if user == "ghost":
                return httpx.Response(404)
            return httpx.Response(
                200,
                json={"tag": "payRequest", "callback": f"https://{host}/cb/{user}?k=1", "minSendable": min_sendable,
                      "maxSendable": 10**9, "metadata": "[]"},
            )
        if path.startswith("/cb/"):
            body = {"pr": "lnbc1example", "routes": []}
            if host == "lud.example":
                body["verify"] = f"https://{host}/v/1"
            return httpx.Response(200, json=body)
        if path.startswith("/v/"):
            return httpx.Response(200, json={"status": "OK", "settled": False, "preimage": None, "pr": "lnbc1example"})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


# ---- the probe itself


def test_probe_reads_verify_without_any_satsgate_call() -> None:
    seen: list[str] = []
    assert lud21.probe(GOOD, transport=wallet(seen)) == {"supported": True, "reason": None}
    assert seen == [
        "https://lud.example/.well-known/lnurlp/good",
        "https://lud.example/cb/good?k=1&amount=1000",
        "https://lud.example/v/1",
    ]
    assert lud21.probe(PLAIN, transport=wallet()) == {"supported": False, "reason": None}


def test_probe_uses_the_smallest_whole_sat_amount_and_never_stops() -> None:
    seen: list[str] = []
    lud21.probe(GOOD, transport=wallet(seen, min_sendable=1500))
    assert seen[1].endswith("amount=2000")
    assert lud21.probe("ghost@lud.example", transport=wallet()) == {"supported": None, "reason": "address_not_found"}

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    assert lud21.probe(GOOD, transport=httpx.MockTransport(down)) == {"supported": None, "reason": "unreachable"}

    def odd(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>")

    assert lud21.probe(GOOD, transport=httpx.MockTransport(odd)) == {"supported": None, "reason": "not_lnurl_pay"}


# ---- a person: the answer right after typing, another address before any account


@pytest.fixture()
def plain(tmp_path: Path):
    root = tmp_path / "core"
    root.mkdir()
    core = Core(root, terms_env={"SATSGATE_TERMS_VERSION": e2.V, "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01"})
    work = tmp_path / "work"
    work.mkdir()
    try:
        yield core, work
    finally:
        core.close()


def typed(work, core, addresses, *, upstream=None, lnurl=None, usdc="n", **kw):
    """A person: the first address, then 'y' and the next one at each 'Try another', 'n' when none is left."""
    tape: list[str] = []
    queue = list(addresses)

    class Typist:
        def isatty(self):
            return True

        def read(self, _n=-1):
            raise AssertionError("read")

        def readline(self):
            tail = "".join(tape).rsplit("\n", 1)[-1]
            if tail.startswith("Accept the Satsgate terms"):
                answer = "y"
            elif "Do you already have a Satsgate account on another machine?" in tail or "Please answer y or n." in tail:
                answer = "n"
            elif tail.startswith("Lightning Address (") or tail.startswith("Lightning Address: "):
                answer = queue.pop(0)
            elif "Is this exactly your address?" in tail:
                answer = "y"
            elif tail.startswith("Try another Lightning Address"):
                answer = "y" if queue else "n"
            elif "USDC" in tail:
                answer = usdc
            elif "[api/mcp]" in tail:
                answer = "api"
            elif tail.startswith("Where does your service run?"):
                answer = ""
            elif "Charge per tool" in tail or "Choose 1, 2, 3 or 4" in tail:
                answer = ""
            elif tail.startswith(">") or "Site name" in tail:
                answer = ""
            elif "Public URL" in tail:
                answer = ORIGIN
            else:
                raise AssertionError(f"unknown prompt: {tail!r}")
            tape.append(answer + "\n")
            return answer + "\n"

    kw.setdefault("json_mode", False)
    kw.setdefault("lightning_address", None)
    kw.setdefault("want_usdc", None)
    kw.setdefault("framework", None)
    code = run_init(options(work, **kw), transport=Bound(core.transport, upstream, lnurl), stdin=Typist(),
                    stdout=Stream(tape, True), stderr=Stream(tape, False))
    return code, "".join(tape)


def _accounts(core: Core) -> list:
    return [r for r in core.transport.requests if r.method == "POST" and r.url.path == "/v1/accounts"]


@pytest.mark.parametrize("name", list(MODES))
def test_person_sees_lud21_right_after_typing_and_switches_before_the_account(plain, name: str) -> None:
    core, work = plain
    spec = {k: v for k, v in MODES[name].items() if k != "path"}
    code, out = typed(work, core, [PLAIN, GOOD], lnurl=wallet(), accept_terms=True, **spec)
    assert code == 0, out
    assert out.index("does not support automatic QR checks (LUD-21)") < out.index(TRY)
    assert out.index(TRY) < out.index("Account: a new free Satsgate account was created")
    before = out[: out.index("Account: a new free Satsgate account was created")]
    assert before.count(TRY) == 1 and before.count("does not support automatic QR checks (LUD-21)") == 1
    assert "LUD-21: your Lightning Address supports automatic QR payments." in out
    assert f"Lightning Address {GOOD}" in out
    payee = core.http.get("/v1/client", headers={"X-Api-Key": core.account_key(work)}).json()["payee_lightning_address"]
    assert payee == GOOD


def test_person_keeps_an_address_without_lud21_and_is_not_asked_twice(plain) -> None:
    core, work = plain
    code, out = typed(work, core, [PLAIN], lnurl=wallet(), accept_terms=True, mode="proxy", path="/paid/**")
    assert code == 0, out
    assert out.count(TRY) == 1 and out.count("does not support automatic QR checks (LUD-21)") == 1


def test_offline_check_says_nothing_and_the_late_check_still_runs(plain) -> None:
    core, work = plain
    code, body, out, err = invoke(work, core.transport, path="/paid/**", accept_terms=True)
    assert code == 0, out + err
    assert "events" not in body
    assert body["lud21"]["supported"] is not None or "lud21_not_checked" in body["warnings"]


# ---- an agent: an event at the address, warnings and options in the JSON


@pytest.mark.parametrize("name", list(MODES))
def test_agent_gets_the_lud21_answer_as_an_event_before_the_account(plain, name: str) -> None:
    core, work = plain
    code, body, out, err = invoke(work, core.transport, lightning_address=PLAIN, lnurl=wallet(), accept_terms=True, **MODES[name])
    assert code == 0, out + err
    events = [e for e in body["events"] if e["event"] == "lud21_checked"]
    assert events == [{"event": "lud21_checked", "lightning_address": PLAIN, "supported": False, "detail": _LUD21_NO}]
    assert body["warnings"].count("lud21_not_supported") == 1
    assert body["lud21"]["supported"] is False
    assert json.loads(err.splitlines()[0])["event"] == "lud21_checked"


# ---- the hosted gate: LUD-21 (item 1) and USDC (item 3)


def test_gate_agent_without_lud21_gets_warning_options_and_the_guide(world) -> None:
    core, origin, work = world
    code, body, out, err = invoke(work, core.transport, upstream=origin, lnurl=wallet(), mode="gate", public_url=ORIGIN,
                                  lightning_address=PLAIN, accept_terms=True)
    assert code == 0, out + err
    assert body["lud21"] == {"supported": False, "detail": _LUD21_NO, "checked": "at_address"}
    assert body["warnings"].count("lud21_not_supported") == 1
    assert body["address_options"]
    assert len(_sites(core, work)) == 1
    saved = json.loads((work / ".satsgate" / "last-check.json").read_text())
    assert saved["lightning_address"] == PLAIN and saved["lud21"] is False


def test_gate_person_switches_address_before_the_account(world) -> None:
    core, origin, work = world
    code, out = typed(work, core, [PLAIN, GOOD], upstream=origin, lnurl=wallet(), mode="gate", public_url=ORIGIN)
    assert code == 0, out
    assert out.index(TRY) < out.index("Account: a new free Satsgate account was created")
    assert out.count(TRY) == 1 and "LUD-21: your Lightning Address supports automatic QR payments." in out


def test_gate_unchecked_address_says_so(world) -> None:
    core, origin, work = world
    code, out = typed(work, core, ["merchant@pay.example"], upstream=origin, mode="gate", public_url=ORIGIN)
    assert code == 0, out
    assert _LUD21_UNKNOWN in out


def test_gate_person_usdc_question_comes_after_routes_and_before_the_site(world) -> None:
    core, origin, work = world
    code, out = typed(work, core, ["merchant@pay.example"], upstream=origin, mode="gate")
    assert code == 0, out
    assert out.index("Site name") < out.index("Found 3 routes") < out.index(USDC_Q)
    assert "To also accept USDC on Base, run satsgate init --mode gate --usdc." in out


def test_gate_usdc_without_a_wallet_is_pending_with_the_exact_rerun(world) -> None:
    core, origin, work = world
    code, body, out, err = invoke(work, core.transport, upstream=origin, mode="gate", public_url=ORIGIN, accept_terms=True,
                                  usdc="test")
    assert code == 0, out + err
    assert body["gate"]["usdc"] == {"status": "pending", "mode": "test"}
    action = next(a for a in body["action_required"] if a["reason"] == "usdc_pending")
    assert "--mode gate" in action["command"] and "--usdc=test" in action["command"]
    assert (work / ".satsgate" / "connect-link.txt").exists()
    assert _sites(core, work)[0]["rail_x402"] is False


def test_gate_usdc_on_after_the_wallet_is_verified_and_off_again(world) -> None:
    core, origin, work = world
    code, body, *_ = invoke(work, core.transport, upstream=origin, mode="gate", public_url=ORIGIN, accept_terms=True)
    assert code == 0 and body["gate"]["usdc"]["status"] == "off"
    _verify_payee(core.http, core.account_key(work), Account.create())
    code, body, out, err = invoke(work, core.transport, upstream=origin, mode="gate", usdc="test")
    assert code == 0, out + err
    site = _sites(core, work)[0]
    assert site["rail_x402"] is True and site["x402_mode"] == "test"
    assert body["gate"]["usdc"] == {"status": "on", "mode": "test"}
    assert any("USDC on Base (test mode, Base Sepolia) is on for site" in s for s in body["next_steps"])
    code, body, *_ = invoke(work, core.transport, upstream=origin, mode="gate")
    assert _sites(core, work)[0]["rail_x402"] is True  # a rerun without the flag keeps it
    code, body, *_ = invoke(work, core.transport, upstream=origin, mode="gate", usdc="off")
    assert code == 0 and _sites(core, work)[0]["rail_x402"] is False


def test_gate_usdc_live_when_the_core_has_no_mainnet_goes_on_with_lightning(world) -> None:
    core, origin, work = world
    code, body, *_ = invoke(work, core.transport, upstream=origin, mode="gate", public_url=ORIGIN, accept_terms=True)
    _verify_payee(core.http, core.account_key(work), Account.create())
    code, body, out, err = invoke(work, core.transport, upstream=origin, mode="gate", usdc="live")
    assert code == 0, out + err
    assert "usdc_live_unavailable" in body["warnings"]
    assert _sites(core, work)[0]["rail_x402"] is False


def test_gate_terms_declined_twice_keeps_the_usdc_choice_in_the_fix(world) -> None:
    core, origin, work = world
    code, body, *_ = invoke(work, core.transport, upstream=origin, mode="gate", public_url=ORIGIN, usdc="test")
    assert body["status"] == "terms_required" and "--usdc=test" in body["fix"]
    assert _sites(core, work) == []
