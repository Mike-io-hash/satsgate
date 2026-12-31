"""Landing page build, and the apex Caddy route."""

from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_landing  # noqa: E402

from test_terms_page import _caddy_binary, _docker_ready, _free_port, _get, _wrapper  # noqa: E402

CADDYFILE = ROOT / "Caddyfile"
LANDING_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'; object-src 'none'"
)

TEXT_CSP = (
    "default-src 'none'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'; object-src 'none'"
)


def _plans(**overrides: int) -> dict:
    base = {
        "quota": 500,
        "fee_msat": 2000,
        "fee_cap_bps": 1000,
        "topup_min_sats": 1000,
        "topup_min_usd_atomic": 1_000_000,
        "usdc_floor_usd_atomic": 1000,
    }
    base.update(overrides)
    return base


REF_PLACEHOLDER = '{{html (.Req.URL.Query.Get "ref")}}'


def test_prices_come_from_the_plans_document() -> None:
    generic = build_landing.render(_plans(), code=None)
    assert "500 free unlocks a month." in generic
    assert (
        "After that, paid from a prepaid balance you top up from 1,000 sats or 1 USDC. "
        "Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. "
        "Requests paid in USDC: at least US$0.001, until batch settlement exists."
    ) in generic
    assert "{{" not in generic
    changed = build_landing.render(
        _plans(
            quota=7,
            fee_msat=3000,
            fee_cap_bps=500,
            topup_min_sats=2500,
            topup_min_usd_atomic=2_500_000,
            usdc_floor_usd_atomic=2500,
        ),
        code=None,
    )
    assert "7 free unlocks a month." in changed
    assert "7 free live unlocks a month for each account, across all of its projects." in changed
    assert (
        "After that, paid from a prepaid balance you top up from 2,500 sats or 2.5 USDC. "
        "Fee per paid request, from your prepaid sats balance: 3 sats, or 5% of the price if lower. "
        "Requests paid in USDC: at least US$0.0025, until batch settlement exists."
    ) in changed
    for stale in ("500 free", "1,000 sats", "1 USDC", "10%", "US$0.001"):
        assert stale not in changed, stale
    ref = build_landing.render(_plans(), code='{{html (.Req.URL.Query.Get "ref")}}')
    assert 'uvx satsgate init --ref {{html (.Req.URL.Query.Get "ref")}}' in ref
    from app.referrals import REWARD_MAX_SATS, WINDOW_DAYS

    assert f"within {WINDOW_DAYS} days" in ref
    assert f"up to {REWARD_MAX_SATS:,} sats" in ref
    assert "10,000 sats" in ref
    assert 'href="/terms#referral-program"' in ref
    assert "No KYC and non-custodial." in generic


