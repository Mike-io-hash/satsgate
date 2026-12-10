"""satsgate-proxy asks the core for powered_by and copies a valid block onto the 402.

Fixtures in tests/fixtures/proxy_0201 were captured from the 0.20.1 proxy before this
change. With the block off, or with a core that sends none, the 402 and the MCP notice
match those bytes.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest
import yaml

import satsgate_proxy.core_client as core_client
from satsgate_proxy.config import PLATFORM_YAML_ENV, ConfigError, apply_platform_port, settings_from_yaml_text
from satsgate_proxy.core_client import Challenge
from test_proxy_mcp import _config, _mcp_settings, _post, _rpc
from test_proxy_mcp_in_band import OfferWorld, _IN_BAND, _LIGHTNING
from test_satsgate_proxy import KEY, SECRET, YAML, _client, _load

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clear_usdc_pause():
    core_client._usdc_paused.clear()
    yield
    core_client._usdc_paused.clear()


FIXTURES = ROOT / "tests" / "fixtures" / "proxy_0201"
BLOCK = {
    "name": "Satsgate",
    "url": "https://satsgate.org/?ref=ref-7KQ2M9",
    "install": "uvx satsgate init --ref ref-7KQ2M9",
}
_HEADER = "x-satsgate-powered-by"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _x402_yaml(text: str = YAML) -> str:
    updated = text.replace(
        "    description: Read an article\n",
        "    description: Read an article\n    x402: true\n",
    )
    return updated.replace(
        "  pending_retry_after_seconds: 2\n",
        "  pending_retry_after_seconds: 2\n  public_base: https://pay.example\n",
    )


def _flag(text: str, raw: str) -> str:
    return f"powered_by: {raw}\n" + text


class BlockWorld(OfferWorld):
    """Core stub. ``block`` is omitted, or sent as the given value (including None)."""

    def __init__(self, block: object = "omit") -> None:
        super().__init__()
        self.block = block
        self.fallback = False
        self._fell_back = False

    def _challenge(self, snap: dict) -> httpx.Response:
        body = snap["body"] if isinstance(snap["body"], dict) else {}
        if self.fallback and body.get("x402") and not self._fell_back:
            self._fell_back = True
            return httpx.Response(400, json={"ok": False, "error": "payee_evm_not_verified"})
        response = super()._challenge(snap)
        if response.status_code != 200 or self.block == "omit":
            return response
        payload = response.json()
        payload["powered_by"] = self.block
        return httpx.Response(200, json=payload)

    def _core(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/x402/verify"):
            self.core_calls.append(self._snap(request))
            return httpx.Response(
                200,
                json={"ok": True, "serve": True, "amount_usd_atomic": 10000, "nonce": "ab" * 32},
            )
        if path.endswith("/x402/settle"):
            self.core_calls.append(self._snap(request))
            encoded = base64.b64encode(b'{"success":true}').decode("ascii")
            return httpx.Response(200, json={"ok": True}, headers={"payment-response": encoded})
        return super()._core(request)


def _http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, world: BlockWorld):
    settings = _load(tmp_path, monkeypatch, text)
    return settings, _client(settings, world)


def _stable_headers(headers: dict) -> dict:
    found = {key: value for key, value in headers.items() if key != "user-agent"}
    return found


def _assert_request_matches(call: dict, fixture: dict, *, powered: bool) -> None:
    got = _stable_headers(call["headers"])
    expected = _stable_headers(fixture["request_headers"])
    if powered:
        assert got.pop(_HEADER) == "1"
    assert _HEADER not in got
    assert _HEADER not in expected
    assert got == expected
    assert call["body"] == fixture["request_body"]


def _with_block(raw: str) -> str:
    extra = json.dumps({"powered_by": BLOCK}, separators=(",", ":"), ensure_ascii=False)
    assert raw.endswith("}")
    return raw[:-1] + "," + extra[1:]


def _assert_http_off(response, fixture: dict) -> None:
    assert response.status_code == fixture["status"]
    assert response.content.decode("utf-8") == fixture["body"]
    for name, value in fixture["headers"].items():
        assert response.headers.get(name) == value


def _assert_http_on(response, fixture: dict) -> None:
    assert response.status_code == fixture["status"]
    assert response.content.decode("utf-8") == _with_block(fixture["body"])
    body = response.json()
    assert list(body)[-1] == "powered_by"
    assert body["powered_by"] == BLOCK
    assert list(body).count("powered_by") == 1
    for name, value in fixture["headers"].items():
        assert response.headers.get(name) == value


@pytest.mark.parametrize(
    ("fixture_name", "yaml_text", "blank"),
    [
        ("http_lightning", YAML, False),
        ("http_usdc", _x402_yaml(), True),
        ("http_both", _x402_yaml(), False),
    ],
)
def test_default_sends_the_header_and_appends_the_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fixture_name: str, yaml_text: str, blank: bool
) -> None:
    fixture = _fixture(fixture_name)
    world = BlockWorld(BLOCK)
    world.blank_lightning = blank
    settings, client = _http(tmp_path, monkeypatch, yaml_text, world)
    assert settings.powered_by is True
    with client:
        response = client.get("/blog/one")
    _assert_request_matches(world.core_calls[0], fixture, powered=True)
    _assert_http_on(response, fixture)


@pytest.mark.parametrize("fixture_name", ["http_lightning", "http_usdc", "http_both"])
def test_powered_by_false_matches_the_0201_fixture_even_if_the_core_sends_a_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fixture_name: str
) -> None:
    fixture = _fixture(fixture_name)
    text = YAML if fixture_name == "http_lightning" else _x402_yaml()
    world = BlockWorld(BLOCK)
    world.blank_lightning = fixture_name == "http_usdc"
    _settings, client = _http(tmp_path, monkeypatch, _flag(text, "false"), world)
    with client:
        response = client.get("/blog/one")
    _assert_request_matches(world.core_calls[0], fixture, powered=False)
    _assert_http_off(response, fixture)


def test_platform_yaml_false_and_port_match_the_0201_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = _fixture("http_lightning")
    monkeypatch.setenv("SATSGATE_API_KEY", KEY)
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", SECRET)
    monkeypatch.setenv("PORT", "3000")
    raw = _flag(YAML, "false")
    settings = apply_platform_port(settings_from_yaml_text(raw, source=PLATFORM_YAML_ENV), "3000")
    assert settings.powered_by is False
    assert (settings.host, settings.port) == ("0.0.0.0", 3000)
    world = BlockWorld(BLOCK)
    with _client(settings, world) as client:
        response = client.get("/blog/one")
    _assert_request_matches(world.core_calls[0], fixture, powered=False)
    _assert_http_off(response, fixture)


@pytest.mark.parametrize("send", [True, False])
def test_old_core_without_a_block_matches_the_0201_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, send: bool
) -> None:
    fixture = _fixture("http_lightning")
    text = YAML if send else _flag(YAML, "false")
    world = BlockWorld()
    _settings, client = _http(tmp_path, monkeypatch, text, world)
    with client:
        response = client.get("/blog/one")
    _assert_request_matches(world.core_calls[0], fixture, powered=send)
    _assert_http_off(response, fixture)


@pytest.mark.parametrize(
    "block",
    [
        {"name": "Other", "url": "https://satsgate.org/?ref=ref-7KQ2M9", "install": "uvx satsgate init --ref ref-7KQ2M9"},
        {"name": "Satsgate", "url": "http://satsgate.org/?ref=ref-7KQ2M9", "install": "uvx satsgate init --ref ref-7KQ2M9"},
        {"name": "Satsgate", "url": "https://satsgate.org/?ref=ref-7KQ2M9", "install": "uvx satsgate init\n--ref ref-7KQ2M9"},
        {"name": "Satsgate", "url": "https://satsgate.org/?ref=ref-7KQ2M9", "install": "x" * 201},
        ["Satsgate"],
        None,
    ],
)
def test_a_bad_block_is_ignored_and_the_402_is_still_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, block: object
) -> None:
    fixture = _fixture("http_lightning")
    world = BlockWorld(block)
    _settings, client = _http(tmp_path, monkeypatch, YAML, world)
    with client:
        response = client.get("/blog/one")
    assert response.status_code == 402
    _assert_http_off(response, fixture)
    assert "powered_by" not in response.json()


@pytest.mark.parametrize("raw", ['"no"', "0", "null"])
def test_invalid_powered_by_is_rejected_in_a_file_and_in_platform_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("SATSGATE_API_KEY", KEY)
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", SECRET)
    text = _flag(YAML, raw)
    with pytest.raises(ConfigError, match="powered_by must be true or false"):
        _load(tmp_path, monkeypatch, text)
    with pytest.raises(ConfigError, match="powered_by must be true or false"):
        settings_from_yaml_text(text, source=PLATFORM_YAML_ENV)


def test_an_unknown_top_level_key_is_still_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ConfigError, match="unknown config key: extra"):
        _load(tmp_path, monkeypatch, "extra: 1\n" + YAML)


def test_a_bare_yaml_no_is_false(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # PyYAML 1.1 reads a bare no as false. Only true and false are documented.
    settings = _load(tmp_path, monkeypatch, _flag(YAML, "no"))
    assert settings.powered_by is False


def test_absent_key_defaults_to_true(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _load(tmp_path, monkeypatch, YAML).powered_by is True
    example = (ROOT / "proxy" / "satsgate-proxy.example.yaml").read_text(encoding="utf-8")
    assert "# powered_by: false" in example
    loaded = yaml.safe_load(example)
    assert "powered_by" not in loaded


def test_challenge_field_is_last_so_positional_construction_still_works() -> None:
    challenge = Challenge("mac", "lnbc", "ab" * 32, 1, 100, "L402 x", "route:article")
    assert challenge.powered_by is None
    assert list(Challenge.__dataclass_fields__)[-1] == "powered_by"


@pytest.mark.parametrize(
    ("fixture_name", "routes", "blank"),
    [
        ("mcp_lightning", _LIGHTNING, False),
        ("mcp_usdc", _IN_BAND, True),
        ("mcp_both", _IN_BAND, False),
    ],
)
def test_mcp_notice_appends_the_block_after_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fixture_name: str, routes: str, blank: bool
) -> None:
    fixture = _fixture(fixture_name)
    world = BlockWorld(BLOCK)
    world.blank_lightning = blank
    settings = _mcp_settings(tmp_path, monkeypatch, routes)
    with _client(settings, world) as client:
        response = _post(client, _rpc("tools/call", {"name": "quote"}, ident=7))
    _assert_request_matches(world.core_calls[0], fixture, powered=True)
    structured = response.json()["result"]["structuredContent"]
    previous = json.loads(fixture["body"])["result"]["structuredContent"]
    assert list(structured) == [*list(previous), "powered_by"]
    assert structured["hint"] == previous["hint"]
    assert structured["powered_by"] == BLOCK
    text = response.json()["result"]["content"][0]["text"]
    assert text == json.dumps(structured, separators=(",", ":"), ensure_ascii=False)
    assert "reward" not in response.text


@pytest.mark.parametrize("fixture_name", ["mcp_lightning", "mcp_usdc", "mcp_both"])
def test_mcp_notice_off_or_without_a_block_matches_the_0201_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fixture_name: str
) -> None:
    fixture = _fixture(fixture_name)
    routes = _LIGHTNING if fixture_name == "mcp_lightning" else _IN_BAND
    for flag, block in ((None, "omit"), ("false", BLOCK)):
        text = _config(routes) if flag is None else _flag(_config(routes), flag)
        world = BlockWorld(block)
        world.blank_lightning = fixture_name == "mcp_usdc"
        settings = _load(tmp_path, monkeypatch, text)
        with _client(settings, world) as client:
            response = _post(client, _rpc("tools/call", {"name": "quote"}, ident=7))
        assert response.content.decode("utf-8") == fixture["body"]
        _assert_request_matches(world.core_calls[0], fixture, powered=flag is None)


def test_paywall_unavailable_never_carries_powered_by(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = _fixture("mcp_unavailable")
    world = BlockWorld(BLOCK)
    world.challenge_status = 500
    settings = _mcp_settings(tmp_path, monkeypatch, _LIGHTNING)
    with _client(settings, world) as client:
        response = _post(client, _rpc("tools/call", {"name": "quote"}, ident=7))
    assert response.content.decode("utf-8") == fixture["body"]
    assert "powered_by" not in response.text


def test_only_the_challenge_call_sends_the_header_and_the_usdc_retry_keeps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = BlockWorld(BLOCK)
    world.fallback = True
    _settings, client = _http(tmp_path, monkeypatch, _x402_yaml(), world)
    with client:
        challenge = client.get("/blog/one")
        paid_lightning = client.get("/blog/one", headers={"Authorization": "L402 bWFjYXJvb24:" + "ab" * 32})
        paid_usdc = client.get("/blog/one", headers={"PAYMENT-SIGNATURE": "sig-test"})
    assert challenge.status_code == 402
    assert paid_lightning.status_code == 200
    assert paid_usdc.status_code == 200
    by_path: dict[str, list[str | None]] = {}
    for call in world.core_calls:
        by_path.setdefault(call["path"], []).append(call["headers"].get(_HEADER))
    assert by_path["/v1/paywall/challenge"] == ["1", "1"]
    assert by_path["/v1/paywall/verify"] == [None]
    assert by_path["/v1/paywall/charge"] == [None]
    assert by_path["/v1/paywall/x402/verify"] == [None]
    assert by_path["/v1/paywall/x402/settle"] == [None]


def test_usdc_retry_omits_the_header_when_powered_by_is_false(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = BlockWorld(BLOCK)
    world.fallback = True
    _settings, client = _http(tmp_path, monkeypatch, _flag(_x402_yaml(), "false"), world)
    with client:
        response = client.get("/blog/one")
    assert response.status_code == 402
    assert "powered_by" not in response.json()
    challenges = [call for call in world.core_calls if call["path"].endswith("/challenge")]
    assert len(challenges) == 2
    assert all(_HEADER not in call["headers"] for call in world.core_calls)


def test_receipt_mode_is_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = """\
mode: receipt
core:
  base_url: http://core.test
  api_key_env: SATSGATE_API_KEY
upstream:
  base_url: http://upstream.test
origin:
  secret_env: SATSGATE_ORIGIN_SECRET
receipt:
  site: my-shop
routes:
  - name: report
    methods: [GET]
    path: /report
    price_sats: 21
    access: per_request
    scope: route
"""
    world = BlockWorld(BLOCK)
    _settings, client = _http(tmp_path, monkeypatch, text, world)
    with client:
        response = client.get("/report")
    assert response.status_code == 402
    assert response.json() == {"error": "payment_required", "pay_at": "https://gate.satsgate.org/my-shop/report"}
    assert response.headers["link"] == '<https://gate.satsgate.org/my-shop/report>; rel="satsgate-pay"'
    assert "powered_by" not in response.json()
    assert world.core_calls == []

