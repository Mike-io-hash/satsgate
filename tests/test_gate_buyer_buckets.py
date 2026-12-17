"""Hosted-gate buyer limits use address buckets and keep a 409 wait."""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from satsgate_gate.app import _failure, create_app
from satsgate_gate.client_ip import buyer_bucket
from satsgate_gate.core_client import _receipt_result
from test_satsgate_gate import _CoreOnly, _close, _load_app, _patch_dns, _prepare, _settings


def _gate(core_app, settings):
    core_client = httpx.AsyncClient(transport=_CoreOnly(core_app), base_url=settings.core_base_url, timeout=5)
    gate = create_app(settings)
    gate.state.core_client = core_client
    return TestClient(gate), core_client


def test_buyers_in_one_ipv4_24_share_a_bucket(tmp_path, monkeypatch) -> None:
    assert buyer_bucket("::ffff:203.0.113.9", "testclient") == "v4:203.0.113.0/24"
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    settings = _settings(rl_per_buyer=2, rl_per_site=0, rl_test_per_buyer=0, rl_test_per_site=0)
    gate, core_client = _gate(module.app, settings)
    try:
        with TestClient(module.app) as core, gate as http:
            _prepare(core)
            statuses = []
            for host in ("203.0.113.10", "203.0.113.20", "203.0.113.30", "203.0.114.1"):
                response = http.get("/my-shop/blog/post", headers={"X-Forwarded-For": host})
                statuses.append(response.status_code)
            assert statuses[:2] == [402, 402]
            assert statuses[2] == 429
            assert statuses[3] == 402
    finally:
        _close(core_client)


def test_buyers_in_one_ipv6_64_share_a_bucket(tmp_path, monkeypatch) -> None:
    assert buyer_bucket("2001:db8:1:2::1", "testclient") == buyer_bucket("2001:db8:1:2::abcd", "testclient")
    assert buyer_bucket("2001:db8:1:2::1", "testclient") != buyer_bucket("2001:db8:1:3::1", "testclient")
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    settings = _settings(rl_per_buyer=2, rl_per_site=0, rl_test_per_buyer=0, rl_test_per_site=0)
    gate, core_client = _gate(module.app, settings)
    try:
        with TestClient(module.app) as core, gate as http:
            _prepare(core)
            first = http.get("/my-shop/blog/post", headers={"X-Forwarded-For": "2001:db8:1:2::1"})
            second = http.get("/my-shop/blog/post", headers={"X-Forwarded-For": "2001:db8:1:2::abcd"})
            third = http.get("/my-shop/blog/post", headers={"X-Forwarded-For": "2001:db8:1:2::9"})
            other = http.get("/my-shop/blog/post", headers={"X-Forwarded-For": "2001:db8:1:3::1"})
            assert first.status_code == 402
            assert second.status_code == 402
            assert third.status_code == 429
            assert other.status_code == 402
    finally:
        _close(core_client)


def test_buyer_limit_runs_before_the_site_lookup(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    calls = {"n": 0}
    import satsgate_gate.app as gate_app

    real = gate_app.fetch_status

    async def wrapped(*args, **kwargs):
        calls["n"] += 1
        return await real(*args, **kwargs)

    monkeypatch.setattr(gate_app, "fetch_status", wrapped)
    settings = _settings(rl_per_buyer=1, rl_per_site=0)
    gate, core_client = _gate(module.app, settings)
    try:
        with TestClient(module.app) as core, gate as http:
            _prepare(core)
            first = http.get("/my-shop/blog/post", headers={"X-Forwarded-For": "198.51.100.8"})
            seen = calls["n"]
            assert first.status_code == 402
            assert seen >= 1
            limited = http.get("/my-shop/blog/post", headers={"X-Forwarded-For": "198.51.100.9"})
            assert limited.status_code == 429
            assert calls["n"] == seen
    finally:
        _close(core_client)


def test_paid_requests_are_not_refused_by_the_per_site_limit(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    settings = _settings(rl_per_site=1, rl_per_buyer=0, rl_test_per_site=1, rl_test_per_buyer=0)
    gate, core_client = _gate(module.app, settings)
    try:
        with TestClient(module.app) as core, gate as http:
            _prepare(core)
            first = http.get("/my-shop/blog/post")
            assert first.status_code == 402
            blocked = http.get("/my-shop/blog/post")
            assert blocked.status_code == 429
            paid = http.get("/my-shop/blog/post", headers={"PAYMENT-SIGNATURE": "signed-payment"})
            assert paid.status_code != 429
            l402 = http.get("/my-shop/blog/post", headers={"Authorization": "L402 macaroon"})
            assert l402.status_code != 429
    finally:
        _close(core_client)


def test_core_409_keeps_retry_after() -> None:
    response = httpx.Response(
        409,
        json={"ok": False, "error": "x402_in_progress", "retry_after_seconds": 4},
        headers={"retry-after": "4"},
    )
    result = _receipt_result(response, default_retry=1)
    assert result.action == "rejected"
    assert result.http_status == 409
    assert result.error == "x402_in_progress"
    assert result.retry_after == 4
    rendered = _failure(result, _settings())
    assert rendered.status_code == 409
    payload = rendered.body
    import json
    body = json.loads(payload)
    assert body["retry_after_seconds"] == 4
    assert rendered.headers["retry-after"] == "4"
    assert rendered.headers["cache-control"] == "no-store"


def test_test_mode_site_limits_are_unchanged(tmp_path, monkeypatch) -> None:
    module = _load_app(tmp_path)
    _patch_dns(monkeypatch, module)
    settings = _settings(rl_per_buyer=100, rl_per_site=0, rl_test_per_buyer=2, rl_test_per_site=0)
    gate, core_client = _gate(module.app, settings)
    try:
        with TestClient(module.app) as core, gate as http:
            key, _secret = _prepare(core)
            switched = core.patch(
                "/v1/sites/my-shop",
                headers={"X-Api-Key": key},
                json={"x402_mode": "test", "rail_x402": False, "rail_lightning": True},
            )
            assert switched.status_code == 200, switched.text
            headers = {"X-Forwarded-For": "203.0.113.40"}
            assert http.get("/my-shop/blog/post", headers=headers).status_code == 402
            assert http.get("/my-shop/blog/post", headers=headers).status_code == 402
            limited = http.get("/my-shop/blog/post", headers=headers)
            assert limited.status_code == 429
            assert limited.json()["retry_after_seconds"] >= 1
    finally:
        _close(core_client)
