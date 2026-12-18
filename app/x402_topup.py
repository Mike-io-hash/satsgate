"""Sell a credit pack for USDC paid to Satsgate's own treasury.

The buyer pays that address through the third-party facilitator. Core does
not sign, custody, or forward the USDC. Credits are closed-loop: the ledger
grows, and there is no USDC refund. One EIP-3009 nonce grants the pack once.
"""

from __future__ import annotations

import logging
import time

from . import config, db_x402, rates, x402, x402_facilitator
from .plans import Plan

log = logging.getLogger("satsgate.x402")
_LOCK_SECONDS = 15


def enabled() -> bool:
    return bool(config.TREASURY_EVM_ADDRESS)


def timeout_seconds() -> int:
    """Same short window the gate uses for a route offer."""
    return x402.offer_timeout_seconds()


def _treasury() -> str:
    treasury = config.TREASURY_EVM_ADDRESS
    if not treasury:
        raise x402.X402Error("x402_topup_disabled", status=400)
    return treasury


def _offer_still_ours(offer: dict, treasury: str) -> None:
    requirements = offer.get("requirements") or {}
    network = x402.topup_network()
    expected_asset = x402.usdc_for_network(network)
    if offer.get("pay_to") != treasury or requirements.get("payTo") != treasury:
        raise x402.X402Error("payto_mismatch")
    if requirements.get("network") != network or offer.get("network") != network:
        raise x402.X402Error("network_mismatch")
    asset = requirements.get("asset")
    try:
        asset = x402.checksum_address(asset)
    except x402.X402Error:
        raise x402.X402Error("asset_mismatch") from None
    if asset != expected_asset:
        raise x402.X402Error("asset_mismatch")
    if requirements.get("scheme") != "exact":
        raise x402.X402Error("bad_signature")
    amount = str(int(offer["amount_usd_atomic"]))
    if requirements.get("amount") != amount:
        raise x402.X402Error("amount_mismatch")
    if not offer.get("grant_credits") or int(offer["grant_credits"]) < 1:
        raise x402.X402Error("bad_signature")


def issue(*, client_id: int, plan: Plan, resource_url: str) -> dict:
    """402 body plus the PAYMENT-REQUIRED header value. The amount is locked."""
    treasury = _treasury()
    now = int(time.time())
    from .accounting_rate import effective_rate

    rate = effective_rate(now)
    if rate is None:
        raise x402.X402Error("rate_unavailable", status=503)
    atomic = rates.usd_atomic_for_pack(plan.price_sats, rate)
    if atomic is None:
        raise x402.X402Error("amount_unavailable", status=400)
    resource = f"v1/topup/{plan.id}"
    network = x402.topup_network()
    existing = db_x402.find_topup_offer(
        config.DB_PATH,
        client_id=client_id,
        resource=resource,
        pay_to=treasury,
        amount_usd_atomic=atomic,
        grant_credits=plan.credits,
        network=network,
        now=now,
    )
    window = timeout_seconds()
    if existing is None or not existing.get("requirements") or not existing.get("resource_url"):
        requirements = x402.accept_for(
            resource_url=resource_url,
            amount=atomic,
            pay_to=treasury,
            timeout_seconds=window,
            network=network,
        )
        existing = db_x402.create_offer(
            config.DB_PATH,
            client_id=client_id,
            resource=resource,
            resource_url=resource_url,
            price_currency="sats",
            amount_sats=plan.price_sats,
            amount_usd_atomic=atomic,
            pay_to=treasury,
            requirements=requirements,
            buyer_ip_hash=None,
            max_uses=None,
            access_seconds=None,
            rate_num=int(rate.rate_num),
            rate_den=int(rate.rate_den),
            rate_fetched_at=int(rate.fetched_at),
            grant_credits=plan.credits,
            enforce=False,
            now=now,
            expires_at=now + window,
        )
        reused = False
    else:
        reused = True
        resource_url = str(existing["resource_url"])
    _offer_still_ours(existing, treasury)
    view = {
        "ok": False,
        "error": "payment_required",
        "rail": "x402",
        "plan": plan.to_dict(),
        "offer_id": existing["id"],
        "expires_at": existing["expires_at"],
        "reused": reused,
        "credits": int(existing["grant_credits"]),
        "price_currency": "usd",
        "payment_required": x402.b64_json(
            x402.payment_required_document(
                resource_url=resource_url,
                accept=x402.served_accept(existing["requirements"], expires_at=int(existing["expires_at"])),
            )
        ),
        "testing": x402.mode_labels(network)["testing"],
        "x402_mode": x402.mode_labels(network)["x402_mode"],
        "x402": {
            "scheme": "exact",
            "network": network,
            "asset": x402.usdc_for_network(network),
            "amount": str(int(existing["amount_usd_atomic"])),
            "payTo": treasury,
            "expires_at": existing["expires_at"],
            "testing": x402.mode_labels(network)["testing"],
            "x402_mode": x402.mode_labels(network)["x402_mode"],
        },
        "rate": {
            "rate_num": int(existing["rate_num"]),
            "rate_den": int(existing["rate_den"]),
            "fetched_at": existing["rate_fetched_at"],
        },
    }
    return view


