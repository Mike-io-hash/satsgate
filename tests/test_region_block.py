"""Region block: country list and Tor exits, seller and buyer side, core, gate, proxy, SDK."""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from pathlib import Path

import httpx
from eth_account import Account
from fastapi.testclient import TestClient
from test_receipt_acceptance import _mod
from test_x402 import _buy, _gate, _load_app, _patch_dns, _site

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

US, CU, IR, KP, TOR = "203.0.113.10", "203.0.113.20", "203.0.113.21", "203.0.113.22", "198.51.100.66"
SELLER_TEXT = "Requests from this region or from Tor aren't accepted. See https://satsgate.org/terms"
ADMIN = {"X-Admin-Token": "test-admin-token"}


class _Meta:
    def __init__(self, epoch):
        self.build_epoch = epoch


class _Reader:
    def __init__(self, mapping, epoch=None):
        self.mapping = dict(mapping)
        self.epoch = epoch if epoch is not None else int(time.time()) - 3 * 86400

    def get(self, ip):
        code = self.mapping.get(ip)
        return {"country": {"iso_code": code}} if code else None

    def metadata(self):
        return _Meta(self.epoch)

    def close(self):
        return None


def _app(tmp_path, monkeypatch, *, tor_lines=None, tor_age=0, epoch=None, countries="CU,IR,KP", **env):
    db_file = tmp_path / "geo.mmdb"
    db_file.write_text("open", encoding="utf-8")
    tor_file = tmp_path / "tor-exits.txt"
    if tor_lines is not None:
        tor_file.write_text("# test list\n" + "".join(f"{ip}\n" for ip in tor_lines), encoding="utf-8")
        stamp = time.time() - tor_age
        os.utime(tor_file, (stamp, stamp))
    module = _load_app(
        tmp_path,
        SATSGATE_GEOBLOCK_COUNTRIES=countries,
        SATSGATE_GEOIP_DB=str(db_file),
        SATSGATE_TOR_EXITS_FILE=str(tor_file),
        SATSGATE_OFAC_EVM_FILE=str(tmp_path / "missing-ofac.txt"),
        **env,
    )
    _patch_dns(monkeypatch, module)
    reader = _Reader({US: "US", CU: "CU", IR: "IR", KP: "KP"}, epoch)
    monkeypatch.setattr(_mod("app.geoblock"), "_open", lambda path: reader)
    return module


def _events(tmp_path):
    conn = sqlite3.connect(tmp_path / "satsgate_test.sqlite3")
    conn.row_factory = sqlite3.Row
    with conn:
        return [dict(r) for r in conn.execute("SELECT * FROM region_block_events ORDER BY id")]


def _seller_refused(response):
    assert response.status_code == 451, response.text
    body = response.json()
    assert body["error"] == "region_unavailable"
    assert body["detail"] == SELLER_TEXT and body["hint"] == SELLER_TEXT
    assert response.headers["cache-control"] == "no-store"


def _buyer_refused(response):
    assert response.status_code == 451, response.text
    body = response.json()
    assert body == {"ok": False, "error": "buyer_region_unavailable", "detail": "Not available in your region."}
    text = response.text.lower()
    for word in ("sanction", "cuba", "iran", "korea", "tor", "ofac"):
        assert word not in text


def _challenge(http, key, **headers):
    return http.post(
        "/v1/paywall/challenge",
        headers={"X-Api-Key": key, **headers},
        json={"resource": "blog/post", "amount_sats": 10, "payee_lightning_address": "merchant@pay.example"},
    )


def test_off_by_default_never_opens_the_database_or_the_tor_list(tmp_path, monkeypatch):
    module = _app(tmp_path, monkeypatch, tor_lines=[TOR], countries="")

    def explode(path):
        raise AssertionError("empty country list must not open the database")

    monkeypatch.setattr(_mod("app.geoblock"), "_open", explode)
    assert module.config.TOR_BLOCK is False
    with TestClient(module.app) as http:
        key = _buy(http)
        assert _challenge(http, key, **{"X-Satsgate-Buyer-Ip": TOR}).status_code == 200
        assert _challenge(http, key, **{"X-Forwarded-For": CU}).status_code == 200
        compliance = http.get("/v1/admin/compliance", headers=ADMIN).json()
    assert compliance["geoblock"] == "off" and compliance["tor_exits"] == "off"
    assert compliance["region_blocks_24h"] == {"seller": 0, "buyer": 0}
    assert _events(tmp_path) == []


