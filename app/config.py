import json
import logging
import os
import re
from urllib.parse import urlsplit

from dotenv import load_dotenv

# Load env vars from .env if present. Existing process env wins.
load_dotenv()

APP_VERSION = "0.23.2"

# production is the safe default. Local mock/dev only runs when this is explicit.
SATSGATE_ENV = os.environ.get("SATSGATE_ENV", "production").strip().lower() or "production"
LOCAL_ENVS = frozenset({"development", "dev", "local", "test"})

# L402 token signing. No insecure default in production (see validate_startup).
MACAROON_KEY_ID = os.environ.get("SATSGATE_MACAROON_KEY_ID", "1").strip() or "1"
MACAROON_SECRET = os.environ.get("SATSGATE_MACAROON_SECRET", "")
_PREVIOUS_KEYS_RAW = os.environ.get("SATSGATE_MACAROON_PREVIOUS_KEYS", "").strip()

# Demo endpoint pricing (/v1/tickets, dev-only)
PRICE_SATS = int(os.environ.get("SATSGATE_PRICE_SATS", "10"))

# Minimum invoice lifetime for a paywall challenge, and the dev-ticket macaroon TTL.
# Paywall claim windows follow the invoice expiry (see the paywall settings below).
# Top-up macaroons follow the invoice expiry with their own grace and cap.
TOKEN_TTL_SECONDS = int(os.environ.get("SATSGATE_TOKEN_TTL_SECONDS", "600"))

# A top-up macaroon stays valid until the stored BOLT11 expiry, plus this grace
# so a buyer can finish polling after paying near the end of the invoice, and
# never longer than the cap. The cap is the lifetime of a bearer that can mint
# an API key. Both are optional; unset means these defaults.
_DEFAULT_TOPUP_TOKEN_TTL_CAP_SECONDS = 48 * 60 * 60
_DEFAULT_TOPUP_CLAIM_GRACE_SECONDS = 60 * 60
_MAX_TOPUP_TOKEN_TTL_CAP_SECONDS = 7 * 24 * 60 * 60
_MAX_TOPUP_CLAIM_GRACE_SECONDS = 24 * 60 * 60


def _optional_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if value < minimum or value > maximum:
        raise RuntimeError(f"{name} must be between {minimum} and {maximum}")
    return value


def _clamped_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    """Read an integer env var and clamp it into ``minimum``..``maximum``.

    ``_optional_int`` refuses to boot when the value is outside its range.
    The payee signing window and the connect-link lifetime clamp instead, so a
    low or high setting still starts inside the allowed window. A non-integer
    still refuses to boot.
    """
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if value < minimum:
        return minimum
    if value > maximum:
        return maximum
    return value


TOPUP_TOKEN_TTL_CAP_SECONDS = _optional_int(
    "SATSGATE_TOPUP_TOKEN_TTL_CAP_SECONDS",
    _DEFAULT_TOPUP_TOKEN_TTL_CAP_SECONDS,
    minimum=60,
    maximum=_MAX_TOPUP_TOKEN_TTL_CAP_SECONDS,
)
TOPUP_CLAIM_GRACE_SECONDS = _optional_int(
    "SATSGATE_TOPUP_CLAIM_GRACE_SECONDS",
    _DEFAULT_TOPUP_CLAIM_GRACE_SECONDS,
    minimum=0,
    maximum=_MAX_TOPUP_CLAIM_GRACE_SECONDS,
)
if TOPUP_CLAIM_GRACE_SECONDS > TOPUP_TOKEN_TTL_CAP_SECONDS:
    raise RuntimeError("SATSGATE_TOPUP_CLAIM_GRACE_SECONDS cannot exceed SATSGATE_TOPUP_TOKEN_TTL_CAP_SECONDS")

# Paywall macaroons stay valid until the stored invoice expiry, plus this grace
# so a buyer can finish polling after paying near the end of the invoice, and
# never longer than the cap. The cap bounds a bearer that can spend the
# merchant's credits once payment is proven. ttl_seconds on the challenge is
# only the minimum invoice lifetime, not this window.
PAYWALL_TOKEN_TTL_CAP_SECONDS = _optional_int(
    "SATSGATE_PAYWALL_TOKEN_TTL_CAP_SECONDS",
    _DEFAULT_TOPUP_TOKEN_TTL_CAP_SECONDS,
    minimum=60,
    maximum=_MAX_TOPUP_TOKEN_TTL_CAP_SECONDS,
)
PAYWALL_CLAIM_GRACE_SECONDS = _optional_int(
    "SATSGATE_PAYWALL_CLAIM_GRACE_SECONDS",
    _DEFAULT_TOPUP_CLAIM_GRACE_SECONDS,
    minimum=0,
    maximum=_MAX_TOPUP_CLAIM_GRACE_SECONDS,
)
if PAYWALL_CLAIM_GRACE_SECONDS > PAYWALL_TOKEN_TTL_CAP_SECONDS:
    raise RuntimeError("SATSGATE_PAYWALL_CLAIM_GRACE_SECONDS cannot exceed SATSGATE_PAYWALL_TOKEN_TTL_CAP_SECONDS")

