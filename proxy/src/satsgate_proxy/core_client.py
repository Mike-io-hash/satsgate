"""Calls the hosted (or self-hosted) satsgate core. The buyer never sees core error bodies."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

import httpx

from satsgate_proxy.config import Route, Settings, key_fingerprint

log = logging.getLogger("satsgate_proxy")

_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
_PUBLIC_CODE = re.compile(r"^[a-z0-9_]{1,64}$")

# A presented token cannot be used for this request. Mint a new challenge so
# standard clients, which retry on 402, can recover. These are not 401s.
FRESH_REASONS = frozenset(
    {
        "token_used_up",
        "token_expired",
        "resource mismatch",
        "client mismatch",
        "invalid macaroon",
        "invalid signature",
        "preimage does not match payment_hash",
        "payment_hash mismatch",
        "amount mismatch",
        "invoice mismatch",
        "payee mismatch",
        "token expired",
        "invoice expired",
        "malformed Authorization header",
        "malformed L402 token",
        "preimage is not hex",
        "missing credentials",
        "scheme is not L402",
        "unsupported version",
        "purpose mismatch",
        "invalid payment_hash",
        "not_found",
        "preimage_required",
    }
)

# Merchant configuration. The buyer gets a generic failure, not a new invoice.
MERCHANT_ERRORS = frozenset(
    {
        "api_key_revoked",
        "invalid_api_key",
        "insufficient_scope",
        "resource_not_allowed",
        "client_payee_not_set",
        "access_seconds_too_long",
        "invalid_buyer_ip",
        "payee_fetch_failed",
        "invoice_rejected",
        "db_error",
        "insufficient balance",
    }
)

CHANGE_ADDRESS = "satsgate init --lightning-address YOUR_NEW_LIGHTNING_ADDRESS --replace-lightning-address"


def seller_fix(error: str | None, *, key_env: str = "SATSGATE_API_KEY", key_from_dotenv: bool = False) -> str:
    """What happened to buyers and what to do, in one sentence. No error code and no command.

    Those go in ``fix_command``, so a log line never repeats them. Buyers never see this.
    """
    code = error or ""
    if code == "payee_fetch_failed" or code == "lnurl_provider_error" or code == "lnurl_invalid_response":
        return (
            "buyers get a 502 because the Lightning Address provider did not respond. "
            "Check the address with its provider, or change it"
        )
    if code == "payee_destination_rejected" or code.startswith("lnurl_") or code == "invoice_rejected":
        return (
            "buyers get a 502 because the Lightning Address provider rejected the request "
            "or sent an unusable invoice. Change the address"
        )
    if code == "terms_not_accepted":
        return "buyers get a 502 until this account accepts the Satsgate terms"
    if code in {"invalid_api_key", "api_key_revoked"}:
        where = f"{key_env} (read from ./.env)" if key_from_dotenv else key_env
        action = "Create a new one" if key_from_dotenv else f"Create a new one and set it in {key_env}"
        return f"buyers get a 502 because the project key (sgp_), or a restricted key (sgr_) in an old installation, in {where} does not work. {action}"
    if code == "payee_evm_not_verified":
        return "USDC is on but this account has no verified USDC wallet, so buyers are offered Lightning only"
    if code == "payee_flagged":
        # Neutral and conservative: no steps that would change a payout address.
        return (
            "paid service is paused for this account, so buyers get a 502 and cannot pay. "
            "Credit top-ups are paused, and the credit balance is kept. Contact Satsgate support (see SUPPORT.md)"
        )
    return ""


_FIXES = {
    "payee_fetch_failed": CHANGE_ADDRESS,
    "lnurl_provider_error": CHANGE_ADDRESS,
    "lnurl_invalid_response": CHANGE_ADDRESS,
    "payee_destination_rejected": CHANGE_ADDRESS,
    "invoice_rejected": CHANGE_ADDRESS,
    "terms_not_accepted": "satsgate status --accept-terms",
    "invalid_api_key": "satsgate init --replace-api-key",
    "api_key_revoked": "satsgate init --replace-api-key",
    "payee_evm_not_verified": "satsgate init --usdc",
    "core_unreachable": "check the Satsgate API URL and the network",
}


def fix_command(error: str | None) -> str:
    """`` error=<code> fix="<command>"`` (leading space) for a seller or an agent, or ``""``."""
    code = error or ""
    command = _FIXES.get(code)
    if command is None and code.startswith("lnurl_"):
        command = CHANGE_ADDRESS
    if command is None:
        return ""
    return f' error={code} fix="{command}"'


def seller_line(
    error: str | None, *, http: int | None = None, key_env: str = "SATSGATE_API_KEY", key_from_dotenv: bool = False
) -> str:
    """Human sentence, then ``error=`` and ``fix=`` when they apply. Starts lowercase (follow ``Satsgate: ``)."""
    human = seller_fix(error, key_env=key_env, key_from_dotenv=key_from_dotenv)
    if not human:
        human = f"buyers get a 502 (HTTP {http})" if http is not None else "buyers get a 502"
    tail = fix_command(error)
    if not tail and error:
        tail = f" error={error}"
    return f"{human}.{tail}"


_usdc_fallback_logged = False
# After payee_evm_not_verified, challenges skip USDC for this long, so a seller with an
# unverified wallet costs one core call per 402, not two. Keyed by the API key.
USDC_RETRY_SECONDS = 60.0
_usdc_paused: dict[str, float] = {}


def _log_usdc_fallback() -> None:
    global _usdc_fallback_logged
    if _usdc_fallback_logged:
        return
    _usdc_fallback_logged = True
    log.warning("Satsgate: %s", seller_line("payee_evm_not_verified"))


# The same seller problem is not logged again for this long. A bad key or a Lightning Address that does
# not answer fails every buyer request, so one line per buyer would bury the log and the fix in it.
QUIET_SECONDS = 300.0
_QUIET_MAX = 256
# (key fingerprint, error code) -> [quiet until (monotonic), repeats left out of the log]
_quiet: dict[tuple[str, str], list[float | int]] = {}


def _log_seller_problem(api_key: str, code: str, text: str) -> None:
    """WARNING for a seller problem: the first time at once, then once every ``QUIET_SECONDS`` with a count."""
    now = time.monotonic()
    key = (key_fingerprint(api_key), code)
    state = _quiet.get(key)
    if state is not None and now < state[0]:
        state[1] += 1
        return
    repeats = int(state[1]) if state is not None else 0
    if len(_quiet) >= _QUIET_MAX:
        for stale in [item for item, value in _quiet.items() if now >= value[0]]:
            del _quiet[stale]
        if len(_quiet) >= _QUIET_MAX:
            _quiet.clear()
    _quiet[key] = [now + QUIET_SECONDS, 0]
    if repeats:
        text += f" ({repeats} more in the last {int(QUIET_SECONDS // 60)} minutes)"
    log.warning("%s", text)


SPENT_NOTE = (
    "The payment was accepted before the origin was called. This use is spent. Credits are not refunded."
)


@dataclass(frozen=True)
class Challenge:
    macaroon: str
    invoice: str
    payment_hash: str
    invoice_expires_at: int
    amount_sats: int
    www_authenticate: str
    resource: str
    payment_required: str = ""
    x402: dict | None = None
    powered_by: dict | None = None

    @property
    def offers_x402(self) -> bool:
        return bool(self.payment_required and self.x402)


@dataclass(frozen=True)
class CoreResult:
    action: str
    error: str = ""
    retry_after: int | None = None
    payment_hash: str = ""
    amount_sats: int | None = None
    amount_usd_atomic: int | None = None
    challenge: Challenge | None = None
    payment_response: str = ""
    reason: str = ""
    http_status: int = 0


def _json_body(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except Exception:
        log.warning("core returned a non-JSON body http %s", response.status_code)
        return {}
    if not isinstance(data, dict):
        return {}
    return data


def _error_code(body: dict) -> str:
    error = body.get("error")
    return error if isinstance(error, str) else ""


def _retry_after(response: httpx.Response, body: dict, default: int) -> int:
    raw = response.headers.get("retry-after", "")
    if raw.isdigit():
        return max(1, int(raw))
    value = body.get("retry_after_seconds")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    return default


def _public_code(error: str, fallback: str) -> str:
    if _PUBLIC_CODE.fullmatch(error):
        return error
    return fallback


def _auth_headers(settings: Settings, buyer_ip: str | None, authorization: str | None = None) -> dict[str, str]:
    headers = {"X-Api-Key": settings.api_key, "Accept": "application/json"}
    if buyer_ip:
        headers["X-Satsgate-Buyer-Ip"] = buyer_ip
    if authorization:
        headers["Authorization"] = authorization
    return headers


def _challenge_headers(settings: Settings, buyer_ip: str | None) -> dict[str, str]:
    """Auth headers for POST /v1/paywall/challenge, plus the Powered by request when it is on."""
    headers = _auth_headers(settings, buyer_ip)
    if settings.powered_by:
        headers["X-Satsgate-Powered-By"] = "1"
    return headers


def _powered_by_block(value: object) -> dict | None:
    """The seller link from the core. A missing or odd block is ignored."""
    if not isinstance(value, dict):
        return None
    name = value.get("name")
    url = value.get("url")
    install = value.get("install")
    if name != "Satsgate" or not isinstance(url, str) or not url.startswith("https://"):
        return None
    if not _install_ok(install):
        return None
    block = {"name": name, "url": url, "install": install}
    install_pip = value.get("install_pip")
    if _install_ok(install_pip):
        block["install_pip"] = install_pip
    run_in = value.get("run_in")
    if _install_ok(run_in):
        block["run_in"] = run_in
    referral_bonus = value.get("referral_bonus")
    if _install_ok(referral_bonus):
        block["referral_bonus"] = referral_bonus
    agent_docs = value.get("agent_docs")
    if isinstance(agent_docs, str) and agent_docs.startswith("https://") and _install_ok(agent_docs):
        block["agent_docs"] = agent_docs
    return block


def _install_ok(value: object) -> bool:
    """A one-line install command of at most 200 characters."""
    return isinstance(value, str) and bool(value) and not any(char in value for char in "\r\n") and len(value) <= 200


# The core refused the address of this server (seller side). The buyer gets the
# usual 502; the operator sees this line in the proxy log.
SELLER_REGION_LOG = (
    "satsgate refused this server's address: requests from this region or from Tor aren't accepted. "
    "See https://satsgate.org/terms"
)


def _region(response: httpx.Response, body: dict) -> CoreResult | None:
    """451 from the core. Buyer side -> action "region" (neutral 451 to the buyer)."""
    if response.status_code != 451:
        return None
    if _error_code(body) == "buyer_region_unavailable":
        return CoreResult(action="region", error="region_unavailable")
    log.error("%s", SELLER_REGION_LOG)
    return CoreResult(action="unavailable", error="paywall_unavailable")


def _www_authenticate(macaroon: str, invoice: str, supplied: object) -> str:
    if isinstance(supplied, str) and supplied.startswith('L402 macaroon="') and "invoice=" in supplied:
        mac_at = supplied.find("macaroon=")
        inv_at = supplied.find("invoice=")
        if mac_at != -1 and inv_at != -1 and mac_at < inv_at and "\n" not in supplied and "\r" not in supplied:
            return supplied
    if any(char in macaroon or char in invoice for char in '"\r\n'):
        raise ValueError("invalid challenge")
    return f'L402 macaroon="{macaroon}", invoice="{invoice}"'


def classify_unlock(status: int, body: dict) -> str:
    error = _error_code(body)
    if status == 200 and body.get("settled") is True and body.get("status") != "pending":
        return "forward"
    if status == 200 and (body.get("status") == "pending" or body.get("settled") is False):
        return "pending"
    if error == "payment_pending" or (status == 402 and body.get("status") == "pending"):
        return "pending"
    if status == 429:
        return "limited"
    if error in MERCHANT_ERRORS or status in {500, 502, 503}:
        return "unavailable"
    if status == 402:
        return "unavailable"
    if status in {400, 401, 403, 404}:
        return "fresh"
    return "unavailable"


def _unlock_result(response: httpx.Response, *, default_retry: int) -> CoreResult:
    body = _json_body(response)
    error = _error_code(body)
    region = _region(response, body)
    if region is not None:
        return region
    action = classify_unlock(response.status_code, body)
    if action == "forward":
        payment_hash = body.get("payment_hash")
        amount = body.get("amount_sats")
        return CoreResult(
            action="forward",
            payment_hash=payment_hash if isinstance(payment_hash, str) else "",
            amount_sats=amount if isinstance(amount, int) and not isinstance(amount, bool) else None,
        )
    if action == "pending":
        payment_hash = body.get("payment_hash")
        return CoreResult(
            action="pending",
            error="payment_pending",
            retry_after=_retry_after(response, body, default_retry),
            payment_hash=payment_hash if isinstance(payment_hash, str) else "",
        )
    if action == "limited":
        log.warning("core rate limited http %s error %s", response.status_code, error or "rate_limited")
        return CoreResult(
            action="limited",
            error=_public_code(error, "rate_limited"),
            retry_after=_retry_after(response, body, default_retry),
        )
    if action == "fresh":
        log.info("core rejected token http %s error %s", response.status_code, error or "rejected")
        reason = error if error in FRESH_REASONS else ""
        return CoreResult(action="fresh", error=reason)
    log.warning("core unlock unavailable http %s error %s", response.status_code, error or "unavailable")
    return CoreResult(action="unavailable", error="paywall_unavailable")


async def _send(client: httpx.AsyncClient, request: httpx.Request, timeout: float) -> httpx.Response:
    # httpx 0.28 takes the per-request timeout from the request, not send().
    request.extensions["timeout"] = httpx.Timeout(timeout).as_dict()
    return await client.send(request, follow_redirects=False)


def _resource_url(settings: Settings, path: str) -> str:
    base = settings.public_base.rstrip("/")
    if not path.startswith("/"):
        path = "/" + path
    return base + path


async def create_challenge(
    client: httpx.AsyncClient,
    settings: Settings,
    route: Route,
    buyer_ip: str | None,
    *,
    request_path: str,
) -> CoreResult:
    max_uses, access_seconds = route.access.policy()
    payload: dict[str, object] = {
        "resource": route.resource,
        "amount_sats": route.price_sats,
    }
    if route.description:
        payload["memo"] = route.description
    if max_uses is not None:
        payload["max_uses"] = max_uses
    if access_seconds is not None:
        payload["access_seconds"] = access_seconds
    paused_until = _usdc_paused.get(settings.api_key, 0.0)
    offer_usdc = route.x402 and time.monotonic() >= paused_until
    if offer_usdc:
        payload["x402"] = True
        payload["x402_mode"] = route.x402_mode or "test"
        payload["resource_url"] = _resource_url(settings, request_path)
    request = client.build_request(
        "POST",
        f"{settings.core_base_url}/v1/paywall/challenge",
        headers=_challenge_headers(settings, buyer_ip),
        json=payload,
    )
    try:
        response = await _send(client, request, settings.core_timeout)
        body = _json_body(response)
        error = _error_code(body)
        if offer_usdc and response.status_code == 400 and error == "payee_evm_not_verified":
            # Keep selling on Lightning instead of a 502. Only this code: flagged, region and
            # terms errors still stop the sale.
            _log_usdc_fallback()
            _usdc_paused[settings.api_key] = time.monotonic() + USDC_RETRY_SECONDS
            for name in ("x402", "x402_mode", "resource_url"):
                payload.pop(name, None)
            request = client.build_request(
                "POST",
                f"{settings.core_base_url}/v1/paywall/challenge",
                headers=_challenge_headers(settings, buyer_ip),
                json=payload,
            )
            response = await _send(client, request, settings.core_timeout)
            body = _json_body(response)
            error = _error_code(body)
    except httpx.TimeoutException:
        _log_seller_problem(
            settings.api_key,
            "core_timeout",
            f"Satsgate at {settings.core_base_url} did not answer in time ({settings.core_timeout}s). "
            f"Buyers get a 502.{fix_command('core_unreachable')}",
        )
        return CoreResult(action="unavailable", error="paywall_unavailable")
    except httpx.HTTPError:
        _log_seller_problem(
            settings.api_key,
            "core_unreachable",
            f"Satsgate at {settings.core_base_url} did not answer. Buyers get a 502.{fix_command('core_unreachable')}",
        )
        return CoreResult(action="unavailable", error="paywall_unavailable")

    region = _region(response, body)
    if region is not None:
        return region
    if response.status_code == 429:
        log.warning("core challenge limited error %s", error or "rate_limited")
        return CoreResult(
            action="limited",
            error=_public_code(error, "rate_limited"),
            retry_after=_retry_after(response, body, settings.pending_retry_after),
        )
    if response.status_code != 200:
        _log_seller_problem(
            settings.api_key,
            error or f"http_{response.status_code}",
            "Satsgate: "
            + seller_line(
                error,
                http=response.status_code,
                key_env=settings.api_key_env,
                key_from_dotenv=settings.key_from_dotenv,
            ),
        )
        return CoreResult(action="unavailable", error="paywall_unavailable")

    macaroon = body.get("macaroon")
    invoice = body.get("invoice")
    payment_hash = body.get("payment_hash")
    expires = body.get("invoice_expires_at")
    offers_x402 = bool(body.get("payment_required")) and isinstance(body.get("x402"), dict)
    if not offers_x402 and (
        not isinstance(macaroon, str) or not isinstance(invoice, str) or not isinstance(payment_hash, str)
    ):
        log.warning("core challenge missing macaroon, invoice, or payment_hash")
        return CoreResult(action="unavailable", error="paywall_unavailable")
    if offers_x402 and not isinstance(macaroon, str):
        macaroon = ""
        invoice = ""
        payment_hash = ""
    amount = body.get("amount_sats")
    if (
        not isinstance(payment_hash, str)
        or not _HEX64.fullmatch(payment_hash)
        or isinstance(expires, bool)
        or not isinstance(expires, int)
    ):
        log.warning("core challenge has a bad payment_hash or expiry")
        return CoreResult(action="unavailable", error="paywall_unavailable")
    if isinstance(amount, int) and not isinstance(amount, bool) and amount != route.price_sats:
        log.warning("core challenge amount did not match the route")
        return CoreResult(action="unavailable", error="paywall_unavailable")
    header = ""
    if isinstance(macaroon, str) and macaroon and isinstance(invoice, str) and invoice:
        try:
            header = _www_authenticate(macaroon, invoice, body.get("www_authenticate"))
        except ValueError:
            log.warning("core challenge header was rejected")
            return CoreResult(action="unavailable", error="paywall_unavailable")
    payment_required = ""
    x402_body = None
    if offers_x402:
        encoded = body.get("payment_required")
        quoted = body.get("x402")
        if not isinstance(encoded, str) or not encoded or any(char in encoded for char in "\r\n"):
            log.warning("core challenge x402 header was rejected")
            return CoreResult(action="unavailable", error="paywall_unavailable")
        if not isinstance(quoted, dict):
            return CoreResult(action="unavailable", error="paywall_unavailable")
        payment_required = encoded
        x402_body = quoted
    if not header and not payment_required:
        return CoreResult(action="unavailable", error="paywall_unavailable")
    if not isinstance(payment_hash, str):
        payment_hash = ""
    if not isinstance(expires, int) or isinstance(expires, bool):
        expires = 0
    return CoreResult(
        action="challenge",
        challenge=Challenge(
            macaroon=macaroon if isinstance(macaroon, str) else "",
            invoice=invoice if isinstance(invoice, str) else "",
            payment_hash=payment_hash.lower(),
            invoice_expires_at=expires,
            amount_sats=route.price_sats,
            www_authenticate=header,
            resource=route.resource,
            payment_required=payment_required,
            x402=x402_body,
            powered_by=_powered_by_block(body.get("powered_by")) if settings.powered_by else None,
        ),
    )


async def unlock_with_preimage(
    client: httpx.AsyncClient,
    settings: Settings,
    route: Route,
    authorization: str,
    *,
    buyer_ip: str | None = None,
) -> CoreResult:
    request = client.build_request(
        "POST",
        f"{settings.core_base_url}/v1/paywall/verify",
        headers=_auth_headers(settings, buyer_ip, authorization),
        json={"expected_resource": route.resource, "cost_credits": 1, "consume": True, "charge": False},
    )
    try:
        response = await _send(client, request, settings.core_timeout)
    except httpx.TimeoutException:
        log.warning("core verify timed out")
        return CoreResult(action="unavailable", error="paywall_unavailable")
    except httpx.HTTPError:
        log.warning("core verify failed")
        return CoreResult(action="unavailable", error="paywall_unavailable")
    return _unlock_result(response, default_retry=settings.pending_retry_after)


async def unlock_without_preimage(
    client: httpx.AsyncClient,
    settings: Settings,
    route: Route,
    *,
    authorization: str,
    payment_hash: str,
    buyer_ip: str | None = None,
) -> CoreResult:
    request = client.build_request(
        "GET",
        f"{settings.core_base_url}/v1/paywall/status/{payment_hash}",
        headers=_auth_headers(settings, buyer_ip, authorization),
        params={"expected_resource": route.resource, "cost_credits": 1, "consume": "true", "charge": "false"},
    )
    try:
        response = await _send(client, request, settings.core_timeout)
    except httpx.TimeoutException:
        log.warning("core status timed out")
        return CoreResult(action="unavailable", error="paywall_unavailable")
    except httpx.HTTPError:
        log.warning("core status failed")
        return CoreResult(action="unavailable", error="paywall_unavailable")
    return _unlock_result(response, default_retry=settings.pending_retry_after)


def _nonce_hex(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("nonce")
    text = value.strip().lower()
    if text.startswith("0x"):
        text = text[2:]
    if not _HEX64.fullmatch(text):
        raise ValueError("nonce")
    return text


async def charge_lightning(
    client: httpx.AsyncClient,
    settings: Settings,
    route: Route,
    *,
    authorization: str,
    payment_hash: str,
    buyer_ip: str | None = None,
) -> CoreResult:
    """Take the credit only after the origin returned 2xx."""
    request = client.build_request(
        "POST",
        f"{settings.core_base_url}/v1/paywall/charge",
        headers=_auth_headers(settings, buyer_ip, authorization),
        json={"expected_resource": route.resource, "payment_hash": payment_hash, "cost_credits": 1},
    )
    try:
        response = await _send(client, request, settings.core_timeout)
    except httpx.TimeoutException:
        log.warning("core charge timed out")
        return CoreResult(action="unavailable", error="paywall_unavailable")
    except httpx.HTTPError:
        log.warning("core charge failed")
        return CoreResult(action="unavailable", error="paywall_unavailable")
    body = _json_body(response)
    error = _error_code(body)
    region = _region(response, body)
    if region is not None:
        return region
    if response.status_code == 200 and body.get("settled") is True:
        return CoreResult(action="charged", payment_hash=payment_hash)
    if response.status_code == 401 and error in FRESH_REASONS:
        return CoreResult(action="fresh", error=error)
    log.warning("core charge unavailable http %s error %s", response.status_code, error or "unavailable")
    return CoreResult(action="unavailable", error="paywall_unavailable")


def _x402_outcome(response: httpx.Response, *, settle: bool) -> CoreResult:
    body = _json_body(response)
    error = _error_code(body)
    status = response.status_code
    region = _region(response, body)
    if region is not None:
        return region
    if status == 200 and not settle and body.get("serve") is True:
        try:
            amount = body.get("amount_usd_atomic")
            if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1:
                raise ValueError("amount")
            nonce = _nonce_hex(body.get("nonce"))
        except ValueError:
            log.warning("x402 verify response was missing the locked amount or nonce")
            return CoreResult(action="unavailable", error="paywall_unavailable")
        return CoreResult(action="serve", payment_hash=nonce, amount_usd_atomic=amount)
    if status == 200 and settle:
        if body.get("replay") is True:
            log.info("x402 settle answered replay")
            return CoreResult(action="rejected", error="x402_replay", http_status=409)
        header = response.headers.get("payment-response")
        encoded = header.strip() if isinstance(header, str) and header.strip() else body.get("payment_response")
        if not isinstance(encoded, str) or not encoded.strip() or any(char in encoded for char in "\r\n"):
            log.warning("x402 settle response had no PAYMENT-RESPONSE")
            return CoreResult(action="unavailable", error="paywall_unavailable")
        return CoreResult(action="settled", payment_response=encoded.strip())
    reason = body.get("reason")
    if not isinstance(reason, str) or not _PUBLIC_CODE.fullmatch(reason):
        reason = ""
    if status in {400, 402, 409} and _PUBLIC_CODE.fullmatch(error):
        log.info("x402 core rejected http %s error %s", status, error)
        retry_after = _retry_after(response, body, 1) if "retry_after_seconds" in body else None
        return CoreResult(action="rejected", error=error, reason=reason, http_status=status, retry_after=retry_after)
    log.warning("x402 core unavailable http %s error %s", status, error or "unavailable")
    return CoreResult(action="unavailable", error="paywall_unavailable")


async def _x402_post(
    client: httpx.AsyncClient,
    settings: Settings,
    route: Route,
    payment_signature: str,
    *,
    request_path: str,
    settle: bool,
    buyer_ip: str | None = None,
) -> CoreResult:
    path = "/v1/paywall/x402/settle" if settle else "/v1/paywall/x402/verify"
    request = client.build_request(
        "POST",
        f"{settings.core_base_url}{path}",
        headers=_auth_headers(settings, buyer_ip),
        json={
            "resource": route.resource,
            "resource_url": _resource_url(settings, request_path),
            "payment_signature": payment_signature,
        },
    )
    label = "settle" if settle else "verify"
    try:
        response = await _send(client, request, settings.core_timeout)
    except httpx.TimeoutException:
        log.warning("core x402 %s timed out", label)
        return CoreResult(action="unavailable", error="paywall_unavailable")
    except httpx.HTTPError:
        log.warning("core x402 %s failed", label)
        return CoreResult(action="unavailable", error="paywall_unavailable")
    return _x402_outcome(response, settle=settle)


async def verify_x402(
    client: httpx.AsyncClient,
    settings: Settings,
    route: Route,
    payment_signature: str,
    *,
    request_path: str,
    buyer_ip: str | None = None,
) -> CoreResult:
    return await _x402_post(
        client, settings, route, payment_signature, request_path=request_path, settle=False, buyer_ip=buyer_ip
    )


async def settle_x402(
    client: httpx.AsyncClient,
    settings: Settings,
    route: Route,
    payment_signature: str,
    *,
    request_path: str,
    buyer_ip: str | None = None,
) -> CoreResult:
    return await _x402_post(
        client, settings, route, payment_signature, request_path=request_path, settle=True, buyer_ip=buyer_ip
    )
