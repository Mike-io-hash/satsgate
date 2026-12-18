"""Stored x402 offers, nonce replay rows, and the merchant EVM payee."""

from __future__ import annotations

import json
import re
import secrets
import time

from . import config, db, db_alert_email, email_send, webhook_send, x402
from .db import ChallengeLimit, _connect, enforce_challenge_capacity


def get_evm_payee(db_path: str, *, client_id: int) -> dict | None:
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT payee_evm_address, payee_evm_verified_at, payee_evm_kind, payee_flagged_at
            FROM clients WHERE id = ?
            """,
            (int(client_id),),
        ).fetchone()
    if row is None:
        return None
    return {
        "address": row["payee_evm_address"],
        "verified_at": None if row["payee_evm_verified_at"] is None else int(row["payee_evm_verified_at"]),
        "kind": "contract" if row["payee_evm_kind"] == "contract" else "eoa",
        "flagged_at": None if row["payee_flagged_at"] is None else int(row["payee_flagged_at"]),
    }


_CONNECT_TOKEN = re.compile(r"^sgc_[A-Za-z0-9_-]{16,128}$")


def create_connect_link(db_path: str, *, client_id: int, now: int | None = None) -> dict:
    """Store a hashed one-time connect token. The raw token is only in the returned URL."""
    now = int(time.time()) if now is None else int(now)
    token = "sgc_" + secrets.token_urlsafe(32)
    expires = now + int(config.PAYEE_CONNECT_SECONDS)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """
            UPDATE clients
            SET payee_evm_connect_hash = ?, payee_evm_connect_expires = ?
            WHERE id = ?
            """,
            (db.hash_api_key(token), expires, int(client_id)),
        )
        if cur.rowcount == 0:
            conn.execute("ROLLBACK")
            raise ValueError("client does not exist")
        conn.execute("COMMIT")
    return {
        "connect_url": f"{config.CONNECT_PUBLIC_BASE}#t={token}",
        "expires_at": expires,
    }


def connect_session(db_path: str, token: str, *, now: int | None = None) -> dict:
    """Resolve a connect token. Missing, expired, and unknown tokens share one error."""
    now = int(time.time()) if now is None else int(now)
    if not isinstance(token, str) or not _CONNECT_TOKEN.fullmatch(token):
        raise x402.X402Error("connect_link_invalid", status=401)
    project_id = None
    project_name = None
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, payee_evm_address, payee_evm_verified_at, payee_evm_kind, payee_evm_connect_expires
            FROM clients
            WHERE payee_evm_connect_hash = ?
            """,
            (db.hash_api_key(token),),
        ).fetchone()
        if row is None:
            from .db_projects import project_for_connect_token

            project = project_for_connect_token(conn, db.hash_api_key(token))
            if project is not None:
                project_id = int(project["id"])
                project_name = str(project["name"])
                row = project
                row_client_id = int(project["client_id"])
            else:
                row_client_id = None
        else:
            row_client_id = int(row["id"])
    if row is None or row["payee_evm_connect_expires"] is None or int(row["payee_evm_connect_expires"]) < now:
        raise x402.X402Error("connect_link_invalid", status=401)
    address = row["payee_evm_address"]
    if not address:
        shown = None
        verified = False
    else:
        shown = x402.checksum_address(address)
        verified = row["payee_evm_verified_at"] is not None
    from .db_sites import usdc_site_counts

    counts = usdc_site_counts(conn, int(row_client_id))
    session = {
        "client_id": int(row_client_id),
        "address": shown,
        "verified": verified,
        "expires_at": int(row["payee_evm_connect_expires"]),
        "kind": "contract" if row["payee_evm_kind"] == "contract" else "eoa",
        "usdc_sites_on": counts["usdc_sites_on"],
        "usdc_sites_paused": counts["usdc_sites_paused"],
        "payee_flagged": payee_is_flagged(db_path, client_id=int(row_client_id)),
    }
    if project_id is not None:
        session["project_id"] = project_id
        session["project_name"] = project_name
    return session


def begin_payee_challenge(
    db_path: str,
    *,
    client_id: int,
    address: str,
    now: int | None = None,
    resume_usdc: bool = False,
) -> dict:
    now = int(time.time()) if now is None else int(now)
    checksum = x402.checksum_address(address)
    from . import ofac

    if ofac.listed(checksum):
        _refuse_listed_payee(db_path, client_id=int(client_id), address=checksum, now=now)
    from . import payee_flags

    if payee_flags.reconnect_blocked(db_path, client_id=int(client_id), address=checksum):
        raise x402.X402Error("payee_not_allowed", status=403)
    nonce = "0x" + secrets.token_hex(16)
    expires = now + int(config.X402_PAYEE_CHALLENGE_SECONDS)
    resume = bool(resume_usdc) and _resume_would_turn_on(db_path, client_id=int(client_id), address=checksum)
    message = x402.payee_message(
        client_id=client_id,
        address=checksum,
        nonce=nonce,
        expires=expires,
        resume=resume,
    )
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        from .db_projects import PayeeConflict, assert_payee_available

        try:
            assert_payee_available(conn, client_id=int(client_id), evm_address=checksum)
        except PayeeConflict:
            conn.execute("ROLLBACK")
            raise
        cur = conn.execute(
            """
            UPDATE clients
            SET payee_evm_pending_message = ?, payee_evm_pending_expires = ?
            WHERE id = ?
            """,
            (message, expires, int(client_id)),
        )
        if cur.rowcount == 0:
            conn.execute("ROLLBACK")
            raise ValueError("client does not exist")
        conn.execute("COMMIT")
    return {"address": checksum, "message": message, "expires_at": expires}


