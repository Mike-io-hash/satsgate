"""Machines, installations, per-installation configuration, and machine link codes.

Satsgate never connects to a machine. This module stores keys, ids, and
configuration only. It does not open a network connection.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import time
from urllib.parse import urlsplit

from . import config, db_keys, site_secret
from .db import _connect, hash_api_key
from .db_projects import normalize_project_name

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
LINK_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"
_MACHINE_REF = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_NAME_OK = re.compile(r"^[\w. -]{1,40}$", re.UNICODE)
_CONFIG_MAX_BYTES = 64 * 1024
_HISTORY_KEEP = 50
_SUMMARY_MAX = 200
_LINK_GRACE_SECONDS = 300
_CLEANUP_LIMIT = 500
_DAY = 24 * 60 * 60
_MODES = frozenset({"proxy", "protect", "sdk", "gate"})
_KINDS = frozenset({"api", "mcp"})
_USDC = frozenset({"off", "on", "test"})
_DETECTION = frozenset({"ok", "pending_unreachable", "pending_no_listing"})
_CONFIG_FIELDS = frozenset(
    {"schema", "mode", "kind", "service_url", "usdc", "routes", "default_price_sats", "detection", "public_url"}
)
_PUBLIC_URL_MAX = 2048
_PUBLIC_URL_DETAIL = (
    "public_url must be an http or https origin with no path, query, or fragment "
    "(for example: https://api.example.com)."
)
_PUBLIC_URL_FIX = "Set public_url to your proxy's public URL, or omit it."
_ROUTE_FIELDS = frozenset({"path", "price_sats", "price_usd"})
_SYNC_WARNING = re.compile(r"^[a-z0-9_.-]{0,64}$")
_PROJECT_FOLDER_MAX = 512

MACHINE_REMOVED_FIX = "This machine was removed from the account. Link it again with a new link code."
LINK_EXPIRED_DETAIL = "That code expired. Run init again on that machine to get a new one."
LINK_MISSING_DETAIL = "No machine is waiting with that code. Check the code shown on the new machine."
APPROVE_AT = (
    "On a machine that already has your account, open the Satsgate Dashboard and choose m) machines, then a) approve."
)
MACHINE_ROTATE_ACCOUNT_DETAIL = (
    "This machine API key can manage this account from this machine. "
    "To rotate only this machine's key, call POST /v1/machines/self/rotate-key."
)


class MachineError(Exception):
    def __init__(
        self,
        code: str,
        status: int,
        detail: str,
        fix: str,
        **extra: object,
    ) -> None:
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


def _now() -> int:
    return int(time.time())


def _reject_controls(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def clean_machine_name(name: object) -> str:
    if not isinstance(name, str):
        raise MachineError(
            "invalid_machine_name",
            400,
            "Machine name must be 1 to 40 characters: letters, digits, spaces, dots, underscores, or hyphens.",
            "Send a name such as notebook and call the same endpoint again.",
        )
    text = name.strip()
    if (
        not text
        or len(text) > 40
        or _reject_controls(text)
        or _NAME_OK.fullmatch(text) is None
        or not any(ch.isalnum() or ch in " ._-" for ch in text)
    ):
        raise MachineError(
            "invalid_machine_name",
            400,
            "Machine name must be 1 to 40 characters: letters, digits, spaces, dots, underscores, or hyphens.",
            "Send a name such as notebook and call the same endpoint again.",
        )
    for ch in text:
        if ch.isalnum() or ch in " ._-" :
            continue
        raise MachineError(
            "invalid_machine_name",
            400,
            "Machine name must be 1 to 40 characters: letters, digits, spaces, dots, underscores, or hyphens.",
            "Send a name such as notebook and call the same endpoint again.",
        )
    return text


def clean_machine_ref(value: object) -> str:
    if not isinstance(value, str) or _MACHINE_REF.fullmatch(value) is None:
        raise MachineError(
            "invalid_machine_ref",
            400,
            "machine_ref must be 16 to 64 characters of letters, digits, underscore, or hyphen.",
            "Generate machine_ref once, keep it in ~/.satsgate, and call POST /v1/machines/register again.",
        )
    return value


def new_public_id() -> str:
    return "".join(secrets.choice(CROCKFORD) for _ in range(26))


def normalize_link_code(code: object) -> str:
    if not isinstance(code, str):
        raise MachineError(
            "link_code_not_found",
            404,
            LINK_MISSING_DETAIL,
            "Check the code shown on the new machine and call POST /v1/machine-links/preview again.",
        )
    text = "".join(ch for ch in code.upper() if ch not in {"-", " "})
    if len(text) != 6 or any(ch not in LINK_ALPHABET for ch in text):
        raise MachineError(
            "link_code_not_found",
            404,
            LINK_MISSING_DETAIL,
            "Check the code shown on the new machine and call POST /v1/machine-links/preview again.",
        )
    return text


def format_link_code(normalized: str) -> str:
    return f"{normalized[:3]}-{normalized[3:]}"


def hash_link_code(normalized: str) -> str:
    return hashlib.sha256(normalized.encode("ascii")).hexdigest()


def hash_poll_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _optional_text(row, name: str) -> str | None:
    try:
        value = row[name]
    except (IndexError, KeyError):
        return None
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_int(row, name: str) -> int | None:
    try:
        value = row[name]
    except (IndexError, KeyError):
        return None
    if value is None:
        return None
    return int(value)


def clean_project_folder(value: object) -> str | None:
    if value is None:
        return None
    text = "".join(ch for ch in str(value) if ord(ch) >= 32 and ord(ch) != 127).strip()
    if not text:
        return None
    return text[:_PROJECT_FOLDER_MAX]


def parse_sync_warning(value: object) -> tuple[bool, str | None]:
    """(apply, stored). Invalid values are ignored so a poll never fails."""
    if value is None:
        return False, None
    text = str(value).strip()
    if text == "":
        return True, None
    if len(text) > 64 or _SYNC_WARNING.fullmatch(text) is None:
        return False, None
    return True, text


def _installation_extra(row) -> dict:
    return {
        "last_sync_warning": _optional_text(row, "last_sync_warning"),
        "project_folder": _optional_text(row, "project_folder"),
    }


def _versions_of(row) -> dict | None:
    raw = _optional_text(row, "versions_json")
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _machine_view(row) -> dict:
    last_seen = row["last_seen_at"]
    return {
        "id": int(row["id"]),
        "public_id": row["public_id"],
        "name": row["name"],
        "created_at": int(row["created_at"]),
        "last_seen_at": None if last_seen is None else int(last_seen),
        "invocation_style": _optional_text(row, "invocation_style"),
        "python_command": _optional_text(row, "python_command"),
        "versions": _versions_of(row),
    }


def _active_machine(conn, client_id: int, machine_id: int):
    return conn.execute(
        """
        SELECT * FROM machines
        WHERE id = ? AND client_id = ? AND removed_at IS NULL
        """,
        (int(machine_id), int(client_id)),
    ).fetchone()


def _machine_missing() -> MachineError:
    return MachineError(
        "machine_not_found",
        404,
        "No active machine with that id was found in this account.",
        "List machines with GET /v1/machines.",
    )


def _installation_missing() -> MachineError:
    return MachineError(
        "installation_not_found",
        404,
        "No active installation with that id was found in this account.",
        "List installations with GET /v1/installations.",
    )


def _count_machines(conn, client_id: int) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM machines WHERE client_id = ? AND removed_at IS NULL",
        (int(client_id),),
    ).fetchone()
    return int(row[0]) if row else 0


def _machine_limit() -> MachineError:
    cap = int(config.MACHINES_MAX_PER_ACCOUNT)
    return MachineError(
        "machine_limit",
        409,
        f"This account already has {cap} machines, the most it can have.",
        "Remove a machine you no longer use with DELETE /v1/machines/{id}, then try again.",
    )


def _live_machine_key(conn, machine_id: int):
    return conn.execute(
        """
        SELECT id FROM api_keys
        WHERE machine_id = ? AND scope = 'machine' AND revoked_at IS NULL
        LIMIT 1
        """,
        (int(machine_id),),
    ).fetchone()


def _insert_machine_key(conn, *, client_id: int, machine_id: int, name: str, now: int) -> str:
    api_key = db_keys.new_machine_api_key()
    conn.execute(
        """
        INSERT INTO api_keys(
          client_id, key_hash, key_prefix, label, scope, resource_prefix, created_at, machine_id
        ) VALUES(?, ?, ?, ?, 'machine', NULL, ?, ?)
        """,
        (
            int(client_id),
            hash_api_key(api_key),
            api_key[: db_keys._DISPLAY_PREFIX_LEN],
            f"machine:{name}",
            now,
            int(machine_id),
        ),
    )
    return api_key


def _insert_installation_key(conn, *, client_id: int, project_id: int, installation_id: int, project: str, now: int) -> str:
    api_key = db_keys.new_project_api_key()
    conn.execute(
        """
        INSERT INTO api_keys(
          client_id, key_hash, key_prefix, label, scope, resource_prefix, created_at, project_id, installation_id
        ) VALUES(?, ?, ?, ?, 'project', NULL, ?, ?, ?)
        """,
        (
            int(client_id),
            hash_api_key(api_key),
            api_key[: db_keys._DISPLAY_PREFIX_LEN],
            f"installation:{project}",
            now,
            int(project_id),
            int(installation_id),
        ),
    )
    return api_key


def _config_row(conn, installation_id: int):
    return conn.execute(
        "SELECT * FROM installation_configs WHERE installation_id = ?",
        (int(installation_id),),
    ).fetchone()


def _canonical_config(document: dict) -> str:
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _invalid_public_url() -> MachineError:
    return MachineError(
        "invalid_config",
        400,
        _PUBLIC_URL_DETAIL,
        _PUBLIC_URL_FIX,
        field="public_url",
    )


def normalize_public_url(value: object) -> str:
    """Return a canonical http(s) origin, or raise invalid_config for public_url."""
    if not isinstance(value, str):
        raise _invalid_public_url()
    text = value.strip()
    if not text or len(text) > _PUBLIC_URL_MAX or _reject_controls(text):
        raise _invalid_public_url()
    parts = urlsplit(text)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise _invalid_public_url()
    if parts.username or parts.password:
        raise _invalid_public_url()
    if parts.query or parts.fragment:
        raise _invalid_public_url()
    if parts.path not in {"", "/"}:
        raise _invalid_public_url()
    return f"{parts.scheme}://{parts.netloc}"


def validate_config(document: object) -> dict:
    if not isinstance(document, dict):
        raise MachineError(
            "invalid_config",
            400,
            "config must be a JSON object.",
            "Send schema 1 with mode, kind, service_url, usdc, routes, default_price_sats, and detection.",
        )
    unknown = sorted(set(document) - _CONFIG_FIELDS)
    if unknown:
        field = unknown[0]
        raise MachineError(
            "invalid_config",
            400,
            f"Unknown field {field}.",
            "Remove that field and send the configuration again.",
            field=field,
        )
    if document.get("schema") != 1:
        raise MachineError(
            "invalid_config",
            400,
            "schema must be 1.",
            "Set schema to 1 and send the configuration again.",
            field="schema",
        )
    mode = document.get("mode")
    if mode not in _MODES:
        raise MachineError(
            "invalid_config",
            400,
            "mode must be proxy, protect, sdk, or gate.",
            "Set mode to one of those values and send the configuration again.",
            field="mode",
        )
    kind = document.get("kind")
    if kind not in _KINDS:
        raise MachineError(
            "invalid_config",
            400,
            "kind must be api or mcp.",
            "Set kind to api or mcp and send the configuration again.",
            field="kind",
        )
    usdc = document.get("usdc")
    if usdc not in _USDC:
        raise MachineError(
            "invalid_config",
            400,
            "usdc must be off, on, or test.",
            "Set usdc to off, on, or test and send the configuration again.",
            field="usdc",
        )
    detection = document.get("detection")
    if detection not in _DETECTION:
        raise MachineError(
            "invalid_config",
            400,
            "detection must be ok, pending_unreachable, or pending_no_listing.",
            "Set detection to one of those values and send the configuration again.",
            field="detection",
        )
    service_url = document.get("service_url", None)
    if service_url is not None:
        if not isinstance(service_url, str) or not service_url or len(service_url) > 2048:
            raise MachineError(
                "invalid_config",
                400,
                "service_url must be an http or https URL of at most 2048 characters, or null.",
                "Set service_url to the local service address, or null.",
                field="service_url",
            )
        parts = urlsplit(service_url)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise MachineError(
                "invalid_config",
                400,
                "service_url must be an http or https URL of at most 2048 characters, or null.",
                "Set service_url to the local service address, or null.",
                field="service_url",
            )
    default_price = document.get("default_price_sats", None)
    if default_price is not None and (
        not isinstance(default_price, int) or isinstance(default_price, bool) or default_price < 0 or default_price > 1_000_000
    ):
        raise MachineError(
            "invalid_config",
            400,
            "default_price_sats must be an integer from 0 to 1000000, or null.",
            "Set default_price_sats to a whole number of sats, or null.",
            field="default_price_sats",
        )
    routes = document.get("routes")
    if not isinstance(routes, list) or len(routes) > 500:
        raise MachineError(
            "invalid_config",
            400,
            "routes must be a list of at most 500 items.",
            "Send at most 500 routes or tools.",
            field="routes",
        )
    cleaned_routes = []
    for index, item in enumerate(routes):
        if not isinstance(item, dict):
            raise MachineError(
                "invalid_config",
                400,
                f"routes[{index}] must be an object.",
                "Each route needs a path and a price_sats.",
                field="routes",
            )
        extra = sorted(set(item) - _ROUTE_FIELDS)
        if extra:
            raise MachineError(
                "invalid_config",
                400,
                f"Unknown field {extra[0]}.",
                "Remove that field and send the configuration again.",
                field=extra[0],
            )
        path = item.get("path")
        if not isinstance(path, str) or not path or len(path) > 200 or _reject_controls(path):
            raise MachineError(
                "invalid_config",
                400,
                "path must be 1 to 200 characters.",
                "Use the route path, or the tool name for MCP.",
                field="path",
            )
        price = item.get("price_sats", None)
        if price is not None and (
            not isinstance(price, int) or isinstance(price, bool) or price < 0 or price > 1_000_000
        ):
            raise MachineError(
                "invalid_config",
                400,
                "price_sats must be an integer from 0 to 1000000, or null.",
                "Set price_sats to a whole number of sats, 0 for free, or null.",
                field="price_sats",
            )
        cleaned = {"path": path, "price_sats": price}
        if "price_usd" in item:
            price_usd = item["price_usd"]
            if not isinstance(price_usd, str) or not price_usd or len(price_usd) > 32 or _reject_controls(price_usd):
                raise MachineError(
                    "invalid_config",
                    400,
                    "price_usd must be a short decimal string.",
                    "Send price_usd as a string such as 0.01.",
                    field="price_usd",
                )
            cleaned["price_usd"] = price_usd
        cleaned_routes.append(cleaned)
    cleaned_doc = {
        "schema": 1,
        "mode": mode,
        "kind": kind,
        "service_url": service_url,
        "usdc": usdc,
        "routes": cleaned_routes,
        "default_price_sats": default_price,
        "detection": detection,
    }
    if "public_url" in document:
        public_url = document.get("public_url")
        if public_url is not None:
            cleaned_doc["public_url"] = normalize_public_url(public_url)
    encoded = _canonical_config(cleaned_doc)
    if len(encoded.encode("utf-8")) > _CONFIG_MAX_BYTES:
        raise MachineError(
            "invalid_config",
            400,
            "The configuration is larger than 64 KiB.",
            "Reduce the number of routes or tools and send the configuration again.",
        )
    return cleaned_doc


def _store_config(
    conn,
    *,
    installation_id: int,
    document: dict,
    revision: int,
    now: int,
    machine_id: int | None,
    machine_name: str | None,
    kind: str,
    summary: str | None,
) -> None:
    payload = _canonical_config(document)
    conn.execute(
        """
        INSERT INTO installation_configs(
          installation_id, revision, config_json, updated_at,
          updated_by_machine_id, updated_by_machine_name, updated_by_kind
        ) VALUES(?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(installation_id) DO UPDATE SET
          revision = excluded.revision,
          config_json = excluded.config_json,
          updated_at = excluded.updated_at,
          updated_by_machine_id = excluded.updated_by_machine_id,
          updated_by_machine_name = excluded.updated_by_machine_name,
          updated_by_kind = excluded.updated_by_kind
        """,
        (int(installation_id), int(revision), payload, now, machine_id, machine_name, kind),
    )
    conn.execute(
        """
        INSERT INTO installation_config_changes(
          installation_id, revision, changed_at, changed_by_machine_id, changed_by_machine_name, summary
        ) VALUES(?, ?, ?, ?, ?, ?)
        """,
        (int(installation_id), int(revision), now, machine_id, machine_name, summary),
    )
    conn.execute(
        """
        DELETE FROM installation_config_changes
        WHERE installation_id = ? AND id NOT IN (
          SELECT id FROM installation_config_changes
          WHERE installation_id = ?
          ORDER BY revision DESC, id DESC
          LIMIT ?
        )
        """,
        (int(installation_id), int(installation_id), _HISTORY_KEEP),
    )


def _ensure_installation(conn, *, client_id: int, project_id: int, machine_id: int, now: int) -> tuple[sqlite3.Row, bool]:
    row = conn.execute(
        """
        SELECT * FROM installations
        WHERE project_id = ? AND machine_id = ? AND deleted_at IS NULL
        """,
        (int(project_id), int(machine_id)),
    ).fetchone()
    if row is not None:
        return row, False
    cap = int(config.INSTALLATIONS_MAX_PER_MACHINE)
    count = conn.execute(
        "SELECT COUNT(*) FROM installations WHERE machine_id = ? AND deleted_at IS NULL",
        (int(machine_id),),
    ).fetchone()
    if count and int(count[0]) >= cap:
        raise MachineError(
            "installation_limit",
            409,
            f"This machine already has {cap} installations, the most it can have.",
            "Remove an installation you no longer need, then try again.",
        )
    cur = conn.execute(
        """
        INSERT INTO installations(client_id, project_id, machine_id, created_at)
        VALUES(?, ?, ?, ?)
        """,
        (int(client_id), int(project_id), int(machine_id), now),
    )
    created = conn.execute("SELECT * FROM installations WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    return created, True


def _copy_source_config(conn, *, client_id: int, project_id: int, exclude_installation_id: int):
    return conn.execute(
        """
        SELECT c.* FROM installation_configs c
        JOIN installations i ON i.id = c.installation_id
        WHERE i.client_id = ? AND i.project_id = ? AND i.deleted_at IS NULL AND i.id != ?
        ORDER BY c.updated_at DESC, c.installation_id DESC
        LIMIT 1
        """,
        (int(client_id), int(project_id), int(exclude_installation_id)),
    ).fetchone()


def register_machine(
    db_path: str,
    *,
    client_id: int,
    machine_ref: str,
    name: str | None,
    issue_key: bool,
    installations: list,
    caller_machine_id: int | None,
    caller_machine_name: str | None,
) -> tuple[int, dict]:
    machine_ref = clean_machine_ref(machine_ref)
    cleaned_name = clean_machine_name(name) if name is not None else None
    now = _now()
    issued_key = None
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            existing = conn.execute(
                "SELECT * FROM machines WHERE client_id = ? AND machine_ref = ?",
                (int(client_id), machine_ref),
            ).fetchone()
            created = False
            if existing is not None and existing["removed_at"] is not None:
                raise MachineError("machine_removed", 409, MACHINE_REMOVED_FIX, MACHINE_REMOVED_FIX)
            if existing is None:
                if _count_machines(conn, client_id) >= int(config.MACHINES_MAX_PER_ACCOUNT):
                    raise _machine_limit()
                public_id = new_public_id()
                label = cleaned_name or "machine"
                cur = conn.execute(
                    """
                    INSERT INTO machines(client_id, public_id, machine_ref, name, created_at, last_seen_at, linked_via)
                    VALUES(?, ?, ?, ?, ?, ?, 'register')
                    """,
                    (int(client_id), public_id, machine_ref, label, now, now),
                )
                machine = conn.execute("SELECT * FROM machines WHERE id = ?", (int(cur.lastrowid),)).fetchone()
                created = True
                if issue_key:
                    issued_key = _insert_machine_key(
                        conn, client_id=client_id, machine_id=int(machine["id"]), name=label, now=now
                    )
            else:
                machine = existing
                if cleaned_name and cleaned_name != machine["name"]:
                    # Registration does not rename. Keep the stored name.
                    pass
                if issue_key and _live_machine_key(conn, int(machine["id"])) is None:
                    issued_key = _insert_machine_key(
                        conn,
                        client_id=client_id,
                        machine_id=int(machine["id"]),
                        name=str(machine["name"]),
                        now=now,
                    )
            installation_views = []
            skipped = []
            writer_id = int(machine["id"])
            writer_name = str(machine["name"])
            for item in installations:
                if not isinstance(item, dict):
                    raise MachineError(
                        "invalid_arguments",
                        400,
                        "Each installations item must be an object with project and optional config.",
                        "Send installations as a list of objects and call POST /v1/machines/register again.",
                    )
                project_name = item.get("project")
                try:
                    cleaned_project = normalize_project_name(project_name)
                except Exception:
                    skipped.append({"project": project_name, "reason": "project_not_found"})
                    continue
                project = conn.execute(
                    """
                    SELECT * FROM projects
                    WHERE client_id = ? AND name = ? AND deleted_at IS NULL
                    """,
                    (int(client_id), cleaned_project),
                ).fetchone()
                if project is None:
                    skipped.append({"project": cleaned_project, "reason": "project_not_found"})
                    continue
                installation, inst_created = _ensure_installation(
                    conn,
                    client_id=client_id,
                    project_id=int(project["id"]),
                    machine_id=int(machine["id"]),
                    now=now,
                )
                stored = _config_row(conn, int(installation["id"]))
                if item.get("config") is not None and stored is None:
                    document = validate_config(item.get("config"))
                    _store_config(
                        conn,
                        installation_id=int(installation["id"]),
                        document=document,
                        revision=1,
                        now=now,
                        machine_id=writer_id,
                        machine_name=writer_name,
                        kind="register",
                        summary=None,
                    )
                    stored = _config_row(conn, int(installation["id"]))
                installation_views.append(
                    {
                        "id": int(installation["id"]),
                        "project": cleaned_project,
                        "created": inst_created,
                        "config_revision": 0 if stored is None else int(stored["revision"]),
                    }
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    body = {
        "ok": True,
        "created": created,
        "machine": _machine_view(machine),
        "installations": installation_views,
        "skipped": skipped,
    }
    if issued_key is not None:
        body["machine_key"] = issued_key
    status = 201 if created else 200
    return status, body


def list_machines(db_path: str, *, client_id: int, caller_machine_id: int | None) -> dict:
    now = _now()
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM machines
            WHERE client_id = ? AND removed_at IS NULL
            ORDER BY created_at ASC, id ASC
            """,
            (int(client_id),),
        ).fetchall()
        machines = []
        for row in rows:
            count = conn.execute(
                "SELECT COUNT(*) FROM installations WHERE machine_id = ? AND deleted_at IS NULL",
                (int(row["id"]),),
            ).fetchone()
            view = _machine_view(row)
            view["installations_count"] = int(count[0]) if count else 0
            view["this_machine"] = caller_machine_id is not None and int(row["id"]) == int(caller_machine_id)
            machines.append(view)
        pending = conn.execute(
            """
            SELECT c.code_display, c.suggested_name, c.created_at, c.expires_at, r.reviewed_at
            FROM machine_link_reviews r
            JOIN machine_link_codes c ON c.id = r.link_id
            WHERE r.client_id = ? AND c.status = 'pending' AND c.expires_at > ?
            ORDER BY r.reviewed_at ASC, c.id ASC
            """,
            (int(client_id), now),
        ).fetchall()
    pending_links = []
    for row in pending:
        shown = _decrypt_display(row["code_display"])
        if not shown:
            continue
        pending_links.append(
            {
                "code": shown,
                "suggested_name": row["suggested_name"],
                "requested_at": int(row["created_at"]),
                "expires_at": int(row["expires_at"]),
                "reviewed_at": int(row["reviewed_at"]),
            }
        )
    return {"ok": True, "machines": machines, "pending_links": pending_links}


