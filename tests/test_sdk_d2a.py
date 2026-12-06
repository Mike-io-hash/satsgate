"""satsgate-sdk 0.11.1: Lightning when the USDC wallet is not verified, error codes and fixes, HEAD prices.

Only ``satsgate_sdk`` and ``httpx`` are imported, so this file runs in the SDK publish checks.
"""

from __future__ import annotations

import json
import logging

import httpx
import pytest

import satsgate_sdk.client as sdk_client
from satsgate_sdk import PriceList, SatsgateClient, SatsgateError

KEY = "sgr_test_only_0001"
OTHER_KEY = "sgr_test_only_0002"
API = "http://127.0.0.1:9"
NOTICE = (
    "USDC is on but this account has no verified USDC wallet, so buyers are offered Lightning only. "
    'error=payee_evm_not_verified fix="satsgate init --usdc"'
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    sdk_client._usdc_paused.clear()
    monkeypatch.setattr(sdk_client, "_usdc_warned", False)
    yield
    sdk_client._usdc_paused.clear()


class Core:
    """The challenge endpoint. ``usdc_error`` answers every USDC request with that 400."""

    def __init__(self, usdc_error: str | None = None) -> None:
        self.usdc_error = usdc_error
        self.bodies: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        if body.get("x402") and self.usdc_error:
            return httpx.Response(400, json={"ok": False, "error": self.usdc_error})
        payload = {
            "ok": True,
            "resource": body["resource"],
            "amount_sats": body["amount_sats"],
            "macaroon": "bWFj",
            "invoice": "lnbc1",
            "payment_hash": "cd" * 32,
            "valid_until": 1,
            "www_authenticate": 'L402 macaroon="bWFj", invoice="lnbc1"',
        }
        if body.get("x402"):
            payload["payment_required"] = "cmVx"
            payload["x402"] = {"scheme": "exact"}
        return httpx.Response(200, json=payload)


def _sdk(handler, key: str = KEY) -> SatsgateClient:
    return SatsgateClient(base_url=API, api_key=key, transport=httpx.MockTransport(handler))


def _ask(sdk: SatsgateClient):
    return sdk.paywall_challenge(
        resource="route:weather", amount_sats=15, usdc="live", resource_url="https://shop.example/weather"
    )


def test_d2a_unverified_wallet_sells_on_lightning_with_a_notice_and_one_warning(caplog, monkeypatch) -> None:
    core = Core("payee_evm_not_verified")
    caplog.set_level(logging.WARNING, logger="satsgate_sdk")
    first = _ask(_sdk(core))
    assert first.usdc_offered is False
    assert first.notice == NOTICE
    assert first.payment_required is None
    assert first.headers() == {"WWW-Authenticate": 'L402 macaroon="bWFj", invoice="lnbc1"', "Cache-Control": "no-store"}
    assert [bool(body.get("x402")) for body in core.bodies] == [True, False]
    assert "resource_url" not in core.bodies[1] and "x402_mode" not in core.bodies[1]
    # A new client in the same process (a client per request) does not ask for USDC again for 60 s.
    second = _ask(_sdk(core))
    assert second.notice == NOTICE and second.usdc_offered is False
    assert [bool(body.get("x402")) for body in core.bodies] == [True, False, False]
    # Another key is asked on its own.
    _ask(_sdk(core, OTHER_KEY))
    assert [bool(body.get("x402")) for body in core.bodies[3:]] == [True, False]
    assert KEY not in sdk_client._usdc_paused and OTHER_KEY not in sdk_client._usdc_paused  # hashes, not keys
    # After the pause, USDC is asked again; the warning stays once per process.
    monkeypatch.setattr(sdk_client.time, "monotonic", lambda: 10**9)
    _ask(_sdk(core))
    assert bool(core.bodies[-2].get("x402")) is True
    warnings = [record for record in caplog.records if record.name == "satsgate_sdk"]
    assert [record.getMessage() for record in warnings] == ["Satsgate: " + NOTICE]
    assert warnings[0].levelno == logging.WARNING


def test_d2a_usdc_offered_when_the_402_has_usdc() -> None:
    core = Core()
    dual = _ask(_sdk(core))
    plain = _sdk(core).paywall_challenge(resource="route:weather", amount_sats=15)
    assert dual.usdc_offered is True and dual.notice is None
    assert plain.usdc_offered is False and plain.notice is None
    assert "x402" not in core.bodies[1]  # without usdc the request is unchanged


@pytest.mark.parametrize("error", ["payee_flagged", "terms_not_accepted", "region_blocked", "invalid_resource_url"])
def test_d2a_other_usdc_errors_still_raise(error: str) -> None:
    core = Core(error)
    with pytest.raises(SatsgateError) as caught:
        _ask(_sdk(core))
    assert caught.value.error == error
    assert len(core.bodies) == 1
    assert sdk_client._usdc_paused == {}


def test_d2a_flagged_account_has_no_fix() -> None:
    with pytest.raises(SatsgateError) as caught:
        _ask(_sdk(Core("payee_flagged")))
    assert caught.value.fix is None
    assert "fix=" not in str(caught.value)


@pytest.mark.parametrize(
    ("status", "error", "text"),
    [
        (401, "invalid_api_key", 'request failed (401): the API key does not work. error=invalid_api_key fix="satsgate init --replace-api-key"'),
        (401, "api_key_revoked", 'request failed (401): the API key was revoked. error=api_key_revoked fix="satsgate init --replace-api-key"'),
    ],
)
def test_d2a_sdk_errors_carry_the_code_and_the_fix(status: int, error: str, text: str) -> None:
    sdk = _sdk(lambda request: httpx.Response(status, json={"ok": False, "error": error}))
    with pytest.raises(SatsgateError) as caught:
        sdk.paywall_challenge(resource="route:weather", amount_sats=15)
    assert str(caught.value) == text
    assert caught.value.error == error
    assert caught.value.fix == "satsgate init --replace-api-key"
    assert caught.value.status_code == status


def test_d2a_terms_error_keeps_its_text_and_gets_a_fix() -> None:
    sdk = _sdk(lambda request: httpx.Response(403, json={"ok": False, "error": "terms_not_accepted"}))
    with pytest.raises(SatsgateError) as caught:
        sdk.paywall_challenge(resource="route:weather", amount_sats=15)
    assert str(caught.value).startswith("request failed (403): terms_not_accepted")
    assert "SatsgateClient.accept_terms()" in str(caught.value)
    assert caught.value.error == "terms_not_accepted"
    assert caught.value.fix == "satsgate status --accept-terms"


def test_d2a_unknown_errors_have_a_code_and_no_fix() -> None:
    sdk = _sdk(lambda request: httpx.Response(400, json={"ok": False, "error": "something_new"}))
    with pytest.raises(SatsgateError) as caught:
        sdk.paywall_challenge(resource="route:weather", amount_sats=15)
    assert str(caught.value) == "request failed (400): something_new"
    assert caught.value.error == "something_new" and caught.value.fix is None


def test_d2a_head_has_the_get_price() -> None:
    prices = PriceList.from_dict({"version": 1, "prices": {"/weather": 15}})
    get = prices.lookup("GET", "/weather")
    head = prices.lookup("HEAD", "/weather")
    assert head == get and head.sats == 15 and head.resource == "route:weather"
    assert prices.lookup("HEAD", "/other").resource == "route:default"
    assert prices.lookup("HEAD", "/health") is None
    assert prices.lookup("OPTIONS", "/weather") is None


def test_d2a_unknown_field_suggests_the_closest() -> None:
    from satsgate_sdk import PricesError

    with pytest.raises(PricesError, match=r"unknown field 'price' in the prices file\. Did you mean 'prices'\? Allowed fields: "):
        PriceList.from_dict({"version": 1, "price": {"/a": 1}})