# Longest access window a challenge may grant, measured from settlement.
# Also the longest a max_uses bundle is honored when access_seconds is omitted.
# Optional. Lower it to shorten passes. It cannot be raised past 7 days.
_DEFAULT_PAYWALL_ACCESS_CAP_SECONDS = 7 * 24 * 60 * 60
_MAX_PAYWALL_ACCESS_CAP_SECONDS = 7 * 24 * 60 * 60
PAYWALL_ACCESS_CAP_SECONDS = _optional_int(
    "SATSGATE_PAYWALL_ACCESS_CAP_SECONDS",
    _DEFAULT_PAYWALL_ACCESS_CAP_SECONDS,
    minimum=60,
    maximum=_MAX_PAYWALL_ACCESS_CAP_SECONDS,
)
MAX_PAYWALL_USES = 100_000

# Wallet backend
# - mock: simulated wallet (local testing only)
# - lnaddr: generate invoices via Lightning Address (LNURL-pay)
WALLET_MODE = os.environ.get("SATSGATE_WALLET_MODE", "mock").strip().lower()
LIGHTNING_ADDRESS = os.environ.get("SATSGATE_LIGHTNING_ADDRESS", "").strip()

# BOLT11 network expected from LNURL-pay providers. mainnet unless a self-hoster opts out.
LN_NETWORK = os.environ.get("SATSGATE_LN_NETWORK", "mainnet").strip().lower() or "mainnet"

# LUD-12 comment on the LNURL-pay callback. Off by default: some providers (Alby)
# put the comment in the BOLT11 description and drop description_hash = SHA256(metadata).
LNURL_SEND_COMMENT = os.environ.get("SATSGATE_LNURL_SEND_COMMENT", "0").strip() == "1"

# Database
DB_PATH = os.environ.get(
    "SATSGATE_DB_PATH",
    os.path.join(os.path.dirname(__file__), "..", "satsgate.sqlite3"),
)

# Rate limit (in-memory, bounded)
RL_ENABLED = os.environ.get("SATSGATE_RL_ENABLED", "1") == "1"
RL_WINDOW_SECONDS = int(os.environ.get("SATSGATE_RL_WINDOW_SECONDS", "60"))
RL_MAX_ANON = int(os.environ.get("SATSGATE_RL_MAX_ANON", "60"))
RL_MAX_AUTH = int(os.environ.get("SATSGATE_RL_MAX_AUTH", "600"))
RL_MAX_CHALLENGE = int(os.environ.get("SATSGATE_RL_MAX_CHALLENGE", "30"))
RL_MAX_TOPUP = int(os.environ.get("SATSGATE_RL_MAX_TOPUP", "10"))
RL_MAX_KEYS = int(os.environ.get("SATSGATE_RL_MAX_KEYS", "10000"))
# Account-key rotation and webhook writes share this bucket, keyed by client id.
# Only the current account key is charged. A restricted key is not.
# Rotating the account key does not open a new bucket. Window is RL_WINDOW_SECONDS.
RL_MAX_SECURITY = int(os.environ.get("SATSGATE_RL_MAX_SECURITY", "10"))

# Abuse caps for rows created before payment settles.
MAX_PENDING_TOPUPS_PER_IP = int(os.environ.get("SATSGATE_MAX_PENDING_TOPUPS_PER_IP", "20"))
MAX_OPEN_CHALLENGES_PER_CLIENT = int(os.environ.get("SATSGATE_MAX_OPEN_CHALLENGES_PER_CLIENT", "100"))

# Per-buyer challenge limits. They apply only when a trusted proxy passes
# X-Satsgate-Buyer-Ip. 0 disables that one limit. The rate uses RL_WINDOW_SECONDS.
# Scope "client" shares a buyer's budget across the account's keys. "key"
# gives each restricted key (and the account key) its own budget.
BUYER_CHALLENGE_MAX = _optional_int("SATSGATE_BUYER_CHALLENGE_MAX", 10, minimum=0, maximum=100_000)
# Quotes that carry a buyer address, across every seller, per rate window.
BUYER_GLOBAL_QUOTE_MAX = 30
BUYER_MAX_OPEN_CHALLENGES = _optional_int(
    "SATSGATE_BUYER_MAX_OPEN_CHALLENGES",
    5,
    minimum=0,
    maximum=100_000,
)
CHALLENGE_REUSE_SECONDS = _optional_int("SATSGATE_CHALLENGE_REUSE_SECONDS", 30, minimum=0, maximum=600)
_BUYER_LIMIT_SCOPES = frozenset({"client", "key"})
BUYER_LIMIT_SCOPE = os.environ.get("SATSGATE_BUYER_LIMIT_SCOPE", "client").strip().lower() or "client"
if BUYER_LIMIT_SCOPE not in _BUYER_LIMIT_SCOPES:
    raise RuntimeError("SATSGATE_BUYER_LIMIT_SCOPE must be 'client' or 'key'")

