"""CLI 0.19.5: public URL completion, pending USDC, and editor isolation."""

from __future__ import annotations

from satsgate.catalog import Catalog, Row, editor_help, review, table_lines
from satsgate.publicurl import complete_public_url
from satsgate.closing import in_project_menu, project_menu_scope


def test_bare_host_completion_rejects_menu_keys() -> None:
    assert complete_public_url("api.example.com") == "https://api.example.com"
    assert complete_public_url("localhost") == "https://localhost"
    assert complete_public_url("127.0.0.1") == "https://127.0.0.1"
    assert complete_public_url("p") == ""
    assert complete_public_url("y") == ""
    assert complete_public_url("yes") == ""
    assert complete_public_url("https://api.example.com/path") == ""


def test_editor_pending_column_and_url_help() -> None:
    catalog = Catalog(kind="api", usdc="live", allow_public_url=True, infer_pending=True)
    catalog.rows = [Row("/weather", 15, "kept"), Row("/**", 20, "kept")]
    lines = table_lines(catalog, numbered=True)
    assert any(line.endswith("pending") or " pending" in line for line in lines)
    assert "USDC on Base: pending (needs public URL)" in "\n".join(lines)
    assert "Public URL: not set" in "\n".join(lines)
    help_text = editor_help(catalog)
    assert "`url=https://...` sets the public URL." in help_text
    catalog.allow_public_url = False
    assert "`url=https://...`" not in editor_help(catalog)


def test_url_command_sets_public_url_and_mcp_tool_named_url_keeps_price() -> None:
    catalog = Catalog(kind="mcp", usdc="live", allow_public_url=True, infer_pending=True)
    catalog.rows = [Row("url", 10, "kept"), Row("*", 20, "kept")]
    answers = iter(["url=15", ""])
    said: list[str] = []
    review(catalog, lambda _prompt: next(answers), said.append, can_toggle_usdc=True, allow_public_url=True, prompt_public_url=False)
    assert catalog.find("url").price == 15
    catalog2 = Catalog(kind="api", usdc="off", allow_public_url=True)
    catalog2.rows = [Row("/weather", 15, "kept"), Row("/**", 20, "kept")]
    answers = iter(["url=api.example.com", ""])
    review(catalog2, lambda _prompt: next(answers), said.append, can_toggle_usdc=True, allow_public_url=True, prompt_public_url=False)
    assert catalog2.public_url == "https://api.example.com"


def test_in_project_menu_scope() -> None:
    assert in_project_menu() is False
    with project_menu_scope():
        assert in_project_menu() is True
    assert in_project_menu() is False