def get_machine(db_path: str, *, client_id: int, machine_id: int) -> dict:
    with _connect(db_path) as conn:
        row = _active_machine(conn, client_id, machine_id)
        if row is None:
            raise _machine_missing()
        installations = conn.execute(
            """
            SELECT i.*, p.name AS project_name, c.revision, c.config_json
            FROM installations i
            JOIN projects p ON p.id = i.project_id
            LEFT JOIN installation_configs c ON c.installation_id = i.id
            WHERE i.machine_id = ? AND i.deleted_at IS NULL
            ORDER BY i.id ASC
            """,
            (int(machine_id),),
        ).fetchall()
    items = []
    for inst in installations:
        mode = None
        if inst["config_json"]:
            try:
                mode = json.loads(inst["config_json"]).get("mode")
            except json.JSONDecodeError:
                mode = None
        items.append(
            {
                "id": int(inst["id"]),
                "project": inst["project_name"],
                "mode": mode,
                "config_revision": 0 if inst["revision"] is None else int(inst["revision"]),
                "last_seen_at": None if inst["last_seen_at"] is None else int(inst["last_seen_at"]),
                "last_applied_revision": None
                if inst["last_applied_revision"] is None
                else int(inst["last_applied_revision"]),
                "redetect_requested_at": None
                if inst["redetect_requested_at"] is None
                else int(inst["redetect_requested_at"]),
                **_installation_extra(inst),
            }
        )
    body = _machine_view(row)
    body["ok"] = True
    body["installations"] = items
    return body


