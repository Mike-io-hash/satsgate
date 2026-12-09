# Deploy the Satsgate proxy anywhere

The proxy is one container. This guide gets it running on any VPS or container platform that lets you run a long-lived process behind your own domain. It does not need a specific provider.

You need:

- Docker with Compose on the machine that will run the proxy.
- Your API at a URL the proxy can reach (for example `https://api.example.com`).
- A Lightning Address that receives the payments. Payments go straight to it; Satsgate never holds them.

## 1. Write the files

On your own machine, in your project folder:

```
uvx satsgate init --docker --upstream https://api.example.com
```

`init` asks for your Lightning Address, opens a free account, writes your prices and checks that an unpaid request gets a 402. It writes:

- `satsgate-proxy.yaml`: the config and your prices.
- `docker-compose.satsgate.yml`: runs the public image `ghcr.io/mike-io-hash/satsgate-proxy` at the exact version that `init` came with.
- `.env`: your proxy key and the origin secret. Keep it private and out of git.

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

A request that skips the proxy is not charged. Run `satsgate init --docker --framework fastapi` (or `express`, `nginx`) to copy a check that refuses requests without the proxy's signature, and give your API the `SATSGATE_ORIGIN_SECRET` value from `.env`. Or keep your API on a private network that only the proxy can reach.

## 5. Check it

```
curl -i https://pay.example.com/your-priced-route
```

You should get `402 Payment Required` with a Lightning invoice. Nothing is paid by checking.

To change a price: `satsgate price /route=SATS`, then `docker compose -f docker-compose.satsgate.yml restart`.

## Platforms that do not fit the proxy

The proxy needs a long-lived process. Vercel runs functions, and its fair-use rules list proxies as never fair use, so the proxy mode is not for Vercel. On any platform, read its terms before you deploy. Railway, for example, allows reverse proxies that serve your own Railway services; if your API runs elsewhere, ask Railway first. Alternatives that do not need a proxy:

- `satsgate init --mode protect`: one line inside your own Python app (FastAPI, Starlette or an MCP server).
- `satsgate init --mode gate`: buyers pay on the hosted gate and your app checks a receipt. Nothing to deploy on Satsgate's side.

On Fly.io, see [deploy-fly.md](deploy-fly.md). For `protect` on Cloudflare Workers, see [deploy-cloudflare.md](deploy-cloudflare.md).
