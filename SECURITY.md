# Security Policy

## What verify actually checks

A paywall token is a macaroon. Its caveats are the v2 bindings (`v`, `kid`, `purpose`, `cid`, `ph`, `res`, `amt`, `payee_h`, `inv_h`, `exp`), and the identifier is the L402 v0 payment-hash form. In-flight 0.3.0 tokens, which were an HMAC over that same JSON payload, still verify until they expire. Verification requires all of the following:

- The signature matches the current signing key, or a retired key listed in `SATSGATE_MACAROON_PREVIOUS_KEYS` under its `kid`.
- `cid` is the client id of the API key calling `/v1/paywall/verify`. A token issued for one merchant does not verify for another, so a 1-sat invoice paid to the attacker's own Lightning Address cannot unlock someone else's resource or spend their credits.
- `expected_resource` is present and equals the resource in the token.
- The token's amount, payee hash, and invoice hash match the challenge row satsgate stored when it fetched the invoice.
- Either the caller presents a preimage that hashes to the payment hash, or (only when the stored LUD-21 `verify` URL exists) that URL returns a preimage that hashes to it. The URL is the one saved at invoice time. Callers cannot substitute their own. A response of `settled: true` without that preimage does not credit. If the provider omitted `verify`, the preimage is the only settlement proof. That is expected for Wallet of Satoshi.
- The macaroon is what authorizes a claim. Knowing the payment hash is not enough, a second claim does not credit again, and the new API key is returned only once.

The invoice itself is checked at challenge time (amount, network, description hash, expiry, payment hash). LNURL callbacks are fetched with an SSRF guard: https only, public addresses only, no redirects, 5 second timeout, 64 KiB cap.

A site `origin_url` uses that same address check at registration and again on `POST /v1/sites/{slug}/verify-origin`: https only, no userinfo, and no private, loopback, link-local, CGNAT, or metadata address. DNS answers are checked then. The hosted gate does not connect to the origin and does not read the origin secret. Core signs the receipt with that secret and returns the token. The seller checks it. Changing `origin_url` or rotating the secret clears `origin_verified_at`. The secret is encrypted in sqlite with `SATSGATE_SITE_SECRET_KEY` and is shown to the merchant only when the site is created or the secret is rotated. `/internal/gate/*` requires `SATSGATE_GATE_TOKEN` and, in Compose, a TCP peer of the gate container. Those routes are omitted from the public OpenAPI document, and the public Caddy host answers 404 for `/internal/*` before the request reaches core. The site config returned to the gate does not include `origin_secret`. The gate token cannot approve or disable a site. Unset, the internal routes are 404. The gate does not mount the sqlite file. Receipts, macaroons, preimages, and payment signatures are not logged. The self-hosted proxy in `mode: paywall` still forwards to an origin and still uses the HMAC secret in its own environment. That path is not the hosted gate.

Dev-ticket macaroons expire at `SATSGATE_TOKEN_TTL_SECONDS` (default 600 seconds).

Paywall and top-up macaroons follow the invoice. The payee's Lightning Address invoice (Alby, about 24 hours) outlives the old 10-minute token, and a buyer who pays while the invoice is still payable must still be able to unlock. The paywall claim window is the invoice expiry stored on the challenge (or, for a row written before 0.4.2, the later of that stored value and the BOLT11 expiry), plus `SATSGATE_PAYWALL_CLAIM_GRACE_SECONDS` (default 3600), and at most `SATSGATE_PAYWALL_TOKEN_TTL_CAP_SECONDS` (default 172800) after `created_at`. The top-up window is the same shape with `SATSGATE_TOPUP_CLAIM_GRACE_SECONDS` and `SATSGATE_TOPUP_TOKEN_TTL_CAP_SECONDS`. A macaroon whose signed `exp` has already passed — including a paywall token minted before 0.4.2 and a top-up token minted before 0.4.1 — is accepted only inside its window. The signature, the client, resource, invoice, amount, and payee bindings, and proof of payment are still required. Proof is a 32-byte preimage that hashes to the payment hash, or the stored LUD-21 URL returning a preimage that does. Past the window a first unlock returns `invoice expired` and does not spend credits, even if the provider would report the invoice settled and even if the caveat `exp` is still in the future. `ttl_seconds` on a paywall challenge is the minimum invoice lifetime, not a shorter macaroon. Knowing the payment hash is still not enough to claim.

`valid_until` remains the macaroon `exp` caveat. `cache_until` is a hint to cache a successful verification. Neither field is a content-access grant.

Production startup refuses the default signing secret, secrets shorter than 32 bytes, `SATSGATE_DEV_MODE=1`, and `SATSGATE_WALLET_MODE=mock`. `/health` does not return the database path, the Lightning Address, or the wallet mode.

These checks do not make a malicious Lightning Address provider honest. The provider still chooses the invoice destination. They stop a provider (or a misconfigured payee) from returning an invoice for a different amount, network, or description, and they stop one satsgate client from redeeming another client's token.

## Payout changes and alerts

A payee signature proves that the connected wallet controls the address. It does not prove that the person holding the Satsgate account key is the same person who set it up. Someone who copies the account key (`sg_`) can sign with a wallet of their own, or can change the Lightning address with no signature at all. The defence is an optional alert email. Satsgate mails that address when a USDC or Lightning payout address changes, and when the alert address itself is changed or removed. It also mails that address about a low or zero balance, account key rotation, referral rewards and a disabled webhook. A new address does not start receiving those alerts until the person confirms a one-time link. Until then the previous address still gets them, including a notice that a change was requested.

If you get an alert you did not expect, your account key may have been copied. Rotate it yourself with `POST /v1/client/api-key/rotate` (the steps are in `CUSTOMER_QUICKSTART.md`). The old key stops working immediately. Then write to the support address in the email (or to GitHub Security Advisories, linked below) and the operator will pause your sites. Do not send the API key, a seed phrase, or a private key. Satsgate does not ask for them. A security webhook can receive the same alerts, signed, if you would rather not rely on email alone. Rotating the key does not clear a sanctions block.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, use GitHub Security Advisories:

- Go to: https://github.com/Mike-io-hash/satsgate/security/advisories
- Click **"Report a vulnerability"**

If you are unable to use GitHub Security Advisories, you may open a minimal issue that says
"I have a security report" and we will follow up privately.

## Supported Versions

This project is currently in **beta**. Only the latest `main` branch is supported.

## Disclosure

We aim to acknowledge reports within **72 hours**.
