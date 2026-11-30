"""Apps protected in process, against the in-process core or a scripted one. No public host."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx
from starlette.testclient import TestClient

from init_harness import API, invoke
from try_harness import Core

KEY_ENV = "SATSGATE_API_KEY"
NONCE = "ab" * 32


def env_value(root: Path, name: str) -> str:
    for line in (root / ".env").read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == name:
            return value.strip()
    raise AssertionError(f"{name} is not in .env")


class Shop:
    """A seller set up with `satsgate init`: account, restricted key in .env, in-process core."""

    def __init__(self, tmp_path: Path, monkeypatch: Any) -> None:
        self.core = Core(tmp_path / "core")
        self.root = tmp_path / "shop"
        self.root.mkdir()
        code, body, out, err = invoke(self.root, self.core.transport)
        assert code == 0, out + err
        self.init_body = body
        self.key = env_value(self.root, KEY_ENV)
        monkeypatch.setenv(KEY_ENV, self.key)
        monkeypatch.setenv("SATSGATE_API_URL", API)
        self.transport = self.core.transport.async_transport
        self.transport.core_requests.clear()

    def close(self) -> None:
        self.core.close()

    def core_calls(self, suffix: str) -> list[httpx.Request]:
        return [item for item in self.transport.core_requests if item.url.path.endswith(suffix)]

    def free_left(self) -> int:
        response = self.core.http.get("/v1/client", headers={"X-Api-Key": self.core.account_key(self.root)})
        assert response.status_code == 200, response.text
        return int(response.json()["quota_remaining"])

    def pay(self, response: httpx.Response) -> str:
        """Pay a 402 with the mock wallet. Returns the Authorization header that unlocks it."""
        assert response.status_code == 402, response.text
        body = response.json()
        return f"L402 {body['macaroon']}:{self.core.preimage(body['payment_hash'])}"


def client(app: Any, **kwargs: Any) -> TestClient:
    kwargs.setdefault("base_url", "http://shop.example")
    kwargs.setdefault("raise_server_exceptions", False)
    return TestClient(app, **kwargs)


class ScriptedCore(httpx.AsyncBaseTransport):
    """Answers the paywall calls of the proxy engine. Any other host is refused.

    ``mode``: ok, down, limited, used_up (charge refused), settle_rejected, zero_amount (bad unlock).
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.mode = "ok"

    def paths(self) -> list[str]:
        return [path for path, _body in self.calls]

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != "127.0.0.1" or request.url.port != 9:
            raise AssertionError(f"unexpected host {request.url.host}")
        body = json.loads(request.content.decode() or "{}")
        self.calls.append((request.url.path, body))
        if self.mode == "down":
            raise httpx.ConnectError("core is down")
        if self.mode == "limited":
            return httpx.Response(429, json={"ok": False, "error": "buyer_rate_limited"}, headers={"retry-after": "12"})
        if request.url.path.endswith("/challenge"):
            return self._challenge(body)
        if request.url.path.endswith("/v1/paywall/verify"):
            amount = 0 if self.mode == "zero_amount" else 10
            return httpx.Response(200, json={"ok": True, "settled": True, "payment_hash": "cd" * 32, "amount_sats": amount})
        if request.url.path.endswith("/v1/paywall/charge"):
            if self.mode == "used_up":
                return httpx.Response(401, json={"ok": False, "error": "token_used_up"})
            return httpx.Response(200, json={"ok": True, "settled": True})
        if request.url.path.endswith("/x402/verify"):
            return httpx.Response(200, json={"ok": True, "serve": True, "amount_usd_atomic": 10000, "nonce": NONCE})
        if request.url.path.endswith("/x402/settle"):
            if self.mode == "settle_rejected":
                return httpx.Response(409, json={"ok": False, "error": "already_settled"})
            encoded = base64.b64encode(json.dumps({"success": True}).encode()).decode()
            return httpx.Response(200, json={"ok": True}, headers={"payment-response": encoded})
        return httpx.Response(500, json={"ok": False, "error": "unexpected"})

    def _challenge(self, body: dict) -> httpx.Response:
        payload: dict[str, object] = {
            "ok": True,
            "macaroon": "bWFjYXJvb24",
            "invoice": "lnbc1testinvoice",
            "payment_hash": "cd" * 32,
            "invoice_expires_at": 1893456000,
            "amount_sats": body["amount_sats"],
            "resource": body["resource"],
            "www_authenticate": 'L402 macaroon="bWFjYXJvb24", invoice="lnbc1testinvoice"',
        }
        if body.get("x402"):
            payload["payment_required"] = "dGVzdA"
            payload["x402"] = {"scheme": "exact", "amount": "10000", "x402_mode": body.get("x402_mode")}
        return httpx.Response(200, json=payload)
