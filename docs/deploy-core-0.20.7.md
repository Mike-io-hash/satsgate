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

0. **Read-only count.** Before anything changes, count (a number, no slugs, no emails, no addresses) the sites that have `rail_x402 = 0`, a stored `x402_mode`, and an owner with a verified USDC address. Those could have been switched off by an address change before 0.20.7. They carry no `x402_paused_at` mark, so the page will not offer to turn them back on. If the count is not zero, stop and ask the maintainer before continuing.

   ```sql
   SELECT COUNT(*)
   FROM sites AS s
   JOIN clients AS c ON c.id = s.client_id
   WHERE s.rail_x402 = 0
     AND s.x402_mode IN ('test', 'live')
     AND c.payee_evm_address IS NOT NULL
     AND c.payee_evm_verified_at IS NOT NULL;
   ```

1. **Backup.** Copy the sqlite file, the Caddyfile, and the compose file to `/opt/satsgate/backups` as `pre-0.20.7_<UTC stamp>`. Tag the running core image `satsgate-satsgate:pre-0.20.7`. Keep the older tags. Also archive the current `web/connect/dist` as `connect-dist.pre-0.18.0_<UTC stamp>.tar.gz`.

2. **Checkout.** Fast-forward the server checkout to the merged main. Confirm with `git diff --stat <old> <new> -- Caddyfile docker-compose.yml Dockerfile requirements.txt gate/Dockerfile gate/requirements.txt` that none of them changed. If one did, stop: this note does not cover it. Read `git diff --stat <old> <new> -- web/connect` to confirm what changed in the page. Run `scripts/build_terms.py --check`.

3. **Core.** Rebuild and replace only the core container (`docker compose build satsgate`, then `docker compose up -d --no-deps satsgate`). Expect a few seconds of cut on the API host. The gate and `demo-seller` are not rebuilt or recreated.

   The Caddy container is not rebuilt or recreated. The Lightning node is not restarted.

   Startup adds `sites.x402_paused_at` when the column is missing. The add is idempotent. There is no backfill. Existing rows stay as they are, with the new column empty.

4. **Connect page.** Build `web/connect` with `./build.sh` (it runs in `node:22-alpine`; the server needs no Node) and copy the result with rsync INTO the existing `web/connect/dist` directory. Do not rename or replace the directory: the Caddy bind mount would break. Caddy is not restarted.

5. **Smoke, no real money.**
   - Health reports core 0.20.7. Gate health stays 0.15.3.
   - `/openapi.json` has `info.version` 0.20.7. `/docs` is 200.
   - `/connect/` answers 200 with the new bundle and the same security headers as before. With a throwaway account and a one-time link (do not print the link), `GET /v1/connect/evm` returns `usdc_sites_on` and `usdc_sites_paused`. Do not sign anything.
   - A test-mode x402 route answers 402. `maxTimeoutSeconds` in `PAYMENT-REQUIRED` is at most the offer window minus 10. A second 402 for the same buyer, while the offer is still inside the reuse window, keeps the same `offer_id` and advertises a smaller `maxTimeoutSeconds`. Do not pay it.
   - The reference account balance is unchanged. Watchdogs are ok.

6. **Rollback.** Retag `pre-0.20.7` as the running image and run `docker compose up -d --no-deps satsgate`. The new column can stay; the previous core does not read it. Copy the archived `dist` back with rsync (same rule: into the directory, no rename). Restore the database only if no payment entered after the backup.