def test_build_copies_the_agent_files_byte_for_byte(tmp_path: Path) -> None:
    files = build_landing.build_files(_plans())
    assert set(files) == {"index.html", "ref.html", "llms.txt", "AGENTS.md", "robots.txt"}
    assert files["llms.txt"] == (ROOT / "llms.txt").read_text(encoding="utf-8")
    assert files["AGENTS.md"] == (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert files["robots.txt"] == (ROOT / "robots.txt").read_text(encoding="utf-8")
    dest = tmp_path / "dist"
    assert build_landing.main(["--dest", str(dest)]) == 0
    assert (dest / "llms.txt").read_bytes() == (ROOT / "llms.txt").read_bytes()
    assert (dest / "AGENTS.md").read_bytes() == (ROOT / "AGENTS.md").read_bytes()
    assert (dest / "robots.txt").read_bytes() == (ROOT / "robots.txt").read_bytes()
    assert build_landing.main(["--check", "--dest", str(dest)]) == 0
    (dest / "AGENTS.md").write_text("old\n", encoding="utf-8")
    assert build_landing.main(["--check", "--dest", str(dest)]) == 1
    assert build_landing.main(["--dest", str(dest)]) == 0
    assert build_landing.main(["--check", "--dest", str(dest)]) == 0
    (dest / "llms.txt").unlink()
    assert build_landing.main(["--check", "--dest", str(dest)]) == 1
    assert build_landing.main(["--dest", str(dest)]) == 0
    assert build_landing.main(["--check", "--dest", str(dest)]) == 0
    (dest / "robots.txt").unlink()
    assert build_landing.main(["--check", "--dest", str(dest)]) == 1
    assert build_landing.main(["--dest", str(dest)]) == 0
    assert build_landing.main(["--check", "--dest", str(dest)]) == 0
    robots = dest / "robots.txt"
    robots.write_bytes(robots.read_bytes().replace(b"Allow", b"allow", 1))
    assert build_landing.main(["--check", "--dest", str(dest)]) == 1


def test_robots_txt_allows_every_path() -> None:
    raw = (ROOT / "robots.txt").read_bytes()
    assert raw == b"User-agent: *\nAllow: /\n"
    text = raw.decode("utf-8")
    assert "disallow" not in text.lower()
    assert "sitemap" not in text.lower()


def test_agent_files_work_when_served_from_satsgate_org() -> None:
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    llms = (ROOT / "llms.txt").read_text(encoding="utf-8")
    # A relative link would resolve against https://satsgate.org/ and 404.
    for target in re.findall(r"\]\(([^)]*)\)", agents):
        assert target.startswith("https://"), target
    assert "(https://satsgate.org/llms.txt)" in agents
    assert "(https://satsgate.org/AGENTS.md)" in llms
    for target in re.findall(r"\]\(([^)]*)\)", llms):
        assert target.startswith("https://"), target
    for text in (agents, llms):
        assert "uvx satsgate init" in text
        assert "python -m satsgate init" in text
    assert "`stderr` may carry progress events" in agents


def test_compose_mounts_the_landing_folder_and_no_single_files() -> None:
    import yaml

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    volumes = compose["services"]["caddy"]["volumes"]
    assert "./web/landing/dist:/srv/landing:ro" in volumes
    # A single-file bind mount keeps the old inode after a git pull. The two files
    # reach the container through web/landing/dist instead.
    for volume in volumes:
        assert "llms.txt" not in volume and "AGENTS.md" not in volume, volume


def test_check_fails_when_the_build_is_stale(tmp_path: Path) -> None:
    dest = tmp_path / "dist"
    dest.mkdir()
    (dest / "index.html").write_text("old\n", encoding="utf-8")
    files = {"index.html": "new\n", "ref.html": "ref\n"}
    assert build_landing.check_dest(dest, files) == 1
    build_landing.write_dest(dest, files)
    assert build_landing.check_dest(dest, files) == 0


class _LandingCaddy:
    def __init__(self, port: int, landing: Path, work: Path) -> None:
        self.port = port
        self.landing = landing
        self.work = work
        self.proc: subprocess.Popen[str] | None = None
        self.container: str | None = None
        self.mounts: list[Path] = []
        self.log_path = work / "caddy.log"

    def start(self) -> None:
        if _docker_ready():
            self._start_docker()
        else:
            self._start_binary()
        self._wait()

    def _start_docker(self) -> None:
        wrapper = self.work / "Caddyfile"
        wrapper.write_text(_wrapper(self.port, "/etc/caddy/Caddyfile.prod"), encoding="utf-8")
        self.container = f"satsgate-landing-{self.port}"
        cmd = [
            "docker", "run", "--rm", "--network", "host", "--name", self.container,
            "-v", f"{CADDYFILE}:/etc/caddy/Caddyfile.prod:ro",
            "-v", f"{wrapper}:/etc/caddy/Caddyfile:ro",
            "-v", f"{self.landing}:/srv/landing:ro",
            "-v", f"{self.work / 'terms'}:/srv/terms:ro",
            "-v", f"{self.work / 'connect'}:/srv/connect:ro",
            "-e", "SATSGATE_HOSTNAME=api.satsgate.org",
            "-e", "SATSGATE_SITE_HOSTNAME=satsgate.org",
            "-e", "SATSGATE_REOWN_PROJECT_ID=test-reown-project",
            "caddy:2", "caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile",
        ]
        log = self.log_path.open("w", encoding="utf-8")
        self.proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, text=True)

    def _bind(self, name: str, src: Path) -> None:
        dst = Path("/srv") / name
        mkdir = subprocess.run(["sudo", "-n", "mkdir", "-p", str(dst)], check=False, capture_output=True, text=True)
        if mkdir.returncode != 0:
            pytest.fail(f"landing caddy test needs {dst}: {mkdir.stderr.strip()}")
        subprocess.run(["sudo", "-n", "umount", str(dst)], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        mounted = subprocess.run(["sudo", "-n", "mount", "--bind", str(src), str(dst)], check=False, capture_output=True, text=True)
        if mounted.returncode != 0:
            pytest.fail(f"landing bind mount failed: {mounted.stderr.strip()}")
        self.mounts.append(dst)

    def _start_binary(self) -> None:
        binary = _caddy_binary()
        if binary is None:
            pytest.fail("landing caddy test needs the caddy:2 image or a caddy binary")
        self._bind("landing", self.landing)
        self._bind("terms", self.work / "terms")
        self._bind("connect", self.work / "connect")
        wrapper = self.work / "Caddyfile"
        wrapper.write_text(_wrapper(self.port, str(CADDYFILE)), encoding="utf-8")
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ.get("HOME", ""),
            "SATSGATE_HOSTNAME": "api.satsgate.org",
            "SATSGATE_SITE_HOSTNAME": "satsgate.org",
            "SATSGATE_REOWN_PROJECT_ID": "test-reown-project",
        }
        log = self.log_path.open("w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [binary, "run", "--config", str(wrapper), "--adapter", "caddyfile"],
            stdout=log, stderr=subprocess.STDOUT, text=True, env=env,
        )

    def _wait(self) -> None:
        import time

        deadline = time.time() + (90 if self.container else 15)
        last = ""
        while time.time() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                pytest.fail("Caddy exited\n" + self.log_path.read_text(encoding="utf-8", errors="replace")[-4000:])
            try:
                status, _, _ = _get(self.port, "/")
            except OSError as exc:
                last = str(exc)
                time.sleep(0.2)
                continue
            if status in {200, 301}:
                return
            last = f"status {status}"
            time.sleep(0.2)
        pytest.fail(f"Caddy did not serve / ({last})")

    def stop(self) -> None:
        if self.container:
            subprocess.run(["docker", "rm", "-f", self.container], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        for dst in reversed(self.mounts):
            subprocess.run(["sudo", "-n", "umount", str(dst)], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_live_caddy_serves_the_landing(tmp_path: Path) -> None:
    text = CADDYFILE.read_text(encoding="utf-8")
    assert "handle / {" in text
    assert text.index("handle / {") < text.index("redir https://github.com/Mike-io-hash/satsgate 301")
    assert "@ref expression {query.ref}.matches('^ref-[0-9A-HJKMNP-TV-Z]{6}$')" in text
    assert "./web/landing/dist:/srv/landing:ro" in (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "web/landing/dist/" in (ROOT / ".gitignore").read_text(encoding="utf-8")

    files = build_landing.build_files(_plans())
    landing = tmp_path / "landing"
    build_landing.write_dest(landing, files)
    work = tmp_path / "work"
    (work / "terms").mkdir(parents=True)
    (work / "connect").mkdir()
    (work / "terms" / "index.html").write_text("terms", encoding="utf-8")
    (work / "connect" / "index.html").write_text("connect", encoding="utf-8")
    port = _free_port()
    server = _LandingCaddy(port, landing, work)
    try:
        server.start()
        status, headers, body = _get(port, "/")
        page = body.decode()
        assert status == 200
        assert "uvx satsgate init" in page and "--ref" not in page
        assert "Why Satsgate exists" in page
        assert "{{" not in page
        assert headers.get("content-security-policy") == LANDING_CSP
        assert headers.get("referrer-policy") == "no-referrer"
        assert headers.get("x-frame-options") == "DENY"
        assert "set-cookie" not in headers

        status, _, body = _get(port, "/?ref=ref-7KQ2M9")
        ref = body.decode()
        assert status == 200
        assert ref.count("uvx satsgate init --ref ref-7KQ2M9") == 2
        assert "Someone shared Satsgate with you." in ref
        assert "Open source on GitHub." in ref
        assert "Why Satsgate exists" in ref
        assert "{{" not in ref

        for query in (
            "/?ref=nope",
            "/?ref=%3Cscript%3E",
            "/?ref=%22%3E",
            "/?ref=ref-7KQ2M9ref-7KQ2M9",
            "/?ref=" + ("A" * 400),
            "/?ref=ref-7KQ2M9&ref=ref-7KQ2M9",
            "/?ref=r%C3%A9f-7KQ2M9",
        ):
            status, _, body = _get(port, query)
            generic = body.decode()
            assert status == 200, query
            assert "--ref" not in generic, query
            assert "{{" not in generic
            assert "<script>" not in generic.lower()

        other = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        other.request("GET", "/docs", headers={"Host": "satsgate.org"})
        response = other.getresponse()
        assert response.status == 301
        assert response.getheader("Location") == "https://github.com/Mike-io-hash/satsgate"
        response.read()
        other.close()

        for path, source in (("/llms.txt", "llms.txt"), ("/AGENTS.md", "AGENTS.md"), ("/robots.txt", "robots.txt")):
            status, headers, body = _get(port, path)
            assert status == 200, path
            assert headers.get("content-type") == "text/plain; charset=utf-8", path
            assert headers.get("cache-control") == "no-cache", path
            assert headers.get("x-content-type-options") == "nosniff", path
            assert headers.get("x-frame-options") == "DENY", path
            assert headers.get("referrer-policy") == "no-referrer", path
            assert headers.get("content-security-policy") == TEXT_CSP, path
            assert "set-cookie" not in headers, path
            assert body == (ROOT / source).read_bytes(), path
        # Another letter case serves the same file, not the redirect.
        status, headers, body = _get(port, "/AGENTS.MD")
        assert status == 200
        assert headers.get("content-type") == "text/plain; charset=utf-8"
        assert body == (ROOT / "AGENTS.md").read_bytes()
        # HEAD answers like GET, without a body.
        head = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        head.request("HEAD", "/llms.txt", headers={"Host": "satsgate.org"})
        response = head.getresponse()
        assert response.status == 200
        assert response.getheader("Content-Type") == "text/plain; charset=utf-8"
        response.read()
        head.close()
        head = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        head.request("HEAD", "/robots.txt", headers={"Host": "satsgate.org"})
        response = head.getresponse()
        assert response.status == 200
        assert response.getheader("Content-Type") == "text/plain; charset=utf-8"
        response.read()
        head.close()

        # Every other path keeps the redirect, including look-alikes and sub-paths.
        for path in ("/docs", "/llms.txt/", "/llms.txt/x", "/AGENTS.md/x", "/llms", "/agents.txt", "/ref.html", "/index.html", "/robots.txt/", "/robots.txt/x", "/robots"):
            other = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            other.request("GET", path, headers={"Host": "satsgate.org"})
            response = other.getresponse()
            assert response.status == 301, path
            assert response.getheader("Location") == "https://github.com/Mike-io-hash/satsgate", path
            response.read()
            other.close()
    finally:
        server.stop()


def test_missing_core_packages_exits_2(capsys, monkeypatch) -> None:
    def boom() -> dict:
        raise ModuleNotFoundError("dotenv")

    monkeypatch.setattr(build_landing, "_plans", boom)
    assert build_landing.main(["--check"]) == 2
    assert capsys.readouterr().err.strip() == build_landing._IMAGE_HINT


def test_plan_number_words() -> None:
    assert build_landing._sats_words(1000) == "1,000"
    assert build_landing._usdc_words(1_000_000) == "1"
    assert build_landing._usdc_words(2_500_000) == "2.5"
    assert build_landing._usdc_words(1000) == "0.001"
    assert build_landing._usdc_words(2500) == "0.0025"
    assert build_landing._usdc_words(0) == "0"
    assert build_landing._fee_sentence("2 sats", "10%", 1000) == (
        "Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. "
        "Requests paid in USDC: at least US$0.001, until batch settlement exists."
    )
    assert build_landing._fee_sentence("3 sats", "5%", 2500) == (
        "Fee per paid request, from your prepaid sats balance: 3 sats, or 5% of the price if lower. "
        "Requests paid in USDC: at least US$0.0025, until batch settlement exists."
    )
    assert build_landing._fee_sentence("2 sats", "10%", 0) == (
        "Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower."
    )
    assert build_landing._fee_words(1000) == "1 sat"
    assert build_landing._fee_words(1500) == "1.5 sats"
    assert build_landing._fee_words(2000) == "2 sats"
    assert "balance: 1 sat, or 10%" in build_landing.render(_plans(fee_msat=1000), code=None)
    assert "balance: 1.5 sats, or 10%" in build_landing.render(_plans(fee_msat=1500), code=None)
    assert not hasattr(build_landing, "_cap_sentence")


_CORE_LANDING_BUILD = (
    'docker run --rm --network none --user "$(id -u):$(id -g)" '
    '-v "$PWD:/repo" -w /repo "$(docker compose config --images satsgate)" '
    "python scripts/build_landing.py"
)


def test_runbook_builds_the_landing_in_the_core_service() -> None:
    import yaml

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "satsgate" in compose["services"]
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ENTRYPOINT" not in dockerfile
    assert "CMD " in dockerfile
    text = (ROOT / "docs" / "deploy-core-0.21.1.md").read_text(encoding="utf-8")
    assert _CORE_LANDING_BUILD in text
    assert _CORE_LANDING_BUILD + " --check" in text
    assert _CORE_LANDING_BUILD in build_landing._IMAGE_HINT


_APPROVED = (
    "<title>Satsgate: get paid per request by AI agents</title>",
    '<meta name="description" content="Satsgate lets you charge AI agents and people per request to an API or MCP server, in Lightning and USDC. No node to run. No KYC and non-custodial.">',
    "<h1>Satsgate</h1>",
    "Get paid per request, without running a node or a billing system.",
    "Charge AI agents in Lightning and USDC on the same 402.",
    "Payments go straight to your wallet. 500 free unlocks a month.",
    "Open source on GitHub. Built on open standards: L402 and x402.",
    "Why Satsgate exists",
    "You built an API or an MCP server that agents can call. Getting paid for each call means building things you did not set out to build.",
    "What that usually takes:",
    "A node of your own",
    "Channels to open, inbound liquidity to find, backups to keep, and a machine that must stay online.",
    "Accounts and cards",
    "The buyer needs an account and a card. An AI agent has neither, so it cannot pay you.",
    "Two protocols",
    "Lightning (L402) and USDC on Base (x402) each need their own invoices, proofs and checks.",
    "What Satsgate does instead:",
    "No node",
    "You give one Lightning Address and payments go to it.",
    "No account for the buyer",
    "The agent gets a 402 with an invoice, pays it and retries. Satsgate asks the buyer for no account, no card and no KYC.",
    "Both protocols on one 402",
    "Lightning, and USDC on Base if you turn it on.",
    "Minutes to a first payment",
    "Once you have a Lightning Address, <code>uvx satsgate try</code> (or <code>python -m satsgate try</code>) shows a real payment unlock a request in about five minutes.",
    "How it works",
    "Run the command in your project. It asks for one Lightning Address and sets up the proxy, protect(app) or the hosted gate.",
    "Buyers and their agents get a 402 with a Lightning invoice and, if you turn it on, USDC on Base.",
    "They pay your wallet directly. Satsgate checks the payment. Your proxy or your server then serves the request.",
    "Pricing",
    "500 free live unlocks a month for each account, across all of its projects.",
    "After that, paid from a prepaid balance you top up from 1,000 sats or 1 USDC. Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. Requests paid in USDC: at least US$0.001, until batch settlement exists.",
    "Buyers pay you directly: Satsgate takes no cut of their payment.",
    "No KYC and non-custodial. Satsgate never holds, receives, or forwards the buyer's payment.",
    "<dt>What</dt><dd>Satsgate is a paywall for an HTTP API or a remote MCP server. Buyers, human or AI agent, pay per request in Lightning or USDC on Base, on the same 402.</dd>",
    "<dt>Why</dt><dd>So a developer can charge small per-request amounts without running a Lightning node or building accounts and billing.</dd>",
    "<dt>For</dt><dd>Developers and small teams with an API, an MCP server or a tool, especially when the buyers are AI agents.</dd>",
    '<a href="https://github.com/Mike-io-hash/satsgate/blob/main/docs/api.md">Docs</a>',
    '<a href="https://github.com/Mike-io-hash/satsgate">GitHub</a>',
    '<a href="https://pypi.org/project/satsgate/">PyPI</a>',
    '<a href="https://api.satsgate.org/openapi.json">OpenAPI</a>',
)

_READING_ORDER = (
    "Satsgate",
    "Get paid per request, without running a node or a billing system.",
    "Charge AI agents in Lightning and USDC on the same 402.",
    "Payments go straight to your wallet.",
    "uvx satsgate init",
    "Open source on GitHub. Built on open standards: L402 and x402.",
    "Why Satsgate exists",
    "You built an API or an MCP server that agents can call. Getting paid for each call means building things you did not set out to build.",
    "What that usually takes:",
    "A node of your own",
    "Channels to open, inbound liquidity to find, backups to keep, and a machine that must stay online.",
    "Accounts and cards",
    "The buyer needs an account and a card. An AI agent has neither, so it cannot pay you.",
    "Two protocols",
    "Lightning (L402) and USDC on Base (x402) each need their own invoices, proofs and checks.",
    "What Satsgate does instead:",
    "No node",
    "You give one Lightning Address and payments go to it.",
    "No account for the buyer",
    "The agent gets a 402 with an invoice, pays it and retries. Satsgate asks the buyer for no account, no card and no KYC.",
    "Both protocols on one 402",
    "Lightning, and USDC on Base if you turn it on.",
    "Minutes to a first payment",
    "Once you have a Lightning Address, uvx satsgate try (or python -m satsgate try) shows a real payment unlock a request in about five minutes.",
    "How it works",
    "Run the command in your project. It asks for one Lightning Address and sets up the proxy, protect(app) or the hosted gate.",
    "Buyers and their agents get a 402 with a Lightning invoice and, if you turn it on, USDC on Base.",
    "They pay your wallet directly. Satsgate checks the payment. Your proxy or your server then serves the request.",
    "Pricing",
    "500 free live unlocks a month for each account, across all of its projects.",
    "After that, paid from a prepaid balance you top up from 1,000 sats or 1 USDC. Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. Requests paid in USDC: at least US$0.001, until batch settlement exists.",
    "Buyers pay you directly: Satsgate takes no cut of their payment.",
    "No KYC and non-custodial. Satsgate never holds, receives, or forwards the buyer's payment.",
    "In short",
    "What",
    "Satsgate is a paywall for an HTTP API or a remote MCP server. Buyers, human or AI agent, pay per request in Lightning or USDC on Base, on the same 402.",
    "Why",
    "So a developer can charge small per-request amounts without running a Lightning node or building accounts and billing.",
    "For",
    "Developers and small teams with an API, an MCP server or a tool, especially when the buyers are AI agents.",
    "Start",
    "In your project folder, run uvx satsgate init, or with pip: pip install -U satsgate, then python -m satsgate init. An agent adds --json, which does not prompt.",
    "Docs",
)

_NAV_HREFS = (
    "https://github.com/Mike-io-hash/satsgate/blob/main/docs/api.md",
    "https://github.com/Mike-io-hash/satsgate",
    "https://pypi.org/project/satsgate/",
    "https://api.satsgate.org/openapi.json",
)

_CONTRAST_PAIRS = (
    ("--fg", "--bg"),
    ("--fg", "--card"),
    ("--fg", "--code"),
    ("--fg", "--accent-soft"),
    ("--muted", "--bg"),
    ("--muted", "--card"),
    ("--link", "--bg"),
    ("--link", "--card"),
    ("--bg", "--accent"),
)

# Built from pieces so the public-text scan does not treat this negative check as copy.
_FORBIDDEN = (
    "comm" + "ission",
    "anon" + "ymous",
    "battle " + "tested",
    "battle-" + "tested",
    "it just " + "works",
)

_LANDING_BULLET = (
    '- Landing page: a "Why Satsgate exists" section, a card layout with a dark mode, '
    'and a plain-text "In short" block. The Pricing text now lists the top-up minimums, '
    "the Lightning cap and the USDC floor, all taken from the plan values."
)

_PAGES_STEP = (
    "This release changes the landing page (new sections, cards and Pricing lines). "
    "First keep a copy of the current web/landing/dist next to the step 1 backups. "
    "Caddy reads the files on each request and build_landing.py rewrites them in place, "
    "so Caddy needs no restart; recreate it only if the checks below still show the old page."
)


def _both() -> tuple[str, str]:
    plans = _plans()
    return build_landing.render(plans, code=None), build_landing.render(plans, code=REF_PLACEHOLDER)


def _visible_text(page: str) -> str:
    """Drop the style block and the tags. Inline tags leave the words beside them."""
    without_style = re.sub(r"<style>.*?</style>", "", page, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", "", without_style)
    return re.sub(r"\s+", " ", text).strip()


def _hrefs(page: str) -> list[str]:
    return re.findall(r'href="([^"]*)"', page)


def _channel(value: int) -> float:
    scaled = value / 255
    if scaled <= 0.04045:
        return scaled / 12.92
    return ((scaled + 0.055) / 1.055) ** 2.4


def _contrast(left: str, right: str) -> float:
    def luminance(color: str) -> float:
        red = int(color[1:3], 16)
        green = int(color[3:5], 16)
        blue = int(color[5:7], 16)
        return 0.2126 * _channel(red) + 0.7152 * _channel(green) + 0.0722 * _channel(blue)

    lighter = max(luminance(left), luminance(right))
    darker = min(luminance(left), luminance(right))
    return (lighter + 0.05) / (darker + 0.05)


def _css_variables(css: str, *, dark: bool) -> dict[str, str]:
    if dark:
        css = css[css.index("@media (prefers-color-scheme: dark)") :]
    start = css.index(":root {")
    block = css[start : css.index("}", start)]
    return {name: value.lower() for name, value in re.findall(r"(--[a-z0-9-]+):\s*(#[0-9a-fA-F]{6})", block)}


class _Structure(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.lang = ""
        self.h1: list[str] = []
        self.h2: list[str] = []
        self.levels: list[int] = []
        self.h3_section: list[str | None] = []
        self.current_h2: str | None = None
        self.sections: list[str | None] = []
        self.ids: set[str] = set()
        self.card_lists: list[str | None] = []
        self.viewport = 0
        self._open: list[str] = []
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value for key, value in attrs}
        if tag == "html":
            self.lang = values.get("lang") or ""
        if tag == "meta" and values.get("name") == "viewport":
            self.viewport += 1
        if values.get("id"):
            self.ids.add(values["id"] or "")
        if tag == "section":
            self.sections.append(values.get("aria-labelledby"))
        if tag in {"ul", "ol"} and "cards" in (values.get("class") or "").split():
            self.card_lists.append(values.get("role"))
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._open.append(tag)
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        if not (tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and self._open and self._open[-1] == tag):
            return
        self._open.pop()
        text = "".join(self._buf).strip()
        level = int(tag[1])
        self.levels.append(level)
        if tag == "h1":
            self.h1.append(text)
        elif tag == "h2":
            self.h2.append(text)
            self.current_h2 = text
        elif tag == "h3":
            self.h3_section.append(self.current_h2)
        self._buf = []

    def handle_data(self, data: str) -> None:
        if self._open:
            self._buf.append(data)


@pytest.mark.parametrize("snippet", _APPROVED)
def test_approved_copy_is_on_both_pages(snippet: str) -> None:
    index, ref = _both()
    assert snippet in index
    assert snippet in ref


def test_placeholders_stay_only_in_the_referral_commands() -> None:
    index, ref = _both()
    command = "uvx satsgate init --ref " + REF_PLACEHOLDER
    assert "{{" not in index
    assert "}}" not in index
    assert "--ref" not in index
    assert index.count("uvx satsgate init") == 2
    assert "<pre><code>cd your-project-folder\nuvx satsgate init</code></pre>" in index
    assert "<pre><code>cd your-project-folder\npip install -U satsgate\npython -m satsgate init</code></pre>" in index
    assert "<dd>In your project folder, run <code>uvx satsgate init</code>, or with pip: <code>pip install -U satsgate</code>, then <code>python -m satsgate init</code>. An agent adds <code>--json</code>, which does not prompt.</dd>" in index
    assert '<a href="/terms">Terms</a>' in index
    assert "/terms#referral-program" not in index
    pip_command = "python -m satsgate init --ref " + REF_PLACEHOLDER
    assert ref.count("{{") == 4
    assert ref.count("}}") == 4
    assert ref.count(REF_PLACEHOLDER) == 4
    assert ref.count(command) == 2
    assert ref.count(pip_command) == 2
    assert f"<pre><code>cd your-project-folder\n{command}</code></pre>" in ref
    assert f"<pre><code>cd your-project-folder\npip install -U satsgate\n{pip_command}</code></pre>" in ref
    assert f"<dd>In your project folder, run <code>{command}</code>, or with pip: <code>pip install -U satsgate</code>, then <code>{pip_command}</code>. An agent adds <code>--json</code>, which does not prompt.</dd>" in ref
    assert "Someone shared Satsgate with you." in ref
    assert 'href="/terms#referral-program"' in ref


_TRY_BLOCK = (
    '<p class="sub try-first"><strong>Try it first: no API needed, one real 10-sat payment to your own Lightning Address.</strong></p>\n'
    '<p class="label">Try it with uv</p>\n'
    "<pre><code>uvx satsgate try</code></pre>\n"
    '<p class="label">Try it with pip</p>\n'
    "<pre><code>pip install -U satsgate\npython -m satsgate try</code></pre>"
)
_INSTALL_COPY = (
    '<p class="sub">Run init in your project folder, on the machine where your project runs: your computer while you develop, or your server in production. If you already have a Satsgate account on another machine, init shows a code so you can link this machine to it.</p>',
    '<p class="label">Option 1 (uv)</p>',
    '<p class="label">Option 2 (pip)</p>',
    '<p class="sub try-first"><strong>Try it first: no API needed, one real 10-sat payment to your own Lightning Address.</strong></p>',
    '<p class="label">Try it with uv</p>',
    "<pre><code>uvx satsgate try</code></pre>",
    '<p class="label">Try it with pip</p>',
    "<pre><code>pip install -U satsgate\npython -m satsgate try</code></pre>",
)


@pytest.mark.parametrize("snippet", _INSTALL_COPY)
def test_both_install_options_and_try_are_on_both_pages(snippet: str) -> None:
    index, ref = _both()
    assert snippet in index
    assert snippet in ref


def test_install_block_reads_in_order_and_try_needs_no_api() -> None:
    index, ref = _both()
    for page in (index, ref):
        text = _visible_text(page)
        position = 0
        for needle in (
            "Run init in your project folder, on the machine where your project runs: your computer while you develop, or your server in production. If you already have a Satsgate account on another machine, init shows a code so you can link this machine to it.",
            "Option 1 (uv)",
            "cd your-project-folder",
            "uvx satsgate init",
            "Option 2 (pip)",
            "cd your-project-folder",
            "pip install -U satsgate",
            "python -m satsgate init",
            "Try it first: no API needed, one real 10-sat payment to your own Lightning Address.",
            "Try it with uv",
            "uvx satsgate try",
            "Try it with pip",
            "pip install -U satsgate",
            "python -m satsgate try",
            "Open source on GitHub.",
        ):
            found = text.find(needle, position)
            assert found >= position, needle
            position = found + len(needle)
        assert "cd your-project-folder" not in _TRY_BLOCK
        assert "<script" not in page.lower()


def test_try_blocks_are_copyable_and_bold() -> None:
    index, ref = _both()
    for page in (index, ref):
        assert _TRY_BLOCK in page
        assert "<strong>Try it first: no API needed, one real 10-sat payment to your own Lightning Address.</strong>" in page
        assert ".try-first { color: var(--fg); margin: 1.8rem 0 0.3rem; }" in page
        assert "<script" not in page.lower()


def test_css_off_reading_order() -> None:
    index, ref = _both()
    index_order = list(_READING_ORDER)
    ref_order = list(_READING_ORDER)
    ref_order[-2] = (
        "In your project folder, run uvx satsgate init --ref "
        + REF_PLACEHOLDER
        + ", or with pip: pip install -U satsgate, then python -m satsgate init --ref "
        + REF_PLACEHOLDER
        + ". An agent adds --json, which does not prompt."
    )
    for page, order in ((index, index_order), (ref, ref_order)):
        text = _visible_text(page)
        position = 0
        for needle in order:
            found = text.find(needle, position)
            assert found >= position, needle
            position = found + len(needle)


def test_page_has_no_script_and_no_external_resource() -> None:
    index, ref = _both()
    index_hrefs = [*_NAV_HREFS[:3], "/terms", _NAV_HREFS[3]]
    ref_hrefs = ["/terms#referral-program", *_NAV_HREFS[:3], "/terms#referral-program", _NAV_HREFS[3]]
    for page, hrefs in ((index, index_hrefs), (ref, ref_hrefs)):
        lowered = page.lower()
        assert "<script" not in lowered
        assert "javascript:" not in lowered
        assert re.search(r"\son[a-z]+=", lowered) is None
        for tag in ("<img", "<link", "<iframe", "<form", "<object", "<embed", "<base"):
            assert tag not in lowered
        assert "style=" not in lowered
        assert "url(" not in lowered
        assert "@import" not in lowered
        assert "src=" not in lowered
        assert _hrefs(page) == hrefs
        og_url_tag = '<meta property="og:url" content="https://satsgate.org/">'
        assert page.count(og_url_tag) == 1
        leftover = page.replace(og_url_tag, "", 1)
        for href in sorted(set(hrefs), key=len, reverse=True):
            leftover = leftover.replace(href, "")
        assert "https://" not in leftover
        assert "http://" not in leftover


def test_open_graph_tags_are_on_both_pages() -> None:
    tags = (
        '<meta property="og:title" content="Satsgate: get paid per request by AI agents">',
        '<meta property="og:description" content="Satsgate lets you charge AI agents and people per request to an API or MCP server, in Lightning and USDC. No node to run. No KYC and non-custodial.">',
        '<meta property="og:type" content="website">',
        '<meta property="og:url" content="https://satsgate.org/">',
        '<meta property="og:site_name" content="Satsgate">',
    )
    index, ref = _both()
    for page in (index, ref):
        for tag in tags:
            assert page.count(tag) == 1
        title = re.search(r"<title>(.*?)</title>", page)
        og_title = re.search(r'<meta property="og:title" content="([^"]*)">', page)
        assert title is not None and og_title is not None
        assert og_title.group(1) == title.group(1)
        description = re.search(r'<meta name="description" content="([^"]*)">', page)
        og_description = re.search(r'<meta property="og:description" content="([^"]*)">', page)
        assert description is not None and og_description is not None
        assert og_description.group(1) == description.group(1)
        assert "og:image" not in page
        assert "twitter:" not in page
        assert 'rel="canonical"' not in page


def test_caddyfile_landing_csp_is_unchanged() -> None:
    text = CADDYFILE.read_text(encoding="utf-8")
    start = text.index("(satsgate_landing_headers)")
    block = text[start : text.index("\n}\n", start)]
    assert f'Content-Security-Policy "{LANDING_CSP}"' in block


def test_default_plans_document_renders_the_approved_pricing() -> None:
    script = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
for name in (
    "SATSGATE_FEE_MSAT",
    "SATSGATE_FEE_CAP_BPS",
    "SATSGATE_FREE_QUOTA",
    "SATSGATE_TOPUP_MIN_SATS",
    "SATSGATE_TOPUP_MIN_USD_ATOMIC",
    "SATSGATE_USDC_FEE_FLOOR_USD_ATOMIC",
):
    os.environ.pop(name, None)
os.environ["SATSGATE_ENV"] = "development"
os.environ["SATSGATE_MACAROON_SECRET"] = "landing-build-placeholder-secret-32b"
os.environ["SATSGATE_WALLET_MODE"] = "mock"
from app.pricing import plans_document
print(json.dumps(plans_document()))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, str(ROOT)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    document = json.loads(completed.stdout)
    page = build_landing.render(document, code=None)
    assert document["quota"] == 500
    assert document["fee_msat"] == 2000
    assert document["fee_cap_bps"] == 1000
    assert document["topup_min_sats"] == 1000
    assert document["topup_min_usd_atomic"] == 1_000_000
    assert document["usdc_floor_usd_atomic"] == 1000
    assert "500 free live unlocks a month for each account, across all of its projects." in page
    assert (
        "After that, paid from a prepaid balance you top up from 1,000 sats or 1 USDC. "
        "Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. "
        "Requests paid in USDC: at least US$0.001, until batch settlement exists."
    ) in page
    assert "Buyers pay you directly: Satsgate takes no cut of their payment." in page
    assert "No KYC and non-custodial. Satsgate never holds, receives, or forwards the buyer's payment." in page


def test_zero_usdc_floor_drops_the_usdc_clause() -> None:
    page = build_landing.render(_plans(usdc_floor_usd_atomic=0), code=None)
    assert page.count("Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower.</p>") == 1
    assert "Requests paid in USDC" not in page
    assert "On Lightning" not in page
    assert "US$" not in page
    assert "USDC, at least" not in page


def test_headings_lists_and_landmarks() -> None:
    index, ref = _both()
    for page in (index, ref):
        parsed = _Structure()
        parsed.feed(page)
        assert parsed.lang == "en"
        assert parsed.h1 == ["Satsgate"]
        assert parsed.h2 == ["Why Satsgate exists", "How it works", "Pricing", "In short"]
        assert parsed.h3_section
        assert set(parsed.h3_section) == {"Why Satsgate exists"}
        previous = 0
        for level in parsed.levels:
            assert level <= previous + 1
            previous = level
        assert parsed.sections == ["why", "how", "pricing", "short"]
        assert all(label in parsed.ids for label in parsed.sections)
        assert parsed.card_lists == ["list", "list", "list"]
        assert parsed.viewport == 1


def test_text_contrast_meets_aa() -> None:
    index, _ref = _both()
    css = re.search(r"<style>(.*)</style>", index, flags=re.DOTALL)
    assert css is not None
    style = css.group(1)
    assert "@media (prefers-color-scheme: dark)" in style
    for dark in (False, True):
        variables = _css_variables(style, dark=dark)
        for text, background in _CONTRAST_PAIRS:
            assert text in variables and background in variables
            ratio = _contrast(variables[text], variables[background])
            assert ratio >= 4.5, (dark, text, background, variables[text], variables[background], ratio)


def test_pages_stay_under_15000_bytes() -> None:
    index, ref = _both()
    assert len(index.encode()) < 15000
    assert len(ref.encode()) < 15000


def test_forbidden_public_words_are_absent() -> None:
    index, ref = _both()
    for page in (index, ref):
        lowered = page.lower()
        for word in _FORBIDDEN:
            assert word not in lowered


def test_build_then_check_and_a_changed_byte_is_stale(tmp_path: Path) -> None:
    dest = tmp_path / "dist"
    assert build_landing.main(["--dest", str(dest)]) == 0
    assert build_landing.main(["--check", "--dest", str(dest)]) == 0
    index = dest / "index.html"
    index.write_text(index.read_text(encoding="utf-8").replace("Satsgate", "SatsgatX", 1), encoding="utf-8")
    assert build_landing.main(["--check", "--dest", str(dest)]) == 1


def test_changelog_and_runbook_record_the_landing() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    before, after_heading = changelog.split("## [Landing] - 2026-12-10\n", 1)
    assert before.rfind("## [") == before.rfind("## [Docs] - 2026-12-10")
    above_docs = before.split("## [Docs] - 2026-12-10\n", 1)[0]
    assert above_docs.rfind("## [") == above_docs.rfind("## [Package release] - 2026-12-10")
    body, after = after_heading.split("## [0.21.1] - 2026-12-10\n", 1)
    assert "### Changed" in body
    assert _LANDING_BULLET in body
    assert "## [" not in body
    core = after.split("## [0.21.0] - 2026-12-10\n", 1)[0]
    assert _LANDING_BULLET not in core
    assert "referred_counts" in core
    runbook = (ROOT / "docs" / "deploy-core-0.21.1.md").read_text(encoding="utf-8")
    assert _CORE_LANDING_BUILD in runbook
    assert _CORE_LANDING_BUILD + " --check" in runbook
    assert "Recreate Caddy only if the landing output changed." not in runbook
    assert _PAGES_STEP in runbook
    assert (
        "`GET https://satsgate.org/` returns 200 with the unchanged Content-Security-Policy "
        "and `Cache-Control: no-store`; the body contains \"Why Satsgate exists\", is under 15,000 bytes and has no script."
    ) in runbook
    assert (
        "`GET https://satsgate.org/?ref=<the test account's code>` shows the code in two install commands, "
        "and `?ref=nope` serves the generic page."
    ) in runbook
    assert "Restore the saved web/landing/dist copy; no restart is needed." in runbook
    assert "pass the same `-e` here." in runbook
    assert "--env-file" not in runbook


def test_landing_build_does_not_reuse_the_pinned_core_address() -> None:
    import yaml

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    pinned = compose["services"]["satsgate"]["networks"]["internal"]["ipv4_address"]
    assert pinned == "172.28.0.3"
    runbook = (ROOT / "docs" / "deploy-core-0.21.1.md").read_text(encoding="utf-8")
    assert "docker compose run" not in runbook
    assert _CORE_LANDING_BUILD in runbook
    assert _CORE_LANDING_BUILD + " --check" in runbook
