"""Read the payment hash and resource out of a satsgate macaroon.

This does not verify the signature. The core does that on verify and status.

``pymacaroons`` reads the token when it can be imported. Where it cannot (a Cloudflare Python Worker:
its PyNaCl dependency has no WebAssembly build), a small pure-Python reader parses the same two formats,
v1 and v2 binary, for the caveat identifiers only.
"""

from __future__ import annotations

import base64
import logging
import re

_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
log = logging.getLogger("satsgate_proxy")
_MAX_TOKEN = 16384


def _b64(text: str) -> bytes:
    raw = text.strip().replace("-", "+").replace("_", "/")
    raw += "=" * (-len(raw) % 4)
    return base64.b64decode(raw, validate=True)


def _varint(data: bytes, pos: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if pos >= len(data) or shift > 28:
            raise ValueError("bad varint")
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7


def _caveats_v2(data: bytes) -> list[bytes]:
    """Caveat identifiers of a v2 binary macaroon (libmacaroons format)."""
    pos = 1  # version byte 0x02

    def section() -> list[tuple[int, bytes]]:
        nonlocal pos
        fields: list[tuple[int, bytes]] = []
        while True:
            kind, pos = _varint(data, pos)
            if kind == 0:
                return fields
            size, pos = _varint(data, pos)
            if pos + size > len(data):
                raise ValueError("truncated field")
            fields.append((kind, data[pos : pos + size]))
            pos += size

    header = section()
    if not any(kind == 2 for kind, _ in header):
        raise ValueError("no identifier")
    out: list[bytes] = []
    while True:
        fields = section()
        if not fields:
            break
        out.extend(value for kind, value in fields if kind == 2)
    return out


def _caveats_v1(data: bytes) -> list[bytes]:
    """Caveat identifiers of a v1 macaroon: packets of 4 hex digits of length, then "key value\n"."""
    pos, out, seen_id = 0, [], False
    while pos < len(data):
        size = int(data[pos : pos + 4], 16)
        if size < 6 or pos + size > len(data):
            raise ValueError("bad packet")
        body = data[pos + 4 : pos + size].rstrip(b"\n")
        key, _, value = body.partition(b" ")
        if key == b"identifier":
            seen_id = True
        elif key == b"cid":
            out.append(value)
        pos += size
    if not seen_id:
        raise ValueError("no identifier")
    return out


def _pure_caveats(compact: str) -> list[bytes]:
    if len(compact) > _MAX_TOKEN:
        raise ValueError("token too long")
    data = _b64(compact)
    if data[:1] == b"\x02":
        return _caveats_v2(data)
    return _caveats_v1(data)


def _caveat_ids(compact: str) -> list[bytes]:
    try:
        from pymacaroons import Macaroon
    except Exception:  # ImportError, or PyNaCl failing to load its native library
        return _pure_caveats(compact)
    mac = Macaroon.deserialize(compact)
    out = []
    for caveat in mac.caveats:
        raw = caveat.caveat_id
        out.append(raw if isinstance(raw, bytes) else str(raw).encode("utf-8"))
    return out


def macaroon_fields(token: str) -> dict[str, str] | None:
    compact = "".join(str(token).split())
    if not compact:
        return None
    fields: dict[str, str] = {}
    try:
        for raw in _caveat_ids(compact):
            text = raw.decode("utf-8")
            if "=" not in text:
                continue
            key, value = text.split("=", 1)
            fields[key] = value
    except Exception:
        log.debug("macaroon could not be decoded")
        return None
    payment_hash = fields.get("ph", "")
    if not _HEX64.fullmatch(payment_hash):
        return None
    fields["ph"] = payment_hash.lower()
    return fields
