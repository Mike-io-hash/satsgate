# Referral program

Prepaid service credit for accounts that share Satsgate. It is off unless `SATSGATE_REFERRALS=1`. With the switch off, no response changes.

Referral credit is prepaid service credit issued by Satsgate. It is not money. It is not redeemable, not transferable, and it does not expire. It only pays service fees. It is not a top-up and it does not pay the top-up bonus.

The terms that describe the program are version 2026-12-10: [https://satsgate.org/terms#referral-program](https://satsgate.org/terms#referral-program).

## Codes

Every account receives one public code, `ref-` plus 6 Crockford base32 characters (no I, L, O, or U). The code is created at signup, or on the first read of `GET /v1/client`, `GET /v1/balance`, `GET /v1/client/referral`, or a challenge that returns `powered_by`. It is never regenerated.

The link is `SATSGATE_REFERRAL_LINK_BASE` plus `?ref=` and the code. The default base is `https://satsgate.org/`. The install command is `uvx satsgate@latest init --ref <code>` (`install`). There is also `install_pip`: `pip install -U satsgate && python -m satsgate init --ref <code>` (if `python` is not found, use `python3` on macOS and Linux, or `py` on Windows).

## Who can be referred

An account created on or after 2026-12-10 can add one code, before its first paid top-up and within 180 days of being created. An older account can refer other accounts. It cannot be referred.

A paid top-up is a settled Lightning top-up, or USDC on Base mainnet (`eip155:8453`). A testnet top-up does not lock the account, does not pay credit, and does not count.

## Adding a code

`POST /v1/accounts` accepts an optional `referral_code`. Any other field is still rejected. The field never causes a 4xx:

| What was sent | `referral` in the 201 body |
| --- | --- |
| Field absent | The field is omitted. The body matches an account opened without it. |
| Program off | `{"status": "disabled"}` |
| A code that exists | `{"status": "attached"}` |
| Anything else | `{"status": "not_found", "fix": "uvx satsgate referral --use <code>"}` |

`PUT /v1/client/referral` with `{"code": "ref-……"}` uses the account key or a machine key. A restricted key gets `insufficient_scope`. Checks run in this order:

| `error` | HTTP | `detail` | `fix` |
| --- | --- | --- | --- |
| `referrals_disabled` | 404 | The referral program is not enabled on this Satsgate server. | `uvx satsgate status` |
| `referral_account_predates_program` | 409 | This account was created before the referral program started on 2026-12-10, so it cannot be referred. It can still refer other accounts. | `uvx satsgate referral` |
| `referral_already_set` | 409 | This account already has a referral code. An account can have one. | `uvx satsgate referral` |
| `referral_locked` | 409 | This account already made a paid top-up, so a referral code can no longer be added. | `uvx satsgate referral` |
| `referral_window_closed` | 409 | Referral codes can be added only in the first 180 days after an account is created. | `uvx satsgate referral` |
| `referral_not_found` | 404 | Referral code ref-XXXXXX was not found. Check the code and run the command again. The code is echoed only when it matches the code format. Otherwise: Referral code was not found. Check the code and run the command again. | `uvx satsgate referral --use <code>` |
| `referral_self` | 409 | You cannot use your own referral code, or one from an account that uses the same payout address. | `uvx satsgate referral --use <code>` |

Sending the same code again returns 200 with the same success body. Success is `{"ok": true, "referred_by_status": "attached", "first_topup_before": "YYYY-MM-DD"}`. `first_topup_before` is the UTC date when the 180-day window closes.

## The credit

When the referred account makes its first paid top-up within 180 days of being created, Satsgate adds referral credit to both accounts: each side gets the top-up amount, up to 10,000 sats. The bonus on that top-up is unchanged. Referral credit is a separate ledger row with reason `referral_credit`. It does not start another reward.

The referred account's share does not depend on the referring account. A share is `pending` until the account qualifies, `rewarded` when the credit is added, `expired` when the window passed first, or `denied` when it will not be added. A `reason` explains any status other than `rewarded`.

Both sides are `denied` when the referred account's payout address is used by another account (`payee_shared`), the two accounts use the same payout address (`self_referral`), the referred account is suspended or its payout address is flagged (`account_restricted`), or the top-up is after the 180-day window (`window_closed`).

The referred share is `rewarded` when that account has accepted terms 2026-12-10 or later and has a payout address. Otherwise it is `pending` with `referred_needs_terms` or `referred_needs_payout`, and it expires 180 days after the top-up.

The referring share is `rewarded` when that account has accepted terms 2026-12-10 or later, has at least one paid live unlock, has an accepted payout address (a Lightning Address, or a signed EVM address), is not suspended or flagged, and has fewer than 20 rewarded shares in the last 365 days. Otherwise it is `pending` with `referrer_needs_terms` or `referrer_not_eligible` until 180 days after the top-up, or `denied` with `referrer_limit` or `account_restricted`.

If adding a share would pass `SATSGATE_REFERRAL_MONTHLY_CAP_SATS` for the UTC month (both shares count), that share stays `pending` with `monthly_cap`. It does not expire. Later months add those shares in order of the top-up.

A sweep runs in the core when the program is on. It does not use the email sender. It finds a first paid top-up the request path missed, retries pending shares, and marks a share `expired` when its window has passed.

## What an account reads

`GET /v1/client` and `GET /v1/balance` add `referral` only when the program is on:

`code`, `link`, `install`, `install_pip`, `referred_by_status` (`null`, or `attached` before the first paid top-up, then `pending`, `rewarded`, `expired`, or `denied`), `rewards_count`, `rewarded_msat`.

`GET /v1/client/referral` (account key or machine key) returns the code, the link, the install command, `eligible_to_refer`, and `eligible_reason` when that is false (`needs_terms`, `needs_paid_live_unlock`, `needs_payout_address`, `account_restricted`, `limit_reached`). `referred` lists up to 100 accounts, newest first, plus `referred_total`. An entry never contains an id, an address, an email, or a name. Before the top-up the status is `waiting_first_topup`. After it, the status is the referring share: `pending`, `rewarded`, `expired`, or `denied`, with `reason` when it is not `rewarded`. `since` is the attach date. `at` and `rewarded_msat` are present when the share was rewarded. An account referred more than 180 days ago with no top-up is `expired` with `window_closed`. Also `rewards_last_365_days` and `terms_url`.

`GET /v1/plans` adds `referral_program` only when the program is on: the reward text, `reward_max_sats` 10000, `window_days` 180, `max_rewards_per_365_days` 20, `terms_version`, and `terms_url`.

`GET /.well-known/satsgate.json` lists `GET /v1/client/referral` only when the program is on.

## `powered_by`

A challenge includes `powered_by` last, and only once, when the program is on, the account is not suspended or flagged, and the caller asked for it. `POST /v1/paywall/challenge` asks with the header `X-Satsgate-Powered-By: 1`. The hosted gate always asks. Without the header the body is unchanged. The block is the name Satsgate, the seller's link, and the install command: `install`, then `install_pip` (core 0.21.2 and later). It does not mention the credit. It does not change `WWW-Authenticate`, `PAYMENT-REQUIRED`, or any Lightning or USDC field.

## Notices

Each rewarded share emails a confirmed address only, through the existing outbox. The subject is `Referral credit added to your Satsgate balance`. The message names the amount and the balance. It does not name the other account. The webhook `referral.rewarded` sends `{"role": "referred" or "referrer", "msat": <int>, "balance_msat": <int>}`.

## Taking part in the program

Charging still works for an account that accepted terms `SATSGATE_TERMS_MIN_VERSION` or a later version. Joining the program needs an acceptance of 2026-12-10 or later. `GET /v1/client` reports `terms_current_version`, `terms_current_accepted`, and `referral_needs_terms` only when the minimum version is set.

## Settings

| Variable | Default |
| --- | --- |
| `SATSGATE_REFERRALS` | `0` |
| `SATSGATE_REFERRAL_MONTHLY_CAP_SATS` | `2000000` |
| `SATSGATE_REFERRAL_LINK_BASE` | `https://satsgate.org/` |
| `SATSGATE_TERMS_MIN_VERSION` | empty |

`SATSGATE_REFERRALS=1` refuses to start unless `SATSGATE_TERMS_VERSION` is 2026-12-10 or later.

## CLI

`satsgate init --ref <code>` sends the code when the account is new. A code that is not found does not stop setup. `init` prints the account's link at the end when the API returned one, and `init --json` adds a `referral` object after `terms` (`code`, `link`, `install`, `referred_by`). `referred_by` is null when `--ref` was not passed. On an API older than 0.21.0, and with no `--ref`, `referral` is null and the rest of the JSON is unchanged.

`satsgate referral` prints the link, the install command, and the referred accounts. `satsgate referral --use <code>` adds a code. `--json` prints one object: `schema_version`, `exit_code`, then the API body. An API older than 0.21.0 answers as `referrals_disabled`.

`satsgate status --accept-terms` records the current terms version when an earlier version still counts. `init --accept-terms` and `try --accept-terms` still accept only when the account has accepted nothing. Nothing is accepted without the flag.

## Proxy and protect

`satsgate-proxy` 0.21.0 asks for `powered_by` on the challenge call. It is on unless `satsgate-proxy.yaml` (or `SATSGATE_PROXY_YAML`) sets `powered_by: false`, or `protect(app, powered_by=False)`. With it off, or with an API older than 0.21.0, the 402 and the MCP notice match 0.20.1. Receipt mode is unchanged. The SDK used by itself does not ask for the block.

If `python` is not found, use `python3` on macOS and Linux, or `py` on Windows.
