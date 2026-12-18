"""Payout-address block for USDC, scoped to the address that failed the OFAC screen.

``clients.payee_flagged_at`` stays the account mark every USDC check reads.
``payee_blocked_addresses`` remembers, per account, each address that was
flagged, so that address cannot be connected again for that account even after
the account mark is lifted. A blocked address that is still the account's
current address is not a reconnection: the account mark decides for it.
``payee_flag_events`` is the audit trail. It stores the shortened address only.

The account mark is lifted automatically (audited) only when every address
recorded as having triggered it is no longer on the local OFAC list, checked
when the list is reloaded or consulted. Connecting a different, clean address
never lifts it. A missing list never lifts anything.
"""

from __future__ import annotations

import time

from . import config
from .db import _connect
from .email_templates import shorten_evm

STARTUP_PASS = "payee_flag_startup_pass"

# Seller-facing (English, neutral). Used by GET /v1/client and the PATCH refusal.
SELLER_PAUSED_MESSAGE = (
    "Paid service is paused for this account: its payout address is blocked. "
    "Buyers cannot pay your sites, and credit top-ups are paused. Your credit balance is kept. "
    "Next step: contact Satsgate support (see SUPPORT.md in the repository)."
)


def _lower(address: object) -> str | None:
    if not isinstance(address, str) or not address:
        return None
    return address.lower()


def short(address: object) -> str | None:
    if not isinstance(address, str) or not address:
        return None
    from . import x402

    try:
        return shorten_evm(x402.checksum_address(address))
    except Exception:  # noqa: BLE001
        return shorten_evm(address)


def list_state() -> str:
    from . import ofac

    return ofac.state_without_screening()


def list_available() -> bool:
    return list_state() in {"ok", "stale"}