# Operator/admin token.
# When set, enables /v1/admin/* endpoints (protected via X-Admin-Token header).
ADMIN_TOKEN = os.environ.get("SATSGATE_ADMIN_TOKEN", "").strip()

# Hosted-gate sites registry. Unset limits keep the defaults.
# The secret key is optional at boot so a restart without it still serves
# current clients. Creating or rotating a site secret requires it.
SITES_MAX_PER_ACCOUNT = _optional_int("SATSGATE_SITES_MAX_PER_ACCOUNT", 3, minimum=1, maximum=100)
PROJECTS_MAX_PER_ACCOUNT = _optional_int("SATSGATE_PROJECTS_MAX_PER_ACCOUNT", 50, minimum=1, maximum=1000)
PROJECTS_MAX_PER_DAY = _optional_int("SATSGATE_PROJECTS_MAX_PER_DAY", 20, minimum=1, maximum=1000)
MACHINES_MAX_PER_ACCOUNT = _optional_int("SATSGATE_MACHINES_MAX_PER_ACCOUNT", 50, minimum=1, maximum=1000)
INSTALLATIONS_MAX_PER_MACHINE = _optional_int("SATSGATE_INSTALLATIONS_MAX_PER_MACHINE", 20, minimum=1, maximum=1000)
MACHINE_LINK_TTL_SECONDS = _optional_int("SATSGATE_MACHINE_LINK_TTL_SECONDS", 900, minimum=60, maximum=86_400)
MACHINE_LINK_MAX_PENDING_PER_IP = _optional_int("SATSGATE_MACHINE_LINK_MAX_PENDING_PER_IP", 10, minimum=1, maximum=1000)
PAYEE_CHECK_CACHE_SECONDS = _optional_int("SATSGATE_PAYEE_CHECK_CACHE_SECONDS", 600, minimum=0, maximum=86_400)
SITES_MAX_ROUTES = _optional_int("SATSGATE_SITES_MAX_ROUTES", 200, minimum=1, maximum=200)
SITES_AUTO_APPROVE = os.environ.get("SATSGATE_SITES_AUTO_APPROVE", "0").strip().lower() in {"1", "true", "yes", "on"}
_SITE_SECRET_RAW = os.environ.get("SATSGATE_SITE_SECRET_KEY", "").strip()


def _receipt_seconds() -> int:
    raw = _optional_int("SATSGATE_RECEIPT_SECONDS", 86400, minimum=60, maximum=86400)
    cap = int(PAYWALL_ACCESS_CAP_SECONDS)
    if raw > cap:
        logging.getLogger("satsgate.receipts").warning(
            "SATSGATE_RECEIPT_SECONDS %s is above the access cap %s; receipts use %s seconds",
            raw,
            cap,
            cap,
        )
        return cap
    return raw


RECEIPT_SECONDS = _receipt_seconds()


def _terms_version() -> str:
    raw = os.environ.get("SATSGATE_TERMS_VERSION", "").strip()
    if raw and (len(raw) > 64 or any(ch.isspace() for ch in raw)):
        raise RuntimeError("SATSGATE_TERMS_VERSION must be a single token of at most 64 characters")
    return raw


def _terms_url() -> str:
    raw = os.environ.get("SATSGATE_TERMS_URL", "").strip()
    if not raw:
        return ""
    parsed = urlsplit(raw)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise RuntimeError("SATSGATE_TERMS_URL must be an https URL without userinfo")
    return raw


TERMS_VERSION = _terms_version()
TERMS_URL = _terms_url()


_TERMS_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Account-level acceptance is enforced only when this date is set (see app/terms.py).
TERMS_GRACE_UNTIL = os.environ.get("SATSGATE_TERMS_GRACE_UNTIL", "").strip()
TERMS_GRACE_MIN_DAYS = 14


def _terms_day(value: str):
    import datetime as _dt

    if not _TERMS_DATE.match(value or ""):
        return None
    try:
        return _dt.date.fromisoformat(value)
    except ValueError:
        return None


def _terms_min_version() -> str:
    raw = os.environ.get("SATSGATE_TERMS_MIN_VERSION", "").strip()
    if not raw:
        return ""
    if _terms_day(raw) is None:
        raise RuntimeError("SATSGATE_TERMS_MIN_VERSION must be a YYYY-MM-DD date")
    return raw


def _referrals_enabled() -> bool:
    raw = os.environ.get("SATSGATE_REFERRALS", "0").strip()
    if raw not in {"0", "1"}:
        raise RuntimeError("SATSGATE_REFERRALS must be 0 or 1")
    return raw == "1"


def _referral_monthly_cap() -> int:
    raw = os.environ.get("SATSGATE_REFERRAL_MONTHLY_CAP_SATS", "2000000").strip()
    if not raw.isdigit() or raw.startswith("0"):
        raise RuntimeError("SATSGATE_REFERRAL_MONTHLY_CAP_SATS must be a positive integer")
    return int(raw)


