"""Account-level terms acceptance: who may charge, what each side sees, and one acceptance for account and sites."""

from __future__ import annotations

import os
import sqlite3

import pytest
from eth_account import Account
from fastapi.testclient import TestClient

from test_payee_connect import _headers, _install_empty_base, _mint_link, _sign
from test_payee_connect import _load_app as _load_connect_app
from test_satsgate_gate import _buy, _close, _load_app, _open_gate, _patch_dns, _settings

V = "2020-01-01"
OPEN = {"SATSGATE_TERMS_VERSION": V, "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01"}
OVER = {"SATSGATE_TERMS_VERSION": V, "SATSGATE_TERMS_GRACE_UNTIL": "2020-01-15"}
ADMIN = {"X-Admin-Token": "test-admin-token"}
HOW = f'Run satsgate status --accept-terms, or POST /v1/client/terms with {{"accept_terms": "{V}"}}. See https://satsgate.org/terms'
NEW_TEXT = f"This account cannot charge buyers until you accept the Satsgate terms (version {V}). {HOW}"
GRACE_TEXT = f"Accept the Satsgate terms (version {V}) by the end of 2099-01-01 UTC to keep charging. {HOW}"
PAUSED_TEXT = f"Charging is paused until you accept the Satsgate terms (version {V}). It turns back on as soon as you accept. {HOW}"


@pytest.fixture(autouse=True)
def _terms_env_restored(monkeypatch: pytest.MonkeyPatch) -> None:
    # The core loader writes os.environ. Restore both settings after each test.
    monkeypatch.setenv("SATSGATE_TERMS_VERSION", "")
    monkeypatch.setenv("SATSGATE_TERMS_GRACE_UNTIL", "")


def _rows(sql: str, args=()):
    with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, args).fetchall()


def _sql(sql: str, args=()):
    with sqlite3.connect(os.environ["SATSGATE_DB_PATH"]) as conn:
        conn.execute(sql, args)


def _make_existing(client_id: int) -> None:
    _sql("UPDATE clients SET created_at = 1500000000 WHERE id = ?", (client_id,))


def _client(http, key):
    response = http.get("/v1/client", headers={"X-Api-Key": key})
    assert response.status_code == 200, response.text
    return response.json()


def _challenge(http, key):
    return http.post(
        "/v1/paywall/challenge",
        headers={"X-Api-Key": key},
        json={"resource": "blog/post", "amount_sats": 10, "payee_lightning_address": "merchant@pay.example"},
    )


def _x402(http, key, kind="verify"):
    body = {"resource": "blog/post", "resource_url": "https://shop.example/blog/post", "payment_signature": "x"}
    return http.post(f"/v1/paywall/x402/{kind}", headers={"X-Api-Key": key}, json=body)


def _refused(response, text):
    assert response.status_code == 403, response.text
    assert response.json() == {
        "ok": False,
        "error": "terms_not_accepted",
        "detail": text,
        "hint": text,
        "terms_version": V,
        "terms_url": "https://satsgate.org/terms",
    }
    assert response.headers["cache-control"] == "no-store"


def test_off_without_a_grace_date(tmp_path):
    for name, env in (("none", {}), ("site-only", {"SATSGATE_TERMS_VERSION": "v1"})):
        (tmp_path / name).mkdir()
        module = _load_app(tmp_path / name, **env)
        with TestClient(module.app) as http:
            key = _buy(http)
            me = _client(http, key)
            assert me["terms_version"] is None and me["terms_accepted"] is None
            assert me["terms_can_charge"] is True and me["terms_next_step"] is None
            assert _challenge(http, key).status_code == 200
            assert http.post("/v1/client/terms", headers={"X-Api-Key": key}, json={"accept_terms": "v9"}).status_code == 400
            compliance = http.get("/v1/admin/compliance", headers=ADMIN).json()
            assert compliance["terms_grace_until"] is None and compliance["terms_grace_days_left"] is None


@pytest.mark.parametrize(
    "env",
    [
        {"SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01"},
        {"SATSGATE_TERMS_VERSION": "v1", "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01"},
        {"SATSGATE_TERMS_VERSION": V, "SATSGATE_TERMS_GRACE_UNTIL": "2020-01-14"},
        {"SATSGATE_TERMS_VERSION": V, "SATSGATE_TERMS_GRACE_UNTIL": "next week"},
    ],
)
def test_bad_grace_config_refuses_to_boot(tmp_path, env):
    with pytest.raises(RuntimeError, match="SATSGATE_TERMS_GRACE_UNTIL"):
        _load_app(tmp_path, **env)


