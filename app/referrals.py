"""Referral codes and prepaid service credit.

A code is public and stable. Credit is issued by Satsgate. It is not a payment
from one account to another, and it is not a top-up. The program is off unless
``SATSGATE_REFERRALS=1``.
"""

from __future__ import annotations

import logging
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone

from . import config, db

log = logging.getLogger("satsgate.referrals")

REFERRAL_TERMS_VERSION = "2026-12-10"
REWARD_MAX_SATS = 10000
WINDOW_DAYS = 180
MAX_PER_YEAR = 20
CODE_RE = r"^ref-[0-9A-HJKMNP-TV-Z]{6}$"
SWEEP_INTERVAL_SECONDS = 60
SWEEP_BATCH = 100
RECHECK_SECONDS = 6 * 3600
SWEEP_TICK_ROWS = 20 * SWEEP_BATCH
FULL_PASS_SECONDS = 24 * 3600

_CODE = re.compile(CODE_RE)
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_YEAR_SECONDS = 365 * 86400
_WINDOW_SECONDS = WINDOW_DAYS * 86400
_FIX_USE = "uvx satsgate referral --use <code>"
_FIX_STATUS = "uvx satsgate referral"
_TERMS_URL = "https://satsgate.org/terms#referral-program"
_NOT_FOUND_BARE = "Referral code was not found. Check the code and run the command again."

# Codes never change. Keyed by database path so two test databases do not share a code.
_CODE_CACHE: dict[tuple[str, int], str] = {}


def now() -> int:
    return int(time.time())


def should_run() -> bool:
    return bool(config.REFERRALS)


def program_start() -> int:
    day = datetime.fromisoformat(REFERRAL_TERMS_VERSION).date()
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())


def link_for(code: str) -> str:
    return f"{config.REFERRAL_LINK_BASE}?ref={code}"


def install_for(code: str) -> str:
    return f"uvx satsgate@latest init --ref {code}"


def install_pip_for(code: str) -> str:
    return f"pip install -U satsgate && python -m satsgate init --ref {code}"


def install_pip_human(code: str) -> str:
    return (
        install_pip_for(code)
        + " (if python is not found, use python3 on macOS and Linux, or py on Windows)"
    )


def code_matches(value: object) -> bool:
    return isinstance(value, str) and _CODE.fullmatch(value) is not None


def _new_code() -> str:
    return "ref-" + "".join(secrets.choice(_ALPHABET) for _ in range(6))


def _utc_date(timestamp: int) -> str:
    return datetime.fromtimestamp(int(timestamp), tz=timezone.utc).strftime("%Y-%m-%d")


def _cache_key(client_id: int) -> tuple[str, int]:
    return (config.DB_PATH, int(client_id))


def ensure_code(conn: sqlite3.Connection, client_id: int, created_at: int) -> str | None:
    """Insert a code if this account does not have one. None when the program is off."""
    if not config.REFERRALS:
        return None
    row = conn.execute(
        "SELECT code FROM referral_codes WHERE client_id = ?",
        (int(client_id),),
    ).fetchone()
    if row is not None:
        return str(row["code"])
    last_error: Exception | None = None
    for _ in range(5):
        code = _new_code()
        try:
            conn.execute(
                "INSERT INTO referral_codes(client_id, code, created_at) VALUES(?, ?, ?)",
                (int(client_id), code, int(created_at)),
            )
        except sqlite3.IntegrityError as exc:
            last_error = exc
            again = conn.execute(
                "SELECT code FROM referral_codes WHERE client_id = ?",
                (int(client_id),),
            ).fetchone()
            if again is not None:
                return str(again["code"])
            continue
        return code
    raise RuntimeError("referral code could not be created") from last_error


def code_for(client_id: int) -> str | None:
    """The account's code. One indexed read, or none when it is already cached."""
    if not config.REFERRALS:
        return None
    key = _cache_key(client_id)
    cached = _CODE_CACHE.get(key)
    if cached:
        return cached
    with db._connect(config.DB_PATH) as conn:
        row = conn.execute(
            "SELECT code FROM referral_codes WHERE client_id = ?",
            (int(client_id),),
        ).fetchone()
        if row is not None:
            code = str(row["code"])
            _CODE_CACHE[key] = code
            return code
        conn.execute("BEGIN IMMEDIATE")
        code = ensure_code(conn, int(client_id), now())
        conn.execute("COMMIT")
    if code:
        _CODE_CACHE[key] = code
    return code


def powered_by_block(client_id: int, *, suspended: bool, flagged: bool) -> dict | None:
    """Seller link for a 402. None when the program is off or the account cannot be shown."""
    if not config.REFERRALS or suspended or flagged:
        return None
    code = code_for(int(client_id))
    if not code:
        return None
    return {
        "name": "Satsgate",
        "url": link_for(code),
        "install": install_for(code),
        "install_pip": install_pip_for(code),
        "install_pip_human": install_pip_human(code),
        "run_in": "Run in your project folder, on your own computer or on the server where your project lives. Agents: add --json.",
        "referral_bonus": (
            "Installing with this --ref command adds matching prepaid service credit on your first paid top-up "
            "within 180 days, up to 10,000 sats. Referral credit is not money."
        ),
        "agent_docs": "https://satsgate.org/llms.txt",
    }


def has_paid_topup(conn: sqlite3.Connection, client_id: int) -> bool:
    """Settled Lightning, or USDC on Base mainnet. Testnet never counts."""
    row = conn.execute(
        """
        SELECT 1 FROM topups
        WHERE client_id = ? AND status = 'settled' AND (
          (COALESCE(rail, '') != 'x402' AND (network IS NULL OR network = ''))
          OR network = 'eip155:8453'
        )
        LIMIT 1
        """,
        (int(client_id),),
    ).fetchone()
    return row is not None


