"""`satsgate init --target cloudflare`: the files a Cloudflare Python Worker needs and the command that deploys it.

protect mode only (API or MCP): the Satsgate proxy does not run on Cloudflare. init writes files and prints
commands; it never runs wrangler or reads a Cloudflare token. The key is never written to a deployed file:
the deploy command sends it from .env as a Worker secret.

Every limit and error text here was measured on Cloudflare (wrangler 4.172.1, December 2026), except the
workers.dev subdomain texts, copied from wrangler's source (wrangler-dist/cli.js, getRegistrationWarning).
"""

from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path

from . import __version__
from . import fly as fly_deploy

MARKER = "// wrangler.jsonc written by `satsgate init --target cloudflare`."
WORKER_MARKER = "# src/worker.py written by `satsgate init --target cloudflare`."
PYPROJECT_MARKER = "# pyproject.toml written by `satsgate init --target cloudflare`."
WRANGLER = "wrangler.jsonc"
WORKER = "src/worker.py"
PYPROJECT = "pyproject.toml"
PRICES = "src/satsgate-prices.json"
ENTRY = "server:app"
HTTPX_PIN = "httpx==0.28.1"
DEPLOY = "uvx --from workers-py pywrangler deploy"
DEPLOY_WITH_KEY = f"grep -E '^SATSGATE_API_KEY=' .env | {DEPLOY} --secrets-file /dev/stdin"
DEPLOY_WINDOWS = f"{DEPLOY} --secrets-file .env"
DEV = "uvx --from workers-py pywrangler dev"
PLANS_URL = "https://dash.cloudflare.com/?to=/:account/workers/plans"
ONBOARDING_URL = "https://dash.cloudflare.com/?to=/:account/workers/onboarding"
DOC = "https://github.com/Mike-io-hash/satsgate/blob/main/docs/deploy-cloudflare.md"
_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

MODE_LINE = (
    "Mode: protect, inside your Python app, running on Cloudflare Workers. "
    "The Satsgate proxy does not run on Cloudflare; for the proxy use --target fly."
)
PAID_LINE = (
    "Before you start: taking payments on Cloudflare needs the Workers Paid plan (5 USD a month). "
    "A paid request uses about 15 to 170 ms of CPU (an MCP call up to about 600 ms) and the Free plan allows 10 ms, so on Free buyers get errors such as 1102. "
    f"Switch here: {PLANS_URL}"
)
PAID_REMINDER = f"Plan: switch to Workers Paid (5 USD a month) before you take payments; on Free, buyers get errors such as 1102. {PLANS_URL}"
PAID_NOTE = (
    "Taking payments needs Workers Paid (5 USD a month): a paid request uses about 15 to 170 ms of CPU (an MCP call "
    f"up to about 600 ms) and Workers Free allows 10 ms, so buyers would get errors such as 1102. Switch: {PLANS_URL}"
)
REQUIRES = [
    "uv and Node.js installed",
    "wrangler signed in (npx wrangler whoami)",
    "Workers Paid plan (5 USD a month) to take payments",
]
MSG_PROXY = (
    "The Satsgate proxy does not run on Cloudflare. Use --target fly for the proxy, "
    "or --mode protect for a Python app on Workers."
)
FIX_PROXY = "satsgate init --target fly"
MSG_SDK = "sdk mode is not covered on Cloudflare yet. Use --mode protect, or --target fly."
FIX_SDK = "satsgate init --target cloudflare --mode protect"
MSG_DOCKER = "--docker writes a compose file and --target cloudflare writes wrangler.jsonc. Use one."
FIX_DOCKER = "satsgate init --target cloudflare"
MSG_NAME = "A Worker name uses lowercase letters, numbers and dashes, up to 63 characters."
FIX_NAME = "satsgate init --json --target cloudflare --app-name my-api-satsgate --lightning-address you@wallet.example"


def on_windows() -> bool:
    """Windows without WSL has no grep or /dev/stdin: the deploy reads the secrets from .env itself."""
    return os.name == "nt"


def valid_worker_name(name: str) -> bool:
    return bool(_NAME.fullmatch(name))


