"""Machine, installation, and link-code HTTP routes. Included from the main app."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import config, db_keys, db_machines
from .db_machines import MachineError

router = APIRouter()

_FAIL_WINDOW = 15 * 60
_FAIL_MAX = 5
_GLOBAL_WINDOW = 60
_GLOBAL_MAX = 300
_TRACK_MAX = 10_000


class _Window:
    def __init__(self, window_seconds: int, max_events: int) -> None:
        self.window_seconds = int(window_seconds)
        self.max_events = int(max_events)
        self._lock = threading.Lock()
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()

    def retry_after(self, key: str) -> int:
        now = time.time()
        cutoff = now - self.window_seconds
        with self._lock:
            hits = self._hits.get(key)
            if not hits:
                return 0
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.max_events:
                return max(1, int((hits[0] + self.window_seconds) - now) + 1)
            return 0

    def add(self, key: str) -> None:
        now = time.time()
        cutoff = now - self.window_seconds
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                while len(self._hits) >= _TRACK_MAX:
                    self._hits.popitem(last=False)
                hits = deque()
                self._hits[key] = hits
            else:
                self._hits.move_to_end(key)
            while hits and hits[0] <= cutoff:
                hits.popleft()
            hits.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


class _PendingByIp:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, dict[str, int]] = {}
        self._by_code: dict[str, str] = {}

    def count(self, ip: str, now: int) -> int:
        with self._lock:
            bucket = self._items.get(ip) or {}
            live = {code: exp for code, exp in bucket.items() if exp > now}
            for code in list(bucket):
                if code not in live:
                    self._by_code.pop(code, None)
            if live:
                self._items[ip] = live
            elif ip in self._items:
                del self._items[ip]
            return len(live)

    def add(self, ip: str, code: str, expires_at: int) -> None:
        with self._lock:
            bucket = self._items.setdefault(ip, {})
            bucket[code] = int(expires_at)
            self._by_code[code] = ip

    def drop(self, code: str) -> None:
        with self._lock:
            ip = self._by_code.pop(code, None)
            if ip is None:
                return
            bucket = self._items.get(ip)
            if bucket is not None:
                bucket.pop(code, None)
                if not bucket:
                    del self._items[ip]

    def reset(self) -> None:
        with self._lock:
            self._items.clear()
            self._by_code.clear()


FAIL_ACCOUNT = _Window(_FAIL_WINDOW, _FAIL_MAX)
FAIL_IP = _Window(_FAIL_WINDOW, _FAIL_MAX)
FAIL_GLOBAL = _Window(_GLOBAL_WINDOW, _GLOBAL_MAX)
PENDING_IP = _PendingByIp()
_GUESS_ERRORS = frozenset({"link_code_not_found", "link_code_expired"})


def reset_limiters() -> None:
    FAIL_ACCOUNT.reset()
    FAIL_IP.reset()
    FAIL_GLOBAL.reset()
    PENDING_IP.reset()


class RegisterInstallationIn(BaseModel):
    model_config = {"extra": "forbid"}
    project: str
    config: dict | None = None


class MachineRegisterIn(BaseModel):
    model_config = {"extra": "forbid"}
    machine_ref: str
    name: str | None = None
    issue_key: bool = True
    installations: list[RegisterInstallationIn] = Field(default_factory=list)
    invocation_style: str | None = None
    python_command: str | None = None
    versions: dict | None = None
    account_env_machine: str | None = None
    account_env_path: str | None = None


class MachineSyncIn(BaseModel):
    model_config = {"extra": "forbid"}
    invocation_style: str | None = None
    python_command: str | None = None
    versions: dict | None = None
    account_env_machine: str | None = None
    account_env_path: str | None = None
    installations: list[dict] = Field(default_factory=list)


class InstallationRequestIn(BaseModel):
    model_config = {"extra": "forbid"}
    kind: str
    no_files: bool = False
    deploy_target: str | None = None


class MachineNameIn(BaseModel):
    model_config = {"extra": "forbid"}
    name: str


class LinkRequestIn(BaseModel):
    model_config = {"extra": "forbid"}
    poll_token_hash: str
    suggested_name: str | None = None


class LinkPollIn(BaseModel):
    model_config = {"extra": "forbid"}
    code: str
    poll_token: str


class LinkCodeIn(BaseModel):
    model_config = {"extra": "forbid"}
    code: str


class LinkApproveIn(BaseModel):
    model_config = {"extra": "forbid"}
    code: str
    name: str | None = None


class InstallationCreateIn(BaseModel):
    model_config = {"extra": "forbid"}
    project: str
    machine_id: int | None = None
    copy_config: bool = True
    reissue_key: bool = False
    project_folder: str | None = None


class InstallationAttachIn(BaseModel):
    model_config = {"extra": "forbid"}
    machine_id: int


class ConfigWriteIn(BaseModel):
    model_config = {"extra": "forbid"}
    config: dict
    base_revision: int | None = None
    summary: str | None = None
    project_folder: str | None = None
    if_revision_matches: bool = False


def _core():
    from . import main as core

    return core


def _error(exc: MachineError) -> JSONResponse:
    headers = {}
    retry = exc.extra.get("retry_after_seconds")
    if retry:
        headers["Retry-After"] = str(int(retry))
    return JSONResponse(status_code=exc.status, content=exc.body(), headers=headers)


def _auth(x_api_key: str | None):
    return _core()._authenticate(x_api_key)


def _account_or_machine(x_api_key: str | None):
    auth = _auth(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    if auth.scope not in db_keys.ACCOUNT_SCOPES:
        return _core()._insufficient_scope(auth.scope)
    return auth


def _standing(client) -> JSONResponse | None:
    return _core()._project_standing(client)


def _limited(code: str, retry_after: int, detail: str, fix: str) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        headers={"Retry-After": str(int(retry_after))},
        content={
            "ok": False,
            "error": code,
            "detail": detail,
            "fix": fix,
            "retry_after_seconds": int(retry_after),
        },
    )


def _fail_blocked(client_id: int | None, ip: str) -> JSONResponse | None:
    retry = FAIL_GLOBAL.retry_after("g")
    if retry:
        return _limited(
            "link_attempts_limited",
            retry,
            "Too many failed machine-link attempts. Wait and try again.",
            "Wait for Retry-After, then try the code again.",
        )
    if client_id is not None:
        retry = FAIL_ACCOUNT.retry_after(f"c:{int(client_id)}")
        if retry:
            return _limited(
                "link_attempts_limited",
                retry,
                "Too many failed machine-link attempts. Wait and try again.",
                "Wait for Retry-After, then try the code again.",
            )
    retry = FAIL_IP.retry_after(f"ip:{ip}")
    if retry:
        return _limited(
            "link_attempts_limited",
            retry,
            "Too many failed machine-link attempts. Wait and try again.",
            "Wait for Retry-After, then try the code again.",
        )
    return None


def _record_fail(client_id: int | None, ip: str) -> None:
    FAIL_GLOBAL.add("g")
    FAIL_IP.add(f"ip:{ip}")
    if client_id is not None:
        FAIL_ACCOUNT.add(f"c:{int(client_id)}")


def _installation_access(auth, installation_id: int, *, write: bool, rotate: bool = False):
    if auth.scope in db_keys.ACCOUNT_SCOPES:
        return None
    if auth.scope == db_keys.SCOPE_PROJECT and auth.installation_id == int(installation_id):
        return None
    if auth.scope == db_keys.SCOPE_PROJECT:
        return db_machines._installation_missing()
    return _core()._insufficient_scope(auth.scope)


@router.post("/v1/machines/register")
def v1_machines_register(
    body: MachineRegisterIn,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Register this machine in the account of the presented key. Idempotent on machine_ref."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    blocked = _core()._geoblock_quote(request, "machine_register", auth.client.id)
    if blocked is not None:
        return blocked
    paused = _standing(auth.client)
    if paused is not None:
        return paused
    try:
        status, payload = db_machines.register_machine(
            config.DB_PATH,
            client_id=auth.client.id,
            machine_ref=body.machine_ref,
            name=body.name,
            issue_key=body.issue_key,
            installations=[item.model_dump() for item in body.installations],
            caller_machine_id=auth.machine_id,
            caller_machine_name=auth.machine_name,
        )
        machine = payload.get("machine") if isinstance(payload.get("machine"), dict) else {}
        machine_id = machine.get("id") or auth.machine_id
        if machine_id is not None:
            db_machines.save_machine_meta(
                config.DB_PATH,
                client_id=auth.client.id,
                machine_id=int(machine_id),
                invocation_style=body.invocation_style,
                python_command=body.python_command,
                versions=body.versions,
            )
        if body.account_env_path or body.account_env_machine:
            db_machines.save_account_env_location(
                config.DB_PATH,
                client_id=auth.client.id,
                machine_name=body.account_env_machine or body.name,
                path=body.account_env_path,
            )
    except MachineError as exc:
        return _error(exc)
    return JSONResponse(status_code=status, content=payload)


@router.post("/v1/machines/self/sync")
def v1_machines_self_sync(
    body: MachineSyncIn,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Record this machine's invocation, versions, Docker flags, and account.env location."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    machine_id = auth.machine_id
    if machine_id is None:
        if not (body.account_env_path or body.account_env_machine):
            return JSONResponse(
                status_code=403,
                content={"ok": False, "error": "machine_key_required", "detail": "This call needs this machine's key."},
            )
        try:
            db_machines.save_account_env_location(
                config.DB_PATH,
                client_id=auth.client.id,
                machine_name=body.account_env_machine,
                path=body.account_env_path,
            )
            location = db_machines.account_env_location(config.DB_PATH, client_id=auth.client.id)
        except MachineError as exc:
            return _error(exc)
        return {"ok": True, "pending": [], **location}
    try:
        db_machines.save_machine_meta(
            config.DB_PATH,
            client_id=auth.client.id,
            machine_id=int(machine_id),
            invocation_style=body.invocation_style,
            python_command=body.python_command,
            versions=body.versions,
        )
        if body.account_env_path or body.account_env_machine:
            db_machines.save_account_env_location(
                config.DB_PATH,
                client_id=auth.client.id,
                machine_name=body.account_env_machine or auth.machine_name,
                path=body.account_env_path,
            )
        for item in body.installations:
            if not isinstance(item, dict) or item.get("id") is None:
                continue
            if "uses_docker" in item:
                db_machines.save_installation_docker(
                    config.DB_PATH,
                    client_id=auth.client.id,
                    installation_id=int(item["id"]),
                    uses_docker=bool(item.get("uses_docker")),
                )
            if item.get("project_folder"):
                db_machines.save_installation_folder(
                    config.DB_PATH,
                    client_id=auth.client.id,
                    installation_id=int(item["id"]),
                    project_folder=item.get("project_folder"),
                )
        pending = db_machines.pending_for_machine(
            config.DB_PATH, client_id=auth.client.id, machine_id=int(machine_id)
        )
        location = db_machines.account_env_location(config.DB_PATH, client_id=auth.client.id)
        listed = db_machines.list_installations(
            config.DB_PATH, client_id=auth.client.id, project=None, machine_id=int(machine_id)
        )
    except MachineError as exc:
        return _error(exc)
    return {"ok": True, "pending": pending, "installations": listed.get("installations") or [], **location}


@router.get("/v1/machines")
def v1_machines_list(x_api_key: str | None = Header(default=None, alias="X-Api-Key")):
    """Active machines in this account, oldest first, plus link codes this account previewed."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    return db_machines.list_machines(config.DB_PATH, client_id=auth.client.id, caller_machine_id=auth.machine_id)


