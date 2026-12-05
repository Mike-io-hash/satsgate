# Deploy terms 2026-12-05, core 0.20.11, and the connect page 0.18.3

This note is for a later deploy. It is not an authorization to deploy. Do not run it from this pull request. The maintainer runs it only after a separate deploy approval. `satsgate` 0.5.2 is published only after this deploy, with its own approval. The gate, `satsgate-proxy`, `satsgate-sdk`, and `satsgate-mcp` are not changed. The Lightning node is not touched. The reference account is read-only; its balance must not change.

## Preconditions

- `main` includes this pull request and CI is green.
- A separate deploy approval has been given, with the two dates below.
- `SATSGATE_TERMS_VERSION` will be `2026-12-05`, the effective date in `docs/hosted-gate-terms.md`. Deploy on 2026-12-05 UTC (from 21:00 on 2026-12-04 in Argentina). If the deploy is on a later day, stop: the effective date, the frozen file name, and the changelog dates must move to the deploy day first, in a separate change.
- `SATSGATE_TERMS_GRACE_UNTIL` is the deploy day plus 14 days or later (`2026-12-19` or later for a deploy on `2026-12-05`).

## Steps

0. **Read-only count.** Count the accounts opened on or after `2026-12-05T00:00:00Z` (a number only). Those count as new and cannot charge until they accept. If the count is not zero, stop and ask the maintainer before continuing.

   ```sql
   SELECT COUNT(*) FROM clients WHERE created_at >= strftime('%s', '2026-12-05');
   ```

1. **Backup.** Copy the sqlite file, the Caddyfile, the compose file, and the env file to the backups directory as `pre-0.20.11_<UTC stamp>`. Copy `web/terms/dist` under the same name. Tag the running core image `satsgate-satsgate:pre-0.20.11` and keep the current connect build as `pre-0.18.3`. Do not print secrets.

2. **Checkout.** Fast-forward the server checkout to the merged main. `docker-compose.yml` does change in this release, and only in the `satsgate` service environment: it adds the `SATSGATE_TERMS_GRACE_UNTIL` passthrough (empty by default), and `SATSGATE_TOR_BLOCK`, `SATSGATE_TOR_EXITS_MAX_AGE_HOURS`, and `SATSGATE_GEOIP_MAX_AGE_DAYS` with their code defaults. Without the grace line the core starts with acceptance not enforced, whatever the env file says. Confirm with `git diff <old> <new> -- docker-compose.yml` that those four lines and their comments are the whole compose change, and with `git diff --stat <old> <new> -- Caddyfile Dockerfile requirements.txt gate` that none of the others changed. If anything else did, stop: this note does not cover it.

3. **Terms page first.** Run `python3 scripts/build_terms.py`, then `python3 scripts/build_terms.py --check`. Recreate Caddy with `docker compose up -d --no-deps --force-recreate caddy`. Do not reload Caddy in place: the bind-mounted dist has new inodes. Expect a few seconds where the API, the gate, and the apex are cut. Confirm:
   - `/terms` is 200, `Cache-Control: no-store`, and shows `Effective date: 2026-12-05.`
   - `/terms/2026-12-05` is 200 with the same text.
   - `/terms/2026-11-27` and `/terms/2026-11-13` are 200 with their previous text.

4. **Env and core.** Add only `SATSGATE_TERMS_VERSION=2026-12-05` (replacing the previous value) and `SATSGATE_TERMS_GRACE_UNTIL=<approved date>` to the server env file. Leave every other line as it is. Before replacing the core, check that the compose file will pass both values on: `docker compose config | grep SATSGATE_TERMS` must show `SATSGATE_TERMS_VERSION` as `2026-12-05` and `SATSGATE_TERMS_GRACE_UNTIL` as the approved date (print only those two lines). If either is missing or empty, stop. Rebuild and replace only the core container: `docker compose build satsgate`, then `docker compose up -d --no-deps satsgate`. The new table `terms_acceptances` is created at start. It is additive. If the core refuses to start, the message names `SATSGATE_TERMS_GRACE_UNTIL`: fix the date and start again, or roll back.

5. **Connect page.** Build `web/connect` with `./build.sh` and copy the result with rsync into the existing `web/connect/dist` directory, the same way as 0.18.2. Do not rename or replace the directory.

6. **Smoke, no real money.**
   - Health reports core 0.20.11.
   - `GET /v1/admin/compliance` shows `terms_version: 2026-12-05`, the approved `terms_grace_until`, `terms_grace_days_left` of 14 or more, and `terms_accounts_pending` equal to the number of accounts.
   - The reference account reads normally (`GET /v1/client`): same balance, `terms_accepted: false`, `terms_can_charge: true`, and `terms_grace_until` set. Do not accept terms for it unless the maintainer asks.
   - An existing route answers 402 from a clean address with the same price as before. Do not pay it.
   - The connect page loads.

7. **Monitoring.** Alert when `terms_grace_until` is null while `terms_version` is set, and when `terms_grace_days_left` is 3 or less while `terms_accounts_pending` is above 0. Same two-run rule as the other checks.

8. **Rollback.** Remove `SATSGATE_TERMS_GRACE_UNTIL` from the env file, set `SATSGATE_TERMS_VERSION` back to `2026-11-27`, retag `satsgate-satsgate:pre-0.20.11`, and run `docker compose up -d --no-deps satsgate`. Restore the previous terms dist and recreate Caddy with `docker compose up -d --no-deps --force-recreate caddy`. Redeploy the connect page `pre-0.18.3` build. The compose passthrough can stay: the previous core ignores the variable. The `terms_acceptances` table can stay; the previous core ignores it. Restore the database only if no payment entered after the backup.
