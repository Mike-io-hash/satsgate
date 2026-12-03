# Deploy core 0.20.7

This note is for a later deploy. It is not an authorization to deploy. Do not run it from this pull request. The maintainer runs it only after a separate deploy approval. Nothing is published. Do not change `SATSGATE_SITES_AUTO_APPROVE` or `SATSGATE_TERMS_VERSION`. The Lightning node is not restarted. The reference account is read-only; its balance must not change.

## Preconditions

- `main` includes this pull request and CI is green.
- A separate deploy approval has been given.
- The server env file is not edited.
- The Lightning node is not restarted, and the reference account stays read-only.
- Nothing is published.
- The gate, the Caddy container, and `demo-seller` are not rebuilt.

## Steps

1. **Backup.** Copy the sqlite file, the Caddyfile, and the compose file to `/opt/satsgate/backups` as `pre-0.20.7_<UTC stamp>`. Tag the running core image `satsgate-satsgate:pre-0.20.7`. Keep the older tags.

2. **Checkout.** Fast-forward the server checkout to the merged main. Confirm with `git diff --stat <old> <new> -- Caddyfile docker-compose.yml Dockerfile requirements.txt gate/Dockerfile gate/requirements.txt` that none of them changed. If one did, stop: this note does not cover it. Run `scripts/build_terms.py --check`.

3. **Core.** Rebuild and replace only the core container (`docker compose build satsgate`, then `docker compose up -d --no-deps satsgate`). Expect a few seconds of cut on the API host. The gate and `demo-seller` are not rebuilt or recreated.

   The Caddy container is not rebuilt or recreated. The Lightning node is not restarted.

   Startup adds `sites.x402_paused_at` when the column is missing. The add is idempotent. There is no backfill. Existing rows stay as they are, with the new column empty.

4. **Smoke, no real money.**
   - Health reports core 0.20.7. Gate health stays 0.15.3.
   - `/openapi.json` has `info.version` 0.20.7. `/docs` is 200.
   - A test-mode x402 route answers 402. `maxTimeoutSeconds` in `PAYMENT-REQUIRED` is at most the offer window minus 10. A second 402 for the same buyer, while the offer is still inside the reuse window, keeps the same `offer_id` and advertises a smaller `maxTimeoutSeconds`. Do not pay it.
   - The reference account balance is unchanged. Watchdogs are ok.

5. **Rollback.** Retag `pre-0.20.7` as the running image and run `docker compose up -d --no-deps satsgate`. The new column can stay; the previous core does not read it. Restore the database only if no payment entered after the backup.
