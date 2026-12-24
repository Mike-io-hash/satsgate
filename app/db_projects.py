"""Projects under one account, and one payout address per account.

A project key (``sgp_``) is random. It is never derived from the account key.
Free unlocks stay on the account. This module only counts them per project.
"""

from __future__ import annotations

import re
import sqlite3
import time

from . import config, db_keys
from .db import _connect, hash_api_key

_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,62}[a-z0-9])?$")

INVALID_NAME_DETAIL = (
    "Project name must be 1 to 64 characters: lowercase letters, digits, hyphens, "
    "underscores or dots, starting and ending with a letter or digit, without '..'."
)
INVALID_NAME_FIX = "Pick a valid project name such as freight-api and call POST /v1/projects again."
EXISTS_DETAIL = "This account already has an active project with that name."
EXISTS_FIX = "Pick another project name, or list your projects with GET /v1/projects."
NOT_FOUND_DETAIL = "No active project with that name was found in this account."
NOT_FOUND_FIX = "List your projects with GET /v1/projects, or create one with POST /v1/projects."
PAYEE_CONFLICT_DETAIL = (
    "That payout address is already linked to another Satsgate account. "
    "One payout address belongs to one account; projects in the same account can share it."
)
PAYEE_CONFLICT_FIX = (
    "Use the Satsgate account that already owns this payout address, or choose a different payout address."
)


class ProjectError(Exception):
    def __init__(self, code: str, status: int, detail: str, fix: str, **extra: object) -> None:
        super().__init__(code)
        self.code = code
        self.status = int(status)
        self.detail = detail
        self.fix = fix
        self.extra = extra

    def body(self) -> dict:
        payload = {"ok": False, "error": self.code, "detail": self.detail, "fix": self.fix}
        payload.update(self.extra)
        return payload


class PayeeConflict(Exception):
    def __init__(self, code: str = "payee_in_other_account") -> None:
        super().__init__(code)
        self.code = code


def payee_conflict_body() -> dict:
    return {
        "ok": False,
        "error": "payee_in_other_account",
        "detail": PAYEE_CONFLICT_DETAIL,
        "fix": PAYEE_CONFLICT_FIX,
    }


def normalize_project_name(name: object) -> str:
    """Stored form of a project name. Uppercase letters are rejected, not rewritten."""
    if not isinstance(name, str):
        raise ProjectError("invalid_project_name", 400, INVALID_NAME_DETAIL, INVALID_NAME_FIX)
    text = name.strip()
    if text != text.lower() or ".." in text or _NAME.fullmatch(text) is None:
        raise ProjectError("invalid_project_name", 400, INVALID_NAME_DETAIL, INVALID_NAME_FIX)
    return text