def _referral_link_base() -> str:
    raw = os.environ.get("SATSGATE_REFERRAL_LINK_BASE", "https://satsgate.org/").strip()
    parsed = urlsplit(raw)
    if (
        not raw.startswith("https://")
        or not raw.endswith("/")
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise RuntimeError("SATSGATE_REFERRAL_LINK_BASE must be an https URL ending with /")
    return raw


# Empty means an account must have accepted SATSGATE_TERMS_VERSION, as before.
TERMS_MIN_VERSION = _terms_min_version()
REFERRALS = _referrals_enabled()
REFERRAL_MONTHLY_CAP_SATS = _referral_monthly_cap()
REFERRAL_LINK_BASE = _referral_link_base()


def _check_terms_grace() -> None:
    if TERMS_MIN_VERSION:
        if not TERMS_VERSION:
            raise RuntimeError("SATSGATE_TERMS_MIN_VERSION needs SATSGATE_TERMS_VERSION")
        if not TERMS_GRACE_UNTIL:
            raise RuntimeError("SATSGATE_TERMS_MIN_VERSION needs SATSGATE_TERMS_GRACE_UNTIL")
        if _terms_day(TERMS_VERSION) is None or TERMS_MIN_VERSION > TERMS_VERSION:
            raise RuntimeError("SATSGATE_TERMS_MIN_VERSION must be on or before SATSGATE_TERMS_VERSION")
    if not TERMS_GRACE_UNTIL:
        return
    baseline = TERMS_MIN_VERSION or TERMS_VERSION
    effective = _terms_day(baseline)
    grace = _terms_day(TERMS_GRACE_UNTIL)
    if effective is None or grace is None or (grace - effective).days < TERMS_GRACE_MIN_DAYS:
        if TERMS_MIN_VERSION:
            raise RuntimeError(
                "Refusing to start: SATSGATE_TERMS_GRACE_UNTIL must be a YYYY-MM-DD date at least "
                f"{TERMS_GRACE_MIN_DAYS} days after SATSGATE_TERMS_MIN_VERSION."
            )
        raise RuntimeError(
            "Refusing to start: SATSGATE_TERMS_GRACE_UNTIL needs SATSGATE_TERMS_VERSION set to the effective date "
            f"(YYYY-MM-DD), and must be a YYYY-MM-DD date at least {TERMS_GRACE_MIN_DAYS} days after it."
        )


def _check_referrals_terms() -> None:
    if not REFERRALS:
        return
    from .referrals import REFERRAL_TERMS_VERSION

    if not TERMS_VERSION or not _TERMS_DATE.fullmatch(TERMS_VERSION) or TERMS_VERSION < REFERRAL_TERMS_VERSION:
        raise RuntimeError(
            "SATSGATE_REFERRALS=1 needs SATSGATE_TERMS_VERSION "
            f"{REFERRAL_TERMS_VERSION} or later (the terms that describe the referral program)."
        )


def _gate_public_base() -> str:
    raw = os.environ.get("SATSGATE_GATE_PUBLIC_BASE", "https://gate.satsgate.org").strip().rstrip("/")
    parsed = urlsplit(raw)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise RuntimeError(
            "SATSGATE_GATE_PUBLIC_BASE must be an https origin without userinfo, a path, a query, or a fragment"
        )
    return raw


GATE_PUBLIC_BASE = _gate_public_base()


def _connect_public_base() -> str:
    """Public page URL the connect link points at.

    Unlike ``SATSGATE_GATE_PUBLIC_BASE``, this URL includes the page path.
    The token is appended as a fragment, so a query or fragment in the base
    is rejected.
    """
    raw = os.environ.get("SATSGATE_CONNECT_PUBLIC_BASE", "https://satsgate.org/connect").strip().rstrip("/")
    parsed = urlsplit(raw)
    path = parsed.path or ""
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or path in {"", "/"}
        or "\\" in path
        or ".." in path.split("/")
    ):
        raise RuntimeError(
            "SATSGATE_CONNECT_PUBLIC_BASE must be an https URL with a path and no userinfo, query, or fragment"
        )
    return raw


CONNECT_PUBLIC_BASE = _connect_public_base()

# Shared secret for the hosted gate process. Unset means the internal routes
# answer 404, so a deploy that has not turned the gate on does not expose them.
# SATSGATE_GATE_PEERS, when set, also requires the TCP peer to be that address.
# Empty means the token alone is enough (tests, and a core that is not on the
# compose network). Compose pins this to the gate container.
GATE_TOKEN = os.environ.get("SATSGATE_GATE_TOKEN", "").strip()
GATE_PEERS = os.environ.get("SATSGATE_GATE_PEERS", "").strip()

