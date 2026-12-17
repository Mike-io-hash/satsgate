"""Proxies already published keep refusing every new 409, and 0.21.2 refuses a replay settle."""

from __future__ import annotations

import httpx
from eth_account import Account
from fastapi.testclient import TestClient

from satsgate_proxy.app import build_app
from satsgate_proxy.core_client import (
    CoreResult,
    _PUBLIC_CODE,
    _error_code,
    _json_body,
    _nonce_hex,
    _region,
    _x402_outcome,
    log,
)
from test_proxy_parity import SECRET, CoreBridge, Origin, _restricted, _settings
from test_rates import _use
from test_x402 import _buy, _install_poster, _load_app, _patch_dns, _payload, _poster, _verify_payee


def _x402_outcome_0_21_1(response: httpx.Response, *, settle: bool) -> CoreResult:
    """Frozen copy of ``_x402_outcome`` as published in satsgate-proxy 0.21.1.

    The two helpers it calls (``_json_body`` and ``_error_code``) are unchanged.
    """
    body = _json_body(response)
    error = _error_code(body)
    status = response.status_code
    region = _region(response, body)
    if region is not None:
        return region
    if status == 200 and not settle and body.get("serve") is True:
        try:
            amount = body.get("amount_usd_atomic")
            if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1:
                raise ValueError("amount")
            nonce = _nonce_hex(body.get("nonce"))
        except ValueError:
            log.warning("x402 verify response was missing the locked amount or nonce")
            return CoreResult(action="unavailable", error="paywall_unavailable")
        return CoreResult(action="serve", payment_hash=nonce, amount_usd_atomic=amount)
    if status == 200 and settle:
        header = response.headers.get("payment-response")
        encoded = header.strip() if isinstance(header, str) and header.strip() else body.get("payment_response")
        if not isinstance(encoded, str) or not encoded.strip() or any(char in encoded for char in "\r\n"):
            log.warning("x402 settle response had no PAYMENT-RESPONSE")
            return CoreResult(action="unavailable", error="paywall_unavailable")
        return CoreResult(action="settled", payment_response=encoded.strip())
    reason = body.get("reason")
    if not isinstance(reason, str) or not _PUBLIC_CODE.fullmatch(reason):
        reason = ""
    if status in {400, 402, 409} and _PUBLIC_CODE.fullmatch(error):
        log.info("x402 core rejected http %s error %s", status, error)
        return CoreResult(action="rejected", error=error, reason=reason, http_status=status)
    log.warning("x402 core unavailable http %s error %s", status, error or "unavailable")
    return CoreResult(action="unavailable", error="paywall_unavailable")


def _response(status: int, body: dict, **headers: str) -> httpx.Response:
    return httpx.Response(status, json=body, headers=headers)


def test_old_proxy_reply_logic_rejects_every_new_core_409() -> None:
    answers = [
        _response(409, {"ok": False, "error": "x402_in_progress", "retry_after_seconds": 5}, **{"retry-after": "5"}),
        _response(409, {"ok": False, "error": "x402_replay"}),
        _response(409, {"ok": False, "error": "x402_nonce_conflict"}),
    ]
    settle_replay = _response(
        409,
        {"ok": False, "error": "x402_replay"},
    )
    for response in (*answers, settle_replay):
        result = _x402_outcome_0_21_1(response, settle=response is settle_replay)
        assert result.action == "rejected"
        assert result.http_status == 409
        assert result.error == response.json()["error"]
        assert result.action != "serve"
        assert result.action != "settled"


