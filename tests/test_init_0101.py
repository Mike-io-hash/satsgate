"""satsgate 0.10.1: no silent account, the key of another account, MCP price hint, person fixes, Cloudflare errors."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from init_harness import Scripted, invoke
from satsgate import cloudflare_target as cf
from satsgate import fly as fly_deploy
from satsgate import modes
from satsgate.__main__ import build_parser
from satsgate.price import parse_change
from try_harness import Core

ADDRESS = "you@wallet.example"
API = "http://127.0.0.1:9"
PRICES = [("/weather", 15), ("/forecast/*", 12)]
SERVER = 'from fastapi import FastAPI\nfrom satsgate import protect\n\napp = FastAPI()\napp = protect(app, prices="satsgate-prices.json")\n'
STOP_TAIL = "To open a new account and replace the key in .env, run:"
RESTORE = "restore its account key (the sg_ key that was in ~/.satsgate/account.env) as SATSGATE_ACCOUNT_KEY=... in ~/.satsgate/account.env"


@pytest.fixture(autouse=True)
def _free_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")


@pytest.fixture()
def core(tmp_path: Path):
    started = Core(tmp_path / "core")
    try:
        yield started
    finally:
        started.close()


def _folder(base: Path, name: str, files: dict[str, str] | None = None) -> Path:
    work = base / name
    work.mkdir(parents=True)
    for rel, text in (files or {}).items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(text, encoding="utf-8")
    return work


def _protect(work: Path, core: Core, **overrides: object):
    values: dict[str, object] = {"mode": "protect", "prices": PRICES, "usdc": "off", "accept_terms": True, "lightning_address": ADDRESS}
    values.update(overrides)
    if values.get("json_mode") is False:
        values.setdefault("kind", "api")
    return invoke(work, core.transport, **values)


def _api_key(root: Path) -> str:
    for line in (root / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("SATSGATE_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise AssertionError("no SATSGATE_API_KEY in .env")


def _owner(core: Core, key: str) -> int:
    if key.startswith("sgp_"):
        import hashlib
        import sqlite3

        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        with sqlite3.connect(core.module.config.DB_PATH) as conn:
            row = conn.execute("SELECT client_id FROM api_keys WHERE key_hash = ?", (digest,)).fetchone()
        assert row is not None
        return int(row[0])
    response = core.http.get("/v1/balance", headers={"X-Api-Key": key})
    assert response.status_code == 200, response.text
    return int(response.json()["client_id"])


def _account_posts(core: Core) -> int:
    return sum(1 for request in core.transport.requests if request.method == "POST" and request.url.path == "/v1/accounts")


def _tree(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture()
def first(tmp_path: Path, core: Core) -> tuple[Path, int]:
    """A folder set up by init: its account and the restricted key in .env."""
    work = _folder(tmp_path, "first")
    code, body, out, err = _protect(work, core)
    assert code == 0, out + err
    return work, int(body["account"]["client_id"])


def _foreign(tmp_path: Path, first: tuple[Path, int], name: str, files: dict[str, str] | None = None) -> Path:
    """A new folder whose .env is a copy of the first one's (the key of that account), with no .satsgate/."""
    work = _folder(tmp_path, name, files)
    (work / ".env").write_bytes((first[0] / ".env").read_bytes())
    return work


# --- item 1: a working key in .env and no .satsgate/account.env ---

_MODES = [
    pytest.param({"mode": "protect"}, id="protect"),
    pytest.param({"mode": "sdk"}, id="sdk"),
    pytest.param({"mode": "proxy", "prices": PRICES}, id="proxy"),
    pytest.param({"mode": "gate", "public_url": "https://api.example.com"}, id="gate"),
    pytest.param({"mode": "protect", "target": "fly"}, id="protect-fly"),
    pytest.param({"mode": "proxy", "target": "fly", "origin_url": "https://api.example.com"}, id="proxy-fly"),
    pytest.param({"target": "cloudflare", "mode": None, "files": {"src/server.py": SERVER}}, id="cloudflare"),
]


