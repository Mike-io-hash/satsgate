"""satsgate referral and satsgate referral --use."""

from __future__ import annotations

from account_home import account_env

import json
from pathlib import Path

import httpx
import pytest
from try_harness import Buf, Core

from satsgate.referral import (
    DISABLED_DETAIL,
    DISABLED_FIX,
    EXPLAINER,
    NEEDS_TERMS,
    SHARE_NOW,
    ReferralOptions,
    run_referral,
)

API = "http://127.0.0.1:9"
KEY = "sg_fakekeyvalue0001"
CODE = "ref-7KQ2M9"
LINK = f"https://satsgate.org/?ref={CODE}"
INSTALL = f"uvx satsgate init --ref {CODE}"
TERMS = "https://satsgate.org/terms#referral-program"
ENV = {
    "SATSGATE_REFERRALS": "1",
    "SATSGATE_TERMS_VERSION": "2026-12-10",
    "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01",
    "SATSGATE_TERMS_MIN_VERSION": "",
}


def _folder(tmp_path: Path, key: str = KEY, name: str = "shop") -> Path:
    root = tmp_path / name
    root.mkdir()
    from account_home import save_account

    save_account(key, root)
    return root


class _Core(httpx.BaseTransport):
    def __init__(self, responder) -> None:
        self.responder = responder
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host != "127.0.0.1":
            raise AssertionError(request.url.host)
        return self.responder(request)


def _run(root: Path, transport, *, human: bool = False, use: str | None = None):
    stdout = Buf(tty=human)
    code = run_referral(
        ReferralOptions(api_url=API, json_mode=not human, use=use, cwd=root),
        transport=transport,
        stdout=stdout,
        stderr=Buf(),
        stdin=Buf(),
    )
    text = stdout.text()
    body = json.loads(text) if text.strip().startswith("{") else None
    return code, body, text


def _show(**extra) -> dict:
    body = {
        "ok": True,
        "code": CODE,
        "link": LINK,
        "install": INSTALL,
        "eligible_to_refer": True,
        "referred": [],
        "referred_total": 0,
        "rewards_last_365_days": 0,
        "terms_url": TERMS,
    }
    body.update(extra)
    return body


def test_human_output_counts_and_reasons(tmp_path: Path) -> None:
    seen: dict = {}

    def respond(request: httpx.Request) -> httpx.Response:
        seen["body"] = _show(
            eligible_to_refer=False,
            eligible_reason=seen.get("reason", "needs_terms"),
            referred_total=150,
            referred_counts={"waiting_first_topup": 2, "pending": 1, "rewarded": 1, "expired": 1, "denied": 1},
            referrer_rewarded_msat=10_000_000,
            referred=[{"status": "rewarded", "rewarded_msat": 1, "at": "2026-12-10"}],
        )
        return httpx.Response(200, json=seen["body"])

    root = _folder(tmp_path)
    code, _body, text = _run(root, _Core(respond), human=True)
    assert code == 0
    assert f"Your referral link: {LINK}" in text
    assert "Command to share:" in text
    assert "cd your-project-folder" in text
    assert INSTALL in text
    assert "&&" not in text
    assert EXPLAINER in text
    assert "Referred accounts: 150" in text
    assert "  Waiting for a first paid top-up: 2" in text
    assert "  Rewarded: 1 (10000 sats to you)" in text
    assert "  Pending: 1" in text
    assert "  Expired: 1" in text
    assert "  Not rewarded: 1" in text
    assert f"Terms: {TERMS}" in text
    assert text.index(EXPLAINER) < text.index("Referred accounts:")
    assert NEEDS_TERMS in text
    assert KEY not in text

    for reason, extra in (
        ("needs_paid_live_unlock", SHARE_NOW),
        ("needs_payout_address", SHARE_NOW),
        ("account_restricted", None),
        ("limit_reached", None),
    ):
        seen["reason"] = reason
        _code, _body, text = _run(root, _Core(respond), human=True)
        if extra:
            assert extra in text
        else:
            assert SHARE_NOW not in text and NEEDS_TERMS not in text


def test_counts_come_from_the_list_when_the_core_omits_them(tmp_path: Path) -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_show(
                referred_total=150,
                referrer_rewarded_msat=None,
                referred=[
                    {"status": "waiting_first_topup", "since": "2026-12-10"},
                    {"status": "rewarded", "rewarded_msat": 1000, "at": "2026-12-10"},
                ],
            ),
        )

    code, _body, text = _run(_folder(tmp_path), _Core(respond), human=True)
    assert code == 0
    assert "Referred accounts: 150" in text
    assert "  Waiting for a first paid top-up: 1" in text
    assert "  Rewarded: 1 (1 sat to you)" in text
    assert "Pending:" not in text


