"""satsgate-proxy 0.18.2: three log and startup frictions found in a real install of 0.18.1.

1. A start error ends an uncaught import with the ERROR line, not a traceback.
2. A seller problem that fails every buyer request is logged once per window, with a count.
3. The stock ``rich`` handler of ``mcp`` no longer wraps the startup lines over several rows.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

import satsgate_proxy.core_client as core_client
import satsgate_proxy.protect as protect_module
from protect_harness import KEY_ENV, ScriptedCore, client
from satsgate_proxy.protect import ProtectError, protect

ROOT = Path(__file__).resolve().parents[1]
KEY = "sgr_test_only_0001"
API = "http://127.0.0.1:9"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv(KEY_ENV, KEY)
    monkeypatch.setenv("SATSGATE_API_URL", API)
    monkeypatch.delenv("SATSGATE_PUBLIC_URL", raising=False)
    monkeypatch.chdir(tmp_path)  # no stray .env
    protect_module._TOOLS.clear()
    core_client._usdc_paused.clear()
    core_client._quiet.clear()
    yield
    protect_module._TOOLS.clear()
    core_client._quiet.clear()


def _run_main(tmp_path: Path, source: str, *, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    (tmp_path / "main.py").write_text(source, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("SATSGATE_")}
    env["PYTHONPATH"] = os.pathsep.join(str(ROOT / part) for part in ("proxy/src", "sdk/python/src"))
    env.update(extra_env or {})
    return subprocess.run(
        [sys.executable, "-c", "import main"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60
    )


APP = "from fastapi import FastAPI\nfrom satsgate_proxy.protect import protect\napp = protect(FastAPI(), sats=10)\n"


def test_d2b_uncaught_start_error_is_one_error_line_and_exit_3(tmp_path: Path) -> None:
    done = _run_main(tmp_path, APP)
    assert done.returncode == 3
    lines = done.stderr.splitlines()
    assert len(lines) == 1, done.stderr
    assert lines[0].startswith("ERROR:    The app did not start: SATSGATE_API_KEY is not set")
    assert lines[0].endswith('error=missing_api_key fix="satsgate init"')
    assert "Traceback" not in done.stderr and done.stdout == ""


def test_d2b_uncaught_start_error_with_the_apps_own_file_logging_still_prints_the_message(tmp_path: Path) -> None:
    source = (
        "import logging\nlogging.basicConfig(filename='app.log', level=logging.INFO, format='%(levelname)s %(message)s')\n"
        + APP
    )
    done = _run_main(tmp_path, source)
    assert done.returncode == 3
    lines = done.stderr.splitlines()
    assert len(lines) == 1 and lines[0].startswith("The app did not start: SATSGATE_API_KEY is not set")
    assert lines[0].endswith('error=missing_api_key fix="satsgate init"')
    assert "Traceback" not in done.stderr
    assert "ERROR The app did not start" in (tmp_path / "app.log").read_text(encoding="utf-8")


def test_d2b_a_caught_start_error_is_the_same_error_as_before(tmp_path: Path) -> None:
    source = (
        "from fastapi import FastAPI\nfrom satsgate_proxy.protect import protect, ProtectError\n"
        "try:\n    protect(FastAPI(), sats=10)\nexcept ProtectError as exc:\n"
        "    print('caught', exc.error, exc.fix, isinstance(exc, ValueError), isinstance(exc, Exception))\n"
    )
    done = _run_main(tmp_path, source)
    assert done.returncode == 0 and done.stdout.strip() == "caught missing_api_key satsgate init True True"


def test_d2b_start_error_can_still_be_caught_by_every_old_clause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV)
    for clause in (ProtectError, ValueError, Exception):
        with pytest.raises(clause) as caught:
            protect(FastAPI(), sats=10)
        assert isinstance(caught.value, ProtectError) and caught.value.error == "missing_api_key"
        assert isinstance(caught.value, SystemExit)


def test_d2b_start_error_does_not_end_an_interactive_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV)
    monkeypatch.setattr(sys, "ps1", ">>> ", raising=False)
    with pytest.raises(ProtectError) as caught:
        protect(FastAPI(), sats=10)
    assert not isinstance(caught.value, SystemExit) and type(caught.value) is ProtectError


def test_d2b_start_error_in_another_thread_is_a_plain_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV)
    seen: list[BaseException] = []

    def work() -> None:
        try:
            protect(FastAPI(), sats=10)
        except BaseException as exc:  # noqa: BLE001 - the test looks at the type
            seen.append(exc)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    assert len(seen) == 1 and type(seen[0]) is ProtectError


def test_d2b_start_error_inside_a_running_loop_still_ends_the_import(monkeypatch: pytest.MonkeyPatch) -> None:
    """uvicorn --reload and --workers import the app inside the event loop."""
    monkeypatch.delenv(KEY_ENV)

    async def run() -> BaseException:
        try:
            protect(FastAPI(), sats=10)
        except ProtectError as exc:
            return exc
        raise AssertionError("no error")

    assert isinstance(asyncio.run(run()), SystemExit)


def test_d2b_errors_that_are_not_start_errors_keep_their_type() -> None:
    app = FastAPI()
    protect(app, sats=10)
    with pytest.raises(ProtectError) as caught:
        protect(app, sats=10)
    assert type(caught.value) is ProtectError
    with pytest.raises(TypeError):
        protect(object(), sats=10)


def test_d2b_the_message_is_printed_once_and_the_exit_code_is_3(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """3 is the boot-failure code of uvicorn and gunicorn (gunicorn starts the worker again on any other)."""
    monkeypatch.delenv(KEY_ENV)
    log = protect_module.log
    cases = (
        ("stderr", lambda: [logging.StreamHandler(sys.stderr)], True, 1),
        ("stdout", lambda: [logging.StreamHandler(sys.stdout)], True, 1),
        ("other stream", lambda: [logging.StreamHandler(io.StringIO())], True, 1),
        ("file", lambda: [logging.FileHandler(os.devnull)], True, 1),
        ("no handler reaches it", lambda: [logging.NullHandler()], False, 1),
    )
    for name, make, propagate, expected in cases:
        monkeypatch.setattr(log, "handlers", make())
        monkeypatch.setattr(log, "propagate", propagate)
        monkeypatch.setattr(logging.getLogger(), "handlers", [])
        capsys.readouterr()
        with pytest.raises(ProtectError) as caught:
            protect(FastAPI(), sats=10)
        assert caught.value.code == protect_module.START_FAILURE_EXIT_CODE == 3, name
        out = capsys.readouterr()
        assert (out.err + out.out).count("The app did not start") == expected, name
    monkeypatch.setattr(log, "disabled", True)
    monkeypatch.setattr(log, "handlers", [logging.StreamHandler(sys.stderr)])
    capsys.readouterr()
    with pytest.raises(ProtectError):
        protect(FastAPI(), sats=10)
    assert capsys.readouterr().err.count("The app did not start") == 1


def test_d2b_start_failure_exit_code_matches_gunicorn_boot_failure() -> None:
    # gunicorn treats exit code 3 as "Worker failed to boot" and does not start the worker again.
    # Any other code makes gunicorn start the worker again, over and over.
    assert protect_module.START_FAILURE_EXIT_CODE == 3


def test_d2b_gunicorn_worker_exits_3_and_prints_no_traceback(tmp_path: Path) -> None:
    pytest.importorskip("gunicorn")
    pytest.importorskip("uvicorn")
    (tmp_path / "main.py").write_text(APP, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("SATSGATE_")}
    env["PYTHONPATH"] = os.pathsep.join(str(ROOT / part) for part in ("proxy/src", "sdk/python/src"))
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "gunicorn",
            "-w",
            "1",
            "-k",
            "uvicorn.workers.UvicornWorker",
            "--bind",
            "127.0.0.1:0",
            "main:app",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 3, done.stderr
    assert "Traceback" not in done.stderr
    assert "The app did not start: SATSGATE_API_KEY is not set" in done.stderr


def test_e_hypercorn_prints_one_error_line_and_no_traceback(tmp_path: Path) -> None:
    """hypercorn ends with code 0 on a failed boot (its own behavior, same before 0.18.2). The line is still one ERROR."""
    pytest.importorskip("hypercorn")
    (tmp_path / "main.py").write_text(APP, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("SATSGATE_")}
    env["PYTHONPATH"] = os.pathsep.join(str(ROOT / part) for part in ("proxy/src", "sdk/python/src"))
    done = subprocess.run(
        [sys.executable, "-m", "hypercorn", "--bind", "127.0.0.1:0", "main:app"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "Traceback" not in done.stderr + done.stdout
    assert (done.stderr + done.stdout).count("The app did not start: SATSGATE_API_KEY is not set") == 1
    assert done.returncode in (0, 3)


class _Revoked(ScriptedCore):
    def _challenge(self, body: dict):
        return httpx.Response(401, json={"ok": False, "error": "invalid_api_key"})


def _app(transport: httpx.AsyncBaseTransport) -> Starlette:
    def weather(request):
        return PlainTextResponse("sunny")

    return protect(Starlette(routes=[Route("/weather", weather)]), sats=10, transport=transport)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch):
    now = [1000.0]
    monkeypatch.setattr(core_client, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


KEY_LINE = (
    "Satsgate: buyers get a 502 because the project key (sgp_), or a restricted key (sgr_) in an old installation, in SATSGATE_API_KEY does not work. Create a new one and "
    'set it in SATSGATE_API_KEY. error=invalid_api_key fix="satsgate init --replace-api-key"'
)


def _warnings(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]


def test_d2b_a_bad_key_is_logged_once_with_the_same_text_as_before(caplog, clock) -> None:
    with caplog.at_level(logging.WARNING, logger="satsgate_proxy"), client(_app(_Revoked())) as http:
        codes = [http.get("/weather").status_code for _ in range(12)]
    assert codes == [502] * 12
    assert _warnings(caplog) == [KEY_LINE]
    assert KEY not in caplog.text


def test_d2b_after_the_window_the_line_comes_back_with_the_count(caplog, clock) -> None:
    with caplog.at_level(logging.WARNING, logger="satsgate_proxy"), client(_app(_Revoked())) as http:
        for _ in range(12):
            http.get("/weather")
            clock[0] += 1
        clock[0] += core_client.QUIET_SECONDS
        http.get("/weather")
        http.get("/weather")
    assert _warnings(caplog) == [KEY_LINE, KEY_LINE + " (11 more in the last 5 minutes)"]


def test_d2b_a_window_with_no_repeats_adds_no_count(caplog, clock) -> None:
    with caplog.at_level(logging.WARNING, logger="satsgate_proxy"), client(_app(_Revoked())) as http:
        http.get("/weather")
        clock[0] += core_client.QUIET_SECONDS + 1
        http.get("/weather")
    assert _warnings(caplog) == [KEY_LINE, KEY_LINE]


def test_d2b_each_problem_and_each_key_has_its_own_window(caplog, clock, monkeypatch: pytest.MonkeyPatch) -> None:
    down = ScriptedCore()
    down.mode = "down"
    with caplog.at_level(logging.WARNING, logger="satsgate_proxy"):
        with client(_app(_Revoked())) as http:
            http.get("/weather")
            http.get("/weather")
        with client(_app(down)) as http:
            http.get("/weather")
            http.get("/weather")
        monkeypatch.setenv(KEY_ENV, "sgr_test_only_0002")
        with client(_app(_Revoked())) as http:
            http.get("/weather")
            http.get("/weather")
    lines = _warnings(caplog)
    assert [line for line in lines if "restricted key" in line] == [KEY_LINE, KEY_LINE]
    assert len([line for line in lines if "did not answer" in line]) == 1


def test_d2b_core_unreachable_and_timeout_are_limited_too(caplog, clock) -> None:
    class Timeout(ScriptedCore):
        async def handle_async_request(self, request):
            raise httpx.ReadTimeout("slow")

    with caplog.at_level(logging.WARNING, logger="satsgate_proxy"), client(_app(Timeout())) as http:
        for _ in range(5):
            assert http.get("/weather").status_code == 502
    lines = _warnings(caplog)
    assert len(lines) == 1 and "did not answer in time" in lines[0]
    assert lines[0].endswith('error=core_unreachable fix="check the Satsgate API URL and the network"')


def test_d2b_the_table_of_windows_stays_small(clock) -> None:
    for number in range(core_client._QUIET_MAX * 3):
        core_client._log_seller_problem(f"key-{number}", "invalid_api_key", "x")
    assert len(core_client._quiet) <= core_client._QUIET_MAX
    clock[0] += core_client.QUIET_SECONDS + 1
    core_client._log_seller_problem("another", "invalid_api_key", "x")
    assert len(core_client._quiet) < core_client._QUIET_MAX


@pytest.fixture
def fresh_logs(monkeypatch: pytest.MonkeyPatch):
    log = protect_module.log
    monkeypatch.setattr(log, "handlers", [])
    monkeypatch.setattr(log, "propagate", True)
    monkeypatch.setattr(log, "level", logging.NOTSET)
    root = logging.getLogger()

    def set_root(*handlers: logging.Handler) -> None:
        monkeypatch.setattr(root, "handlers", list(handlers))

    return log, set_root


def _stock_rich_like(stream=None) -> logging.Handler:
    class RichHandler(logging.StreamHandler):
        pass

    RichHandler.__module__ = "rich.logging"
    handler = RichHandler(stream if stream is not None else sys.stderr)
    handler.console = SimpleNamespace(file=handler.stream)  # type: ignore[attr-defined]
    return handler


def test_d2b_the_stock_rich_handler_gets_our_own_plain_lines(fresh_logs) -> None:
    log, set_root = fresh_logs
    set_root(_stock_rich_like())
    protect_module._visible_logs()
    assert len(log.handlers) == 1 and log.propagate is False


def test_d2b_a_rich_handler_the_app_made_is_left_alone(fresh_logs) -> None:
    log, set_root = fresh_logs

    class Mine(type(_stock_rich_like())):
        pass

    handler = Mine(sys.stderr)
    handler.console = SimpleNamespace(file=sys.stderr)  # type: ignore[attr-defined]
    for item in (handler, _stock_rich_like(io.StringIO())):
        set_root(item)
        protect_module._visible_logs()
        assert log.handlers == [] and log.propagate is True


def test_d2b_a_class_named_rich_handler_from_another_module_is_left_alone(fresh_logs) -> None:
    log, set_root = fresh_logs
    handler = _stock_rich_like()
    type(handler).__module__ = "my_app.logs"
    set_root(handler)
    protect_module._visible_logs()
    assert log.handlers == [] and log.propagate is True


def test_d2b_stock_rich_next_to_another_handler_is_left_alone(fresh_logs, tmp_path: Path) -> None:
    log, set_root = fresh_logs
    file_handler = logging.FileHandler(tmp_path / "app.log")
    set_root(_stock_rich_like(), file_handler)
    protect_module._visible_logs()
    assert log.handlers == [] and log.propagate is True
    file_handler.close()


def test_d2b_with_the_real_rich_handler_the_ready_line_is_one_line(tmp_path: Path) -> None:
    pytest.importorskip("rich")
    source = (
        "import logging\nfrom rich.console import Console\nfrom rich.logging import RichHandler\n"
        "logging.basicConfig(level=logging.INFO, format='%(message)s', handlers=[RichHandler(console=Console(stderr=True), rich_tracebacks=True)])\n"
        "from starlette.applications import Starlette\nfrom satsgate_proxy.protect import protect\n"
        "app = protect(Starlette(), sats=10, api_url='http://127.0.0.1:9')\n"
    )
    done = _run_main(tmp_path, source, extra_env={KEY_ENV: KEY, "COLUMNS": "80"})
    assert done.returncode == 0, done.stderr
    lines = done.stderr.splitlines()
    assert len(lines) == 1, done.stderr
    assert lines[0].startswith("INFO:     satsgate protect ready: every route 10 sats except the usual free paths. USDC off.")
    assert "protect.py" not in done.stderr
