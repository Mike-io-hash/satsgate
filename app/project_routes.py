"""Project HTTP routes. Included from the main app."""

from __future__ import annotations

import math
import time
from collections import OrderedDict

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import config, db, db_keys, terms as terms_mod
from .db_projects import (
    NOT_FOUND_DETAIL,
    NOT_FOUND_FIX,
    PayeeConflict,
    ProjectError,
    begin_project_evm_challenge,
    create_project,
    create_project_connect_link,
    delete_project,
    get_project,
    list_projects,
    normalize_project_name,
    rename_project,
    resolve_project_payee,
    rotate_project_key,
    set_project_lightning,
    verify_project_evm,
)
from .invoices import InvoiceValidationError
from .quota import free_remaining, period_utc, reset_displays
from .ssrf import SSRFError
from .wallet_lnaddr import LnurlError

router = APIRouter()

_PAYEE_CHECK_CACHE: OrderedDict[str, dict] = OrderedDict()
_PAYEE_CHECK_CACHE_MAX = 1024


class ProjectCreateIn(BaseModel):
    model_config = {"extra": "forbid"}
    name: str
    payee_lightning_address: str | None = None


class ProjectRenameIn(BaseModel):
    model_config = {"extra": "forbid"}
    name: str


class ProjectLightningIn(BaseModel):
    model_config = {"extra": "forbid"}
    payee_lightning_address: str | None = None


class ProjectEvmIn(BaseModel):
    model_config = {"extra": "forbid"}
    address: str = Field(..., min_length=42, max_length=42)


class PayeeCheckIn(BaseModel):
    model_config = {"extra": "forbid"}
    lightning_address: str | None = None


def _core():
    from . import main as core

    return core


def _account(x_api_key: str | None):
    client = _core()._account_client(x_api_key)
    return client


def _error(exc: ProjectError) -> JSONResponse:
    headers = {}
    retry = exc.extra.get("retry_after_seconds")
    if retry:
        headers["Retry-After"] = str(int(retry))
    return JSONResponse(status_code=exc.status, content=exc.body(), headers=headers)


def _not_found() -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content={
            "ok": False,
            "error": "project_not_found",
            "detail": NOT_FOUND_DETAIL,
            "fix": NOT_FOUND_FIX,
        },
    )


def _standing(client) -> JSONResponse | None:
    return _core()._project_standing(client)


def _quota(client_id: int) -> dict:
    now = int(time.time())
    with db._connect(config.DB_PATH) as conn:
        remaining = free_remaining(conn, int(client_id), now)
        from .quota import bucket_id_for, period_utc as period_for

        bucket = bucket_id_for(conn, int(client_id))
        row = conn.execute(
            "SELECT used_unlocks FROM quota_buckets WHERE bucket_id = ? AND period_utc = ?",
            (bucket, period_for(now)),
        ).fetchone()
    used = 0 if row is None else int(row["used_unlocks"])
    resets, local = reset_displays(now)
    return {
        "period_utc": period_utc(now),
        "free_quota": int(config.FREE_QUOTA),
        "free_used": used,
        "free_remaining": remaining,
        "resets_at_utc": resets,
        "resets_at_local": local,
    }


def _project_status(client, project: dict) -> dict:
    with db._connect(config.DB_PATH) as conn:
        row = conn.execute(
            "SELECT payee_flagged_at, suspended_at FROM clients WHERE id = ?",
            (int(client.id),),
        ).fetchone()
    flagged = row is not None and row["payee_flagged_at"] is not None
    suspended = row is not None and row["suspended_at"] is not None
    return {
        "ok": True,
        "project": project,
        "quota": _quota(client.id),
        "suspended": suspended,
        "payee_flagged": flagged,
        "terms_url": config.TERMS_URL or None,
        **terms_mod.standing(client.id),
    }