def _norm_address(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    return text or None


def assert_payee_available(
    conn: sqlite3.Connection,
    *,
    client_id: int,
    lightning_address: str | None = None,
    evm_address: str | None = None,
) -> None:
    """Refuse an address another account already uses. Caller holds the write lock.

    Projects of this same account may share the address. The other account's
    id is never returned.
    """
    owner = int(client_id)
    lightning = _norm_address(lightning_address)
    if lightning:
        taken = conn.execute(
            """
            SELECT 1 FROM clients
            WHERE id != ? AND LOWER(TRIM(payee_lightning_address)) = ?
            LIMIT 1
            """,
            (owner, lightning),
        ).fetchone()
        if taken is None:
            taken = conn.execute(
                """
                SELECT 1 FROM projects
                WHERE deleted_at IS NULL AND client_id != ?
                  AND payee_lightning_address IS NOT NULL
                  AND LOWER(TRIM(payee_lightning_address)) = ?
                LIMIT 1
                """,
                (owner, lightning),
            ).fetchone()
        if taken is not None:
            raise PayeeConflict()
    evm = _norm_address(evm_address)
    if evm:
        taken = conn.execute(
            """
            SELECT 1 FROM clients
            WHERE id != ?
              AND payee_evm_verified_at IS NOT NULL
              AND LOWER(TRIM(payee_evm_address)) = ?
            LIMIT 1
            """,
            (owner, evm),
        ).fetchone()
        if taken is None:
            taken = conn.execute(
                """
                SELECT 1 FROM projects
                WHERE deleted_at IS NULL AND client_id != ?
                  AND payee_evm_verified_at IS NOT NULL
                  AND payee_evm_address IS NOT NULL
                  AND LOWER(TRIM(payee_evm_address)) = ?
                LIMIT 1
                """,
                (owner, evm),
            ).fetchone()
        if taken is not None:
            raise PayeeConflict()


def resolve_project_payee(
    conn: sqlite3.Connection,
    client_id: int,
    project_id: int | None,
) -> tuple[str | None, tuple[str, int, str] | None]:
    """Effective Lightning Address, and verified EVM ``(address, verified_at, kind)``.

    A project's own value wins. Otherwise the account's value is used.
    """
    client = conn.execute(
        """
        SELECT payee_lightning_address, payee_evm_address, payee_evm_verified_at, payee_evm_kind
        FROM clients WHERE id = ?
        """,
        (int(client_id),),
    ).fetchone()
    project = None
    if project_id is not None:
        project = conn.execute(
            """
            SELECT payee_lightning_address, payee_evm_address, payee_evm_verified_at, payee_evm_kind
            FROM projects
            WHERE id = ? AND client_id = ? AND deleted_at IS NULL
            """,
            (int(project_id), int(client_id)),
        ).fetchone()
    lightning = None
    if project is not None:
        own = str(project["payee_lightning_address"] or "").strip()
        if own:
            lightning = own
    if not lightning and client is not None:
        lightning = str(client["payee_lightning_address"] or "").strip() or None
    evm = None
    if project is not None and project["payee_evm_address"] and project["payee_evm_verified_at"] is not None:
        evm = (
            str(project["payee_evm_address"]),
            int(project["payee_evm_verified_at"]),
            "contract" if project["payee_evm_kind"] == "contract" else "eoa",
        )
    elif client is not None and client["payee_evm_address"] and client["payee_evm_verified_at"] is not None:
        evm = (
            str(client["payee_evm_address"]),
            int(client["payee_evm_verified_at"]),
            "contract" if client["payee_evm_kind"] == "contract" else "eoa",
        )
    return lightning, evm


def site_project_id(db_path: str, site_id: int) -> int | None:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT project_id FROM sites WHERE id = ?", (int(site_id),)).fetchone()
    if row is None or row["project_id"] is None:
        return None
    return int(row["project_id"])


def _active(conn: sqlite3.Connection, client_id: int, name: str):
    return conn.execute(
        """
        SELECT * FROM projects
        WHERE client_id = ? AND name = ? AND deleted_at IS NULL
        """,
        (int(client_id), name),
    ).fetchone()


def _usage(conn: sqlite3.Connection, project_id: int, period: str) -> dict:
    row = conn.execute(
        """
        SELECT free_unlocks, paid_unlocks FROM project_usage
        WHERE project_id = ? AND period_utc = ?
        """,
        (int(project_id), period),
    ).fetchone()
    return {
        "period_utc": period,
        "free_unlocks": 0 if row is None else int(row["free_unlocks"]),
        "paid_unlocks": 0 if row is None else int(row["paid_unlocks"]),
    }


def _client_payee(conn: sqlite3.Connection, client_id: int):
    return conn.execute("SELECT * FROM clients WHERE id = ?", (int(client_id),)).fetchone()


def project_view(conn: sqlite3.Connection, row, *, period: str | None = None) -> dict:
    """One active project, with the payee a buyer would actually be sent to."""
    from .quota import period_utc

    period = period or period_utc(int(time.time()))
    client = _client_payee(conn, int(row["client_id"]))
    own_ln = str(row["payee_lightning_address"] or "").strip()
    if own_ln:
        lightning = own_ln
        lightning_inherited = False
    else:
        lightning = None if client is None else (str(client["payee_lightning_address"] or "").strip() or None)
        lightning_inherited = True
    own_verified = bool(row["payee_evm_address"]) and row["payee_evm_verified_at"] is not None
    if own_verified:
        evm_address = str(row["payee_evm_address"])
        evm_verified = True
        evm_kind = "contract" if row["payee_evm_kind"] == "contract" else "eoa"
        evm_inherited = False
    else:
        account_verified = (
            client is not None
            and bool(client["payee_evm_address"])
            and client["payee_evm_verified_at"] is not None
        )
        evm_address = str(client["payee_evm_address"]) if account_verified else None
        evm_verified = bool(account_verified)
        evm_kind = "contract" if account_verified and client["payee_evm_kind"] == "contract" else "eoa"
        evm_inherited = True
    counts = conn.execute(
        """
        SELECT
          COUNT(*) AS sites_count,
          COALESCE(SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END), 0) AS live_sites_count
        FROM sites
        WHERE project_id = ? AND client_id = ?
        """,
        (int(row["id"]), int(row["client_id"])),
    ).fetchone()
    prefix = conn.execute(
        """
        SELECT key_prefix FROM api_keys
        WHERE project_id = ? AND scope = 'project' AND revoked_at IS NULL
        ORDER BY id DESC LIMIT 1
        """,
        (int(row["id"]),),
    ).fetchone()
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "payee_lightning_address": lightning,
        "payee_lightning_inherited": lightning_inherited,
        "payee_evm_address": evm_address,
        "payee_evm_verified": evm_verified,
        "payee_evm_kind": evm_kind,
        "payee_evm_inherited": evm_inherited,
        "sites_count": int(counts["sites_count"]) if counts else 0,
        "live_sites_count": int(counts["live_sites_count"]) if counts else 0,
        "api_key_prefix": None if prefix is None else prefix["key_prefix"],
        "usage": _usage(conn, int(row["id"]), period),
        "created_at": int(row["created_at"]),
    }


