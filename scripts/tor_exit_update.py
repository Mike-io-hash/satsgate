#!/usr/bin/env python3
"""Download the Tor Project bulk exit list and write tor-exits.txt.

Stdlib only. Core never calls this. Run it from cron every 3 hours on the
host, writing into the directory mounted read-only at /data/tor.

The source is the Tor Project's own list of current exit addresses:
https://check.torproject.org/torbulkexitlist (one IPv4 address per line).
A failed download, a non-200 answer, a body over 1 MiB, a line that is not an
IP address, or fewer than MIN_EXITS addresses keeps the previous file and
exits non-zero. The new file is written next to the old one and moved into
place, so core never reads half a file. Core treats a missing file as "do not
block Tor" and a file older than SATSGATE_TOR_EXITS_MAX_AGE_HOURS as stale.
"""

from __future__ import annotations

import ipaddress
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

SOURCE = "https://check.torproject.org/torbulkexitlist"
DEFAULT_DEST = "/data/tor/tor-exits.txt"
MIN_EXITS = 300
MAX_BYTES = 1024 * 1024
TIMEOUT = 60


class UpdateError(Exception):
    pass


def fetch(url: str = SOURCE, *, opener=urlopen) -> str:
    request = Request(url, headers={"User-Agent": "satsgate-tor-exit-update"})
    try:
        with opener(request, timeout=TIMEOUT) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise UpdateError(f"download answered HTTP {status}")
            body = response.read(MAX_BYTES + 1)
    except (HTTPError, URLError, OSError) as exc:
        raise UpdateError(f"download failed ({exc.__class__.__name__})") from exc
    if len(body) > MAX_BYTES:
        raise UpdateError("download is larger than 1 MiB")
    return body.decode("utf-8", errors="replace")


def parse(text: str, *, minimum: int = MIN_EXITS) -> list[str]:
    found: set[str] = set()
    for number, line in enumerate(text.splitlines(), start=1):
        item = line.strip()
        if not item or item.startswith("#"):
            continue
        try:
            found.add(str(ipaddress.ip_address(item)))
        except ValueError as exc:
            raise UpdateError(f"line {number} is not an IP address") from exc
    if len(found) < minimum:
        raise UpdateError(f"only {len(found)} addresses (need at least {minimum})")
    return sorted(found, key=lambda ip: (ipaddress.ip_address(ip).version, ipaddress.ip_address(ip)))


def write(dest: Path, exits: list[str], *, now: datetime | None = None) -> None:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    dest.parent.mkdir(parents=True, exist_ok=True)
    header = f"# source: {SOURCE}\n# generated: {stamp}\n# count: {len(exits)}\n"
    fd, tmp = tempfile.mkstemp(prefix=".tor-exits.", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(header + "\n".join(exits) + "\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None, *, opener=urlopen) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    dest = Path(args[0] if args else os.environ.get("SATSGATE_TOR_EXITS_FILE", DEFAULT_DEST))
    try:
        exits = parse(fetch(opener=opener))
        write(dest, exits)
    except UpdateError as exc:
        print(f"tor exit update failed: {exc}", file=sys.stderr)
        print("kept the existing file", file=sys.stderr)
        return 1
    print(f"wrote {dest} with {len(exits)} addresses from {SOURCE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
