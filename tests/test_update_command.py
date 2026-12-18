"""``satsgate update``: detection, argv, files, phase 2, JSON and human text. No network and no real installs."""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from satsgate import invocation
from satsgate.ui import Ui, strip_ansi
from satsgate.update import (
    Install,
    _invoke,
    commit_files,
    detect_install,
    finish_payload,
    package_manager_argv,
    pip_argv,
    plan_files,
    run,
    uv_pip_argv,
)
from satsgate import update_notice as net

pytestmark = pytest.mark.filterwarnings("ignore")

_NOW = datetime(2026, 12, 13, 20, 15, tzinfo=timezone.utc)
_LATEST = {"satsgate": "0.16.0", "satsgate-sdk": "0.11.2", "satsgate-proxy": "0.21.2", "satsgate-mcp": "0.15.2"}
_OLD = {"satsgate": "0.15.1", "satsgate-sdk": "0.11.2", "satsgate-proxy": "0.21.1"}
_PYTHON = "/home/ana/venvs/shop/bin/python"
_PREFIX = "/home/ana/venvs/shop"
_BANNED = ("--refresh", "--break-system-packages", "--index-url", "--extra-index-url", "--user", "--pre", "eager")


@pytest.fixture
def style():
    previous = invocation.style()
    yield invocation.set_style
    invocation.set_style(previous)


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("satsgate.update.local_proxy_running", lambda root: False)
    return tmp_path


class Fetch:
    """Scripted PyPI and GHCR. ``ghcr`` is 200, 404, or 500."""

    def __init__(self, *, ghcr: int = 200, status: int = 200, body: bytes | None = None, latest: dict | None = None, error: str | None = None, headers: dict | None = None, requires_dist: list[str] | None = None) -> None:
        self.ghcr = ghcr
        self.status = status
        self.body = body
        self.latest = latest or _LATEST
        self.error = error
        self.headers = headers or {"ETag": '"abc"'}
        # The fictional satsgate 0.16.0 on PyPI accepts proxy 0.21.x. Without this, the
        # installed 0.17.0 pin (>=0.21.3) would hide that upgrade.
        self.requires_dist = (
            ["satsgate-sdk>=0.11.2,<0.12", "satsgate-proxy>=0.21.1,<0.22"]
            if requires_dist is None
            else requires_dist
        )
        self.urls: list[str] = []

    def __call__(self, request, timeout):
        url = request.full_url
        self.urls.append(url)
        if self.error:
            return net.HttpResult(None, {}, b"", self.error)
        if "ghcr.io/token" in url:
            return net.HttpResult(200, {}, json.dumps({"token": "token"}).encode())
        if "ghcr.io/v2/" in url:
            return net.HttpResult(self.ghcr, {}, b"")
        if self.body is not None:
            return net.HttpResult(self.status, self.headers, self.body)
        name = url.split("/pypi/")[1].split("/")[0]
        version = self.latest[name]
        info: dict = {"version": version, "requires_python": ">=3.10", "yanked": False}
        if name == "satsgate" and self.requires_dist is not None:
            info["requires_dist"] = self.requires_dist
        payload = {
            "info": info,
            "releases": {version: [{"yanked": False}], "0.9.2": [{"yanked": False}]},
        }
        return net.HttpResult(self.status, self.headers, json.dumps(payload).encode())


class Runner:
    def __init__(self, script: str = "ok", *, finish_files: list | None = None, version_text: str | None = None, check_text: str = "No broken requirements found.\n") -> None:
        self.script = script
        self.finish_files = finish_files if finish_files is not None else []
        self.version_text = version_text or "satsgate 0.16.0\nsatsgate-sdk 0.11.2\nsatsgate-proxy 0.21.2\n"
        self.check_text = check_text
        self.calls: list[list[str]] = []
        self.envs: list[dict] = []

    def __call__(self, argv, timeout, env):
        argv = list(argv)
        self.calls.append(argv)
        self.envs.append(dict(env))
        if self.script == "conflict" and "--dry-run" in argv:
            return CompletedProcess(argv, 1, "", "ResolutionImpossible: httpx")
        if self.script == "no-dry-run" and "--dry-run" in argv:
            return CompletedProcess(argv, 2, "", "no such option: --dry-run")
        if self.script == "managed":
            return CompletedProcess(argv, 1, "", "externally-managed-environment")
        if self.script == "denied":
            return CompletedProcess(argv, 1, "", "Permission denied: site-packages")
        if self.script == "nothing" and "upgrade" in argv:
            return CompletedProcess(argv, 0, "Nothing to upgrade\n", "")
        if self.script == "pip-fail" and "install" in argv and "--dry-run" not in argv:
            return CompletedProcess(argv, 1, "", "ERROR: Could not find a version that satisfies satsgate==0.16.0\nline2")
        if "--finish" in argv:
            if self.script == "finish-fail":
                return CompletedProcess(argv, 1, "not json", "boom")
            body = {
                "finish_protocol": 1,
                "ok": True,
                "files": self.finish_files,
                "verified_version": "0.16.0",
                "warnings": [],
                "error": None,
            }
            return CompletedProcess(argv, 0, json.dumps(body), "")
        if "--version" in argv:
            return CompletedProcess(argv, 0, self.version_text, "")
        if "check" in argv and "install" not in argv:
            return CompletedProcess(argv, 0, self.check_text, "")
        return CompletedProcess(argv, 0, "", "")


def _args(**over) -> argparse.Namespace:
    base = dict(check=False, dry_run=False, yes=False, json=False, no_files=False, finish=False)
    base.update(over)
    return argparse.Namespace(**base)


def _install(method="pip", **over) -> Install:
    base = dict(method=method, python=_PYTHON, can_self_update=True, prefix=_PREFIX, platform="linux", uv="/usr/bin/uv", pipx="/usr/bin/pipx")
    base.update(over)
    return Install(**base)


def _go(root, runner, fetch, install, versions, args, *, stdin: str = "y\n", tty: bool = False, environ=None):
    out, err = StringIO(), StringIO()
    stream = StringIO(stdin)

    class _In(StringIO):
        def isatty(self) -> bool:
            return tty

    if tty:
        stream = _In(stdin)
    code = run(
        args,
        stdout=out,
        stderr=err,
        stdin=stream,
        runner=runner,
        fetch=fetch,
        install=install,
        versions=versions,
        now=lambda: _NOW,
        root=root,
        environ=environ,
    )
    return code, out.getvalue(), err.getvalue()


def _order(text: str, lines: list[str]) -> None:
    cursor = 0
    for line in lines:
        found = text.find(line, cursor)
        assert found >= 0, line + "\n---\n" + text
        cursor = found + len(line)


def _no_banned(calls: list[list[str]]) -> None:
    for argv in calls:
        for flag in _BANNED:
            assert flag not in argv
        if "pip" in argv and "uv" in argv[0]:
            assert "-U" not in argv and "--upgrade" not in argv


class _Dist:
    def __init__(self, payload: str | None) -> None:
        self.payload = payload

    def read_text(self, name: str) -> str | None:
        return self.payload if name == "direct_url.json" else None


def _distribution(payload: str | None):
    def distribution(name: str) -> _Dist:
        if payload is None:
            raise import_error()
        return _Dist(payload)

    return distribution


def import_error():
    import importlib.metadata

    raise importlib.metadata.PackageNotFoundError("satsgate")


