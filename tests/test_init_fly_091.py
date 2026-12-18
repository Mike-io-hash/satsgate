"""satsgate 0.9.1: protect and SDK on Fly (first time and with a fly.toml), and the Fly errors init lists."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from init_harness import Scripted, folder_address, invoke
from satsgate import fly as fly_deploy
from satsgate_proxy.config import load_settings
from try_harness import Core

ADDRESS = "you@wallet.example"
RESTORE = fly_deploy.DOCKERIGNORE_RESTORE
LAUNCH = "fly launch --no-deploy --yes --ha=false --name "
TAIL = ["grep -E '^SATSGATE_API_KEY=' .env | fly secrets import --stage", "fly deploy --ha=false --depot=false"]
# What flyctl 0.5.29 prints (measured on 2026-12-08).
FLY_LINES = {
    "app not found": "Error: app not found (Request ID: 01ABC-iad)",
    "missing an app name": (
        "Error: the config for your app is missing an app name, add an app field to the fly.toml file "
        "or specify with the -a flag"
    ),
    "not listening on the expected address": "WARNING The app is not listening on the expected address and will not be reachable by fly-proxy.",
    "timeout reached waiting for health checks to pass": (
        "Error: timeout reached waiting for health checks to pass for machine 784e2e12fe9d58: context deadline exceeded"
    ),
    "unable to start machine from current state: 'stopping'": (
        "Error: could not start machine 784e2e12fe9d58: failed to start VM 784e2e12fe9d58: failed_precondition: "
        "unable to start machine from current state: 'stopping'"
    ),
}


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


def _code(work: Path, core: Core, mode: str, **overrides: object):
    values: dict[str, object] = {
        "mode": mode,
        "target": "fly",
        "accept_terms": True,
        "lightning_address": folder_address(work),
        "framework": None,
    }
    values.update(overrides)
    return invoke(work, core.transport, **values)


def _sh(command: str, cwd: Path) -> None:
    subprocess.run(["sh", "-c", command], cwd=cwd, check=True)


def _ignored(path: Path) -> list[str]:
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line]


@pytest.mark.parametrize("mode", ["protect", "sdk"])
def test_first_time_prints_launch_restore_secrets_deploy(core: Core, tmp_path: Path, mode: str) -> None:
    work = tmp_path / "my-api"
    work.mkdir()
    code, body, _out, _err = _code(work, core, mode)
    assert code == 0, body
    target = body["target"]
    app = target["app_name"]
    assert re.fullmatch(r"my-api-satsgate-[0-9a-f]{6}", app)
    assert target["public_url"] == f"https://{app}.fly.dev"
    assert target["commands"] == [LAUNCH + app, RESTORE, *TAIL]
    assert not (work / "fly.toml").exists()
    again_code, again, _out, _err = _code(work, core, mode)
    assert again_code == 0, again
    assert again["target"] == target  # the name is stable on a re-run, with no file written for it
    assert list(target)[:5] == ["platform", "app_name", "public_url", "requires", "commands"]


def test_app_name_flag_is_used_for_fly_launch(core: Core, tmp_path: Path) -> None:
    work = tmp_path / "shop"
    work.mkdir()
    code, body, _out, _err = _code(work, core, "protect", app_name="shop-paywall")
    assert code == 0, body
    assert body["target"]["commands"][0] == LAUNCH + "shop-paywall"
    taken = next(item for item in body["target"]["known_errors"] if item["match"] == "Name has already been taken")
    alt = taken["fix"].split("; ", 1)[0].rsplit(" ", 1)[-1]
    assert alt != "shop-paywall" and fly_deploy.valid_app_name(alt)
    assert taken["fix"] == f"{LAUNCH}{alt}; then run the other printed commands"


@pytest.mark.parametrize("quote", ["'", '"'])
def test_existing_fly_toml_keeps_the_two_commands_and_is_not_touched(core: Core, tmp_path: Path, quote: str) -> None:
    work = tmp_path / "shop"
    work.mkdir()
    toml = f"app = {quote}seller-app{quote}\nprimary_region = 'iad'\n\n[http_service]\n  internal_port = 8000\n"
    (work / "fly.toml").write_text(toml, encoding="utf-8")
    code, body, _out, _err = _code(work, core, "sdk", app_name="other-name")
    assert code == 0, body
    target = body["target"]
    assert target["commands"] == TAIL  # byte for byte the 0.9.0 commands
    assert target["app_name"] == "seller-app"
    assert "app_name_ignored" in body["warnings"]
    assert (work / "fly.toml").read_text(encoding="utf-8") == toml
    matches = [item["match"] for item in target["known_errors"]]
    assert "Name has already been taken" not in matches
    missing = next(item for item in target["known_errors"] if item["match"] == "app not found")
    assert missing["fix"] == f"{fly_deploy.COPY_LAUNCH}; {RESTORE}; then run the printed commands again"
    risk = target["known_errors"][0]
    assert risk["fix"].endswith("then run the failed command again.")


def test_every_fix_names_only_printed_commands(core: Core, tmp_path: Path) -> None:
    for name, toml in (("first", None), ("again", "app = 'seller-app'\n")):
        work = tmp_path / name
        work.mkdir()
        if toml:
            (work / "fly.toml").write_text(toml, encoding="utf-8")
        code, body, _out, _err = _code(work, core, "protect")
        assert code == 0, body
        target = body["target"]
        launching = any(line.startswith("fly launch") for line in target["commands"])
        for item in target["known_errors"]:
            fix = item["fix"]
            if "same fly launch command" in fix:
                assert launching, item
            if fix.startswith("fly launch") and not launching:
                assert fix.startswith(fly_deploy.COPY_LAUNCH), item  # spelled out in full, with --copy-config
            assert "ORIGIN_SECRET" not in fix  # protect and sdk have no origin secret
            assert "init --json --target fly" not in fix
        matches = {item["match"] for item in target["known_errors"]}
        assert {"app not found", "missing an app name", "Could not find App"} <= matches
        assert "unable to start machine from current state: 'stopping'" in matches


def test_measured_fly_lines_hit_one_entry_each(core: Core, tmp_path: Path) -> None:
    proxy = tmp_path / "proxy"
    proxy.mkdir()
    code, body, _out, _err = invoke(
        proxy,
        core.transport,
        target="fly",
        origin_url="https://api.example.com",
        lightning_address=folder_address(proxy),
        accept_terms=True,
        framework="none",
    )
    assert code == 0, body
    proxy_errors = body["target"]["known_errors"]
    app = tmp_path / "app"
    app.mkdir()
    _c, app_body, _o, _e = _code(app, core, "protect")
    app_errors = app_body["target"]["known_errors"]
    for match, line in FLY_LINES.items():
        pool = app_errors if match in {"app not found", "missing an app name"} else proxy_errors
        first = next(item for item in pool if item["match"] in line)
        assert first["match"] == match, (match, first["match"])  # the specific entry wins over "health checks"
    assert all("fly logs" not in item["fix"] or "--no-tail" in item["fix"] for item in proxy_errors)


def test_restore_command_brings_back_the_lines_for_real(tmp_path: Path) -> None:
    work = tmp_path / "w"
    work.mkdir()
    ignore = work / ".dockerignore"
    # What fly launch --yes wrote for a FastAPI app (measured): no .env, no .satsgate/.
    ignore.write_text("fly.toml\n.git/\n__pycache__/\n.envrc\n.venv/", encoding="utf-8")  # no final newline
    _sh(RESTORE, work)
    lines = _ignored(ignore)
    assert lines == ["fly.toml", ".git/", "__pycache__/", ".envrc", ".venv/", ".env", ".env.*", ".satsgate/"]
    before = ignore.read_text(encoding="utf-8")
    _sh(RESTORE, work)
    assert ignore.read_text(encoding="utf-8") == before  # idempotent
    ignore.unlink()
    _sh(RESTORE, work)
    assert _ignored(ignore) == [".env", ".env.*", ".satsgate/"]
    ignore.write_text("node_modules\n.satsgate/\n", encoding="utf-8")  # partial
    _sh(RESTORE, work)
    assert _ignored(ignore) == ["node_modules", ".satsgate/", ".env", ".env.*"]


def test_restore_after_fly_launch_keeps_the_key_out(core: Core, tmp_path: Path) -> None:
    """Regression: after init, a rewrite like fly launch does, then the printed restore command."""
    work = tmp_path / "my-api"
    work.mkdir()
    code, body, _out, _err = _code(work, core, "protect")
    assert code == 0, body
    ignore = work / ".dockerignore"
    ignore.write_text("fly.toml\n.git/\n", encoding="utf-8")  # fly launch --yes overwrote it
    _sh(body["target"]["commands"][1], work)
    lines = _ignored(ignore)
    for needed in (".env", ".env.*", ".satsgate/"):
        assert needed in lines


@pytest.mark.parametrize(
    "server",
    ["  host: localhost\n  port: 8080\n", '  listen: "localhost:8080"\n', "  listen: localhost:8080\n"],
)
def test_localhost_fix_then_template_sed_listens_on_all(
    tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    yaml = tmp_path / "satsgate-proxy.yaml"
    yaml.write_text(
        'core:\n  base_url: "http://localhost:9000"\n  api_key_env: SATSGATE_API_KEY\n'
        'upstream:\n  base_url: "https://api.example.com"\n'
        "origin:\n  secret_env: SATSGATE_ORIGIN_SECRET\n"
        f"server:\n{server}"
        "routes:\n  - name: paid\n    methods: [GET]\n    path: /paid\n    price_sats: 10\n    access: per_request\n    scope: route\n",
        encoding="utf-8",
    )
    fix = next(
        item
        for item in fly_deploy.known_errors(
            alt="a-b", upstream="https://x.example", address=ADDRESS, kind="api", proxy=True
        )
        if item["match"] == "not listening on the expected address"
    )["fix"]
    _sh(fix.split("; fly deploy", 1)[0], tmp_path)
    text = yaml.read_text(encoding="utf-8")
    assert 'base_url: "http://localhost:9000"' in text  # only host/listen change
    rewritten = tmp_path / "out.yaml"
    rewritten.write_text(fly_deploy.rewrite_listen(text), encoding="utf-8")
    monkeypatch.setenv("SATSGATE_API_KEY", "sgr_" + "a" * 40)
    monkeypatch.setenv("SATSGATE_ORIGIN_SECRET", "b" * 40)
    assert load_settings(rewritten).host == "0.0.0.0"


def test_person_first_time_and_with_fly_toml(core: Core, tmp_path: Path) -> None:
    work = tmp_path / "my-api"
    work.mkdir()
    human = Scripted(["\n", "merchant@pay.example\n", "y\n", "\n", "\n", "\n", "\n", "\n", "\n"], tty=True)
    code, _body, out, err = _code(work, core, "protect", json_mode=False, stdin=human, lightning_address=None)
    assert code == 0, out
    assert "Lightning Address (Enter if you don't have one):" in err  # prompts go to stderr
    assert (
        "Also accept USDC on Base? You need to connect a wallet (about 2 minutes). "
        "The price table below can turn it on or off with u. [y/N]"
    ) in err
    assert "USDC off." in out
    match = re.search(r"    fly launch --no-deploy --yes --ha=false --name (\S+)\n", out)
    assert match, out
    block = "\n".join(
        [
            "Deploy it from this folder (flyctl signed in: fly auth whoami). Fly bills the app to your Fly account.",
            "",
            f"    {LAUNCH}{match.group(1)}",
            f"    {RESTORE}",
            f"    {TAIL[0]}",
            f"    {TAIL[1]}",
            "",
        ]
    )
    assert block in out
    assert "Your app already runs on Fly? Skip the first two commands and add -a <your-app> to the last two." in out
    (work / "fly.toml").write_text("app = 'seller-app'\n", encoding="utf-8")
    human = Scripted(["\n", "\n", "\n", "\n", "\n", "\n", "\n", "\n"], tty=True)
    code, _body, out, _err = _code(work, core, "protect", json_mode=False, stdin=human, lightning_address=None)
    assert code == 0, out
    assert "fly launch --no-deploy" not in out
    assert (
        'fly.toml is here (app seller-app), so these two are all you need. If Fly says "app not found", '
        "run fly launch --copy-config --no-deploy --yes --ha=false, then run satsgate init again: "
        "it puts .env and .satsgate/ back in .dockerignore."
    ) in out


def test_no_secret_in_target_or_output(core: Core, tmp_path: Path) -> None:
    work = tmp_path / "my-api"
    work.mkdir()
    code, body, out, err = _code(work, core, "sdk")
    assert code == 0, body
    key = (work / ".env").read_text(encoding="utf-8").split("SATSGATE_API_KEY=", 1)[1].split("\n", 1)[0]
    blob = json.dumps(body["target"]) + out + err
    assert key not in blob and "sgr_" not in json.dumps(body["target"])


def test_deploy_fly_doc_has_the_printed_commands() -> None:
    doc = (Path(__file__).resolve().parents[1] / "docs" / "deploy-fly.md").read_text(encoding="utf-8")
    assert f"    {RESTORE}\n" in doc
    assert "    fly launch --no-deploy --yes --ha=false --name <app>\n" in doc
    assert "Wait until `fly machine list` shows `stopped` before `fly machine start`" in doc
    assert 'even with `auto_stop_machines = "off"`' in doc
