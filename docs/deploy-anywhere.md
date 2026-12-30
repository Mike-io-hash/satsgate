# Deploy the Satsgate proxy anywhere

The proxy is one long-lived process. This guide gets it running on any VPS or container platform that lets you keep it behind your own domain, with Docker or without Docker (`systemd` on a Linux VPS). It does not need a specific provider. For Render, Railway and Cloud Run, which give you no file to mount, jump to [Render, Railway and Cloud Run](#render-railway-and-cloud-run). For a pip install on a Linux VPS, see [Without Docker (systemd)](#without-docker-systemd).

You need:

- Docker with Compose, or Python 3 and `systemd` on a Linux VPS.
- Your API at a URL the proxy can reach (for example `https://api.example.com`).
- A Lightning Address that receives the payments. Payments go straight to it; Satsgate never holds them.

## 1. Write the files

On your own machine, in your project folder:

```
uvx satsgate init --docker --upstream https://api.example.com
```

Or with pip: `pip install -U satsgate`, then `python -m satsgate init --docker --upstream https://api.example.com`.

`init` asks for your Lightning Address, opens a free account, writes your prices and checks that an unpaid request gets a 402. It writes:

- `satsgate-proxy.yaml`: the config and your prices.
- `docker-compose.satsgate.yml`: runs the public image `ghcr.io/mike-io-hash/satsgate-proxy` at the exact version that `init` came with.
- `.env`: the project key and the origin secret. Keep it private and out of git.

## 2. Copy them to the server and start

Copy the three files to one folder on the server (use `scp` or your platform's secret store for `.env`), then:

```
docker compose -f docker-compose.satsgate.yml up -d
curl -s http://127.0.0.1:8080/healthz
```

The compose file publishes the proxy on `127.0.0.1:8080` only, so nothing is exposed until you put a front door on it.

## 3. Give buyers a URL

Put a reverse proxy that terminates HTTPS in front of port 8080 (Caddy, nginx or your platform's load balancer) and point your domain at it. Buyers call that URL instead of your API.

### If a reverse proxy sits in front, on the same server

The proxy works without this, but it then sees every buyer as the same address: the one Docker shows for connections that come through the published port. That weakens per-buyer limits and region checks. To see each buyer's real IP, tell the proxy which address to trust:

1. Make sure your reverse proxy sends the buyer's address in `X-Forwarded-For` (Caddy and nginx do this by default).
2. Make one request through your domain, and read the address the proxy saw in its log:
   ```
   docker compose -f docker-compose.satsgate.yml logs --tail 20 | grep "GET /"
   ```
   Each access line starts with that address, for example `172.x.x.x:51234 - "GET /healthz HTTP/1.1" 200 OK`.
3. Add it to `satsgate-proxy.yaml`:
   ```yaml
   server:
     trusted_proxies:
       - <the address from the log>
   ```
4. Restart: `docker compose -f docker-compose.satsgate.yml restart`.

Use the specific address you read. Never use `*` or `0.0.0.0/0`. Do not add a network alias such as `host.docker.internal` here: the proxy compares addresses, not names.

If the platform's edge (a load balancer or a CDN of the platform) is what connects to your server, the address in the log is the edge's, and `X-Forwarded-For` is only trusted from it.

## 4. Close the direct path to your API

A request that skips the proxy is not charged. Run `satsgate init --docker --framework fastapi` (or `express`, `nginx`) (with pip: `python -m satsgate init --docker --framework fastapi`) to copy a check that refuses requests without the proxy's signature, and give your API the `SATSGATE_ORIGIN_SECRET` value from `.env`. Or keep your API on a private network that only the proxy can reach.

## 5. Check it

```
curl -i https://pay.example.com/your-priced-route
```

You should get `402 Payment Required` with a Lightning invoice. Nothing is paid by checking.

To change a price: `satsgate price /route=SATS` (with pip: `python -m satsgate price /route=SATS`). The current proxy applies saved prices automatically. Restart with `docker compose -f docker-compose.satsgate.yml restart` only for an older proxy.

## Without Docker (systemd)

On a Linux VPS where you installed with pip, run the proxy as a `systemd` service so closing SSH does not stop charging. The proxy reads `./.env` from its working directory.

`/etc/systemd/system/satsgate-proxy.service`:

```
[Unit]
Description=Satsgate proxy
After=network.target

[Service]
WorkingDirectory=/path/to/your-project-folder
ExecStart=/usr/bin/python3 -m satsgate_proxy --config satsgate-proxy.yaml
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Use the permanent Python path (`/usr/bin/python3`, or your virtualenv `python`). Do not use an ephemeral `uvx` cache path.

```
sudo systemctl daemon-reload && sudo systemctl enable --now satsgate-proxy
journalctl -u satsgate-proxy -f
```

If a server runs more than one Satsgate project, give each project its own service name (for example `satsgate-proxy-myapi.service`) and port.

## Render, Railway and Cloud Run

These platforms run the public proxy image `ghcr.io/mike-io-hash/satsgate-proxy:0.22.4` and give you environment variables, but no file to mount. So you paste the config as one variable. The proxy reads it, and listens on `0.0.0.0` and on the port the platform gives it in `PORT`. You do not set a start command. This applies only when the config comes from `SATSGATE_PROXY_YAML`. If you run the proxy from a config file (Docker Compose, a VPS, Fly.io), `PORT` is ignored, as before.

You need `satsgate-proxy` 0.20.1 or later. The image tag below pins it.

### 1. Write the config on your machine

```
uvx satsgate init --upstream https://api.example.com
```

Or with pip: `pip install -U satsgate`, then `python -m satsgate init --upstream https://api.example.com`.

`init` writes `satsgate-proxy.yaml` (the config and your prices) and `.env` (the project key and the origin secret). Keep `.env` private and out of git.

### 2. Create the service from the image

| Platform | Where |
|---|---|
| Render | New > Web Service > Existing Image: `ghcr.io/mike-io-hash/satsgate-proxy:0.22.4` |
| Railway | New Project > Empty > Add a Service > Docker Image: `ghcr.io/mike-io-hash/satsgate-proxy:0.22.4` |
| Cloud Run | Deploy container > existing image: `ghcr.io/mike-io-hash/satsgate-proxy:0.22.4`. Allow unauthenticated invocations so buyers can reach it. |

Leave the start command empty.

### 3. Set three variables

| Variable | Value |
|---|---|
| `SATSGATE_PROXY_YAML` | The full content of `satsgate-proxy.yaml`, pasted as is. It holds no secrets. `powered_by: false` in that text turns off the Powered by Satsgate link. |
| `SATSGATE_API_KEY` | `SATSGATE_API_KEY` from `.env` |
| `SATSGATE_ORIGIN_SECRET` | `SATSGATE_ORIGIN_SECRET` from `.env` |

Your API must be reachable from the internet at the `upstream.base_url` in the YAML. If that URL is `http://127.0.0.1:...`, it points to your own machine, and the platform cannot reach it.

### 4. Check it

Open `https://<your-service-url>/healthz`. You should see `{"ok":true,"component":"satsgate-proxy","version":"0.22.4"}`.

```
curl -i https://<your-service-url>/your-priced-route
```

You should get `402 Payment Required` with a Lightning invoice. Nothing is paid by checking.

### 5. Close the direct path to your API

A request that skips the proxy is not charged. See [Close the direct path to your API](#4-close-the-direct-path-to-your-api) above.

### If the platform's form joins lines

The variable can also hold the config as one line of JSON (JSON is valid YAML). On your machine:

```
uvx --from satsgate python -c "import sys,json,yaml;print(json.dumps(yaml.safe_load(sys.stdin),separators=(',',':')))" < satsgate-proxy.yaml
```

Paste the output as the value of `SATSGATE_PROXY_YAML`.

### Changing a price

Run `satsgate price /route=SATS` (with pip: `python -m satsgate price /route=SATS`) on your machine. With the current proxy and project key (`sgp_`), saved prices apply automatically. Paste the updated `satsgate-proxy.yaml` into `SATSGATE_PROXY_YAML` and redeploy only for an older version or a manual edit. To set or change server.public_base on these platforms, update SATSGATE_PROXY_YAML and redeploy.

### Updating the proxy

When a new `satsgate-proxy` is out, change the tag of `ghcr.io/mike-io-hash/satsgate-proxy` where you set the image in step 2, and redeploy. Your three variables stay as they are. Cloud Run: `gcloud run services update my-proxy --image ghcr.io/mike-io-hash/satsgate-proxy:<version>`. These platforms have no local file, so `satsgate update` cannot change this for you; it updates the CLI on your machine.

### Notes per platform

- **Render.** The free compute plan spins down after 15 minutes without traffic and takes about a minute to wake; Render says not to use it for production. Use a paid compute plan to charge buyers. Optional: set the HTTP health check path to `/healthz`.
- **Railway.** Railway allows reverse proxies that serve your own Railway services; if your API runs elsewhere, ask Railway first. Free plan services sleep when idle. Optional: set the healthcheck path to `/healthz`. Railway runs that check from the host `healthcheck.railway.app`; the proxy does not filter by host, so there is nothing to allow.
- **Cloud Run.** Cloud Run needs a billing account. To pass the secrets from Secret Manager instead of plain variables, map them to `SATSGATE_API_KEY` and `SATSGATE_ORIGIN_SECRET`. In the console, add the three variables in the container's Variables tab. With `gcloud`, a config has commas and line breaks, which `--update-env-vars` cannot carry, so use a file. This writes `env.yaml` (put your two values between the quotes); keep it private and out of git:
  ```
  { echo 'SATSGATE_PROXY_YAML: |'; sed 's/^/  /' satsgate-proxy.yaml
    echo "SATSGATE_API_KEY: '<value from .env>'"; echo "SATSGATE_ORIGIN_SECRET: '<value from .env>'"; } > env.yaml
  gcloud run deploy my-proxy --image ghcr.io/mike-io-hash/satsgate-proxy:0.22.4 --allow-unauthenticated --env-vars-file env.yaml
  ```
  To change one variable later, use `--update-env-vars`. `--set-env-vars` replaces the whole list.

### Buyer IP on these platforms

The proxy sees the platform's edge as the caller, so it does not know each buyer's IP. Payments and prices work the same. With the hosted Satsgate API, per-buyer limits are not applied for a proxy unless an operator trusts it, so nothing is lost here. Do not add the platform's edge to `server.trusted_proxies` unless you know its address and it is stable.

## Known errors

| You see | Why | Fix |
|---|---|---|
| Render: `no open ports detected` | The proxy listens on `127.0.0.1`, or on a port other than `PORT`. Happens with a proxy older than 0.20.1, or a custom start command. | Use image tag `0.20.1` or later and leave the start command empty. Check the startup log line `listen ...`: it must say `0.0.0.0:<PORT>`. |
| Railway or Cloud Run: `502` | Same cause: the platform cannot reach the proxy. | Same fix. |
| `satsgate-proxy: SATSGATE_PROXY_YAML is not valid YAML` | The text is cut off, or a line was joined or lost when you pasted it. | Paste the full text of `satsgate-proxy.yaml`, starting with its first line. If the platform's form joins lines, use the one-line form above. |
| `satsgate-proxy: SATSGATE_PROXY_YAML must hold the content of satsgate-proxy.yaml, not a single value` | The variable holds base64, a file name or one word instead of the config. | Paste the text of `satsgate-proxy.yaml` itself. |
| `satsgate-proxy: cannot read config /etc/satsgate/proxy.yaml` | `SATSGATE_PROXY_YAML` is empty or not set, and the image has no config file. | Set `SATSGATE_PROXY_YAML` on the service. |
| `satsgate-proxy: PORT must be an integer from 1 to 65535` | `SATSGATE_PROXY_YAML` is set and `PORT` is not a port from 1 to 65535. (With a config file, `PORT` is ignored and this error does not appear.) | Remove your `PORT` variable and let the platform set it. |
| Locally or in Docker Compose, the proxy moved to another port | `SATSGATE_PROXY_YAML` is set in a local `.env` or in the shell, so the proxy runs in platform mode and uses `PORT`. | Unset `SATSGATE_PROXY_YAML` there and use the config file. |
| Cloud Run: variables disappeared after a deploy | `gcloud run deploy --set-env-vars` replaces the whole list. | Use `--update-env-vars`, or list all three variables again. |
| Railway: deploy fails with `service unavailable` on the healthcheck | The healthcheck path is wrong, or the proxy is not listening on `PORT`. | Set the healthcheck path to `/healthz`, and check `listen ...` in the logs. |
| Render free: the first buyer waits about a minute | The free plan spun the service down. | Use a paid compute plan. |
| Every request is free, or returns the origin directly | The route in the YAML does not match the path, or the request goes straight to your API. | Check `routes` in the YAML, and close the direct path (step 5). |

## Platforms that do not fit the proxy

The proxy needs a long-lived process. Vercel runs functions, and its fair-use rules list proxies as never fair use, so the proxy mode is not for Vercel. On any platform, read its terms before you deploy. Alternatives that do not need a proxy:

- `satsgate init --mode protect` (with pip: `python -m satsgate init --mode protect`): one line inside your own Python app (FastAPI, Starlette or an MCP server).
- `satsgate init --mode gate` (with pip: `python -m satsgate init --mode gate`): buyers pay on the hosted gate and your app checks a receipt. Nothing to deploy on Satsgate's side.

On Fly.io, see [deploy-fly.md](deploy-fly.md). For `protect` on Cloudflare Workers, see [deploy-cloudflare.md](deploy-cloudflare.md).

If `python` is not found, use `python3` on macOS and Linux, or `py` on Windows.
