#!/usr/bin/env python3
"""Build the public landing page. Numbers come from the pricing document.

Writes web/landing/dist/index.html (no referral code) and ref.html (the code
is filled by Caddy from the ref query). It also copies llms.txt, AGENTS.md and
robots.txt from the repository root, so Caddy serves them at /llms.txt,
/AGENTS.md and /robots.txt.
--check exits non-zero when dist is missing or stale. It does not write.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "web" / "landing" / "template.html"
DEST = ROOT / "web" / "landing" / "dist"
# Served as plain text at https://satsgate.org/<name>. Copied byte for byte.
DOC_FILES = ("llms.txt", "AGENTS.md", "robots.txt")
_MARKER = "{{"


def _fee_words(fee_msat: int) -> str:
    if fee_msat % 1000 == 0:
        sats = fee_msat // 1000
        return "1 sat" if sats == 1 else f"{sats} sats"
    return f"{fee_msat / 1000:g} sats"


def _cap_words(bps: int) -> str:
    percent = bps / 100
    if percent == int(percent):
        return f"{int(percent)}%"
    return f"{percent:g}%"


def _sats_words(sats: int) -> str:
    """Whole sats with a thousands comma, as the approved text shows them: 1,000."""
    return f"{int(sats):,}"


def _usdc_words(atomic: int) -> str:
    """USDC amount from 6-decimal atomic units, no trailing zeros: 1, 2.5, 0.001."""
    whole, frac = divmod(int(atomic), 1_000_000)
    return str(whole) if frac == 0 else f"{whole}.{frac:06d}".rstrip("0")


def _fee_sentence(fee: str, cap: str, floor_atomic: int) -> str:
    """The fee note. A floor of 0 drops the USDC clause."""
    base = f"Fee per paid request, from your prepaid sats balance: {fee}, or {cap} of the price if lower."
    if floor_atomic <= 0:
        return base
    return f"{base} Requests paid in USDC: at least US${_usdc_words(floor_atomic)}, until batch settlement exists."


def _plans() -> dict:
    os.environ.setdefault("SATSGATE_ENV", "development")
    os.environ.setdefault("SATSGATE_MACAROON_SECRET", "landing-build-placeholder-secret-32b")
    os.environ.setdefault("SATSGATE_WALLET_MODE", "mock")
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.pricing import plans_document

    return plans_document()


def _reward_numbers() -> tuple[int, int]:
    os.environ.setdefault("SATSGATE_ENV", "development")
    os.environ.setdefault("SATSGATE_MACAROON_SECRET", "landing-build-placeholder-secret-32b")
    os.environ.setdefault("SATSGATE_WALLET_MODE", "mock")
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.referrals import REWARD_MAX_SATS, WINDOW_DAYS

    return int(REWARD_MAX_SATS), int(WINDOW_DAYS)


def render(plans: dict, *, code: str | None) -> str:
    """One page. ``code`` None is the generic page. A code is a Caddy placeholder, not a value."""
    quota = int(plans["quota"])
    fee = _fee_words(int(plans["fee_msat"]))
    cap = _cap_words(int(plans["fee_cap_bps"]))
    text = TEMPLATE.read_text(encoding="utf-8")
    if code is None:
        box = ""
        command = "uvx satsgate init"
        command_pip = "python -m satsgate init"
        terms = "/terms"
    else:
        reward_max, window_days = _reward_numbers()
        box = (
            '<div class="box"><p>Someone shared Satsgate with you. '
            f"Install with this command. When your account makes its first paid top-up within {window_days} days, "
            "Satsgate adds extra prepaid service credit equal to that top-up, "
            f"up to {reward_max:,} sats. "
            'Referral credit is not money. <a href="/terms#referral-program">Terms</a></p></div>'
        )
        command = "uvx satsgate init --ref " + code
        command_pip = "python -m satsgate init --ref " + code
        terms = "/terms#referral-program"
    page = (
        text.replace("{{QUOTA}}", str(quota))
        .replace("{{FEE_SENTENCE}}", _fee_sentence(fee, cap, int(plans["usdc_floor_usd_atomic"])))
        .replace("{{TOPUP_MIN_SATS}}", _sats_words(int(plans["topup_min_sats"])))
        .replace("{{TOPUP_MIN_USDC}}", _usdc_words(int(plans["topup_min_usd_atomic"])))
        .replace("{{REF_BOX}}", box)
        .replace("{{COMMAND}}", command)
        .replace("{{COMMAND_PIP}}", command_pip)
        .replace("{{TERMS_HREF}}", terms)
    )
    if code is None and _MARKER in page:
        raise SystemExit("build_landing: generic page still has a template marker")
    if code is not None:
        leftover = page.replace(code, "")
        if _MARKER in leftover or "}}" in leftover:
            raise SystemExit("build_landing: referral page still has an unresolved placeholder")
    return page if page.endswith("\n") else page + "\n"


def doc_files() -> dict[str, str]:
    """The agent files, read from the repository root."""
    return {name: (ROOT / name).read_text(encoding="utf-8") for name in DOC_FILES}


def build_files(plans: dict | None = None) -> dict[str, str]:
    document = _plans() if plans is None else plans
    return {
        "index.html": render(document, code=None),
        "ref.html": render(document, code='{{html (.Req.URL.Query.Get "ref")}}'),
        **doc_files(),
    }


def check_dest(dest: Path, files: dict[str, str]) -> int:
    stale = []
    for name, content in files.items():
        path = dest / name
        if not path.is_file() or path.read_text(encoding="utf-8") != content:
            stale.append(name)
    if stale:
        print("build_landing: dist is stale: " + ", ".join(stale), file=sys.stderr)
        return 1
    return 0


def write_dest(dest: Path, files: dict[str, str]) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (dest / name).write_text(content, encoding="utf-8")


_IMAGE_HINT = (
    "build_landing.py needs the core's Python packages. Run it inside the core image: "
    'docker run --rm --network none --user "$(id -u):$(id -g)" -v "$PWD:/repo" -w /repo '
    '"$(docker compose config --images satsgate)" python scripts/build_landing.py'
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the public landing page.")
    parser.add_argument("--check", action="store_true", help="Exit non-zero if dist is missing or stale. Do not write.")
    parser.add_argument("--dest", type=Path, default=DEST)
    args = parser.parse_args(argv)
    try:
        files = build_files()
    except ModuleNotFoundError:
        print(_IMAGE_HINT, file=sys.stderr)
        return 2
    if args.check:
        return check_dest(args.dest, files)
    write_dest(args.dest, files)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
