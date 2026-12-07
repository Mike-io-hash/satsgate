"""A macaroon whose fixed bytes spell L402 or LSAT in base64 is still minted.

Wallets split the WWW-Authenticate header on those words, so a token must not
contain them. The payment hash sits at a fixed offset in the identifier, so a
new random token id alone cannot clear such a match: every retry used to fail.
A retry now also changes the unsigned location length. The first try is unchanged.
"""

from __future__ import annotations

import base64

import pytest
from pymacaroons import Macaroon

from test_x402 import _load_app

# This hash and expiry put "LSAT" inside the identifier on the first try (found by search).
STUCK_HASH = "eba08b5206880ee55726047ee7aa4b4804d3a8adeaf2891a2bbf668d36cd6404"
STUCK_EXP = 1796602333
SECRET = "test-secret"


def _kwargs(payment_hash: str, exp: int) -> dict:
    return {
        "secret": SECRET,
        "kid": "1",
        "purpose": "topup",
        "payment_hash": payment_hash,
        "resource": "v1/topup/lightning",
        "amount_sats": 1000,
        "invoice": f"lnmock1000sats:{payment_hash}",
        "ttl_seconds": 4200,
        "client_id": None,
        "payee": None,
        "exp": exp,
    }


@pytest.fixture()
def l402(tmp_path):
    _load_app(tmp_path)
    from app import l402 as module

    return module


def test_the_stuck_hash_used_to_fail_every_try(l402) -> None:
    first = l402._mint_macaroon_b64(**_kwargs(STUCK_HASH, STUCK_EXP))
    assert "LSAT" in first
    for _ in range(8):
        assert "LSAT" in l402._mint_macaroon_b64(**_kwargs(STUCK_HASH, STUCK_EXP))


def test_the_stuck_hash_now_mints_a_token_that_verifies(l402) -> None:
    for _ in range(50):
        token = l402.make_macaroon(**_kwargs(STUCK_HASH, STUCK_EXP))
        assert "L402" not in token and "LSAT" not in token
        payload = l402.parse_and_verify_macaroon(
            keys={"1": SECRET},
            macaroon_b64=token,
            purpose="topup",
            resource="v1/topup/lightning",
            skip_expiry=True,
        )
        assert payload["ph"] == STUCK_HASH
        assert Macaroon.deserialize(token).location in l402._LOCATIONS[1:]


def test_first_try_is_unchanged(l402) -> None:
    token = l402.make_macaroon(**_kwargs("ab" * 32, STUCK_EXP))
    mac = Macaroon.deserialize(token)
    assert mac.location == "satsgate"
    assert [c.caveat_id for c in mac.caveats][:3] == [b"v=2", b"kid=1", b"purpose=topup"]


def test_locations_shift_every_later_byte(l402) -> None:
    assert l402._LOCATIONS[0] == "satsgate"
    assert sorted(len(name) % 3 for name in l402._LOCATIONS) == [0, 1, 2]


@pytest.mark.parametrize("index", [0, 1, 2])
def test_every_location_reads_the_same_in_core_gate_proxy_sdk_and_mcp(l402, index: int) -> None:
    location = l402._LOCATIONS[index]
    token = l402._mint_macaroon_b64(**_kwargs("cd" * 32, STUCK_EXP), location=location)
    assert Macaroon.deserialize(token).location == location
    core = l402.parse_and_verify_macaroon(
        keys={"1": SECRET}, macaroon_b64=token, purpose="topup", resource="v1/topup/lightning", skip_expiry=True
    )
    assert core["ph"] == "cd" * 32

    from satsgate_gate.macaroon import macaroon_fields as gate_fields
    from satsgate_mcp.challenge import macaroon_fields as mcp_fields
    from satsgate_proxy.macaroon import macaroon_fields as proxy_fields
    from satsgate_sdk.client import decode_macaroon_payload

    for read in (gate_fields, proxy_fields, mcp_fields):
        fields = read(token)
        assert fields is not None and fields["ph"] == "cd" * 32 and fields["res"] == "v1/topup/lightning"
    assert decode_macaroon_payload(token)["ph"] == "cd" * 32
    assert base64.standard_b64decode(token)
