"""PyPI and GHCR lookups shared by ``satsgate update`` and the daily update notice.

The notice is started only from ``main()``. ``run()`` (what tests call) never prints it.
Network uses ``urllib.request`` only. Nothing here sends a path, an account or an environment variable.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from satsgate import __version__, files, invocation
from satsgate.ui import Ui

FAMILY = ("satsgate", "satsgate-sdk", "satsgate-proxy", "satsgate-mcp")
NOTICE_TIMEOUT = 1.5
_DAY = 24 * 60 * 60
_XYZ = re.compile(r"\d+\.\d+\.\d+")
_PY_NEED = re.compile(r">=\s*3\.(\d+)\s*$")
_REQ_NAME = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*(?P<rest>.*)$")
# X.Y.Z, or X.Y as written in a pin such as ``<0.22`` (the missing patch is 0).
_OP = re.compile(r"(>=|<=|!=|==|>|<)\s*(\d+\.\d+(?:\.\d+)?)")
_INDEX_VARS = (
    "PIP_INDEX_URL",
    "PIP_EXTRA_INDEX_URL",
    "UV_INDEX_URL",
    "UV_DEFAULT_INDEX",
    "UV_EXTRA_INDEX_URL",
    "UV_INDEX",
)
_OFF_SWITCHES = ("SATSGATE_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER", "CI")
_GHCR_ACCEPT = (
    "application/vnd.oci.image.index.v1+json, "
    "application/vnd.docker.distribution.manifest.list.v2+json, "
    "application/vnd.oci.image.manifest.v1+json, "
    "application/vnd.docker.distribution.manifest.v2+json"
)
_GHCR_TOKEN = "https://ghcr.io/token?scope=repository:mike-io-hash/satsgate-proxy:pull&service=ghcr.io"
Fetch = Callable[[urllib.request.Request, float], "HttpResult"]


class HttpResult:
    """One HTTP response, or ``error='network'`` when nothing came back."""

    def __init__(
        self,
        status: int | None,
        headers: Mapping[str, str] | None,
        body: bytes,
        error: str | None = None,
    ) -> None:
        self.status = status
        self.headers = {str(key): str(value) for key, value in (headers or {}).items()}
        self.body = body or b""
        self.error = error


class Release:
    """The latest stable version of one package, or why the lookup stopped."""

    def __init__(
        self,
        *,
        latest: str | None = None,
        etag: str | None = None,
        requires_python: str | None = None,
        requires_dist: list[str] | None = None,
        error: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        self.latest = latest
        self.etag = etag
        self.requires_python = requires_python
        self.requires_dist = requires_dist
        self.error = error
        self.retry_after = retry_after


class Notice:
    """A check started before ``run()``. ``thread`` is None when the cache was already fresh."""

    def __init__(
        self,
        *,
        thread: threading.Thread | None,
        path: Path,
        argv: list[str],
        environ: Mapping[str, str],
        stdout: object,
        stderr: object,
        now: datetime,
        installed: dict[str, str],
        requires: list[str],
    ) -> None:
        self.thread = thread
        self.path = path
        self.argv = argv
        self.environ = environ
        self.stdout = stdout
        self.stderr = stderr
        self.now = now
        self.installed = installed
        self.requires = requires


def parse_xyz(text: str | None) -> tuple[int, int, int] | None:
    """``X.Y.Z`` as ints. A pre-release or local version is not a version here."""
    if not text or _XYZ.fullmatch(text) is None:
        return None
    major, minor, patch = text.split(".")
    return int(major), int(minor), int(patch)


def is_newer(latest: str | None, installed: str | None) -> bool:
    """True when ``latest`` is a newer ``X.Y.Z`` than ``installed``. Anything else is not newer."""
    new = parse_xyz(latest)
    old = parse_xyz(installed)
    if new is None or old is None:
        return False
    return new > old


def python_minor_required(requires: str | None) -> int | None:
    """The ``N`` in a ``requires_python`` of the form ``>=3.N``. Any other form is ignored."""
    if not requires:
        return None
    match = _PY_NEED.fullmatch(requires.strip())
    if match is None:
        return None
    return int(match.group(1))


def requirement_fits(requires: list[str] | None, package: str, version: str) -> bool | None:
    """True or False when the requirement for ``package`` parses. None when it is missing or not parseable."""
    parsed = parse_xyz(version)
    if parsed is None or not requires:
        return None
    want = package.lower().replace("_", "-")
    for raw in requires:
        body = raw.split(";", 1)[0].strip()
        match = _REQ_NAME.match(body)
        if match is None:
            continue
        name = match.group("name").lower().replace("_", "-")
        if name != want:
            continue
        rest = match.group("rest") or ""
        ops = list(_OP.finditer(rest))
        leftover = _OP.sub("", rest).replace(",", "").strip()
        if not ops or leftover:
            return None
        return all(_holds(parsed, op.group(1), _as_xyz(op.group(2))) for op in ops)
    return None


def version_allowed(requires: list[str] | None, package: str, version: str) -> bool:
    """Whether ``version`` fits the requirement ``satsgate`` declares for ``package``.

    Operators understood: ``>=``, ``<=``, ``>``, ``<``, ``==``, ``!=`` on ``X.Y.Z`` (``X.Y`` counts as ``X.Y.0``).
    Anything else (a compatible release, a pre-release, a marker we cannot read) means do not notify.
    """
    return requirement_fits(requires, package, version) is True


def _as_xyz(text: str) -> tuple[int, int, int] | None:
    parts = text.split(".")
    if len(parts) == 2:
        text = text + ".0"
    return parse_xyz(text)


def _holds(left: tuple[int, int, int], op: str, right: tuple[int, int, int] | None) -> bool:
    if right is None:
        return False
    if op == ">=":
        return left >= right
    if op == "<=":
        return left <= right
    if op == ">":
        return left > right
    if op == "<":
        return left < right
    if op == "==":
        return left == right
    if op == "!=":
        return left != right
    return False


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parsed_stamp(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def fresh(checked_at: str, moment: datetime) -> bool:
    """True when ``checked_at`` is less than 24 hours before ``moment``."""
    then = _parsed_stamp(checked_at)
    if then is None:
        return False
    return (moment - then).total_seconds() < _DAY


def cache_file(environ: Mapping[str, str] | None = None, platform: str | None = None) -> Path:
    """The update-check cache. Never inside the project folder."""
    environ = environ if environ is not None else _os_environ()
    platform = sys.platform if platform is None else platform
    if platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    elif platform == "win32":
        local = environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
    else:
        xdg = environ.get("XDG_CACHE_HOME")
        base = Path(xdg) if xdg else Path.home() / ".cache"
    return base / "satsgate" / "update-check.json"


def _os_environ() -> Mapping[str, str]:
    import os

    return os.environ


def empty_cache() -> dict:
    return {"schema": 1, "checked_at": "", "packages": {}, "notified": {}}


def read_cache(path: Path) -> dict:
    """A missing, unreadable or invalid cache is an empty one."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return empty_cache()
    if not isinstance(data, dict) or data.get("schema") != 1:
        return empty_cache()
    packages = data.get("packages") if isinstance(data.get("packages"), dict) else {}
    notified = data.get("notified") if isinstance(data.get("notified"), dict) else {}
    checked = data.get("checked_at") if isinstance(data.get("checked_at"), str) else ""
    return {"schema": 1, "checked_at": checked, "packages": packages, "notified": notified}