@pytest.mark.parametrize("overrides", _MODES)
def test_agent_stops_without_opening_an_account(tmp_path: Path, core: Core, first: tuple[Path, int], overrides: dict) -> None:
    values = dict(overrides)
    files = values.pop("files", None)
    work = _foreign(tmp_path, first, "agent", files)
    before = _tree(work)
    posts = _account_posts(core)
    key = _api_key(work)
    code, body, out, err = _protect(work, core, accept_terms=False, **values)
    assert code == 3, out + err
    assert body["status"] == "account_key_missing"
    assert body["error"]["code"] == "account_key_missing" and body["error"]["step"] == "read_account"
    assert body["error"]["account_id"] == first[1]
    assert "No account was opened and nothing was changed." in body["error"]["message"]
    assert RESTORE in body["error"]["message"]
    assert body["fix"].startswith("satsgate init --json") and body["fix"].endswith(" --replace-api-key")
    assert body["files"] == {}
    assert _account_posts(core) == posts
    assert _tree(work) == before
    assert key not in out + err


@pytest.mark.parametrize("answer", ["n\n", "\n", ""], ids=["n", "enter", "eof"])
def test_person_is_asked_and_no_is_the_default(tmp_path: Path, core: Core, first: tuple[Path, int], answer: str) -> None:
    work = _foreign(tmp_path, first, "person")
    before = _tree(work)
    posts = _account_posts(core)
    code, _body, out, err = _protect(work, core, json_mode=False, accept_terms=False, stdin=Scripted([answer], tty=True))
    assert code == 3, out + err
    assert f"Account: SATSGATE_API_KEY in .env belongs to Satsgate account {first[1]}, but ~/.satsgate/account.env is not in the user folder" in out
    assert "Open a NEW account and replace SATSGATE_API_KEY in .env with a key for it? [y/N] " in err
    lines = out.rstrip().splitlines()
    assert lines[-3].startswith("No account was opened and nothing was changed.") and lines[-3].endswith(STOP_TAIL)
    assert RESTORE in lines[-3]
    assert lines[-2] == f"satsgate init --mode protect --api-url {API} --usdc=off --replace-api-key"
    assert lines[-1] == "To open the Satsgate Dashboard, run: uvx satsgate"
    assert _account_posts(core) == posts
    assert _tree(work) == before


def test_person_yes_opens_a_new_account_with_its_own_key(tmp_path: Path, core: Core, first: tuple[Path, int]) -> None:
    work = _foreign(tmp_path, first, "yes")
    old = _api_key(work)
    code, _body, out, err = _protect(
        work,
        core,
        json_mode=False,
        lightning_address="other@wallet.example",
        stdin=Scripted(["y\n"] + ["\n"] * 12, tty=True),
    )
    assert code == 0, out + err
    new = _api_key(work)
    assert new != old and new.startswith("sgp_")
    assert _owner(core, new) == first[1]
    assert _owner(core, old) == first[1]


def test_agent_fix_opens_a_new_account_with_its_own_key(tmp_path: Path, core: Core, first: tuple[Path, int]) -> None:
    work = _foreign(tmp_path, first, "replace")
    old = _api_key(work)
    code, body, out, err = _protect(work, core, replace_api_key=True, lightning_address="other@wallet.example")
    assert code == 0, out + err
    assert body["files"][".env"] == "updated"
    new = _api_key(work)
    assert new != old
    assert _owner(core, new) == body["account"]["client_id"] == first[1]
    assert not any(item["reason"] == "api_key_other_account" for item in body["action_required"])


def test_a_key_the_api_refuses_keeps_env_conflict(tmp_path: Path, core: Core) -> None:
    work = _folder(tmp_path, "refused")
    (work / ".env").write_text("SATSGATE_API_KEY=sgr_test_only_0101\n", encoding="utf-8")
    posts = _account_posts(core)
    code, body, out, err = _protect(work, core)
    assert code == 3 and body["error"]["code"] == "env_conflict"
    assert body["error"]["message"].startswith("SATSGATE_API_KEY in .env does not work with this API. No account was opened")
    assert _account_posts(core) == posts
    assert "sgr_test_only_0101" not in out + err


def test_the_folder_of_the_account_is_unchanged(core: Core, first: tuple[Path, int]) -> None:
    code, body, out, err = _protect(first[0], core)
    assert code == 0, out + err
    assert body["account"]["reused"] is True
    assert not any(item["reason"] == "api_key_other_account" for item in body["action_required"])
    assert "account_key_missing" not in out + err


