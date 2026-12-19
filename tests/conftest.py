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
