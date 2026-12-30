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


def local_docker_flags(*, transport: Any = None) -> list[dict[str, Any]]:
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
            api_url, key, project=name, machine_id=machine_id, transport=transport
        )
        if installation_id is None:
            continue
        items.append(
            {
                "id": installation_id,
                "uses_docker": (path / "docker-compose.satsgate.yml").is_file(),
                "project_folder": str(path),
            }
        )
    return items


def report(api_url: str | None = None, *, transport: Any = None) -> dict[str, Any] | None:
    """Tell Satsgate how this machine runs commands. Older cores that lack the route are ignored."""
    key = machine_store.read_machine_key() or account_store.read_account_key()
    if not key:
        return None
    url = resolve_core_url(api_url)
    body: dict[str, Any] = {
        "invocation_style": invocation.style() or invocation.detect(),
        "python_command": invocation.python_bin(),
        "versions": installed_versions(),
        "installations": local_docker_flags(transport=transport),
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
    if machine_store.read_machine_key():
        apply_pending(url, key, data, transport=transport)
        apply_remote_renames(data, api_url=url, key=key, transport=transport)
    return data


def apply_remote_renames(payload: dict[str, Any] | None = None, *, api_url: str | None = None, key: str | None = None, transport: Any = None) -> None:
    """Keep local projects.json and .satsgate/project.json aligned with Satsgate after a remote rename."""
    mapping = account_store.read_projects()
    if not mapping:
        return
    server_names: dict[str, str] = {}
    installations = []
    if isinstance(payload, dict) and isinstance(payload.get("installations"), list):
        installations = payload["installations"]
    elif key:
        try:
            status, body = machines.keyed(
                resolve_core_url(api_url), "GET", "/v1/installations", key=key, transport=transport
            )
            if status < 400 and isinstance(body, dict):
                installations = body.get("installations") or []
        except Exception:
            installations = []
    machine = machine_store.read_machine() or {}
    machine_id = machine.get("id")
    by_id: dict[int, str] = {}
    for item in installations:
        if not isinstance(item, dict):
            continue
        if machine_id is not None and item.get("machine_id") not in {None, machine_id}:
            continue
        project = str(item.get("project") or "")
        if project:
            server_names[project] = project
        if item.get("project_id") is not None and project:
            by_id[int(item["project_id"])] = project
    updated: dict[str, str] = {}
    for name, folder in list(mapping.items()):
        path = Path(folder)
        if not path.is_dir():
            updated[name] = folder
            continue
        recorded = account_store.read_project(path) or {}
        saved = str(recorded.get("name") or name)
        current = None
        if recorded.get("id") is not None:
            try:
                current = by_id.get(int(recorded["id"]))
            except (TypeError, ValueError):
                current = None
        current = current or server_names.get(saved) or server_names.get(name) or name
        if current != saved:
            recorded["name"] = current
            try:
                account_store.write_project(path, recorded)
            except Exception:
                pass
        updated[current] = folder
    if updated != mapping:
        try:
            account_store.write_projects(updated)
        except Exception:
            return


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


def _captured_stdio():
    """Keep pending-request JSON off the human terminal."""
    import io
    from contextlib import redirect_stderr, redirect_stdout

    stdout = io.StringIO()
    stderr = io.StringIO()
    return redirect_stdout(stdout), redirect_stderr(stderr), stdout, stderr


def _apply_update(folder: Path, no_files: bool) -> None:
    from types import SimpleNamespace

    from satsgate.update import run as run_update

    args = SimpleNamespace(check=False, dry_run=False, yes=True, json=True, no_files=no_files, finish=False, stamp=None)
    out_cm, err_cm, _stdout, _stderr = _captured_stdio()
    try:
        with out_cm, err_cm:
            try:
                run_update(args, root=folder, stdout=_stdout, stderr=_stderr)
            except TypeError:
                run_update(args, stdout=_stdout, stderr=_stderr)
    except Exception:
        return


def _apply_deploy(folder: Path, target: str) -> None:
    from satsgate.init import InitOptions, run_init

    out_cm, err_cm, stdout, stderr = _captured_stdio()
    try:
        options = (
            InitOptions(target=target, json_mode=True, cwd=folder, yes=True)
            if hasattr(InitOptions, "yes")
            else InitOptions(target=target, json_mode=True, cwd=folder)
        )
        with out_cm, err_cm:
            run_init(options, stdout=stdout, stderr=stderr)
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
