"""Console entry: `satsgate` and `python -m satsgate`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from satsgate import __version__, invocation
from satsgate.catalog import CatalogError, parse_flag, parse_price
from satsgate.accountcmd import AccountOptions, run_account
from satsgate.emailcmd import EmailOptions, run_email
from satsgate.helpcmd import run_help, run_menu
from satsgate.init import InitOptions, parse_paid_tool, run_init
from satsgate.projectcmd import ProjectOptions, run_project
from satsgate.sitecmd import SiteOptions, run_site
from satsgate.referral import ReferralOptions, run_referral
from satsgate.price import PriceOptions, parse_change, run_price
from satsgate.status import StatusOptions, run_status
from satsgate.topup import TopupOptions, run_topup
from satsgate.trial import TryOptions, run_try
from satsgate.update import run as run_update
from satsgate.usdccmd import UsdcOptions, run_usdc
from satsgate import update_notice
from satsgate_proxy import __version__ as proxy_version
from satsgate_sdk import __version__ as sdk_version


def _streams_are_tty() -> bool:
    def tty(stream: object) -> bool:
        isatty = getattr(stream, "isatty", None)
        if not callable(isatty):
            return False
        try:
            return bool(isatty())
        except Exception:
            return False

    return tty(sys.stdin) and tty(sys.stdout)


def version_line() -> str:
    return f"satsgate {__version__}\nsatsgate-sdk {sdk_version}\nsatsgate-proxy {proxy_version}\n"


def build_parser(argv: list[str] | None = None) -> argparse.ArgumentParser:
    tokens = list(sys.argv[1:] if argv is None else argv)

    class _Parser(argparse.ArgumentParser):
        def error(self, message: str) -> None:
            if "--json" in tokens:
                text = " ".join(str(message).split())
                fix = f"{invocation.cli()} help --json"
                body = {
                    "schema_version": 1,
                    "ok": False,
                    "status": "usage",
                    "exit_code": 2,
                    "error": {"code": "invalid_arguments", "message": text, "fix": fix},
                    "next_steps": [fix],
                    "action_required": [],
                    "warnings": [],
                    "menu_command": fix,
                }
                sys.stdout.write(json.dumps(body) + "\n")
                raise SystemExit(2)
            super().error(message)

    # No style (library use, or a test that builds the parser directly): keep the historical prog.
    prog = "satsgate" if invocation.style() is None else invocation.cli()
    parser = _Parser(prog=prog, description="Try, set up, and check a self-hosted satsgate paywall.")
    parser.add_argument("--version", action="store_true", help="Print the satsgate, SDK, and proxy versions.")
    sub = parser.add_subparsers(dest="command", parser_class=_Parser)
    init = sub.add_parser("init", help="Write a paywall config for a Lightning Address.")
    init.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    init.add_argument("--project", default=None, help="Project name to create or reuse in this folder.")
    init.add_argument("--adopt-folder-account", action="store_true", help="Make this folder's old account key your Satsgate account.")
    init.add_argument("--use-global-account", action="store_true", help="Start this project under the Satsgate account already saved on this computer.")
    init.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    init.add_argument("--lightning-address", default=None, help="Lightning Address that receives payments.")
    init.add_argument(
        "--usdc",
        nargs="?",
        const="live",
        default=None,
        choices=("live", "test", "off"),
        help="Also accept USDC on Base: --usdc (real USDC), --usdc=test (Base Sepolia), or --usdc=off. "
        "Default: on when your wallet is already verified. Without a wallet, init gives you a connect link.",
    )
    init.add_argument("--want-usdc", action="store_true", help="Old name of --usdc=test. Still works.")
    init.add_argument("--docker", action="store_true", help="Also write docker-compose.satsgate.yml.")
    init.add_argument(
        "--target",
        choices=("fly", "cloudflare"),
        default=None,
        help="Where it will run. fly writes fly.toml and prints the commands that deploy it; implies --mode proxy "
        "when --mode is omitted. cloudflare writes wrangler.jsonc and src/worker.py for a Python app on Cloudflare "
        "Workers and prints the one command that deploys it; implies --mode protect (needs Workers Paid to take payments).",
    )
    init.add_argument(
        "--app-name",
        default=None,
        help="Fly app name (--target fly) or Worker name (--target cloudflare). Lowercase letters, numbers and dashes, "
        "up to 63 characters. Without it, init builds one from the folder name (on Fly, plus 6 random hex characters).",
    )
    init.add_argument(
        "--mode",
        choices=("proxy", "protect", "sdk", "gate"),
        default=None,
        help="How you will charge: proxy (default; no code changes), protect (inside a FastAPI, Starlette or MCP Python app), "
        "sdk (your own code) or gate (buyers pay on the hosted gate; your app checks a receipt; needs --public-url).",
    )
    init.add_argument(
        "--site",
        default=None,
        help="With --mode gate: the site name in https://gate.satsgate.org/<site>/. Default: the folder name, or the site saved here.",
    )
    init.add_argument(
        "--rotate-secret",
        action="store_true",
        help="With --mode gate: make a new site secret and save it in .env. Your server needs the new value.",
    )
    init.add_argument(
        "--prices-out",
        default=None,
        help="Prices file for --mode protect or sdk. Default: satsgate-prices.json.",
    )
    init.add_argument(
        "--framework",
        choices=("fastapi", "express", "nginx", "none"),
        default=None,
        help="Proxy signature check to copy next to the config (it refuses requests that skip the proxy).",
    )
    init.add_argument(
        "--kind",
        choices=("api", "mcp"),
        default=None,
        help="What you charge for: an HTTP API or a remote MCP server. Human mode asks. Agent default: api.",
    )
    init.add_argument(
        "--price",
        action="append",
        default=[],
        metavar="TARGET=SATS",
        help="Price of a route (starts with /) or an MCP tool, in sats or free. Repeat for more. "
        "Examples: --price /weather=15 --price /stats=free --price deep_search=25. "
        "Everything else costs 20 sats; /health, /docs, /openapi.json, /robots.txt, and /favicon.ico are free.",
    )
    init.add_argument(
        "--path",
        default=None,
        help="Write the single-route config of satsgate 0.4: one route at 10 sats on this path. "
        "Leave it out for the price table.",
    )
    init.add_argument("--mcp-path", default="/mcp", help="MCP endpoint path with --kind mcp. Default: /mcp.")
    init.add_argument(
        "--paid-tool",
        action="append",
        default=[],
        metavar="NAME=SATS",
        help="Same as --price NAME=SATS for an MCP tool (needs --kind mcp). Still works.",
    )
    init.add_argument(
        "--upstream",
        default=None,
        help="Origin base URL. Default: http://127.0.0.1:3000, or http://127.0.0.1:8000 with --kind mcp.",
    )
    init.add_argument(
        "--public-url",
        default=None,
        help="Buyer-facing proxy URL used for USDC offers. Default: http://127.0.0.1:8080. Buyers need a public URL. "
        "With --mode gate: the public https URL of your API, where the hosted gate sends paid buyers.",
    )
    init.add_argument("--yaml-out", default=None, help="Config path. Default: satsgate-proxy.yaml.")
    init.add_argument(
        "--new-account",
        action="store_true",
        help="Open another account even if one is saved. Without it, a re-run uses the saved account.",
    )
    init.add_argument(
        "--redetect",
        action="store_true",
        help="Read the routes (or MCP tools) the upstream publishes again and rebuild the listed rows. "
        "A kept table with no listed rows is read again by itself.",
    )
    init.add_argument("--accept-terms", action="store_true", help="Accept the current Satsgate terms for this account. Needed before it can charge, on servers that ask.")
    init.add_argument(
        "--ref",
        default=None,
        help="Referral code from a satsgate.org link or a 402, for example ref-7KQ2M9.",
    )
    init.add_argument(
        "--replace-api-key",
        action="store_true",
        help="Replace SATSGATE_API_KEY in .env with a key for a new account: with --new-account, or when .env has a key and ~/.satsgate/account.env is missing.",
    )
    init.add_argument(
        "--replace-lightning-address",
        action="store_true",
        help="Replace a different Lightning Address already saved on the account.",
    )

    trial = sub.add_parser("try", help="Pay a demo paywall once, to your own Lightning Address.")
    trial.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    trial.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    trial.add_argument("--lightning-address", default=None, help="Lightning Address that receives the test payment.")
    trial.add_argument("--sats", type=int, default=10, help="Price of the demo request, 1 to 1000 sats. Default: 10.")
    trial.add_argument("--wait", action="store_true", help="Wait for the payment before returning (JSON mode returns at once by default).")
    trial.add_argument("--no-wait", action="store_true", help="Return right after the invoice (default with --json).")
    trial.add_argument(
        "--check",
        default=None,
        metavar="PAYMENT_HASH",
        help="Check a pending try. Once it is paid, unlock the demo once and print the response.",
    )
    trial.add_argument("--preimage", default=None, help="With --check, the payment preimage from the payer's wallet.")
    trial.add_argument("--timeout", type=int, default=600, help="Seconds to wait for the payment. Default: 600.")
    trial.add_argument("--no-qr", action="store_true", help="Print the invoice without the QR.")
    trial.add_argument("--accept-terms", action="store_true", help="Accept the current Satsgate terms for this account. Needed before it can charge, on servers that ask.")
    trial.add_argument(
        "--replace-lightning-address",
        action="store_true",
        help="Replace a different Lightning Address already saved on the account.",
    )

    price = sub.add_parser(
        "price",
        help="Show or change the chosen project's prices.",
        description="Without changes it shows the table. With changes it saves them; they apply automatically when that service is polling. "
        "No network and no account needed when run inside the project folder. From another linked machine it uses the stored configuration in Satsgate.",
    )
    price.add_argument(
        "change",
        nargs="*",
        metavar="TARGET=SATS",
        help="Price of a route (starts with /) or an MCP tool, in sats, free, or remove. "
        "Examples: /weather=15 /stats=free deep_search=25 old_tool=remove.",
    )
    price.add_argument(
        "--default",
        default=None,
        metavar="SATS",
        help="Price of everything not listed (the /** row, or * for MCP). Same as /**=SATS without shell quoting.",
    )
    price.add_argument("--json", action="store_true", help="Print one JSON object.")
    price.add_argument("--config", default="satsgate-proxy.yaml", help="Proxy config to edit. Default: satsgate-proxy.yaml.")
    price.add_argument("--prices", default=None, help="Prices file to edit (protect or SDK). Default: the one init recorded.")
    price.add_argument("--dry-run", action="store_true", help="Show what would change and write nothing.")
    price.add_argument(
        "--public-url",
        default=None,
        help="Public HTTPS URL for USDC on a proxy. Example: --public-url https://api.example.com.",
    )

    status = sub.add_parser("status", help="Show the account, the Lightning Address check, the quota, and the proxy.")
    status.add_argument("--json", action="store_true", help="Print one JSON object.")
    status.add_argument("--accept-terms", action="store_true", help="Accept the current Satsgate terms for this account. Needed before it can charge, on servers that ask.")
    status.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    status.add_argument("--config", default="satsgate-proxy.yaml", help="Proxy config to read. Default: satsgate-proxy.yaml.")
    status.add_argument(
        "--check-address",
        action="store_true",
        help="Check LUD-21 verify on the Lightning Address now instead of using the saved result.",
    )
    referral = sub.add_parser(
        "referral",
        help="Show your referral link and referred accounts, or add a referral code with --use.",
    )
    referral.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    referral.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    referral.add_argument("--use", default=None, metavar="CODE", help="Add this referral code to the account.")
    topup = sub.add_parser(
        "topup",
        help="Add prepaid balance to the account, by Lightning or USDC.",
        description="Add prepaid balance to the account, by Lightning or USDC.",
    )
    topup.add_argument("--sats", default=None, help="Amount in sats, paid by Lightning. At least the minimum the API reports.")
    topup.add_argument(
        "--usd",
        default=None,
        help="Amount in USDC on Base, up to 6 decimals, paid by an agent or wallet that signs x402 payments. At least the minimum the API reports.",
    )
    topup.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    topup.add_argument("--wait", action="store_true", help="Wait for the payment before returning (JSON mode returns at once by default).")
    topup.add_argument("--no-wait", action="store_true", help="Return right after the invoice (default with --json).")
    topup.add_argument(
        "--check",
        nargs="?",
        const="",
        default=None,
        metavar="PAYMENT_HASH",
        help="Check a saved top-up once, without waiting. With --preimage it can finish a payment from a wallet that does not support payment checks.",
    )
    topup.add_argument("--preimage", default=None, help="With --check: the payment preimage from the payer's wallet (64 hex characters).")
    topup.add_argument("--timeout", type=int, default=600, help="Seconds to wait for the payment. Default: 600.")
    topup.add_argument("--no-qr", action="store_true", help="Print the invoice without the QR.")
    topup.add_argument("--new", action="store_true", help="Drop the saved unpaid invoice and make a new one.")
    topup.add_argument(
        "--account-env",
        default=None,
        help="File that holds SATSGATE_ACCOUNT_KEY. Default: ~/.satsgate/account.env in the user folder.",
    )
    topup.add_argument(
        "--payment-signature-file",
        default=None,
        metavar="PATH",
        help="Step 2 of a USDC top-up: the signed PAYMENT-SIGNATURE value, read from this file, or from standard input when PATH is -.",
    )
    topup.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    update = sub.add_parser("update", help="Update Satsgate and the files init wrote to the newest version.")
    update.add_argument("--check", action="store_true", help="Only check for a new version. Changes nothing.")
    update.add_argument("--dry-run", action="store_true", help="Show the exact commands and file changes, and change nothing.")
    update.add_argument("--yes", action="store_true", help="Update without asking.")
    update.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    update.add_argument("--no-files", action="store_true", help="Update only the packages, not the files init wrote for the project.")
    update.add_argument("--finish", action="store_true", help=argparse.SUPPRESS)
    update.add_argument("--stamp", default=None, help=argparse.SUPPRESS)
    help_cmd = sub.add_parser("help", help="List the satsgate commands and where to read more.")
    help_cmd.add_argument("--json", action="store_true", help="Print one JSON object.")
    email = sub.add_parser("email", help="Register or remove an optional alert email.")
    email.add_argument("address", nargs="?", default=None, help="Alert email address.")
    email.add_argument("--remove", action="store_true", help="Remove the alert email.")
    email.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    email.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    site = sub.add_parser("site", help="List or delete hosted gate sites.")
    site.add_argument("action", nargs="?", default="list", choices=("list", "delete"), help="list (default) or delete.")
    site.add_argument("slug", nargs="?", default=None, help="Site slug, with delete.")
    site.add_argument("--yes", action="store_true", help="Delete without asking. Required when not on a terminal.")
    site.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    site.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    menu = sub.add_parser("menu", help="Show the interactive menu, or the command list when not on a terminal.")
    menu.add_argument("--json", action="store_true", help="Print the command list as one JSON object.")
    project = sub.add_parser("project", help="List, create, configure, rotate keys, or delete projects.")
    project.add_argument("action", nargs="?", default="list", help="list, create, status, payee, rotate-key, or delete.")
    project.add_argument("name", nargs="?", default=None, help="Project name.")
    project.add_argument("--lightning", default=None, help="Lightning Address for this project.")
    project.add_argument("--inherit", action="store_true", help="Clear the project Lightning Address and inherit the account address.")
    project.add_argument("--usdc", action="store_true", help="Open the connect page for this project's USDC wallet.")
    project.add_argument("--write-env", action="store_true", help="Write the project key only when the current folder is that project's folder.")
    project.add_argument("--yes", action="store_true", help="Confirm rotate-key or delete without asking.")
    project.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    project.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    account = sub.add_parser(
        "account",
        help="Show the account and rotate the account key when account.env is on this machine, or this machine's key on a linked machine without account.env.",
    )
    account.add_argument("action", nargs="?", default=None, help="rotate-key, or omit to show the account.")
    account.add_argument("--yes", action="store_true", help="Rotate without asking.")
    account.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    account.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    machines_cmd = sub.add_parser("machines", help="List linked machines, or approve a link code.")
    machines_cmd.add_argument(
        "action",
        nargs="?",
        default="list",
        choices=("list", "show", "approve", "deny", "rename", "remove"),
        help="list (default), show, approve, deny, rename, or remove.",
    )
    machines_cmd.add_argument("target", nargs="?", default=None, help="Machine id or name, or a link code.")
    machines_cmd.add_argument("new_name", nargs="?", default=None, help="New machine name, with rename.")
    machines_cmd.add_argument("--name", default=None, help="Machine name to use when approving a link code.")
    machines_cmd.add_argument("--yes", action="store_true", help="Approve, deny, or remove without asking.")
    machines_cmd.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    machines_cmd.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    usdc = sub.add_parser("usdc", help="Connect a wallet to accept USDC on Base for your whole account.")
    usdc.add_argument("--check", action="store_true", help="Only show whether a wallet is connected. Never creates a link.")
    usdc.add_argument("--replace", action="store_true", help="Connect a different wallet even if one is already connected.")
    usdc.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    usdc.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    redetect = sub.add_parser("redetect", help="Detect routes or tools again from the saved service address.")
    redetect.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    redetect.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    service_url = sub.add_parser("service-url", help="Change the address where this project's service runs.")
    service_url.add_argument("url", nargs="?", default=None, help="New service address.")
    service_url.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    service_url.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    rename = sub.add_parser("rename", help="Rename this project.")
    rename.add_argument("name", nargs="?", default=None, help="New project name.")
    rename.add_argument("--json", action="store_true", help="Print one JSON object and do not prompt.")
    rename.add_argument("--api-url", default=None, help="Core API URL. Defaults to SATSGATE_API_URL or the public API.")
    project_help = (
        "Select that project, including when its folder is on another linked machine. "
        "Pass --machine when the project is installed on more than one machine."
    )
    for item in (
        init, trial, price, status, referral, topup, update, help_cmd, email, site, menu, project, account,
        machines_cmd, usdc, redetect, service_url, rename,
    ):
        if item is init:
            continue
        item.add_argument("--project", default=None, help=project_help)
        item.add_argument("--machine", default=None, help="Machine name when --project matches more than one installation.")
    return parser


def options_from(args: argparse.Namespace) -> InitOptions:
    want = True if args.want_usdc else None
    return InitOptions(
        api_url=args.api_url,
        lightning_address=args.lightning_address,
        want_usdc=want,
        json_mode=bool(args.json),
        docker=bool(args.docker),
        framework=args.framework,
        path=args.path,
        upstream=args.upstream,
        public_url=args.public_url,
        usdc=args.usdc,
        prices=list(args.parsed_prices),
        yaml_out=args.yaml_out,
        new_account=bool(args.new_account),
        replace_lightning_address=bool(args.replace_lightning_address),
        replace_api_key=bool(args.replace_api_key),
        kind=args.kind,
        mcp_path=args.mcp_path,
        paid_tools=list(args.parsed_tools),
        accept_terms=bool(args.accept_terms),
        redetect=bool(args.redetect),
        mode=args.mode,
        prices_out=args.prices_out,
        site=args.site,
        rotate_secret=bool(args.rotate_secret),
        target=args.target,
        app_name=args.app_name,
        ref=args.ref,
        project=getattr(args, "project", None),
        adopt_folder_account=bool(getattr(args, "adopt_folder_account", False)),
        use_global_account=bool(getattr(args, "use_global_account", False)),
    )


def try_options_from(args: argparse.Namespace) -> TryOptions:
    return TryOptions(
        api_url=args.api_url,
        lightning_address=args.lightning_address,
        sats=int(args.sats),
        json_mode=bool(args.json),
        no_wait=bool(args.no_wait),
        wait=bool(args.wait),
        check=args.check,
        preimage=args.preimage,
        timeout=int(args.timeout),
        no_qr=bool(args.no_qr),
        replace_lightning_address=bool(args.replace_lightning_address),
        accept_terms=bool(args.accept_terms),
    )


def topup_options_from(args: argparse.Namespace) -> TopupOptions:
    return TopupOptions(
        api_url=args.api_url,
        sats=args.sats,
        usd=args.usd,
        json_mode=bool(args.json),
        no_wait=bool(args.no_wait),
        wait=bool(args.wait),
        check=args.check,
        preimage=args.preimage,
        timeout=int(args.timeout),
        no_qr=bool(args.no_qr),
        new=bool(args.new),
        account_env=args.account_env,
        payment_signature_file=args.payment_signature_file,
    )


def status_options_from(args: argparse.Namespace) -> StatusOptions:
    return StatusOptions(
        api_url=args.api_url,
        json_mode=bool(args.json),
        config=args.config,
        check_address=bool(args.check_address),
        accept_terms=bool(args.accept_terms),
    )


def price_options_from(args: argparse.Namespace, parser: argparse.ArgumentParser) -> PriceOptions:
    """A person gets argparse's usage line for a bad TARGET=PRICE. With --json the problem goes into the JSON object."""
    changes = []
    default = None
    problem: str | None = None
    for value in args.change:
        try:
            changes.append(parse_change(value))
        except CatalogError as exc:
            problem = problem or str(exc)
    if args.default is not None:
        try:
            default = parse_price(args.default)
        except CatalogError as exc:
            problem = problem or f"--default {args.default}: {exc}"
    if problem is not None and not args.json:
        parser.error(problem)
    return PriceOptions(
        changes=changes,
        default=default,
        json_mode=bool(args.json),
        config=args.config,
        prices=args.prices,
        dry_run=bool(args.dry_run),
        public_url=getattr(args, "public_url", None),
        usage_error=problem,
    )


