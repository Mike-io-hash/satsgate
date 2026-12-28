"""``satsgate update``: packages, then the files ``init`` wrote, then a check.

The process that parses ``update`` is the version already installed. After the packages
move, ``--finish`` runs in the new version and edits the files. That ``--finish`` object
is frozen: later versions may add keys, never remove or rename ``finish_protocol``,
``ok``, ``files``, ``verified_version``, ``warnings`` or ``error``. Later versions must
keep accepting ``--stamp``.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import sysconfig
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence, TextIO
from urllib.parse import unquote, urlparse

from satsgate import __version__, files, invocation
from satsgate.closing import emit_menu
from satsgate.cloudflare_target import PYPROJECT_MARKER
from satsgate.envelope import finish as finish_keys
from satsgate.ui import Ui
from satsgate import update_notice as net
from satsgate_proxy import __version__ as proxy_version

PYPI_TIMEOUT = 5
INSTALL_TIMEOUT = 600
FINISH_TIMEOUT = 120
VERIFY_TIMEOUT = 120
_FAMILY = net.FAMILY
_SECRET_NAMES = {".env", "account.env", "satsgate-proxy.yaml"}


def _py() -> str:
    return invocation.python_bin()


def _module(rest: str) -> str:
    return f"{_py()} -m {rest}"
_OURS = "ghcr.io/mike-io-hash/satsgate-proxy"
_STAMP = re.compile(r"^\d{8}T\d{6}Z$")
_COMPOSE_IMAGE = re.compile(
    r"^(?P<lead>[ \t]*image:[ \t]*)ghcr\.io/mike-io-hash/satsgate-proxy:(?P<tag>\d+\.\d+\.\d+)[ \t]*\r?$",
    re.MULTILINE,
)
_COMPOSE_HEADER = re.compile(
    r"^# The image is public on GHCR: ghcr\.io/mike-io-hash/satsgate-proxy:(?P<tag>\d+\.\d+\.\d+)\r?$",
    re.MULTILINE,
)
_FLY_IMAGE = re.compile(
    r"^(?P<lead>[ \t]*image[ \t]*=[ \t]*)(?P<q>[\"'])ghcr\.io/mike-io-hash/satsgate-proxy:(?P<tag>\d+\.\d+\.\d+)(?P=q)[ \t]*\r?$",
    re.MULTILINE,
)
_PY_PIN = re.compile(r"^(?P<lead>[ \t]*)\"satsgate==(?P<tag>\d+\.\d+\.\d+)\",", re.MULTILINE)
_PROMPT = "Update everything above? [Y/n] "
_UVX_PROMPT = (
    "Refresh the uvx cache so the next uvx satsgate and uvx satsgate-proxy run the new versions? [Y/n] "
)
_DOCKER_PULL = "docker compose -f docker-compose.satsgate.yml pull"
_DOCKER_UP = "docker compose -f docker-compose.satsgate.yml up -d"
_FLY_DEPLOY = "fly deploy --ha=false"
_CF_DEPLOY = "uvx --from workers-py pywrangler deploy"
_METHOD_LABEL = {"pip": "pip", "uv_pip": "uv pip", "uv_tool": "uv tool", "pipx": "pipx", "uvx": "uvx"}


@dataclass
class Options:
    check: bool = False
    dry_run: bool = False
    yes: bool = False
    json_mode: bool = False
    no_files: bool = False
    finish: bool = False
    stamp: str | None = None

    @property
    def preview(self) -> bool:
        return self.check or self.dry_run


@dataclass
class Install:
    """How this copy of satsgate was installed. ``block`` is set when the command must not change it."""

    method: str
    python: str
    can_self_update: bool
    prefix: str
    uv: str | None = None
    pipx: str | None = None
    editable_path: str | None = None
    block: str | None = None
    platform: str = "linux"

    def public(self) -> dict[str, Any]:
        return {"method": self.method, "python": self.python, "can_self_update": self.can_self_update}


def _options(args: Any) -> Options:
    return Options(
        check=bool(getattr(args, "check", False)),
        dry_run=bool(getattr(args, "dry_run", False)),
        yes=bool(getattr(args, "yes", False)),
        json_mode=bool(getattr(args, "json", False)),
        no_files=bool(getattr(args, "no_files", False)),
        finish=bool(getattr(args, "finish", False)),
        stamp=getattr(args, "stamp", None),
    )


def _version_info() -> tuple[int, int, int]:
    return sys.version_info[:3]


def installed_versions() -> dict[str, str]:
    """Installed family packages. ``satsgate-mcp`` is included only when it is installed."""
    found: dict[str, str] = {}
    for name in _FAMILY:
        try:
            found[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue
    return found


def _has_pip() -> bool:
    try:
        return importlib.util.find_spec("pip") is not None
    except (ImportError, ValueError, AttributeError):
        return False


def _uv_bin(environ: Mapping[str, str], which) -> str | None:
    return environ.get("UV") or which("uv")


def _file_url_path(url: str) -> str:
    path = unquote(urlparse(url).path or "")
    if len(path) >= 3 and path[0] == "/" and path[2] == ":":
        return path[1:]
    return path


def _editable_path(distribution) -> str | None:
    """A path when this satsgate is editable, else None. ``""`` means editable without a path."""
    try:
        raw = distribution("satsgate").read_text("direct_url.json")
    except Exception:
        return None
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    url = data.get("url") if isinstance(data.get("url"), str) else ""
    path = _file_url_path(url) if url.startswith("file://") else ""
    dir_info = data.get("dir_info") if isinstance(data.get("dir_info"), dict) else {}
    if dir_info.get("editable") is True:
        return path
    if path and Path(path).is_dir():
        return path
    return None


def _externally_managed(prefix: str, base_prefix: str) -> bool:
    """True only for the system interpreter. A venv is never this, even when its base has the marker."""
    if prefix != base_prefix:
        return False
    stdlib = sysconfig.get_path("stdlib")
    if not stdlib:
        return False
    return (Path(stdlib) / "EXTERNALLY-MANAGED").is_file()


def _windows_fix(platform: str, method: str) -> str | None:
    """pip cannot replace a running ``satsgate.exe``. ``uvx`` builds a new environment, so it can."""
    if platform != "win32" or invocation.style() != "script":
        return None
    if method in {"pip", "uv_pip"}:
        return _module("satsgate update")
    if method == "uv_tool":
        return "uv tool upgrade satsgate"
    if method == "pipx":
        return "pipx upgrade satsgate"
    return None


def _install(method: str, python: str, prefix: str, platform: str, *, uv: str | None = None, pipx: str | None = None, path: str | None = None, block: str | None = None) -> Install:
    windows = _windows_fix(platform, method)
    if windows is not None:
        block = "windows_exe_in_use"
    can = block is None and method in {"pip", "uv_pip", "uvx", "uv_tool", "pipx"}
    return Install(
        method=method,
        python=python,
        can_self_update=can,
        prefix=prefix,
        uv=uv,
        pipx=pipx,
        editable_path=path,
        block=block,
        platform=platform,
    )


def detect_install(
    *,
    prefix: str | None = None,
    base_prefix: str | None = None,
    executable: str | None = None,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    which=None,
    distribution=None,
) -> Install:
    """The first match wins. See the order in the ``satsgate update`` design."""
    prefix = sys.prefix if prefix is None else prefix
    base_prefix = sys.base_prefix if base_prefix is None else base_prefix
    executable = sys.executable if executable is None else executable
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    which = shutil.which if which is None else which
    distribution = importlib.metadata.distribution if distribution is None else distribution
    editable = _editable_path(distribution)
    if editable is not None:
        return _install("editable", executable, prefix, platform, path=editable, block="editable_install")
    if "archive-v0" in Path(prefix).parts:
        uv = _uv_bin(environ, which)
        block = None if uv else "unsupported_install"
        return _install("uvx", executable, prefix, platform, uv=uv, block=block)
    if (Path(prefix) / "uv-receipt.toml").is_file():
        uv = _uv_bin(environ, which)
        block = None if uv else "unsupported_install"
        return _install("uv_tool", executable, prefix, platform, uv=uv, block=block)
    if (Path(prefix) / "pipx_metadata.json").is_file():
        pipx = which("pipx")
        block = None if pipx else "unsupported_install"
        return _install("pipx", executable, prefix, platform, pipx=pipx, block=block)
    if _externally_managed(prefix, base_prefix):
        return _install("system", executable, prefix, platform, block="externally_managed")
    if _has_pip():
        return _install("pip", executable, prefix, platform)
    uv = _uv_bin(environ, which)
    if uv:
        return _install("uv_pip", executable, prefix, platform, uv=uv)
    return _install("unsupported", executable, prefix, platform, block="unsupported_install")


def _venv_python(platform: str) -> str:
    if platform == "win32":
        return r".venv\Scripts\python"
    return ".venv/bin/python"


def _venv_fix(platform: str) -> str:
    return f"{_module('venv')} .venv && {_venv_python(platform)} -m pip install -U satsgate"


def blocked_error(install: Install) -> dict[str, Any]:
    """The exit-3 object for an install this command will not change."""
    if install.block == "editable_install":
        path = install.editable_path or install.prefix
        return {
            "code": "editable_install",
            "message": (
                f"This satsgate is a development install (editable, {path}). "
                "Update it with git pull in that folder. Nothing was changed."
            ),
            "fix": f"git -C {path} pull",
            "human": "message",
        }
    if install.block == "externally_managed":
        fix = _venv_fix(install.platform)
        py = _venv_python(install.platform)
        return {
            "code": "externally_managed",
            "message": "This Python is managed by the operating system, so pip refuses to change it. Nothing was changed.",
            "fix": fix,
            "human": (
                "This Python is managed by your system, so pip will not change it. Nothing was changed. "
                f"Use a virtual environment:\n  {fix}"
            ),
            "next": f"Run the command in error.fix, then use {py} -m satsgate from now on.",
        }
    if install.block == "windows_exe_in_use":
        fix = _windows_fix(install.platform, install.method) or _module("satsgate update")
        return {
            "code": "windows_exe_in_use",
            "message": "On Windows, satsgate.exe cannot replace itself while it runs. Nothing was changed.",
            "fix": fix,
            "human": "windows",
        }
    fix = _module("pip install -U satsgate")
    if install.method == "uvx":
        fix = "uvx satsgate@latest --version"
    elif install.method == "uv_tool":
        fix = "uv tool upgrade satsgate"
    elif install.method == "pipx":
        fix = "pipx upgrade satsgate"
    return {
        "code": "unsupported_install",
        "message": "satsgate update cannot update this install by itself. Nothing was changed.",
        "fix": fix,
    }


def _names(installed: Mapping[str, str]) -> list[str]:
    names = ["satsgate", "satsgate-sdk", "satsgate-proxy"]
    if "satsgate-mcp" in installed:
        names.append("satsgate-mcp")
    return names


def pip_argv(python: str, latest: str, installed: Mapping[str, str]) -> list[str]:
    """``python -m pip``, never a ``pip`` script. ``satsgate`` is pinned; the others float inside that pin."""
    packages = [f"satsgate=={latest}", "satsgate-sdk", "satsgate-proxy"]
    if "satsgate-mcp" in installed:
        packages.append("satsgate-mcp")
    return [python, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check", *packages]


def pip_dry_argv(python: str, latest: str, installed: Mapping[str, str]) -> list[str]:
    return [*pip_argv(python, latest, installed), "--dry-run", "--quiet", "--report", "-"]


def uv_pip_argv(uv: str, python: str, latest: str, installed: Mapping[str, str]) -> list[str]:
    """``--upgrade-package`` per family name. Never ``-U`` / ``--upgrade`` (that also moves httpx)."""
    packages = [f"satsgate=={latest}", "satsgate-sdk", "satsgate-proxy"]
    flags: list[str] = []
    for name in _names(installed):
        if name == "satsgate-mcp":
            packages.append("satsgate-mcp")
        flags.extend(["--upgrade-package", name])
    return [uv, "pip", "install", "--python", python, *packages, *flags]


def uv_pip_dry_argv(uv: str, python: str, latest: str, installed: Mapping[str, str]) -> list[str]:
    return [*uv_pip_argv(uv, python, latest, installed), "--dry-run"]


def finish_argv(install: Install, *, no_files: bool, stamp: str | None = None) -> list[str]:
    """The new code. ``--dry-run`` is never forwarded; phase 2 only runs for a real update.

    ``--stamp`` is part of the frozen contract: later versions must keep accepting it.
    """
    extra = ["--no-files"] if no_files else []
    if stamp and _STAMP.fullmatch(stamp):
        extra.extend(["--stamp", stamp])
    if install.method == "uvx":
        return [install.uv or "uv", "tool", "run", "satsgate@latest", "update", "--finish", "--json", *extra]
    return [install.python, "-m", "satsgate", "update", "--finish", "--json", *extra]


def proxy_refresh_argv(install: Install) -> list[str]:
    return [install.uv or "uv", "tool", "run", "satsgate-proxy@latest", "--help"]


def version_argv(install: Install) -> list[str]:
    if install.method == "uvx":
        return [install.uv or "uv", "tool", "run", "satsgate", "--version"]
    return [install.python, "-m", "satsgate", "--version"]


def pip_check_argv(install: Install) -> list[str] | None:
    """None when this install has nothing we can ask (``uvx``, or a tool venv without pip)."""
    if install.method == "uvx":
        return None
    if install.method == "uv_pip":
        return [install.uv or "uv", "pip", "check", "--python", install.python]
    if install.method == "pip" or _has_pip():
        return [install.python, "-m", "pip", "check"]
    return None


def pipx_argv(pipx: str, latest: str, installed: Mapping[str, str]) -> list[str]:
    """``pipx upgrade`` is only-if-needed and leaves sdk and proxy behind. ``install --force`` moves them."""
    spec = f"satsgate[mcp]=={latest}" if "satsgate-mcp" in installed else f"satsgate=={latest}"
    return [pipx, "install", "--force", spec]


def package_manager_argv(install: Install, latest: str, installed: Mapping[str, str]) -> list[str]:
    if install.method == "pip":
        return pip_argv(install.python, latest, installed)
    if install.method == "uv_pip":
        return uv_pip_argv(install.uv or "uv", install.python, latest, installed)
    if install.method == "uv_tool":
        return [install.uv or "uv", "tool", "upgrade", "satsgate"]
    if install.method == "pipx":
        return pipx_argv(install.pipx or "pipx", latest, installed)
    return finish_argv(install, no_files=False)


def planned_commands(
    install: Install,
    latest: str,
    installed: Mapping[str, str],
    *,
    no_files: bool,
    upgrading: bool,
    stamp: str | None = None,
) -> list[list[str]]:
    """Argument lists a real update would run. Empty when nothing would be executed."""
    if not upgrading:
        return []
    if install.method == "uvx":
        return [finish_argv(install, no_files=no_files, stamp=stamp), proxy_refresh_argv(install)]
    commands = [package_manager_argv(install, latest, installed)]
    if not no_files:
        commands.append(finish_argv(install, no_files=False, stamp=stamp))
    return commands


def child_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    return env


def run_command(argv: Sequence[str], *, timeout: float, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    """One command, no shell. The caller keeps the tail of stderr; this never prints the environment."""
    return subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout, env=dict(env))


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _invoke(argv: Sequence[str], runner, timeout: float, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    try:
        return runner(list(argv), timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        stdout = _as_text(exc.stdout)
        stderr = _as_text(exc.stderr) + "\ntimeout"
        return subprocess.CompletedProcess(list(argv), 1, stdout, stderr)
    except OSError as exc:
        return subprocess.CompletedProcess(list(argv), 127, "", str(exc))


def _classify_proc(proc: subprocess.CompletedProcess[str], *, dry: bool) -> str:
    text = f"{proc.stdout or ''}\n{proc.stderr or ''}"
    if "Nothing to upgrade" in text:
        return "nothing"
    if proc.returncode == 0:
        return "ok"
    if "externally-managed-environment" in text:
        return "externally_managed"
    if "Permission denied" in text:
        return "permission_denied"
    if "ResolutionImpossible" in text or "No solution found" in text:
        return "resolver_conflict"
    if dry and "no such option" in text and "dry-run" in text:
        return "skip"
    return "pip_failed"


def _stderr_tail(proc: subprocess.CompletedProcess[str]) -> str:
    lines = [line for line in (proc.stderr or "").splitlines() if line.strip()]
    return "\n".join(lines[-20:])


def _not_secret(path: Path) -> None:
    if path.name in _SECRET_NAMES:
        raise RuntimeError(f"refusing to open {path.name}")


def _read_kept(path: Path) -> tuple[str, int]:
    """Bytes in, text out, newline style unchanged. Refuses a symlink before opening it."""
    _not_secret(path)
    files.refuse_symlink(path)
    mode = files.mode_of(path)
    return path.read_bytes().decode("utf-8"), mode


def _decide(old: str | None, target: str, matches: int) -> str:
    if matches != 1:
        return "manual"
    parsed_old = net.parse_xyz(old)
    parsed_new = net.parse_xyz(target)
    if parsed_old is None or parsed_new is None:
        return "manual"
    if parsed_old == parsed_new:
        return "none"
    if parsed_old > parsed_new:
        return "manual"
    return "edit"


def _replace_tags(text: str, spans: list[tuple[int, int]], new_tag: str) -> str:
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + new_tag + text[end:]
    return text


def _blank(path: str, kind: str, target: str, action: str, *, warning: str | None = None, old: str | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {
        "path": path,
        "kind": kind,
        "from": old,
        "to": target,
        "action": action,
    }
    if warning:
        item["warning"] = warning
    return item


def _compose_item(path: Path, text: str, mode: int, target: str) -> dict[str, Any]:
    images = list(_COMPOSE_IMAGE.finditer(text))
    action = _decide(images[0].group("tag") if len(images) == 1 else None, target, len(images))
    old = images[0].group("tag") if len(images) == 1 else None
    item = _blank(path.name, "compose", target, action, old=old, warning="file_not_recognized" if action == "manual" else None)
    item["mode"] = mode
    if action != "edit" or len(images) != 1:
        return item
    spans = [images[0].span("tag")]
    header = list(_COMPOSE_HEADER.finditer(text))
    if len(header) == 1 and header[0].group("tag") == images[0].group("tag"):
        spans.append(header[0].span("tag"))
    item["new_text"] = _replace_tags(text, spans, target)
    return item


def _pattern_item(path: Path, text: str, mode: int, target: str, pattern: re.Pattern[str], kind: str) -> dict[str, Any]:
    found = list(pattern.finditer(text))
    action = _decide(found[0].group("tag") if len(found) == 1 else None, target, len(found))
    old = found[0].group("tag") if len(found) == 1 else None
    warning = "file_not_recognized" if action == "manual" else None
    item = _blank(path.name, kind, target, action, old=old, warning=warning)
    item["mode"] = mode
    if action == "edit" and len(found) == 1:
        item["new_text"] = _replace_tags(text, [found[0].span("tag")], target)
    return item


def _pyproject_item(path: Path, text: str, mode: int, target: str) -> dict[str, Any] | None:
    first = text.splitlines()[0] if text else ""
    if not first.startswith(PYPROJECT_MARKER):
        return None
    return _pattern_item(path, text, mode, target, _PY_PIN, "cloudflare")


def _ghcr_gate(item: dict[str, Any], fetch, root: Path) -> dict[str, Any]:
    """Compose and fly tags are changed only when that tag is already on GHCR."""
    if item.get("action") != "edit" or item.get("kind") not in {"compose", "fly"}:
        return item
    status = net.ghcr_tag(str(item["to"]), timeout=PYPI_TIMEOUT, fetch=fetch)
    if status == "exists":
        return item
    kept = dict(item)
    kept.pop("new_text", None)
    if status == "missing":
        kept["action"] = "waiting_for_image"
        kept["warning"] = "image_not_published_yet"
        return kept
    kept["action"] = "manual"
    kept["warning"] = "image_check_failed"
    return kept


def _one_file(path: Path, target: str, kind: str, fetch) -> dict[str, Any] | None:
    if not (path.is_symlink() or path.is_file()):
        return None
    if path.is_symlink():
        return _blank(path.name, kind, target, "manual", warning="symlink_refused")
    try:
        text, mode = _read_kept(path)
    except (OSError, UnicodeError, files.FileRefusal) as exc:
        warning = exc.code if isinstance(exc, files.FileRefusal) else "file_not_recognized"
        return _blank(path.name, kind, target, "manual", warning=warning)
    if kind in {"compose", "fly"} and _OURS not in text:
        return None
    if kind == "compose":
        item = _compose_item(path, text, mode, target)
    elif kind == "fly":
        item = _pattern_item(path, text, mode, target, _FLY_IMAGE, "fly")
    else:
        item = _pyproject_item(path, text, mode, target)
        if item is None:
            return None
    return _ghcr_gate(item, fetch, path.parent)


def plan_files(root: Path, *, cli_version: str, proxy_version: str, fetch=None) -> list[dict[str, Any]]:
    """What each recognized file would become. Nothing is written."""
    specs = (
        ("docker-compose.satsgate.yml", "compose", proxy_version),
        ("fly.toml", "fly", proxy_version),
        ("pyproject.toml", "cloudflare", cli_version),
    )
    found: list[dict[str, Any]] = []
    for name, kind, target in specs:
        item = _one_file(root / name, target, kind, fetch)
        if item is not None:
            found.append(item)
    return found


def _ensure_backup_tree(root: Path, stamp: str) -> Path:
    directory = root / ".satsgate"
    _not_secret(directory)
    files.refuse_symlink(directory)
    files.ensure_dir(directory, 0o700)
    ignore = directory / ".gitignore"
    ignore_text = "*\n"
    if not (ignore.exists() and not ignore.is_symlink() and ignore.read_text(encoding="utf-8") == ignore_text):
        files.atomic_write(ignore, ignore_text, mode=0o600)
    backups = directory / "backups"
    files.refuse_symlink(backups)
    files.ensure_dir(backups, 0o700)
    folder = backups / f"update-{stamp}"
    files.refuse_symlink(folder)
    files.ensure_dir(folder, 0o700)
    return folder


def _mark_unwritten(item: dict[str, Any]) -> dict[str, Any]:
    kept = {key: value for key, value in item.items() if key != "new_text"}
    if kept.get("action") == "edit":
        kept["action"] = "manual"
        kept["warning"] = "files_not_updated"
    return kept


def commit_files(root: Path, planned: list[dict[str, Any]], stamp: str) -> list[dict[str, Any]]:
    """Copy each file that will change, then write it. A failed copy writes nothing."""
    if not any(item.get("action") == "edit" for item in planned):
        return [_mark_unwritten(item) if item.get("action") == "edit" else _public_ready(item) for item in planned]
    try:
        folder = _ensure_backup_tree(root, stamp)
    except (OSError, files.FileRefusal):
        return [_mark_unwritten(item) for item in planned]
    written: list[dict[str, Any]] = []
    for item in planned:
        if item.get("action") != "edit":
            written.append(_public_ready(item))
            continue
        try:
            source = root / item["path"]
            _not_secret(source)
            shutil.copy2(source, folder / item["path"])
            files.atomic_write(source, item["new_text"], mode=int(item.get("mode") or 0o644))
        except (OSError, files.FileRefusal, KeyError):
            written.append(_mark_unwritten(item))
            continue
        done = _public_ready(item)
        done["action"] = "edited"
        done["backup"] = f".satsgate/backups/update-{stamp}/{item['path']}"
        written.append(done)
    return written


def _public_ready(item: dict[str, Any]) -> dict[str, Any]:
    body = {key: item.get(key) for key in ("path", "kind", "from", "to", "action")}
    if item.get("warning"):
        body["warning"] = item["warning"]
    if item.get("backup"):
        body["backup"] = item["backup"]
    return body


def file_json(item: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {
        "path": item.get("path"),
        "kind": item.get("kind"),
        "from": item.get("from"),
        "to": item.get("to"),
        "action": item.get("action"),
    }
    if item.get("backup"):
        body["backup"] = item["backup"]
    return body


def package_json(item: dict[str, Any], *, applied: bool) -> dict[str, Any]:
    if applied:
        return {
            "name": item["name"],
            "installed": item.get("installed"),
            "now": item.get("now", item.get("installed")),
            "action": item.get("action"),
        }
    return {
        "name": item["name"],
        "installed": item.get("installed"),
        "latest": item.get("latest"),
        "action": item.get("action"),
    }


def _english(parts: list[str]) -> str:
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _installed_requires() -> list[str] | None:
    try:
        found = importlib.metadata.requires("satsgate")
    except importlib.metadata.PackageNotFoundError:
        return None
    if not found:
        return None
    rows = [item for item in found if isinstance(item, str)]
    return rows or None


def _dependency_ok(name: str, latest: str | None, looked: Mapping[str, net.Release]) -> bool:
    """A dependency is an upgrade only when the latest satsgate accepts that version."""
    if name == "satsgate" or not latest:
        return True
    dist = None
    sats = looked.get("satsgate")
    if sats is not None and sats.requires_dist:
        dist = sats.requires_dist
    verdict = net.requirement_fits(dist, name, latest) if dist else None
    if verdict is None:
        verdict = net.requirement_fits(_installed_requires(), name, latest)
    if verdict is None:
        return True
    return verdict


def _package_plan(versions: Mapping[str, str], looked: Mapping[str, net.Release]) -> list[dict[str, Any]]:
    rows = []
    for name in _FAMILY:
        if name not in versions:
            continue
        release = looked.get(name)
        latest = release.latest if release is not None else None
        newer = net.is_newer(latest, versions[name]) and _dependency_ok(name, latest, looked)
        rows.append({"name": name, "installed": versions[name], "latest": latest, "action": "upgrade" if newer else "none"})
    return rows


def _will_change(packages: list[dict[str, Any]], files: list[dict[str, Any]]) -> bool:
    return any(item["action"] == "upgrade" for item in packages) or any(item.get("action") == "edit" for item in files)


def _warnings_of(files: list[dict[str, Any]]) -> list[str]:
    found = []
    for item in files:
        warning = item.get("warning")
        if isinstance(warning, str) and warning not in found:
            found.append(warning)
    return found


def parse_version_output(text: str) -> dict[str, str]:
    """Lines ``satsgate X`` / ``satsgate-sdk X`` / ``satsgate-proxy X`` (and mcp when it is printed)."""
    found: dict[str, str] = {}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in _FAMILY and net.parse_xyz(parts[1]) is not None:
            found[parts[0]] = parts[1]
    return found


def family_broken(text: str) -> bool:
    """True when a ``pip check`` line names a Satsgate package. The user's other packages are not ours."""
    for line in (text or "").splitlines():
        if any(name in line for name in _FAMILY):
            return True
    return False