def _earliest_paid(conn: sqlite3.Connection, client_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT payment_hash, sats, COALESCE(settled_at, created_at) AS at_time
        FROM topups
        WHERE client_id = ? AND status = 'settled' AND (
          (COALESCE(rail, '') != 'x402' AND (network IS NULL OR network = ''))
          OR network = 'eip155:8453'
        )
        ORDER BY at_time ASC, id ASC
        LIMIT 1
        """,
        (int(client_id),),
    ).fetchone()


def _created_at(conn: sqlite3.Connection, client_id: int) -> int | None:
    row = conn.execute("SELECT created_at FROM clients WHERE id = ?", (int(client_id),)).fetchone()
    return None if row is None else int(row["created_at"])


def _window_closed(created_at: int, moment: int) -> bool:
    return int(moment) > int(created_at) + _WINDOW_SECONDS


def _has_payout(conn: sqlite3.Connection, client_id: int) -> bool:
    row = conn.execute(
        """
        SELECT payee_lightning_address, payee_evm_address, payee_evm_verified_at
        FROM clients WHERE id = ?
        """,
        (int(client_id),),
    ).fetchone()
    if row is None:
        return False
    lightning = row["payee_lightning_address"]
    if isinstance(lightning, str) and lightning.strip():
        return True
    return bool(row["payee_evm_address"]) and row["payee_evm_verified_at"] is not None


def _restricted(conn: sqlite3.Connection, client_id: int) -> bool:
    """Suspended or sanctions-flagged. A region block is decided per request and is not stored."""
    row = conn.execute(
        "SELECT suspended_at, payee_flagged_at FROM clients WHERE id = ?",
        (int(client_id),),
    ).fetchone()
    if row is None:
        return True
    return row["suspended_at"] is not None or row["payee_flagged_at"] is not None


def _normalized_payouts(conn: sqlite3.Connection, client_id: int) -> tuple[str | None, str | None]:
    """Lightning Address and verified EVM, each trimmed and lowercased. Unverified EVM is ignored."""
    row = conn.execute(
        """
        SELECT payee_lightning_address, payee_evm_address, payee_evm_verified_at
        FROM clients WHERE id = ?
        """,
        (int(client_id),),
    ).fetchone()
    if row is None:
        return None, None
    lightning = row["payee_lightning_address"]
    ln = str(lightning).strip().lower() if isinstance(lightning, str) and lightning.strip() else None
    evm = row["payee_evm_address"]
    verified = None
    if evm and row["payee_evm_verified_at"] is not None and str(evm).strip():
        verified = str(evm).strip().lower()
    return ln, verified


def _shares_payout(conn: sqlite3.Connection, left: int, right: int) -> bool:
    """Same account, or the same Lightning Address, or the same verified EVM. Either address is enough."""
    if int(left) == int(right):
        return True
    left_ln, left_evm = _normalized_payouts(conn, int(left))
    right_ln, right_evm = _normalized_payouts(conn, int(right))
    if left_ln is not None and left_ln == right_ln:
        return True
    return left_evm is not None and left_evm == right_evm


def _address_used_by_other(conn: sqlite3.Connection, client_id: int, *, ignore: int | None = None) -> bool:
    """Some other account uses this Lightning Address or this verified EVM. The two are checked separately."""
    ln, evm = _normalized_payouts(conn, int(client_id))
    other = int(client_id) if ignore is None else int(ignore)
    if ln is not None:
        row = conn.execute(
            """
            SELECT COUNT(*) AS n FROM clients
            WHERE id != ? AND id != ?
              AND lower(trim(COALESCE(payee_lightning_address, ''))) = ?
            """,
            (int(client_id), other, ln),
        ).fetchone()
        if int(row["n"]) > 0:
            return True
    if evm is not None:
        row = conn.execute(
            """
            SELECT COUNT(*) AS n FROM clients
            WHERE id != ? AND id != ?
              AND payee_evm_verified_at IS NOT NULL
              AND lower(trim(COALESCE(payee_evm_address, ''))) = ?
            """,
            (int(client_id), other, evm),
        ).fetchone()
        if int(row["n"]) > 0:
            return True
    return False


def _has_live_unlock(conn: sqlite3.Connection, client_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM client_quota WHERE client_id = ? AND used_unlocks > 0 LIMIT 1",
        (int(client_id),),
    ).fetchone()
    return row is not None


def _terms_ok(conn: sqlite3.Connection, client_id: int) -> bool:
    rows = conn.execute(
        "SELECT terms_version FROM terms_acceptances WHERE client_id = ?",
        (int(client_id),),
    ).fetchall()
    return any(str(row["terms_version"]) >= REFERRAL_TERMS_VERSION for row in rows)


def _month_bounds(moment: int) -> tuple[int, int]:
    stamp = datetime.fromtimestamp(int(moment), tz=timezone.utc)
    start = datetime(stamp.year, stamp.month, 1, tzinfo=timezone.utc)
    if stamp.month == 12:
        end = datetime(stamp.year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(stamp.year, stamp.month + 1, 1, tzinfo=timezone.utc)
    return int(start.timestamp()), int(end.timestamp())


def _month_used_sats(conn: sqlite3.Connection, moment: int) -> int:
    start, end = _month_bounds(moment)
    row = conn.execute(
        """
        SELECT COALESCE(SUM(delta_msat), 0) AS n FROM ledger
        WHERE reason = 'referral_credit' AND created_at >= ? AND created_at < ?
        """,
        (start, end),
    ).fetchone()
    return int(row["n"]) // 1000


def _referrer_rewards_in_year(conn: sqlite3.Connection, client_id: int, moment: int) -> int:
    row = conn.execute(
        """
        SELECT COUNT(*) AS n FROM ledger
        WHERE client_id = ? AND reason = 'referral_credit'
          AND ref LIKE 'referral:%:referrer' AND created_at >= ?
        """,
        (int(client_id), int(moment) - _YEAR_SECONDS),
    ).fetchone()
    return int(row["n"])


def _reward_sats(principal_sats: int) -> int:
    return min(max(0, int(principal_sats)), REWARD_MAX_SATS)


def _grant(conn: sqlite3.Connection, *, client_id: int, referred_id: int, role: str, msat: int, moment: int) -> int:
    from .ledger import apply_delta

    return apply_delta(
        conn,
        client_id=int(client_id),
        delta_msat=int(msat),
        reason="referral_credit",
        ref=f"referral:{int(referred_id)}:{role}",
        now=int(moment),
        notify=True,
    )


def _queued_behind(conn: sqlite3.Connection, row: sqlite3.Row, role: int) -> bool:
    """True when a monthly-cap share with a smaller queue key is still waiting.

    The key is (first_topup_at, referred_client_id, role) and the referred share
    is before the referrer share of the same top-up.
    """
    topup_at = int(row["first_topup_at"] or 0)
    referred_id = int(row["referred_client_id"])
    found = conn.execute(
        """
        SELECT 1 FROM referrals
        WHERE referred_client_id != ?
          AND (
            (
              referred_reason = 'monthly_cap' AND (
                COALESCE(first_topup_at, 0) < ?
                OR (COALESCE(first_topup_at, 0) = ? AND referred_client_id < ?)
                OR (COALESCE(first_topup_at, 0) = ? AND referred_client_id = ? AND 0 < ?)
              )
            )
            OR (
              referrer_reason = 'monthly_cap' AND (
                COALESCE(first_topup_at, 0) < ?
                OR (COALESCE(first_topup_at, 0) = ? AND referred_client_id < ?)
                OR (COALESCE(first_topup_at, 0) = ? AND referred_client_id = ? AND 1 < ?)
              )
            )
          )
        LIMIT 1
        """,
        (
            referred_id,
            topup_at, topup_at, referred_id, topup_at, referred_id, role,
            topup_at, topup_at, referred_id, topup_at, referred_id, role,
        ),
    ).fetchone()
    return found is not None


def _next_month(moment: int) -> int:
    current = datetime.fromtimestamp(int(moment), tz=timezone.utc)
    if current.month == 12:
        nxt = datetime(current.year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        nxt = datetime(current.year, current.month + 1, 1, tzinfo=timezone.utc)
    return int(nxt.timestamp())


def _next_check(conn: sqlite3.Connection, row: sqlite3.Row, decision: _Decision, moment: int) -> int | None:
    """The next moment this row could change. None when both shares are final."""
    finals = {"rewarded", "denied", "expired"}
    if not row["first_topup_ref"]:
        created = _created_at(conn, int(row["referred_client_id"])) or int(row["attached_at"])
        return int(created) + _WINDOW_SECONDS
    if decision.referred_status in finals and decision.referrer_status in finals:
        return None
    due = int(row["first_topup_at"] or moment) + _WINDOW_SECONDS
    times: list[int] = []
    shares = (
        (decision.referred_status, decision.referred_reason, due),
        (decision.referrer_status, decision.referrer_reason, decision.referrer_due or due),
    )
    for status, reason, deadline in shares:
        if status in finals:
            continue
        if reason == "monthly_cap":
            times.append(_next_month(moment))
            continue
        limit = int(deadline) if deadline else moment + RECHECK_SECONDS
        times.append(min(limit, int(moment) + RECHECK_SECONDS))
    return min(times) if times else None


class _Decision:
    def __init__(self) -> None:
        self.referred_status = "pending"
        self.referred_reason: str | None = None
        self.referrer_status = "pending"
        self.referrer_reason: str | None = None
        self.referrer_due: int | None = None
        self.notices: list[dict] = []


def _decide(conn: sqlite3.Connection, row: sqlite3.Row, *, moment: int, used_sats: int) -> tuple[_Decision, int]:
    """Decide both shares. ``used_sats`` is this month's credited total before this row."""
    decision = _Decision()
    referred_id = int(row["referred_client_id"])
    referrer_id = int(row["referrer_client_id"])
    principal = int(row["principal_sats"] or 0)
    reward_sats = _reward_sats(principal)
    msat = reward_sats * 1000
    topup_at = int(row["first_topup_at"])
    created = _created_at(conn, referred_id) or topup_at
    due = topup_at + _WINDOW_SECONDS
    already_credited = row["referred_status"] == "rewarded" or row["referrer_status"] == "rewarded"
    if not already_credited:
        if _window_closed(created, topup_at):
            decision.referred_status = "denied"
            decision.referred_reason = "window_closed"
            decision.referrer_status = "denied"
            decision.referrer_reason = "window_closed"
            return decision, used_sats
        if _restricted(conn, referred_id):
            decision.referred_status = "denied"
            decision.referred_reason = "account_restricted"
            decision.referrer_status = "denied"
            decision.referrer_reason = "account_restricted"
            return decision, used_sats
        if _shares_payout(conn, referred_id, referrer_id):
            decision.referred_status = "denied"
            decision.referred_reason = "self_referral"
            decision.referrer_status = "denied"
            decision.referrer_reason = "self_referral"
            return decision, used_sats
        if _address_used_by_other(conn, referred_id, ignore=referrer_id):
            decision.referred_status = "denied"
            decision.referred_reason = "payee_shared"
            decision.referrer_status = "denied"
            decision.referrer_reason = "payee_shared"
            return decision, used_sats

    previous_referred = row["referred_status"]
    referred_capped = row["referred_reason"] == "monthly_cap"
    if previous_referred in {"rewarded", "denied", "expired"}:
        decision.referred_status = str(previous_referred)
        decision.referred_reason = row["referred_reason"]
    else:
        referred_past = int(moment) > due and not referred_capped
        if not _terms_ok(conn, referred_id):
            decision.referred_status = "expired" if referred_past else "pending"
            decision.referred_reason = "referred_needs_terms"
        elif not _has_payout(conn, referred_id):
            decision.referred_status = "expired" if referred_past else "pending"
            decision.referred_reason = "referred_needs_payout"
        elif referred_past:
            decision.referred_status = "expired"
            decision.referred_reason = "window_closed"
        elif used_sats + reward_sats > int(config.REFERRAL_MONTHLY_CAP_SATS) or _queued_behind(conn, row, 0):
            decision.referred_status = "pending"
            decision.referred_reason = "monthly_cap"
        else:
            balance = _grant(
                conn, client_id=referred_id, referred_id=referred_id, role="referred", msat=msat, moment=moment
            )
            used_sats += reward_sats
            decision.referred_status = "rewarded"
            decision.referred_reason = None
            decision.notices.append(
                {"client_id": referred_id, "role": "referred", "msat": msat, "balance_msat": balance}
            )

    previous_referrer = row["referrer_status"]
    stored_due = row["referrer_due_until"]
    decision.referrer_due = None if stored_due is None else int(stored_due)
    referrer_capped = row["referrer_reason"] == "monthly_cap"
    if previous_referrer in {"rewarded", "denied", "expired"}:
        decision.referrer_status = str(previous_referrer)
        decision.referrer_reason = row["referrer_reason"]
        return decision, used_sats

    if decision.referrer_due is None and not referrer_capped:
        decision.referrer_due = due
    referrer_past = False if referrer_capped or decision.referrer_due is None else int(moment) > int(decision.referrer_due)
    if _restricted(conn, referrer_id):
        decision.referrer_status = "denied"
        decision.referrer_reason = "account_restricted"
        decision.referrer_due = None
        return decision, used_sats
    if _referrer_rewards_in_year(conn, referrer_id, moment) >= MAX_PER_YEAR:
        decision.referrer_status = "denied"
        decision.referrer_reason = "referrer_limit"
        decision.referrer_due = None
        return decision, used_sats
    if not _terms_ok(conn, referrer_id):
        decision.referrer_status = "expired" if referrer_past else "pending"
        decision.referrer_reason = "referrer_needs_terms"
        return decision, used_sats
    if not _has_live_unlock(conn, referrer_id) or not _has_payout(conn, referrer_id):
        decision.referrer_status = "expired" if referrer_past else "pending"
        decision.referrer_reason = "referrer_not_eligible"
        return decision, used_sats
    same_row_waiting = decision.referred_status == "pending" and decision.referred_reason == "monthly_cap"
    if referrer_past and not referrer_capped:
        decision.referrer_status = "expired"
        decision.referrer_reason = "window_closed"
        decision.referrer_due = None
        return decision, used_sats
    if (
        used_sats + reward_sats > int(config.REFERRAL_MONTHLY_CAP_SATS)
        or same_row_waiting
        or _queued_behind(conn, row, 1)
    ):
        decision.referrer_status = "pending"
        decision.referrer_reason = "monthly_cap"
        decision.referrer_due = None
        return decision, used_sats
    balance = _grant(conn, client_id=referrer_id, referred_id=referred_id, role="referrer", msat=msat, moment=moment)
    decision.referrer_status = "rewarded"
    decision.referrer_reason = None
    decision.referrer_due = None
    decision.notices.append({"client_id": referrer_id, "role": "referrer", "msat": msat, "balance_msat": balance})
    return decision, used_sats + reward_sats


def _write_decision(
    conn: sqlite3.Connection, referred_id: int, decision: _Decision, moment: int, next_check: int | None
) -> None:
    conn.execute(
        """
        UPDATE referrals SET
          referred_status = ?, referred_reason = ?,
          referrer_status = ?, referrer_reason = ?, referrer_due_until = ?,
          updated_at = ?, next_check_at = ?
        WHERE referred_client_id = ?
        """,
        (
            decision.referred_status,
            decision.referred_reason,
            decision.referrer_status,
            decision.referrer_reason,
            decision.referrer_due,
            int(moment),
            next_check,
            int(referred_id),
        ),
    )


def _lock_first_topup(conn: sqlite3.Connection, client_id: int) -> sqlite3.Row | None:
    row = conn.execute(
        "SELECT * FROM referrals WHERE referred_client_id = ?",
        (int(client_id),),
    ).fetchone()
    if row is None or row["first_topup_ref"]:
        return row
    topup = _earliest_paid(conn, int(client_id))
    if topup is None:
        return row
    moment = now()
    conn.execute(
        """
        UPDATE referrals SET
          first_topup_ref = ?, first_topup_at = ?, principal_sats = ?, reward_msat = ?, updated_at = ?
        WHERE referred_client_id = ? AND first_topup_ref IS NULL
        """,
        (
            str(topup["payment_hash"]),
            int(topup["at_time"]),
            int(topup["sats"]),
            _reward_sats(int(topup["sats"])) * 1000,
            moment,
            int(client_id),
        ),
    )
    return conn.execute(
        "SELECT * FROM referrals WHERE referred_client_id = ?",
        (int(client_id),),
    ).fetchone()


def _evaluate_locked(conn: sqlite3.Connection, client_id: int, *, only_if_new: bool) -> list[dict]:
    row = _lock_first_topup(conn, int(client_id))
    if row is None or not row["first_topup_ref"]:
        return []
    if only_if_new and row["referred_status"] is not None:
        return []
    if row["referred_status"] in {"rewarded", "denied", "expired"} and row["referrer_status"] in {
        "rewarded",
        "denied",
        "expired",
    }:
        return []
    moment = now()
    decision, _used = _decide(conn, row, moment=moment, used_sats=_month_used_sats(conn, moment))
    _write_decision(conn, int(client_id), decision, moment, _next_check(conn, row, decision, moment))
    return decision.notices


def _run_reward(client_id: int, *, only_if_new: bool) -> list[dict]:
    with db._connect(config.DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        notices = _evaluate_locked(conn, int(client_id), only_if_new=only_if_new)
        conn.execute("COMMIT")
    return notices


def on_paid_topup(client_id: int, topup_ref: str, principal_sats: int) -> None:
    """Credit a first paid top-up. Never raises into the top-up response."""
    del topup_ref, principal_sats
    if not config.REFERRALS:
        return
    try:
        notices = _run_reward(int(client_id), only_if_new=True)
        _send_notices(notices)
    except Exception as exc:
        log.warning("referral reward failed client=%s error=%s", int(client_id), type(exc).__name__)


def _send_notices(notices: list[dict]) -> None:
    if not notices:
        return
    try:
        with db._connect(config.DB_PATH) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for note in notices:
                _enqueue_notice(conn, note)
            conn.execute("COMMIT")
        from . import email_send, webhook_send

        email_send.notify()
        webhook_send.notify()
    except Exception as exc:
        log.warning("referral notice failed error=%s", type(exc).__name__)


def _enqueue_notice(conn: sqlite3.Connection, note: dict) -> None:
    from . import db_webhooks
    from .db_alert_email import _enqueue

    moment = now()
    row = conn.execute(
        "SELECT alert_email, alert_email_confirmed_at FROM clients WHERE id = ?",
        (int(note["client_id"]),),
    ).fetchone()
    if row is not None and row["alert_email"] and row["alert_email_confirmed_at"]:
        _enqueue(
            conn,
            client_id=int(note["client_id"]),
            kind="referral_rewarded",
            to_email=str(row["alert_email"]),
            params={"role": note["role"], "msat": int(note["msat"]), "balance_msat": int(note["balance_msat"])},
            now=moment,
        )
    db_webhooks.enqueue_delivery(
        conn,
        client_id=int(note["client_id"]),
        kind="referral.rewarded",
        data={"role": note["role"], "msat": int(note["msat"]), "balance_msat": int(note["balance_msat"])},
        now=moment,
    )


def _keyset(sql: str, args: tuple, limit: int) -> list[tuple[int, int]]:
    """Rows of (sort key, referred_client_id), in the query's order."""
    if limit < 1:
        return []
    with db._connect(config.DB_PATH) as conn:
        rows = conn.execute(sql, (*args, int(limit))).fetchall()
    return [(int(row[0]), int(row[1])) for row in rows]


def _walk_keyset(first_sql: str, next_sql: str, args: tuple, cursor) -> list[int]:
    """Every matching id, in batches. ``cursor`` builds the next page's leading parameters from the last row."""
    found: list[int] = []
    batch = _keyset(first_sql, args, int(SWEEP_BATCH))
    while batch:
        found.extend(client_id for _sort, client_id in batch)
        if len(batch) < int(SWEEP_BATCH):
            break
        batch = _keyset(next_sql, (*cursor(batch[-1]), *args), int(SWEEP_BATCH))
    return found


# Per database: the first sweep_once is a full pass, then only due rows until 24 hours pass.
_SWEEP_STATE: dict[str, object] = {"db": None, "full_at": 0, "watermark": None}

# Due rows only. The partial index serves this; a tick with nothing due reads no referral backlog.
DUE_SQL = """
SELECT referred_client_id FROM referrals
WHERE next_check_at <= ?
ORDER BY COALESCE(first_topup_at, 0), referred_client_id
LIMIT ?
"""

def _bind_sweep_state() -> None:
    if _SWEEP_STATE["db"] != config.DB_PATH:
        _SWEEP_STATE["db"] = config.DB_PATH
        _SWEEP_STATE["full_at"] = 0
        _SWEEP_STATE["watermark"] = None


def _watermark_clients() -> list[int]:
    """Unlinked referrals whose first paid top-up settled after the mark.

    The mark is ``(settled_at, id)``. It is rebuilt at startup, then advanced over every
    settled row examined, including top-ups that are not referrals. Each tick looks again
    at the previous second, so a lower id that settles in a second already scanned is not
    missed. Crediting the same top-up twice does not write a second ledger row.
    """
    _bind_sweep_state()
    with db._connect(config.DB_PATH) as conn:
        if _SWEEP_STATE["watermark"] is None:
            row = conn.execute(
                """
                SELECT settled_at, id FROM topups
                WHERE status = 'settled' AND settled_at IS NOT NULL AND (
                  (COALESCE(rail, '') != 'x402' AND (network IS NULL OR network = ''))
                  OR network = 'eip155:8453'
                )
                  AND client_id NOT IN (
                    SELECT referred_client_id FROM referrals
                    WHERE first_topup_ref IS NULL
                      AND COALESCE(referred_status, '') != 'expired'
                  )
                ORDER BY settled_at DESC, id DESC
                LIMIT 1
                """
            ).fetchone()
            if row is None or row["settled_at"] is None:
                _SWEEP_STATE["watermark"] = (0, 0)
            else:
                _SWEEP_STATE["watermark"] = (int(row["settled_at"]), int(row["id"]))
        settled_at, _topup_id = _SWEEP_STATE["watermark"]
        # One second back. A lower id can settle in a second whose higher id was already scanned.
        floor = max(0, int(settled_at) - 1)
        rows = conn.execute(
            """
            SELECT t.id, t.settled_at, t.client_id, r.referred_client_id
            FROM topups t
            LEFT JOIN referrals r
              ON r.referred_client_id = t.client_id
             AND r.first_topup_ref IS NULL
             AND COALESCE(r.referred_status, '') != 'expired'
            WHERE t.status = 'settled' AND t.settled_at IS NOT NULL AND (
              (COALESCE(t.rail, '') != 'x402' AND (t.network IS NULL OR t.network = ''))
              OR t.network = 'eip155:8453'
            )
              AND t.settled_at >= ?
            ORDER BY t.settled_at, t.id
            """,
            (floor,),
        ).fetchall()
    if rows:
        last = rows[-1]
        _SWEEP_STATE["watermark"] = (int(last["settled_at"]), int(last["id"]))
    return [int(row["client_id"]) for row in rows if row["referred_client_id"] is not None]


def _due_ids(moment: int, limit: int) -> list[int]:
    """Rows whose next check is due. Final rows are not read. Missing checks wait for the full pass."""
    with db._connect(config.DB_PATH) as conn:
        rows = conn.execute(DUE_SQL, (int(moment), int(limit))).fetchall()
    return [int(row[0]) for row in rows]


def _non_final_ids() -> list[int]:
    """Every open row, including a 0.21.0 row whose next check is still missing. Once a day."""
    with db._connect(config.DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT referred_client_id FROM referrals
            WHERE (first_topup_ref IS NULL AND COALESCE(referred_status, '') != 'expired')
               OR (
                 first_topup_ref IS NOT NULL AND (
                   COALESCE(referred_status, '') NOT IN ('rewarded', 'denied', 'expired')
                   OR COALESCE(referrer_status, '') NOT IN ('rewarded', 'denied', 'expired')
                 )
               )
            ORDER BY COALESCE(first_topup_at, 0), referred_client_id
            """
        ).fetchall()
    return [int(row[0]) for row in rows]


def _schedule_unfunded(client_id: int) -> bool:
    """Set the expiry moment, or expire the row when that moment has passed. True when it expired."""
    moment = now()
    with db._connect(config.DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT r.first_topup_ref, r.referred_status, c.created_at
            FROM referrals r JOIN clients c ON c.id = r.referred_client_id
            WHERE r.referred_client_id = ?
            """,
            (int(client_id),),
        ).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            return False
        if not row["first_topup_ref"] and row["referred_status"] == "expired":
            conn.execute(
                "UPDATE referrals SET next_check_at = NULL WHERE referred_client_id = ?",
                (int(client_id),),
            )
            conn.execute("COMMIT")
            return False
        if row["first_topup_ref"]:
            conn.execute("ROLLBACK")
            return False
        due = int(row["created_at"]) + _WINDOW_SECONDS
        if moment > due:
            conn.execute("ROLLBACK")
            return _expire_unfunded(client_id)
        conn.execute(
            "UPDATE referrals SET next_check_at = ? WHERE referred_client_id = ?",
            (due, int(client_id)),
        )
        conn.execute("COMMIT")
    return False


def touch(client_id: int) -> None:
    """Make this account's open referral rows due on the next tick. One indexed update, after the caller's commit."""
    if not config.REFERRALS:
        return
    moment = now()
    with db._connect(config.DB_PATH) as conn:
        open_rows = conn.execute(
            """
            SELECT referred_client_id FROM referrals
            WHERE (referred_client_id = ? OR referrer_client_id = ?)
              AND (
                (first_topup_ref IS NULL AND COALESCE(referred_status, '') != 'expired')
                OR (
                  first_topup_ref IS NOT NULL AND (
                    COALESCE(referred_status, '') NOT IN ('rewarded', 'denied', 'expired')
                    OR COALESCE(referrer_status, '') NOT IN ('rewarded', 'denied', 'expired')
                  )
                )
              )
            """,
            (int(client_id), int(client_id)),
        ).fetchall()
        if not open_rows:
            return
        conn.execute(
            """
            UPDATE referrals SET next_check_at = ?
            WHERE (referred_client_id = ? OR referrer_client_id = ?)
              AND (
                (first_topup_ref IS NULL AND COALESCE(referred_status, '') != 'expired')
                OR (
                  first_topup_ref IS NOT NULL AND (
                    COALESCE(referred_status, '') NOT IN ('rewarded', 'denied', 'expired')
                    OR COALESCE(referrer_status, '') NOT IN ('rewarded', 'denied', 'expired')
                  )
                )
              )
            """,
            (int(moment), int(client_id), int(client_id)),
        )


def sweep_once() -> dict:
    """One tick. Due rows only, except a full pass at startup and every 24 hours."""
    if not config.REFERRALS:
        return {"credited": 0, "expired": 0}
    _bind_sweep_state()
    moment = now()
    full = int(_SWEEP_STATE["full_at"]) == 0 or moment - int(_SWEEP_STATE["full_at"]) >= FULL_PASS_SECONDS
    if full:
        _SWEEP_STATE["full_at"] = moment
        chosen = _non_final_ids()
    else:
        chosen = _due_ids(moment, SWEEP_TICK_ROWS)
    from_watermark = set(_watermark_clients())
    for client_id in from_watermark:
        if client_id not in chosen:
            chosen.append(client_id)
    if not full:
        chosen = chosen[:SWEEP_TICK_ROWS]
    credited = 0
    expired = 0
    for client_id in chosen:
        try:
            with db._connect(config.DB_PATH) as conn:
                funded = conn.execute(
                    "SELECT first_topup_ref, referred_status, referrer_status FROM referrals WHERE referred_client_id = ?",
                    (int(client_id),),
                ).fetchone()
            if funded is None:
                continue
            if client_id not in from_watermark and not funded["first_topup_ref"]:
                if _schedule_unfunded(client_id):
                    expired += 1
                continue
            before = (funded["referred_status"], funded["referrer_status"])
            notices = _run_reward(client_id, only_if_new=False)
            after = _statuses(client_id)
        except Exception as exc:
            log.warning("referral sweep row failed client=%s error=%s", client_id, type(exc).__name__)
            continue
        if notices:
            credited += len(notices)
            _send_notices(notices)
        if _became_expired(before, after):
            expired += 1
    if credited or expired:
        log.info("referral sweep credited=%s expired=%s", credited, expired)
    return {"credited": credited, "expired": expired}



def _statuses(client_id: int) -> tuple[str | None, str | None]:
    with db._connect(config.DB_PATH) as conn:
        row = conn.execute(
            "SELECT referred_status, referrer_status FROM referrals WHERE referred_client_id = ?",
            (int(client_id),),
        ).fetchone()
    if row is None:
        return None, None
    return row["referred_status"], row["referrer_status"]


def _became_expired(before: tuple[str | None, str | None], after: tuple[str | None, str | None]) -> bool:
    return (before[0] != "expired" and after[0] == "expired") or (before[1] != "expired" and after[1] == "expired")


def _expire_unfunded(client_id: int) -> bool:
    moment = now()
    with db._connect(config.DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """
            UPDATE referrals SET
              referred_status = 'expired', referred_reason = 'window_closed',
              referrer_status = 'expired', referrer_reason = 'window_closed',
              updated_at = ?, next_check_at = NULL
            WHERE referred_client_id = ? AND first_topup_ref IS NULL
              AND COALESCE(referred_status, '') != 'expired'
            """,
            (moment, int(client_id)),
        )
        changed = cur.rowcount == 1
        conn.execute("COMMIT")
    return changed


def loop(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            sweep_once()
        except Exception as exc:
            log.warning("referral sweep failed error=%s", type(exc).__name__)
        if stop.wait(SWEEP_INTERVAL_SECONDS):
            return


def _not_found_detail(code: object) -> str:
    if code_matches(code):
        return f"Referral code {code} was not found. Check the code and run the command again."
    return _NOT_FOUND_BARE


def _error(status: int, error: str, detail: str, fix: str) -> dict:
    return {"status": status, "ok": False, "error": error, "detail": detail, "fix": fix}


def _lookup_code(conn: sqlite3.Connection, code: str) -> sqlite3.Row | None:
    return conn.execute("SELECT client_id, code FROM referral_codes WHERE code = ?", (code,)).fetchone()


def _success_body(conn: sqlite3.Connection, client_id: int) -> dict:
    created = _created_at(conn, int(client_id)) or now()
    return {
        "ok": True,
        "referred_by_status": "attached",
        "first_topup_before": _utc_date(int(created) + _WINDOW_SECONDS),
    }


def attach_signup(client_id: int, raw: object) -> dict:
    """Attach during signup. Never an error status: a bad code still opens the account."""
    if not config.REFERRALS:
        return {"status": "disabled"}
    if not code_matches(raw):
        return {"status": "not_found", "fix": _FIX_USE}
    with db._connect(config.DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        owner = _lookup_code(conn, str(raw))
        if owner is None or int(owner["client_id"]) == int(client_id):
            conn.execute("ROLLBACK")
            return {"status": "not_found", "fix": _FIX_USE}
        if _shares_payout(conn, int(client_id), int(owner["client_id"])):
            conn.execute("ROLLBACK")
            return {"status": "not_found", "fix": _FIX_USE}
        moment = now()
        try:
            created = _created_at(conn, int(client_id)) or moment
            conn.execute(
                """
                INSERT INTO referrals(
                  referred_client_id, referrer_client_id, attached_at, attached_via, updated_at, next_check_at
                ) VALUES(?, ?, ?, 'signup', ?, ?)
                """,
                (int(client_id), int(owner["client_id"]), moment, moment, int(created) + _WINDOW_SECONDS),
            )
        except sqlite3.IntegrityError:
            conn.execute("ROLLBACK")
            return {"status": "not_found", "fix": _FIX_USE}
        conn.execute("COMMIT")
    return {"status": "attached"}


def attach_put(client_id: int, raw: object) -> dict:
    """PUT /v1/client/referral. Returns a body and an HTTP status."""
    if not config.REFERRALS:
        return _error(404, "referrals_disabled", "The referral program is not enabled on this Satsgate server.", "uvx satsgate status")
    with db._connect(config.DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        created = _created_at(conn, int(client_id))
        if created is None:
            conn.execute("ROLLBACK")
            return _error(404, "referrals_disabled", "The referral program is not enabled on this Satsgate server.", "uvx satsgate status")
        if created < program_start():
            conn.execute("ROLLBACK")
            return _error(
                409,
                "referral_account_predates_program",
                "This account was created before the referral program started on 2026-12-10, "
                "so it cannot be referred. It can still refer other accounts.",
                _FIX_STATUS,
            )
        existing = conn.execute(
            "SELECT referrer_client_id FROM referrals WHERE referred_client_id = ?",
            (int(client_id),),
        ).fetchone()
        if existing is not None:
            owner = None
            if code_matches(raw):
                owner = _lookup_code(conn, str(raw))
            if owner is not None and int(owner["client_id"]) == int(existing["referrer_client_id"]):
                body = _success_body(conn, int(client_id))
                conn.execute("COMMIT")
                return {"status": 200, **body}
            conn.execute("ROLLBACK")
            return _error(409, "referral_already_set", "This account already has a referral code. An account can have one.", _FIX_STATUS)
        if has_paid_topup(conn, int(client_id)):
            conn.execute("ROLLBACK")
            return _error(
                409,
                "referral_locked",
                "This account already made a paid top-up, so a referral code can no longer be added.",
                _FIX_STATUS,
            )
        if _window_closed(created, now()):
            conn.execute("ROLLBACK")
            return _error(
                409,
                "referral_window_closed",
                "Referral codes can be added only in the first 180 days after an account is created.",
                _FIX_STATUS,
            )
        if not code_matches(raw):
            conn.execute("ROLLBACK")
            return _error(404, "referral_not_found", _not_found_detail(raw), _FIX_USE)
        owner = _lookup_code(conn, str(raw))
        if owner is None:
            conn.execute("ROLLBACK")
            return _error(404, "referral_not_found", _not_found_detail(raw), _FIX_USE)
        if int(owner["client_id"]) == int(client_id) or _shares_payout(conn, int(client_id), int(owner["client_id"])):
            conn.execute("ROLLBACK")
            return _error(
                409,
                "referral_self",
                "You cannot use your own referral code, or one from an account that uses the same payout address.",
                _FIX_USE,
            )
        moment = now()
        conn.execute(
            """
            INSERT INTO referrals(
              referred_client_id, referrer_client_id, attached_at, attached_via, updated_at, next_check_at
            ) VALUES(?, ?, ?, 'put', ?, ?)
            """,
            (int(client_id), int(owner["client_id"]), moment, moment, int(created) + _WINDOW_SECONDS),
        )
        body = _success_body(conn, int(client_id))
        conn.execute("COMMIT")
    return {"status": 200, **body}


def _referred_by_status(conn: sqlite3.Connection, client_id: int) -> str | None:
    row = conn.execute(
        "SELECT referred_status, first_topup_ref, attached_at FROM referrals WHERE referred_client_id = ?",
        (int(client_id),),
    ).fetchone()
    if row is None:
        return None
    if row["referred_status"]:
        return str(row["referred_status"])
    created = _created_at(conn, int(client_id))
    if created is not None and _window_closed(created, now()):
        return "expired"
    if row["first_topup_ref"]:
        return "pending"
    return "attached"


def _reward_totals(conn: sqlite3.Connection, client_id: int) -> tuple[int, int]:
    row = conn.execute(
        """
        SELECT COUNT(*) AS n, COALESCE(SUM(delta_msat), 0) AS msat FROM ledger
        WHERE client_id = ? AND reason = 'referral_credit'
        """,
        (int(client_id),),
    ).fetchone()
    return int(row["n"]), int(row["msat"])


def summary(client_id: int) -> dict | None:
    """Block for GET /v1/client and GET /v1/balance. None when the program is off."""
    if not config.REFERRALS:
        return None
    code = code_for(int(client_id))
    if not code:
        return None
    with db._connect(config.DB_PATH) as conn:
        status = _referred_by_status(conn, int(client_id))
        count, msat = _reward_totals(conn, int(client_id))
    return {
        "code": code,
        "link": link_for(code),
        "install": install_for(code),
        "install_pip": install_pip_for(code),
        "install_pip_human": install_pip_human(code),
        "referred_by_status": status,
        "rewards_count": count,
        "rewarded_msat": msat,
    }


def _eligible(conn: sqlite3.Connection, client_id: int) -> tuple[bool, str | None]:
    if not _terms_ok(conn, int(client_id)):
        return False, "needs_terms"
    if not _has_live_unlock(conn, int(client_id)):
        return False, "needs_paid_live_unlock"
    if not _has_payout(conn, int(client_id)):
        return False, "needs_payout_address"
    if _restricted(conn, int(client_id)):
        return False, "account_restricted"
    if _referrer_rewards_in_year(conn, int(client_id), now()) >= MAX_PER_YEAR:
        return False, "limit_reached"
    return True, None


def _list_entry(row: sqlite3.Row, created_at: int | None) -> dict:
    since = _utc_date(int(row["attached_at"]))
    if not row["first_topup_ref"]:
        if created_at is not None and _window_closed(created_at, now()):
            return {"status": "expired", "reason": "window_closed", "since": since}
        return {"status": "waiting_first_topup", "since": since}
    status = str(row["referrer_status"] or "pending")
    if status == "rewarded":
        at_source = row["credited_at"] if row["credited_at"] is not None else row["updated_at"]
        return {"status": "rewarded", "rewarded_msat": int(row["reward_msat"] or 0), "at": _utc_date(int(at_source))}
    entry = {"status": status, "since": since}
    if row["referrer_reason"]:
        entry["reason"] = str(row["referrer_reason"])
    return entry


def _referred_counts(conn: sqlite3.Connection, client_id: int) -> dict[str, int]:
    """Status counts for every account this one referred. Same cases as ``_list_entry``."""
    moment = now()
    rows = conn.execute(
        """
        SELECT
          CASE
            WHEN r.first_topup_ref IS NULL AND c.created_at + ? < ? THEN 'expired'
            WHEN r.first_topup_ref IS NULL THEN 'waiting_first_topup'
            WHEN COALESCE(r.referrer_status, 'pending') = 'rewarded' THEN 'rewarded'
            ELSE COALESCE(r.referrer_status, 'pending')
          END AS status,
          COUNT(*) AS n
        FROM referrals r
        JOIN clients c ON c.id = r.referred_client_id
        WHERE r.referrer_client_id = ?
        GROUP BY 1
        """,
        (_WINDOW_SECONDS, int(moment), int(client_id)),
    ).fetchall()
    counts = {name: 0 for name in ("waiting_first_topup", "pending", "rewarded", "expired", "denied")}
    for row in rows:
        if row["status"] in counts:
            counts[str(row["status"])] = int(row["n"])
    return counts


def _referrer_rewarded_msat(conn: sqlite3.Connection, client_id: int) -> int:
    """Credit this account received as the referrer. Credit it received as the referred account is not included."""
    row = conn.execute(
        """
        SELECT COALESCE(SUM(delta_msat), 0) AS n FROM ledger
        WHERE client_id = ? AND reason = 'referral_credit' AND ref GLOB 'referral:*:referrer'
        """,
        (int(client_id),),
    ).fetchone()
    return int(row["n"])


def detail(client_id: int) -> dict:
    code = code_for(int(client_id))
    with db._connect(config.DB_PATH) as conn:
        eligible, reason = _eligible(conn, int(client_id))
        year = _referrer_rewards_in_year(conn, int(client_id), now())
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM referrals WHERE referrer_client_id = ?",
            (int(client_id),),
        ).fetchone()
        rows = conn.execute(
            """
            SELECT r.*, c.created_at AS referred_created,
              (
                SELECT created_at FROM ledger
                WHERE reason = 'referral_credit'
                  AND ref = 'referral:' || r.referred_client_id || ':referrer'
                LIMIT 1
              ) AS credited_at
            FROM referrals r
            JOIN clients c ON c.id = r.referred_client_id
            WHERE r.referrer_client_id = ?
            ORDER BY r.attached_at DESC
            LIMIT 100
            """,
            (int(client_id),),
        ).fetchall()
        counts = _referred_counts(conn, int(client_id))
        referrer_msat = _referrer_rewarded_msat(conn, int(client_id))
    body = {
        "ok": True,
        "code": code,
        "link": link_for(code or ""),
        "install": install_for(code or ""),
        "install_pip": install_pip_for(code or ""),
        "install_pip_human": install_pip_human(code or ""),
        "eligible_to_refer": eligible,
        "referred": [_list_entry(row, int(row["referred_created"])) for row in rows],
        "referred_total": int(total["n"]),
        "referred_counts": counts,
        "referrer_rewarded_msat": referrer_msat,
        "rewards_last_365_days": year,
        "terms_url": _TERMS_URL,
    }
    if not eligible and reason:
        body["eligible_reason"] = reason
    return body
