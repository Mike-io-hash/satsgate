"""Keep unit tests off the public BTC/USD endpoints and off Base mainnet."""

from __future__ import annotations

import os
import site
import sys
from pathlib import Path

import pytest

os.environ["SATSGATE_RATES_ENABLED"] = "0"
# Existing debit tests prove a prepaid charge. The production default is 500
# free unlocks; those tests opt into "pay from the first unlock" here.
# Pricing tests that need the real quota set SATSGATE_FREE_QUOTA themselves
# and reload, or monkeypatch config.FREE_QUOTA.
os.environ.setdefault("SATSGATE_FREE_QUOTA", "0")
# The production caps are 3 per IP and 100 per day. Suites mint more than
# three accounts from one test client, so they opt out unless a test sets
# the real caps back.
os.environ.setdefault("SATSGATE_SIGNUP_MAX_PER_IP_PER_DAY", "100000")
os.environ.setdefault("SATSGATE_SIGNUP_MAX_GLOBAL_PER_DAY", "100000")
os.environ.setdefault("SATSGATE_X402_CDP", "0")
os.environ.setdefault("SATSGATE_X402_CDP_KEY_ID", "")
os.environ.setdefault("SATSGATE_X402_CDP_KEY_SECRET", "")


def _simulate_linux_browser(monkeypatch, *, display: str | None, ssh: bool) -> None:
    """Force has_local_browser() independently of the runner's display or SSH session."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("SSH_TTY", raising=False)
    monkeypatch.delenv("SSH_CLIENT", raising=False)
    if display is None:
        monkeypatch.delenv("DISPLAY", raising=False)
    else:
        monkeypatch.setenv("DISPLAY", display)
    if ssh:
        monkeypatch.setenv("SSH_CONNECTION", "1 2 3 4")
    else:
        monkeypatch.delenv("SSH_CONNECTION", raising=False)


@pytest.fixture
def local_browser(monkeypatch):
    """Pretend this Linux machine has a local browser, even when the runner has no display."""
    _simulate_linux_browser(monkeypatch, display=":0", ssh=False)
    return True


@pytest.fixture(params=["no-display", "ssh"])
def no_local_browser(request, monkeypatch):
    """Pretend this machine has no local browser: Linux without a display, or an SSH session."""
    if request.param == "ssh":
        _simulate_linux_browser(monkeypatch, display=":0", ssh=True)
    else:
        _simulate_linux_browser(monkeypatch, display=None, ssh=False)
    return request.param


@pytest.fixture(autouse=True)
def _restore_project_key_env():
    """A Worker test may copy SATSGATE_API_KEY into os.environ. Do not leak it into the next test."""
    previous = os.environ.get("SATSGATE_API_KEY")
    yield
    if previous is None:
        os.environ.pop("SATSGATE_API_KEY", None)
    else:
        os.environ["SATSGATE_API_KEY"] = previous
    sys.modules.pop("server", None)


@pytest.fixture(autouse=True)
def _pin_python_command():
    """Keep existing tests stable: they spell module commands as python -m."""
    from satsgate import invocation

    invocation.set_python_bin("python")
    yield
    invocation.set_python_bin(None)


@pytest.fixture(autouse=True)
def _isolate_satsgate_home(tmp_path, monkeypatch):
    """Keep the global account folder out of the real user home."""
    home = tmp_path / "satsgate-home"
    home.mkdir()
    # Keep the real user site reachable after HOME moves. Tests that replace
    # PYTHONPATH still load packages from PYTHONUSERBASE.
    user_base = Path(site.getuserbase())
    user_site = Path(site.getusersitepackages())
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("SATSGATE_ACCOUNT_FILE", raising=False)
    if user_base.is_dir():
        monkeypatch.setenv("PYTHONUSERBASE", str(user_base))
    if user_site.is_dir():
        current = os.environ.get("PYTHONPATH", "")
        parts = [str(user_site)]
        if current:
            parts.append(current)
        monkeypatch.setenv("PYTHONPATH", os.pathsep.join(parts))
        if str(user_site) not in sys.path:
            sys.path.append(str(user_site))


@pytest.fixture(autouse=True)
def _reset_pr11_env(monkeypatch):
    """Drop host-gate env a previous test may have written onto the process."""
    for name in (
        "SATSGATE_TERMS_VERSION",
        "SATSGATE_TERMS_URL",
        "SATSGATE_TERMS_GRACE_UNTIL",
        "SATSGATE_TERMS_MIN_VERSION",
        "SATSGATE_REFERRALS",
        "SATSGATE_REFERRAL_MONTHLY_CAP_SATS",
        "SATSGATE_REFERRAL_LINK_BASE",
        "SATSGATE_GEOBLOCK_COUNTRIES",
        "SATSGATE_ABUSE_CONTACT",
        "SATSGATE_SITES_AUTO_APPROVE",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _x402_cdp_off():
    """A reloaded app copies os.environ. Reset the CDP switch around every test."""
    os.environ["SATSGATE_X402_CDP"] = "0"
    os.environ["SATSGATE_X402_CDP_KEY_ID"] = ""
    os.environ["SATSGATE_X402_CDP_KEY_SECRET"] = ""
    yield
    os.environ["SATSGATE_X402_CDP"] = "0"
    os.environ["SATSGATE_X402_CDP_KEY_ID"] = ""
    os.environ["SATSGATE_X402_CDP_KEY_SECRET"] = ""