def record_event(
    conn,
    *,
    client_id: int,
    address: object,
    action: str,
    source: str,
    now: int,
    reason: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO payee_flag_events (client_id, address_short, action, source, reason, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (int(client_id), short(address), action, source, reason, int(now)),
    )


def block_address(conn, *, client_id: int, address: object, source: str, now: int) -> bool:
    """Add or re-activate the address in the account's blocked list. True when it changed."""
    key = _lower(address)
    if key is None:
        return False
    row = conn.execute(
        "SELECT id, unblocked_at FROM payee_blocked_addresses WHERE client_id = ? AND address = ?",
        (int(client_id), key),
    ).fetchone()
    if row is None:
        conn.execute(
            """
            INSERT INTO payee_blocked_addresses (client_id, address, blocked_at, source)
            VALUES (?, ?, ?, ?)
            """,
            (int(client_id), key, int(now), source),
        )
    elif row["unblocked_at"] is not None:
        conn.execute(
            "UPDATE payee_blocked_addresses SET blocked_at = ?, source = ?, unblocked_at = NULL WHERE id = ?",
            (int(now), source, int(row["id"])),
        )
    else:
        return False
    record_event(conn, client_id=client_id, address=address, action="address_blocked", source=source, now=now)
    return True


def _active_block(conn, *, client_id: int, address: object):
    key = _lower(address)
    if key is None:
        return None
    return conn.execute(
        """
        SELECT id FROM payee_blocked_addresses
        WHERE client_id = ? AND address = ? AND unblocked_at IS NULL
        """,
        (int(client_id), key),
    ).fetchone()


def reconnect_blocked(db_path: str, *, client_id: int, address: str) -> bool:
    """True when connecting ``address`` would reconnect a blocked address of this account."""
    key = _lower(address)
    if key is None:
        return False
    with _connect(db_path) as conn:
        if _active_block(conn, client_id=client_id, address=key) is None:
            return False
        row = conn.execute(
            "SELECT payee_evm_address FROM clients WHERE id = ?",
            (int(client_id),),
        ).fetchone()
    current = _lower(row["payee_evm_address"]) if row is not None else None
    return current != key


def on_flagged(conn, *, client_id: int, address: object, now: int, source: str = "ofac_reload") -> None:
    """Inside ``flag_payee``'s transaction: remember the address and audit."""
    block_address(conn, client_id=client_id, address=address, source=source, now=now)
    record_event(conn, client_id=client_id, address=address, action="flagged", source=source, now=now)


def _lift(conn, *, client_id: int, address: object, source: str, now: int) -> None:
    conn.execute("UPDATE clients SET payee_flagged_at = NULL WHERE id = ?", (int(client_id),))
    record_event(conn, client_id=client_id, address=address, action="unflagged", source=source, now=now)


def _recorded_flagging(conn, *, client_id: int) -> list[str]:
    """Addresses recorded as having triggered this account's mark (full address,
    lowercase). Unblocking an address does not erase the record."""
    return [
        str(row["address"])
        for row in conn.execute(
            "SELECT address FROM payee_blocked_addresses WHERE client_id = ? ORDER BY id",
            (int(client_id),),
        ).fetchall()
    ]


def clear_check(conn, *, client_id: int) -> str:
    """clear, address_still_listed, origin_unknown, or list_unavailable.

    The account mark may be lifted only when the OFAC list is available, at
    least one flagging address is recorded, and none of them is on the list.
    """
    from . import ofac

    if not list_available():
        return "list_unavailable"
    recorded = _recorded_flagging(conn, client_id=client_id)
    if not recorded:
        return "origin_unknown"
    if any(ofac.listed_without_screening(address) for address in recorded):
        return "address_still_listed"
    return "clear"


def after_verify(conn, *, client_id: int, previous: object, new_address: str, now: int) -> None:
    """Inside the verify transaction, after the new address is written.

    Connecting a different address never lifts the account mark. If the account
    is flagged and the replaced address is on the OFAC list, that address is
    recorded as a flagging address.
    """
    from . import ofac

    row = conn.execute(
        "SELECT payee_flagged_at FROM clients WHERE id = ?",
        (int(client_id),),
    ).fetchone()
    if row is None or row["payee_flagged_at"] is None:
        return
    prev_key = _lower(previous)
    if prev_key is None or prev_key == _lower(new_address):
        return
    if list_available() and ofac.listed_without_screening(prev_key):
        block_address(conn, client_id=client_id, address=prev_key, source="connect", now=now)


def reconcile(*, source: str = "ofac_check", now: int | None = None) -> dict:
    """Lift account marks whose recorded flagging addresses are all off the
    OFAC list. Called after the list changes and when the list is consulted."""
    now = int(time.time()) if now is None else int(now)
    out = {"lifted": 0}
    if not list_available():
        return out
    with _connect(config.DB_PATH) as conn:
        ids = [
            int(row["id"])
            for row in conn.execute(
                "SELECT id FROM clients WHERE payee_flagged_at IS NOT NULL ORDER BY id"
            ).fetchall()
        ]
    for client_id in ids:
        with _connect(config.DB_PATH) as conn:
            conn.execute("BEGIN IMMEDIATE")
            again = conn.execute(
                "SELECT payee_flagged_at FROM clients WHERE id = ?", (client_id,)
            ).fetchone()
            if again is None or again["payee_flagged_at"] is None or clear_check(conn, client_id=client_id) != "clear":
                conn.execute("ROLLBACK")
                continue
            recorded = _recorded_flagging(conn, client_id=client_id)
            _lift(conn, client_id=client_id, address=recorded[0] if len(recorded) == 1 else None, source=source, now=now)
            conn.execute("COMMIT")
        from . import referrals

        referrals.touch(client_id)
        out["lifted"] += 1
    return out


def startup_pass(*, now: int | None = None) -> str:
    """One-time backfill. Never lifts a mark. Returns done, already_done, or deferred.

    For a flagged account whose current address is on the OFAC list, records
    that address as a flagging address. Flags whose origin address is unknown
    stay as they are.
    """
    from . import ofac

    now = int(time.time()) if now is None else int(now)
    with _connect(config.DB_PATH) as conn:
        done = conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (STARTUP_PASS,)).fetchone()
    if done is not None:
        return "already_done"
    if not list_available():
        return "deferred"
    with _connect(config.DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        done = conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (STARTUP_PASS,)).fetchone()
        if done is not None:
            conn.execute("ROLLBACK")
            return "already_done"
        rows = conn.execute(
            "SELECT id, payee_evm_address FROM clients WHERE payee_flagged_at IS NOT NULL ORDER BY id"
        ).fetchall()
        for row in rows:
            address = row["payee_evm_address"]
            if isinstance(address, str) and address and ofac.listed_without_screening(address):
                block_address(conn, client_id=int(row["id"]), address=address, source="startup", now=now)
        project_rows = conn.execute(
            """
            SELECT p.client_id, p.payee_evm_address
            FROM projects p
            JOIN clients c ON c.id = p.client_id
            WHERE c.payee_flagged_at IS NOT NULL
              AND p.deleted_at IS NULL
              AND p.payee_evm_verified_at IS NOT NULL
              AND p.payee_evm_address IS NOT NULL
            ORDER BY p.id
            """
        ).fetchall()
        for row in project_rows:
            address = row["payee_evm_address"]
            if isinstance(address, str) and address and ofac.listed_without_screening(address):
                block_address(conn, client_id=int(row["client_id"]), address=address, source="startup", now=now)
        conn.execute(
            "INSERT INTO schema_migrations (name, applied_at) VALUES (?, ?)",
            (STARTUP_PASS, int(now)),
        )
        conn.execute("COMMIT")
    return "done"


