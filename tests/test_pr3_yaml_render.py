"""Proxy YAML renderer matches the CLI init format."""

from __future__ import annotations

from satsgate import catalog as price_table
from satsgate_proxy.yaml_render import render_init_yaml


def _rows(table: price_table.Catalog) -> tuple[list[tuple[str, int | str | None]], set[str]]:
    rows = [(row.target, row.price) for row in table.rows]
    free = {row.target for row in table.rows if row.free or row.price == "free"}
    return rows, free


def _both(table: price_table.Catalog, *, mcp_path: str = "/mcp") -> None:
    cli = price_table.render(
        table,
        api_url="https://api.satsgate.org",
        upstream="http://127.0.0.1:3000" if table.kind == "api" else "http://127.0.0.1:8000",
        public_base="https://pay.example.com",
        config="satsgate-proxy.yaml",
        start="uvx satsgate-proxy --config satsgate-proxy.yaml",
        mcp_path=mcp_path,
    )
    rows, free = _rows(table)
    proxy = render_init_yaml(
        kind=table.kind,
        usdc=table.usdc,
        rows=rows,
        free_rows=free,
        api_url="https://api.satsgate.org",
        upstream="http://127.0.0.1:3000" if table.kind == "api" else "http://127.0.0.1:8000",
        public_base="https://pay.example.com",
        start="uvx satsgate-proxy --config satsgate-proxy.yaml",
        mcp_path=mcp_path,
    )
    assert proxy == cli


def test_proxy_renderer_matches_cli_for_api_and_mcp() -> None:
    for usdc in ("off", "live", "test"):
        api = price_table.new_catalog("api")
        api.usdc = usdc
        price_table.add_detected(api, ["/weather", "/stats", "/weather/today"])
        _both(api)
        mcp = price_table.new_catalog("mcp")
        mcp.usdc = usdc
        price_table.add_detected(mcp, ["deep_search", "ping"])
        price_table.apply_change(mcp, "ping", "free", source="edited")
        _both(mcp)
