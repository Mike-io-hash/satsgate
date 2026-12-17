"""ASGI app. Unpaid requests get a 402. A credit is taken only after the origin returns 2xx."""

from __future__ import annotations

import base64
import binascii
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from satsgate_proxy import __version__
from satsgate_proxy.client_ip import FLY_CLIENT_IP_HEADER, buyer_ip_for_core
from satsgate_proxy.config import Route as PayRoute
from satsgate_proxy.config import Settings, derived_route
from satsgate_proxy.core_client import (
    CoreResult,
    charge_lightning,
    create_challenge,
    settle_x402,
    unlock_with_preimage,
    unlock_without_preimage,
    verify_x402,
)
from satsgate_proxy.forward import _upstream_response, call_upstream, forward
from satsgate_proxy.macaroon import macaroon_fields
from satsgate_proxy.match import match_request, unsafe_request_path
from satsgate_proxy.mcp_http import (
    ZERO_PAYMENT_HASH,
    FreeForward,
    PaidCall,
    Parsed,
    RpcError,
    UnsupportedCall,
    classify,
    encode_tool_header,
    inspect_post,
    mcp_tool_response,
    mcp_tool_succeeded,
    note_rejection,
    parse_json,
    rejection_body,
    strip_x402_payment,
    x402_meta_payment,
)

log = logging.getLogger("satsgate_proxy")

_PAYMENT_SIGNATURE_MAX = 8192

_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
_POLL_HINT = (
    "Pay the invoice, then retry with Authorization: L402 <macaroon>:<preimage>. "
    "If the wallet does not return a preimage, retry with Authorization: L402 <macaroon> "
    "and this proxy will poll until the invoice settles."
)
_PENDING_HINT = (
    "The invoice is not settled yet. Retry the same Authorization header. Do not pay a new invoice."
)
_IN_BAND_LIGHTNING_HINT = (
    "Pay the Lightning invoice, then repeat this tools/call with the HTTP header "
    "Authorization: L402 <macaroon>:<preimage>. If the wallet does not return a preimage, "
    "send Authorization: L402 <macaroon> and this proxy will poll until the invoice settles."
)
_IN_BAND_X402_HINT = (
    'To pay with x402, repeat this tools/call with the payment payload in params._meta["x402/payment"] '
    "or in the PAYMENT-SIGNATURE header."
)


@dataclass(frozen=True)
class _Notice:
    tool: str
    request_id: object


SELLER_SETUP_DETAIL = "The seller's payment setup is not working right now. Try again later."


def _json(status: int, error: str, notice: _Notice | None = None, **extra: object) -> Response:
    headers = {"Cache-Control": "no-store"}
    retry = extra.get("retry_after_seconds")
    if isinstance(retry, int):
        headers["Retry-After"] = str(retry)
    body = {"ok": False, "error": error, **extra}
    if error == "paywall_unavailable" and "detail" not in body:
        # Buyers get a generic reason. The proxy log names the cause and the fix for the seller.
        body["detail"] = SELLER_SETUP_DETAIL
    if notice is None:
        return JSONResponse(body, status_code=status, headers=headers)
    return _in_band_from_classic(body, notice, headers)


async def _read_body(request: Request, limit: int) -> bytes | JSONResponse:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            size = int(declared)
        except ValueError:
            return _json(400, "invalid_content_length")
        if size > limit:
            return _json(413, "request_too_large")
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > limit:
            return _json(413, "request_too_large")
        chunks.extend(chunk)
    return bytes(chunks)


def _payment_signature(request: Request) -> str | None:
    if "payment-signature" not in request.headers:
        return None
    return request.headers.get("payment-signature", "").strip()


def _l402_authorization(request: Request) -> str | None:
    raw = request.headers.get("authorization")
    if not raw:
        return None
    scheme = raw.split(None, 1)[0].lower()
    if scheme in {"l402", "lsat"}:
        return raw.strip()
    return None


def _split_token(header: str) -> tuple[str, str | None]:
    try:
        _scheme, token = header.split(None, 1)
    except ValueError as exc:
        raise ValueError("malformed Authorization header") from exc
    token = token.strip()
    if ":" in token:
        macaroon, preimage = token.split(":", 1)
    else:
        macaroon, preimage = token, ""
    if not macaroon or any(char.isspace() for char in macaroon):
        raise ValueError("malformed L402 token")
    if preimage == "":
        return macaroon, None
    try:
        raw = bytes.fromhex(preimage)
    except ValueError as exc:
        raise ValueError("preimage is not hex") from exc
    if len(raw) != 32:
        raise ValueError("preimage is not hex")
    return macaroon, preimage.lower()