def test_old_proxy_never_serves_twice_for_one_payment_against_the_new_core(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    _use(module, {"coinbase": "65000", "kraken": "65000", "bitstamp": "65000"})
    owner = Account.create()
    buyer = Account.create()
    _calls, post = _poster(buyer)
    _install_poster(post)
    origin = Origin()
    monkeypatch.setattr("satsgate_proxy.core_client._x402_outcome", _x402_outcome_0_21_1)
    with TestClient(module.app) as core:
        account = _buy(core)
        _verify_payee(core, account, owner)
        monkeypatch.setenv("SATSGATE_API_KEY", _restricted(core, account))
        monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", SECRET)
        settings = _settings(tmp_path, monkeypatch, x402=True)
        with TestClient(build_app(settings, transport=CoreBridge(module.app, origin))) as proxy:
            challenge = proxy.get("/blog/a")
            assert challenge.status_code == 402, challenge.text
            encoded = _payload(challenge.headers["payment-required"], buyer, challenge.json()["x402"]["expires_at"])
            first = proxy.get("/blog/a", headers={"PAYMENT-SIGNATURE": encoded})
            assert first.status_code == 200, first.text
            assert first.content == b"origin-ok"
            second = proxy.get("/blog/a", headers={"PAYMENT-SIGNATURE": encoded})
            assert second.status_code == 409, second.text
            assert second.json()["error"] == "x402_replay"
            assert len(origin.requests) == 1


def test_new_proxy_refuses_replay_true_with_409_x402_replay(tmp_path, monkeypatch) -> None:
    stub = _response(
        200,
        {"ok": True, "replay": True, "payment_response": "cGF5"},
        **{"payment-response": "cGF5"},
    )
    parsed = _x402_outcome(stub, settle=True)
    assert parsed.action == "rejected"
    assert parsed.error == "x402_replay"
    assert parsed.http_status == 409

    import satsgate_proxy.core_client as core_client

    async def verify(*_args, **_kwargs):
        return CoreResult(action="serve", amount_usd_atomic=10_000, payment_hash="ab" * 32)

    async def settle(*_args, **_kwargs):
        return _x402_outcome(stub, settle=True)

    monkeypatch.setattr(core_client, "verify_x402", verify)
    monkeypatch.setattr("satsgate_proxy.app.verify_x402", verify)
    monkeypatch.setattr(core_client, "settle_x402", settle)
    monkeypatch.setattr("satsgate_proxy.app.settle_x402", settle)
    module = _load_app(tmp_path)
    origin = Origin()
    with TestClient(module.app) as core:
        account = _buy(core)
        monkeypatch.setenv("SATSGATE_API_KEY", _restricted(core, account))
        monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", SECRET)
        settings = _settings(tmp_path, monkeypatch, x402=True)
        with TestClient(build_app(settings, transport=CoreBridge(module.app, origin))) as proxy:
            paid = proxy.get("/blog/a", headers={"PAYMENT-SIGNATURE": "signed-payment.txt"})
            assert paid.status_code == 409, paid.text
            assert paid.json()["error"] == "x402_replay"
            assert paid.content != b"origin-ok"
            assert "payment-response" not in {name.lower() for name in paid.headers}


def test_new_proxy_passes_retry_after_on_409(tmp_path, monkeypatch) -> None:
    waiting = _response(
        409,
        {"ok": False, "error": "x402_in_progress", "retry_after_seconds": 7},
        **{"retry-after": "7"},
    )
    parsed = _x402_outcome(waiting, settle=False)
    assert parsed.retry_after == 7

    import satsgate_proxy.core_client as core_client

    async def verify(*_args, **_kwargs):
        return _x402_outcome(waiting, settle=False)

    monkeypatch.setattr(core_client, "verify_x402", verify)
    monkeypatch.setattr("satsgate_proxy.app.verify_x402", verify)
    module = _load_app(tmp_path)
    origin = Origin()
    with TestClient(module.app) as core:
        account = _buy(core)
        monkeypatch.setenv("SATSGATE_API_KEY", _restricted(core, account))
        monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", SECRET)
        settings = _settings(tmp_path, monkeypatch, x402=True)
        with TestClient(build_app(settings, transport=CoreBridge(module.app, origin))) as proxy:
            paid = proxy.get("/blog/a", headers={"PAYMENT-SIGNATURE": "signed-payment.txt"})
            assert paid.status_code == 409, paid.text
            assert paid.json()["error"] == "x402_in_progress"
            assert paid.json()["retry_after_seconds"] == 7
            assert paid.headers["retry-after"] == "7"
            assert len(origin.requests) == 0
