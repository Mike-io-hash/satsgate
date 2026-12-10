"""In-process core for satsgate try and status tests. Same rules as init_harness: no public host."""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
from typing import Any, Callable

import httpx
from fastapi.testclient import TestClient
from test_x402 import _load_app

from init_harness import API, Bound, Closed, RecordingSync
from satsgate.status import StatusOptions, run_status
from satsgate.trial import TryOptions, run_try

ADDRESS = "merchant@pay.example"


class Buf:
    def __init__(self, *, tty: bool = False) -> None:
        self.parts: list[str] = []
        self._tty = tty

    def write(self, text: str) -> int:
        self.parts.append(text)
        return len(text)

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return self._tty

    def text(self) -> str:
        return "".join(self.parts)


class Answers:
    """Human stdin. Each entry is a line or a callable that returns one when it is read."""

    def __init__(self, answers: list[str | Callable[[], str]]) -> None:
        self.answers = list(answers)
        self.prompts_read = 0

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        if not self.answers:
            raise AssertionError("unexpected stdin read")
        self.prompts_read += 1
        item = self.answers.pop(0)
        return item() if callable(item) else item

    def read(self, _n: int = -1) -> str:
        raise AssertionError("unexpected stdin read")


class Core:
    def __init__(self, tmp_path: Path, terms_env: dict[str, str] | None = None) -> None:
        self._saved_env = os.environ.copy()
        self.module = _load_app(tmp_path, SATSGATE_FREE_QUOTA="500", **(terms_env or {}))
        self.http = TestClient(self.module.app)
        self.http.__enter__()
        self.transport = RecordingSync(self.http)

    def close(self) -> None:
        self.http.__exit__(None, None, None)
        os.environ.clear()
        os.environ.update(self._saved_env)

    def preimage(self, payment_hash: str) -> str:
        return str(self.http.get(f"/dev/mock/pay/{payment_hash}").json()["preimage"])

    def account_key(self, root: Path) -> str:
        return (root / ".satsgate" / "account.env").read_text(encoding="utf-8").split("=", 1)[1].strip()

    def keys(self, root: Path, *, include_revoked: bool = True) -> list[dict[str, Any]]:
        response = self.http.get(
            "/v1/api-keys",
            params={"include_revoked": include_revoked},
            headers={"X-Api-Key": self.account_key(root)},
        )
        return list(response.json()["keys"])

    def advertise_verify(self, monkeypatch, settle: Callable[[], bool]) -> None:
        """LUD-21 on: status reads stay pending until `settle()` is true, then settle."""
        original = self.module.WALLET.create_invoice

        def create_invoice(**kwargs):
            invoice = original(**kwargs)
            return dataclasses.replace(invoice, verify_url=f"https://verify.invalid/v/{invoice.payment_hash}")

        monkeypatch.setattr(self.module.WALLET, "create_invoice", create_invoice)
        monkeypatch.setattr(self.module, "_paywall_lud21", lambda **_kw: "settled" if settle() else "pending")


def try_options(root: Path, **overrides: Any) -> TryOptions:
    values: dict[str, Any] = {
        "api_url": API,
        "lightning_address": ADDRESS,
        "json_mode": True,
        "cwd": root,
        "poll_seconds": 0.0,
        "no_qr": False,
    }
    values.update(overrides)
    return TryOptions(**values)


async def no_sleep(_seconds: float) -> None:
    return None


def run(root: Path, core: Core, *, stdin: Any = None, stdout_tty: bool = False, sleep: Any = None, **overrides: Any):
    stdout = Buf(tty=stdout_tty)
    stderr = Buf()
    code = run_try(
        try_options(root, **overrides),
        transport=Bound(core.transport),
        stdin=stdin if stdin is not None else Closed(),
        stdout=stdout,
        stderr=stderr,
        sleep=sleep or no_sleep,
    )
    out = stdout.text()
    body = json.loads(out) if out.strip().startswith("{") else None
    return code, body, out, stderr.text()


class Health(httpx.BaseTransport):
    """Answers the proxy /healthz the way satsgate-proxy does, or refuses the connection."""

    def __init__(self, running: bool) -> None:
        self.running = running
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.running:
            raise httpx.ConnectError("connection refused")
        return httpx.Response(200, json={"ok": True, "component": "satsgate-proxy", "version": "0.15.1"})


class StatusBound(Bound):
    def __init__(self, sdk: httpx.BaseTransport, health: httpx.BaseTransport) -> None:
        super().__init__(sdk)
        self.health = health


def status(root: Path, core: Core, *, health: Health | None = None, **overrides: Any):
    values: dict[str, Any] = {"api_url": API, "json_mode": True, "cwd": root}
    values.update(overrides)
    stdout = Buf()
    stderr = Buf()
    code = run_status(
        StatusOptions(**values),
        transport=StatusBound(core.transport, health or Health(False)),
        stdin=Closed(),
        stdout=stdout,
        stderr=stderr,
    )
    out = stdout.text()
    body = json.loads(out) if out.strip().startswith("{") else None
    return code, body, out, stderr.text()
