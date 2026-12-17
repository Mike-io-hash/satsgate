"""Verify, then the caller serves, then settle.

A self-hosted proxy settles only after the origin returned 2xx. The hosted
gate settles when it issues the receipt. An x402 test-mode gate receipt
records the settlement and does not debit a credit.
"""

from __future__ import annotations

import logging
import time

from . import config, db, db_receipts, db_x402, rates, x402, x402_facilitator

log = logging.getLogger("satsgate.x402")
_COST = 1
_LOCK_SECONDS = 15
_SERVE_LEASE_SECONDS = 30


def quote_plan(site: dict, route: dict) -> dict:
    """Which rails to offer, and the derived amount when the effective rate is fresh.

    A missing rate drops the derived rail. The main currency stays.
    """
    lightning_on = bool(int(site.get("rail_lightning", 1)))
    requested = bool(int(site.get("rail_x402", 0)))
    raw_mode = str(site.get("x402_mode") or "").strip()
    if raw_mode not in {"test", "live"}:
        raw_mode = "test" if requested else ""
    blocked = bool(requested and raw_mode == "live" and not x402.mainnet_enabled())
    x402_on = requested and not blocked
    currency = route.get("price_currency") or "sats"
    main_sats = int(route["price_sats"]) if currency == "sats" and route.get("price_sats") else None
    main_usd = int(route["price_usd_atomic"]) if currency == "usd" and route.get("price_usd_atomic") else None
    from .accounting_rate import effective_rate

    rate = effective_rate()
    derived_usd = rates.usd_atomic_from_sats(main_sats, rate) if rate is not None and main_sats and x402_on else None
    derived_sats = rates.sats_from_usd_atomic(main_usd, rate) if rate is not None and main_usd and lightning_on else None
    lightning_sats = main_sats if lightning_on and main_sats else derived_sats if lightning_on else None
    x402_atomic = main_usd if x402_on and main_usd else derived_usd if x402_on else None
    used = rate if derived_usd is not None or derived_sats is not None else None
    network = x402.network_for_mode(raw_mode) if x402_on and raw_mode in {"test", "live"} else None
    return {
        "price_currency": currency,
        "main_sats": main_sats,
        "main_usd": main_usd,
        "lightning_sats": lightning_sats,
        "x402_atomic": x402_atomic,
        "rate": used,
        "x402_on": x402_on,
        "x402_mode": raw_mode or None,
        "x402_network": network,
        "x402_blocked": blocked,
    }


def _rate_view(offer: dict) -> dict | None:
    if offer.get("rate_num") is None or offer.get("rate_den") is None:
        return None
    return {
        "rate_num": int(offer["rate_num"]),
        "rate_den": int(offer["rate_den"]),
        "fetched_at": offer.get("rate_fetched_at"),
    }


def x402_view(
    offer: dict,
    *,
    resource_url: str,
    reused: bool,
    resource: str,
    description: str | None = None,
) -> dict:
    offer["resource_url"] = resource_url
    amount = str(int(offer["amount_usd_atomic"]))
    network = offer.get("network") or config.X402_NETWORK
    labels = x402.mode_labels(network)
    document = x402.payment_required_document(
        resource_url=resource_url,
        accept=x402.served_accept(offer["requirements"], expires_at=int(offer["expires_at"])),
        description=description,
    )
    body = {
        "ok": True,
        "rail": "x402",
        "resource": resource,
        "offer_id": offer["id"],
        "expires_at": offer["expires_at"],
        "reused": reused,
        "payment_required": x402.b64_json(document),
        "price_currency": offer.get("price_currency"),
        "testing": labels["testing"],
        "x402_mode": labels["x402_mode"],
        "x402": {
            "scheme": "exact",
            "network": network,
            "asset": offer.get("asset") or x402.usdc_for_network(network),
            "amount": amount,
            "payTo": offer["pay_to"],
            "expires_at": offer["expires_at"],
            "testing": labels["testing"],
            "x402_mode": labels["x402_mode"],
        },
    }
    rate = _rate_view(offer)
    if rate is not None:
        body["rate"] = rate
    if offer.get("amount_sats") is not None:
        body["amount_sats"] = int(offer["amount_sats"])
    return body