def verify_payee_signature(
    db_path: str,
    *,
    client_id: int,
    address: str,
    signature: str,
    now: int | None = None,
    consume_connect: bool = False,
    connect_token: str | None = None,
    via: str = "API",
) -> dict:
    """Prove control of the pending address, then write it.

    The signature check, including any Base ``eth_call``, runs outside the
    write transaction. The write re-reads the challenge and, for a connect
    link, the token. A bad signature changes nothing.
    """
    now = int(time.time()) if now is None else int(now)
    checksum = x402.checksum_address(address)
    from . import ofac

    if ofac.listed(checksum):
        _refuse_listed_payee(db_path, client_id=int(client_id), address=checksum, now=now)
    from . import payee_flags

    if payee_flags.reconnect_blocked(db_path, client_id=int(client_id), address=checksum):
        raise x402.X402Error("payee_not_allowed", status=403)
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM clients WHERE id = ?", (int(client_id),)).fetchone()
    if row is None:
        raise ValueError("client does not exist")
    message, expires = _pending_challenge(row, now)
    if checksum != x402.checksum_address(_address_in_message(message)):
        raise x402.X402Error("bad_signature", status=400)
    if consume_connect and not _connect_token_ok(row, connect_token, now):
        raise x402.X402Error("connect_link_invalid", status=401)
    kind = x402.verify_payee_control(message, signature, address=checksum, client_id=int(client_id))
    from .security_events import Fanout

    queued = Fanout()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM clients WHERE id = ?", (int(client_id),)).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            raise ValueError("client does not exist")
        if consume_connect and not _connect_token_ok(row, connect_token, now):
            conn.execute("ROLLBACK")
            raise x402.X402Error("connect_link_invalid", status=401)
        try:
            current_message, _current_expires = _pending_challenge(row, now)
        except x402.X402Error:
            conn.execute("ROLLBACK")
            raise
        if current_message != message:
            conn.execute("ROLLBACK")
            raise x402.X402Error("stale_challenge", status=400)
        if checksum != x402.checksum_address(_address_in_message(current_message)):
            conn.execute("ROLLBACK")
            raise x402.X402Error("bad_signature", status=400)
        from .db_projects import PayeeConflict, assert_payee_available

        try:
            assert_payee_available(conn, client_id=int(client_id), evm_address=checksum)
        except PayeeConflict:
            conn.execute("ROLLBACK")
            raise
        previous = row["payee_evm_address"]
        rails_cleared = previous is not None and x402.checksum_address(previous) != checksum
        address_changed = previous is None or x402.checksum_address(previous) != checksum
        if consume_connect:
            conn.execute(
                """
                UPDATE clients
                SET payee_evm_address = ?,
                    payee_evm_verified_at = ?,
                    payee_evm_kind = ?,
                    payee_evm_message = ?,
                    payee_evm_signature = ?,
                    payee_evm_pending_message = NULL,
                    payee_evm_pending_expires = NULL,
                    payee_evm_connect_hash = NULL,
                    payee_evm_connect_expires = NULL
                WHERE id = ?
                """,
                (checksum, now, kind, message, signature, int(client_id)),
            )
        else:
            conn.execute(
                """
                UPDATE clients
                SET payee_evm_address = ?,
                    payee_evm_verified_at = ?,
                    payee_evm_kind = ?,
                    payee_evm_message = ?,
                    payee_evm_signature = ?,
                    payee_evm_pending_message = NULL,
                    payee_evm_pending_expires = NULL
                WHERE id = ?
                """,
                (checksum, now, kind, message, signature, int(client_id)),
            )
        if rails_cleared:
            conn.execute(
                """
                UPDATE sites
                SET x402_paused_at = COALESCE(x402_paused_at, ?),
                    rail_x402 = 0,
                    updated_at = ?
                WHERE client_id = ? AND rail_x402 = 1
                """,
                (now, now, int(client_id)),
            )
        payee_flags.after_verify(
            conn,
            client_id=int(client_id),
            previous=previous,
            new_address=checksum,
            now=now,
        )
        resume_asked = bool(consume_connect) and x402.message_has_resume_action(current_message)
        resumed = {
            "usdc_resumed_live": 0,
            "usdc_resumed_test": 0,
            "usdc_not_resumed": 0,
            "usdc_blocked": None,
        }
        if resume_asked:
            from .db_sites import resume_paused_x402

            resumed = resume_paused_x402(conn, client_id=int(client_id), now=now)
        from .db_sites import usdc_site_counts

        counts = usdc_site_counts(conn, int(client_id))
        funded = None
        if int(resumed["usdc_resumed_live"]) > 0:
            from .charging import can_fund
            from .pricing import smallest_x402_offer_fee_msat
            from .rates import quote_rate

            rate = quote_rate(now)
            fee = smallest_x402_offer_fee_msat(
                None if rate is None else int(rate.rate_num),
                None if rate is None else int(rate.rate_den),
            )
            funded = can_fund(
                conn,
                client_id=int(client_id),
                fee_msat=fee,
                now=now,
                test_mode=False,
            )
        if address_changed:
            queued = db_alert_email.queue_payout(
                conn,
                client_id=int(client_id),
                to_email=row["alert_email"],
                kind="payee_evm_changed",
                new_address=checksum,
                previous=None if previous is None else x402.checksum_address(previous),
                via=via,
                rails_cleared=rails_cleared,
                rails_resumed_live=int(resumed["usdc_resumed_live"]),
                rails_resumed_test=int(resumed["usdc_resumed_test"]),
                rails_paused=int(counts["usdc_sites_paused"]),
                rails_dead=int(counts["usdc_dead_sites"]),
                funded=funded,
                now=now,
            )
            if queued:
                db_alert_email.raise_if_guarded()
        conn.execute("COMMIT")
    if queued.email:
        email_send.notify()
    if queued.webhook:
        webhook_send.notify()
    return {
        "address": checksum,
        "verified_at": now,
        "rails_cleared": rails_cleared,
        "kind": kind,
        "usdc_resumed_live": int(resumed["usdc_resumed_live"]),
        "usdc_resumed_test": int(resumed["usdc_resumed_test"]),
        "usdc_not_resumed": int(resumed["usdc_not_resumed"]),
        "usdc_paused": int(counts["usdc_sites_paused"]),
        "usdc_dead_sites": int(counts["usdc_dead_sites"]),
        "usdc_funded": funded,
        "usdc_blocked": resumed["usdc_blocked"],
        "payee_flagged": payee_is_flagged(db_path, client_id=int(client_id)),
    }


