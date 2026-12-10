from __future__ import annotations

import hmac
import time

from fastapi import APIRouter, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import config
from . import db
from . import db_admin
from . import db_sites
from .geoblock import status as geoblock_status
from .ofac import status as ofac_status

# Operator routes stay callable when SATSGATE_ADMIN_TOKEN is set, but the
# public docs and OpenAPI document only the customer API in production.
router = APIRouter(include_in_schema=config.is_local_env())


def _require_admin(x_admin_token: str | None):
    """Return a JSONResponse if unauthorized, else None."""

    if not config.ADMIN_TOKEN:
        # Disabled by default.
        return JSONResponse(status_code=404, content={"ok": False, "error": "not_found"})

    if not x_admin_token or not hmac.compare_digest(x_admin_token, config.ADMIN_TOKEN):
        return JSONResponse(status_code=401, content={"ok": False, "error": "unauthorized"})

    return None


@router.get("/v1/admin/overview")
def v1_admin_overview(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    since_hours: int = 24,
):
    """Operator-only overview.

    Protected by `SATSGATE_ADMIN_TOKEN` + `X-Admin-Token`.
    """

    err = _require_admin(x_admin_token)
    if err:
        return err

    since_hours = max(1, min(int(since_hours), 24 * 30))
    since_ts = int(time.time()) - (since_hours * 3600)

    overview = db_admin.operator_overview(config.DB_PATH, since_ts=since_ts)

    return {
        "ok": True,
        "window_hours": since_hours,
        "overview": overview,
    }


@router.get("/v1/admin/sites")
def v1_admin_sites(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    status: str | None = None,
    limit: int = 50,
):
    """Operator list. Includes the owner id and origin. Does not include the HMAC secret."""
    err = _require_admin(x_admin_token)
    if err:
        return err
    try:
        sites = db_sites.admin_list_sites(config.DB_PATH, status=status, limit=int(limit))
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
    return {"ok": True, "sites": sites}


@router.post("/v1/admin/sites/{slug}/approve")
def v1_admin_sites_approve(
    slug: str,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
):
    err = _require_admin(x_admin_token)
    if err:
        return err
    site = db_sites.admin_set_status(config.DB_PATH, slug=slug, status="approved")
    if site is None:
        return JSONResponse(status_code=404, content={"ok": False, "error": "site_not_found"})
    return {"ok": True, "site": site}


@router.post("/v1/admin/sites/{slug}/disable")
def v1_admin_sites_disable(
    slug: str,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
):
    err = _require_admin(x_admin_token)
    if err:
        return err
    site = db_sites.admin_set_status(config.DB_PATH, slug=slug, status="disabled")
    if site is None:
        return JSONResponse(status_code=404, content={"ok": False, "error": "site_not_found"})
    return {"ok": True, "site": site}


