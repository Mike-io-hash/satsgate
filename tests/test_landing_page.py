"""Landing page build, and the apex Caddy route."""

from __future__ import annotations

import http.client
import os
import subprocess
import sys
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


def _plans(**overrides: int) -> dict:
    base = {"quota": 500, "fee_msat": 2000, "fee_cap_bps": 1000}
    base.update(overrides)
    return base


def test_prices_come_from_the_plans_document() -> None:
    generic = build_landing.render(_plans(), code=None)
    assert "500 free unlocks a month." in generic
    assert "2 sats per unlock, capped at 10%" in generic
    assert "{{" not in generic
    changed = build_landing.render(_plans(quota=7, fee_msat=3000, fee_cap_bps=500), code=None)
    assert "7 free unlocks a month." in changed
    assert "3 sats per unlock, capped at 5%" in changed
    assert "500 free" not in changed
    ref = build_landing.render(_plans(), code='{{html (.Req.URL.Query.Get "ref")}}')
    assert 'uvx satsgate init --ref {{html (.Req.URL.Query.Get "ref")}}' in ref
    from app.referrals import REWARD_MAX_SATS, WINDOW_DAYS

    assert f"within {WINDOW_DAYS} days" in ref
    assert f"up to {REWARD_MAX_SATS:,} sats" in ref
    assert "10,000 sats" in ref
    assert 'href="/terms#referral-program"' in ref
    assert "No KYC and non-custodial." in generic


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
        assert "{{" not in page
        assert headers.get("content-security-policy") == LANDING_CSP
        assert headers.get("referrer-policy") == "no-referrer"
        assert headers.get("x-frame-options") == "DENY"
        assert "set-cookie" not in headers

        status, _, body = _get(port, "/?ref=ref-7KQ2M9")
        ref = body.decode()
        assert status == 200
        assert "uvx satsgate init --ref ref-7KQ2M9" in ref
        assert "Someone shared Satsgate with you." in ref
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
    assert build_landing._cap_sentence("10%", 1000) == (
        "On Lightning, never more than 10% of the request's price; on USDC, at least US$0.001."
    )
    assert build_landing._cap_sentence("5%", 2500) == (
        "On Lightning, never more than 5% of the request's price; on USDC, at least US$0.0025."
    )
    assert build_landing._cap_sentence("10%", 0) == "Never more than 10% of the request's price."
    assert build_landing._cap_sentence("5%", 0) == "Never more than 5% of the request's price."
    assert build_landing._fee_words(1000) == "1 sat"
    assert build_landing._fee_words(1500) == "1.5 sats"
    assert build_landing._fee_words(2000) == "2 sats"


def test_runbook_builds_the_landing_in_the_core_service() -> None:
    import yaml

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "satsgate" in compose["services"]
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ENTRYPOINT" not in dockerfile
    assert "CMD " in dockerfile
    command = (
        'docker compose run --rm --no-deps --user "$(id -u):$(id -g)" '
        '-v "$PWD:/repo" -w /repo satsgate python scripts/build_landing.py'
    )
    text = (ROOT / "docs" / "deploy-core-0.21.1.md").read_text(encoding="utf-8")
    assert command in text
    assert command + " --check" in text
