"""Run the proxy: ``python -m satsgate_proxy --config satsgate-proxy.yaml``."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading

import uvicorn

from satsgate_proxy import __version__
from satsgate_proxy.app import build_app
from satsgate_proxy.client_ip import CLIENT_IP_LINES
from satsgate_proxy.config import (
    PLATFORM_YAML_ENV,
    ConfigError,
    apply_platform_port,
    key_fingerprint,
    load_settings,
    settings_from_yaml_text,
)
from satsgate_proxy.core_client import fix_command, seller_line


def _check_target(settings) -> tuple[object, int] | None:
    """The first priced HTTP route, else the first priced MCP tool (or the MCP default price)."""
    for route in settings.routes:
        if getattr(route, "mcp", None) is None and int(getattr(route, "price_sats", 0) or 0) > 0:
            return route, int(route.price_sats)
    for route in settings.routes:
        policy = getattr(route, "mcp", None)
        if policy is None:
            continue
        for _name, entry in policy.tools:
            if not entry.free and entry.price_sats > 0:
                return route, int(entry.price_sats)
        if not policy.default.free and policy.default.price_sats > 0:
            return route, int(policy.default.price_sats)
    return None


def self_check(settings, transport=None) -> str:
    """Ask the core for one unpaid challenge on the first priced route or tool and return one log line.

    It never pays, never blocks startup, and never raises. Receipt configs are skipped.
    """
    import httpx

    target = _check_target(settings)
    if target is None or getattr(settings, "mode", "core") == "receipt" or not settings.api_key:
        return "self-check skipped: no priced route or tool."
    route, price = target
    try:
        with httpx.Client(timeout=10.0, transport=transport) as http:
            response = http.post(
                f"{settings.core_base_url.rstrip('/')}/v1/paywall/challenge",
                headers={"X-Api-Key": settings.api_key},
                json={"resource": route.resource, "amount_sats": price},
            )
        body = response.json() if response.content else {}
    except Exception as exc:
        return (
            f"self-check failed: Satsgate at {settings.core_base_url} did not answer ({exc.__class__.__name__}). "
            f"Buyers get a 502 until it does.{fix_command('core_unreachable')}"
        )
    if response.status_code == 200:
        return f"self-check ok: Satsgate answered route {route.name} with an unpaid 402. Nothing was paid."
    error = body.get("error") if isinstance(body, dict) else None
    code = error if isinstance(error, str) and error else None
    return "self-check failed: " + seller_line(
        code,
        http=response.status_code,
        key_env=getattr(settings, "api_key_env", "SATSGATE_API_KEY"),
        key_from_dotenv=getattr(settings, "key_from_dotenv", False),
    )


def log_self_check(log: logging.Logger, line: str) -> None:
    """INFO when the check passed or had nothing to check, WARNING only when it failed."""
    (log.warning if line.startswith("self-check failed") else log.info)(line)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="satsgate-proxy")
    parser.add_argument(
        "--config",
        default=None,
        help=(
            "Path to the YAML config. Defaults to SATSGATE_PROXY_CONFIG or ./satsgate-proxy.yaml. "
            "Ignored when SATSGATE_PROXY_YAML is set. With a file, secrets missing from the environment "
            "are read from ./.env (the environment wins)."
        ),
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    platform_yaml = os.environ.get(PLATFORM_YAML_ENV, "")
    platform_mode = bool(platform_yaml.strip())
    try:
        if platform_mode:
            settings = settings_from_yaml_text(platform_yaml, source=PLATFORM_YAML_ENV)
            settings = apply_platform_port(settings, os.environ.get("PORT"))
        else:
            config_path = (
                args.config
                if args.config is not None
                else os.environ.get("SATSGATE_PROXY_CONFIG", "satsgate-proxy.yaml")
            )
            settings = load_settings(config_path, env_file=".env")
    except ConfigError as exc:
        print(f"satsgate-proxy: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    log = logging.getLogger("satsgate_proxy")
    names = ", ".join(name for name, _value in settings.inject_headers)
    log.info(
        "satsgate-proxy %s listen %s:%s core %s key fp %s upstream %s routes %s inject [%s]",
        __version__,
        settings.host,
        settings.port,
        settings.core_base_url,
        key_fingerprint(settings.api_key),
        settings.upstream_base_url,
        len(settings.routes),
        names,
    )
    log.info("config from %s", PLATFORM_YAML_ENV if platform_mode else "file")
    if settings.dotenv_names:
        log.info("using %s from ./.env", ", ".join(settings.dotenv_names))
    if platform_mode and args.config is not None:
        log.warning("%s is set, so --config %s is ignored.", PLATFORM_YAML_ENV, args.config)
    log.info("%s", CLIENT_IP_LINES[settings.client_ip_source])
    threading.Thread(target=lambda: log_self_check(log, self_check(settings)), daemon=True).start()
    uvicorn.run(build_app(settings), host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