def test_seller_points_refuse_a_blocked_region_with_a_next_step(tmp_path, monkeypatch):
    module = _app(tmp_path, monkeypatch, tor_lines=[TOR])
    with TestClient(module.app) as http:
        key = _buy(http)
        _site(http, key, path="/blog/post", body={"price_sats": 21})
        owner = Account.create()
        for ip in (CU, IR, KP, TOR):
            here = {"X-Api-Key": key, "X-Forwarded-For": ip}
            _seller_refused(http.post("/v1/accounts", json={}, headers={"X-Forwarded-For": ip}))
            _seller_refused(http.post("/v1/topup/lightning", json={"sats": 1000}, headers={"X-Forwarded-For": ip}))
            _seller_refused(
                http.post(
                    "/v1/sites",
                    headers=here,
                    json={"slug": "other", "display_name": "Other", "origin_url": "https://o.example", "listed": False},
                )
            )
            _seller_refused(http.patch("/v1/sites/my-shop", headers=here, json={"display_name": "New"}))
            _seller_refused(http.post("/v1/sites/my-shop/verify-origin", headers=here))
            _seller_refused(http.post("/v1/sites/my-shop/routes", headers=here, json={"path": "/x", "price_sats": 5}))
            _seller_refused(http.patch("/v1/sites/my-shop/routes/1", headers=here, json={"price_sats": 6}))
            _seller_refused(http.post("/v1/client/payee", headers=here, json={"payee_lightning_address": "a@b.example"}))
            _seller_refused(http.post("/v1/client/payee/evm/challenge", headers=here, json={"address": owner.address}))
            _seller_refused(http.post("/v1/client/payee/evm", headers=here, json={"address": owner.address, "signature": "0x00"}))
            _seller_refused(http.post("/v1/client/payee/evm/connect", headers=here))
            _seller_refused(_challenge(http, key, **{"X-Forwarded-For": ip}))
        clean = {"X-Api-Key": key, "X-Forwarded-For": US}
        assert http.patch("/v1/sites/my-shop", headers=clean, json={"display_name": "New"}).status_code == 200
        assert http.get("/v1/sites/mine", headers={"X-Api-Key": key, "X-Forwarded-For": CU}).status_code == 200
        me = http.get("/v1/client", headers={"X-Api-Key": key, "X-Forwarded-For": CU}).json()
        assert me["suspended"] is False and me["payee_flagged"] is False, "a block never pauses or marks the account"
        link = http.post("/v1/client/payee/evm/connect", headers=clean).json()
        token = link["connect_url"].split("#t=", 1)[1]
        connect = {"X-Connect-Token": token, "X-Forwarded-For": CU}
        _seller_refused(http.post("/v1/connect/evm/challenge", headers=connect, json={"address": owner.address}))
        _seller_refused(http.post("/v1/connect/evm/verify", headers=connect, json={"address": owner.address, "signature": "0x00"}))
    events = _events(tmp_path)
    assert {e["side"] for e in events} == {"seller"}
    assert {e["reason"] for e in events} == {"country", "tor"}
    for event in events:
        assert event["ip_hash"] and CU not in str(event) and TOR not in str(event)


def test_buyer_refused_on_every_paywall_call_with_a_neutral_answer(tmp_path, monkeypatch):
    module = _app(tmp_path, monkeypatch, tor_lines=[TOR])
    with TestClient(module.app) as http:
        key = _buy(http)
        ok = _challenge(http, key, **{"X-Satsgate-Buyer-Ip": US})
        assert ok.status_code == 200, ok.text
        assert ok.json()["buyer_ip_accepted"] is True
        for ip in (CU, TOR):
            buyer = {"X-Api-Key": key, "X-Satsgate-Buyer-Ip": ip, "Authorization": "L402 bad:bad"}
            _buyer_refused(_challenge(http, key, **{"X-Satsgate-Buyer-Ip": ip}))
            _buyer_refused(http.post("/v1/paywall/verify", headers=buyer, json={"expected_resource": "blog/post"}))
            _buyer_refused(
                http.get(f"/v1/paywall/status/{'ab' * 32}", headers=buyer, params={"expected_resource": "blog/post"})
            )
            _buyer_refused(
                http.post(
                    "/v1/paywall/charge",
                    headers=buyer,
                    json={"expected_resource": "blog/post", "payment_hash": "ab" * 32},
                )
            )
            body = {"resource": "blog/post", "resource_url": "https://shop.example/blog/post", "payment_signature": "x"}
            _buyer_refused(http.post("/v1/paywall/x402/verify", headers=buyer, json=body))
            _buyer_refused(http.post("/v1/paywall/x402/settle", headers=buyer, json=body))
        me = http.get("/v1/client", headers={"X-Api-Key": key}).json()
    assert me["payee_flagged"] is False
    sides = {e["side"] for e in _events(tmp_path)}
    assert sides == {"buyer"}


