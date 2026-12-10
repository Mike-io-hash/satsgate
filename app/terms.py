"""Account-level acceptance of the current terms, and whether an account may charge buyers.

Off unless both SATSGATE_TERMS_VERSION (the effective date) and SATSGATE_TERMS_GRACE_UNTIL are set.
When on:

- An account opened before the effective date (00:00 UTC) may keep charging through the end of
  the grace date (UTC) without accepting. After that, charging pauses until it accepts.
- An account opened on or after the effective date cannot charge, in live or test mode, until it accepts.
- Acceptance is one row per account and version in ``terms_acceptances``. Rows are only added.
  Accepting also stamps the account's sites, so the hosted gate never asks twice.

Only new charges stop: issuing a 402 challenge and x402 verify/settle (no money has moved yet).
A buyer who already paid a Lightning invoice still gets the unlock.
"""

from __future__ import annotations

import datetime as _dt
import time

from fastapi.responses import JSONResponse

from . import config
from . import db

DEFAULT_TERMS_URL = "https://satsgate.org/terms"
VIA = frozenset({"init", "try", "status", "connect", "api", "site"})
_NO_STORE = {"Cache-Control": "no-store"}


class TermsError(ValueError):
    """The caller sent a version that is not the current one."""


def enabled() -> bool:
    return bool(config.TERMS_VERSION and config.TERMS_GRACE_UNTIL)


def terms_url() -> str:
    return config.TERMS_URL or DEFAULT_TERMS_URL


def _day_start(value: str) -> int | None:
    day = config._terms_day(value)
    if day is None:
        return None
    return int(_dt.datetime(day.year, day.month, day.day, tzinfo=_dt.timezone.utc).timestamp())


def baseline_version() -> str:
    """The date 'existing account' and the grace gap are measured from."""
    return config.TERMS_MIN_VERSION or config.TERMS_VERSION


def effective_start() -> int | None:
    return _day_start(baseline_version())


def satisfies(version: object) -> bool:
    """An acceptance that lets the account charge. Exact version when no minimum is set."""
    if not isinstance(version, str) or not version:
        return False
    if config.TERMS_MIN_VERSION:
        return version >= config.TERMS_MIN_VERSION
    return version == config.TERMS_VERSION


def site_terms_ok(stored: object) -> bool:
    """True when a site's stamped version is enough to approve or activate it."""
    if not config.TERMS_MIN_VERSION:
        return stored == config.TERMS_VERSION
    return satisfies(stored)


def _acceptance_rows(client_id: int) -> list:
    with db._connect(config.DB_PATH) as conn:
        return conn.execute(
            "SELECT terms_version, accepted_at FROM terms_acceptances WHERE client_id = ? ORDER BY terms_version",
            (int(client_id),),
        ).fetchall()


def charging_acceptance(client_id: int) -> tuple[str | None, int | None]:
    """The accepted version that counts, and when it was accepted. Latest version wins."""
    best: tuple[str, int] | None = None
    for row in _acceptance_rows(client_id):
        if not satisfies(row["terms_version"]):
            continue
        when = int(row["accepted_at"])
        if best is None or str(row["terms_version"]) > best[0]:
            best = (str(row["terms_version"]), when)
    if best is None:
        return None, None
    return best


def has_acceptance_at_least(client_id: int, minimum: str) -> bool:
    return any(isinstance(row["terms_version"], str) and row["terms_version"] >= minimum for row in _acceptance_rows(client_id))


def accepted_current(client_id: int) -> bool:
    return any(row["terms_version"] == config.TERMS_VERSION for row in _acceptance_rows(client_id))


def acceptable_submission(version: object, client_id: int) -> bool:
    """A version this account may accept now: the current one, or the minimum if the account predates it."""
    if not config.TERMS_VERSION or not isinstance(version, str):
        return False
    if version == config.TERMS_VERSION:
        return True
    if not config.TERMS_MIN_VERSION or version != config.TERMS_MIN_VERSION:
        return False
    created = _created_at(client_id)
    start = _day_start(config.TERMS_VERSION)
    if created is None or start is None:
        return False
    return created < start


