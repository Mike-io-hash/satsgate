"""Plain-text and HTML bodies for security alerts.

Every interpolated value is escaped in the HTML part. There are no images,
no tracking pixels, and no links except the confirmation URL written out as
text. The full payout address is never included.
"""

from __future__ import annotations

import html
from datetime import datetime, timezone

from . import config
from .pricing import format_sats

SECURITY_ADVISORY_URL = "https://github.com/Mike-io-hash/satsgate/security/advisories"
ROTATE_QUICKSTART_URL = (
    "https://github.com/Mike-io-hash/satsgate/blob/main/CUSTOMER_QUICKSTART.md#rotate-the-account-key"
)
CONNECT_API_URL = "https://api.satsgate.org/v1/client/payee/evm/connect"
_ELLIPSIS = "…"


def shorten_evm(address: str) -> str:
    """First 6 and last 4 characters of the checksum form: ``0x862E…3010``."""
    text = str(address)
    if len(text) < 10:
        return text
    return f"{text[:6]}{_ELLIPSIS}{text[-4:]}"


def shorten_lightning(address: str) -> str:
    """First 4 characters of the local part, then the full domain."""
    text = str(address)
    if "@" not in text:
        head = text[:4]
        return f"{head}{_ELLIPSIS}"
    local, domain = text.split("@", 1)
    return f"{local[:4]}{_ELLIPSIS}@{domain}"


