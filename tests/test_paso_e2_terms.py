"""Terms in every mode, person and agent (satsgate 0.8.0).

The terms are asked right after the account exists (point 1). If they are not accepted, init goes on and asks again
where it first charges or creates (point 2): the 402 check, or on the hosted gate the site itself.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from init_harness import Bound, folder_address, invoke, options, posts
from satsgate.init import run_init
from satsgate_sdk import PriceList
from try_harness import Core
import test_paso_e2 as e2
from test_paso_e2 import ORIGIN, _sites

V = "2026-11-27"
QUESTION = f"Accept the Satsgate terms (version {V})? [y/N]"
PRICES = [("/weather", 15), ("/forecast/*", 12)]
MCP_PRICES = [("search", 25), ("summarize", 40), ("ping", "free")]
OPEN = {"SATSGATE_TERMS_VERSION": V, "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01"}

world = e2.world  # the hosted-gate world: core, seller origin, work folder
_env = e2._env  # autouse: the core loader writes os.environ, so each test starts clean and restores it

MODES = {
    "proxy-api": {"mode": "proxy", "kind": "api", "path": "/paid/**"},
    "proxy-mcp": {"mode": "proxy", "kind": "mcp", "paid_tools": [("deep_search", 21)]},
    "protect-api": {"mode": "protect", "kind": "api", "prices": PRICES},
    "protect-mcp": {"mode": "protect", "kind": "mcp", "prices": MCP_PRICES},
    "sdk-api": {"mode": "sdk", "kind": "api", "prices": PRICES},
}


@pytest.fixture()
def plain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")
    root = tmp_path / "core"
    root.mkdir()
    core = Core(root, terms_env=OPEN)
    work = tmp_path / "work"
    work.mkdir()
    try:
        yield core, work
    finally:
        core.close()


class Typist:
    """A person at a TTY. Answers each prompt by its text; a prompt it does not know fails the test."""

    def __init__(self, tape: list[str], terms: list[str], address: str) -> None:
        self.tape = tape
        self.terms = list(terms)
        self.address = address
        self.asked: list[int] = []

    def isatty(self) -> bool:
        return True

    def read(self, _n: int = -1) -> str:
        raise AssertionError("unexpected stdin read")

    def readline(self) -> str:
        tail = "".join(self.tape).rsplit("\n", 1)[-1]
        if tail.startswith("Accept the Satsgate terms"):
            self.asked.append(len("".join(self.tape)))
            answer = self.terms.pop(0)
        elif "Is this exactly your address?" in tail:
            answer = "y"
        elif "Project name" in tail:
            answer = ""
        elif "Replace the saved Lightning Address" in tail:
            answer = "y"
        elif "Do you already have a Satsgate account on another machine?" in tail:
            answer = "n"
        elif "Please answer y or n." in tail:
            answer = "n"
        elif "Lightning Address" in tail:
            answer = self.address
        elif "USDC" in tail:
            answer = "n"
        elif "[api/mcp]" in tail:
            answer = "mcp" if self._mcp else "api"
        elif "Charge per tool" in tail:
            answer = "n"
        elif tail.startswith("Paid tool") or "tool" in tail.lower() and "price" in tail.lower():
            answer = "deep_search 21"
        elif tail.startswith(">") or "Enter to" in tail or "Public URL" in tail or "Site name" in tail or "Framework" in tail:
            answer = self._extra(tail)
        else:
            raise AssertionError(f"unknown prompt: {tail!r}")
        self.tape.append(answer + "\n")
        return answer + "\n"

    _mcp = False

    def _extra(self, tail: str) -> str:
        if "Public URL" in tail:
            return ORIGIN
        return ""


class Stream:
    def __init__(self, tape: list[str], tty: bool) -> None:
        self.tape, self._tty = tape, tty

    def write(self, text: str) -> int:
        self.tape.append(text)
        return len(text)

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return self._tty


def person(work: Path, core: Core, terms: list[str], *, upstream=None, lnurl=None, **kw):
    tape: list[str] = []
    typist = Typist(tape, terms, folder_address(work))
    typist._mcp = kw.get("kind") == "mcp"
    kw.setdefault("json_mode", False)
    kw.setdefault("lightning_address", None)
    kw.setdefault("want_usdc", None)
    kw.setdefault("framework", None)
    kw.pop("usdc", None)
    code = run_init(
        options(work, **kw),
        transport=Bound(core.transport, upstream, lnurl),
        stdin=typist,
        stdout=Stream(tape, True),
        stderr=Stream(tape, False),
    )
    return code, "".join(tape), typist


def _records(core: Core) -> list:
    return posts(core.transport, "/v1/client/terms")


def _checks(core: Core) -> list:
    return [r for r in core.transport.requests if r.url.path.startswith("/v1/paywall/status/") or r.url.path == "/v1/paywall/challenge"]


# ---- a person, every mode: accepted first, accepted second, declined twice


@pytest.mark.parametrize("name", list(MODES))
def test_person_accepts_at_the_first_ask(plain, name: str) -> None:
    core, work = plain
    code, out, typist = person(work, core, ["y"], **MODES[name])
    assert code == 0, out
    assert out.count(QUESTION) == 1
    assert out.index(QUESTION) > out.index("Account:")
    if "USDC:" in out:
        assert out.index(QUESTION) < out.index("USDC:")
    assert len(_records(core)) == 1
    assert "Not accepted" not in out and "not accepted yet" not in out
    if name.startswith("proxy"):
        assert _checks(core) != []


@pytest.mark.parametrize("name", list(MODES))
def test_person_declines_first_and_accepts_at_the_second_ask(plain, name: str) -> None:
    core, work = plain
    code, out, typist = person(work, core, ["n", "y"], **MODES[name])
    assert code == 0, out
    assert out.count(QUESTION) == 2
    assert "Setup goes on, and you will be asked once more before the check." in out
    first, second = typist.asked
    assert first < second
    if "USDC:" in out:
        assert out.index("USDC: buyers can also pay") < out.rindex(QUESTION)
    assert len(_records(core)) == 1
    assert "To accept and finish" not in out
    if name.startswith("proxy"):
        assert _checks(core) != []


@pytest.mark.parametrize("name", list(MODES))
def test_person_declines_twice_gets_the_exact_command_and_no_402(plain, name: str) -> None:
    core, work = plain
    code, out, typist = person(work, core, ["n", "n"], **MODES[name])
    assert code == 0, out
    assert out.count(QUESTION) == 2
    assert _records(core) == [] and _checks(core) == []
    assert "status --accept-terms" not in out  # one wording for a person: init --accept-terms
    line = out.strip().splitlines()[-1]
    assert line.startswith("Not accepted, so nothing is charged yet. To accept and finish: satsgate init ")
    assert line.endswith("--accept-terms")
    mode = MODES[name]["mode"]
    assert (f"--mode {mode}" in line) == (mode != "proxy")
    assert ("--kind mcp" in line) == (MODES[name]["kind"] == "mcp")


# ---- an agent, every mode


@pytest.mark.parametrize("name", list(MODES))
def test_agent_with_the_flag_accepts_at_the_first_point(plain, name: str) -> None:
    core, work = plain
    code, body, out, err = invoke(work, core.transport, accept_terms=True, **MODES[name])
    assert code == 0, out + err
    assert body["status"] == "ready" and body["terms"]["accepted"] is True
    assert "events" not in body and "fix" not in body
    assert len(_records(core)) == 1


@pytest.mark.parametrize("name", list(MODES))
def test_agent_without_the_flag_gets_two_events_and_one_fix(plain, name: str) -> None:
    core, work = plain
    code, body, out, err = invoke(work, core.transport, **MODES[name])
    assert code == 0, out + err
    assert body["status"] == "terms_required"
    events = body["events"]
    assert [e["point"] for e in events] == ["after_account", "before_check"]
    assert [e["will_ask_again"] for e in events] == [True, False]
    for event in events:
        assert event["event"] == "action_required" and event["reason"] == "terms_not_accepted"
        assert event["terms_version"] == V and event["terms_url"].startswith("https://")
        assert "Nothing is charged until the owner accepts." in event["detail"]
        assert event["command"].endswith("--accept-terms")
    fix = body["fix"]
    assert fix == events[-1]["command"] == body["action_required"][0]["command"]
    mode = MODES[name]["mode"]
    assert fix.startswith("satsgate init --json")
    assert (f"--mode {mode}" in fix) == (mode != "proxy")
    assert [json.loads(line) for line in err.splitlines() if line.startswith("{")] == events
    assert _records(core) == [] and _checks(core) == []
    # The setup itself is saved: the rerun only has to accept.
    assert (work / ".env").exists() or name.startswith(("protect", "sdk"))


def test_the_rerun_command_of_protect_and_sdk_keeps_the_mode_and_prices_file(plain) -> None:
    core, work = plain
    code, body, out, err = invoke(work, core.transport, mode="sdk", prices=PRICES, prices_out="mine.json")
    assert "--mode sdk --prices-out mine.json" in body["fix"]
    code, again, out, err = invoke(work, core.transport, mode="sdk", prices=PRICES, prices_out="mine.json", accept_terms=True)
    assert again["status"] == "ready" and PriceList.load(work / "mine.json", sync=False).default_sats == 20


def test_mcp_ok_wording_is_the_same_in_proxy_and_protect(plain) -> None:
    core, work = plain
    said = []
    for name in ("proxy-mcp", "protect-mcp"):
        folder = work / name
        folder.mkdir()
        code, out, _t = person(folder, core, ["y"], **MODES[name])
        said.append([row for row in out.splitlines() if row.startswith("Check OK")])
    assert said[0] and said[1]
    assert all("an unpaid tool call got the" in row and "sats 402 (the in-band payment notice of MCP)" in row for row in said[0] + said[1])


# ---- the hosted gate: the second ask is right before the site


def _gate_person(work, core, origin, terms, **kw):
    return person(work, core, terms, upstream=origin, mode="gate", public_url=ORIGIN, site="shop", **kw)


def test_gate_person_accepts_first_and_creates_the_site(world) -> None:
    core, origin, work = world
    code, out, typist = _gate_person(work, core, origin, ["y"])
    assert code == 0, out
    assert out.count(QUESTION) == 1 and out.count("Also accept USDC on Base?") == 1
    assert len(_sites(core, work)) == 1


def test_gate_person_declines_first_and_accepts_before_the_site(world) -> None:
    core, origin, work = world
    code, out, typist = _gate_person(work, core, origin, ["n", "y"])
    assert code == 0, out
    assert out.count(QUESTION) == 2
    # The order: terms after the account, USDC after the routes, the second terms ask after USDC, then the site.
    assert out.index(QUESTION) < out.index("Also accept USDC on Base?") < out.rindex(QUESTION)
    assert "Setup goes on, and you will be asked once more before your site is created." in out
    assert len(_sites(core, work)) == 1


def test_gate_person_declines_twice_creates_no_site(world) -> None:
    core, origin, work = world
    code, out, typist = _gate_person(work, core, origin, ["n", "n"])
    assert code == 0, out
    assert out.count(QUESTION) == 2
    assert _sites(core, work) == []
    assert not [r for r in core.transport.requests if r.url.path == "/v1/sites"]
    assert out.count("--accept-terms") == 2  # the Action needed block and the last line, not a third copy
    last = out.strip().splitlines()[-1]
    assert last.startswith("No site was created. Accept the terms to continue: satsgate init --mode gate --public-url https://shop.example.com")
    assert "--site shop" in last and last.endswith("--accept-terms")


def test_gate_agent_flag_and_no_flag(world) -> None:
    core, origin, work = world
    code, body, out, err = invoke(work, core.transport, upstream=origin, mode="gate", public_url=ORIGIN)
    assert code == 0 and body["status"] == "terms_required"
    assert [e["point"] for e in body["events"]] == ["after_account", "before_site"]
    assert body["fix"] == body["events"][-1]["command"]
    assert "--mode gate --public-url https://shop.example.com" in body["fix"] and body["fix"].endswith("--accept-terms")
    assert _sites(core, work) == []
    assert "sg_" not in ((work / ".env").read_text() if (work / ".env").exists() else "")
    assert [json.loads(row) for row in err.splitlines() if row.startswith("{")] == body["events"]
    work2 = work.parent / "again"
    work2.mkdir()
    code, body, out, err = invoke(work2, core.transport, upstream=origin, mode="gate", public_url=ORIGIN, accept_terms=True)
    assert code == 0 and body["status"] != "terms_required" and "events" not in body
    assert len(_sites(core, work2)) == 1