@router.post("/v1/projects")
def v1_projects_create(
    body: ProjectCreateIn,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Create a project and its first project API key. Account key or machine key."""
    client = _account(x_api_key)
    if isinstance(client, JSONResponse):
        return client
    blocked = _core()._geoblock_quote(request, "project_create", client.id)
    if blocked is not None:
        return blocked
    paused = _standing(client)
    if paused is not None:
        return paused
    try:
        normalize_project_name(body.name)
    except ProjectError as exc:
        return _error(exc)
    lightning = body.payee_lightning_address
    if lightning is not None and str(lightning).strip():
        if not _core()._looks_like_lightning_address(str(lightning).strip()):
            return JSONResponse(status_code=400, content={"ok": False, "error": "invalid_lightning_address"})
    else:
        lightning = None
    try:
        created = create_project(
            config.DB_PATH,
            client_id=client.id,
            name=body.name,
            payee_lightning_address=lightning,
        )
    except PayeeConflict:
        return _core()._payee_conflict()
    except ProjectError as exc:
        return _error(exc)
    return JSONResponse(
        status_code=201,
        content={"ok": True, **created},
    )


@router.get("/v1/projects")
def v1_projects_list(x_api_key: str | None = Header(default=None, alias="X-Api-Key")):
    """Active projects for this account, oldest first. Account key or machine key."""
    client = _account(x_api_key)
    if isinstance(client, JSONResponse):
        return client
    return {"ok": True, "client_id": client.id, "projects": list_projects(config.DB_PATH, client_id=client.id)}


@router.get("/v1/project")
def v1_project_self(x_api_key: str | None = Header(default=None, alias="X-Api-Key")):
    """This project key's own project. No account balance."""
    auth = _core()._authenticate(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    if auth.scope != db_keys.SCOPE_PROJECT:
        return _core()._insufficient_scope(auth.scope)
    project = get_project(config.DB_PATH, client_id=auth.client.id, name=auth.project_name or "")
    if project is None:
        return _not_found()
    return _project_status(auth.client, project)


@router.get("/v1/projects/{name}")
def v1_projects_get(name: str, x_api_key: str | None = Header(default=None, alias="X-Api-Key")):
    """One active project. A project key can read only its own project, without the balance."""
    auth = _core()._authenticate(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    if auth.scope == db_keys.SCOPE_PROJECT:
        if name.strip().lower() != (auth.project_name or ""):
            return _not_found()
    elif auth.scope not in db_keys.ACCOUNT_SCOPES:
        return _core()._insufficient_scope(auth.scope)
    project = get_project(config.DB_PATH, client_id=auth.client.id, name=name)
    if project is None:
        return _not_found()
    return _project_status(auth.client, project)


@router.patch("/v1/projects/{name}")
def v1_projects_rename(
    name: str,
    body: ProjectRenameIn,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Rename an active project. Account key or machine key."""
    client = _account(x_api_key)
    if isinstance(client, JSONResponse):
        return client
    try:
        return rename_project(config.DB_PATH, client_id=client.id, name=name, new_name=body.name)
    except ProjectError as exc:
        return _error(exc)


@router.delete("/v1/projects/{name}")
def v1_projects_delete(name: str, x_api_key: str | None = Header(default=None, alias="X-Api-Key")):
    """Soft-delete a project, revoke its keys, and disable its sites. Account key or machine key."""
    client = _account(x_api_key)
    if isinstance(client, JSONResponse):
        return client
    try:
        return delete_project(config.DB_PATH, client_id=client.id, name=name)
    except ProjectError as exc:
        return _error(exc)


@router.post("/v1/projects/{name}/rotate-key")
def v1_projects_rotate(
    name: str,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Replace this project's API key. Other keys are left in place. Account key or machine key."""
    client = _account(x_api_key)
    if isinstance(client, JSONResponse):
        return client
    blocked = _core()._geoblock_quote(request, "project_key", client.id)
    if blocked is not None:
        return blocked
    paused = _standing(client)
    if paused is not None:
        return paused
    try:
        return rotate_project_key(config.DB_PATH, client_id=client.id, name=name)
    except ProjectError as exc:
        return _error(exc)


@router.post("/v1/projects/{name}/payee")
def v1_projects_payee(
    name: str,
    body: ProjectLightningIn,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Set or clear this project's Lightning Address. Empty inherits the account address."""
    client = _account(x_api_key)
    if isinstance(client, JSONResponse):
        return client
    blocked = _core()._geoblock_quote(request, "lightning_address", client.id)
    if blocked is not None:
        return blocked
    paused = _standing(client)
    if paused is not None:
        return paused
    lightning = body.payee_lightning_address
    if lightning is not None and str(lightning).strip():
        if not _core()._looks_like_lightning_address(str(lightning).strip()):
            return JSONResponse(status_code=400, content={"ok": False, "error": "invalid_lightning_address"})
    else:
        lightning = None
    try:
        view = set_project_lightning(
            config.DB_PATH,
            client_id=client.id,
            name=name,
            payee_lightning_address=lightning,
        )
    except PayeeConflict:
        return _core()._payee_conflict()
    except ProjectError as exc:
        return _error(exc)
    return {"ok": True, "project": view}


@router.post("/v1/projects/{name}/payee/evm/challenge")
def v1_projects_evm_challenge(
    name: str,
    body: ProjectEvmIn,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Ask for a signature that proves control of a project payout address. Nothing is written on chain."""
    client = _account(x_api_key)
    if isinstance(client, JSONResponse):
        return client
    blocked = _core()._geoblock_quote(request, "evm_payee", client.id)
    if blocked is not None:
        return blocked
    paused = _standing(client)
    if paused is not None:
        return paused
    try:
        challenge = begin_project_evm_challenge(
            config.DB_PATH,
            client_id=client.id,
            name=name,
            address=body.address,
        )
    except PayeeConflict:
        return _core()._payee_conflict()
    except ProjectError as exc:
        return _error(exc)
    except Exception as exc:
        from . import x402 as x402_mod

        if isinstance(exc, x402_mod.X402Error):
            return _core()._x402_error(exc)
        if isinstance(exc, ValueError):
            return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
        raise
    return {
        "ok": True,
        "address": challenge["address"],
        "message": challenge["message"],
        "expires_at": challenge["expires_at"],
        "note": "Sign this message with that address. A wallet may drop the trailing newline. Nothing is written on chain.",
    }


@router.post("/v1/projects/{name}/payee/evm")
async def v1_projects_evm_verify(
    name: str,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Save a verified project payout address. A sanctioned address pauses the whole account."""
    client = _account(x_api_key)
    if isinstance(client, JSONResponse):
        return client
    blocked = _core()._geoblock_quote(request, "evm_payee", client.id)
    if blocked is not None:
        return blocked
    paused = _standing(client)
    if paused is not None:
        return paused
    parsed = await _core()._read_payee_body(request)
    if isinstance(parsed, JSONResponse):
        return parsed
    address, signature = parsed

    def _verify():
        return verify_project_evm(
            config.DB_PATH,
            client_id=client.id,
            name=name,
            address=address,
            signature=signature,
        )

    from starlette.concurrency import run_in_threadpool

    try:
        saved = await run_in_threadpool(_verify)
    except PayeeConflict:
        return _core()._payee_conflict()
    except ProjectError as exc:
        return _error(exc)
    except Exception as exc:
        from . import x402 as x402_mod

        if isinstance(exc, x402_mod.X402Error):
            return _core()._x402_error(exc)
        if isinstance(exc, ValueError):
            return JSONResponse(status_code=400, content={"ok": False, "error": "bad_signature"})
        raise
    body = _core()._payee_verified_body(client.id, saved)
    body["project"] = name.strip().lower()
    return body


@router.post("/v1/projects/{name}/payee/evm/connect")
def v1_projects_evm_connect(
    name: str,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Mint a one-time browser link for this project's payout address. Account key or machine key."""
    client = _account(x_api_key)
    if isinstance(client, JSONResponse):
        return client
    blocked = _core()._geoblock_quote(request, "evm_payee", client.id)
    if blocked is not None:
        return blocked
    paused = _standing(client)
    if paused is not None:
        return paused
    try:
        created = create_project_connect_link(config.DB_PATH, client_id=client.id, name=name)
    except ProjectError as exc:
        return _error(exc)
    return {
        "ok": True,
        "connect_url": created["connect_url"],
        "expires_at": created["expires_at"],
        "note": (
            "Open this link in a browser to connect a wallet. "
            "It works once and expires at expires_at. Do not share it."
        ),
    }


def _cache_get(address: str, now: int) -> dict | None:
    key = address.strip().lower()
    entry = _PAYEE_CHECK_CACHE.get(key)
    ttl = int(config.PAYEE_CHECK_CACHE_SECONDS)
    if entry is None:
        return None
    if ttl <= 0 or now >= int(entry["expires_at"]):
        _PAYEE_CHECK_CACHE.pop(key, None)
        return None
    _PAYEE_CHECK_CACHE.move_to_end(key)
    return entry


def _cache_put(address: str, *, lud21: bool, checked_at: int) -> None:
    ttl = int(config.PAYEE_CHECK_CACHE_SECONDS)
    if ttl <= 0:
        return
    key = address.strip().lower()
    _PAYEE_CHECK_CACHE[key] = {
        "lud21": bool(lud21),
        "checked_at": int(checked_at),
        "expires_at": int(checked_at) + ttl,
    }
    _PAYEE_CHECK_CACHE.move_to_end(key)
    while len(_PAYEE_CHECK_CACHE) > _PAYEE_CHECK_CACHE_MAX:
        _PAYEE_CHECK_CACHE.popitem(last=False)


def probe_payee(address: str) -> bool:
    """Ask the provider for one smallest invoice. The invoice is not paid.

    Returns whether the provider advertised a LUD-21 verify URL.
    """
    core = _core()
    if config.WALLET_MODE == "mock":
        inv = core.WALLET.create_invoice(amount_sats=1, memo="satsgate payee check", expiry_seconds=60)
        return bool(getattr(inv, "verify_url", None))
    wallet = core._get_payee_wallet(address)
    payreq = wallet._get_payreq()
    minimum = int(payreq.get("minSendable", 0) or 0)
    amount = max(1, math.ceil(minimum / 1000))
    inv = wallet.create_invoice(amount_sats=amount, memo="satsgate payee check", min_expiry_seconds=60)
    return bool(getattr(inv, "verify_url", None))


@router.post("/v1/client/payee/check")
def v1_client_payee_check(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
    body: PayeeCheckIn | None = None,
):
    """Check a Lightning Address. The result is cached per address. Failures are not cached."""
    del request
    auth = _core()._authenticate(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    if auth.scope not in {db_keys.SCOPE_ACCOUNT, db_keys.SCOPE_MACHINE, db_keys.SCOPE_PROJECT}:
        return _core()._insufficient_scope(auth.scope)
    supplied = None if body is None else body.lightning_address
    if supplied is not None and str(supplied).strip():
        target = str(supplied).strip()
    elif auth.scope == db_keys.SCOPE_PROJECT:
        with db._connect(config.DB_PATH) as conn:
            target, _evm = resolve_project_payee(conn, auth.client.id, auth.project_id)
        target = target or ""
    else:
        target = (auth.client.payee_lightning_address or "").strip()
    if not target:
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "error": "client_payee_not_set",
                "hint": "Set it via POST /v1/client/payee (or include lightning_address in the request body).",
            },
        )
    if not _core()._looks_like_lightning_address(target):
        return JSONResponse(status_code=400, content={"ok": False, "error": "invalid_lightning_address"})
    now = int(time.time())
    cached = _cache_get(target, now)
    if cached is not None:
        return {
            "ok": True,
            "lightning_address": target,
            "lud21": bool(cached["lud21"]),
            "checked_at": int(cached["checked_at"]),
            "cached": True,
        }
    try:
        lud21 = probe_payee(target)
    except (SSRFError, LnurlError, InvoiceValidationError, ValueError) as exc:
        return _core()._upstream_error(exc)
    _cache_put(target, lud21=lud21, checked_at=now)
    return {
        "ok": True,
        "lightning_address": target,
        "lud21": bool(lud21),
        "checked_at": now,
        "cached": False,
    }
