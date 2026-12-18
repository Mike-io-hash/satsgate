"""The five keys every JSON result carries, appended when a command does not have them yet.

Existing keys keep their names, types and order. Nothing already in the body is overwritten.
"""

from __future__ import annotations

from typing import Any

from satsgate import invocation


def finish(
    body: dict[str, Any],
    *,
    status: str | None = None,
    error: Any = None,
    next_steps: list[str] | None = None,
    action_required: list[Any] | None = None,
    warnings: list[Any] | None = None,
) -> dict[str, Any]:
    """Append any of the five common keys that are missing. Never reorders the body."""
    if "status" not in body:
        body["status"] = status if status is not None else ""
    if "error" not in body:
        body["error"] = error
    if "next_steps" not in body:
        body["next_steps"] = [] if next_steps is None else list(next_steps)
    if "action_required" not in body:
        body["action_required"] = [] if action_required is None else list(action_required)
    if "warnings" not in body:
        body["warnings"] = [] if warnings is None else list(warnings)
    if "menu_command" not in body:
        body["menu_command"] = f"{invocation.cli()} help --json"
    return body