def _bind(encoded: str, *, client_id: int, plan_id: str) -> tuple[dict, dict, dict]:
    payload = x402.decode_payment_signature(encoded)
    resource = f"v1/topup/{plan_id}"
    offers = db_x402.recent_offers(config.DB_PATH, client_id=client_id, resource=resource)
    if not offers:
        raise x402.X402Error("not_found", status=404)
    treasury = _treasury()
    first_error: x402.X402Error | None = None
    for offer in offers:
        if not offer.get("resource_url") or not offer.get("amount_usd_atomic"):
            continue
        offer["resource_url"] = str(offer["resource_url"])
        try:
            _offer_still_ours(offer, treasury)
            fields = x402.validate_payload(payload, offer=offer)
        except x402.X402Error as exc:
            if first_error is None:
                first_error = exc
            continue
        return payload, offer, fields
    if first_error is not None:
        raise first_error
    raise x402.X402Error("not_found", status=404)


def _reject(fields: dict, *, now: int, reason: str | None = None) -> None:
    db_x402.set_authorization_state(
        config.DB_PATH,
        network=fields["network"],
        asset=fields["asset"],
        payer=fields["payer"],
        nonce=fields["nonce"],
        state="rejected",
        now=now,
        expect=("pending",),
    )
    raise x402.X402Error("x402_rejected", reason=reason)


def _back_to_verified(fields: dict) -> None:
    db_x402.set_authorization_state(
        config.DB_PATH,
        network=fields["network"],
        asset=fields["asset"],
        payer=fields["payer"],
        nonce=fields["nonce"],
        state="verified",
        now=int(time.time()),
        expect=("settling",),
    )


def _row(fields: dict):
    return db_x402.authorization_row(
        config.DB_PATH,
        network=fields["network"],
        asset=fields["asset"],
        payer=fields["payer"],
        nonce=fields["nonce"],
    )


def _replay_if_granted(row) -> None:
    if row is not None and int(row["credit_charged"] or 0) == 1:
        raise x402.X402Error("x402_replay", status=409)


def _same_topup(row, offer: dict, fields: dict, sig: str) -> bool:
    if row is None or row["state"] != "settled" or int(row["credit_charged"] or 0) != 0 or not row["tx_hash"]:
        return False
    if row["offer_id"] != offer["id"] or str(row["value_atomic"]) != fields["value"] or row["pay_to"] != fields["pay_to"]:
        return False
    stored = row["signature_sha256"]
    return stored is None or stored == sig


def _finish_grant(
    *,
    client_id: int,
    plan: Plan,
    offer: dict,
    fields: dict,
    tx: str,
    now: int,
    requested_by_project: bool = False,
) -> dict:
    try:
        granted = db_x402.grant_topup_credits(
            config.DB_PATH,
            network=fields["network"],
            asset=fields["asset"],
            payer=fields["payer"],
            nonce=fields["nonce"],
            tx_hash=tx,
            client_id=client_id,
            offer_id=offer["id"],
            plan_id=plan.id,
            credits=int(offer["grant_credits"]),
            sats=int(offer["amount_sats"] or plan.price_sats),
            amount_usd_atomic=int(offer["amount_usd_atomic"]),
            pay_to=fields["pay_to"],
            expires_at=int(offer["expires_at"]),
            now=now,
            requested_by_project=requested_by_project,
        )
    except x402.X402Error:
        raise
    except Exception:
        log.error(
            "x402 topup grant pending client_id=%s network=%s tx=%s",
            client_id,
            fields["network"],
            tx,
        )
        raise x402.X402Error("topup_grant_pending", status=502, retry_after=5) from None
    if str(fields["network"]) == "eip155:8453":
        from . import referrals

        referrals.on_paid_topup(int(client_id), str(tx), int(offer["amount_sats"] or plan.price_sats))
    body = {
        "ok": True,
        "rail": "x402",
        "plan": plan.to_dict(),
        "credits_added": granted["credits_added"],
        "tx": granted["tx_hash"],
        "transaction": granted["tx_hash"],
        "network": fields["network"],
        "testing": x402.mode_labels(fields["network"])["testing"],
        "x402_mode": x402.mode_labels(fields["network"])["x402_mode"],
        "amount_usd_atomic": int(offer["amount_usd_atomic"]),
        "msat_added": granted.get("msat_added"),
        "payment_response": x402.payment_response_b64(
            tx=granted["tx_hash"],
            payer=fields["payer"],
            network=fields["network"],
        ),
    }
    if not requested_by_project:
        body["credits"] = granted["credits"]
        body["balance_msat"] = granted.get("balance_msat")
    return body


