"""satsgate init --ref and the referral lines at the end of init."""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest
from init_harness import Scripted, invoke
from try_harness import Core

from satsgate.referral import CODE_RE, FIX_USE

ENV = {
    "SATSGATE_REFERRALS": "1",
    "SATSGATE_TERMS_VERSION": "2026-12-10",
    "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01",
    "SATSGATE_TERMS_MIN_VERSION": "",
}
CODE = "ref-7KQ2M9"
B2 = (
    "Referral code was not found. Setup continued without it. "
    f"If you have the right code, run before your first top-up: {FIX_USE}"
)


def _core(tmp_path: Path, env: dict | None = None) -> Core:
    root = tmp_path / "core"
    root.mkdir(exist_ok=True)
    return Core(root, terms_env=dict(ENV if env is None else env))


def _work(tmp_path: Path, name: str = "shop") -> Path:
    path = tmp_path / name
    path.mkdir()
    return path


def _signups(core: Core) -> list[httpx.Request]:
    return [item for item in core.transport.requests if item.method == "POST" and item.url.path == "/v1/accounts"]


def _puts(core: Core) -> list[httpx.Request]:
    return [item for item in core.transport.requests if item.method == "PUT" and item.url.path == "/v1/client/referral"]


def _mint_code(core: Core) -> str:
    opened = core.http.post("/v1/accounts", json={})
    assert opened.status_code == 201, opened.text
    key = opened.json()["api_key"]
    client = core.http.get("/v1/client", headers={"X-Api-Key": key})
    assert client.status_code == 200, client.text
    return str(client.json()["referral"]["code"])


def _human(work: Path, core: Core, transport=None, **overrides: object):
    overrides.setdefault("path", "/paid/**")
    overrides.setdefault("accept_terms", True)
    overrides.setdefault("mode", "proxy")
    overrides.setdefault("framework", "none")
    overrides.setdefault("kind", "api")
    overrides.setdefault("stdin", Scripted(["n\n"], tty=True))
    return invoke(
        work,
        core.transport if transport is None else transport,
        json_mode=False,
        stdout_tty=True,
        **overrides,
    )


class _Wrap(httpx.BaseTransport):
    """Sync transport in front of the in-process core. The proxy probe still uses the inner async transport."""

    def __init__(self, inner, decide) -> None:
        self.inner = inner
        self.decide = decide
        self.requests = inner.requests
        self.async_transport = inner.async_transport

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        replacement = self.decide(request)
        if replacement is not None:
            self.requests.append(request)
            return replacement
        return self.inner.handle_request(request)


def test_code_pattern_matches_the_core() -> None:
    source = (Path(__file__).resolve().parents[1] / "app" / "referrals.py").read_text(encoding="utf-8")
    found = re.search(r'^CODE_RE = r"(.*)"$', source, re.M)
    assert found is not None
    assert CODE_RE.pattern == found.group(1) == r"^ref-[0-9A-HJKMNP-TV-Z]{6}$"