# x402. Core calls a third-party facilitator. It does not hold a buyer or
# merchant key and it does not sign or submit transactions.
# SATSGATE_X402_NETWORK stays the public-facilitator network (Base Sepolia).
# Base mainnet is SATSGATE_X402_CDP, not this variable.
X402_TESTNET_NETWORK = "eip155:84532"
X402_MAINNET_NETWORK = "eip155:8453"
X402_USDC_SEPOLIA = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
X402_USDC_BASE = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
# Hardcoded so an operator cannot point mainnet USDC at an arbitrary host.
X402_CDP_FACILITATOR_URL = "https://api.cdp.coinbase.com/platform/v2/x402"
X402_MAX_USD_ATOMIC = 100_000_000
# 30 minutes. A phone pairing can outlast the old 10 minute curl window.
# 300–3600. Out of range is clamped, not a boot failure.
X402_PAYEE_CHALLENGE_SECONDS = _clamped_int(
    "SATSGATE_X402_PAYEE_CHALLENGE_SECONDS",
    1800,
    minimum=300,
    maximum=3600,
)
# One-time connect link. 600–86400. Out of range is clamped.
PAYEE_CONNECT_SECONDS = _clamped_int(
    "SATSGATE_PAYEE_CONNECT_SECONDS",
    3600,
    minimum=600,
    maximum=86400,
)
X402_SIGNATURE_MAX_BYTES = 8192
X402_FACILITATOR_TIMEOUT_SECONDS = 10.0
X402_OFFER_SECONDS = _optional_int("SATSGATE_X402_OFFER_SECONDS", 60, minimum=15, maximum=300)
# After the offer expires, the same PAYMENT-SIGNATURE can still collect the
# stored receipt for this long after settle. 0 disables that recovery.
# The receipt's own exp still ends it sooner.
X402_RECEIPT_RECOVERY_SECONDS = _optional_int(
    "SATSGATE_X402_RECEIPT_RECOVERY_SECONDS",
    600,
    minimum=0,
    maximum=24 * 60 * 60,
)


def _x402_network() -> str:
    raw = os.environ.get("SATSGATE_X402_NETWORK", X402_TESTNET_NETWORK).strip()
    if raw != X402_TESTNET_NETWORK:
        raise RuntimeError(
            "SATSGATE_X402_NETWORK must be eip155:84532. "
            "Base mainnet is SATSGATE_X402_CDP, not this variable. "
            "Satsgate does not run a facilitator."
        )
    return raw


def _x402_facilitator_url() -> str:
    raw = os.environ.get("SATSGATE_X402_FACILITATOR_URL", "https://x402.org/facilitator").strip()
    parsed = urlsplit(raw)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeError(
            "SATSGATE_X402_FACILITATOR_URL must be an https URL without userinfo, a query, or a fragment"
        )
    return raw.rstrip("/")


X402_NETWORK = _x402_network()
X402_FACILITATOR_URL = _x402_facilitator_url()
X402_USDC = X402_USDC_SEPOLIA


def _cdp_requested() -> bool:
    return os.environ.get("SATSGATE_X402_CDP", "").strip() == "1"


def _cdp_key_id_ok() -> bool:
    raw = os.environ.get("SATSGATE_X402_CDP_KEY_ID", "")
    if raw != raw.strip() or not raw or any(ch.isspace() for ch in raw) or len(raw) > 256:
        return False
    return True


def _mainnet_enabled() -> bool:
    """True only when the switch is on and both CDP credentials are usable.

    A bad or missing credential does not refuse boot. Sepolia and Lightning
    still start. The secret is not logged.
    """
    if not _cdp_requested():
        return False
    secret = os.environ.get("SATSGATE_X402_CDP_KEY_SECRET", "").strip()
    from .cdp_auth import secret_is_usable

    if not _cdp_key_id_ok() or not secret_is_usable(secret):
        logging.getLogger("satsgate.x402").warning(
            "USDC mainnet disabled: SATSGATE_X402_CDP is set and a credential is missing or not a CDP Ed25519 secret"
        )
        return False
    return True


X402_CDP_REQUESTED = _cdp_requested()
X402_MAINNET_ENABLED = _mainnet_enabled()

def _bare_email(value: str) -> bool:
    if not value or len(value) > 254 or value.count("@") != 1 or any(ch.isspace() for ch in value):
        return False
    local, domain = value.split("@", 1)
    if not local or len(local) > 64 or '"' in local or "<" in local or ">" in local:
        return False
    if "." not in domain or domain.startswith(".") or domain.endswith(".") or ".." in domain:
        return False
    return all(part and not part.startswith("-") and not part.endswith("-") for part in domain.split("."))


def _email_from() -> str:
    raw = os.environ.get("SATSGATE_EMAIL_FROM", "Satsgate <alerts@satsgate.org>").strip()
    if raw.endswith(">") and "<" in raw:
        name, _, inner = raw.rpartition("<")
        address = inner[:-1].strip()
        if name.strip() and "<" not in name and _bare_email(address):
            return raw
    if _bare_email(raw):
        return raw
    raise RuntimeError("SATSGATE_EMAIL_FROM must be an email address or Name <email>")


def _support_email() -> str:
    raw = os.environ.get("SATSGATE_SUPPORT_EMAIL", "").strip()
    if not raw:
        return ""
    if not _bare_email(raw):
        raise RuntimeError("SATSGATE_SUPPORT_EMAIL must be a bare email address")
    return raw


