"""Public URL helpers for proxy USDC: validation, bare-host completion, and notices."""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlsplit

PUBLIC_URL_MAX = 2048
INVALID_PUBLIC_URL = (
    "! Public URL must be an http:// or https:// origin with no path "
    "(for example: https://api.example.com)."
)
INVALID_PUBLIC_URL_PROMPT = INVALID_PUBLIC_URL + " Press Enter to leave it for later."
EDITOR_HTTP_NOTE = (
    "Note: external USDC buyers typically need a public https:// URL. "
    "You can update it anytime with url=https://your-api.example"
)
PROMPT_LINE_1 = (
    "USDC on Base needs the public HTTPS address buyers use to reach your service "
    "(for example: https://api.example.com)."
)
PROMPT_LINE_2 = "No domain yet? Press Enter to leave it for later. Lightning works right away."
PROMPT = "Public URL (Enter for later): "
OLD_CORE_LOCAL = (
    "This Satsgate server does not support syncing a public URL remotely yet. "
    "Your public URL was saved locally in satsgate-proxy.yaml, and prices were saved in Satsgate."
)
UPLOAD_FAIL_PENDING = (
    "Could not reach Satsgate. Your prices are saved on this machine and will sync when Satsgate is reachable."
)
UPLOAD_FAIL_URL = (
    "Could not reach Satsgate. The public URL is saved on this machine and will sync when Satsgate is reachable."
)
UPLOAD_FAIL_OFF = (
    "Could not reach Satsgate. USDC is off on this machine and will sync when Satsgate is reachable."
)
HAND_EDITED_PENDING = "USDC is pending until you set server.public_base in satsgate-proxy.yaml."
UNKNOWN_MODE = (
    "Could not reach Satsgate to check this project's USDC mode. Nothing was changed. "
    "Try again when Satsgate is reachable."
)


def _reject_controls(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def http_base(value: object) -> str:
    """Canonical http(s) origin, or empty when the value is not a valid public URL."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or len(text) > PUBLIC_URL_MAX or _reject_controls(text):
        return ""
    parts = urlsplit(text)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return ""
    if parts.username or parts.password or parts.query or parts.fragment:
        return ""
    if parts.path not in {"", "/"}:
        return ""
    return f"{parts.scheme}://{parts.netloc}"


def _plausible_host(host: str) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    return "." in host


def complete_public_url(value: str) -> str:
    """Trim, complete a bare host with https://, and validate. Empty string if invalid."""
    text = (value or "").strip()
    if not text or " " in text:
        return ""
    if "://" not in text:
        hostport = text
        host = hostport
        if hostport.startswith("["):
            end = hostport.find("]")
            host = hostport[: end + 1] if end != -1 else hostport
        elif hostport.count(":") == 1:
            host = hostport.split(":", 1)[0]
        if not _plausible_host(host):
            return ""
        text = "https://" + text
    return http_base(text)


def is_loopback_url(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def http_or_loopback_note(url: str) -> str | None:
    if not url:
        return None
    if is_loopback_url(url):
        return (
            f"Note: public URL is local ({url}); external USDC buyers typically need a public https:// URL."
        )
    if url.startswith("http://"):
        return (
            f"Note: public URL uses http:// ({url}); external USDC buyers typically need a public https:// URL."
        )
    return None


def old_core_public_url(status: int, body: dict[str, Any] | None) -> bool:
    payload = body if isinstance(body, dict) else {}
    return (
        status == 400
        and payload.get("error") == "invalid_config"
        and payload.get("field") == "public_url"
        and "unknown field" in str(payload.get("detail") or "").lower()
    )


def strip_public_url(document: dict[str, Any]) -> dict[str, Any]:
    cleaned = dict(document)
    cleaned.pop("public_url", None)
    return cleaned


def omit_empty_public_url(document: dict[str, Any]) -> dict[str, Any]:
    cleaned = dict(document)
    value = cleaned.get("public_url")
    if not value:
        cleaned.pop("public_url", None)
    return cleaned