def test_valid_code_is_sent_and_attached(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        code = _mint_code(core)
        core.transport.requests.clear()
        work = _work(tmp_path)
        status, body, out, err = invoke(work, core.transport, ref=code, path="/paid/**", accept_terms=True)
        assert status == 0, out + err
        sent = _signups(core)
        assert len(sent) == 1
        assert json.loads(sent[0].content) == {"referral_code": code}
        assert body["referral"]["referred_by"] == {"status": "attached"}
        assert body["referral"]["code"]
        assert "was not found" not in out
        assert _puts(core) == []
    finally:
        core.close()


def test_unknown_code_continues_and_prints_b1_before_the_account(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        work = _work(tmp_path)
        status, body, out, err = _human(work, core, ref=CODE)
        assert status == 0, out + err
        assert body is None
        notice = (
            f"Referral code {CODE} was not found. Setup continued without it. "
            f"If you have the right code, run before your first top-up: {FIX_USE}"
        )
        assert notice in out
        assert out.index(notice) < out.index("Account ")
        again, payload, out, err = invoke(_work(tmp_path, "json"), core.transport, ref=CODE, path="/paid/**", accept_terms=True)
        assert again == 0, out + err
        assert payload["referral"]["referred_by"]["status"] in {"not_found", "not_attached"}
        assert payload["exit_code"] == 0
    finally:
        core.close()


@pytest.mark.parametrize("raw", ["ref-12", "hello", "<script>", "r\u00e9f-7KQ2M9", "x" * 300])
def test_malformed_code_is_not_sent_and_uses_b2(tmp_path: Path, raw: str) -> None:
    core = _core(tmp_path)
    try:
        plain = _work(tmp_path, "plain")
        base, _body, out, err = invoke(plain, core.transport, path="/paid/**", accept_terms=True)
        assert base == 0, out + err
        core.transport.requests.clear()
        work = _work(tmp_path, "bad")
        status, body, out, err = invoke(work, core.transport, ref=raw, path="/paid/**", accept_terms=True)
        assert status == 0, out + err
        sent = _signups(core)
        assert sent == []
        assert body["referral"]["referred_by"]["status"] in {"not_found", "not_attached"}
        human, _payload, out, err = _human(_work(tmp_path, "person"), core, ref=raw)
        assert human == 0, out + err
        assert B2 in out
        assert re.search(rf"(?<![A-Za-z0-9-]){re.escape(raw)}(?![A-Za-z0-9-])", out) is None
        assert out.index(B2) < out.index("Account ")
    finally:
        core.close()


@pytest.mark.parametrize("raw", [" ref-7kq2m9 ", "REF-7kq2m9"])
def test_ref_is_normalized_before_it_is_sent(tmp_path: Path, raw: str) -> None:
    core = _core(tmp_path)
    try:
        code = _mint_code(core)
        # The minted code is random. Normalization is checked with a fixed shape by sending the
        # lower-case form of that code.
        lowered = " " + code[:4].lower() + code[4:].lower() + " "
        if raw == "REF-7kq2m9":
            lowered = "REF-" + code[4:].lower()
        core.transport.requests.clear()
        status, body, out, err = invoke(_work(tmp_path), core.transport, ref=lowered, path="/paid/**", accept_terms=True)
        assert status == 0, out + err
        assert json.loads(_signups(core)[-1].content) == {"referral_code": code}
        assert body["referral"]["referred_by"]["status"] == "attached"
    finally:
        core.close()


def test_without_ref_the_signup_is_unchanged_and_an_old_core_has_null(tmp_path: Path) -> None:
    core = _core(tmp_path, {"SATSGATE_REFERRALS": "0"})
    try:
        status, body, out, err = invoke(_work(tmp_path), core.transport, path="/paid/**", accept_terms=True)
        assert status == 0, out + err
        assert _signups(core)[-1].content == b"{}"
        assert body["referral"] is None
        keys = list(body)
        assert keys[keys.index("terms") + 1] == "referral"
        without = {key: value for key, value in body.items() if key != "referral"}
        assert "referral" not in without
        assert body["exit_code"] == 0
    finally:
        core.close()


def test_old_core_422_retries_once_without_the_field(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        def decide(request: httpx.Request):
            if request.method == "POST" and request.url.path == "/v1/accounts" and b"referral_code" in request.content:
                return httpx.Response(422, json={"detail": [{"loc": ["body", "referral_code"], "msg": "extra"}]})
            return None

        wrapped = _Wrap(core.transport, decide)
        status, body, out, err = invoke(
            _work(tmp_path, "old"),
            wrapped,
            ref=CODE,
            path="/paid/**",
            accept_terms=True,
            json_mode=False,
            mode="proxy",
            framework="none",
            kind="api",
            stdin=Scripted(["n\n"], tty=True),
        )
        assert status == 0, out + err
        posts = [item for item in wrapped.requests if item.method == "POST" and item.url.path == "/v1/accounts"]
        assert len(posts) == 2
        assert b"referral_code" in posts[0].content
        assert posts[1].content == b"{}"
        assert body is None
        notice = (
            f"Referral code {CODE} was not used: the referral program is not enabled on this Satsgate server. "
            "Setup continued without it."
        )
        assert notice in out
        again, payload, out, err = invoke(_work(tmp_path, "json"), wrapped, ref=CODE, path="/paid/**", accept_terms=True)
        assert again == 0, out + err
        assert payload["referral"]["referred_by"]["status"] in {"disabled", "not_attached"}
    finally:
        core.close()


def test_program_off_is_disabled_and_does_not_stop_setup(tmp_path: Path) -> None:
    core = _core(tmp_path, {"SATSGATE_REFERRALS": "0"})
    try:
        status, body, out, err = invoke(_work(tmp_path), core.transport, ref=CODE, path="/paid/**", accept_terms=True)
        assert status == 0, out + err
        assert body["referral"]["referred_by"] == {"status": "disabled"}
        assert b"referral_code" in _signups(core)[-1].content
    finally:
        core.close()


def test_signup_429_is_not_retried_with_or_without_ref(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        def decide(request: httpx.Request):
            if request.method == "POST" and request.url.path == "/v1/accounts":
                return httpx.Response(
                    429,
                    json={"ok": False, "error": "signup_limited", "retry_after_seconds": 30},
                    headers={"retry-after": "30"},
                )
            return None

        wrapped = _Wrap(core.transport, decide)
        plain, plain_body, _out, _err = invoke(_work(tmp_path, "plain"), wrapped, path="/paid/**", accept_terms=True)
        wrapped.requests.clear()
        coded, coded_body, _out, _err = invoke(_work(tmp_path, "coded"), wrapped, ref=CODE, path="/paid/**", accept_terms=True)
        posts = [item for item in wrapped.requests if item.method == "POST" and item.url.path == "/v1/accounts"]
        assert (plain, coded) == (4, 4)
        assert plain_body["error"]["message"] == coded_body["error"]["message"]
        assert "was not retried" in coded_body["error"]["message"]
        assert len(posts) == 1
    finally:
        core.close()


def test_existing_account_puts_the_code_and_keeps_going(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        code = _mint_code(core)
        work = _work(tmp_path)
        first, _body, out, err = invoke(work, core.transport, path="/paid/**", accept_terms=True)
        assert first == 0, out + err
        core.transport.requests.clear()
        status, body, out, err = invoke(work, core.transport, ref=code, path="/paid/**", accept_terms=True)
        assert status == 0, out + err
        assert _signups(core) == []
        sent = _puts(core)
        assert len(sent) == 1
        assert json.loads(sent[0].content) == {"code": code}
        assert body["referral"]["referred_by"] == {"status": "attached"}
    finally:
        core.close()


def test_existing_account_prints_core_errors_and_an_old_core_is_disabled(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        code = _mint_code(core)
        work = _work(tmp_path)
        assert invoke(work, core.transport, path="/paid/**", accept_terms=True)[0] == 0
        core.module.config.REFERRALS = False
        status, body, out, err = _human(work, core, ref=code)
        assert status == 0, out + err
        detail = "The referral program is not enabled on this Satsgate server."
        assert detail in out and "uvx satsgate status" in out
        assert out.index(detail) < out.index("uvx satsgate status") < out.index("Account ")
        again, body, out, err = invoke(work, core.transport, ref=code, path="/paid/**", accept_terms=True)
        assert again == 0, out + err
        assert body["referral"]["referred_by"]["error"] == "referrals_disabled"
        assert body["referral"]["referred_by"]["detail"] == detail
        assert body["referral"]["referred_by"]["fix"] == "uvx satsgate status"
        core.module.config.REFERRALS = True

        def old(request: httpx.Request):
            if request.method == "PUT" and request.url.path == "/v1/client/referral":
                return httpx.Response(404, json={"detail": "Not Found"})
            return None

        wrapped = _Wrap(core.transport, old)
        human, _body, out, err = invoke(
            work,
            wrapped,
            ref=code,
            path="/paid/**",
            accept_terms=True,
            json_mode=False,
            mode="proxy",
            framework="none",
            kind="api",
            stdin=Scripted(["n\n"], tty=True),
        )
        assert human == 0, out + err
        notice = (
            f"Referral code {code} was not used: the referral program is not enabled on this Satsgate server. "
            "Setup continued without it."
        )
        assert notice in out
        coded, body, out, err = invoke(work, wrapped, ref="nope", path="/paid/**", accept_terms=True)
        assert coded == 0, out + err
        assert body["referral"]["referred_by"]["status"] in {"disabled", "not_found"}
    finally:
        core.module.config.REFERRALS = True
        core.close()


def test_closing_lines_follow_the_mode_and_json_prints_none(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        status, _body, out, err = _human(_work(tmp_path, "person"), core)
        assert status == 0, out + err
        match = re.search(r"Share Satsgate: (https://\S+)", out)
        assert match is not None
        share = match.group(0)
        detail = (
            "  When an account you refer makes its first paid top-up, you both get prepaid service credit. "
            "Details: uvx satsgate referral"
        )
        powered = (
            'Your 402 responses include a "Powered by Satsgate" link with your referral code: '
            "every seller who installs from it earns you free credit."
        )
        assert share in out and detail in out and powered in out
        assert out.index(share) < out.index(detail) < out.index(powered) < out.index("Ready.")
        quiet, _body, out, err = invoke(_work(tmp_path, "quiet"), core.transport, path="/paid/**", accept_terms=True)
        assert quiet == 0
        assert "Share Satsgate" not in out

        docker_code, _docker_body, docker_out, docker_err = _human(_work(tmp_path, "docker-lines"), core, docker=True)
        assert docker_code == 0, docker_out + docker_err
        assert powered in docker_out and detail in docker_out

        for mode, expect_powered in (("protect", True), ("sdk", False)):
            folder = _work(tmp_path, mode)
            code, _body, out, err = _human(
                folder,
                core,
                mode=mode,
                usdc="off",
                prices=[("/weather", 15)],
                path=None,
                stdin=Scripted(["\n", "n\n"], tty=True),
            )
            assert code == 0, out + err
            assert (powered in out) is expect_powered
            assert "Share Satsgate: https://satsgate.org/?ref=" in out
            assert detail in out
    finally:
        core.close()


def test_fly_cloudflare_and_gate_closing_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core = _core(tmp_path)
    detail = (
        "  When an account you refer makes its first paid top-up, you both get prepaid service credit. "
        "Details: uvx satsgate referral"
    )
    powered = (
        'Your 402 responses include a "Powered by Satsgate" link with your referral code: '
        "every seller who installs from it earns you free credit."
    )
    try:
        fly = _work(tmp_path, "fly-share")
        code, _body, out, err = _human(
            fly,
            core,
            target="fly",
            origin_url="https://api.example.com",
            app_name="my-api",
            framework="none",
        )
        assert code == 0, out + err
        assert detail in out and powered in out
        assert "Share Satsgate: https://satsgate.org/?ref=" in out

        worker = _work(tmp_path, "worker-share")
        (worker / "src").mkdir()
        (worker / "src" / "server.py").write_text(
            "from fastapi import FastAPI\napp = FastAPI()\n",
            encoding="utf-8",
        )
        code, _body, out, err = _human(
            worker,
            core,
            target="cloudflare",
            mode="protect",
            framework=None,
            path=None,
            prices=[("/weather", 15)],
            usdc="off",
            stdin=Scripted(["\n", "\n", "n\n"], tty=True),
        )
        assert code == 0, out + err
        assert detail in out and powered in out

        import importlib
        import socket

        from test_paso_e2 import Origin

        origin = Origin()

        def fake_dns(host, port, family=0, socktype=0, proto=0, flags=0):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port))]

        def check(url, *, headers, resolver=None, timeout=5.0, max_bytes=4096):
            return 200, b"ok"

        monkeypatch.setattr(core.module.ssrf.socket, "getaddrinfo", fake_dns)
        monkeypatch.setattr(importlib.import_module("app.origin_check"), "safe_get_response", check)
        gate = _work(tmp_path, "shop-share")
        code, _body, out, err = _human(
            gate,
            core,
            mode="gate",
            public_url="https://shop.example.com",
            site="my-shop",
            framework="none",
            path=None,
            prices=[("/weather", 15)],
            usdc="off",
            upstream=origin,
            stdin=Scripted(["\n"], tty=True),
        )
        assert code == 0, out + err
        assert detail in out
        assert "Share Satsgate: https://satsgate.org/?ref=" in out
        assert powered not in out
    finally:
        core.close()


def test_no_referral_block_prints_no_share_lines(tmp_path: Path) -> None:
    core = _core(tmp_path, {"SATSGATE_REFERRALS": "0"})
    try:
        status, _body, out, err = _human(_work(tmp_path), core)
        assert status == 0, out + err
        assert "Share Satsgate" not in out
    finally:
        core.close()


def test_docker_and_fly_write_the_installed_proxy_image(tmp_path: Path) -> None:
    core = _core(tmp_path, {"SATSGATE_REFERRALS": "0"})
    try:
        work = _work(tmp_path, "docker")
        status, _body, out, err = invoke(work, core.transport, docker=True, path="/paid/**", accept_terms=True)
        assert status == 0, out + err
        compose = (work / "docker-compose.satsgate.yml").read_text(encoding="utf-8")
        assert "ghcr.io/mike-io-hash/satsgate-proxy:0.22.0" in compose
        fly = _work(tmp_path, "fly")
        status, body, out, err = invoke(
            fly,
            core.transport,
            target="fly",
            origin_url="https://api.example.com",
            app_name="my-api",
            framework="none",
            path="/paid/**", accept_terms=True,
        )
        assert status == 0, out + err
        assert "ghcr.io/mike-io-hash/satsgate-proxy:0.22.0" in (fly / "fly.toml").read_text(encoding="utf-8")
        assert body["target"]["image"].endswith(":0.22.0")
    finally:
        core.close()


def _stable_init(body: dict) -> dict:
    """Drop the referral key and the values a new account generates."""
    copied = json.loads(json.dumps(body))
    copied.pop("referral", None)
    copied.pop("machine", None)
    copied.pop("installation_id", None)
    copied.pop("key_scope", None)
    copied["account"]["key_preview"] = "sg_"
    copied["account"]["fingerprint"] = "fingerprint"
    copied["route"]["key_preview"] = "sgp_"
    copied.pop("change_commands", None)
    copied["route"]["fingerprint"] = "fingerprint"
    files = {}
    for path, state in copied.get("files", {}).items():
        if str(path).endswith("/.satsgate/account.env") or str(path).endswith("\\.satsgate\\account.env"):
            files["~/.satsgate/account.env"] = state
        elif str(path).endswith("machine.env"):
            continue
        else:
            files[path] = state
    copied["files"] = files
    return copied


def test_init_json_matches_0101_except_the_referral_key(tmp_path: Path) -> None:
    fixture = json.loads(
        (Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "init_0101_proxy.json").read_text(encoding="utf-8")
    )
    core = _core(tmp_path)
    try:
        status, body, out, err = invoke(
            _work(tmp_path),
            core.transport,
            path="/paid/**",
            accept_terms=True,
            framework="none",
            mode="proxy",
            kind="api",
            lightning_address="merchant@pay.example",
        )
        assert status == 0, out + err
        assert list(body).index("referral") == list(body).index("terms") + 1
        assert body["referral"]["referred_by"] is None
        assert _signups(core)[-1].content == b"{}"
        assert _stable_init(body) == fixture
    finally:
        core.close()
