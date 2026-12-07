"""LUD-21 check right after the Lightning Address is typed, before any Satsgate account exists.

The CLI talks to the address's own LNURL-pay endpoint, the same public flow any wallet uses:
GET https://<domain>/.well-known/lnurlp/<user>, then the callback with the smallest amount it accepts.
The answer has a BOLT11 invoice (`pr`) and, under LUD-21, a `verify` URL. The CLI reads that URL once.
The invoice is never paid and expires by itself. No Satsgate account, key or server is involved.
Every failure (offline, timeout, odd answer) is "not checked", never a stop.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlsplit

import httpx

TIMEOUT = 6.0


def _https(url: Any) -> bool:
    return isinstance(url, str) and urlsplit(url).scheme == "https" and bool(urlsplit(url).netloc)


def _with_amount(callback: str, amount_msat: int) -> str:
    return f"{callback}{'&' if '?' in callback else '?'}amount={amount_msat}"


def probe(address: str, *, transport: Any = None, timeout: float = TIMEOUT) -> dict[str, Any]:
    """{"supported": True | False | None, "reason": str | None}. True: a verify URL that answers.
    False: an invoice came back without a verify URL. None: not checked (see reason)."""
    user, _, domain = address.partition("@")
    if not user or not domain:
        return {"supported": None, "reason": "not_an_address"}
    try:
        with httpx.Client(timeout=timeout, transport=transport, follow_redirects=False) as http:
            first = http.get(f"https://{domain}/.well-known/lnurlp/{quote(user, safe='')}")
            if first.status_code == 404:
                return {"supported": None, "reason": "address_not_found"}
            offer = first.json()
            if not isinstance(offer, dict) or offer.get("status") == "ERROR" or offer.get("tag") != "payRequest":
                return {"supported": None, "reason": "not_lnurl_pay"}
            callback = offer.get("callback")
            if not _https(callback):
                return {"supported": None, "reason": "not_lnurl_pay"}
            low = int(offer.get("minSendable") or 1000)
            high = int(offer.get("maxSendable") or 0)
            amount = max(1000, -(-low // 1000) * 1000)  # whole sats, at least 1
            if high and amount > high:
                return {"supported": None, "reason": "amount_out_of_range"}
            answer = http.get(_with_amount(callback, amount)).json()
            if not isinstance(answer, dict) or answer.get("status") == "ERROR" or not isinstance(answer.get("pr"), str):
                return {"supported": None, "reason": "no_invoice"}
            verify = answer.get("verify")
            if verify is None:
                return {"supported": False, "reason": None}
            if not _https(verify):
                return {"supported": False, "reason": "verify_not_https"}
            state = http.get(verify).json()
            if isinstance(state, dict) and state.get("status") != "ERROR" and "settled" in state:
                return {"supported": True, "reason": None}
            return {"supported": None, "reason": "verify_unreadable"}
    except (httpx.HTTPError, ValueError, TypeError):
        return {"supported": None, "reason": "unreachable"}