def admin_list() -> dict:
    with _connect(config.DB_PATH) as conn:
        flagged = conn.execute(
            """
            SELECT id, payee_flagged_at, payee_evm_address FROM clients
            WHERE payee_flagged_at IS NOT NULL ORDER BY id
            """
        ).fetchall()
        blocked = conn.execute(
            """
            SELECT id, client_id, address, blocked_at, source, unblocked_at FROM payee_blocked_addresses
            ORDER BY client_id, id
            """
        ).fetchall()
        events = conn.execute(
            """
            SELECT id, client_id, address_short, action, source, reason, created_at
            FROM payee_flag_events ORDER BY id DESC LIMIT 100
            """
        ).fetchall()
    checks: dict[int, str] = {}
    with _connect(config.DB_PATH) as conn:
        for row in flagged:
            checks[int(row["id"])] = clear_check(conn, client_id=int(row["id"]))
    return {
        "ok": True,
        "ofac_list": list_state(),
        "flagged_accounts": [
            {
                "client_id": int(row["id"]),
                "flagged_at": int(row["payee_flagged_at"]),
                "address": short(row["payee_evm_address"]),
                "clear_check": checks[int(row["id"])],
            }
            for row in flagged
        ],
        "blocked_addresses": [
            {
                "id": int(row["id"]),
                "client_id": int(row["client_id"]),
                "address": short(row["address"]),
                "blocked_at": int(row["blocked_at"]),
                "source": row["source"],
                "unblocked_at": int(row["unblocked_at"]) if row["unblocked_at"] is not None else None,
            }
            for row in blocked
        ],
        "events": [
            {
                "id": int(row["id"]),
                "client_id": int(row["client_id"]),
                "address": row["address_short"],
                "action": row["action"],
                "source": row["source"],
                "reason": row["reason"],
                "created_at": int(row["created_at"]),
            }
            for row in events
        ],
    }


def admin_unflag(client_id: int, *, reason: str, now: int | None = None) -> str:
    """Operator unflag of an account.

    Returns ok, not_found, not_flagged, list_unavailable, address_still_listed,
    or origin_unknown. It works only while the OFAC list is available and every
    recorded flagging address is not on it.
    """
    now = int(time.time()) if now is None else int(now)
    with _connect(config.DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT payee_flagged_at FROM clients WHERE id = ?",
            (int(client_id),),
        ).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            return "not_found"
        if row["payee_flagged_at"] is None:
            conn.execute("ROLLBACK")
            return "not_flagged"
        check = clear_check(conn, client_id=int(client_id))
        if check != "clear":
            conn.execute("ROLLBACK")
            return check
        recorded = _recorded_flagging(conn, client_id=int(client_id))
        _lift_admin(conn, client_id=int(client_id), address=recorded[0] if len(recorded) == 1 else None, reason=reason, now=now)
        conn.execute("COMMIT")
    from . import referrals

    referrals.touch(int(client_id))
    return "ok"


def _lift_admin(conn, *, client_id: int, address: object, reason: str, now: int) -> None:
    conn.execute("UPDATE clients SET payee_flagged_at = NULL WHERE id = ?", (int(client_id),))
    record_event(conn, client_id=client_id, address=address, action="unflagged", source="admin", now=now, reason=reason)


def admin_unblock(blocked_id: int, *, reason: str, now: int | None = None) -> str:
    """Operator unblock of one blocked address (it may be connected again).

    Returns ok, not_found, already_unblocked, list_unavailable,
    address_still_listed, or origin_unknown. It works only while the OFAC list
    is available and every recorded flagging address of that account is not on
    it. It does not lift the account mark by itself.
    """
    from . import ofac

    now = int(time.time()) if now is None else int(now)
    with _connect(config.DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT client_id, address, unblocked_at FROM payee_blocked_addresses WHERE id = ?",
            (int(blocked_id),),
        ).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            return "not_found"
        if row["unblocked_at"] is not None:
            conn.execute("ROLLBACK")
            return "already_unblocked"
        if not list_available():
            conn.execute("ROLLBACK")
            return "list_unavailable"
        if ofac.listed_without_screening(row["address"]):
            conn.execute("ROLLBACK")
            return "address_still_listed"
        check = clear_check(conn, client_id=int(row["client_id"]))
        if check != "clear":
            conn.execute("ROLLBACK")
            return check
        conn.execute(
            "UPDATE payee_blocked_addresses SET unblocked_at = ? WHERE id = ?",
            (int(now), int(blocked_id)),
        )
        record_event(
            conn,
            client_id=int(row["client_id"]),
            address=row["address"],
            action="address_unblocked",
            source="admin",
            now=now,
            reason=reason,
        )
        conn.execute("COMMIT")
    return "ok"


# --- Whole paid service pause (owner decision, 04/12 13:58, final) ---------------
# While the account mark is set, the account's paid service is paused on every
# rail: no 402 challenges, no receipts, no credit top-ups, no admin credit
# refunds. The credit balance is kept. This never reads or writes
# ``clients.suspended_at``. Lifting the mark restores Lightning by itself; USDC
# still follows the step 6 resume rules. To drop this piece, delete this block
# and the calls to ``paid_service_paused``.

BUYER_PAUSED_ERROR = "service_unavailable"


def paid_service_paused(client_id: int) -> bool:
    with _connect(config.DB_PATH) as conn:
        row = conn.execute(
            "SELECT payee_flagged_at FROM clients WHERE id = ?",
            (int(client_id),),
        ).fetchone()
    return row is not None and row["payee_flagged_at"] is not None


def flagged_count() -> int:
    with _connect(config.DB_PATH) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM clients WHERE payee_flagged_at IS NOT NULL"
        ).fetchone()
    return int(row["n"])


# --- end whole paid service pause ---------------------------------------------
