"""`satsgate init --mode gate`: sell routes on the hosted gate (gate.satsgate.org). Your server checks a receipt.

Buyers pay at ``https://gate.satsgate.org/<site><path>``. The gate hands them a receipt and the URL of your
server. Your server checks the receipt with the site secret (``gate_receipts`` below, or the proxy in receipt
mode). Prices live on the core, so ``satsgate price`` changes them at once, with no restart.

Every text a seller reads about the hosted gate lives here.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from satsgate import catalog as price_table
from satsgate import files

GATE_FILE = "satsgate-gate.json"
GATE_BASE = "https://gate.satsgate.org"
MAX_ROUTES = 200  # the core limit per site (SATSGATE_SITES_MAX_ROUTES); the core has the last word
MAX_SITES = 3  # the core limit per account (SATSGATE_SITES_MAX_PER_ACCOUNT); the core has the last word
CHECK_PATH = "/.well-known/satsgate-check"
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$")


SNIPPET = 'from satsgate import gate_receipts\napp = gate_receipts(app)'


class GateError(Exception):
    """A stop with a machine-readable code, a sentence for a person, and the command that fixes it."""

    def __init__(self, code: str, message: str, *, exit_code: int = 3, status: str | None = None, fix: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.status = status or code
        self.fix = fix


# ---------------------------------------------------------------- names


def slug_from_folder(root: Path) -> str:
    """A site name from the folder name: lowercase letters, digits and dashes, 3 to 40 characters."""
    raw = re.sub(r"[^a-z0-9]+", "-", root.resolve().name.lower()).strip("-")[:40].strip("-")
    if len(raw) < 3:
        raw = (raw + "-api").strip("-")
    if len(raw) < 3:
        raw = "my-api"
    return raw


def _site_segment(slug: str) -> str:
    """One URL segment. A hand-edited site name cannot climb out of /v1/sites/."""
    return quote(str(slug), safe="")


def check_slug(slug: str) -> str:
    text = (slug or "").strip().lower()
    if not _SLUG.fullmatch(text):
        raise GateError(
            "invalid_site",
            f"{(slug or '').strip() or 'That'} cannot be a site name. Use 3 to 40 lowercase letters, digits or dashes, "
            "starting and ending with a letter or digit. Example: --site my-api.",
            exit_code=2,
            status="usage",
        )
    return text


def check_origin(url: str) -> str:
    """The same shape rules as the core, so a typo stops before any call. The core also checks the address."""
    raw = (url or "").strip().rstrip("/")
    parts = urlsplit(raw)
    if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment or parts.username or parts.password:
        raise GateError(
            "invalid_origin",
            f"{(url or '').strip() or 'The public URL'} must be the https address where buyers reach your API, with no query. "
            "Example: --public-url https://api.example.com.",
            exit_code=2,
            status="usage",
        )
    return raw


# ---------------------------------------------------------------- the route list


@dataclass
class Plan:
    routes: dict[str, int] = field(default_factory=dict)  # gate path -> sats
    not_sold: list[dict[str, str]] = field(default_factory=list)
    free: list[str] = field(default_factory=list)
    free_found: list[str] = field(default_factory=list)  # free paths your API published (Found 4 = sells 3 + leaves 1 free)
    groups: list[str] = field(default_factory=list)  # gate paths that come from a /x/** row of the table
    default_sats: int | str | None = None


def gate_path(target: str) -> str | None:
    """A table row as a gate route. `/x/**` and `/x/{id}` become `/x/*`. None: the gate cannot sell it alone."""
    glob = price_table.to_glob(target)
    if glob == price_table.CATCH_ALL:
        return None
    if glob.endswith("/**"):
        glob = glob[:-3] + "/*"
    if glob == "/*" or "**" in glob:
        return None
    if "*" in glob[:-2] or ("*" in glob and not glob.endswith("/*")):
        return None
    return glob


def plan_routes(table: price_table.Catalog) -> Plan:
    """What the gate sells. Free rows are not sold. The default (/**) is not a route: every route the table
    lists is sold at its own price, and the default price applies to each listed route that has none."""
    plan = Plan()
    groups = [
        (price_table.to_glob(row.target), row.price)
        for row in table.rows
        if row.price not in (None, "free") and price_table.to_glob(row.target).endswith("/**")
        and row.target != table.default_target
    ]
    for row in table.rows:
        if row.target == table.default_target:
            plan.default_sats = price_table.effective(table, row)
            continue
        value = price_table.effective(table, row)
        if value == "free":
            plan.free.append(price_table.to_glob(row.target))
            continue
        path = gate_path(row.target)
        if path is None:
            plan.not_sold.append(
                {
                    "target": row.target,
                    "reason": "pattern_not_supported",
                    "detail": f"The hosted gate sells exact paths and /prefix/* groups, not {row.target}. "
                    f"Price its group instead, for example --price {_group_hint(row.target)}={value}.",
                }
            )
            continue
        glob = price_table.to_glob(row.target)
        if row.price is None and any(g != glob and price_table._covers(g, glob) and p == value for g, p in groups):
            continue  # its /x/** group already sells it at this price
        plan.routes[path] = int(value)
        if glob.endswith("/**"):
            plan.groups.append(path)
    return plan


def _group_hint(target: str) -> str:
    glob = price_table.to_glob(target)
    head = []
    for part in glob.split("/")[1:]:
        if "*" in part:
            break
        head.append(part)
    return "/" + "/".join(head) + "/**" if head else "/api/**"


def check_limit(plan: Plan) -> None:
    if len(plan.routes) > MAX_ROUTES:
        groups = len(set(plan.groups))
        mixed = (
            f" ({groups} {'group' if groups == 1 else 'groups'} and {len(plan.routes) - groups} exact "
            f"{'path' if len(plan.routes) - groups == 1 else 'paths'}; a path inside a group that has a price of its own "
            "counts as one more route)"
            if groups
            else ""
        )
        raise GateError(
            "route_limit",
            f"The hosted gate sells up to {MAX_ROUTES} {'route' if MAX_ROUTES == 1 else 'routes'} per site and this table lists {len(plan.routes)}{mixed}. "
            "Price a group with one row instead of one row per route, for example --price '/reports/**=20', "
            "then run satsgate init --mode gate again.",
            fix="satsgate init --mode gate --price '/reports/**=20'",
        )
    if not plan.routes:
        raise GateError(
            "no_routes",
            "Nothing in the table has a price the hosted gate can sell. Give a route a price, for example "
            "--price /weather=15, and run satsgate init --mode gate again.",
            exit_code=2,
            status="usage",
            fix="satsgate init --mode gate --price /weather=15",
        )


# ---------------------------------------------------------------- the core


class SitesApi:
    """The site endpoints of the core, with the account key. httpx only, like satsgate status."""

    def __init__(self, api_url: str, key: str, transport: Any = None) -> None:
        self.base = api_url.rstrip("/")
        self.http = httpx.Client(timeout=20.0, transport=transport, headers={"X-Api-Key": key})

    def close(self) -> None:
        self.http.close()

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        try:
            response = self.http.request(method, self.base + path, json=body)
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise GateError(
                "core_unreachable",
                "The Satsgate API did not answer. Nothing else was changed. Run the same command again in a minute.",
                exit_code=1,
                status="failed",
            ) from exc
        if response.status_code >= 400 or not isinstance(data, dict) or data.get("ok") is False:
            raise _core_error(response.status_code, data if isinstance(data, dict) else {})
        return data

    def mine(self) -> list[dict]:
        return [s for s in self._call("GET", "/v1/sites/mine").get("sites") or [] if isinstance(s, dict)]

    def create(self, *, slug: str, name: str, origin_url: str, accept_terms: str | None) -> dict:
        body: dict[str, Any] = {"slug": slug, "display_name": name, "origin_url": origin_url}
        if accept_terms:
            body["accept_terms"] = accept_terms
        return self._call("POST", "/v1/sites", body)

    def update(self, slug: str, **fields: Any) -> dict:
        return self._call("PATCH", f"/v1/sites/{_site_segment(slug)}", fields)["site"]

    def add_route(self, slug: str, path: str, sats: int) -> dict:
        return self._call("POST", f"/v1/sites/{_site_segment(slug)}/routes", {"path": path, "price_sats": sats})["route"]

    def set_price(self, slug: str, route_id: int, sats: int) -> dict:
        return self._call("PATCH", f"/v1/sites/{_site_segment(slug)}/routes/{route_id}", {"price_sats": sats})["route"]

    def remove_route(self, slug: str, route_id: int) -> None:
        self._call("DELETE", f"/v1/sites/{_site_segment(slug)}/routes/{route_id}")

    def verify(self, slug: str) -> dict:
        return self._call("POST", f"/v1/sites/{_site_segment(slug)}/verify-origin")

    def rotate(self, slug: str) -> dict:
        return self._call("POST", f"/v1/sites/{_site_segment(slug)}/rotate-secret")


_CORE_FIXES = {
    "terms_not_accepted": (
        "The Satsgate terms are not accepted on this account, so the site was not created.",
        "satsgate init --mode gate --accept-terms",
    ),
    "site_limit": (f"This account already has {MAX_SITES} sites, the most it can have.", None),
    "route_limit": (f"This site already has {MAX_ROUTES} routes, the most it can have.", None),
    "payee_flagged": (
        "Paid service is paused for this account: its payout address is blocked. No site was changed. "
        "Next step: contact Satsgate support (see SUPPORT.md in the repository).",
        None,
    ),
    "account_suspended": ("This account is suspended. No site was changed.", None),
    "region_unavailable": ("The hosted gate is not available from your region. No site was changed.", None),
    "origin_rejected": (
        "The core refused that URL: it must be a public https address (not a private or local one).",
        None,
    ),
    "invalid_origin": ("The core refused that URL. Use the https address where buyers reach your API, with no query.", None),
    "insufficient_scope": ("The saved key cannot manage sites. init uses the account key or a machine key in ~/.satsgate.", None),
    "rate_limited": (
        "The origin check ran 5 times in the last hour for this site. Wait an hour, then run satsgate init --mode gate again.",
        "satsgate init --mode gate",
    ),
    "origin_unreachable": (
        "The core could not reach your public URL. Check that your server is up and reachable over https.",
        "satsgate init --mode gate",
    ),
    "origin_check_failed": (
        "Your server answered the check, but not with this site's secret. "
        "Give your server SATSGATE_ORIGIN_SECRET from .env and restart it.",
        "satsgate init --mode gate",
    ),
}


def _core_error(status: int, data: dict) -> GateError:
    code = str(data.get("error") or f"http_{status}")
    message, fix = _CORE_FIXES.get(code, (f"The Satsgate API answered {code}.", None))
    if code in {"payee_flagged", "region_unavailable"} and isinstance(data.get("hint"), str):
        message = data["hint"]
    error = GateError(code, message, exit_code=4 if status == 429 else 3, fix=fix)
    error.core_status = status  # type: ignore[attr-defined]
    error.body = data  # type: ignore[attr-defined]
    return error


# ---------------------------------------------------------------- files


def read_gate_file(root: Path) -> dict | None:
    try:
        data = json.loads((root / GATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("site"), str) else None


def gate_document(site: dict, routes: dict[str, int], api_url: str, free: list[str], free_found: list[str] | None = None) -> dict:
    origin = str(site.get("origin_url") or "")
    prefix = (urlsplit(origin).path or "").rstrip("/")
    return {
        "version": 1,
        "site": site["slug"],
        "gate_url": site.get("gate_url") or f"{GATE_BASE}/{site['slug']}/",
        "origin_url": origin,
        "mount_prefix": prefix,
        "api_url": api_url,
        "routes": dict(sorted(routes.items())),
        "free": free,
        "free_found": list(free_found or []),
        "note": "Prices live on the hosted gate. Change them with satsgate price. Your server reads this file "
        "to know which paths need a receipt.",
    }


def write_gate_file(root: Path, document: dict) -> str:
    path = root / GATE_FILE
    files.refuse_symlink(path)
    text = json.dumps(document, indent=2) + "\n"
    existed = path.exists()
    if existed and files.read_text(path) == text:
        return "unchanged"
    files.atomic_write(path, text, mode=0o644)
    return "updated" if existed else "created"


def save_secret(root: Path, secret: str, *, replace: bool) -> str:
    """Write SATSGATE_ORIGIN_SECRET to .env. Called the moment the core returns it, before anything else."""
    path = root / ".env"
    files.refuse_symlink(path)
    existing = files.read_text(path) if path.exists() else ""
    merged, conflicts = files.merge_env(existing, {files.ORIGIN_SECRET: secret}, replace={files.ORIGIN_SECRET} if replace else set())
    if conflicts:
        raise GateError(
            "env_conflict",
            "SATSGATE_ORIGIN_SECRET in .env differs and was not changed.",
            fix="satsgate init --mode gate --rotate-secret",
        )
    if merged == existing and path.exists():
        return "unchanged"
    created = not path.exists()
    files.atomic_write(path, merged, mode=0o600 if created else files.mode_of(path))
    return "created" if created else "updated"


def env_secret(root: Path) -> str:
    """The site secret in .env (SATSGATE_ORIGIN_SECRET, or the SATSGATE_SITE_SECRET alias)."""
    path = root / ".env"
    if not path.exists() or path.is_symlink():
        return ""
    return files.secret_from_mapping(files.parse_env(files.read_text(path)))


# ---------------------------------------------------------------- sync


def sync_routes(api: SitesApi, slug: str, current: list[dict], wanted: dict[str, int]) -> dict[str, list[str]]:
    """Add and reprice. Never removes on its own: a route on the gate that the table does not list is reported."""
    by_path = {str(r.get("path")): r for r in current if isinstance(r, dict)}
    out: dict[str, list[str]] = {"added": [], "updated": [], "kept": [], "not_in_table": []}
    for path, sats in wanted.items():
        have = by_path.get(path)
        if have is None:
            api.add_route(slug, path, sats)
            out["added"].append(path)
        elif have.get("price_currency", "sats") != "sats" or have.get("price_sats") != sats:
            api.set_price(slug, int(have["id"]), sats)
            out["updated"].append(path)
        else:
            out["kept"].append(path)
    out["not_in_table"] = sorted(p for p in by_path if p not in wanted)
    return out


def origin_check_warning(code: str) -> str:
    """The warning for a core answer to verify-origin: origin_check_failed, origin_unreachable, origin_check_rate_limited."""
    return code if code.startswith("origin_") else f"origin_check_{code}"


def origin_problem(gate: dict) -> list[str]:
    """Why the origin check did not pass, the likely causes, and one next step. [] on a first run with no server yet."""
    check = gate.get("origin_check") or {}
    result = check.get("result")
    origin = str(gate.get("origin_url") or "your server").rstrip("/")
    again = "run satsgate init --mode gate again"
    if result == "origin_check_failed":
        return [
            f"The origin check did not pass: your server at {origin} answered, but not with this site's secret.",
            "Likely causes: it runs a different SATSGATE_ORIGIN_SECRET than .env (an old value, or an instance that was "
            f"not restarted); it was not redeployed after you set it; or {origin} is not the server you deployed.",
            f"Next step: give the server the SATSGATE_ORIGIN_SECRET from .env, restart or redeploy it, then {again}. "
            "The core allows 5 origin checks an hour per site.",
        ]
    if result == "origin_unreachable":
        return [
            f"The origin check did not pass: the core could not reach {origin} over https.",
            f"Likely causes: the server is down or still starting; {origin} is not a public address; or it is not the server you deployed. "
            "The address is saved in satsgate-gate.json. Change it with --public-url.",
            f"Next step: open {origin}{CHECK_PATH} in a browser (it answers 401 with a JSON error when the receipt check is on), then {again}.",
        ]
    if result == "rate_limited":
        return [_CORE_FIXES["rate_limited"][0]]
    if result not in (None, "not_installed", "ok"):
        message = _CORE_FIXES.get(str(result), (f"The Satsgate API answered {result}.", None))[0]
        return [f"The origin check did not pass ({result}). {message}"]
    if result == "not_installed" and not gate.get("created"):
        return [
            f"Not live yet: {origin} does not answer the receipt check at {CHECK_PATH}. "
            "A server that checks receipts answers there with a 401 and a JSON error.",
            "Likely causes: the server was not redeployed or restarted since you added gate_receipts; it is not reachable from here; "
            f"or {origin} is not the server you deployed. The address is saved in satsgate-gate.json. Change it with --public-url.",
            f"Next step: fix that, then {again}. The receipt check is app = gate_receipts(app), with gate_receipts from satsgate.",
        ]
    return []


def origin_action(gate: dict, command: str) -> dict[str, str] | None:
    """The owner's step for an agent when the site is not live because of the origin check."""
    result = (gate.get("origin_check") or {}).get("result")
    if gate.get("live") or result in (None, "ok"):
        return None
    if result == "not_installed":
        reason = "origin_check_needed"
        detail = " ".join(origin_problem(gate)[:2]) or (
            "Your server must check receipts: add app = gate_receipts(app) (from satsgate import gate_receipts), give it "
            "SATSGATE_ORIGIN_SECRET from .env and satsgate-gate.json, and deploy it."
        )
    else:
        reason = origin_check_warning(str(result))
        detail = " ".join(origin_problem(gate))
    return {"reason": reason, "detail": detail, "command": command}


def origin_answers_check(origin_url: str, transport: Any = None) -> bool:
    """True when something at the origin answers the check path like a receipt checker (a JSON 401 with no token).

    This costs nothing on the core, so init calls verify-origin (5 a site per hour) only when it can pass.
    """
    try:
        with httpx.Client(timeout=5.0, transport=transport, follow_redirects=False) as http:
            response = http.get(origin_url.rstrip("/") + CHECK_PATH, headers={"Accept": "application/json"})
        body = response.json()
    except (httpx.HTTPError, ValueError):
        return False
    return response.status_code == 401 and isinstance(body, dict) and isinstance(body.get("error"), str)


def activation_lines(site: dict) -> tuple[bool, list[dict[str, Any]]]:
    activation = site.get("activation") or {}
    reasons = [r for r in activation.get("reasons") or [] if isinstance(r, dict)]
    return bool(activation.get("live")), reasons


# ---------------------------------------------------------------- at the origin


def _sold(paths: list[str], path: str) -> bool:
    for stored in paths:
        if stored == path:
            return True
        if stored.endswith("/*") and stored.count("*") == 1:
            prefix = stored[:-2]
            if path == prefix or path.startswith(prefix + "/"):
                return True
    return False


RECEIPTS_PATH = ".satsgate/receipts.sqlite3"


def _receipt_store(path: str = RECEIPTS_PATH) -> Any:
    """The replay record of your server: a SQLite file in .satsgate/, in the folder the server starts from.

    The folder is made here (owner only) when it is missing, so a deploy needs no extra step. When the server cannot
    write there (read-only disk, other user), the error says so and names the one-line fix.
    """
    from satsgate_sdk.receipts import SqliteReceiptStore

    target = Path(path)
    try:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        return SqliteReceiptStore(str(target))
    except (OSError, sqlite3.Error) as exc:
        reason = (getattr(exc, "strerror", None) or str(exc)).rstrip(".")
        raise RuntimeError(
            f"The receipt store {target.resolve()} cannot be opened ({reason}). "
            "Let your server write to that folder, or give gate_receipts a path it can write: "
            "gate_receipts(app, store=SqliteReceiptStore('/tmp/receipts.sqlite3')), "
            "with SqliteReceiptStore from satsgate_sdk.receipts. error=receipt_store_unavailable"
        ) from None


def gate_receipts(app: Any, routes: str = GATE_FILE, *, store: Any = None, secret: str | None = None) -> Any:
    """Wrap an ASGI app: the paths sold on the hosted gate need a Satsgate-Receipt, everything else passes.

    Reads the site and its paths from satsgate-gate.json (again when the file changes, so a satsgate price that adds
    a route needs no restart), and the secret from SATSGATE_ORIGIN_SECRET (the environment, else ./.env). Answers the
    origin check.
    """
    from satsgate_sdk.receipts import SatsgateReceiptMiddleware

    path = Path(routes)
    if secret is not None:
        key = secret
    else:
        try:
            key = files.secret_from_mapping(dict(os.environ))
            if not key:
                # Not in the environment: ./.env of the folder the server starts from (local runs). The environment wins.
                dotenv = Path(".env")
                if dotenv.is_file() and not dotenv.is_symlink():
                    key = files.secret_from_mapping(files.parse_env(files.read_text(dotenv)))
        except files.FileRefusal as exc:
            raise RuntimeError(f"{exc} error={exc.code}") from exc
    if not key:
        raise RuntimeError(
            f"{files.ORIGIN_SECRET} is not set, and ./.env does not have it. Start your server from the folder where "
            "satsgate init --mode gate wrote .env, or give it the value from .env in its environment."
        )
    state: dict[str, Any] = {"mtime": None, "paths": [], "guard": None, "checked": 0.0}
    receipts_store = store if store is not None else _receipt_store()

    def load() -> None:
        now = time.monotonic()
        if state["guard"] is not None and now - state["checked"] < 2.0:
            return
        state["checked"] = now
        mtime = path.stat().st_mtime_ns
        if mtime == state["mtime"]:
            return
        doc = json.loads(path.read_text(encoding="utf-8"))
        state["paths"] = list((doc.get("routes") or {}).keys())
        state["prefix"] = str(doc.get("mount_prefix") or "")
        state["guard"] = SatsgateReceiptMiddleware(
            app, site=str(doc["site"]), secret=key, store=receipts_store, mount_prefix=state["prefix"]
        )
        state["mtime"] = mtime

    load()

    async def asgi(scope, receive, send):
        if scope.get("type") != "http":
            await app(scope, receive, send)
            return
        load()
        full = scope.get("path") or "/"
        prefix = state.get("prefix") or ""
        if prefix and (full == prefix or full.startswith(prefix + "/")):
            route = full[len(prefix):] or "/"
        else:
            route = full
        if route == CHECK_PATH or _sold(state["paths"], route):
            await state["guard"](scope, receive, send)
            return
        await app(scope, receive, send)

    return asgi


# ---------------------------------------------------------------- init --mode gate


def fingerprint(secret: str) -> str:
    import hashlib

    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:16]


def _pick_site(sites: list[dict], slug: str | None, origin: str | None) -> dict | None:
    if slug:
        return next((s for s in sites if s.get("slug") == slug), None)
    if origin:
        same = [s for s in sites if str(s.get("origin_url") or "").rstrip("/") == origin]
        if len(same) == 1:
            return same[0]
    return None


def _site_limit(sites: list[dict]) -> GateError:
    names = ", ".join(str(s.get("slug")) for s in sites)
    first = str(sites[0].get("slug")) if sites else "my-api"
    return GateError(
        "site_limit",
        f"This account already has {len(sites)} sites ({names}), the most it can have. "
        f"Use one of them with --site, for example --site {first}, or delete one you no longer need.",
        fix=f"satsgate init --mode gate --site {first}",
    )


def _gate_target(path: str) -> str:
    """A gate route as a table row. `/prefix/*` is `/prefix/**` (the reverse of gate_path)."""
    if path.endswith("/*") and not path.endswith("/**"):
        return path[:-2] + "/**"
    return path


def _catalog_from_routes(routes: list[dict]) -> price_table.Catalog:
    """The table a re-read carries prices from: each route the site sells now, at its price."""
    table = price_table.new_catalog("api")
    for route in routes:
        path = str(route.get("path") or "")
        price = route.get("price_sats")
        if not path or not isinstance(price, int):
            continue
        target = _gate_target(path)
        row = table.find(target)
        if row is None:
            table.rows.insert(price_table._insert_at(table), price_table.Row(target, price, "kept"))
        else:
            row.price = price
            row.source = "kept"
    return table


def _detect_from(options: Any, current: dict | None) -> str | None:
    """Where the gate reads routes: --upstream when it was passed, otherwise the public URL. Never a local default."""
    upstream = getattr(options, "upstream", None)
    if isinstance(upstream, str) and upstream.strip():
        return upstream.strip()
    if current is not None and current.get("origin_url"):
        return str(current["origin_url"]).rstrip("/")
    public = getattr(options, "public_url", None)
    if isinstance(public, str) and public.strip():
        return public.strip().rstrip("/")
    return None


def _table_plan(run: Any, options: Any, console: Any, transport: Any, current: dict | None, recorded: dict | None = None) -> Plan | None:
    """New site or --redetect: read the API and build the table. Re-run: the routes the gate sells now, plus --price."""
    from satsgate import init as setup

    if current is not None and current.get("routes") and not options.redetect:
        plan = Plan(routes={str(r["path"]): int(r["price_sats"]) for r in current["routes"] if r.get("price_sats")})
        for target, price in setup._all_prices(options):
            path = gate_path(target)
            if path is None:
                raise GateError(
                    "pattern_not_supported",
                    f"The hosted gate sells exact paths and /prefix/* groups, not {target}. Example: --price /reports/**=20.",
                    exit_code=2,
                    status="usage",
                )
            if price == "free":
                plan.routes.pop(path, None)
            else:
                plan.routes[path] = int(price)
        _keep_free_list(plan, recorded or {}, {str(r["path"]) for r in current["routes"]})
        console.step(
            f"Prices: keeping the {len(plan.routes)} {'route' if len(plan.routes) == 1 else 'routes'} the hosted gate sells now. "
            "To read your API again, run satsgate init --mode gate --redetect."
        )
        return plan
    existing = setup._Existing()
    if options.redetect and current is not None and current.get("routes"):
        existing = setup._Existing(state="own", table=_catalog_from_routes(list(current["routes"])), kind="api")
    table = setup._build_table(
        run, options, console, existing, transport, detect_from=_detect_from(options, current)
    )
    if table is None:
        return None
    run.catalog = price_table.to_json(table)
    run.detection = dict(table.detection)
    if console.human:
        # A person always reviews. Agents pass --price and never see the editor.
        if run.found_routes:
            console.say("Prices: the hosted gate sells only the routes listed here, each at its own price.")
        else:
            console.say(NO_ROUTES_REVIEW)
        price_table.review(table, console.ask, console.say, can_toggle_usdc=False, ui=getattr(console, "ui", None))
        run.catalog = price_table.to_json(table)
    plan = plan_routes(table)
    plan.free_found = [price_table.to_glob(t) for t in run.found_routes if price_table.to_glob(t) in plan.free]
    return plan


NO_ROUTES_REVIEW = (
    "The hosted gate sells only the routes you list, and none has a price yet. "
    'Add at least one below, for example "/weather 15", then press Enter on an empty line.'
)


def keep_flags(fix: str, options: Any) -> str:
    """A gate fix keeps the --site and --public-url of this run, so it is the command to run next, not an example."""
    if not fix.startswith("satsgate init --mode gate") or "--site" in fix:
        return fix  # a fix that names a site (another one, or SITE) must not move it to this URL
    site = getattr(options, "site", None)
    public = getattr(options, "public_url", None)
    if site and "--site" not in fix:
        fix += f" --site {site}"
    if public and "--public-url" not in fix:
        fix += f" --public-url {public}"
    return fix


def _keep_free_list(plan: Plan, recorded: dict, sold_now: set[str]) -> None:
    """A re-run does not read your API again, so it keeps the free list the first run saved (the defaults for a 0.8.0 file
    that lost it), minus every path the gate sells."""
    saved = recorded.get("free")
    free = [str(p) for p in saved] if isinstance(saved, list) and saved else list(price_table.FREE_DEFAULTS)
    plan.free = [p for p in free if p not in plan.routes and p not in sold_now]
    found = recorded.get("free_found")
    plan.free_found = [str(p) for p in found if str(p) in plan.free] if isinstance(found, list) else []


def new_site_command(options: Any, usdc_flag: str | None, *, human: bool) -> str:
    """init again for a new site, with this run's site, URL and prices, and --accept-terms last."""
    from satsgate import init as setup

    command = setup._rerun(options, human=human, usdc=usdc_flag)
    for target, price in setup._all_prices(options):
        command += " --price " + shlex.quote(f"{target}={price}")
    return command + " --accept-terms"


def _current_terms_for_new_site(run: Any, options: Any, console: Any, current: str, usdc_flag: str | None) -> str | None:
    """A new site needs the current terms (Decision 3, CLI only). The version to send, or None: stop, nothing created."""
    from satsgate import init as setup
    from satsgate import terms as terms_flow

    accepted = run.terms.get("version")
    url = run.terms_url or terms_flow.DEFAULT_URL
    if options.accept_terms:
        return current
    if console.human:
        console.say(f"Terms: this account accepted version {accepted}. A new site needs the current version, {current}.")
        console.say(f"Terms: {terms_flow.DECLARATION}")
        console.say(f"Read the terms: {url}")
        answer = console.ask(f"Accept the Satsgate terms (version {current}) for this site? [y/N] ")
        if answer.strip().lower() in {"y", "yes"}:
            return current
    command = new_site_command(options, usdc_flag, human=console.human)
    run.status = "terms_required"
    run.action_required.append(
        {
            "reason": "terms_not_accepted",
            "detail": f"A new site on the hosted gate needs the current Satsgate terms (version {current}). This account "
            f"accepted version {accepted}. No site was created. Read them first: {url}",
            "command": command,
        }
    )
    run.terms = {**run.terms, "next_step": f"No site was created. Accept the current terms (version {current}) to continue: {command}"}
    run.next_steps = [] if console.human else [command]
    setup._finish_success(run, console)
    return None


def finish(run: Any, options: Any, console: Any, root: Path, peeked: dict, sdk_transport: Any, transport: Any, raw_url: str) -> None:
    """Account, address and terms are done. Create or find the site, save its secret, sell the routes, check the origin."""
    from satsgate import init as setup
    if run.payee_flagged:
        # Conservative: a blocked payout address gets no new site and no route changes (same words as init and status).
        setup._fail(run, code="payee_flagged", step="gate", message="No site was changed. " + setup._BLOCKED_NEXT_STEP, exit_code=3, status="payee_flagged")
        return
    recorded = read_gate_file(root) or {}
    run.sdk_transport = sdk_transport
    api = SitesApi(raw_url, run.account_key or run.api_key, sdk_transport)
    try:
        _finish(run, options, console, root, api, recorded, transport, raw_url, peeked, sdk_transport)
    except files.FileRefusal as exc:
        setup._fail(run, code=exc.code, step="gate", message=str(exc), exit_code=3, status=exc.code)
        run.next_steps = [
            "Unset one of SATSGATE_ORIGIN_SECRET or SATSGATE_SITE_SECRET in .env so they match, or run satsgate init --mode gate --rotate-secret."
        ]
        if run.error:
            run.error["fix"] = "Unset one of SATSGATE_ORIGIN_SECRET or SATSGATE_SITE_SECRET in .env so they match."
    except GateError as stop:
        setup._fail(run, code=stop.code, step="gate", message=stop.message, exit_code=stop.exit_code, status=stop.status)
        if stop.fix:
            fix = keep_flags(stop.fix, options)
            run.error["fix"] = fix
            run.next_steps = [fix]
    finally:
        api.close()


def _finish(
    run: Any, options: Any, console: Any, root: Path, api: SitesApi, recorded: dict, transport: Any, raw_url: str,
    peeked: dict, sdk_transport: Any,
) -> None:
    from satsgate import init as setup

    origin = check_origin(options.public_url) if options.public_url else None
    slug = check_slug(options.site) if options.site else (recorded.get("site") or None)
    sites = api.mine()
    site = _pick_site(sites, slug, origin)
    gate: dict[str, Any] = {"site": None, "gate_url": None, "origin_url": None, "created": False, "secret": None, "terms_applied": None}
    run.gate = gate
    if site is None:
        if origin is None and console.human:
            console.step("Public URL: the https address where buyers reach your API. The hosted gate sends paid buyers there.")
            last_error: GateError | None = None
            for _attempt in range(3):
                try:
                    origin = check_origin(console.ask("Public URL (https://...): "))
                    last_error = None
                    break
                except GateError as exc:
                    last_error = exc
                    console.say(exc.message)
                    origin = None
            if origin is None and last_error is not None:
                raise last_error
        if origin is None:
            raise GateError(
                "missing_public_url",
                "The hosted gate needs the public https URL of your API. Pass --public-url, for example "
                "--public-url https://api.example.com.",
                exit_code=2,
                status="usage",
                fix="satsgate init --mode gate --public-url https://api.example.com",
            )
        if slug is None:
            slug = slug_from_folder(root)
            if console.human:
                typed = console.ask(f"Site name, the part after gate.satsgate.org/ [{slug}]: ").strip()
                slug = check_slug(typed) if typed else slug
        if len(sites) >= MAX_SITES:
            raise _site_limit(sites)
        if env_secret(root):
            raise GateError(
                "env_conflict",
                "SATSGATE_ORIGIN_SECRET in .env belongs to another setup (a proxy, or a site this folder no longer finds). "
                "Run satsgate init --mode gate in a new folder, or use the site it belongs to with --site.",
                fix="satsgate init --mode gate --site SITE",
            )
    if site is None:
        options.public_url = origin
        options.site = slug
    plan = _table_plan(run, options, console, transport, site, recorded)
    if plan is None:
        if getattr(run, "status", None) == "redetect_failed" and (root / GATE_FILE).is_file():
            setup._mark(run, root, root / GATE_FILE, "unchanged", restricted=True)
        return
    check_limit(plan)
    # USDC on Base: the same question and flags as the other modes, after the routes and before the second terms ask.
    # It is only a choice (and, if asked for, a connect link on the account): the site is created or changed below.
    request, usdc_mode = _usdc_choice(run, options, console, root, raw_url, sdk_transport, site)
    if usdc_mode is None:
        return
    if run.payee_flagged:
        setup._fail(run, code="payee_flagged", step="gate", message="No site was changed. " + setup._BLOCKED_NEXT_STEP, exit_code=3, status="payee_flagged")
        return
    usdc_flag = request or (usdc_mode if usdc_mode != "off" else (run.usdc_mode if run.usdc_status == "pending" else None))
    # Second ask, right before anything is created or changed. The core refuses a site for an account that has not
    # accepted the current terms (app/main.py:1622-1627), so there is nothing to do without them.
    setup._terms_point(run, options, console, peeked, sdk_transport, raw_url, "before_site")
    if run.terms is not None and not run.terms.get("accepted"):
        command = setup._rerun(options, human=console.human, usdc=usdc_flag, accept_terms=True)
        run.status = "terms_required"
        run.action_required.append(
            {
                "reason": "terms_not_accepted",
                "detail": f"The hosted gate creates a site only after the owner accepts the Satsgate terms (version {run.terms['version']}). "
                f"Read them first: {run.terms_url or 'https://satsgate.org/terms'}",
                "command": command,
            }
        )
        run.terms = {**run.terms, "next_step": f"No site was created. Accept the terms to continue: {command}"}
        run.next_steps = [] if console.human else [command]
        setup._finish_success(run, console)
        return
    new_terms: str | None = None
    if site is None and run.terms is not None and run.terms.get("current_accepted") is False:
        current = run.terms.get("current_version")
        if isinstance(current, str) and current:
            new_terms = _current_terms_for_new_site(run, options, console, current, usdc_flag)
            if new_terms is None:
                return
    if site is None:
        try:
            if new_terms is None:
                created = api.create(slug=slug, name=slug, origin_url=origin, accept_terms=None)
            else:
                # Only with the owner's yes (human) or --accept-terms (agent) for this exact version.
                created = api.create(slug=slug, name=slug, origin_url=origin, accept_terms=new_terms)
        except GateError as exc:
            if exc.code == "slug_taken":
                other = f"{slug[:35]}-{secrets.token_hex(2)}"
                raise GateError(
                    "slug_taken",
                    f"The site name {slug} is taken. Pick another one, for example --site {other}.",
                    fix=f"satsgate init --mode gate --site {other}",
                ) from None
            if exc.code == "site_limit":
                raise _site_limit(api.mine()) from None
            raise
        # Shown once by the core: into .env first, before any other call can fail (rotate-secret is the way back).
        state = save_secret(root, created.pop("origin_secret"), replace=False)
        setup._mark(run, root, root / ".env", state, restricted=True)
        site = created["site"]
        gate.update(created=True, secret="saved")
        if new_terms is not None:
            gate["terms_applied"] = {"version": new_terms, "site": slug, "new": True}
            run.terms = {**run.terms, "version": new_terms, "accepted": True, "current_accepted": True}
        elif site.get("terms_version"):
            # The core stamps the account's accepted version on the new site (app/main.py:1624-1627). Say so.
            gate["terms_applied"] = {"version": site["terms_version"], "site": slug}
    else:
        slug = str(site["slug"])
        if origin and origin != str(site.get("origin_url") or "").rstrip("/"):
            site = api.update(slug, origin_url=origin)
            run.warnings.append("gate_origin_changed")
        have = env_secret(root)
        if options.rotate_secret or (not have and console.human and console.ask(
            "SATSGATE_ORIGIN_SECRET is not in .env. Make a new one? Your server will need the new value. [y/N] "
        ).strip().lower() in {"y", "yes"}):
            rotated = api.rotate(slug)
            state = save_secret(root, rotated.pop("origin_secret"), replace=True)
            setup._mark(run, root, root / ".env", state, restricted=True)
            site = next((s for s in api.mine() if s.get("slug") == slug), site)
            gate["secret"] = "rotated"
        elif not have:
            raise GateError(
                "origin_secret_missing",
                f"The site {slug} exists, but SATSGATE_ORIGIN_SECRET is not in .env, and the core shows it only once. "
                "Make a new one with --rotate-secret. Your server will need the new value.",
                fix="satsgate init --mode gate --rotate-secret",
            )
        elif site.get("secret_fingerprint") and fingerprint(have) != site.get("secret_fingerprint"):
            raise GateError(
                "origin_secret_mismatch",
                f"SATSGATE_ORIGIN_SECRET in .env is not the secret of site {slug}. "
                "Make a new one with --rotate-secret. Your server will need the new value.",
                fix="satsgate init --mode gate --rotate-secret",
            )
        else:
            gate["secret"] = "kept"
            setup._mark(run, root, root / ".env", "unchanged", restricted=True)
    site = _apply_usdc(run, api, slug, site, usdc_mode, request)
    synced = sync_routes(api, slug, list(site.get("routes") or []), plan.routes)
    if synced["not_in_table"]:
        run.warnings.append("gate_routes_not_in_table")
    if plan.not_sold:
        run.warnings.append("gate_pattern_not_supported")
    fresh = next((s for s in api.mine() if s.get("slug") == slug), site)
    accepted = run.terms.get("version") if run.terms is not None and run.terms.get("accepted") else None
    # Only a version the account has already accepted. Never the current terms field on its own.
    if isinstance(accepted, str) and accepted and fresh.get("terms_version") != accepted:
        fresh = api.update(slug, accept_terms=accepted)
        gate["terms_applied"] = {"version": run.terms["version"], "site": slug}
    live, reasons = activation_lines(fresh)
    check: dict[str, Any] = {"ran": False, "result": None}
    if not live and any(r.get("code") in {"origin_not_verified", "recheck_needed"} for r in reasons):
        if origin_answers_check(str(fresh["origin_url"]), setup._upstream_transport(transport)):
            check["ran"] = True
            try:
                api.verify(slug)
                check["result"] = "ok"
            except GateError as exc:
                check["result"] = exc.code
                run.warnings.append(origin_check_warning(exc.code))
            fresh = next((s for s in api.mine() if s.get("slug") == slug), fresh)
            live, reasons = activation_lines(fresh)
        else:
            check["result"] = "not_installed"
    routes_now = {str(r["path"]): int(r["price_sats"]) for r in fresh.get("routes") or [] if r.get("price_sats")}
    document = gate_document(fresh, routes_now, raw_url, plan.free, plan.free_found)
    setup._mark(run, root, root / GATE_FILE, write_gate_file(root, document), restricted=True)
    gate.update(
        site=slug,
        gate_url=document["gate_url"],
        origin_url=document["origin_url"],
        status=fresh.get("status"),
        live=live,
        routes=[{"path": p, "price_sats": s} for p, s in document["routes"].items()],
        free=list(plan.free),
        added=synced["added"],
        updated=synced["updated"],
        not_in_table=synced["not_in_table"],
        not_sold=plan.not_sold,
        default_sats=plan.default_sats,
        origin_check=check,
        why_not_live=[{"code": r.get("code"), "detail": r.get("detail")} for r in reasons],
    )
    from satsgate.gate_price import _catalog

    run.catalog = _catalog(routes_now)  # what the gate sells, not the local table: /** is not sold there
    run.snippet = SNIPPET
    run.prices_file = GATE_FILE
    setup._remember_mode(run, root, "gate", "api", GATE_FILE)
    gate["usdc"] = {"status": run.usdc_status, "mode": run.usdc_mode}
    if run.terms is not None and run.terms.get("current_accepted") is False:
        gate["terms_current"] = run.terms.get("current_version")
    gate["usdc_rerun"] = setup._rerun(options, human=console.human, usdc=run.usdc_mode or "live")
    found_free = len(plan.free_found)
    run.next_steps = closing_lines(gate, human=console.human, found_free=found_free)
    if run.lud21 and run.lud21.get("supported") is False:
        run.next_steps.append(setup.guide.guide_step("init", replace=True))
        if not console.human:
            run.address_options = setup.guide.address_options()
    setup.save_last_check(run, root, run.payee or "", (run.lud21 or {}).get("supported"))
    setup._fill_actions(run, options, human=console.human)
    if not live and not console.human:  # a person reads the same words in the closing lines
        step = origin_action(gate, setup._rerun(options, human=False))
        if step is not None:
            run.action_required.append(step)
    if not live:
        run.status = "origin_check_needed" if any(r.get("code") in {"origin_not_verified", "recheck_needed"} for r in reasons) else "not_live"
    setup._finish_success(run, console)


def closing_lines(gate: dict, *, human: bool, found_free: int = 0) -> list[str]:
    """found_free: routes your API published that the table leaves free (so Found 3 = sells 2 + leaves 1 free)."""
    routes = gate.get("routes") or []
    exact = [r["path"] for r in routes if "*" not in r["path"]]
    first = exact[0] if exact else (routes[0]["path"].replace("*", "example") if routes else "/")
    lines = [
        f"Site {gate['site']}: buyers pay at {gate['gate_url'].rstrip('/')}{first}, for example.",
        f"The hosted gate sells {len(routes)} {'route' if len(routes) == 1 else 'routes'}"
        + (f" and leaves {found_free} free" if found_free else "")
        + " (list: satsgate price). Paths not listed are not sold, and your server serves them as it does today.",
    ]
    if gate.get("default_sats") not in (None, "free"):
        lines.append(
            f"Every route listed got the default {gate['default_sats']} sats unless you gave it a price. "
            "The hosted gate has no catch-all: a new route is sold once you price it with satsgate price /route=SATS."
        )
    if gate.get("terms_applied"):
        applied = gate["terms_applied"]
        if applied.get("new"):
            lines.append(f"Terms: accepted the current version ({applied['version']}) for this account and site {applied['site']}.")
        else:
            lines.append(
                f"Terms: the version this account accepted ({applied['version']}) also covers site {applied['site']}. "
                "Nothing new was accepted."
            )
    current = gate.get("terms_current")
    if isinstance(current, str) and current and current != (gate.get("terms_applied") or {}).get("version"):
        lines.append(f"Terms: the current version is {current}. To accept it, run satsgate status --accept-terms.")
    for item in gate.get("not_sold") or []:
        lines.append(f"Not sold: {item['detail']}")
    if gate.get("not_in_table"):
        lines.append(
            "Still sold, not in your table: " + ", ".join(gate["not_in_table"])
            + ". Remove one with satsgate price /route=remove."
        )
    usdc = gate.get("usdc") or {}
    if usdc.get("status") == "on":
        label = "USDC on Base (test mode, Base Sepolia)" if usdc.get("mode") == "test" else "USDC on Base"
        lines.append(f"{label} is on for site {gate['site']}. Buyers pay your verified wallet directly.")
    elif usdc.get("status") == "pending":
        lines.append(f"USDC: connect the wallet with the saved link, then run: {gate.get('usdc_rerun')}")
    elif gate.get("usdc_rerun"):
        lines.append("To also accept USDC on Base, run satsgate init --mode gate --usdc. It gives you a link to connect a wallet.")
    if gate.get("live"):
        lines.append("Live: the origin check passed and the site takes payments now.")
        return lines
    codes = {r.get("code") for r in gate.get("why_not_live") or []}
    if codes & {"origin_not_verified", "recheck_needed"}:
        problem = origin_problem(gate)
        if problem:
            return lines + problem
        lines += [
            "Not live yet. Your server must check receipts. Install satsgate where your server runs (pip install -U satsgate), "
            "then add this to your app (FastAPI or Starlette), after you create app:",
            "",
            SNIPPET,
            "",
            "Deploy it with two things: satsgate-gate.json in the folder your server starts from, and SATSGATE_ORIGIN_SECRET "
            "(the value in .env) in its environment; started from this folder, gate_receipts also reads it from ./.env. Your server makes its own .satsgate/ folder there for receipts. "
            "Do not copy yours: it holds your project key. Then run satsgate init --mode gate again. "
            "It checks your server and turns the site on.",
        ]
        return lines
    for reason in gate.get("why_not_live") or []:
        lines.append(f"Not live yet: {reason.get('detail')}")
    return lines


def _usdc_choice(
    run: Any, options: Any, console: Any, root: Path, raw_url: str, sdk_transport: Any, site: dict | None
) -> tuple[str | None, str | None]:
    """(the --usdc flag, the mode to set: live, test or off). None as the mode: a failure already recorded."""
    from satsgate import init as setup

    ok, request = setup._usdc_request(run, options)
    if not ok:
        return None, None
    current = "off"
    if site is not None and site.get("rail_x402"):
        current = str(site.get("x402_mode") or "test")
    client = setup._client(raw_url, run.account_key, sdk_transport)
    try:
        mode = setup._decide_usdc(
            run, root, console, client, options, request, current, automatic=site is None or request is not None
        )
    finally:
        client.close()
    return request, mode


def _apply_usdc(run: Any, api: SitesApi, slug: str, site: dict, mode: str, request: str | None) -> dict:
    """Turn USDC on, keep it, or turn it off on the site. The core refuses it for an unverified or flagged wallet."""
    on = bool(site.get("rail_x402"))
    if mode in {"live", "test"} and not (on and site.get("x402_mode") == mode):
        try:
            site = api.update(slug, rail_x402=True, x402_mode=mode)
        except GateError as exc:
            if exc.code == "x402_mainnet_disabled":
                run.warnings.append("usdc_live_unavailable")
                mode = "off"
            elif exc.code == "payee_evm_not_verified":
                run.usdc_status, run.usdc_mode = "pending", mode
                mode = "off"
            else:
                raise
    elif mode == "off" and request == "off" and on:
        site = api.update(slug, rail_x402=False)
    run.x402 = mode != "off"
    if run.x402:
        run.usdc_mode, run.usdc_status = mode, "on"
    elif run.usdc_status != "pending":
        run.usdc_mode, run.usdc_status = None, "off"
    return site