# --- item 1b: the folder has its account, .env has the key of another one ---


def test_key_of_another_account_is_named_and_does_not_block(tmp_path: Path, core: Core, first: tuple[Path, int]) -> None:
    work = _folder(tmp_path, "other")
    code, body, out, err = _protect(work, core, lightning_address="other@wallet.example")
    assert code == 0, out + err
    own = int(body["account"]["client_id"])
    (work / ".env").write_bytes((first[0] / ".env").read_bytes())
    env_before = (work / ".env").read_bytes()
    code, body, out, err = _protect(work, core, lightning_address="other@wallet.example")
    assert code == 3, out + err
    assert body["error"]["code"] == "env_conflict"
    assert (work / ".env").read_bytes() == env_before
    code, body, out, err = _protect(work, core, replace_api_key=True, lightning_address="other@wallet.example")
    assert code == 0, out + err
    assert _owner(core, _api_key(work)) == own
    assert not any(item["reason"] == "api_key_other_account" for item in body["action_required"])


def test_replace_api_key_keeps_the_key_of_the_saved_account(tmp_path: Path, core: Core) -> None:
    work = _folder(tmp_path, "own")
    code, body, out, err = _protect(work, core)
    assert code == 0, out + err
    key = _api_key(work)
    code, body, out, err = _protect(work, core, replace_api_key=True)
    assert code == 0, out + err
    assert _api_key(work) == key
    assert not any(item["reason"] == "api_key_other_account" for item in body["action_required"])


# --- item 2: the label of a new restricted key ---


@pytest.mark.parametrize(
    ("overrides", "label"),
    [
        ({"mode": "protect"}, "satsgate-init protect"),
        ({"mode": "sdk"}, "satsgate-init sdk"),
        ({"mode": "protect", "target": "fly"}, "satsgate-init protect fly"),
        ({"mode": None, "target": "cloudflare", "files": {"src/server.py": SERVER}}, "satsgate-init protect cloudflare"),
        ({"mode": "proxy", "prices": PRICES}, "satsgate-init proxy"),
    ],
)
def test_new_keys_say_mode_and_target(tmp_path: Path, core: Core, overrides: dict, label: str) -> None:
    values = dict(overrides)
    work = _folder(tmp_path, "label", values.pop("files", None))
    code, _body, out, err = _protect(work, core, **values)
    assert code == 0, out + err
    project = json.loads((work / ".satsgate" / "project.json").read_text(encoding="utf-8"))
    assert project["name"]
    assert (work / ".env").read_text(encoding="utf-8").count("SATSGATE_API_KEY=sgp_") == 1
    labels = [key.get("label") for key in core.keys(work) if not key.get("revoked_at")]
    assert labels in ([], [label])


# --- item 3: the price hint of an MCP setup ---


@pytest.mark.parametrize("mode", ["protect", "sdk"])
def test_mcp_price_hint_names_a_tool(mode: str) -> None:
    api = modes.closing_lines(mode, "api", "summary")
    mcp = modes.closing_lines(mode, "mcp", "summary")
    assert "satsgate price /path=SATS" in api[-1] and "tool=SATS" not in api[-1]
    assert "satsgate price tool=SATS" in mcp[-1] and "/path=SATS" not in mcp[-1]
    assert mcp[-1] == api[-1].replace("/path=SATS", "tool=SATS")


def test_mcp_price_hint_on_cloudflare_and_price_takes_a_tool() -> None:
    lines = [cf.price_step(line) for line in modes.closing_lines("protect", "mcp", "summary", cloudflare=True)]
    assert any(line.startswith("To change a price, run satsgate price tool=SATS") and line.endswith(f"then redeploy with {cf.DEPLOY}.") for line in lines)
    assert parse_change("deep_search=25") == ("deep_search", 25)
    assert parse_change("/weather=15") == ("/weather", 15)


# --- item 4: a person gets a fix without --json and example values ---