def _store_kwargs(plan: dict, *, pay_to: str | None, requirements: dict | None) -> dict:
    currency = plan["price_currency"]
    if currency == "sats":
        amount_sats = plan["main_sats"]
        amount_usd = plan["x402_atomic"]
    else:
        amount_usd = plan["main_usd"]
        amount_sats = plan["lightning_sats"]
    rate = plan.get("rate")
    return {
        "price_currency": currency,
        "amount_sats": amount_sats,
        "amount_usd_atomic": amount_usd,
        "pay_to": pay_to,
        "requirements": requirements,
        "rate_num": None if rate is None else int(rate.rate_num),
        "rate_den": None if rate is None else int(rate.rate_den),
        "rate_fetched_at": None if rate is None else int(rate.fetched_at),
    }


def _bound_url(slug: str, path: str, resource_url: str | None) -> str:
    if resource_url:
        return resource_url
    return x402.resource_url(slug, path)


def issue_offer(
    *,
    client_id: int,
    slug: str,
    path: str,
    resource: str,
    pay_to: str,
    plan: dict,
    max_uses: int | None,
    access_seconds: int | None,
    buyer_ip_hash: str | None,
    resource_url: str | None = None,
    description: str | None = None,
) -> dict:
    now = int(time.time())
    url = _bound_url(slug, path, resource_url)
    amount = int(plan["x402_atomic"])
    network = plan.get("x402_network") or x402.NETWORK_SEPOLIA
    existing = db_x402.find_reusable_offer(
        config.DB_PATH,
        client_id=client_id,
        resource=resource,
        price_currency=plan["price_currency"],
        main_sats=plan["main_sats"],
        main_usd=plan["main_usd"],
        pay_to=pay_to,
        buyer_ip_hash=buyer_ip_hash,
        max_uses=max_uses,
        access_seconds=access_seconds,
        now=now,
        network=network,
    )
    if existing is None or not existing.get("requirements"):
        window = x402.offer_timeout_seconds()
        requirements = x402.accept_for(
            resource_url=url,
            amount=amount,
            pay_to=pay_to,
            timeout_seconds=window,
            network=network,
        )
        try:
            db.preview_challenge_capacity(
                config.DB_PATH,
                **db_x402._limits(client_id=client_id, api_key_id=None, buyer_ip_hash=buyer_ip_hash, now=now),
            )
        except db.ChallengeLimit:
            raise
        existing = db_x402.create_offer(
            config.DB_PATH,
            client_id=client_id,
            resource=resource,
            resource_url=url,
            buyer_ip_hash=buyer_ip_hash,
            max_uses=max_uses,
            access_seconds=access_seconds,
            expires_at=now + window,
            now=now,
            **_store_kwargs(plan, pay_to=pay_to, requirements=requirements),
        )
        reused = False
        _lock_usdc_fee(existing, now=now)
    else:
        reused = True
    return x402_view(existing, resource_url=url, reused=reused, resource=resource, description=description)


def _lock_usdc_fee(offer: dict, *, now: int) -> None:
    """Store the USDC Satsgate fee from the accounting rate at issue. Settle debits this."""
    atomic = offer.get("amount_usd_atomic")
    if not atomic:
        return
    from .accounting_rate import accounting_rate
    from .charging import usdc_item_fee
    from .pricing import item_msat_from_usd

    snap = accounting_rate(now=now)
    if snap is None:
        return
    item = item_msat_from_usd(int(atomic), int(snap.rate_num), int(snap.rate_den))
    fee = usdc_item_fee(item, rate_num=int(snap.rate_num), rate_den=int(snap.rate_den))
    with db_x402._connect(config.DB_PATH) as conn:
        conn.execute(
            "UPDATE payment_offers SET satsgate_fee_msat = ? WHERE id = ?",
            (int(fee), offer["id"]),
        )
    offer["satsgate_fee_msat"] = int(fee)


def _bind(encoded: str, *, client_id: int, resource: str, resource_url: str) -> tuple[dict, dict, dict]:
    payload = x402.decode_payment_signature(encoded)
    offers = db_x402.recent_offers(config.DB_PATH, client_id=client_id, resource=resource)
    if not offers:
        raise x402.X402Error("not_found", status=404)
    first_error: x402.X402Error | None = None
    for offer in offers:
        if not offer.get("amount_usd_atomic") or not offer.get("pay_to") or not offer.get("requirements"):
            continue
        offer["resource_url"] = resource_url
        try:
            fields = x402.validate_payload(payload, offer=offer)
        except x402.X402Error as exc:
            if first_error is None:
                first_error = exc
            continue
        return payload, offer, fields
    if first_error is not None:
        raise first_error
    raise x402.X402Error("not_found", status=404)


