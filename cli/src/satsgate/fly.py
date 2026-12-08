"""`satsgate init --target fly`: the fly.toml template and the commands that deploy it.

Fly app names are global, so a generated name ends with 6 random hex characters.
Secrets are never written here. The commands read `.env` by name.
"""

from __future__ import annotations

import ipaddress
import re
import secrets
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

MARKER = "# fly.toml written by `satsgate init --target fly`."
IMAGE_REPO = "ghcr.io/mike-io-hash/satsgate-proxy"
# What the shell inside the Fly machine runs. The toml stores this with escapes.
LISTEN_SED = r"""sed -E 's/^( *(host|listen): *"?)127\.0\.0\.1/\10.0.0.0/'"""
_CMD = (
    "sed -E 's/^( *(host|listen): *\\\"?)127\\\\.0\\\\.0\\\\.1/\\\\10.0.0.0/' "
    "/etc/satsgate/proxy.yaml > /tmp/proxy.yaml && exec satsgate-proxy --config /tmp/proxy.yaml"
)
_APP_NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_APP_LINE = re.compile(r"""(?m)^[ \t]*app[ \t]*=[ \t]*["']([A-Za-z0-9-]+)["'][ \t]*$""")
_IMAGE_LINE = re.compile(r"""(?m)^[ \t]*image[ \t]*=[ \t]*["']([^"']+)["'][ \t]*$""")
DOCKERIGNORE_LINES = (".env", ".env.*", ".satsgate/")
_UNREACHABLE = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)

MSG_UPSTREAM_REQUIRED = (
    "Fly cannot reach this machine. Pass the public https URL of your API with --upstream, "
    "for example --upstream https://api.example.com."
)
MSG_GATE = "The hosted gate runs on Satsgate: there is nothing to deploy. Drop --target, or use --mode proxy."
MSG_DOCKER = "--docker writes a compose file and --target fly writes fly.toml. Use one."
MSG_APP = "A Fly app name uses lowercase letters, numbers and dashes, up to 63 characters."
FIX_UPSTREAM = (
    "satsgate init --json --target fly --upstream https://api.example.com "
    "--lightning-address you@wallet.example"
)
FIX_GATE = (
    "satsgate init --json --mode gate --public-url https://api.example.com "
    "--lightning-address you@wallet.example"
)
FIX_APP = (
    "satsgate init --json --target fly --app-name my-api-satsgate "
    "--upstream https://api.example.com --lightning-address you@wallet.example"
)
MODE_LINE = "Mode: a proxy in front of your API, running on Fly.io."
UPSTREAM_STEP = (
    "Where is your API? Fly cannot reach localhost on this machine, so type its public https URL "
    "(or its Fly private address, http://<app>.internal:<port>; that API must listen on IPv6)."
)
UPSTREAM_PROMPT = "Your API URL: "
REQUIRES = ["flyctl installed and signed in (fly auth whoami)"]
PROXY_NOTES = [
    "Run the three commands in this order: deploying before secrets import leaves the machine stopped.",
    "Your API on a Fly private address (http://<app>.internal:<port>) must listen on IPv6 (::) or on all interfaces: .internal resolves to IPv6 only.",
    "A DNS warning about AAAA records during fly deploy is harmless: the app uses a shared IPv4 address and is deployed.",
    "Your API receives Fly's headers, including Fly-Client-IP.",
]
_STOPPED_FIX = (
    "grep -E '^SATSGATE_(API_KEY|ORIGIN_SECRET)=' .env | fly secrets import --stage; "
    "then fly deploy --ha=false; if the machine stays stopped: fly machine start $(fly machine list --quiet)"
)


def new_suffix() -> str:
    """6 hex characters. Fly names are global, and `fly launch --yes` renames a taken one silently."""
    return secrets.token_hex(3)


def valid_app_name(name: str) -> bool:
    return bool(_APP_NAME.fullmatch(name)) and len(name) <= 63


def _slug(folder: str) -> str:
    text = re.sub(r"[^a-z0-9-]+", "-", folder.lower())
    return re.sub(r"-{2,}", "-", text).strip("-")


def app_name_from(folder: str, suffix: str) -> str:
    """`<folder slug>-satsgate-<6 hex>`, cut so the whole name is at most 63 characters."""
    tail = f"-satsgate-{suffix}"
    base = _slug(folder)
    if len(base) + len(tail) > 63:
        base = base[: 63 - len(tail)].rstrip("-")
    if not base:
        return f"satsgate-{suffix}"
    return f"{base}{tail}"


def suggest_app_name(folder: str, current: str) -> str:
    """Another valid name, derived from the current one so a re-run prints the same fix."""
    matched = re.fullmatch(r"(.*-)([0-9a-f]{6})", current)
    if matched and matched.group(2)[0] in "0123456789abcdef":
        alphabet = "0123456789abcdef"
        flipped = alphabet[(alphabet.index(matched.group(2)[0]) + 1) % 16] + matched.group(2)[1:]
        candidate = matched.group(1) + flipped
        if candidate != current and valid_app_name(candidate):
            return candidate
    candidate = app_name_from(folder, "a1b2c3")
    if candidate != current and valid_app_name(candidate):
        return candidate
    return "my-api-satsgate"


