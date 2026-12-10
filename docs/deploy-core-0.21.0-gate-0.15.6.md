# Deploy core 0.21.0 and gate 0.15.6

This note is for a later deploy. It is not an authorization to deploy. Do not run it from this pull request. The maintainer runs it only after a separate deploy approval. `satsgate`, `satsgate-proxy`, `satsgate-sdk`, and `satsgate-mcp` do not change.

## What changes

- Referral program and `powered_by` on hosted-gate 402 responses. Both stay off until `SATSGATE_REFERRALS=1`.
- Terms version 2026-12-10, with `SATSGATE_TERMS_MIN_VERSION=2026-12-05` so an account that accepted 2026-12-05 keeps charging.
- Landing page at `https://satsgate.org/`.
- New tables `referral_codes` and `referrals`, and one partial unique index on `ledger`. No existing row is rewritten.

## Steps

1. **Backup.** Copy the sqlite file, the Caddyfile, the compose file, and the env file to the backups directory as `pre-0.21.0_<UTC stamp>`. Tag the running core image `satsgate-satsgate:pre-0.21.0` and the gate image `satsgate-gate:pre-0.15.6`. Do not print secrets.
2. **Date check.** If the deploy happens after **2026-12-10 23:59 UTC**, before merging update `REFERRAL_TERMS_VERSION`, the dated terms copy (`docs/terms/<date>.md` and the effective date), every `2026-12-10` in the public texts and the CHANGELOG to the real deploy date, so the terms never take effect before they are published.
3. **Pages.** Run `python3 scripts/build_terms.py` and `python3 scripts/build_terms.py --check`. Run `python3 scripts/build_landing.py` and `python3 scripts/build_landing.py --check`. Recreate Caddy with `docker compose up -d --no-deps --force-recreate caddy`. The landing must be live before or with the gate `powered_by`.
4. **Core and gate env.** `SATSGATE_REFERRALS=1`, `SATSGATE_TERMS_VERSION=2026-12-10`, `SATSGATE_TERMS_MIN_VERSION=2026-12-05`, `SATSGATE_TERMS_GRACE_UNTIL=2026-12-19` (unchanged). `SATSGATE_TERMS_MIN_VERSION` must stay set until the next terms version. Removing it makes the grace 9 days and the core refuses to start.
5. **Core and gate.** Rebuild and replace the core and the gate. From this deploy, every hosted-gate 402 (including existing sites) carries `powered_by`.
6. **Rollback.** `SATSGATE_REFERRALS=0` is the preferred rollback. It turns the program and `powered_by` off without a code redeploy. Credit already added stays. The landing reverts with the previous Caddyfile. Rolling the core image back to a build before 0.21.0 also requires restoring `SATSGATE_TERMS_VERSION=2026-12-05` and removing `SATSGATE_TERMS_MIN_VERSION`, because that core compares the accepted version with `==`. An acceptance of 2026-12-10 does not count on that core.
7. **Revocation.** Abused credit is removed with the existing admin adjustment, `reason=referral_revoked`, at most the minimum of the referral credit and the current balance. There is no new admin route.
8. **Post-deploy checks, no payment.** Landing generic page, a valid `?ref`, an invalid code, and an injection attempt. `GET /v1/plans` has `referral_program`. A test-account gate 402 has `powered_by`. `GET /v1/client/referral` for the test account. `PUT /v1/client/referral` on the test account returns `referral_account_predates_program`.
