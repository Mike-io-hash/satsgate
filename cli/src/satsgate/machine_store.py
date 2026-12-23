"""Per-machine Satsgate credentials in the user folder. Never stored in a project folder."""

from __future__ import annotations

import json
import re
import secrets
import socket
import time
from pathlib import Path
from typing import Any

from satsgate import account_store, files

MACHINE_KEY = "SATSGATE_MACHINE_KEY"
MACHINE_ID = "SATSGATE_MACHINE_ID"
MACHINE_PUBLIC_ID = "SATSGATE_MACHINE_PUBLIC_ID"
MACHINE_NAME = "SATSGATE_MACHINE_NAME"
MACHINE_REF = "SATSGATE_MACHINE_REF"
CORE_URL = "SATSGATE_CORE_URL"
DEFAULT_CORE = account_store.DEFAULT_CORE
PENDING_LINK = "pending_link.json"
_REF_OK = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_HOST_SLUG = re.compile(r"[^a-z0-9]+")


def machine_path() -> Path:
    account_store._refuse_tree(account_store.user_dir())
    return account_store.user_dir() / "machine.env"


def pending_link_path() -> Path:
    account_store._refuse_tree(account_store.user_dir())
    return account_store.user_dir() / PENDING_LINK


def hostname_slug() -> str:
    raw = socket.gethostname().split(".")[0].strip().lower()
    slug = _HOST_SLUG.sub("-", raw).strip("-")
    if not slug:
        slug = "machine"
    return slug[:40]


def suggested_name() -> str:
    return hostname_slug()


def new_machine_ref() -> str:
    slug = hostname_slug()[:32]
    ref = f"{slug}-{secrets.token_hex(8)}"
    if _REF_OK.fullmatch(ref) is None:
        ref = f"machine-{secrets.token_hex(8)}"
    return ref


def _read_env(path: Path) -> dict[str, str]:
    if path.is_symlink():
        raise files.FileRefusal("symlink_refused", f"{path.name} is a symlink")
    if not path.exists():
        return {}
    return files.parse_env(files.read_text(path))


def read_machine() -> dict[str, Any] | None:
    path = machine_path()
    values = _read_env(path)
    key = (values.get(MACHINE_KEY) or "").strip()
    if not key.startswith("sgm_"):
        return None
    machine_id = (values.get(MACHINE_ID) or "").strip()
    try:
        parsed_id = int(machine_id) if machine_id else None
    except ValueError:
        parsed_id = None
    return {
        "key": key,
        "id": parsed_id,
        "public_id": (values.get(MACHINE_PUBLIC_ID) or "").strip() or None,
        "name": (values.get(MACHINE_NAME) or "").strip() or None,
        "machine_ref": (values.get(MACHINE_REF) or "").strip() or None,
        "core_url": (values.get(CORE_URL) or "").strip() or None,
    }


def read_machine_key() -> str | None:
    found = read_machine()
    if found is None:
        return None
    return str(found["key"])


def existing_machine_ref() -> str:
    found = read_machine()
    if found and found.get("machine_ref"):
        return str(found["machine_ref"])
    path = machine_path()
    values = _read_env(path) if path.exists() else {}
    stored = (values.get(MACHINE_REF) or "").strip()
    if stored and _REF_OK.fullmatch(stored):
        return stored
    ref = new_machine_ref()
    if not account_store.account_file_is_read_only():
        _write_partial_ref(ref)
    return ref


def _write_partial_ref(ref: str) -> None:
    if account_store.account_file_is_read_only():
        return
    account_store.ensure_user_dir()
    path = machine_path()
    files.refuse_symlink(path)
    values = _read_env(path) if path.exists() else {}
    if values.get(MACHINE_KEY):
        return
    values[MACHINE_REF] = ref
    _write_values(values)