def _peer(request: Request) -> str:
    client = request.client
    if client is None or not client.host:
        return "unknown"
    return client.host


def _read_x402_document(encoded: str) -> dict | None:
    try:
        parsed = parse_json(base64.b64decode(encoded, validate=True).decode("utf-8"))
    except (binascii.Error, UnicodeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def _in_band_envelope(
    structured: dict[str, object],
    notice: _Notice,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    text = json.dumps(structured, separators=(",", ":"), ensure_ascii=False)
    payload = {
        "jsonrpc": "2.0",
        "id": notice.request_id,
        "result": {
            "content": [{"type": "text", "text": text}],
            "structuredContent": structured,
            "isError": True,
            "resultType": "complete",
        },
    }
    out = {"Cache-Control": "no-store"}
    if headers is not None and "Retry-After" in headers:
        out["Retry-After"] = headers["Retry-After"]
    return JSONResponse(payload, status_code=200, headers=out)


def _in_band_from_classic(body: dict[str, object], notice: _Notice, headers: dict[str, str]) -> JSONResponse:
    structured: dict[str, object] = {}
    for key, value in body.items():
        if key == "ok":
            continue
        structured[key] = value
        if key == "error":
            structured["tool"] = notice.tool
    return _in_band_envelope(structured, notice, headers)


def _price_notice(challenge, reason: str | None, route: PayRoute, notice: _Notice) -> JSONResponse:
    lightning = bool(challenge.www_authenticate)
    document = None
    if challenge.offers_x402:
        document = _read_x402_document(challenge.payment_required)
        if document is None:
            log.warning("core challenge x402 document was not readable")
    if document is None and not lightning:
        return _in_band_envelope({"error": "paywall_unavailable", "tool": notice.tool, "detail": SELLER_SETUP_DETAIL}, notice)
    max_uses, access_seconds = route.access.policy()
    structured: dict[str, object] = {}
    if document is not None:
        structured.update(document)
    structured["error"] = "payment_required"
    structured["tool"] = notice.tool
    if lightning:
        structured["lightning"] = {
            "amount_sats": challenge.amount_sats,
            "invoice": challenge.invoice,
            "invoice_expires_at": challenge.invoice_expires_at,
            "macaroon": challenge.macaroon,
            "payment_hash": challenge.payment_hash,
            "resource": challenge.resource,
            "max_uses": max_uses,
            "access_seconds": access_seconds,
        }
    if document is not None and isinstance(challenge.x402, dict):
        structured["x402"] = challenge.x402
        if "testing" in challenge.x402:
            structured["testing"] = challenge.x402["testing"]
        if "x402_mode" in challenge.x402:
            structured["x402_mode"] = challenge.x402["x402_mode"]
    if reason:
        structured["reason"] = reason
    parts: list[str] = []
    if lightning:
        parts.append(_IN_BAND_LIGHTNING_HINT)
    if document is not None:
        parts.append(_IN_BAND_X402_HINT)
    structured["hint"] = " ".join(parts)
    if challenge.powered_by is not None:
        structured["powered_by"] = challenge.powered_by
    return _in_band_envelope(structured, notice)


def _challenge_response(
    result: CoreResult, reason: str | None, route: PayRoute, notice: _Notice | None = None
) -> Response:
    challenge = result.challenge
    if challenge is None:
        return _json(502, "paywall_unavailable", notice)
    max_uses, access_seconds = route.access.policy()
    body: dict[str, object] = {
        "ok": False,
        "error": "payment_required",
        "amount_sats": challenge.amount_sats,
        "payment_hash": challenge.payment_hash,
        "invoice": challenge.invoice,
        "invoice_expires_at": challenge.invoice_expires_at,
        "macaroon": challenge.macaroon,
        "resource": challenge.resource,
        "max_uses": max_uses,
        "access_seconds": access_seconds,
        "hint": _POLL_HINT,
    }
    if reason:
        body["reason"] = reason
    headers = {"Cache-Control": "no-store"}
    if challenge.www_authenticate:
        headers["WWW-Authenticate"] = challenge.www_authenticate
    if challenge.offers_x402 and challenge.x402 is not None:
        body["x402"] = challenge.x402
        if "testing" in challenge.x402:
            body["testing"] = challenge.x402["testing"]
        if "x402_mode" in challenge.x402:
            body["x402_mode"] = challenge.x402["x402_mode"]
        headers["PAYMENT-REQUIRED"] = challenge.payment_required
    if challenge.powered_by is not None:
        body["powered_by"] = challenge.powered_by
    if notice is None:
        return JSONResponse(body, status_code=402, headers=headers)
    return _price_notice(challenge, reason, route, notice)


BUYER_REGION_MESSAGE = "Not available in your region."


def _region_refused(notice: _Notice | None = None) -> Response:
    """Neutral answer when the core refuses the buyer's region (or a Tor exit)."""
    return _json(451, "region_unavailable", notice, detail=BUYER_REGION_MESSAGE)


def _buyer_ip(request: Request, settings: Settings) -> str | None:
    return buyer_ip_for_core(
        peer=_peer(request),
        forwarded_for=request.headers.get("x-forwarded-for"),
        trusted_proxies=settings.trusted_proxies,
        source=settings.client_ip_source,
        fly_header=request.headers.get(FLY_CLIENT_IP_HEADER),
    )


def _x402_failure(result: CoreResult, notice: _Notice | None = None) -> Response:
    if result.action == "region":
        return _region_refused(notice)
    code = result.error
    status = result.http_status
    if result.action == "rejected" and status in {400, 402, 409} and code.isidentifier():
        extra: dict[str, object] = {}
        if result.reason:
            extra["reason"] = result.reason
        if status == 409 and result.retry_after:
            extra["retry_after_seconds"] = int(result.retry_after)
        return _json(status, code, notice, **extra)
    return _json(502, "paywall_unavailable", notice)


def _limited(result: CoreResult, notice: _Notice | None = None) -> Response:
    retry = result.retry_after if result.retry_after is not None else 1
    return _json(429, result.error or "rate_limited", notice, retry_after_seconds=retry)


def _pending(result: CoreResult, notice: _Notice | None = None) -> Response:
    retry = result.retry_after if result.retry_after is not None else 1
    body: dict[str, object] = {
        "ok": False,
        "error": "payment_pending",
        "retry_after_seconds": retry,
        "hint": _PENDING_HINT,
    }
    if result.payment_hash:
        body["payment_hash"] = result.payment_hash
    headers = {"Retry-After": str(retry)}
    if notice is None:
        return JSONResponse(body, status_code=402, headers=headers)
    return _in_band_from_classic(body, notice, headers)


async def _unlock(request: Request, settings: Settings, route: PayRoute, header: str) -> CoreResult:
    client: httpx.AsyncClient = request.app.state.http
    try:
        macaroon, preimage = _split_token(header)
    except ValueError as exc:
        return CoreResult(action="fresh", error=str(exc))
    fields = macaroon_fields(macaroon)
    if fields is not None and fields.get("res") and fields["res"] != route.resource:
        return CoreResult(action="fresh", error="resource mismatch")
    if preimage is None:
        if fields is None or "ph" not in fields:
            return CoreResult(action="fresh", error="invalid macaroon")
        scheme = header.split(None, 1)[0]
        return await unlock_without_preimage(
            client,
            settings,
            route,
            authorization=f"{scheme} {macaroon}",
            payment_hash=fields["ph"],
            buyer_ip=_buyer_ip(request, settings),
        )
    return await unlock_with_preimage(client, settings, route, header, buyer_ip=_buyer_ip(request, settings))


async def _pay_x402(
    request: Request,
    settings: Settings,
    route: PayRoute,
    payment_signature: str,
    *,
    extra_headers: tuple[tuple[str, str], ...] = (),
    delivered=None,
    notice: _Notice | None = None,
    meta_rail: bool = False,
    request_id: object = None,
) -> Response:
    """Verify, call the origin, and settle only after delivery. The proxy never calls the facilitator."""
    client: httpx.AsyncClient = request.app.state.http
    verified = await verify_x402(
        client,
        settings,
        route,
        payment_signature,
        request_path=request.url.path,
        buyer_ip=_buyer_ip(request, settings),
    )
    if verified.action != "serve" or verified.amount_usd_atomic is None or not verified.payment_hash:
        return _x402_failure(verified, notice)
    exchanged = await call_upstream(
        request,
        settings,
        payment_hash=verified.payment_hash,
        resource=route.resource,
        paid_usd_atomic=verified.amount_usd_atomic,
        extra_headers=extra_headers,
    )
    matched = None
    if meta_rail:
        matched = mcp_tool_response(exchanged.status, exchanged.header_items, exchanged.content, request_id)
        accepted = 200 <= exchanged.status < 300 and matched is not None
    else:
        accepted = delivered(exchanged) if delivered is not None else 200 <= exchanged.status < 300
    if exchanged.error or not accepted:
        return exchanged.response(use_spent=False if exchanged.error else None)
    settled = await settle_x402(
        client,
        settings,
        route,
        payment_signature,
        request_path=request.url.path,
        buyer_ip=_buyer_ip(request, settings),
    )
    if settled.action != "settled" or not settled.payment_response:
        return _x402_failure(settled, notice)
    if meta_rail and isinstance(matched, dict):
        return _meta_success(exchanged, matched, settled.payment_response)
    return exchanged.response(use_spent=None, extra=(("PAYMENT-RESPONSE", settled.payment_response),))


async def _serve_lightning(
    request: Request,
    settings: Settings,
    route: PayRoute,
    authorization: str,
    *,
    extra_headers: tuple[tuple[str, str], ...] = (),
    delivered=None,
    notice: _Notice | None = None,
) -> Response | str | None:
    """Confirm the Lightning payment, call the origin, and charge only after delivery."""
    unlocked = await _unlock(request, settings, route, authorization)
    if unlocked.action == "region":
        return _region_refused(notice)
    if unlocked.action == "pending":
        return _pending(unlocked, notice)
    if unlocked.action == "limited":
        return _limited(unlocked, notice)
    if unlocked.action == "unavailable":
        return _json(502, "paywall_unavailable", notice)
    if unlocked.action != "forward":
        return unlocked.error or None

    payment_hash = unlocked.payment_hash
    if not payment_hash:
        fields = None
        try:
            macaroon, _preimage = _split_token(authorization)
            fields = macaroon_fields(macaroon)
        except ValueError:
            fields = None
        if fields is not None:
            payment_hash = fields["ph"]
    if not payment_hash:
        log.warning("settled unlock had no payment hash")
        return _json(502, "paywall_unavailable", notice)
    paid = unlocked.amount_sats if unlocked.amount_sats is not None else route.price_sats
    if isinstance(paid, bool) or not isinstance(paid, int) or paid < 1:
        log.warning("settled unlock had no sats amount")
        return _json(502, "paywall_unavailable", notice)
    exchanged = await call_upstream(
        request,
        settings,
        payment_hash=payment_hash.lower(),
        resource=route.resource,
        paid_sats=paid,
        extra_headers=extra_headers,
    )
    if exchanged.error:
        return exchanged.response(use_spent=False)
    accepted = delivered(exchanged) if delivered is not None else 200 <= exchanged.status < 300
    if not accepted:
        return exchanged.response(use_spent=None)
    charged = await charge_lightning(
        request.app.state.http,
        settings,
        route,
        authorization=authorization,
        payment_hash=payment_hash.lower(),
        buyer_ip=_buyer_ip(request, settings),
    )
    if charged.action == "charged":
        return exchanged.response(use_spent=None)
    if charged.action == "region":
        return _region_refused(notice)
    if charged.action == "fresh":
        return charged.error or "token_used_up"
    return _json(502, "paywall_unavailable", notice)


async def handle(request: Request) -> Response:
    settings: Settings = request.app.state.settings
    method = request.method.upper()
    path = request.url.path
    if path == "/healthz" and method in {"GET", "HEAD"}:
        if method == "HEAD":
            return Response(status_code=200, media_type="application/json")
        payload = {"ok": True, "component": "satsgate-proxy", "version": __version__}
        return Response(json.dumps(payload, separators=(",", ":")).encode("utf-8"), status_code=200, media_type="application/json")

    body = await _read_body(request, settings.max_request_bytes)
    if isinstance(body, Response):
        return body
    request.state.body = body

    raw_path = request.scope.get("raw_path")
    if not isinstance(raw_path, bytes):
        raw_path = str(request.scope.get("path") or "/").encode("utf-8")
    if unsafe_request_path(raw_path):
        return _json(404, "not_found")

    if settings.mode == "receipt":
        from satsgate_proxy.receipt_mode import handle_receipt

        return await handle_receipt(request, settings, method, path)

    found = match_request(settings.routes, settings.free_patterns, method, path)
    if found.kind == "not_found":
        return _json(404, "not_found")
    if found.kind == "method":
        return JSONResponse(
            {"ok": False, "error": "method_not_allowed"},
            status_code=405,
            headers={"Allow": ", ".join(found.allow)},
        )

    if found.kind == "free":
        return await forward(
            request,
            settings,
            payment_hash=None,
            resource=None,
            paid_sats=None,
            use_spent=False,
        )

    route = found.route
    if not isinstance(route, PayRoute):
        return _json(404, "not_found")
    if route.mcp is not None:
        return await _serve_mcp(request, settings, route)
    return await _paywall(request, settings, route)


def _rpc_error(error: RpcError) -> JSONResponse:
    note_rejection(error)
    return JSONResponse(rejection_body(error), status_code=400, headers={"Cache-Control": "no-store"})


def _unsupported(call: UnsupportedCall) -> Response:
    if call.notification:
        return Response(status_code=202)
    body = rejection_body(RpcError("unsupported_method", call.request_id))
    return JSONResponse(body, status_code=200, headers={"Cache-Control": "no-store"})


def _decode_settlement(encoded: str) -> dict | None:
    try:
        parsed = parse_json(base64.b64decode(encoded, validate=True).decode("utf-8"))
    except (binascii.Error, UnicodeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def _meta_success(exchanged, matched: dict, payment_response: str) -> Response:
    """JSON tool result with the settlement. Nothing here may raise."""

    settlement = _decode_settlement(payment_response)
    message = matched
    if settlement is None:
        log.warning("x402 settlement was not readable")
    else:
        result = message.get("result") if isinstance(message, dict) else None
        if isinstance(result, dict):
            meta = result.get("_meta")
            if "_meta" not in result:
                result["_meta"] = {"x402/payment-response": settlement}
            elif isinstance(meta, dict):
                meta["x402/payment-response"] = settlement
            else:
                log.warning("tool result _meta was not an object")
                result["_meta"] = {"x402/payment-response": settlement}
    try:
        body = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        body = exchanged.content
    kept = [
        (name, value)
        for name, value in exchanged.header_items
        if str(name).lower() not in {"content-type", "content-length"}
    ]
    return _upstream_response(
        body,
        200,
        kept,
        (("content-type", "application/json"), ("PAYMENT-RESPONSE", payment_response)),
    )


async def _forward_mcp_free(request: Request, settings: Settings, tool_name: str | None) -> Response:
    request.state.body = strip_x402_payment(request.state.body)
    extra: tuple[tuple[str, str], ...] = ()
    if tool_name is not None:
        extra = (("X-Satsgate-Mcp-Tool", encode_tool_header(tool_name)),)
    exchanged = await call_upstream(
        request,
        settings,
        payment_hash=ZERO_PAYMENT_HASH,
        resource="free",
        paid_sats=0,
        extra_headers=extra,
    )
    return exchanged.response(use_spent=None)


async def _paywall(
    request: Request,
    settings: Settings,
    route: PayRoute,
    *,
    extra_headers: tuple[tuple[str, str], ...] = (),
    delivered=None,
    notice: _Notice | None = None,
    meta_payment: tuple[bool, object] = (False, None),
    request_id: object = None,
) -> Response:
    reason: str | None = None
    authorization = _l402_authorization(request)
    payment_signature = _payment_signature(request)
    has_meta, meta_value = meta_payment
    if has_meta and (payment_signature is not None or authorization is not None):
        return _json(400, "one_rail_only", notice)
    if authorization is not None and payment_signature is not None:
        return _json(400, "one_rail_only", notice)
    if has_meta:
        if not isinstance(meta_value, dict):
            return _json(400, "bad_signature", notice)
        encoded = base64.standard_b64encode(
            json.dumps(meta_value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).decode("ascii")
        if len(encoded) > _PAYMENT_SIGNATURE_MAX:
            return _json(400, "bad_signature", notice)
        return await _pay_x402(
            request,
            settings,
            route,
            encoded,
            extra_headers=extra_headers,
            delivered=delivered,
            notice=notice,
            meta_rail=True,
            request_id=request_id,
        )
    if payment_signature is not None:
        if (
            not payment_signature
            or len(payment_signature.encode("utf-8")) > _PAYMENT_SIGNATURE_MAX
            or any(char in payment_signature for char in "\r\n")
        ):
            return _json(400, "bad_signature", notice)
        return await _pay_x402(
            request,
            settings,
            route,
            payment_signature,
            extra_headers=extra_headers,
            delivered=delivered,
            notice=notice,
        )
    if authorization is not None:
        served = await _serve_lightning(
            request,
            settings,
            route,
            authorization,
            extra_headers=extra_headers,
            delivered=delivered,
            notice=notice,
        )
        if isinstance(served, Response):
            return served
        reason = served

    buyer_ip = _buyer_ip(request, settings)
    challenge = await create_challenge(
        request.app.state.http,
        settings,
        route,
        buyer_ip,
        request_path=request.url.path,
    )
    if challenge.action == "limited":
        return _limited(challenge, notice)
    if challenge.action == "region":
        return _region_refused(notice)
    if challenge.action != "challenge":
        return _json(502, "paywall_unavailable", notice)
    return _challenge_response(challenge, reason, route, notice)


@dataclass(frozen=True)
class Admitted:
    """A payment the core accepted for one request. Nothing is charged yet.

    ``protect`` runs the endpoint, then calls ``settle_payment`` only if the response is 2xx.
    """

    rail: str
    credential: str
    payment_hash: str
    paid_sats: int | None = None
    paid_usd_atomic: int | None = None


async def admit_payment(
    request: Request, settings: Settings, route: PayRoute, notice: _Notice | None = None
) -> Response | Admitted:
    """First half of ``_paywall`` for an app that serves the route itself.

    Returns ``Admitted`` when the request carries a payment the core accepts, else the
    response to send (402 challenge, 402 pending, 400, 429 or 502). Keep it in step with
    ``_paywall``, ``_serve_lightning`` and ``_pay_x402``. ``notice`` turns that response
    into the MCP in-band price notice. Callers that omit it get the same HTTP response
    as before.
    """
    client: httpx.AsyncClient = request.app.state.http
    reason: str | None = None
    authorization = _l402_authorization(request)
    payment_signature = _payment_signature(request)
    if authorization is not None and payment_signature is not None:
        return _json(400, "one_rail_only", notice)
    if payment_signature is not None:
        if (
            not payment_signature
            or len(payment_signature.encode("utf-8")) > _PAYMENT_SIGNATURE_MAX
            or any(char in payment_signature for char in "\r\n")
        ):
            return _json(400, "bad_signature", notice)
        verified = await verify_x402(
            client, settings, route, payment_signature, request_path=request.url.path, buyer_ip=_buyer_ip(request, settings)
        )
        if verified.action != "serve" or verified.amount_usd_atomic is None or not verified.payment_hash:
            return _x402_failure(verified, notice)
        return Admitted(
            rail="x402",
            credential=payment_signature,
            payment_hash=verified.payment_hash,
            paid_usd_atomic=verified.amount_usd_atomic,
        )
    if authorization is not None:
        unlocked = await _unlock(request, settings, route, authorization)
        if unlocked.action == "region":
            return _region_refused(notice)
        if unlocked.action == "pending":
            return _pending(unlocked, notice)
        if unlocked.action == "limited":
            return _limited(unlocked, notice)
        if unlocked.action == "unavailable":
            return _json(502, "paywall_unavailable", notice)
        if unlocked.action == "forward":
            payment_hash = unlocked.payment_hash
            if not payment_hash:
                try:
                    macaroon, _preimage = _split_token(authorization)
                    fields = macaroon_fields(macaroon)
                except ValueError:
                    fields = None
                if fields is not None:
                    payment_hash = fields["ph"]
            if not payment_hash:
                log.warning("settled unlock had no payment hash")
                return _json(502, "paywall_unavailable", notice)
            paid = unlocked.amount_sats if unlocked.amount_sats is not None else route.price_sats
            if isinstance(paid, bool) or not isinstance(paid, int) or paid < 1:
                log.warning("settled unlock had no sats amount")
                return _json(502, "paywall_unavailable", notice)
            return Admitted(
                rail="lightning",
                credential=authorization,
                payment_hash=payment_hash.lower(),
                paid_sats=paid,
            )
        reason = unlocked.error or None
    return await _challenge(request, settings, route, reason, notice)


async def _challenge(
    request: Request, settings: Settings, route: PayRoute, reason: str | None, notice: _Notice | None = None
) -> Response:
    buyer_ip = _buyer_ip(request, settings)
    challenge = await create_challenge(
        request.app.state.http,
        settings,
        route,
        buyer_ip,
        request_path=request.url.path,
    )
    if challenge.action == "limited":
        return _limited(challenge, notice)
    if challenge.action == "region":
        return _region_refused(notice)
    if challenge.action != "challenge":
        return _json(502, "paywall_unavailable", notice)
    return _challenge_response(challenge, reason, route, notice)


async def settle_payment(
    request: Request,
    settings: Settings,
    route: PayRoute,
    admitted: Admitted,
    notice: _Notice | None = None,
) -> Response | tuple[tuple[str, str], ...]:
    """Second half: charge after the endpoint returned 2xx.

    Returns the extra headers for the paid response, or the response to send instead
    when the charge did not go through (the endpoint's response is then dropped).
    """
    client: httpx.AsyncClient = request.app.state.http
    if admitted.rail == "x402":
        settled = await settle_x402(
            client, settings, route, admitted.credential, request_path=request.url.path, buyer_ip=_buyer_ip(request, settings)
        )
        if settled.action != "settled" or not settled.payment_response:
            return _x402_failure(settled, notice)
        return (("PAYMENT-RESPONSE", settled.payment_response),)
    charged = await charge_lightning(
        client,
        settings,
        route,
        authorization=admitted.credential,
        payment_hash=admitted.payment_hash,
        buyer_ip=_buyer_ip(request, settings),
    )
    if charged.action == "charged":
        return ()
    if charged.action == "region":
        return _region_refused(notice)
    if charged.action == "fresh":
        return await _challenge(request, settings, route, charged.error or "token_used_up", notice)
    return _json(502, "paywall_unavailable", notice)


async def _serve_mcp(request: Request, settings: Settings, route: PayRoute) -> Response:
    if request.method.upper() == "DELETE":
        if request.state.body:
            return _rpc_error(RpcError("delete_body_not_allowed"))
        return await _forward_mcp_free(request, settings, None)
    inspected = inspect_post(
        request.state.body,
        content_types=request.headers.getlist("content-type"),
        accepts=request.headers.getlist("accept"),
        raw_headers=list(request.headers.raw),
    )
    if isinstance(inspected, RpcError):
        return _rpc_error(inspected)
    if not isinstance(inspected, Parsed) or route.mcp is None:
        return _rpc_error(RpcError("invalid_message"))
    outcome = classify(inspected, route.mcp, route.name)
    if isinstance(outcome, RpcError):
        return _rpc_error(outcome)
    if isinstance(outcome, UnsupportedCall):
        return _unsupported(outcome)
    if isinstance(outcome, FreeForward):
        return await _forward_mcp_free(request, settings, outcome.tool_name)
    if not isinstance(outcome, PaidCall):
        return _rpc_error(RpcError("invalid_message"))
    derived = derived_route(route, outcome.tool_name)
    extra = (("X-Satsgate-Mcp-Tool", encode_tool_header(outcome.tool_name)),)

    def delivered(exchanged) -> bool:
        if not (200 <= exchanged.status < 300):
            return False
        return mcp_tool_succeeded(exchanged.status, exchanged.header_items, exchanged.content, outcome.request_id)

    notice = None
    if route.mcp is not None and route.mcp.signal == "in_band":
        notice = _Notice(outcome.tool_name, outcome.request_id)
    present, payment = x402_meta_payment(inspected.messages[0])
    request.state.body = strip_x402_payment(request.state.body)
    return await _paywall(
        request,
        settings,
        derived,
        extra_headers=extra,
        delivered=delivered,
        notice=notice,
        meta_payment=(present, payment),
        request_id=outcome.request_id,
    )


def build_app(settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None) -> Starlette:
    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        timeout = httpx.Timeout(max(settings.core_timeout, settings.upstream_timeout))
        app.state.http = httpx.AsyncClient(
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=timeout,
        )
        try:
            yield
        finally:
            await app.state.http.aclose()

    app = Starlette(
        routes=[
            Route("/", handle, methods=_METHODS),
            Route("/{path:path}", handle, methods=_METHODS),
        ],
        lifespan=lifespan,
    )
    app.state.settings = settings
    if settings.mode == "receipt":
        from satsgate_proxy.receipt_mode import open_store

        app.state.receipt_store = open_store(settings.receipt_store)
    return app