def grace_end() -> int | None:
    """First second after the grace date (UTC). Charging is allowed while now < grace_end()."""
    start = _day_start(config.TERMS_GRACE_UNTIL)
    return None if start is None else start + 86400


def _accept_hint() -> str:
    version = config.TERMS_VERSION
    return (
        f'Run satsgate status --accept-terms, or POST /v1/client/terms with {{"accept_terms": "{version}"}}. '
        f"See {terms_url()}"
    )


def next_step_text(kind: str) -> str | None:
    version = config.TERMS_VERSION
    if kind == "new":
        return f"This account cannot charge buyers until you accept the Satsgate terms (version {version}). {_accept_hint()}"
    if kind == "grace":
        return (
            f"Accept the Satsgate terms (version {version}) by the end of {config.TERMS_GRACE_UNTIL} UTC "
            f"to keep charging. {_accept_hint()}"
        )
    if kind == "paused":
        return (
            f"Charging is paused until you accept the Satsgate terms (version {version}). "
            f"It turns back on as soon as you accept. {_accept_hint()}"
        )
    return None


def accepted_at(client_id: int) -> int | None:
    """When the account accepted a version that lets it charge. None if it has not."""
    _version, when = charging_acceptance(client_id)
    return when


def accepted_version(client_id: int) -> str | None:
    version, _when = charging_acceptance(client_id)
    return version


def _created_at(client_id: int) -> int | None:
    with db._connect(config.DB_PATH) as conn:
        row = conn.execute("SELECT created_at FROM clients WHERE id = ?", (int(client_id),)).fetchone()
    return None if row is None else int(row["created_at"])


def standing(client_id: int, now: int | None = None) -> dict:
    """Public account fields. All null when acceptance is not enforced on this server."""
    if not enabled():
        return {
            "terms_version": None,
            "terms_accepted": None,
            "terms_accepted_at": None,
            "terms_grace_until": None,
            "terms_can_charge": True,
            "terms_next_step": None,
        }
    clock = int(time.time()) if now is None else int(now)
    version, when = charging_acceptance(client_id)
    start = effective_start()
    created = _created_at(client_id)
    existing = start is not None and created is not None and created < start
    end = grace_end()
    if when is not None:
        kind, can_charge = "accepted", True
    elif existing and end is not None and clock < end:
        kind, can_charge = "grace", True
    elif existing:
        kind, can_charge = "paused", False
    else:
        kind, can_charge = "new", False
    # An account that accepted a version which still counts sees that version.
    # An account with no acceptance sees the version a new acceptance would record.
    shown = version if version is not None else config.TERMS_VERSION
    body = {
        "terms_version": shown,
        "terms_accepted": when is not None,
        "terms_accepted_at": when,
        "terms_grace_until": config.TERMS_GRACE_UNTIL if existing and when is None else None,
        "terms_can_charge": can_charge,
        "terms_next_step": next_step_text(kind),
    }
    if config.TERMS_MIN_VERSION:
        from .referrals import REFERRAL_TERMS_VERSION

        body["terms_current_version"] = config.TERMS_VERSION
        body["terms_current_accepted"] = accepted_current(client_id)
        body["referral_needs_terms"] = not has_acceptance_at_least(client_id, REFERRAL_TERMS_VERSION)
    return body


def can_charge(client_id: int, now: int | None = None) -> bool:
    return bool(standing(client_id, now)["terms_can_charge"])


def seller_refusal(client_id: int) -> JSONResponse | None:
    """403 for the seller's own server (proxy, SDK, protect). Proxies show their buyer a 502."""
    state = standing(client_id)
    if state["terms_can_charge"]:
        return None
    return JSONResponse(
        status_code=403,
        content={
            "ok": False,
            "error": "terms_not_accepted",
            "detail": state["terms_next_step"],
            "hint": state["terms_next_step"],
            "terms_version": config.TERMS_VERSION,
            "terms_url": terms_url(),
        },
        headers=_NO_STORE,
    )