def _base_rpc_url() -> str:
    raw = os.environ.get("SATSGATE_BASE_RPC_URL", "https://mainnet.base.org").strip()
    parsed = urlsplit(raw)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeError("SATSGATE_BASE_RPC_URL must be an https URL without userinfo, a query, or a fragment")
    return raw.rstrip("/")


def _base_rpc_fallback_url() -> str:
    """Optional second Base RPC. Empty means the primary URL is the only one.
    """
    raw = os.environ.get("SATSGATE_BASE_RPC_FALLBACK_URL", "").strip()
    if not raw:
        return ""
    parsed = urlsplit(raw)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeError(
            "SATSGATE_BASE_RPC_FALLBACK_URL must be an https URL without userinfo, a query, or a fragment"
        )
    return raw.rstrip("/")


EMAIL_FROM = _email_from()
SUPPORT_EMAIL = _support_email()


def _abuse_contact() -> str:
    raw = os.environ.get("SATSGATE_ABUSE_CONTACT", "").strip()
    if not raw:
        return SUPPORT_EMAIL
    if not _bare_email(raw):
        raise RuntimeError("SATSGATE_ABUSE_CONTACT must be a bare email address")
    return raw


ABUSE_CONTACT = _abuse_contact()


def _geoblock_countries() -> frozenset[str]:
    raw = os.environ.get("SATSGATE_GEOBLOCK_COUNTRIES", "").strip()
    if not raw:
        return frozenset()
    codes: set[str] = set()
    for part in raw.split(","):
        code = part.strip().upper()
        if not code:
            continue
        if len(code) != 2 or not code.isalpha():
            raise RuntimeError("SATSGATE_GEOBLOCK_COUNTRIES must be a comma list of ISO country codes")
        codes.add(code)
    return frozenset(codes)


GEOBLOCK_COUNTRIES = _geoblock_countries()
GEOIP_DB = os.environ.get("SATSGATE_GEOIP_DB", "/data/geoip/dbip-country-lite.mmdb").strip() or (
    "/data/geoip/dbip-country-lite.mmdb"
)
# Known Tor exit nodes (one IP per line, from the Tor Project bulk exit list).
# scripts/tor_exit_update.py writes it. Tor exits are refused at the same points
# as the country list, and only while that list is set. A missing or stale file
# lets requests through (fail open) and shows in GET /v1/admin/compliance.
TOR_EXITS_FILE = os.environ.get("SATSGATE_TOR_EXITS_FILE", "/data/tor/tor-exits.txt").strip() or (
    "/data/tor/tor-exits.txt"
)
TOR_BLOCK = bool(GEOBLOCK_COUNTRIES) and os.environ.get("SATSGATE_TOR_BLOCK", "1").strip() != "0"
TOR_EXITS_MAX_AGE_SECONDS = _optional_int(
    "SATSGATE_TOR_EXITS_MAX_AGE_HOURS", 24, minimum=1, maximum=24 * 30
) * 3600
GEOIP_MAX_AGE_DAYS = _optional_int("SATSGATE_GEOIP_MAX_AGE_DAYS", 45, minimum=1, maximum=365)
OFAC_EVM_FILE = os.environ.get("SATSGATE_OFAC_EVM_FILE", "/data/ofac/ofac_evm.txt").strip() or "/data/ofac/ofac_evm.txt"
RESEND_API_KEY = os.environ.get("SATSGATE_RESEND_API_KEY", "").strip()
EMAIL_ENABLED = os.environ.get("SATSGATE_EMAIL_ENABLED", "1").strip() != "0"
# Seller security webhooks. Default on.
# SATSGATE_WEBHOOKS=0 stops the sender thread only, like SATSGATE_EMAIL_ENABLED.
# API writes and outbox inserts still succeed. No webhook row means nothing is queued.
WEBHOOKS_ENABLED = os.environ.get("SATSGATE_WEBHOOKS", "1").strip() != "0"
BASE_RPC_URL = _base_rpc_url()
BASE_RPC_FALLBACK_URL = _base_rpc_fallback_url()
SMART_WALLETS = os.environ.get("SATSGATE_SMART_WALLETS", "1").strip() != "0"

from .cdp_auth import install_redactor  # noqa: E402

install_redactor()

# Satsgate's own USDC address for credit packs only. Unset or invalid disables
# that rail. Buyer payments for a merchant route still go to the merchant.
_TREASURY_ADDR = re.compile(r"^0x[0-9a-fA-F]{40}$")


def _treasury_address() -> str | None:
    raw = os.environ.get("SATSGATE_TREASURY_EVM_ADDRESS", "").strip()
    if not raw or not _TREASURY_ADDR.fullmatch(raw):
        return None
    try:
        from eth_utils import to_checksum_address

        checksum = to_checksum_address(raw)
    except Exception:  # noqa: BLE001
        return None
    if int(checksum, 16) == 0:
        return None
    return checksum


TREASURY_EVM_ADDRESS = _treasury_address()
if os.environ.get("SATSGATE_TREASURY_EVM_ADDRESS", "").strip() and TREASURY_EVM_ADDRESS is None:
    logging.getLogger("satsgate.x402").warning(
        "USDC top-up disabled: SATSGATE_TREASURY_EVM_ADDRESS is not a valid address"
    )