def worker_name_from(folder: str) -> str:
    """`<folder slug>-satsgate`, at most 63 characters. Worker names are per account, so no random suffix."""
    tail = "-satsgate"
    base = fly_deploy._slug(folder)[: 63 - len(tail)].strip("-")
    return f"{base}{tail}" if base else "my-api-satsgate"


def render_wrangler(name: str, today: date | None = None) -> str:
    day = (today or date.today()).isoformat()
    return (
        f"{MARKER} The key is not here: it goes to Cloudflare as a Worker secret.\n"
        "{\n"
        f'  "name": "{name}",\n'
        '  "main": "src/worker.py",\n'
        f'  "compatibility_date": "{day}",\n'
        '  "compatibility_flags": ["python_workers"],\n'
        '  "secrets": { "required": ["SATSGATE_API_KEY"] },\n'
        '  "rules": [{ "type": "Text", "globs": ["**/satsgate-prices.json"], "fallthrough": true }],\n'
        '  "observability": { "enabled": true }\n'
        "}\n"
    )


def render_worker() -> str:
    return (
        f"{WORKER_MARKER} Cloudflare runs this file.\n"
        '# Your code stays in src/server.py. If your file or object has another name, change "server:app" below.\n'
        "from satsgate.cloudflare import entrypoint\n"
        "\n"
        f'Default = entrypoint("{ENTRY}")\n'
    )


def render_pyproject(name: str, kind: str) -> str:
    framework = '"mcp",' if kind == "mcp" else '"fastapi",'
    return (
        f"{PYPROJECT_MARKER} pywrangler installs these into the Worker.\n"
        "[project]\n"
        f'name = "{name}"\n'
        'version = "0.1.0"\n'
        'requires-python = ">=3.13"\n'
        "dependencies = [\n"
        f'    "satsgate=={__version__}",\n'
        f'    "{HTTPX_PIN}",  # newer httpx fails on Workers with "SSL is not supported in Pyodide"\n'
        f"    {framework}\n"
        "]\n"
        "\n"
        "[dependency-groups]\n"
        'dev = ["workers-py", "workers-runtime-sdk"]\n'
    )


def deploy_command(windows: bool) -> str:
    return DEPLOY_WINDOWS if windows else DEPLOY_WITH_KEY


def check_text(kind: str, path: str) -> str:
    if kind == "mcp":
        return "Open the URL wrangler prints plus /mcp; a tools/call without payment gets the 402 payment notice."
    return f"Open the URL wrangler prints plus {path}; expect 402 with a Lightning invoice."


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _app_file(root: Path) -> str | None:
    for name in ("server.py", "main.py", "app.py"):
        if (root / name).is_file():
            return name
    return None


def preflight(root: Path) -> list[dict[str, str]]:
    """What to fix before the first deploy. init does not edit the seller's files."""
    items: list[dict[str, str]] = []
    if not (root / "src" / "server.py").is_file():
        name = _app_file(root) or "server.py"
        loose = _app_file(root)
        items.append(
            {
                "code": "cloudflare_app_outside_src",
                "meaning": (
                    "Cloudflare uploads only src/. Your app file must be inside it, as src/server.py "
                    '(or change "server:app" in src/worker.py).'
                ),
                "fix": f"mkdir -p src && mv {name} src/server.py" if loose else "put your app in src/server.py",
            }
        )
    text = read_text(root / PYPROJECT)
    if text is not None and not text.startswith(PYPROJECT_MARKER):
        missing = [dep for dep in ("satsgate", HTTPX_PIN) if not re.search(rf'["\']{re.escape(dep)}', text)]
        if missing:
            items.append(
                {
                    "code": "cloudflare_pyproject_deps",
                    "meaning": "pywrangler installs the Worker's packages from pyproject.toml. init does not edit it.",
                    "fix": f'add "satsgate=={__version__}" and "{HTTPX_PIN}" to [project] dependencies, then run the printed command',
                }
            )
    current = read_text(root / WRANGLER)
    if current is not None and not current.startswith(MARKER):
        items.append(
            {
                "code": "cloudflare_wrangler_kept",
                "meaning": (
                    "wrangler.jsonc is here and init does not edit it. It needs main src/worker.py, the python_workers "
                    "flag, SATSGATE_API_KEY in secrets.required and the Text rule for satsgate-prices.json."
                ),
                "fix": f"compare it with {DOC}#first-time-one-command, or move it away and run satsgate init --target cloudflare again",
            }
        )
    worker = read_text(root / WORKER)
    if worker is not None and not worker.startswith(WORKER_MARKER):
        items.append(
            {
                "code": "cloudflare_worker_kept",
                "meaning": "src/worker.py is here and init does not edit it.",
                "fix": f'make it: from satsgate.cloudflare import entrypoint; Default = entrypoint("{ENTRY}")',
            }
        )
    return items