def write_machine(
    *,
    key: str,
    machine_id: int,
    public_id: str,
    name: str,
    machine_ref: str,
    core_url: str | None = None,
) -> bool:
    if account_store.account_file_is_read_only():
        raise account_store.AccountFileReadOnly()
    account_store.ensure_user_dir()
    path = machine_path()
    files.refuse_symlink(path)
    values = {
        MACHINE_KEY: key,
        MACHINE_ID: str(int(machine_id)),
        MACHINE_PUBLIC_ID: public_id,
        MACHINE_NAME: name,
        MACHINE_REF: machine_ref,
    }
    url = (core_url or "").strip()
    if url and url.rstrip("/") != DEFAULT_CORE:
        values[CORE_URL] = url
    return _write_values(values)


def update_machine_name(name: str) -> bool:
    found = read_machine()
    if found is None:
        return False
    return write_machine(
        key=str(found["key"]),
        machine_id=int(found["id"] or 0),
        public_id=str(found.get("public_id") or ""),
        name=name,
        machine_ref=str(found.get("machine_ref") or existing_machine_ref()),
        core_url=found.get("core_url"),
    )


def update_machine_key(key: str) -> bool:
    found = read_machine()
    if found is None:
        return False
    return write_machine(
        key=key,
        machine_id=int(found["id"] or 0),
        public_id=str(found.get("public_id") or ""),
        name=str(found.get("name") or suggested_name()),
        machine_ref=str(found.get("machine_ref") or existing_machine_ref()),
        core_url=found.get("core_url"),
    )


def _write_values(values: dict[str, str]) -> bool:
    path = machine_path()
    files.refuse_symlink(path)
    lines = [f"{name}={values[name]}" for name in (MACHINE_KEY, MACHINE_ID, MACHINE_PUBLIC_ID, MACHINE_NAME, MACHINE_REF) if values.get(name)]
    if values.get(CORE_URL):
        lines.append(f"{CORE_URL}={values[CORE_URL]}")
    return files.atomic_write(path, "\n".join(lines) + "\n", mode=0o600)


def read_pending_link() -> dict[str, Any] | None:
    path = pending_link_path()
    if path.is_symlink():
        raise files.FileRefusal("symlink_refused", f"{path.name} is a symlink")
    if not path.exists():
        return None
    try:
        data = json.loads(files.read_text(path))
    except (OSError, ValueError, files.FileRefusal):
        return None
    return data if isinstance(data, dict) else None


def write_pending_link(payload: dict[str, Any]) -> bool:
    if account_store.account_file_is_read_only():
        raise account_store.AccountFileReadOnly()
    account_store.ensure_user_dir()
    path = pending_link_path()
    files.refuse_symlink(path)
    return files.atomic_write(path, json.dumps(payload, indent=2, sort_keys=True) + "\n", mode=0o600)


def clear_pending_link() -> None:
    path = pending_link_path()
    if path.is_symlink():
        raise files.FileRefusal("symlink_refused", f"{path.name} is a symlink")
    if path.exists():
        path.unlink()


def pending_link_fresh(payload: dict[str, Any] | None, *, core_url: str) -> bool:
    if not payload:
        return False
    if str(payload.get("core_url") or "").rstrip("/") != core_url.rstrip("/"):
        return False
    try:
        expires = int(payload.get("expires_at") or 0)
    except (TypeError, ValueError):
        return False
    return expires > int(time.time())


def saved_key_message(folder: str | None = None) -> str:
    shown = folder or account_store.user_dir_display()
    return (
        f"This machine's Satsgate key is saved in {shown} on this machine, "
        "never in the project folder. Keep it private."
    )


def session_key_from_override() -> str | None:
    path = account_store.account_file_override()
    if path is None:
        return None
    files.refuse_symlink(path)
    if not path.exists():
        return None
    values = files.parse_env(files.read_text(path))
    for name in (MACHINE_KEY, files.ACCOUNT_KEY):
        value = (values.get(name) or "").strip()
        if value.startswith(("sgm_", "sg_")):
            return value
    return None


def read_session_key() -> str | None:
    """Credential precedence: SATSGATE_ACCOUNT_FILE, then machine.env, then account.env."""
    override = session_key_from_override()
    if account_store.account_file_override() is not None:
        return override
    machine = read_machine_key()
    if machine:
        return machine
    return account_store.read_account_key()


def is_session_key(value: str | None) -> bool:
    return bool(value) and str(value).startswith(("sg_", "sgm_"))
