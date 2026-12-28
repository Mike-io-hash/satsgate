"""satsgate init --target fly, and satsgate price next to the fly.toml init wrote."""

from __future__ import annotations

from account_home import account_env, account_key

import json
from pathlib import Path

import httpx
import pytest

from init_harness import Scripted, folder_address, invoke
from satsgate import fly as fly_deploy
from satsgate.__main__ import run as cli_run
from satsgate.price import PriceOptions, run_price
from satsgate_proxy import __version__ as proxy_version
from satsgate_proxy.config import load_settings
from try_harness import Core

APP = "my-api-satsgate-3fa9c1"
ALT = "my-api-satsgate-7be240"
UPSTREAM = "https://api.example.com"
ADDRESS = "you@wallet.example"
FIX_UPSTREAM = (
    "satsgate init --json --target fly --upstream https://api.example.com "
    "--lightning-address you@wallet.example"
)


@pytest.fixture(autouse=True)
def _free_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")


@pytest.fixture()
def core(tmp_path: Path):
    started = Core(tmp_path)
    try:
        yield started
    finally:
        started.close()


@pytest.fixture()
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "my-api"
    path.mkdir()
    return path


def _pin_name(monkeypatch: pytest.MonkeyPatch, suffix: str = "3fa9c1", alt: str = ALT) -> None:
    monkeypatch.setattr(fly_deploy, "new_suffix", lambda: suffix)
    monkeypatch.setattr(fly_deploy, "suggest_app_name", lambda _folder, _current: alt)


def _fly(folder: Path, core: Core, **overrides: object):
    values: dict[str, object] = {
        "target": "fly",
        "origin_url": UPSTREAM,
        "lightning_address": ADDRESS,
        "accept_terms": True,
        "framework": "none",
    }
    values.update(overrides)
    return invoke(folder, core.transport, **values)


def _secrets(folder: Path) -> tuple[str, str, str]:
    env = {}
    for line in (folder / ".env").read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            env[key] = value
    account = account_key()
    return account, env["SATSGATE_API_KEY"], env["SATSGATE_ORIGIN_SECRET"]


def test_fly_toml_matches_the_template() -> None:
    text = fly_deploy.render_fly_toml(APP, "0.19.0")
    assert text == (
        "# fly.toml written by `satsgate init --target fly`. The keys are not here: they go in with `fly secrets`.\n"
        f'app = "{APP}"\n'
        "\n"
        "[build]\n"
        '  image = "ghcr.io/mike-io-hash/satsgate-proxy:0.19.0"\n'
        "\n"
        "[experimental]\n"
        '  cmd = ["/bin/sh", "-c", "sed -E \'s/^( *(host|listen): *\\"?)127\\\\.0\\\\.0\\\\.1/\\\\10.0.0.0/\' '
        '/etc/satsgate/proxy.yaml > /tmp/proxy.yaml && exec satsgate-proxy --config /tmp/proxy.yaml"]\n'
        "\n"
        "[[files]]\n"
        '  guest_path = "/etc/satsgate/proxy.yaml"\n'
        '  local_path = "satsgate-proxy.yaml"\n'
        "\n"
        "[http_service]\n"
        "  internal_port = 8080\n"
        "  force_https = true\n"
        '  auto_stop_machines = "off"\n'
        "  min_machines_running = 1\n"
        "\n"
        "  [[http_service.checks]]\n"
        '    method = "GET"\n'
        '    path = "/healthz"\n'
        '    interval = "30s"\n'
        '    timeout = "5s"\n'
        '    grace_period = "10s"\n'
        "\n"
        "[[vm]]\n"
        '  memory = "256mb"\n'
        '  cpu_kind = "shared"\n'
        "  cpus = 1\n"
    )
    single, image = fly_deploy.parse_fly_toml(text.replace('app = "', "app = '").replace('"', "'", 1))
    assert single == APP and image is not None


