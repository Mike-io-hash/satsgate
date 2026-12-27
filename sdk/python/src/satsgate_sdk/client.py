from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx


log = logging.getLogger("satsgate_sdk")

# What to run to solve an error code, the same commands the proxy and protect print in their logs.
FIXES = {
    "invalid_api_key": "satsgate init --replace-api-key",
    "api_key_revoked": "satsgate init --replace-api-key",
    "payee_evm_not_verified": "satsgate init --usdc",
    "terms_not_accepted": "satsgate status --accept-terms",
}
_SENTENCES = {
    "invalid_api_key": "the API key does not work",
    "api_key_revoked": "the API key was revoked",
    "payee_evm_not_verified": "this account has no verified USDC wallet",
}
USDC_UNVERIFIED = "payee_evm_not_verified"
# After payee_evm_not_verified, challenges skip USDC for this long, so a seller with an unverified
# wallet costs one API call per 402, not two. Shared by every client in the process, keyed by a hash
# of the API key (as the proxy does), so a client per request does not repeat the double call.
USDC_RETRY_SECONDS = 60.0
_usdc_paused: dict[str, float] = {}
# The warning is logged once per process, like the proxy and protect.
_usdc_warned = False


DEFAULT_BASE_URL = "https://api.satsgate.org"
API_KEY_ENV = "SATSGATE_API_KEY"
API_URL_ENV = "SATSGATE_API_URL"


def _dotenv(names: tuple[str, ...]) -> dict[str, str]:
    """``names`` from ./.env. Same rules as satsgate-proxy. Never changes ``os.environ``."""
    try:
        text = (Path.cwd() / ".env").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return {}
    found: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[7:].lstrip()
        name, sep, value = line.partition("=")
        name = name.strip()
        if line.startswith("#") or not sep or name not in names or name in found:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        found[name] = value
    return found