def _resume_would_turn_on(db_path: str, *, client_id: int, address: str) -> bool:
    """True when a ticked box would turn USDC on for this address.

    Paused sites qualify. Sites that are on qualify only when the address
    is not the current one. The same address with every site on does not.
    """
    from .db_sites import usdc_site_counts

    with _connect(db_path) as conn:
        counts = usdc_site_counts(conn, int(client_id))
        if counts["usdc_sites_paused"] > 0:
            return True
        if counts["usdc_sites_on"] <= 0:
            return False
        row = conn.execute(
            "SELECT payee_evm_address FROM clients WHERE id = ?",
            (int(client_id),),
        ).fetchone()
    current = None if row is None else row["payee_evm_address"]
    if not current:
        return True
    return x402.checksum_address(current) != address


def _pending_challenge(row, now: int) -> tuple[str, int]:
    message = row["payee_evm_pending_message"]
    expires = row["payee_evm_pending_expires"]
    if not message or expires is None or int(expires) < now:
        raise x402.X402Error("stale_challenge", status=400)
    return message, int(expires)


def _connect_token_ok(row, token: str | None, now: int) -> bool:
    if not isinstance(token, str) or not token:
        return False
    if row["payee_evm_connect_hash"] != db.hash_api_key(token):
        return False
    expires = row["payee_evm_connect_expires"]
    return expires is not None and int(expires) >= int(now)


def _address_in_message(message: str) -> str:
    for line in message.splitlines():
        if line.startswith("Address: "):
            return line.removeprefix("Address: ").strip()
    raise x402.X402Error("stale_challenge", status=400)


def payee_verified(db_path: str, *, client_id: int) -> str | None:
    info = get_evm_payee(db_path, client_id=client_id)
    if info is None or not info["address"] or info["verified_at"] is None or info.get("flagged_at"):
        return None
    return x402.checksum_address(info["address"])


def payee_is_flagged(db_path: str, *, client_id: int) -> bool:
    info = get_evm_payee(db_path, client_id=client_id)
    return bool(info and info.get("flagged_at"))