def rename_machine(db_path: str, *, client_id: int, machine_id: int, name: str) -> dict:
    cleaned = clean_machine_name(name)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _active_machine(conn, client_id, machine_id)
        if row is None:
            conn.execute("ROLLBACK")
            raise _machine_missing()
        conn.execute("UPDATE machines SET name = ? WHERE id = ?", (cleaned, int(machine_id)))
        updated = conn.execute("SELECT * FROM machines WHERE id = ?", (int(machine_id),)).fetchone()
        conn.execute("COMMIT")
    body = _machine_view(updated)
    body["ok"] = True
    return body


def _alert_email(conn, client_id: int) -> str | None:
    row = conn.execute(
        "SELECT alert_email, alert_email_confirmed_at FROM clients WHERE id = ?",
        (int(client_id),),
    ).fetchone()
    if row and row["alert_email"] and row["alert_email_confirmed_at"]:
        return str(row["alert_email"])
    return None


def _queue_email(conn, client_id: int, kind: str, params: dict, now: int):
    from . import db_alert_email, security_events

    queued = security_events.queue(
        conn,
        int(client_id),
        kind,
        params,
        now,
        to_email=_alert_email(conn, client_id),
    )
    if queued:
        db_alert_email.raise_if_guarded()
    return queued


def _notify(queued) -> None:
    import logging

    from . import email_send, webhook_send

    try:
        if queued and queued.email:
            email_send.notify()
        if queued and queued.webhook:
            webhook_send.notify()
    except Exception:
        logging.getLogger("satsgate").warning("machine security notify failed")