def list_projects(db_path: str, *, client_id: int) -> list[dict]:
    from .quota import period_utc

    period = period_utc(int(time.time()))
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM projects
            WHERE client_id = ? AND deleted_at IS NULL
            ORDER BY id ASC
            """,
            (int(client_id),),
        ).fetchall()
        return [project_view(conn, row, period=period) for row in rows]


def rename_project(db_path: str, *, client_id: int, name: str, new_name: str) -> dict:
    """Rename an active project. Installation rows keep the same project id."""
    cleaned = normalize_project_name(name)
    renamed = normalize_project_name(new_name)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = _active(conn, int(client_id), cleaned)
            if row is None:
                raise ProjectError("project_not_found", 404, NOT_FOUND_DETAIL, NOT_FOUND_FIX)
            if renamed != cleaned:
                taken = _active(conn, int(client_id), renamed)
                if taken is not None:
                    raise ProjectError("project_exists", 409, EXISTS_DETAIL, EXISTS_FIX)
                conn.execute(
                    "UPDATE projects SET name = ? WHERE id = ? AND deleted_at IS NULL",
                    (renamed, int(row["id"])),
                )
            fresh = _active(conn, int(client_id), renamed)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    if fresh is None:
        raise ProjectError("project_not_found", 404, NOT_FOUND_DETAIL, NOT_FOUND_FIX)
    with _connect(db_path) as conn:
        stored = _active(conn, int(client_id), renamed)
        if stored is None:
            raise ProjectError("project_not_found", 404, NOT_FOUND_DETAIL, NOT_FOUND_FIX)
        return project_view(conn, stored)


def get_project(db_path: str, *, client_id: int, name: str) -> dict | None:
    try:
        cleaned = normalize_project_name(name)
    except ProjectError:
        return None
    with _connect(db_path) as conn:
        row = _active(conn, int(client_id), cleaned)
        if row is None:
            return None
        return project_view(conn, row)


def _limit_error(reason: str, *, retry_after: int | None = None) -> ProjectError:
    if reason == "daily_limit":
        return ProjectError(
            "project_limit",
            409,
            f"This account reached the daily limit of {int(config.PROJECTS_MAX_PER_DAY)} new projects.",
            "Wait until the next UTC day (Retry-After) and try again.",
            reason="daily_limit",
            retry_after_seconds=int(retry_after or 1),
        )
    return ProjectError(
        "project_limit",
        409,
        f"This account already has {int(config.PROJECTS_MAX_PER_ACCOUNT)} active projects, the most it can have.",
        "Reuse an existing project, or delete one you no longer need with DELETE /v1/projects/{name}.",
        reason="active_limit",
    )


def create_project(
    db_path: str,
    *,
    client_id: int,
    name: str,
    payee_lightning_address: str | None,
) -> dict:
    """Insert one project and its first key. Caller already checked the name and the address shape."""
    from .signup import seconds_until_next_utc_day, utc_day

    cleaned = normalize_project_name(name)
    lightning = _norm_address(payee_lightning_address)
    now = int(time.time())
    api_key = db_keys.new_project_api_key()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            if _active(conn, int(client_id), cleaned) is not None:
                raise ProjectError("project_exists", 409, EXISTS_DETAIL, EXISTS_FIX)
            if lightning:
                assert_payee_available(conn, client_id=int(client_id), lightning_address=lightning)
            active = conn.execute(
                "SELECT COUNT(*) FROM projects WHERE client_id = ? AND deleted_at IS NULL",
                (int(client_id),),
            ).fetchone()
            if active and int(active[0]) >= int(config.PROJECTS_MAX_PER_ACCOUNT):
                raise _limit_error("active_limit")
            day = utc_day(now)
            current = conn.execute(
                "SELECT n FROM project_daily WHERE client_id = ? AND day_utc = ?",
                (int(client_id), day),
            ).fetchone()
            if current and int(current["n"]) >= int(config.PROJECTS_MAX_PER_DAY):
                raise _limit_error("daily_limit", retry_after=seconds_until_next_utc_day(now))
            conn.execute(
                """
                INSERT INTO project_daily(client_id, day_utc, n) VALUES(?, ?, 1)
                ON CONFLICT(client_id, day_utc) DO UPDATE SET n = n + 1
                """,
                (int(client_id), day),
            )
            cur = conn.execute(
                """
                INSERT INTO projects(client_id, name, payee_lightning_address, created_at)
                VALUES(?, ?, ?, ?)
                """,
                (int(client_id), cleaned, lightning, now),
            )
            project_id = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO api_keys(
                  client_id, key_hash, key_prefix, label, scope, resource_prefix, created_at, project_id
                ) VALUES(?, ?, ?, ?, 'project', NULL, ?, ?)
                """,
                (
                    int(client_id),
                    hash_api_key(api_key),
                    api_key[: db_keys._DISPLAY_PREFIX_LEN],
                    f"project:{cleaned}",
                    now,
                    project_id,
                ),
            )
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            view = project_view(conn, row)
            conn.execute("COMMIT")
        except sqlite3.IntegrityError:
            conn.execute("ROLLBACK")
            raise ProjectError("project_exists", 409, EXISTS_DETAIL, EXISTS_FIX) from None
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {"project": view, "api_key": api_key, "api_key_prefix": api_key[: db_keys._DISPLAY_PREFIX_LEN]}


