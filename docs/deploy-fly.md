# Deploy the Satsgate proxy on Fly.io

1. `uvx satsgate init --target fly --upstream https://api.example.com`
2. Run the three commands it prints, from the same folder:
   fly launch --copy-config --no-deploy --yes --ha=false --name <app>
   grep -E '^SATSGATE_(API_KEY|ORIGIN_SECRET)=' .env | fly secrets import --stage
   fly deploy --ha=false
3. Check it: `curl -i https://<app>.fly.dev/<your priced route>` should answer 402.

What the template sets: one small machine (256 MB) that stays on, `force_https`, a `/healthz` check, and the proxy image at the exact version `init` came with. `fly deploy --ha=false` keeps one machine; drop the flag if you want two.

Your API receives Fly's headers, including `Fly-Client-IP`. A request that comes from another app inside Fly shows that app's private address, not a public one.

## If `fly launch` says your account is marked as high risk

Fly asks you to verify a new account before it creates apps:

    Your account has been marked as high risk. Please go to https://fly.io/high-risk-unlock to verify your account.

Open that page, sign in and finish the steps (Fly may ask for a card). Then run the same `fly launch` command again. Satsgate never sees your Fly account.

## A DNS warning about AAAA records

`fly deploy` may print `DNS verification failed: expected 1 AAAA records`. It is harmless: the app uses a shared IPv4 address and is deployed.

## If the machine stays stopped after deploy

Run the three commands in the order above. If `fly deploy` runs before the secrets are imported, the proxy stops with `environment variable SATSGATE_API_KEY is not set` and Fly stops the machine after repeated restarts. Import the secrets, run `fly deploy --ha=false` again, and if the machine is still `stopped`, run `fly machine start $(fly machine list --quiet)` in the same folder.

Wait until `fly machine list` shows `stopped` before `fly machine start`: starting while it shows `stopping` fails with `unable to start machine from current state: 'stopping'`. A stopped machine also starts by itself on the first request, even with `auto_stop_machines = "off"` (about 2 seconds the first time), so a request is a second way to wake it.

## If `fly deploy` waits for minutes on the health check

`fly deploy` waits about 5 minutes for `/healthz` before it gives up with `timeout reached waiting for health checks to pass`. If it printed `The app is not listening on the expected address` first, the listen address in `satsgate-proxy.yaml` is not `127.0.0.1` (for example `localhost`), so the template cannot rewrite it to `0.0.0.0`. Press Ctrl-C, set it back to `127.0.0.1`, and run `fly deploy --ha=false` again. Otherwise run `fly logs --no-tail`: the `satsgate_proxy` line says where the proxy listens, and a `self-check failed` line carries its own fix.

## Your API on a Fly private address

`http://<app>.internal:<port>` works only if that API listens on IPv6 (`::`) or on all interfaces: the `.internal` name resolves to IPv6 only. Otherwise use its public https URL.

## Protect the origin

If your API is public, a request that skips the proxy is not charged. In the same folder run `satsgate init --framework fastapi` (or `express`, `nginx`) to copy a check that refuses it, and give your API the `SATSGATE_ORIGIN_SECRET` value from `.env`.

## The app name is taken

Fly app names are global. Run `satsgate init --target fly --app-name <another-name> ...` and the same three commands.

## Protect or SDK on Fly

With `--mode protect` or `--mode sdk` there is no proxy: your own app charges. Run `satsgate init --target fly --mode protect` (or `sdk`) in your app's folder. If there is no `fly.toml` there, it prints four commands:

    fly launch --no-deploy --yes --ha=false --name <app>
    touch .dockerignore && for p in .env '.env.*' .satsgate/; do grep -qxF -- "$p" .dockerignore || printf '\n%s\n' "$p" >> .dockerignore; done
    grep -E '^SATSGATE_API_KEY=' .env | fly secrets import --stage
    fly deploy --ha=false --depot=false

`fly launch` reads your code and writes a `Dockerfile` and `fly.toml`. It can rewrite `.dockerignore`, so the second command puts `.env`, `.env.*` and `.satsgate/` back: your project key must not be uploaded. `--app-name` picks the name. Fly bills the app to your Fly account, with the size `fly launch` chose.

