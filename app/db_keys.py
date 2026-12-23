"""Restricted API keys (prefix ``sgr_``).

The account key stays on ``clients.api_key_hash`` (prefix ``sg_``) and is the
only credential that can manage the account. A restricted key has one scope.
``paywall`` (the default) can create a paywall challenge, check its status,
and verify it. ``sites:read`` and ``sites:write`` manage the hosted-proxy
site registry. A restricted key cannot top up, change the payee, manage keys,
or read the ledger and other account data.

``resource_prefix``, when set, limits those three calls to resources that
start with the prefix. The comparison is the same case-sensitive
``startswith`` check the paywall uses for resource names.

Per-challenge usage policies live on the challenge row. Per-buyer IP limits
do too: the stored value is a truncated HMAC, and ``api_key_id`` is how a
limit can be scoped to one restricted key. Neither policy is a column on
``api_keys``.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass

from .db import Client, _client_from_row, _connect, hash_api_key

# Account keys are "sg_" + token. Restricted keys are "sgr_" + token.
# Project keys are "sgp_" + token. Machine keys are "sgm_" + token.
# "sgp_" and "sgm_" start with "sg", not "sg_", and key_kind tests those prefixes first.
ACCOUNT_KEY_PREFIX = "sg_"
RESTRICTED_KEY_PREFIX = "sgr_"
PROJECT_KEY_PREFIX = "sgp_"
MACHINE_KEY_PREFIX = "sgm_"
SCOPE_ACCOUNT = "account"
SCOPE_PAYWALL = "paywall"
SCOPE_SITES_READ = "sites:read"
SCOPE_SITES_WRITE = "sites:write"
SCOPE_PROJECT = "project"
SCOPE_MACHINE = "machine"
RESTRICTED_SCOPES = frozenset({SCOPE_PAYWALL, SCOPE_SITES_READ, SCOPE_SITES_WRITE})
ACCOUNT_SCOPES = frozenset({SCOPE_ACCOUNT, SCOPE_MACHINE})
MAX_ACTIVE_RESTRICTED_KEYS = 50
_LABEL_MAX = 64
_PREFIX_MAX = 200
# last_used_at is stamped at most this often. Revocation is still checked on every request.
_LAST_USED_INTERVAL_SECONDS = 60
_DISPLAY_PREFIX_LEN = 8


class AuthError(Exception):
    """The presented API key is missing, unknown, or revoked."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Principal:
    """Caller identity. ``api_key_id`` is None for the account key."""

    client: Client
    api_key_id: int | None
    scope: str
    resource_prefix: str | None
    label: str | None
    project_id: int | None = None
    project_name: str | None = None
    machine_id: int | None = None
    machine_name: str | None = None
    installation_id: int | None = None


def key_kind(api_key: str) -> str | None:
    """Return ``project``, ``machine``, ``restricted``, ``account``, or None.

    ``sgp_`` and ``sgm_`` are tested before ``sg_``. A project or machine key is not an account key.
    """
    if api_key.startswith(PROJECT_KEY_PREFIX):
        return "project"
    if api_key.startswith(MACHINE_KEY_PREFIX):
        return "machine"
    if api_key.startswith(RESTRICTED_KEY_PREFIX):
        return "restricted"
    if api_key.startswith(ACCOUNT_KEY_PREFIX):
        return "account"
    return None