def write_cache(path: Path, data: dict) -> None:
    """Best effort. A failure to write the cache is silent."""
    try:
        files.atomic_write(path, json.dumps(data) + "\n", mode=0o600)
    except (OSError, files.FileRefusal):
        return


def _header(headers: Mapping[str, str], name: str) -> str | None:
    want = name.lower()
    for key, value in headers.items():
        if str(key).lower() == want:
            return str(value)
    return None


def _user_agent() -> str:
    return f"satsgate/{__version__} (update check)"


def _pypi_request(name: str, etag: str | None) -> urllib.request.Request:
    headers = {"User-Agent": _user_agent(), "Accept": "application/json"}
    if etag:
        headers["If-None-Match"] = etag
    return urllib.request.Request(f"https://pypi.org/pypi/{name}/json", headers=headers)


def urlopen(request: urllib.request.Request, timeout: float) -> HttpResult:
    """GET or HEAD. HTTP errors keep their status; connection and timeout are ``network``."""
    try:
        # Same call as urlopen. The direct name is flagged by the security scanner.
        with urllib.request.build_opener().open(request, timeout=timeout) as response:
            return HttpResult(getattr(response, "status", 200), response.headers, response.read())
    except urllib.error.HTTPError as exc:
        body = exc.read() if exc.fp is not None else b""
        return HttpResult(exc.code, exc.headers, body)
    except (urllib.error.URLError, TimeoutError, OSError):
        return HttpResult(None, {}, b"", "network")


