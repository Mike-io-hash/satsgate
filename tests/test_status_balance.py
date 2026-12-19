"""satsgate status warns before the prepaid balance runs out."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import httpx

from init_harness import API, Closed
from satsgate.status import StatusOptions, run_status
from try_harness import Buf, Core, Health, StatusBound, status


class _PlansDown(httpx.BaseTransport):
    def __init__(self, inner: httpx.BaseTransport) -> None:
        self.inner = inner
        self.async_transport = getattr(inner, "async_transport", None)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/plans":
            return httpx.Response(503, json={"ok": False, "error": "unavailable"})
        return self.inner.handle_request(request)


def _open(core: Core, root: Path, address: str = "merchant@pay.example") -> tuple[str, int]:
    opened = core.http.post("/v1/accounts", json={})
    assert opened.status_code == 201, opened.text
    key = opened.json()["api_key"]
    folder = Path.home() / ".satsgate"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "account.env").write_text(f"SATSGATE_ACCOUNT_KEY={key}\n", encoding="utf-8")
    project = root / ".satsgate"
    project.mkdir(parents=True, exist_ok=True)
    (project / "project.json").write_text('{"name": "my-project", "id": 1, "account_fingerprint": "", "modes": ["proxy"]}\n', encoding="utf-8")
    paid = core.http.post(
        "/v1/client/payee",
        headers={"X-Api-Key": key},
        json={"payee_lightning_address": address},
    )
    assert paid.status_code == 200, paid.text
    client = core.http.get("/v1/client", headers={"X-Api-Key": key})
    assert client.status_code == 200, client.text
    return key, int(client.json()["client_id"])


def _balance(core: Core, client_id: int, msat: int) -> None:
    with sqlite3.connect(core.module.config.DB_PATH) as conn:
        conn.execute("UPDATE clients SET balance_msat = ? WHERE id = ?", (msat, client_id))


def _used(core: Core, used: int) -> None:
    with sqlite3.connect(core.module.config.DB_PATH) as conn:
        conn.execute("UPDATE quota_buckets SET used_unlocks = ?", (used,))


def _human(core: Core, root: Path) -> tuple[int, str]:
    stdout = Buf(tty=True)
    code = run_status(
        StatusOptions(api_url=API, json_mode=False, cwd=root),
        transport=StatusBound(core.transport, Health(False)),
        stdin=Closed(),
        stdout=stdout,
        stderr=Buf(),
    )
    return code, stdout.text()


def test_balance_low_warns_and_keeps_exit_zero(tmp_path: Path) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        _key, client_id = _open(core, root)
        _balance(core, client_id, 100_000)
        code, body, _out, _err = status(root, core)
        assert code == 0 and body["status"] == "ok"
        assert body["low_balance"] is True
        assert body["balance_advice"]["code"] == "balance_low"
        assert "balance_low" in body["warnings"]
        assert "balance_zero" not in body["warnings"]
        action = next(item for item in body["action_required"] if item["reason"] == "balance_low")
        assert action["command"] == "satsgate topup --sats 1000"
        assert action["detail"].startswith("Low balance: about ")
        assert "Top up:" not in action["detail"]
        assert body["balance_sats"] == "100.000"
        assert "quota" in body and "account" in body
        human_code, text = _human(core, root)
        assert human_code == 0
        assert "Low balance: about 50 paid unlocks left at the standard 2-sat rate. Top up: satsgate topup --sats 1000" in text
    finally:
        core.close()


def test_balance_zero_is_attention(tmp_path: Path) -> None:
    core = Core(tmp_path / "core")
    try:
        root = tmp_path / "shop"
        _key, client_id = _open(core, root)
        _balance(core, client_id, 0)
        _used(core, 500)
        code, body, _out, _err = status(root, core)
        assert code == 3 and body["status"] == "attention"
        assert body["low_balance"] is True
        assert "balance_zero" in body["warnings"]
        action = next(item for item in body["action_required"] if item["reason"] == "balance_zero")
        assert action["command"] == "satsgate topup --sats 1000"
        assert action["detail"] == (
            "Prepaid balance is zero and this month's free unlocks are used: buyers cannot pay until you top up."
        )
        human_code, text = _human(core, root)
        assert human_code == 3
        assert "Run: satsgate topup --sats 1000" in text
    finally:
        core.close()


def test_free_quota_low_and_plenty_and_unreadable_plans(tmp_path: Path) -> None:
    core = Core(tmp_path / "core")
    try:
        plenty = tmp_path / "plenty"
        _key, client_id = _open(core, plenty, "plenty@pay.example")
        _balance(core, client_id, 1_000_000)
        core.transport.requests.clear()
        code, body, _out, _err = status(plenty, core)
        assert code == 0 and body["low_balance"] is False and body["balance_advice"] is None
        assert "balance_low" not in body["warnings"]
        assert "free_quota_low" not in body["warnings"]
        assert not any(item.url.path == "/v1/plans" for item in core.transport.requests)
        assert "exit_code" in body and body["exit_code"] == 0

        fresh = tmp_path / "fresh"
        _open(core, fresh, "fresh@pay.example")
        core.transport.requests.clear()
        code, body, _out, _err = status(fresh, core)
        assert code == 0 and body["low_balance"] is False and "free_quota_low" not in body["warnings"]
        assert not any(item.url.path == "/v1/plans" for item in core.transport.requests)

        low = tmp_path / "low"
        _key, client_id = _open(core, low, "low@pay.example")
        _balance(core, client_id, 0)
        _used(core, 460)
        code, body, _out, _err = status(low, core)
        assert code == 0 and body["low_balance"] is True
        assert "free_quota_low" in body["warnings"]
        action = next(item for item in body["action_required"] if item["reason"] == "free_quota_low")
        assert action["command"] == "satsgate topup --sats 1000"
        assert "40 of 500" in action["detail"]
        human_code, text = _human(core, low)
        assert human_code == 0
        assert "Free quota running low: 40 of 500 free unlocks left this month." in text

        down = tmp_path / "down"
        _key, client_id = _open(core, down, "down@pay.example")
        _balance(core, client_id, 100_000)
        stdout = Buf()
        code = run_status(
            StatusOptions(api_url=API, json_mode=True, cwd=down),
            transport=StatusBound(_PlansDown(core.transport), Health(False)),
            stdin=Closed(),
            stdout=stdout,
            stderr=Buf(),
        )
        body = __import__("json").loads(stdout.text())
        assert code == 0 and body["low_balance"] is True
        action = next(item for item in body["action_required"] if item["reason"] == "balance_low")
        assert action["command"] == "satsgate topup"
    finally:
        core.close()