def format_utc(timestamp: int) -> str:
    return datetime.fromtimestamp(int(timestamp), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def payout_params(
    *,
    rail: str,
    new_address: str,
    previous: str | None,
    at: int,
    via: str,
    rails_cleared: bool,
    rails_resumed_live: int = 0,
    rails_resumed_test: int = 0,
    rails_paused: int = 0,
    rails_dead: int = 0,
    funded: bool | None = None,
) -> dict:
    """Shortened addresses only. The full payout address is not stored in the outbox."""
    shorten = shorten_evm if rail == "evm" else shorten_lightning
    live = int(rails_resumed_live)
    test = int(rails_resumed_test)
    return {
        "new": shorten(new_address) if new_address else "none",
        "previous": "none" if not previous else shorten(previous),
        "at": format_utc(at),
        "via": via,
        "rails_cleared": bool(rails_cleared),
        "rails_resumed": live + test,
        "rails_resumed_live": live,
        "rails_resumed_test": test,
        "rails_paused": int(rails_paused),
        "rails_dead": int(rails_dead),
        "funded": funded,
    }


def render(kind: str, *, client_id: int, params: dict) -> tuple[str, str, str]:
    """Return ``(subject, text, html)`` for one outbox row."""
    if kind == "payee_evm_changed":
        return _payout(
            client_id=client_id,
            params=params,
            subject="Satsgate: your USDC payout address changed",
            rail="USDC on Base",
        )
    if kind == "payee_lightning_changed":
        return _payout(
            client_id=client_id,
            params=params,
            subject="Satsgate: your Lightning payout address changed",
            rail="Lightning",
        )
    if kind == "payee_ofac_flagged":
        shown = params.get("address") or "an address"
        text = "\n\n".join(
            [
                f"Account #{int(client_id)}",
                f"USDC payouts to {shown} were turned off because that address is on a sanctions list.",
                "USDC was turned off on your sites.",
                "Paid service is paused for this account, Lightning included: buyers cannot pay your sites, "
                "and credit top-ups are paused. Your credit balance is kept.",
                "Next step: contact Satsgate support. Do not send a private key.",
            ]
        )
        return "Satsgate: a payout address was blocked", text, _html_of(text)
    builders = {
        "alert_email_confirm": _confirm,
        "alert_email_change_requested": _change_requested,
        "alert_email_changed": _changed,
        "alert_email_removed": _removed,
        "alert_email_confirmed": _confirmed,
        "account_key_rotated": _account_key_rotated,
        "machine_linked": _machine_linked,
        "machine_removed": _machine_removed,
        "machine_key_rotated": _machine_key_rotated,
        "webhook_disabled": _webhook_disabled,
        "balance.low": _balance_low,
        "balance.zero": _balance_zero,
        "referral_rewarded": _referral_rewarded,
    }
    builder = builders.get(kind)
    if builder is None:
        raise ValueError("unknown_email_kind")
    return builder(client_id=client_id, params=params)


def _balance_low(*, client_id: int, params: dict) -> tuple[str, str, str]:
    estimate = params.get("estimated_unlocks_remaining", "")
    text = "\n\n".join(
        [
            f"Account #{int(client_id)}",
            f"Your prepaid balance is low: {_balance_words(params.get('balance_msat'))}.",
            f"About {estimate} unlocks remaining at the standard 2-sat rate. This is an estimate.",
            "Top up with: python -m satsgate topup (if python is not found, use python3 on macOS and Linux, or py on Windows)",
        ]
    )
    return "Satsgate: prepaid balance is low", text, _html_of(text)


def _balance_words(balance_msat: object) -> str:
    """The balance as ``satsgate status`` writes it. A missing or odd value never breaks the mail."""
    if isinstance(balance_msat, bool) or not isinstance(balance_msat, int) or balance_msat < 0:
        return "not available"
    return format_sats(balance_msat)


def _referral_sats(msat: object) -> str:
    if isinstance(msat, bool) or not isinstance(msat, int) or msat < 0:
        return "0 sats"
    return f"{msat // 1000:,} sats"


def _referral_rewarded(*, client_id: int, params: dict) -> tuple[str, str, str]:
    del client_id
    amount = _referral_sats(params.get("msat") if isinstance(params.get("msat"), int) else 0)
    if params.get("role") == "referrer":
        first = (
            f"Satsgate added {amount} of referral credit to your account. "
            "An account you referred made its first paid top-up."
        )
    else:
        first = (
            f"Satsgate added {amount} of referral credit to your account, "
            "together with your first paid top-up. You joined with a referral code."
        )
    balance = params.get("balance_msat")
    balance_line = f"Balance: {format_sats(balance)}" if isinstance(balance, int) and not isinstance(balance, bool) else "Balance: not available"
    text = "\n\n".join(
        [
            first,
            balance_line,
            "Referral credit is prepaid service balance. It is not money. It cannot be redeemed for sats, "
            "USDC, or fiat, and it does not expire.",
        ]
    )
    text += "\nTerms: https://satsgate.org/terms#referral-program"
    return "Referral credit added to your Satsgate balance", text, _html_of(text)


def _balance_zero(*, client_id: int, params: dict) -> tuple[str, str, str]:
    text = "\n\n".join(
        [
            f"Account #{int(client_id)}",
            "Your prepaid balance is 0 sats.",
            "About 0 unlocks remaining at the standard 2-sat rate. This is an estimate.",
            "Top up with: python -m satsgate topup (if python is not found, use python3 on macOS and Linux, or py on Windows). Free monthly unlocks still apply until they reset.",
        ]
    )
    return "Satsgate: prepaid balance is zero", text, _html_of(text)


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _html_of(text: str) -> str:
    paragraphs = [part for part in text.split("\n\n") if part.strip()]
    body = "".join(f"<p>{_esc(part).replace(chr(10), '<br>')}</p>" for part in paragraphs)
    return f"<!DOCTYPE html><html><body>{body}</body></html>"


def _if_it_wasnt_you() -> str:
    """Stolen-key copy. Rotation first, then a support pause. Not used for sanctions mail."""
    support = (config.SUPPORT_EMAIL or "").strip()
    if support:
        contact = f"Then write to {support} and we will pause your sites."
    else:
        contact = f"Then write to {SECURITY_ADVISORY_URL} and we will pause your sites."
    return (
        "If you did not make this change, your Satsgate account key may have been copied. "
        "Rotate your account key with POST /v1/client/api-key/rotate. "
        f"The steps are at {ROTATE_QUICKSTART_URL}. "
        f"{contact} Never send a key, seed phrase or private key. Satsgate does not ask for them."
    )


def _count_sites(count: int) -> str:
    count = int(count)
    if count == 1:
        return "1 site"
    return f"{count} sites"


def _usdc_case(params: dict) -> str:
    live = int(params.get("rails_resumed_live") or 0)
    test = int(params.get("rails_resumed_test") or 0)
    if live + test > 0:
        return "resumed"
    if params.get("rails_cleared"):
        if "rails_paused" not in params:
            # Queued by core before 0.20.7: keep the text it was queued with.
            return "unchanged"
        if int(params.get("rails_paused") or 0) > 0:
            return "off"
        return "left"
    return "unchanged"


def _dead_sentence(paused: int, dead: int) -> str:
    if int(dead) == 1 and int(paused) == 1:
        return "That site accepts no payment until USDC is on."
    if int(dead) == 1:
        return "1 of them accepts no payment until USDC is on."
    return f"{int(dead)} of them accept no payment until USDC is on."


def _resumed_sentence(live: int, test: int) -> str:
    total = int(live) + int(test)
    head = f"USDC was turned back on for {_count_sites(total)}"
    if live and test:
        body = f"{head}: {int(live)} live (Base), {int(test)} in test mode (Base Sepolia)."
    elif live:
        body = f"{head} (live, Base)."
    else:
        body = f"{head} (test mode, Base Sepolia, test USDC only)."
    return f"{body} You chose this when you signed."


def _payout_paragraphs(*, client_id: int, params: dict, rail: str) -> tuple[str, list[str]]:
    """Return the subject override (empty when unchanged) and the body paragraphs."""
    previous = params.get("previous") or "none"
    head = [
        f"Account #{int(client_id)}",
        f"{rail} payout address is now {params.get('new') or 'none'}.",
        f"Previous address: {previous}.",
        f"When: {params.get('at') or ''}.",
        f"How: {params.get('via') or 'API'}.",
    ]
    case = _usdc_case(params) if rail == "USDC on Base" else "unchanged"
    if case == "resumed":
        live = int(params.get("rails_resumed_live") or 0)
        test = int(params.get("rails_resumed_test") or 0)
        parts = [_resumed_sentence(live, test)]
        paused = int(params.get("rails_paused") or 0)
        if paused:
            parts.append(
                f"{_count_sites(paused)} stayed off because live USDC is not available on this server."
            )
        if params.get("funded") is False:
            parts.append(
                "Live USDC payments are refused until you top up: your prepaid balance is empty "
                "and this month's free unlocks are used. Top up with: python -m satsgate topup (if python is not found, use python3 on macOS and Linux, or py on Windows)."
            )
        parts.append(_if_it_wasnt_you())
        parts.append("If this was you, you don't need to do anything.")
        return "", head + parts
    if case == "off":
        paused = int(params.get("rails_paused") or 0)
        dead = int(params.get("rails_dead") or 0)
        turned_off = f"USDC was turned off on {_count_sites(paused)}."
        if dead:
            turned_off = f"{turned_off} {_dead_sentence(paused, dead)}"
        how = (
            "If this was you and you want USDC back on:\n"
            f"1. Create a new connect link: POST {CONNECT_API_URL}, with your account key or a machine key in the X-Api-Key header.\n"
            '2. Open it, connect the same wallet, keep "Turn USDC back on" ticked and sign. '
            "The link works once and lasts one hour."
        )
        parts = [turned_off, how, _if_it_wasnt_you()]
        return "Satsgate: your USDC payout address changed and USDC is off", head + parts
    rails = params.get("rails_cleared") and case == "unchanged"
    rails_line = (
        "USDC was turned off on your sites."
        if rails
        else "USDC on your sites was left as it was."
    )
    parts = [rails_line, _if_it_wasnt_you(), "If this was you, you don't need to do anything."]
    return "", head + parts


def _payout(*, client_id: int, params: dict, subject: str, rail: str) -> tuple[str, str, str]:
    override, paragraphs = _payout_paragraphs(client_id=client_id, params=params, rail=rail)
    text = "\n\n".join(paragraphs)
    return override or subject, text, _html_of(text)


def _confirm(*, client_id: int, params: dict) -> tuple[str, str, str]:
    link = f"{config.CONNECT_PUBLIC_BASE}/confirm-email#t={params.get('token') or ''}"
    text = "\n\n".join(
        [
            f"Confirm this address for security alerts on Satsgate account #{int(client_id)}.",
            link,
            "The link works once and expires in 24 hours. Alerts start after you confirm.",
            "If you did not ask for this, ignore this email. Nothing changes until you confirm.",
        ]
    )
    return "Satsgate: confirm your security alert email", text, _html_of(text)


def _change_requested(*, client_id: int, params: dict) -> tuple[str, str, str]:
    masked = params.get("masked_new") or "another address"
    text = "\n\n".join(
        [
            f"Account #{int(client_id)}",
            f"A change of your alert email was requested. Alerts still come here until {masked} is confirmed.",
            _if_it_wasnt_you(),
            "If this was you, confirm the new address from its inbox. You don't need to do anything else.",
        ]
    )
    return "Satsgate: a change of your alert email was requested", text, _html_of(text)


def _changed(*, client_id: int, params: dict) -> tuple[str, str, str]:
    masked = params.get("masked_new") or "another address"
    text = "\n\n".join(
        [
            f"Account #{int(client_id)}",
            f"Alerts now go to {masked}.",
            _if_it_wasnt_you(),
            "If this was you, you don't need to do anything.",
        ]
    )
    return "Satsgate: your alert email changed", text, _html_of(text)


def _removed(*, client_id: int, params: dict) -> tuple[str, str, str]:
    del params
    text = "\n\n".join(
        [
            f"Account #{int(client_id)}",
            "Security alerts were turned off. This address will no longer receive Satsgate security alerts.",
            _if_it_wasnt_you(),
            "If this was you, you don't need to do anything.",
        ]
    )
    return "Satsgate: security alerts were turned off", text, _html_of(text)


def _account_key_rotated(*, client_id: int, params: dict) -> tuple[str, str, str]:
    prefix = params.get("prefix") or ""
    text = "\n\n".join(
        [
            f"Account #{int(client_id)}",
            f"Your account key was rotated. The new key starts with {prefix}.",
            f"When: {params.get('at') or ''}.",
            f"How: {params.get('via') or 'api'}.",
            "The previous key stopped working immediately. The new key was shown once, in the API response.",
            _if_it_wasnt_you(),
            "If this was you, you don't need to do anything else.",
        ]
    )
    return "Satsgate: your account key was rotated", text, _html_of(text)


def _machine_linked(*, client_id: int, params: dict) -> tuple[str, str, str]:
    name = params.get("machine") or "a machine"
    text = "\n\n".join(
        [
            f"Account #{int(client_id)}",
            f"A machine named {name} was linked to this account.",
            f"When: {params.get('at') or ''}.",
            _if_it_wasnt_you(),
            "If this was you, you don't need to do anything else.",
        ]
    )
    return "Satsgate: a machine was linked", text, _html_of(text)


def _machine_removed(*, client_id: int, params: dict) -> tuple[str, str, str]:
    name = params.get("machine") or "a machine"
    text = "\n\n".join(
        [
            f"Account #{int(client_id)}",
            f"The machine named {name} was removed from this account. Its projects keep charging with their last applied settings.",
            f"When: {params.get('at') or ''}.",
            _if_it_wasnt_you(),
            "If this was you, you don't need to do anything else.",
        ]
    )
    return "Satsgate: a machine was removed", text, _html_of(text)


def _machine_key_rotated(*, client_id: int, params: dict) -> tuple[str, str, str]:
    name = params.get("machine") or "a machine"
    prefix = params.get("prefix") or ""
    text = "\n\n".join(
        [
            f"Account #{int(client_id)}",
            f"The key of the machine named {name} was rotated. The new key starts with {prefix}.",
            f"When: {params.get('at') or ''}.",
            "The previous machine key stopped working immediately. Other machines keep working.",
            _if_it_wasnt_you(),
            "If this was you, you don't need to do anything else.",
        ]
    )
    return "Satsgate: a machine key was rotated", text, _html_of(text)


def _webhook_disabled(*, client_id: int, params: dict) -> tuple[str, str, str]:
    """The URL went away. This is not a stolen-key alert and it does not mention sanctions."""
    status = params.get("status") or ""
    text = "\n\n".join(
        [
            f"Account #{int(client_id)}",
            f"Your security webhook was turned off because the URL returned HTTP {status}.",
            "Satsgate stopped sending events to it. The URL is not included in this email.",
            "Register a new one with PUT /v1/client/webhook if you still want webhook alerts.",
            f"When: {params.get('at') or ''}.",
        ]
    )
    return "Satsgate: your security webhook was turned off", text, _html_of(text)


def _confirmed(*, client_id: int, params: dict) -> tuple[str, str, str]:
    del params
    text = (
        f"Security alerts are on for Satsgate account #{int(client_id)}. "
        "You'll get an email about low or zero balance, payout address changes, account key rotation, "
        "alert email changes, referral rewards and webhook problems."
    )
    return "Satsgate: security alerts are on", text, _html_of(text)
