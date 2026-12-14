"""Docs-only PR: every Satsgate install command says -U, and the Update guidance is the same everywhere."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

INSTALL_DOCS = (
    "README.md",
    "AGENTS.md",
    "llms.txt",
    "CUSTOMER_QUICKSTART.md",
    "cli/README.md",
    "proxy/README.md",
    "mcp/README.md",
    "sdk/python/README.md",
    "gate/README.md",
    "docs/api.md",
    "docs/deploy-anywhere.md",
    "web/landing/template.html",
)

# A Satsgate package installed with pip and no -U. Not matched on purpose: "pip install satsgate fastapi" and
# "pip install satsgate mcp" (a third-party package next to Satsgate, which -U would also upgrade).
_BARE_PIP = re.compile(
    r'pip install (?=(?:satsgate(?:-proxy|-mcp|-sdk)?(?![\w\[-])|"satsgate\[mcp\]"))(?!satsgate (?:fastapi|mcp)\b)'
)
_BARE_UV_PIP = re.compile(r"uv pip install (?=satsgate)")

UPDATE_NEEDLES = (
    "pip install -U satsgate satsgate-sdk satsgate-proxy",
    "uvx satsgate@latest --version",
    "uv tool upgrade satsgate",
    "pipx upgrade satsgate",
)
DEPLOY_NEEDLES = (
    "docker-compose.satsgate.yml",
    "fly.toml",
    "fly deploy --ha=false",
)


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_every_satsgate_install_command_has_dash_u() -> None:
    for rel in INSTALL_DOCS:
        text = _read(rel)
        assert _BARE_PIP.search(text) is None, f"{rel}: pip install without -U"
        assert _BARE_UV_PIP.search(text) is None, f"{rel}: uv pip install without -U"


def test_dash_u_install_lines_are_still_there() -> None:
    assert "pip install -U satsgate\npython -m satsgate init" in _read("README.md")
    assert "pip install -U satsgate\npython -m satsgate init" in _read("cli/README.md")
    assert "pip install -U satsgate\npython -m satsgate try" in _read("cli/README.md")
    assert "pip install -U satsgate\npython -m satsgate init --json" in _read("AGENTS.md")
    assert "pip install -U satsgate-proxy" in _read("proxy/README.md")
    assert "pip install -U satsgate-mcp" in _read("mcp/README.md")
    assert "pip install -U satsgate-sdk" in _read("sdk/python/README.md")


def test_uvx_install_examples_are_not_switched_to_latest() -> None:
    for rel in ("README.md", "cli/README.md", "AGENTS.md"):
        assert "uvx satsgate init" in _read(rel), rel
    for rel in INSTALL_DOCS:
        text = _read(rel)
        assert "uvx satsgate@latest init" not in text, rel
        assert "uvx satsgate@latest try" not in text, rel


def test_update_sections_say_the_same_commands() -> None:
    for rel in ("cli/README.md", "AGENTS.md"):
        text = _read(rel)
        assert "\n## Update\n" in text, rel
        section = text.split("\n## Update\n", 1)[1].split("\n## ", 1)[0]
        for needle in (*UPDATE_NEEDLES, "docker-compose.satsgate.yml", "fly.toml"):
            assert needle in section, f"{rel}: {needle}"
        if rel == "cli/README.md":
            for needle in (*DEPLOY_NEEDLES, "SATSGATE_NO_UPDATE_CHECK=1", "gcloud run services update"):
                assert needle in section, f"{rel}: {needle}"
        if rel == "AGENTS.md":
            assert "--check --json" in section
        assert "satsgate-mcp@latest --version" in section
        assert "satsgate-proxy@latest --help" in section


def test_short_update_lines_point_to_the_guide() -> None:
    line = _read("README.md").split("To update later", 1)[1].splitlines()[0]
    assert "pip install -U satsgate" in line
    assert "python -m satsgate update" in line
    assert "[Update](cli/README.md#update)" in _read("README.md")
    assert "cli/README.md#update" in _read("llms.txt")
    assert "pip install -U satsgate satsgate-sdk satsgate-proxy" in _read("llms.txt")
    assert "## Update" in _read("cli/README.md")  # the anchor #update exists


def test_update_command_is_the_documented_path() -> None:
    for rel in ("cli/README.md", "AGENTS.md"):
        section = _read(rel).split("\n## Update\n", 1)[1].split("\n## ", 1)[0]
        assert "satsgate update" in section, rel
        assert "0.16.0" in section, rel
    readme_line = _read("README.md").split("To update later", 1)[1].splitlines()[0]
    assert "satsgate update" in readme_line
    assert "satsgate update" in _read("llms.txt")
    assert "satsgate update" in _read("web/landing/template.html")
    for rel in INSTALL_DOCS:
        assert "satsgate upgrade" not in _read(rel), rel


def test_update_docs_match_what_init_writes() -> None:
    from satsgate import cloudflare_target, fly, init

    compose = init.render_compose(Path("satsgate-proxy.yaml"), Path("."))
    assert "image: ghcr.io/mike-io-hash/satsgate-proxy:" in compose
    assert 'image = "ghcr.io/mike-io-hash/satsgate-proxy:0.21.1"' in fly.render_fly_toml("my-app", "0.21.1")
    assert '"satsgate==' in cloudflare_target.render_pyproject("my-app", "api")


def test_landing_pages_show_the_update_line() -> None:
    template = _read("web/landing/template.html")
    line = (
        "<dt>Update</dt><dd>Run <code>uvx satsgate update</code>, or with pip: "
        "<code>python -m satsgate update</code>. Before 0.16.0: <code>pip install -U satsgate</code> "
        "or <code>uvx satsgate@latest --version</code>.</dd>"
    )
    assert line in template
    assert template.count("pip install -U satsgate") == 4  # option 2, try block, Start row, Update row
