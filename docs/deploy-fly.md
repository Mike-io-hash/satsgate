# Deploy the Satsgate proxy on Fly.io

1. `uvx satsgate init --target fly --upstream https://api.example.com`
2. Run the three commands it prints, from the same folder:
   fly launch --copy-config --no-deploy --yes --ha=false --name <app>
   grep -E '^SATSGATE_(API_KEY|ORIGIN_SECRET)=' .env | fly secrets import --stage
   fly deploy --ha=false
3. Check it: `curl -i https://<app>.fly.dev/<your priced route>` should answer 402.

What the template sets: one small machine (256 MB) that stays on, `force_https`, a `/healthz` check, and the proxy image at the exact version `init` came with. `fly deploy --ha=false` keeps one machine; drop the flag if you want two.

Your API receives Fly's headers, including `Fly-Client-IP`.

## If `fly launch` says your account is marked as high risk

Fly asks you to verify a new account before it creates apps:

    Your account has been marked as high risk. Please go to https://fly.io/high-risk-unlock to verify your account.

Open that page, sign in and finish the steps (Fly may ask for a card). Then run the same `fly launch` command again. Satsgate never sees your Fly account.

## A DNS warning about AAAA records

`fly deploy` may print `DNS verification failed: expected 1 AAAA records`. It is harmless: the app uses a shared IPv4 address and is deployed.

## If the machine stays stopped after deploy

Run the three commands in the order above. If `fly deploy` runs before the secrets are imported, the proxy stops with `environment variable SATSGATE_API_KEY is not set` and Fly stops the machine after repeated restarts. Import the secrets, run `fly deploy --ha=false` again, and if the machine is still `stopped`, run `fly machine start $(fly machine list --quiet)` in the same folder.

## Your API on a Fly private address

`http://<app>.internal:<port>` works only if that API listens on IPv6 (`::`) or on all interfaces: the `.internal` name resolves to IPv6 only. Otherwise use its public https URL.

## Protect the origin

If your API is public, a request that skips the proxy is not charged. In the same folder run `satsgate init --framework fastapi` (or `express`, `nginx`) to copy a check that refuses it, and give your API the `SATSGATE_ORIGIN_SECRET` value from `.env`.

## The app name is taken

Fly app names are global. Run `satsgate init --target fly --app-name <another-name> ...` and the same three commands.
