"""satsgate-sdk

Python client for the satsgate API under model B.

- ``create_account`` opens an account. No API key is sent. The ``sg_`` key is returned once.
- Top up a free amount with ``topup_lightning`` or ``topup_usdc``. The prepaid balance
  is millisatoshis (``balance_msat``). It is not redeemable for sats, USDC, or fiat.
- A restricted ``sgr_`` key can read the balance. It cannot open an account or top up.
- The buyer payment still happens on Lightning or USDC. This SDK does not sign and
  does not ask for a seed or a private key.
- ``SatsgateClient.create_connect_link`` mints a one-time browser link. The URL is not logged.
- The customer backend submits ``Authorization: L402 ...`` and satsgate verifies it.
- ``max_uses`` / ``access_seconds`` on a challenge, with ``consume=True``, say what one payment buys.
- ``paywall_challenge(..., buyer_ip=)``, ``paywall_verify(..., buyer_ip=)`` and
  ``poll_paywall(..., buyer_ip=)`` send the end buyer's address. The server uses it
  for buyer limits only when the TCP peer is a trusted proxy. With a country list
  set, it is also screened, only to refuse (HTTP 451).
- ``paywall_challenge(..., usdc="live", resource_url=...)`` adds USDC (x402) to the 402;
  ``x402_verify`` before serving and ``x402_settle`` after a 2xx finish a USDC payment.
- ``PriceList.load("satsgate-prices.json").lookup(method, path)`` reads the prices file
  ``satsgate init`` writes, with the same rules as the proxy and ``protect``.
"""

from .client import Challenge, SatsgateClient, SatsgateError, X402Result, create_account
from .prices import Price, PriceList, PricesError

__version__ = "0.11.0"

__all__ = [
    "Challenge",
    "Price",
    "PriceList",
    "PricesError",
    "SatsgateClient",
    "SatsgateError",
    "X402Result",
    "create_account",
]
