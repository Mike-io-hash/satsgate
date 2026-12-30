"""Shared USDC-pending notices, proxy-version checks, and save lines."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from satsgate import invocation
from satsgate.closing import in_project_menu
from satsgate.publicurl import HAND_EDITED_PENDING


def version_tuple(value: str) -> tuple[int, ...]:
    parts = []
    for piece in str(value or "").split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def proxy_supports_public_url(info: dict[str, Any] | None) -> bool | None:
    if not isinstance(info, dict):
        return None
    if info.get("uses_docker") is True:
        return None
    versions = info.get("versions") if isinstance(info.get("versions"), dict) else {}
    raw = versions.get("satsgate-proxy") if isinstance(versions, dict) else None
    if not raw:
        return None
    parsed = version_tuple(str(raw))
    if not parsed:
        return None
    return parsed >= (0, 22, 4)


def yaml_owned(root: Path, config_name: str = "satsgate-proxy.yaml") -> bool:
    path = root / config_name
    if not path.is_file() or path.is_symlink():
        return False
    try:
        from satsgate.catalog import owned

        return owned(path.read_text(encoding="utf-8"))
    except OSError:
        return False


def pending_hint(
    *,
    test_mode: bool,
    remote: bool,
    project: str | None = None,
    owned_yaml: bool = True,
) -> str:
    if not remote and not owned_yaml:
        return HAND_EDITED_PENDING
    cli = invocation.cli()
    if in_project_menu() and (remote or owned_yaml):
        if test_mode:
            return "USDC (test mode) is pending until you add a public URL. Add it in 2) price with url=https://your-api.example"
        return "USDC is pending until you add a public HTTPS URL. Add it in 2) price with url=https://your-api.example"
    if remote:
        name = project or "this-project"
        cmd = f"{cli} price --project {name} --public-url https://your-api.example"
        if test_mode:
            return f"USDC (test mode) is pending until you add a public URL: {cmd}"
        return f"USDC is pending until you add a public HTTPS URL: {cmd}"
    cmd = f"{cli} price --public-url https://your-api.example"
    if test_mode:
        return f"USDC (test mode) is pending until you add a public URL: {cmd}"
    return f"USDC is pending until you add a public HTTPS URL: {cmd}"


def pending_status_line(*, remote: bool, project: str | None = None, owned_yaml: bool = True) -> str:
    if not remote and not owned_yaml:
        return "Status: Lightning OK · USDC pending. " + HAND_EDITED_PENDING
    cli = invocation.cli()
    if in_project_menu() and (remote or owned_yaml):
        return "Status: Lightning OK · USDC pending. Add a public HTTPS URL in 2) price with url=https://your-api.example"
    if remote:
        name = project or "this-project"
        return (
            "Status: Lightning OK · USDC pending. Add a public HTTPS URL with: "
            f"{cli} price --project {name} --public-url https://your-api.example"
        )
    return (
        "Status: Lightning OK · USDC pending. Add a public HTTPS URL with: "
        f"{cli} price --public-url https://your-api.example"
    )


def next_step_command(*, remote: bool, project: str | None = None) -> str:
    cli = invocation.cli()
    if remote:
        return f"{cli} price --project {project or 'this-project'} --public-url https://your-api.example"
    return f"{cli} price --public-url https://your-api.example"


def update_cmd_for_machine(info: dict[str, Any]) -> str:
    prefix = invocation.cli_for_machine(
        info.get("invocation_style"),
        info.get("python_command"),
        fallback_both=not info.get("invocation_style"),
    )
    if isinstance(prefix, list):
        return f"{prefix[0]} update (or {prefix[1]} update)"
    return f"{prefix} update"


def http_note_outside(*, remote: bool = False, project: str | None = None) -> str:
    if in_project_menu():
        return (
            "Note: external USDC buyers typically need a public https:// URL. "
            "You can update it anytime in 2) price with url=https://your-api.example"
        )
    cli = invocation.cli()
    if remote:
        cmd = f"{cli} price --project {project or 'this-project'} --public-url https://your-api.example"
    else:
        cmd = f"{cli} price --public-url https://your-api.example"
    return f"Note: external USDC buyers typically need a public https:// URL. You can update it anytime with: {cmd}"