def delete_project(db_path: str, *, client_id: int, name: str) -> dict:
    cleaned = normalize_project_name(name)
    now = int(time.time())
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _active(conn, int(client_id), cleaned)
        if row is None:
            conn.execute("ROLLBACK")
            raise ProjectError("project_not_found", 404, NOT_FOUND_DETAIL, NOT_FOUND_FIX)
        project_id = int(row["id"])
        keys = conn.execute(
            """
            UPDATE api_keys SET revoked_at = ?
            WHERE project_id = ? AND revoked_at IS NULL
            """,
            (now, project_id),
        )
        sites = conn.execute(
            """
            UPDATE sites SET status = 'disabled', updated_at = ?
            WHERE project_id = ? AND client_id = ?
            """,
            (now, project_id, int(client_id)),
        )
        conn.execute("UPDATE projects SET deleted_at = ? WHERE id = ?", (now, project_id))
        conn.execute(
            "UPDATE installations SET deleted_at = ? WHERE project_id = ? AND deleted_at IS NULL",
            (now, project_id),
        )
        conn.execute("COMMIT")
    return {
        "ok": True,
        "deleted": True,
        "name": cleaned,
        "revoked_keys": int(keys.rowcount),
        "disabled_sites": int(sites.rowcount),
    }


def rotate_project_key(db_path: str, *, client_id: int, name: str) -> dict:
    cleaned = normalize_project_name(name)
    now = int(time.time())
    api_key = db_keys.new_project_api_key()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = _active(conn, int(client_id), cleaned)
            if row is None:
                raise ProjectError("project_not_found", 404, NOT_FOUND_DETAIL, NOT_FOUND_FIX)
            project_id = int(row["id"])
            kept = conn.execute(
                """
                SELECT COUNT(*) FROM api_keys
                WHERE project_id = ? AND scope = 'project' AND revoked_at IS NULL
                  AND installation_id IS NOT NULL
                """,
                (project_id,),
            ).fetchone()
            revoked = conn.execute(
                """
                UPDATE api_keys SET revoked_at = ?
                WHERE project_id = ? AND scope = 'project' AND revoked_at IS NULL
                  AND installation_id IS NULL
                """,
                (now, project_id),
            )
            conn.execute(
                """
                INSERT INTO api_keys(
                  client_id, key_hash, key_prefix, label, scope, resource_prefix, created_at, project_id
                ) VALUES(?, ?, ?, ?, 'project', NULL, ?, ?)
                """,
                (
                    int(client_id),
                    hash_api_key(api_key),
                    api_key[: db_keys._DISPLAY_PREFIX_LEN],
                    f"project:{cleaned}",
                    now,
                    project_id,
                ),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {
        "ok": True,
        "project": cleaned,
        "api_key": api_key,
        "api_key_prefix": api_key[: db_keys._DISPLAY_PREFIX_LEN],
        "revoked_keys": int(revoked.rowcount),
        "kept_installation_keys": 0 if kept is None else int(kept[0]),
    }


def set_project_lightning(db_path: str, *, client_id: int, name: str, payee_lightning_address: str | None) -> dict:
    cleaned = normalize_project_name(name)
    lightning = _norm_address(payee_lightning_address)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = _active(conn, int(client_id), cleaned)
            if row is None:
                raise ProjectError("project_not_found", 404, NOT_FOUND_DETAIL, NOT_FOUND_FIX)
            if lightning:
                assert_payee_available(conn, client_id=int(client_id), lightning_address=lightning)
            conn.execute(
                "UPDATE projects SET payee_lightning_address = ? WHERE id = ?",
                (lightning, int(row["id"])),
            )
            updated = conn.execute("SELECT * FROM projects WHERE id = ?", (int(row["id"]),)).fetchone()
            view = project_view(conn, updated)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return view


def _project_or_error(conn: sqlite3.Connection, client_id: int, name: str):
    try:
        cleaned = normalize_project_name(name)
    except ProjectError:
        raise ProjectError("project_not_found", 404, NOT_FOUND_DETAIL, NOT_FOUND_FIX) from None
    row = _active(conn, int(client_id), cleaned)
    if row is None:
        raise ProjectError("project_not_found", 404, NOT_FOUND_DETAIL, NOT_FOUND_FIX)
    return row


def _project_message(*, client_id: int, project_name: str, address: str, nonce: str, expires: int) -> str:
    return (
        "Satsgate x402 payee\n"
        "Domain: satsgate\n"
        f"Client: {int(client_id)}\n"
        f"Project: {project_name}\n"
        f"Address: {address}\n"
        f"Nonce: {nonce}\n"
        f"Expires: {int(expires)}\n"
    )


def begin_project_evm_challenge(db_path: str, *, client_id: int, name: str, address: str) -> dict:
    import secrets

    from . import ofac, x402
    from .db_x402 import _refuse_listed_payee

    checksum = x402.checksum_address(address)
    now = int(time.time())
    if ofac.listed(checksum):
        _refuse_listed_payee(db_path, client_id=int(client_id), address=checksum, now=now)
    from . import payee_flags

    if payee_flags.reconnect_blocked(db_path, client_id=int(client_id), address=checksum):
        raise x402.X402Error("payee_not_allowed", status=403)
    nonce = "0x" + secrets.token_hex(16)
    expires = now + int(config.X402_PAYEE_CHALLENGE_SECONDS)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = _project_or_error(conn, int(client_id), name)
            assert_payee_available(conn, client_id=int(client_id), evm_address=checksum)
            message = _project_message(
                client_id=int(client_id),
                project_name=row["name"],
                address=checksum,
                nonce=nonce,
                expires=expires,
            )
            conn.execute(
                """
                UPDATE projects
                SET payee_evm_pending_message = ?, payee_evm_pending_expires = ?
                WHERE id = ?
                """,
                (message, expires, int(row["id"])),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {"address": checksum, "message": message, "expires_at": expires}


def verify_project_evm(
    db_path: str,
    *,
    client_id: int,
    name: str | None = None,
    project_id: int | None = None,
    address: str,
    signature: str,
    consume_connect: bool = False,
    connect_token: str | None = None,
) -> dict:
    from . import ofac, payee_flags, x402
    from .db_x402 import _connect_token_ok, _pending_challenge, _refuse_listed_payee

    now = int(time.time())
    checksum = x402.checksum_address(address)
    if ofac.listed(checksum):
        _refuse_listed_payee(db_path, client_id=int(client_id), address=checksum, now=now)
    if payee_flags.reconnect_blocked(db_path, client_id=int(client_id), address=checksum):
        raise x402.X402Error("payee_not_allowed", status=403)
    with _connect(db_path) as conn:
        if project_id is not None:
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ? AND client_id = ? AND deleted_at IS NULL",
                (int(project_id), int(client_id)),
            ).fetchone()
        else:
            row = _project_or_error(conn, int(client_id), name or "")
    if row is None:
        raise ProjectError("project_not_found", 404, NOT_FOUND_DETAIL, NOT_FOUND_FIX)
    message, _expires = _pending_challenge(row, now)
    if checksum != x402.checksum_address(_address_line(message)):
        raise x402.X402Error("bad_signature", status=400)
    if consume_connect and not _connect_token_ok(row, connect_token, now):
        raise x402.X402Error("connect_link_invalid", status=401)
    kind = x402.verify_payee_control(message, signature, address=checksum, client_id=int(client_id))
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            current = conn.execute("SELECT * FROM projects WHERE id = ?", (int(row["id"]),)).fetchone()
            if current is None or current["deleted_at"] is not None:
                raise ProjectError("project_not_found", 404, NOT_FOUND_DETAIL, NOT_FOUND_FIX)
            if consume_connect and not _connect_token_ok(current, connect_token, now):
                raise x402.X402Error("connect_link_invalid", status=401)
            fresh, _fresh_expires = _pending_challenge(current, now)
            if fresh != message:
                raise x402.X402Error("stale_challenge", status=400)
            assert_payee_available(conn, client_id=int(client_id), evm_address=checksum)
            previous = current["payee_evm_address"]
            rails_cleared = previous is not None and x402.checksum_address(previous) != checksum
            if consume_connect:
                conn.execute(
                    """
                    UPDATE projects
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
                    (checksum, now, kind, message, signature, int(current["id"])),
                )
            else:
                conn.execute(
                    """
                    UPDATE projects
                    SET payee_evm_address = ?,
                        payee_evm_verified_at = ?,
                        payee_evm_kind = ?,
                        payee_evm_message = ?,
                        payee_evm_signature = ?,
                        payee_evm_pending_message = NULL,
                        payee_evm_pending_expires = NULL
                    WHERE id = ?
                    """,
                    (checksum, now, kind, message, signature, int(current["id"])),
                )
            if rails_cleared:
                conn.execute(
                    """
                    UPDATE sites
                    SET x402_paused_at = COALESCE(x402_paused_at, ?),
                        rail_x402 = 0,
                        updated_at = ?
                    WHERE project_id = ? AND client_id = ? AND rail_x402 = 1
                    """,
                    (now, now, int(current["id"]), int(client_id)),
                )
            payee_flags.after_verify(
                conn,
                client_id=int(client_id),
                previous=previous,
                new_address=checksum,
                now=now,
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {
        "address": checksum,
        "kind": kind,
        "rails_cleared": rails_cleared,
        "usdc_resumed_live": 0,
        "usdc_resumed_test": 0,
        "usdc_not_resumed": 0,
        "usdc_paused": 0,
        "usdc_dead_sites": 0,
        "usdc_funded": None,
        "usdc_blocked": None,
        "payee_flagged": False,
    }


def _address_line(message: str) -> str:
    for line in message.splitlines():
        if line.startswith("Address: "):
            return line.removeprefix("Address: ").strip()
    from . import x402

    raise x402.X402Error("stale_challenge", status=400)


def create_project_connect_link(db_path: str, *, client_id: int, name: str) -> dict:
    import secrets

    cleaned = normalize_project_name(name)
    now = int(time.time())
    token = "sgc_" + secrets.token_urlsafe(32)
    expires = now + int(config.PAYEE_CONNECT_SECONDS)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _active(conn, int(client_id), cleaned)
        if row is None:
            conn.execute("ROLLBACK")
            raise ProjectError("project_not_found", 404, NOT_FOUND_DETAIL, NOT_FOUND_FIX)
        conn.execute(
            """
            UPDATE projects
            SET payee_evm_connect_hash = ?, payee_evm_connect_expires = ?
            WHERE id = ?
            """,
            (hash_api_key(token), expires, int(row["id"])),
        )
        conn.execute("COMMIT")
    return {"connect_url": f"{config.CONNECT_PUBLIC_BASE}#t={token}", "expires_at": expires}


def project_for_connect_token(conn: sqlite3.Connection, token_hash: str):
    return conn.execute(
        """
        SELECT p.*, c.payee_flagged_at AS account_flagged_at
        FROM projects p
        JOIN clients c ON c.id = p.client_id
        WHERE p.payee_evm_connect_hash = ? AND p.deleted_at IS NULL
        """,
        (token_hash,),
    ).fetchone()