def _reject_controls(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def clean_label(label: str) -> str:
    text = label.strip()
    if not text or len(text) > _LABEL_MAX or _reject_controls(text):
        raise ValueError("invalid_label")
    return text


def clean_resource_prefix(prefix: str | None) -> str | None:
    if prefix is None:
        return None
    text = prefix.strip()
    if not text:
        return None
    if len(text) > _PREFIX_MAX or _reject_controls(text):
        raise ValueError("invalid_resource_prefix")
    return text


def new_restricted_api_key() -> str:
    return RESTRICTED_KEY_PREFIX + secrets.token_urlsafe(32)


def new_project_api_key() -> str:
    """Random project key. It is not derived from the account key."""
    return PROJECT_KEY_PREFIX + secrets.token_urlsafe(32)


def new_machine_api_key() -> str:
    """Random machine key. It is not derived from the account key."""
    return MACHINE_KEY_PREFIX + secrets.token_urlsafe(32)


def _public_key(row) -> dict:
    last_used = row["last_used_at"]
    revoked = row["revoked_at"]
    return {
        "id": int(row["id"]),
        "label": row["label"],
        "prefix": row["key_prefix"],
        "scope": row["scope"],
        "resource_prefix": row["resource_prefix"],
        "created_at": int(row["created_at"]),
        "last_used_at": int(last_used) if last_used is not None else None,
        "revoked_at": int(revoked) if revoked is not None else None,
    }


def _principal_from_restricted(row) -> Principal:
    return Principal(
        client=_client_from_row(row, id_key="client_id"),
        api_key_id=int(row["id"]),
        scope=str(row["scope"]),
        resource_prefix=row["resource_prefix"],
        label=row["label"],
    )


def _lookup_project(conn, key_hash: str):
    return conn.execute(
        """
        SELECT
          k.id, k.client_id, k.label, k.scope, k.resource_prefix, k.revoked_at, k.last_used_at,
          k.project_id, k.installation_id, p.name AS project_name, p.deleted_at AS project_deleted_at,
          c.credits, c.balance_msat, c.payee_lightning_address, c.suspended_at, c.payee_flagged_at
        FROM api_keys k
        JOIN clients c ON c.id = k.client_id
        JOIN projects p ON p.id = k.project_id AND p.client_id = k.client_id
        WHERE k.key_hash = ? AND k.scope = 'project'
        """,
        (key_hash,),
    ).fetchone()


def _principal_from_project(row) -> Principal:
    installation_id = row["installation_id"] if "installation_id" in row.keys() else None
    return Principal(
        client=_client_from_row(row, id_key="client_id"),
        api_key_id=int(row["id"]),
        scope=SCOPE_PROJECT,
        resource_prefix=None,
        label=row["label"],
        project_id=int(row["project_id"]),
        project_name=str(row["project_name"]),
        installation_id=None if installation_id is None else int(installation_id),
    )


def _lookup_machine(conn, key_hash: str):
    return conn.execute(
        """
        SELECT
          k.id, k.client_id, k.label, k.scope, k.resource_prefix, k.revoked_at, k.last_used_at,
          k.machine_id, m.name AS machine_name, m.removed_at AS machine_removed_at, m.last_seen_at AS machine_last_seen_at,
          c.credits, c.balance_msat, c.payee_lightning_address, c.suspended_at, c.payee_flagged_at
        FROM api_keys k
        JOIN clients c ON c.id = k.client_id
        JOIN machines m ON m.id = k.machine_id AND m.client_id = k.client_id
        WHERE k.key_hash = ? AND k.scope = 'machine'
        """,
        (key_hash,),
    ).fetchone()


def _principal_from_machine(row) -> Principal:
    return Principal(
        client=_client_from_row(row, id_key="client_id"),
        api_key_id=int(row["id"]),
        scope=SCOPE_MACHINE,
        resource_prefix=None,
        label=row["label"],
        machine_id=int(row["machine_id"]),
        machine_name=str(row["machine_name"]),
    )


def _lookup_restricted(conn, key_hash: str):
    return conn.execute(
        """
        SELECT
          k.id, k.client_id, k.label, k.scope, k.resource_prefix, k.revoked_at, k.last_used_at,
          c.credits, c.balance_msat, c.payee_lightning_address, c.suspended_at, c.payee_flagged_at
        FROM api_keys k
        JOIN clients c ON c.id = k.client_id
        WHERE k.key_hash = ?
        """,
        (key_hash,),
    ).fetchone()


def _touch_last_used(conn, row, now: int) -> None:
    previous = row["last_used_at"]
    if previous is not None and int(previous) >= now - _LAST_USED_INTERVAL_SECONDS:
        return
    conn.execute(
        "UPDATE api_keys SET last_used_at = ? WHERE id = ? AND revoked_at IS NULL",
        (now, int(row["id"])),
    )


def _touch_machine_seen(conn, machine_id: int, previous, now: int) -> None:
    if previous is not None and int(previous) >= now - _LAST_USED_INTERVAL_SECONDS:
        return
    conn.execute(
        "UPDATE machines SET last_seen_at = ? WHERE id = ? AND removed_at IS NULL",
        (now, int(machine_id)),
    )


def _touch_installation_seen(conn, installation_id: int, now: int) -> None:
    row = conn.execute(
        """
        SELECT i.last_seen_at, i.machine_id, m.last_seen_at AS machine_last_seen_at, m.removed_at
        FROM installations i
        JOIN machines m ON m.id = i.machine_id
        WHERE i.id = ? AND i.deleted_at IS NULL
        """,
        (int(installation_id),),
    ).fetchone()
    if row is None:
        return
    previous = row["last_seen_at"]
    if previous is None or int(previous) < now - _LAST_USED_INTERVAL_SECONDS:
        conn.execute(
            "UPDATE installations SET last_seen_at = ? WHERE id = ? AND deleted_at IS NULL",
            (now, int(installation_id)),
        )
    _touch_machine_seen(conn, int(row["machine_id"]), row["machine_last_seen_at"], now)


def client_for_rate_limit(db_path: str, api_key: str) -> Client | None:
    """Active account or restricted key, for rate-limit buckets. Does not record use."""
    if not api_key:
        return None
    kind = key_kind(api_key)
    key_hash = hash_api_key(api_key)
    with _connect(db_path) as conn:
        if kind == "account":
            row = conn.execute(
                "SELECT id, credits, balance_msat, payee_lightning_address FROM clients WHERE api_key_hash = ?",
                (key_hash,),
            ).fetchone()
            if not row:
                return None
            return Client(
                id=int(row["id"]),
                credits=int(row["credits"]),
                payee_lightning_address=row["payee_lightning_address"],
                balance_msat=int(row["balance_msat"] or 0),
            )
        if kind == "restricted":
            row = _lookup_restricted(conn, key_hash)
            if not row or row["revoked_at"] is not None:
                return None
            return _principal_from_restricted(row).client
        if kind == "project":
            row = _lookup_project(conn, key_hash)
            if not row or row["revoked_at"] is not None or row["project_deleted_at"] is not None:
                return None
            return _principal_from_project(row).client
        if kind == "machine":
            row = _lookup_machine(conn, key_hash)
            if not row or row["revoked_at"] is not None or row["machine_removed_at"] is not None:
                return None
            return _principal_from_machine(row).client
    return None


def authenticate(db_path: str, api_key: str) -> Principal:
    """Resolve a presented key. Raises AuthError(invalid_api_key | api_key_revoked)."""
    if not api_key:
        raise AuthError("invalid_api_key")
    kind = key_kind(api_key)
    key_hash = hash_api_key(api_key)
    now = int(time.time())
    with _connect(db_path) as conn:
        if kind == "account":
            row = conn.execute(
                """
                SELECT id, credits, balance_msat, payee_lightning_address, suspended_at, payee_flagged_at
                FROM clients WHERE api_key_hash = ?
                """,
                (key_hash,),
            ).fetchone()
            if not row:
                raise AuthError("invalid_api_key")
            return Principal(
                client=_client_from_row(row),
                api_key_id=None,
                scope=SCOPE_ACCOUNT,
                resource_prefix=None,
                label=None,
            )
        if kind == "project":
            row = _lookup_project(conn, key_hash)
            if not row or row["revoked_at"] is not None or row["project_deleted_at"] is not None:
                raise AuthError("invalid_api_key")
            _touch_last_used(conn, row, now)
            principal = _principal_from_project(row)
            if principal.installation_id is not None:
                _touch_installation_seen(conn, principal.installation_id, now)
            return principal
        if kind == "machine":
            row = _lookup_machine(conn, key_hash)
            if not row or row["revoked_at"] is not None or row["machine_removed_at"] is not None:
                raise AuthError("invalid_api_key")
            _touch_last_used(conn, row, now)
            _touch_machine_seen(conn, int(row["machine_id"]), row["machine_last_seen_at"], now)
            return _principal_from_machine(row)
        if kind != "restricted":
            raise AuthError("invalid_api_key")
        row = _lookup_restricted(conn, key_hash)
        if not row:
            raise AuthError("invalid_api_key")
        if row["revoked_at"] is not None:
            raise AuthError("api_key_revoked")
        _touch_last_used(conn, row, now)
        return _principal_from_restricted(row)


def create_restricted_key(
    db_path: str,
    *,
    client_id: int,
    label: str,
    resource_prefix: str | None,
    scope: str = SCOPE_PAYWALL,
) -> dict:
    """Insert a restricted key. The plaintext ``api_key`` is returned only from here."""
    if scope not in RESTRICTED_SCOPES:
        raise ValueError("invalid_scope")
    label = clean_label(label)
    resource_prefix = clean_resource_prefix(resource_prefix)
    if scope != SCOPE_PAYWALL and resource_prefix:
        raise ValueError("resource_prefix_not_allowed")
    api_key = new_restricted_api_key()
    now = int(time.time())
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        owner = conn.execute("SELECT id FROM clients WHERE id = ?", (int(client_id),)).fetchone()
        if not owner:
            conn.execute("ROLLBACK")
            raise ValueError("client does not exist")
        active = conn.execute(
            """
            SELECT COUNT(*) FROM api_keys
            WHERE client_id = ? AND revoked_at IS NULL AND scope NOT IN ('project', 'machine')
            """,
            (int(client_id),),
        ).fetchone()
        if active and int(active[0]) >= MAX_ACTIVE_RESTRICTED_KEYS:
            conn.execute("ROLLBACK")
            raise ValueError("too_many_api_keys")
        cur = conn.execute(
            """
            INSERT INTO api_keys(
              client_id, key_hash, key_prefix, label, scope, resource_prefix, created_at
            )
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(client_id),
                hash_api_key(api_key),
                api_key[:_DISPLAY_PREFIX_LEN],
                label,
                scope,
                resource_prefix,
                now,
            ),
        )
        key_id = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM api_keys WHERE id = ?", (key_id,)).fetchone()
        public = _public_key(row)
        conn.execute("COMMIT")
    public["api_key"] = api_key
    return public


def list_restricted_keys(db_path: str, *, client_id: int, include_revoked: bool) -> list[dict]:
    sql = "SELECT * FROM api_keys WHERE client_id = ? AND scope NOT IN ('project', 'machine')"
    params: list = [int(client_id)]
    if not include_revoked:
        sql += " AND revoked_at IS NULL"
    sql += " ORDER BY id DESC"
    with _connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_public_key(row) for row in rows]


def revoke_restricted_key(db_path: str, *, client_id: int, key_id: int) -> dict | None:
    """Revoke one of this client's keys. None when the id is not theirs. Idempotent."""
    now = int(time.time())
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM api_keys WHERE id = ? AND client_id = ? AND scope != 'machine'",
            (int(key_id), int(client_id)),
        ).fetchone()
        if not row:
            conn.execute("ROLLBACK")
            return None
        if row["revoked_at"] is None:
            conn.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (now, int(key_id)),
            )
            row = conn.execute(
                "SELECT * FROM api_keys WHERE id = ? AND client_id = ?",
                (int(key_id), int(client_id)),
            ).fetchone()
        public = _public_key(row)
        conn.execute("COMMIT")
    return public
