"""Cyan Start Card: how to start a stopped service. Saved changes apply while it runs."""

from __future__ import annotations

from typing import Any

from satsgate import invocation

START_INTRO = (
    "To start this project's service if it is stopped, open a new terminal "
    "tab, go to its folder on the machine where it runs, and run:"
)
START_APP_INTRO = (
    "To start this project's service if it is stopped, open a new terminal "
    "tab, go to its folder on the machine where it runs, and start your app:"
)
APPLY_LINE = "Changes saved here apply on their own while the service is running."
DOCKER_COMMAND = "docker compose -f docker-compose.satsgate.yml up"
FOLDER_LINE = "cd <project folder>"


def _proxy_command(style: str | None, python_command: str | None) -> str:
    prefix = invocation.proxy_for_machine(style, python_command)
    if isinstance(prefix, list):
        prefix = prefix[0]
    return f"{prefix} --config satsgate-proxy.yaml"


def start_card_lines(
    *,
    mode: str,
    uses_docker: bool | None,
    invocation_style: str | None,
    python_command: str | None,
) -> list[str] | None:
    """Lines inside the Start Card, or None when the card is omitted (gate mode)."""
    if mode == "gate":
        return None
    lines: list[str] = []
    if mode in {"protect", "sdk"}:
        lines.extend([START_APP_INTRO, f"  {FOLDER_LINE}", "  <start your project's app>", APPLY_LINE])
        return lines
    lines.extend([START_INTRO, f"  {FOLDER_LINE}"])
    docker_known = uses_docker is True
    docker_unknown = uses_docker is None
    prefix_unknown = not invocation_style
    if docker_known:
        lines.append(f"  {DOCKER_COMMAND}")
    elif prefix_unknown and docker_unknown:
        py = python_command or "python"
        lines.extend(
            [
                "  With uvx:",
                "    uvx satsgate-proxy --config satsgate-proxy.yaml",
                "  With pip (use python3 if python is not found):",
                f"    {py} -m satsgate_proxy --config satsgate-proxy.yaml",
                "  If running with Docker Compose:",
                f"    {DOCKER_COMMAND}",
            ]
        )
    elif prefix_unknown:
        py = python_command or "python"
        lines.extend(
            [
                "  With uvx:",
                "    uvx satsgate-proxy --config satsgate-proxy.yaml",
                "  With pip (use python3 if python is not found):",
                f"    {py} -m satsgate_proxy --config satsgate-proxy.yaml",
            ]
        )
    elif docker_unknown:
        lines.extend(
            [
                "  If running the proxy directly:",
                f"    {_proxy_command(invocation_style, python_command)}",
                "  If running with Docker Compose:",
                f"    {DOCKER_COMMAND}",
            ]
        )
    else:
        lines.append(f"  {_proxy_command(invocation_style, python_command)}")
    lines.append(APPLY_LINE)
    return lines


def start_card_text(info: dict[str, Any]) -> list[str] | None:
    return start_card_lines(
        mode=str(info.get("mode") or "proxy"),
        uses_docker=info.get("uses_docker"),
        invocation_style=info.get("invocation_style"),
        python_command=info.get("python_command"),
    )


def proxy_run_location_lines(command: str) -> list[str]:
    return [
        "Open a separate terminal window (not this menu), go to the project",
        "folder, and run:",
        f"  {command}",
    ]