def _detect(tmp_path: Path, monkeypatch, *, pip: bool = False, **kwargs):
    monkeypatch.setattr("satsgate.update.importlib.util.find_spec", lambda name: object() if pip else None)
    defaults = dict(
        prefix=str(tmp_path / "prefix"),
        base_prefix=str(tmp_path / "base"),
        executable="/usr/bin/python",
        platform="linux",
        environ={},
        which=lambda name: None,
        distribution=_distribution(None),
    )
    defaults.update(kwargs)
    return detect_install(**defaults)


# --- 1. detection -----------------------------------------------------------


def test_detect_editable(tmp_path, monkeypatch) -> None:
    payload = json.dumps({"url": "file:///home/ana/src/satsgate/cli", "dir_info": {"editable": True}})
    found = _detect(tmp_path, monkeypatch, distribution=_distribution(payload))
    assert found.method == "editable" and found.block == "editable_install"
    assert found.can_self_update is False
    assert found.editable_path == "/home/ana/src/satsgate/cli"


def test_detect_editable_file_url_directory(tmp_path, monkeypatch) -> None:
    folder = tmp_path / "src"
    folder.mkdir()
    payload = json.dumps({"url": folder.as_uri(), "dir_info": {}})
    found = _detect(tmp_path, monkeypatch, distribution=_distribution(payload))
    assert found.method == "editable"


def test_detect_uvx_and_missing_uv(tmp_path, monkeypatch) -> None:
    prefix = tmp_path / "uv" / "archive-v0" / "env"
    prefix.mkdir(parents=True)
    found = _detect(tmp_path, monkeypatch, prefix=str(prefix), environ={"UV": "/opt/uv"})
    assert found.method == "uvx" and found.uv == "/opt/uv" and found.block is None
    missing = _detect(tmp_path, monkeypatch, prefix=str(prefix), environ={})
    assert missing.method == "uvx" and missing.block == "unsupported_install"


def test_detect_uv_tool(tmp_path, monkeypatch) -> None:
    prefix = tmp_path / "tool"
    prefix.mkdir()
    (prefix / "uv-receipt.toml").write_text("exclude-newer = '2020-01-01'\n", encoding="utf-8")
    found = _detect(tmp_path, monkeypatch, prefix=str(prefix), which=lambda name: "/opt/uv" if name == "uv" else None)
    assert found.method == "uv_tool" and found.block is None


def test_detect_pipx_ignores_installer_uv(tmp_path, monkeypatch) -> None:
    prefix = tmp_path / "pipx"
    prefix.mkdir()
    (prefix / "pipx_metadata.json").write_text("{}\n", encoding="utf-8")
    found = _detect(
        tmp_path,
        monkeypatch,
        prefix=str(prefix),
        environ={"INSTALLER": "uv"},
        which=lambda name: "/opt/pipx" if name == "pipx" else None,
    )
    assert found.method == "pipx" and found.pipx == "/opt/pipx"


def test_detect_system_and_venv_with_the_base_marker(tmp_path, monkeypatch) -> None:
    stdlib = tmp_path / "stdlib"
    stdlib.mkdir()
    (stdlib / "EXTERNALLY-MANAGED").write_text("\n", encoding="utf-8")
    monkeypatch.setattr("satsgate.update.sysconfig.get_path", lambda key: str(stdlib))
    base = str(tmp_path / "base")
    system = _detect(tmp_path, monkeypatch, prefix=base, base_prefix=base)
    assert system.method == "system" and system.block == "externally_managed"
    venv = _detect(tmp_path, monkeypatch, prefix=str(tmp_path / "venv"), base_prefix=base)
    assert venv.method != "system"


def test_detect_pip_uv_pip_and_unsupported(tmp_path, monkeypatch) -> None:
    pip = _detect(tmp_path, monkeypatch, pip=True)
    assert pip.method == "pip" and pip.can_self_update is True
    uv = _detect(tmp_path, monkeypatch, which=lambda name: "/opt/uv" if name == "uv" else None)
    assert uv.method == "uv_pip" and uv.uv == "/opt/uv"
    missing = _detect(tmp_path, monkeypatch, which=lambda name: None)
    assert missing.method == "unsupported" and missing.block == "unsupported_install"


def test_detect_windows_exe_blocks_pip_uv_tool_and_pipx_but_not_uvx(tmp_path, monkeypatch, style) -> None:
    style("script")
    pip = _detect(tmp_path, monkeypatch, platform="win32", pip=True)
    assert pip.method == "pip" and pip.block == "windows_exe_in_use" and pip.can_self_update is False
    prefix = tmp_path / "tool"
    prefix.mkdir()
    (prefix / "uv-receipt.toml").write_text("\n", encoding="utf-8")
    tool = _detect(tmp_path, monkeypatch, prefix=str(prefix), platform="win32", which=lambda name: "/uv")
    assert tool.method == "uv_tool" and tool.block == "windows_exe_in_use"
    px = tmp_path / "pipx"
    px.mkdir()
    (px / "pipx_metadata.json").write_text("{}\n", encoding="utf-8")
    pipx = _detect(tmp_path, monkeypatch, prefix=str(px), platform="win32", which=lambda name: "/pipx" if name == "pipx" else None)
    assert pipx.method == "pipx" and pipx.block == "windows_exe_in_use"
    uvx_prefix = tmp_path / "archive-v0" / "env"
    uvx_prefix.mkdir(parents=True)
    uvx = _detect(tmp_path, monkeypatch, prefix=str(uvx_prefix), platform="win32", environ={"UV": "/uv"})
    assert uvx.method == "uvx" and uvx.block is None


# --- 2. argv -----------------------------------------------------------------


def test_argv_pins_satsgate_and_names_mcp_only_when_installed() -> None:
    without = pip_argv(_PYTHON, "0.16.0", _OLD)
    assert without == [
        _PYTHON, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check",
        "satsgate==0.16.0", "satsgate-sdk", "satsgate-proxy",
    ]
    with_mcp = pip_argv(_PYTHON, "0.16.0", {**_OLD, "satsgate-mcp": "0.15.1"})
    assert with_mcp[-1] == "satsgate-mcp"
    uv = uv_pip_argv("/opt/uv", _PYTHON, "0.16.0", {**_OLD, "satsgate-mcp": "0.15.1"})
    assert uv[:6] == ["/opt/uv", "pip", "install", "--python", _PYTHON, "satsgate==0.16.0"]
    assert "--upgrade-package" in uv and "-U" not in uv and "--upgrade" not in uv
    assert uv[uv.index("satsgate-mcp") + 1 :].count("--upgrade-package") >= 1
    _no_banned([without, with_mcp, uv])


