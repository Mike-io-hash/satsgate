"""Step D2a (satsgate-proxy 0.18.1): HEAD is charged like GET, clean startup errors, the real key source,
log levels next to an MCP server, and the same fixes in the SDK and the proxy."""

from __future__ import annotations

import io
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

import satsgate_proxy.core_client as core_client
import satsgate_proxy.protect as protect_module
import satsgate_sdk.client as sdk_client
from protect_harness import KEY_ENV, ScriptedCore, client
from satsgate_proxy.core_client import seller_line
from satsgate_proxy.protect import ProtectError, protect
from test_satsgate_proxy import World, _client, _load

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
    monkeypatch.setattr(core_client, "_usdc_fallback_logged", False)
    yield
    protect_module._TOOLS.clear()


def _challenges(core: ScriptedCore) -> list[dict]:
    return [body for path, body in core.calls if path.endswith("/challenge")]


def _starlette(ran: list[str]) -> Starlette:
    def weather(request):
        ran.append(request.method)
        return PlainTextResponse("sunny")

    def health(request):
        return PlainTextResponse("ok")

    return Starlette(routes=[Route("/weather", weather), Route("/health", health)])


# --- F4: HEAD ---


@pytest.mark.parametrize("pricing", [{"sats": 10}, {"prices": {"version": 1, "prices": {"/weather": 15}}}])
def test_d2a_protect_head_on_a_priced_route_is_a_402_and_the_handler_does_not_run(pricing: dict) -> None:
    core = ScriptedCore()
    ran: list[str] = []
    app = protect(_starlette(ran), transport=core, **pricing)
    with client(app) as http:
        get = http.get("/weather")
        head = http.head("/weather")
        health = http.head("/health")
    assert get.status_code == 402 and head.status_code == 402
    assert head.headers["www-authenticate"] == get.headers["www-authenticate"]
    assert head.headers["cache-control"] == "no-store"
    assert head.content == b""
    assert ran == []  # before 0.18.1 the HEAD ran the handler for free
    assert health.status_code == 200
    assert [body["resource"] for body in _challenges(core)] == [_challenges(core)[0]["resource"]] * 2


def _unprotected_fastapi_head_status() -> int:
    app = FastAPI()

    @app.get("/weather")
    def weather() -> dict:
        return {"weather": "sunny"}

    with client(app) as http:
        return http.head("/weather").status_code


def _assert_head_follows_installed_fastapi(http, core: ScriptedCore, *, get_status: int = 402) -> None:
    if _unprotected_fastapi_head_status() == 405:
        head = http.head("/weather")
        assert head.status_code == 405
        assert core.calls == []
        return
    get = http.get("/weather")
    head = http.head("/weather")
    assert get.status_code == get_status and head.status_code == 402
    assert head.headers["www-authenticate"] == get.headers["www-authenticate"]
    assert head.content == b""
    assert len(_challenges(core)) == 2


def test_d2a_protect_head_probe_matches_the_installed_fastapi() -> None:
    served = _unprotected_fastapi_head_status() != 405
    assert protect_module._fastapi_serves_head_on_get() is served


def test_d2a_protect_head_on_fastapi_get_route_follows_the_installed_fastapi() -> None:
    core = ScriptedCore()
    app = FastAPI()

    @app.get("/weather")
    def weather() -> dict:
        return {"weather": "sunny"}

    with client(protect(app, sats=10, transport=core)) as http:
        _assert_head_follows_installed_fastapi(http, core)


def test_d2a_protect_head_on_fastapi_get_route_with_prices_file_follows_the_installed_fastapi() -> None:
    core = ScriptedCore()
    app = FastAPI()

    @app.get("/weather")
    def weather() -> dict:
        return {"weather": "sunny"}

    prices = {"version": 1, "prices": {"/weather": 15}}
    with client(protect(app, prices=prices, transport=core)) as http:
        _assert_head_follows_installed_fastapi(http, core)