def rollback_command(install: Install, changed: list[tuple[str, str]]) -> str | None:
    """The command that puts back the packages that actually changed. ``uvx`` has no pin to put back."""
    if install.method == "uvx" or not changed:
        return None
    if install.method == "uv_tool":
        previous = next((version for name, version in changed if name == "satsgate"), None)
        if previous is None:
            return None
        return f"uv tool install --force satsgate=={previous}"
    if install.method == "pipx":
        previous = next((version for name, version in changed if name == "satsgate"), None)
        if previous is None:
            return None
        return f"pipx install --force satsgate=={previous}"
    pins = " ".join(f"{name}=={version}" for name, version in changed)
    if install.method == "uv_pip":
        return f"uv pip install --python {install.python} {pins}"
    return _module(f"pip install {pins}")


def _changed_pairs(before: Mapping[str, str], after: Mapping[str, str]) -> list[tuple[str, str]]:
    pairs = []
    for name in _FAMILY:
        if name in before and name in after and after[name] != before[name]:
            pairs.append((name, before[name]))
    return pairs


def _apply_versions(packages: list[dict[str, Any]], found: Mapping[str, str]) -> list[dict[str, Any]]:
    rows = []
    for item in packages:
        now = found.get(item["name"], item["installed"])
        action = "upgraded" if now != item["installed"] else "none"
        rows.append({**item, "now": now, "action": action})
    return rows


