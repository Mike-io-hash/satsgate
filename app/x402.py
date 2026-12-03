"""x402 v2 payment requirements for USDC on Base.

Core builds the requirements and checks the buyer's payload against the offer
it stored. The facilitator checks the EIP-3009 signature. This module does
not sign, broadcast, or hold a key.

A site is in one mode. Test offers only Base Sepolia. Live offers only Base.
One 402 never lists both networks.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import time

from eth_account import Account
from eth_account.messages import encode_defunct
from eth_utils import is_checksum_address, to_checksum_address

from . import config

_REASON = re.compile(r"^[a-z0-9_]{1,64}$")
_HEX_ADDR = re.compile(r"^0x[0-9a-fA-F]{40}$")
_BYTES32 = re.compile(r"^0x[0-9a-fA-F]{64}$")
_SIG = re.compile(r"^0x[0-9a-fA-F]{130}$")
_ATOMIC = re.compile(r"^[1-9][0-9]{0,17}$")

NETWORK_SEPOLIA = "eip155:84532"
NETWORK_BASE = "eip155:8453"
_USDC_BY_NETWORK = {
    NETWORK_SEPOLIA: "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
    NETWORK_BASE: "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
}
# EIP-712 domain name() on each USDC contract. Sepolia is "USDC".
# Base mainnet is "USD Coin". version() is "2" on both. assetTransferMethod
# stays eip3009. A buyer signs this exact object. One dict for both networks
# makes CDP reject a valid mainnet signature.
_EXTRA_BY_NETWORK = {
    NETWORK_SEPOLIA: {"name": "USDC", "version": "2", "assetTransferMethod": "eip3009"},
    NETWORK_BASE: {"name": "USD Coin", "version": "2", "assetTransferMethod": "eip3009"},
}
MODES = frozenset({"test", "live"})
TEST_DESCRIPTION = "Test payment on Base Sepolia. Not Base mainnet."
# One extra line on the payee challenge, only when the merchant asks to turn USDC back on.
RESUME_ACTION_LINE = "Action: turn USDC back on for the sites that had it on"


class X402Error(Exception):
    def __init__(
        self,
        code: str,
        *,
        reason: str | None = None,
        status: int = 402,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.reason = reason if reason and _REASON.fullmatch(reason) else None
        self.status = status
        self.retry_after = None if retry_after is None else max(1, int(retry_after))


def public_reason(value: object) -> str | None:
    if isinstance(value, str) and _REASON.fullmatch(value):
        return value
    return None


def checksum_address(value: object) -> str:
    if not isinstance(value, str) or not _HEX_ADDR.fullmatch(value):
        raise X402Error("invalid_address", status=400)
    try:
        return to_checksum_address(value)
    except Exception as exc:  # noqa: BLE001
        raise X402Error("invalid_address", status=400) from exc


def payee_message(*, client_id: int, address: str, nonce: str, expires: int, resume: bool = False) -> str:
    message = (
        "Satsgate x402 payee\n"
        "Domain: satsgate\n"
        f"Client: {int(client_id)}\n"
        f"Address: {address}\n"
        f"Nonce: {nonce}\n"
        f"Expires: {int(expires)}\n"
    )
    if resume:
        message += RESUME_ACTION_LINE + "\n"
    return message


def message_has_resume_action(message: str) -> bool:
    """True when the action line is its own line of the stored challenge text."""
    if not isinstance(message, str) or not message:
        return False
    return RESUME_ACTION_LINE in message.splitlines()


def payee_message_candidates(message: str) -> tuple[str, ...]:
    """Exact challenge text, plus the same text a wallet UI may actually sign.

    Etherscan and BaseScan trim the trailing newline before MetaMask signs.
    Only trailing whitespace is removed. CRLF is the same line break as LF.
    Nonce, expiry, address, client, and domain bytes are not rewritten.
    """
    if not isinstance(message, str) or not message:
        return ()
    crlf = message.replace("\n", "\r\n")
    ordered = (message, message.rstrip(), crlf, crlf.rstrip())
    unique: list[str] = []
    for item in ordered:
        if item and item not in unique:
            unique.append(item)
    return tuple(unique)


def personal_signature_kind(signature: object) -> str:
    """Classify a connect-page signature without echoing it.

    ``eoa`` is exactly 65 bytes. Any other decoded length from 1 byte through
    ``X402_SIGNATURE_MAX_BYTES`` is ``smart_wallet``. Invalid hex, an empty
    value (including ``0x``), and anything longer are ``bad``. ``0x`` is still
    accepted later, and only on the contract path.
    """
    if not isinstance(signature, str) or not signature.startswith("0x"):
        return "bad"
    hexpart = signature[2:]
    if not hexpart or len(hexpart) % 2 or any(ch not in "0123456789abcdefABCDEF" for ch in hexpart):
        return "bad"
    nbytes = len(hexpart) // 2
    if nbytes > int(config.X402_SIGNATURE_MAX_BYTES):
        return "bad"
    if nbytes == 65:
        return "eoa"
    return "smart_wallet"


def _normalized_personal_signature(signature: str) -> str:
    """Map a trailing ``v`` of 0/1 onto 27/28. The message is not touched."""
    raw = bytes.fromhex(signature[2:])
    if len(raw) != 65:
        raise X402Error("bad_signature", status=400)
    v = raw[-1]
    if v in (0, 1):
        raw = raw[:-1] + bytes((v + 27,))
    elif v not in (27, 28):
        raise X402Error("bad_signature", status=400)
    return "0x" + raw.hex()


def recover_payee_signer(message: str, signature: str, *, address: str) -> str:
    """Recover the signer of the stored challenge or its trimmed form.

    The recovered address must be the claimed address, ignoring checksum case.
    """
    expected = checksum_address(address)
    for candidate in payee_message_candidates(message):
        try:
            recovered = recover_personal_signer(candidate, signature)
        except X402Error:
            continue
        if recovered.lower() == expected.lower():
            return recovered
    raise X402Error("bad_signature", status=400)


def recover_personal_signer(message: str, signature: str) -> str:
    if personal_signature_kind(signature) != "eoa":
        raise X402Error("bad_signature", status=400)
    try:
        normalized = _normalized_personal_signature(signature)
        recovered = Account.recover_message(encode_defunct(text=message), signature=normalized)
    except X402Error:
        raise
    except Exception as exc:  # noqa: BLE001
        raise X402Error("bad_signature", status=400) from exc
    return to_checksum_address(recovered)


def eip191_digest(message: str) -> bytes:
    """The digest Safe and Coinbase Smart Wallet check after ``personal_sign``.

    This is ``keccak256("\\x19Ethereum Signed Message:\\n" + len + bytes)``,
    the same bytes ``_hash_eip191_message(encode_defunct(text=message))`` returns.
    The wallet's own SafeMessage or replaySafeHash wrapping stays inside the wallet.
    """
    from eth_account.messages import _hash_eip191_message

    return _hash_eip191_message(encode_defunct(text=message))


def eoa_controls(message: str, signature: str, address: str) -> bool:
    """True when a 65-byte signature recovers to the claimed address. No RPC."""
    if personal_signature_kind(signature) != "eoa":
        return False
    expected = checksum_address(address).lower()
    for candidate in payee_message_candidates(message):
        try:
            recovered = recover_personal_signer(candidate, signature)
        except X402Error:
            continue
        if recovered.lower() == expected:
            return True
    return False


def _signature_bytes(signature: object) -> bytes | None:
    if not isinstance(signature, str) or not signature.startswith("0x"):
        return None
    hexpart = signature[2:]
    if len(hexpart) % 2 or any(ch not in "0123456789abcdefABCDEF" for ch in hexpart):
        return None
    if len(hexpart) // 2 > int(config.X402_SIGNATURE_MAX_BYTES):
        return None
    try:
        return bytes.fromhex(hexpart) if hexpart else b""
    except ValueError:
        return None


def verify_payee_control(message: str, signature: str, *, address: str, client_id: int) -> str:
    """Return ``eoa`` or ``contract`` when this signature controls ``address``.

    A matching 65-byte recovery returns before any RPC. A mismatch is not final:
    a 1-of-1 Safe signature is 65 bytes and recovers to the owner. With
    ``SATSGATE_SMART_WALLETS=0`` the old answers are kept and Base is not called.
    """
    from . import evm_rpc

    if eoa_controls(message, signature, address):
        return "eoa"
    raw = _signature_bytes(signature)
    if raw is None:
        raise X402Error("bad_signature", status=400)
    if not config.SMART_WALLETS:
        if raw and len(raw) != 65:
            raise X402Error("smart_wallet_not_supported", status=400)
        raise X402Error("bad_signature", status=400)
    allowed, retry_after = evm_rpc.allow_smart_check(int(client_id))
    if not allowed:
        raise X402Error("rate_limited", status=429, retry_after=retry_after)
    digests: list[bytes] = []
    for candidate in payee_message_candidates(message):
        digest = eip191_digest(candidate)
        if digest not in digests:
            digests.append(digest)
    try:
        valid = evm_rpc.is_valid_contract_signature(checksum_address(address), tuple(digests), raw)
    except evm_rpc.NotOnBase:
        if len(raw) in {0, 65}:
            raise X402Error("bad_signature", status=400) from None
        raise X402Error("smart_wallet_not_on_base", status=400) from None
    except evm_rpc.RpcUnavailable:
        raise X402Error("smart_wallet_check_unavailable", status=503) from None
    if not valid:
        raise X402Error("bad_signature", status=400)
    return "contract"


def mainnet_enabled() -> bool:
    return bool(config.X402_MAINNET_ENABLED)


def topup_network() -> str:
    """Credit packs use mainnet USDC only while the operator switch is on.

    Selling credits for faucet USDC is not allowed once real money is on.
    Merchant routes can still be in test mode. That choice is the merchant's.
    """
    return NETWORK_BASE if mainnet_enabled() else NETWORK_SEPOLIA


def network_for_mode(mode: str) -> str:
    if mode == "live":
        return NETWORK_BASE
    if mode == "test":
        return NETWORK_SEPOLIA
    raise X402Error("x402_mode_invalid", status=400)


def mode_labels(network: str) -> dict:
    """Labels for the JSON body. They are not part of the EIP-3009 ``extra``."""
    if network == NETWORK_BASE:
        return {"testing": False, "x402_mode": "live"}
    if network == NETWORK_SEPOLIA:
        return {"testing": True, "x402_mode": "test"}
    raise X402Error("network_mismatch")


def usdc_for_network(network: str) -> str:
    asset = _USDC_BY_NETWORK.get(network)
    if asset is None:
        raise X402Error("network_mismatch")
    return to_checksum_address(asset)


def extra_for_network(network: str) -> dict:
    """EIP-712 extra for that network. Callers must not share the stored dict."""
    extra = _EXTRA_BY_NETWORK.get(network)
    if extra is None:
        raise X402Error("network_mismatch")
    return dict(extra)


def resource_url(slug: str, path: str) -> str:
    return f"{config.GATE_PUBLIC_BASE}/{slug}{path}"


def offer_timeout_seconds() -> int:
    """How long a gate-route or credit-pack offer stays valid.

    ``SATSGATE_X402_OFFER_SECONDS`` is clamped into 60..300 here. A Lightning
    invoice and its macaroon keep their own lifetime. This window does not
    shorten that invoice, and the invoice expiry does not stretch this offer.
    An unpaid Lightning quote occupies the buyer cap only for this same window.
    """
    return min(300, max(60, int(config.X402_OFFER_SECONDS)))


SIGNING_MARGIN_SECONDS = 10
"""Seconds kept between the advertised ``maxTimeoutSeconds`` and the offer end.