def test_each_method_runs_its_exact_argv(isolated, style) -> None:
    style("module")
    root = isolated / "proj"
    root.mkdir()
    versions = dict(_OLD)
    cases = {
        "pip": _install("pip"),
        "uv_pip": _install("uv_pip"),
        "uv_tool": _install("uv_tool"),
        "pipx": _install("pipx"),
        "uvx": _install("uvx"),
    }
    for method, install in cases.items():
        runner = Runner()
        code, out, _err = _go(root, runner, Fetch(), install, versions, _args(yes=True, json=True, no_files=True))
        assert code == 0, out
        _no_banned(runner.calls)
        flat = [" ".join(argv) for argv in runner.calls]
        if method == "pip":
            assert any("satsgate==0.16.0" in text and "--upgrade" in text and "--dry-run" not in text for text in flat)
            assert not any("satsgate-mcp" in text for text in flat)
        if method == "uv_pip":
            install_call = next(argv for argv in runner.calls if "install" in argv and "--dry-run" not in argv)
            assert "--upgrade-package" in install_call and "-U" not in install_call and "--upgrade" not in install_call
        if method == "uv_tool":
            assert ["/usr/bin/uv", "tool", "upgrade", "satsgate"] in runner.calls
        if method == "pipx":
            assert ["/usr/bin/pipx", "install", "--force", "satsgate==0.16.0"] in runner.calls
        if method == "uvx":
            assert [
                "/usr/bin/uv", "tool", "run", "satsgate@latest", "update", "--finish", "--json",
                "--no-files", "--stamp", "20261213T201500Z",
            ] in runner.calls
            assert ["/usr/bin/uv", "tool", "run", "satsgate-proxy@latest", "--help"] in runner.calls
            assert all("--refresh" not in argv for argv in runner.calls)
        assert all(env.get("PIP_DISABLE_PIP_VERSION_CHECK") == "1" for env in runner.envs)


