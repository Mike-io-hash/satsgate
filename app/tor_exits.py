"""Known Tor exit nodes for the region block. The list is a local text file.

scripts/tor_exit_update.py writes it from the Tor Project bulk exit list (one
IP per line; lines starting with # are comments). The file is reread when its
mtime changes. Nothing is downloaded here.

Fail open: a missing or unreadable file blocks nobody. A stale file (older than
SATSGATE_TOR_EXITS_MAX_AGE_HOURS) is still used, so the exits it lists stay
blocked; it only misses exits that appeared since. Both states show in
GET /v1/admin/compliance so monitoring can alert. Commercial VPNs are not
listed and are not blocked.
"""

from __future__ import annotations

import ipaddress
import logging
import threading
import time
from pathlib import Path

from . import config

log = logging.getLogger("satsgate.tor_exits")
_lock = threading.Lock()
_exits: frozenset[str] | None = None
_mtime: float | None = None
_path: str | None = None
_last_log = 0.0


def _log_once(message: str) -> None:
    global _last_log
    now = time.monotonic()
    if now - _last_log < 3600:
        return
    _last_log = now
    log.warning("%s", message)


def canonical(ip: str | None) -> str | None:
    if not ip or not isinstance(ip, str) or len(ip) > 64:
        return None
    try:
        addr = ipaddress.ip_address(ip.strip().split("%", 1)[0])
    except ValueError:
        return None
    mapped = getattr(addr, "ipv4_mapped", None)
    return str(mapped if mapped is not None else addr)


def parse(text: str) -> frozenset[str]:
    found: set[str] = set()
    for line in text.splitlines():
        item = line.strip()
        if not item or item.startswith("#"):
            continue
        ip = canonical(item)
        if ip is not None:
            found.add(ip)
    return frozenset(found)


def _current() -> tuple[frozenset[str], float] | None:
    """(exits, mtime), or None when the file is missing or unreadable."""
    global _exits, _mtime, _path
    target = config.TOR_EXITS_FILE
    file = Path(target)
    try:
        mtime = file.stat().st_mtime
    except OSError:
        _log_once("tor exit list missing; Tor exits are not blocked until it is written")
        return None
    with _lock:
        if _exits is not None and _path == target and _mtime == mtime:
            return _exits, mtime
        try:
            exits = parse(file.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            _log_once("tor exit list unreadable; Tor exits are not blocked until it is readable")
            return None
        _exits, _mtime, _path = exits, mtime, target
        return exits, mtime


def is_exit(ip: str | None) -> bool:
    if not config.TOR_BLOCK:
        return False
    key = canonical(ip)
    if key is None:
        return False
    loaded = _current()
    if loaded is None:
        return False
    exits, mtime = loaded
    if time.time() - mtime > int(config.TOR_EXITS_MAX_AGE_SECONDS):
        _log_once("tor exit list is stale; check the update cron")
    return key in exits


def status(now: float | None = None) -> dict:
    if not config.TOR_BLOCK:
        return {"tor_exits": "off"}
    loaded = _current()
    if loaded is None:
        return {"tor_exits": "missing", "tor_exits_count": None, "tor_exits_age_hours": None}
    exits, mtime = loaded
    clock = time.time() if now is None else now
    age = max(0.0, clock - mtime)
    state = "stale" if age > int(config.TOR_EXITS_MAX_AGE_SECONDS) else "ok"
    if not exits:
        state = "missing"
    return {"tor_exits": state, "tor_exits_count": len(exits), "tor_exits_age_hours": round(age / 3600, 1)}
