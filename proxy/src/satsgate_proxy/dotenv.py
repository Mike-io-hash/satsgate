"""Read ./.env without extra packages. Values are never logged."""

from __future__ import annotations

import re
from pathlib import Path

_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def read_dotenv(path: str | Path) -> dict[str, str]:
    """Name to value, from a .env file. A missing or unreadable file is an empty dict.

    Handles blank lines, ``#`` comment lines, an ``export`` prefix, and single or double
    quotes around the value. The first line for a name wins. A UTF-8 byte order mark
    (Windows Notepad) is ignored. Nothing here changes ``os.environ``.
    """
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return {}
    found: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        name, sep, value = line.partition("=")
        name = name.strip()
        if not sep or not _NAME.fullmatch(name) or name in found:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        found[name] = value
    return found
