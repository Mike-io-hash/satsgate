"""Outbound sync of this machine's invocation, versions, Docker flags, and pending work."""

from __future__ import annotations

import shutil
from importlib import metadata
from pathlib import Path
from typing import Any

from satsgate import account_store, invocation, machine_store, machines
from satsgate.coreurl import resolve_core_url


def _version(dist: str) -> str | None:
    try:
        return metadata.version(dist)
    except metadata.PackageNotFoundError:
        return None


def installed_versions() -> dict[str, str]:
    found: dict[str, str] = {}
    for dist in ("satsgate", "satsgate-sdk", "satsgate-proxy", "satsgate-mcp"):
        value = _version(dist)
        if value:
            found[dist] = value
    return found


def local_docker_flags() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    machine = machine_store.read_machine()
    machine_id = int(machine["id"]) if machine and machine.get("id") is not None else None
    key = machine_store.read_session_key()
    if not key:
        return items
    api_url = resolve_core_url()
    for name, folder in account_store.read_projects().items():
        path = Path(folder)
        if not path.is_dir():
            continue
        installation_id = machines._installation_id_for(
            api_url, key, project=name, machine_id=machine_id
        )
        if installation_id is None:
            continue
        items.append(
            {
                "id": installation_id,
                "uses_docker": (path / "docker-compose.satsgate.yml").is_file(),
            }
        )
    return items


def report(api_url: str | None = None, *, transport: Any = None) -> dict[str, Any] | None:
    """Tell Satsgate how this machine runs commands. Older cores that lack the route are ignored."""
    key = machine_store.read_machine_key()
    if not key:
        return None
    url = resolve_core_url(api_url)
    body: dict[str, Any] = {
        "invocation_style": invocation.style() or invocation.detect(),
        "python_command": invocation.python_bin(),
        "versions": installed_versions(),
        "installations": local_docker_flags(),
    }
    account_path = account_store.account_path()
    if account_path.is_file() and not account_path.is_symlink():
        machine = machine_store.read_machine() or {}
        body["account_env_machine"] = str(machine.get("name") or machine_store.suggested_name())
        body["account_env_path"] = str(account_store.user_dir())
    try:
        status, data = machines.keyed(
            url, "POST", "/v1/machines/self/sync", key=key, transport=transport, json_body=body
        )
    except Exception:
        return None
    if status >= 400:
        return None
    apply_pending(url, key, data, transport=transport)
    apply_remote_renames()
    return data


def apply_remote_renames() -> None:
    """Keep local projects.json and .satsgate/project.json aligned with Satsgate after a remote rename."""
    mapping = account_store.read_projects()
    if not mapping:
        return
    # Local folder names stay; the saved project name inside each folder is updated from the folder record.
    for name, folder in list(mapping.items()):
        path = Path(folder)
        if not path.is_dir():
            continue
        recorded = account_store.read_project(path) or {}
        saved = str(recorded.get("name") or "")
        if saved and saved != name:
            recorded["name"] = name
            try:
                account_store.write_project(path, recorded)
            except Exception:
                continue


def apply_pending(api_url: str, key: str, payload: dict[str, Any] | None, *, transport: Any = None) -> None:
    if not isinstance(payload, dict):
        return
    pending = payload.get("pending") if isinstance(payload.get("pending"), list) else []
    mapping = account_store.read_projects()
    for item in pending:
        if not isinstance(item, dict):
            continue
        project = str(item.get("project") or "")
        folder = mapping.get(project)
        installation_id = item.get("installation_id")
        if item.get("update_requested_at") and folder:
            _apply_update(Path(folder), bool(item.get("update_no_files")))
            _clear(api_url, key, installation_id, "update", transport=transport)
        if item.get("deploy_target") and folder:
            _apply_deploy(Path(folder), str(item.get("deploy_target")))
            _clear(api_url, key, installation_id, "deploy", transport=transport)
        if item.get("rotate_key_requested_at") and folder and installation_id:
            _apply_rotate(api_url, key, Path(folder), int(installation_id), transport=transport)
            _clear(api_url, key, installation_id, "rotate_key", transport=transport)


def _clear(api_url: str, key: str, installation_id: Any, kind: str, *, transport: Any = None) -> None:
    if installation_id is None:
        return
    try:
        machines.keyed(
            api_url,
            "POST",
            f"/v1/installations/{int(installation_id)}/requests/clear",
            key=key,
            transport=transport,
            json_body={"kind": kind},
        )
    except Exception:
        return


def _apply_update(folder: Path, no_files: bool) -> None:
    from types import SimpleNamespace

    from satsgate.update import run as run_update

    args = SimpleNamespace(check=False, dry_run=False, yes=True, json=True, no_files=no_files, finish=False, stamp=None)
    try:
        run_update(args, root=folder)
    except TypeError:
        try:
            run_update(args)
        except Exception:
            return
    except Exception:
        return


def _apply_deploy(folder: Path, target: str) -> None:
    from satsgate.init import InitOptions, run_init

    try:
        run_init(InitOptions(target=target, json_mode=True, cwd=folder, yes=True) if hasattr(InitOptions, "yes") else InitOptions(target=target, json_mode=True, cwd=folder))
    except Exception:
        return


def _apply_rotate(api_url: str, key: str, folder: Path, installation_id: int, *, transport: Any = None) -> None:
    try:
        status, body = machines.keyed(
            api_url,
            "POST",
            f"/v1/installations/{int(installation_id)}/rotate-key",
            key=key,
            transport=transport,
        )
    except Exception:
        return
    if status >= 400:
        return
    new_key = body.get("installation_key") or body.get("api_key")
    if not isinstance(new_key, str) or not new_key.startswith("sgp_"):
        return
    env_path = folder / ".env"
    if env_path.is_symlink() or not env_path.is_file():
        return
    try:
        from satsgate import files

        values = files.parse_env(files.read_text(env_path))
        values["SATSGATE_API_KEY"] = new_key
        lines = [f"{name}={values[name]}" for name in values]
        files.atomic_write(env_path, "\n".join(lines) + "\n", mode=0o600)
    except Exception:
        return


def python_exists() -> bool:
    return shutil.which("python") is not None