def peek_authorization(
    *,
    client_id: int,
    slug: str,
    path: str,
    resource: str,
    encoded: str,
    resource_url: str | None = None,
) -> tuple[dict, dict, dict]:
    """Bind a signature to its offer. Does not call the facilitator or take a credit."""
    url = _bound_url(slug, path, resource_url)
    return _bind(encoded, client_id=client_id, resource=resource, resource_url=url)


def _refuse_flagged(client_id: int) -> None:
    from . import payee_flags

    if payee_flags.paid_service_paused(client_id):
        raise x402.X402Error(payee_flags.BUYER_PAUSED_ERROR, status=503)


def _require_model_b(client_id: int, offer: dict) -> None:
    """Funded when a free slot remains or the prepaid balance covers the locked fee.

    The legacy credits column is not an x402 decision.
    """
    from .charging import can_fund, fee_from_offer

    fee_msat, _test_mode = fee_from_offer(offer)
    now = int(time.time())
    with db_x402._connect(config.DB_PATH) as conn:
        funded = can_fund(conn, client_id=int(client_id), fee_msat=int(fee_msat), now=now, test_mode=False)
    if not funded:
        raise ValueError("insufficient balance")


def _lock_retry(now: int, updated_at: int) -> int:
    return max(1, _LOCK_SECONDS - (int(now) - int(updated_at)))


def _auth_row(fields: dict):
    return db_x402.authorization_row(
        config.DB_PATH,
        network=fields["network"],
        asset=fields["asset"],
        payer=fields["payer"],
        nonce=fields["nonce"],
    )


def _rules_before_lease(row, *, sig: str, now: int) -> None:
    """Rules 1–4. Return when the row can still be served or verified."""
    if row is None:
        return
    if int(row["credit_charged"] or 0) == 1 or row["state"] == "settled":
        raise x402.X402Error("x402_replay", status=409)
    if row["state"] == "rejected":
        raise x402.X402Error("x402_rejected")
    stored = row["signature_sha256"]
    if stored is None or stored != sig:
        raise x402.X402Error("x402_nonce_conflict", status=409)
    if row["state"] == "settling":
        raise x402.X402Error("x402_in_progress", status=409, retry_after=_lock_retry(now, row["updated_at"]))


def _claim_or_wait(fields: dict, offer: dict, *, sig: str, now: int) -> dict:
    """Rule 5. One verified payment serves one request until the lease ends."""
    until = int(now) + _SERVE_LEASE_SECONDS
    claimed = db_x402.claim_serve_lease(
        config.DB_PATH,
        network=fields["network"],
        asset=fields["asset"],
        payer=fields["payer"],
        nonce=fields["nonce"],
        now=now,
        until=until,
    )
    if claimed:
        return _serve(offer, fields["payer"], nonce=fields["nonce"])
    again = _auth_row(fields)
    _rules_before_lease(again, sig=sig, now=now)
    wait = 1
    if again is not None and again["serve_lease_until"] is not None:
        wait = max(1, int(again["serve_lease_until"]) - int(now))
    raise x402.X402Error("x402_in_progress", status=409, retry_after=wait)


def _apply_existing(row, offer: dict, fields: dict, *, sig: str, now: int) -> dict | None:
    """Decide an existing authorization. None means a pending row may be verified."""
    if row is None:
        raise x402.X402Error("x402_in_progress", status=409, retry_after=1)
    _rules_before_lease(row, sig=sig, now=now)
    if row["state"] == "verified":
        return _claim_or_wait(fields, offer, sig=sig, now=now)
    if row["state"] == "pending" and int(now) - int(row["updated_at"]) < _LOCK_SECONDS:
        raise x402.X402Error("x402_in_progress", status=409, retry_after=_lock_retry(now, row["updated_at"]))
    if row["state"] == "pending":
        return None
    raise x402.X402Error("x402_in_progress", status=409, retry_after=1)


