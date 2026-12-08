"""Compare an image ``pip freeze`` with the hashed proxy lock.

Names and versions are compared case-insensitively. ``satsgate-proxy`` is the
package the image installs from source, so it is not in the lock.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / "proxy" / "requirements-image.txt"
_PIN = re.compile(r"^([A-Za-z0-9_.-]+)==([^\\\s]+)")


def _name(text: str) -> str:
    """pip compares names with ``-``, ``_`` and ``.`` folded together, ignoring case."""
    return re.sub(r"[-_.]+", "-", text).lower()


def pins(text: str) -> dict[str, str]:
    """Package name to version, from a lock file or ``pip freeze``."""
    found: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        matched = _PIN.match(line)
        if matched:
            found[_name(matched.group(1))] = matched.group(2)
    return found


def compare(lock_text: str, freeze_text: str, *, ignore: tuple[str, ...] = ("satsgate-proxy",)) -> list[str]:
    """Problems when ``freeze_text`` is not the lock, ignoring ``satsgate-proxy``."""
    locked = pins(lock_text)
    frozen = {name: version for name, version in pins(freeze_text).items() if name not in ignore}
    problems: list[str] = []
    for name in sorted(set(locked) | set(frozen)):
        want = locked.get(name)
        got = frozen.get(name)
        if want is None:
            problems.append(f"extra {name}=={got}")
        elif got is None:
            problems.append(f"missing {name}=={want}")
        elif got.lower() != want.lower():
            problems.append(f"{name} lock {want} freeze {got}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check pip freeze against the proxy image lock.")
    parser.add_argument("--check-freeze", action="store_true", help="Read pip freeze on stdin.")
    parser.add_argument("--lock", type=Path, default=LOCK)
    args = parser.parse_args(argv)
    if not args.check_freeze:
        parser.error("pass --check-freeze")
    problems = compare(args.lock.read_text(encoding="utf-8"), sys.stdin.read())
    if problems:
        sys.stderr.write("image freeze does not match the lock:\n")
        for item in problems:
            sys.stderr.write(f"  {item}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