def verified_payees(db_path: str) -> list[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, payee_evm_address, payee_flagged_at, alert_email, alert_email_confirmed_at
            FROM clients
            WHERE payee_evm_verified_at IS NOT NULL AND payee_evm_address IS NOT NULL
            """
        ).fetchall()
    listed = [
        {
            "client_id": int(row["id"]),
            "address": row["payee_evm_address"],
            "flagged_at": None if row["payee_flagged_at"] is None else int(row["payee_flagged_at"]),
            "alert_email": row["alert_email"] if row["alert_email_confirmed_at"] else None,
        }
        for row in rows
    ]
    with _connect(db_path) as conn:
        projects = conn.execute(
            """
            SELECT p.client_id, p.payee_evm_address, c.payee_flagged_at, c.alert_email, c.alert_email_confirmed_at
            FROM projects p
            JOIN clients c ON c.id = p.client_id
            WHERE p.deleted_at IS NULL
              AND p.payee_evm_verified_at IS NOT NULL
              AND p.payee_evm_address IS NOT NULL
            """
        ).fetchall()
    for row in projects:
        listed.append(
            {
                "client_id": int(row["client_id"]),
                "address": row["payee_evm_address"],
                "flagged_at": None if row["payee_flagged_at"] is None else int(row["payee_flagged_at"]),
                "alert_email": row["alert_email"] if row["alert_email_confirmed_at"] else None,
            }
        )
    return listed


def _refuse_listed_payee(db_path: str, *, client_id: int, address: str, now: int) -> None:
    """Flag the account for a listed payout address the seller tried to connect, then refuse."""
    from . import email_send, webhook_send

    queued = flag_payee(
        db_path,
        client_id=int(client_id),
        now=int(now),
        address=address,
        source="connect",
    )
    if getattr(queued, "email", False):
        email_send.notify()
    if getattr(queued, "webhook", False):
        webhook_send.notify()
    raise x402.X402Error("paid_service_paused", status=403)


def flag_payee(
    db_path: str,
    *,
    client_id: int,
    now: int,
    address: object = None,
    source: str = "ofac_reload",
):
    """Mark the payee and turn x402 off. The outbox stores a shortened address only.

    ``address`` is the payout address that triggered the mark: the current
    verified address on a list reload, or the one the seller tried to connect.
    When the account is already flagged, a new listed address is still recorded
    as a flagging address; the mark itself is not rewritten.
    """
    from . import db_alert_email
    from .security_events import Fanout
    from . import payee_flags

    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM clients WHERE id = ?", (int(client_id),)).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            return Fanout()
        record = address if address is not None else row["payee_evm_address"]
        if row["payee_flagged_at"] is not None:
            payee_flags.block_address(
                conn, client_id=int(client_id), address=record, source=source, now=int(now)
            )
            conn.execute("COMMIT")
            return Fanout()
        conn.execute("UPDATE clients SET payee_flagged_at = ? WHERE id = ?", (int(now), int(client_id)))
        payee_flags.on_flagged(
            conn, client_id=int(client_id), address=record, now=int(now), source=source
        )
        conn.execute(
            "UPDATE sites SET rail_x402 = 0, updated_at = ? WHERE client_id = ?",
            (int(now), int(client_id)),
        )
        to_email = None
        if row["alert_email"] and row["alert_email_confirmed_at"]:
            to_email = row["alert_email"]
        queued = db_alert_email.queue_ofac(
            conn,
            client_id=int(client_id),
            to_email=to_email,
            address=record or "",
            now=int(now),
        )
        if queued:
            db_alert_email.raise_if_guarded()
        conn.execute("COMMIT")
    return queued


def _limits(
    *,
    client_id: int,
    api_key_id: int | None,
    buyer_ip_hash: str | None,
    now: int,
) -> dict:
    return {
        "client_id": int(client_id),
        "now": int(now),
        "claim_grace_seconds": config.PAYWALL_CLAIM_GRACE_SECONDS,
        "claim_cap_seconds": config.PAYWALL_TOKEN_TTL_CAP_SECONDS,
        "max_open_per_client": config.MAX_OPEN_CHALLENGES_PER_CLIENT,
        "buyer_ip_hash": buyer_ip_hash,
        "buyer_rate_max": config.BUYER_CHALLENGE_MAX,
        "buyer_rate_window_seconds": config.RL_WINDOW_SECONDS,
        "buyer_max_open": config.BUYER_MAX_OPEN_CHALLENGES,
        "buyer_limit_scope": config.BUYER_LIMIT_SCOPE,
        "api_key_id": api_key_id,
        "rail": "x402",
    }


def find_reusable_offer(
    db_path: str,
    *,
    client_id: int,
    resource: str,
    price_currency: str,
    main_sats: int | None,
    main_usd: int | None,
    pay_to: str | None,
    buyer_ip_hash: str | None,
    max_uses: int | None,
    access_seconds: int | None,
    now: int,
    network: str | None = None,
) -> dict | None:
    """Reuse the locked quote. The derived amount is not part of the match."""
    if not buyer_ip_hash or config.CHALLENGE_REUSE_SECONDS <= 0:
        return None
    if price_currency == "sats":
        if main_sats is None:
            return None
        amount_column = "amount_sats"
        amount = int(main_sats)
    else:
        if main_usd is None:
            return None
        amount_column = "amount_usd_atomic"
        amount = int(main_usd)
    params: tuple = (
        int(client_id),
        resource,
        price_currency,
        amount,
        pay_to,
        buyer_ip_hash,
        int(max_uses) if max_uses is not None else None,
        int(access_seconds) if access_seconds is not None else None,
        x402.reuse_floor(now),
        int(now) - int(config.CHALLENGE_REUSE_SECONDS),
    )
    sats_sql = """
        SELECT * FROM payment_offers
        WHERE client_id = ?
          AND resource = ?
          AND price_currency = ?
          AND amount_sats = ?
          AND pay_to IS ?
          AND buyer_ip_hash = ?
          AND max_uses IS ?
          AND access_seconds IS ?
          AND (? IS NULL OR network = ?)
          AND expires_at > ?
          AND created_at >= ?
        ORDER BY created_at DESC
        LIMIT 1
    """
    usd_sql = """
        SELECT * FROM payment_offers
        WHERE client_id = ?
          AND resource = ?
          AND price_currency = ?
          AND amount_usd_atomic = ?
          AND pay_to IS ?
          AND buyer_ip_hash = ?
          AND max_uses IS ?
          AND access_seconds IS ?
          AND (? IS NULL OR network = ?)
          AND expires_at > ?
          AND created_at >= ?
        ORDER BY created_at DESC
        LIMIT 1
    """
    params = params[:8] + (network, network) + params[8:]
    with _connect(db_path) as conn:
        row = conn.execute(sats_sql if amount_column == "amount_sats" else usd_sql, params).fetchone()
    return None if row is None else _offer_dict(row)


def create_offer(
    db_path: str,
    *,
    client_id: int,
    resource: str,
    resource_url: str,
    price_currency: str,
    amount_sats: int | None,
    amount_usd_atomic: int | None,
    pay_to: str | None,
    requirements: dict | None,
    buyer_ip_hash: str | None,
    max_uses: int | None,
    access_seconds: int | None,
    rate_num: int | None = None,
    rate_den: int | None = None,
    rate_fetched_at: int | None = None,
    payment_hash: str | None = None,
    expires_at: int | None = None,
    enforce: bool = True,
    grant_credits: int | None = None,
    api_key_id: int | None = None,
    now: int | None = None,
) -> dict:
    now = int(time.time()) if now is None else int(now)
    expires = int(expires_at) if expires_at is not None else now + int(config.X402_OFFER_SECONDS)
    offer_id = secrets.token_hex(16)
    stored = None
    scheme = None
    network = None
    asset = None
    if requirements is not None:
        stored = dict(requirements)
        stored["maxTimeoutSeconds"] = max(1, expires - now)
        scheme = "exact"
        network = stored.get("network")
        if network not in {x402.NETWORK_SEPOLIA, x402.NETWORK_BASE}:
            raise x402.X402Error("network_mismatch")
        asset = x402.usdc_for_network(network)
        stored["network"] = network
        stored["asset"] = asset
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if enforce:
            try:
                limits = _limits(
                    client_id=client_id,
                    api_key_id=None,
                    buyer_ip_hash=buyer_ip_hash,
                    now=now,
                )
                enforce_challenge_capacity(
                    conn,
                    invoice_cutoff=now - int(limits["claim_grace_seconds"]),
                    cap_cutoff=now - int(limits["claim_cap_seconds"]),
                    **limits,
                )
            except ChallengeLimit:
                conn.execute("ROLLBACK")
                raise
        conn.execute(
            """
            INSERT INTO payment_offers(
              id, client_id, resource, api_key_id, price_currency, amount_sats, amount_usd_atomic,
              rate_num, rate_den, rate_fetched_at, expires_at, max_uses, access_seconds, payment_hash,
              scheme, network, asset, pay_to, requirements_json, buyer_ip_hash, created_at,
              resource_url, grant_credits
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                offer_id,
                int(client_id),
                resource,
                None if api_key_id is None else int(api_key_id),
                price_currency,
                None if amount_sats is None else int(amount_sats),
                None if amount_usd_atomic is None else int(amount_usd_atomic),
                None if rate_num is None else int(rate_num),
                None if rate_den is None else int(rate_den),
                None if rate_fetched_at is None else int(rate_fetched_at),
                expires,
                int(max_uses) if max_uses is not None else None,
                int(access_seconds) if access_seconds is not None else None,
                payment_hash,
                scheme,
                network,
                asset,
                pay_to,
                None if stored is None else json.dumps(stored, separators=(",", ":"), sort_keys=True),
                buyer_ip_hash,
                now,
                resource_url,
                int(grant_credits) if grant_credits is not None else None,
            ),
        )
        row = conn.execute("SELECT * FROM payment_offers WHERE id = ?", (offer_id,)).fetchone()
        conn.execute("COMMIT")
    offer = _offer_dict(row)
    offer["resource_url"] = resource_url
    return offer