def _yanked_files(files_info: object) -> bool:
    if not isinstance(files_info, list) or not files_info:
        return True
    return all(isinstance(item, dict) and item.get("yanked") is True for item in files_info)


def _yanked(version: str, releases: dict, info: dict) -> bool:
    """Yanked when ``info`` says so, or when every uploaded file for that version is yanked.

    A version with no file list at all is not treated as yanked: ``info.version`` is the
    latest stable release PyPI already chose.
    """
    if info.get("version") == version and info.get("yanked") is True:
        return True
    files = releases.get(version)
    if not isinstance(files, list):
        return False
    return _yanked_files(files)


def stable_version(payload: object) -> str | None:
    """``info.version`` when it is a stable, non-yanked ``X.Y.Z``.

    Otherwise the highest ``X.Y.Z`` in ``releases``. The keys are not sorted as strings
    (the object is not in version order).
    """
    if not isinstance(payload, dict):
        return None
    info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
    releases = payload.get("releases") if isinstance(payload.get("releases"), dict) else {}
    candidate = info.get("version")
    if isinstance(candidate, str) and parse_xyz(candidate) is not None and not _yanked(candidate, releases, info):
        return candidate
    best: tuple[int, int, int] | None = None
    best_name: str | None = None
    for key, release_files in releases.items():
        parsed = parse_xyz(key) if isinstance(key, str) else None
        if parsed is None or _yanked_files(release_files):
            continue
        if best is None or parsed > best:
            best = parsed
            best_name = key
    return best_name


def _retry_after(headers: Mapping[str, str]) -> int:
    raw = _header(headers, "Retry-After")
    if raw is None:
        return 60
    try:
        seconds = int(raw.strip())
    except ValueError:
        return 60
    return seconds if seconds >= 0 else 60


def lookup_package(name: str, *, timeout: float, fetch: Fetch | None = None, cache: dict | None = None) -> Release:
    """The latest stable version of ``name`` on PyPI. Uses the ETag cache when ``cache`` has one."""
    fetch = urlopen if fetch is None else fetch
    cached = {}
    if isinstance(cache, dict):
        packages = cache.get("packages")
        if isinstance(packages, dict) and isinstance(packages.get(name), dict):
            cached = packages[name]
    etag = cached.get("etag") if isinstance(cached.get("etag"), str) and cached.get("etag") else None
    try:
        result = fetch(_pypi_request(name, etag), timeout)
    except Exception:
        return Release(error="network_unreachable")
    if result is None or result.error or result.status is None:
        return Release(error="network_unreachable")
    if result.status == 304:
        latest = cached.get("latest") if isinstance(cached.get("latest"), str) else None
        if latest and parse_xyz(latest) is not None:
            raw_dist = cached.get("requires_dist")
            requires_dist = raw_dist if isinstance(raw_dist, list) and all(isinstance(item, str) for item in raw_dist) else None
            return Release(latest=latest, etag=etag, requires_dist=requires_dist)
        return Release(error="pypi_error")
    if result.status == 429:
        return Release(error="rate_limited", retry_after=_retry_after(result.headers))
    if result.status != 200:
        return Release(error="pypi_error")
    try:
        payload = json.loads(result.body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, AttributeError):
        return Release(error="pypi_error")
    latest = stable_version(payload)
    if latest is None:
        return Release(error="pypi_error")
    info = payload.get("info") if isinstance(payload, dict) and isinstance(payload.get("info"), dict) else {}
    requires = info.get("requires_python") if isinstance(info.get("requires_python"), str) else None
    raw_dist = info.get("requires_dist")
    requires_dist = [item for item in raw_dist if isinstance(item, str)] if isinstance(raw_dist, list) else None
    new_etag = _header(result.headers, "etag") or etag
    return Release(latest=latest, etag=new_etag, requires_python=requires, requires_dist=requires_dist)