def test_new_account_cannot_charge_until_it_accepts(tmp_path):
    module = _load_app(tmp_path, **OPEN)
    with TestClient(module.app) as http:
        key = _buy(http)
        me = _client(http, key)
        assert me["terms_version"] == V and me["terms_accepted"] is False
        assert me["terms_grace_until"] is None and me["terms_can_charge"] is False
        assert me["terms_next_step"] == NEW_TEXT
        _refused(_challenge(http, key), NEW_TEXT)
        _refused(_x402(http, key, "verify"), NEW_TEXT)
        _refused(_x402(http, key, "settle"), NEW_TEXT)
        wrong = http.post("/v1/client/terms", headers={"X-Api-Key": key}, json={"accept_terms": "2019-01-01"})
        assert wrong.status_code == 400
        assert wrong.json() == {
            "ok": False,
            "error": "terms_version_mismatch",
            "detail": f'Send the current terms version: {{"accept_terms": "{V}"}}. See https://satsgate.org/terms',
            "terms_version": V,
            "terms_url": "https://satsgate.org/terms",
        }
        accepted = http.post("/v1/client/terms", headers={"X-Api-Key": key}, json={"accept_terms": V})
        assert accepted.status_code == 200, accepted.text
        body = accepted.json()
        assert body["terms_accepted"] is True and body["terms_can_charge"] is True and body["terms_next_step"] is None
        first = body["terms_accepted_at"]
        again = http.post("/v1/client/terms", headers={"X-Api-Key": key}, json={"accept_terms": V}).json()
        assert again["terms_accepted_at"] == first
        assert _challenge(http, key).status_code == 200
    rows = _rows("SELECT terms_version, via FROM terms_acceptances")
    assert [(r["terms_version"], r["via"]) for r in rows] == [(V, "api")]


def test_existing_account_charges_through_the_grace_date_then_pauses(tmp_path):
    module = _load_app(tmp_path, **OPEN)
    with TestClient(module.app) as http:
        key = _buy(http)
        _make_existing(_client(http, key)["client_id"])
        me = _client(http, key)
        assert me["terms_grace_until"] == "2099-01-01" and me["terms_can_charge"] is True
        assert me["terms_next_step"] == GRACE_TEXT
        issued = _challenge(http, key)
        assert issued.status_code == 200, issued.text
        # The grace date passes after the buyer got the invoice: the paid unlock still goes through.
        module.config.TERMS_GRACE_UNTIL = "2020-01-15"
        paused = _client(http, key)
        assert paused["terms_can_charge"] is False and paused["terms_next_step"] == PAUSED_TEXT
        _refused(_challenge(http, key), PAUSED_TEXT)
        preimage = http.get(f"/dev/mock/pay/{issued.json()['payment_hash']}").json()["preimage"]
        unlocked = http.post(
            "/v1/paywall/verify",
            headers={"X-Api-Key": key, "Authorization": f"L402 {issued.json()['macaroon']}:{preimage}"},
            json={"expected_resource": "blog/post"},
        )
        assert unlocked.status_code == 200, unlocked.text
        assert http.post("/v1/client/terms", headers={"X-Api-Key": key}, json={"accept_terms": V}).status_code == 200
        assert _challenge(http, key).status_code == 200


def test_terms_acceptance_needs_the_full_account_key_and_a_clean_body(tmp_path):
    module = _load_app(tmp_path, **OVER, SATSGATE_GEOBLOCK_COUNTRIES="")
    with TestClient(module.app) as http:
        key = _buy(http)
        assert http.post("/v1/client/terms", json={"accept_terms": V}).status_code == 401
        extra = http.post("/v1/client/terms", headers={"X-Api-Key": key}, json={"accept_terms": V, "x": 1})
        assert extra.status_code == 422


def _site(http, key, *, accept: str | None):
    body = {"slug": "my-shop", "display_name": "My Shop", "origin_url": "https://origin.example", "listed": False}
    if accept is not None:
        body["accept_terms"] = accept
    return http.post("/v1/sites", headers={"X-Api-Key": key}, json=body)


def test_one_acceptance_covers_the_account_and_its_sites(tmp_path, monkeypatch):
    module = _load_app(tmp_path, **OPEN)
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        first = _buy(http)
        assert _site(http, first, accept=None).json()["error"] == "terms_not_accepted"
        assert http.post("/v1/client/terms", headers={"X-Api-Key": first}, json={"accept_terms": V}).status_code == 200
        created = _site(http, first, accept=None)
        assert created.status_code == 200, created.text
        site = created.json()["site"]
        assert "terms_not_accepted" not in [r["code"] for r in site["activation"]["reasons"]]
        second = _buy(http)
        assert _site(http, second, accept="2019-01-01").json()["error"] == "terms_not_accepted"
        body = {"slug": "other-shop", "display_name": "Other", "origin_url": "https://origin.example", "listed": False, "accept_terms": V}
        assert http.post("/v1/sites", headers={"X-Api-Key": second}, json=body).status_code == 200
        assert _client(http, second)["terms_accepted"] is True
    vias = sorted(r["via"] for r in _rows("SELECT via FROM terms_acceptances"))
    assert vias == ["api", "site"]