def known_errors(*, windows: bool = False) -> list[dict[str, str]]:
    deploy = deploy_command(windows)
    paid = f"Switch to Workers Paid: {PLANS_URL}"
    if windows:
        cache_fix = f"Set WRANGLER_CACHE_DIR to .wrangler\\cache, then run: {deploy}"
    else:
        cache_fix = f"export WRANGLER_CACHE_DIR=.wrangler/cache && {deploy}"
    return [
        {
            "match": "The following required secrets have not been set: SATSGATE_API_KEY",
            "meaning": "The deploy ran without the key.",
            "fix": deploy,
        },
        {
            "match": "You are not authenticated. Please run `wrangler login`.",
            "meaning": "wrangler is not signed in.",
            "fix": "npx wrangler login",
        },
        {
            "match": "it's necessary to set a CLOUDFLARE_API_TOKEN environment variable",
            "meaning": "wrangler is not signed in and cannot open a browser here (no terminal).",
            "fix": "Run npx wrangler login in a terminal, or set CLOUDFLARE_API_TOKEN to a token that can edit Workers; then run the deploy command again",
        },
        {
            "match": "You need to register a workers.dev subdomain",
            "meaning": "A new Cloudflare account has no workers.dev subdomain yet, so the Worker has no URL.",
            "fix": f"Run the deploy command in a terminal and answer y when wrangler offers to register one, or register it at {ONBOARDING_URL}",
        },
        {
            "match": "exceeded startup limits",
            "meaning": "Too much work when the Worker loads, for example creating an MCP server at the top of a file.",
            "fix": "Keep src/worker.py as init wrote it (it loads your file at the first request) and move heavy setup into functions; then run the deploy command again",
        },
        {
            "match": "error code: 1105",
            "meaning": "The Worker deployed but cannot load. Measured cause: a package with native code imported at the top of a file.",
            "fix": "npx wrangler tail; remove that import or move it inside a function; deploy again",
        },
        {
            "match": "error code: 1102",
            "meaning": "Over the CPU limit (Workers Free allows 10 ms per request).",
            "fix": paid,
        },
        {
            "match": "error code: 1101",
            "meaning": "The Worker raised an error. On Workers Free the measured cause is a new instance running over the CPU limit while it loads your app.",
            "fix": f"npx wrangler tail; if it says CpuLimitExceeded, switch to Workers Paid: {PLANS_URL}",
        },
        {
            "match": "Python Worker exceeded CPU time limit",
            "meaning": "A new Worker instance ran over the Free plan's CPU (CpuLimitExceeded; measured with MCP).",
            "fix": paid,
        },
        {
            "match": "[code: 10007]",
            "meaning": "Cloudflare had not finished creating the Worker.",
            "fix": "Run the same deploy command again",
        },
        {
            "match": "SSL is not supported in Pyodide",
            "meaning": "httpx is not 0.28.1.",
            "fix": f'add "{HTTPX_PIN}" to pyproject.toml, then deploy again',
        },
        {
            "match": "could not load dynamic lib",
            "meaning": "A package without a WebAssembly build.",
            "fix": "remove it or find a pure-Python alternative",
        },
        {
            "match": "Invalid Host header",
            "meaning": "MCP's host check: the server was built without satsgate.cloudflare.",
            "fix": "use the src/worker.py that init writes",
        },
        {
            "match": "error code: 1010",
            "meaning": "Cloudflare refused the request because of its User-Agent (Python's urllib sends one that workers.dev blocks). The Worker is fine.",
            "fix": "Check with curl -i, or send your own User-Agent header from Python (requests and httpx do)",
        },
        {
            "match": "A permission error occurred while accessing the file system",
            "meaning": "wrangler cannot write its cache in the folder it picked.",
            "fix": cache_fix,
        },
    ]


