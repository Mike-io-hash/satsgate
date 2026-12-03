"""Replay one exact-route site and write the response bytes.

Used by test_route_wildcards to compare with the fce743e fixture.
A fresh process keeps the random-number sequence stable.
"""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if len(sys.argv) != 3:
    raise SystemExit("usage: exact_route_capture.py DB_PATH OUT_PATH")
DB_PATH = sys.argv[1]
OUT_PATH = sys.argv[2]

import secrets  # noqa: E402

_N = 0


def _token_bytes(n: int = 32) -> bytes:
    global _N
    _N += 1
    raw = hashlib.sha256(f"exact-route-{_N}".encode()).digest()
    out = raw
    while len(out) < n:
        out += hashlib.sha256(out).digest()
    return out[:n]


def _token_hex(n: int = 32) -> str:
    return _token_bytes(n).hex()


def _token_urlsafe(n: int = 32) -> str:
    return base64.urlsafe_b64encode(_token_bytes(n)).decode().rstrip("=")


def _choice(alphabet):
    global _N
    _N += 1
    return alphabet[_N % len(alphabet)]


secrets.token_bytes = _token_bytes
secrets.token_hex = _token_hex
secrets.token_urlsafe = _token_urlsafe
secrets.choice = _choice

_U = 0


def _urandom(n: int) -> bytes:
    global _U
    _U += 1
    raw = hashlib.sha256(f"urandom-{_U}".encode()).digest()
    out = raw
    while len(out) < n:
        out += hashlib.sha256(out).digest()
    return out[:n]


os.urandom = _urandom

import time  # noqa: E402

time.time = lambda: 1_700_000_000

os.environ.update(
    {
        "SATSGATE_ENV": "development",
        "SATSGATE_WALLET_MODE": "mock",
        "SATSGATE_DEV_MODE": "1",
        "SATSGATE_RL_ENABLED": "0",
        "SATSGATE_MACAROON_SECRET": "test-secret",
        "SATSGATE_MACAROON_KEY_ID": "1",
        "SATSGATE_MACAROON_PREVIOUS_KEYS": "",
        "SATSGATE_DB_PATH": DB_PATH,
        "SATSGATE_ADMIN_TOKEN": "test-admin-token",
        "SATSGATE_TRUSTED_PROXIES": "testclient",
        "SATSGATE_LN_NETWORK": "mainnet",
        "SATSGATE_SITE_SECRET_KEY": "ab" * 32,
        "SATSGATE_SITES_AUTO_APPROVE": "0",
        "SATSGATE_SITES_MAX_PER_ACCOUNT": "3",
        "SATSGATE_SITES_MAX_ROUTES": "20",
        "SATSGATE_GATE_PUBLIC_BASE": "https://gate.satsgate.org",
        "SATSGATE_GATE_TOKEN": "test-gate-token",
        "SATSGATE_GATE_PEERS": "",
        "SATSGATE_X402_CDP": "0",
    }
)
Path(DB_PATH).unlink(missing_ok=True)

for name in list(sys.modules):
    if name == "app" or name.startswith("app."):
        sys.modules.pop(name, None)

module = importlib.import_module("app.main")


def fake(host, port, family=0, socktype=0, proto=0, flags=0):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port))]


module.ssrf.socket.getaddrinfo = fake

from fastapi.testclient import TestClient  # noqa: E402

GATE = {"X-Satsgate-Gate-Token": "test-gate-token"}


def snap(response):
    return {
        "status": response.status_code,
        "body": response.content.decode(),
        "cache_control": response.headers.get("cache-control"),
        "www_authenticate": response.headers.get("www-authenticate"),
    }


