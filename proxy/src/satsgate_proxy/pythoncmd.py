"""Spell python -m as python3 -m when python is not installed."""

from __future__ import annotations

import os
import shutil


def python_bin() -> str:
    if shutil.which("python"):
        return "python"
    if shutil.which("python3"):
        return "python3"
    if os.name == "nt" and shutil.which("py"):
        return "py"
    return "python3" if os.name != "nt" else "py"


def module_proxy() -> str:
    return f"{python_bin()} -m satsgate_proxy"