def test_reported_buyer_address_only_refuses_and_never_sets_limits(tmp_path, monkeypatch):
    module = _app(tmp_path, monkeypatch, tor_lines=[TOR])
    with TestClient(module.app) as http:
        key = _buy(http)
        _buyer_refused(_challenge(http, key, **{"X-Satsgate-Reported-Buyer-Ip": CU}))
        clean = _challenge(http, key, **{"X-Satsgate-Reported-Buyer-Ip": US})
        assert clean.status_code == 200, clean.text
        assert clean.json()["buyer_ip_accepted"] is False
        junk = _challenge(http, key, **{"X-Satsgate-Reported-Buyer-Ip": "not-an-ip"})
        assert junk.status_code == 200, junk.text
    untrusted = tmp_path / "untrusted"
    untrusted.mkdir()
    module = _app(untrusted, monkeypatch, tor_lines=[TOR], SATSGATE_TRUSTED_PROXIES="10.9.9.9")
    with TestClient(module.app) as http:
        key = _buy(http)
        _buyer_refused(_challenge(http, key, **{"X-Satsgate-Buyer-Ip": TOR}))
        clean = _challenge(http, key, **{"X-Satsgate-Buyer-Ip": US})
        assert clean.status_code == 200 and clean.json()["buyer_ip_accepted"] is False
        assert _challenge(http, key).status_code == 200, "no buyer address means nothing to screen"


def test_test_mode_is_screened_too(tmp_path, monkeypatch):
    module = _app(tmp_path, monkeypatch, tor_lines=[TOR])
    with TestClient(module.app) as http:
        key = _buy(http)
        _site(http, key, path="/blog/post", body={"price_sats": 21})
        assert http.patch("/v1/sites/my-shop", headers={"X-Api-Key": key}, json={"x402_mode": "test"}).status_code == 200
        refused = _gate(http, "POST", "/internal/gate/challenge", headers={"X-Satsgate-Buyer-Ip": CU},
                        json={"slug": "my-shop", "path": "/blog/post"})
        _buyer_refused(refused)


def test_gate_internal_challenge_and_receipts_screen_the_buyer(tmp_path, monkeypatch):
    module = _app(tmp_path, monkeypatch, tor_lines=[TOR])
    with TestClient(module.app) as http:
        key = _buy(http)
        _site(http, key, path="/blog/post", body={"price_sats": 21})
        clean = _gate(http, "POST", "/internal/gate/challenge", headers={"X-Satsgate-Buyer-Ip": US},
                      json={"slug": "my-shop", "path": "/blog/post"})
        assert clean.status_code == 200, clean.text
        for ip in (CU, TOR):
            buyer = {"X-Satsgate-Buyer-Ip": ip}
            _buyer_refused(_gate(http, "POST", "/internal/gate/challenge", headers=buyer,
                                 json={"slug": "my-shop", "path": "/blog/post"}))
            _buyer_refused(_gate(http, "POST", "/internal/gate/receipt", headers=buyer,
                                 json={"slug": "my-shop", "path": "/blog/post", "authorization": "L402 a:b"}))
            _buyer_refused(_gate(http, "POST", "/internal/gate/x402/receipt", headers=buyer,
                                 json={"slug": "my-shop", "path": "/blog/post", "payment_signature": "x"}))
        no_ip = _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/blog/post"})
        assert no_ip.status_code == 200, no_ip.text


def test_missing_geoip_fails_closed_everywhere_and_missing_tor_list_fails_open(tmp_path, monkeypatch):
    module = _app(tmp_path, monkeypatch)
    with TestClient(module.app) as http:
        key = _buy(http)
        assert _challenge(http, key, **{"X-Satsgate-Buyer-Ip": TOR}).status_code == 200, "no Tor list: fail open"
        compliance = http.get("/v1/admin/compliance", headers=ADMIN).json()
        assert compliance["tor_exits"] == "missing"
        (tmp_path / "geo.mmdb").unlink()
        for response in (
            _challenge(http, key),
            _challenge(http, key, **{"X-Satsgate-Buyer-Ip": US}),
            http.patch("/v1/sites/none", headers={"X-Api-Key": key}, json={"display_name": "x"}),
            _gate(http, "POST", "/internal/gate/challenge", json={"slug": "my-shop", "path": "/blog/post"}),
        ):
            assert response.status_code in {503, 404}, response.text
            if response.status_code == 503:
                assert response.json()["error"] == "geoblock_unavailable"
        assert _challenge(http, key).status_code == 503
        compliance = http.get("/v1/admin/compliance", headers=ADMIN).json()
    assert compliance["geoblock"] == "unavailable"