# BTC/USD quotes. The median is not a conversion. Defaults are safe to leave unset.
# SATSGATE_RATES_ENABLED=0 skips the background refresh (tests). The last good
# median is stale after 3 minutes and is then not used to price a challenge.
RATES_ENABLED = os.environ.get("SATSGATE_RATES_ENABLED", "1") == "1"
RATES_REFRESH_SECONDS = _optional_int("SATSGATE_RATES_REFRESH_SECONDS", 60, minimum=15, maximum=600)
RATES_STALE_SECONDS = _optional_int("SATSGATE_RATES_STALE_SECONDS", 180, minimum=60, maximum=900)
RATES_OUTLIER_BPS = _optional_int("SATSGATE_RATES_OUTLIER_BPS", 200, minimum=50, maximum=1000)


def _rates_timeout() -> float:
    raw = os.environ.get("SATSGATE_RATES_SOURCE_TIMEOUT_SECONDS", "2").strip()
    try:
        value = float(raw)
    except ValueError as exc:
        raise RuntimeError("SATSGATE_RATES_SOURCE_TIMEOUT_SECONDS must be a number") from exc
    if value < 0.5 or value > 5:
        raise RuntimeError("SATSGATE_RATES_SOURCE_TIMEOUT_SECONDS must be between 0.5 and 5")
    return value


RATES_SOURCE_TIMEOUT_SECONDS = _rates_timeout()

# Model B. Defaults are the production defaults. Tests override them.
# Handlers read these names; they do not hard-code 100, 500, 200000, or a timezone.
FREE_QUOTA = _optional_int("SATSGATE_FREE_QUOTA", 500, minimum=0, maximum=1_000_000)
ADVICE_TZ = os.environ.get("SATSGATE_ADVICE_TZ", "America/Argentina/Buenos_Aires").strip() or (
    "America/Argentina/Buenos_Aires"
)
LOW_BALANCE_MSAT = _optional_int("SATSGATE_LOW_BALANCE_MSAT", 200_000, minimum=0, maximum=10**15)
SIGNUP_MAX_PER_IP_PER_DAY = _optional_int("SATSGATE_SIGNUP_MAX_PER_IP_PER_DAY", 3, minimum=0, maximum=1_000_000)
SIGNUP_MAX_GLOBAL_PER_DAY = _optional_int("SATSGATE_SIGNUP_MAX_GLOBAL_PER_DAY", 100, minimum=0, maximum=10_000_000)
ACCOUNTING_RATE_CACHE_S = _optional_int("SATSGATE_ACCOUNTING_RATE_CACHE_S", 60, minimum=0, maximum=86_400)
ACCOUNTING_RATE_STALE_S = _optional_int("SATSGATE_ACCOUNTING_RATE_STALE_S", 3600, minimum=1, maximum=86_400)
ACCOUNTING_RATE_TIMEOUT_S = _optional_int("SATSGATE_ACCOUNTING_RATE_TIMEOUT_S", 3, minimum=1, maximum=30)
TOPUP_MIN_SATS = _optional_int("SATSGATE_TOPUP_MIN_SATS", 1000, minimum=1, maximum=10_000_000)
TOPUP_MIN_USD_ATOMIC = _optional_int("SATSGATE_TOPUP_MIN_USD_ATOMIC", 1_000_000, minimum=1, maximum=10**15)
# Positive. 0 is rejected so the unlock estimate never divides by zero.
FEE_MSAT = _optional_int("SATSGATE_FEE_MSAT", 2000, minimum=1, maximum=10**12)
FEE_CAP_BPS = _optional_int("SATSGATE_FEE_CAP_BPS", 1000, minimum=0, maximum=10_000)
USDC_FEE_FLOOR_USD_ATOMIC = _optional_int("SATSGATE_USDC_FEE_FLOOR_USD_ATOMIC", 1000, minimum=0, maximum=10**12)
ADMIN_REFUND_MAX_MSAT = _optional_int("SATSGATE_ADMIN_REFUND_MAX_MSAT", 10_000_000_000, minimum=1, maximum=10**18)

if ADVICE_TZ:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo(ADVICE_TZ)
    except ZoneInfoNotFoundError as exc:
        raise RuntimeError(f"SATSGATE_ADVICE_TZ is not a known timezone: {ADVICE_TZ}") from exc


def site_secret_key() -> bytes | None:
    """32-byte key for origin-secret ciphertext. None when the env var is unset."""
    if not _SITE_SECRET_RAW:
        return None
    if len(_SITE_SECRET_RAW) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in _SITE_SECRET_RAW):
        raise RuntimeError("SATSGATE_SITE_SECRET_KEY must be 64 hex characters (openssl rand -hex 32)")
    return bytes.fromhex(_SITE_SECRET_RAW)

# Dev mode enables /dev/* plus the demo /v1/tickets and /v1/spend routes.
# Ignored unless SATSGATE_ENV is an explicit local environment.
DEV_MODE = os.environ.get("SATSGATE_DEV_MODE", "0") == "1"