def remove_machine(db_path: str, *, client_id: int, machine_id: int) -> dict:
    from .email_templates import format_utc

    now = _now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM machines WHERE id = ? AND client_id = ?",
            (int(machine_id), int(client_id)),
        ).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            raise _machine_missing()
        kept = conn.execute(
            "SELECT COUNT(*) FROM installations WHERE machine_id = ? AND deleted_at IS NULL",
            (int(machine_id),),
        ).fetchone()
        queued = None
        if row["removed_at"] is None:
            conn.execute("UPDATE machines SET removed_at = ? WHERE id = ?", (now, int(machine_id)))
            conn.execute(
                """
                UPDATE api_keys SET revoked_at = ?
                WHERE machine_id = ? AND scope = 'machine' AND revoked_at IS NULL
                """,
                (now, int(machine_id)),
            )
            queued = _queue_email(
                conn,
                client_id,
                "machine_removed",
                {"at": format_utc(now), "machine": row["name"]},
                now,
            )
        conn.execute("COMMIT")
    _notify(queued)
    return {
        "ok": True,
        "removed": True,
        "machine": row["name"],
        "installations_kept": int(kept[0]) if kept else 0,
    }


def rotate_machine_key_self(db_path: str, *, api_key: str, machine_id: int, client_id: int) -> dict:
    from .email_templates import format_utc

    presented = hash_api_key(api_key)
    now = _now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT k.id, k.machine_id, m.name, m.removed_at
            FROM api_keys k
            JOIN machines m ON m.id = k.machine_id
            WHERE k.key_hash = ? AND k.scope = 'machine' AND k.revoked_at IS NULL
            """,
            (presented,),
        ).fetchone()
        if row is None or int(row["machine_id"]) != int(machine_id) or row["removed_at"] is not None:
            conn.execute("ROLLBACK")
            raise MachineError(
                "invalid_api_key",
                401,
                "This machine key is missing, unknown, or no longer valid.",
                "Register this machine again or link it with a new link code.",
            )
        conn.execute("UPDATE api_keys SET revoked_at = ? WHERE id = ? AND key_hash = ?", (now, int(row["id"]), presented))
        fresh = _insert_machine_key(
            conn, client_id=client_id, machine_id=machine_id, name=str(row["name"]), now=now
        )
        prefix = fresh[: db_keys._DISPLAY_PREFIX_LEN]
        queued = _queue_email(
            conn,
            client_id,
            "machine_key_rotated",
            {"at": format_utc(now), "machine": row["name"], "prefix": prefix},
            now,
        )
        conn.execute("COMMIT")
    _notify(queued)
    return {"ok": True, "machine_key": fresh, "prefix": prefix}


def rotate_machine_key(db_path: str, *, client_id: int, machine_id: int) -> dict:
    from .email_templates import format_utc

    now = _now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _active_machine(conn, client_id, machine_id)
        if row is None:
            conn.execute("ROLLBACK")
            raise _machine_missing()
        conn.execute(
            """
            UPDATE api_keys SET revoked_at = ?
            WHERE machine_id = ? AND scope = 'machine' AND revoked_at IS NULL
            """,
            (now, int(machine_id)),
        )
        fresh = _insert_machine_key(
            conn, client_id=client_id, machine_id=machine_id, name=str(row["name"]), now=now
        )
        prefix = fresh[: db_keys._DISPLAY_PREFIX_LEN]
        queued = _queue_email(
            conn,
            client_id,
            "machine_key_rotated",
            {"at": format_utc(now), "machine": row["name"], "prefix": prefix},
            now,
        )
        conn.execute("COMMIT")
    _notify(queued)
    return {"ok": True, "machine_key": fresh, "prefix": prefix, "machine": _machine_view(row)}


def _encrypt_display(display: str) -> str | None:
    key = config.site_secret_key()
    if key is None:
        return None
    return site_secret.encrypt_origin_secret(display, key)


def _decrypt_display(blob: str | None) -> str | None:
    if not blob:
        return None
    key = config.site_secret_key()
    if key is None:
        return None
    try:
        return site_secret.decrypt_origin_secret(str(blob), key)
    except site_secret.SiteSecretError:
        return None


def cleanup_link_codes(conn, now: int) -> None:
    cutoff = now - _DAY
    rows = conn.execute(
        """
        SELECT id FROM machine_link_codes
        WHERE (
          (status = 'expired' AND expires_at < ?)
          OR (status = 'cancelled' AND expires_at < ?)
          OR (status = 'delivered' AND delivered_at IS NOT NULL AND delivered_at < ?)
          OR (status = 'pending' AND expires_at < ?)
          OR (status = 'approved' AND COALESCE(delivered_at, approved_at) < ?)
        )
        LIMIT ?
        """,
        (cutoff, cutoff, cutoff, cutoff, cutoff, _CLEANUP_LIMIT),
    ).fetchall()
    ids = [int(row["id"]) for row in rows]
    if not ids:
        return
    for link_id in ids:
        conn.execute("DELETE FROM machine_link_reviews WHERE link_id = ?", (int(link_id),))
        conn.execute("DELETE FROM machine_link_codes WHERE id = ?", (int(link_id),))


def _new_link_code(conn) -> tuple[str, str]:
    for _ in range(20):
        normalized = "".join(secrets.choice(LINK_ALPHABET) for _ in range(6))
        digest = hash_link_code(normalized)
        live = conn.execute(
            """
            SELECT 1 FROM machine_link_codes
            WHERE code_hash = ? AND status IN ('pending', 'approved')
            LIMIT 1
            """,
            (digest,),
        ).fetchone()
        if live is None:
            return normalized, digest
    raise MachineError(
        "link_code_unavailable",
        503,
        "A link code could not be created right now.",
        "Wait a few seconds and call POST /v1/machine-links again.",
    )


def create_link_code(db_path: str, *, poll_token_hash: str, suggested_name: str | None) -> dict:
    if not isinstance(poll_token_hash, str) or re.fullmatch(r"[0-9a-f]{64}", poll_token_hash) is None:
        raise MachineError(
            "invalid_poll_token_hash",
            400,
            "poll_token_hash must be the lowercase hex SHA-256 of a 32-byte poll token.",
            "Generate a poll token, send only its SHA-256 hash, and keep the token until you poll.",
        )
    cleaned_suggested = None
    if suggested_name is not None:
        cleaned_suggested = clean_machine_name(suggested_name)
    now = _now()
    ttl = int(config.MACHINE_LINK_TTL_SECONDS)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            cleanup_link_codes(conn, now)
            taken = conn.execute(
                "SELECT 1 FROM machine_link_codes WHERE poll_token_hash = ?",
                (poll_token_hash,),
            ).fetchone()
            if taken is not None:
                raise MachineError(
                    "invalid_poll_token_hash",
                    400,
                    "That poll token hash was already used.",
                    "Generate a new poll token and call POST /v1/machine-links again.",
                )
            display = None
            inserted = False
            for _ in range(20):
                normalized, digest = _new_link_code(conn)
                display = format_link_code(normalized)
                try:
                    conn.execute(
                        """
                        INSERT INTO machine_link_codes(
                          code_hash, poll_token_hash, suggested_name, created_at, expires_at,
                          bad_poll_attempts, status, code_display
                        ) VALUES(?, ?, ?, ?, ?, 0, 'pending', ?)
                        """,
                        (
                            digest,
                            poll_token_hash,
                            cleaned_suggested,
                            now,
                            now + ttl,
                            _encrypt_display(display),
                        ),
                    )
                    inserted = True
                    break
                except sqlite3.IntegrityError:
                    taken_hash = conn.execute(
                        "SELECT 1 FROM machine_link_codes WHERE code_hash = ?",
                        (digest,),
                    ).fetchone()
                    if taken_hash is None:
                        raise
            if not inserted or display is None:
                raise MachineError(
                    "link_code_unavailable",
                    503,
                    "A link code could not be created right now.",
                    "Wait a few seconds and call POST /v1/machine-links again.",
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {
        "ok": True,
        "code": display,
        "expires_at": now + ttl,
        "expires_in_seconds": ttl,
        "poll_interval_seconds": 3,
        "approve_at": APPROVE_AT,
    }


def _load_link(conn, normalized: str):
    return conn.execute(
        "SELECT * FROM machine_link_codes WHERE code_hash = ?",
        (hash_link_code(normalized),),
    ).fetchone()


def _expire_if_needed(conn, row, now: int):
    if row["status"] == "pending" and int(row["expires_at"]) <= now:
        conn.execute(
            """
            UPDATE machine_link_codes
            SET status = 'expired', code_display = NULL
            WHERE id = ? AND status = 'pending'
            """,
            (int(row["id"]),),
        )
        return conn.execute("SELECT * FROM machine_link_codes WHERE id = ?", (int(row["id"]),)).fetchone()
    return row


def link_code_still_pending(db_path: str, code: object) -> bool:
    """True when this code is still waiting. Unknown or finished codes are not pending."""
    try:
        normalized = normalize_link_code(code)
    except MachineError:
        return False
    now = _now()
    with _connect(db_path) as conn:
        row = _load_link(conn, normalized)
        if row is None:
            return False
        if str(row["status"]) != "pending":
            return False
        return int(row["expires_at"]) > now


def poll_link_code(db_path: str, *, code: str, poll_token: str) -> dict:
    try:
        normalized = normalize_link_code(code)
    except MachineError:
        raise MachineError(
            "link_code_not_found",
            404,
            LINK_MISSING_DETAIL,
            "Check the code shown on the new machine and poll again.",
        ) from None
    if not isinstance(poll_token, str) or not poll_token:
        raise MachineError(
            "link_poll_unauthorized",
            401,
            "The poll token does not match this code.",
            "Poll with the same token this machine generated when it requested the code.",
        )
    token_hash = hash_poll_token(poll_token)
    now = _now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = _load_link(conn, normalized)
            if row is None:
                raise MachineError(
                    "link_code_not_found",
                    404,
                    LINK_MISSING_DETAIL,
                    "Check the code shown on the new machine and poll again.",
                )
            if not secrets.compare_digest(str(row["poll_token_hash"]), token_hash):
                attempts = int(row["bad_poll_attempts"]) + 1
                status = "cancelled" if attempts >= 5 and row["status"] == "pending" else row["status"]
                conn.execute(
                    """
                    UPDATE machine_link_codes
                    SET bad_poll_attempts = ?, status = ?,
                        code_display = CASE WHEN ? = 'cancelled' THEN NULL ELSE code_display END
                    WHERE id = ?
                    """,
                    (attempts, status, status, int(row["id"])),
                )
                conn.execute("COMMIT")
                raise MachineError(
                    "link_poll_unauthorized",
                    401,
                    "The poll token does not match this code.",
                    "Poll with the same token this machine generated when it requested the code.",
                )
            row = _expire_if_needed(conn, row, now)
            status = str(row["status"])
            if status == "pending":
                conn.execute("COMMIT")
                return {"ok": True, "status": "pending", "expires_at": int(row["expires_at"])}
            if status == "expired":
                conn.execute("COMMIT")
                return {"ok": True, "status": "expired"}
            if status == "cancelled":
                conn.execute("COMMIT")
                return {"ok": True, "status": "cancelled"}
            if status == "delivered":
                conn.execute("COMMIT")
                return {"ok": True, "status": "delivered"}
            if status != "approved":
                conn.execute("COMMIT")
                return {"ok": True, "status": status}
            delivered_at = row["delivered_at"]
            if delivered_at is not None and now > int(delivered_at) + _LINK_GRACE_SECONDS:
                conn.execute(
                    """
                    UPDATE machine_link_codes
                    SET status = 'delivered', pending_key_ciphertext = NULL
                    WHERE id = ?
                    """,
                    (int(row["id"]),),
                )
                conn.execute("COMMIT")
                return {"ok": True, "status": "delivered"}
            key = config.site_secret_key()
            if key is None or not row["pending_key_ciphertext"]:
                raise MachineError(
                    "machine_links_unavailable",
                    503,
                    "Machine linking is unavailable until SATSGATE_SITE_SECRET_KEY is set.",
                    "Ask the operator to set SATSGATE_SITE_SECRET_KEY, then poll again.",
                )
            machine_key = site_secret.decrypt_origin_secret(str(row["pending_key_ciphertext"]), key)
            machine = conn.execute("SELECT * FROM machines WHERE id = ?", (int(row["machine_id"]),)).fetchone()
            if delivered_at is None:
                conn.execute(
                    "UPDATE machine_link_codes SET delivered_at = ? WHERE id = ?",
                    (now, int(row["id"])),
                )
            conn.execute("COMMIT")
        except MachineError:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {
        "ok": True,
        "status": "approved",
        "machine_key": machine_key,
        "machine": _machine_view(machine),
        "account_client_id": int(row["client_id"]),
    }


def preview_link_code(db_path: str, *, client_id: int, code: str) -> dict:
    try:
        normalized = normalize_link_code(code)
    except MachineError:
        raise MachineError(
            "link_code_not_found",
            404,
            LINK_MISSING_DETAIL,
            "Check the code shown on the new machine.",
        ) from None
    now = _now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = _load_link(conn, normalized)
            if row is None:
                raise MachineError("link_code_not_found", 404, LINK_MISSING_DETAIL, "Check the code shown on the new machine.")
            row = _expire_if_needed(conn, row, now)
            if row["status"] == "expired" or (row["status"] == "pending" and int(row["expires_at"]) <= now):
                conn.execute("COMMIT")
                raise MachineError(
                    "link_code_expired",
                    410,
                    LINK_EXPIRED_DETAIL,
                    LINK_EXPIRED_DETAIL,
                )
            if row["status"] != "pending":
                raise MachineError("link_code_not_found", 404, LINK_MISSING_DETAIL, "Check the code shown on the new machine.")
            conn.execute(
                """
                INSERT INTO machine_link_reviews(link_id, client_id, reviewed_at)
                VALUES(?, ?, ?)
                ON CONFLICT(link_id, client_id) DO UPDATE SET reviewed_at = excluded.reviewed_at
                """,
                (int(row["id"]), int(client_id), now),
            )
            conn.execute("COMMIT")
        except MachineError as exc:
            if exc.code == "link_code_expired":
                raise
            conn.execute("ROLLBACK")
            raise
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {
        "ok": True,
        "code": format_link_code(normalized),
        "suggested_name": row["suggested_name"],
        "requested_at": int(row["created_at"]),
        "expires_at": int(row["expires_at"]),
    }


def approve_link_code(
    db_path: str,
    *,
    client_id: int,
    code: str,
    name: str | None,
    approved_by_machine_id: int | None,
) -> dict:
    from .email_templates import format_utc

    try:
        normalized = normalize_link_code(code)
    except MachineError:
        raise MachineError("link_code_not_found", 404, LINK_MISSING_DETAIL, "Check the code shown on the new machine.") from None
    cleaned_name = clean_machine_name(name) if name is not None else None
    key = config.site_secret_key()
    if key is None:
        raise MachineError(
            "machine_links_unavailable",
            503,
            "Machine linking is unavailable until SATSGATE_SITE_SECRET_KEY is set.",
            "Ask the operator to set SATSGATE_SITE_SECRET_KEY, then approve again.",
        )
    now = _now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = _load_link(conn, normalized)
            if row is None:
                raise MachineError("link_code_not_found", 404, LINK_MISSING_DETAIL, "Check the code shown on the new machine.")
            row = _expire_if_needed(conn, row, now)
            if row["status"] == "expired":
                conn.execute("COMMIT")
                raise MachineError("link_code_expired", 410, LINK_EXPIRED_DETAIL, LINK_EXPIRED_DETAIL)
            if row["status"] != "pending":
                raise MachineError("link_code_not_found", 404, LINK_MISSING_DETAIL, "Check the code shown on the new machine.")
            if _count_machines(conn, client_id) >= int(config.MACHINES_MAX_PER_ACCOUNT):
                raise _machine_limit()
            label = cleaned_name or (row["suggested_name"] if row["suggested_name"] else None) or "machine"
            public_id = new_public_id()
            cur = conn.execute(
                """
                INSERT INTO machines(client_id, public_id, machine_ref, name, created_at, last_seen_at, linked_via)
                VALUES(?, ?, NULL, ?, ?, ?, 'link_code')
                """,
                (int(client_id), public_id, label, now, now),
            )
            machine_id = int(cur.lastrowid)
            machine_key = _insert_machine_key(conn, client_id=client_id, machine_id=machine_id, name=label, now=now)
            ciphertext = site_secret.encrypt_origin_secret(machine_key, key)
            updated = conn.execute(
                """
                UPDATE machine_link_codes
                SET status = 'approved', approved_at = ?, client_id = ?, machine_id = ?,
                    approved_by_machine_id = ?, machine_name = ?, pending_key_ciphertext = ?,
                    code_display = NULL
                WHERE id = ? AND status = 'pending'
                """,
                (now, int(client_id), machine_id, approved_by_machine_id, label, ciphertext, int(row["id"])),
            )
            if updated.rowcount != 1:
                raise MachineError("link_code_not_found", 404, LINK_MISSING_DETAIL, "Check the code shown on the new machine.")
            machine = conn.execute("SELECT * FROM machines WHERE id = ?", (machine_id,)).fetchone()
            queued = _queue_email(
                conn,
                client_id,
                "machine_linked",
                {"at": format_utc(now), "machine": label},
                now,
            )
            conn.execute("COMMIT")
        except MachineError as exc:
            if exc.code == "link_code_expired":
                raise
            conn.execute("ROLLBACK")
            raise
        except Exception:
            conn.execute("ROLLBACK")
            raise
    _notify(queued)
    return {"ok": True, "machine": _machine_view(machine)}


def deny_link_code(db_path: str, *, client_id: int, code: str) -> dict:
    try:
        normalized = normalize_link_code(code)
    except MachineError:
        raise MachineError("link_code_not_found", 404, LINK_MISSING_DETAIL, "Check the code shown on the new machine.") from None
    now = _now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = _load_link(conn, normalized)
            if row is None:
                raise MachineError("link_code_not_found", 404, LINK_MISSING_DETAIL, "Check the code shown on the new machine.")
            reviewed = conn.execute(
                "SELECT 1 FROM machine_link_reviews WHERE link_id = ? AND client_id = ?",
                (int(row["id"]), int(client_id)),
            ).fetchone()
            if reviewed is None:
                raise MachineError(
                    "link_code_not_found",
                    404,
                    LINK_MISSING_DETAIL,
                    "Preview the code with POST /v1/machine-links/preview, then deny it.",
                )
            row = _expire_if_needed(conn, row, now)
            if row["status"] == "expired":
                conn.execute("COMMIT")
                raise MachineError("link_code_expired", 410, LINK_EXPIRED_DETAIL, LINK_EXPIRED_DETAIL)
            if row["status"] != "pending":
                raise MachineError("link_code_not_found", 404, LINK_MISSING_DETAIL, "Check the code shown on the new machine.")
            conn.execute(
                """
                UPDATE machine_link_codes
                SET status = 'cancelled', code_display = NULL
                WHERE id = ? AND status = 'pending'
                """,
                (int(row["id"]),),
            )
            conn.execute("COMMIT")
        except MachineError as exc:
            if exc.code == "link_code_expired":
                raise
            conn.execute("ROLLBACK")
            raise
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {"ok": True, "status": "cancelled"}


def _installation_for_account(conn, client_id: int, installation_id: int):
    return conn.execute(
        """
        SELECT i.*, p.name AS project_name, m.name AS machine_name, m.public_id, m.removed_at AS machine_removed_at
        FROM installations i
        JOIN projects p ON p.id = i.project_id
        JOIN machines m ON m.id = i.machine_id
        WHERE i.id = ? AND i.client_id = ? AND i.deleted_at IS NULL
        """,
        (int(installation_id), int(client_id)),
    ).fetchone()


def create_installation(
    db_path: str,
    *,
    client_id: int,
    project: str,
    machine_id: int,
    copy_config: bool,
    reissue_key: bool,
    writer_machine_id: int | None,
    writer_machine_name: str | None,
    writer_kind: str,
    project_folder: str | None = None,
) -> tuple[int, dict]:
    try:
        cleaned = normalize_project_name(project)
    except Exception:
        raise MachineError(
            "project_not_found",
            404,
            "No active project with that name was found in this account.",
            "List your projects with GET /v1/projects, or create one with POST /v1/projects.",
        ) from None
    now = _now()
    issued = None
    copied_from = None
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            project_row = conn.execute(
                "SELECT * FROM projects WHERE client_id = ? AND name = ? AND deleted_at IS NULL",
                (int(client_id), cleaned),
            ).fetchone()
            if project_row is None:
                raise MachineError(
                    "project_not_found",
                    404,
                    "No active project with that name was found in this account.",
                    "List your projects with GET /v1/projects, or create one with POST /v1/projects.",
                )
            machine = _active_machine(conn, client_id, machine_id)
            if machine is None:
                raise _machine_missing()
            existing = conn.execute(
                """
                SELECT * FROM installations
                WHERE project_id = ? AND machine_id = ? AND deleted_at IS NULL
                """,
                (int(project_row["id"]), int(machine_id)),
            ).fetchone()
            folder = clean_project_folder(project_folder)
            if existing is not None:
                if folder:
                    conn.execute(
                        "UPDATE installations SET project_folder = ? WHERE id = ?",
                        (folder, int(existing["id"])),
                    )
                if reissue_key:
                    conn.execute(
                        """
                        UPDATE api_keys SET revoked_at = ?
                        WHERE installation_id = ? AND scope = 'project' AND revoked_at IS NULL
                        """,
                        (now, int(existing["id"])),
                    )
                    issued = _insert_installation_key(
                        conn,
                        client_id=client_id,
                        project_id=int(project_row["id"]),
                        installation_id=int(existing["id"]),
                        project=cleaned,
                        now=now,
                    )
                stored = _config_row(conn, int(existing["id"]))
                conn.execute("COMMIT")
                body = {
                    "ok": True,
                    "created": False,
                    "installation": {
                        "id": int(existing["id"]),
                        "project": cleaned,
                        "machine_id": int(machine_id),
                        "machine_name": machine["name"],
                        "config_revision": 0 if stored is None else int(stored["revision"]),
                        "project_folder": folder or _optional_text(existing, "project_folder"),
                        "last_sync_warning": _optional_text(existing, "last_sync_warning"),
                    },
                    "config_copied_from": None,
                }
                if issued is not None:
                    body["installation_key"] = issued
                return 200, body
            installation, _created = _ensure_installation(
                conn,
                client_id=client_id,
                project_id=int(project_row["id"]),
                machine_id=int(machine_id),
                now=now,
            )
            issued = _insert_installation_key(
                conn,
                client_id=client_id,
                project_id=int(project_row["id"]),
                installation_id=int(installation["id"]),
                project=cleaned,
                now=now,
            )
            if folder:
                conn.execute(
                    "UPDATE installations SET project_folder = ? WHERE id = ?",
                    (folder, int(installation["id"])),
                )
            if copy_config:
                source = _copy_source_config(
                    conn,
                    client_id=client_id,
                    project_id=int(project_row["id"]),
                    exclude_installation_id=int(installation["id"]),
                )
                if source is not None:
                    document = json.loads(source["config_json"])
                    _store_config(
                        conn,
                        installation_id=int(installation["id"]),
                        document=document,
                        revision=1,
                        now=now,
                        machine_id=writer_machine_id,
                        machine_name=writer_machine_name,
                        kind="copy",
                        summary=None,
                    )
                    copied_from = int(source["installation_id"])
            stored = _config_row(conn, int(installation["id"]))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    body = {
        "ok": True,
        "created": True,
        "installation": {
            "id": int(installation["id"]),
            "project": cleaned,
            "machine_id": int(machine_id),
            "machine_name": machine["name"],
            "config_revision": 0 if stored is None else int(stored["revision"]),
            "project_folder": folder,
            "last_sync_warning": None,
        },
        "installation_key": issued,
        "config_copied_from": copied_from,
    }
    return 201, body


def list_installations(db_path: str, *, client_id: int, project: str | None, machine_id: int | None) -> dict:
    sql = """
        SELECT i.*, p.name AS project_name, m.name AS machine_name
        FROM installations i
        JOIN projects p ON p.id = i.project_id
        JOIN machines m ON m.id = i.machine_id
        WHERE i.client_id = ? AND i.deleted_at IS NULL
    """
    params: list = [int(client_id)]
    if project:
        try:
            cleaned = normalize_project_name(project)
        except Exception:
            cleaned = project
        sql += " AND p.name = ?"
        params.append(cleaned)
    if machine_id is not None:
        sql += " AND i.machine_id = ?"
        params.append(int(machine_id))
    sql += " ORDER BY i.id ASC"
    with _connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
        items = []
        for row in rows:
            stored = _config_row(conn, int(row["id"]))
            mode = None
            kind = None
            if stored is not None:
                try:
                    document = json.loads(stored["config_json"])
                except json.JSONDecodeError:
                    document = None
                if isinstance(document, dict):
                    mode = document.get("mode")
                    kind = document.get("kind")
            items.append(
                {
                    "id": int(row["id"]),
                    "project": row["project_name"],
                    "project_id": int(row["project_id"]),
                    "machine_id": int(row["machine_id"]),
                    "machine_name": row["machine_name"],
                    "config_revision": 0 if stored is None else int(stored["revision"]),
                    "last_seen_at": None if row["last_seen_at"] is None else int(row["last_seen_at"]),
                    "last_applied_revision": _optional_int(row, "last_applied_revision"),
                    "mode": mode,
                    "kind": kind,
                    "uses_docker": None
                    if _optional_int(row, "uses_docker") is None
                    else bool(_optional_int(row, "uses_docker")),
                    "update_requested_at": _optional_int(row, "update_requested_at"),
                    "deploy_target": _optional_text(row, "deploy_target"),
                    "rotate_key_requested_at": _optional_int(row, "rotate_key_requested_at"),
                    **_installation_extra(row),
                }
            )
    return {"ok": True, "installations": items}


def installation_self(db_path: str, *, client_id: int, installation_id: int) -> dict:
    with _connect(db_path) as conn:
        row = _installation_for_account(conn, client_id, installation_id)
    if row is None:
        raise _installation_missing()
    stored = None
    with _connect(db_path) as conn:
        stored = _config_row(conn, installation_id)
    return {
        "ok": True,
        "installation": {
            "id": int(row["id"]),
            "project": row["project_name"],
            "machine_id": int(row["machine_id"]),
            "config_revision": 0 if stored is None else int(stored["revision"]),
            **_installation_extra(row),
        },
        "project": row["project_name"],
        "machine": {
            "id": int(row["machine_id"]),
            "public_id": row["public_id"],
            "name": row["machine_name"],
        },
        "machine_removed": row["machine_removed_at"] is not None,
    }


def attach_installation(db_path: str, *, client_id: int, installation_id: int, machine_id: int) -> dict:
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = _installation_for_account(conn, client_id, installation_id)
            if row is None:
                raise _installation_missing()
            target = _active_machine(conn, client_id, machine_id)
            if target is None:
                raise _machine_missing()
            current_removed = row["machine_removed_at"] is not None
            same = int(row["machine_id"]) == int(machine_id)
            if not current_removed and not same:
                raise MachineError(
                    "installation_machine_active",
                    409,
                    "This installation is still attached to an active machine.",
                    "Remove the current machine first, or keep using this installation on that machine.",
                )
            clash = conn.execute(
                """
                SELECT id FROM installations
                WHERE project_id = ? AND machine_id = ? AND deleted_at IS NULL AND id != ?
                """,
                (int(row["project_id"]), int(machine_id), int(installation_id)),
            ).fetchone()
            if clash is not None:
                raise MachineError(
                    "installation_exists",
                    409,
                    "That machine already has an installation of this project.",
                    "Use the existing installation on that machine, or attach a different machine.",
                )
            if not same:
                cap = int(config.INSTALLATIONS_MAX_PER_MACHINE)
                count = conn.execute(
                    "SELECT COUNT(*) FROM installations WHERE machine_id = ? AND deleted_at IS NULL",
                    (int(machine_id),),
                ).fetchone()
                if count and int(count[0]) >= cap:
                    raise MachineError(
                        "installation_limit",
                        409,
                        f"This machine already has {cap} installations, the most it can have.",
                        "Remove an installation you no longer need, then try again.",
                    )
            if not same:
                conn.execute(
                    "UPDATE installations SET machine_id = ? WHERE id = ?",
                    (int(machine_id), int(installation_id)),
                )
            updated = _installation_for_account(conn, client_id, installation_id)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {
        "ok": True,
        "installation": {
            "id": int(updated["id"]),
            "project": updated["project_name"],
            "machine_id": int(updated["machine_id"]),
            "machine_name": updated["machine_name"],
        },
    }


def rotate_installation_key(db_path: str, *, client_id: int, installation_id: int) -> dict:
    now = _now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = _installation_for_account(conn, client_id, installation_id)
            if row is None:
                raise _installation_missing()
            revoked = conn.execute(
                """
                UPDATE api_keys SET revoked_at = ?
                WHERE installation_id = ? AND scope = 'project' AND revoked_at IS NULL
                """,
                (now, int(installation_id)),
            )
            fresh = _insert_installation_key(
                conn,
                client_id=client_id,
                project_id=int(row["project_id"]),
                installation_id=int(installation_id),
                project=str(row["project_name"]),
                now=now,
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {
        "ok": True,
        "installation_id": int(installation_id),
        "installation_key": fresh,
        "api_key_prefix": fresh[: db_keys._DISPLAY_PREFIX_LEN],
        "revoked_keys": int(revoked.rowcount),
    }


def read_config(
    db_path: str,
    *,
    client_id: int,
    installation_id: int,
    since_revision: int | None,
    applied_revision: int | None,
    redetect_done: bool,
    installation_caller: bool,
    sync_warning: str | None = None,
) -> dict:
    now = _now()
    with _connect(db_path) as conn:
        row = _installation_for_account(conn, client_id, installation_id)
        if row is None:
            raise _installation_missing()
        stored = _config_row(conn, installation_id)
        revision = 0 if stored is None else int(stored["revision"])
        if installation_caller and applied_revision is not None:
            if applied_revision <= revision and (
                row["last_applied_revision"] is None or int(row["last_applied_revision"]) != int(applied_revision)
            ):
                conn.execute(
                    """
                    UPDATE installations
                    SET last_applied_revision = ?, last_applied_at = ?
                    WHERE id = ?
                    """,
                    (int(applied_revision), now, int(installation_id)),
                )
            if (
                redetect_done
                and applied_revision == revision
                and row["redetect_requested_at"] is not None
            ):
                conn.execute(
                    "UPDATE installations SET redetect_requested_at = NULL, redetect_requested_by_machine_id = NULL WHERE id = ?",
                    (int(installation_id),),
                )
            row = _installation_for_account(conn, client_id, installation_id)
        if installation_caller:
            apply_warning, stored_warning = parse_sync_warning(sync_warning)
            if apply_warning:
                conn.execute(
                    "UPDATE installations SET last_sync_warning = ? WHERE id = ?",
                    (stored_warning, int(installation_id)),
                )
                row = _installation_for_account(conn, client_id, installation_id)
        pending = _pending_fields(row)
        if since_revision is not None and int(since_revision) == revision:
            return {
                "ok": True,
                "changed": False,
                "revision": revision,
                "redetect_requested_at": None
                if row["redetect_requested_at"] is None
                else int(row["redetect_requested_at"]),
                **pending,
            }
        if stored is None:
            return {
                "ok": True,
                "changed": True,
                "revision": 0,
                "config": None,
                "updated_at": None,
                "updated_by_machine_id": None,
                "updated_by_machine_name": None,
                "redetect_requested_at": None
                if row["redetect_requested_at"] is None
                else int(row["redetect_requested_at"]),
                **pending,
            }
        return {
            "ok": True,
            "changed": True,
            "revision": revision,
            "config": json.loads(stored["config_json"]),
            "updated_at": int(stored["updated_at"]),
            "updated_by_machine_id": None
            if stored["updated_by_machine_id"] is None
            else int(stored["updated_by_machine_id"]),
            "updated_by_machine_name": stored["updated_by_machine_name"],
            "redetect_requested_at": None
            if row["redetect_requested_at"] is None
            else int(row["redetect_requested_at"]),
            **pending,
        }


def write_config(
    db_path: str,
    *,
    client_id: int,
    installation_id: int,
    document: object,
    base_revision: int | None,
    summary: str | None,
    machine_id: int | None,
    machine_name: str | None,
    kind: str,
    project_folder: str | None = None,
    if_revision_matches: bool = False,
) -> dict:
    cleaned = validate_config(document)
    folder = clean_project_folder(project_folder)
    incoming_has_public_url = isinstance(document, dict) and "public_url" in document
    if summary is not None:
        if not isinstance(summary, str) or len(summary) > _SUMMARY_MAX or _reject_controls(summary):
            raise MachineError(
                "invalid_config",
                400,
                "summary must be at most 200 characters.",
                "Shorten the summary and send the configuration again.",
                field="summary",
            )
    now = _now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = _installation_for_account(conn, client_id, installation_id)
            if row is None:
                raise _installation_missing()
            stored = _config_row(conn, installation_id)
            current_revision = 0 if stored is None else int(stored["revision"])
            if folder:
                conn.execute(
                    "UPDATE installations SET project_folder = ? WHERE id = ?",
                    (folder, int(installation_id)),
                )
            stored_doc: dict | None = None
            if stored is not None:
                try:
                    loaded = json.loads(stored["config_json"])
                except (TypeError, ValueError):
                    loaded = None
                if isinstance(loaded, dict):
                    stored_doc = loaded
            if (
                not incoming_has_public_url
                and stored_doc is not None
                and isinstance(stored_doc.get("public_url"), str)
                and stored_doc.get("public_url")
            ):
                cleaned["public_url"] = stored_doc["public_url"]
            if if_revision_matches and base_revision is not None and int(base_revision) != current_revision:
                raise MachineError(
                    "revision_conflict",
                    409,
                    "Configuration changed on another machine.",
                    "Read the latest configuration before retrying.",
                )
            if stored is not None and stored["config_json"] == _canonical_config(cleaned):
                conn.execute("COMMIT")
                return {
                    "ok": True,
                    "unchanged": True,
                    "revision": current_revision,
                    "overwrote_newer": False,
                }
            if (
                if_revision_matches
                and stored is not None
                and stored_doc is not None
                and base_revision is not None
                and int(base_revision) == current_revision
                and not stored_doc.get("public_url")
                and cleaned.get("public_url")
            ):
                without_url = dict(cleaned)
                without_url.pop("public_url", None)
                stored_without = dict(stored_doc)
                stored_without.pop("public_url", None)
                if _canonical_config(without_url) == _canonical_config(stored_without):
                    conn.execute(
                        "UPDATE installation_configs SET config_json = ? WHERE installation_id = ?",
                        (_canonical_config(cleaned), int(installation_id)),
                    )
                    conn.execute("COMMIT")
                    return {
                        "ok": True,
                        "unchanged": False,
                        "revision": current_revision,
                        "overwrote_newer": False,
                    }
            overwrote = base_revision is not None and int(base_revision) < current_revision
            new_revision = current_revision + 1
            _store_config(
                conn,
                installation_id=installation_id,
                document=cleaned,
                revision=new_revision,
                now=now,
                machine_id=machine_id,
                machine_name=machine_name,
                kind=kind,
                summary=summary,
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {
        "ok": True,
        "unchanged": False,
        "revision": new_revision,
        "overwrote_newer": overwrote,
        "updated_at": now,
        "updated_by_machine_id": machine_id,
        "updated_by_machine_name": machine_name,
    }


def request_redetect(db_path: str, *, client_id: int, installation_id: int, machine_id: int | None) -> dict:
    now = _now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _installation_for_account(conn, client_id, installation_id)
        if row is None:
            conn.execute("ROLLBACK")
            raise _installation_missing()
        if row["redetect_requested_at"] is None:
            conn.execute(
                """
                UPDATE installations
                SET redetect_requested_at = ?, redetect_requested_by_machine_id = ?
                WHERE id = ?
                """,
                (now, machine_id, int(installation_id)),
            )
            requested = now
        else:
            requested = int(row["redetect_requested_at"])
        conn.execute("COMMIT")
    return {"ok": True, "redetect_requested_at": requested}


def list_changes(db_path: str, *, client_id: int, installation_id: int) -> dict:
    with _connect(db_path) as conn:
        row = _installation_for_account(conn, client_id, installation_id)
        if row is None:
            raise _installation_missing()
        changes = conn.execute(
            """
            SELECT revision, changed_at, changed_by_machine_id, changed_by_machine_name, summary
            FROM installation_config_changes
            WHERE installation_id = ?
            ORDER BY revision DESC, id DESC
            LIMIT ?
            """,
            (int(installation_id), _HISTORY_KEEP),
        ).fetchall()
    return {
        "ok": True,
        "changes": [
            {
                "revision": int(item["revision"]),
                "changed_at": int(item["changed_at"]),
                "changed_by_machine_id": None
                if item["changed_by_machine_id"] is None
                else int(item["changed_by_machine_id"]),
                "changed_by_machine_name": item["changed_by_machine_name"],
                "summary": item["summary"],
            }
            for item in changes
        ],
    }


_STYLES = frozenset({"uvx", "module", "script"})
_PYTHON_COMMANDS = frozenset({"python", "python3", "py"})
_DEPLOY_TARGETS = frozenset({"fly", "cloudflare"})
_REQUEST_KINDS = frozenset({"update", "deploy", "rotate_key"})


def _pending_fields(row) -> dict:
    docker = _optional_int(row, "uses_docker")
    return {
        "uses_docker": None if docker is None else bool(docker),
        "update_requested_at": _optional_int(row, "update_requested_at"),
        "update_no_files": bool(_optional_int(row, "update_no_files") or 0),
        "deploy_target": _optional_text(row, "deploy_target"),
        "rotate_key_requested_at": _optional_int(row, "rotate_key_requested_at"),
        "last_seen_at": _optional_int(row, "last_seen_at"),
        **_installation_extra(row),
    }


def account_env_location(db_path: str, *, client_id: int) -> dict:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT account_env_machine, account_env_path FROM clients WHERE id = ?",
            (int(client_id),),
        ).fetchone()
    if row is None:
        return {"account_env_machine": None, "account_env_path": None}
    return {
        "account_env_machine": _optional_text(row, "account_env_machine"),
        "account_env_path": _optional_text(row, "account_env_path"),
    }


def save_account_env_location(
    db_path: str,
    *,
    client_id: int,
    machine_name: str | None,
    path: str | None,
) -> None:
    name = (machine_name or "").strip() or None
    folder = (path or "").strip() or None
    if name is None and folder is None:
        return
    if name is not None and (len(name) > 40 or _reject_controls(name)):
        raise MachineError("invalid_machine", 400, "Machine name is not valid.", "Send a short machine name.")
    if folder is not None and (len(folder) > 500 or _reject_controls(folder)):
        raise MachineError("invalid_path", 400, "Folder path is not valid.", "Send the account.env folder path.")
    with _connect(db_path) as conn:
        conn.execute(
            """
            UPDATE clients
            SET account_env_machine = COALESCE(?, account_env_machine),
                account_env_path = COALESCE(?, account_env_path)
            WHERE id = ?
            """,
            (name, folder, int(client_id)),
        )


def save_machine_meta(
    db_path: str,
    *,
    client_id: int,
    machine_id: int,
    invocation_style: str | None = None,
    python_command: str | None = None,
    versions: dict | None = None,
) -> None:
    style = (invocation_style or "").strip() or None
    python = (python_command or "").strip() or None
    if style is not None and style not in _STYLES:
        raise MachineError("invalid_invocation", 400, "invocation_style must be uvx, module, or script.", "Send a known invocation style.")
    if python is not None and python not in _PYTHON_COMMANDS:
        raise MachineError("invalid_python", 400, "python_command must be python, python3, or py.", "Send python, python3, or py.")
    versions_json = None
    if isinstance(versions, dict):
        cleaned = {}
        for key, value in versions.items():
            if isinstance(key, str) and isinstance(value, str) and len(key) <= 40 and len(value) <= 40:
                cleaned[key] = value
        versions_json = json.dumps(cleaned, sort_keys=True) if cleaned else None
    with _connect(db_path) as conn:
        row = _active_machine(conn, client_id, machine_id)
        if row is None:
            raise _machine_missing()
        conn.execute(
            """
            UPDATE machines
            SET invocation_style = COALESCE(?, invocation_style),
                python_command = COALESCE(?, python_command),
                versions_json = COALESCE(?, versions_json)
            WHERE id = ?
            """,
            (style, python, versions_json, int(machine_id)),
        )


def save_installation_docker(
    db_path: str,
    *,
    client_id: int,
    installation_id: int,
    uses_docker: bool,
) -> None:
    with _connect(db_path) as conn:
        row = _installation_for_account(conn, client_id, installation_id)
        if row is None:
            raise _installation_missing()
        conn.execute(
            "UPDATE installations SET uses_docker = ? WHERE id = ?",
            (1 if uses_docker else 0, int(installation_id)),
        )


def save_installation_folder(
    db_path: str,
    *,
    client_id: int,
    installation_id: int,
    project_folder: object,
) -> None:
    folder = clean_project_folder(project_folder)
    if folder is None:
        return
    with _connect(db_path) as conn:
        row = _installation_for_account(conn, client_id, installation_id)
        if row is None:
            raise _installation_missing()
        conn.execute(
            "UPDATE installations SET project_folder = ? WHERE id = ?",
            (folder, int(installation_id)),
        )


def request_installation_action(
    db_path: str,
    *,
    client_id: int,
    installation_id: int,
    kind: str,
    no_files: bool = False,
    deploy_target: str | None = None,
) -> dict:
    if kind not in _REQUEST_KINDS:
        raise MachineError("invalid_request", 400, "Unknown installation request.", "Use update, deploy, or rotate_key.")
    if kind == "deploy" and deploy_target not in _DEPLOY_TARGETS:
        raise MachineError("invalid_request", 400, "deploy_target must be fly or cloudflare.", "Pass fly or cloudflare.")
    now = _now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _installation_for_account(conn, client_id, installation_id)
        if row is None:
            conn.execute("ROLLBACK")
            raise _installation_missing()
        if kind == "update":
            conn.execute(
                "UPDATE installations SET update_requested_at = ?, update_no_files = ? WHERE id = ?",
                (now, 1 if no_files else 0, int(installation_id)),
            )
        elif kind == "deploy":
            conn.execute(
                "UPDATE installations SET deploy_target = ? WHERE id = ?",
                (deploy_target, int(installation_id)),
            )
        else:
            conn.execute(
                "UPDATE installations SET rotate_key_requested_at = ? WHERE id = ?",
                (now, int(installation_id)),
            )
        conn.execute("COMMIT")
        refreshed = _installation_for_account(conn, client_id, installation_id)
    return {"ok": True, **_pending_fields(refreshed), "installation_id": int(installation_id), "kind": kind}


def clear_installation_action(
    db_path: str,
    *,
    client_id: int,
    installation_id: int,
    kind: str,
) -> dict:
    if kind not in _REQUEST_KINDS:
        raise MachineError("invalid_request", 400, "Unknown installation request.", "Use update, deploy, or rotate_key.")
    with _connect(db_path) as conn:
        row = _installation_for_account(conn, client_id, installation_id)
        if row is None:
            raise _installation_missing()
        if kind == "update":
            conn.execute(
                "UPDATE installations SET update_requested_at = NULL, update_no_files = NULL WHERE id = ?",
                (int(installation_id),),
            )
        elif kind == "deploy":
            conn.execute("UPDATE installations SET deploy_target = NULL WHERE id = ?", (int(installation_id),))
        else:
            conn.execute(
                "UPDATE installations SET rotate_key_requested_at = NULL WHERE id = ?",
                (int(installation_id),),
            )
    return {"ok": True, "installation_id": int(installation_id), "kind": kind, "cleared": True}


def pending_for_machine(db_path: str, *, client_id: int, machine_id: int) -> list[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT i.*, p.name AS project_name
            FROM installations i
            JOIN projects p ON p.id = i.project_id
            WHERE i.client_id = ? AND i.machine_id = ? AND i.deleted_at IS NULL
            ORDER BY i.id ASC
            """,
            (int(client_id), int(machine_id)),
        ).fetchall()
    pending = []
    for row in rows:
        item = {
            "installation_id": int(row["id"]),
            "project": row["project_name"],
            "update_requested_at": _optional_int(row, "update_requested_at"),
            "update_no_files": bool(_optional_int(row, "update_no_files") or 0),
            "deploy_target": _optional_text(row, "deploy_target"),
            "rotate_key_requested_at": _optional_int(row, "rotate_key_requested_at"),
            "uses_docker": None
            if _optional_int(row, "uses_docker") is None
            else bool(_optional_int(row, "uses_docker")),
        }
        if item["update_requested_at"] or item["deploy_target"] or item["rotate_key_requested_at"]:
            pending.append(item)
    return pending


def installation_machine(db_path: str, installation_id: int) -> tuple[int | None, str | None]:
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT i.machine_id, m.name
            FROM installations i
            JOIN machines m ON m.id = i.machine_id
            WHERE i.id = ?
            """,
            (int(installation_id),),
        ).fetchone()
    if row is None:
        return None, None
    return int(row["machine_id"]), str(row["name"])