def unreachable_message(url: str) -> str:
    return (
        f"Fly cannot reach {url}. Pass the public https URL of your API, "
        "or its Fly private address (http://my-api.internal:8080)."
    )


def _ip_unreachable(host: str) -> bool:
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return any(addr in network for network in _UNREACHABLE)


def upstream_reachable(url: str) -> bool:
    """A public https URL, or http(s) on a Fly `.internal` name. Nothing else."""
    parts = urlsplit((url or "").strip())
    host = parts.hostname
    if not host or parts.username or parts.password:
        return False
    name = host.lower().rstrip(".")
    # host.docker.internal ends with ".internal" and is still this machine. Reject it first.
    if name in {"localhost", "host.docker.internal"} or name.endswith(".local"):
        return False
    if name.endswith(".internal"):
        return parts.scheme in {"http", "https"}
    if parts.scheme != "https":
        return False
    if _ip_unreachable(name):
        return False
    return True


def upstream_is_public(url: str | None) -> bool:
    """True when buyers can skip the proxy by calling this URL themselves."""
    if not url or not upstream_reachable(url):
        return False
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return not host.endswith(".internal")


def image_ref(version: str) -> str:
    return f"{IMAGE_REPO}:{version}"


def public_url(app: str) -> str:
    return f"https://{app}.fly.dev"


def render_fly_toml(app: str, version: str) -> str:
    """The fly.toml that `satsgate init --target fly` writes. Keys stay out of this file."""
    return (
        f"{MARKER} The keys are not here: they go in with `fly secrets`.\n"
        f'app = "{app}"\n'
        "\n"
        "[build]\n"
        f'  image = "{image_ref(version)}"\n'
        "\n"
        "[experimental]\n"
        f'  cmd = ["/bin/sh", "-c", "{_CMD}"]\n'
        "\n"
        "[[files]]\n"
        '  guest_path = "/etc/satsgate/proxy.yaml"\n'
        '  local_path = "satsgate-proxy.yaml"\n'
        "\n"
        "[http_service]\n"
        "  internal_port = 8080\n"
        "  force_https = true\n"
        '  auto_stop_machines = "off"\n'
        "  min_machines_running = 1\n"
        "\n"
        "  [[http_service.checks]]\n"
        '    method = "GET"\n'
        '    path = "/healthz"\n'
        '    interval = "30s"\n'
        '    timeout = "5s"\n'
        '    grace_period = "10s"\n'
        "\n"
        "[[vm]]\n"
        '  memory = "256mb"\n'
        '  cpu_kind = "shared"\n'
        "  cpus = 1\n"
    )


def parse_fly_toml(text: str) -> tuple[str | None, str | None]:
    """App name and image. Quotes may be single or double: `fly launch` rewrites the file."""
    app = _APP_LINE.search(text or "")
    image = _IMAGE_LINE.search(text or "")
    return (app.group(1) if app else None, image.group(1) if image else None)


def written_by_init(text: str) -> bool:
    first = (text or "").splitlines()[:1]
    return bool(first) and first[0].startswith(MARKER)


def proxy_commands(app: str) -> list[str]:
    return [
        f"fly launch --copy-config --no-deploy --yes --ha=false --name {app}",
        "grep -E '^SATSGATE_(API_KEY|ORIGIN_SECRET)=' .env | fly secrets import --stage",
        "fly deploy --ha=false",
    ]


def app_commands() -> list[str]:
    """Protect and SDK: the seller's app is what `fly launch` builds. No origin secret in the proxy sense."""
    return [
        "grep -E '^SATSGATE_API_KEY=' .env | fly secrets import --stage",
        "fly deploy --ha=false",
    ]


def rewrite_listen(text: str) -> str:
    """Run the template's sed for real. A `base_url` on 127.0.0.1 is left as it is."""
    proc = subprocess.run(["sh", "-c", LISTEN_SED], input=text, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "sed failed")
    return proc.stdout


def check_path(table: object) -> str:
    """`/` when the table only has the default price, else the first paid route."""
    if table is None:
        return "/"
    from satsgate import catalog as price_table

    for row in table.rows:  # type: ignore[attr-defined]
        if row.target == table.default_target:  # type: ignore[attr-defined]
            continue
        value = price_table.effective(table, row)  # type: ignore[arg-type]
        if value == "free" or value == 0:
            continue
        if getattr(table, "kind", "api") != "api":
            return "/"
        return price_table._sample(price_table.to_glob(row.target))
    return "/"


def _name_taken_fix(alt: str, upstream: str, address: str, *, kind: str, proxy: bool) -> str:
    """Proxy: run init again with another name. Protect and SDK: the seller's own `fly launch` picks the name."""
    if not proxy:
        return f"fly launch --no-deploy --yes --ha=false --name {alt}"
    command = (
        "satsgate init --json --target fly "
        f"--app-name {alt} --upstream {upstream} --lightning-address {address}"
    )
    if kind == "mcp":
        command += " --kind mcp"
    return command


