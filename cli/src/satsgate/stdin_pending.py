"""Share one background stdin reader per stream so a later prompt does not steal its line.

`_wait_for_wallet` starts a reader so Enter can skip the poll. When the wallet connects
by itself, that reader is still blocked. The next prompt must consume that same reader
instead of calling `readline()` beside it.
"""

from __future__ import annotations

import threading
import weakref
from typing import Any, TextIO

_LOCK = threading.Lock()
_PENDING: dict[int, dict[str, Any]] = {}
_REFS: dict[int, weakref.ref[Any]] = {}


def _drop(key: int) -> None:
    with _LOCK:
        _PENDING.pop(key, None)
        _REFS.pop(key, None)


def read_in_background(stdin: TextIO) -> dict[str, Any]:
    """Start one stdin read without blocking. A second call on the same stream reuses it."""
    key = id(stdin)
    with _LOCK:
        existing = _PENDING.get(key)
        if existing is not None:
            return existing
        holder: dict[str, Any] = {"done": threading.Event(), "line": "", "error": None}
        _PENDING[key] = holder
        try:
            _REFS[key] = weakref.ref(stdin, lambda _ref, held=key: _drop(held))
        except TypeError:
            pass

    def read() -> None:
        try:
            holder["line"] = stdin.readline()
        except KeyboardInterrupt:
            holder["error"] = KeyboardInterrupt()
            holder["line"] = ""
        except Exception:
            holder["line"] = ""
        holder["done"].set()

    threading.Thread(target=read, daemon=True).start()
    return holder


def pending_holder(stdin: TextIO) -> dict[str, Any] | None:
    with _LOCK:
        return _PENDING.get(id(stdin))


def take_pending_line(stdin: TextIO) -> str | None:
    """Wait for a pending background reader on this stream and clear it. None if there is none."""
    key = id(stdin)
    with _LOCK:
        holder = _PENDING.pop(key, None)
        _REFS.pop(key, None)
    if holder is None:
        return None
    holder["done"].wait()
    error = holder.get("error")
    if isinstance(error, BaseException):
        raise error
    return str(holder["line"])


def drop_pending(stdin: TextIO, holder: dict[str, Any] | None = None) -> None:
    """Forget a pending reader after its line has already been consumed."""
    key = id(stdin)
    with _LOCK:
        current = _PENDING.get(key)
        if holder is None or current is holder:
            _PENDING.pop(key, None)
            _REFS.pop(key, None)


def read_line(stdin: TextIO) -> str:
    """The next line from stdin, taking a pending background reader first when one exists."""
    pending = take_pending_line(stdin)
    if pending is not None:
        return pending
    return stdin.readline()
