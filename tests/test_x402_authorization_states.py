"""x402 verify and settle stay bound to one signature and one serve at a time."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import httpx
from eth_account import Account
from fastapi.testclient import TestClient

from test_x402 import _buy, _gate, _install_poster, _load_app, _patch_dns, _payload, _poster, _verify_payee


def _merchant(tmp_path, monkeypatch):
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    return module


def _open(module):
    http = TestClient(module.app)
    http.__enter__()
    key = _buy(http)
    owner = Account.create()
    _verify_payee(http, key, owner)
    saved = http.post(
        "/v1/client/payee",
        headers={"X-Api-Key": key},
        json={"payee_lightning_address": "merchant@pay.example"},
    )
    assert saved.status_code == 200, saved.text
    return http, key


def _challenge(http, key: str, *, resource: str, amount: int, url: str):
    offered = http.post(
        "/v1/paywall/challenge",
        headers={"X-Api-Key": key},
        json={
            "resource": resource,
            "amount_sats": amount,
            "x402": True,
            "x402_mode": "test",
            "resource_url": url,
        },
    )
    assert offered.status_code == 200, offered.text
    assert offered.json().get("payment_required")
    return offered


def _verify(http, key: str, *, resource: str, url: str, encoded: str):
    return http.post(
        "/v1/paywall/x402/verify",
        headers={"X-Api-Key": key},
        json={"resource": resource, "resource_url": url, "payment_signature": encoded},
    )


def _settle(http, key: str, *, resource: str, url: str, encoded: str):
    return http.post(
        "/v1/paywall/x402/settle",
        headers={"X-Api-Key": key},
        json={"resource": resource, "resource_url": url, "payment_signature": encoded},
    )


def _row(module):
    with sqlite3.connect(module.config.DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute("SELECT state, credit_charged, signature_sha256, serve_lease_until FROM x402_authorizations").fetchone()


def test_late_verify_never_reopens_a_settled_authorization(tmp_path, monkeypatch) -> None:
    module = _merchant(tmp_path, monkeypatch)
    buyer = Account.create()
    started = threading.Event()
    release = threading.Event()
    seen = {"verify": 0}

    def post(url, body):
        if url.endswith("/verify"):
            seen["verify"] += 1
            if seen["verify"] == 1:
                started.set()
                assert release.wait(5)
            return {"isValid": True, "payer": buyer.address}
        return {"success": True, "transaction": "0x" + "cd" * 32, "payer": buyer.address, "network": "eip155:84532"}

    _install_poster(post)
    http, key = _open(module)
    try:
        resource = "blog/post"
        url = "https://api.example/blog/post"
        offered = _challenge(http, key, resource=resource, amount=21, url=url)
        encoded = _payload(offered.json()["payment_required"], buyer, offered.json()["x402"]["expires_at"])
        holder = {}

        def late():
            holder["response"] = _verify(http, key, resource=resource, url=url, encoded=encoded)

        thread = threading.Thread(target=late)
        thread.start()
        assert started.wait(5)
        with sqlite3.connect(module.config.DB_PATH) as conn:
            conn.execute("UPDATE x402_authorizations SET updated_at = updated_at - 100")
            conn.commit()
        served = _verify(http, key, resource=resource, url=url, encoded=encoded)
        assert served.status_code == 200, served.text
        assert served.json()["serve"] is True
        settled = _settle(http, key, resource=resource, url=url, encoded=encoded)
        assert settled.status_code == 200, settled.text
        release.set()
        thread.join(5)
        assert holder["response"].status_code == 409
        assert holder["response"].json()["error"] == "x402_replay"
        row = _row(module)
        assert (row["state"], int(row["credit_charged"])) == ("settled", 1)
        for _ in range(5):
            again = _verify(http, key, resource=resource, url=url, encoded=encoded)
            assert again.status_code == 409
            assert again.json()["error"] == "x402_replay"
    finally:
        release.set()
        http.__exit__(None, None, None)


def test_one_payment_serves_one_request_at_a_time(tmp_path, monkeypatch) -> None:
    module = _merchant(tmp_path, monkeypatch)
    buyer = Account.create()
    _calls, post = _poster(buyer)
    _install_poster(post)
    http, key = _open(module)
    try:
        resource = "blog/post"
        url = "https://api.example/blog/post"
        offered = _challenge(http, key, resource=resource, amount=21, url=url)
        encoded = _payload(offered.json()["payment_required"], buyer, offered.json()["x402"]["expires_at"])
        barrier = threading.Barrier(6)
        results: list[httpx.Response | None] = [None] * 6

        def once(index: int) -> None:
            barrier.wait(5)
            results[index] = http.post(
                "/v1/paywall/x402/verify",
                headers={"X-Api-Key": key},
                json={"resource": resource, "resource_url": url, "payment_signature": encoded},
            )

        threads = [threading.Thread(target=once, args=(index,)) for index in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        serves = [item for item in results if item is not None and item.status_code == 200 and item.json().get("serve") is True]
        waiting = [item for item in results if item is not None and item.status_code == 409]
        assert len(serves) == 1
        assert len(waiting) == 5
        for item in waiting:
            body = item.json()
            assert body["error"] == "x402_in_progress"
            assert 1 <= int(body["retry_after_seconds"]) <= 30
            assert item.headers["retry-after"] == str(body["retry_after_seconds"])
    finally:
        http.__exit__(None, None, None)


def test_serve_lease_expires_and_the_same_signature_can_retry(tmp_path, monkeypatch) -> None:
    module = _merchant(tmp_path, monkeypatch)
    buyer = Account.create()
    calls, post = _poster(buyer)
    _install_poster(post)
    http, key = _open(module)
    try:
        resource = "blog/post"
        url = "https://api.example/blog/post"
        offered = _challenge(http, key, resource=resource, amount=21, url=url)
        encoded = _payload(offered.json()["payment_required"], buyer, offered.json()["x402"]["expires_at"])
        first = _verify(http, key, resource=resource, url=url, encoded=encoded)
        assert first.status_code == 200 and first.json()["serve"] is True
        verifies = sum(1 for url_called, _body in calls if str(url_called).endswith("/verify"))
        with sqlite3.connect(module.config.DB_PATH) as conn:
            conn.execute("UPDATE x402_authorizations SET serve_lease_until = serve_lease_until - 31")
            conn.commit()
        second = _verify(http, key, resource=resource, url=url, encoded=encoded)
        assert second.status_code == 200, second.text
        assert second.json()["serve"] is True
        assert sum(1 for url_called, _body in calls if str(url_called).endswith("/verify")) == verifies
    finally:
        http.__exit__(None, None, None)


def test_failed_settle_frees_the_lease_for_an_immediate_retry(tmp_path, monkeypatch) -> None:
    module = _merchant(tmp_path, monkeypatch)
    buyer = Account.create()
    calls = []

    def post(url, body):
        calls.append(url)
        if url.endswith("/verify"):
            return {"isValid": True, "payer": buyer.address}
        return {"success": False, "errorReason": "temporary"}

    _install_poster(post)
    http, key = _open(module)
    try:
        resource = "blog/post"
        url = "https://api.example/blog/post"
        offered = _challenge(http, key, resource=resource, amount=21, url=url)
        encoded = _payload(offered.json()["payment_required"], buyer, offered.json()["x402"]["expires_at"])
        assert _verify(http, key, resource=resource, url=url, encoded=encoded).status_code == 200
        failed = _settle(http, key, resource=resource, url=url, encoded=encoded)
        assert failed.status_code == 402
        before = sum(1 for item in calls if item.endswith("/verify"))
        again = _verify(http, key, resource=resource, url=url, encoded=encoded)
        assert again.status_code == 200, again.text
        assert again.json()["serve"] is True
        assert sum(1 for item in calls if item.endswith("/verify")) == before
    finally:
        http.__exit__(None, None, None)


def test_different_signature_same_nonce_is_nonce_conflict_without_facilitator_call(tmp_path, monkeypatch) -> None:
    module = _merchant(tmp_path, monkeypatch)
    buyer = Account.create()
    calls, post = _poster(buyer)
    _install_poster(post)
    http, key = _open(module)
    try:
        cheap = _challenge(http, key, resource="blog/cheap", amount=21, url="https://api.example/cheap")
        costly = _challenge(http, key, resource="blog/costly", amount=50, url="https://api.example/costly")
        nonce = "0x" + "cd" * 32
        cheap_sig = _payload(
            cheap.json()["payment_required"],
            buyer,
            cheap.json()["x402"]["expires_at"],
            authorization={"nonce": nonce},
        )
        costly_sig = _payload(
            costly.json()["payment_required"],
            buyer,
            costly.json()["x402"]["expires_at"],
            authorization={"nonce": nonce},
        )
        served = _verify(http, key, resource="blog/cheap", url="https://api.example/cheap", encoded=cheap_sig)
        assert served.status_code == 200 and served.json()["serve"] is True
        before = len(calls)
        conflict = _verify(http, key, resource="blog/costly", url="https://api.example/costly", encoded=costly_sig)
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["error"] == "x402_nonce_conflict"
        assert len(calls) == before
        assert conflict.json().get("serve") is not True
    finally:
        http.__exit__(None, None, None)


def test_settle_with_a_different_signature_is_nonce_conflict(tmp_path, monkeypatch) -> None:
    module = _merchant(tmp_path, monkeypatch)
    buyer = Account.create()
    _calls, post = _poster(buyer)
    _install_poster(post)
    http, key = _open(module)
    try:
        offered = _challenge(http, key, resource="blog/post", amount=21, url="https://api.example/blog/post")
        nonce = "0x" + "ef" * 32
        first = _payload(
            offered.json()["payment_required"],
            buyer,
            offered.json()["x402"]["expires_at"],
            authorization={"nonce": nonce},
            signature="0x" + "11" * 65,
        )
        other = _payload(
            offered.json()["payment_required"],
            buyer,
            offered.json()["x402"]["expires_at"],
            authorization={"nonce": nonce},
            signature="0x" + "22" * 65,
        )
        assert _verify(http, key, resource="blog/post", url="https://api.example/blog/post", encoded=first).status_code == 200
        conflict = _settle(http, key, resource="blog/post", url="https://api.example/blog/post", encoded=other)
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["error"] == "x402_nonce_conflict"
    finally:
        http.__exit__(None, None, None)


def test_settling_answers_in_progress_with_retry_after(tmp_path, monkeypatch) -> None:
    module = _merchant(tmp_path, monkeypatch)
    buyer = Account.create()
    _calls, post = _poster(buyer)
    _install_poster(post)
    http, key = _open(module)
    try:
        offered = _challenge(http, key, resource="blog/post", amount=21, url="https://api.example/blog/post")
        encoded = _payload(offered.json()["payment_required"], buyer, offered.json()["x402"]["expires_at"])
        assert _verify(http, key, resource="blog/post", url="https://api.example/blog/post", encoded=encoded).status_code == 200
        with sqlite3.connect(module.config.DB_PATH) as conn:
            conn.execute("UPDATE x402_authorizations SET state = 'settling', updated_at = strftime('%s','now')")
            conn.commit()
        waiting = _verify(http, key, resource="blog/post", url="https://api.example/blog/post", encoded=encoded)
        assert waiting.status_code == 409, waiting.text
        body = waiting.json()
        assert body["error"] == "x402_in_progress"
        assert isinstance(body["retry_after_seconds"], int) and body["retry_after_seconds"] >= 1
        assert waiting.headers["retry-after"] == str(body["retry_after_seconds"])
    finally:
        http.__exit__(None, None, None)


def test_http_settle_of_a_settled_payment_is_409_x402_replay(tmp_path, monkeypatch) -> None:
    module = _merchant(tmp_path, monkeypatch)
    buyer = Account.create()
    _calls, post = _poster(buyer)
    _install_poster(post)
    http, key = _open(module)
    try:
        offered = _challenge(http, key, resource="blog/post", amount=21, url="https://api.example/blog/post")
        encoded = _payload(offered.json()["payment_required"], buyer, offered.json()["x402"]["expires_at"])
        assert _verify(http, key, resource="blog/post", url="https://api.example/blog/post", encoded=encoded).status_code == 200
        first = _settle(http, key, resource="blog/post", url="https://api.example/blog/post", encoded=encoded)
        assert first.status_code == 200, first.text
        assert first.headers.get("payment-response")
        replay = _settle(http, key, resource="blog/post", url="https://api.example/blog/post", encoded=encoded)
        assert replay.status_code == 409, replay.text
        assert replay.json() == {"ok": False, "error": "x402_replay"}
        assert "payment-response" not in {name.lower() for name in replay.headers}
    finally:
        http.__exit__(None, None, None)


def test_hosted_gate_returns_the_same_receipt_for_a_repeated_signature(tmp_path, monkeypatch) -> None:
    module = _merchant(tmp_path, monkeypatch)
    buyer = Account.create()
    _calls, post = _poster(buyer)
    _install_poster(post)
    http, key = _open(module)
    try:
        created = http.post(
            "/v1/sites",
            headers={"X-Api-Key": key},
            json={"slug": "my-shop", "display_name": "My Shop", "origin_url": "https://origin.example", "listed": False},
        )
        assert created.status_code == 200, created.text
        http.post(
            "/v1/sites/my-shop/routes",
            headers={"X-Api-Key": key},
            json={"path": "/paid", "price_currency": "usd", "price_usd_atomic": 10_000},
        )
        http.post("/v1/admin/sites/my-shop/approve", headers={"X-Admin-Token": "test-admin-token"})
        http.patch(
            "/v1/sites/my-shop",
            headers={"X-Api-Key": key},
            json={"rail_x402": True, "rail_lightning": False, "x402_mode": "test"},
        )
        quoted = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/paid"})
        encoded = _payload(quoted.headers["payment-required"], buyer, quoted.json()["expires_at"])
        first = _gate(
            http,
            "POST",
            "/internal/gate/x402/receipt",
            json={"slug": "my-shop", "path": "/paid", "payment_signature": encoded},
        )
        second = _gate(
            http,
            "POST",
            "/internal/gate/x402/receipt",
            json={"slug": "my-shop", "path": "/paid", "payment_signature": encoded},
        )
        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        assert first.json()["receipt"] == second.json()["receipt"]
    finally:
        http.__exit__(None, None, None)


def test_pre_release_row_without_signature_hash_can_still_settle(tmp_path, monkeypatch) -> None:
    module = _merchant(tmp_path, monkeypatch)
    buyer = Account.create()
    _calls, post = _poster(buyer)
    _install_poster(post)
    http, key = _open(module)
    try:
        offered = _challenge(http, key, resource="blog/post", amount=21, url="https://api.example/blog/post")
        encoded = _payload(offered.json()["payment_required"], buyer, offered.json()["x402"]["expires_at"])
        assert _verify(http, key, resource="blog/post", url="https://api.example/blog/post", encoded=encoded).status_code == 200
        with sqlite3.connect(module.config.DB_PATH) as conn:
            conn.execute("UPDATE x402_authorizations SET signature_sha256 = NULL")
            conn.commit()
        settled = _settle(http, key, resource="blog/post", url="https://api.example/blog/post", encoded=encoded)
        assert settled.status_code == 200, settled.text
        assert _row(module)["state"] == "settled"
    finally:
        http.__exit__(None, None, None)


def test_pre_release_row_without_signature_hash_is_nonce_conflict_on_verify(tmp_path, monkeypatch) -> None:
    module = _merchant(tmp_path, monkeypatch)
    buyer = Account.create()
    calls, post = _poster(buyer)
    _install_poster(post)
    http, key = _open(module)
    try:
        offered = _challenge(http, key, resource="blog/post", amount=21, url="https://api.example/blog/post")
        encoded = _payload(offered.json()["payment_required"], buyer, offered.json()["x402"]["expires_at"])
        assert _verify(http, key, resource="blog/post", url="https://api.example/blog/post", encoded=encoded).status_code == 200
        with sqlite3.connect(module.config.DB_PATH) as conn:
            conn.execute("UPDATE x402_authorizations SET signature_sha256 = NULL")
            conn.commit()
        before = len(calls)
        conflict = _verify(http, key, resource="blog/post", url="https://api.example/blog/post", encoded=encoded)
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["error"] == "x402_nonce_conflict"
        assert len(calls) == before
    finally:
        http.__exit__(None, None, None)


def test_no_unconditional_state_writes_remain() -> None:
    root = Path(__file__).resolve().parents[1] / "app"
    found = False
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        key = "set_authorization_state("
        start = 0
        while True:
            index = text.find(key, start)
            if index < 0:
                break
            line_start = text.rfind("\n", 0, index) + 1
            if text[line_start:index].lstrip().startswith("def "):
                start = index + len(key)
                continue
            depth = 0
            end = index
            for cursor in range(index + len(key) - 1, len(text)):
                if text[cursor] == "(":
                    depth += 1
                elif text[cursor] == ")":
                    depth -= 1
                    if depth == 0:
                        end = cursor
                        break
            call = text[index : end + 1]
            found = True
            assert "expect=" in call, f"{path}:{call}"
            start = end + 1
    assert found