def known_errors(*, alt: str, upstream: str, address: str, kind: str, proxy: bool) -> list[dict[str, str]]:
    errors = [
        {
            "match": "marked as high risk",
            "meaning": "Fly asks you to verify the account before it creates apps.",
            "fix": "Open https://fly.io/high-risk-unlock, finish the verification, then run the same fly launch command again.",
        },
        {
            "match": "Name has already been taken",
            "meaning": "That app name is used on Fly.",
            "fix": _name_taken_fix(alt, upstream, address, kind=kind, proxy=proxy),
        },
    ]
    if not proxy:
        # The first printed command is `fly secrets import`. It fails when the app was never created.
        # Do not put `fly launch` in commands: a seller who already has an app would get a second one.
        errors.append(
            {
                "match": "Could not find App",
                "meaning": "The app does not exist on Fly yet.",
                "fix": "fly launch --no-deploy --yes --ha=false, then run the printed commands again.",
            }
        )
    errors.append(
        {
            "match": "environment variable SATSGATE_API_KEY is not set",
            "meaning": "The app was deployed before the secrets were imported. It restarts until Fly stops it.",
            "fix": _STOPPED_FIX,
        }
    )
    if proxy:
        errors.append(
            {
                "match": "health checks",
                "meaning": (
                    "The proxy did not answer /healthz. Check the listen address in satsgate-proxy.yaml "
                    "(host or listen must be 127.0.0.1 so the template can rewrite it)."
                ),
                "fix": "fly logs",
            }
        )
    return errors


def proxy_target(
    *,
    app: str,
    image: str,
    path: str,
    upstream: str,
    address: str,
    folder: str,
    kind: str,
) -> dict[str, object]:
    public = public_url(app)
    url = public + "/" if path == "/" else public + path
    return {
        "platform": "fly",
        "app_name": app,
        "public_url": public,
        "image": image,
        "requires": list(REQUIRES),
        "commands": proxy_commands(app),
        "check": {"command": f"curl -s -o /dev/null -w '%{{http_code}}' {url}".replace("%{{http_code}}", "%{http_code}"), "expect": "402"},
        "known_errors": known_errors(
            alt=suggest_app_name(folder, app), upstream=upstream, address=address, kind=kind, proxy=True
        ),
        "notes": list(PROXY_NOTES),
    }


def protect_target(*, upstream: str, address: str, folder: str, kind: str) -> dict[str, object]:
    return {
        "platform": "fly",
        "requires": list(REQUIRES),
        "commands": app_commands(),
        "known_errors": known_errors(
            alt=suggest_app_name(folder, app_name_from(folder, "a1b2c3")),
            upstream=upstream or "https://api.example.com",
            address=address or "you@wallet.example",
            kind=kind,
            proxy=False,
        ),
        "notes": [
            "Run the commands in this order: deploying before secrets import leaves the machine stopped.",
            "A DNS warning about AAAA records during fly deploy is harmless: the app uses a shared IPv4 address and is deployed.",
            ".dockerignore lists .env, .env.* and .satsgate/ so the account key is not uploaded.",
        ],
    }


def person_lines(*, created: bool, app: str, image: str, public: str, path: str) -> list[str]:
    verb = "wrote fly.toml" if created else "fly.toml is unchanged"
    url = public + "/" if path == "/" else public + path
    commands = proxy_commands(app)
    return [
        (
            f"Fly.io: {verb} (app {app}, image {image}). "
            "The keys stay in .env; they go to Fly as secrets, never in a URL or in fly.toml."
        ),
        (
            "Deploy it from this folder (flyctl signed in: fly auth whoami). "
            "Fly bills the app to your Fly account; it runs one small machine (256 MB)."
        ),
        "",
        f"    {commands[0]}",
        f"    {commands[1]}",
        f"    {commands[2]}",
        "",
        f"Then check it: curl -i {url}   (expect 402 Payment Required with a Lightning invoice)",
        f"Buyers call {public}/... . A DNS warning about AAAA records during deploy is harmless.",
        "If Fly says your account is marked as high risk, verify it at https://fly.io/high-risk-unlock and run the same command again.",
    ]


def dockerignore_text(current: str | None) -> tuple[str, bool]:
    """Append the missing lines only. Returns the text and whether it changed."""
    if current is None:
        return "\n".join(DOCKERIGNORE_LINES) + "\n", True
    present = set(current.splitlines())
    missing = [line for line in DOCKERIGNORE_LINES if line not in present]
    if not missing:
        return current, False
    body = current
    if body and not body.endswith("\n"):
        body += "\n"
    return body + "\n".join(missing) + "\n", True


def read_text(path: Path) -> str | None:
    if path.is_symlink() or not path.is_file():
        return None
    return path.read_text(encoding="utf-8")