def test_json_keeps_the_core_body_in_order(tmp_path: Path) -> None:
    payload = _show()

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    code, body, text = _run(_folder(tmp_path), _Core(respond))
    assert code == 0
    assert list(body)[:2] == ["schema_version", "exit_code"]
    assert list(body)[2 : 2 + len(payload)] == list(payload)
    assert list(body)[2 + len(payload) :] == ["status", "error", "next_steps", "action_required", "warnings", "menu_command"]
    assert KEY not in text


@pytest.mark.parametrize(
    ("error", "status", "detail", "fix"),
    [
        ("referrals_disabled", 404, DISABLED_DETAIL, DISABLED_FIX),
        (
            "referral_account_predates_program",
            409,
            "This account was created before the referral program started on 2026-12-10, so it cannot be referred. It can still refer other accounts.",
            "uvx satsgate referral",
        ),
        ("referral_already_set", 409, "This account already has a referral code. An account can have one.", "uvx satsgate referral"),
        (
            "referral_locked",
            409,
            "This account already made a paid top-up, so a referral code can no longer be added.",
            "uvx satsgate referral",
        ),
        (
            "referral_window_closed",
            409,
            "Referral codes can be added only in the first 180 days after an account is created.",
            "uvx satsgate referral",
        ),
        (
            "referral_not_found",
            404,
            "Referral code ref-7KQ2M9 was not found. Check the code and run the command again.",
            "uvx satsgate referral --use <code>",
        ),
        (
            "referral_not_found",
            404,
            "Referral code was not found. Check the code and run the command again.",
            "uvx satsgate referral --use <code>",
        ),
        (
            "referral_self",
            409,
            "You cannot use your own referral code, or one from an account that uses the same payout address.",
            "uvx satsgate referral --use <code>",
        ),
    ],
)
def test_use_prints_core_errors_unchanged(tmp_path: Path, error: str, status: int, detail: str, fix: str) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content) == {"code": CODE}
        return httpx.Response(status, json={"ok": False, "error": error, "detail": detail, "fix": fix})

    root = _folder(tmp_path)
    code, body, text = _run(root, _Core(respond), human=True, use=f" {CODE.lower()} ")
    assert code == 1
    assert text.splitlines()[:2] == [detail, fix]
    coded, payload, raw = _run(root, _Core(respond), use=CODE)
    assert coded == 1
    assert payload == {
        "schema_version": 1,
        "ok": False,
        "exit_code": 1,
        "error": {"code": error, "message": detail, "fix": fix},
        "detail": detail,
        "fix": fix,
        "status": "error",
        "next_steps": [fix],
        "action_required": [],
        "warnings": [],
        "menu_command": "uvx satsgate help --json",
    }
    assert KEY not in text and KEY not in raw


def test_use_success_prints_the_date_from_the_core(tmp_path: Path) -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"ok": True, "referred_by_status": "attached", "first_topup_before": "2027-06-08"},
        )

    code, body, text = _run(_folder(tmp_path), _Core(respond), human=True, use=CODE)
    assert code == 0
    assert text.strip() == (
        "Referral code ref-7KQ2M9 added. Your first paid top-up before 2027-06-08 "
        "adds extra prepaid credit equal to that top-up, up to 10,000 sats.\n"
        "To open the Satsgate Dashboard, run: uvx satsgate"
    )
    assert body is None


@pytest.mark.parametrize("status", [404, 405])
def test_old_core_is_shown_as_referrals_disabled(tmp_path: Path, status: int) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if status == 404:
            return httpx.Response(404, json={"detail": "Not Found"})
        return httpx.Response(405, json={"detail": "Method Not Allowed"})

    root = _folder(tmp_path)
    for use in (None, CODE):
        code, body, text = _run(root, _Core(respond), human=True, use=use)
        assert code == 1
        assert text.splitlines()[:2] == [DISABLED_DETAIL, DISABLED_FIX]
        coded, payload, _raw = _run(root, _Core(respond), use=use)
        assert coded == 1
        assert payload["error"] == {"code": "referrals_disabled", "message": DISABLED_DETAIL, "fix": DISABLED_FIX}
        assert payload["detail"] == DISABLED_DETAIL
        assert payload["fix"] == DISABLED_FIX


