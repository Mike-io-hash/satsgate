"""Minimum terms version: older acceptances keep charging, and nothing is accepted in secret."""

from __future__ import annotations

import hashlib
import importlib
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_x402 import _load_app, _patch_dns

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION = {
    "SATSGATE_TERMS_VERSION": "2026-12-10",
    "SATSGATE_TERMS_MIN_VERSION": "2026-12-05",
    "SATSGATE_TERMS_GRACE_UNTIL": "2026-12-19",
    "SATSGATE_SITES_AUTO_APPROVE": "1",
}
OLD_TERMS_SHA256 = {
    "2026-11-13/index.html": "fae2212b5a971de74f699f2c5614b45a68bf3902a51420943f04dc8e69730e32",
    "2026-11-27/index.html": "aa2193bd76477ab7979c4f498a73754ae600ac40516660403a1535ea527c0602",
    "2026-12-05/index.html": "e2ec03f063c17deaaf35c397fd513d816af71bbd4dd90f5c5e2dabbc5093f47e",
}


def _day(value: str) -> int:
    moment = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


def _sql(module, statement: str, args=()):
    with module.db._connect(module.config.DB_PATH) as conn:
        conn.execute(statement, args)


def _versions(module, client_id: int) -> list[str]:
    with module.db._connect(module.config.DB_PATH) as conn:
        rows = conn.execute(
            "SELECT terms_version FROM terms_acceptances WHERE client_id = ? ORDER BY terms_version",
            (client_id,),
        ).fetchall()
    return [row[0] for row in rows]


def _bind(module):
    module.terms = importlib.import_module("app.terms")
    return module


def test_production_dates_start_and_removing_min_does_not(tmp_path) -> None:
    module = _bind(_load_app(tmp_path / "ok", **PRODUCTION))
    assert module.config.TERMS_MIN_VERSION == "2026-12-05"
    assert module.terms.baseline_version() == "2026-12-05"
    with pytest.raises(RuntimeError, match="SATSGATE_TERMS_GRACE_UNTIL"):
        _load_app(
            tmp_path / "short",
            SATSGATE_TERMS_VERSION="2026-12-10",
            SATSGATE_TERMS_GRACE_UNTIL="2026-12-19",
        )
    with pytest.raises(RuntimeError, match="SATSGATE_TERMS_MIN_VERSION"):
        _load_app(tmp_path / "fmt", SATSGATE_TERMS_MIN_VERSION="12/05/2026")
    with pytest.raises(RuntimeError, match="SATSGATE_TERMS_MIN_VERSION"):
        _load_app(
            tmp_path / "order",
            SATSGATE_TERMS_VERSION="2026-12-05",
            SATSGATE_TERMS_MIN_VERSION="2026-12-10",
            SATSGATE_TERMS_GRACE_UNTIL="2099-01-01",
        )
    with pytest.raises(RuntimeError, match="SATSGATE_TERMS_VERSION"):
        _load_app(tmp_path / "need-version", SATSGATE_TERMS_MIN_VERSION="2026-12-05")
    with pytest.raises(RuntimeError, match="SATSGATE_REFERRALS"):
        _load_app(
            tmp_path / "early",
            SATSGATE_REFERRALS="1",
            SATSGATE_TERMS_VERSION="2026-12-05",
            SATSGATE_TERMS_GRACE_UNTIL="2099-01-01",
        )


def test_a_2026_12_05_account_keeps_charging_and_sees_that_version(tmp_path, monkeypatch) -> None:
    module = _bind(
        _load_app(
            tmp_path,
            SATSGATE_TERMS_VERSION="2026-12-10",
            SATSGATE_TERMS_MIN_VERSION="2026-12-05",
            SATSGATE_TERMS_GRACE_UNTIL="2099-01-01",
            SATSGATE_SITES_AUTO_APPROVE="1",
            SATSGATE_REFERRALS="1",
        )
    )
    _patch_dns(monkeypatch, module)
    module.config.FREE_QUOTA = 500
    monkeypatch.setattr(module.terms.time, "time", lambda: _day("2026-12-10"))
    with TestClient(module.app) as http:
        key = http.post("/v1/accounts", json={}).json()["api_key"]
        client_id = http.get("/v1/client", headers={"X-Api-Key": key}).json()["client_id"]
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (_day("2026-12-01"), client_id))
        module.terms.record(client_id, "2026-12-05", via="api")
        me = http.get("/v1/client", headers={"X-Api-Key": key})
        assert me.status_code == 200, me.text
        body = me.json()
        assert body["terms_version"] == "2026-12-05"
        assert body["terms_accepted"] is True and body["terms_can_charge"] is True
        assert body["terms_current_version"] == "2026-12-10"
        assert body["terms_current_accepted"] is False
        assert body["referral_needs_terms"] is True
        challenge = http.post(
            "/v1/paywall/challenge",
            headers={"X-Api-Key": key},
            json={"resource": "notes/1", "amount_sats": 21, "payee_lightning_address": "merchant@pay.example"},
        )
        assert challenge.status_code == 200, challenge.text
        created = http.post(
            "/v1/sites",
            headers={"X-Api-Key": key},
            json={
                "slug": "kept-shop",
                "display_name": "Kept Shop",
                "origin_url": "https://origin.example",
                "listed": False,
                "accept_terms": "2026-12-05",
            },
        )
        assert created.status_code == 200, created.text
        updated = http.patch(
            "/v1/sites/kept-shop",
            headers={"X-Api-Key": key},
            json={"accept_terms": "2026-12-05", "display_name": "Kept Shop"},
        )
        assert updated.status_code == 200, updated.text
        assert _versions(module, client_id) == ["2026-12-05"]
        again = module.terms.record(client_id, "2026-12-05", via="api")
        assert _versions(module, client_id) == ["2026-12-05"]
        assert again == body["terms_accepted_at"]


