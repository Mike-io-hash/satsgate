# Deploy core 0.21.1

This note is for a later deploy. It is not an authorization to deploy. Do not run it from this pull request. The maintainer runs it only after a separate deploy approval. The hosted gate stays 0.15.6. No new environment variable.

## What changes

- `referrals.next_check_at` and one partial index. The referral sweep reads only the rows that are due.
- A referral share that first qualifies more than 180 days after the top-up expires, even when the monthly cap is full. Shares already waiting on the cap still do not expire.
- The monthly cap queue is strictly first come, first served.
- `GET /v1/client/referral` adds `referred_counts` and `referrer_rewarded_msat`.

## Steps

1. **Backup.** Copy the sqlite file, the compose file, and the env file as `pre-0.21.1_<UTC stamp>`. Tag the running core image as `pre-0.21.1`. Do not print secrets.
2. **Migration.** Adds the column `referrals.next_check_at` and one index, idempotently. No row is rewritten.
3. **Pages.** On the host: `python3 scripts/build_terms.py` and `python3 scripts/build_terms.py --check`. For the landing, inside the core image (the `satsgate` service has a `CMD` and no `ENTRYPOINT`, so the command override runs):

    ```
    docker run --rm --network none --user "$(id -u):$(id -g)" -v "$PWD:/repo" -w /repo "$(docker compose config --images satsgate)" python scripts/build_landing.py
    docker run --rm --network none --user "$(id -u):$(id -g)" -v "$PWD:/repo" -w /repo "$(docker compose config --images satsgate)" python scripts/build_landing.py --check
    ```

    If a plan variable is ever added to the core's compose passthrough, pass the same `-e` here. This release changes the landing page (new sections, cards and Pricing lines). First keep a copy of the current web/landing/dist next to the step 1 backups. Caddy reads the files on each request and build_landing.py rewrites them in place, so Caddy needs no restart; recreate it only if the checks below still show the old page.
4. **Core.** Rebuild and replace the core only. The env is unchanged; no new variable.
5. **Checks, no payment.**
    - `/health` reports `0.21.1`.
    - `GET /v1/client/referral` of the test account has `referred_counts` and `referrer_rewarded_msat`.
    - The sweep log is silent when idle.
    - The 402 of the usual test site still carries `powered_by`.
    - `GET https://satsgate.org/` returns 200 with the unchanged Content-Security-Policy and `Cache-Control: no-store`; the body contains "Why Satsgate exists", is under 15,000 bytes and has no script.
    - `GET https://satsgate.org/?ref=<the test account's code>` shows the code in two install commands, and `?ref=nope` serves the generic page.
6. **Rollback.** Retag `pre-0.21.1` and recreate the core. The new column and index are ignored by 0.21.0. `SATSGATE_REFERRALS=0` remains the fast switch. Restore the saved web/landing/dist copy; no restart is needed.
