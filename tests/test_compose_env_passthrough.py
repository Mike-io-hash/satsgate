"""docker-compose.yml passes the settings the core and the gate read.

Compose gives a container only the variables it lists. A setting the code reads but compose
does not pass is silently ignored on the server, whatever the env file says. The terms grace
date was missed that way: without it the core starts with acceptance not enforced.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
NAME = re.compile(r"^SATSGATE_[A-Z0-9_]+$")
REFERENCE = re.compile(r"^\$\{(SATSGATE_[A-Z0-9_]+)(:-[^}]*)?\}$")

# Settings that must reach the core. Each one changes what the hosted service does.
CORE_MUST_PASS = (
    "SATSGATE_TERMS_VERSION",
    "SATSGATE_TERMS_URL",
    "SATSGATE_TERMS_GRACE_UNTIL",
    "SATSGATE_TERMS_MIN_VERSION",
    "SATSGATE_REFERRALS",
    "SATSGATE_REFERRAL_MONTHLY_CAP_SATS",
    "SATSGATE_REFERRAL_LINK_BASE",
    "SATSGATE_GEOBLOCK_COUNTRIES",
    "SATSGATE_GEOIP_DB",
    "SATSGATE_GEOIP_MAX_AGE_DAYS",
    "SATSGATE_OFAC_EVM_FILE",
    "SATSGATE_TOR_BLOCK",
    "SATSGATE_TOR_EXITS_FILE",
    "SATSGATE_TOR_EXITS_MAX_AGE_HOURS",
    "SATSGATE_PROJECTS_MAX_PER_ACCOUNT",
    "SATSGATE_PROJECTS_MAX_PER_DAY",
    "SATSGATE_PAYEE_CHECK_CACHE_SECONDS",
    "SATSGATE_MACHINES_MAX_PER_ACCOUNT",
    "SATSGATE_INSTALLATIONS_MAX_PER_MACHINE",
    "SATSGATE_MACHINE_LINK_TTL_SECONDS",
    "SATSGATE_MACHINE_LINK_MAX_PENDING_PER_IP",
)

_TUNING = (
    "Optional tuning value with a default in app/config.py. The hosted service runs on that default, "
    "so compose does not expose it. To change it, add the line to compose in a reviewed change."
)
_SWITCH = "Optional switch with a default in app/config.py. Hosted runs on the default; compose does not expose it."
# Every name below is read by app/ and is not in the compose file today. A new setting is not
# allowed to join this list silently: pass it through, or add it here with the reason.
CORE_NOT_PASSED = {
    "SATSGATE_ADMIN_REFUND_MAX_MSAT": _TUNING,
    "SATSGATE_ADVICE_TZ": _TUNING,
    "SATSGATE_BUYER_CHALLENGE_MAX": _TUNING,
    "SATSGATE_BUYER_LIMIT_SCOPE": _TUNING,
    "SATSGATE_BUYER_MAX_OPEN_CHALLENGES": _TUNING,
    "SATSGATE_CHALLENGE_REUSE_SECONDS": _TUNING,
    "SATSGATE_FEE_CAP_BPS": _TUNING,
    "SATSGATE_FEE_MSAT": _TUNING,
    "SATSGATE_FREE_QUOTA": _TUNING,
    "SATSGATE_LNURL_SEND_COMMENT": _SWITCH,
    "SATSGATE_LOW_BALANCE_MSAT": _TUNING,
    "SATSGATE_MAX_OPEN_CHALLENGES_PER_CLIENT": _TUNING,
    "SATSGATE_MAX_PENDING_TOPUPS_PER_IP": _TUNING,
    "SATSGATE_PAYWALL_ACCESS_CAP_SECONDS": _TUNING,
    "SATSGATE_PAYWALL_CLAIM_GRACE_SECONDS": _TUNING,
    "SATSGATE_PAYWALL_TOKEN_TTL_CAP_SECONDS": _TUNING,
    "SATSGATE_RL_MAX_SECURITY": _TUNING,
    "SATSGATE_SIGNUP_MAX_GLOBAL_PER_DAY": _TUNING,
    "SATSGATE_SIGNUP_MAX_PER_IP_PER_DAY": _TUNING,
    "SATSGATE_TOPUP_CLAIM_GRACE_SECONDS": _TUNING,
    "SATSGATE_TOPUP_MIN_SATS": _TUNING,
    "SATSGATE_TOPUP_MIN_USD_ATOMIC": _TUNING,
    "SATSGATE_TOPUP_TOKEN_TTL_CAP_SECONDS": _TUNING,
    "SATSGATE_USDC_FEE_FLOOR_USD_ATOMIC": _TUNING,
    "SATSGATE_WEBHOOKS": _SWITCH,
    "SATSGATE_X402_RECEIPT_RECOVERY_SECONDS": _TUNING,
}
# Compose sets these for the container, and the code does not read them by that name.
# FORWARDED_ALLOW_IPS is read by uvicorn from the environment, not by app/.
COMPOSE_ONLY = {"SATSGATE_FORWARDED_ALLOW_IPS"}


def _compose() -> dict:
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


def _service_env(name: str) -> dict:
    env = _compose()["services"][name]["environment"]
    assert isinstance(env, dict), f"{name} environment must be a mapping"
    return env


def _read_names(*patterns: str) -> set[str]:
    """Names that appear as a whole string constant, for example os.environ.get("SATSGATE_X")."""
    found: set[str] = set()
    for pattern in patterns:
        for path in sorted(ROOT.glob(pattern)):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and NAME.match(node.value):
                    found.add(node.value)
    return found


def _passes_through(env: dict, name: str) -> bool:
    match = REFERENCE.match(str(env.get(name, "")).strip())
    return bool(match) and match.group(1) == name


def test_cp_1_core_passes_the_terms_and_region_settings() -> None:
    env = _service_env("satsgate")
    for name in CORE_MUST_PASS:
        assert name in env, f"{name} is not in the satsgate service environment"
        assert _passes_through(env, name), (
            f"{name} must be passed as ${{{name}:-default}} so the env file reaches the core"
        )


def test_cp_2_every_core_setting_is_passed_or_listed_with_a_reason() -> None:
    env = _service_env("satsgate")
    read = _read_names("app/*.py")
    for name in CORE_MUST_PASS:
        assert name in read, f"{name} is no longer read by app/; drop it from CORE_MUST_PASS"
    missing = sorted(name for name in read if name not in env and name not in CORE_NOT_PASSED)
    assert not missing, (
        "app/ reads these settings but the satsgate service does not pass them. "
        f"Add `NAME: ${{NAME:-default}}` to docker-compose.yml, or list them in CORE_NOT_PASSED with a reason: {missing}"
    )


def test_cp_3_the_exception_list_has_no_stale_entries() -> None:
    env = _service_env("satsgate")
    read = _read_names("app/*.py")
    for name, reason in CORE_NOT_PASSED.items():
        assert reason.strip(), name
        assert name in read, f"{name} is not read by app/ any more; remove it from CORE_NOT_PASSED"
        assert name not in env, f"{name} is passed now; remove it from CORE_NOT_PASSED"
    for name in COMPOSE_ONLY:
        assert name in env and name not in read, name


def test_cp_4_the_grace_date_defaults_to_empty() -> None:
    # A non-empty default would turn enforcement on for every deploy that forgot the env line.
    assert _service_env("satsgate")["SATSGATE_TERMS_GRACE_UNTIL"].strip() == "${SATSGATE_TERMS_GRACE_UNTIL:-}"


def test_cp_5_the_gate_passes_every_setting_it_reads() -> None:
    env = _service_env("gate")
    read = _read_names("gate/**/*.py")
    assert "SATSGATE_TERMS_URL" in env
    assert _passes_through(env, "SATSGATE_TERMS_URL")
    missing = sorted(name for name in read if name not in env)
    assert not missing, f"gate/ reads these settings but the gate service does not pass them: {missing}"


def test_cp_6_the_example_env_file_documents_the_terms_and_region_settings() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in CORE_MUST_PASS:
        assert re.search(rf"^#?\s*{name}=", text, re.M), f"{name} is not in .env.example"