# Proxy peers allowed to supply X-Forwarded-For (comma-separated IPs or CIDRs).
# Empty means ignore forwarded headers and key rate limits by the TCP peer.
TRUSTED_PROXIES = os.environ.get("SATSGATE_TRUSTED_PROXIES", "").strip()

_WEAK_SECRETS = frozenset(
    {
        "",
        "dev-change-me",
        "changeme",
        "change-me",
        "secret",
        "password",
        "test",
        "test-secret",
    }
)
_MIN_SECRET_BYTES = 32
_FORBIDDEN_PROXY_VALUES = frozenset({"*", "0.0.0.0/0", "::/0"})


def is_local_env() -> bool:
    return SATSGATE_ENV in LOCAL_ENVS


def dev_endpoints_enabled() -> bool:
    """Mock-pay and demo routes exist only in an explicit local environment."""
    return is_local_env() and DEV_MODE


def _parse_previous_keys(raw: str) -> dict[str, str]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("SATSGATE_MACAROON_PREVIOUS_KEYS must be a JSON object of kid to secret") from exc
    if not isinstance(data, dict) or not data:
        raise RuntimeError("SATSGATE_MACAROON_PREVIOUS_KEYS must be a JSON object of kid to secret")
    keys: dict[str, str] = {}
    for kid, secret in data.items():
        if not isinstance(kid, str) or not kid.strip() or not isinstance(secret, str) or not secret:
            raise RuntimeError("SATSGATE_MACAROON_PREVIOUS_KEYS entries must be non-empty strings")
        keys[kid.strip()] = secret
    return keys


def _secret_is_weak(secret: str) -> str | None:
    stripped = secret.strip()
    if stripped.lower() in _WEAK_SECRETS or stripped == "":
        return "unset or a known default"
    if len(secret.encode("utf-8")) < _MIN_SECRET_BYTES:
        return f"shorter than {_MIN_SECRET_BYTES} bytes"
    return None


def signing_keys() -> dict[str, str]:
    """kid -> secret. The current key is always MACAROON_KEY_ID."""
    keys = _parse_previous_keys(_PREVIOUS_KEYS_RAW)
    if not MACAROON_KEY_ID:
        raise RuntimeError("SATSGATE_MACAROON_KEY_ID is empty")
    keys[MACAROON_KEY_ID] = MACAROON_SECRET
    return keys


def validate_startup() -> None:
    """Refuse to boot a production process with a weak signer or dev/mock mode."""
    if any(part.strip() in _FORBIDDEN_PROXY_VALUES for part in TRUSTED_PROXIES.split(",") if part.strip()):
        raise RuntimeError(
            "SATSGATE_TRUSTED_PROXIES must list specific proxy IPs or CIDRs, not '*' or the whole internet"
        )
    if any(part.strip() in _FORBIDDEN_PROXY_VALUES for part in GATE_PEERS.split(",") if part.strip()):
        raise RuntimeError("SATSGATE_GATE_PEERS must list specific proxy IPs or CIDRs, not '*' or the whole internet")
    if SITES_AUTO_APPROVE and not TERMS_VERSION:
        raise RuntimeError(
            "Refusing to start: SATSGATE_SITES_AUTO_APPROVE is on and SATSGATE_TERMS_VERSION is empty. "
            "Set the terms version or turn auto-approve off."
        )
    _check_terms_grace()
    _check_referrals_terms()
    # A malformed key fails boot. An unset key does not: current clients keep working.
    site_secret_key()
    if GATE_TOKEN and not is_local_env():
        why = _secret_is_weak(GATE_TOKEN)
        if why:
            raise RuntimeError(
                f"Refusing to start: SATSGATE_GATE_TOKEN is {why}. Generate one with: openssl rand -hex 32"
            )

    keys = signing_keys()
    if is_local_env():
        if not MACAROON_SECRET:
            raise RuntimeError("SATSGATE_MACAROON_SECRET is empty")
        return

    problems: list[str] = []
    for kid, secret in keys.items():
        why = _secret_is_weak(secret)
        if why:
            problems.append(f"signing key {kid!r} is {why}")
    if problems:
        raise RuntimeError(
            "Refusing to start with SATSGATE_ENV=production: "
            + "; ".join(problems)
            + ". Generate one with: openssl rand -hex 32"
        )
    if DEV_MODE:
        raise RuntimeError(
            "Refusing to start with SATSGATE_DEV_MODE=1 when SATSGATE_ENV=production. "
            "Dev and mock-pay endpoints are local-only."
        )
    if WALLET_MODE == "mock":
        raise RuntimeError(
            "Refusing to start with SATSGATE_WALLET_MODE=mock when SATSGATE_ENV=production. "
            "Set SATSGATE_ENV=development for local mock mode."
        )
    if LN_NETWORK not in {"mainnet", "testnet", "signet", "regtest"}:
        raise RuntimeError("SATSGATE_LN_NETWORK must be mainnet, testnet, signet, or regtest")


MACAROON_KEYS = signing_keys()
validate_startup()