def test_stale_lists_still_block_and_show_in_compliance(tmp_path, monkeypatch):
    module = _app(tmp_path, monkeypatch, tor_lines=[TOR], tor_age=30 * 3600, epoch=int(time.time()) - 60 * 86400)
    with TestClient(module.app) as http:
        key = _buy(http)
        _buyer_refused(_challenge(http, key, **{"X-Satsgate-Buyer-Ip": TOR}))
        _buyer_refused(_challenge(http, key, **{"X-Satsgate-Buyer-Ip": TOR}))
        _seller_refused(_challenge(http, key, **{"X-Forwarded-For": CU}))
        compliance = http.get("/v1/admin/compliance", headers=ADMIN).json()
    assert compliance["geoblock"] == "ok" and compliance["geoip_stale"] is True and compliance["geoip_age_days"] >= 59
    assert compliance["tor_exits"] == "stale" and compliance["tor_exits_count"] == 1
    assert compliance["tor_exits_age_hours"] >= 29
    assert compliance["region_blocks_24h"] == {"seller": 1, "buyer": 1}, "repeats within 10 minutes are recorded once"
    assert compliance["region_blocked_accounts_24h"] == 1
    assert TOR not in str(compliance) and CU not in str(compliance)


def test_fresh_lists_report_ok(tmp_path, monkeypatch):
    module = _app(tmp_path, monkeypatch, tor_lines=[TOR, "2001:db8::66"])
    with TestClient(module.app) as http:
        compliance = http.get("/v1/admin/compliance", headers=ADMIN).json()
        key = _buy(http)
        _buyer_refused(_challenge(http, key, **{"X-Satsgate-Buyer-Ip": "2001:db8::66"}))
    assert compliance["geoip_stale"] is False and compliance["tor_exits"] == "ok"
    assert compliance["tor_exits_count"] == 2


# --- Tor list updater -------------------------------------------------------


