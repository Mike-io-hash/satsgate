"""satsgate-prices.json: one format, the same answer in protect, the proxy package and the SDK."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from satsgate_proxy import prices as proxy_prices
from satsgate_sdk import prices as sdk_prices

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "tests" / "data" / "prices_cases.json").read_text(encoding="utf-8"))
MODULES = [proxy_prices, sdk_prices]


def test_proxy_and_sdk_ship_the_same_prices_module() -> None:
    proxy_file = ROOT / "proxy" / "src" / "satsgate_proxy" / "prices.py"
    sdk_file = ROOT / "sdk" / "python" / "src" / "satsgate_sdk" / "prices.py"
    assert proxy_file.read_bytes() == sdk_file.read_bytes()


@pytest.mark.parametrize("module", MODULES, ids=["proxy", "sdk"])
@pytest.mark.parametrize("table", sorted(CASES))
def test_shared_cases(module, table: str) -> None:
    price_list = module.PriceList.from_dict(CASES[table]["file"])
    for method, target, sats, resource, explicit in CASES[table]["cases"]:
        got = price_list.lookup_tool(target) if method == "TOOL" else price_list.lookup(method, target)
        if sats is None:
            assert got is None, (method, target, got)
            continue
        assert got is not None, (method, target)
        assert (got.sats, got.resource, got.explicit) == (sats, resource, explicit), (method, target)


def test_prices_match_the_proxy_matcher_and_init_names() -> None:
    from satsgate.catalog import route_names
    from satsgate_proxy.match import compile_glob

    globs = ["/weather", "/forecast/*", "/reports/**", "/a/*/b", "/"]
    for glob in globs:
        for sample in ["/weather", "/forecast/x", "/reports", "/reports/a/b", "/a/z/b", "/", "/a/b"]:
            assert bool(compile_glob(glob).match(sample)) == bool(proxy_prices.compile_glob(glob).match(sample))
    used = {proxy_prices.DEFAULT_ROUTE}
    names = route_names(globs)
    for glob in globs:
        assert proxy_prices.route_name(glob, used) == names[glob]


def test_load_reads_the_file_and_defaults(tmp_path: Path) -> None:
    path = tmp_path / "satsgate-prices.json"
    path.write_text(json.dumps({"version": 1, "kind": "api", "prices": {"/weather": 15}}), encoding="utf-8")
    loaded = sdk_prices.PriceList.load(path, sync=False)
    assert loaded.default_sats == 10
    assert loaded.free == sdk_prices.FREE_DEFAULTS
    assert loaded.usdc == "off"
    assert loaded.summary() == "1 route listed, the rest 10 sats, 5 free, USDC off"
    assert sdk_prices.PriceList.flat(5, kind="mcp").summary() == "0 tools listed, the rest 5 sats, 0 free, USDC off"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ([], "must be a JSON object"),
        ({"version": 2}, "version must be 1"),
        ({"kind": "web"}, 'kind must be "api" or "mcp"'),
        ({"usdc": "yes"}, 'usdc must be "off", "test" or "live"'),
        ({"default_sats": -1}, "default_sats must be a whole number"),
        ({"default_sats": True}, "default_sats must be a whole number"),
        ({"prices": {"/weather": 0}}, "or put the entry under free"),
        ({"prices": {"/weather": 10_000_001}}, "from 1 to 10000000"),
        ({"prices": {"/**": 5}}, "Set default_sats instead"),
        ({"prices": {"weather": 5}}, "path must start with /"),
        ({"prices": {"/a/**/b": 5}}, "only allowed as the last segment"),
        ({"prices": {"/a*": 5}}, "whole-segment"),
        ({"free": ["/weather"], "prices": {"/weather": 5}}, "both free and priced"),
        ({"free": "/health"}, "free must be a list"),
        ({"price": {}}, "unknown field 'price'"),
        ({"kind": "mcp", "prices": {"*": 5}}, "Set default_sats for every other tool"),
        ({"kind": "mcp", "free": ["bad name"]}, "not a tool name"),
    ],
)
def test_bad_files_say_what_to_fix(data, message: str) -> None:
    with pytest.raises(sdk_prices.PricesError, match=message.replace("(", r"\(").replace("*", r"\*")):
        sdk_prices.PriceList.from_dict(data)


def test_missing_and_broken_files(tmp_path: Path) -> None:
    with pytest.raises(sdk_prices.PricesError, match="was not found in the folder where the app starts. Check the file name"):
        sdk_prices.PriceList.load(tmp_path / "nope.json", sync=False)
    broken = tmp_path / "broken.json"
    broken.write_text("{\n  'x': 1\n}", encoding="utf-8")
    with pytest.raises(sdk_prices.PricesError, match=r"is not valid JSON \(line 2\)"):
        sdk_prices.PriceList.load(broken, sync=False)


def test_wrong_lookup_kind_is_explicit() -> None:
    api = sdk_prices.PriceList.flat(10)
    mcp = sdk_prices.PriceList.flat(10, kind="mcp")
    with pytest.raises(sdk_prices.PricesError, match="Use lookup_tool"):
        mcp.lookup("GET", "/x")
    with pytest.raises(sdk_prices.PricesError, match=r"Use lookup\(method, path\)"):
        api.lookup_tool("x")