If a `fly.toml` is already in the folder, `init` prints only the last two commands and does not touch the file. If your app already runs on Fly from somewhere else, skip the first two commands and add `-a <your-app>` to the last two.

Your prices are in `satsgate-prices.json`, inside the image. With the current version and project key (`sgp_`), saved prices apply live in memory. Redeploy with `fly deploy --ha=false --depot=false` only for an older version or a manual file edit.

## Which apps `fly launch` can start by itself

Without your own `Dockerfile`, `fly launch` writes one only for some Python stacks (flyctl 0.5.29):

| Your folder | What `fly launch` writes | What happens |
|---|---|---|
| `fastapi[standard]` in `requirements.txt` or `pyproject.toml` | a `Dockerfile` that runs `fastapi run` | It works. |
| `fastapi` without `[standard]` | the same `Dockerfile` | The deploy says it worked, then the app stops with `please install "fastapi[standard]"` and visitors get a 502. |
| Flask or Streamlit | a `Dockerfile` for that framework | Supported by `fly launch`. |
| Starlette, an MCP server, or other Python | a `Procfile` with `python main.py` | The machine exits at once; the deploy fails after about 5 minutes with `Your machine was created, but never started or exited immediately`. |
| No `requirements.txt`, `pyproject.toml` or `Dockerfile` | nothing to build | `fly deploy` fails with `app does not have a Dockerfile or buildpacks configured`. |

`init` looks at your folder before it prints the commands and warns about the second, fourth and fifth rows (`warnings` and `target.preflight` in `--json`). It never edits your files. For FastAPI the fix is one line:

    printf '\nfastapi[standard]\n' >> requirements.txt

For the other cases, add a `Dockerfile`.

## A Dockerfile for your app

Put this `Dockerfile` next to your code and change `main:app` to your module and app object (`server:app` for an MCP server, for example). `fly launch` then uses it as it is.

    FROM python:3.12-slim
    WORKDIR /app
    COPY requirements.txt .
    RUN pip install --no-cache-dir -r requirements.txt
    COPY . .
    CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080"]

`requirements.txt` must list `uvicorn` and `satsgate`. The app must listen on `0.0.0.0:8080`, the port `fly launch` sets for a `Dockerfile` app. `.dockerignore` keeps `.env` and `.satsgate/` out of `COPY . .`.

## Why protect and SDK deploy with `--depot=false`

Fly builds your code on a remote builder. The default one, Depot, can sit on `Waiting for depot builder...` for about 10 minutes and then fail with `connecting to Depot builder` (in December 2026 it failed this way on every try on a new Fly account). `--depot=false` uses Fly's older builder, which built the same app in under 2 minutes. The proxy needs no builder: it deploys a ready image.

What it adds to your Fly account: an app named `fly-builder-<name>` with one machine and a volume. Fly does not charge for builders today. On the Free plan it counts toward the 3 machines you can have; if a deploy says `limited to 3 Machines`, that is often the reason. You can remove it when you are not deploying, and Fly makes a new one on the next deploy:

    fly apps list
    fly apps destroy fly-builder-<name>

If you prefer Depot, run `fly deploy --ha=false` instead. If it waits on `Waiting for depot builder...` for more than 2 minutes, press Ctrl-C and use `--depot=false`, or reset the builder or change its region in your Fly organization's settings (App Builders). See [Troubleshoot your deployment](https://fly.io/docs/getting-started/troubleshooting/) in Fly's docs.

## The Free plan's 3 machines

The Fly Free plan allows 3 machines in total, across your apps. The proxy and a protect or SDK app use one machine each (`--ha=false`), and Fly's builder uses one. If `fly deploy` says `limited to 3 Machines`, run `fly apps list`, remove an app you do not need with `fly apps destroy <app>`, or upgrade the plan, then run the same command again.

On Render, Railway or Cloud Run, see [deploy-anywhere.md](deploy-anywhere.md).
