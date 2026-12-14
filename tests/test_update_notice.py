"""The daily update notice. No network: the fetch is a fake, and the cache is outside the project."""

from __future__ import annotations

import json
import os
import stat
import threading
import time
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path

import pytest

from satsgate import update_notice as notice
from satsgate.ui import strip_ansi

_NOW = datetime(2026, 12, 13, 20, 15, tzinfo=timezone.utc)


@pytest.fixture
def home(tmp_path, monkeypatch):
    cache = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.delenv("SATSGATE_NO_UPDATE_CHECK", raising=False)
    monkeypatch.delenv("NO_UPDATE_NOTIFIER", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    for name in ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "UV_INDEX_URL", "UV_DEFAULT_INDEX", "UV_EXTRA_INDEX_URL", "UV_INDEX"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(notice, "_editable", lambda: False)
    monkeypatch.setattr("satsgate.ui._real_terminal", lambda stream: True)
    monkeypatch.setattr("satsgate.ui.shutil.get_terminal_size", lambda fallback=(): os.terminal_size((100, 40)))
    return cache


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _seed(path: Path, *, latest="0.16.0", installed_checked: datetime | None = None, notified: dict | None = None, etag='"abc"') -> None:
    moment = installed_checked or _NOW
    body = {
        "schema": 1,
        "checked_at": _stamp(moment),
        "packages": {"satsgate": {"latest": latest, "etag": etag}},
        "notified": notified or {},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body), encoding="utf-8")


def _run(argv, *, exit_code=0, installed=None, fetch=None, now=None, environ=None):
    out, err = StringIO(), StringIO()
    started = notice.maybe_start(
        argv,
        stdout=out,
        stderr=err,
        environ=environ if environ is not None else os.environ,
        fetch=fetch,
        now=now or _NOW,
        installed=installed or {"satsgate": "0.15.1", "satsgate-sdk": "0.11.2", "satsgate-proxy": "0.21.1"},
        requires=["satsgate-sdk>=0.11.2,<0.12", "satsgate-proxy>=0.21.1,<0.22"],
    )
    notice.maybe_print(exit_code, started)
    return out.getvalue(), err.getvalue(), started


def test_cache_path_is_outside_the_project_and_mode_0600(tmp_path, monkeypatch) -> None:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    path = notice.cache_file()
    assert project not in path.parents and path.name == "update-check.json"
    notice.write_cache(path, notice.empty_cache())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    root = Path(__file__).resolve().parents[1]
    assert "SATSGATE_NO_UPDATE_CHECK" in (root / "cli/src/satsgate/update_notice.py").read_text(encoding="utf-8")
    assert "SATSGATE_NO_UPDATE_CHECK" not in (root / "docker-compose.yml").read_text(encoding="utf-8")


def test_shown_once_per_version_per_day(home) -> None:
    _seed(notice.cache_file(), latest="0.16.0")
    _out, err, _started = _run(["init"])
    assert "A new Satsgate version is available: 0.15.1 -> 0.16.0." in err
    assert "run: satsgate update" in err
    _out, again, _started = _run(["price"])
    assert again == ""
    # a day later, the same version is said again; the cache itself is still fresh
    later = _NOW + timedelta(hours=25)
    saved = json.loads(notice.cache_file().read_text(encoding="utf-8"))
    saved["checked_at"] = _stamp(later)
    notice.cache_file().write_text(json.dumps(saved), encoding="utf-8")
    _out, err, _started = _run(["status"], now=later)
    assert "0.15.1 -> 0.16.0" in err