def settle(*, client_id: int, plan: Plan, encoded: str, requested_by_project: bool = False) -> dict:
    """Verify, settle, then grant. A failed settle adds no credits."""
    from . import db_receipts

    now = int(time.time())
    payload, offer, fields = _bind(encoded, client_id=client_id, plan_id=plan.id)
    sig = db_receipts.signature_sha256(encoded)
    state = db_x402.insert_pending(
        config.DB_PATH,
        network=fields["network"],
        asset=fields["asset"],
        payer=fields["payer"],
        nonce=fields["nonce"],
        offer_id=offer["id"],
        value=fields["value"],
        pay_to=fields["pay_to"],
        now=now,
        signature_sha256=sig,
    )
    if state == "rejected":
        raise x402.X402Error("x402_rejected")
    row = _row(fields)
    if row is not None and state != "inserted":
        if row["offer_id"] != offer["id"] or str(row["value_atomic"]) != fields["value"] or row["pay_to"] != fields["pay_to"]:
            raise x402.X402Error("x402_replay", status=409)
    _replay_if_granted(row)
    if _same_topup(row, offer, fields, sig):
        return _finish_grant(
            client_id=client_id,
            plan=plan,
            offer=offer,
            fields=fields,
            tx=str(row["tx_hash"]),
            now=now,
            requested_by_project=requested_by_project,
        )
    if state == "settled":
        raise x402.X402Error("x402_replay", status=409)
    if state == "pending":
        if row is not None and now - int(row["updated_at"]) < _LOCK_SECONDS:
            raise x402.X402Error("x402_in_progress", status=409)
    elif state not in {"inserted", "verified", "settling"}:
        raise x402.X402Error("x402_in_progress", status=409)

    if state in {"inserted", "pending"}:
        try:
            result = x402_facilitator.verify(payload, x402.facilitator_requirements(offer["requirements"], payload))
        except x402_facilitator.FacilitatorError as exc:
            raise x402.X402Error(exc.code, status=502) from exc
        if not result.get("isValid"):
            reason = x402.public_reason(result.get("invalidReason"))
            log.warning("x402 topup verify rejected offer=%s reason=%s", offer["id"], reason or "")
            _reject(fields, now=now, reason=reason)
        try:
            payer = x402.checksum_address(result.get("payer"))
        except x402.X402Error:
            payer = ""
        if payer != fields["payer"]:
            log.warning("x402 topup verify rejected offer=%s reason=payer_mismatch", offer["id"])
            _reject(fields, now=now, reason="payer_mismatch")
        db_x402.set_authorization_state(
            config.DB_PATH,
            network=fields["network"],
            asset=fields["asset"],
            payer=fields["payer"],
            nonce=fields["nonce"],
            state="verified",
            now=now,
            expect=("pending",),
        )

    locked = db_x402.set_authorization_state(
        config.DB_PATH,
        network=fields["network"],
        asset=fields["asset"],
        payer=fields["payer"],
        nonce=fields["nonce"],
        state="settling",
        now=now,
        expect=("verified",),
    )
    if not locked:
        again = _row(fields)
        _replay_if_granted(again)
        if again is not None and again["state"] == "settling" and now - int(again["updated_at"]) < _LOCK_SECONDS:
            raise x402.X402Error("x402_in_progress", status=409)
        if again is None or again["state"] not in {"settling", "verified"}:
            raise x402.X402Error("x402_in_progress", status=409)
    try:
        settled = x402_facilitator.settle(payload, x402.facilitator_requirements(offer["requirements"], payload))
    except x402_facilitator.FacilitatorError as exc:
        _back_to_verified(fields)
        raise x402.X402Error(exc.code, status=502) from exc
    if not settled.get("success"):
        _back_to_verified(fields)
        reason = x402.public_reason(settled.get("errorReason") or settled.get("invalidReason"))
        log.warning("x402 topup settle failed offer=%s reason=%s", offer["id"], reason or "")
        raise x402.X402Error("x402_rejected", reason=reason)
    tx = settled.get("transaction") or settled.get("tx")
    if not isinstance(tx, str) or not tx.startswith("0x") or len(tx) < 10:
        _back_to_verified(fields)
        log.warning("x402 topup settle failed offer=%s reason=bad_tx", offer["id"])
        raise x402.X402Error("x402_rejected")
    try:
        paid_by = x402.checksum_address(settled.get("payer") or fields["payer"])
    except x402.X402Error:
        paid_by = ""
    if paid_by != fields["payer"]:
        _back_to_verified(fields)
        log.warning("x402 topup settle failed offer=%s reason=payer_mismatch", offer["id"])
        raise x402.X402Error("x402_rejected", reason="payer_mismatch")
    db_x402.record_settled_tx(
        config.DB_PATH,
        network=fields["network"],
        asset=fields["asset"],
        payer=fields["payer"],
        nonce=fields["nonce"],
        tx_hash=tx,
        now=now,
    )
    return _finish_grant(
        client_id=client_id,
        plan=plan,
        offer=offer,
        fields=fields,
        tx=tx,
        now=now,
        requested_by_project=requested_by_project,
    )


