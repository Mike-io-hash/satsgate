"""Optional preimage for a human payment, and the scannable terminal QR."""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path

import pytest

from satsgate_mcp.buyer import Buyer, BuyerError
from satsgate_mcp.qr import invoice_qr
from satsgate_mcp.remote import call_remote_tool
from test_satsgate_mcp import INVOICE, MAC, PAYMENT, PREIMAGE, _buyer, _challenge, _paid
from test_satsgate_mcp_remote import URL, _lightning, _origin, _priced, _tool_ok


def test_qr_text_is_blocks_and_the_png_is_unchanged() -> None:
    png, text = invoice_qr(INVOICE)
    assert png is not None and png.startswith(b"\x89PNG")
    assert text
    assert "█" in text or "▀" in text or "▄" in text
    rows = [line.strip() for line in text.splitlines() if line.strip()]
    assert rows
    assert not all(set(row) <= {"0", "1"} for row in rows)
    assert invoice_qr("") == (None, None)
    assert invoice_qr("x" * 4097) == (None, None)


def test_preimage_argument_is_on_the_three_buyer_tools() -> None:
    assert "preimage" in inspect.signature(Buyer.pay_and_fetch).parameters
    assert "preimage" in inspect.signature(Buyer.check_payment).parameters
    assert "preimage" in inspect.signature(Buyer.remote_call_tool).parameters
    assert "preimage" in inspect.signature(call_remote_tool).parameters


def test_bad_preimage_is_rejected_before_a_request(tmp_path: Path) -> None:
    buyer, http, _wallet = _buyer(tmp_path, _origin())
    with pytest.raises(BuyerError) as caught:
        asyncio.run(buyer.remote_call_tool(URL, "echo", preimage="not-hex"))
    assert caught.value.code == "invalid_preimage"
    assert http.calls == []
    with pytest.raises(BuyerError) as payment:
        asyncio.run(buyer.check_payment(PAYMENT, preimage="zz"))
    assert payment.value.code == "invalid_preimage"
    with pytest.raises(BuyerError) as both:
        asyncio.run(buyer.remote_call_tool(URL, "echo", preimage=PREIMAGE, payment_signature="c2ln"))
    assert both.value.code == "one_rail_only"


def test_preimage_finishes_a_remote_tool_that_required_one(tmp_path: Path) -> None:
    def on_call(request, body):
        auth = request.headers.get("authorization") or ""
        if auth == f"L402 {MAC}:{PREIMAGE}":
            return _tool_ok(body["id"], "done")
        if auth:
            fresh = _lightning()
            fresh["reason"] = "preimage_required"
            return _priced(body["id"], fresh)
        return _priced(body["id"], _lightning())

    buyer, _http, wallet = _buyer(tmp_path, _origin(on_call=on_call))
    offered = asyncio.run(buyer.remote_call_tool(URL, "echo"))
    assert offered.payload["payment_required"] is True
    done = asyncio.run(buyer.remote_call_tool(URL, "echo", preimage=PREIMAGE.upper()))
    assert done.payload["ok"] is True
    assert done.payload["paid"] is True
    assert wallet.invoices == []
    assert PREIMAGE not in str(done.payload.get("detail") or "")


def test_check_payment_without_preimage_stays_macaroon_only(tmp_path: Path) -> None:
    def handler(request):
        if not request.headers.get("authorization"):
            return _challenge()
        token = request.headers["authorization"].split(" ", 1)[1]
        assert ":" not in token
        return _paid("article")

    buyer, _http, _wallet = _buyer(tmp_path, handler)
    asyncio.run(buyer.pay_and_fetch("https://shop.example/a", "human"))
    fetched = asyncio.run(buyer.check_payment(PAYMENT))
    assert fetched.payload["body"] == "article"


def test_check_payment_preimage_is_sent_when_core_requires_it(tmp_path: Path) -> None:
    phase = {"core": "preimage_required"}

    def handler(request):
        if request.url.host == "core.test":
            if phase["core"] == "preimage_required":
                return __import__("httpx").Response(
                    401,
                    json={"ok": False, "error": "preimage_required", "payment_hash": PAYMENT},
                )
            return __import__("httpx").Response(200, json={"ok": True, "status": "settled", "settled": True})
        if not request.headers.get("authorization"):
            return _challenge()
        token = request.headers["authorization"].split(" ", 1)[1]
        assert token == f"{MAC}:{PREIMAGE}"
        return _paid("with-preimage")

    buyer, _http, _wallet = _buyer(tmp_path, handler, api_key="sgr_testkeyvalue")
    asyncio.run(buyer.pay_and_fetch("https://shop.example/a", "human"))
    blocked = asyncio.run(buyer.check_payment(PAYMENT))
    assert blocked.payload["error"] == "preimage_required"
    fetched = asyncio.run(buyer.check_payment(PAYMENT, preimage=PREIMAGE.upper()))
    assert fetched.payload["body"] == "with-preimage"