def test_use_rejected_key_401_and_403(tmp_path: Path) -> None:
    root = _folder(tmp_path)

    def unauthorized(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"ok": False, "error": "invalid_api_key"})

    code, body, text = _run(root, _Core(unauthorized), human=True, use=CODE)
    assert code == 3
    assert text.strip() == "The account key was rejected."
    assert KEY not in text
    coded, payload, raw = _run(root, _Core(unauthorized), use=CODE)
    assert coded == 3
    assert payload["error"] == {
        "code": "invalid_api_key",
        "message": "The account key was rejected.",
        "fix": "uvx satsgate status",
    }
    assert payload["detail"] == "The account key was rejected."
    assert payload["fix"] == "uvx satsgate status"
    assert KEY not in raw

    detail = "This API key can only create paywall challenges, check their status, and verify them."

    def forbidden(_request: httpx.Request) -> httpx.Response:
        # The core sends detail and no fix. The shape is app.main._insufficient_scope.
        return httpx.Response(
            403,
            json={"ok": False, "error": "insufficient_scope", "scope": "paywall", "detail": detail},
        )

    code, body, text = _run(root, _Core(forbidden), human=True, use=CODE)
    assert code == 1
    assert text.splitlines()[:2] == [detail, "uvx satsgate status"]
    assert KEY not in text
    coded, payload, raw = _run(root, _Core(forbidden), use=CODE)
    assert coded == 1
    assert payload["error"] == {"code": "insufficient_scope", "message": detail, "fix": "uvx satsgate status"}
    assert payload["detail"] == detail
    assert payload["fix"] == "uvx satsgate status"
    assert KEY not in raw


def test_missing_account_rejected_key_and_network(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    code, body, text = _run(empty, _Core(lambda _request: httpx.Response(500)))
    assert code == 2
    assert "No account in ~/.satsgate. On the machine where your project will run, open your project folder (cd your-project-folder) and run satsgate init, or run satsgate try to test first." in text
    assert body["error"] == {
        "code": "missing_account",
        "message": "No account in ~/.satsgate. On the machine where your project will run, open your project folder (cd your-project-folder) and run satsgate init, or run satsgate try to test first.",
        "fix": "uvx satsgate init",
    }
    assert body["fix"] == "uvx satsgate init"

    def rejected(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"ok": False, "error": "invalid_api_key"})

    code, body, text = _run(_folder(tmp_path), _Core(rejected), human=True)
    assert code == 3
    assert text.strip() == "The account key was rejected."
    assert KEY not in text

    def down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    code, body, text = _run(_folder(tmp_path, "sg_otherfakekey0002", name="other"), _Core(down))
    assert code == 1
    assert body["error"] == {"code": "network", "message": "ConnectError", "fix": "uvx satsgate referral"}
    assert body["detail"] == "ConnectError"
    assert "sg_otherfakekey0002" not in text


def test_real_core_get_and_use(tmp_path: Path) -> None:
    core = Core(tmp_path / "core", terms_env=ENV)
    try:
        opened = core.http.post("/v1/accounts", json={})
        assert opened.status_code == 201, opened.text
        owner = opened.json()["api_key"]
        code = core.http.get("/v1/client", headers={"X-Api-Key": owner}).json()["referral"]["code"]
        buyer = core.http.post("/v1/accounts", json={})
        assert buyer.status_code == 201
        root = tmp_path / "buyer"
        root.mkdir()
        (root / ".satsgate").mkdir()
        buyer_key = buyer.json()["api_key"]
        account_env().parent.mkdir(parents=True, exist_ok=True)
        account_env().write_text(
            "SATSGATE_ACCOUNT_KEY=" + buyer_key + "\n", encoding="utf-8"
        )
        status, body, text = _run(root, core.transport, use=code.lower())
        assert status == 0, text
        assert body["referred_by_status"] == "attached"
        assert body["exit_code"] == 0
        shown, _view, shown_text = _run(root, core.transport, human=True)
        assert shown == 0, shown_text
        assert "Your referral link:" in shown_text
        assert buyer_key not in shown_text
        other = core.http.post("/v1/accounts", json={})
        other_code = core.http.get("/v1/client", headers={"X-Api-Key": other.json()["api_key"]}).json()["referral"]["code"]
        again, payload, raw = _run(root, core.transport, use=other_code)
        assert again == 1, raw
        assert payload["error"]["code"] == "referral_already_set"
        assert payload["detail"] == "This account already has a referral code. An account can have one."
    finally:
        core.close()
