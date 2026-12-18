"""Terms acceptance for init, try, and status: one question for a person, --accept-terms for an agent.

The core decides who may charge. This module only reads the account's terms fields, asks once,
and records the answer with POST /v1/client/terms. Servers that do not ask for acceptance return
terms_version null, and nothing here runs.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

DECLARATION = (
    "By accepting, you declare that you are not in Cuba, Iran, North Korea, or the Crimea, Donetsk, or Luhansk "
    "regions of Ukraine, that you are not on a sanctions list, and that you are not collecting for anyone who is. "
    "You also agree not to get around the region block with a VPN, a proxy, or Tor."
)
DEFAULT_URL = "https://satsgate.org/terms"
NOT_RECORDED = "Terms could not be recorded. Your setup is saved. Run satsgate status --accept-terms to try again."


def human_day(raw: Any) -> str | None:
    """An English UTC calendar day, such as ``15 Dec 2026``. None when ``raw`` is not a date."""
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        moment = datetime.strptime(raw[:10], "%Y-%m-%d")
    except ValueError:
        return None
    return f"{moment.day} {_MONTHS[moment.month - 1]} {moment.year}"


def grace_sentence(raw: Any) -> str:
    """Human form of a terms grace date. An unparseable value keeps the original text."""
    day = human_day(raw)
    if day is None:
        shown = raw if isinstance(raw, str) and raw else "an unknown date"
        return f"Charging continues through {shown} UTC."
    return f"Charging continues through {day} (UTC)."


def view(info: dict[str, Any]) -> dict[str, Any] | None:
    """The `terms` object of the JSON output, or None when this server does not ask."""
    version = info.get("terms_version")
    if not isinstance(version, str) or not version:
        return None
    out = {
        "version": version,
        "accepted": bool(info.get("terms_accepted")),
        "can_charge": bool(info.get("terms_can_charge")),
        "grace_until": info.get("terms_grace_until"),
        "next_step": info.get("terms_next_step"),
    }
    # Present only when the core sent them. `version` stays the one that counts for charging.
    if "terms_current_version" in info:
        out["current_version"] = info.get("terms_current_version")
    if "terms_current_accepted" in info:
        out["current_accepted"] = bool(info.get("terms_current_accepted"))
    if "referral_needs_terms" in info:
        out["referral_needs_terms"] = bool(info.get("referral_needs_terms"))
    return out


def record(api_url: str, key: str, version: str, transport: Any = None) -> dict[str, Any]:
    """POST /v1/client/terms. Raises on any failure."""
    with httpx.Client(timeout=15.0, transport=transport) as http:
        response = http.post(
            f"{api_url.rstrip('/')}/v1/client/terms",
            headers={"X-Api-Key": key, "Content-Type": "application/json"},
            json={"accept_terms": version},
        )
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict) or body.get("terms_accepted") is not True:
        raise ValueError("terms not recorded")
    return body


def settle(
    info: dict[str, Any],
    *,
    api_url: str,
    key: str,
    transport: Any,
    accept: bool,
    ask: Any = None,
    say: Any = None,
    warnings: list[str] | None = None,
    again: bool = False,
    upgrade: bool = False,
) -> dict[str, Any] | None:
    """Ask (person) or use --accept-terms (agent), record, and return the `terms` view.

    `ask` is None for an agent: nothing is asked and nothing is recorded without --accept-terms.
    `again` is the second ask of one run: a shorter text, the same question.
    `upgrade` is only for ``satsgate status --accept-terms``: an account that already charges can
    accept the current terms version. init and try never pass it, so they do not accept a new version.
    """
    current = view(info)
    if current is None:
        return None
    if current["accepted"]:
        current_version = current.get("current_version")
        if (
            upgrade
            and accept
            and isinstance(current_version, str)
            and current_version
            and current.get("current_accepted") is False
        ):
            try:
                recorded = view(record(api_url, key, current_version, transport))
            except Exception:
                if warnings is not None:
                    warnings.append("terms_not_recorded")
                return current
            if say is not None and recorded is not None:
                say(f"Terms accepted (version {recorded['version']}).")
            return recorded or current
        return current
    want = bool(accept)
    if not want and ask is not None:
        url = info.get("terms_url") or DEFAULT_URL
        if say is not None and again:
            if current["can_charge"] and current.get("grace_until"):
                say(f"Terms: not accepted yet. {grace_sentence(current['grace_until'])}")
            else:
                say("Terms: not accepted yet. Buyers cannot pay until you accept.")
            say(f"Read the terms: {url}")
        elif say is not None:
            say(f"Terms: {DECLARATION}")
            say(f"Read the terms: {url}")
        answer = ask(f"Accept the Satsgate terms (version {current['version']})? [y/N] ")
        want = answer.strip().lower() in {"y", "yes"}
    if not want:
        return current
    try:
        recorded = view(record(api_url, key, current["version"], transport))
    except Exception:
        if warnings is not None:
            warnings.append("terms_not_recorded")
        if current["can_charge"]:
            return current
        return {**current, "next_step": NOT_RECORDED}
    if say is not None and recorded is not None:
        say(f"Terms accepted (version {recorded['version']}).")
    return recorded or current