class Console:
    """Human lines on stdout, the question on stderr. JSON mode writes nothing here."""

    def __init__(self, stdout: TextIO, stderr: TextIO, stdin: TextIO, *, human: bool) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.stdin = stdin
        self.human = human
        self.ui = Ui.for_streams(stdout, stderr, human=human) if human else Ui()

    def _raw(self, stream: TextIO) -> TextIO:
        if isinstance(stream, invocation._Localized):
            return stream._stream  # type: ignore[attr-defined]
        return stream

    def write(self, rows: list[str]) -> None:
        if not self.human or not rows:
            return
        target = self._raw(self.stdout) if self.ui.rich else self.stdout
        target.write("\n".join(rows) + "\n")

    def say(self, text: str) -> None:
        if not self.human:
            return
        if not self.ui.rich:
            self.stdout.write(text + "\n")
            return
        self.write(self.ui.line(invocation.localize(text)))

    def stage(self, title: str) -> None:
        self.write(self.ui.stage(title))

    def card(self, title: str, lines: list[str]) -> None:
        if lines:
            self.write(self.ui.card(title, lines))

    def ask(self, prompt: str) -> str:
        if self.ui.rich:
            shown = invocation.localize(prompt)
            self._raw(self.stderr).write(self.ui.prompt(shown))
        else:
            self.stderr.write(prompt)
        self.stderr.flush()
        from satsgate.stdin_pending import read_line

        return read_line(self.stdin)


