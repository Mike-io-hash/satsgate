"""CLI 0.19.2: unified Project Menu, Start Card, python3, and machine-key labels."""

from __future__ import annotations

from pathlib import Path

from satsgate import cloudflare_target as cf
from satsgate import helpcmd, invocation, keylabel, modes
from satsgate.accountcmd import _location_card_lines
from satsgate.liveprice import mismatch_sentence
from satsgate.startcard import start_card_lines

ROOT = Path(__file__).resolve().parents[1]


def test_project_menu_has_eleven_stable_options() -> None:
    names = [name for name, _summary in helpcmd.PROJECT_MENU_ROWS]
    assert names == [
        "status",
        "price",
        "init",
        "init --target fly",
        "site",
        "redetect",
        "update",
        "try",
        "--version",
        "service-url",
        "rename",
    ]


def test_start_card_variants_match_the_approved_copy() -> None:
    proxy = start_card_lines(mode="proxy", uses_docker=False, invocation_style="uvx", python_command="python")
    assert proxy is not None
    assert "proxy if it is stopped" in proxy[0] or "machine where" in proxy[0]
    assert "uvx satsgate-proxy --config satsgate-proxy.yaml" in "\n".join(proxy)
    assert proxy[-1] == "Changes saved here apply on their own while the proxy is running."

    docker = start_card_lines(mode="proxy", uses_docker=True, invocation_style="module", python_command="python3")
    assert docker is not None
    assert "docker compose -f docker-compose.satsgate.yml up" in "\n".join(docker)
    assert "satsgate-proxy" not in "\n".join(docker)

    unknown_docker = start_card_lines(
        mode="proxy", uses_docker=None, invocation_style="module", python_command="python3"
    )
    assert unknown_docker is not None
    joined = "\n".join(unknown_docker)
    assert "If running the proxy directly:" in joined
    assert "python3 -m satsgate_proxy --config satsgate-proxy.yaml" in joined
    assert "If running with Docker Compose:" in joined

    unknown_prefix = start_card_lines(mode="proxy", uses_docker=False, invocation_style=None, python_command=None)
    assert unknown_prefix is not None
    joined = "\n".join(unknown_prefix)
    assert "With uvx:" in joined
    assert "With pip (use python3 if python is not found):" in joined

    protect = start_card_lines(mode="protect", uses_docker=False, invocation_style="uvx", python_command="python")
    assert protect is not None
    assert "<start your project's app>" in "\n".join(protect)

    assert start_card_lines(mode="gate", uses_docker=None, invocation_style=None, python_command=None) is None


def test_python3_when_python_is_missing(monkeypatch) -> None:
    invocation.set_python_bin(None)
    monkeypatch.setattr(invocation.shutil, "which", lambda name: "/usr/bin/python3" if name == "python3" else None)
    assert invocation.python_bin() == "python3"
    assert invocation.cli("module") == "python3 -m satsgate"
    assert invocation.proxy("module") == "python3 -m satsgate_proxy"
    assert modes.start_protect() == "python3 -m uvicorn main:app"
    invocation.set_python_bin("python")


def test_machine_key_is_never_labeled_account() -> None:
    key = "sgm_" + ("a" * 20) + "djwE"
    assert keylabel.key_title(key).startswith("This machine sgm_")
    assert keylabel.key_inline(key).startswith("this machine sgm_")
    assert "Account" not in keylabel.key_title(key)
    assert keylabel.rejected_message(key) == "This machine's key was rejected."


def test_account_env_location_card_never_shows_the_account_key() -> None:
    known = "\n".join(
        _location_card_lines(
            {"account_env_machine": "laptop", "account_env_path": "/home/alice/.satsgate"},
            "python -m satsgate",
        )
    )
    assert "Machine: laptop" in known
    assert "/home/alice/.satsgate/account.env" in known
    assert "sg_" in known
    assert "sg_" + "secret" not in known

    fallback = "\n".join(_location_card_lines({}, "uvx satsgate"))
    assert "Once that machine connects to Satsgate" in fallback
    assert "~/.satsgate/account.env" in fallback


def test_cloudflare_price_line_still_asks_to_redeploy() -> None:
    lines = [cf.price_step(line) for line in modes.closing_lines("protect", "mcp", "summary", cloudflare=True)]
    assert any(
        line.startswith("To change a price, run satsgate price tool=SATS") and line.endswith(f"then redeploy with {cf.DEPLOY}.")
        for line in lines
    )


def test_current_proxy_mismatch_does_not_ask_to_restart() -> None:
    current = mismatch_sentence("/weather", 21, 15)
    older = mismatch_sentence("/weather", 21, 15, older=True)
    assert "applies the saved price automatically" in current
    assert "Restart it to apply" not in current
    assert older.endswith("Restart it to apply.")


def test_stale_phrases_are_gone_from_user_facing_files() -> None:
    banned = (
        "Choose an option (1-5",
        "Type 1-9",
        "To open the Satsgate Dashboard, run: run satsgate outside a project folder",
        "Restart it after any change.",
        "account in this folder",
        "No account in .satsgate/",
        "There is no saved account in .satsgate/account.env.",
        "machine_offline",
        "! Machine offline",
    )
    roots = [
        ROOT / "cli" / "src",
        ROOT / "app",
        ROOT / "proxy" / "src",
        ROOT / "sdk" / "python" / "src",
        ROOT / "mcp" / "src",
        ROOT / "web",
        ROOT / "docs",
        ROOT / "cli" / "README.md",
        ROOT / "README.md",
        ROOT / "AGENTS.md",
        ROOT / "llms.txt",
        ROOT / "CUSTOMER_QUICKSTART.md",
    ]
    hits: list[str] = []
    for root in roots:
        paths = [root] if root.is_file() else list(root.rglob("*"))
        for path in paths:
            if not path.is_file() or path.suffix not in {".py", ".md", ".txt", ".js", ".html", ".yml", ".yaml"}:
                continue
            text = path.read_text(encoding="utf-8")
            for phrase in banned:
                if phrase in text:
                    hits.append(f"{path.relative_to(ROOT)}: {phrase}")
    assert hits == []