@pytest.mark.parametrize(
    ("overrides", "person", "agent"),
    [
        ({"target": "cloudflare", "mode": "gate"}, "satsgate init --mode gate", fly_deploy.FIX_GATE),
        ({"target": "fly", "mode": "gate"}, "satsgate init --mode gate", fly_deploy.FIX_GATE),
        ({"target": "cloudflare", "app_name": "My_API"}, "satsgate init --target cloudflare --app-name my-api-satsgate", cf.FIX_NAME),
        (
            {"target": "fly", "mode": "proxy", "app_name": "My_API", "origin_url": "https://api.example.com"},
            "satsgate init --target fly --app-name my-api-satsgate --upstream https://api.example.com",
            fly_deploy.FIX_APP,
        ),
        (
            {"target": "fly", "mode": "proxy", "origin_url": "http://127.0.0.1:3000"},
            "satsgate init --target fly --upstream https://api.example.com",
            fly_deploy.FIX_UPSTREAM,
        ),
        ({"target": "cloudflare", "mode": "proxy"}, "satsgate init --target fly", cf.FIX_PROXY),
        ({"target": "cloudflare", "mode": "sdk"}, "satsgate init --target cloudflare --mode protect", cf.FIX_SDK),
    ],
)
def test_person_fix_and_json_fix(tmp_path: Path, core: Core, overrides: dict, person: str, agent: str) -> None:
    work = _folder(tmp_path, "agent-fix")
    code, body, out, err = invoke(work, core.transport, lightning_address=ADDRESS, framework=None, **overrides)
    assert code == 2, out + err
    assert body["fix"] == agent
    human = _folder(tmp_path, "person-fix")
    code, _body, out, err = invoke(human, core.transport, json_mode=False, kind="api", stdin=Scripted(["\n"], tty=True), framework=None, **overrides)
    assert code == 2, out + err
    lines = out.rstrip().splitlines()
    assert lines[-2] == person
    assert lines[-1] == "To open the Satsgate Dashboard, run: uvx satsgate"


def test_person_keeps_the_public_url_they_typed(tmp_path: Path, core: Core, first: tuple[Path, int]) -> None:
    work = _foreign(tmp_path, first, "gate-person")
    code, _body, out, err = _protect(
        work, core, mode="gate", public_url="https://shop.example.com", json_mode=False, accept_terms=False, stdin=Scripted(["n\n"], tty=True)
    )
    assert code == 3, out + err
    lines = out.rstrip().splitlines()
    assert lines[-2] == f"satsgate init --mode gate --public-url https://shop.example.com --api-url {API} --usdc=off --replace-api-key"
    assert lines[-1] == "To open the Satsgate Dashboard, run: uvx satsgate"


def test_replace_api_key_help_covers_the_missing_account_file() -> None:
    text = " ".join(build_parser().format_help().split()) + " " + " ".join(
        build_parser()._subparsers._group_actions[0].choices["init"].format_help().split()  # type: ignore[union-attr]
    )
    assert (
        "Replace SATSGATE_API_KEY in .env with a key for a new account: with --new-account, or when .env has a key "
        "and ~/.satsgate/account.env is missing." in text
    )


# --- item 5: two Cloudflare errors, in known_errors and in the docs ---


def test_cloudflare_known_errors_for_1010_and_the_wrangler_cache() -> None:
    items = cf.known_errors()
    assert [item["match"] for item in items[-2:]] == ["error code: 1010", "A permission error occurred while accessing the file system"]
    assert items[-1]["fix"] == f"export WRANGLER_CACHE_DIR=.wrangler/cache && {cf.DEPLOY_WITH_KEY}"
    assert "urllib" in items[-2]["meaning"] and "curl -i" in items[-2]["fix"]
    windows = cf.known_errors(windows=True)
    assert windows[-1]["fix"] == f"Set WRANGLER_CACHE_DIR to .wrangler\\cache, then run: {cf.DEPLOY_WINDOWS}"
    docs = (Path(__file__).resolve().parents[1] / "docs" / "deploy-cloudflare.md").read_text(encoding="utf-8")
    for item in items[-2:]:
        assert f"| `{item['match']}` | {item['meaning']} | {item['fix'].replace('|', chr(92) + '|')} |" in docs
    assert "error code: 1010` to the default User-Agent of Python's `urllib`" in docs


def test_secret_sweep_on_the_stop(tmp_path: Path, core: Core, first: tuple[Path, int]) -> None:
    work = _foreign(tmp_path, first, "sweep")
    account = core.account_key(first[0])
    code, body, out, err = _protect(work, core)
    assert code == 3
    text = json.dumps(body) + out + err
    assert _api_key(work) not in text and account not in text
