"""Detect whether this machine can open a local browser."""

from __future__ import annotations

import os
import sys
import webbrowser


def has_local_browser() -> bool:
    """False on SSH, or on Linux with no display, unless WSL can reach a browser."""
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY") or os.environ.get("SSH_CLIENT"):
        return False
    if sys.platform.startswith("linux"):
        display = (os.environ.get("DISPLAY") or "").strip()
        wayland = (os.environ.get("WAYLAND_DISPLAY") or "").strip()
        if display or wayland:
            return True
        if os.environ.get("WSL_DISTRO_NAME"):
            return _wsl_browser_available()
        return False
    return True


def _wsl_browser_available() -> bool:
    try:
        browser = webbrowser.get()
    except webbrowser.Error:
        return False
    name = getattr(browser, "name", "") or ""
    return bool(name)