@router.post("/v1/machines/self/rotate-key")
def v1_machines_self_rotate(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Replace only this machine's presented key. Other machines keep working."""
    auth = _auth(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    if auth.scope != db_keys.SCOPE_MACHINE or auth.machine_id is None:
        return _core()._insufficient_scope(auth.scope)
    blocked = _core()._geoblock_quote(request, "machine_key", auth.client.id)
    if blocked is not None:
        return blocked
    try:
        return db_machines.rotate_machine_key_self(
            config.DB_PATH,
            api_key=x_api_key or "",
            machine_id=auth.machine_id,
            client_id=auth.client.id,
        )
    except MachineError as exc:
        return _error(exc)


@router.get("/v1/machines/{machine_id}")
def v1_machines_get(machine_id: int, x_api_key: str | None = Header(default=None, alias="X-Api-Key")):
    """One active machine and its installations."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    try:
        return db_machines.get_machine(config.DB_PATH, client_id=auth.client.id, machine_id=machine_id)
    except MachineError as exc:
        return _error(exc)


@router.patch("/v1/machines/{machine_id}")
def v1_machines_rename(
    machine_id: int,
    body: MachineNameIn,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Rename a machine. Duplicate names in one account are allowed."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    try:
        return db_machines.rename_machine(
            config.DB_PATH, client_id=auth.client.id, machine_id=machine_id, name=body.name
        )
    except MachineError as exc:
        return _error(exc)


@router.delete("/v1/machines/{machine_id}")
def v1_machines_remove(machine_id: int, x_api_key: str | None = Header(default=None, alias="X-Api-Key")):
    """Remove a machine's access. Its installations keep their keys and configuration."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    try:
        return db_machines.remove_machine(config.DB_PATH, client_id=auth.client.id, machine_id=machine_id)
    except MachineError as exc:
        return _error(exc)


@router.post("/v1/machines/{machine_id}/rotate-key")
def v1_machines_rotate(
    machine_id: int,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Revoke every live key of that machine and issue one new key, shown once."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    blocked = _core()._geoblock_quote(request, "machine_key", auth.client.id)
    if blocked is not None:
        return blocked
    try:
        return db_machines.rotate_machine_key(config.DB_PATH, client_id=auth.client.id, machine_id=machine_id)
    except MachineError as exc:
        return _error(exc)


@router.post("/v1/machine-links")
def v1_machine_links_create(body: LinkRequestIn, request: Request):
    """Request a short link code. No API key. The poll token stays on the new machine."""
    blocked = _core()._geoblock_quote(request, "machine_link")
    if blocked is not None:
        return blocked
    ip = _core()._peer_ip(request)
    now = int(time.time())
    if PENDING_IP.count(ip, now) >= int(config.MACHINE_LINK_MAX_PENDING_PER_IP):
        return _limited(
            "link_requests_limited",
            60,
            "Too many machines are already waiting for a link from this network.",
            "Wait for one of those codes to expire, then call POST /v1/machine-links again.",
        )
    try:
        payload = db_machines.create_link_code(
            config.DB_PATH,
            poll_token_hash=body.poll_token_hash,
            suggested_name=body.suggested_name,
        )
    except MachineError as exc:
        return _error(exc)
    PENDING_IP.add(ip, payload["code"], int(payload["expires_at"]))
    return JSONResponse(status_code=201, content=payload)


@router.post("/v1/machine-links/poll")
def v1_machine_links_poll(body: LinkPollIn):
    """Poll a link code with the poll token. Delivers the machine key once, plus a short grace."""
    try:
        payload = db_machines.poll_link_code(config.DB_PATH, code=body.code, poll_token=body.poll_token)
    except MachineError as exc:
        # A cancelled or expired code must free the per-IP pending slot immediately.
        # Five wrong-token polls cancel the code and still return link_poll_unauthorized.
        drop = exc.code in ("link_code_cancelled", "link_code_expired")
        if not drop:
            try:
                drop = not db_machines.link_code_still_pending(config.DB_PATH, body.code)
            except MachineError:
                drop = False
        if drop:
            try:
                PENDING_IP.drop(db_machines.format_link_code(db_machines.normalize_link_code(body.code)))
            except MachineError:
                pass
        return _error(exc)
    if payload.get("status") != "pending":
        try:
            PENDING_IP.drop(db_machines.format_link_code(db_machines.normalize_link_code(body.code)))
        except MachineError:
            pass
    return payload


@router.post("/v1/machine-links/preview")
def v1_machine_links_preview(
    body: LinkCodeIn,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Look up a pending code and remember that this account typed it."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    ip = _core()._peer_ip(request)
    blocked = _fail_blocked(auth.client.id, ip)
    if blocked is not None:
        return blocked
    try:
        return db_machines.preview_link_code(config.DB_PATH, client_id=auth.client.id, code=body.code)
    except MachineError as exc:
        if exc.code in _GUESS_ERRORS:
            _record_fail(auth.client.id, ip)
        if exc.code == "link_code_expired":
            try:
                PENDING_IP.drop(db_machines.format_link_code(db_machines.normalize_link_code(body.code)))
            except MachineError:
                pass
        return _error(exc)


@router.post("/v1/machine-links/approve")
def v1_machine_links_approve(
    body: LinkApproveIn,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Approve a pending code. Creates the machine in this account. Never returns a key."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    ip = _core()._peer_ip(request)
    blocked = _fail_blocked(auth.client.id, ip)
    if blocked is not None:
        return blocked
    geo = _core()._geoblock_quote(request, "machine_link", auth.client.id)
    if geo is not None:
        return geo
    paused = _standing(auth.client)
    if paused is not None:
        return paused
    try:
        payload = db_machines.approve_link_code(
            config.DB_PATH,
            client_id=auth.client.id,
            code=body.code,
            name=body.name,
            approved_by_machine_id=auth.machine_id,
        )
    except MachineError as exc:
        if exc.code in _GUESS_ERRORS:
            _record_fail(auth.client.id, ip)
        if exc.code == "link_code_expired":
            try:
                PENDING_IP.drop(db_machines.format_link_code(db_machines.normalize_link_code(body.code)))
            except MachineError:
                pass
        return _error(exc)
    try:
        PENDING_IP.drop(db_machines.format_link_code(db_machines.normalize_link_code(body.code)))
    except MachineError:
        pass
    return payload


@router.post("/v1/machine-links/deny")
def v1_machine_links_deny(
    body: LinkCodeIn,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Cancel a code this account previewed. The new machine then sees cancelled."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    ip = _core()._peer_ip(request)
    blocked = _fail_blocked(auth.client.id, ip)
    if blocked is not None:
        return blocked
    try:
        payload = db_machines.deny_link_code(config.DB_PATH, client_id=auth.client.id, code=body.code)
    except MachineError as exc:
        if exc.code in _GUESS_ERRORS:
            _record_fail(auth.client.id, ip)
        if exc.code == "link_code_expired":
            try:
                PENDING_IP.drop(db_machines.format_link_code(db_machines.normalize_link_code(body.code)))
            except MachineError:
                pass
        return _error(exc)
    try:
        PENDING_IP.drop(db_machines.format_link_code(db_machines.normalize_link_code(body.code)))
    except MachineError:
        pass
    return payload


@router.post("/v1/installations")
def v1_installations_create(
    body: InstallationCreateIn,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Create an installation of a project on a machine. Never revokes another installation's key."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    blocked = _core()._geoblock_quote(request, "installation_create", auth.client.id)
    if blocked is not None:
        return blocked
    paused = _standing(auth.client)
    if paused is not None:
        return paused
    machine_id = body.machine_id
    if machine_id is None:
        if auth.scope != db_keys.SCOPE_MACHINE or auth.machine_id is None:
            return _error(
                MachineError(
                    "machine_required",
                    400,
                    "machine_id is required when calling with the account key.",
                    "Send machine_id, or call with this machine's sgm_ key.",
                )
            )
        machine_id = auth.machine_id
    writer_kind = "machine" if auth.scope == db_keys.SCOPE_MACHINE else "account"
    try:
        status, payload = db_machines.create_installation(
            config.DB_PATH,
            client_id=auth.client.id,
            project=body.project,
            machine_id=int(machine_id),
            copy_config=body.copy_config,
            reissue_key=body.reissue_key,
            writer_machine_id=auth.machine_id,
            writer_machine_name=auth.machine_name,
            writer_kind=writer_kind,
            project_folder=body.project_folder,
        )
    except MachineError as exc:
        return _error(exc)
    return JSONResponse(status_code=status, content=payload)


@router.get("/v1/installations")
def v1_installations_list(
    project: str | None = Query(default=None),
    machine_id: int | None = Query(default=None),
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Active installations of this account. Optional project and machine filters."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    return db_machines.list_installations(
        config.DB_PATH, client_id=auth.client.id, project=project, machine_id=machine_id
    )


@router.get("/v1/installation")
def v1_installation_self(x_api_key: str | None = Header(default=None, alias="X-Api-Key")):
    """This installation key's own installation, project, and machine."""
    auth = _auth(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    if auth.scope != db_keys.SCOPE_PROJECT or auth.installation_id is None:
        return _core()._insufficient_scope(auth.scope)
    try:
        return db_machines.installation_self(
            config.DB_PATH, client_id=auth.client.id, installation_id=auth.installation_id
        )
    except MachineError as exc:
        return _error(exc)


@router.post("/v1/installations/self/attach")
def v1_installation_attach(
    body: InstallationAttachIn,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Move this installation to another machine of the same account after the current machine was removed."""
    auth = _auth(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    if auth.scope != db_keys.SCOPE_PROJECT or auth.installation_id is None:
        return _core()._insufficient_scope(auth.scope)
    try:
        return db_machines.attach_installation(
            config.DB_PATH,
            client_id=auth.client.id,
            installation_id=auth.installation_id,
            machine_id=body.machine_id,
        )
    except MachineError as exc:
        return _error(exc)


@router.post("/v1/installations/{installation_id}/rotate-key")
def v1_installation_rotate(
    installation_id: int,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Replace only this installation's keys. Other installations and legacy keys stay valid."""
    auth = _auth(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    denied = _installation_access(auth, installation_id, write=True, rotate=True)
    if isinstance(denied, JSONResponse):
        return denied
    if isinstance(denied, MachineError):
        return _error(denied)
    blocked = _core()._geoblock_quote(request, "project_key", auth.client.id)
    if blocked is not None:
        return blocked
    try:
        return db_machines.rotate_installation_key(
            config.DB_PATH, client_id=auth.client.id, installation_id=installation_id
        )
    except MachineError as exc:
        return _error(exc)


@router.get("/v1/installations/{installation_id}/config")
def v1_installation_config_get(
    installation_id: int,
    since_revision: int | None = Query(default=None),
    applied_revision: int | None = Query(default=None),
    redetect_done: int | None = Query(default=None),
    sync_warning: str | None = Query(default=None),
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Read stored configuration. since_revision skips the document when nothing changed."""
    auth = _auth(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    denied = _installation_access(auth, installation_id, write=False)
    if isinstance(denied, JSONResponse):
        return denied
    if isinstance(denied, MachineError):
        return _error(denied)
    installation_caller = auth.scope == db_keys.SCOPE_PROJECT and auth.installation_id == int(installation_id)
    try:
        return db_machines.read_config(
            config.DB_PATH,
            client_id=auth.client.id,
            installation_id=installation_id,
            since_revision=since_revision,
            applied_revision=applied_revision if installation_caller else None,
            redetect_done=bool(redetect_done) and installation_caller,
            installation_caller=installation_caller,
            sync_warning=sync_warning if installation_caller else None,
        )
    except MachineError as exc:
        return _error(exc)


@router.put("/v1/installations/{installation_id}/config")
def v1_installation_config_put(
    installation_id: int,
    body: ConfigWriteIn,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Save configuration. The last saved change wins. Prices are stored as given."""
    auth = _auth(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    denied = _installation_access(auth, installation_id, write=True)
    if isinstance(denied, JSONResponse):
        return denied
    if isinstance(denied, MachineError):
        return _error(denied)
    if auth.scope == db_keys.SCOPE_MACHINE:
        machine_id, machine_name, kind = auth.machine_id, auth.machine_name, "machine"
    elif auth.scope == db_keys.SCOPE_PROJECT:
        machine_id, machine_name = db_machines.installation_machine(config.DB_PATH, installation_id)
        kind = "installation"
    else:
        machine_id, machine_name, kind = None, None, "account"
    try:
        return db_machines.write_config(
            config.DB_PATH,
            client_id=auth.client.id,
            installation_id=installation_id,
            document=body.config,
            base_revision=body.base_revision,
            summary=body.summary,
            machine_id=machine_id,
            machine_name=machine_name,
            kind=kind,
            project_folder=body.project_folder,
            if_revision_matches=bool(body.if_revision_matches),
        )
    except MachineError as exc:
        return _error(exc)


@router.post("/v1/installations/{installation_id}/requests")
def v1_installation_request(
    installation_id: int,
    body: InstallationRequestIn,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Queue update, deploy-file, or rotate-key work for this installation."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    try:
        return db_machines.request_installation_action(
            config.DB_PATH,
            client_id=auth.client.id,
            installation_id=installation_id,
            kind=body.kind,
            no_files=body.no_files,
            deploy_target=body.deploy_target,
        )
    except MachineError as exc:
        return _error(exc)


@router.post("/v1/installations/{installation_id}/requests/clear")
def v1_installation_request_clear(
    installation_id: int,
    body: InstallationRequestIn,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Clear a queued installation request after this machine applied it."""
    auth = _auth(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    denied = _installation_access(auth, installation_id, write=True)
    if isinstance(denied, JSONResponse):
        return denied
    if isinstance(denied, MachineError):
        return _error(denied)
    try:
        return db_machines.clear_installation_action(
            config.DB_PATH,
            client_id=auth.client.id,
            installation_id=installation_id,
            kind=body.kind,
        )
    except MachineError as exc:
        return _error(exc)


@router.post("/v1/installations/{installation_id}/redetect")
def v1_installation_redetect(
    installation_id: int,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Ask the installation to detect routes again on its next configuration read."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    try:
        return db_machines.request_redetect(
            config.DB_PATH,
            client_id=auth.client.id,
            installation_id=installation_id,
            machine_id=auth.machine_id,
        )
    except MachineError as exc:
        return _error(exc)


@router.get("/v1/installations/{installation_id}/changes")
def v1_installation_changes(
    installation_id: int,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
):
    """Recent configuration changes, newest first."""
    auth = _account_or_machine(x_api_key)
    if isinstance(auth, JSONResponse):
        return auth
    try:
        return db_machines.list_changes(
            config.DB_PATH, client_id=auth.client.id, installation_id=installation_id
        )
    except MachineError as exc:
        return _error(exc)