def test_mcp_is_named_only_when_it_is_installed(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    versions = {**_OLD, "satsgate-mcp": "0.15.1"}
    runner = Runner()
    fetch = Fetch(latest={**_LATEST, "satsgate-mcp": "0.15.2"})
    code, out, _err = _go(root, runner, fetch, _install(), versions, _args(yes=True, json=True, no_files=True))
    assert code == 0, out
    install_call = next(argv for argv in runner.calls if "install" in argv and "--dry-run" not in argv)
    assert "satsgate-mcp" in install_call


# --- 3 and 4. dry run and pip failures --------------------------------------


def test_resolution_impossible_does_not_install(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    runner = Runner("conflict")
    code, out, _err = _go(root, runner, Fetch(), _install(), _OLD, _args(yes=True, json=True, no_files=True))
    body = json.loads(out)
    assert code == 1 and body["error"]["code"] == "resolver_conflict"
    assert body["status"] == "error" and body["files"] == []
    assert "Nothing was changed." in body["error"]["message"]
    assert not any("install" in argv and "--dry-run" not in argv for argv in runner.calls)


def test_old_pip_without_dry_run_still_installs(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    runner = Runner("no-dry-run")
    code, out, _err = _go(root, runner, Fetch(), _install(), _OLD, _args(yes=True, json=True, no_files=True))
    assert code == 0, out
    assert any("install" in argv and "--dry-run" not in argv for argv in runner.calls)


def test_externally_managed_output_and_permission_denied(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    managed = Runner("managed")
    code, out, _err = _go(root, managed, Fetch(), _install(), _OLD, _args(yes=True, json=True, no_files=True))
    body = json.loads(out)
    assert code == 3 and body["error"]["code"] == "externally_managed"
    assert body["install"]["method"] == "pip"
    denied = Runner("denied")
    code, out, _err = _go(root, denied, Fetch(), _install(), _OLD, _args(yes=True, json=True, no_files=True))
    body = json.loads(out)
    assert code == 3 and body["error"]["code"] == "permission_denied"
    assert ".venv/bin/python" in body["error"]["fix"]


def test_uv_tool_nothing_to_upgrade_is_manual(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    runner = Runner("nothing")
    code, out, _err = _go(root, runner, Fetch(), _install("uv_tool"), _OLD, _args(yes=True, json=True, no_files=True))
    body = json.loads(out)
    assert code == 3 and body["status"] == "manual" and body["error"]["code"] == "unsupported_install"
    assert body["error"]["fix"] == "uv tool install --force satsgate"


# --- 5. files ----------------------------------------------------------------


def _compose(tag: str) -> str:
    return (
        f"# The image is public on GHCR: ghcr.io/mike-io-hash/satsgate-proxy:{tag}\n"
        "services:\n"
        f"    image: ghcr.io/mike-io-hash/satsgate-proxy:{tag}\n"
    )


def test_compose_both_lines_match_render_compose(tmp_path, monkeypatch) -> None:
    pytest.importorskip("httpx")
    pytest.importorskip("yaml")
    pytest.importorskip("starlette")
    from satsgate import init as init_mod

    monkeypatch.setattr(init_mod, "proxy_version", "0.21.0")
    old = init_mod.render_compose(Path("satsgate-proxy.yaml"), tmp_path)
    (tmp_path / "docker-compose.satsgate.yml").write_text(old, encoding="utf-8")
    monkeypatch.setattr(init_mod, "proxy_version", "0.21.2")
    new = init_mod.render_compose(Path("satsgate-proxy.yaml"), tmp_path)
    planned = plan_files(tmp_path, cli_version="0.16.0", proxy_version="0.21.2", fetch=Fetch())
    commit_files(tmp_path, planned, "20261213T201500Z")
    assert (tmp_path / "docker-compose.satsgate.yml").read_text(encoding="utf-8") == new


def test_fly_quotes_cloudflare_marker_crlf_mode_and_idempotent(tmp_path) -> None:
    compose = _compose("0.21.1").replace("\n", "\r\n").encode()
    path = tmp_path / "docker-compose.satsgate.yml"
    path.write_bytes(compose)
    os.chmod(path, 0o640)
    (tmp_path / "fly.toml").write_text("image = 'ghcr.io/mike-io-hash/satsgate-proxy:0.21.1'\n", encoding="utf-8")
    pyproject = (
        '# pyproject.toml written by `satsgate init --target cloudflare`.\n'
        "dependencies = [\n"
        '    "satsgate==0.15.1",\n'
        "]\n"
    )
    (tmp_path / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    planned = plan_files(tmp_path, cli_version="0.16.0", proxy_version="0.21.2", fetch=Fetch())
    commit_files(tmp_path, planned, "20261213T201500Z")
    assert b"\r\n" in path.read_bytes()
    assert b"0.21.2" in path.read_bytes() and b"0.21.1" not in path.read_bytes()
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert (tmp_path / "fly.toml").read_text(encoding="utf-8") == "image = 'ghcr.io/mike-io-hash/satsgate-proxy:0.21.2'\n"
    assert '"satsgate==0.16.0",' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    backup = tmp_path / ".satsgate" / "backups" / "update-20261213T201500Z" / "docker-compose.satsgate.yml"
    assert backup.read_bytes() == compose
    assert (tmp_path / ".satsgate" / ".gitignore").read_text(encoding="utf-8") == "*\n"
    for folder in (tmp_path / ".satsgate", tmp_path / ".satsgate" / "backups", backup.parent):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    again = plan_files(tmp_path, cli_version="0.16.0", proxy_version="0.21.2", fetch=Fetch())
    assert {item["action"] for item in again} == {"none"}


def test_fly_double_quotes_and_pyproject_without_marker_is_untouched(tmp_path) -> None:
    (tmp_path / "fly.toml").write_text('image = "ghcr.io/mike-io-hash/satsgate-proxy:0.21.1"\n', encoding="utf-8")
    original = '[project]\ndependencies = ["satsgate==0.15.1"]\n'
    (tmp_path / "pyproject.toml").write_text(original, encoding="utf-8")
    planned = plan_files(tmp_path, cli_version="0.16.0", proxy_version="0.21.2", fetch=Fetch())
    commit_files(tmp_path, planned, "20261213T201500Z")
    assert (tmp_path / "fly.toml").read_text(encoding="utf-8").startswith('image = "ghcr.io/mike-io-hash/satsgate-proxy:0.21.2"')
    assert (tmp_path / "pyproject.toml").read_text(encoding="utf-8") == original
    assert all(item["kind"] != "cloudflare" for item in planned)


def test_refuses_symlink_and_does_not_downgrade_or_guess(tmp_path) -> None:
    target = tmp_path / "real.yml"
    target.write_text(_compose("0.21.1"), encoding="utf-8")
    link = tmp_path / "docker-compose.satsgate.yml"
    link.symlink_to(target)
    (tmp_path / "fly.toml").write_text('image = "ghcr.io/mike-io-hash/satsgate-proxy:9.9.9"\n', encoding="utf-8")
    planned = plan_files(tmp_path, cli_version="0.16.0", proxy_version="0.21.2", fetch=Fetch())
    commit_files(tmp_path, planned, "20261213T201500Z")
    by_name = {item["path"]: item for item in planned}
    assert by_name["docker-compose.satsgate.yml"]["action"] == "manual"
    assert by_name["docker-compose.satsgate.yml"]["warning"] == "symlink_refused"
    assert target.read_text(encoding="utf-8") == _compose("0.21.1")
    assert by_name["fly.toml"]["action"] == "manual"
    assert "9.9.9" in (tmp_path / "fly.toml").read_text(encoding="utf-8")
    for bad in (
        "    image: ghcr.io/mike-io-hash/satsgate-proxy:latest\n",
        "    image: ghcr.io/mike-io-hash/satsgate-proxy:0.21.1@sha256:abc\n",
        "    image: ghcr.io/mike-io-hash/satsgate-proxy:0.21.1\n    image: ghcr.io/mike-io-hash/satsgate-proxy:0.21.1\n",
    ):
        (tmp_path / "docker-compose.satsgate.yml").unlink()
        (tmp_path / "docker-compose.satsgate.yml").write_text(bad, encoding="utf-8")
        again = plan_files(tmp_path, cli_version="0.16.0", proxy_version="0.21.2", fetch=Fetch())
        compose = next(item for item in again if item["path"] == "docker-compose.satsgate.yml")
        assert compose["action"] == "manual" and compose["warning"] == "file_not_recognized"
        assert (tmp_path / "docker-compose.satsgate.yml").read_text(encoding="utf-8") == bad
    foreign = "    image: ghcr.io/other/satsgate-proxy:0.21.1\n"
    (tmp_path / "docker-compose.satsgate.yml").write_text(foreign, encoding="utf-8")
    skipped = plan_files(tmp_path, cli_version="0.16.0", proxy_version="0.21.2", fetch=Fetch())
    assert all(item["path"] != "docker-compose.satsgate.yml" for item in skipped)
    assert (tmp_path / "docker-compose.satsgate.yml").read_text(encoding="utf-8") == foreign


def test_ghcr_404_and_error_do_not_edit(tmp_path) -> None:
    (tmp_path / "docker-compose.satsgate.yml").write_text(_compose("0.21.1"), encoding="utf-8")
    (tmp_path / "fly.toml").write_text('image = "ghcr.io/mike-io-hash/satsgate-proxy:0.21.1"\n', encoding="utf-8")
    waiting = plan_files(tmp_path, cli_version="0.16.0", proxy_version="0.21.2", fetch=Fetch(ghcr=404))
    assert {item["action"] for item in waiting} == {"waiting_for_image"}
    assert {item["warning"] for item in waiting} == {"image_not_published_yet"}
    assert "0.21.1" in (tmp_path / "docker-compose.satsgate.yml").read_text(encoding="utf-8")
    unknown = plan_files(tmp_path, cli_version="0.16.0", proxy_version="0.21.2", fetch=Fetch(ghcr=500))
    assert {item["warning"] for item in unknown} == {"image_check_failed"}
    assert "0.21.1" in (tmp_path / "fly.toml").read_text(encoding="utf-8")


def test_secret_files_are_never_opened(tmp_path, monkeypatch) -> None:
    (tmp_path / "docker-compose.satsgate.yml").write_text(_compose("0.21.1"), encoding="utf-8")
    (tmp_path / ".env").write_text("SATSGATE_API_KEY=sgr_secret\n", encoding="utf-8")
    (tmp_path / ".satsgate").mkdir()
    (tmp_path / ".satsgate" / "account.env").write_text("SATSGATE_ACCOUNT_KEY=sg_secret\n", encoding="utf-8")
    (tmp_path / "satsgate-proxy.yaml").write_text("core:\n  api_key_env: SATSGATE_API_KEY\n", encoding="utf-8")
    real_open = open
    real_read = Path.read_text

    def guarded_open(file, *args, **kwargs):
        name = Path(file).name if isinstance(file, (str, Path)) else ""
        if name in {".env", "account.env", "satsgate-proxy.yaml"}:
            raise AssertionError(f"opened {name}")
        return real_open(file, *args, **kwargs)

    def guarded_read(self, *args, **kwargs):
        if self.name in {".env", "account.env", "satsgate-proxy.yaml"}:
            raise AssertionError(f"read {self.name}")
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr("builtins.open", guarded_open)
    monkeypatch.setattr(Path, "read_text", guarded_read)
    planned = plan_files(tmp_path, cli_version="0.16.0", proxy_version="0.21.2", fetch=Fetch())
    commit_files(tmp_path, planned, "20261213T201500Z")
    assert "sgr_secret" in real_read(tmp_path / ".env", encoding="utf-8")


# --- 6 and 7. phase 2 and verify --------------------------------------------


def test_finish_protocol_is_frozen(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    (root / "docker-compose.satsgate.yml").write_text(_compose("0.21.0"), encoding="utf-8")
    out = StringIO()
    code = run(_args(finish=True, json=True), stdout=out, stderr=StringIO(), stdin=StringIO(), fetch=Fetch(latest={"satsgate": "0.16.0", "satsgate-proxy": "0.21.1"}), root=root, now=lambda: _NOW)
    body = json.loads(out.getvalue())
    assert code == 0
    assert list(body) == ["finish_protocol", "ok", "files", "verified_version", "warnings", "error"]
    assert body["finish_protocol"] == 1 and body["ok"] is True and body["error"] is None
    source = Path("cli/src/satsgate/update.py").read_text(encoding="utf-8")
    assert "Frozen" in source and "never remove or rename" in source
    direct = finish_payload(root, no_files=True, fetch=Fetch(), stamp="20261213T201500Z")
    assert list(direct) == ["finish_protocol", "ok", "files", "verified_version", "warnings", "error"]


def test_phase2_subprocess_merges_and_failure_warns(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    files = [{
        "path": "fly.toml", "kind": "fly", "from": "0.21.1", "to": "0.21.2",
        "action": "edited", "backup": ".satsgate/backups/update-20261213T201500Z/fly.toml",
    }]
    runner = Runner(finish_files=files)
    code, out, _err = _go(root, runner, Fetch(), _install(), _OLD, _args(yes=True, json=True))
    body = json.loads(out)
    assert code == 0 and body["status"] == "updated"
    assert body["files"] == files
    assert [argv for argv in runner.calls if "--finish" in argv] == [
        [_PYTHON, "-m", "satsgate", "update", "--finish", "--json", "--stamp", "20261213T201500Z"]
    ]
    failed = Runner("finish-fail")
    code, out, _err = _go(root, failed, Fetch(), _install(), _OLD, _args(yes=True, json=True, no_files=False))
    body = json.loads(out)
    assert code == 0 and body["status"] == "updated"
    assert "files_not_updated" in body["warnings"]
    assert "Run python -m satsgate update again to update the files in this folder." in body["next_steps"] or any(
        "update again to update the files" in step for step in body["next_steps"]
    )


def test_no_package_change_edits_files_in_process(isolated) -> None:
    from satsgate.update import proxy_version as image

    root = isolated / "proj"
    root.mkdir()
    (root / "fly.toml").write_text('image = "ghcr.io/mike-io-hash/satsgate-proxy:0.21.0"\n', encoding="utf-8")
    versions = {"satsgate": "0.16.0", "satsgate-sdk": "0.11.2", "satsgate-proxy": image}
    latest = {"satsgate": "0.16.0", "satsgate-sdk": "0.11.2", "satsgate-proxy": image}
    runner = Runner(version_text=f"satsgate 0.16.0\nsatsgate-sdk 0.11.2\nsatsgate-proxy {image}\n")
    code, out, _err = _go(root, runner, Fetch(latest=latest), _install(), versions, _args(yes=True, json=True))
    body = json.loads(out)
    assert code == 0, out
    assert not any("--finish" in argv for argv in runner.calls)
    assert any(item["action"] == "edited" and item["to"] == image for item in body["files"])
    assert "0.21.0" not in (root / "fly.toml").read_text(encoding="utf-8") or image == "0.21.0"


def test_verify_ignores_other_packages_and_fails_on_a_family_line(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    ok = Runner(check_text="httpx 0.27.0 is happy\n")
    code, out, _err = _go(root, ok, Fetch(), _install(), _OLD, _args(yes=True, json=True, no_files=True))
    body = json.loads(out)
    assert code == 0 and body["verified"] == {"version_command": True, "pip_check": True}
    bad = Runner(check_text="satsgate 0.16.0 has requirement satsgate-sdk>1\n")
    code, out, _err = _go(root, bad, Fetch(), _install(), _OLD, _args(yes=True, json=True, no_files=True))
    body = json.loads(out)
    assert code == 1 and body["error"]["code"] == "verify_failed"
    assert body["rollback"]["packages"] == "python -m pip install satsgate==0.15.1 satsgate-proxy==0.21.1"
    uv = Runner(check_text="satsgate-proxy 0.21.2 requires missing\n")
    code, out, _err = _go(root, uv, Fetch(), _install("uv_pip"), _OLD, _args(yes=True, json=True, no_files=True))
    body = json.loads(out)
    assert "uv pip install --python" in body["rollback"]["packages"]
    tool = Runner(check_text="satsgate 0.16.0 is broken\n", version_text="satsgate 0.16.0\nsatsgate-sdk 0.11.2\nsatsgate-proxy 0.21.2\n")
    code, out, _err = _go(root, tool, Fetch(), _install("uv_tool"), _OLD, _args(yes=True, json=True, no_files=True))
    assert "uv tool install --force satsgate==0.15.1" in json.loads(out)["rollback"]["packages"]
    pipx = Runner(check_text="satsgate-sdk 0.11.2 is broken\n")
    code, out, _err = _go(root, pipx, Fetch(), _install("pipx"), _OLD, _args(yes=True, json=True, no_files=True))
    assert json.loads(out)["rollback"]["packages"] == "pipx install --force satsgate==0.15.1"


# --- 8. JSON -----------------------------------------------------------------


def _files(root: Path) -> None:
    (root / "docker-compose.satsgate.yml").write_text(_compose("0.21.1"), encoding="utf-8")
    (root / "fly.toml").write_text('image = "ghcr.io/mike-io-hash/satsgate-proxy:0.21.1"\n', encoding="utf-8")


def test_check_json_shape_and_key_order(isolated, style) -> None:
    style("module")
    root = isolated / "proj"
    root.mkdir()
    _files(root)
    code, out, err = _go(root, Runner(), Fetch(), _install(), _OLD, _args(check=True, json=True))
    assert err == ""
    body = json.loads(out)
    assert code == 0
    assert list(body) == [
        "schema_version", "ok", "status", "exit_code", "invocation", "install", "packages", "files",
        "update_command", "error", "next_steps", "action_required", "warnings", "menu_command",
    ]
    assert body["status"] == "update_available" and body["ok"] is True
    assert body["invocation"] == "python -m satsgate"
    assert body["update_command"] == "python -m satsgate update --json"
    assert [item["action"] for item in body["packages"]] == ["upgrade", "none", "upgrade"]
    assert [item["action"] for item in body["files"]] == ["edit", "edit"]


def test_applied_json_shape(isolated, style) -> None:
    style("module")
    root = isolated / "proj"
    root.mkdir()
    files = [
        {"path": "docker-compose.satsgate.yml", "kind": "compose", "from": "0.21.1", "to": "0.21.2", "action": "edited", "backup": ".satsgate/backups/update-20261213T201500Z/docker-compose.satsgate.yml"},
        {"path": "fly.toml", "kind": "fly", "from": "0.21.1", "to": "0.21.2", "action": "edited", "backup": ".satsgate/backups/update-20261213T201500Z/fly.toml"},
    ]
    code, out, _err = _go(root, Runner(finish_files=files), Fetch(), _install(), _OLD, _args(yes=True, json=True))
    body = json.loads(out)
    assert code == 0
    assert list(body)[:14] == [
        "schema_version", "ok", "status", "exit_code", "invocation", "install", "packages", "files",
        "verified", "rollback", "error", "next_steps", "action_required", "warnings",
    ]
    assert body["packages"][0] == {"name": "satsgate", "installed": "0.15.1", "now": "0.16.0", "action": "upgraded"}
    assert body["rollback"]["packages"] == "python -m pip install satsgate==0.15.1 satsgate-proxy==0.21.1"
    assert body["next_steps"][0] == "Restart what is running so it loads satsgate-proxy 0.21.2."
    assert body["action_required"][0]["target"] == "docker"


def test_system_and_up_to_date_and_dry_run_and_no_files_json(isolated, style) -> None:
    style("module")
    root = isolated / "proj"
    root.mkdir()
    system = _install("system", can_self_update=False, python="/usr/bin/python3", prefix="/usr", block="externally_managed")
    code, out, _err = _go(root, Runner(), Fetch(), system, {}, _args(json=True))
    body = json.loads(out)
    assert code == 3 and body["status"] == "manual" and body["error"]["code"] == "externally_managed"
    assert body["packages"] == [] and body["files"] == []
    assert "python -m venv .venv && .venv/bin/python -m pip install -U satsgate" == body["error"]["fix"]
    current = {"satsgate": "0.16.0", "satsgate-sdk": "0.11.2", "satsgate-proxy": "0.21.2"}
    code, out, _err = _go(root, Runner(), Fetch(), _install(), current, _args(json=True))
    body = json.loads(out)
    assert code == 0 and body["status"] == "up_to_date" and body["next_steps"] == []
    code, out, _err = _go(root, Runner(), Fetch(), _install(), _OLD, _args(dry_run=True, json=True, no_files=True))
    body = json.loads(out)
    assert code == 0 and body["status"] == "update_available" and body["files"] == []
    assert body["commands"][0][1:5] == ["-m", "pip", "install", "--upgrade"]
    runner = Runner()
    code, out, _err = _go(root, runner, Fetch(), _install(), _OLD, _args(dry_run=True, check=True, json=True, no_files=True))
    assert runner.calls == []
    assert "commands" in json.loads(out)


def test_usage_json_and_upgrade_alias_is_silent(style, isolated, monkeypatch) -> None:
    from satsgate.__main__ import build_parser, run as main_run
    from satsgate.helpcmd import run_help

    style("module")
    out = StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    with pytest.raises(SystemExit) as caught:
        main_run(["update", "--nope", "--json"])
    body = json.loads(out.getvalue())
    assert caught.value.code == 2 and body["error"]["code"] == "invalid_arguments" and body["status"] == "usage"
    help_text = build_parser([]).format_help()
    assert "upgrade" not in help_text and "update" in help_text
    listed = StringIO()
    assert run_help(json_mode=True, stdout=listed, stderr=StringIO()) == 0
    assert "upgrade" not in listed.getvalue()
    names = [item["name"] for item in json.loads(listed.getvalue())["commands"]]
    assert names[-2:] == ["update", "help"]
    seen: dict[str, bool] = {}

    def fake(args, **kwargs):
        seen["check"] = bool(args.check)
        seen["json"] = bool(args.json)
        seen["command"] = True
        return 0

    monkeypatch.setattr("satsgate.__main__.run_update", fake)
    assert main_run(["upgrade", "--check", "--json"]) == 0
    assert seen == {"check": True, "json": True, "command": True}


def test_rate_limit_network_and_python_too_old(isolated, monkeypatch) -> None:
    root = isolated / "proj"
    root.mkdir()
    limited = Fetch(status=429, body=b"", headers={"Retry-After": "12"})
    code, out, _err = _go(root, Runner(), limited, _install(), _OLD, _args(json=True, yes=True))
    body = json.loads(out)
    assert code == 4 and body["error"]["code"] == "rate_limited" and body["error"]["retry_after_seconds"] == 12
    down = Fetch(error="network")
    code, out, _err = _go(root, Runner(), down, _install(), _OLD, _args(json=True, yes=True))
    assert json.loads(out)["error"]["code"] == "network_unreachable"
    monkeypatch.setattr("satsgate.update._version_info", lambda: (3, 9, 0))
    # requires >=3.11
    def fetch(request, timeout):
        url = request.full_url
        if "pypi" not in url:
            return net.HttpResult(200, {}, b"{}")
        name = url.split("/pypi/")[1].split("/")[0]
        version = _LATEST[name]
        payload = {"info": {"version": version, "requires_python": ">=3.11"}, "releases": {version: [{"yanked": False}]}}
        return net.HttpResult(200, {"ETag": "e"}, json.dumps(payload).encode())

    code, out, _err = _go(root, Runner(), fetch, _install(), _OLD, _args(json=True, yes=True))
    body = json.loads(out)
    assert code == 3 and body["error"]["code"] == "python_too_old"
    assert "Python 3.11" in body["error"]["message"] and "3.9.0" in body["error"]["message"]


# --- 9. human ----------------------------------------------------------------


def test_human_plain_mockups(isolated, style) -> None:
    style("module")
    root = isolated / "proj"
    root.mkdir()
    _files(root)
    files = [
        {"path": "docker-compose.satsgate.yml", "kind": "compose", "from": "0.21.1", "to": "0.21.2", "action": "edited", "backup": ".satsgate/backups/update-20261213T201500Z/docker-compose.satsgate.yml"},
        {"path": "fly.toml", "kind": "fly", "from": "0.21.1", "to": "0.21.2", "action": "edited", "backup": ".satsgate/backups/update-20261213T201500Z/fly.toml"},
    ]
    code, out, err = _go(root, Runner(finish_files=files), Fetch(), _install(), _OLD, _args(yes=True), tty=True, stdin="y\n")
    assert code == 0 and "\x1b[" not in out
    _order(out, [
        "Checking PyPI for new versions...",
        "satsgate         0.15.1  ->  0.16.0",
        "satsgate-sdk     0.11.2  (up to date)",
        "satsgate-proxy   0.21.1  ->  0.21.2",
        "docker-compose.satsgate.yml   image 0.21.1  ->  0.21.2",
        "fly.toml                      image 0.21.1  ->  0.21.2",
        "A copy of each goes to .satsgate/backups/update-20261213T201500Z/",
        "Your keys, .env and satsgate-proxy.yaml are not touched.",
        "Installing satsgate 0.16.0 and satsgate-proxy 0.21.2...",
        "Updated docker-compose.satsgate.yml and fly.toml.",
        "Checked: python -m satsgate --version prints satsgate 0.16.0, satsgate-sdk 0.11.2, satsgate-proxy 0.21.2.",
        "Checked: pip check found no broken requirements.",
        "Ready. Satsgate is up to date.",
        "Your files now point to satsgate-proxy 0.21.2. What is running keeps its old version until you restart it:",
        "  Docker:  docker compose -f docker-compose.satsgate.yml pull",
        "           docker compose -f docker-compose.satsgate.yml up -d",
        "  Fly:     fly deploy --ha=false",
        "If something looks wrong: python -m pip install satsgate==0.15.1 satsgate-proxy==0.21.1, and copy the files back from the backup folder.",
    ])
    assert err == ""
    current = {"satsgate": "0.16.0", "satsgate-sdk": "0.11.2", "satsgate-proxy": "0.21.2"}
    empty = isolated / "empty"
    empty.mkdir()
    code, out, _err = _go(empty, Runner(), Fetch(), _install(), current, _args())
    assert "Checked: satsgate 0.16.0, satsgate-sdk 0.11.2 and satsgate-proxy 0.21.2 are the latest." in out
    assert "Ready. Nothing to update." in out
    uvx = _install("uvx")
    code, out, _err = _go(root, Runner(finish_files=[]), Fetch(), uvx, _OLD, _args(yes=True, no_files=True))
    assert "Refreshed the uvx cache for satsgate and satsgate-proxy." in out
    assert "Ready. The next uvx satsgate runs 0.16.0." in out
    assert "If you run the MCP server with uvx, run uvx satsgate-mcp@latest --version once." in out
    editable = _install("editable", can_self_update=False, block="editable_install", editable_path="/home/ana/src/satsgate/cli")
    code, out, _err = _go(root, Runner(), Fetch(), editable, _OLD, _args())
    assert code == 0 or code == 3
    assert "This satsgate is a development install (editable, /home/ana/src/satsgate/cli)." in out
    assert "Nothing was changed." in out
    system = _install("system", can_self_update=False, block="externally_managed", python="/usr/bin/python3", prefix="/usr")
    code, out, _err = _go(root, Runner(), Fetch(), system, {}, _args())
    assert "This Python is managed by your system, so pip will not change it." in out
    assert "python -m venv .venv && .venv/bin/python -m pip install -U satsgate" in out


def test_question_stop_and_confirmation(isolated, style) -> None:
    style("module")
    root = isolated / "proj"
    root.mkdir()
    runner = Runner()
    code, out, err = _go(root, runner, Fetch(), _install(), _OLD, _args(), tty=True, stdin="n\n")
    assert code == 0 and "Stopped. Nothing was changed." in out
    assert "Update everything above? [Y/n]" in err
    assert runner.calls == []
    code, out, err = _go(root, Runner(), Fetch(), _install(), _OLD, _args(), tty=False)
    assert code == 3 and "To update without a question, run: python -m satsgate update --yes" in out
    body_out = StringIO()
    # json never asks
    code, out, err = _go(root, Runner(), Fetch(), _install(), _OLD, _args(json=True), tty=False)
    assert err == "" and json.loads(out)["status"] == "updated"
    style("uvx")
    code, out, err = _go(root, Runner(), Fetch(), _install("uvx"), _OLD, _args(check=True))
    assert "uvx satsgate update" in out
    assert body_out.getvalue() == ""


def test_check_says_nothing_was_changed(isolated, style) -> None:
    style("script")
    root = isolated / "proj"
    root.mkdir()
    code, out, _err = _go(root, Runner(), Fetch(), _install(), _OLD, _args(check=True))
    assert code == 0
    assert "Nothing was changed. To update, run: satsgate update" in out


def test_windows_human_line(isolated, style) -> None:
    style("script")
    root = isolated / "proj"
    root.mkdir()
    windows = _install("pip", platform="win32", block="windows_exe_in_use", can_self_update=False)
    code, out, _err = _go(root, Runner(), Fetch(), windows, _OLD, _args())
    assert code == 3
    assert "On Windows, satsgate.exe cannot replace itself while it runs. Nothing was changed. Run: python -m satsgate update" in out


def test_ui_colors_update_and_install_commands() -> None:
    ui = Ui(color=True)
    whole = [
        "pip install -U satsgate",
        "pip install -U satsgate-sdk",
        "python -m pip install -U satsgate",
        "satsgate update --yes",
        "uvx satsgate@latest --version",
        "uvx satsgate-proxy@latest --help",
        "uvx satsgate-mcp@latest --version",
        "uv tool upgrade satsgate",
        "pipx upgrade satsgate",
    ]
    for text in whole:
        painted = ui.inline(text)
        assert strip_ansi(painted) == text
        assert painted == f"\x1b[1;36m{text}\x1b[0m"
    referral = ui.inline("Then pip install satsgate && python -m satsgate try")
    assert "\x1b[1;36mpip install satsgate\x1b[0m" in referral
    assert "\x1b[1;36mpython -m satsgate try\x1b[0m" in referral
    proxy = ui.inline("pip install satsgate-proxy")
    assert proxy == "pip install satsgate-proxy"


def test_local_proxy_action_and_image_wait_human(isolated, monkeypatch) -> None:
    monkeypatch.setattr("satsgate.update.local_proxy_running", lambda root: True)
    root = isolated / "proj"
    root.mkdir()
    files = [{
        "path": "docker-compose.satsgate.yml", "kind": "compose", "from": "0.21.1", "to": "0.21.2",
        "action": "edited", "backup": ".satsgate/backups/update-20261213T201500Z/docker-compose.satsgate.yml",
    }]
    code, out, _err = _go(root, Runner(finish_files=files), Fetch(), _install(), _OLD, _args(yes=True, json=True))
    body = json.loads(out)
    assert {"reason": "restart_needed", "target": "local_proxy", "command": None} in body["action_required"]
    (root / "docker-compose.satsgate.yml").write_text(_compose("0.21.1"), encoding="utf-8")
    code, out, _err = _go(root, Runner(), Fetch(ghcr=404), _install(), {"satsgate": "0.16.0", "satsgate-sdk": "0.11.2", "satsgate-proxy": "0.21.2"}, _args())
    # packages current, image missing: the human line names the file
    assert "not on GHCR yet" in out
    assert "0.21.1" in (root / "docker-compose.satsgate.yml").read_text(encoding="utf-8")


def test_foreign_fly_toml_is_ignored(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    (root / "fly.toml").write_text('app = "my-shop-api"\n\n[build]\ndockerfile = "Dockerfile"\n', encoding="utf-8")
    current = {"satsgate": "0.16.0", "satsgate-sdk": "0.11.2", "satsgate-proxy": "0.21.2"}
    code, out, _err = _go(root, Runner(), Fetch(), _install(), current, _args(json=True))
    body = json.loads(out)
    assert code == 0 and body["status"] == "up_to_date" and body["exit_code"] == 0 and body["files"] == []
    code, human, _err = _go(root, Runner(), Fetch(), _install(), current, _args())
    assert code == 0 and "fly.toml" not in human and "Ready. Nothing to update." in human


def test_latest_tag_does_not_change_check_exit(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    text = "    image: ghcr.io/mike-io-hash/satsgate-proxy:latest\n"
    (root / "docker-compose.satsgate.yml").write_text(text, encoding="utf-8")
    current = {"satsgate": "0.16.0", "satsgate-sdk": "0.11.2", "satsgate-proxy": "0.21.2"}
    code, out, _err = _go(root, Runner(), Fetch(), _install(), current, _args(json=True))
    body = json.loads(out)
    assert code == 0 and body["ok"] is True and body["status"] == "up_to_date" and body["exit_code"] == 0
    assert body["warnings"] == ["file_not_recognized"]
    assert body["files"][0]["action"] == "manual"
    sentence = "docker-compose.satsgate.yml was not changed: its image line is not the one init writes. To update it, set the tag to 0.21.2."
    assert sentence in body["next_steps"]
    code, checked, _err = _go(root, Runner(), Fetch(), _install(), current, _args(check=True, json=True))
    assert checked and json.loads(checked)["exit_code"] == 0 and code == 0
    code, human, _err = _go(root, Runner(), Fetch(), _install(), current, _args())
    assert "! " + sentence in human or sentence in human
    assert "Ready. Nothing to update." in human
    assert text == (root / "docker-compose.satsgate.yml").read_text(encoding="utf-8")


def test_pipx_force_installs_the_cli_and_the_extra(isolated) -> None:
    plain = package_manager_argv(_install("pipx"), "0.16.1", _OLD)
    assert plain == ["/usr/bin/pipx", "install", "--force", "satsgate==0.16.1"]
    extra = package_manager_argv(_install("pipx"), "0.16.1", {**_OLD, "satsgate-mcp": "0.15.1"})
    assert extra == ["/usr/bin/pipx", "install", "--force", "satsgate[mcp]==0.16.1"]
    root = isolated / "proj"
    root.mkdir()
    runner = Runner(version_text="satsgate 0.16.0\nsatsgate-sdk 0.11.2\nsatsgate-proxy 0.21.2\n")
    fetch = Fetch(latest={**_LATEST, "satsgate-mcp": "0.15.1"})
    code, out, _err = _go(
        root, runner, fetch, _install("pipx"), {**_OLD, "satsgate-mcp": "0.15.1"}, _args(yes=True, json=True, no_files=True)
    )
    assert code == 0, out
    assert ["/usr/bin/pipx", "install", "--force", "satsgate[mcp]==0.16.0"] in runner.calls


def test_a_dependency_left_behind_is_verify_failed(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    stuck = Runner(version_text="satsgate 0.16.0\nsatsgate-sdk 0.11.2\nsatsgate-proxy 0.21.1\n")
    code, out, _err = _go(root, stuck, Fetch(), _install("pipx"), _OLD, _args(yes=True, json=True, no_files=True))
    body = json.loads(out)
    assert code == 1 and body["status"] == "error" and body["error"]["code"] == "verify_failed"
    assert "satsgate-proxy is still 0.21.1, expected 0.21.2" in body["error"]["message"]
    code, human, _err = _go(root, stuck, Fetch(), _install("pipx"), _OLD, _args(yes=True, no_files=True))
    assert "Ready." not in human
    assert "satsgate-proxy is still 0.21.1, expected 0.21.2" in human


def test_proxy_outside_the_new_cli_range_is_not_an_upgrade(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    fetch = Fetch(
        latest={**_LATEST, "satsgate-proxy": "0.22.0"},
        requires_dist=["satsgate-sdk>=0.11.2,<0.12", "satsgate-proxy>=0.21.1,<0.22"],
    )
    code, out, _err = _go(root, Runner(), fetch, _install(), _OLD, _args(check=True, json=True, no_files=True))
    body = json.loads(out)
    assert code == 0
    by_name = {item["name"]: item for item in body["packages"]}
    assert by_name["satsgate"]["action"] == "upgrade"
    assert by_name["satsgate-proxy"]["action"] == "none"
    assert by_name["satsgate-proxy"]["latest"] == "0.22.0"


def test_timeout_and_missing_binary_do_not_crash(isolated) -> None:
    def times_out(argv, timeout, env):
        raise subprocess.TimeoutExpired(argv, timeout, stderr=b"still working")

    proc = _invoke(["tool"], times_out, 1, {})
    assert proc.returncode == 1 and proc.stderr.endswith("\ntimeout") and "still working" in proc.stderr

    def missing(argv, timeout, env):
        raise FileNotFoundError("uv: deleted")

    root = isolated / "proj"
    root.mkdir()
    code, out, _err = _go(root, missing, Fetch(), _install("uv_pip"), _OLD, _args(yes=True, json=True, no_files=True))
    body = json.loads(out)
    assert code == 1 and body["error"]["code"] == "pip_failed"
    assert "Nothing was changed." in body["error"]["message"]


def test_finish_stamp_is_the_backup_the_card_names(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    (root / "fly.toml").write_text('image = "ghcr.io/mike-io-hash/satsgate-proxy:0.21.0"\n', encoding="utf-8")

    class _Stamped(Runner):
        def __call__(self, argv, timeout, env):
            if "--finish" in argv:
                stamp = argv[argv.index("--stamp") + 1]
                self.finish_files = [{
                    "path": "fly.toml",
                    "kind": "fly",
                    "from": "0.21.0",
                    "to": "0.21.1",
                    "action": "edited",
                    "backup": f".satsgate/backups/update-{stamp}/fly.toml",
                }]
            return super().__call__(argv, timeout, env)

    runner = _Stamped(version_text="satsgate 0.16.0\nsatsgate-sdk 0.11.2\nsatsgate-proxy 0.21.2\n")
    code, out, _err = _go(root, runner, Fetch(), _install(), _OLD, _args(yes=True))
    assert code == 0, out
    assert ".satsgate/backups/update-20261213T201500Z/" in out
    finish = next(argv for argv in runner.calls if "--finish" in argv)
    assert finish[finish.index("--stamp") + 1] == "20261213T201500Z"
    direct = isolated / "direct"
    direct.mkdir()
    (direct / "fly.toml").write_text('image = "ghcr.io/mike-io-hash/satsgate-proxy:0.21.0"\n', encoding="utf-8")
    assert run(
        _args(finish=True, stamp="20261213T201500Z"),
        stdout=StringIO(),
        stderr=StringIO(),
        stdin=StringIO(),
        fetch=Fetch(),
        root=direct,
        now=lambda: datetime(2020, 1, 1, tzinfo=timezone.utc),
    ) == 0
    assert (direct / ".satsgate" / "backups" / "update-20261213T201500Z" / "fly.toml").is_file()


def test_image_check_failure_is_one_next_step(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    (root / "docker-compose.satsgate.yml").write_text(_compose("0.21.1"), encoding="utf-8")
    (root / "fly.toml").write_text('image = "ghcr.io/mike-io-hash/satsgate-proxy:0.21.1"\n', encoding="utf-8")
    current = {"satsgate": "0.16.0", "satsgate-sdk": "0.11.2", "satsgate-proxy": "0.21.2"}
    code, out, _err = _go(root, Runner(), Fetch(ghcr=500), _install(), current, _args(check=True, json=True))
    body = json.loads(out)
    sentence = "Could not check the satsgate-proxy 0.21.2 image on GHCR. Run satsgate update again later."
    assert code == 0 and body["exit_code"] == 0
    assert body["next_steps"].count(sentence) == 1


def test_304_keeps_a_wider_proxy_range(isolated, monkeypatch) -> None:
    monkeypatch.setattr(
        "satsgate.update._installed_requires",
        lambda: ["satsgate-sdk>=0.11.2,<0.12", "satsgate-proxy>=0.21.1,<0.22"],
    )
    root = isolated / "proj"
    root.mkdir()
    versions = {"satsgate": "0.16.0", "satsgate-sdk": "0.11.2", "satsgate-proxy": "0.21.2"}
    env = {"XDG_CACHE_HOME": str(isolated / "cache")}
    fetch = Fetch(
        latest={**_LATEST, "satsgate": "0.16.1", "satsgate-proxy": "0.22.0"},
        requires_dist=["satsgate-sdk>=0.11.2,<0.12", "satsgate-proxy>=0.21.1,<0.23"],
    )
    code, out, _err = _go(root, Runner(), fetch, _install(), versions, _args(check=True, json=True, no_files=True), environ=env)
    body = json.loads(out)
    assert code == 0
    assert {item["name"]: item["action"] for item in body["packages"]}["satsgate-proxy"] == "upgrade"

    def not_modified(request, timeout):
        return net.HttpResult(304, {}, b"")

    code, out, _err = _go(root, Runner(), not_modified, _install(), versions, _args(check=True, json=True, no_files=True), environ=env)
    body = json.loads(out)
    assert code == 0
    assert {item["name"]: item["action"] for item in body["packages"]}["satsgate-proxy"] == "upgrade"

    old = isolated / "cache" / "satsgate" / "update-check.json"
    saved = json.loads(old.read_text(encoding="utf-8"))
    del saved["packages"]["satsgate"]["requires_dist"]
    old.write_text(json.dumps(saved), encoding="utf-8")
    code, out, _err = _go(root, Runner(), not_modified, _install(), versions, _args(check=True, json=True, no_files=True), environ=env)
    body = json.loads(out)
    assert code == 0
    assert {item["name"]: item["action"] for item in body["packages"]}["satsgate-proxy"] == "none"


def test_ghcr_failure_is_one_human_line(isolated) -> None:
    root = isolated / "proj"
    root.mkdir()
    (root / "docker-compose.satsgate.yml").write_text(_compose("0.21.1"), encoding="utf-8")
    (root / "fly.toml").write_text('image = "ghcr.io/mike-io-hash/satsgate-proxy:0.21.1"\n', encoding="utf-8")
    current = {"satsgate": "0.16.0", "satsgate-sdk": "0.11.2", "satsgate-proxy": "0.21.2"}
    line = "! Could not check the satsgate-proxy 0.21.2 image on GHCR. Run satsgate update again later."
    code, human, _err = _go(root, Runner(), Fetch(ghcr=500), _install(), current, _args())
    assert code == 0 and human.count(line) == 1
    code, out, _err = _go(root, Runner(), Fetch(ghcr=500), _install(), current, _args(json=True))
    body = json.loads(out)
    assert len(body["files"]) == 2
    assert {item["path"] for item in body["files"]} == {"docker-compose.satsgate.yml", "fly.toml"}