def verify_payment(
    *,
    client_id: int,
    slug: str,
    path: str,
    resource: str,
    encoded: str,
    resource_url: str | None = None,
    require_credit: bool = True,
) -> dict:
    now = int(time.time())
    url = _bound_url(slug, path, resource_url)
    _refuse_flagged(client_id)
    payload, offer, fields = _bind(encoded, client_id=client_id, resource=resource, resource_url=url)
    if require_credit:
        _require_model_b(client_id, offer)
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
    if state != "inserted":
        decided = _apply_existing(_auth_row(fields), offer, fields, sig=sig, now=now)
        if decided is not None:
            return decided

    try:
        result = x402_facilitator.verify(payload, x402.facilitator_requirements(offer["requirements"], payload))
    except x402_facilitator.FacilitatorError as exc:
        raise x402.X402Error(exc.code, status=502) from exc
    if not result.get("isValid"):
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
        reason = x402.public_reason(result.get("invalidReason"))
        log.warning("x402 verify rejected offer=%s reason=%s", offer["id"], reason or "")
        raise x402.X402Error("x402_rejected", reason=reason)
    try:
        payer = x402.checksum_address(result.get("payer"))
    except x402.X402Error:
        payer = ""
    if payer != fields["payer"]:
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
        raise x402.X402Error("x402_rejected", reason="payer_mismatch")
    changed = db_x402.set_authorization_state(
        config.DB_PATH,
        network=fields["network"],
        asset=fields["asset"],
        payer=fields["payer"],
        nonce=fields["nonce"],
        state="verified",
        now=now,
        expect=("pending",),
        lease_until=now + _SERVE_LEASE_SECONDS,
    )
    if not changed:
        again = _auth_row(fields)
        _rules_before_lease(again, sig=sig, now=now)
        if again is not None and again["state"] == "verified":
            return _claim_or_wait(fields, offer, sig=sig, now=now)
        raise x402.X402Error("x402_in_progress", status=409, retry_after=1)
    return _serve(offer, payer, nonce=fields["nonce"])


def _serve(offer: dict, payer: str, *, nonce: str) -> dict:
    """What the gate needs to call the origin. The quote was locked on the offer."""
    return {
        "ok": True,
        "serve": True,
        "offer_id": offer["id"],
        "payer": payer,
        "expires_at": offer["expires_at"],
        "amount_usd_atomic": int(offer["amount_usd_atomic"]),
        "nonce": nonce,
    }


