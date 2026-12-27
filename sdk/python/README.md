# satsgate-sdk (Python)

Charge AI agents in Lightning and USDC on the same 402. Payments go straight to your wallet. 500 free unlocks a month.

Python client for **Satsgate** model B. A vendor opens an account, holds a prepaid balance in millisatoshis, and charges a live unlock from that balance. The balance is not money and is not redeemable for sats, USDC, or fiat. Works with core 0.20.3 or later.

Option 1 (`uv`), in a `uv` project: `uv add satsgate-sdk`. Without a project: `uv pip install -U satsgate-sdk`.

Option 2 (`pip`):

```bash
pip install -U satsgate-sdk
```

To set up an account and a prices file for your own code, run `init` in your project folder (`uvx satsgate init --mode sdk` with Option 1, or `pip install -U satsgate` and then `python -m satsgate init --mode sdk` with Option 2). The CLI guide is in [cli/README.md](https://github.com/Mike-io-hash/satsgate/blob/main/cli/README.md).

`PriceList.load("satsgate-prices.json")` starts a background sync when an installation key (`sgp_`) is available from the argument, the environment, or `./.env`. Without that key, or when Satsgate is unreachable, it keeps serving the local file. Call `close()` to stop the sync. The key works even when `~/.satsgate` is absent.

## USDC payments: Base network only

USDC payments use Base only. Ethereum mainnet, Polygon, Solana, Arbitrum, and any other chain are not accepted.

| Network | Network id | Circle USDC contract | Status |
| --- | --- | --- | --- |
| Base Sepolia (testnet) | `eip155:84532` | [`0x036CbD53842c5426634e7929541eC2318f3dCF7e`](https://sepolia.basescan.org/token/0x036CbD53842c5426634e7929541eC2318f3dCF7e) | Testing. It is not a network for real buyers. |
| Base | `eip155:8453` | [`0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`](https://basescan.org/token/0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913) | Live mode (on by default on api.satsgate.org; a self-hosted core needs `SATSGATE_X402_CDP=1` and CDP credentials, see [self-hosting](https://github.com/Mike-io-hash/satsgate/blob/main/docs/self-hosting.md)). |

`payTo` must be an address you control on Base. The USDC moves from the buyer to that address. Satsgate does not hold a buyer wallet and does not run its own facilitator.

## Account and top-up

Point `base_url` at `http://127.0.0.1:8000` only when a local core is running. The examples below use the hosted API.

`create_account(base_url=...)` calls `POST /v1/accounts` with no API key and an empty body. The response includes `api_key` (shown once), `client_id`, `balance_msat`, `balance_sats`, and `estimated_unlocks_remaining`. A 429 is raised. The client does not retry.

```python
from satsgate_sdk import SatsgateClient, create_account

opened = create_account(base_url="https://api.satsgate.org")
sg = SatsgateClient(base_url="https://api.satsgate.org", api_key=opened["api_key"])
print(sg.balance()["balance_msat"], sg.balance()["estimated_unlocks_remaining"])

# Lightning: minimum 1,000 sats. The 402 body includes invoice, macaroon,
# payment_hash, and msat_credit (principal plus any bonus the server computed).
invoice = sg.topup_lightning(sats=1000)

# USDC: minimum US$1. The 402 body includes PAYMENT-REQUIRED from the response header.
# Pass payment_signature on a later call to settle. This SDK does not sign.
offer = sg.topup_usdc(usd="1.00")
```

`balance()` and `get_client()` return `balance_msat`, `balance_sats`, and `estimated_unlocks_remaining`, plus `free_unlocks_remaining` and `paid_unlocks_estimate` when the server sends them. `list_plans()` returns the model B document.

## Terms

On a server that asks for it, a new account cannot charge buyers until its owner accepts the Satsgate terms: `paywall_challenge` raises `SatsgateError` 403 `terms_not_accepted`, and the message says what to do. Read the terms at `terms_url` first, because accepting includes the vendor declaration. Then accept once with the account key or a machine key (since 0.10.3):

```python
print(sg.terms())  # terms_version, terms_accepted, terms_can_charge, terms_grace_until, terms_next_step, terms_url
sg.accept_terms()  # POST /v1/client/terms for the version the server reports
```

`accept_terms()` leaves a server that does not ask alone and returns its terms fields. `satsgate status --accept-terms` does the same from the CLI. Since 0.10.3 every `SatsgateError` message also carries the server's `detail` when it sends one, for example the field a 422 refers to.

## Example

```python
from satsgate_sdk import SatsgateClient

sg = SatsgateClient(base_url="https://api.satsgate.org", api_key="sg_...")

# 1) Register payee (once)
sg.set_payee("merchant@pay.example")

# One-time browser link for a USDC payee. The URL is not logged.
# link = sg.create_connect_link()

# 2) Create a challenge for your resource
ch = sg.paywall_challenge(resource="demo/test", amount_sats=10, memo="my service")

# Your backend should respond to your end user with HTTP 402 + header:
#   WWW-Authenticate: ch.www_authenticate
# and optionally JSON containing ch.invoice and ch.macaroon.

# 3) When your end user retries with Authorization: L402 ...
# expected_resource is required. The token is v2 and only verifies for the
# client that created the challenge.
res = sg.paywall_verify(
    authorization_header="L402 <macaroon>:<preimage>",
    expected_resource="demo/test",
)
print(res)

# Or, when the payee's wallet advertised LUD-21 verify: the payer pays `ch.invoice`
# from any wallet and you poll without a preimage.
# settled = sg.poll_paywall(
#     macaroon=ch.macaroon,
#     payment_hash=ch.payment_hash,
#     expected_resource="demo/test",
# )

# 4) Reporting
print(sg.usage_forecast(lookback_hours=24, buffer_days=7, trigger_hours=24))
print(sg.usage_daily(days=30))
print(sg.ledger(limit=50))

# 5) Restricted key for a proxy or MCP server (account key or machine key).
# The secret is in created["api_key"] and is not shown again.
# created = sg.create_api_key(label="blog-proxy", resource_prefix="blog/")
# proxy = SatsgateClient(base_url="https://api.satsgate.org", api_key=created["api_key"])
# proxy.paywall_challenge(resource="blog/post", amount_sats=10)
# sg.revoke_api_key(created["key"]["id"])
```

## USDC and the prices file (0.11.0)

```python
from satsgate_sdk import PriceList, SatsgateClient

prices = PriceList.load("satsgate-prices.json")  # written by satsgate init
sg = SatsgateClient(base_url="https://api.satsgate.org", api_key="sgp_...")  # sgr_ in old installations

price = prices.lookup("GET", "/weather")  # None when the request is free
if price is not None:
    url = "https://shop.example/weather"  # the full URL the buyer called
    signature = request_headers.get("PAYMENT-SIGNATURE")
    if signature:
        checked = sg.x402_verify(payment_signature=signature, expected_resource=price.resource, resource_url=url, buyer_ip=ip)
        if checked.ok:
            body = serve()  # your response
            settled = sg.x402_settle(payment_signature=signature, expected_resource=price.resource, resource_url=url, buyer_ip=ip)
            # only after a 2xx; add settled.headers() (PAYMENT-RESPONSE) to it
    ch = sg.paywall_challenge(resource=price.resource, amount_sats=price.sats, usdc="live", resource_url=url, buyer_ip=ip)
    # answer HTTP 402 with ch.headers(): WWW-Authenticate (Lightning) and PAYMENT-REQUIRED (USDC)
```

Since 0.11.2, both arguments are optional. `SatsgateClient()` takes each value from the argument, else the environment (`SATSGATE_API_KEY`, `SATSGATE_API_URL`), else `./.env` in the current folder (the environment wins). `base_url` defaults to `https://api.satsgate.org`. With no key anywhere it raises `SatsgateError` with `error="missing_api_key"` and `fix="satsgate init"`.

`x402_verify` moves no money; serve only when `ok`. `x402_settle` goes after your response was 2xx, never before. When `ok` is False, `error` says why: answer with a new 402. `PriceList` applies the same rules as the proxy and `protect`. Without `usdc`, `paywall_challenge` is unchanged.

Since 0.11.1, when USDC is on and the account has no verified USDC wallet yet, `paywall_challenge` still returns a Lightning-only challenge: `ch.usdc_offered` is False, `ch.notice` says what to run, and the `satsgate_sdk` logger warns once with `error=payee_evm_not_verified fix="satsgate init --usdc"`. A flagged account, a region refusal, or terms not accepted still raise. Every `SatsgateError` has `.error` (the API error code) and `.fix` (the command that solves it, when there is one), for example `fix="satsgate init --replace-api-key"` for a key that does not work. `PriceList.lookup("HEAD", path)` returns the `GET` price.

## Buyer IP

`paywall_challenge(..., buyer_ip="203.0.113.10")` sends `X-Satsgate-Buyer-Ip`. The server applies per-buyer challenge limits and may reuse a pending invoice only when the TCP peer is a trusted proxy. `buyer_ip_accepted` on the result says whether it did. `reused` is true when the response is an invoice that buyer already has.

Pass the end buyer's address on every call: `paywall_challenge`, `paywall_verify` and `poll_paywall` all take `buyer_ip=`. When the server sets a country list (api.satsgate.org does), that address is also screened against it and against known Tor exits, only to refuse. A refusal is HTTP 451 `buyer_region_unavailable`; show the buyer only "Not available in your region." HTTP 451 `region_unavailable` means your own server's address was refused; `str(error)` carries the next step. No address means nothing is screened.

## Usage policy

`paywall_challenge(..., max_uses=1)` or `access_seconds=3600` records what that payment buys. Pass `consume=True` to `paywall_verify` or `poll_paywall` on every buyer request. Each call takes one use, including a retry. The server returns `uses_remaining` and `access_until`. HTTP 401 `token_used_up` or `token_expired` means create a new challenge. The SDK does not cache a challenge that has a policy.

## Restricted keys

`create_api_key`, `list_api_keys`, and `revoke_api_key` talk to `/v1/api-keys` with the account key (`sg_...`) or a machine key (`sgm_...`).

A restricted key starts with `sgr_`. It can call `paywall_challenge`, `paywall_verify`, `poll_paywall`, and `balance` (including `balance_msat` and `estimated_unlocks_remaining`). It cannot open an account or top up. Payee changes, key management, and other account writes return HTTP 403 `insufficient_scope`. `resource_prefix` limits the paywall calls to resources that start with that prefix (HTTP 403 `resource_not_allowed`). A revoked key returns HTTP 401 `api_key_revoked`.

## Receipts (0.7.0)

`satsgate_sdk.receipts` checks a hosted-gate receipt without calling Satsgate. The secret is the site `origin_secret`. `verify_receipt` checks the HS256 signature, `aud`, `sub`, `iss`, `exp`, and `uses`. `MemoryReceiptStore` and `SqliteReceiptStore` reserve a use and commit it on a 2xx. `SatsgateReceiptMiddleware` is the ASGI wrapper. `python -m satsgate_sdk.receipts verify` checks one token. If `python` is not found, use `python3` on macOS and Linux, or `py` on Windows. Vectors shared with the Express snippet are `tests/fixtures/receipt_vectors.json`.

```python
import os

from satsgate_sdk.receipts import SatsgateReceiptMiddleware, SqliteReceiptStore

app = SatsgateReceiptMiddleware(
    app,
    site="my-shop",
    secret=os.environ["SATSGATE_ORIGIN_SECRET"],
    store=SqliteReceiptStore("/data/receipts.sqlite3"),
)
```

The demo seller is `sdk/python/examples/receipt_seller.py`. `x402-test` is mounted at `/live` and `demo-test` at `/test`. Each accepts only its own receipts.

## Cache

`paywall_verify(..., use_cache=True)` remembers a successful `payment_hash` until `cache_until`.
Older servers only return `valid_until`, and the SDK falls back to that. The cache is there so a busy route does not call Satsgate on every request. It is not how long the buyer may use your product. `valid_until` is the macaroon expiry caveat. `claim_until` is the latest time a first unlock is accepted.

## Contributors' note

From a checkout: `pip install -e sdk/python`.

If `python` is not found, use `python3` on macOS and Linux, or `py` on Windows.