A standard client signs ``validBefore = its own now + maxTimeoutSeconds``. That
lands after the offer end when it signs a second later than the offer was
served, or when its clock is a little ahead. The margin absorbs both, so the
rule "validBefore is never after the offer end" stays strict.
"""
MIN_SERVED_SECONDS = 20
"""An offer is served again only while at least this many seconds remain to sign."""


def reuse_floor(now: int) -> int:
    """An offer whose ``expires_at`` is not above this value is not reused."""
    return int(now) + SIGNING_MARGIN_SECONDS + MIN_SERVED_SECONDS


def served_accept(requirements: dict, *, expires_at: int, now: int | None = None) -> dict:
    """The accept as shown to a buyer now: ``maxTimeoutSeconds`` is what is left, minus the margin."""
    now = int(time.time()) if now is None else int(now)
    served = dict(requirements)
    stored = int(requirements.get("maxTimeoutSeconds") or 0)
    left = int(expires_at) - now - SIGNING_MARGIN_SECONDS
    served["maxTimeoutSeconds"] = max(1, min(stored, left)) if stored else max(1, left)
    return served


def facilitator_requirements(requirements: dict, payload: dict) -> dict:
    """The stored accept with the ``maxTimeoutSeconds`` the buyer accepted.

    ``validate_payload`` already requires that value to be an int from 1 through
    the stored window. A value outside that range is left as stored.
    """
    sent = dict(requirements)
    accepted = payload.get("accepted") if isinstance(payload.get("accepted"), dict) else {}
    value = accepted.get("maxTimeoutSeconds")
    stored = requirements.get("maxTimeoutSeconds")
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and isinstance(stored, int)
        and not isinstance(stored, bool)
        and 1 <= value <= stored
    ):
        sent["maxTimeoutSeconds"] = value
    return sent


def accept_for(
    *,
    resource_url: str,
    amount: int,
    pay_to: str,
    timeout_seconds: int,
    network: str | None = None,
) -> dict:
    chosen = config.X402_NETWORK if network is None else network
    if chosen == NETWORK_BASE and not mainnet_enabled():
        raise X402Error("x402_mainnet_disabled", status=400)
    if chosen not in _USDC_BY_NETWORK:
        raise X402Error("network_mismatch")
    return {
        "scheme": "exact",
        "network": chosen,
        "amount": str(int(amount)),
        "asset": usdc_for_network(chosen),
        "payTo": pay_to,
        "maxTimeoutSeconds": int(timeout_seconds),
        "extra": extra_for_network(chosen),
    }


def payment_required_document(*, resource_url: str, accept: dict, description: str | None = None) -> dict:
    if description is None:
        description = TEST_DESCRIPTION if accept.get("network") == NETWORK_SEPOLIA else ""
    return {
        "x402Version": 2,
        "resource": {"url": resource_url, "description": description, "mimeType": "application/json"},
        "accepts": [accept],
    }


def b64_json(document: dict) -> str:
    raw = json.dumps(document, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.standard_b64encode(raw).decode("ascii")


def decode_payment_signature(encoded: str) -> dict:
    if not isinstance(encoded, str) or not encoded.strip():
        raise X402Error("bad_signature")
    try:
        raw = base64.b64decode(encoded.strip(), validate=True)
    except binascii.Error as exc:
        raise X402Error("bad_signature") from exc
    if len(raw) > config.X402_SIGNATURE_MAX_BYTES:
        raise X402Error("bad_signature")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise X402Error("bad_signature") from exc
    if not isinstance(payload, dict):
        raise X402Error("bad_signature")
    return payload


def _resource_url_of(payload: dict) -> str:
    resource = payload.get("resource")
    if isinstance(resource, str):
        return resource
    if isinstance(resource, dict) and isinstance(resource.get("url"), str):
        return resource["url"]
    raise X402Error("resource_mismatch")


def _atomic(value: object) -> str:
    if isinstance(value, bool) or value is None:
        raise X402Error("amount_mismatch")
    text = str(value).strip()
    if not _ATOMIC.fullmatch(text):
        raise X402Error("amount_mismatch")
    return text


def validate_payload(payload: dict, *, offer: dict, now: int | None = None) -> dict:
    """Check the buyer payload against the stored offer. Does not call the facilitator.

    Returns the authorization fields core will bind to the nonce row.
    """
    now = int(time.time()) if now is None else int(now)
    if int(offer["expires_at"]) <= now:
        raise X402Error("expired")
    if payload.get("x402Version") != 2:
        raise X402Error("bad_signature")
    if _resource_url_of(payload) != offer["resource_url"]:
        raise X402Error("resource_mismatch")
    accepted = payload.get("accepted")
    if not isinstance(accepted, dict):
        raise X402Error("bad_signature")
    if accepted.get("scheme") != "exact":
        raise X402Error("bad_signature")
    network = accepted.get("network")
    requirements = offer.get("requirements") if isinstance(offer.get("requirements"), dict) else {}
    offer_network = offer.get("network") or requirements.get("network")
    if not isinstance(network, str):
        raise X402Error("network_mismatch")
    if network == NETWORK_BASE and not mainnet_enabled():
        raise X402Error("network_mismatch")
    if network not in _USDC_BY_NETWORK:
        raise X402Error("network_mismatch")
    if network != offer_network or (requirements.get("network") and network != requirements.get("network")):
        raise X402Error("network_mismatch")
    expected_asset = usdc_for_network(network)
    try:
        asset = checksum_address(accepted.get("asset"))
    except X402Error:
        raise X402Error("asset_mismatch") from None
    if asset != expected_asset:
        raise X402Error("asset_mismatch")
    if requirements.get("asset"):
        try:
            stored_asset = checksum_address(requirements.get("asset"))
        except X402Error:
            raise X402Error("asset_mismatch") from None
        if stored_asset != expected_asset:
            raise X402Error("asset_mismatch")
    try:
        pay_to = checksum_address(accepted.get("payTo"))
    except X402Error:
        raise X402Error("payto_mismatch") from None
    if pay_to != offer["pay_to"]:
        raise X402Error("payto_mismatch")
    amount = _atomic(accepted.get("amount"))
    if amount != str(int(offer["amount_usd_atomic"])):
        raise X402Error("amount_mismatch")
    if accepted.get("extra") != extra_for_network(network):
        raise X402Error("bad_signature")
    timeout = accepted.get("maxTimeoutSeconds")
    stored_timeout = requirements.get("maxTimeoutSeconds")
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, int)
        or isinstance(stored_timeout, bool)
        or not isinstance(stored_timeout, int)
        or timeout < 1
        or timeout > stored_timeout
    ):
        raise X402Error("bad_signature")
    inner = payload.get("payload")
    if not isinstance(inner, dict):
        raise X402Error("bad_signature")
    signature = inner.get("signature")
    if not isinstance(signature, str) or not _SIG.fullmatch(signature):
        raise X402Error("bad_signature")
    authorization = inner.get("authorization")
    if not isinstance(authorization, dict):
        raise X402Error("bad_signature")
    try:
        payer = checksum_address(authorization.get("from"))
    except X402Error:
        raise X402Error("bad_signature") from None
    if not is_checksum_address(str(authorization.get("from"))):
        raise X402Error("bad_signature")
    try:
        destination = checksum_address(authorization.get("to"))
    except X402Error:
        raise X402Error("payto_mismatch") from None
    if destination != pay_to:
        raise X402Error("payto_mismatch")
    value = _atomic(authorization.get("value"))
    if value != amount:
        raise X402Error("amount_mismatch")
    nonce = authorization.get("nonce")
    if not isinstance(nonce, str) or not _BYTES32.fullmatch(nonce):
        raise X402Error("bad_signature")
    try:
        valid_before = int(str(authorization.get("validBefore")))
        valid_after = int(str(authorization.get("validAfter")))
    except (TypeError, ValueError) as exc:
        raise X402Error("expired") from exc
    if valid_after > now or valid_before > int(offer["expires_at"]) or valid_before <= now:
        raise X402Error("expired")
    return {
        "payer": payer,
        "nonce": nonce.lower(),
        "value": value,
        "pay_to": pay_to,
        "network": network,
        "asset": expected_asset,
    }


def payment_response_b64(*, tx: str, payer: str, network: str | None = None) -> str:
    """x402 v2 settlement response.

    Spec field is ``transaction`` (coinbase/x402 ``specs/x402-specification-v2.md``,
    section 5.3). ``tx`` repeats the same hash for one release.
    """
    return b64_json(
        {
            "success": True,
            "transaction": tx,
            "tx": tx,
            "network": network or config.X402_NETWORK,
            "payer": payer,
        }
    )
