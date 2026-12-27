"""Responses that must stay byte-identical to commit 9756183.

The fixture is the normalized signup, account, site, connect, and header-less
challenge captured by running that commit. Volatile fields (invoices, secrets,
ids, and clocks) are replaced with ``<volatile>``. Key order is part of the
comparison.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from test_x402 import _load_app, _patch_dns

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "referral-9756183.json"
CREATED = int(datetime(2026, 12, 5, tzinfo=timezone.utc).timestamp())
ACCEPTED = CREATED + 3600
_VOLATILE = {
    "api_key",
    "cache_until",
    "claim_until",
    "client_id",
    "connect_url",
    "created_at",
    "expires_at",
    "id",
    "invoice",
    "invoice_expires_at",
    "macaroon",
    "origin_secret",
    "payment_hash",
    "secret_fingerprint",
    "updated_at",
    "valid_until",
    "www_authenticate",
}
_CLIENT_EXTRA = ("referral", "referral_needs_terms", "terms_current_accepted", "terms_current_version")
_CONNECT_EXTRA = ("referral_needs_terms", "terms_current_accepted", "terms_current_version")


def _normalize(value):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in _VOLATILE or (key == "terms_accepted_at" and isinstance(item, int) and item != ACCEPTED):
                out[key] = "<volatile>"
            else:
                out[key] = _normalize(item)
        return out
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    return value


def _canonical(value) -> str:
    return json.dumps(_normalize(value), ensure_ascii=False, separators=(",", ":"))


def _capture(module) -> dict:
    with TestClient(module.app) as http:
        signup = http.post("/v1/accounts", json={})
        assert signup.status_code == 201, signup.text
        key = signup.json()["api_key"]
        client_id = signup.json()["client_id"]
        with module.db._connect(module.config.DB_PATH) as conn:
            conn.execute("UPDATE clients SET created_at = ? WHERE id = ?", (CREATED, client_id))
        accepted = http.post(
            "/v1/client/terms",
            headers={"X-Api-Key": key},
            json={"accept_terms": "2026-12-05"},
        )
        with module.db._connect(module.config.DB_PATH) as conn:
            conn.execute(
                "UPDATE terms_acceptances SET accepted_at = ? WHERE client_id = ?",
                (ACCEPTED, client_id),
            )
        client = http.get("/v1/client", headers={"X-Api-Key": key})
        challenge = http.post(
            "/v1/paywall/challenge",
            headers={"X-Api-Key": key},
            json={"resource": "notes/1", "amount_sats": 21, "payee_lightning_address": "merchant@pay.example"},
        )
        site = http.post(
            "/v1/sites",
            headers={"X-Api-Key": key},
            json={
                "slug": "my-shop",
                "display_name": "My Shop",
                "origin_url": "https://origin.example",
                "listed": False,
                "accept_terms": "2026-12-05",
            },
        )
        fetched = http.get("/v1/sites/my-shop", headers={"X-Api-Key": key})
        link = http.post("/v1/client/payee/evm/connect", headers={"X-Api-Key": key})
        token = link.json()["connect_url"].split("#t=", 1)[-1]
        page = http.get("/v1/connect/evm", headers={"X-Connect-Token": token})
    return {
        "signup": {"status": signup.status_code, "body": signup.json()},
        "terms": {"status": accepted.status_code, "body": accepted.json()},
        "client": {"status": client.status_code, "body": client.json()},
        "challenge": {"status": challenge.status_code, "body": challenge.json()},
        "site_create": {"status": site.status_code, "body": site.json()},
        "site_get": {"status": fetched.status_code, "body": fetched.json()},
        "connect_link": {"status": link.status_code, "body": link.json()},
        "connect": {"status": page.status_code, "body": page.json()},
    }


def _boot(tmp_path: Path, monkeypatch, **env: str):
    # These three change the bytes. Pin them, and let the fixture put the process back.
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")
    monkeypatch.setenv("SATSGATE_RATES_ENABLED", "1")
    monkeypatch.setenv("SATSGATE_RESEND_API_KEY", "")
    merged = {
        "SATSGATE_TERMS_VERSION": "2026-12-05",
        "SATSGATE_TERMS_GRACE_UNTIL": "2026-12-19",
        "SATSGATE_TERMS_URL": "https://satsgate.org/terms",
        "SATSGATE_TERMS_MIN_VERSION": "",
        "SATSGATE_REFERRALS": "0",
        "SATSGATE_FREE_QUOTA": "500",
        "SATSGATE_RATES_ENABLED": "1",
        "SATSGATE_RESEND_API_KEY": "",
    }
    merged.update(env)
    return _load_app(tmp_path, **merged)


def test_referrals_off_matches_the_9756183_fixture(tmp_path, monkeypatch) -> None:
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))
    module = _boot(tmp_path, monkeypatch)
    _patch_dns(monkeypatch, module)
    captured = _capture(module)
    client = dict(captured["client"]["body"])
    client.pop("account_env_machine", None)
    client.pop("account_env_path", None)
    captured = dict(captured)
    captured["client"] = dict(captured["client"])
    captured["client"]["body"] = client
    assert _canonical(captured) == _canonical(expected)


def test_referrals_on_keeps_the_old_responses(tmp_path, monkeypatch) -> None:
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))
    module = _boot(
        tmp_path,
        monkeypatch,
        SATSGATE_REFERRALS="1",
        SATSGATE_TERMS_VERSION="2026-12-10",
        SATSGATE_TERMS_MIN_VERSION="2026-12-05",
    )
    _patch_dns(monkeypatch, module)
    captured = _capture(module)
    for name in ("signup", "challenge", "site_create", "site_get", "connect_link"):
        assert _canonical(captured[name]) == _canonical(expected[name]), name
    assert "referral" not in captured["signup"]["body"]
    assert "powered_by" not in captured["challenge"]["body"]

    client = dict(captured["client"]["body"])
    for key in (*_CLIENT_EXTRA, "account_env_machine", "account_env_path"):
        client.pop(key, None)
    same = dict(captured["client"])
    same["body"] = client
    assert _canonical(same) == _canonical(expected["client"])
    assert captured["client"]["body"]["terms_version"] == "2026-12-05"
    assert captured["client"]["body"]["terms_can_charge"] is True
    assert captured["client"]["body"]["terms_current_version"] == "2026-12-10"
    assert captured["client"]["body"]["referral_needs_terms"] is True
    assert captured["client"]["body"]["referral"]["code"].startswith("ref-")

    connect = dict(captured["connect"]["body"])
    for key in _CONNECT_EXTRA:
        connect.pop(key, None)
    same = dict(captured["connect"])
    same["body"] = connect
    assert _canonical(same) == _canonical(expected["connect"])
    assert captured["connect"]["body"]["terms_can_charge"] is True
    assert captured["connect"]["body"]["terms_current_version"] == "2026-12-10"