def get_offer(db_path: str, offer_id: str) -> dict | None:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM payment_offers WHERE id = ?", (offer_id,)).fetchone()
    return None if row is None else _offer_dict(row)


def offer_by_payment_hash(db_path: str, payment_hash: str) -> dict | None:
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT * FROM payment_offers
            WHERE payment_hash = ?
            ORDER BY expires_at DESC, created_at DESC
            LIMIT 1
            """,
            (payment_hash,),
        ).fetchone()
    return None if row is None else _offer_dict(row)


def replace_x402_quote(
    db_path: str,
    *,
    payment_hash: str,
    expires_at: int,
    requirements: dict,
    amount_usd_atomic: int | None,
    pay_to: str | None,
    rate_num: int | None,
    rate_den: int | None,
    rate_fetched_at: int | None,
    now: int,
) -> dict | None:
    """Point the Lightning payment's x402 half at a new short quote.

    ``payment_hash`` is unique on this table, so a reused invoice cannot insert
    a second row. The Lightning expiry stays on the challenge, not here.
    """
    stored = dict(requirements)
    stored["maxTimeoutSeconds"] = max(1, int(expires_at) - int(now))
    network = stored.get("network")
    if network not in {x402.NETWORK_SEPOLIA, x402.NETWORK_BASE}:
        raise x402.X402Error("network_mismatch")
    asset = x402.usdc_for_network(network)
    stored["network"] = network
    stored["asset"] = asset
    payload = json.dumps(stored, separators=(",", ":"), sort_keys=True)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            UPDATE payment_offers
            SET expires_at = ?, requirements_json = ?, amount_usd_atomic = ?, pay_to = ?,
                scheme = 'exact', network = ?, asset = ?,
                rate_num = ?, rate_den = ?, rate_fetched_at = ?
            WHERE payment_hash = ?
            """,
            (
                int(expires_at),
                payload,
                None if amount_usd_atomic is None else int(amount_usd_atomic),
                pay_to,
                network,
                asset,
                None if rate_num is None else int(rate_num),
                None if rate_den is None else int(rate_den),
                None if rate_fetched_at is None else int(rate_fetched_at),
                payment_hash,
            ),
        )
        row = conn.execute(
            """
            SELECT * FROM payment_offers
            WHERE payment_hash = ?
            ORDER BY expires_at DESC, created_at DESC
            LIMIT 1
            """,
            (payment_hash,),
        ).fetchone()
        conn.execute("COMMIT")
    return None if row is None else _offer_dict(row)


def recent_offers(db_path: str, *, client_id: int, resource: str, limit: int = 20) -> list[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM payment_offers
            WHERE client_id = ? AND resource = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (int(client_id), resource, int(limit)),
        ).fetchall()
    return [_offer_dict(row) for row in rows]


def latest_offer(db_path: str, *, client_id: int, resource: str) -> dict | None:
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT * FROM payment_offers
            WHERE client_id = ? AND resource = ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (int(client_id), resource),
        ).fetchone()
    return None if row is None else _offer_dict(row)


def find_offer_for_payment(db_path: str, *, client_id: int, resource: str, amount: int, pay_to: str, now: int) -> dict | None:
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT * FROM payment_offers
            WHERE client_id = ? AND resource = ? AND amount_usd_atomic = ? AND pay_to = ? AND expires_at > ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (int(client_id), resource, int(amount), pay_to, int(now)),
        ).fetchone()
    return None if row is None else _offer_dict(row)


def _offer_dict(row) -> dict:
    requirements = json.loads(row["requirements_json"]) if row["requirements_json"] else None
    return {
        "id": row["id"],
        "client_id": int(row["client_id"]),
        "resource": row["resource"],
        "api_key_id": None if row["api_key_id"] is None else int(row["api_key_id"]),
        "price_currency": row["price_currency"],
        "amount_sats": None if row["amount_sats"] is None else int(row["amount_sats"]),
        "amount_usd_atomic": None if row["amount_usd_atomic"] is None else int(row["amount_usd_atomic"]),
        "rate_num": None if row["rate_num"] is None else int(row["rate_num"]),
        "rate_den": None if row["rate_den"] is None else int(row["rate_den"]),
        "rate_fetched_at": None if row["rate_fetched_at"] is None else int(row["rate_fetched_at"]),
        "payment_hash": row["payment_hash"],
        "expires_at": int(row["expires_at"]),
        "max_uses": None if row["max_uses"] is None else int(row["max_uses"]),
        "access_seconds": None if row["access_seconds"] is None else int(row["access_seconds"]),
        "scheme": row["scheme"],
        "network": row["network"],
        "asset": row["asset"],
        "pay_to": row["pay_to"],
        "requirements": requirements,
        "resource_url": row["resource_url"],
        "grant_credits": None if row["grant_credits"] is None else int(row["grant_credits"]),
        "satsgate_fee_msat": None if row["satsgate_fee_msat"] is None else int(row["satsgate_fee_msat"]),
        "created_at": int(row["created_at"]),
    }