class SatsgateError(RuntimeError):
    """Raised when satsgate returns a non-OK response, or when the client has no API key.

    ``error`` is the error code the API sent and ``fix`` the command that solves it, when there is one.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        data: dict | None = None,
        error: str | None = None,
        fix: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.data = data
        self.error = error
        self.fix = fix


@dataclass(frozen=True)
class Challenge:
    resource: str
    amount_sats: int
    payee_lightning_address: str | None
    macaroon: str
    invoice: str
    payment_hash: str
    valid_until: int
    www_authenticate: str
    claim_until: int | None = None
    invoice_expires_at: int | None = None
    cache_until: int | None = None
    payee_saved: bool = False
    max_uses: int | None = None
    access_seconds: int | None = None
    uses_consumed: int | None = None
    uses_remaining: int | None = None
    access_until: int | None = None
    settled_at: int | None = None
    reused: bool = False
    buyer_ip_accepted: bool = False
    payment_required: str | None = None
    x402: dict | None = None
    # True when the 402 offers USDC as well as Lightning. When USDC was asked for and could not be
    # offered, it is False and ``notice`` says why and what to run.
    usdc_offered: bool = False
    notice: str | None = None

    def headers(self) -> dict[str, str]:
        """The headers of the 402 to send the buyer: Lightning, and USDC when it was asked for."""
        out = {"WWW-Authenticate": self.www_authenticate, "Cache-Control": "no-store"}
        if self.payment_required:
            out["PAYMENT-REQUIRED"] = self.payment_required
        return out


@dataclass(frozen=True)
class X402Result:
    """The answer to ``x402_verify`` or ``x402_settle``.

    ``ok`` is True when the buyer may be served (verify) or the payment was settled (settle).
    When ``ok`` is False, ``error`` says why (for example ``payment_invalid``): answer the
    buyer with a new 402. ``headers()`` holds ``PAYMENT-RESPONSE`` for the 2xx after settle.
    """

    ok: bool
    http_status: int
    error: str | None = None
    reason: str | None = None
    amount_usd_atomic: int | None = None
    nonce: str | None = None
    payment_response: str | None = None

    def headers(self) -> dict[str, str]:
        return {"PAYMENT-RESPONSE": self.payment_response} if self.payment_response else {}


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    client_id: int
    resource: str | None
    payment_hash: str
    charged_credits: int
    new_balance: int
    valid_until: int
    amount_sats: int | None = None
    payee_lightning_address: str | None = None
    claim_until: int | None = None
    invoice_expires_at: int | None = None
    cache_until: int | None = None
    max_uses: int | None = None
    access_seconds: int | None = None
    uses_consumed: int | None = None
    uses_remaining: int | None = None
    access_until: int | None = None
    settled_at: int | None = None
    consumed: bool = False


def _decode_token_bytes(token: str) -> bytes:
    compact = "".join(token.split())
    padded = compact + ("=" * ((4 - (len(compact) % 4)) % 4))
    if any(char in compact for char in "-_"):
        return base64.urlsafe_b64decode(padded)
    return base64.b64decode(padded)


def decode_macaroon_payload(macaroon_b64: str) -> dict[str, Any]:
    """Read the v2 bindings inside a macaroon.

    Accepts the macaroons satsgate issues now and the older signed-JSON tokens.
    This does NOT verify the signature (the server does that in /verify).
    """

    raw = _decode_token_bytes(macaroon_b64)
    if raw.startswith(b"{"):
        payload_bytes, _sig = raw.rsplit(b".", 1)
        return json.loads(payload_bytes.decode("utf-8"))

    from pymacaroons import Macaroon

    mac = Macaroon.deserialize("".join(macaroon_b64.split()))
    fields: dict[str, str] = {}
    for caveat in mac.caveats:
        text = caveat.caveat_id.decode("utf-8") if isinstance(caveat.caveat_id, bytes) else str(caveat.caveat_id)
        key, value = text.split("=", 1)
        fields[key] = value
    return {
        "v": int(fields["v"]),
        "kid": fields.get("kid"),
        "purpose": fields.get("purpose"),
        "cid": int(fields["cid"]) if "cid" in fields else None,
        "ph": fields["ph"].lower(),
        "res": fields["res"],
        "amt": int(fields["amt"]),
        "payee_h": fields.get("payee_h"),
        "inv_h": fields.get("inv_h"),
        "exp": int(fields["exp"]),
    }


def parse_l402_authorization(auth: str) -> tuple[str, str]:
    """Returns (macaroon_b64, preimage_hex). Accepts the L402 and legacy LSAT schemes."""

    if not auth:
        raise SatsgateError("missing Authorization credentials")

    parts = auth.strip().split(None, 1)
    if len(parts) != 2:
        raise SatsgateError("malformed Authorization header")

    scheme, token = parts
    if scheme.lower() not in {"l402", "lsat"}:
        raise SatsgateError("scheme is not L402")

    try:
        macaroon_b64, preimage_hex = token.split(":", 1)
    except ValueError as e:
        raise SatsgateError("malformed L402 token") from e

    # validate hex
    try:
        raw = bytes.fromhex(preimage_hex)
    except ValueError as e:
        raise SatsgateError("preimage is not hex") from e
    if len(raw) != 32:
        raise SatsgateError("preimage is not hex")

    return macaroon_b64, preimage_hex.lower()


def sha256_hex_of_hexbytes(preimage_hex: str) -> str:
    return hashlib.sha256(bytes.fromhex(preimage_hex)).hexdigest()


def _optional_int(data: dict, key: str) -> int | None:
    raw = data.get(key)
    if raw is None or raw == "":
        return None
    return int(raw)


def _policy_limited(data: dict) -> bool:
    """A usage policy must be enforced by the server on every buyer request."""
    return data.get("max_uses") is not None or data.get("access_seconds") is not None


def _lightning_only(body: dict) -> dict:
    return {key: value for key, value in body.items() if key not in {"x402", "x402_mode", "resource_url"}}


def _is_unverified(response: httpx.Response) -> bool:
    """A 400 whose error is exactly ``payee_evm_not_verified``. Flagged, region and terms errors never match."""
    if response.status_code != 400:
        return False
    try:
        data = response.json()
    except Exception:
        return False
    return isinstance(data, dict) and data.get("error") == USDC_UNVERIFIED


def _usdc_notice() -> str:
    """What the seller reads when USDC was asked for and could not be offered. Logged once per process."""
    global _usdc_warned
    text = (
        "USDC is on but this account has no verified USDC wallet, so buyers are offered Lightning only. "
        f'error={USDC_UNVERIFIED} fix="{FIXES[USDC_UNVERIFIED]}"'
    )
    if not _usdc_warned:
        _usdc_warned = True
        log.warning("Satsgate: %s", text)
    return text


def _json_body(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except Exception as exc:
        raise SatsgateError(
            f"request failed ({response.status_code}): non-json response",
            status_code=response.status_code,
            data=None,
        ) from exc
    if not isinstance(data, dict):
        raise SatsgateError(
            f"request failed ({response.status_code}): non-json response",
            status_code=response.status_code,
            data=None,
        )
    return data


_REGION_CODES = frozenset({"region_unavailable", "buyer_region_unavailable"})


def _detail_text(value: object) -> str:
    """A short readable reason from the response ``detail``: a string, or the first validation error."""
    if isinstance(value, str):
        text = value.strip()
    elif isinstance(value, list) and value and isinstance(value[0], dict):
        first = value[0]
        loc = ".".join(str(part) for part in first.get("loc") or () if part != "body")
        msg = str(first.get("msg") or "").strip()
        text = f"{loc}: {msg}" if loc and msg else msg
    else:
        return ""
    return text if len(text) <= 300 else text[:297] + "..."


def _fail(response: httpx.Response, data: dict) -> None:
    code = data.get("error")
    detail = code if isinstance(code, str) else "error"
    text = _detail_text(data.get("detail"))
    if text and text != detail:
        # The server says why and what to do; keep that in the message.
        detail = f"{detail}: {text}"
    if code == "terms_not_accepted":
        detail += ". Read the terms, then call SatsgateClient.accept_terms() with the account key or a machine key"
    fix = FIXES.get(code) if isinstance(code, str) else None
    sentence = _SENTENCES.get(code) if isinstance(code, str) else None
    if sentence and fix:
        detail = f"{sentence}. error={code} fix=\"{fix}\""
    raise SatsgateError(
        f"request failed ({response.status_code}): {detail}",
        status_code=response.status_code,
        data=data,
        error=code if isinstance(code, str) else None,
        fix=fix,
    )


def _accept(response: httpx.Response, *, statuses: set[int]) -> dict:
    data = _json_body(response)
    if response.status_code not in statuses:
        _fail(response, data)
    return data


def create_account(
    *,
    base_url: str,
    timeout_seconds: float = 10.0,
    transport: httpx.BaseTransport | None = None,
) -> dict:
    """Open an account with POST /v1/accounts. No API key is sent.

    The returned dict includes ``api_key`` once. This function does not log it
    and does not retry. ``transport`` is for tests; it is not logged.
    """
    url = f"{base_url.rstrip('/')}/v1/accounts"
    with httpx.Client(timeout=timeout_seconds, transport=transport) as http:
        response = http.post(url, json={}, headers={"Content-Type": "application/json"})
    return _accept(response, statuses={201})


def _cache_deadline(data: dict) -> int:
    """How long the SDK may remember a successful unlock.

    `cache_until` is that hint. Older servers only send `valid_until` (the macaroon exp).
    """
    for key in ("cache_until", "claim_until", "valid_until"):
        value = _optional_int(data, key)
        if value:
            return value
    return 0


class SatsgateClient:
    """Minimal synchronous client for the satsgate API."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout_seconds: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """``SatsgateClient()`` with no arguments works in the folder where ``satsgate init`` ran.

        Each value comes from the argument, else the environment (``SATSGATE_API_KEY``,
        ``SATSGATE_API_URL``), else ``./.env``. The environment always wins over ``./.env``.
        ``base_url`` defaults to ``https://api.satsgate.org``, as in ``protect()`` and the CLI.
        No API key anywhere raises ``SatsgateError`` with ``error="missing_api_key"``.
        """
        key = (api_key or "").strip() or (os.environ.get(API_KEY_ENV) or "").strip()
        url = (base_url or "").strip() or (os.environ.get(API_URL_ENV) or "").strip()
        if not key or not url:
            found = _dotenv((API_KEY_ENV, API_URL_ENV))
            used = []
            if not key and (found.get(API_KEY_ENV) or "").strip():
                key = found[API_KEY_ENV].strip()
                used.append(API_KEY_ENV)
            if not url and (found.get(API_URL_ENV) or "").strip():
                url = found[API_URL_ENV].strip()
                used.append(API_URL_ENV)
            if used:
                log.info("satsgate-sdk: using %s from ./.env", ", ".join(used))
        if not key:
            raise SatsgateError(
                f"{API_KEY_ENV} is not set, and ./.env does not have it. Pass api_key=..., set {API_KEY_ENV} "
                "in the environment, or run satsgate init in this folder to write it to .env",
                error="missing_api_key",
                fix="satsgate init",
            )
        self.base_url = (url or DEFAULT_BASE_URL).rstrip("/")
        self.api_key = key
        self._http = httpx.Client(timeout=timeout_seconds, transport=transport)

        # payment_hash -> cache_until (a cache hint, not a content-access grant)
        self._verified: dict[str, int] = {}

    def __enter__(self) -> "SatsgateClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001
        self.close()

    def close(self) -> None:
        self._http.close()

    def _headers(self) -> dict[str, str]:
        return {"X-Api-Key": self.api_key}

    def _ok_or_raise(self, r: httpx.Response) -> dict:
        """200 with ok=true is success. A 402 on paywall verify still raises."""
        data = _json_body(r)
        if r.status_code != 200 or not data.get("ok"):
            _fail(r, data)
        return data

    # --- Billing / account ---

    def list_plans(self) -> dict:
        """Model B pricing. There is no pack catalogue to index."""
        r = self._http.get(f"{self.base_url}/v1/plans")
        return self._ok_or_raise(r)

    def topup_lightning(self, *, sats: int) -> dict:
        """Issue a Lightning top-up invoice. Requires the account key or a machine key.

        A 402 ``payment_required`` body is the success result. The client does
        not change ``sats`` and does not compute the bonus. There is no
        unauthenticated helper: that path can open an account.
        """
        response = self._http.post(
            f"{self.base_url}/v1/topup/lightning",
            headers={**self._headers(), "Content-Type": "application/json"},
            json={"sats": int(sats)},
        )
        return _accept(response, statuses={402})

    def topup_usdc(
        self,
        *,
        usd: str | None = None,
        usd_atomic: int | None = None,
        payment_signature: str | None = None,
    ) -> dict:
        """Issue or settle a USDC top-up. This client does not sign.

        Without ``payment_signature``, a 402 is success and ``PAYMENT-REQUIRED``
        is copied from the response header. With it, the header is sent and a
        200 settle is success.
        """
        body: dict[str, Any] = {}
        if usd is not None:
            body["usd"] = usd
        if usd_atomic is not None:
            body["usd_atomic"] = int(usd_atomic)
        headers = {**self._headers(), "Content-Type": "application/json"}
        if payment_signature is not None:
            headers["PAYMENT-SIGNATURE"] = payment_signature
        response = self._http.post(
            f"{self.base_url}/v1/topup/usdc",
            headers=headers,
            json=body,
        )
        allowed = {200} if payment_signature is not None else {402}
        data = _accept(response, statuses=allowed)
        if response.status_code == 402:
            data = dict(data)
            data["PAYMENT-REQUIRED"] = response.headers.get("PAYMENT-REQUIRED")
        return data

    def balance(self) -> dict:
        r = self._http.get(f"{self.base_url}/v1/balance", headers=self._headers())
        return self._ok_or_raise(r)

    def get_client(self) -> dict:
        r = self._http.get(f"{self.base_url}/v1/client", headers=self._headers())
        return self._ok_or_raise(r)

    def set_payee(self, lightning_address: str) -> dict:
        r = self._http.post(
            f"{self.base_url}/v1/client/payee",
            headers={**self._headers(), "Content-Type": "application/json"},
            json={"payee_lightning_address": lightning_address},
        )
        return self._ok_or_raise(r)

    def terms(self) -> dict:
        """The account's terms fields from GET /v1/client.

        Keys: ``terms_version`` (None when the server does not ask), ``terms_accepted``,
        ``terms_can_charge``, ``terms_grace_until``, ``terms_next_step``, and ``terms_url``.
        """
        body = self.get_client()
        keys = ("terms_version", "terms_accepted", "terms_can_charge", "terms_grace_until", "terms_next_step", "terms_url")
        return {key: body.get(key) for key in keys}

    def accept_terms(self, version: str | None = None) -> dict:
        """Accept the current Satsgate terms with POST /v1/client/terms. Requires the account key or a machine key.

        ``version`` defaults to the ``terms_version`` the server reports. A server that does not ask
        for acceptance (``terms_version`` None) is left alone and returns its terms fields.
        Read the terms at ``terms_url`` first: accepting includes the vendor declaration.
        """
        if version is None:
            current = self.terms()
            version = current.get("terms_version")
            if not version:
                return current
        r = self._http.post(
            f"{self.base_url}/v1/client/terms",
            headers={**self._headers(), "Content-Type": "application/json"},
            json={"accept_terms": str(version)},
        )
        return self._ok_or_raise(r)

    def create_connect_link(self) -> dict:
        """Mint a one-time wallet link from POST /v1/client/payee/evm/connect.

        The returned dict includes ``connect_url`` and ``expires_at``. The URL
        is not logged.
        """
        r = self._http.post(
            f"{self.base_url}/v1/client/payee/evm/connect",
            headers=self._headers(),
        )
        return self._ok_or_raise(r)

    def create_api_key(self, *, label: str, resource_prefix: str | None = None) -> dict:
        """Create a restricted key. Requires the account key or a machine key. ``api_key`` is shown only in this response.

        A restricted key (prefix ``sgr_``) can challenge, check status, and verify.
        ``resource_prefix`` limits those calls to resources that start with it.
        Pass the returned secret to a new ``SatsgateClient`` for the proxy or MCP server.
        """
        body: dict[str, Any] = {"label": label}
        if resource_prefix is not None:
            body["resource_prefix"] = resource_prefix
        r = self._http.post(
            f"{self.base_url}/v1/api-keys",
            headers={**self._headers(), "Content-Type": "application/json"},
            json=body,
        )
        return self._ok_or_raise(r)

    def list_api_keys(self, *, include_revoked: bool = False) -> dict:
        """List restricted keys for this account. Secrets are not included."""
        r = self._http.get(
            f"{self.base_url}/v1/api-keys",
            headers=self._headers(),
            params={"include_revoked": bool(include_revoked)},
        )
        return self._ok_or_raise(r)

    def revoke_api_key(self, key_id: int) -> dict:
        """Revoke a restricted key. Requires the account key or a machine key. Repeating this is safe."""
        r = self._http.post(
            f"{self.base_url}/v1/api-keys/{int(key_id)}/revoke",
            headers=self._headers(),
        )
        return self._ok_or_raise(r)

    # --- Reporting ---

    def ledger(self, *, limit: int = 50, before_id: int | None = None) -> dict:
        params: dict[str, Any] = {"limit": int(limit)}
        if before_id is not None:
            params["before_id"] = int(before_id)

        r = self._http.get(f"{self.base_url}/v1/ledger", headers=self._headers(), params=params)
        return self._ok_or_raise(r)

    def usage_summary(self, *, since_hours: int = 24) -> dict:
        r = self._http.get(
            f"{self.base_url}/v1/usage/summary",
            headers=self._headers(),
            params={"since_hours": int(since_hours)},
        )
        return self._ok_or_raise(r)

    def usage_daily(self, *, days: int = 30) -> dict:
        r = self._http.get(
            f"{self.base_url}/v1/usage/daily",
            headers=self._headers(),
            params={"days": int(days)},
        )
        return self._ok_or_raise(r)

    def usage_forecast(
        self,
        *,
        lookback_hours: int = 24,
        buffer_days: int = 7,
        max_topups: int = 3,
        trigger_hours: int = 24,
    ) -> dict:
        r = self._http.get(
            f"{self.base_url}/v1/usage/forecast",
            headers=self._headers(),
            params={
                "lookback_hours": int(lookback_hours),
                "buffer_days": int(buffer_days),
                "max_topups": int(max_topups),
                "trigger_hours": int(trigger_hours),
            },
        )
        return self._ok_or_raise(r)

    # --- Paywall ---

    def paywall_challenge(
        self,
        *,
        resource: str,
        amount_sats: int,
        memo: str | None = None,
        ttl_seconds: int | None = None,
        max_uses: int | None = None,
        access_seconds: int | None = None,
        buyer_ip: str | None = None,
        usdc: str | None = None,
        resource_url: str | None = None,
    ) -> Challenge:
        """Ask for one 402. With ``usdc="live"`` (Base) or ``"test"`` (Base Sepolia) and the
        full ``resource_url`` the buyer called, the 402 offers USDC too: send ``headers()``."""
        body: dict[str, Any] = {
            "resource": resource,
            "amount_sats": int(amount_sats),
        }
        if usdc is not None:
            if usdc not in {"test", "live"}:
                raise ValueError('usdc must be "test" or "live" (leave it out for Lightning only)')
            if not resource_url or not str(resource_url).startswith(("https://", "http://")):
                raise ValueError("usdc needs resource_url, the full URL the buyer called (https://...)")
            body["x402"] = True
            body["x402_mode"] = usdc
            body["resource_url"] = str(resource_url)
        if memo is not None:
            body["memo"] = memo
        if ttl_seconds is not None:
            body["ttl_seconds"] = int(ttl_seconds)
        if max_uses is not None:
            body["max_uses"] = int(max_uses)
        if access_seconds is not None:
            body["access_seconds"] = int(access_seconds)

        headers = {**self._headers(), "Content-Type": "application/json"}
        if buyer_ip is not None:
            # Honored only when this connection's peer is a trusted proxy.
            headers["X-Satsgate-Buyer-Ip"] = str(buyer_ip)

        notice: str | None = None
        key_id = hashlib.sha256(self.api_key.encode("utf-8")).hexdigest()
        if usdc is not None and time.monotonic() < _usdc_paused.get(key_id, 0.0):
            body = _lightning_only(body)
            notice = _usdc_notice()
        r = self._http.post(
            f"{self.base_url}/v1/paywall/challenge",
            headers=headers,
            json=body,
        )
        if usdc is not None and notice is None and _is_unverified(r):
            # The wallet for USDC is not verified yet. Sell with Lightning now and say how to finish.
            _usdc_paused[key_id] = time.monotonic() + USDC_RETRY_SECONDS
            notice = _usdc_notice()
            r = self._http.post(
                f"{self.base_url}/v1/paywall/challenge",
                headers=headers,
                json=_lightning_only(body),
            )
        data = self._ok_or_raise(r)

        return Challenge(
            resource=data["resource"],
            amount_sats=int(data["amount_sats"]),
            payee_lightning_address=data.get("payee_lightning_address"),
            macaroon=data["macaroon"],
            invoice=data["invoice"],
            payment_hash=data["payment_hash"],
            valid_until=int(data["valid_until"]),
            www_authenticate=data["www_authenticate"],
            claim_until=_optional_int(data, "claim_until"),
            invoice_expires_at=_optional_int(data, "invoice_expires_at"),
            cache_until=_optional_int(data, "cache_until"),
            payee_saved=bool(data.get("payee_saved")),
            max_uses=_optional_int(data, "max_uses"),
            access_seconds=_optional_int(data, "access_seconds"),
            uses_consumed=_optional_int(data, "uses_consumed"),
            uses_remaining=_optional_int(data, "uses_remaining"),
            access_until=_optional_int(data, "access_until"),
            settled_at=_optional_int(data, "settled_at"),
            reused=bool(data.get("reused")),
            buyer_ip_accepted=bool(data.get("buyer_ip_accepted")),
            payment_required=data.get("payment_required") if isinstance(data.get("payment_required"), str) else None,
            x402=data.get("x402") if isinstance(data.get("x402"), dict) else None,
            usdc_offered=isinstance(data.get("payment_required"), str),
            notice=notice,
        )

    def _x402(self, path: str, payment_signature: str, expected_resource: str, resource_url: str, buyer_ip: str | None) -> X402Result:
        headers = {**self._headers(), "Content-Type": "application/json"}
        if buyer_ip is not None:
            headers["X-Satsgate-Buyer-Ip"] = str(buyer_ip)
        r = self._http.post(
            f"{self.base_url}{path}",
            headers=headers,
            json={"resource": expected_resource, "resource_url": resource_url, "payment_signature": payment_signature},
        )
        data = _json_body(r)
        if r.status_code in {400, 402, 409} and isinstance(data.get("error"), str):
            reason = data.get("reason")
            return X402Result(
                ok=False, http_status=r.status_code, error=data["error"], reason=reason if isinstance(reason, str) else None
            )
        data = self._ok_or_raise(r)
        header = r.headers.get("payment-response")
        encoded = header if header else data.get("payment_response")
        amount = data.get("amount_usd_atomic")
        nonce = data.get("nonce")
        serve = data.get("serve") is True
        return X402Result(
            ok=serve if path.endswith("/verify") else bool(encoded),
            http_status=r.status_code,
            amount_usd_atomic=amount if isinstance(amount, int) and not isinstance(amount, bool) else None,
            nonce=nonce if isinstance(nonce, str) else None,
            payment_response=encoded.strip() if isinstance(encoded, str) and encoded.strip() else None,
        )

    def x402_verify(
        self, *, payment_signature: str, expected_resource: str, resource_url: str, buyer_ip: str | None = None
    ) -> X402Result:
        """Check the buyer's ``PAYMENT-SIGNATURE`` header. No money moves. Serve only when ``ok``."""
        return self._x402("/v1/paywall/x402/verify", payment_signature, expected_resource, resource_url, buyer_ip)

    def x402_settle(
        self, *, payment_signature: str, expected_resource: str, resource_url: str, buyer_ip: str | None = None
    ) -> X402Result:
        """Settle after your response was 2xx, never before. Add ``headers()`` to that response."""
        return self._x402("/v1/paywall/x402/settle", payment_signature, expected_resource, resource_url, buyer_ip)

    def paywall_verify(
        self,
        *,
        authorization_header: str,
        expected_resource: str,
        cost_credits: int = 1,
        use_cache: bool = True,
        consume: bool = False,
        buyer_ip: str | None = None,
    ) -> VerifyResult:
        """Verify payment and spend credits.

        `expected_resource` is required and must exactly match the challenge resource.
        Tokens are v2 and are bound to the satsgate client that minted them.
        `use_cache=True` remembers a successful unlock until `cache_until` (or
        `valid_until` on older servers). That avoids calling verify on every request.
        It is not a content-access window. A challenge with max_uses or access_seconds
        is never cached: pass consume=True on each buyer request so the server can
        take one use. consume=True also skips the cache.
        The server, not this client, decides whether a macaroon whose `exp` has passed
        can still be unlocked inside the invoice claim window.
        Pass `buyer_ip` (the end buyer's address) like on `paywall_challenge`. With a
        country list set on the server, a refused region or Tor exit is HTTP 451
        `buyer_region_unavailable`. Show the buyer only "Not available in your region."
        """

        if not expected_resource or not str(expected_resource).strip():
            raise SatsgateError("expected_resource is required")

        macaroon_b64, preimage_hex = parse_l402_authorization(authorization_header)
        payload = decode_macaroon_payload(macaroon_b64)

        if payload.get("v") != 2:
            raise SatsgateError("unsupported token version")
        if payload.get("res") != expected_resource:
            raise SatsgateError("resource mismatch")

        payment_hash = str(payload.get("ph"))

        # quick local check
        if sha256_hex_of_hexbytes(preimage_hex) != payment_hash:
            raise SatsgateError("preimage does not match payment_hash")

        now = int(time.time())
        remember = use_cache and not consume

        if remember:
            cached_until = self._verified.get(payment_hash)
            if cached_until and now <= cached_until:
                return VerifyResult(
                    ok=True,
                    client_id=-1,
                    resource=str(payload.get("res")),
                    payment_hash=payment_hash,
                    charged_credits=0,
                    new_balance=-1,
                    valid_until=cached_until,
                )

        headers = {
            **self._headers(),
            "Content-Type": "application/json",
            "Authorization": authorization_header,
        }
        if buyer_ip is not None:
            headers["X-Satsgate-Buyer-Ip"] = str(buyer_ip)
        r = self._http.post(
            f"{self.base_url}/v1/paywall/verify",
            headers=headers,
            json={
                "expected_resource": expected_resource,
                "cost_credits": int(cost_credits),
                "consume": bool(consume),
            },
        )
        data = self._ok_or_raise(r)

        vu = int(data.get("valid_until") or 0)
        cache_until = _cache_deadline(data)
        if remember and cache_until and not _policy_limited(data):
            self._verified[payment_hash] = cache_until

        return VerifyResult(
            ok=True,
            client_id=int(data["client_id"]),
            resource=data.get("resource"),
            payment_hash=str(data["payment_hash"]),
            charged_credits=int(data["charged_credits"]),
            new_balance=int(data["new_balance"]),
            valid_until=vu,
            amount_sats=int(data["amount_sats"]) if data.get("amount_sats") is not None else None,
            payee_lightning_address=data.get("payee_lightning_address"),
            claim_until=_optional_int(data, "claim_until"),
            invoice_expires_at=_optional_int(data, "invoice_expires_at"),
            cache_until=cache_until or None,
            max_uses=_optional_int(data, "max_uses"),
            access_seconds=_optional_int(data, "access_seconds"),
            uses_consumed=_optional_int(data, "uses_consumed"),
            uses_remaining=_optional_int(data, "uses_remaining"),
            access_until=_optional_int(data, "access_until"),
            settled_at=_optional_int(data, "settled_at"),
            consumed=bool(data.get("consumed")),
        )

    def _poll(self, send, *, interval_seconds: float, timeout_seconds: float) -> dict:
        """Call `send` until the body says the payment settled or the deadline passes."""
        interval = max(0.0, float(interval_seconds))
        deadline = time.monotonic() + max(0.0, float(timeout_seconds))
        while True:
            response = send()
            try:
                data = response.json()
            except Exception:
                data = None
            if response.status_code == 200 and isinstance(data, dict) and data.get("settled") is True:
                return data
            retryable = isinstance(data, dict) and (
                data.get("status") == "pending" or data.get("error") in {"payment_pending", "lud21_unavailable", "payee_fetch_failed"}
            )
            if response.status_code not in {200, 402, 502} or not retryable or time.monotonic() >= deadline:
                raise SatsgateError(
                    "payment still pending" if retryable else f"request failed ({response.status_code}): {data}",
                    status_code=response.status_code,
                    data=data if isinstance(data, dict) else None,
                )
            time.sleep(interval)

    def poll_topup(
        self,
        *,
        macaroon: str,
        payment_hash: str,
        interval_seconds: float = 2.0,
        timeout_seconds: float = 180.0,
    ) -> dict:
        """Poll `GET /v1/topup/status/{payment_hash}` until LUD-21 settlement.

        Pay the invoice from any wallet, then call this with the macaroon from
        the 402 response. No preimage is sent. The API key is present only on
        the call that creates the account.

        Raises if the provider did not advertise a verify URL (`preimage_required`)
        or the timeout elapses first.
        """

        def _send():
            return self._http.get(
                f"{self.base_url}/v1/topup/status/{payment_hash}",
                headers={"Authorization": f"L402 {macaroon}"},
            )

        return self._poll(_send, interval_seconds=interval_seconds, timeout_seconds=timeout_seconds)

    def poll_paywall(
        self,
        *,
        macaroon: str,
        payment_hash: str,
        expected_resource: str,
        cost_credits: int = 1,
        consume: bool = False,
        interval_seconds: float = 2.0,
        timeout_seconds: float = 180.0,
        buyer_ip: str | None = None,
    ) -> VerifyResult:
        """Poll a paywall challenge until the stored LUD-21 URL reports it settled.

        Uses the merchant API key plus `Authorization: L402 <macaroon>`.
        This is an alternative to `paywall_verify`. The first settled response
        spends credits once for the payment hash; a repeat spends 0.
        """

        if not expected_resource or not str(expected_resource).strip():
            raise SatsgateError("expected_resource is required")

        def _send():
            return self._http.get(
                f"{self.base_url}/v1/paywall/status/{payment_hash}",
                headers={
                    **self._headers(),
                    "Authorization": f"L402 {macaroon}",
                    **({"X-Satsgate-Buyer-Ip": str(buyer_ip)} if buyer_ip is not None else {}),
                },
                params={
                    "expected_resource": expected_resource,
                    "cost_credits": int(cost_credits),
                    "consume": bool(consume),
                },
            )

        data = self._poll(_send, interval_seconds=interval_seconds, timeout_seconds=timeout_seconds)
        vu = int(data.get("valid_until") or 0)
        cache_until = _cache_deadline(data)
        if cache_until and not consume and not _policy_limited(data):
            self._verified[str(data["payment_hash"])] = cache_until
        return VerifyResult(
            ok=True,
            client_id=int(data["client_id"]),
            resource=data.get("resource"),
            payment_hash=str(data["payment_hash"]),
            charged_credits=int(data["charged_credits"]),
            new_balance=int(data["new_balance"]),
            valid_until=vu,
            amount_sats=int(data["amount_sats"]) if data.get("amount_sats") is not None else None,
            payee_lightning_address=data.get("payee_lightning_address"),
            claim_until=_optional_int(data, "claim_until"),
            invoice_expires_at=_optional_int(data, "invoice_expires_at"),
            cache_until=cache_until or None,
            max_uses=_optional_int(data, "max_uses"),
            access_seconds=_optional_int(data, "access_seconds"),
            uses_consumed=_optional_int(data, "uses_consumed"),
            uses_remaining=_optional_int(data, "uses_remaining"),
            access_until=_optional_int(data, "access_until"),
            settled_at=_optional_int(data, "settled_at"),
            consumed=bool(data.get("consumed")),
        )
