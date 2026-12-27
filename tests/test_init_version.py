"""CLI version entry on the import path. The 3.10 job runs this module."""

from __future__ import annotations

import argparse
import io
import sys

from satsgate.__main__ import build_parser, run, version_line


def test_init_version_line_names_the_three_packages() -> None:
    text = version_line()
    assert text.startswith("satsgate 0.19.2\n")
    assert "satsgate-sdk 0.12.1\n" in text
    assert text.endswith("satsgate-proxy 0.22.1\n")
    stdout = io.StringIO()
    previous = sys.stdout
    sys.stdout = stdout
    try:
        assert run(["--version"]) == 0
    finally:
        sys.stdout = previous
    assert stdout.getvalue() == text
    parser = build_parser()
    sub = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
    assert list(sub.choices) == ["init", "try", "price", "status", "referral", "topup", "update", "help", "email", "site", "menu", "project", "account", "machines", "usdc", "redetect", "service-url", "rename"]
    assert "init" in parser.format_help()
    check = next(action for action in sub.choices["try"]._actions if "--check" in action.option_strings)
    assert check.help == "Check a pending try. Once it is paid, unlock the demo once and print the response."