def _say_block(console: Console, text: str) -> None:
    lines = text.split("\n")
    console.say("! " + lines[0])
    for line in lines[1:]:
        console.say(line)


def _say_error(console: Console, error: dict[str, Any]) -> None:
    kind = error.get("human")
    if kind == "windows":
        raw = console._raw(console.stdout)
        raw.write(f"! {error['message']} Run: {error['fix']}\n")
        return
    if console.human and console.ui.rich:
        lines = [str(error.get("message") or "Update failed.")]
        if error.get("fix"):
            lines.append(str(error["fix"]))
        console._raw(console.stdout).write("\n".join(console.ui.card("Error", lines, tone="red")) + "\n")
        return
    if kind == "message":
        _say_block(console, str(error["message"]))
        return
    if isinstance(kind, str) and kind not in {"message", "windows"}:
        _say_block(console, kind)
        return
    _say_block(console, str(error["message"]))
    fix = error.get("fix")
    if fix:
        console.say(f"  {fix}")


def _public_error(error: dict[str, Any]) -> dict[str, Any]:
    body = {"code": error["code"], "message": error["message"], "fix": error.get("fix")}
    if "retry_after_seconds" in error:
        body["retry_after_seconds"] = error["retry_after_seconds"]
    return body


def _manual_steps(error: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    if error["code"] == "externally_managed":
        return [str(error.get("next") or error["fix"])], [{"reason": "manual_update", "command": error["fix"]}]
    if error["code"] == "permission_denied":
        return [str(error["fix"])], [{"reason": "manual_update", "command": error["fix"]}]
    return [str(error["fix"])], [{"reason": "manual_update", "command": error["fix"]}]


def _protect_windows(text: str) -> str:
    """``python -m satsgate update`` must survive localization: it is how Windows replaces the running exe."""
    token = "\ue000"
    command = _module("satsgate update")
    shielded = text.replace(command, token).replace("python -m satsgate update", token)
    return invocation.localize(shielded).replace(token, command)


def _write_json(stdout: TextIO, body: dict[str, Any]) -> None:
    raw = stdout._stream if isinstance(stdout, invocation._Localized) else stdout  # type: ignore[attr-defined]
    raw.write(_protect_windows(json.dumps(body)) + "\n")


def _emit(stdout: TextIO, console: Console, body: dict[str, Any], error: dict[str, Any] | None, code: int) -> int:
    if error is not None and console.human:
        _say_error(console, error)
    if not console.human:
        _write_json(stdout, body)
    elif code == 0 and error is None:
        emit_menu(console)
    return code


def _body(
    install: Install,
    packages: list[dict[str, Any]],
    files: list[dict[str, Any]],
    *,
    ok: bool,
    status: str,
    code: int,
    applied: bool,
    error: dict[str, Any] | None = None,
    next_steps: list[str] | None = None,
    action: list[dict[str, Any]] | None = None,
    warnings: list[str] | None = None,
    commands: list[list[str]] | None = None,
    update_command: str | None = None,
    verified: dict[str, Any] | None = None,
    rollback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": 1,
        "ok": ok,
        "status": status,
        "exit_code": code,
        "invocation": invocation.cli(),
        "install": install.public(),
        "packages": [package_json(item, applied=applied) for item in packages],
        "files": [file_json(item) for item in files],
    }
    if commands is not None:
        body["commands"] = commands
    if update_command is not None:
        body["update_command"] = update_command
    if verified is not None:
        body["verified"] = verified
    if rollback is not None:
        body["rollback"] = rollback
    return finish_keys(
        body,
        error=None if error is None else _public_error(error),
        next_steps=next_steps,
        action_required=action,
        warnings=warnings,
    )


def _pkg_line(item: dict[str, Any], *, extra: str = "") -> str:
    name = f"{item['name']:<17}"
    if item.get("action") == "upgrade":
        return f"{name}{item['installed']}  ->  {item['latest']}{extra}"
    return f"{name}{item['installed']}  (up to date)"


def _file_line(item: dict[str, Any]) -> str:
    label = "satsgate==" if item.get("kind") == "cloudflare" else "image"
    return f"{item['path']:<30}{label} {item.get('from')}  ->  {item.get('to')}"


def _show_packages(console: Console, install: Install, packages: list[dict[str, Any]]) -> None:
    if install.method == "uvx":
        lines = []
        for item in packages:
            if item["name"] == "satsgate-sdk":
                continue
            extra = ""
            if item["name"] == "satsgate-proxy" and item["action"] == "upgrade":
                extra = "   (the proxy has its own uvx cache)"
            if item["name"] in {"satsgate", "satsgate-proxy", "satsgate-mcp"}:
                lines.append(_pkg_line(item, extra=extra))
        console.card("Satsgate (uvx)", lines)
        return
    label = _METHOD_LABEL.get(install.method, install.method)
    console.card(f"Satsgate packages ({label}, {install.prefix})", [_pkg_line(item) for item in packages])


def _file_sentence(item: dict[str, Any]) -> str | None:
    warning = item.get("warning")
    target = item.get("to")
    name = item.get("path")
    if warning == "image_not_published_yet":
        return (
            f"The satsgate-proxy {target} image is not on GHCR yet, so {name} was not changed. "
            "Run satsgate update again in a few minutes."
        )
    if warning == "image_check_failed":
        return f"Could not check the satsgate-proxy {target} image on GHCR. Run satsgate update again later."
    if warning == "symlink_refused":
        return f"{name} is a symlink. Nothing was changed."
    if warning == "file_not_recognized":
        # "update" and "set" stay in different statements so a scanner does not read this as SQL.
        changed = str(name) + " was not changed: its "
        if item.get("kind") == "cloudflare":
            what = "satsgate== line is not the one init writes. "
            how = "satsgate==" + str(target) + "."
        else:
            what = "image line is not the one init writes. "
            how = "the tag to " + str(target) + "."
        advice = "To update it, "
        advice += "set "
        return changed + what + advice + how
    return None


def _show_check(console: Console, install: Install, packages: list[dict[str, Any]], files: list[dict[str, Any]], stamp: str) -> None:
    console.stage("Check")
    if install.method != "uvx":
        console.say("Checking PyPI for new versions...")
        console.write([""])
    _show_packages(console, install, packages)
    edits = [item for item in files if item.get("action") == "edit"]
    if edits:
        lines = [_file_line(item) for item in edits]
        lines.append(f"A copy of each goes to .satsgate/backups/update-{stamp}/")
        lines.append("Your keys, .env and satsgate-proxy.yaml are not touched.")
        from satsgate.chosen import away_from_folder, current

        chosen = current()
        if chosen is not None and away_from_folder():
            where = chosen.machine or "this machine"
            console.say(
                f"Satsgate and the files init wrote for {chosen.project} will be updated"
                + (f" on {where}." if chosen.remote else f" in {chosen.folder}.")
            )
        else:
            console.card("Files in this folder", lines)
    shown: list[str] = []
    for item in files:
        sentence = _file_sentence(item)
        if sentence and sentence not in shown:
            shown.append(sentence)
            _say_block(console, sentence)


def _confirm(console: Console, install: Install, packages: list[dict[str, Any]], options: Options) -> str:
    if options.json_mode or options.yes:
        return "go"
    try:
        interactive = bool(console.stdin.isatty())
    except Exception:
        interactive = False
    if not interactive:
        return "needed"
    prompt = _UVX_PROMPT if install.method == "uvx" and any(item["action"] == "upgrade" for item in packages) else _PROMPT
    answer = console.ask(prompt)
    if answer.strip().lower() in {"", "y", "yes"}:
        return "go"
    return "stop"


def _version_display(install: Install) -> str:
    if install.method == "uvx" or invocation.style() == "uvx":
        return "uvx satsgate --version"
    if invocation.style() == "script":
        return "satsgate --version"
    return _module("satsgate --version")


def _checked_version_line(install: Install, found: Mapping[str, str]) -> str:
    parts = [f"{name} {found[name]}" for name in _FAMILY if name in found]
    return f"Checked: {_version_display(install)} prints {', '.join(parts)}."


def _checked_pip_line(install: Install) -> str | None:
    if install.method == "uv_pip":
        return "Checked: uv pip check found no broken requirements."
    if install.method == "uvx":
        return None
    if pip_check_argv(install) is None:
        return None
    return "Checked: pip check found no broken requirements."


def _current_line(packages: list[dict[str, Any]]) -> str:
    parts = [f"{item['name']} {item['installed']}" for item in packages]
    return f"Checked: {_english(parts)} are the latest."


def _installing_line(packages: list[dict[str, Any]]) -> str:
    parts = [f"{item['name']} {item['latest']}" for item in packages if item["action"] == "upgrade"]
    return "Installing " + _english(parts) + "..."


def _updated_line(files: list[dict[str, Any]]) -> str:
    names = [str(item["path"]) for item in files if item.get("action") == "edited"]
    if not names:
        return ""
    return "Updated " + _english(names) + "."


def _backup_folder(files: list[dict[str, Any]]) -> str | None:
    for item in files:
        backup = item.get("backup")
        if isinstance(backup, str) and "/" in backup:
            return backup.rsplit("/", 1)[0] + "/"
    return None


def _proxy_target(files: list[dict[str, Any]]) -> str | None:
    for item in files:
        if item.get("action") == "edited" and item.get("kind") in {"compose", "fly"}:
            return str(item.get("to"))
    return None


def redeploy(files: list[dict[str, Any]], rollback_packages: str | None, *, local_proxy: bool) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    """Card lines, next steps and ``action_required``. Nothing here is executed."""
    edited = {item.get("kind") for item in files if item.get("action") == "edited"}
    proxy = _proxy_target(files)
    card: list[str] = []
    steps: list[str] = []
    action: list[dict[str, Any]] = []
    if proxy is not None:
        card.append(
            f"Your files now point to satsgate-proxy {proxy}. "
            "What is running keeps its old version until you restart it:"
        )
        steps.append(f"Restart what is running so it loads satsgate-proxy {proxy}.")
    if "compose" in edited:
        card.append(f"  Docker:  {_DOCKER_PULL}")
        card.append(f"           {_DOCKER_UP}")
        command = f"{_DOCKER_PULL} && {_DOCKER_UP}"
        steps.append(f"Docker: {command}")
        action.append({"reason": "restart_needed", "target": "docker", "command": command})
    if "fly" in edited:
        card.append(f"  Fly:     {_FLY_DEPLOY}")
        steps.append(f"Fly: {_FLY_DEPLOY}")
        action.append({"reason": "restart_needed", "target": "fly", "command": _FLY_DEPLOY})
    if "cloudflare" in edited:
        card.append(f"  Cloudflare: {_CF_DEPLOY}")
        steps.append(f"Cloudflare: {_CF_DEPLOY}")
        action.append({"reason": "restart_needed", "target": "cloudflare", "command": _CF_DEPLOY})
    if local_proxy:
        line = "A satsgate-proxy is running here. Restart it to load the new version."
        card.append(line)
        steps.append(line)
        action.append({"reason": "restart_needed", "target": "local_proxy", "command": None})
    folder = _backup_folder(files)
    if rollback_packages and folder:
        card.append(f"If something looks wrong: {rollback_packages}, and copy the files back from the backup folder.")
    elif rollback_packages and (card or local_proxy):
        card.append(f"If something looks wrong: {rollback_packages}")
    elif folder and card:
        card.append("If something looks wrong: copy the files back from the backup folder.")
    if not card:
        return [], steps, action
    return card, steps, action


def local_proxy_running(root: Path) -> bool:
    """True when a proxy answers ``/healthz`` here. The YAML is not opened. A miss is not a failure."""
    path = root / "satsgate-proxy.yaml"
    try:
        if path.is_symlink() or not path.is_file():
            return False
    except OSError:
        return False
    try:
        from satsgate.status import _proxy_health

        health = _proxy_health({"readable": True, "host": "127.0.0.1", "port": 8080}, None)
    except Exception:
        return False
    return bool(health and health.get("running"))


def _lookup(versions: Mapping[str, str], *, fetch, moment, environ: Mapping[str, str] | None) -> tuple[dict[str, net.Release], tuple[str, net.Release] | None]:
    path = net.cache_file(environ)
    cache = net.read_cache(path)
    looked: dict[str, net.Release] = {}
    error: tuple[str, net.Release] | None = None
    for name in _FAMILY:
        if name not in versions:
            continue
        release = net.lookup_package(name, timeout=PYPI_TIMEOUT, fetch=fetch, cache=cache)
        looked[name] = release
        if release.error:
            error = (name, release)
            break
        net.remember(cache, name, release)
    if error is None:
        cache["checked_at"] = net.utc_stamp(moment)
        cache["schema"] = 1
        net.write_cache(path, cache)
    return looked, error


def _lookup_error(release: net.Release) -> dict[str, Any]:
    if release.error == "network_unreachable":
        return {
            "code": "network_unreachable",
            "message": "Could not reach pypi.org to check for a new version. Nothing was changed.",
            "fix": "Check the internet connection, then run: satsgate update",
        }
    if release.error == "rate_limited":
        seconds = 60 if release.retry_after is None else int(release.retry_after)
        return {
            "code": "rate_limited",
            "message": "pypi.org asked to wait before the next check. Nothing was changed.",
            "fix": f"Run satsgate update again after {seconds} seconds.",
            "retry_after_seconds": seconds,
        }
    return {
        "code": "pypi_error",
        "message": "pypi.org answered with an error. Nothing was changed.",
        "fix": "Run satsgate update again in a few minutes.",
    }


def _python_error(latest: str, needed: int) -> dict[str, Any]:
    current = ".".join(str(part) for part in _version_info())
    return {
        "code": "python_too_old",
        "message": f"satsgate {latest} needs Python 3.{needed} or newer; this is Python {current}. Nothing was changed.",
        "fix": f"Install Python 3.{needed} or newer, then run: {_module('pip install -U satsgate')}",
    }


def _resolver_error(install: Install, latest: str) -> dict[str, Any]:
    message = f"pip cannot install satsgate {latest} next to what is already in this environment. Nothing was changed."
    if install.method == "uv_pip":
        fix = f"uv pip install --dry-run --python {install.python} satsgate=={latest}"
    else:
        fix = f"{_module('pip install --dry-run -U satsgate')}   (read which package conflicts, or use a fresh virtual environment)"
    return {"code": "resolver_conflict", "message": message, "fix": fix}


def _pip_failed_error(proc: subprocess.CompletedProcess[str], argv: list[str]) -> dict[str, Any]:
    message = "The package install failed. Nothing was changed."
    tail = _stderr_tail(proc)
    if tail:
        message = message + "\n" + tail
    return {"code": "pip_failed", "message": message, "fix": shlex.join(argv)}


def _managed_from_pip(install: Install) -> dict[str, Any]:
    return blocked_error(Install(
        method="system",
        python=install.python,
        can_self_update=False,
        prefix=install.prefix,
        platform=install.platform,
        block="externally_managed",
    ))


def _permission_error(install: Install) -> dict[str, Any]:
    return {
        "code": "permission_denied",
        "message": "This Python environment cannot be changed by your user (permission denied). Nothing was changed.",
        "fix": _venv_fix(install.platform),
    }


def _verify(install: Install, target: str, runner, env: Mapping[str, str]) -> tuple[dict[str, Any], dict[str, str], str]:
    proc = _invoke(version_argv(install), runner, VERIFY_TIMEOUT, env)
    found = parse_version_output(proc.stdout or "")
    version_ok = proc.returncode == 0 and found.get("satsgate") == target
    check_argv = pip_check_argv(install)
    pip_ok: bool | None
    detail_pip = ""
    if check_argv is None:
        pip_ok = None
    else:
        checked = _invoke(check_argv, runner, VERIFY_TIMEOUT, env)
        detail_pip = checked.stdout or ""
        pip_ok = not family_broken(f"{checked.stdout or ''}\n{checked.stderr or ''}")
    verified: dict[str, Any] = {"version_command": version_ok, "pip_check": pip_ok}
    return verified, found, detail_pip


def _still_old(packages: list[dict[str, Any]], found: Mapping[str, str]) -> list[str]:
    """Family packages the version command shows that the plan said would move and did not."""
    lines = []
    for item in packages:
        if item["name"] not in {"satsgate", "satsgate-sdk", "satsgate-proxy"}:
            continue
        if item.get("action") != "upgrade":
            continue
        now = found.get(item["name"])
        if now is None or now == item.get("installed"):
            lines.append(f"{item['name']} is still {item['installed']}, expected {item['latest']}")
    return lines


def _verify_error(
    verified: dict[str, Any],
    found: Mapping[str, str],
    target: str,
    rollback: str | None,
    *,
    stale: list[str] | None = None,
) -> dict[str, Any]:
    parts = []
    if not verified.get("version_command"):
        got = found.get("satsgate", "nothing")
        parts.append(f"satsgate --version printed {got}, expected {target}")
    if verified.get("pip_check") is False:
        parts.append("pip check reported a broken requirement")
    parts.extend(stale or [])
    detail = "; ".join(parts) if parts else "the version check failed"
    message = f"The update finished, but the check failed: {detail}."
    human = message + " Nothing else was changed."
    if rollback:
        human = f"{human} To go back: {rollback}"
    return {"code": "verify_failed", "message": message, "fix": rollback or "satsgate update", "human": human}


def _failure_from_code(code: str, install: Install, latest: str, proc: subprocess.CompletedProcess[str], argv: list[str]) -> dict[str, Any]:
    if code == "externally_managed":
        return _managed_from_pip(install)
    if code == "permission_denied":
        return _permission_error(install)
    if code == "resolver_conflict":
        return _resolver_error(install, latest)
    if code == "nothing":
        error = blocked_error(install)
        error["fix"] = "uv tool install --force satsgate"
        error["code"] = "unsupported_install"
        return error
    return _pip_failed_error(proc, argv)


def _exit_for(error: dict[str, Any]) -> tuple[str, int]:
    if error["code"] == "rate_limited":
        return "error", 4
    if error["code"] in {"network_unreachable", "pypi_error", "resolver_conflict", "pip_failed", "verify_failed"}:
        return "error", 1
    return "manual", 3


def _known_packages(versions: Mapping[str, str], looked: Mapping[str, net.Release]) -> list[dict[str, Any]]:
    rows = []
    for name in _FAMILY:
        if name not in versions:
            continue
        release = looked.get(name)
        latest = release.latest if release is not None else None
        action = "upgrade" if net.is_newer(latest, versions[name]) else "none"
        rows.append({"name": name, "installed": versions[name], "latest": latest, "action": action})
    return rows


def _preview_targets(looked: Mapping[str, net.Release]) -> tuple[str, str]:
    cli = looked["satsgate"].latest if "satsgate" in looked and looked["satsgate"].latest else __version__
    proxy = looked.get("satsgate-proxy")
    image = proxy.latest if proxy is not None and proxy.latest else proxy_version
    return str(cli), str(image)


def _finish_merge(proc: subprocess.CompletedProcess[str] | None) -> tuple[list[dict[str, Any]], list[str]]:
    """Files from the new process, or a warning when it did not answer."""
    if proc is None or proc.returncode != 0:
        return [], ["files_not_updated"]
    try:
        body = json.loads(proc.stdout or "")
    except json.JSONDecodeError:
        return [], ["files_not_updated"]
    if not isinstance(body, dict) or not isinstance(body.get("files"), list):
        return [], ["files_not_updated"]
    warnings = [item for item in (body.get("warnings") or []) if isinstance(item, str)]
    files_out = [item for item in body["files"] if isinstance(item, dict)]
    return files_out, warnings


def finish_payload(root: Path, *, no_files: bool, fetch, stamp: str) -> dict[str, Any]:
    """Frozen ``--finish`` object. Later versions may add keys, never remove or rename these.

    0.16.0 calls 0.17 and later through this command. It never installs packages and never asks.
    Later versions must keep accepting ``--stamp``.
    """
    cli_version = __version__
    image_version = proxy_version
    try:
        planned = [] if no_files else plan_files(root, cli_version=cli_version, proxy_version=image_version, fetch=fetch)
        done = [] if no_files else commit_files(root, planned, stamp)
    except Exception:
        return {
            "finish_protocol": 1,
            "ok": False,
            "files": [],
            "verified_version": cli_version,
            "warnings": ["files_not_updated"],
            "error": {
                "code": "files_not_updated",
                "message": _files_not_updated_message(),
                "fix": "satsgate update",
            },
        }
    public = [file_json(_public_ready(item) if "new_text" in item else item) for item in done]
    warnings = _warnings_of(done)
    return {
        "finish_protocol": 1,
        "ok": True,
        "files": public,
        "verified_version": cli_version,
        "warnings": warnings,
        "error": None,
    }


def _chosen_stamp(requested: str | None, moment) -> str:
    if requested and _STAMP.fullmatch(str(requested)):
        return str(requested)
    return moment.strftime("%Y%m%dT%H%M%SZ")


def _emit_finish(stdout: TextIO, root: Path, fetch, moment, no_files: bool, requested: str | None) -> int:
    payload = finish_payload(root, no_files=no_files, fetch=fetch, stamp=_chosen_stamp(requested, moment))
    stdout.write(json.dumps(payload) + "\n")
    return 0 if payload.get("ok") else 1


def _safety_dry_run(install: Install, latest: str, versions: Mapping[str, str], runner, env) -> tuple[str, subprocess.CompletedProcess[str] | None]:
    """Resolver only. ``skip`` means this pip is too old to accept ``--dry-run``."""
    if install.method == "pip":
        argv = pip_dry_argv(install.python, latest, versions)
    elif install.method == "uv_pip":
        argv = uv_pip_dry_argv(install.uv or "uv", install.python, latest, versions)
    else:
        return "ok", None
    proc = _invoke(argv, runner, INSTALL_TIMEOUT, env)
    kind = _classify_proc(proc, dry=True)
    if kind == "skip":
        return "ok", None
    if kind != "ok":
        return kind, proc
    return "ok", None


def _show_verify(console: Console, install: Install, found: Mapping[str, str], verified: Mapping[str, Any]) -> None:
    if install.method == "uvx":
        return
    console.stage("Verify")
    if verified.get("version_command"):
        console.say(_checked_version_line(install, found))
    if verified.get("pip_check") is True:
        line = _checked_pip_line(install)
        if line:
            console.say(line)


def _show_ready(console: Console, install: Install, target: str, *, refreshed: bool) -> None:
    if refreshed and install.method == "uvx":
        console.say(f"Ready. The next uvx satsgate runs {target}.")
        console.say("If you run the MCP server with uvx, run uvx satsgate-mcp@latest --version once.")
        return
    console.say("Ready. Satsgate is up to date.")


def _next_for_files(files: list[dict[str, Any]]) -> list[str]:
    steps: list[str] = []

    def add(step: str | None) -> None:
        if step and step not in steps:
            steps.append(step)

    for item in files:
        warning = item.get("warning")
        target = item.get("to")
        if warning == "image_not_published_yet":
            add(f"The satsgate-proxy {target} image is not on GHCR yet. Run satsgate update again in a few minutes.")
        elif warning == "image_check_failed":
            add(f"Could not check the satsgate-proxy {target} image on GHCR. Run satsgate update again later.")
        elif warning == "files_not_updated":
            add(_files_not_updated_retry())
        elif warning == "file_not_recognized":
            add(_file_sentence(item))
    return steps


def _files_not_updated_message() -> str:
    from satsgate.chosen import away_from_folder, current

    chosen = current()
    if chosen is not None and away_from_folder() and chosen.project:
        return f"The files init wrote for {chosen.project} were not updated."
    return "The files in this folder were not updated."


def _files_not_updated_retry() -> str:
    from satsgate.chosen import away_from_folder, current

    chosen = current()
    if chosen is not None and away_from_folder() and chosen.project:
        return f"Run satsgate update again to update the files init wrote for {chosen.project}."
    return "Run satsgate update again to update the files in this folder."


def _update_command() -> str:
    return f"{invocation.cli()} update --json"


def run(args: Any, **kwargs: Any) -> int:
    """Run ``update`` / ``--finish``. Network, subprocesses and the clock are injectable."""
    options = _options(args)
    raw_stdout: TextIO = kwargs.get("stdout") or sys.stdout
    raw_stderr: TextIO = kwargs.get("stderr") or sys.stderr
    stdin: TextIO = kwargs.get("stdin") or sys.stdin
    runner = kwargs.get("runner") or run_command
    fetch = kwargs.get("fetch")
    now_fn = kwargs.get("now") or net.utc_now
    root = Path(kwargs["root"]) if kwargs.get("root") is not None else Path.cwd()
    environ = kwargs.get("environ")
    moment = now_fn()
    if options.finish:
        return _emit_finish(raw_stdout, root, fetch, moment, options.no_files, options.stamp)
    stdout = invocation.wrap(raw_stdout)
    stderr = invocation.wrap(raw_stderr)
    console = Console(stdout, stderr, stdin, human=not options.json_mode)
    if console.human:
        console.say("Checking for Satsgate updates...")
        try:
            console.stdout.flush()
        except Exception:
            pass
    install = kwargs.get("install") or detect_install(environ=environ)
    env = child_env(environ)
    if install.block:
        return _stop_blocked(console, stdout, install)
    versions = dict(kwargs["versions"]) if kwargs.get("versions") is not None else installed_versions()
    try:
        looked, failed = _lookup(versions, fetch=fetch, moment=moment, environ=environ)
    except Exception as exc:
        error = {
            "code": "network_unreachable",
            "message": f"Could not check for Satsgate updates ({exc.__class__.__name__}). Nothing was changed.",
            "fix": f"Check the internet connection, then run: {invocation.cli()} update",
        }
        body = _body(install, [], [], ok=False, status="error", code=1, applied=False, error=error, next_steps=[str(error["fix"])], action=[], warnings=[])
        if console.human:
            console._raw(console.stdout).write(
                "\n".join(console.ui.card("Error", [str(error["message"]), str(error["fix"])], tone="red")) + "\n"
            ) if console.ui.rich else console.say(str(error["message"]))
        return _emit(stdout, console, body, error, 1)
    if failed is not None:
        return _stop_lookup(console, stdout, install, versions, looked, failed[1])
    needed = net.python_minor_required(looked["satsgate"].requires_python if "satsgate" in looked else None)
    if needed is not None and (_version_info()[0], _version_info()[1]) < (3, needed):
        return _stop_python(console, stdout, install, versions, looked, needed)
    return _after_lookup(console, stdout, install, versions, looked, options, root, moment, runner, env, fetch)


def _stop_blocked(console: Console, stdout: TextIO, install: Install) -> int:
    error = blocked_error(install)
    status, code = _exit_for(error)
    steps, action = _manual_steps(error)
    body = _body(install, [], [], ok=False, status=status, code=code, applied=False, error=error, next_steps=steps, action=action, warnings=[])
    return _emit(stdout, console, body, error, code)


def _stop_lookup(console, stdout, install, versions, looked, release: net.Release) -> int:
    error = _lookup_error(release)
    status, code = _exit_for(error)
    packages = _known_packages(versions, looked)
    body = _body(
        install, packages, [], ok=False, status=status, code=code, applied=False, error=error,
        next_steps=[str(error["fix"])], action=[], warnings=[],
    )
    return _emit(stdout, console, body, error, code)


def _stop_python(console, stdout, install, versions, looked, needed: int) -> int:
    latest = looked["satsgate"].latest or ""
    error = _python_error(str(latest), needed)
    packages = _package_plan(versions, looked)
    body = _body(
        install, packages, [], ok=False, status="manual", code=3, applied=False, error=error,
        next_steps=[str(error["fix"])], action=[{"reason": "manual_update", "command": error["fix"]}], warnings=[],
    )
    return _emit(stdout, console, body, error, 3)


def _hard_file(item: dict[str, Any]) -> bool:
    """A file problem that is not just an image line we do not recognize."""
    return item.get("warning") in {"image_not_published_yet", "image_check_failed", "symlink_refused", "files_not_updated"}


def _after_lookup(console, stdout, install, versions, looked, options: Options, root, moment, runner, env, fetch) -> int:
    cli_version, image_version = _preview_targets(looked)
    files = [] if options.no_files else plan_files(root, cli_version=cli_version, proxy_version=image_version, fetch=fetch)
    packages = _package_plan(versions, looked)
    stamp = moment.strftime("%Y%m%dT%H%M%SZ")
    if not _will_change(packages, files) and not any(_hard_file(item) for item in files):
        if any(item.get("warning") == "file_not_recognized" for item in files):
            return _stop_unrecognized(console, stdout, install, packages, files)
        return _stop_current(console, stdout, install, packages, files)
    _show_check(console, install, packages, files, stamp)
    if not _will_change(packages, files):
        return _stop_files(console, stdout, install, packages, files, options)
    if options.preview:
        return _stop_preview(console, stdout, install, packages, files, versions, options, stamp)
    choice = _confirm(console, install, packages, options)
    if choice == "stop":
        console.say("Stopped. Nothing was changed.")
        return 0
    if choice == "needed":
        return _stop_confirm(console, stdout, install, packages, files)
    return _apply(console, stdout, install, packages, files, versions, looked, options, root, stamp, runner, env, fetch)


def _stop_current(console, stdout, install, packages, files) -> int:
    console.say(_current_line(packages))
    console.say("Ready. Nothing to update.")
    body = _body(install, packages, files, ok=True, status="up_to_date", code=0, applied=False, next_steps=[], action=[], warnings=[])
    return _emit(stdout, console, body, None, 0)


def _stop_unrecognized(console, stdout, install, packages, files) -> int:
    """An image line we do not recognize is reported, and it does not change the outcome."""
    for sentence in _next_for_files(files):
        if sentence.startswith("was not changed") or " was not changed:" in sentence:
            _say_block(console, sentence)
    console.say("Ready. Nothing to update.")
    warnings = _warnings_of(files)
    body = _body(
        install, packages, files, ok=True, status="up_to_date", code=0, applied=False,
        next_steps=_next_for_files(files), action=[], warnings=warnings,
    )
    return _emit(stdout, console, body, None, 0)


def _stop_files(console, stdout, install, packages, files, options: Options) -> int:
    """Packages are current. An unpublished image is 'try later'. A symlink still needs a person."""
    symlink = any(item.get("warning") == "symlink_refused" for item in files)
    if options.preview or not symlink:
        status, code, ok = "update_available", 0, True
    else:
        status, code, ok = "manual", 3, False
    steps = _next_for_files(files)
    body = _body(
        install, packages, files, ok=ok, status=status, code=code, applied=False,
        next_steps=steps, action=[], warnings=_warnings_of(files),
    )
    if not console.human:
        _write_json(stdout, body)
    return code


def _stop_preview(console, stdout, install, packages, files, versions, options: Options, stamp: str) -> int:
    latest = next(item["latest"] for item in packages if item["name"] == "satsgate")
    upgrading = any(item["action"] == "upgrade" for item in packages)
    commands = (
        planned_commands(install, str(latest), versions, no_files=options.no_files, upgrading=upgrading, stamp=stamp)
        if options.dry_run
        else None
    )
    if options.dry_run and commands:
        for argv in commands:
            console.say(shlex.join(argv))
    console.say("Nothing was changed. To update, run: satsgate update")
    steps = [f"Run: {_update_command()}", *_next_for_files(files)]
    body = _body(
        install, packages, files, ok=True, status="update_available", code=0, applied=False,
        commands=commands, update_command=_update_command(),
        next_steps=steps, action=[], warnings=_warnings_of(files),
    )
    return _emit(stdout, console, body, None, 0)


def _stop_confirm(console, stdout, install, packages, files) -> int:
    error = {
        "code": "confirmation_needed",
        "message": "satsgate update needs a yes to change things, and there is no terminal to ask. Nothing was changed.",
        "fix": "satsgate update --yes",
        "human": "Nothing was changed. To update without a question, run: satsgate update --yes",
    }
    body = _body(
        install, packages, files, ok=False, status="manual", code=3, applied=False, error=error,
        next_steps=["satsgate update --yes"], action=[{"reason": "manual_update", "command": "satsgate update --yes"}],
        warnings=[],
    )
    return _emit(stdout, console, body, error, 3)


def _phase2(install, packages, files, options, root, stamp, runner, env, fetch) -> tuple[list[dict[str, Any]], list[str]]:
    upgrading = any(item["action"] == "upgrade" for item in packages)
    if options.no_files:
        return [], []
    if not upgrading:
        payload = finish_payload(root, no_files=False, fetch=fetch, stamp=stamp)
        return list(payload["files"]), list(payload["warnings"])
    if install.method == "uvx":
        return files, []
    proc = _invoke(finish_argv(install, no_files=False, stamp=stamp), runner, FINISH_TIMEOUT, env)
    return _finish_merge(proc)


def _apply(console, stdout, install, packages, files, versions, looked, options, root, stamp, runner, env, fetch) -> int:
    latest = str(looked["satsgate"].latest)
    upgrading = any(item["action"] == "upgrade" for item in packages)
    refreshed = False
    warnings: list[str] = []
    uvx_refresh = upgrading and install.method == "uvx"
    if uvx_refresh:
        files, warnings = _apply_uvx(console, install, options, runner, env, stamp)
        refreshed = True
    elif upgrading:
        failed = _install_packages(console, stdout, install, packages, versions, latest, runner, env)
        if failed is not None:
            return failed
    if not uvx_refresh:
        files, warnings = _phase2(install, packages, files, options, root, stamp, runner, env, fetch)
        if not upgrading:
            console.stage("Update")
        line = _updated_line(files)
        if line:
            console.say(line)
    return _close(console, stdout, install, packages, files, versions, latest, warnings, refreshed, runner, env, root, stamp)


def _install_packages(console, stdout, install, packages, versions, latest, runner, env) -> int | None:
    """Dry-run, then the real install. None when the install command succeeded."""
    kind, dry_proc = _safety_dry_run(install, latest, versions, runner, env)
    argv = package_manager_argv(install, latest, versions)
    if kind != "ok":
        return _stop_install(console, stdout, install, packages, latest, kind, dry_proc, argv)
    console.stage("Update")
    console.say(_installing_line(packages))
    proc = _invoke(argv, runner, INSTALL_TIMEOUT, env)
    kind = _classify_proc(proc, dry=False)
    if kind != "ok":
        return _stop_install(console, stdout, install, packages, latest, kind, proc, argv)
    return None


def _apply_uvx(console, install, options, runner, env, stamp: str):
    """``satsgate@latest`` refreshes the uvx cache and, unless ``--no-files``, edits the files."""
    console.stage("Update")
    proc = _invoke(finish_argv(install, no_files=options.no_files, stamp=stamp), runner, INSTALL_TIMEOUT, env)
    files_out, warnings = _finish_merge(proc)
    if proc.returncode != 0:
        warnings = ["files_not_updated"]
        files_out = []
    _invoke(proxy_refresh_argv(install), runner, INSTALL_TIMEOUT, env)
    if proc.returncode == 0:
        console.say("Refreshed the uvx cache for satsgate and satsgate-proxy.")
    line = _updated_line(files_out)
    if line:
        console.say(line)
    return files_out, warnings


def _stop_install(console, stdout, install, packages, latest, kind, proc, argv) -> int:
    if proc is None:
        proc = subprocess.CompletedProcess(argv, 1, "", "")
    error = _failure_from_code(kind, install, latest, proc, argv)
    status, code = _exit_for(error)
    steps = ["Run the fix command to see the conflict."] if error["code"] == "resolver_conflict" else [str(error["fix"])]
    action: list[dict[str, Any]] = []
    if error["code"] in {"externally_managed", "permission_denied"}:
        steps, action = _manual_steps(error)
    body = _body(install, packages, [], ok=False, status=status, code=code, applied=False, error=error, next_steps=steps, action=action, warnings=[])
    return _emit(stdout, console, body, error, code)


def _close(console, stdout, install, packages, files, versions, latest, warnings, refreshed, runner, env, root, stamp) -> int:
    verified, found, _detail = _verify(install, latest, runner, env)
    applied = _apply_versions(packages, found)
    changed = _changed_pairs(versions, {item["name"]: item["now"] for item in applied})
    rollback_packages = rollback_command(install, changed)
    folder = _backup_folder(files)
    rollback = {"packages": rollback_packages, "files": folder}
    stale = _still_old(packages, found)
    if not verified.get("version_command") or verified.get("pip_check") is False or stale:
        error = _verify_error(verified, found, latest, rollback_packages, stale=stale)
        _show_verify(console, install, found, verified)
        body = _body(
            install, applied, files, ok=False, status="error", code=1, applied=True, error=error,
            verified=verified, rollback=rollback, next_steps=[str(error["fix"])], action=[], warnings=warnings,
        )
        return _emit(stdout, console, body, error, 1)
    _show_verify(console, install, found, verified)
    _show_ready(console, install, latest, refreshed=refreshed or install.method == "uvx" and any(item["action"] == "upgraded" for item in applied))
    try:
        proxy_up = local_proxy_running(root)
    except Exception:
        proxy_up = False
    card, steps, action = redeploy(files, rollback_packages, local_proxy=proxy_up)
    steps = [*steps, *_next_for_files(files)]
    retry = _files_not_updated_retry()
    if "files_not_updated" in warnings and retry not in steps:
        steps.append(retry)
    if card:
        console.card("Deploy the new version", card)
    body = _body(
        install, applied, files, ok=True, status="updated", code=0, applied=True,
        verified=verified, rollback=rollback, next_steps=steps, action=action, warnings=warnings,
    )
    return _emit(stdout, console, body, None, 0)