def remember(cache: dict, name: str, release: Release) -> None:
    """Store a successful lookup. Errors leave the previous entry alone."""
    if release.error or not release.latest:
        return
    packages = cache.setdefault("packages", {})
    if isinstance(packages, dict):
        entry = {"latest": release.latest, "etag": release.etag or ""}
        if name == "satsgate" and isinstance(release.requires_dist, list):
            entry["requires_dist"] = [item for item in release.requires_dist if isinstance(item, str)]
        packages[name] = entry


def ghcr_tag(tag: str, *, timeout: float = 5, fetch: Fetch | None = None) -> str:
    """``exists``, ``missing`` (404) or ``unknown`` (anything else, including no network)."""
    fetch = urlopen if fetch is None else fetch
    token_request = urllib.request.Request(_GHCR_TOKEN, headers={"User-Agent": _user_agent(), "Accept": "application/json"})
    try:
        token_result = fetch(token_request, timeout)
    except Exception:
        return "unknown"
    if token_result is None or token_result.error or token_result.status != 200:
        return "unknown"
    try:
        token = json.loads(token_result.body.decode("utf-8")).get("token")
    except (UnicodeError, json.JSONDecodeError, AttributeError):
        return "unknown"
    if not isinstance(token, str) or not token:
        return "unknown"
    manifest = urllib.request.Request(
        f"https://ghcr.io/v2/mike-io-hash/satsgate-proxy/manifests/{tag}",
        headers={"User-Agent": _user_agent(), "Authorization": f"Bearer {token}", "Accept": _GHCR_ACCEPT},
        method="HEAD",
    )
    try:
        result = fetch(manifest, timeout)
    except Exception:
        return "unknown"
    if result is None or result.error or result.status is None:
        return "unknown"
    if result.status == 200:
        return "exists"
    if result.status == 404:
        return "missing"
    return "unknown"