def authorization_row(db_path: str, *, network: str, asset: str, payer: str, nonce: str):
    with _connect(db_path) as conn:
        return conn.execute(
            """
            SELECT * FROM x402_authorizations
            WHERE network = ? AND asset = ? AND payer = ? AND nonce = ?
            """,
            (network, asset, payer, nonce),
        ).fetchone()


def insert_pending(
    db_path: str,
    *,
    network: str,
    asset: str,
    payer: str,
    nonce: str,
    offer_id: str,
    value: str,
    pay_to: str,
    now: int,
    signature_sha256: str | None = None,
) -> str:
    """Insert a pending nonce. Returns the resulting state if the row already exists."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            """
            SELECT state FROM x402_authorizations
            WHERE network = ? AND asset = ? AND payer = ? AND nonce = ?
            """,
            (network, asset, payer, nonce),
        ).fetchone()
        if existing is not None:
            conn.execute("ROLLBACK")
            return str(existing["state"])
        conn.execute(
            """
            INSERT INTO x402_authorizations(
              network, asset, payer, nonce, offer_id, value_atomic, pay_to, state,
              credit_charged, uses_consumed, updated_at, signature_sha256
            ) VALUES(?, ?, ?, ?, ?, ?, ?, 'pending', 0, 0, ?, ?)
            """,
            (network, asset, payer, nonce, offer_id, value, pay_to, int(now), signature_sha256),
        )
        conn.execute("COMMIT")
    return "inserted"


def set_authorization_state(
    db_path: str,
    *,
    network: str,
    asset: str,
    payer: str,
    nonce: str,
    state: str,
    now: int,
    expect: tuple[str, ...],
    lease_until: int | None = None,
) -> bool:
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = _update_state(
            conn,
            state=state,
            now=now,
            network=network,
            asset=asset,
            payer=payer,
            nonce=nonce,
            expect=expect,
            lease_until=lease_until,
        )
        changed = cur.rowcount == 1
        conn.execute("COMMIT")
    return changed


def claim_serve_lease(
    db_path: str,
    *,
    network: str,
    asset: str,
    payer: str,
    nonce: str,
    now: int,
    until: int,
) -> bool:
    """One verified authorization serves one request until ``until``."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """
            UPDATE x402_authorizations
            SET serve_lease_until = ?, updated_at = ?
            WHERE network = ? AND asset = ? AND payer = ? AND nonce = ?
              AND state = 'verified' AND credit_charged = 0
              AND (serve_lease_until IS NULL OR serve_lease_until <= ?)
            """,
            (int(until), int(now), network, asset, payer, nonce, int(now)),
        )
        changed = cur.rowcount == 1
        conn.execute("COMMIT")
    return changed


def record_settled_tx(
    db_path: str,
    *,
    network: str,
    asset: str,
    payer: str,
    nonce: str,
    tx_hash: str,
    now: int,
) -> bool:
    """Store the settled transaction before credits are granted. One commit of its own."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """
            UPDATE x402_authorizations
            SET state = 'settled', tx_hash = ?, settled_at = COALESCE(settled_at, ?), updated_at = ?
            WHERE network = ? AND asset = ? AND payer = ? AND nonce = ?
              AND state = 'settling' AND credit_charged = 0
            """,
            (tx_hash, int(now), int(now), network, asset, payer, nonce),
        )
        changed = cur.rowcount == 1
        conn.execute("COMMIT")
    return changed


def _update_state(
    conn,
    *,
    state: str,
    now: int,
    network: str,
    asset: str,
    payer: str,
    nonce: str,
    expect: tuple[str, ...],
    lease_until: int | None = None,
):
    key = (network, asset, payer, nonce)
    stamp = int(now)
    clear_lease = state == "verified" and expect == ("settling",)
    if expect == ("pending",):
        if clear_lease:
            return conn.execute(
                """
                UPDATE x402_authorizations
                SET state = ?, updated_at = ?, serve_lease_until = NULL
                WHERE network = ? AND asset = ? AND payer = ? AND nonce = ?
                  AND state = 'pending' AND credit_charged = 0
                """,
                (state, stamp, *key),
            )
        if lease_until is not None:
            return conn.execute(
                """
                UPDATE x402_authorizations
                SET state = ?, updated_at = ?, serve_lease_until = ?
                WHERE network = ? AND asset = ? AND payer = ? AND nonce = ?
                  AND state = 'pending' AND credit_charged = 0
                """,
                (state, stamp, int(lease_until), *key),
            )
        return conn.execute(
            """
            UPDATE x402_authorizations
            SET state = ?, updated_at = ?
            WHERE network = ? AND asset = ? AND payer = ? AND nonce = ?
              AND state = 'pending' AND credit_charged = 0
            """,
            (state, stamp, *key),
        )
    if expect == ("verified",):
        if lease_until is not None:
            return conn.execute(
                """
                UPDATE x402_authorizations
                SET state = ?, updated_at = ?, serve_lease_until = ?
                WHERE network = ? AND asset = ? AND payer = ? AND nonce = ? AND state = 'verified'
                """,
                (state, stamp, int(lease_until), *key),
            )
        return conn.execute(
            """
            UPDATE x402_authorizations
            SET state = ?, updated_at = ?
            WHERE network = ? AND asset = ? AND payer = ? AND nonce = ? AND state = 'verified'
            """,
            (state, stamp, *key),
        )
    if expect == ("settling",):
        if clear_lease:
            return conn.execute(
                """
                UPDATE x402_authorizations
                SET state = ?, updated_at = ?, serve_lease_until = NULL
                WHERE network = ? AND asset = ? AND payer = ? AND nonce = ? AND state = 'settling'
                """,
                (state, stamp, *key),
            )
        return conn.execute(
            """
            UPDATE x402_authorizations
            SET state = ?, updated_at = ?
            WHERE network = ? AND asset = ? AND payer = ? AND nonce = ? AND state = 'settling'
            """,
            (state, stamp, *key),
        )
    raise ValueError("invalid_state")


def _project_id_for_charge(conn, *, resource: str, api_key_id: int | None) -> int | None:
    """Project that should count this unlock, from the key or a hosted-gate site."""
    if api_key_id is not None:
        row = conn.execute("SELECT project_id FROM api_keys WHERE id = ?", (int(api_key_id),)).fetchone()
        if row is not None and row["project_id"] is not None:
            return int(row["project_id"])
    if isinstance(resource, str) and resource.startswith("gate:"):
        slug = resource.split(":", 2)[1] if resource.count(":") >= 1 else ""
        if slug:
            site = conn.execute("SELECT project_id FROM sites WHERE slug = ?", (slug,)).fetchone()
            if site is not None and site["project_id"] is not None:
                return int(site["project_id"])
    return None


def mark_settled_and_charge(
    db_path: str,
    *,
    network: str,
    asset: str,
    payer: str,
    nonce: str,
    tx_hash: str,
    client_id: int,
    resource: str,
    access_seconds: int | None,
    max_uses: int | None,
    cost: int,
    now: int,
    amount_usd_atomic: int,
    api_key_id: int | None = None,
    before_commit=None,
) -> dict:
    """Store the tx and debit one credit. A second call does not debit again.

    ``api_key_id`` is the restricted key that settled the request, when the
    caller authenticated with one. The account key and the hosted gate leave
    it null. Existing ledger rows are not rewritten.
    """
    now = int(now)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT * FROM x402_authorizations
            WHERE network = ? AND asset = ? AND payer = ? AND nonce = ?
            """,
            (network, asset, payer, nonce),
        ).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            raise x402.X402Error("bad_signature")
        if int(row["credit_charged"] or 0) == 1:
            balance = conn.execute("SELECT credits FROM clients WHERE id = ?", (int(client_id),)).fetchone()
            conn.execute("COMMIT")
            return {
                "charged": 0,
                "credits": int(balance[0]) if balance else 0,
                "tx_hash": row["tx_hash"],
            }
        bal_row = conn.execute("SELECT credits FROM clients WHERE id = ?", (int(client_id),)).fetchone()
        if bal_row is None:
            conn.execute("ROLLBACK")
            raise ValueError("client does not exist")
        current = int(bal_row[0])
        if int(cost) == 0:
            window = int(access_seconds) if access_seconds is not None else (
                int(config.PAYWALL_ACCESS_CAP_SECONDS) if max_uses is not None else None
            )
            access_until = None if window is None else now + window
            conn.execute(
                """
                UPDATE x402_authorizations
                SET state = 'settled', tx_hash = ?, settled_at = COALESCE(settled_at, ?),
                    credit_charged = 1, uses_consumed = 1, access_until = COALESCE(access_until, ?),
                    updated_at = ?
                WHERE network = ? AND asset = ? AND payer = ? AND nonce = ?
                """,
                (tx_hash, now, access_until, now, network, asset, payer, nonce),
            )
            if before_commit is not None:
                before_commit(conn)
            conn.execute("COMMIT")
            return {"charged": 0, "credits": current, "tx_hash": tx_hash}
        from .charging import can_fund, fee_from_offer
        from .ledger import take_live_fee

        offer = conn.execute("SELECT * FROM payment_offers WHERE id = ?", (row["offer_id"],)).fetchone()
        try:
            fee_msat, _test = fee_from_offer(offer)
        except ValueError:
            conn.execute("ROLLBACK")
            raise
        if not can_fund(conn, client_id=int(client_id), fee_msat=fee_msat, now=now, test_mode=False):
            conn.execute(
                """
                UPDATE x402_authorizations
                SET state = 'settled', tx_hash = ?, settled_at = COALESCE(settled_at, ?), updated_at = ?
                WHERE network = ? AND asset = ? AND payer = ? AND nonce = ?
                """,
                (tx_hash, now, now, network, asset, payer, nonce),
            )
            conn.execute("COMMIT")
            raise ValueError("insufficient balance")
        window = None
        if access_seconds is not None:
            window = int(access_seconds)
        elif max_uses is not None:
            window = int(config.PAYWALL_ACCESS_CAP_SECONDS)
        access_until = None if window is None else now + window
        project_id = _project_id_for_charge(conn, resource=resource, api_key_id=api_key_id)
        spent = take_live_fee(
            conn,
            client_id=int(client_id),
            payment_hash=str(tx_hash),
            fee_msat=fee_msat,
            reason="paywall_verify",
            resource=resource,
            api_key_id=api_key_id,
            now=now,
            test_mode=False,
            network=network,
            amount_usd_atomic=int(amount_usd_atomic),
            project_id=project_id,
        )
        charged_flag = 0 if int(spent["charged_msat"]) == 0 else 1
        conn.execute(
            """
            UPDATE x402_authorizations
            SET state = 'settled', tx_hash = ?, settled_at = ?, credit_charged = 1,
                uses_consumed = 1, access_until = ?, updated_at = ?
            WHERE network = ? AND asset = ? AND payer = ? AND nonce = ?
            """,
            (tx_hash, now, access_until, now, network, asset, payer, nonce),
        )
        new_balance = conn.execute("SELECT credits FROM clients WHERE id = ?", (int(client_id),)).fetchone()
        if before_commit is not None:
            before_commit(conn)
        conn.execute("COMMIT")
    return {
        "charged": charged_flag,
        "charged_msat": int(spent["charged_msat"]),
        "credits": int(new_balance[0]),
        "tx_hash": tx_hash,
    }