def test_d2a_protect_head_on_included_router_follows_the_installed_fastapi() -> None:
    from fastapi import APIRouter

    core = ScriptedCore()
    app = FastAPI()
    router = APIRouter()

    @router.get("/weather")
    def weather() -> dict:
        return {"weather": "sunny"}

    app.include_router(router)
    prices = {"version": 1, "prices": {"/weather": 15}}
    with client(protect(app, prices=prices, transport=core)) as http:
        _assert_head_follows_installed_fastapi(http, core)


def test_d2a_paid_head_on_fastapi_get_route_follows_the_installed_fastapi() -> None:
    from satsgate_proxy.protect import paid

    core = ScriptedCore()
    app = FastAPI()

    @app.get("/weather")
    @paid(sats=10)
    def weather() -> dict:
        return {"weather": "sunny"}

    with client(protect(app, transport=core)) as http:
        head = http.head("/weather")
    if _unprotected_fastapi_head_status() == 405:
        assert head.status_code == 405
        assert core.calls == []
    else:
        assert head.status_code == 402
        assert len(_challenges(core)) == 1


def test_d2a_explicit_head_route_is_charged() -> None:
    core = ScriptedCore()
    app = FastAPI()

    @app.head("/weather")
    def weather_head() -> dict:
        return {"weather": "sunny"}

    with client(protect(app, sats=10, transport=core)) as http:
        head = http.head("/weather")
    assert head.status_code == 402
    assert len(_challenges(core)) == 1


@pytest.mark.parametrize("serves_head", [False, True])
def test_d2a_protect_head_decision_covers_both_fastapi_behaviors(monkeypatch: pytest.MonkeyPatch, serves_head: bool) -> None:
    monkeypatch.setattr(protect_module, "_fastapi_serves_head_on_get", lambda: serves_head)
    app = FastAPI()

    @app.get("/weather")
    def weather() -> dict:
        return {"weather": "sunny"}

    guarded = protect(app, sats=10, transport=ScriptedCore())
    with client(guarded):
        stack = guarded.middleware_stack
        while stack is not None and not hasattr(stack, "_resolve"):
            stack = getattr(stack, "app", None)
        assert stack is not None
        matched, _endpoint = stack._resolve(
            {"type": "http", "method": "HEAD", "path": "/weather", "root_path": "", "headers": []}
        )
    assert matched is serves_head


def test_d2a_protect_head_on_fastapi_post_only_is_a_405_without_an_api_call() -> None:
    core = ScriptedCore()
    app = FastAPI()

    @app.post("/weather")
    def weather() -> dict:
        return {"weather": "sunny"}

    with client(protect(app, sats=10, transport=core)) as http:
        assert http.head("/weather").status_code == 405
    assert core.calls == []


def test_d2a_proxy_head_on_a_get_route_is_a_402_and_the_origin_is_not_called(tmp_path: Path, monkeypatch) -> None:
    settings = _load(tmp_path, monkeypatch)
    world = World()
    with _client(settings, world) as http:
        get = http.get("/blog/a")
        head = http.head("/blog/a")
        health = http.head("/health")
        wrong = http.put("/blog/post")
    assert get.status_code == 402 and head.status_code == 402
    assert head.headers["www-authenticate"].startswith("L402 ")
    assert [call["path"] for call in world.up_calls] == ["/health"]
    assert health.status_code == 200
    assert wrong.status_code == 405 and wrong.headers["allow"] == "GET, HEAD, POST"


def test_d2a_proxy_head_does_not_match_a_post_only_route(tmp_path: Path, monkeypatch) -> None:
    from satsgate_proxy.match import match_request
    from test_satsgate_proxy import YAML

    settings = _load(tmp_path, monkeypatch, YAML.replace("methods: [GET, POST]", "methods: [POST]"))
    found = match_request(settings.routes, settings.free_patterns, "HEAD", "/blog/a")
    assert found.kind == "method" and found.allow == ("POST",)
    assert match_request(settings.routes, settings.free_patterns, "HEAD", "/nope").kind == "not_found"