def gate_refusal(client_id: int) -> JSONResponse | None:
    """Hosted gate: the same neutral 503 as a paused account. The gate shows its buyer a 502."""
    if can_charge(client_id):
        return None
    from . import payee_flags

    return JSONResponse(status_code=503, content={"ok": False, "error": payee_flags.BUYER_PAUSED_ERROR}, headers=_NO_STORE)


def record(client_id: int, version: str | None, *, via: str, now: int | None = None) -> int:
    """Record acceptance of the current version. Idempotent. Returns the first acceptance time.

    Also stamps the account's sites with that version, then lets a pending site go live if it can.
    """
    if via not in VIA:
        raise ValueError("bad_via")
    if not acceptable_submission(version, client_id):
        raise TermsError("terms_version_mismatch")
    assert isinstance(version, str)
    clock = int(time.time()) if now is None else int(now)
    with db._connect(config.DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT OR IGNORE INTO terms_acceptances (client_id, terms_version, accepted_at, via) VALUES (?, ?, ?, ?)",
            (int(client_id), version, clock, via),
        )
        row = conn.execute(
            "SELECT accepted_at FROM terms_acceptances WHERE client_id = ? AND terms_version = ?",
            (int(client_id), version),
        ).fetchone()
        when = int(row["accepted_at"])
        conn.execute(
            """
            UPDATE sites SET terms_version = ?, terms_accepted_at = ?
            WHERE client_id = ? AND (terms_version IS NULL OR terms_version != ?)
            """,
            (version, when, int(client_id), version),
        )
        pending = [
            str(r["slug"])
            for r in conn.execute(
                "SELECT slug FROM sites WHERE client_id = ? AND status = 'pending'", (int(client_id),)
            ).fetchall()
        ]
        conn.execute("COMMIT")
    from . import db_sites, referrals

    referrals.touch(int(client_id))

    for slug in pending:
        db_sites.maybe_auto_approve(config.DB_PATH, slug=slug)
    return when


def mismatch_response() -> JSONResponse:
    version = config.TERMS_VERSION or None
    detail = (
        f'Send the current terms version: {{"accept_terms": "{version}"}}. See {terms_url()}'
        if version
        else "This server does not ask for terms acceptance."
    )
    return JSONResponse(
        status_code=400,
        content={
            "ok": False,
            "error": "terms_version_mismatch",
            "detail": detail,
            "terms_version": version,
            "terms_url": terms_url() if version else None,
        },
    )


def compliance(now: int | None = None) -> dict:
    """For GET /v1/admin/compliance. Counts only."""
    if not config.TERMS_VERSION:
        return {"terms_version": None, "terms_grace_until": None, "terms_grace_days_left": None, "terms_accounts_pending": None}
    with db._connect(config.DB_PATH) as conn:
        if config.TERMS_MIN_VERSION:
            row = conn.execute(
                """
                SELECT COUNT(*) AS n FROM clients
                WHERE id NOT IN (
                  SELECT client_id FROM terms_acceptances WHERE terms_version >= ?
                )
                """,
                (config.TERMS_MIN_VERSION,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT COUNT(*) AS n FROM clients
                WHERE id NOT IN (SELECT client_id FROM terms_acceptances WHERE terms_version = ?)
                """,
                (config.TERMS_VERSION,),
            ).fetchone()
    end = grace_end() if enabled() else None
    clock = int(time.time()) if now is None else int(now)
    days_left = None if end is None else max(0, -(-(end - clock) // 86400))
    return {
        "terms_version": config.TERMS_VERSION,
        "terms_grace_until": config.TERMS_GRACE_UNTIL or None,
        "terms_grace_days_left": days_left,
        "terms_accounts_pending": int(row["n"]),
    }
