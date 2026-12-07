# Deploy core 0.20.12

This note is for a later deploy. It is not an authorization to deploy. Do not run it from this pull request. The maintainer runs it only after a separate deploy approval. The gate, the connect page, `satsgate`, `satsgate-proxy`, `satsgate-sdk`, and `satsgate-mcp` do not change.

## What changes

- Errors of the site and route API add `detail` and `fix`. Codes and HTTP statuses are unchanged.
- The low-balance advice and the low and zero balance emails write the balance in sats.
- A Lightning challenge or top-up no longer fails when the fixed bytes of its macaroon spell `L402` or `LSAT`. Tokens minted before the deploy keep working.
- No new environment variable, no compose change, no database migration, no new dependency.

## Steps

1. **Backup.** Copy the sqlite file, the Caddyfile, the compose file, and the env file to the backups directory as `pre-0.20.12_<UTC stamp>`. Tag the running core image `satsgate-satsgate:pre-0.20.12`.
2. **Checkout.** Fast-forward the server checkout to the merged main. The env file does not change. Confirm with `git diff --stat <old> <new> -- docker-compose.yml Caddyfile Dockerfile requirements.txt gate web` that none of those changed. If anything did, stop: this note does not cover it.
3. **Core only.** Rebuild and replace only the core container: `docker compose build satsgate`, then `docker compose up -d --no-deps satsgate`.
   Leave every other container as it is.
4. **Smoke, no real money.**
   - Health reports core 0.20.12.
   - With a test account, `GET /v1/sites/no-such-shop` answers 404 `site_not_found` with `detail` and `fix`.
   - With a test account, a route with path `/*` answers 400 `invalid_path` with `detail` and `fix`.
   - An existing hosted-gate route answers 402 with the same price as before. Do not pay it.
5. **Rollback.** Retag `satsgate-satsgate:pre-0.20.12` and run `docker compose up -d --no-deps satsgate`. No data step is needed.