def test_client_one_may_accept_either_version(tmp_path, monkeypatch) -> None:
    module = _bind(_load_app(tmp_path, **PRODUCTION))
    monkeypatch.setattr(module.terms.time, "time", lambda: _day("2026-12-10"))
    with TestClient(module.app) as http:
        first = http.post("/v1/accounts", json={}).json()
        second_key = http.post("/v1/accounts", json={}).json()["api_key"]
        for key, version in ((first["api_key"], "2026-12-05"), (second_key, "2026-12-10")):
            client_id = http.get("/v1/client", headers={"X-Api-Key": key}).json()["client_id"]
            _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (_day("2026-11-01"), client_id))
            _sql(module, "DELETE FROM terms_acceptances WHERE client_id = ?", (client_id,))
            seen = http.get("/v1/client", headers={"X-Api-Key": key}).json()
            assert seen["terms_can_charge"] is True
            assert seen["terms_version"] == "2026-12-10"
            assert "terms_current_version" in seen
            accepted = http.post("/v1/client/terms", headers={"X-Api-Key": key}, json={"accept_terms": version})
            assert accepted.status_code == 200, accepted.text
            assert accepted.json()["terms_can_charge"] is True
        late = http.post("/v1/accounts", json={}).json()["api_key"]
        late_id = http.get("/v1/client", headers={"X-Api-Key": late}).json()["client_id"]
        _sql(module, "UPDATE clients SET created_at = ? WHERE id = ?", (_day("2026-12-11"), late_id))
        refused = http.post("/v1/client/terms", headers={"X-Api-Key": late}, json={"accept_terms": "2026-12-05"})
        assert refused.status_code == 400 and refused.json()["error"] == "terms_version_mismatch"
        ok = http.post("/v1/client/terms", headers={"X-Api-Key": late}, json={"accept_terms": "2026-12-10"})
        assert ok.status_code == 200, ok.text


def test_no_version_comparison_remains_outside_the_helper() -> None:
    for relative in ("app/main.py", "app/db_sites.py"):
        text = (ROOT / relative).read_text(encoding="utf-8")
        assert "== config.TERMS_VERSION" not in text
        assert "!= config.TERMS_VERSION" not in text
    terms = (ROOT / "docs" / "hosted-gate-terms.md").read_text(encoding="utf-8")
    for phrase in ("10,000 sats", "180 days", "20 rewards", "365 days", "2026-12-10"):
        assert phrase in terms
    assert (
        "A vendor who does not accept a new version must stop using the service, "
        "unless the new version says that an earlier version they accepted still applies."
    ) in terms


def test_older_terms_html_is_unchanged_and_the_new_page_has_anchors() -> None:
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    import build_terms

    frozen = build_terms.load_frozen(ROOT / "docs" / "terms")
    current = (ROOT / "docs" / "hosted-gate-terms.md").read_text(encoding="utf-8")
    files = build_terms.render_sources(current, frozen)
    for name, digest in OLD_TERMS_SHA256.items():
        assert hashlib.sha256(files[name].encode()).hexdigest() == digest
        assert ' id="' not in files[name]
    assert 'id="referral-program"' in files["index.html"]
    assert 'id="referral-program"' in files["2026-12-10/index.html"]
    assert 'id="accounts-and-projects"' in files["index.html"]
    assert 'id="accounts-and-projects"' in files["2026-12-18/index.html"]
    with pytest.raises(build_terms.BuildError, match="refusing to overwrite"):
        dest = ROOT / "web" / "terms" / "dist"
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / "2026-12-05" / "index.html"
        target.parent.mkdir(parents=True, exist_ok=True)
        original = target.read_text(encoding="utf-8") if target.is_file() else ""
        target.write_text("changed\n", encoding="utf-8")
        try:
            build_terms.write_dest(dest, files)
        finally:
            if original:
                target.write_text(original, encoding="utf-8")
            else:
                target.unlink(missing_ok=True)
