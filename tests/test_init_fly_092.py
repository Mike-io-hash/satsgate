"""satsgate 0.9.2: protect and SDK deploy on Fly's older builder, preflight before fly launch, more Fly errors."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest

from init_harness import Scripted, folder_address, invoke
from satsgate import fly as fly_deploy
from satsgate.price import PriceOptions, run_price
from try_harness import Core

ADDRESS = "you@wallet.example"
DEPLOY = "fly deploy --ha=false --depot=false"
SECRETS = "grep -E '^SATSGATE_API_KEY=' .env | fly secrets import --stage"
FASTAPI_MAIN = "from fastapi import FastAPI\n\napp = FastAPI()\n"
# What flyctl 0.5.29 printed (measured on 2026-12-08 and 2026-12-09). The org name is an example.
FLY_LINES = {
    "connecting to Depot builder": (
        "Error: failed to fetch an image or build from source: error building: connecting to Depot builder: "
        "timed out connecting to machine: context deadline exceeded: failed to list workers: Unavailable: "
        'connection error: desc = "transport: authentication handshake failed: EOF"'
    ),
    "Your machine was created, but never started or exited immediately": (
        "Your machine was created, but never started or exited immediately. This could mean that your app is "
        "taking a long time to start,"
    ),
    "app does not have a Dockerfile or buildpacks configured": (
        "Error: failed to fetch an image or build from source: app does not have a Dockerfile or buildpacks "
        "configured. See https://docs.fly.io/reference/configuration#the-build-section"
    ),
    "limited to 3 Machines": (
        "Error: error creating a new machine: failed to launch VM: The Free plan is limited to 3 Machines. "
        "Upgrade to Pay As You Go to raise the limit: https://fly.io/change-plan/example-org/pay-as-you-go-plan"
    ),
    'please install "fastapi[standard]"': 'RuntimeError: To use the fastapi command, please install "fastapi[standard]":',
}
# Printed by every build on Depot, healthy or not: it must not match an entry.
DEPOT_WAIT = "Waiting for depot builder..."


@pytest.fixture(autouse=True)
def _free_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATSGATE_FREE_QUOTA", "500")


@pytest.fixture()
def core(tmp_path: Path):
    started = Core(tmp_path / "core")
    try:
        yield started
    finally:
        started.close()


def _folder(base: Path, files: dict[str, str]) -> Path:
    work = base / "my-api"
    work.mkdir(parents=True)
    for name, text in files.items():
        (work / name).write_text(text, encoding="utf-8")
    return work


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


def _proxy(work: Path, core: Core):
    return invoke(
        work,
        core.transport,
        target="fly",
        origin_url="https://api.example.com",
        lightning_address=folder_address(work),
        accept_terms=True,
        framework="none",
    )


def _deploys(text: str) -> list[str]:
    return re.findall(r"fly deploy(?: --[a-z-]+(?:=[a-z]+)?)*", text)


# ---------------------------------------------------------------- the deploy command


@pytest.mark.parametrize("mode", ["protect", "sdk"])
def test_protect_and_sdk_deploy_on_the_older_builder(core: Core, tmp_path: Path, mode: str) -> None:
    first = _folder(tmp_path / "b", {})
    code, body, _out, _err = _code(first, core, mode)
    assert code == 0, body
    assert body["target"]["commands"][-1] == DEPLOY
    assert body["target"]["commands"][-2] == SECRETS
    again = _folder(tmp_path / "a", {"fly.toml": "app = 'seller-app'\n"})
    code, body, _out, _err = _code(again, core, mode)
    assert code == 0, body
    assert body["target"]["commands"] == [SECRETS, DEPLOY]


@pytest.mark.parametrize("fly_toml", [None, "app = 'seller-app'\n"])
def test_every_protect_deploy_mention_uses_depot_false(core: Core, tmp_path: Path, fly_toml: str | None) -> None:
    files = {"requirements.txt": "fastapi\n", "main.py": FASTAPI_MAIN}
    if fly_toml:
        files["fly.toml"] = fly_toml
    work = _folder(tmp_path / "j", files)
    code, body, _out, _err = _code(work, core, "protect")
    assert code == 0, body
    target = body["target"]
    blob = json.dumps(target["commands"]) + json.dumps([item["fix"] for item in target["known_errors"]])
    blob += json.dumps(target.get("preflight", [])) + json.dumps(body["next_steps"])
    found = _deploys(blob)
    assert found and all(item == DEPLOY for item in found), found
    human = _folder(tmp_path / "h", files)
    stdin = Scripted(["\n", "\n", "\n", "\n", "\n", "\n", "\n", "\n"], tty=True)
    code, _body, out, _err = _code(human, core, "protect", json_mode=False, stdin=stdin)
    assert code == 0, out
    assert all(item == DEPLOY for item in _deploys(out)), _deploys(out)
    assert f"    {DEPLOY}\n" in out
    assert fly_deploy.DEPOT_NOTE in out
    assert "A DNS warning about AAAA records during deploy is harmless." in out
    assert fly_deploy.DEPOT_NOTE in target["notes"]


def test_the_proxy_keeps_plain_fly_deploy(core: Core, tmp_path: Path) -> None:
    work = tmp_path / "proxy"
    work.mkdir()
    code, body, out, _err = _proxy(work, core)
    assert code == 0, body
    target = body["target"]
    assert target["commands"][2] == "fly deploy --ha=false"
    assert "preflight" not in target
    assert fly_deploy.DEPOT_NOTE not in target["notes"]
    for item in target["known_errors"]:
        assert "--depot" not in item["fix"], item
    assert target["known_errors"][-1] == fly_deploy.MACHINE_LIMIT
    assert "fly-builder-*" in fly_deploy.MACHINE_LIMIT["meaning"]
    assert "fly deploy --ha=false --depot=false" not in out


def test_fixes_name_only_printed_or_spelled_out_commands(core: Core, tmp_path: Path) -> None:
    """The 0.9.1 rule, with the 0.9.2 entries: a fly deploy in a fix is the printed one."""
    for name, files in (
        ("b", {"requirements.txt": "fastapi\n", "main.py": FASTAPI_MAIN}),
        ("a", {"fly.toml": "app = 'seller-app'\n"}),
    ):
        work = _folder(tmp_path / name, files)
        code, body, _out, _err = _code(work, core, "protect")
        assert code == 0, body
        target = body["target"]
        printed = target["commands"]
        assert DEPLOY in printed
        for item in target["known_errors"]:
            for deploy in _deploys(item["fix"]):
                assert deploy in printed, item
            assert "ORIGIN_SECRET" not in item["fix"]


def test_measured_fly_lines_hit_one_entry_each(core: Core, tmp_path: Path) -> None:
    work = _folder(tmp_path / "b", {"requirements.txt": "fastapi\n", "main.py": FASTAPI_MAIN})
    code, body, _out, _err = _code(work, core, "protect")
    assert code == 0, body
    errors = body["target"]["known_errors"]
    for match, line in FLY_LINES.items():
        hits = [item["match"] for item in errors if item["match"] in line]
        assert hits == [match], (match, hits)
    assert not [item for item in errors if item["match"] in DEPOT_WAIT]
    proxy = tmp_path / "proxy"
    proxy.mkdir()
    code, body, _out, _err = _proxy(proxy, core)
    assert code == 0, body
    hits = [item["match"] for item in body["target"]["known_errors"] if item["match"] in FLY_LINES["limited to 3 Machines"]]
    assert hits == ["limited to 3 Machines"]
    assert all("fly logs" not in item["fix"] or "--no-tail" in item["fix"] for item in errors)


# ---------------------------------------------------------------- preflight

REQ = "requirements.txt"
CASES = [
    ("fastapi plain", {REQ: "fastapi\nuvicorn\n", "main.py": FASTAPI_MAIN}, "fly_fastapi_standard_missing"),
    ("fastapi pinned, comment", {REQ: "FastAPI==0.115.0  # the api\n"}, "fly_fastapi_standard_missing"),
    ("fastapi marker", {REQ: 'fastapi>=0.115 ; python_version >= "3.10"\n'}, "fly_fastapi_standard_missing"),
    ("fastapi standard", {REQ: "fastapi[standard]>=0.115\n"}, None),
    ("fastapi all", {REQ: "fastapi[all]\n"}, None),
    ("fastapi Standard extra", {REQ: "fastapi[Standard]\n"}, None),
    ("fastapi standard no cloud", {REQ: "fastapi[standard-no-fastapi-cloud-cli]\n"}, None),
    ("fastapi-cli", {REQ: "fastapi\nfastapi-cli[standard]\n"}, None),
    ("requirements.in", {"requirements.in": "fastapi\n"}, "fly_fastapi_standard_missing"),
    ("pyproject plain", {"pyproject.toml": '[project]\nname = "x"\ndependencies = ["fastapi>=0.1", "satsgate"]\n'}, "fly_fastapi_standard_missing"),
    ("pyproject standard", {"pyproject.toml": '[project]\nname = "x"\ndependencies = ["fastapi[standard]>=0.1"]\n'}, None),
    (
        "poetry extras",
        {"pyproject.toml": '[tool.poetry.dependencies]\npython = "^3.11"\nfastapi = {extras = ["standard"], version = "^0.115"}\n'},
        None,
    ),
    ("Pipfile plain", {"Pipfile": '[packages]\nfastapi = "*"\n'}, "fly_fastapi_standard_missing"),
    (
        "description is not a dependency",
        {"pyproject.toml": '[project]\nname = "x"\ndescription = "A FastAPI-like demo with fastapi"\ndependencies = ["starlette"]\n'},
        "fly_no_dockerfile_stack",
    ),
    ("my_fastapi is not fastapi", {"pyproject.toml": '[project]\ndependencies = ["my_fastapi"]\n'}, "fly_no_dockerfile_stack"),
    ("pyproject fastapi-cli only", {"pyproject.toml": 'dependencies = ["fastapi-cli"]\n'}, "fly_no_dockerfile_stack"),
    ("starlette", {REQ: "starlette\nuvicorn\n", "main.py": "app = None\n"}, "fly_no_dockerfile_stack"),
    ("mcp", {REQ: "mcp\n", "server.py": "mcp = None\n"}, "fly_no_dockerfile_stack"),
    ("only main.py", {"main.py": FASTAPI_MAIN}, "fly_no_dockerfile_stack"),
    ("an include only", {REQ: "-r base.txt\n", "base.txt": "fastapi[standard]\n"}, "fly_no_dockerfile_stack"),
    ("flask", {REQ: "flask\n"}, None),
    ("streamlit", {REQ: "streamlit\n", "app.py": "x = 1\n"}, None),
    ("Streamlit case", {REQ: "Streamlit\n"}, None),
    ("flask-cors is not flask", {REQ: "flask-cors\n"}, "fly_no_dockerfile_stack"),
    ("flask_cors is not flask", {REQ: "flask_cors\n"}, "fly_no_dockerfile_stack"),
    ("flask.cors is not flask", {REQ: "flask.cors\n"}, "fly_no_dockerfile_stack"),
    ("own Dockerfile", {REQ: "fastapi\n", "Dockerfile": "FROM python:3.12-slim\n"}, None),
    ("own Dockerfile, starlette", {REQ: "starlette\n", "Dockerfile": "FROM python:3.12-slim\n"}, None),
    ("empty folder", {}, None),
    ("node only", {"package.json": '{"name": "x"}\n', "index.js": "1\n"}, None),
]


@pytest.mark.parametrize(("label", "files", "expected"), CASES, ids=[case[0] for case in CASES])
def test_preflight_reads_the_folder(tmp_path: Path, label: str, files: dict[str, str], expected: str | None) -> None:
    work = _folder(tmp_path, files)
    items = fly_deploy.preflight(work)
    assert [item["code"] for item in items] == ([expected] if expected else []), label
    for item in items:
        assert set(item) <= {"code", "meaning", "fix", "file"}
        assert "init does not edit your files" in item["meaning"] or item["code"] == "fly_no_dockerfile_stack"


def test_fastapi_fix_is_a_command_only_for_requirements(tmp_path: Path) -> None:
    req = fly_deploy.preflight(_folder(tmp_path / "r", {REQ: "fastapi"}))[0]
    assert req["fix"] == "printf '\\nfastapi[standard]\\n' >> requirements.txt"
    assert req["file"] == REQ
    toml = fly_deploy.preflight(_folder(tmp_path / "t", {"pyproject.toml": 'dependencies = ["fastapi"]\n'}))[0]
    assert toml["fix"] == "Add fastapi[standard] to the dependencies in pyproject.toml, then run the printed commands"
    assert fly_deploy.fastapi_file([toml]) is None


def test_fastapi_fix_appends_one_line_for_real(tmp_path: Path) -> None:
    work = _folder(tmp_path, {REQ: "fastapi==0.115.0"})  # no final newline
    before = {path.name: path.read_bytes() for path in work.iterdir()}
    fix = fly_deploy.preflight(work)[0]["fix"]
    subprocess.run(["sh", "-c", fix], cwd=work, check=True)
    assert (work / REQ).read_text(encoding="utf-8") == "fastapi==0.115.0\nfastapi[standard]\n"
    assert fly_deploy.preflight(work) == []  # fixed: a re-run says nothing
    # The command changes only that one file, and only by appending one line.
    assert set(before) == {REQ}
    assert (work / REQ).read_bytes() != before[REQ]


def test_init_never_edits_the_sellers_files(core: Core, tmp_path: Path) -> None:
    files = {REQ: "fastapi\n", "main.py": FASTAPI_MAIN, "pyproject.toml": 'dependencies = ["fastapi"]\n'}
    work = _folder(tmp_path, files)
    before = {name: hashlib.sha256((work / name).read_bytes()).hexdigest() for name in files}
    code, body, _out, _err = _code(work, core, "protect")
    assert code == 0, body
    assert {name: hashlib.sha256((work / name).read_bytes()).hexdigest() for name in files} == before
    assert not (work / "Dockerfile").exists()


def test_json_preflight_only_when_there_is_a_warning(core: Core, tmp_path: Path) -> None:
    work = _folder(tmp_path / "w", {REQ: "fastapi\n", "main.py": FASTAPI_MAIN})
    code, body, _out, _err = _code(work, core, "protect")
    assert code == 0, body
    target = body["target"]
    assert list(target) == [
        "platform",
        "app_name",
        "public_url",
        "requires",
        "preflight",
        "commands",
        "known_errors",
        "notes",
    ]
    assert [item["code"] for item in target["preflight"]] == ["fly_fastapi_standard_missing"]
    assert "fly_fastapi_standard_missing" in body["warnings"]
    assert body["warnings"].count("fly_fastapi_standard_missing") == 1
    assert target["known_errors"][-1] == {
        "match": 'please install "fastapi[standard]"',
        "meaning": "The Dockerfile that fly launch wrote starts your app with fastapi run, which needs fastapi[standard].",
        "fix": f"printf '\\nfastapi[standard]\\n' >> requirements.txt; {DEPLOY}",
    }
    clean = _folder(tmp_path / "c", {REQ: "fastapi[standard]\n", "main.py": FASTAPI_MAIN})
    code, body, _out, _err = _code(clean, core, "protect")
    assert code == 0, body
    assert "preflight" not in body["target"]
    assert not [code for code in body["warnings"] if code.startswith("fly_")]
    assert 'please install "fastapi[standard]"' not in {item["match"] for item in body["target"]["known_errors"]}
    starlette = _folder(tmp_path / "s", {REQ: "starlette\n", "main.py": "app = None\n"})
    code, body, _out, _err = _code(starlette, core, "sdk")
    assert code == 0, body
    assert [item["code"] for item in body["target"]["preflight"]] == ["fly_no_dockerfile_stack"]
    assert fly_deploy.DOCKERFILE_DOC in body["target"]["preflight"][0]["fix"]


def test_case_a_has_no_preflight(core: Core, tmp_path: Path) -> None:
    work = _folder(tmp_path, {REQ: "fastapi\n", "main.py": FASTAPI_MAIN, "fly.toml": "app = 'seller-app'\n"})
    code, body, _out, _err = _code(work, core, "protect")
    assert code == 0, body
    assert "preflight" not in body["target"]
    assert "fly_fastapi_standard_missing" not in body["warnings"]
    assert 'please install "fastapi[standard]"' not in {item["match"] for item in body["target"]["known_errors"]}


def test_person_sees_the_preflight_before_the_commands(core: Core, tmp_path: Path) -> None:
    work = _folder(tmp_path / "f", {REQ: "fastapi\n", "main.py": FASTAPI_MAIN})
    stdin = Scripted(["\n", "merchant@pay.example\n", "y\n", "\n", "\n", "\n", "\n", "\n", "\n"], tty=True)
    code, _body, out, err = _code(work, core, "protect", json_mode=False, stdin=stdin, lightning_address=None)
    assert code == 0, out
    assert "Lightning Address (Enter if you don't have one):" in err
    assert (
        "Also accept USDC on Base? You need to connect a wallet (about 2 minutes). "
        "The price table below can turn it on or off with u. [y/N]"
    ) in err
    block = (
        "Before you run these: there is no Dockerfile here, so fly launch will write one that starts your app with "
        "fastapi run. That needs fastapi[standard], and requirements.txt lists fastapi only. init does not edit your "
        "files; add it first:\n\n    printf '\\nfastapi[standard]\\n' >> requirements.txt\n\n"
        "Deploy it from this folder (flyctl signed in: fly auth whoami)."
    )
    assert block in out
    assert out.index("Before you run these") < out.index("    fly launch --no-deploy")
    starlette = _folder(tmp_path / "s", {REQ: "starlette\n", "main.py": "app = None\n"})
    stdin = Scripted(["\n", "\n", "\n", "\n", "\n", "\n", "\n", "\n"], tty=True)
    code, _body, out, _err = _code(starlette, core, "protect", json_mode=False, stdin=stdin)
    assert code == 0, out
    assert (
        "Before you run these: there is no Dockerfile here, and fly launch writes one only for FastAPI, Flask and "
        "Streamlit apps. For Starlette, MCP or other Python apps its start command does not serve your app, so the "
        f"deploy fails. Add a Dockerfile that starts your app first (example: {fly_deploy.DOCKERFILE_DOC}).\n\n"
        "Deploy it from this folder"
    ) in out


# ---------------------------------------------------------------- prices on Fly


@pytest.mark.parametrize("mode", ["protect", "sdk"])
def test_price_says_redeploy_on_fly(core: Core, tmp_path: Path, mode: str) -> None:
    work = _folder(tmp_path, {})
    code, body, _out, _err = _code(work, core, mode)
    assert code == 0, body
    assert any("redeploy" in step or "apply saved prices live" in step or "satsgate price" in step for step in body["next_steps"]), body["next_steps"]
    assert not any("then restart your" in step for step in body["next_steps"])

    def price(json_mode: bool, sats: int) -> str:
        captured: list[str] = []

        class _Buf:
            def write(self, text: str) -> int:
                captured.append(text)
                return len(text)

            def flush(self) -> None:
                return None

            def isatty(self) -> bool:
                return not json_mode

        assert run_price(PriceOptions(changes=[("/hello", sats)], json_mode=json_mode, cwd=work), stdout=_Buf()) == 0
        return "".join(captured)

    # Current protect/SDK apps with a project key apply saved prices live, including on Fly.
    before = json.loads(price(True, 15))
    assert before["restart_required"] is False and before["restart_command"] is None
    (work / "fly.toml").write_text("app = 'seller-app'\n", encoding="utf-8")
    after = json.loads(price(True, 20))
    assert after["restart_required"] is False and after["restart_command"] is None
    assert "Saved. The change applies automatically (no restart needed)." in price(False, 25)


def test_price_without_fly_is_unchanged(core: Core, tmp_path: Path) -> None:
    work = _folder(tmp_path, {"fly.toml": "app = 'elsewhere'\n"})
    code, body, _out, _err = invoke(
        work, core.transport, mode="protect", accept_terms=True, lightning_address=folder_address(work), framework=None
    )
    assert code == 0, body
    assert any("apply saved prices live" in step for step in body["next_steps"])
    captured: list[str] = []

    class _Buf:
        def write(self, text: str) -> int:
            captured.append(text)
            return len(text)

        def flush(self) -> None:
            return None

        def isatty(self) -> bool:
            return False

    assert run_price(PriceOptions(changes=[("/hello", 15)], json_mode=True, cwd=work), stdout=_Buf()) == 0
    saved = json.loads("".join(captured))
    assert saved["restart_required"] is False and saved["restart_command"] is None


# ---------------------------------------------------------------- docs


def test_deploy_fly_doc_names_the_builder_and_the_dockerfile() -> None:
    doc = (Path(__file__).resolve().parents[1] / "docs" / "deploy-fly.md").read_text(encoding="utf-8")
    assert f"    {DEPLOY}\n" in doc
    assert "\n## A Dockerfile for your app\n" in doc
    assert fly_deploy.DOCKERFILE_DOC.endswith("#a-dockerfile-for-your-app")
    assert "fly apps destroy fly-builder-<name>" in doc
    assert "## Why protect and SDK deploy with `--depot=false`" in doc
    assert "## Which apps `fly launch` can start by itself" in doc
    assert "## The Free plan's 3 machines" in doc
    assert "fastapi[standard]" in doc