class _Response:
    def __init__(self, body: bytes, status: int = 200):
        self.body, self.status = body, status

    def read(self, limit):
        return self.body[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_tor_updater_writes_atomically_and_keeps_the_old_file_on_bad_input(tmp_path):
    import tor_exit_update as updater

    dest = tmp_path / "tor" / "tor-exits.txt"
    good = "".join(f"10.0.{i // 250}.{i % 250 + 1}\n" for i in range(400)).encode()
    assert updater.main([str(dest)], opener=lambda req, timeout: _Response(good)) == 0
    text = dest.read_text()
    assert text.startswith("# source: https://check.torproject.org/torbulkexitlist\n")
    assert len([line for line in text.splitlines() if line and not line.startswith("#")]) == 400
    for bad in (b"10.0.0.1\n" * 10, good + b"<html>\n", b"x" * (updater.MAX_BYTES + 1)):
        assert updater.main([str(dest)], opener=lambda req, timeout, bad=bad: _Response(bad)) == 1
        assert dest.read_text() == text
    assert updater.main([str(dest)], opener=lambda req, timeout: _Response(good, status=503)) == 1

    def down(req, timeout):
        raise OSError("down")

    assert updater.main([str(dest)], opener=down) == 1
    assert dest.read_text() == text
    assert not [p for p in dest.parent.iterdir() if p.name != "tor-exits.txt"]


# --- proxy, protect and SDK -------------------------------------------------


def _proxy(tmp_path, monkeypatch, handler):
    from satsgate_proxy.app import build_app
    from test_satsgate_proxy import KEY, SECRET, YAML, _write

    from satsgate_proxy.config import load_settings

    monkeypatch.setenv("SATSGATE_API_KEY", KEY)
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", SECRET)
    settings = load_settings(_write(tmp_path, YAML))
    return TestClient(build_app(settings, transport=httpx.MockTransport(handler)), client=(CU, 50000))


def test_proxy_sends_the_buyer_on_every_call_and_shows_a_neutral_451(tmp_path, monkeypatch, caplog):
    from test_satsgate_proxy import _macaroon

    seen = []

    def buyer_blocked(request):
        seen.append((request.url.path, request.headers.get("x-satsgate-buyer-ip")))
        return httpx.Response(451, json={"ok": False, "error": "buyer_region_unavailable", "detail": "x"})

    with _proxy(tmp_path, monkeypatch, buyer_blocked) as http:
        first = http.get("/blog/one")
        paid = http.get("/blog/one", headers={"Authorization": f"L402 {_macaroon('route:article')}:{'cd' * 32}"})
        usdc = http.get("/blog/one", headers={"PAYMENT-SIGNATURE": "eyJ4IjoxfQ=="})
    for response in (first, paid, usdc):
        assert response.status_code == 451, response.text
        assert response.json() == {"ok": False, "error": "region_unavailable", "detail": "Not available in your region."}
    assert {path for path, _ip in seen} >= {"/v1/paywall/challenge", "/v1/paywall/verify", "/v1/paywall/x402/verify"}
    assert {ip for _path, ip in seen} == {CU}

    def seller_blocked(request):
        return httpx.Response(451, json={"ok": False, "error": "region_unavailable", "detail": SELLER_TEXT})

    with caplog.at_level("ERROR", logger="satsgate_proxy"), _proxy(tmp_path, monkeypatch, seller_blocked) as http:
        response = http.get("/blog/one")
    assert response.status_code == 502 and response.json()["error"] == "paywall_unavailable"
    assert "aren't accepted" in caplog.text


def test_sdk_keeps_the_next_step_and_sends_the_buyer(monkeypatch):
    from satsgate_sdk import SatsgateClient, SatsgateError

    seen = []

    def handler(request):
        seen.append(request.headers.get("x-satsgate-buyer-ip"))
        return httpx.Response(451, json={"ok": False, "error": "region_unavailable", "detail": SELLER_TEXT})

    client = SatsgateClient(base_url="http://core.test", api_key="sg_x", transport=httpx.MockTransport(handler))
    try:
        client.paywall_challenge(resource="r", amount_sats=1, buyer_ip=US)
    except SatsgateError as exc:
        assert exc.status_code == 451 and SELLER_TEXT in str(exc)
    else:
        raise AssertionError("expected a 451")
    import hashlib

    from test_satsgate_proxy import _macaroon

    preimage = "cd" * 32
    token = _macaroon("article", hashlib.sha256(bytes.fromhex(preimage)).hexdigest())
    try:
        client.paywall_verify(
            authorization_header=f"L402 {token}:{preimage}", expected_resource="article", buyer_ip=US
        )
    except SatsgateError:
        pass
    assert seen == [US, US]


# --- hosted gate, end to end ------------------------------------------------


def test_gate_sends_the_buyer_on_receipts_and_answers_a_neutral_451(tmp_path, monkeypatch):
    import test_satsgate_gate as gate_tests

    db_file = tmp_path / "geo.mmdb"
    db_file.write_text("open", encoding="utf-8")
    tor_file = tmp_path / "tor-exits.txt"
    tor_file.write_text(f"{TOR}\n", encoding="utf-8")
    module = gate_tests._load_app(
        tmp_path,
        SATSGATE_GEOBLOCK_COUNTRIES="CU,IR,KP",
        SATSGATE_GEOIP_DB=str(db_file),
        SATSGATE_TOR_EXITS_FILE=str(tor_file),
    )
    gate_tests._patch_dns(monkeypatch, module)
    monkeypatch.setattr(_mod("app.geoblock"), "_open", lambda path: _Reader({US: "US", CU: "CU"}))
    with TestClient(module.app) as core:
        gate_tests._prepare(core)
        http, client, _ = gate_tests._open_gate(module.app, gate_tests._settings())
        try:
            with http:
                clean = http.get("/my-shop/blog/post", headers={"X-Forwarded-For": US})
                assert clean.status_code == 402, clean.text
                for ip in (CU, TOR):
                    for extra in ({}, {"Authorization": "L402 a:b"}, {"PAYMENT-SIGNATURE": "eyJ4IjoxfQ=="}):
                        refused = http.get("/my-shop/blog/post", headers={"X-Forwarded-For": ip, **extra})
                        assert refused.status_code == 451, refused.text
                        assert refused.json() == {
                            "ok": False,
                            "error": "region_unavailable",
                            "detail": "Not available in your region.",
                        }
                        assert refused.headers["cache-control"] == "no-store"
                head = http.head("/my-shop/blog/post", headers={"X-Forwarded-For": CU})
                assert head.status_code == 451
        finally:
            gate_tests._close(client)