with TestClient(module.app) as http:
    started = http.post("/v1/topup/lightning", json={"sats": 1000})
    body = started.json()
    preimage = http.get(f"/dev/mock/pay/{body['payment_hash']}").json()["preimage"]
    settled = http.post(
        "/v1/topup/lightning",
        json={"sats": 1000},
        headers={"Authorization": f"L402 {body['macaroon']}:{preimage}"},
    )
    key = settled.json()["api_key"]
    http.post(
        "/v1/client/payee",
        headers={"X-Api-Key": key},
        json={"payee_lightning_address": "merchant@pay.example"},
    )
    http.post(
        "/v1/sites",
        headers={"X-Api-Key": key},
        json={
            "slug": "my-shop",
            "display_name": "My Shop",
            "origin_url": "https://origin.example",
            "listed": False,
        },
    )
    http.post(
        "/v1/sites/my-shop/routes",
        headers={"X-Api-Key": key},
        json={"path": "/blog/post", "price_sats": 21, "max_uses": 3, "access_seconds": 120},
    )
    http.post("/v1/admin/sites/my-shop/approve", headers={"X-Admin-Token": "test-admin-token"})
    config = http.get("/internal/gate/sites/my-shop", headers=GATE)
    challenge = http.post(
        "/internal/gate/challenge",
        headers=GATE,
        json={"slug": "my-shop", "path": "/blog/post"},
    )
    offered = challenge.json()
    paid_preimage = http.get(f"/dev/mock/pay/{offered['payment_hash']}").json()["preimage"]
    receipt = http.post(
        "/internal/gate/receipt",
        headers=GATE,
        json={
            "slug": "my-shop",
            "path": "/blog/post",
            "authorization": f"L402 {offered['macaroon']}:{paid_preimage}",
        },
    )
    from eth_account import Account
    from eth_account.messages import encode_defunct

    owner = Account.create()
    buyer = Account.create()
    challenge_msg = http.post(
        "/v1/client/payee/evm/challenge",
        headers={"X-Api-Key": key},
        json={"address": owner.address},
    )
    message = challenge_msg.json()["message"]
    signed = owner.sign_message(encode_defunct(text=message))
    hexed = signed.signature.hex()
    signature = hexed if hexed.startswith("0x") else "0x" + hexed
    saved = http.post(
        "/v1/client/payee/evm",
        headers={"X-Api-Key": key},
        json={"address": owner.address, "signature": signature},
    )
    http.post(
        "/v1/sites",
        headers={"X-Api-Key": key},
        json={
            "slug": "usd-shop",
            "display_name": "USD Shop",
            "origin_url": "https://origin.example",
            "listed": False,
        },
    )
    http.post(
        "/v1/sites/usd-shop/routes",
        headers={"X-Api-Key": key},
        json={"path": "/paid", "price_currency": "usd", "price_usd_atomic": 10_000, "max_uses": 1},
    )
    http.patch(
        "/v1/sites/usd-shop",
        headers={"X-Api-Key": key},
        json={"rail_x402": True, "rail_lightning": False, "x402_mode": "test"},
    )
    http.post("/v1/admin/sites/usd-shop/approve", headers={"X-Admin-Token": "test-admin-token"})

    def _post(url, body):
        if url.endswith("/verify"):
            return {"isValid": True, "payer": buyer.address}
        return {
            "success": True,
            "transaction": "0x" + "cd" * 32,
            "payer": buyer.address,
            "network": "eip155:84532",
        }

    importlib.import_module("app.x402_facilitator").poster = _post
    x402_config = http.get("/internal/gate/sites/usd-shop", headers=GATE)
    x402_challenge = http.post(
        "/internal/gate/challenge",
        headers=GATE,
        json={"slug": "usd-shop", "path": "/paid"},
    )
    required = x402_challenge.json()["payment_required"]
    expires = x402_challenge.json()["expires_at"]
    document = json.loads(base64.standard_b64decode(required))
    accepted = dict(document["accepts"][0])
    authorization = {
        "from": buyer.address,
        "to": accepted["payTo"],
        "value": accepted["amount"],
        "validAfter": "0",
        "validBefore": str(expires),
        "nonce": "0x" + "ab" * 32,
    }
    payload = {
        "x402Version": 2,
        "resource": document["resource"],
        "accepted": accepted,
        "payload": {"signature": "0x" + "11" * 65, "authorization": authorization},
    }
    encoded = base64.standard_b64encode(json.dumps(payload).encode()).decode()
    x402_receipt = http.post(
        "/internal/gate/x402/receipt",
        headers=GATE,
        json={"slug": "usd-shop", "path": "/paid", "payment_signature": encoded},
    )
    captured = {
        "config": snap(config),
        "challenge": snap(challenge),
        "receipt": snap(receipt),
        "x402_config": snap(x402_config),
        "x402_challenge": snap(x402_challenge),
        "x402_receipt": snap(x402_receipt),
    }
    if saved.status_code != 200 or x402_receipt.status_code != 200:
        raise SystemExit(x402_receipt.text[:800])
    if config.status_code != 200 or challenge.status_code != 200 or receipt.status_code != 200:
        raise SystemExit("exact route responses were not 200")

Path(OUT_PATH).write_text(json.dumps(captured, indent=2, sort_keys=True) + "\n", encoding="utf-8")