def notes() -> list[str]:
    return [
        PAID_NOTE,
        'Cloudflare uploads only src/. src/worker.py imports server:app; edit that line if your file or object has another name.',
        "Do not import packages with native code at the top of your files (for example PyNaCl): the Worker deploys but answers error code 1105.",
        "Deploying replaces a Worker with the same name in your account.",
    ]


def target_block(
    *, name: str, kind: str, path: str, preflight: list[dict[str, str]] | None, windows: bool = False
) -> dict[str, object]:
    block: dict[str, object] = {"platform": "cloudflare", "worker_name": name, "requires": list(REQUIRES)}
    if preflight:
        block["preflight"] = [dict(item) for item in preflight]
    block["commands"] = [deploy_command(windows)]
    block["check"] = check_text(kind, path)
    block["known_errors"] = known_errors(windows=windows)
    block["notes"] = notes()
    return block


def preflight_person_lines(items: list[dict[str, str]] | None) -> list[str]:
    return [f"Before you deploy: {item['meaning']} Fix: {item['fix']}" for item in items or []]


def person_lines(
    *,
    name: str,
    written: list[str],
    kind: str,
    path: str,
    preflight: list[dict[str, str]] | None,
    windows: bool = False,
) -> list[str]:
    if written:
        names = ", ".join(written[:-1]) + (" and " if len(written) > 1 else "") + written[-1]
        wrote = f"Cloudflare Workers: wrote {names.replace(WRANGLER, f'{WRANGLER} (Worker {name})')}."
    else:
        wrote = f"Cloudflare Workers: the files are already here (Worker {name})."
    check = (
        "Then check it: open the URL wrangler prints, plus /mcp (a tools/call without payment gets the 402 payment notice)."
        if kind == "mcp"
        else f"Then check it: open the URL wrangler prints, plus {path} (expect 402 Payment Required with a Lightning invoice)."
    )
    return [
        f"{wrote} The key stays in .env; it goes to Cloudflare as a Worker secret, never in a deployed file.",
        PAID_REMINDER,
        *preflight_person_lines(preflight),
        "Deploy it from this folder (uv and Node.js installed; wrangler signed in: npx wrangler whoami). "
        "Cloudflare bills the Worker to your Cloudflare account.",
        "",
        f"    {deploy_command(windows)}",
        "",
        check,
        'Cloudflare uploads only src/. Keep your app in src/server.py, or change "server:app" in src/worker.py.',
        f"A Worker named {name} in your account is replaced by this deploy. "
        "To use another name: satsgate init --target cloudflare --app-name NAME",
        f"Run it on this machine with: {DEV}   (it reads .env by itself)",
    ]


def price_step(step: str) -> str:
    """The closing price line says redeploy: the prices file is uploaded with the Worker."""
    if "satsgate price" not in step:
        return step
    live_bits = (
        " With a project key (sgp_) and the prices file, current protect and SDK apps apply saved prices live without a restart. Restart only for an older version or a manual file edit.",
        " With a project key (sgp_), current SDK apps apply saved prices live without a restart. Restart only for an older version or a manual file edit.",
    )
    for bit in live_bits:
        if bit in step:
            return step.replace(bit, f" then redeploy with {DEPLOY}.")
    for ending in ("then restart your app.", "then restart your code."):
        if step.endswith(ending):
            return step[: -len(ending)] + f"then redeploy with {DEPLOY}."
    return step


def written_by_init(root: Path) -> bool:
    text = read_text(root / WRANGLER)
    return text is not None and text.startswith(MARKER)