def find_topup_offer(
    db_path: str,
    *,
    client_id: int,
    resource: str,
    pay_to: str,
    amount_usd_atomic: int,
    grant_credits: int,
    network: str,
    now: int,
) -> dict | None:
    """An unexpired pack quote with the same locked amount and network.

    A new median is a new row. So is a switch from testnet USDC to mainnet.
    """
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT * FROM payment_offers
            WHERE client_id = ? AND resource = ? AND pay_to = ? AND amount_usd_atomic = ?
              AND grant_credits = ? AND network = ? AND expires_at > ? AND resource_url IS NOT NULL
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (
                int(client_id),
                resource,
                pay_to,
                int(amount_usd_atomic),
                int(grant_credits),
                network,
                x402.reuse_floor(now),
            ),
        ).fetchone()
    return None if row is None else _offer_dict(row)


def grant_topup_credits(
    db_path: str,
    *,
    network: str,
    asset: str,
    payer: str,
    nonce: str,
    tx_hash: str,
    client_id: int,
    offer_id: str,
    plan_id: str,
    credits: int,
    sats: int,
    amount_usd_atomic: int,
    pay_to: str,
    expires_at: int,
    now: int,
    requested_by_project: bool = False,
) -> dict:
    """Add the pack once. A second caller sees credit_charged and adds nothing.

    The ledger row, the top-up row, and credit_charged commit together.
    """
    now = int(now)
    from .db_receipts import x402_key

    payment_hash = x402_key(network=network, payer=payer, nonce=nonce)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT * FROM x402_authorizations
            WHERE network = ? AND asset = ? AND payer = ? AND nonce = ?
            """,
            (network, asset, payer, nonce),
        ).fetchone()
        if row is None or row["offer_id"] != offer_id:
            conn.execute("ROLLBACK")
            raise x402.X402Error("bad_signature")
        if str(row["value_atomic"]) != str(int(amount_usd_atomic)) or row["pay_to"] != pay_to:
            conn.execute("ROLLBACK")
            raise x402.X402Error("amount_mismatch")
        if int(row["credit_charged"] or 0) == 1:
            conn.execute("ROLLBACK")
            raise x402.X402Error("x402_replay", status=409)
        bal = conn.execute("SELECT credits FROM clients WHERE id = ?", (int(client_id),)).fetchone()
        if bal is None:
            conn.execute("ROLLBACK")
            raise ValueError("client does not exist")
        offer_row = conn.execute(
            "SELECT grant_msat FROM payment_offers WHERE id = ?",
            (offer_id,),
        ).fetchone()
        msat_added = int(credits) * 2000
        if offer_row is not None and offer_row["grant_msat"] is not None:
            msat_added = int(offer_row["grant_msat"])
        conn.execute(
            "UPDATE clients SET credits = credits + ?, balance_msat = balance_msat + ? WHERE id = ?",
            (int(credits), msat_added, int(client_id)),
        )
        conn.execute(
            """
            INSERT INTO ledger(
              client_id, delta_credits, delta_msat, reason, ref, created_at, resource, network, amount_usd_atomic
            ) VALUES(?, ?, ?, 'topup_x402', ?, ?, ?, ?, ?)
            """,
            (
                int(client_id),
                int(credits),
                msat_added,
                tx_hash,
                now,
                f"v1/topup/{plan_id}",
                network,
                int(amount_usd_atomic),
            ),
        )
        conn.execute(
            """
            INSERT INTO topups(
              payment_hash, invoice, sats, credits, status, client_id, created_at, settled_at,
              expires_at, rail, tx_hash, amount_usd_atomic, network, requested_by_project
            ) VALUES(?, 'x402', ?, ?, 'settled', ?, ?, ?, ?, 'x402', ?, ?, ?, ?)
            """,
            (
                payment_hash,
                int(sats),
                int(credits),
                int(client_id),
                now,
                now,
                int(expires_at),
                tx_hash,
                int(amount_usd_atomic),
                network,
                1 if requested_by_project else None,
            ),
        )
        if offer_row is not None:
            source = conn.execute(
                "SELECT accounting_source, rate_fetched_at FROM payment_offers WHERE id = ?",
                (offer_id,),
            ).fetchone()
            if source is not None and source["accounting_source"]:
                conn.execute(
                    "UPDATE topups SET rate_source = ?, rate_as_of = ?, delta_msat = ? WHERE payment_hash = ?",
                    (source["accounting_source"], source["rate_fetched_at"], msat_added, payment_hash),
                )
        cur = conn.execute(
            """
            UPDATE x402_authorizations
            SET state = 'settled', tx_hash = ?, settled_at = ?, credit_charged = 1, updated_at = ?
            WHERE network = ? AND asset = ? AND payer = ? AND nonce = ? AND credit_charged = 0
            """,
            (tx_hash, now, now, network, asset, payer, nonce),
        )
        if cur.rowcount != 1:
            conn.execute("ROLLBACK")
            raise x402.X402Error("x402_replay", status=409)
        new_balance = conn.execute(
            "SELECT credits, balance_msat FROM clients WHERE id = ?", (int(client_id),)
        ).fetchone()
        conn.execute("COMMIT")
    return {
        "credits_added": int(credits),
        "credits": int(new_balance[0]),
        "msat_added": msat_added,
        "balance_msat": int(new_balance[1]),
        "tx_hash": tx_hash,
    }


def client_credits(db_path: str, client_id: int) -> int:
    client = db.get_client_by_id(db_path, client_id)
    if client is None:
        raise ValueError("client does not exist")
    return int(client.credits)