def test_account_acceptance_stamps_sites_made_before_it(tmp_path, monkeypatch):
    module = _load_app(tmp_path, SATSGATE_TERMS_VERSION=V)
    _patch_dns(monkeypatch, module)
    with TestClient(module.app) as http:
        key = _buy(http)
        assert _site(http, key, accept=V).status_code == 200
    _sql("DELETE FROM terms_acceptances")
    _sql("UPDATE sites SET terms_version = 'old', terms_accepted_at = NULL")
    module.config.TERMS_GRACE_UNTIL = "2099-01-01"
    with TestClient(module.app) as http:
        assert http.post("/v1/client/terms", headers={"X-Api-Key": key}, json={"accept_terms": V}).status_code == 200
    stamped = _rows("SELECT terms_version, terms_accepted_at FROM sites")
    assert [(r["terms_version"], r["terms_accepted_at"] is not None) for r in stamped] == [(V, True)]


def test_hosted_gate_buyer_sees_the_usual_neutral_502(tmp_path, monkeypatch):
    module = _load_app(tmp_path, **OPEN)
    _patch_dns(monkeypatch, module)
    gate, core_client, _origin = _open_gate(module.app, _settings())
    try:
        with TestClient(module.app) as core, gate as http:
            key = _buy(core)
            assert _site(core, key, accept=V).status_code == 200
            route = core.post("/v1/sites/my-shop/routes", headers={"X-Api-Key": key}, json={"path": "/blog/post", "price_sats": 21})
            assert route.status_code == 200, route.text
            assert core.post("/v1/admin/sites/my-shop/approve", headers=ADMIN).status_code == 200
            assert http.get("/my-shop/blog/post").status_code == 402
            _sql("DELETE FROM terms_acceptances")
            refused = http.get("/my-shop/blog/post")
            assert refused.status_code == 502, refused.text
            assert refused.json() == {"ok": False, "error": "paywall_unavailable"}
            assert "terms" not in refused.text.lower()
            assert core.post("/v1/client/terms", headers={"X-Api-Key": key}, json={"accept_terms": V}).status_code == 200
            assert http.get("/my-shop/blog/post").status_code == 402
    finally:
        _close(core_client)


def test_connect_page_reads_and_records_terms(tmp_path, monkeypatch):
    module = _load_connect_app(tmp_path, **OPEN)
    _install_empty_base(module)
    account = Account.create()
    with TestClient(module.app) as http:
        from test_payee_connect import _buy as buy

        key = buy(http)
        token, _ = _mint_link(http, key)
        shown = http.get("/v1/connect/evm", headers=_headers(token)).json()
        assert shown["terms_version"] == V and shown["terms_accepted"] is False
        assert shown["terms_url"] == "https://satsgate.org/terms" and shown["terms_can_charge"] is False
        message = http.post("/v1/connect/evm/challenge", headers=_headers(token), json={"address": account.address}).json()["message"]
        body = {"address": account.address, "signature": _sign(account, message)}
        wrong = http.post("/v1/connect/evm/verify", headers=_headers(token), json={**body, "accept_terms": "2019-01-01"})
        assert wrong.status_code == 400 and wrong.json()["error"] == "terms_version_mismatch"
        saved = http.post("/v1/connect/evm/verify", headers=_headers(token), json={**body, "accept_terms": V})
        assert saved.status_code == 200, saved.text
        assert saved.json()["terms_accepted"] is True and saved.json()["terms_can_charge"] is True
    assert [r["via"] for r in _rows("SELECT via FROM terms_acceptances")] == ["connect"]


def test_compliance_counts_pending_accounts_and_days_left(tmp_path):
    module = _load_app(tmp_path, **OPEN)
    with TestClient(module.app) as http:
        first = _buy(http)
        _buy(http)
        http.post("/v1/client/terms", headers={"X-Api-Key": first}, json={"accept_terms": V})
        body = http.get("/v1/admin/compliance", headers=ADMIN).json()
    assert body["terms_version"] == V and body["terms_grace_until"] == "2099-01-01"
    assert body["terms_accounts_pending"] == 1
    assert body["terms_grace_days_left"] > 3
    module.config.TERMS_GRACE_UNTIL = "2020-01-15"
    from app import terms

    assert terms.compliance()["terms_grace_days_left"] == 0
