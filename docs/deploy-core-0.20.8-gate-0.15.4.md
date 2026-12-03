# Deploy core 0.20.8 and gate 0.15.4

This note is for a later deploy. It is not an authorization to deploy. Do not run it from this pull request. The maintainer runs it only after a separate deploy approval. Nothing is published. Do not change `SATSGATE_SITES_AUTO_APPROVE` or `SATSGATE_TERMS_VERSION`. The Lightning node is not restarted. The reference account is read-only; its balance must not change.

Core and the hosted gate are rebuilt and replaced together. A new gate with the previous core answers 404 for a prefix wildcard, because that core looks up the path exactly. A previous gate with the new core answers 404 for a prefix wildcard, because that gate looks up the path exactly. Neither mix charges the wrong path.

## Preconditions

- `main` includes this pull request and CI is green.
- A separate deploy approval has been given.
- The Lightning node is not restarted, and the reference account stays read-only.
- Nothing is published. No tag, no package index, no image registry.
- The Caddy container and `demo-seller` are not rebuilt.

## Steps

0. **Read-only counts.** Before anything changes, run the two counts below. Record the numbers only. Do not print slugs. If the count of stored routes that contain `*` is not zero, stop and ask the maintainer.

   ```sql
   SELECT COUNT(*) AS star_routes
   FROM site_routes
   WHERE instr(path_pattern, '*') > 0;

   SELECT COUNT(*) AS sites_over_20
   FROM (
     SELECT site_id
     FROM site_routes
     GROUP BY site_id
     HAVING COUNT(*) > 20
   );
   ```

   Check whether the server env file sets `SATSGATE_SITES_MAX_ROUTES`. Report only `set` or `unset`. Do not print the line and do not print the file. If it is set, stop and ask the maintainer. A stored `20` would leave the new default unused.

1. **Backup.** Copy the sqlite file, the Caddyfile, and the compose file to `/opt/satsgate/backups` as `pre-0.20.8_<UTC stamp>`. Tag the running core image `satsgate-satsgate:pre-0.20.8` and the running gate image `satsgate-gate:pre-0.15.4`. Keep the older tags.

2. **Checkout.** Fast-forward the server checkout to the merged main. The compose diff for this release is the `SATSGATE_SITES_MAX_ROUTES` default, from `:-20` to `:-200`, and nothing else in that file. Confirm with `git diff --stat <old> <new> -- Caddyfile docker-compose.yml Dockerfile requirements.txt gate/Dockerfile gate/requirements.txt`. If Caddyfile, a Dockerfile, or a requirements file changed, stop: this note does not cover it. If `docker-compose.yml` changed by more than that one default, stop.

3. **Core and gate together.** Rebuild and replace both containers in one step (`docker compose build satsgate gate`, then `docker compose up -d --no-deps satsgate gate`). Expect a few seconds of cut on the API host and on the gate host. Do not leave one of them on the previous image.

   The Caddy container is not rebuilt or recreated. The Lightning node is not restarted. There is no schema change and no migration.

4. **Smoke, no real money.**
   - Health reports core 0.20.8 and gate 0.15.4.
   - An existing exact route on a test site answers 402 with the same price as before. Do not pay it.
   - On a throwaway site, add `/api/*` and request `/api/x`. The 402 uses the wildcard price and the resource names `/api/x`. Request an exact route on that site and confirm the exact price. Do not pay either invoice.

5. **Rollback.** Retag `pre-0.20.8` and `pre-0.15.4` as the running images and run `docker compose up -d --no-deps satsgate gate`. Stored wildcard rows stay in the database and match only the literal pattern again, so only a request for `/api/*` itself is charged. Delete those rows only with the maintainer's approval. Restore the database only if no payment entered after the backup.