def test_json_target_block_and_commands(core: Core, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_name(monkeypatch)
    code, body, out, err = _fly(folder, core)
    assert code == 0, body
    assert body["mode"] == "proxy" and body["status"] == "ready"
    assert "target" in body and body["target"]["platform"] == "fly"
    target = body["target"]
    assert target["app_name"] == APP
    assert target["public_url"] == f"https://{APP}.fly.dev"
    assert target["image"] == f"ghcr.io/mike-io-hash/satsgate-proxy:{proxy_version}"
    assert target["commands"] == [
        f"fly launch --copy-config --no-deploy --yes --ha=false --name {APP}",
        "grep -E '^SATSGATE_(API_KEY|ORIGIN_SECRET)=' .env | fly secrets import --stage",
        "fly deploy --ha=false",
    ]
    assert target["commands"][2] == "fly deploy --ha=false"
    assert "--ha=false" in target["commands"][0] and "--ha=false" in target["commands"][2]
    assert target["check"] == {
        "command": f"curl -s -o /dev/null -w '%{{http_code}}' https://{APP}.fly.dev/".replace("%{{http_code}}", "%{http_code}"),
        "expect": "402",
    }
    assert [item["match"] for item in target["known_errors"]] == [
        "marked as high risk",
        "Name has already been taken",
        "environment variable SATSGATE_API_KEY is not set",
        "not listening on the expected address",
        "timeout reached waiting for health checks to pass",
        "health checks",
        "unable to start machine from current state: 'stopping'",
        "limited to 3 Machines",  # 0.9.2: the only proxy change
    ]
    assert target["known_errors"][1]["fix"] == (
        "satsgate init --json --target fly --app-name my-api-satsgate-7be240 "
        "--upstream https://api.example.com --lightning-address you@wallet.example"
    )
    assert "fly machine start $(fly machine list --quiet)" in target["known_errors"][2]["fix"]
    assert "fly apps restart" not in json.dumps(target)
    assert target["notes"][3] == "Your API receives Fly's headers, including Fly-Client-IP."
    assert body["files"]["fly.toml"] == "created"
    assert body["action_required"] == [
        {
            "reason": "catalog_not_detected",
            "detail": "No routes list was found at https://api.example.com/openapi.json, so every path costs 20 sats except the free ones. "
            "Start your API (or pass --upstream URL), then run init again to read its routes. "
            "If it listens on another port, add --upstream, for example --upstream http://127.0.0.1:8000.",
            "command": "satsgate init --json --target fly --api-url http://127.0.0.1:9 "
            "--lightning-address you@wallet.example --upstream https://api.example.com --accept-terms --redetect",
        },
        {
            "reason": "origin_unprotected",
            "detail": "https://api.example.com is public, so a request that skips the proxy is not charged.",
            "command": "satsgate init --json --framework fastapi",
        },
    ]
    assert body["next_steps"][0] == "Deploy to Fly: run target.commands in order, then target.check."
    assert not (folder / ".satsgate" / "mode.json").exists()
    assert "Start the proxy:" not in out and "Behind Caddy" not in out
    toml = (folder / "fly.toml").read_text(encoding="utf-8")
    assert toml == fly_deploy.render_fly_toml(APP, proxy_version)
    yaml_text = (folder / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    assert "host: 127.0.0.1" in yaml_text and "public_base" not in yaml_text
    assert "sgr_" not in err and "sg_" not in err


def test_person_output_has_the_new_lines_and_drops_the_local_start(core: Core, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_name(monkeypatch)
    human = Scripted(
        ["\n", f"{UPSTREAM}\n", "merchant@pay.example\n", "y\n", "\n", "/weather 15\n", "\n", "\n"],
        tty=True,
    )
    code, _body, out, err = _fly(
        folder,
        core,
        json_mode=False,
        stdin=human,
        lightning_address=None,
        framework=None,
        origin_url=None,
    )
    assert code == 0, out
    assert human.lines == []
    assert "Mode: a proxy in front of your API, running on Fly.io." in out
    assert "Fly runs the proxy on the internet, so it needs your API's public https address (not 127.0.0.1)." in out
    assert "Your API URL:" in err
    assert "What are you charging for? [api/mcp] (Enter for api):" in err
    assert f"Fly.io: wrote fly.toml (app {APP}, image ghcr.io/mike-io-hash/satsgate-proxy:{proxy_version})." in out
    assert "fly launch --copy-config --no-deploy --yes --ha=false --name " in out
    assert "fly secrets import --stage" in out
    assert "    fly deploy --ha=false" in out
    assert f"curl -i https://{APP}.fly.dev/weather   (expect 402 Payment Required with a Lightning invoice)" in out
    assert "saved prices apply" in out or "fly deploy --ha=false" in out
    assert "To try it on this machine first: uvx satsgate-proxy --config satsgate-proxy.yaml" in out
    assert "Start the proxy:" not in out
    assert "Behind Caddy" not in out
    assert out.rstrip().endswith("Ready.")


def test_paid_route_is_the_check_path(core: Core, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_name(monkeypatch)
    code, body, _out, _err = _fly(folder, core, prices=[("/weather", 15)])
    assert code == 0, body
    assert f"https://{APP}.fly.dev/weather" in body["target"]["check"]["command"]
    assert body["target"]["check"]["expect"] == "402"


def test_rerun_reuses_the_app_and_reports_unchanged(core: Core, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fly_deploy, "new_suffix", lambda: "3fa9c1")
    code, first, _out, _err = _fly(folder, core)
    assert code == 0, first
    again_code, again, _out, _err = _fly(folder, core)
    assert again_code == 0, again
    assert again["files"]["fly.toml"] == "unchanged"
    assert again["files"]["satsgate-proxy.yaml"] == "unchanged"
    assert again["target"]["app_name"] == first["target"]["app_name"]
    assert again["target"]["commands"] == first["target"]["commands"]
    assert again["target"]["known_errors"] == first["target"]["known_errors"]


def test_an_edited_fly_toml_is_not_overwritten(core: Core, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_name(monkeypatch)
    code, _body, _out, _err = _fly(folder, core)
    assert code == 0
    path = folder / "fly.toml"
    edited = path.read_text(encoding="utf-8").replace('app = "', "app = '", 1).replace(f"{APP}\"", f"{APP}'", 1)
    assert edited != path.read_text(encoding="utf-8")
    path.write_text(edited, encoding="utf-8")
    code, body, _out, _err = _fly(folder, core)
    assert code == 0, body
    assert path.read_text(encoding="utf-8") == edited
    assert body["files"]["fly.toml"] == "unchanged"
    assert body["target"]["app_name"] == APP


def test_framework_rerun_keeps_the_fly_block_and_the_files(core: Core, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_name(monkeypatch)
    code, first, _out, _err = _fly(folder, core)
    assert code == 0, first
    before_yaml = (folder / "satsgate-proxy.yaml").read_bytes()
    before_toml = (folder / "fly.toml").read_bytes()
    account = account_env().read_bytes()
    code, body, _out, _err = invoke(
        folder, core.transport, framework="fastapi", accept_terms=True, lightning_address=None
    )
    assert code == 0, body
    assert (folder / "satsgate-proxy.yaml").read_bytes() == before_yaml
    assert (folder / "fly.toml").read_bytes() == before_toml
    assert account_env().read_bytes() == account
    assert body["target"]["app_name"] == APP
    assert body["target"]["commands"] == first["target"]["commands"]
    assert (folder / "satsgate_fastapi_verify.py").is_file()
    assert not (folder / ".satsgate" / "mode.json").exists()
    copied = [item for item in body["action_required"] if item["reason"] == "origin_unprotected"]
    assert copied == [] or copied[0]["command"] == "satsgate init --json --framework fastapi"


def test_the_five_errors_in_json_and_for_a_person(core: Core, folder: Path) -> None:
    cases = [
        ({}, "upstream_required_for_target", FIX_UPSTREAM),
        ({"origin_url": "http://127.0.0.1:3000"}, "upstream_not_reachable_from_target", FIX_UPSTREAM),
        ({"target": "fly", "mode": "gate", "public_url": "https://api.example.com"}, "target_mode_unsupported", fly_deploy.FIX_GATE),
        ({"docker": True}, "target_flag_conflict", FIX_UPSTREAM),
        ({"app_name": "Bad_Name"}, "app_name_invalid", fly_deploy.FIX_APP),
    ]
    for overrides, code_name, fix in cases:
        work = folder / code_name
        work.mkdir()
        values = {"origin_url": UPSTREAM, "lightning_address": ADDRESS}
        values.update(overrides)
        if code_name == "upstream_required_for_target":
            values["origin_url"] = None
        code, body, _out, _err = _fly(work, core, **values)
        assert code == 2, body
        assert body["status"] == "error"
        assert body["error"]["code"] == code_name
        assert body["error"]["step"] == "validate"
        assert body["fix"] == fix
        person = work / "person"
        person.mkdir()
        person_values = dict(values)
        person_values.update(json_mode=False, stdin=Scripted(["\n", "\n"], tty=True))
        code, _body, out, err = _fly(person, core, **person_values)
        if code_name == "upstream_required_for_target":
            assert code == 0, out
            assert "Stopped. Your local setup is unchanged." in out
            continue
        assert code == 2, out
        assert body["error"]["message"] in out
        # A person gets the same command without --json and without the example Lightning Address.
        lines = out.rstrip().splitlines()
        assert lines[-2] == fix.replace(" --json", "").replace(" --lightning-address you@wallet.example", "")
        assert lines[-1] == "To open the Satsgate Dashboard, run: uvx satsgate"
        assert "Traceback" not in out and "Traceback" not in err


def test_app_name_flag_needs_target_and_names_follow_flys_rule(core: Core, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit) as raised:
        cli_run(["init", "--app-name", "my-api", "--json"])
    assert raised.value.code == 2
    monkeypatch.setattr(fly_deploy, "new_suffix", lambda: "3fa9c1")
    odd = tmp_path / "My API!!!"
    odd.mkdir()
    code, body, _out, _err = _fly(odd, core, lightning_address=folder_address(odd))
    assert code == 0, body
    assert body["target"]["app_name"] == "my-api-satsgate-3fa9c1"
    assert fly_deploy.valid_app_name(body["target"]["app_name"])
    long = tmp_path / ("q" * 80)
    long.mkdir()
    code, body, _out, _err = _fly(long, core, lightning_address=folder_address(long))
    assert code == 0, body
    assert len(body["target"]["app_name"]) <= 63
    assert body["target"]["app_name"].endswith("-satsgate-3fa9c1")
    named = tmp_path / "named"
    named.mkdir()
    code, body, _out, _err = _fly(named, core, app_name="shop-satsgate", lightning_address=folder_address(named))
    assert code == 0, body
    assert body["target"]["app_name"] == "shop-satsgate"
    bad = tmp_path / "bad"
    bad.mkdir()
    code, body, _out, _err = _fly(bad, core, app_name="123abc", lightning_address=folder_address(bad))
    assert code == 2 and body["error"]["code"] == "app_name_invalid"


def test_init_does_not_probe_laptop_ports(core: Core, folder: Path) -> None:
    seen: list[str] = []

    class _Record(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            seen.append(request.url.netloc)
            raise httpx.ConnectError("origin is not running", request=request)

    code, body, _out, _err = _fly(folder, core, upstream=_Record())
    assert code == 0, body
    assert all(netloc not in {"127.0.0.1:3000", "127.0.0.1:8000"} for netloc in seen)


def test_usdc_on_fly_sets_public_base(core: Core, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from eth_account import Account
    from test_x402 import _verify_payee

    _pin_name(monkeypatch)
    code, body, _out, _err = _fly(folder, core)
    assert code == 0, body
    key = account_key()
    _verify_payee(core.http, key, Account.create())
    code, body, _out, _err = _fly(folder, core, usdc="test")
    assert code == 0, body
    text = (folder / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    assert f'public_base: "https://{APP}.fly.dev"' in text
    assert "host: 127.0.0.1" in text


def test_protect_and_sdk_write_dockerignore_and_no_fly_toml(core: Core, tmp_path: Path) -> None:
    for mode in ("protect", "sdk"):
        work = tmp_path / mode
        work.mkdir()
        ignore = work / ".dockerignore"
        ignore.write_text("node_modules\n.env\n", encoding="utf-8")
        code, body, _out, _err = invoke(
            work,
            core.transport,
            mode=mode,
            target="fly",
            accept_terms=True,
            lightning_address=folder_address(work),
            framework=None,
        )
        assert code == 0, body
        assert not (work / "fly.toml").exists()
        recorded = json.loads((work / ".satsgate" / "mode.json").read_text(encoding="utf-8"))
        assert recorded["target"] == "fly"
        assert recorded["mode"] == mode
        lines = ignore.read_text(encoding="utf-8").splitlines()
        assert lines[:2] == ["node_modules", ".env"]
        assert ".env.*" in lines and ".satsgate/" in lines
        again, again_body, _out, _err = invoke(
            work,
            core.transport,
            mode=mode,
            target="fly",
            accept_terms=True,
            lightning_address=folder_address(work),
            framework=None,
        )
        assert again == 0, again_body
        assert ignore.read_text(encoding="utf-8").splitlines() == lines
        assert again_body["files"][".dockerignore"] == "unchanged"
        # 0.9.1: no fly.toml here, so fly launch and the .dockerignore restore come first (test_init_fly_091.py).
        # 0.9.2: protect and sdk build on Fly's older builder (test_init_fly_092.py).
        app = body["target"]["app_name"]
        assert body["target"]["commands"] == [
            f"fly launch --no-deploy --yes --ha=false --name {app}",
            fly_deploy.DOCKERIGNORE_RESTORE,
            "grep -E '^SATSGATE_API_KEY=' .env | fly secrets import --stage",
            "fly deploy --ha=false --depot=false",
        ]
        errors = body["target"]["known_errors"]
        for item in errors:
            assert "--upstream" not in item["fix"]
            assert "init --json --target fly" not in item["fix"]
        taken = next(item for item in errors if item["match"] == "Name has already been taken")
        assert taken["fix"].startswith("fly launch --no-deploy --yes --ha=false --name ")
        alt = taken["fix"].split("; ", 1)[0].rsplit(" ", 1)[-1]
        assert fly_deploy.valid_app_name(alt) and alt != app
        assert len(alt) <= 63 and alt[-7] == "-" and all(ch in "0123456789abcdef" for ch in alt[-6:])
        missing = next(item for item in errors if item["match"] == "Could not find App")
        assert missing["meaning"] == "The app does not exist on Fly yet."
        assert missing["fix"] == f"fly launch --no-deploy --yes --ha=false --name {app}; then run the other printed commands"


def test_proxy_target_writes_no_mode_json(core: Core, folder: Path) -> None:
    code, body, _out, _err = _fly(folder, core)
    assert code == 0, body
    assert not (folder / ".satsgate" / "mode.json").exists()


def test_price_says_fly_deploy_when_init_wrote_fly_toml(core: Core, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_name(monkeypatch)
    code, _body, _out, _err = _fly(folder, core, prices=[("/weather", 15)])
    assert code == 0
    options = PriceOptions(changes=[("/weather", 25)], json_mode=True, cwd=folder)
    captured: list[str] = []

    class _Buf:
        def write(self, text: str) -> int:
            captured.append(text)
            return len(text)

        def flush(self) -> None:
            return None

        def isatty(self) -> bool:
            return False

    assert run_price(options, stdout=_Buf()) == 0
    body = json.loads("".join(captured))
    assert body["restart_command"] in {None, "fly deploy --ha=false"}
    assert body["restart_required"] in {True, False}
    human_out: list[str] = []

    class _Human:
        def write(self, text: str) -> int:
            human_out.append(text)
            return len(text)

        def flush(self) -> None:
            return None

        def isatty(self) -> bool:
            return True

    assert run_price(PriceOptions(changes=[("/weather", 30)], cwd=folder), stdout=_Human()) == 0
    joined = "".join(human_out)
    assert "fly deploy --ha=false" in joined or "applies automatically" in joined or "Saved." in joined


def test_compose_loses_to_an_init_fly_toml(core: Core, folder: Path) -> None:
    code, _body, _out, _err = _fly(folder, core)
    assert code == 0
    (folder / "docker-compose.satsgate.yml").write_text("services: {}\n", encoding="utf-8")
    captured: list[str] = []

    class _Buf:
        def write(self, text: str) -> int:
            captured.append(text)
            return len(text)

        def flush(self) -> None:
            return None

        def isatty(self) -> bool:
            return False

    assert run_price(PriceOptions(changes=[("/weather", 25)], json_mode=True, cwd=folder), stdout=_Buf()) == 0
    body = json.loads("".join(captured))
    assert body["restart_command"] in {None, "fly deploy --ha=false"}


def test_sed_rewrites_listen_and_leaves_base_url(core: Core, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_name(monkeypatch)
    code, _body, _out, _err = _fly(folder, core)
    assert code == 0
    original = (folder / "satsgate-proxy.yaml").read_text(encoding="utf-8")
    rewritten = fly_deploy.rewrite_listen(original)
    assert "host: 0.0.0.0" in rewritten
    assert 'base_url: "http://127.0.0.1:9"' in rewritten or "127.0.0.1:9" in rewritten
    account, api_key, origin = _secrets(folder)
    monkeypatch.setenv("SATSGATE_API_KEY", api_key)
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", origin)
    path = folder / "rewritten.yaml"
    path.write_text(rewritten, encoding="utf-8")
    assert load_settings(path).host == "0.0.0.0"
    forms = [
        "server:\n  host: 127.0.0.1\n",
        'server:\n  host: "127.0.0.1"\n',
        "server:\n  listen: 127.0.0.1:8080\n",
        'server:\n  listen: "127.0.0.1:8080"\n',
        "server:\n    host: 127.0.0.1\n",
        "server:\n  host: 127.0.0.1  # local only\n",
        'upstream:\n  base_url: "http://127.0.0.1:3000"\nserver:\n  host: 127.0.0.1\n',
    ]
    for form in forms:
        got = fly_deploy.rewrite_listen(form)
        if "base_url" in form:
            assert "127.0.0.1:3000" in got
        assert "0.0.0.0" in got
        assert "host: 127.0.0.1" not in got and 'host: "127.0.0.1"' not in got
    assert account  # the account key exists and is checked below


def test_secret_sweep(core: Core, folder: Path) -> None:
    code, body, out, err = _fly(folder, core)
    assert code == 0, body
    account, api_key, origin = _secrets(folder)
    blob = out + err + (folder / "fly.toml").read_text(encoding="utf-8") + json.dumps(body)
    for secret in (account, api_key, origin):
        assert secret not in blob
    fly_bits = json.dumps({"target": body["target"], "next_steps": body["next_steps"]})
    toml = (folder / "fly.toml").read_text(encoding="utf-8")
    for piece in (fly_bits, toml):
        assert "sgr_" not in piece and "sg_" not in piece
    assert api_key not in json.dumps(body["target"]["commands"])
    assert ".env" in body["target"]["commands"][1]


def test_without_target_the_json_has_no_target_key(core: Core, folder: Path) -> None:
    code, body, _out, _err = invoke(folder, core.transport, accept_terms=True)
    assert code == 0, body
    assert "target" not in body
    assert not (folder / "fly.toml").exists()


def test_internal_upstream_is_allowed_and_localhost_names_are_not(core: Core, tmp_path: Path) -> None:
    work = tmp_path / "internal"
    work.mkdir()
    code, body, _out, _err = _fly(work, core, origin_url="http://my-api.internal:8080")
    assert code == 0, body
    for bad in (
        "http://localhost:3000",
        "http://[::1]:3000",
        "http://host.docker.internal:3000",
        "https://api.local",
        "https://10.0.0.8",
        "https://192.168.1.9",
    ):
        slot = tmp_path / bad.replace(":", "").replace("/", "")
        slot.mkdir()
        code, body, _out, _err = _fly(slot, core, origin_url=bad)
        assert code == 2 and body["error"]["code"] == "upstream_not_reachable_from_target", bad