@router.get("/v1/admin/x402")
def v1_admin_x402(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")):
    """Whether Base mainnet USDC is on, and whether CDP last advertised exact.

    For a server watchdog. The JSON is a fixed set of keys. It does not include
    credentials. Unauthenticated /v1 rate limits still apply. Call at most once a minute.
    """
    err = _require_admin(x_admin_token)
    if err:
        return err
    from . import x402_cdp_status

    return x402_cdp_status.snapshot()


@router.get("/v1/admin/compliance")
def v1_admin_compliance(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")):
    """OFAC list, geoblock database and Tor list status, region-block counts, and terms acceptance. No addresses and no secrets."""
    err = _require_admin(x_admin_token)
    if err:
        return err
    body = {"ok": True, "version": config.APP_VERSION}
    body.update(ofac_status())
    body.update(geoblock_status())
    from . import payee_flags

    # For monitoring: accounts whose paid service is paused by the payout-address mark.
    body["payee_flagged_accounts"] = payee_flags.flagged_count()
    from . import region_block, tor_exits

    # For monitoring: Tor list freshness and region-block refusals in the last 24 hours.
    body.update(tor_exits.status())
    body.update(region_block.counts())
    from . import terms

    # For monitoring: accounts that have not accepted the current terms, and days left of the grace period.
    body.update(terms.compliance())
    return body


class SuspendIn(BaseModel):
    reason: str = Field(default="", max_length=200)


@router.post("/v1/admin/clients/{client_id}/suspend")
def v1_admin_suspend(
    client_id: int,
    body: SuspendIn,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
):
    err = _require_admin(x_admin_token)
    if err:
        return err
    if not db.suspend_client(config.DB_PATH, client_id=int(client_id), reason=body.reason):
        return JSONResponse(status_code=404, content={"ok": False, "error": "client_not_found"})
    return {"ok": True, "client_id": int(client_id), "suspended": True}


class RefundIn(BaseModel):
    msat: int = Field(..., ge=1)
    reason: str = Field(..., min_length=1, max_length=200)
    ref: str | None = Field(default=None, max_length=120)


@router.post("/v1/admin/clients/{client_id}/refund")
def v1_admin_refund(
    client_id: int,
    body: RefundIn,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
):
    """Credit prepaid balance. Does not send Lightning or USDC. The token is not logged."""
    err = _require_admin(x_admin_token)
    if err:
        return err
    if int(body.msat) > int(config.ADMIN_REFUND_MAX_MSAT):
        return JSONResponse(status_code=400, content={"ok": False, "error": "refund_too_large"})
    client = db.get_client_by_id(config.DB_PATH, int(client_id))
    if client is None:
        return JSONResponse(status_code=404, content={"ok": False, "error": "client_not_found"})
    if db.client_is_suspended(config.DB_PATH, client_id=int(client_id)):
        return JSONResponse(status_code=403, content={"ok": False, "error": "account_suspended"})
    from .refunds import credit_manual

    now = int(time.time())
    with db._connect(config.DB_PATH) as conn:
        flagged = conn.execute(
            "SELECT payee_flagged_at FROM clients WHERE id = ?",
            (int(client_id),),
        ).fetchone()
        if flagged is not None and flagged["payee_flagged_at"] is not None:
            return JSONResponse(status_code=403, content={"ok": False, "error": "payee_flagged"})
        conn.execute("BEGIN IMMEDIATE")
        balance = credit_manual(
            conn,
            client_id=int(client_id),
            msat=int(body.msat),
            reason=body.reason,
            ref=body.ref,
            now=now,
        )
        conn.execute("COMMIT")
    return {"ok": True, "client_id": int(client_id), "balance_msat": balance, "msat": int(body.msat)}


@router.post("/v1/admin/clients/{client_id}/unsuspend")
def v1_admin_unsuspend(
    client_id: int,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
):
    err = _require_admin(x_admin_token)
    if err:
        return err
    if not db.unsuspend_client(config.DB_PATH, client_id=int(client_id)):
        return JSONResponse(status_code=404, content={"ok": False, "error": "client_not_found"})
    from . import referrals

    referrals.touch(int(client_id))
    return {"ok": True, "client_id": int(client_id), "suspended": False}


_STILL_LISTED_HINT = (
    "A recorded flagging address of this account is on the local OFAC list. Nothing changed. "
    "It can be cleared after every recorded flagging address has left the list."
)
_ORIGIN_UNKNOWN_HINT = (
    "No flagging address is recorded for this account, so it cannot be checked against the local "
    "OFAC list. Nothing changed."
)
_LIST_UNAVAILABLE_HINT = (
    "The local OFAC list is missing or unreadable, so this address cannot be checked. Nothing changed. "
    "Restore the list file (GET /v1/admin/compliance shows ofac_list) and try again."
)


class PayeeFlagReasonIn(BaseModel):
    reason: str = Field(..., min_length=1, max_length=200)


@router.get("/v1/admin/payee-flags")
def v1_admin_payee_flags(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")):
    """Flagged accounts, blocked payout addresses, and the last 100 audit events.

    Addresses are shortened. No full address is returned.
    """
    err = _require_admin(x_admin_token)
    if err:
        return err
    from . import payee_flags

    return payee_flags.admin_list()


@router.post("/v1/admin/clients/{client_id}/payee-flag/clear")
def v1_admin_payee_flag_clear(
    client_id: int,
    body: PayeeFlagReasonIn,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
):
    """Lift the account mark. Does not turn USDC on. A reason is required and audited."""
    err = _require_admin(x_admin_token)
    if err:
        return err
    from . import payee_flags

    reason = body.reason.strip()
    if not reason:
        return JSONResponse(status_code=400, content={"ok": False, "error": "reason_required"})
    result = payee_flags.admin_unflag(int(client_id), reason=reason)
    if result == "not_found":
        return JSONResponse(status_code=404, content={"ok": False, "error": "client_not_found"})
    if result == "not_flagged":
        return JSONResponse(status_code=409, content={"ok": False, "error": "not_flagged"})
    if result == "address_still_listed":
        return JSONResponse(status_code=409, content={"ok": False, "error": "address_still_listed", "hint": _STILL_LISTED_HINT})
    if result == "list_unavailable":
        return JSONResponse(status_code=503, content={"ok": False, "error": "ofac_list_unavailable", "hint": _LIST_UNAVAILABLE_HINT})
    if result == "origin_unknown":
        return JSONResponse(status_code=409, content={"ok": False, "error": "origin_address_unknown", "hint": _ORIGIN_UNKNOWN_HINT})
    return {"ok": True, "client_id": int(client_id), "payee_flagged": False}


@router.post("/v1/admin/payee-blocked-addresses/{blocked_id}/unblock")
def v1_admin_payee_blocked_unblock(
    blocked_id: int,
    body: PayeeFlagReasonIn,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
):
    """Let one blocked address be connected again for its account. Audited."""
    err = _require_admin(x_admin_token)
    if err:
        return err
    from . import payee_flags

    reason = body.reason.strip()
    if not reason:
        return JSONResponse(status_code=400, content={"ok": False, "error": "reason_required"})
    result = payee_flags.admin_unblock(int(blocked_id), reason=reason)
    if result == "not_found":
        return JSONResponse(status_code=404, content={"ok": False, "error": "blocked_address_not_found"})
    if result == "already_unblocked":
        return JSONResponse(status_code=409, content={"ok": False, "error": "already_unblocked"})
    if result == "address_still_listed":
        return JSONResponse(status_code=409, content={"ok": False, "error": "address_still_listed", "hint": _STILL_LISTED_HINT})
    if result == "list_unavailable":
        return JSONResponse(status_code=503, content={"ok": False, "error": "ofac_list_unavailable", "hint": _LIST_UNAVAILABLE_HINT})
    if result == "origin_unknown":
        return JSONResponse(status_code=409, content={"ok": False, "error": "origin_address_unknown", "hint": _ORIGIN_UNKNOWN_HINT})
    return {"ok": True, "id": int(blocked_id), "unblocked": True}
