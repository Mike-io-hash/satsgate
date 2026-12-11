"""Docs audit: current facts, the fee note, agent files and links."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FEE_NOTE = (
    "Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. "
    "Requests paid in USDC: at least US$0.001, until batch settlement exists."
)
PUBLIC_DOCS = (
    "README.md",
    "CUSTOMER_QUICKSTART.md",
    "SUPPORT.md",
    "llms.txt",
    "AGENTS.md",
    "cli/README.md",
    "proxy/README.md",
    "gate/README.md",
    "mcp/README.md",
    "sdk/python/README.md",
    "sdk/python/examples/fastapi_reference/README.md",
    "docs/api.md",
    "docs/self-hosting.md",
    "docs/publishing.md",
    "docs/referrals.md",
    "docs/diagrams/README.md",
)
# Terms text, the CHANGELOG history and code strings are reviewed separately and are not public docs here.
BANNED_FEE_WORDING = ("never more than 10%", "10% cap", "capped at 10%", "with a **10%** cap")
BANNED_WORDS = ("comm" + "ission", "anon" + "ymous", "battle " + "tested", "battle-" + "tested", "it just " + "works")
_LINK = re.compile(r"\]\(([^)\s]+)\)")


def _text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _slugs(markdown: str) -> set[str]:
    slugs = set()
    in_code = False
    for line in markdown.splitlines():
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not line.startswith("#"):
            continue
        title = line.lstrip("#").strip().lower()
        title = re.sub(r"[^\w\- ]", "", title)
        slugs.add(title.replace(" ", "-"))
    return slugs


def _prose(markdown: str) -> str:
    out, in_code = [], False
    for line in markdown.splitlines():
        if line.startswith("```"):
            in_code = not in_code
            continue
        if not in_code:
            out.append(line)
    return "\n".join(out)


def test_fee_note_is_in_every_place_that_states_the_fee() -> None:
    for rel in ("README.md", "CUSTOMER_QUICKSTART.md", "cli/README.md", "proxy/README.md", "docs/api.md", "llms.txt", "AGENTS.md"):
        assert FEE_NOTE in _text(rel), rel


def test_public_docs_have_no_old_fee_wording() -> None:
    for rel in PUBLIC_DOCS:
        text = _text(rel)
        for phrase in BANNED_FEE_WORDING:
            assert phrase not in text, f"{phrase} in {rel}"


def test_agent_files_exist_and_use_approved_wording() -> None:
    for rel in ("llms.txt", "AGENTS.md"):
        text = _text(rel)
        assert text.startswith("# Satsgate"), rel
        lowered = text.lower()
        for word in BANNED_WORDS:
            assert word not in lowered, f"{word} in {rel}"
        assert "No KYC and non-custodial." in text
        assert "seed phrase" in text and "private key" in text


def test_topup_command_is_documented_where_sellers_and_agents_look() -> None:
    for rel in ("README.md", "AGENTS.md", "CUSTOMER_QUICKSTART.md", "cli/README.md", "docs/api.md"):
        assert "satsgate topup" in _text(rel), rel
    assert "`status`, `topup`, `referral`" in _text("llms.txt")
    assert "satsgate topup" not in _text("docs/diagrams/README.md")


def test_relative_links_and_anchors_resolve() -> None:
    problems = []
    for rel in PUBLIC_DOCS:
        source = ROOT / rel
        for target in _LINK.findall(_prose(_text(rel))):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            path_part, _, anchor = target.partition("#")
            dest = source if not path_part else (source.parent / path_part).resolve()
            if not dest.exists():
                problems.append(f"{rel}: {target} (missing file)")
                continue
            if anchor and dest.suffix == ".md" and anchor not in _slugs(dest.read_text(encoding="utf-8")):
                problems.append(f"{rel}: {target} (missing anchor)")
    assert problems == [], "\n".join(problems)


def test_x402_design_is_marked_historical() -> None:
    head = _text("docs/x402-design.md").splitlines()[:4]
    assert head[0] == "# x402 v2 on Satsgate (USDC on Base)"
    assert head[2].startswith("> **Historical document.**")


def test_top_up_anchor_exists_and_quickstart_defines_the_base_url() -> None:
    quickstart = _text("CUSTOMER_QUICKSTART.md")
    assert "top-up" in _slugs(quickstart)
    assert quickstart.index("export SATSGATE_BASE_URL=") < quickstart.index('"$SATSGATE_BASE_URL/v1/accounts"')