# --- F2: startup errors ---


def test_d2a_protect_error_has_code_fix_and_an_error_line_first(monkeypatch, caplog) -> None:
    monkeypatch.delenv(KEY_ENV)
    with caplog.at_level(logging.ERROR, logger="satsgate_proxy"), pytest.raises(ProtectError) as caught:
        protect(FastAPI(), sats=10)
    error = caught.value
    assert error.error == "missing_api_key" and error.fix == "satsgate init"
    assert str(error) == (
        "The app did not start: SATSGATE_API_KEY is not set, and ./.env does not have it. Run satsgate init in this "
        "folder to create the key and start the app from here, or set it in the app's environment. To run without "
        'charging while you develop, pass enabled=False. error=missing_api_key fix="satsgate init"'
    )
    assert isinstance(error, ValueError)  # ConfigError is a ValueError: old except clauses still catch it
    records = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert [record.getMessage() for record in records] == [str(error)]


@pytest.mark.parametrize(
    ("kwargs", "env_key", "code", "fix"),
    [
        ({"sats": 10}, "sg_account_key_0001", "bad_api_key_format", "satsgate init --replace-api-key"),
        ({"prices": "satsgate-price.json"}, KEY, "prices_file_not_found", "create satsgate-prices.json (format in the README), or fix the path in prices="),
        ({"prices": {"version": 1, "price": {}}}, KEY, "prices_file_invalid", "edit satsgate-prices.json, then start the app again"),
        ({"prices": {"version": 1}, "sats": 10}, KEY, "prices_and_sats", "remove prices= or sats= from protect()"),
        ({"sats": 0}, KEY, "bad_sats", "pass sats=10, for example"),
        ({"sats": 10, "usdc": "maybe"}, KEY, "bad_usdc", 'pass usdc="test", or leave usdc out'),
        ({"sats": 10, "core_timeout": 0}, KEY, "bad_core_timeout", "pass core_timeout=20, or leave it out"),
        ({"sats": 10, "usdc": "test"}, KEY, "usdc_needs_public_url", "set SATSGATE_PUBLIC_URL in .env"),
        ({"sats": 10, "api_url": "ftp://nope"}, KEY, "config_invalid", "correct the value this message names"),
        ({"prices": 5}, KEY, "bad_prices_argument", 'protect(app, prices="satsgate-prices.json")'),
    ],
)
def test_d2a_every_startup_error_ends_with_error_and_fix(monkeypatch, kwargs, env_key, code, fix) -> None:
    monkeypatch.setenv(KEY_ENV, env_key)
    with pytest.raises(ProtectError) as caught:
        protect(FastAPI(), **kwargs)
    assert caught.value.error == code and caught.value.fix == fix
    assert str(caught.value).startswith("The app did not start: ")
    assert str(caught.value).endswith(f' error={code} fix="{fix}"')
    assert str(caught.value).count("error=") == 1
    assert env_key not in str(caught.value)  # never the key
    assert caught.value.__suppress_context__ or caught.value.__context__ is None


def test_d2a_misplaced_paid_has_code_and_fix() -> None:
    from satsgate_proxy.protect import paid

    app = FastAPI()

    @paid(sats=21)
    @app.get("/wrong")
    def wrong() -> dict:
        return {}

    with pytest.raises(ProtectError) as caught:
        protect(app)
    assert caught.value.error == "misplaced_paid" and caught.value.fix == "swap the two decorators"
    assert "@paid is above the route decorator on /wrong." in str(caught.value)


