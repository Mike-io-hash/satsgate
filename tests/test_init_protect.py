"""T-PR: `protect(app)` and `@paid(sats=N)` charge for endpoints of a Starlette or FastAPI app in process."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest
from eth_account import Account
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Mount, Route, WebSocketRoute
from test_x402 import _verify_payee

import satsgate
import satsgate_proxy.protect as protect_module
from protect_harness import KEY_ENV, ScriptedCore, Shop, client
from satsgate_proxy.protect import ProtectError, paid, protect

SCRIPTED_KEY = "sgr_scriptedkey0001"
L402 = "L402 bWFjYXJvb24:" + "ab" * 32


@pytest.fixture(autouse=True)
def _free_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")
    monkeypatch.delenv("SATSGATE_PUBLIC_URL", raising=False)


@pytest.fixture()
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    started = Shop(tmp_path, monkeypatch)
    try:
        yield started
    finally:
        started.close()


@pytest.fixture()
def scripted(monkeypatch: pytest.MonkeyPatch) -> ScriptedCore:
    monkeypatch.setenv(KEY_ENV, SCRIPTED_KEY)
    monkeypatch.setenv("SATSGATE_API_URL", "http://127.0.0.1:9")
    return ScriptedCore()


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _fastapi(calls: list[str] | None = None) -> FastAPI:
    seen = calls if calls is not None else []
    app = FastAPI()

    @app.get("/joke")
    @paid(sats=10)
    def joke(request: Request) -> dict:
        seen.append("joke")
        return {
            "joke": "paid",
            "on_loop": _on_loop(),
            "host": request.headers.get("host"),
            "client": request.client.host if request.client else None,
        }

    @app.get("/weather")
    @paid(sats=21)
    async def weather() -> dict:
        seen.append("weather")
        return {"weather": "sunny"}

    @app.get("/health")
    def health() -> dict:
        seen.append("health")
        return {"ok": True}

    return app


# --- T-PR.1: decorator and setup (fail closed) ---


def test_pr_1_1_paid_keeps_the_signature_and_the_route_name(scripted: ScriptedCore) -> None:
    def endpoint(item_id: int, q: str = "x") -> dict:
        """Doc."""
        return {"item": item_id, "q": q}

    wrapped = paid(sats=5)(endpoint)
    assert wrapped is not endpoint
    assert wrapped.__wrapped__ is endpoint
    assert wrapped.__name__ == "endpoint"
    assert wrapped.__doc__ == "Doc."
    app = FastAPI()
    app.get("/items/{item_id}")(wrapped)
    schema = app.openapi()["paths"]["/items/{item_id}"]["get"]
    assert [item["name"] for item in schema["parameters"]] == ["item_id", "q"]
    assert asyncio.iscoroutinefunction(wrapped)


@pytest.mark.parametrize(
    "kwargs",
    [{"sats": 0}, {"sats": True}, {"sats": "10"}, {"sats": 10_000_001}, {"sats": 1, "access": "uses:0"},
     {"sats": 1, "access": "forever"}, {"sats": 1, "name": "bad name"}, {"sats": 1, "description": 5}],
)
def test_pr_1_2_paid_rejects_bad_prices_at_import(kwargs: dict) -> None:
    with pytest.raises(ProtectError):
        paid(**kwargs)


def test_pr_1_3_paid_misuse_is_a_clear_error() -> None:
    def endpoint() -> None:
        return None

    def stream():
        yield b"x"

    async def astream():
        yield b"x"

    class Endpoint:
        pass

    with pytest.raises(TypeError, match=r"@paid\(sats=N\)"):
        paid(10)  # type: ignore[arg-type]
    marked = paid(sats=1)(endpoint)
    with pytest.raises(ProtectError, match="twice"):
        paid(sats=2)(marked)
    with pytest.raises(ProtectError, match="twice"):
        paid(sats=2)(endpoint)
    for generator in (stream, astream):
        with pytest.raises(ProtectError, match="generator"):
            paid(sats=1)(generator)
    with pytest.raises(ProtectError, match="function"):
        paid(sats=1)(Endpoint)


def test_pr_1_4_missing_key_fails_before_serving(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV, raising=False)
    app = _fastapi()
    with pytest.raises(ProtectError) as caught:
        protect(app)
    assert "SATSGATE_API_KEY is not set" in str(caught.value)
    assert "enabled=False" in str(caught.value)
    assert app.user_middleware == []


def test_pr_1_5_account_key_is_refused_and_never_echoed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, "sg_accountkeyvalue1234")
    with pytest.raises(ProtectError) as caught:
        protect(_fastapi())
    assert "is not a restricted key: it must start with sgr_. Use the key that satsgate init writes to .env, and never put your account key in an app." in str(caught.value)
    assert "sg_accountkeyvalue1234" not in str(caught.value)


def test_pr_1_6_usdc_needs_a_mode_and_a_public_url(scripted: ScriptedCore, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ProtectError, match="public URL"):
        protect(_fastapi(), usdc="test", transport=scripted)
    with pytest.raises(ProtectError, match='usdc must be "off", "test" or "live"'):
        protect(_fastapi(), usdc="maybe", transport=scripted)
    with pytest.raises(ProtectError, match="public_base"):
        protect(_fastapi(), usdc="test", public_url="https://shop.example/api", transport=scripted)
    monkeypatch.setenv("SATSGATE_PUBLIC_URL", "https://shop.example")
    assert isinstance(protect(_fastapi(), usdc="live", transport=scripted), FastAPI)


def test_pr_1_7_protect_needs_a_starlette_app_once_and_before_start(scripted: ScriptedCore) -> None:
    async def bare(scope, receive, send) -> None:
        return None

    with pytest.raises(TypeError, match="Starlette or FastAPI"):
        protect(bare)
    app = protect(_fastapi(), transport=scripted)
    with pytest.raises(ProtectError, match="already"):
        protect(app, transport=scripted)
    started = _fastapi()
    with client(started) as http:
        http.get("/health")
    with pytest.raises(RuntimeError, match="before the app starts"):
        protect(started, transport=scripted)


def test_pr_1_8_disabled_serves_paid_endpoints_free_with_a_warning(monkeypatch, caplog) -> None:
    monkeypatch.delenv(KEY_ENV, raising=False)
    calls: list[str] = []
    with caplog.at_level(logging.WARNING, logger="satsgate_proxy"):
        app = protect(_fastapi(calls), enabled=False)
    with client(app) as http:
        response = http.get("/joke")
    assert response.status_code == 200
    assert calls == ["joke"]
    assert "paid endpoints are served without payment" in caplog.text


def test_pr_1_9_same_app_back_and_paywall_innermost(scripted: ScriptedCore) -> None:
    app = _fastapi()
    app.add_middleware(CORSMiddleware, allow_origins=["*"])
    same = protect(app, transport=scripted)
    app.add_middleware(CORSMiddleware, allow_origins=["https://other.example"])
    assert same is app
    assert app.user_middleware[-1].cls is protect_module._Paywall
    with client(app) as http:
        response = http.get("/joke", headers={"Origin": "https://buyer.example"})
    assert response.status_code == 402
    assert response.headers["access-control-allow-origin"] == "*"


def test_pr_1_10_no_core_call_at_startup_or_on_free_endpoints(scripted: ScriptedCore) -> None:
    app = protect(_fastapi(), transport=scripted)
    with client(app) as http:
        free = http.get("/health")
    assert free.status_code == 200
    assert "cache-control" not in free.headers
    assert scripted.calls == []


def test_pr_1_11_without_protect_a_paid_endpoint_is_a_500_and_never_runs() -> None:
    calls: list[str] = []
    app = _fastapi(calls)
    with client(app) as http:
        response = http.get("/joke")
        free = http.get("/health")
    assert response.status_code == 500
    assert free.status_code == 200
    assert calls == ["health"]
    with pytest.raises(RuntimeError, match=r"protect\(app\)"):
        asyncio.run(paid(sats=1)(lambda: None)())


def test_pr_1_12_paid_above_the_route_decorator_is_a_500_never_free(scripted: ScriptedCore, caplog) -> None:
    # Since 0.18.0 protect() refuses to start (test_d1_misplaced_paid_stops_protect). A route
    # added after protect() is still caught at its first request.
    app = FastAPI()
    protect(app, transport=scripted)

    @paid(sats=21)
    @app.get("/wrong")
    def wrong() -> dict:
        return {"secret": "content"}
    with caplog.at_level(logging.ERROR, logger="satsgate_proxy"), client(app) as http:
        response = http.get("/wrong")
    assert response.status_code == 500
    assert response.json() == {"ok": False, "error": "paywall_misconfigured"}
    assert "secret" not in response.text
    assert "Put @paid directly above the function" in caplog.text
    assert scripted.calls == []


# --- T-PR.2: Lightning end to end against the in-process core ---


def test_pr_2_1_unpaid_endpoint_gets_a_402_and_free_endpoint_is_untouched(shop: Shop) -> None:
    calls: list[str] = []
    app = protect(_fastapi(calls), transport=shop.transport)
    with client(app) as http:
        free = http.get("/health")
        unpaid = http.get("/joke")
    assert free.status_code == 200
    assert free.json() == {"ok": True}
    assert unpaid.status_code == 402
    assert unpaid.headers["www-authenticate"].startswith("L402 ")
    assert unpaid.headers["cache-control"] == "no-store"
    assert unpaid.json()["resource"] == "route:joke"
    assert unpaid.json()["amount_sats"] == 10
    assert calls == ["health"]
    assert len(shop.core_calls("/v1/paywall/challenge")) == 1


def test_pr_2_2_payment_unlocks_once_and_takes_one_free_unlock(shop: Shop) -> None:
    calls: list[str] = []
    app = protect(_fastapi(calls), transport=shop.transport)
    before = shop.free_left()
    with client(app) as http:
        token = shop.pay(http.get("/joke"))
        unlocked = http.get("/joke", headers={"Authorization": token})
        again = http.get("/joke", headers={"Authorization": token})
    assert unlocked.status_code == 200, unlocked.text
    assert unlocked.json()["joke"] == "paid"
    assert unlocked.headers["cache-control"] == "no-store"
    assert again.status_code == 402
    assert again.json()["reason"] == "token_used_up"
    assert calls == ["joke"]
    assert shop.free_left() == before - 1
    assert len(shop.core_calls("/v1/paywall/charge")) == 1


def test_pr_2_3_endpoint_sees_the_request_as_sent_and_sync_runs_in_a_thread(shop: Shop) -> None:
    app = protect(_fastapi(), transport=shop.transport)
    with client(app) as http:
        token = shop.pay(http.get("/joke"))
        body = http.get("/joke", headers={"Authorization": token}).json()
    assert body["host"] == "shop.example"
    assert body["client"] == "testclient"
    assert body["on_loop"] is False


def test_pr_2_4_error_response_is_not_charged_and_the_token_still_works(shop: Shop) -> None:
    broken = {"on": True}
    calls: list[str] = []
    app = FastAPI()

    @app.get("/report")
    @paid(sats=10)
    def report() -> dict:
        calls.append("report")
        if broken["on"]:
            raise HTTPException(503, "busy")
        return {"report": "ready"}

    protect(app, transport=shop.transport)
    before = shop.free_left()
    with client(app) as http:
        token = shop.pay(http.get("/report"))
        failed = http.get("/report", headers={"Authorization": token})
        assert shop.free_left() == before
        broken["on"] = False
        fixed = http.get("/report", headers={"Authorization": token})
    assert failed.status_code == 503
    assert failed.json() == {"detail": "busy"}
    assert fixed.status_code == 200
    assert fixed.json() == {"report": "ready"}
    assert calls == ["report", "report"]
    assert len(shop.core_calls("/v1/paywall/charge")) == 1
    assert shop.free_left() == before - 1


def test_pr_2_5_exception_in_the_endpoint_is_a_500_and_not_charged(shop: Shop) -> None:
    app = FastAPI()

    @app.get("/crash")
    @paid(sats=10)
    def crash() -> dict:
        raise RuntimeError("handler bug")

    protect(app, transport=shop.transport)
    before = shop.free_left()
    with client(app) as http:
        token = shop.pay(http.get("/crash"))
        response = http.get("/crash", headers={"Authorization": token})
    assert response.status_code == 500
    assert shop.core_calls("/v1/paywall/charge") == []
    assert shop.free_left() == before


def test_pr_2_6_uses_access_and_path_params(shop: Shop) -> None:
    app = FastAPI()

    @app.get("/items/{item_id}")
    @paid(sats=10, access="uses:2")
    def item(item_id: int) -> dict:
        return {"item": item_id}

    protect(app, transport=shop.transport)
    with client(app) as http:
        unpaid = http.get("/items/1")
        token = shop.pay(unpaid)
        first = http.get("/items/1", headers={"Authorization": token})
        second = http.get("/items/2", headers={"Authorization": token})
        third = http.get("/items/3", headers={"Authorization": token})
    assert unpaid.json()["max_uses"] == 2
    assert first.json() == {"item": 1}
    assert second.json() == {"item": 2}
    assert third.status_code == 402


def test_pr_2_7_a_token_is_bound_to_its_endpoint(shop: Shop) -> None:
    app = protect(_fastapi(), transport=shop.transport)
    with client(app) as http:
        token = shop.pay(http.get("/joke"))
        other = http.get("/weather", headers={"Authorization": token})
        own = http.get("/joke", headers={"Authorization": token})
    assert other.status_code == 402
    assert other.json()["resource"] == "route:weather"
    assert own.status_code == 200


def test_pr_2_8_the_router_decides_what_is_paid(shop: Shop) -> None:
    app = FastAPI()

    @app.get("/items/special")
    def special() -> dict:
        return {"special": True}

    @app.get("/items/{item_id}")
    @paid(sats=10)
    def item(item_id: str) -> dict:
        return {"item": item_id}

    @app.post("/items/{item_id}")
    def update(item_id: str) -> dict:
        return {"updated": item_id}

    protect(app, transport=shop.transport)
    with client(app) as http:
        assert http.get("/items/special").json() == {"special": True}
        assert http.post("/items/7").json() == {"updated": "7"}
        assert http.delete("/items/7").status_code == 405
        assert http.get("/items/7").status_code == 402
        assert http.get("/nothing").status_code == 404
    assert len(shop.core_calls("/v1/paywall/challenge")) == 1


def test_pr_2_9_plain_starlette_app(shop: Shop) -> None:
    @paid(sats=10)
    async def hello(request) -> JSONResponse:
        return JSONResponse({"hello": request.path_params["name"]})

    def free(request) -> PlainTextResponse:
        return PlainTextResponse("free")

    app = Starlette(routes=[Route("/hello/{name}", hello), Route("/free", free)])
    protect(app, transport=shop.transport)
    with client(app) as http:
        assert http.get("/free").text == "free"
        token = shop.pay(http.get("/hello/ana"))
        response = http.get("/hello/ana", headers={"Authorization": token})
    assert response.json() == {"hello": "ana"}


def test_pr_2_10_dependencies_run_first_and_their_errors_skip_the_paywall(shop: Shop) -> None:
    def member(request: Request) -> str:
        if request.headers.get("x-member") != "yes":
            raise HTTPException(401, "members only")
        return "ana"

    app = FastAPI()

    @app.get("/members")
    @paid(sats=10)
    def members(who: str = Depends(member)) -> dict:
        return {"who": who}

    protect(app, transport=shop.transport)
    with client(app) as http:
        refused = http.get("/members")
        unpaid = http.get("/members", headers={"x-member": "yes"})
        token = shop.pay(unpaid)
        served = http.get("/members", headers={"x-member": "yes", "Authorization": token})
    assert refused.status_code == 401
    assert unpaid.status_code == 402
    assert served.json() == {"who": "ana"}
    assert len(shop.core_calls("/v1/paywall/challenge")) == 1


def test_pr_2_11_usdc_offer_on_the_same_402(shop: Shop) -> None:
    _verify_payee(shop.core.http, shop.core.account_key(shop.root), Account.create())
    app = protect(_fastapi(), usdc="test", public_url="https://shop.example", transport=shop.transport)
    with client(app) as http:
        response = http.get("/joke")
    assert response.status_code == 402, response.text
    assert response.headers["www-authenticate"].startswith("L402 ")
    assert response.headers["payment-required"]
    assert response.json()["x402"]["network"] == "eip155:84532"
    challenge = shop.core_calls("/v1/paywall/challenge")[-1]
    assert b'"resource_url":"https://shop.example/joke"' in challenge.content.replace(b" ", b"")


def test_pr_2_12_include_router_prefix_and_mounted_sub_app_are_paid(shop: Shop) -> None:
    router = APIRouter(prefix="/v1")

    @router.get("/quote")
    @paid(sats=10)
    def quote() -> dict:
        return {"quote": "paid"}

    @router.get("/open")
    def open_quote() -> dict:
        return {"quote": "free"}

    @paid(sats=7)
    async def page(request) -> PlainTextResponse:
        return PlainTextResponse("page")

    sub = Starlette(routes=[Route("/page", page)])
    app = FastAPI()
    app.include_router(router)
    app.mount("/sub", sub)
    protect(app, transport=shop.transport)
    with client(app) as http:
        assert http.get("/v1/open").json() == {"quote": "free"}
        unpaid = http.get("/v1/quote")
        token = shop.pay(unpaid)
        served = http.get("/v1/quote", headers={"Authorization": token})
        sub_unpaid = http.get("/sub/page")
        sub_token = shop.pay(sub_unpaid)
        sub_served = http.get("/sub/page", headers={"Authorization": sub_token})
    assert unpaid.json()["resource"] == "route:quote"
    assert served.json() == {"quote": "paid"}
    assert sub_unpaid.json()["amount_sats"] == 7
    assert sub_served.text == "page"


def test_pr_2_13_no_preimage_waits_for_the_invoice_then_unlocks(shop: Shop, monkeypatch) -> None:
    settled = {"done": False}
    shop.core.advertise_verify(monkeypatch, lambda: settled["done"])
    calls: list[str] = []
    app = protect(_fastapi(calls), transport=shop.transport)
    before = shop.free_left()
    with client(app) as http:
        unpaid = http.get("/joke")
        token = "L402 " + unpaid.json()["macaroon"]
        pending = http.get("/joke", headers={"Authorization": token})
        settled["done"] = True
        served = http.get("/joke", headers={"Authorization": token})
    assert pending.status_code == 402
    assert pending.json()["error"] == "payment_pending"
    assert served.status_code == 200, served.text
    assert calls == ["joke"]
    assert shop.free_left() == before - 1


# --- T-PR.3: payment edges against a scripted core ---


def test_pr_3_1_core_down_closes_paid_endpoints_only(scripted: ScriptedCore) -> None:
    scripted.mode = "down"
    calls: list[str] = []
    app = protect(_fastapi(calls), transport=scripted)
    with client(app) as http:
        assert http.get("/health").status_code == 200
        response = http.get("/joke")
        with_token = http.get("/joke", headers={"Authorization": L402})
    assert response.status_code == 502
    assert response.json()["error"] == "paywall_unavailable"
    assert with_token.status_code == 502
    assert calls == ["health"]


def test_pr_3_2_core_rate_limit_is_passed_on(scripted: ScriptedCore) -> None:
    scripted.mode = "limited"
    app = protect(_fastapi(), transport=scripted)
    with client(app) as http:
        response = http.get("/joke")
    assert response.status_code == 429
    assert response.headers["retry-after"] == "12"


def test_pr_3_3_usdc_mode_and_url_reach_the_core(scripted: ScriptedCore) -> None:
    app = protect(_fastapi(), usdc="live", public_url="https://shop.example", transport=scripted)
    with client(app) as http:
        response = http.get("/joke?lang=en")
    assert response.headers["payment-required"] == "dGVzdA"
    path, body = scripted.calls[0]
    assert path == "/v1/paywall/challenge"
    assert body["x402"] is True
    assert body["x402_mode"] == "live"
    assert body["resource_url"] == "https://shop.example/joke"


def test_pr_3_4_x402_settles_only_after_2xx(scripted: ScriptedCore) -> None:
    state = {"fail": True}
    app = FastAPI()

    @app.post("/convert")
    @paid(sats=10)
    async def convert(request: Request) -> dict:
        if state["fail"]:
            raise HTTPException(500, "down")
        return {"converted": (await request.body()).decode()}

    protect(app, usdc="test", public_url="https://shop.example", transport=scripted)
    with client(app) as http:
        failed = http.post("/convert", content=b"abc", headers={"PAYMENT-SIGNATURE": "c2lnbmVk"})
        assert scripted.paths() == ["/v1/paywall/x402/verify"]
        state["fail"] = False
        served = http.post("/convert", content=b"abc", headers={"PAYMENT-SIGNATURE": "c2lnbmVk"})
    assert failed.status_code == 500
    assert served.status_code == 200
    assert served.json() == {"converted": "abc"}
    assert served.headers["payment-response"]
    assert served.headers["cache-control"] == "no-store"
    assert scripted.paths() == ["/v1/paywall/x402/verify", "/v1/paywall/x402/verify", "/v1/paywall/x402/settle"]


def test_pr_3_5_rejected_settle_drops_the_response(scripted: ScriptedCore) -> None:
    scripted.mode = "settle_rejected"
    app = protect(_fastapi(), usdc="test", public_url="https://shop.example", transport=scripted)
    with client(app) as http:
        response = http.get("/weather", headers={"PAYMENT-SIGNATURE": "c2lnbmVk"})
    assert response.status_code == 409
    assert response.json()["error"] == "already_settled"
    assert "sunny" not in response.text


def test_pr_3_6_used_up_at_charge_time_is_a_new_402_and_drops_the_response(scripted: ScriptedCore) -> None:
    scripted.mode = "used_up"
    app = protect(_fastapi(), transport=scripted)
    with client(app) as http:
        response = http.get("/weather", headers={"Authorization": L402})
    assert response.status_code == 402
    assert response.json()["reason"] == "token_used_up"
    assert "sunny" not in response.text
    assert scripted.paths() == ["/v1/paywall/verify", "/v1/paywall/charge", "/v1/paywall/challenge"]


def test_pr_3_7_large_or_streamed_paid_response(scripted: ScriptedCore) -> None:
    app = FastAPI()

    @app.get("/big")
    @paid(sats=10)
    def big() -> PlainTextResponse:
        return PlainTextResponse("x" * 2048)

    @app.get("/stream")
    @paid(sats=10)
    def stream() -> StreamingResponse:
        return StreamingResponse(iter([b"a", b"b", b"c"]), media_type="text/plain")

    protect(app, max_response_bytes=1024, transport=scripted)
    with client(app) as http:
        big_response = http.get("/big", headers={"Authorization": L402})
        assert "/v1/paywall/charge" not in scripted.paths()
        streamed = http.get("/stream", headers={"Authorization": L402})
    assert big_response.status_code == 502
    assert big_response.json()["error"] == "upstream_response_too_large"
    assert streamed.status_code == 200
    assert streamed.text == "abc"
    assert scripted.paths().count("/v1/paywall/charge") == 1


def test_pr_3_8_redirect_from_a_paid_endpoint_is_passed_on_not_charged(scripted: ScriptedCore) -> None:
    app = FastAPI()

    @app.get("/go")
    @paid(sats=10)
    def go() -> RedirectResponse:
        return RedirectResponse("https://elsewhere.example/")

    protect(app, transport=scripted)
    with client(app, follow_redirects=False) as http:
        response = http.get("/go", headers={"Authorization": L402})
    assert response.status_code == 307
    assert "/v1/paywall/charge" not in scripted.paths()


def test_pr_3_9_bad_payment_headers_are_refused_before_the_endpoint(scripted: ScriptedCore) -> None:
    calls: list[str] = []
    app = protect(_fastapi(calls), usdc="test", public_url="https://shop.example", transport=scripted)
    with client(app) as http:
        both = http.get("/joke", headers={"Authorization": L402, "PAYMENT-SIGNATURE": "c2lnbmVk"})
        empty = http.get("/joke", headers={"PAYMENT-SIGNATURE": ""})
        huge = http.get("/joke", headers={"PAYMENT-SIGNATURE": "a" * 9000})
    assert both.json()["error"] == "one_rail_only"
    assert empty.json()["error"] == "bad_signature"
    assert huge.json()["error"] == "bad_signature"
    assert calls == []
    assert scripted.calls == []


def test_pr_3_10_unlock_without_a_sats_amount_is_a_502_and_never_runs(scripted: ScriptedCore) -> None:
    scripted.mode = "zero_amount"
    calls: list[str] = []
    app = protect(_fastapi(calls), transport=scripted)
    with client(app) as http:
        response = http.get("/weather", headers={"Authorization": L402})
    assert response.status_code == 502
    assert response.json()["error"] == "paywall_unavailable"
    assert calls == []


def test_pr_3_11_paid_file_response_is_sent_as_a_body_when_the_server_offers_pathsend(
    scripted: ScriptedCore, tmp_path: Path
) -> None:
    from starlette.responses import FileResponse

    report = tmp_path / "report.txt"
    report.write_text("file body", encoding="utf-8")
    app = FastAPI()

    @app.get("/file")
    @paid(sats=10)
    def file() -> FileResponse:
        return FileResponse(report)

    protect(app, transport=scripted)

    async def server(scope, receive, send) -> None:
        if scope["type"] == "http":
            scope = {**scope, "extensions": {**scope.get("extensions", {}), "http.response.pathsend": {}}}
        await app(scope, receive, send)

    with client(server) as http:
        response = http.get("/file", headers={"Authorization": L402})
    assert response.status_code == 200
    assert response.text == "file body"
    assert scripted.paths().count("/v1/paywall/charge") == 1


# --- T-PR.4: names, nesting, loops ---


def test_pr_4_1_two_endpoints_with_one_name_are_a_500_for_the_second(scripted: ScriptedCore, caplog) -> None:
    app = FastAPI()

    @app.get("/a")
    @paid(sats=10, name="report")
    def first() -> dict:
        return {"a": 1}

    @app.get("/b")
    @paid(sats=10, name="report")
    def second() -> dict:
        return {"b": 2}

    protect(app, transport=scripted)
    with caplog.at_level(logging.ERROR, logger="satsgate_proxy"), client(app) as http:
        assert http.get("/a").status_code == 402
        clash = http.get("/b", headers={"Authorization": L402})
    assert clash.status_code == 500
    assert clash.json()["error"] == "paywall_misconfigured"
    assert "Pass name= to @paid" in caplog.text
    assert "/v1/paywall/verify" not in scripted.paths()


def test_pr_4_2_nested_paid_call_and_protected_sub_app_charge_once(scripted: ScriptedCore) -> None:
    @paid(sats=3)
    def helper() -> str:
        return "inner"

    async def page(request) -> PlainTextResponse:
        return PlainTextResponse(await helper())

    @paid(sats=5)
    async def wrapped_page(request) -> PlainTextResponse:
        return await page(request)

    sub = protect(Starlette(routes=[Route("/page", wrapped_page)]), transport=scripted)
    app = protect(Starlette(routes=[Mount("/sub", sub)]), transport=scripted)
    with client(app) as http:
        response = http.get("/sub/page", headers={"Authorization": L402})
    assert response.status_code == 200
    assert response.text == "inner"
    assert scripted.paths() == ["/v1/paywall/verify", "/v1/paywall/charge"]


def test_pr_4_3_works_without_lifespan_on_new_event_loops(shop: Shop) -> None:
    app = protect(_fastapi(), transport=shop.transport)
    http = client(app)
    first = http.get("/joke")
    token = shop.pay(first)
    second = http.get("/joke", headers={"Authorization": token})
    assert first.status_code == 402
    assert second.status_code == 200


def test_pr_4_4_websocket_endpoint_cannot_be_paid(scripted: ScriptedCore) -> None:
    @paid(sats=1)
    async def socket(websocket) -> None:
        await websocket.accept()

    app = protect(Starlette(routes=[WebSocketRoute("/ws", socket)]), transport=scripted)
    with client(app) as http, pytest.raises(Exception):  # noqa: B017 - the server refuses the socket
        with http.websocket_connect("/ws") as socket_client:
            socket_client.receive_text()
    assert scripted.calls == []
    ticket = protect_module._Ticket(gate=None, scope={"type": "websocket"}, websocket=True)
    token = protect_module._TICKET.set(ticket)
    try:
        with pytest.raises(RuntimeError, match="HTTP endpoints only"):
            asyncio.run(socket(None))
    finally:
        protect_module._TICKET.reset(token)


def test_pr_4_5_shutdown_closes_the_client(scripted: ScriptedCore) -> None:
    app = protect(_fastapi(), transport=scripted)
    with client(app) as http:
        http.get("/joke")
        paywall = _paywall_of(app)
        engines = list(paywall._engines.values())
        assert len(engines) == 1
    assert engines[0].state.http.is_closed


def _paywall_of(app):
    stack = app.middleware_stack
    while stack is not None and not isinstance(stack, protect_module._Paywall):
        stack = getattr(stack, "app", None)
    assert stack is not None
    return stack


# --- T-PR.5: package surface and the proxy functions it uses ---


def test_pr_5_1_satsgate_exports_protect_and_paid() -> None:
    assert satsgate.protect is protect
    assert satsgate.paid is paid
    assert satsgate.__version__ == "0.12.0"
    assert satsgate.paid_tool is protect_module.paid_tool
    with pytest.raises(AttributeError):
        satsgate.nothing_here  # noqa: B018


def test_pr_5_2_settings_from_mapping_reads_secrets_from_the_given_environ(monkeypatch) -> None:
    from satsgate_proxy.config import ConfigError, settings_from_mapping

    monkeypatch.delenv("SHOP_KEY", raising=False)
    data = {
        "core": {"base_url": "https://api.satsgate.org", "api_key_env": "SHOP_KEY"},
        "upstream": {"base_url": "http://127.0.0.1:3000"},
        "origin": {"secret_env": "SHOP_SECRET"},
        "routes": [{"name": "first", "methods": ["GET"], "path": "/paid/**", "price_sats": 10, "access": "per_request", "scope": "route"}],
    }
    settings = settings_from_mapping(data, environ={"SHOP_KEY": SCRIPTED_KEY, "SHOP_SECRET": "s" * 32})
    assert settings.api_key == SCRIPTED_KEY
    assert settings.routes[0].resource == "route:first"
    with pytest.raises(ConfigError, match="SHOP_KEY is not set"):
        settings_from_mapping(data)
    with pytest.raises(ConfigError, match="mapping"):
        settings_from_mapping([("core", {})])  # type: ignore[arg-type]
    with pytest.raises(ConfigError, match="unknown"):
        settings_from_mapping({**data, "extra": 1}, environ={"SHOP_KEY": SCRIPTED_KEY, "SHOP_SECRET": "s" * 32})


def test_pr_5_3_init_for_an_api_names_paid_and_protect(shop: Shop, tmp_path: Path) -> None:
    from init_harness import invoke

    steps = shop.init_body["next_steps"]
    line = next(step for step in steps if "protect(app)" in step)
    assert "@paid(sats=10)" in line
    assert "under the route decorator" in line
    assert "SATSGATE_API_KEY" in line
    mcp_root = tmp_path / "mcp-shop"
    mcp_root.mkdir()
    code, body, _out, _err = invoke(mcp_root, shop.core.transport, kind="mcp")
    assert code == 0, body
    assert not any("protect(app)" in step for step in body["next_steps"])


def _python_blocks(text: str, marker: str) -> str:
    section = text.split(marker, 1)[1]
    return section.split("```python\n", 1)[1].split("```", 1)[0]


@pytest.mark.parametrize(
    ("doc", "path", "price"),
    [("README.md", "/joke", 10), ("proxy/README.md", "/report/daily", 10)],
)
def test_pr_5_4_readme_examples_run_and_answer_402(scripted: ScriptedCore, monkeypatch, doc, path, price) -> None:
    root = Path(__file__).resolve().parents[1]
    code = _python_blocks((root / doc).read_text(encoding="utf-8"), "## Charge from inside a Python app\n")
    real = protect_module.protect
    monkeypatch.setattr(protect_module, "protect", lambda app, **kwargs: real(app, transport=scripted, **kwargs))
    namespace: dict = {"__name__": "readme_example"}
    exec(compile(code, doc, "exec"), namespace)  # noqa: S102 - our own README example
    with client(namespace["app"]) as http:
        unpaid = http.get(path)
        served = http.get(path, headers={"Authorization": L402})
    assert unpaid.status_code == 402
    assert unpaid.json()["amount_sats"] == price
    assert served.status_code == 200
    assert scripted.paths().count("/v1/paywall/charge") == 1
