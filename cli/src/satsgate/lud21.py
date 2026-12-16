"""LUD-21 check right after the Lightning Address is typed, before any Satsgate account exists.

The CLI talks to the address's own LNURL-pay endpoint, the same public flow any wallet uses:
GET https://<domain>/.well-known/lnurlp/<user>, then the callback with the smallest amount it accepts.
The answer has a BOLT11 invoice (`pr`) and, under LUD-21, a `verify` URL. The CLI reads that URL once.
The invoice is never paid and expires by itself. No Satsgate account, key or server is involved.

An address the provider says does not exist stops init (`address_not_found`), including one already
saved. A provider that does not answer (`unreachable`) or is limiting requests (`rate_limited`) stops
init only when the address is new or changed. The address already saved is not a stop when its
provider is down or limiting requests: nothing is said here and the check after the test 402 still runs.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

TIMEOUT = 6.0
_ANSWER_LIMIT = 2000
_NOT_FOUND = re.compile(r"not found|unable to find|no such user|does not exist|unknown user", re.IGNORECASE)
_RATE = re.compile(r"too many|rate.?limit", re.IGNORECASE)


def _https(url: Any) -> bool:
    return isinstance(url, str) and urlsplit(url).scheme == "https" and bool(urlsplit(url).netloc)


def _with_amount(callback: str, amount_msat: int) -> str:
    return f"{callback}{'&' if '?' in callback else '?'}amount={amount_msat}"


def _clean_answer(text: str | None) -> str | None:
    """The provider's words: no control characters, collapsed whitespace, at most 80 characters."""
    if not isinstance(text, str) or not text:
        return None
    kept = [ch for ch in text if not unicodedata.category(ch).startswith("C")]
    collapsed = " ".join("".join(kept).split())
    if not collapsed:
        return None
    return collapsed[:80]


def _read_limited(response: httpx.Response, limit: int = _ANSWER_LIMIT) -> bytes:
    """At most `limit` bytes of the body. A huge answer is not read in full."""
    data = bytearray()
    for chunk in response.iter_bytes():
        if not chunk:
            continue
        room = limit - len(data)
        if room <= 0:
            break
        data += chunk[:room]
        if len(data) >= limit:
            break
    return bytes(data)


def _retry_after(response: httpx.Response) -> int | None:
    raw = response.headers.get("Retry-After")
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


def _rate_limited(response: httpx.Response, text: str | None, *, exists: bool) -> dict[str, Any]:
    return {
        "supported": None,
        "reason": "rate_limited",
        "exists": exists,
        "retry_after_seconds": _retry_after(response),
        "answer": _clean_answer(text),
    }


def _not_found_answer(text: str) -> dict[str, Any]:
    return {"supported": None, "reason": "address_not_found", "answer": _clean_answer(text)}


def _body_text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def probe(address: str, *, transport: Any = None, timeout: float = TIMEOUT) -> dict[str, Any]:
    """{"supported": True | False | None, "reason": str | None}. True: a verify URL that answers.
    False: an invoice came back without a verify URL. None: not checked (see reason).

    `address_not_found`, `unreachable` and `rate_limited` are the three results init can stop on.
    The dicts of every other outcome are unchanged."""
    user, _, domain = address.partition("@")
    if not user or not domain:
        return {"supported": None, "reason": "not_an_address"}
    try:
        with httpx.Client(timeout=timeout, transport=transport, follow_redirects=False) as http:
            first = http.get(f"https://{domain}/.well-known/lnurlp/{quote(user, safe='')}")
            if first.status_code == 404:
                return {"supported": None, "reason": "address_not_found"}
            # The payRequest is parsed from the whole body. The 2,000-byte cut is only for
            # non-JSON text compared with the not-found and rate-limit regexes.
            classified, offer = _classify_first(first)
            if classified is not None:
                return classified
            if not isinstance(offer, dict):
                return {"supported": None, "reason": "not_lnurl_pay"}
            callback = offer.get("callback")
            if not _https(callback):
                return {"supported": None, "reason": "not_lnurl_pay"}
            low = int(offer.get("minSendable") or 1000)
            high = int(offer.get("maxSendable") or 0)
            amount = max(1000, -(-low // 1000) * 1000)  # whole sats, at least 1
            if high and amount > high:
                return {"supported": None, "reason": "amount_out_of_range"}
            callback_response = http.get(_with_amount(callback, amount))
            limited = _callback_stop(callback_response)
            if limited is not None:
                return limited
            answer = callback_response.json()
            if isinstance(answer, dict) and answer.get("status") == "ERROR":
                reason = answer.get("reason") if isinstance(answer.get("reason"), str) else ""
                if _RATE.search(reason):
                    return _rate_limited(callback_response, reason, exists=True)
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


def _classify_first(response: httpx.Response) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(result, None) when this answer is not a payRequest. (None, offer) when it is.

    A JSON body is parsed whole. The not-found and rate-limit regexes run on its ``reason`` only when
    ``status`` is ``ERROR``. They never run on a payRequest. Non-JSON text is cut to 2,000 bytes first.
    """
    text = _body_text(response.content)
    stripped = text.lstrip()
    html = stripped.startswith("<")
    offer: Any = None
    parsed = False
    if stripped and not html:
        try:
            offer = json.loads(text)
            parsed = True
        except ValueError:
            parsed = False
    if parsed:
        if not isinstance(offer, dict):
            return {"supported": None, "reason": "not_lnurl_pay"}, None
        if offer.get("status") == "ERROR":
            reason = offer.get("reason") if isinstance(offer.get("reason"), str) else ""
            if response.status_code == 429 or (reason and _RATE.search(reason)):
                return _rate_limited(response, reason or None, exists=False), None
            if reason and _NOT_FOUND.search(reason):
                return _not_found_answer(reason), None
            if response.status_code >= 500:
                return {"supported": None, "reason": "unreachable"}, None
            return {"supported": None, "reason": "not_lnurl_pay"}, None
        if response.status_code == 429:
            return _rate_limited(response, None, exists=False), None
        if response.status_code >= 500:
            return {"supported": None, "reason": "unreachable"}, None
        if response.status_code >= 400:
            return {"supported": None, "reason": "not_lnurl_pay"}, None
        if offer.get("tag") == "payRequest":
            return None, offer
        return {"supported": None, "reason": "not_lnurl_pay"}, None
    snippet = "" if html else text[:_ANSWER_LIMIT]
    if response.status_code == 429 or (snippet and _RATE.search(snippet)):
        return _rate_limited(response, snippet or None, exists=False), None
    if snippet and _NOT_FOUND.search(snippet):
        return _not_found_answer(snippet), None
    if response.status_code >= 500:
        return {"supported": None, "reason": "unreachable"}, None
    return {"supported": None, "reason": "not_lnurl_pay"}, None


def _callback_stop(response: httpx.Response) -> dict[str, Any] | None:
    """A callback that is rate-limited. None: the caller reads the body as before."""
    if response.status_code != 429:
        return None
    raw = _read_limited(response)
    text = _body_text(raw)
    stripped = text.lstrip()
    words: str | None = None
    if stripped and not stripped.startswith("<"):
        try:
            body = json.loads(text)
        except ValueError:
            body = None
        if isinstance(body, dict) and isinstance(body.get("reason"), str):
            words = body["reason"]
        elif not isinstance(body, dict):
            words = text
    return _rate_limited(response, words, exists=True)