def test_d2a_uncaught_startup_error_prints_the_error_line_and_no_traceback(tmp_path: Path) -> None:
    # D2a printed this line and then one traceback. D2b ends the import after the line (see test_paso_d2b_logs).
    (tmp_path / "main.py").write_text(
        "from fastapi import FastAPI\nfrom satsgate_proxy.protect import protect\napp = protect(FastAPI(), sats=10)\n",
        encoding="utf-8",
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith("SATSGATE_")}
    env["PYTHONPATH"] = os.pathsep.join(str(ROOT / part) for part in ("proxy/src", "sdk/python/src"))
    done = subprocess.run(
        [sys.executable, "-c", "import main"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 3
    lines = done.stderr.splitlines()
    assert lines[0].startswith("ERROR:    The app did not start: SATSGATE_API_KEY is not set")
    assert lines[0].endswith('error=missing_api_key fix="satsgate init"')
    assert "Traceback" not in done.stderr
    assert "direct cause" not in done.stderr
    assert "direct cause" not in done.stderr


# --- F3: the key source ---


def test_d2a_key_error_names_the_variable_when_the_key_is_in_the_environment() -> None:
    assert seller_line("invalid_api_key") == (
        "buyers get a 502 because the project key (sgp_), or a restricted key (sgr_) in an old installation, in SATSGATE_API_KEY does not work. Create a new one and set it "
        'in SATSGATE_API_KEY. error=invalid_api_key fix="satsgate init --replace-api-key"'
    )
    assert seller_line("api_key_revoked", key_env="SHOP_KEY").startswith(
        "buyers get a 502 because the project key (sgp_), or a restricted key (sgr_) in an old installation, in SHOP_KEY does not work. Create a new one and set it in SHOP_KEY."
    )


class _Revoked(ScriptedCore):
    def _challenge(self, body: dict):
        import httpx

        return httpx.Response(401, json={"ok": False, "error": "invalid_api_key"})


def test_d2a_key_error_says_read_from_dotenv_when_protect_read_it_there(monkeypatch, caplog) -> None:
    monkeypatch.delenv(KEY_ENV)
    Path(".env").write_text(f"SATSGATE_API_KEY={KEY}\n", encoding="utf-8")
    core = _Revoked()
    app = protect(_starlette([]), sats=10, transport=core)
    assert app.user_middleware[-1].kwargs["settings"].key_from_dotenv is True
    with caplog.at_level(logging.WARNING, logger="satsgate_proxy"), client(app) as http:
        assert http.get("/weather").status_code == 502
    assert (
        "Satsgate: buyers get a 502 because the project key (sgp_), or a restricted key (sgr_) in an old installation, in SATSGATE_API_KEY (read from ./.env) does not work. "
        'Create a new one. error=invalid_api_key fix="satsgate init --replace-api-key"'
    ) in caplog.text
    assert KEY not in caplog.text


def test_d2a_key_in_the_environment_is_not_marked_as_dotenv(monkeypatch) -> None:
    Path(".env").write_text("SATSGATE_API_KEY=sgr_from_file_0001\n", encoding="utf-8")
    assert protect(_starlette([]), sats=10).user_middleware[-1].kwargs["settings"].key_from_dotenv is False


def test_d2a_proxy_settings_name_the_yaml_variable(tmp_path: Path, monkeypatch) -> None:
    settings = _load(tmp_path, monkeypatch)
    assert settings.api_key_env == "SATSGATE_API_KEY" and settings.key_from_dotenv is False


# --- F5: log levels ---


@pytest.fixture
def fresh_logs(monkeypatch: pytest.MonkeyPatch):
    log = protect_module.log
    monkeypatch.setattr(log, "handlers", [])
    monkeypatch.setattr(log, "propagate", True)
    monkeypatch.setattr(log, "level", logging.NOTSET)
    root = logging.getLogger()

    def set_root(*handlers: logging.Handler) -> None:
        # Called in the test body: pytest adds its capture handlers to the root after fixtures run.
        monkeypatch.setattr(root, "handlers", list(handlers))

    return log, set_root


def _plain(stream=None, fmt: str | None = "%(message)s") -> logging.StreamHandler:
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    if fmt is not None:
        handler.setFormatter(logging.Formatter(fmt))
    return handler


def test_d2a_no_logging_yet_gets_the_uvicorn_prefix(fresh_logs) -> None:
    log, set_root = fresh_logs
    set_root()
    protect_module._visible_logs()
    assert len(log.handlers) == 1 and log.propagate is False
    record = logging.LogRecord("satsgate_proxy", logging.WARNING, __file__, 1, "Satsgate: x", None, None)
    assert log.handlers[0].format(record) == "WARNING:  Satsgate: x"
    record.levelname = "INFO"
    assert log.handlers[0].format(record) == "INFO:     Satsgate: x"


@pytest.mark.parametrize("fmt", ["%(message)s", None])
def test_d2a_plain_console_root_handler_like_mcp_gets_the_prefix(fresh_logs, fmt) -> None:
    log, set_root = fresh_logs
    set_root(_plain(fmt=fmt))
    protect_module._visible_logs()
    assert len(log.handlers) == 1 and log.propagate is False


def _rich_like() -> logging.Handler:
    class RichHandler(logging.StreamHandler):
        pass

    return RichHandler(sys.stderr)


class _JsonFormatter(logging.Formatter):
    pass


@pytest.mark.parametrize(
    "make",
    [
        lambda tmp: _plain(fmt="%(levelname)s %(message)s"),
        lambda tmp: _plain(fmt="%(levelno)s %(message)s"),
        lambda tmp: _rich_like(),
        lambda tmp: logging.FileHandler(tmp / "app.log"),
        lambda tmp: _plain(stream=io.StringIO()),
        lambda tmp: (lambda h: (h.setFormatter(_JsonFormatter("%(message)s")), h)[1])(logging.StreamHandler(sys.stderr)),
    ],
    ids=["levelname", "levelno", "rich", "file", "other-stream", "custom-formatter"],
)
def test_d2a_app_logging_that_is_not_a_plain_console_is_left_alone(fresh_logs, tmp_path: Path, make) -> None:
    log, set_root = fresh_logs
    handler = make(tmp_path)
    set_root(handler)
    protect_module._visible_logs()
    assert log.handlers == [] and log.propagate is True
    handler.close()


def test_d2a_mixed_root_handlers_are_left_alone(fresh_logs, tmp_path: Path) -> None:
    log, set_root = fresh_logs
    file_handler = logging.FileHandler(tmp_path / "app.log")
    set_root(_plain(), file_handler)
    protect_module._visible_logs()
    assert log.handlers == [] and log.propagate is True
    file_handler.close()


def test_d2a_a_handler_on_our_logger_is_left_alone(fresh_logs) -> None:
    log, set_root = fresh_logs
    set_root()
    own = logging.NullHandler()
    log.handlers.append(own)
    protect_module._visible_logs()
    assert log.handlers == [own] and log.propagate is True


# --- one table of fixes ---


def test_d2a_sdk_and_proxy_name_the_same_fixes() -> None:
    proxy_fixes = core_client._FIXES
    for code, command in sdk_client.FIXES.items():
        assert proxy_fixes[code] == command, code
    assert sdk_client.FIXES["invalid_api_key"] == "satsgate init --replace-api-key"
    assert "payee_flagged" not in sdk_client.FIXES and "payee_flagged" not in proxy_fixes
    assert sdk_client.USDC_RETRY_SECONDS == core_client.USDC_RETRY_SECONDS


def test_d2a_fixes_only_name_commands_of_the_published_cli() -> None:
    """D2a ships before satsgate 0.6.0: a fix may only use commands and flags that satsgate 0.5.4 has."""
    allowed = {"satsgate init", "satsgate init --replace-api-key", "satsgate init --usdc", "satsgate status --accept-terms"}
    commands = set(sdk_client.FIXES.values()) | set(core_client._FIXES.values())
    for command in commands:
        if command.startswith("satsgate "):
            assert command in allowed or command.startswith("satsgate init --lightning-address YOUR_NEW_LIGHTNING_ADDRESS"), command
    source = (ROOT / "proxy" / "src" / "satsgate_proxy" / "protect.py").read_text(encoding="utf-8")
    assert "--mode" not in source and "--prices-out" not in source