def _open_start_screen() -> int:
    """Dashboard outside a project when an account exists. Otherwise the Project Menu or the welcome card."""
    from satsgate.account_store import is_project
    from satsgate.machine_store import read_session_key

    if not is_project(Path.cwd()) and read_session_key():
        return run_status(StatusOptions())
    return run_menu()


def run(argv: list[str] | None = None) -> int:
    supplied = argv is not None
    tokens = list(sys.argv[1:] if argv is None else argv)
    if tokens[:1] == ["upgrade"]:
        tokens = ["update", *tokens[1:]]
        supplied = True
    if tokens == ["--json"]:
        return run_help(json_mode=True)
    if tokens in ([], ["menu"], ["menu", "--json"]):
        json_mode = "--json" in tokens
        if not json_mode and _streams_are_tty():
            return _open_start_screen()
        return run_help(json_mode=json_mode)
    project_flag = None
    machine_flag = None
    cleaned: list[str] = []
    skip_next = False
    command_seen = False
    for index, token in enumerate(tokens):
        if skip_next:
            skip_next = False
            continue
        if token in {"--project", "--machine"} and index + 1 < len(tokens) and tokens[index + 1] != "init":
            # Keep init --project as the project name. Other commands use --project to pick a folder.
            upcoming = tokens[index + 1]
            if "init" in tokens:
                cleaned.append(token)
                continue
            if token == "--project":
                project_flag = upcoming
            else:
                machine_flag = upcoming
            skip_next = True
            continue
        if token.startswith("--project=") and "init" not in tokens:
            project_flag = token.split("=", 1)[1]
            continue
        if token.startswith("--machine=") and "init" not in tokens:
            machine_flag = token.split("=", 1)[1]
            continue
        cleaned.append(token)
        if token and not token.startswith("-"):
            command_seen = True
    del command_seen
    tokens = cleaned
    use = tokens if supplied else tokens
    parser = build_parser(use)
    args = parser.parse_args(use)
    if not project_flag:
        project_flag = getattr(args, "project", None)
    if (project_flag or machine_flag) and args.command != "init" and not (args.command == "project" and not project_flag):
        from satsgate.chosen import Chosen, set_chosen
        from satsgate.context import ContextError, resolve_root
        from satsgate.remote_project import load_target_installation
        import os

        folder = None
        load_error = None
        try:
            info = load_target_installation(project_flag, machine_flag, api_url=getattr(args, "api_url", None))
            set_chosen(
                Chosen(
                    project=str(info.get("project") or project_flag),
                    machine=str(info.get("machine_name") or machine_flag or ""),
                    installation_id=int(info["installation_id"]),
                    folder=info.get("folder"),
                    remote=not bool(info.get("this_machine")),
                    info=info,
                )
            )
            folder = Path(info["folder"]) if info.get("folder") is not None else Path.cwd()
        except Exception as exc:
            extra = getattr(exc, "body", None) if hasattr(exc, "body") else None
            if isinstance(extra, dict) and extra.get("machines") and "--json" in tokens:
                from satsgate.envelope import finish

                names = extra.get("machines")
                body = finish(
                    {
                        "schema_version": 1,
                        "ok": False,
                        "status": "machine_needed",
                        "exit_code": 2,
                        "machines": names,
                        "error": {
                            "code": "machine_needed",
                            "message": str(getattr(exc, "message", exc)),
                            "fix": "Repeat the command with --machine.",
                        },
                    }
                )
                sys.stdout.write(json.dumps(body) + "\n")
                return 2
            try:
                folder = resolve_root(Path.cwd(), project_flag) if project_flag else Path.cwd()
            except ContextError as resolve_exc:
                load_error = resolve_exc
        if load_error is not None:
            if "--json" in tokens:
                from satsgate.envelope import finish

                body = finish(
                    {
                        "schema_version": 1,
                        "ok": False,
                        "status": load_error.code,
                        "exit_code": load_error.exit_code,
                        "error": {"code": load_error.code, "message": load_error.message, "fix": load_error.fix},
                    }
                )
                sys.stdout.write(json.dumps(body) + "\n")
                return load_error.exit_code
            sys.stderr.write(load_error.message + "\n" + load_error.fix + "\n")
            return load_error.exit_code
        if folder is not None:
            os.chdir(folder)
    if args.version:
        sys.stdout.write(version_line())
        return 0
    if args.command == "price":
        return run_price(price_options_from(args, parser))
    if args.command == "try":
        return run_try(try_options_from(args))
    if args.command == "status":
        return run_status(status_options_from(args))
    if args.command == "topup":
        return run_topup(topup_options_from(args))
    if args.command == "referral":
        return run_referral(ReferralOptions(api_url=args.api_url, json_mode=bool(args.json), use=args.use))
    if args.command == "help":
        return run_help(json_mode=bool(args.json))
    if args.command == "menu":
        if args.json or not _streams_are_tty():
            return run_help(json_mode=bool(args.json))
        return _open_start_screen()
    if args.command == "email":
        return run_email(EmailOptions(address=args.address, remove=bool(args.remove), api_url=args.api_url, json_mode=bool(args.json)))
    if args.command == "site":
        return run_site(
            SiteOptions(action=args.action or "list", slug=args.slug, yes=bool(args.yes), api_url=args.api_url, json_mode=bool(args.json))
        )
    if args.command == "update":
        return run_update(args)
    if args.command == "project":
        action = args.action or "list"
        if action == "ls":
            action = "list"
        return run_project(
            ProjectOptions(
                action=action,
                name=args.name,
                lightning=args.lightning,
                inherit=bool(args.inherit),
                usdc=bool(args.usdc),
                write_env=bool(args.write_env),
                yes=bool(args.yes),
                json_mode=bool(args.json),
                api_url=args.api_url,
                machine=getattr(args, "machine", None) or machine_flag,
            )
        )
    if args.command == "account":
        return run_account(
            AccountOptions(action=args.action, yes=bool(args.yes), json_mode=bool(args.json), api_url=args.api_url)
        )
    if args.command == "machines":
        from satsgate.machinescmd import MachinesOptions, run_machines

        interactive = (not bool(args.json)) and _streams_are_tty() and (args.action or "list") == "list" and not args.target
        return run_machines(
            MachinesOptions(
                action=args.action or "list",
                target=args.target,
                name=args.name,
                new_name=args.new_name,
                yes=bool(args.yes),
                json_mode=bool(args.json),
                api_url=args.api_url,
                interactive=interactive,
            )
        )
    if args.command == "redetect":
        from satsgate.redetect import RedetectOptions, run_redetect

        return run_redetect(
            RedetectOptions(json_mode=bool(args.json), api_url=args.api_url),
        )
    if args.command == "usdc":
        return run_usdc(
            UsdcOptions(check=bool(args.check), replace=bool(args.replace), api_url=args.api_url, json_mode=bool(args.json))
        )
    if args.command == "service-url":
        from satsgate.servicecmd import ServiceUrlOptions, run_service_url

        return run_service_url(
            ServiceUrlOptions(url=args.url, json_mode=bool(args.json), api_url=args.api_url, project=project_flag, machine=machine_flag)
        )
    if args.command == "rename":
        from satsgate.renamecmd import RenameOptions, run_rename

        return run_rename(
            RenameOptions(name=args.name, json_mode=bool(args.json), api_url=args.api_url, project=project_flag, machine=machine_flag)
        )
    if args.command is None:
        if not bool(getattr(args, "json", False)) and _streams_are_tty():
            return _open_start_screen()
        return run_help(json_mode=False)
    if args.command != "init":
        parser.print_help(sys.stderr)
        return 2
    if args.app_name and not args.target:
        parser.error("--app-name needs --target fly or --target cloudflare")
    parsed = []
    for value in args.paid_tool:
        tool = parse_paid_tool(value)
        if tool is None:
            parser.error(f"--paid-tool {value!r}: use NAME=SATS, a tool name and 1 to 10000000 sats")
        parsed.append(tool)
    if parsed and args.kind != "mcp":
        parser.error("--paid-tool needs --kind mcp")
    args.parsed_tools = parsed
    prices = []
    for value in args.price:
        try:
            prices.append(parse_flag(value))
        except CatalogError as exc:
            parser.error(str(exc))
    args.parsed_prices = prices
    return run_init(options_from(args))


def main(argv: list[str] | None = None) -> None:
    # Every command this run prints is spelled the way it was started (uvx, python -m, or satsgate on PATH).
    invocation.set_style(invocation.detect())
    tokens = list(sys.argv[1:] if argv is None else argv)
    notice = update_notice.maybe_start(tokens)
    try:
        code = run(argv)
    except KeyboardInterrupt:
        lead = "\n" if sys.stderr.isatty() else ""
        sys.stderr.write(f"{lead}Stopped.\n")
        raise SystemExit(130)
    except SystemExit as exc:
        status = exc.code
        if status is None:
            status = 0
        elif not isinstance(status, int):
            status = 1
        update_notice.maybe_print(status, notice)
        raise
    update_notice.maybe_print(code, notice)
    raise SystemExit(code)


if __name__ == "__main__":
    main()
