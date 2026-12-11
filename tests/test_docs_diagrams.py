"""The four animated flow diagrams: safe SVG files, the same text everywhere, and the README wiring."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIAGRAMS = ROOT / "docs" / "diagrams"
NAMES = ("global", "proxy", "mcp", "cli")
HEIGHTS = {"global": 958, "proxy": 1090, "mcp": 1060, "cli": 1164}
RAW = "https://raw.githubusercontent.com/Mike-io-hash/satsgate/main/docs/diagrams/"
MODULE_READMES = {"proxy": "proxy/README.md", "mcp": "mcp/README.md", "cli": "cli/README.md"}
FEE_NOTE = (
    "Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. "
    "Requests paid in USDC: at least US$0.001, until batch settlement exists."
)
BANNED_WORDS = ("comm" + "ission", "anon" + "ymous", "battle " + "tested", "battle-" + "tested", "it just " + "works")
BANNED_FEE_WORDING = ("never more than 10%", "10% cap", "capped at 10%")
MAX_SVG_BYTES = 24_000
MIN_FONT_PX = 19

_ALT = re.compile(r"!\[([^\]]*)\]\(([^)]*)\)")
_MERMAID = re.compile(r"```mermaid\n(.*?)\n```", re.S)


def _svg(name: str) -> str:
    return (DIAGRAMS / f"{name}.svg").read_text(encoding="utf-8")


def _tag(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _texts(name: str) -> list[str]:
    root = ET.fromstring(_svg(name))
    return [(e.text or "").strip() for e in root.iter() if _tag(e) in {"text", "tspan"} and (e.text or "").strip()]


def _desc(name: str) -> str:
    root = ET.fromstring(_svg(name))
    return next((e.text or "") for e in root.iter() if _tag(e) == "desc")


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_the_diagram_folder_has_exactly_the_four_svgs_and_a_readme() -> None:
    assert sorted(path.name for path in DIAGRAMS.iterdir()) == ["README.md", "cli.svg", "global.svg", "mcp.svg", "proxy.svg"]


def test_each_svg_is_valid_small_and_accessible() -> None:
    for name in NAMES:
        text = _svg(name)
        assert len(text.encode("utf-8")) <= MAX_SVG_BYTES, name
        root = ET.fromstring(text)
        assert root.tag == "{http://www.w3.org/2000/svg}svg", name
        assert root.get("viewBox") == f"0 0 640 {HEIGHTS[name]}", name
        assert root.get("width") == "640" and root.get("height") == str(HEIGHTS[name]), name
        assert root.get("role") == "img", name
        ids = {e.get("id") for e in root.iter() if e.get("id")}
        assert set(root.get("aria-labelledby", "").split()) <= ids, name
        titles = [(e.text or "").strip() for e in root.iter() if _tag(e) == "title"]
        assert titles and all(titles), name
        assert len(_desc(name)) > 100, name


def test_each_svg_is_inert() -> None:
    """No scripts, no outside requests, no event handlers: GitHub and PyPI show it as a plain image."""
    for name in NAMES:
        text = _svg(name)
        lowered = text.lower()
        for fragment in ("<script", "<foreignobject", "<iframe", "<image", "<use", "<a ", "<link", "<style type", "@import", "href=", "javascript:", "data:"):
            assert fragment not in lowered, f"{fragment} in {name}.svg"
        assert re.findall(r"\son[a-z]+=", lowered) == [], name
        assert set(re.findall(r"https?://[^\s\"'<>)]+", text)) == {"http://www.w3.org/2000/svg"}, name
        assert set(re.findall(r"url\(([^)]*)\)", text)) <= {f"#a-{k}" for k in ("req", "chal", "pay", "ok", "err", "accent")}, name


def test_each_svg_is_animated_and_respects_the_reader() -> None:
    for name in NAMES:
        text = _svg(name)
        assert "@keyframes" in text, name
        assert "prefers-reduced-motion" in text, name
        assert "prefers-color-scheme: dark" in text, name
        sizes = [float(value) for value in re.findall(r"font-size:\s*([\d.]+)px", text)]
        assert sizes and min(sizes) >= MIN_FONT_PX, (name, min(sizes))


def test_svg_text_is_current_and_uses_the_approved_wording() -> None:
    for name in NAMES:
        blob = (" ".join(_texts(name)) + " " + _desc(name)).lower()
        for word in BANNED_WORDS + BANNED_FEE_WORDING + ("satsgate topup", "sepolia"):
            assert word not in blob, f"{word} in {name}.svg"
    for name in ("global", "proxy"):
        assert FEE_NOTE in " ".join(_texts(name)), name
    assert "No KYC and non-custodial" in _texts("global")


def _alt_and_target(markdown: str, name: str) -> tuple[str, str]:
    matches = [m for m in _ALT.findall(markdown) if m[1].endswith(f"/{name}.svg") or m[1] == f"{name}.svg"]
    assert len(matches) == 1, (name, matches)
    return matches[0]


def test_alt_text_is_the_svg_description_everywhere() -> None:
    for name in NAMES:
        alt, target = _alt_and_target(_read("docs/diagrams/README.md"), name)
        assert alt == _desc(name), name
        assert target == f"{name}.svg"
    alt, target = _alt_and_target(_read("README.md"), "global")
    assert alt == _desc("global")
    assert target == "docs/diagrams/global.svg"
    for name, rel in MODULE_READMES.items():
        alt, target = _alt_and_target(_read(rel), name)
        assert alt == _desc(name), rel
        assert target == f"{RAW}{name}.svg", rel
        assert (DIAGRAMS / f"{name}.svg").is_file()


def test_module_readmes_carry_the_text_version_and_it_matches_the_diagram_page() -> None:
    page = _MERMAID.findall(_read("docs/diagrams/README.md"))
    assert len(page) == 4
    by_name = dict(zip(NAMES, page))
    for name, rel in MODULE_READMES.items():
        text = _read(rel)
        assert text.count("<details>\n<summary>Text version of the ") == 1, rel
        found = _MERMAID.findall(text)
        assert found == [by_name[name]], rel
        assert found[0].startswith("sequenceDiagram\n")


def test_diagram_page_repeats_the_fee_note_and_the_hosted_gate_line() -> None:
    page = _read("docs/diagrams/README.md")
    assert page.count(FEE_NOTE) == 2
    assert "Hosted gate: the buyer pays at the gate, gets a receipt, and shows it to the seller's server." in page
    assert "satsgate topup" not in page


def test_root_readme_links_the_text_versions_and_stays_short() -> None:
    text = _read("README.md")
    assert "[flow diagrams as text](docs/diagrams/README.md)" in text
    assert len(text.splitlines()) < 260