def issue_amount(*, client_id: int, usd_atomic: int, resource_url: str) -> dict:
    """402 for a free-amount USDC top-up priced at the accounting rate."""
    from .accounting_rate import accounting_rate
    from .pricing import bonus_bps, credit_msat_for_principal, sats_ceil_from_usd

    treasury = _treasury()
    now = int(time.time())
    if int(usd_atomic) < int(config.TOPUP_MIN_USD_ATOMIC):
        raise x402.X402Error("amount_too_small", status=400)
    snap = accounting_rate(now=now)
    if snap is None:
        raise x402.X402Error("rate_unavailable", status=503)
    principal = sats_ceil_from_usd(int(usd_atomic), int(snap.rate_num), int(snap.rate_den))
    msat_credit = credit_msat_for_principal(principal)
    resource = "v1/topup/usdc"
    network = x402.topup_network()
    window = timeout_seconds()
    requirements = x402.accept_for(
        resource_url=resource_url,
        amount=int(usd_atomic),
        pay_to=treasury,
        timeout_seconds=window,
        network=network,
    )
    offer = db_x402.create_offer(
        config.DB_PATH,
        client_id=client_id,
        resource=resource,
        resource_url=resource_url,
        price_currency="usd",
        amount_sats=principal,
        amount_usd_atomic=int(usd_atomic),
        pay_to=treasury,
        requirements=requirements,
        buyer_ip_hash=None,
        max_uses=None,
        access_seconds=None,
        rate_num=int(snap.rate_num),
        rate_den=int(snap.rate_den),
        rate_fetched_at=int(snap.fetched_at),
        grant_credits=max(1, msat_credit // 2000),
        enforce=False,
        now=now,
        expires_at=now + window,
    )
    with db_x402._connect(config.DB_PATH) as conn:
        conn.execute(
            "UPDATE payment_offers SET grant_msat = ?, accounting_source = ? WHERE id = ?",
            (msat_credit, snap.source, offer["id"]),
        )
    offer["grant_msat"] = msat_credit
    _offer_still_ours(offer, treasury)
    view = {
        "ok": False,
        "error": "payment_required",
        "rail": "x402",
        "offer_id": offer["id"],
        "expires_at": offer["expires_at"],
        "sats": principal,
        "msat_credit": msat_credit,
        "bonus_bps": bonus_bps(principal),
        "price_currency": "usd",
        "usd_atomic": int(usd_atomic),
        "payment_required": x402.b64_json(
            x402.payment_required_document(
                resource_url=resource_url,
                accept=x402.served_accept(requirements, expires_at=int(offer["expires_at"])),
            )
        ),
        "testing": x402.mode_labels(network)["testing"],
        "x402_mode": x402.mode_labels(network)["x402_mode"],
        "x402": {
            "scheme": "exact",
            "network": network,
            "asset": x402.usdc_for_network(network),
            "amount": str(int(usd_atomic)),
            "payTo": treasury,
            "expires_at": offer["expires_at"],
            "testing": x402.mode_labels(network)["testing"],
            "x402_mode": x402.mode_labels(network)["x402_mode"],
        },
        "rate": {
            "source": snap.source,
            "rate_num": int(snap.rate_num),
            "rate_den": int(snap.rate_den),
            "fetched_at": int(snap.fetched_at),
        },
    }
    return view


def settle_amount(*, client_id: int, encoded: str, requested_by_project: bool = False) -> dict:
    """Settle a free-amount USDC top-up. The credited millisatoshis were locked on the offer."""
    plan = Plan(id="usdc", title="USDC top-up", price_sats=0, credits=0)
    result = settle(
        client_id=client_id,
        plan=plan,
        encoded=encoded,
        requested_by_project=requested_by_project,
    )
    result.pop("plan", None)
    return result