def test_not_shown_for_the_off_switches(home, monkeypatch) -> None:
    _seed(notice.cache_file())
    cases = [
        ["init", "--json"],
        ["help"],
        ["--version"],
        ["update"],
        ["upgrade"],
        [],
    ]
    for argv in cases:
        _out, err, started = _run(argv)
        assert started is None and err == "", argv
    monkeypatch.setenv("CI", "1")
    _out, err, started = _run(["init"])
    assert started is None and err == ""
    monkeypatch.setenv("CI", "")
    monkeypatch.setenv("SATSGATE_NO_UPDATE_CHECK", "1")
    _out, err, started = _run(["init"])
    assert started is None
    monkeypatch.setenv("SATSGATE_NO_UPDATE_CHECK", "0")
    _out, err, started = _run(["init"])
    assert "0.16.0" in err
    monkeypatch.delenv("SATSGATE_NO_UPDATE_CHECK")
    monkeypatch.setenv("NO_UPDATE_NOTIFIER", "1")
    _out, err, started = _run(["init"])
    assert started is None
    monkeypatch.delenv("NO_UPDATE_NOTIFIER")
    monkeypatch.setenv("TERM", "dumb")
    _out, err, started = _run(["init"])
    assert started is None
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("PIP_INDEX_URL", "https://example.invalid/simple")
    _out, err, started = _run(["init"])
    assert started is None
    monkeypatch.delenv("PIP_INDEX_URL")
    monkeypatch.setattr(notice, "_editable", lambda: True)
    _out, err, started = _run(["init"])
    assert started is None
    monkeypatch.setattr(notice, "_editable", lambda: False)
    monkeypatch.setattr("satsgate.ui._real_terminal", lambda stream: False)
    _out, err, started = _run(["init"])
    assert started is None


def test_exit_2_and_130_do_not_print(home) -> None:
    _seed(notice.cache_file())
    for code in (2, 130):
        _out, err, _started = _run(["init"], exit_code=code)
        assert err == ""
    _out, err, _started = _run(["init"], exit_code=1)
    assert "0.16.0" in err


def test_304_restores_requires_dist() -> None:
    dist = ["satsgate-sdk>=0.11.2,<0.12", "satsgate-proxy>=0.21.1,<0.23"]
    payload = {
        "info": {"version": "0.16.1", "requires_python": ">=3.10", "requires_dist": dist, "yanked": False},
        "releases": {"0.16.1": [{"yanked": False}]},
    }

    def fetch_200(request, timeout):
        return notice.HttpResult(200, {"ETag": '"abc"'}, json.dumps(payload).encode())

    first = notice.lookup_package("satsgate", timeout=1, fetch=fetch_200, cache={})
    assert first.requires_dist == dist
    cache: dict = {}
    notice.remember(cache, "satsgate", first)
    assert cache["packages"]["satsgate"]["requires_dist"] == dist

    def fetch_304(request, timeout):
        return notice.HttpResult(304, {}, b"")

    again = notice.lookup_package("satsgate", timeout=1, fetch=fetch_304, cache=cache)
    assert again.latest == "0.16.1" and again.requires_dist == dist


def test_304_without_requires_dist_leaves_it_empty() -> None:
    cache = {"packages": {"satsgate": {"latest": "0.16.1", "etag": "abc"}}}

    def fetch(request, timeout):
        return notice.HttpResult(304, {}, b"")

    again = notice.lookup_package("satsgate", timeout=1, fetch=fetch, cache=cache)
    assert again.error is None and again.latest == "0.16.1" and again.requires_dist is None


def test_304_keeps_the_cached_latest(home) -> None:
    stale = _NOW - timedelta(hours=25)
    _seed(notice.cache_file(), latest="0.16.0", installed_checked=stale)

    def fetch(request, timeout):
        assert request.get_header("If-none-match") == '"abc"'
        return notice.HttpResult(304, {"ETag": '"abc"'}, b"")

    _out, err, _started = _run(["init"], fetch=fetch)
    assert "0.15.1 -> 0.16.0" in err
    saved = json.loads(notice.cache_file().read_text(encoding="utf-8"))
    assert saved["packages"]["satsgate"]["latest"] == "0.16.0"


def test_network_failure_is_silent(home) -> None:
    stale = _NOW - timedelta(hours=30)

    def fetch(request, timeout):
        raise TimeoutError("down")

    _seed(notice.cache_file(), latest="0.9.0", installed_checked=stale)
    _out, err, _started = _run(["init"], fetch=fetch)
    assert err == ""


def test_main_thread_waits_at_most_0_3_seconds(home) -> None:
    def fetch(request, timeout):
        time.sleep(2)
        return notice.HttpResult(None, {}, b"", "network")

    started = time.monotonic()
    _out, err, _handle = _run(["init"], fetch=fetch, installed={"satsgate": "0.15.1"})
    elapsed = time.monotonic() - started
    assert elapsed < 0.6
    assert err == ""
    # the daemon must not keep the process waiting
    daemons = [thread for thread in threading.enumerate() if thread.name == "satsgate-update-check"]
    assert daemons and all(thread.daemon for thread in daemons)


