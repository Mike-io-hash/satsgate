"""Lightning Address guide shared by `init` and `try`. The live LUD-21 check overrides the dated list."""

from __future__ import annotations

import json
from importlib.resources import files as resource_files
from typing import Any


def providers() -> dict[str, Any]:
    """The dated provider list shipped with the package."""
    text = (resource_files("satsgate") / "lud21_providers.json").read_text(encoding="utf-8")
    data = json.loads(text)
    return {
        "checked_on": str(data["checked_on"]),
        "providers": [str(name) for name in data["providers"]],
        "note": str(data["note"]),
    }


def address_options() -> dict[str, Any]:
    """JSON field for agents. Same data as the human text."""
    data = providers()
    return {
        "needs": "A Lightning Address (name@domain) that advertises LUD-21 verify.",
        "checked_on": data["checked_on"],
        "providers": data["providers"],
        "note": data["note"],
    }


def guide_lines() -> list[str]:
    data = providers()
    names = ", ".join(data["providers"])
    return [
        "You need a Lightning Address to receive payments. It looks like name@domain.",
        "For a person to pay by scanning a QR, the address must advertise LUD-21 verify.",
        f"Providers that advertised it on {data['checked_on']} (alphabetical, not an endorsement): {names}.",
        "This list can change. Satsgate checks your own address live, and that check is what counts.",
    ]


def guide_step(command: str = "init", *, replace: bool = False) -> str:
    """One `next_steps` line for agent mode. `replace` when the account already has an address."""
    data = providers()
    if replace:
        how = f"then run satsgate {command} --lightning-address YOUR_NEW_LIGHTNING_ADDRESS --replace-lightning-address"
    else:
        how = "then pass it with --lightning-address"
    return (
        f"Get a Lightning Address that advertises LUD-21 verify, {how}. "
        f"Providers that advertised it on {data['checked_on']}: {', '.join(data['providers'])}. "
        "The live check is what counts."
    )
