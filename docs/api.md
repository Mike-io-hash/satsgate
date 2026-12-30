# API reference

Reference for the hosted API, the paywall, and the buyer tools. A short tour is in the [README](../README.md). Running the core yourself is in [self-hosting](self-hosting.md).

## USDC payments: Base network only

USDC payments use Base only. Ethereum mainnet, Polygon, Solana, Arbitrum, and any other chain are not accepted.

| Network | Network id | Circle USDC contract | Status |
| --- | --- | --- | --- |
| Base Sepolia (testnet) | `eip155:84532` | [`0x036CbD53842c5426634e7929541eC2318f3dCF7e`](https://sepolia.basescan.org/token/0x036CbD53842c5426634e7929541eC2318f3dCF7e) | Testing. A site in test mode offers only this USDC, through `https://x402.org/facilitator`. It is not a network for real buyers. |
| Base | `eip155:8453` | [`0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`](https://basescan.org/token/0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913) | Live mode (on by default on api.satsgate.org; a self-hosted core needs `SATSGATE_X402_CDP=1` and CDP credentials, see [self-hosting](self-hosting.md)). A site in live mode offers only this USDC, through the Coinbase CDP facilitator. |

Merchants: `payTo` must be an address you control on Base. The USDC is paid to that address on the one network that site is in. A 402 never lists both. The EIP-712 domain name in `extra` follows that contract: `USDC` on Base Sepolia and `USD Coin` on Base. Both use version `2`. Try on Base Sepolia with your agent first, then switch the site to live. Buyers: USDC sent on another network will not be accepted. A balance on Ethereum, Polygon, Solana, or Arbitrum does not pay a Satsgate 402.

A new site leaves x402 off and the mode unset. Turning x402 on without a mode stores `test`. That default is deliberate: a merchant does not take real USDC until they set `x402_mode` to `live`. Live mode is on by default on api.satsgate.org. A self-hosted core rejects live mode until `SATSGATE_X402_CDP=1` is set. Test mode is labeled `testing: true` on the API response. The resource description says it is Base Sepolia, not Base mainnet.

Satsgate never custodies, receives, forwards, or refunds buyer funds. The USDC moves from the buyer to the merchant's `payTo`. Satsgate does not hold a buyer wallet and does not run its own facilitator.

Hosted beta: https://api.satsgate.org (start in [`CUSTOMER_QUICKSTART.md`](../CUSTOMER_QUICKSTART.md)). Minimum Lightning top-up: **1,000 sats**. Minimum USDC top-up: **US$1**. Prepaid balance does not expire.

No LLM in the hot path: Satsgate is a lightweight, low-latency “cashier/turnstile” that sits in front of your agent.

## API root

- `GET /` → short JSON guide: `ok`, `service`, `version`, `docs`, `openapi`, `health`, `well_known`, `website`, `agent_docs`

## Manifest (.well-known)

- `GET /.well-known/satsgate.json` → machine-readable manifest (endpoints + auth + pricing)
- `GET /openapi.json` → OpenAPI

## Referral program

Off unless `SATSGATE_REFERRALS=1`. The full field list, statuses, reasons, and errors are in [referrals.md](referrals.md).

- `POST /v1/accounts` may include `referral_code`. The account is still created. The response adds `referral` only when the field was sent.
- `PUT /v1/client/referral` adds one code for an account created on or after 2026-12-10, before its first paid top-up. The account key or a machine key.
- `GET /v1/client/referral` returns the code, the link, the install command, and the referring account's shares. It also returns `referred_counts` (those accounts by status) and `referrer_rewarded_msat` (credit received as the referring account). No other account's id, address, email, or name.
- `GET /v1/client` and `GET /v1/balance` add a `referral` block when the program is on.
- `GET /v1/plans` adds `referral_program` when the program is on.
- A challenge adds `powered_by` last when the caller sends `X-Satsgate-Powered-By: 1`, or when the hosted gate asks. The header is not a body field.

Referral credit is prepaid service credit. It is not money. An account that accepted terms 2026-12-05 keeps charging when `SATSGATE_TERMS_MIN_VERSION` is `2026-12-05`. Joining the program needs terms 2026-12-10.

## Wallet backends

Configured via env vars:

- `SATSGATE_WALLET_MODE=mock` (recommended for local testing)
  - invoices are simulated
  - DEV helper: `/dev/mock/pay/{payment_hash}` returns the `preimage`

- `SATSGATE_WALLET_MODE=lnaddr`
  - generates **real** invoices via your **Lightning Address** (LNURL-pay)
  - requires: `SATSGATE_LIGHTNING_ADDRESS=user@domain`
  - checks the BOLT11 amount, network, `description_hash` (LUD-06), expiry, and payment hash before issuing a challenge
  - if the provider advertises LUD-21 `verify`, settlement is confirmed there too, including without the payer returning a preimage. Providers that omit it (Wallet of Satoshi) stay preimage-only

`GET /health` returns `{"ok": true, "version": "<core version>"}` and nothing else. Works with core 0.20.3 or later.

## Prepaid balance (millisatoshis)

The balance field is `balance_msat`. It does not expire. The 500 free unlocks reset on the first of each UTC month.

Endpoints:

- `POST /v1/accounts` → open an account. The `sg_` key is returned once.
- `GET /v1/plans` → model B (quota, fee of 2 sats or 10% of the price if lower, US$0.001 minimum on requests paid in USDC until batch settlement exists, bonus tiers). Not a pack list.
- `POST /v1/topup/lightning` with `{"sats": N}` → 402 invoice for exactly N sats (minimum 1,000).
- `POST /v1/topup/usdc` with `{"usd": "1.00"}` → 402 USDC payment for a free amount (minimum US$1), when the treasury address is set.
- `GET /v1/topup/status/{payment_hash}` with `Authorization: L402 <macaroon>` → poll until the invoice settles, then add the settled amount to `balance_msat`.
- The CLI does these calls for you: `satsgate topup` (see [`cli/README.md`](../cli/README.md#top-up)). It saves the unpaid invoice in `~/.satsgate/topup.json` and prints one JSON object with `--json`.
- `GET /v1/balance` with `X-Api-Key: ...` → `balance_msat`, `balance_sats`, and the unlock estimate. An `sgr_` key can read this.
- `GET /v1/client` with `X-Api-Key: ...` → client info (Lightning payee, and `payee_evm_address` / `payee_evm_verified` when set)
- `POST /v1/client/terms` with `X-Api-Key: ...` and `{"accept_terms": "<terms_version>"}` → accept the current terms for the account (see Terms acceptance below)
- `POST /v1/client/payee` with `X-Api-Key: ...` → register client payee (Lightning Address)
- `POST /v1/client/payee/evm/challenge` then `POST /v1/client/payee/evm` with the account key or a machine key → prove an EVM address with an EIP-191 signature (x402 `payTo`; nothing is written on chain)

Restricted keys (account key or machine key):

- `POST /v1/api-keys` with `X-Api-Key: sg_...` → create a restricted key (`sgr_...`, shown once)
- `GET /v1/api-keys` → list restricted keys (no secrets). `include_revoked=true` includes revoked rows
- `POST /v1/api-keys/{key_id}/revoke` → revoke a restricted key

Hosted sites:

- `POST /v1/sites` → register a site. The origin HMAC secret is returned once
- `GET /v1/sites/mine`, `GET /v1/sites/{slug}`, `PATCH /v1/sites/{slug}`, `DELETE /v1/sites/{slug}`
- `POST /v1/sites/{slug}/rotate-secret` → replace the origin secret, shown once
- `POST /v1/sites/{slug}/routes`, `PATCH` and `DELETE /v1/sites/{slug}/routes/{route_id}`
- `GET /v1/sites` → public directory of approved sites that opted in. No owner, origin, or secret
- `POST /v1/admin/sites/{slug}/approve` and `/disable` with `X-Admin-Token`

Reporting:

- `GET /v1/ledger` with `X-Api-Key: ...` → ledger entries in millisatoshis (`delta_msat`). Paywall debits include `api_key_id`, `api_key_label`, `api_key_prefix`, and `resource` (`api_key_id` is null when the account key spent it)
- `GET /v1/usage/summary?since_hours=24` with `X-Api-Key: ...` → usage summary. `summary.by_api_key` groups paywall debits by the key that spent them (null `api_key_id` is the account key)
- `GET /v1/usage/daily?days=30` with `X-Api-Key: ...` → daily series (UTC)
- `GET /v1/usage/forecast` with `X-Api-Key: ...` → runway in millisatoshis. It does not recommend a purchase.

## Projects

One account can hold many projects. The free monthly quota is shared by every project of that account (`500` unlocks). A Lightning Address or a verified EVM payout address belongs to one account. Projects in the same account may share it. A project may set its own payout address or inherit the account address.

Create a project with the account key (`sg_`) or a machine key (`sgm_`). The response includes the project and a project key (`sgp_`), shown once.

- `POST /v1/projects` with `{"name": "freight-api"}` and an optional `payee_lightning_address`
- `GET /v1/projects` lists active projects
- `GET /v1/projects/{name}` reads one project. A project key can read only its own name
- `PATCH /v1/projects/{name}` with `{"name": "quotes-api"}` renames an active project. Installation rows keep the same project id. The account key (`sg_`) and a machine key (`sgm_`) may rename a project of that account. A project key (`sgp_`) or a restricted key (`sgr_`) gets `403 insufficient_scope`. Another account's project, or an unknown name, is `404 project_not_found`. No key is `401 invalid_api_key`. An extra JSON field is `422`. A name already used by this account is `409 project_exists`. An invalid name is `400 invalid_project_name`. The response is the project object (`id`, `name`, payout fields, `usage`, `created_at`). After a remote rename, the owner machine also updates the saved name in its local `projects.json` and `.satsgate/project.json` when it syncs.
- `GET /v1/project` is the project key's own status. An account key or a machine key uses `GET /v1/projects`
- `DELETE /v1/projects/{name}` revokes that project's keys, including installation keys, marks its installations deleted, and disables its sites. The name can be used again
- `POST /v1/projects/{name}/rotate-key` replaces that project's legacy key and leaves installation keys in place. The response includes `kept_installation_keys`
- `POST /v1/projects/{name}/payee` sets or clears the project's Lightning Address. An empty value inherits the account address
- `POST /v1/projects/{name}/payee/evm/challenge`, `POST /v1/projects/{name}/payee/evm`, and `POST /v1/projects/{name}/payee/evm/connect` verify an EVM payout address for that project. The connect link works with `/v1/connect/evm`

`GET /v1/client` includes the same project list.

A project key (`sgp_`) can:

- run paywall calls for its project (`/v1/paywall/challenge`, `verify`, `status`, `charge`, `x402/verify`, `x402/settle`)
- create and manage hosted-gate sites that belong to its project, within the account site cap
- read `GET /v1/project` and `GET /v1/projects/{its own name}` without `balance_msat`, `balance_sats`, or `credits`
- request a Lightning or USDC top-up invoice for the parent account, without reading the balance
- call `POST /v1/client/payee/check`

A project key cannot read `GET /v1/balance`, `GET /v1/client`, `GET /v1/ledger`, or `GET /v1/usage/*`. It cannot create, list, or delete projects, rotate keys, change any payout address, accept terms, set an alert email, manage referrals, webhooks, or `/v1/api-keys`. Another project's site is `404 site_not_found`. Another project's status is `404 project_not_found`. `POST /v1/accounts` with a project key is `403 insufficient_scope` and creates no account.

`POST /v1/client/payee/check` accepts the account key, a machine key, or a project key. The body may include `lightning_address`. When it is omitted, the call checks the caller's effective Lightning Address. A successful result is cached per address for `SATSGATE_PAYEE_CHECK_CACHE_SECONDS` (600 seconds by default). A failure is not cached. Buyer challenges still mint a fresh invoice.

Project names are 1 to 64 characters: lowercase letters, digits, hyphens, underscores, or dots, starting and ending with a letter or digit, without `..`.

| `error` | HTTP | Meaning |
| --- | --- | --- |
| `invalid_project_name` | 400 | The name does not match the rules above. |
| `project_exists` | 409 | This account already has an active project with that name. |
| `project_not_found` | 404 | No active project with that name was found in this account. |
| `project_limit` | 409 | The account is at the active cap (`reason` `active_limit`) or the daily cap (`reason` `daily_limit`, with `Retry-After`). |
| `payee_in_other_account` | 409 | That payout address is already linked to another account. |
| `payee_provider_rate_limited` | 502 | The Lightning Address provider is limiting requests right now. |

Seller-side geoblock (`451 region_unavailable`) applies to creating a project, rotating a project key, changing a project payout address, and the existing site routes. Accepting terms is not region-blocked. A suspended or sanctions-flagged account pauses every project under it. A sanctioned EVM address on any project pauses the whole account.

`SATSGATE_PROJECTS_MAX_PER_ACCOUNT` defaults to 50. `SATSGATE_PROJECTS_MAX_PER_DAY` defaults to 20.

## What an unlock costs

The first 500 successful live unlocks in a UTC month are free for each account, across all of its projects. A Lightning Address or a verified EVM payout address belongs to at most one account. Projects in that account may share it. After the free quota, the merchant pays a prepaid fee. Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. Requests paid in USDC: at least US$0.001, until batch settlement exists. The fee is locked when the challenge is issued. The buyer still pays the item price to the merchant.

A 10-sat item is a 1-sat fee (10% of the price). A 21-sat item is 2 sats. On USDC, the fee is never less than US$0.001, until batch settlement exists. One settled payment is one unlock, not one HTTP call. A cheap call can be a bundle or a time pass (`max_uses` or `access_seconds`).

## Paywall (for your customers)

These are the endpoints your **customers** (agent operators) integrate:

- `POST /v1/paywall/challenge` with `X-Api-Key: ...` → returns `invoice + macaroon` for a resource
  - `invoice_expires_at` is when the Lightning invoice stops being payable (often about 24 hours from the payee's provider)
  - `claim_until` is when Satsgate will still accept a first unlock: that invoice expiry plus a grace period (default 1 hour), and never later than 48 hours after the challenge was created
  - `valid_until` matches `claim_until` on a newly minted token. It is the macaroon expiry caveat. The merchant chooses how long the buyer may use the product
  - `cache_until` is the hint for how long to cache a successful unlock. On this response it matches `claim_until`
  - `ttl_seconds`, when sent, is the minimum time the invoice must stay payable. It does not shorten the macaroon below the invoice
  - `payee_saved: true` means this call stored `payee_lightning_address`. Later challenges use it. `payee_mismatch` means a different address was sent after that save. Change the saved address with `POST /v1/client/payee`
- `POST /v1/paywall/verify` with `X-Api-Key: ...` + `Authorization: L402 ...` and **`expected_resource` (required)**
  - `expected_resource` must exactly match the challenge `resource` (case-sensitive). A mismatch is HTTP 401 `resource mismatch`, and the body includes the issued `resource` when the macaroon belongs to this API key
  - verifies the preimage, or the stored LUD-21 URL when the header is `L402 <macaroon>` with no preimage
  - checks that the token was issued to **this client**, for **this** resource, amount, payee, and invoice. Any of that client's keys can unlock it, unless the key has a `resource_prefix` the resource does not start with
  - debits the prepaid balance once per `payment_hash` after the free quota. `cost_credits`, if sent, is ignored. `charged_credits` is 1 when that debit happened and 0 otherwise. `new_balance` is millisatoshis. Later uses of the same payment do not debit again
  - `consume: true` atomically takes one use when the challenge set `max_uses` and/or `access_seconds`. Omit it, or send false, to check without taking a use
- `GET /v1/paywall/status/{payment_hash}` with the same API key and macaroon. **This GET debits the prepaid balance when it first settles.** Verify is the other call that can settle the same payment. `charged_credits` is 0 while pending and on every repeat. `consume=true` takes one use here too

Field names such as `charged_credits` and `cost_credits` are kept for compatibility. `charged_credits: 1` means the unlock fee was debited from the prepaid balance for this payment. A free unlock, test mode and a repeat of the same payment return `charged_credits: 0`.

`POST /v1/paywall/verify` and `GET /v1/paywall/status/{payment_hash}` share one debit per `payment_hash`. Use either one.

| State | `POST /v1/paywall/verify` | `GET /v1/paywall/status/{payment_hash}` |
| --- | --- | --- |
| Invoice not settled yet (LUD-21, no preimage) | HTTP 402, `error: payment_pending`, `status: pending`, `charged_credits: 0` | HTTP 200, `status: pending`, `settled: false`, `charged_credits: 0` |
| No LUD-21 URL and no preimage | HTTP 401 `preimage_required` | HTTP 401 `preimage_required` |
| LUD-21 disagrees after a preimage was sent | HTTP 401 `lud21_not_settled` | HTTP 401 `lud21_not_settled` |
| Bad macaroon, wrong client, or `resource mismatch` | HTTP 401 | HTTP 401 |
| Claim window has closed and this payment was not unlocked yet | HTTP 401 `invoice expired` | HTTP 401 `invoice expired` |
| Not enough prepaid balance | HTTP 402 | HTTP 402 |
| Settled (first time) | HTTP 200, `charged_credits` is 1 when the balance was debited | HTTP 200, same debit |
| Settled again | HTTP 200, `charged_credits: 0` | HTTP 200, `charged_credits: 0` |
| `consume=true` and the use counter is exhausted | HTTP 401 `token_used_up` | HTTP 401 `token_used_up` |
| `consume=true` and the access window has ended | HTTP 401 `token_expired` | HTTP 401 `token_expired` |

The 402-vs-200 difference for "not paid yet" stays so existing clients keep working. Both bodies say which code the other route uses.

On a successful unlock, `valid_until` remains the macaroon `exp` caveat (older clients cache with it). `claim_until` is the server deadline for a first unlock. `cache_until` is how long to cache that successful result so you do not call again. A token minted before 0.4.2 can have `valid_until` in the past while `claim_until` is still open. Cache with `cache_until`.

Tokens are version 2 (`token_version` on the challenge). A token minted for one client never verifies for another. v1 tokens are rejected. See the 0.4.2 notes in [`CHANGELOG.md`](../CHANGELOG.md).

## What one payment buys

With no `max_uses` and no `access_seconds`, a settled payment can be verified again until the challenge row is cleaned up (about a day for an Alby invoice). That is the previous behaviour, and it is still the default. Behind a proxy, that one payment would cover every call in that window.

Set a policy on `POST /v1/paywall/challenge` when the proxy should decide what the buyer paid for:

| Policy | Meaning |
| --- | --- |
| `{"max_uses": 1}` | One payment, one request. The server also ends the grant 7 days after settlement. |
| `{"max_uses": 50}` | A bundle of 50 requests, same 7-day cap when `access_seconds` is omitted. |
| `{"access_seconds": 3600}` | A time pass. The clock starts at settlement, not at challenge creation. |
| both | The buyer needs a remaining use and an open window. |
| neither | Unlimited re-verify, as before. |

`access_seconds` must be from 1 to the server cap. The cap is `SATSGATE_PAYWALL_ACCESS_CAP_SECONDS` (default `604800`, seven days, and it cannot be set higher). Lower it if you want shorter passes. You do not have to set it.

The proxy takes a use by sending `consume=true` on verify or status. That update is one database transaction, so two replicas cannot both take the last use. A check without `consume` still works and returns `uses_remaining` and `access_until` without changing the counter. `uses_remaining` is null when there is no `max_uses`. `access_until` is null until the payment settles, then it is the deadline. `consumed` is true when this call took a use. Each `consume=true` takes one use, including a retry after a lost response.

When the grant is over, `consume=true` returns HTTP 401 `token_used_up` or `token_expired`. Create a new challenge. The unlock fee was already debited once, on the first settled unlock, and is not debited again for these errors.

Do not cache a policy grant locally for `cache_until`. That hint is for challenges with no policy. The Python SDK skips its cache when a policy is present or when `consume=true`. Call the server on each buyer request.

A restricted key can set this policy on the challenges it creates, and `resource_prefix` still applies.

```bash
curl -s -X POST https://api.satsgate.org/v1/paywall/challenge \
  -H 'Content-Type: application/json' \
  -H 'X-Api-Key: sgr_...RESTRICTED_KEY...' \
  -d '{"resource":"blog/post","amount_sats":21,"max_uses":1}'
```

## Buyer limits

`POST /v1/paywall/challenge` is per merchant. Without a buyer address, one caller can use the whole account budget (`SATSGATE_RL_MAX_CHALLENGE`, default 30 per minute, and `SATSGATE_MAX_OPEN_CHALLENGES_PER_CLIENT`, default 100) and each of those calls asks the payee's LNURL provider for an invoice.

A proxy that holds a restricted key can send the end buyer's address:

```bash
curl -s -X POST https://api.satsgate.org/v1/paywall/challenge \
  -H 'Content-Type: application/json' \
  -H 'X-Api-Key: sgr_...RESTRICTED_KEY...' \
  -H 'X-Satsgate-Buyer-Ip: 203.0.113.10' \
  -d '{"resource":"blog/post","amount_sats":21,"max_uses":1}'
```

The header is used only when the TCP connection comes from `SATSGATE_TRUSTED_PROXIES` (the same list as `X-Forwarded-For`). Any other caller can send the header and it is ignored, so the request behaves as before. `buyer_ip_accepted: false` on the response means the address was not used. A trusted peer that sends a value which is not one IP gets HTTP 400 `invalid_buyer_ip`.

The address is not stored. Satsgate keeps an HMAC of the truncated form (IPv4 /24, IPv6 /64), keyed by the macaroon secret, on the challenge row. That digest is deleted with the row, on the same cleanup as every other challenge. `1.2.3.4` and `1.2.3.50` share a bucket. `1.2.4.1` does not.

| Limit | Default | Env |
| --- | --- | --- |
| New challenges per buyer per `SATSGATE_RL_WINDOW_SECONDS` | 10 | `SATSGATE_BUYER_CHALLENGE_MAX` (`0` disables) |
| New quotes per buyer bucket across all sellers per `SATSGATE_RL_WINDOW_SECONDS` | 30 | fixed |
| Unpaid challenges still inside the offer window, per rail | 5 | `SATSGATE_BUYER_MAX_OPEN_CHALLENGES` (`0` disables) |
| Bucket | the whole client | `SATSGATE_BUYER_LIMIT_SCOPE=client`, or `key` for a separate budget per restricted key |
| Reuse an identical pending challenge | 30 seconds (hosted-gate quotes: the whole offer window) | `SATSGATE_CHALLENGE_REUSE_SECONDS` (`0` disables) |

Over the rate: HTTP 429 `buyer_rate_limited`. Too many unpaid challenges still inside the offer window on one rail: HTTP 429 `too_many_open_challenges_for_buyer`. Lightning invoices and x402 offers each have that budget, so five open invoices do not block an x402 offer. An expired challenge does not count. An unpaid Lightning invoice also stops counting after `SATSGATE_X402_OFFER_SECONDS` (clamped to 60–300), even when the invoice itself is still payable. `Retry-After` is the soonest of those slot ends. The account cap is HTTP 429 `too_many_open_challenges` with the same rule. Paying a challenge frees the unpaid slot. It does not reset the rate window. The per-minute rate still counts new challenges on both rails together. The per-client rate limit still applies on top of the buyer limits. Quotes that carry a buyer address do not count toward the account cap; they are bounded per buyer and per bucket instead.

Reuse returns the same invoice and payment hash when the buyer, resource, amount, usage policy, payee, and key match an unpaid challenge from the last few seconds. `reused: true`. The macaroon is signed again for that invoice (it carries a new token id) and either copy verifies. A retry does not call the LNURL provider and does not count as a new challenge. Memo and `ttl_seconds` are not part of that match. Callers that omit the buyer header never receive someone else's invoice this way.

The Docker Caddyfile deletes `X-Satsgate-Buyer-Ip` from public requests, because Caddy itself is the trusted peer. Let the header through only from the paywall proxy's address. Python SDK 0.6.0: `paywall_challenge(..., buyer_ip="203.0.113.10")`.

## Restricted API keys

The key from `POST /v1/accounts` (or from `satsgate init`) is the account key (`sg_...`). It can top up, change the payee, read the ledger, and mint other keys. A proxy or MCP server that only needs to sell access should not hold that key: if it leaked, the holder could point payouts at another Lightning Address.

Create a restricted key with the account key or a machine key. The full secret starts with `sgr_` and is returned once. Store only its hash. Up to 50 active restricted keys per client. Revoked keys stay in the list when you ask for them, so ledger rows can still name them.

```bash
curl -s -X POST https://api.satsgate.org/v1/api-keys \
  -H 'Content-Type: application/json' \
  -H 'X-Api-Key: sg_...ACCOUNT_KEY...' \
  -d '{"label":"blog-proxy","resource_prefix":"blog/"}'
```

`resource_prefix` is optional. When it is set, challenge, status, and verify accept only resources that start with it (case-sensitive, same rule as `expected_resource`). Use a trailing slash (`blog/`) when you want a path boundary. `blog` also matches `blogger`.

| Call | Account key `sg_` | Paywall key `sgr_` (default) |
| --- | --- | --- |
| `POST /v1/paywall/challenge` | yes | yes, and it cannot save or change the payee |
| `POST /v1/paywall/verify` and `GET /v1/paywall/status/{payment_hash}` | yes | yes |
| Top-up, payee, balance, client, ledger, usage, create/list/revoke keys | yes | HTTP 403 `insufficient_scope` |
| Resource outside the key's prefix | yes | HTTP 403 `resource_not_allowed` |
| After revoke | — | HTTP 401 `api_key_revoked` |

Omit `scope` and the key stays `paywall`, which is the row above. `{"scope":"sites:read"}` or `{"scope":"sites:write"}` is for the hosted site registry below. Those keys cannot create challenges, and `resource_prefix` is rejected on them.

A restricted key is still the same client. It spends that client's prepaid service balance, and a challenge minted by one key can be unlocked by another key of that client when the resource is allowed. The paywall debit records which key did it.

Set the payee with the account key or a machine key before the proxy creates challenges. There is nothing new to configure.

### Terms acceptance

When `SATSGATE_TERMS_GRACE_UNTIL` is set, each account accepts the current terms once. `GET /v1/client` returns `terms_version`, `terms_accepted`, `terms_accepted_at`, `terms_grace_until`, `terms_can_charge`, and `terms_next_step`. All are null, and `terms_can_charge` is true, on a server that does not ask.

- `POST /v1/client/terms` with the account key or a machine key and `{"accept_terms": "<terms_version>"}` records acceptance. The same version again is a no-op. Another version is 400 `terms_version_mismatch` with the current one. This call is not region-blocked. `satsgate status --accept-terms` does the same.
- An account opened on or after the effective date cannot charge until it accepts, in live or test mode. An account opened before it may keep charging through the end of `terms_grace_until` (UTC); after that, charging pauses until it accepts, and acceptance turns it back on at once.
- Only new charges stop: `POST /v1/paywall/challenge` and x402 verify and settle answer 403 `terms_not_accepted` with `detail`, `hint`, `terms_version`, and `terms_url`. A Lightning invoice already issued still unlocks when it is paid. The proxy and the hosted gate show their buyer the usual 502 `paywall_unavailable`.
- One acceptance covers the account and its sites. `accept_terms` on `POST /v1/sites` or `PATCH /v1/sites/{slug}` with the current version also records it for the account, and a site can be created without `accept_terms` once the account accepted.
- `GET /v1/admin/compliance` adds `terms_version`, `terms_grace_until`, `terms_grace_days_left`, and `terms_accounts_pending` (a count).

## Hosted sites

Core stores the site. `satsgate-gate` (version 0.15.9, in [`gate/`](../gate/README.md)) charges at `https://gate.satsgate.org/<slug>/<path>` and returns a signed receipt. It does not call, relay, or serve the origin. The buyer repeats the request at `redeem_url` with the header `Satsgate-Receipt`. Works with core 0.20.3 or later. satsgate-mcp is 0.15.2 and follows that receipt when the host is allowed. The connect page is 0.18.2. Lightning goes to the merchant's Lightning Address. USDC goes to the merchant's verified address on the one network that site is in: Base Sepolia in test mode, Base when the site is live (on by default on api.satsgate.org). On this gate, the prepaid balance is debited when the receipt is issued. Test mode stores the receipt and does not debit. Self-hosted `/v1/paywall/*` still debits on settle and still forwards from the proxy. Satsgate does not hold the sats or the USDC and does not refund buyers.

```bash
curl -sI https://gate.satsgate.org/my-shop/blog/post
# 402, Link: <https://origin.example/blog/post>; rel="satsgate-redeem"
# JSON includes delivery=receipt, redeem_url, receipt_header, seller_host

curl -sD - -o /dev/null -X POST https://gate.satsgate.org/my-shop/blog/post \
  -H 'Authorization: L402 <macaroon>:<preimage>'
# 200, Satsgate-Receipt: <compact JWT>, body.receipt is the same token
```

The receipt payload (the middle segment) looks like this. `kid` in the header is the first 16 hex characters of SHA-256 of the site secret. `amt` is `{"sats": 21}` or `{"usd_atomic": 10000, "network": "eip155:8453"}`.

```json
{
  "iss": "https://gate.satsgate.org",
  "aud": "my-shop",
  "sub": "/blog/post",
  "jti": "rcp_abcdefghijklmnopqrstuv",
  "iat": 1700000000,
  "exp": 1700086400,
  "res": "gate:my-shop:/blog/post",
  "rail": "lightning",
  "amt": {"sats": 21},
  "uses": 1,
  "ph": "<payment hash, or the x402 nonce without 0x>"
}
```

A seller checks it with the SDK. The secret stays on the seller.

```python
from satsgate_sdk.receipts import SatsgateReceiptMiddleware, SqliteReceiptStore

app = SatsgateReceiptMiddleware(
    app,
    site="my-shop",
    secret=os.environ["SATSGATE_ORIGIN_SECRET"],
    store=SqliteReceiptStore("/data/receipts.sqlite3"),
)
```

`satsgate init --mode gate` writes this secret as `SATSGATE_ORIGIN_SECRET` in `.env`. `from satsgate import gate_receipts` reads that name.

```bash
curl -s -X POST https://api.satsgate.org/v1/sites \
  -H 'Content-Type: application/json' \
  -H 'X-Api-Key: sg_...ACCOUNT_KEY...' \
  -d '{"slug":"my-shop","display_name":"My Shop","origin_url":"https://origin.example","listed":false,"accept_terms":"<terms_version>"}'
```

The response includes `origin_secret` once. It is the HMAC key the seller uses to verify `Satsgate-Receipt`. Store it on the origin. Core keeps ciphertext in sqlite, encrypted with `SATSGATE_SITE_SECRET_KEY` (`openssl rand -hex 32`). The public API does not return the secret again. `POST /v1/sites/{slug}/rotate-secret` replaces it and clears `origin_verified_at`. The gate does not receive the secret. A receipt the buyer already paid for is rebuilt with the current secret when they present the same payment.

`origin_url` must be https, with no userinfo, query, or fragment. Hostnames are resolved at registration and again on `POST /v1/sites/{slug}/verify-origin`. Private, loopback, link-local, CGNAT (`100.64.0.0/10`), and metadata addresses are rejected, including when any DNS answer is in those ranges. The hosted gate does not connect to the origin.

Routes take `price_sats` or a USD price, optional `max_uses`, and optional `access_seconds`. On the hosted gate a missing `max_uses` is one use and a missing `access_seconds` is `SATSGATE_RECEIPT_SECONDS`. A self-hosted paywall challenge still stays open when both policy fields are omitted. Slugs are lowercase `[a-z0-9-]`, 3 to 40 characters, and a reserved-word list blocks names such as `admin` and `api`.

A route path with no `*` is exact. A path that ends with `/*`, where `*` is its own final segment, is a prefix wildcard: `/api/*` and `/a/b/c/*` are valid. `/api/*` matches a request for `/api`, `/api/`, `/api/x` or `/api/x/y`, and it does not match `/apix`. These patterns are rejected with `400 invalid_path` on create and on a path change: `/*` alone, a star that is not the final segment (`/api*`, `/api/*/x`, `/api/*/`), and any `**` (`/api/**`). An exact stored route wins. Otherwise the matching wildcard with the longest prefix wins. Two wildcards cannot share a prefix (`409 route_exists`). The wildcard selects the price, `max_uses` and `access_seconds` only. The resource, the macaroon, the x402 offer and the receipt `sub` use the requested path, so a payment for `/api/a` does not unlock `/api/b`. Trailing slashes, letter case and percent-encoding are compared as sent.

New sites start `pending`. On `api.satsgate.org` a site moves to `approved` by itself after two steps: a successful `POST /v1/sites/{slug}/verify-origin`, and acceptance of the current terms (`accept_terms` on create, or `PATCH /v1/sites/{slug}` with `accept_terms`). The current version is `terms_version` in `/.well-known/satsgate.json`, and a `terms_not_accepted` error returns it with `terms_url`. A suspended account cannot go live.

On `api.satsgate.org`, changing `origin_url` of an approved site puts it back to `pending`: the gate answers `404 site_not_active` until `POST /v1/sites/{slug}/verify-origin` passes for the new origin, and then the site is approved again by itself.

`POST /v1/sites`, `GET /v1/sites/mine`, `GET /v1/sites/{slug}`, `PATCH /v1/sites/{slug}`, and `POST /v1/sites/{slug}/verify-origin` return `site.activation`: `live` (true or false) and `reasons`, a list of `{"code", "detail"}`. The codes are `origin_not_verified`, `terms_not_accepted` (with `terms_version` and `terms_url`), `recheck_needed`, `operator_review`, `site_disabled`, and `account_suspended`. An approved site of an account in good standing has `live: true` and no reasons.

On the gate, a registered site that is not approved answers HTTP 404 with `error: site_not_active` and a `hint`. Nothing is charged. Pending and disabled look the same to a buyer. An unknown slug answers `not_found`.

`GET /v1/sites` lists only `approved` sites with `listed: true`. It returns `name`, `slug`, `url` (the gate URL), `description`, and `routes` (`price_currency`, `price_sats` or `price_usd_atomic`, `max_uses`, `access_seconds`). It does not return the owner, the origin, the secret, or an EVM `payTo`. `list_sites` in satsgate-mcp reads that directory by default. `SATSGATE_MCP_REGISTRY` can still point at a local file or another URL instead. With `SATSGATE_SITES_AUTO_APPROVE` off, an operator approves sites. Approve and disable with `X-Admin-Token` when `SATSGATE_ADMIN_TOKEN` is set. Without that env var those admin routes answer 404.

| Variable | Default | Meaning |
| --- | --- | --- |
| `SATSGATE_SITE_SECRET_KEY` | unset | 64 hex characters. Required to create or rotate a site secret. Unset does not stop the process. |
| `SATSGATE_SITES_AUTO_APPROVE` | off | `1` approves a new site only after a successful origin check, acceptance of the current `SATSGATE_TERMS_VERSION`, and an account that is not suspended. Empty terms with this switch on refuses to boot. The default is off. |
| `SATSGATE_RECEIPT_SECONDS` | 86400 | Receipt lifetime when the route sets no `access_seconds`. Clamped to 60–86400 and to the paywall access cap. |
| `SATSGATE_TERMS_VERSION` | empty | Effective date of the terms you serve (YYYY-MM-DD). |
| `SATSGATE_TERMS_GRACE_UNTIL` | empty | Last day (YYYY-MM-DD, UTC) an account opened before the effective date may keep charging without accepting. Setting it turns on account-level acceptance; it must be at least 14 days after `SATSGATE_TERMS_VERSION`, which must then be a YYYY-MM-DD date, or the core refuses to start. Empty leaves acceptance off. |
| `SATSGATE_TERMS_URL` | empty | https page linked from the API and the gate 402 when set. Empty means the key is present and null. |
| `SATSGATE_ABUSE_CONTACT` | empty | Bare email. Shown on `GET /` of the gate when set. |
| `SATSGATE_GEOBLOCK_COUNTRIES` | empty | ISO codes refused for sellers (signup, top-ups, payout addresses, sites, routes, paywall calls) and for buyers (402s and payment checks, Lightning and USDC, test mode included). Empty turns the region block off. |
| `SATSGATE_GEOIP_DB` | `/data/geoip/dbip-country-lite.mmdb` | DB-IP Country Lite. Required when the country list is set. If it can't be read, every screened call answers 503 `geoblock_unavailable`. |
| `SATSGATE_GEOIP_MAX_AGE_DAYS` | `45` | After this many days since the database build, `GET /v1/admin/compliance` reports `geoip_stale: true`. The database is still used. |
| `SATSGATE_TOR_EXITS_FILE` | `/data/tor/tor-exits.txt` | Tor exit list written by `scripts/tor_exit_update.py` (run it every few hours). Used only when the country list is set. A missing file lets requests through and shows `tor_exits: missing` in compliance. |
| `SATSGATE_TOR_BLOCK` | `1` | `0` turns off the Tor check while the country list stays on. |
| `SATSGATE_TOR_EXITS_MAX_AGE_HOURS` | `24` | After this many hours the list shows `tor_exits: stale`. It is still used. |
| `SATSGATE_OFAC_EVM_FILE` | `/data/ofac/ofac_evm.txt` | Local EVM addresses from the OFAC SDN list. Missing file fails open. |
| `SATSGATE_SITES_MAX_PER_ACCOUNT` | 3 | Sites per account, including disabled ones. |
| `SATSGATE_SITES_MAX_ROUTES` | 200 | Routes per site. A site that already has 200 routes rejects another with `409 route_limit`. Updating an existing route is not capped. |
| `SATSGATE_GATE_PUBLIC_BASE` | `https://gate.satsgate.org` | https origin used in public `url` values. No path. |
| `SATSGATE_GATE_TOKEN` | unset | Shared with the gate container. Unset means `/internal/gate/*` is 404. |
| `SATSGATE_GATE_PEERS` | empty (Compose sets `172.28.0.4`) | When set, only that TCP peer may present the gate token. |

The region block reads the address of the caller. Run the core behind a proxy listed in `SATSGATE_TRUSTED_PROXIES` that sets `X-Forwarded-For`. If a CDN sits in front, keep it DNS-only (no proxying), or the core sees the CDN's address. A self-hosted proxy sends the buyer address with every paywall call; the core uses an address from an untrusted peer only to refuse, never for buyer limits (`buyer_ip_accepted` is unchanged).

Copy `satsgate.sqlite3` before you restart. Set `SATSGATE_SITE_SECRET_KEY` before the first site is created, and keep that value. Losing it makes stored secrets unreadable. Rotation still works and issues a new secret. Leave `SATSGATE_GATE_TOKEN` unset until the gate container is deployed. The public API host rejects `/internal/*` in Caddy either way. Version notes are in [`CHANGELOG.md`](../CHANGELOG.md).

### Site and route errors

Every error of `/v1/sites`, `/v1/sites/{slug}`, and `/v1/sites/{slug}/routes` keeps `ok: false` and its `error` code and HTTP status. The codes below also carry `detail` (what happened) and `fix` (the next call to make). A client that reads only `error` keeps working; an agent can act on `fix`. `{slug}` in a `fix` is the slug from the request URL when it is a valid site name; `{route_id}` comes from `GET /v1/sites/{slug}`. The limits in `site_limit` and `route_limit` follow `SATSGATE_SITES_MAX_PER_ACCOUNT` and `SATSGATE_SITES_MAX_ROUTES`.

| `error` | HTTP | `detail` | `fix` |
|---|---|---|---|
| `invalid_slug` | 400 | The site name must be 3 to 40 characters: lowercase letters, digits and hyphens, starting and ending with a letter or digit. | Pick another slug, for example my-shop, and call POST /v1/sites again. |
| `slug_reserved` | 400 | That site name is reserved. | Pick another slug and call POST /v1/sites again. |
| `slug_taken` | 409 | That site name is already taken. | Pick another slug and call POST /v1/sites again. |
| `site_limit` | 409 | This account already has 3 sites, the most it can have. | Reuse one of your sites (GET /v1/sites/mine lists them), or delete one with DELETE /v1/sites/{slug} if you no longer need it. |
| `route_limit` | 409 | This site already has 200 routes, the most it can have. | Use a prefix wildcard such as /api/* for a group of routes, or delete a route you no longer sell. |
| `route_exists` | 409 | This site already has a route with that path. | Change its price with PATCH /v1/sites/{slug}/routes/{route_id}, or send a different path. |
| `invalid_path` | 400 | That route path is not valid. Use an exact path such as /weather, or a prefix wildcard ending in /* such as /api/*. /* alone, ** and a * in the middle are not accepted. | Send the route again with a valid path. |
| `invalid_price` | 400 | The route needs one price: price_sats (1 to 10000000), or price_currency "usd" with price_usd_atomic. | Send the route again with one price. |
| `invalid_usage` | 400 | max_uses and access_seconds must be whole numbers within the allowed range. | Send positive values, or leave them out to use the defaults. |
| `price_conflict` | 400 | A route has one price. price_sats and a USDC price were both sent. | Send only price_sats (Lightning), or only price_currency "usd" with price_usd_atomic. |
| `invalid_display_name` | 400 | display_name must be 1 to 80 characters. | Send a display_name of 1 to 80 characters. |
| `invalid_description` | 400 | description can be at most 300 characters. | Shorten the description. |
| `invalid_origin` | 400 | origin_url must be a public https URL, with no user, query or fragment. | Send origin_url as the https address where buyers reach your API, for example https://shop.example.com. |
| `origin_rejected` | 400 | origin_url points to a private or local address, which the hosted gate cannot reach. | Use a public https address for your API. |
| `empty_update` | 400 | Nothing to update: the request had no fields. | Send at least one field to change. |
| `x402_mode_invalid` | 400 | x402_mode must be "test" or "live". | Send x402_mode as "test" or "live". |
| `rails_required` | 400 | A site must keep at least one payment method on: Lightning or USDC. | Leave rail_lightning or rail_x402 on. |
| `payee_evm_not_verified` | 400 | USDC needs a verified wallet on this account. Lightning works without it. | Create a connect link with POST /v1/client/payee/evm/connect and open it in a browser, or keep selling with Lightning. |
| `site_not_found` | 404 | This account has no site with that name. | List your sites with GET /v1/sites/mine and use one of their slugs. |
| `route_not_found` | 404 | This site has no route with that id. | List the site with GET /v1/sites/{slug} to see its route ids. |
| `site_secret_key_unconfigured` | 503 | Sites cannot be created or changed on this server right now. Nothing was changed. | Try again later. If it continues, contact Satsgate support (see SUPPORT.md in the repository). |

`payee_flagged` (403) keeps its `hint` and has no `fix`. `terms_not_accepted`, `insufficient_scope`, `invalid_api_key`, `account_suspended`, `region_unavailable`, and the origin check answers of `POST /v1/sites/{slug}/verify-origin` are unchanged. A buyer on the hosted gate still sees the neutral `paywall_unavailable` and `not_found`.

### x402

A site can take USDC on Base as well as Lightning. x402 is off until the merchant turns it on. Core builds the `PAYMENT-REQUIRED` document, checks a `PAYMENT-SIGNATURE`, and asks the facilitator to verify and settle. The gate does not call the facilitator and does not hold a key. Satsgate never signs or broadcasts a transaction. On x402, the unlock fee is debited from the prepaid service balance only after the origin returns 2xx and the facilitator settles. On the hosted gate, Lightning debits when the receipt is issued. The proxy debits the unlock fee only after the origin returns 2xx. Buyer sats go to the merchant's Lightning Address when the invoice is paid. Any remedy for a failed origin is between the buyer and the merchant. Satsgate does not custody those sats and does not refund buyers.

The account key or a machine key sets the receiving address. `POST /v1/client/payee/evm/challenge` with `{"address":"0x..."}` returns a message. The merchant signs that exact text (EIP-191, `personal_sign`) and posts `{"address","signature"}` to `POST /v1/client/payee/evm`. A wrong signature does not replace a stored address. `PATCH /v1/sites/{slug}` with `{"rail_x402": true}` needs the account key or a machine key and requires that verified address. `{"rail_lightning": false, "rail_x402": false}` is rejected.

A route has one price. `{"path":"/blog/post","price_sats":21}` stays Lightning. `{"path":"/blog/post","price_currency":"usd","price_usd_atomic":10000}` is 0.01 USDC (6 decimals). A sats price can also be offered as USDC when the quote is fresh. Sending both amounts is `400 price_conflict`.

Verify and settle answer a repeated or concurrent `PAYMENT-SIGNATURE` with HTTP 409 and a stable code. `x402_in_progress`: the same payment is being served or settled; retry the same signature after `retry_after_seconds` (also sent as `Retry-After`). `x402_replay`: the payment was already settled and does not unlock again; fetch a new 402. `x402_nonce_conflict`: the nonce is already used with a different signature; sign a new authorization. One payment serves one request at a time. On the hosted gate, `receipt_conflict` (409) means the payment belongs to another site or route; pay again. 

| Variable | Default | Meaning |
| --- | --- | --- |
| `SATSGATE_X402_FACILITATOR_URL` | `https://x402.org/facilitator` | https facilitator base. No userinfo, query, or fragment. Core calls `POST /verify` and `POST /settle`. |
| `SATSGATE_X402_NETWORK` | `eip155:84532` | Base Sepolia only. Any other value, including Base mainnet `eip155:8453`, refuses to boot. |
| `SATSGATE_X402_OFFER_SECONDS` | 60 | Offer lifetime. Config accepts 15 to 300. Gate routes and USDC top-up clamp it to 60–300. A Lightning invoice uses its own expiry. |
| `SATSGATE_X402_PAYEE_CHALLENGE_SECONDS` | 1800 | Payee signature window. Values outside 300–3600 are clamped. |
| `SATSGATE_PAYEE_CONNECT_SECONDS` | 3600 | Connect-link lifetime. Values outside 600–86400 are clamped. |
| `SATSGATE_CONNECT_PUBLIC_BASE` | `https://satsgate.org/connect` | https URL with the page path. The token is appended as a fragment. |

The gate serves both Lightning and USD routes. Leave the facilitator variables unset unless you are pointing at another facilitator. `SATSGATE_X402_NETWORK` stays `eip155:84532`; mainnet USDC is `SATSGATE_X402_CDP`, not that variable.

### Rates

`GET /v1/rates` is public. It returns the effective BTC/USD quote: `pair`, `value`, `fetched_at`, `status` (`ok` or `unavailable`), and `source` (`oracle` or `fallback`) when a quote is usable. It does not list where the number came from.

The quote is an on-chain BTC/USD price, with an internal backup when that price is missing or unusable. Satsgate does not convert, hold, or forward funds. The merchant is paid whatever the buyer sends on the rail they use.

When both rails are on and the quote is fresh, the challenge locks the other currency on the offer. Derived sats round up to the next sat. Derived USDC rounds up to the next 0.000001 USDC, and a result below $0.001 is left off. A missing quote offers only the main currency. `GET /v1/sites/mine` shows that live quote as `derived`. The public directory does not, because it moves.

| Variable | Default | Meaning |
| --- | --- | --- |
| `SATSGATE_RATES_ENABLED` | on | `0` skips the background refresh. |
| `SATSGATE_RATES_REFRESH_SECONDS` | 60 | How often the quote is refreshed (15 to 600). |
| `SATSGATE_RATES_STALE_SECONDS` | 180 | After this, the internal backup is not used to price a challenge. The primary read stays fresh for 3,600 seconds. |
| `SATSGATE_RATES_SOURCE_TIMEOUT_SECONDS` | 2 | Timeout for one source (0.5 to 5). |
| `SATSGATE_RATES_OUTLIER_BPS` | 200 | Drop a backup sample this far from the others. 200 is 2%. |
| `SATSGATE_BASE_RPC_URL` | `https://mainnet.base.org` | Primary Base RPC for the on-chain quote and for smart-wallet checks. |
| `SATSGATE_BASE_RPC_FALLBACK_URL` | empty | Optional second Base RPC. Same https rules. Used only when the primary does not answer. |
| `SATSGATE_ACCOUNTING_RATE_CACHE_S` | 60 | How long a quote is reused. |
| `SATSGATE_ACCOUNTING_RATE_STALE_S` | 3600 | How old the primary read may be. |
| `SATSGATE_ACCOUNTING_RATE_TIMEOUT_S` | 3 | Timeout for one primary read. |

Lightning is unchanged when the quote is not used.

### Hosted gate x402

The gate offers Lightning, x402, or both, matching the site. A Lightning-only 402 is the 0.11.0 body and `WWW-Authenticate`, and it has no `PAYMENT-REQUIRED`. An x402 offer uses scheme `exact` on the site's network: `eip155:84532` (Base Sepolia USDC) in test mode, `eip155:8453` (Base USDC) in live mode. The amount is the route's USD price, or the sats price converted with the effective quote and locked on that challenge. The gate does not cache the converted amount.

`PAYMENT-SIGNATURE` is checked by core: it verifies the payment and settles it with the facilitator, then stores a `Satsgate-Receipt`. The gate does not call your origin. The buyer repeats the request at your server with the receipt, and your server checks it. Both payment headers on one request is `400 one_rail_only`. The origin does not see `PAYMENT-SIGNATURE`. A USDC payment is signed with `X-Satsgate-Paid-Usd-Atomic`. The payment-hash header is the EIP-3009 nonce, because the transaction id does not exist until settle, and settle runs when core issues the receipt.

Enable it with the account key or a machine key, not a restricted `sgr_` key. Set `payTo` to an address you control on Base. Gate 0.12.0 offered Base Sepolia. Current mode choice is in [USDC payments: Base network only](#usdc-payments-base-network-only).

1. `POST /v1/client/payee/evm/challenge` with `{"address":"0x..."}`. The response is an EIP-191 message. Nothing is written on chain.
2. Sign that exact text with `personal_sign` and `POST /v1/client/payee/evm` with `{"address","signature"}`. A bad signature does not replace a stored address.

Or create a one-time connect link with `POST /v1/client/payee/evm/connect` and open it in a browser. `GET /v1/connect/evm` also returns `usdc_sites_on` and `usdc_sites_paused`, counts only. `POST /v1/connect/evm/challenge` takes an optional `resume_usdc`. When that is true and a resume would turn USDC on, the signed text gains one final line, `Action: turn USDC back on for the sites that had it on`. The account-key challenge does not take that field. Signing is free and moves no funds. `POST /v1/connect/evm/verify` reads the line from the stored challenge. Its only optional body field is `accept_terms`: the current version records terms acceptance after a matching signature, and another version is 400 `terms_version_mismatch` before the signature is checked, so the link stays usable. `GET /v1/connect/evm` also returns the account's terms fields and `terms_url`. A matching signature can set `rail_x402` back on for sites core switched off when the address changed (`x402_paused_at`). The result adds `usdc_resumed_live`, `usdc_resumed_test`, `usdc_not_resumed`, `usdc_paused`, `usdc_dead_sites`, `usdc_funded`, and `usdc_blocked`. `usdc_funded` is present only after a live site was turned back on. It is false when this month's free unlocks are used and the prepaid balance is empty, which is when a live USDC payment is refused with `insufficient balance`. Test-mode sites do not need that credit.

3. `PATCH /v1/sites/{slug}` with `{"rail_x402": true}`. Lightning can stay true. Both false is rejected.
4. Price the route in sats or in USD (`price_usd_atomic`, 6 decimals, 1 to 100000000). One main price per route.

Keep the facilitator at `https://x402.org/facilitator`. Route payments go to the merchant's verified address. An x402 offer, and the cap slot of an unpaid Lightning quote, last `SATSGATE_X402_OFFER_SECONDS` clamped to 60–300 seconds. The Lightning invoice itself is not shortened. The treasury variable below is only for Satsgate USDC top-ups. The private Sepolia check is in [`gate/README.md`](../gate/README.md).

Base Sepolia offers use `extra.name` `USDC`. Base offers and mainnet USDC top-ups use `USD Coin`, which is what that USDC contract returns from `name()`. Live mode is `SATSGATE_X402_CDP` (on by default on api.satsgate.org). A self-hosted core stores `sites.x402_mode` as `''`, `test`, or `live`. Turning the switch off does not drop the column.

A new USDC payout address turns USDC off on every site of the account. Core remembers the sites that were on (`sites.x402_paused_at`). The connect page can turn those sites back on in the same signature. A site the merchant switched off with `PATCH /v1/sites/{slug}` is not in that set. Owner views from `GET /v1/sites/mine` and `GET /v1/sites/{slug}` add `x402_paused` (true when the mark is set). The public directory does not. A test-mode site takes test USDC on Base Sepolia only. A live site needs a free unlock or prepaid balance at payment time. The hosted gate picks up a rail change within `SATSGATE_GATE_CACHE_SECONDS` (default 5 seconds). `usdc_blocked` is `payee_flagged` or `account_suspended` when a requested resume was stopped for that reason; otherwise it is null. Sites that an address change turned off before 0.20.7 have no mark: turn them on with `PATCH /v1/sites/{slug}`.

To enable mainnet, on the core service only (the gate container must not receive these):

```bash
SATSGATE_X402_CDP=1
SATSGATE_X402_CDP_KEY_ID=organizations/.../apiKeys/...
SATSGATE_X402_CDP_KEY_SECRET=...   # CDP Secret API key, the base64 value shown once
```

Leave `SATSGATE_X402_NETWORK` at `eip155:84532`. That variable is the public facilitator network. Setting it to `eip155:8453` still refuses to boot. Restart core. A missing or unusable credential logs `USDC mainnet disabled` and does not print the value. Sepolia and Lightning still start.

Rollback: set `SATSGATE_X402_CDP=0` and restart core. Live sites stop offering USDC. If Lightning is also on, the 402 is Lightning only. If x402 is the only rail, the challenge is `400 x402_mainnet_disabled`. Test mode and Lightning keep working. USDC top-up follows the mode that is still enabled. The column stays.

A site chooses one mode with the account key or a machine key (not an `sgr_` key):

```bash
curl -s -X PATCH https://api.satsgate.org/v1/sites/SLUG \
  -H 'Content-Type: application/json' \
  -H 'X-Api-Key: sg_...' \
  -d '{"rail_x402":true}'
```

That stores `test` when the mode was unset. Then, after the switch is on:

```bash
curl -s -X PATCH https://api.satsgate.org/v1/sites/SLUG \
  -H 'Content-Type: application/json' \
  -H 'X-Api-Key: sg_...' \
  -d '{"x402_mode":"live"}'
```

Try on Base Sepolia with your agent first, then switch the site to live. The self-hosted proxy sets `x402_mode: test` or `x402_mode: live` on the route. `x402: true` without a mode means test.

USDC top-ups (`POST /v1/topup/usdc`) are mainnet-only while the switch is on, and Sepolia-only while it is off. Prepaid balance is not sold for faucet USDC once real USDC is on. A merchant route can stay in test mode while top-ups are on mainnet.

Watch the facilitator without printing a secret. The unauthenticated `/v1` limit is 60 requests a minute per IP, and the handler caches the CDP check for 60 seconds, so call it at most once a minute:

```bash
curl -fsS -H "X-Admin-Token: $SATSGATE_ADMIN_TOKEN" https://api.satsgate.org/v1/admin/x402
```

Alert only when `mainnet_enabled` is true and `cdp.supported_ok` is not true. Port 8000 is not published. Caddy fronts 80 and 443. The body is not on `/health` and not in the manifest.

An x402 ledger debit records `api_key_id` when settle was called with a restricted `sgr_` key. The hosted gate uses `GATE_TOKEN`, so those debits stay null. The proxy logs `key fp` and a 12-character SHA-256 fingerprint of the API key at startup. It does not log a prefix of the key.

The gate resource string is `gate:<slug>:<path>` and must be at most 200 characters, which is the paywall resource limit. A longer route is stored and is not served.

### USDC top-up

`POST /v1/topup/lightning` sells any amount of sats. `POST /v1/topup/usdc` sells a free USDC amount, paid to Satsgate, minimum US$1. The account key (`sg_...`) or a machine key (`sgm_...`) is required. A restricted `sgr_` key is rejected. The prepaid balance is closed-loop: it is not transferable and it is not redeemable for sats or USDC.

The credited millisatoshis are the USDC amount converted at the accounting rate and locked on the offer, then the per-top-up bonus. A missing or stale accounting rate is `503 rate_unavailable` on this route only. Lightning top-up still works.

No `PAYMENT-SIGNATURE` yet: `402` and the header `PAYMENT-REQUIRED` (x402 v2, scheme `exact`, `payTo` the treasury). Live mode uses Base (`eip155:8453`). Test mode uses Base Sepolia (`eip155:84532`). The body repeats `x402.amount`, `x402.payTo`, and `x402.network`. The header is canonical. `maxTimeoutSeconds` is the seconds left to sign: the offer end minus now, minus 10 seconds, and never longer than the stored offer window. That window is `SATSGATE_X402_OFFER_SECONDS` clamped into 60–300 seconds (the default is 60). A reused offer advertises a smaller value. A signature whose `validBefore` is after the offer end is still refused.

With `PAYMENT-SIGNATURE`: core checks payTo, amount, asset, and network against the stored offer, then `POST /verify` and `POST /settle` on the facilitator. The prepaid service balance is credited only after settle returns a transaction. The response includes `PAYMENT-RESPONSE` with `success`, `transaction`, `network`, and `payer`. `tx` repeats `transaction`. One EIP-3009 nonce grants the top-up once. A replay is `409 x402_replay`. A second request still in flight is `409 x402_in_progress`. The ledger row has reason `topup_x402`, the tx hash in `ref`, plus `network` and `amount_usd_atomic`. If crediting fails after the payment settled, the answer is `502 topup_grant_pending` with `retry_after_seconds`; send the same request again and the payment is credited exactly once.

If `SATSGATE_TREASURY_EVM_ADDRESS` is unset, empty, or not a 20-byte address, this route answers `400 x402_topup_disabled` and Lightning top-up is unchanged. The process still boots. The SDK method is `topup_usdc`. `scripts/x402_topup_example.py` is retired.

| Variable | Default | Meaning |
| --- | --- | --- |
| `SATSGATE_TREASURY_EVM_ADDRESS` | unset | Satsgate's own Base payTo for USDC top-ups. Unset or invalid turns this rail off. Not used for merchant route payments. |

Startup adds columns. It does not add a table. Copy `satsgate.sqlite3` before restart if you want a rollback point. Restart the core image. The gate does not change. Leave the facilitator at `https://x402.org/facilitator`. Do not run a Satsgate facilitator.

## No-code proxy

`satsgate-proxy` (in [`proxy/`](../proxy/README.md)) sits in front of an HTTP API you already run. The default `mode: paywall` is unchanged: buyers talk to the proxy, the proxy calls this core with the project key (`sgp_`), or a restricted key (`sgr_`) in an old installation, and the origin checks an HMAC. `mode: receipt` does not call core and does not need a project key. The buyer pays the hosted gate, then calls the proxy with `Satsgate-Receipt`. The proxy checks the receipt and forwards a 2xx to the origin with the same HMAC.

An unpaid request is **402** with `WWW-Authenticate: L402 macaroon="...", invoice="..."` (macaroon before invoice, standard base64), which lnget and Alby `fetch402` already parse. The JSON body carries `amount_sats`, `payment_hash`, `invoice_expires_at`, and a hint for wallets that do not return a preimage. A route with `x402: true` adds `PAYMENT-REQUIRED` on that same 402. `Authorization: L402 <macaroon>:<preimage>` confirms the payment. `Authorization: L402 <macaroon>` polls status. The unlock fee is debited after the origin returns 2xx. Pending stays on that invoice (`402 payment_pending`, `Retry-After`). A used, expired, or wrong-route token is a fresh 402, not 401.

`GET /healthz` on the proxy returns `{"ok": true, "component": "satsgate-proxy", "version": "<proxy version>"}`. It is not forwarded to your API. `GET /health` on core returns the core version. In `mode: paywall` the proxy confirms payment, calls the origin, and debits only after a 2xx, on Lightning and on x402. A failed origin reports no debit. The same `PAYMENT-SIGNATURE` can be retried after that failure. Set `x402: true` on a route, and `server.public_base` to the URL buyers pay, to offer USDC as well. `x402: true` without `x402_mode` is test (Base Sepolia). `x402_mode: live` is Base (on by default on api.satsgate.org; a self-hosted core needs `SATSGATE_X402_CDP=1`, see [self-hosting](self-hosting.md)). Try on Base Sepolia with your agent first, then switch the site to live. Startup logs `key fp` and a SHA-256 fingerprint of the project key (`sgp_`), or a restricted key (`sgr_`) in an old installation, not any part of the key. An x402 settle through this proxy records that key's id on the ledger debit. The proxy does not sell prepaid balance. Top up on the core, with Lightning or with `POST /v1/topup/usdc`.

Config is YAML: upstream base URL, routes (`per_request`, `uses:N`, `pass:<seconds>`, scope `route` or `site`), free paths, body limits, and an origin secret from the environment. `pricing.sats_per_credit` in an old file is ignored. Cheap calls should be bundles or passes.

The proxy sends `X-Satsgate-Buyer-Ip` when it has a real buyer address. Hosted `https://api.satsgate.org` uses that header only if the proxy's egress IP is in `SATSGATE_TRUSTED_PROXIES` and the edge does not strip it. Otherwise per-buyer limits do not apply and the per-client caps still do.

The proxy signs `X-Satsgate-Signature: t=<unix>, v1=<hmac-sha256>` over `{unix}|{METHOD}|{raw path and query}|{payment_hash}` on the request to the origin. Snippets for FastAPI, Express, nginx, and a Caddy network gate are in `proxy/snippets/`. The unlock fee and the use are taken only after that response is 2xx. For USDC, settle runs after that 2xx. If the origin fails, nothing is taken, and the buyer retries the same macaroon or signature. Lightning sats already reached the merchant when the invoice was paid. Any remedy for that failed origin is between the buyer and the merchant. Satsgate does not refund buyers.

```bash
export SATSGATE_API_KEY='sgp_...'
export SATSGATE_ORIGIN_SECRET="$(openssl rand -hex 32)"
see CONTRIBUTING.md to build the proxy from a checkout
```

Full steps, the signature, and a mainnet checklist are in [`proxy/README.md`](../proxy/README.md).

## Buyer MCP

`satsgate-mcp` (version 0.15.2, in [`mcp/`](https://github.com/Mike-io-hash/satsgate/blob/main/mcp/README.md)) is a separate process an agent runs over stdio. Works with core 0.20.3 or later. It is a client. It does not change the core.

`discover` and `quote` request a URL and read the 402. Lightning still returns the price in sats, `max_uses`, `access_seconds`, and expiry. An x402 offer adds the `PAYMENT-REQUIRED` accepts: network, asset, atomic amount, human USDC, `payTo`, resource, scheme, and expiry. The amount is whatever the 402 locked. This process does not recompute it. `pay_and_fetch` with mode `human` returns the invoice and a QR when Lightning is offered, including when x402 is on the same 402. With no Lightning wallet connected, a person can pay that invoice from a phone and the agent continues through `check_payment`. Mode `nwc` pays Lightning from `SATSGATE_MCP_NWC_URI` in the environment, never from a tool argument, and only inside `SATSGATE_MCP_MAX_PAYMENT_SATS` and `SATSGATE_MCP_DAILY_MAX_SATS`. USDC uses a separate pair, `SATSGATE_MCP_MAX_PAYMENT_USD` and `SATSGATE_MCP_DAILY_MAX_USD`. Both must be set before a `PAYMENT-SIGNATURE` is forwarded. This process holds no buyer key and does not sign. The agent retries `pay_and_fetch` with `payment_signature` from an external wallet. A token with uses or time left is reused. `token_used_up` comes back as a new quote unless `SATSGATE_MCP_AUTO_PAY` is on and the new invoice is inside the budget.

An optional `sgr_` key enables read-only `challenge_status` and `credits_balance`. The key cannot top up or change the payee. Nothing in the x402 path asks for an account key. `list_sites` reads `GET /v1/sites` on the core URL: approved, listed sites, each with a gate URL and route prices. A USD-only route is included, with `price_currency` and `price_usd_atomic`. Set `SATSGATE_MCP_REGISTRY` to a JSON file or another URL only when that directory should be replaced.

`GET /health` on core returns the core version. The MCP package is 0.15.2. Works with core 0.20.3 or later and gate 0.15.2 or later. It still cannot top up. Buying prepaid balance with USDC is `POST /v1/topup/usdc` on the core with the account key or a machine key, not an MCP tool. While `SATSGATE_X402_CDP` is on, that top-up is Base mainnet USDC only. While it is off, it stays on Base Sepolia.

```bash
pip install -U satsgate-mcp
satsgate-mcp-pay https://your-proxy.example/blog/post
```

That command shows a QR and polls. It does not set a wallet. NWC and the mainnet lnget / fetch402 steps are in [`mcp/README.md`](../mcp/README.md).

## Pay from any wallet, then poll

When the payee's LNURL provider returns a LUD-21 `verify` URL (Alby does):

1. `POST /v1/topup/lightning` with `{"sats": 1000}` and read `invoice`, `macaroon`, and `payment_hash` from the 402.
2. Pay that invoice in any Lightning wallet. You do not need the preimage.
3. Poll `GET /v1/topup/status/{payment_hash}` with `Authorization: L402 <macaroon>` until `settled` is true.
4. Save `api_key` from that response. A later poll succeeds but does not show the key again.

The Python SDK helpers are `SatsgateClient.poll_topup` and `SatsgateClient.poll_paywall`. If the provider did not send `verify`, the status call returns `preimage_required` and the `L402 <macaroon>:<preimage>` flow is still the way to finish.

The top-up macaroon stays valid until the invoice's `expires_at`, plus a grace period (default 1 hour) so a buyer can finish polling after paying near the end of the invoice, and never longer than 48 hours. A buyer can pay at any point while the invoice itself is still valid. `SATSGATE_TOKEN_TTL_SECONDS` does not apply to top-ups. A top-up token minted before 0.4.1, whose caveat expires after 10 minutes, is still accepted inside that same window when the pending row is unpaid, as long as the caller presents that macaroon and a preimage or a settled LUD-21 check. Past the window the response is `invoice expired` and nothing is credited.

Paywall challenges use the same shape of window (`SATSGATE_PAYWALL_CLAIM_GRACE_SECONDS`, `SATSGATE_PAYWALL_TOKEN_TTL_CAP_SECONDS`, same defaults). A buyer can pay the paywall invoice at any point while that invoice is payable, then the merchant can unlock until `claim_until`. A paywall token minted before 0.4.2, whose caveat expires after 10 minutes, is still accepted inside that window when the caller presents the macaroon and a preimage or a settled LUD-21 check. `SATSGATE_TOKEN_TTL_SECONDS` is only the minimum invoice lifetime (and the dev-ticket macaroon TTL). Dev-ticket macaroons still use that TTL.

## L402 client compatibility

Challenges use `WWW-Authenticate: L402 macaroon="<standard base64>", invoice="<bolt11>"`. `Authorization` accepts `L402` and the legacy `LSAT` prefix, in the form `<macaroon>:<64-hex-preimage>`.

| Client | What it does with the challenge | Status |
| --- | --- | --- |
| lnget (Lightning Labs) | Parses the header, unmarshals a real macaroon, reads the payment hash from the L402 v0 identifier, pays, retries with `L402 <macaroon>:<preimage>` | Works. The macaroon is libmacaroons V2, standard base64 (Aperture's credential grammar is `[A-Za-z0-9+/=]+`, not url-safe). |
| Alby `fetch402` (`@getalby/lightning-tools`) | Treats the macaroon as an opaque string, pays, retries with `L402 <token>:<preimage>` | Works. The macaroon is re-rolled if its base64 would contain the substrings `L402` or `LSAT`, which that parser strips from the whole header. |
| Aperture as a verifying proxy | Expects its own service and capability caveats | Does not accept satsgate tokens. Our caveats are the v2 bindings (`v`, `kid`, `purpose`, `cid`, `ph`, `res`, `amt`, `payee_h`, `inv_h`, `exp`), not Aperture's. |

Tokens issued before 0.4.0 were signed JSON in url-safe base64. This server still verifies those. lnget cannot unmarshal them. A top-up or paywall token whose `exp` has passed still completes while its stored invoice window is open. Dev tickets do not.

## Scripts

- `python client_mock_demo.py` (mock L402 demo)
- `node client_nwc_demo.mjs` (pays `/v1/tickets` using NWC)
- `POST /v1/topup/lightning` with `{"sats": 1000}` (top up prepaid balance via Lightning)
- `node client_paywall_credit_demo.mjs <resource> <amount_sats>` (challenge + pay + verify; spends 1 payment verification)

## Machines, installations, and link codes

Satsgate never connects to a machine. Machines always connect out. A machine on a private network, or with inbound ports closed, works the same way: it requests a link code, polls, and later reads its stored configuration. `service_url` is stored as data and is never fetched. Link endpoints never return the account key `sg_`.

A machine key (`sgm_`) can do the same account calls as the account key, except `POST /v1/client/api-key/rotate`, which returns `403 insufficient_scope`. An installation key is an `sgp_` bound to one installation. It charges like any other project key.

Errors use `{"ok": false, "error", "detail", "fix"}`. Timestamps are Unix seconds UTC.

### Register a machine

`POST /v1/machines/register` with the account key or a machine key.

```json
{"machine_ref": "nb-7f3a9c2e1b0d4e6f", "name": "notebook", "issue_key": true, "installations": [{"project": "freight-api", "config": {"schema": 1, "mode": "proxy", "kind": "api", "service_url": "http://127.0.0.1:8001", "usdc": "off", "routes": [{"path": "/rates", "price_sats": 20}], "default_price_sats": 20, "detection": "ok"}}]}
```

Idempotent on `machine_ref`. A new machine returns `201` and `machine_key` once. An existing active machine returns `200` and `created: false`. Unknown projects are listed in `skipped` with `reason: "project_not_found"`. Stored configuration is never overwritten, and prices are never changed. A removed machine returns `409 machine_removed` with detail `This machine was removed from the account. Link it again with a new link code.`

An installation created by register has no installation key until the client calls `POST /v1/installations` with `reissue_key: true`.

### List, read, rename, remove

- `GET /v1/machines` lists active machines, oldest first, and `pending_links` for codes this account previewed.
- `GET /v1/machines/{id}` returns the machine and its installations. Example id from a notebook named `notebook`.
- `PATCH /v1/machines/{id}` with `{"name": "srv-fletes"}`.
- `DELETE /v1/machines/{id}` removes access. Installation keys stay valid. Response: `{"ok": true, "removed": true, "machine": "notebook", "installations_kept": 1}`.

### Rotate a machine key

- `POST /v1/machines/self/rotate-key` with the machine key replaces only that key.
- `POST /v1/machines/{id}/rotate-key` with the account key or a machine key issues one new key for that machine.

### Link a new machine

`POST /v1/machine-links` needs no API key. Body: `{"poll_token_hash": "<64 lowercase hex>", "suggested_name": "notebook"}`. The response includes `code` such as `K7P-4QD` and `approve_at`: `On a machine that already has your account, open the Satsgate Dashboard and choose m) machines, then a) approve.`

- `POST /v1/machine-links/poll` with `{"code": "K7P-4QD", "poll_token": "..."}`. After approval the first successful poll returns `machine_key` once. The same poll token may retrieve it again for 300 seconds.
- `POST /v1/machine-links/preview` with the account key or a machine key and `{"code": "K7P-4QD"}`.
- `POST /v1/machine-links/approve` with `{"code": "K7P-4QD", "name": "notebook"}`. Creates the machine. Never returns a machine key or the account key.
- `POST /v1/machine-links/deny` with `{"code": "K7P-4QD"}` after this account previewed the code.

Expired: `410 link_code_expired`, detail `That code expired. Run init again on that machine to get a new one.` Unknown, cancelled, approved, or delivered: `404 link_code_not_found`, detail `No machine is waiting with that code. Check the code shown on the new machine.`

### Installations

- `POST /v1/installations` with `{"project": "freight-api", "machine_id": 1}`. With a machine key, `machine_id` defaults to that machine. With the account key, `machine_id` is required (`400 machine_required`). A second machine gets its own `sgp_` key. Existing keys stay valid.
- `GET /v1/installations?project=freight-api&machine_id=1`
- `GET /v1/installation` with the installation key.
- `POST /v1/installations/self/attach` with `{"machine_id": 2}` after the current machine was removed.
- `POST /v1/installations/{id}/rotate-key` replaces only that installation's keys.

### Configuration

Document schema 1, at most 64 KiB:

```json
{"schema": 1, "mode": "proxy", "kind": "api", "service_url": "http://127.0.0.1:8001", "usdc": "off", "routes": [{"path": "/rates", "price_sats": 20}], "default_price_sats": 20, "detection": "ok"}
```

Optional public_url (http:// or https:// origin with no path, query, or fragment; at most 2048 characters) sets server.public_base on proxy installations; omitting it on `PUT` keeps the stored value.

- `GET /v1/installations/{id}/config?since_revision=3` returns `changed: false` when the revision matches. An installation key may pass applied_revision, sync_warning, and redetect_done=1.
- `PUT /v1/installations/{id}/config` with `{"config": {...}, "base_revision": 3, "summary": "20 sats on /rates"}`. The last saved change wins. An older `base_revision` still saves and returns `overwrote_newer: true`. With if_revision_matches: true, a changed revision returns 409 revision_conflict instead of overwriting.
- `POST /v1/installations/{id}/redetect` stores a redetect request. The installation sees it on the next config read.
- `GET /v1/installations/{id}/changes` returns recent changes, newest first, for a line such as `Last change: 20 sats on /rates · 23 Dec 00:30 · from notebook`.

Seller-side geoblock applies to registering a machine, requesting or approving a link, rotating a machine key, and creating an installation. Reads are not geoblocked. A suspended account or an account with a flagged payee cannot add machines or installations.

`SATSGATE_MACHINES_MAX_PER_ACCOUNT` defaults to 50. `SATSGATE_INSTALLATIONS_MAX_PER_MACHINE` defaults to 20. `SATSGATE_MACHINE_LINK_TTL_SECONDS` defaults to 900. `SATSGATE_MACHINE_LINK_MAX_PENDING_PER_IP` defaults to 10.

## SDK (Python)

- `sdk/python` (package `satsgate-sdk`)
  - install locally: `pip install -U satsgate-sdk`
  - FastAPI examples:
    - Minimal: `sdk/python/examples/fastapi_demo/main.py`
    - Reference integration: `sdk/python/examples/fastapi_reference/`