def settle_payment(
    *,
    client_id: int,
    slug: str,
    path: str,
    resource: str,
    encoded: str,
    resource_url: str | None = None,
    api_key_id: int | None = None,
    require_credit: bool = True,
    cost: int | None = None,
    before_commit=None,
) -> dict:
    """Settle, then debit.

    A self-hosted proxy calls this only after the origin returned 2xx.
    The hosted gate calls it when the receipt is issued. A failed settle
    does not debit. ``cost`` 0 records the authorization and does not move
    a credit. That path is only for an x402 test-mode gate receipt.
    """
    now = int(time.time())
    url = _bound_url(slug, path, resource_url)
    _refuse_flagged(client_id)
    payload, offer, fields = _bind(encoded, client_id=client_id, resource=resource, resource_url=url)
    debit = _COST if cost is None else int(cost)
    row = db_x402.authorization_row(
        config.DB_PATH,
        network=fields["network"],
        asset=fields["asset"],
        payer=fields["payer"],
        nonce=fields["nonce"],
    )
    if row is None:
        raise x402.X402Error("bad_signature")
    presented = db_receipts.signature_sha256(encoded)
    stored_sig = row["signature_sha256"]
    if stored_sig is not None and stored_sig != presented:
        raise x402.X402Error("x402_nonce_conflict", status=409)
    if row["offer_id"] != offer["id"]:
        bound = db_x402.get_offer(config.DB_PATH, row["offer_id"])
        if bound is None:
            raise x402.X402Error("bad_signature")
        bound["resource_url"] = url
        fields = x402.validate_payload(payload, offer=bound)
        offer = bound
    if int(row["credit_charged"] or 0) == 1:
        return _replay(row, offer, fields["payer"], client_id)
    if row["state"] == "rejected":
        raise x402.X402Error("x402_rejected")
    if row["state"] not in {"verified", "settling", "settled"}:
        raise x402.X402Error("x402_in_progress", status=409)
    if require_credit:
        _require_model_b(client_id, offer)
    if row["state"] == "settled" and row["tx_hash"]:
        charged = db_x402.mark_settled_and_charge(
            config.DB_PATH,
            network=fields["network"],
            asset=fields["asset"],
            payer=fields["payer"],
            nonce=fields["nonce"],
            tx_hash=row["tx_hash"],
            client_id=client_id,
            resource=resource,
            access_seconds=offer["access_seconds"],
            max_uses=offer["max_uses"],
            cost=debit,
            before_commit=before_commit,
            now=now,
            amount_usd_atomic=int(offer["amount_usd_atomic"]),
            api_key_id=api_key_id,
        )
        return _settled_body(charged, fields["payer"], network=fields["network"])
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
        again = db_x402.authorization_row(
            config.DB_PATH,
            network=fields["network"],
            asset=fields["asset"],
            payer=fields["payer"],
            nonce=fields["nonce"],
        )
        if again is not None and int(again["credit_charged"] or 0) == 1:
            return _replay(again, offer, fields["payer"], client_id)
        if again is not None and again["state"] == "settling" and now - int(again["updated_at"]) < _LOCK_SECONDS:
            raise x402.X402Error(
                "x402_in_progress",
                status=409,
                retry_after=_lock_retry(now, again["updated_at"]),
            )
    try:
        result = x402_facilitator.settle(payload, x402.facilitator_requirements(offer["requirements"], payload))
    except x402_facilitator.FacilitatorError as exc:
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
        raise x402.X402Error(exc.code, status=502) from exc
    if not result.get("success"):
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
        reason = x402.public_reason(result.get("errorReason") or result.get("invalidReason"))
        log.warning("x402 settle failed offer=%s status=200 reason=%s", offer["id"], reason or "")
        raise x402.X402Error("x402_rejected", reason=reason)
    tx = result.get("transaction") or result.get("tx")
    if not isinstance(tx, str) or not tx.startswith("0x") or len(tx) < 10:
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
        log.warning("x402 settle failed offer=%s status=200 reason=bad_tx", offer["id"])
        raise x402.X402Error("x402_rejected")
    try:
        paid_by = x402.checksum_address(result.get("payer") or fields["payer"])
    except x402.X402Error:
        paid_by = ""
    if paid_by != fields["payer"]:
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
        log.warning("x402 settle failed offer=%s status=200 reason=payer_mismatch", offer["id"])
        raise x402.X402Error("x402_rejected", reason="payer_mismatch")
    charged = db_x402.mark_settled_and_charge(
        config.DB_PATH,
        network=fields["network"],
        asset=fields["asset"],
        payer=fields["payer"],
        nonce=fields["nonce"],
        tx_hash=tx,
        client_id=client_id,
        resource=resource,
        access_seconds=offer["access_seconds"],
        max_uses=offer["max_uses"],
        cost=debit,
        now=now,
        amount_usd_atomic=int(offer["amount_usd_atomic"]),
        api_key_id=api_key_id,
        before_commit=before_commit,
    )
    return _settled_body(charged, fields["payer"], network=fields["network"])


def _replay(row, offer: dict, payer: str, client_id: int) -> dict:
    tx = row["tx_hash"] or ""
    credits = db_x402.client_credits(config.DB_PATH, client_id)
    body = {
        "ok": True,
        "serve": False,
        "charged": 0,
        "credits": credits,
        "replay": True,
        "tx": tx,
        "payment_response": x402.payment_response_b64(
            tx=tx,
            payer=payer,
            network=offer.get("network") or row["network"],
        ),
        "offer_id": offer["id"],
    }
    stored = db_receipts.get_receipt(
        config.DB_PATH,
        db_receipts.x402_key(network=str(row["network"]), payer=str(row["payer"]), nonce=str(row["nonce"])),
    )
    if stored is not None and int(stored["client_id"]) == int(client_id):
        body["receipt_stored"] = True
        body["expires_at"] = int(stored["exp"])
        body["uses"] = int(stored["uses"])
    return body


def _settled_body(charged: dict, payer: str, *, network: str) -> dict:
    return {
        "ok": True,
        "serve": False,
        "charged": charged["charged"],
        "credits": charged["credits"],
        "replay": False,
        "tx": charged["tx_hash"],
        "payment_response": x402.payment_response_b64(tx=charged["tx_hash"], payer=payer, network=network),
    }
