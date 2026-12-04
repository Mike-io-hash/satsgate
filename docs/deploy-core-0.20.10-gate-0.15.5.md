# Deploy core 0.20.10, gate 0.15.5, and the connect page 0.18.2

This note is for a later deploy. It is not an authorization to deploy. Do not run it from this pull request. The maintainer runs it only after a separate deploy approval. Publishing `satsgate-sdk` 0.10.2 and `satsgate-proxy` 0.17.1 needs its own approval and is not part of these steps. The Lightning node is not restarted. The reference account is read-only; its balance must not change.

Core and the hosted gate are replaced together. A new gate with the previous core sends a buyer address on receipts that the previous core ignores, so nothing breaks. A previous gate with the new core does not send the buyer address on receipts, so receipts skip the buyer check until the gate is replaced. Do not leave that mix running.

## Preconditions

- `main` includes this pull request and CI is green.
- A separate deploy approval has been given.
- The server env file already sets `SATSGATE_GEOBLOCK_COUNTRIES`, and the GeoIP database is readable at `SATSGATE_GEOIP_DB`. Report only `set` or `unset`; do not print the file. If either is missing, stop: with the list set and no database, every 402 answers 503.
- The Lightning node is not restarted, and the reference account stays read-only.

## Steps

1. **Backup.** Copy the sqlite file, the Caddyfile, and the compose file to the backups directory as `pre-0.20.10_<UTC stamp>`. Tag the running core image `satsgate-satsgate:pre-0.20.10`, the gate image `satsgate-gate:pre-0.15.5`, and keep the current connect build as `pre-0.18.2`.

2. **Checkout.** Fast-forward the server checkout to the merged main. Expect changes in `Caddyfile` (one `header_up` copy on the API host, one strip on `/v1/connect/*`) and `docker-compose.yml` (`SATSGATE_TOR_EXITS_FILE` and the read-only `./data/tor` volume). No Dockerfile or requirements file changes. If either does, stop.

3. **Tor list first.** Create `data/tor` and run `python3 scripts/tor_exit_update.py data/tor/tor-exits.txt` once. It must print a count above 300. Add a cron entry every 3 hours, for example `17 */3 * * *`, that runs the same command and appends to a log file. The script keeps the previous file on any error.

4. **Core and gate together.** `docker compose build satsgate gate`, then `docker compose up -d --no-deps satsgate gate`. The new table `region_block_events` is created at start. It is additive.

5. **Caddy.** The Caddyfile changed. Recreate the container with `docker compose up -d --no-deps --force-recreate caddy`. A bind-mounted Caddyfile replaced by git has a new inode, so do not reload Caddy in place. Expect a few seconds where the API, the gate, and the apex are cut. Certificates live in named volumes and are not reissued. Either order with step 4 is safe: the previous core ignores the new header, and the previous Caddyfile sends none.

6. **Connect page.** Deploy the connect page 0.18.2 build the same way as 0.18.1.

7. **Smoke, no real money.**
   - Health reports core 0.20.10 and gate 0.15.5.
   - `GET /v1/admin/compliance` shows `geoblock: ok`, `geoip_stale: false`, `tor_exits: ok` with a count above 300, and `region_blocks_24h`.
   - An existing route answers 402 from a clean address with the same price as before. Do not pay it.
   - The reference account reads normally (`GET /v1/client`), with the same balance.

8. **Monitoring.** Alert when `geoblock` is not `ok`, when `geoip_stale` is true, when `tor_exits` is `stale` or `missing`, and when `region_blocked_accounts_24h` is above 0. Any CDN in front of the API and gate hosts stays DNS-only.

9. **Rollback.** Retag the `pre-` images and run `docker compose up -d --no-deps satsgate gate`. Restore the Caddyfile and compose file from the backup and recreate Caddy with `docker compose up -d --no-deps --force-recreate caddy`. Redeploy the connect page `pre-0.18.2` build. The `region_block_events` table can stay; the previous core ignores it. Remove the cron entry. Restore the database only if no payment entered after the backup.