def test_proxy_notice_only_inside_the_cli_range(home) -> None:
    path = notice.cache_file()
    body = {
        "schema": 1,
        "checked_at": _stamp(_NOW),
        "packages": {
            "satsgate": {"latest": "0.15.1", "etag": "a"},
            "satsgate-proxy": {"latest": "0.21.2", "etag": "b"},
            "satsgate-sdk": {"latest": "9.0.0", "etag": "c"},
        },
        "notified": {},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body), encoding="utf-8")
    _out, err, _started = _run(
        ["init"],
        installed={"satsgate": "0.15.1", "satsgate-sdk": "0.11.2", "satsgate-proxy": "0.21.1"},
    )
    assert "satsgate-proxy 0.21.1 -> 0.21.2" in err
    assert "9.0.0" not in err


def test_unparseable_requirement_does_not_notify(home) -> None:
    assert notice.version_allowed(["satsgate-proxy>=0.21.1,<0.22"], "satsgate-proxy", "0.21.2") is True
    assert notice.version_allowed(["satsgate-proxy>=0.21.1,<0.22"], "satsgate-proxy", "0.22.0") is False
    assert notice.version_allowed(["satsgate-sdk~=0.11.2"], "satsgate-sdk", "0.11.3") is False
    path = notice.cache_file()
    body = {
        "schema": 1,
        "checked_at": _stamp(_NOW),
        "packages": {"satsgate": {"latest": "0.15.1", "etag": "a"}, "satsgate-sdk": {"latest": "0.11.3", "etag": "b"}},
        "notified": {},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body), encoding="utf-8")
    out, err = StringIO(), StringIO()
    started = notice.maybe_start(
        ["init"],
        stdout=out,
        stderr=err,
        fetch=None,
        now=_NOW,
        installed={"satsgate": "0.15.1", "satsgate-sdk": "0.11.2"},
        requires=["satsgate-sdk~=0.11.2"],
    )
    notice.maybe_print(0, started)
    assert err.getvalue() == ""


def test_dim_on_color_and_plain_on_no_color(home, monkeypatch) -> None:
    _seed(notice.cache_file())
    _out, err, _started = _run(["init"])
    assert "\x1b[2m" in err and "\x1b[0m" in err
    assert strip_ansi(err).startswith("A new Satsgate version is available:")
    # reset the notified stamp by rewriting the cache, then NO_COLOR
    _seed(notice.cache_file())
    monkeypatch.setenv("NO_COLOR", "1")
    _out, err, _started = _run(["init"])
    assert "\x1b[" not in err
    assert "0.15.1 -> 0.16.0" in err


def test_satsgate_lookup_is_saved_before_the_next_package(home) -> None:
    gate = threading.Event()

    def fetch(request, timeout):
        name = request.full_url.split("/pypi/")[1].split("/")[0]
        if name == "satsgate":
            payload = {
                "info": {"version": "0.16.0", "requires_python": ">=3.10", "yanked": False},
                "releases": {"0.16.0": [{"yanked": False}]},
            }
            return notice.HttpResult(200, {"ETag": "e"}, json.dumps(payload).encode())
        gate.wait(timeout=5)
        return notice.HttpResult(None, {}, b"", "network")

    path = notice.cache_file()
    thread = threading.Thread(
        target=notice._refresh,
        args=(["satsgate", "satsgate-proxy"], path, fetch, _NOW),
        daemon=True,
    )
    thread.start()
    saved = None
    for _ in range(50):
        if path.is_file():
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved.get("packages", {}).get("satsgate", {}).get("latest") == "0.16.0" and saved.get("checked_at"):
                break
        time.sleep(0.05)
    else:
        raise AssertionError("the cache was not written after the satsgate lookup")
    assert saved is not None
    assert "satsgate-proxy" not in saved["packages"]
    gate.set()
    thread.join(2)


def test_invalid_cache_is_empty(tmp_path) -> None:
    path = tmp_path / "update-check.json"
    path.write_text("not json", encoding="utf-8")
    assert notice.read_cache(path)["packages"] == {}
    path.write_text(json.dumps({"schema": 2}), encoding="utf-8")
    assert notice.read_cache(path)["schema"] == 1