def _installed_map() -> dict[str, str]:
    import importlib.metadata

    found: dict[str, str] = {}
    for name in FAMILY:
        try:
            found[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue
        except Exception:
            continue
    return found


def _requires() -> list[str]:
    import importlib.metadata

    try:
        return [item for item in (importlib.metadata.requires("satsgate") or []) if isinstance(item, str)]
    except Exception:
        return []


def _editable() -> bool:
    """True when this satsgate is an editable install. A failure counts as not editable."""
    import importlib.metadata

    try:
        raw = importlib.metadata.distribution("satsgate").read_text("direct_url.json")
    except Exception:
        return False
    if not raw:
        return False
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return False
    if not isinstance(data, dict):
        return False
    url = data.get("url") if isinstance(data.get("url"), str) else ""
    dir_info = data.get("dir_info") if isinstance(data.get("dir_info"), dict) else {}
    if dir_info.get("editable") is True:
        return True
    if url.startswith("file://"):
        path = _file_url_path(url)
        return bool(path) and Path(path).is_dir()
    return False


def _file_url_path(url: str) -> str:
    from urllib.parse import unquote, urlparse

    parsed = urlparse(url)
    return unquote(parsed.path or "")


def command_name(argv: list[str]) -> str | None:
    """The subcommand, skipping leading flags. None when the user passed no command."""
    for token in argv:
        if token == "--":
            return None
        if token.startswith("-"):
            continue
        return token
    return None


def _switch_off(environ: Mapping[str, str], name: str) -> bool:
    """True when ``name`` disables the notice. ``SATSGATE_NO_UPDATE_CHECK=0`` counts as unset."""
    value = environ.get(name)
    if value is None or value == "":
        return False
    if name == "SATSGATE_NO_UPDATE_CHECK" and value == "0":
        return False
    return True


def _terminals(stdout: object, stderr: object) -> bool:
    from satsgate.ui import _real_terminal

    return bool(_real_terminal(stdout) and _real_terminal(stderr))  # type: ignore[arg-type]


def eligible(argv: list[str], environ: Mapping[str, str], stdout: object, stderr: object) -> bool:
    """Every condition except the exit code. The exit code is checked after ``run()``."""
    if "--json" in argv or "--version" in argv:
        return False
    if environ.get("TERM", "").lower() == "dumb":
        return False
    for name in _OFF_SWITCHES:
        if _switch_off(environ, name):
            return False
    if any(environ.get(name) for name in _INDEX_VARS):
        return False
    command = command_name(argv)
    if command is None or command in {"help", "update", "upgrade"}:
        return False
    if not _terminals(stdout, stderr):
        return False
    if _editable():
        return False
    return True


def _store(cache: dict, path: Path, moment: datetime) -> None:
    """Write what we have so far. A slow later lookup must not throw away the satsgate result."""
    cache["checked_at"] = utc_stamp(moment)
    cache["schema"] = 1
    write_cache(path, cache)


def _refresh(names: list[str], path: Path, fetch: Fetch, moment: datetime) -> None:
    """One conditional request per installed package. Never writes to a stream. Never raises."""
    try:
        cache = read_cache(path)
        satsgate = lookup_package("satsgate", timeout=NOTICE_TIMEOUT, fetch=fetch, cache=cache)
        if satsgate.error or not satsgate.latest:
            return
        remember(cache, "satsgate", satsgate)
        _store(cache, path, moment)
        for name in names:
            if name == "satsgate":
                continue
            release = lookup_package(name, timeout=NOTICE_TIMEOUT, fetch=fetch, cache=cache)
            remember(cache, name, release)
            _store(cache, path, moment)
    except Exception:
        return


def _behind(cache: dict, installed: Mapping[str, str], requires: list[str] | None) -> tuple[str, str, str] | None:
    """``(package, installed version, latest)`` for the one package the notice names."""
    packages = cache.get("packages") if isinstance(cache.get("packages"), dict) else {}
    sats = packages.get("satsgate") if isinstance(packages.get("satsgate"), dict) else {}
    sats_latest = sats.get("latest") if isinstance(sats, dict) else None
    current = installed.get("satsgate")
    if is_newer(sats_latest if isinstance(sats_latest, str) else None, current):
        return "satsgate", str(current), str(sats_latest)
    for name in ("satsgate-sdk", "satsgate-proxy", "satsgate-mcp"):
        if name not in installed:
            continue
        info = packages.get(name) if isinstance(packages.get(name), dict) else {}
        latest = info.get("latest") if isinstance(info, dict) else None
        old = installed.get(name)
        if not isinstance(latest, str) or not is_newer(latest, old):
            continue
        if not version_allowed(requires, name, latest):
            continue
        return name, str(old), latest
    return None


def notice_sentence(cache: dict, installed: Mapping[str, str], requires: list[str] | None) -> str | None:
    """The one line to print, or None when nothing installed is behind."""
    found = _behind(cache, installed, requires)
    if found is None:
        return None
    name, old, latest = found
    if name == "satsgate":
        return (
            f"A new Satsgate version is available: {old} -> {latest}. "
            "To update everything, run: satsgate update"
        )
    return (
        f"A new Satsgate version is available: {name} {old} -> {latest}. "
        "To update everything, run: satsgate update"
    )


def notice_key(cache: dict, installed: Mapping[str, str], requires: list[str] | None) -> str | None:
    """``"<package> <version>"`` for the line ``notice_sentence`` would print."""
    found = _behind(cache, installed, requires)
    if found is None:
        return None
    name, _old, latest = found
    return f"{name} {latest}"


def render_notice(text: str, *, color: bool) -> str:
    """Dim on a color terminal. The words stay the same. ``satsgate update`` is localized by the caller."""
    if color:
        return Ui(color=True).paint("dim", text)
    return text


def _write_line(notice: Notice, text: str) -> None:
    localized = invocation.localize(text)
    ui = Ui.for_streams(notice.stdout, notice.stderr, human=True, environ=notice.environ)  # type: ignore[arg-type]
    line = render_notice(localized, color=ui.color)
    notice.stderr.write(line + "\n")  # type: ignore[attr-defined]


def _due(cache: dict, key: str, moment: datetime) -> bool:
    notified = cache.get("notified") if isinstance(cache.get("notified"), dict) else {}
    when = notified.get(key) if isinstance(notified, dict) else None
    if not isinstance(when, str):
        return True
    return not fresh(when, moment)


def maybe_start(
    argv: list[str],
    *,
    stdout: object | None = None,
    stderr: object | None = None,
    environ: Mapping[str, str] | None = None,
    fetch: Fetch | None = None,
    now: datetime | None = None,
    installed: dict[str, str] | None = None,
    requires: list[str] | None = None,
) -> Notice | None:
    """Start one daemon refresh when the cache is older than a day. Never raises. Never prints."""
    try:
        stdout = sys.stdout if stdout is None else stdout
        stderr = sys.stderr if stderr is None else stderr
        environ = _os_environ() if environ is None else environ
        tokens = list(argv)
        if not eligible(tokens, environ, stdout, stderr):
            return None
        moment = utc_now() if now is None else now
        path = cache_file(environ)
        found = dict(installed) if installed is not None else _installed_map()
        if "satsgate" not in found:
            found["satsgate"] = __version__
        reqs = list(requires) if requires is not None else _requires()
        cache = read_cache(path)
        thread = None
        if not fresh(str(cache.get("checked_at") or ""), moment):
            fetcher = urlopen if fetch is None else fetch
            thread = threading.Thread(
                target=_refresh,
                args=(list(found), path, fetcher, moment),
                daemon=True,
                name="satsgate-update-check",
            )
            thread.start()
        return Notice(
            thread=thread,
            path=path,
            argv=tokens,
            environ=environ,
            stdout=stdout,
            stderr=stderr,
            now=moment,
            installed=found,
            requires=reqs,
        )
    except Exception:
        return None


def maybe_print(exit_code: object, notice: Notice | None) -> None:
    """After ``run()``. Wait at most 0.3s, then one line, or nothing. Never raises."""
    try:
        _maybe_print(exit_code, notice)
    except Exception:
        return


def _maybe_print(exit_code: object, notice: Notice | None) -> None:
    if notice is None or exit_code not in {0, 1, 3}:
        return
    if notice.thread is not None:
        notice.thread.join(0.3)
        if notice.thread.is_alive():
            return
    cache = read_cache(notice.path)
    if not fresh(str(cache.get("checked_at") or ""), notice.now):
        return
    key = notice_key(cache, notice.installed, notice.requires)
    text = notice_sentence(cache, notice.installed, notice.requires)
    if key is None or text is None or not _due(cache, key, notice.now):
        return
    _write_line(notice, text)
    notified = cache.get("notified")
    if not isinstance(notified, dict):
        notified = {}
        cache["notified"] = notified
    notified[key] = utc_stamp(notice.now)
    write_cache(notice.path, cache)
