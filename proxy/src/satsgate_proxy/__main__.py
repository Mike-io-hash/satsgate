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
from satsgate_proxy.config import ConfigError, key_fingerprint, load_settings
from satsgate_proxy.core_client import seller_fix


def self_check(settings, transport=None) -> str:
    """Ask the core for one unpaid challenge on the first priced HTTP route and return one log line.

    It never pays, never blocks startup, and never raises. MCP-only and receipt configs are skipped.
    """
    import httpx

    route = next(
        (r for r in settings.routes if getattr(r, "mcp", None) is None and int(getattr(r, "price_sats", 0) or 0) > 0),
        None,
    )
    if route is None or getattr(settings, "mode", "core") == "receipt" or not settings.api_key:
        return "self-check skipped: no priced HTTP route"
    try:
        with httpx.Client(timeout=10.0, transport=transport) as http:
            response = http.post(
                f"{settings.core_base_url.rstrip('/')}/v1/paywall/challenge",
                headers={"X-Api-Key": settings.api_key},
                json={"resource": route.resource, "amount_sats": int(route.price_sats)},
            )
        body = response.json() if response.content else {}
    except Exception as exc:
        return f"self-check: the core at {settings.core_base_url} did not answer ({exc.__class__.__name__}). Buyers get a 502 until it does"
    if response.status_code == 200:
        return "self-check ok: the core made an unpaid 402 for route " + str(route.name) + ". Nothing was paid"
    error = body.get("error") if isinstance(body, dict) else None
    return f"self-check failed: core http {response.status_code} error {error or 'unavailable'}{seller_fix(error)}"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="satsgate-proxy")
    parser.add_argument(
        "--config",
        default=os.environ.get("SATSGATE_PROXY_CONFIG", "satsgate-proxy.yaml"),
        help="Path to the YAML config. Defaults to SATSGATE_PROXY_CONFIG or ./satsgate-proxy.yaml.",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    try:
        settings = load_settings(args.config)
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
    threading.Thread(target=lambda: log.warning(self_check(settings)), daemon=True).start()
    uvicorn.run(build_app(settings), host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
