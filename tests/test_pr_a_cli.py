"""CLI 0.15.0: JSON returns at once, Fly keeps the URL, prices list what is charged."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from init_harness import API, Scripted, folder_address, invoke, posts
from satsgate import catalog as price_table
from satsgate import modes
from satsgate.__main__ import run
from satsgate.envelope import finish
from satsgate.helpcmd import run_help
from satsgate.price import PriceOptions, parse_change, run_price
from satsgate.referral import run_referral
from satsgate.status import run_status
from satsgate_sdk.prices import PriceList
from test_topup import _account, _lud21, _run
from try_harness import ADDRESS, Answers, Buf, Core

PUBLIC = "https://api.example.com"
LOCAL = "http://127.0.0.1:18000"
CF_UPSTREAM_PROMPT = "Where does your API run while you set this up?"
ENVELOPE = ("schema_version", "ok", "exit_code", "status", "error", "next_steps", "action_required", "warnings")
INVOICE_KEYS = ("event", "invoice", "payment_hash", "amount_sats", "expires_at", "check_command")


def _owned_yaml(root: Path, upstream: str) -> None:
    table = price_table.new_catalog("api")
    text = price_table.render(
        table,
        api_url=API,
        upstream=upstream,
        public_base="http://127.0.0.1:8080",
        config="satsgate-proxy.yaml",
        start="x",
    )
    (root / "satsgate-proxy.yaml").write_text(text, encoding="utf-8")


def _hand_edit(root: Path) -> None:
    path = root / "satsgate-proxy.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "# edited by hand\n", encoding="utf-8")


@pytest.fixture()
def core(tmp_path: Path):
    started = Core(tmp_path / "core")
    try:
        yield started
    finally:
        started.close()


# --- topup and try do not block in JSON ---


def test_topup_json_returns_pending_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        _account(core, root)
        _lud21(core, monkeypatch, lambda: False)
        sleeps: list[float] = []
        code, body, _text, _err = _run(core, root, sats="1000", sleep=lambda seconds: sleeps.append(seconds))
        assert code == 0 and body["status"] == "pending"
        assert body["check_command"] == "satsgate topup --check --json"
        assert sleeps == []
        assert (Path.home() / ".satsgate" / "topup.json").is_file()
    finally:
        core.close()


def test_topup_wait_polls_and_both_flags_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        _account(core, root)
        flag = {"go": True}
        _lud21(core, monkeypatch, lambda: flag["go"])
        code, body, _text, _err = _run(core, root, sats="1000", wait=True, timeout=5)
        assert code == 0 and body["status"] == "paid"
        assert any(item.url.path.startswith("/v1/topup/status/") for item in core.transport.requests)
        code, body, _text, _err = _run(core, root, sats="1000", wait=True, no_wait=True)
        assert code == 2 and body["error"]["code"] == "wait_conflict"
        assert body["error"]["message"] == "Use --wait or --no-wait, not both."
        assert body["error"]["fix"] == "Run the command again with only one of them."
    finally:
        core.close()


def test_topup_json_resume_returns_at_once_and_check_ignores_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        _account(core, root)
        _lud21(core, monkeypatch, lambda: False)
        code, first, _text, _err = _run(core, root, sats="1000")
        assert code == 0 and first["status"] == "pending"
        sleeps: list[float] = []
        code, body, _text, _err = _run(core, root, sleep=lambda seconds: sleeps.append(seconds))
        assert code == 0 and body["status"] == "pending"
        assert body["invoice"]["payment_hash"] == first["invoice"]["payment_hash"]
        assert sleeps == []
        code, body, _text, _err = _run(core, root, check="", wait=True, sleep=lambda seconds: sleeps.append(seconds))
        assert code != 0 or body["status"] != "paid"
        assert sleeps == []
    finally:
        core.close()


def test_topup_human_still_waits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        _account(core, root)
        flag = {"go": True}
        _lud21(core, monkeypatch, lambda: flag["go"])
        code, _body, text, _err = _run(
            core,
            root,
            sats="1000",
            json_mode=False,
            stdin=Answers([]),
            stdout_tty=True,
            sleep=lambda _seconds: None,
        )
        assert code == 0
        assert "Paid." in text
    finally:
        core.close()


def test_try_json_returns_at_once_and_saves_the_pending_payment(core: Core, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from try_harness import run as try_run

    work = tmp_path / "shop"
    work.mkdir()
    paid = {"done": False}
    core.advertise_verify(monkeypatch, lambda: paid["done"])
    sleeps: list[float] = []

    async def record(seconds: float) -> None:
        sleeps.append(seconds)
        paid["done"] = True

    code, body, _out, err = try_run(work, core, sleep=record)
    assert code == 0, body
    assert body["status"] == "awaiting_payment"
    assert sleeps == []
    pending = work / ".satsgate" / "try.json"
    if not pending.is_file():
        pending = Path.home() / ".satsgate" / "try.json"
    assert pending.is_file()
    assert not err.startswith("invoice ")


def test_try_wait_prints_one_stderr_line_and_check_does_not_debit_again(
    core: Core, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from try_harness import run as try_run

    work = tmp_path / "shop"
    work.mkdir()
    paid = {"done": False}
    core.advertise_verify(monkeypatch, lambda: paid["done"])

    async def pay(_seconds: float) -> None:
        paid["done"] = True

    code, body, _out, err = try_run(work, core, wait=True, sleep=pay)
    assert code == 0, body
    assert body["status"] == "paid"
    event = json.loads(err.strip().splitlines()[0])
    assert tuple(event) == INVOICE_KEYS
    assert event["event"] == "invoice"
    assert event["check_command"].startswith("satsgate try --check ")
    pending = work / ".satsgate" / "try.json"
    if not pending.is_file():
        pending = Path.home() / ".satsgate" / "try.json"
    saved = json.loads(pending.read_text(encoding="utf-8"))
    assert saved["unlocked"]["free_unlocks_left"] == 499
    payment_hash = event["payment_hash"]
    code, again, _out, _err = try_run(work, core, check=payment_hash, lightning_address=None)
    assert code == 0, again
    assert again["paid"]["already_unlocked"] is True
    headers = {"X-Api-Key": core.account_key(work)}
    assert core.http.get("/v1/client", headers=headers).json()["quota_remaining"] == 499


def test_try_check_after_a_stopped_run_unlocks_once(core: Core, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from try_harness import run as try_run

    work = tmp_path / "shop"
    work.mkdir()
    core.advertise_verify(monkeypatch, lambda: True)
    code, body, _out, _err = try_run(work, core)
    assert code == 0 and body["status"] == "awaiting_payment"
    payment_hash = body["challenge"]["payment_hash"]
    code, done, _out, _err = try_run(work, core, check=payment_hash, lightning_address=None)
    assert code == 0, done
    assert done["paid"]["already_unlocked"] is False
    headers = {"X-Api-Key": core.account_key(work)}
    assert core.http.get("/v1/client", headers=headers).json()["quota_remaining"] == 499
    code, again, _out, _err = try_run(work, core, check=payment_hash, lightning_address=None)
    assert code == 0 and again["paid"]["already_unlocked"] is True
    assert core.http.get("/v1/client", headers=headers).json()["quota_remaining"] == 499


def test_try_wait_and_no_wait_conflict(core: Core, tmp_path: Path) -> None:
    from try_harness import run as try_run

    work = tmp_path / "shop"
    work.mkdir()
    code, body, _out, _err = try_run(work, core, wait=True, no_wait=True)
    assert code == 2
    assert body["error"]["code"] == "wait_conflict"
    assert body["error"]["message"] == "Use --wait or --no-wait, not both."
    assert body["error"]["fix"] == "Run the command again with only one of them."


# --- argparse ---


def _json_error(argv: list[str], capsys: pytest.CaptureFixture[str]) -> dict:
    with pytest.raises(SystemExit) as caught:
        run(argv)
    assert caught.value.code == 2
    captured = capsys.readouterr()
    assert captured.err == ""
    return json.loads(captured.out)


@pytest.mark.parametrize(
    "argv",
    [
        ["--json", "--bogus"],
        ["topup", "--sats", "--json"],
        ["init", "--json", "--mode"],
        ["init", "--json", "--target", "nope"],
    ],
)
def test_json_invalid_arguments_are_one_object(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    body = _json_error(argv, capsys)
    assert body["error"]["code"] == "invalid_arguments"
    assert body["exit_code"] == 2 and body["status"] == "usage" and body["ok"] is False
    assert body["next_steps"] == [body["error"]["fix"]]
    assert body["error"]["fix"].endswith("help --json")
    assert "\n" not in body["error"]["message"]
    assert body["action_required"] == [] and body["warnings"] == []


def test_topup_negative_sats_is_bad_amount_and_a_missing_sats_is_invalid_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(["topup", "--sats", "-5", "--json"]) == 2
    negative = json.loads(capsys.readouterr().out)
    assert negative["error"]["code"] == "bad_amount"
    assert negative["error"]["message"] == "The amount must be a whole number of sats, at least 1."
    missing = _json_error(["topup", "--sats", "--json"], capsys)
    assert missing["error"]["code"] == "invalid_arguments"


def test_invalid_arguments_without_json_stay_usage_text(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        run(["--bogus"])
    assert caught.value.code == 2
    captured = capsys.readouterr()
    assert "usage:" in captured.err
    assert captured.out == ""


def test_price_default_x_stays_a_price_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    assert run(["price", "--json", "--default", "x"]) == 2
    body = json.loads(capsys.readouterr().out)
    assert body["error"]["code"] == "bad_price"
    assert body["exit_code"] == 2


# --- Fly ---


def test_fly_typed_url_with_a_hand_edited_local_yaml_writes_nothing(core: Core, tmp_path: Path) -> None:
    work = tmp_path / "shop"
    work.mkdir()
    _owned_yaml(work, LOCAL)
    _hand_edit(work)
    before = {path.name: path.read_bytes() for path in work.iterdir()}
    code, body, out, err = invoke(
        work,
        core.transport,
        target="fly",
        kind="api",
        origin_url=None,
        json_mode=False,
        stdout_tty=True,
        stdin=Scripted([PUBLIC + "\n"], tty=True),
        accept_terms=True,
        lightning_address=ADDRESS,
        framework="none",
    )
    assert code == 3, out + err
    assert body is None or body["error"]["code"] == "file_exists"
    assert "set upstream.base_url" in out
    assert not (work / "fly.toml").exists()
    assert posts(core.transport, "/v1/accounts") == []
    assert {path.name: path.read_bytes() for path in work.iterdir()} == before


def test_fly_uses_a_hand_edited_public_upstream_without_asking(core: Core, tmp_path: Path) -> None:
    work = tmp_path / "shop"
    work.mkdir()
    _owned_yaml(work, PUBLIC)
    _hand_edit(work)
    code, _body, out, err = invoke(
        work,
        core.transport,
        target="fly",
        kind="api",
        origin_url=None,
        json_mode=False,
        stdout_tty=True,
        stdin=Scripted(["\n", "\n", "\n", "\n"], tty=True),
        accept_terms=True,
        lightning_address=ADDRESS,
        framework="none",
    )
    assert code == 0, out + err
    assert f"Fly will use the upstream already in satsgate-proxy.yaml: {PUBLIC}" in out
    assert "Your API URL:" not in err
    assert PUBLIC in (work / "satsgate-proxy.yaml").read_text(encoding="utf-8") or "kept" in out


def test_fly_backs_up_an_owned_local_yaml(core: Core, tmp_path: Path) -> None:
    work = tmp_path / "shop"
    work.mkdir()
    _owned_yaml(work, LOCAL)
    code, body, out, err = invoke(
        work,
        core.transport,
        target="fly",
        kind="api",
        origin_url=PUBLIC,
        accept_terms=True,
        lightning_address=ADDRESS,
        framework="none",
    )
    assert code == 0, out + err
    assert (work / "satsgate-proxy.yaml.bak").is_file()
    assert "127.0.0.1" in (work / "satsgate-proxy.yaml.bak").read_text(encoding="utf-8")
    assert body["files"]["satsgate-proxy.yaml.bak"] == "created"
    assert body["config_backup"] == "satsgate-proxy.yaml.bak"
    assert any(item.startswith("local_config_replaced: ") for item in body["warnings"])
    assert body["config_backup"] == "satsgate-proxy.yaml.bak"
    assert list(body)[-1] == "menu_command"
    _owned_yaml(work, LOCAL)
    code, again, out, err = invoke(
        work,
        core.transport,
        target="fly",
        kind="api",
        origin_url=PUBLIC,
        accept_terms=True,
        lightning_address=ADDRESS,
        framework="none",
    )
    assert code == 0, out + err
    assert (work / "satsgate-proxy.yaml.bak.1").is_file()
    assert again["config_backup"] == "satsgate-proxy.yaml.bak.1"


def test_fly_human_notice_and_first_run_has_no_backup(core: Core, tmp_path: Path) -> None:
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    code, body, _out, _err = invoke(
        fresh,
        core.transport,
        target="fly",
        kind="api",
        origin_url=PUBLIC,
        accept_terms=True,
        lightning_address=ADDRESS,
        framework="none",
    )
    assert code == 0, body
    assert "config_backup" not in body
    assert not list(fresh.glob("satsgate-proxy.yaml.bak*"))
    work = tmp_path / "local"
    work.mkdir()
    _owned_yaml(work, LOCAL)
    code, _body, out, err = invoke(
        work,
        core.transport,
        target="fly",
        kind="api",
        origin_url=None,
        json_mode=False,
        stdout_tty=True,
        stdin=Scripted([PUBLIC + "\n", "\n", "\n", "\n"], tty=True),
        accept_terms=True,
        lightning_address=folder_address(work),
        framework="none",
    )
    assert code == 0, out + err
    assert (
        "Backed up the existing satsgate-proxy.yaml to satsgate-proxy.yaml.bak "
        "and updated it for Fly. To use the local setup again, restore the backup."
    ) in out
    assert PUBLIC in (work / "satsgate-proxy.yaml").read_text(encoding="utf-8")


def test_fly_never_writes_fly_toml_for_a_private_address(core: Core, tmp_path: Path) -> None:
    work = tmp_path / "shop"
    work.mkdir()
    _owned_yaml(work, LOCAL)
    code, body, _out, _err = invoke(
        work,
        core.transport,
        target="fly",
        kind="api",
        origin_url=None,
        accept_terms=True,
        lightning_address=ADDRESS,
        framework="none",
    )
    assert code == 2, body
    assert body["error"]["code"] == "upstream_not_reachable_from_target"
    assert body["error"]["fix"] == body["fix"]
    assert not (work / "fly.toml").exists()
    assert not (work / ".satsgate").exists()
    typed = tmp_path / "typed"
    typed.mkdir()
    code, body, out, err = invoke(
        typed,
        core.transport,
        target="fly",
        kind="api",
        origin_url=None,
        json_mode=False,
        stdout_tty=True,
        stdin=Scripted([LOCAL + "\n", LOCAL + "\n", LOCAL + "\n"], tty=True),
        accept_terms=True,
        lightning_address=ADDRESS,
        framework="none",
    )
    assert code == 2, out + err
    assert not (typed / "fly.toml").exists()


# --- Cloudflare, prices file, proxy action ---


def test_cloudflare_asks_a_person_and_not_an_agent(core: Core, tmp_path: Path) -> None:
    prompt = "Where does your API run while you set this up? Press Enter to skip. (for example http://127.0.0.1:8000)"
    agent = tmp_path / "agent"
    agent.mkdir()
    (agent / "src").mkdir()
    (agent / "src" / "server.py").write_text("app = None\n", encoding="utf-8")
    code, body, _out, err = invoke(
        agent,
        core.transport,
        target="cloudflare",
        kind="api",
        accept_terms=True,
        lightning_address=ADDRESS,
        framework=None,
    )
    assert code == 0, body
    assert prompt not in err
    person = tmp_path / "person"
    person.mkdir()
    (person / "src").mkdir()
    (person / "src" / "server.py").write_text("app = None\n", encoding="utf-8")
    code, _body, out, err = invoke(
        person,
        core.transport,
        target="cloudflare",
        kind="api",
        json_mode=False,
        stdout_tty=True,
        stdin=Scripted(["not a url\n", "still bad\n", "nope\n"] + ["\n"] * 8, tty=True),
        accept_terms=True,
        lightning_address=folder_address(person),
        framework=None,
    )
    text = out + err
    assert code == 0, text
    assert err.count(prompt) == 3
    assert text.count("must be an http(s) URL") == 3


def test_prices_document_lists_detected_rows_at_the_effective_price() -> None:
    table = price_table.new_catalog("api")
    price_table.add_detected(table, ["/weather", "/stats"])
    price_table.apply_change(table, "/stats", "free", source="edited")
    before = {row.target: price_table.effective(table, row) for row in table.rows}
    document = modes.prices_document(table)
    assert document["prices"]["/weather"] == 20
    assert "/stats" in document["free"] and "/stats" not in document["prices"]
    assert "/health" in document["free"] and "/health" not in document["prices"]
    again = price_table.from_prices(document)
    assert modes.prices_document(again) == document
    loaded = PriceList.from_dict(document)
    for target, value in before.items():
        if target == "/**":
            continue
        found = loaded.lookup("GET", target)
        if value == "free":
            assert found is None
        else:
            assert found is not None and found.sats == int(value)


def test_proxy_json_gets_catalog_not_detected_and_gate_does_not(core: Core, tmp_path: Path) -> None:
    work = tmp_path / "proxy"
    work.mkdir()
    code, body, _out, _err = invoke(
        work, core.transport, kind="api", accept_terms=True, lightning_address=ADDRESS, framework="none"
    )
    assert code == 0, body
    action = next(item for item in body["action_required"] if item["reason"] == "catalog_not_detected")
    assert "Start your API (or pass --upstream URL)" in action["detail"]
    assert action["detail"].endswith(" If it listens on another port, add --upstream, for example --upstream http://127.0.0.1:8000.")
    assert action["command"].endswith(" --redetect")
    gate = tmp_path / "gate"
    gate.mkdir()
    _code, gate_body, _out, _err = invoke(
        gate,
        core.transport,
        mode="gate",
        public_url=PUBLIC,
        kind="api",
        accept_terms=True,
        lightning_address=ADDRESS,
        framework="none",
    )
    reasons = [item.get("reason") for item in (gate_body or {}).get("action_required") or []]
    assert "catalog_not_detected" not in reasons


def test_cloudflare_second_run_keeps_the_action_and_drops_empty_steps(core: Core, tmp_path: Path) -> None:
    work = tmp_path / "shop"
    work.mkdir()
    (work / "src").mkdir()
    (work / "src" / "server.py").write_text("app = None\n", encoding="utf-8")
    code, first, _out, _err = invoke(
        work,
        core.transport,
        target="cloudflare",
        kind="api",
        prices=[("/weather", 15)],
        accept_terms=True,
        lightning_address=ADDRESS,
        framework=None,
    )
    assert code == 0, first
    assert first["next_steps"][0] == "Deploy to Cloudflare: run target.commands."
    assert all(step.strip() and "uvicorn" not in step for step in first["next_steps"])
    code, second, _out, _err = invoke(
        work,
        core.transport,
        target="cloudflare",
        kind="api",
        usdc="off",
        accept_terms=True,
        lightning_address=ADDRESS,
        framework=None,
    )
    assert code == 0, second
    assert len(second["next_steps"]) < len(first["next_steps"])
    assert all(step.strip() and "uvicorn" not in step for step in second["next_steps"])
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "src").mkdir()
    (empty / "src" / "server.py").write_text("app = None\n", encoding="utf-8")
    code, once, _out, _err = invoke(
        empty, core.transport, target="cloudflare", kind="api", accept_terms=True, lightning_address=folder_address(empty), framework=None
    )
    assert code == 0, once
    assert any(item["reason"] == "catalog_not_detected" for item in once["action_required"])
    code, twice, _out, _err = invoke(
        empty, core.transport, target="cloudflare", kind="api", accept_terms=True, lightning_address=folder_address(empty), framework=None
    )
    assert code == 0, twice
    assert any(item["reason"] == "catalog_not_detected" for item in twice["action_required"])


# --- price remove and --default ---


def _prices(root: Path) -> None:
    table = price_table.new_catalog("api")
    price_table.add_detected(table, ["/weather", "/stats"])
    (root / ".satsgate").mkdir(exist_ok=True)
    modes.record_mode(root, "protect", "api", "my-prices.json")
    text = json.dumps(modes.prices_document(table), indent=2) + "\n"
    (root / "my-prices.json").write_text(text, encoding="utf-8")


def _price(root: Path, *changes: str, **kw) -> tuple[int, dict, str]:
    out = Buf()
    err = Buf()
    options = PriceOptions(
        changes=[parse_change(item) for item in changes],
        json_mode=True,
        prices="my-prices.json",
        cwd=root,
        **kw,
    )
    code = run_price(options, stdout=out, stderr=err)
    return code, json.loads(out.text()), (root / "my-prices.json").read_text(encoding="utf-8")


def test_price_remove_deletes_the_row_and_unknown_routes_exit_2(tmp_path: Path) -> None:
    _prices(tmp_path)
    code, body, text = _price(tmp_path, "/weather=remove")
    assert code == 0 and body["changes"][0]["removed"] is True
    assert body["changes"][0]["after"] == 20
    document = json.loads(text)
    assert "/weather" not in document["prices"]
    loaded = price_table.from_prices(document)
    assert loaded.find("/weather") is None
    code, body, _text = _price(tmp_path, "/missing=remove")
    assert code == 2 and body["error"]["code"] == "bad_price"


def test_price_default_pins_inherited_rows_and_dry_run_writes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "proxy"
    root.mkdir()
    table = price_table.new_catalog("api")
    price_table.add_detected(table, ["/weather", "/stats"])
    text = price_table.render(
        table,
        api_url=API,
        upstream=LOCAL,
        public_base="http://127.0.0.1:8080",
        config="satsgate-proxy.yaml",
        start="x",
    )
    path = root / "satsgate-proxy.yaml"
    path.write_text(text, encoding="utf-8")
    out = Buf(tty=True)
    options = PriceOptions(default=12, json_mode=False, cwd=root)
    assert run_price(options, stdout=out, stderr=Buf()) == 0
    assert "2 listed routes keep their price; only routes that are not listed now cost 12 sats." in out.text()
    written = path.read_text(encoding="utf-8")
    assert "price_sats: 12" in written
    loaded = price_table.from_yaml(__import__("yaml").safe_load(written))
    weather = loaded.find("/weather")
    assert weather is not None and weather.price == 20
    fresh = tmp_path / "dry"
    fresh.mkdir()
    (fresh / "satsgate-proxy.yaml").write_text(text, encoding="utf-8")
    before = (fresh / "satsgate-proxy.yaml").read_bytes()
    out = Buf()
    options = PriceOptions(
        changes=[("/stats", 7)],
        default=12,
        json_mode=True,
        dry_run=True,
        cwd=fresh,
    )
    assert run_price(options, stdout=out, stderr=Buf()) == 0
    body = json.loads(out.text())
    assert body["status"] == "dry_run"
    assert "/weather" in body["pinned"] and "/stats" not in body["pinned"]
    assert (fresh / "satsgate-proxy.yaml").read_bytes() == before


# --- envelope ---


def test_finish_appends_missing_keys_and_keeps_order() -> None:
    body = {"schema_version": 1, "ok": True, "name": "kept"}
    finish(body, status="shown")
    assert list(body) == [
        "schema_version",
        "ok",
        "name",
        "status",
        "error",
        "next_steps",
        "action_required",
        "warnings",
        "menu_command",
    ]
    assert body["name"] == "kept" and body["error"] is None


@pytest.mark.parametrize(
    "argv",
    [
        ["topup", "--json"],
        ["try", "--json"],
        ["price", "--json"],
        ["status", "--json"],
        ["referral", "--json"],
        ["help", "--json"],
        ["init", "--json"],
    ],
)
def test_every_json_command_has_the_common_keys(argv: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    code = run(argv)
    assert code in {0, 2, 3}
    body = json.loads(capsys.readouterr().out)
    for key in ENVELOPE:
        assert key in body
    if argv[0] == "help":
        old = ["schema_version", "ok", "exit_code", "version", "invocation", "commands", "links"]
        assert list(body)[: len(old)] == old
        assert body["status"] == "ok" and body["error"] is None


def test_help_json_and_referral_error_object(tmp_path: Path) -> None:
    from satsgate.referral import ReferralOptions
    from satsgate.status import StatusOptions

    out = Buf()
    assert run_help(json_mode=True, stdout=out, stderr=Buf()) == 0
    body = json.loads(out.text())
    assert body["status"] == "ok" and body["warnings"] == [] and body["action_required"] == []
    fresh = Buf()
    assert run_referral(ReferralOptions(json_mode=True, cwd=tmp_path), stdout=fresh, stderr=Buf()) == 2
    payload = json.loads(fresh.text())
    assert payload["error"]["code"] == "missing_account"
    assert payload["detail"] == payload["error"]["message"]
    assert payload["fix"] == payload["error"]["fix"]
    assert payload["status"] == "error"
    assert payload["next_steps"] == [payload["fix"]]
    status_out = Buf()
    assert run_status(StatusOptions(json_mode=True, cwd=tmp_path), stdout=status_out, stderr=Buf()) == 2
    status_body = json.loads(status_out.text())
    for key in ENVELOPE:
        assert key in status_body


def _prices_path(work: Path, mode: str) -> Path:
    if mode == "cloudflare":
        return work / "src" / "satsgate-prices.json"
    return work / "satsgate-prices.json"


@pytest.mark.parametrize("mode", ["protect", "sdk", "cloudflare"])
def test_init_after_price_default_keeps_the_saved_default(core: Core, tmp_path: Path, mode: str) -> None:
    work = tmp_path / mode
    work.mkdir()
    if mode == "cloudflare":
        (work / "src").mkdir()
        (work / "src" / "server.py").write_text("app = None\n", encoding="utf-8")
    base: dict[str, object] = {
        "kind": "api",
        "accept_terms": True,
        "lightning_address": ADDRESS,
        "framework": None if mode == "cloudflare" else "none",
    }
    if mode == "cloudflare":
        base["target"] = "cloudflare"
    else:
        base["mode"] = mode
    code, body, out, err = invoke(work, core.transport, **base)
    assert code == 0 and body["status"] == "ready", out + err
    assert run_price(PriceOptions(default=25, json_mode=True, cwd=work), stdout=Buf(), stderr=Buf()) == 0
    prices = _prices_path(work, mode)
    assert json.loads(prices.read_text(encoding="utf-8"))["default_sats"] == 25
    for usdc in (None, "test"):
        again = dict(base)
        if usdc is not None:
            again["usdc"] = usdc
        code, body, out, err = invoke(work, core.transport, **again)
        assert code == 0 and body["status"] == "ready", out + err
        assert json.loads(prices.read_text(encoding="utf-8"))["default_sats"] == 25


def test_cloudflare_rerun_with_listed_routes_does_not_ask_where_the_api_runs(core: Core, tmp_path: Path) -> None:
    work = tmp_path / "shop"
    work.mkdir()
    (work / "src").mkdir()
    (work / "src" / "server.py").write_text("app = None\n", encoding="utf-8")
    code, body, out, err = invoke(
        work,
        core.transport,
        target="cloudflare",
        kind="api",
        prices=[("/weather", 15)],
        accept_terms=True,
        lightning_address=ADDRESS,
        framework=None,
    )
    assert code == 0 and body["status"] == "ready", out + err
    code, _body, out, err = invoke(
        work,
        core.transport,
        target="cloudflare",
        kind="api",
        json_mode=False,
        stdout_tty=True,
        stdin=Scripted(["\n"] * 8, tty=True),
        accept_terms=True,
        lightning_address=ADDRESS,
        framework=None,
    )
    assert code == 0, out + err
    assert CF_UPSTREAM_PROMPT not in out + err


def test_price_default_unchanged_reports_no_pinned_routes(tmp_path: Path) -> None:
    root = tmp_path / "proxy"
    root.mkdir()
    table = price_table.new_catalog("api")
    price_table.add_detected(table, ["/weather", "/stats"])
    text = price_table.render(
        table,
        api_url=API,
        upstream=LOCAL,
        public_base="http://127.0.0.1:8080",
        config="satsgate-proxy.yaml",
        start="x",
    )
    (root / "satsgate-proxy.yaml").write_text(text, encoding="utf-8")
    out = Buf()
    assert run_price(PriceOptions(default=20, json_mode=True, cwd=root), stdout=out, stderr=Buf()) == 0
    body = json.loads(out.text())
    assert body["status"] == "unchanged"
    assert body["pinned"] == []
