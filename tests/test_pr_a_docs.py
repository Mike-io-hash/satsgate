"""Docs for CLI 0.15.0 say the same thing as the commands."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_wait_is_documented_and_the_old_wait_claims_are_gone() -> None:
    agents = _text("AGENTS.md")
    readme = _text("cli/README.md")
    assert "--wait" in agents
    assert "--wait" in readme
    assert "topup --sats 1000 --json` waits" not in agents
    assert "topup --sats 1000 --json` waits" not in readme
    assert "With `--json` and without `--no-wait`, `try` waits" not in readme
    assert "`satsgate topup --sats 1000 --json` waits for the payment" not in readme


def test_llms_keeps_the_command_list_and_adds_the_new_line() -> None:
    text = _text("llms.txt")
    assert "`status`, `topup`, `referral`" in text
    assert (
        "`topup --json` and `try --json` return at once (add `--wait` to wait); "
        "`init` takes `--upstream` and `--target fly|cloudflare`; "
        "`price` takes `/route=SATS`, `/route=remove` and `--default N`."
    ) in text
    assert text.isascii()


def test_new_test_file_names_are_english() -> None:
    names = [
        "test_pr_a_cli.py",
        "test_pr_a_docs.py",
        "my-prices.json",
        "satsgate-proxy.yaml",
        "satsgate-prices.json",
    ]
    for name in names:
        assert name.isascii()
        assert name == name.encode("ascii").decode("ascii")
