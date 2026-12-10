# Deploy on Cloudflare Workers (protect)

`satsgate init --target cloudflare` puts `protect` (an API or an MCP server inside your Python app) on Cloudflare Python Workers. There is no proxy: the Satsgate proxy needs a long-lived process and does not run on Cloudflare. For the proxy, use [`--target fly`](deploy-fly.md).

Buyers pay your Lightning Address directly. No KYC and non-custodial.

## Before you start: Workers Paid

Taking payments needs the **Workers Paid** plan (5 USD a month). Measured in December 2026, a paid request uses about 15 to 170 ms of CPU, and an MCP call up to about 600 ms (the first request of a new Worker instance is the slowest), and Workers Free allows 10 ms per request, so on Free buyers get `error code: 1102`, and an MCP server gets `Python Worker exceeded CPU time limit`. Switch at https://dash.cloudflare.com/?to=/:account/workers/plans. Cloudflare bills the Worker to your Cloudflare account; Satsgate does not.

You also need [uv](https://docs.astral.sh/uv/) and Node.js, and wrangler signed in: `npx wrangler whoami` (if it is not, `npx wrangler login`).

## First time: one command

Put your app in `src/server.py`, then:

```bash
satsgate init --target cloudflare
```

`init` asks what you charge for (API or MCP) and your Lightning Address, reviews the prices with you, and checks one unpaid request against Satsgate. Then it writes:

| File | What it is |
|---|---|
| `wrangler.jsonc` | The Worker: name, `main: src/worker.py`, the `python_workers` flag, `SATSGATE_API_KEY` in `secrets.required`, and the rule that uploads `satsgate-prices.json`. No key in it. |
| `src/worker.py` | One line: `Default = entrypoint("server:app")`. Cloudflare runs this file. |
| `pyproject.toml` | Only when there is none: `satsgate`, `httpx==0.28.1` and `fastapi` (or `mcp`). pywrangler installs these into the Worker. |
| `src/satsgate-prices.json` | Your prices. It lives in `src/` because Cloudflare uploads only that folder. |

The key stays in `.env` and `.satsgate/`, at the top of the folder, and is never uploaded. Deploy from the folder:

```bash
grep -E '^SATSGATE_API_KEY=' .env | uvx --from workers-py pywrangler deploy --secrets-file /dev/stdin
```

This creates or replaces the Worker named in `wrangler.jsonc` and sends the key as a Worker secret. On Windows without WSL, use `uvx --from workers-py pywrangler deploy --secrets-file .env`, which reads the secrets from `.env` itself. Then open the URL wrangler prints plus a paid path: expect `402 Payment Required` with a Lightning invoice. For MCP, a `tools/call` without payment to `/mcp` gets the 402 payment notice.

Your code is the same as on your machine or on Fly:

```python
from satsgate import protect
app = protect(app, prices="satsgate-prices.json")   # or: app = protect(mcp, prices="satsgate-prices.json")
```

`--app-name NAME` names the Worker (lowercase letters, numbers and dashes, up to 63 characters). Without it, the name is the folder name plus `-satsgate`. A Worker with the same name in your account is replaced by the deploy.

## What `src/worker.py` does

`satsgate.cloudflare.entrypoint("server:app")` does what a Worker needs, so your code does not change:

- It loads `src/server.py` at the first request of each Worker instance, not when Cloudflare deploys it: an MCP server created at deploy time exceeds the startup limit, and the key is not available then.
- It gives `protect` the key from the Worker's secrets, and it is never printed.
- It runs your app from `src/`, so `prices="satsgate-prices.json"` is found.
- It takes the buyer address from `CF-Connecting-IP`.
- It starts your app (and an MCP server's session manager) once per instance.
- Errors answer JSON with `error` and `fix`, without the key.

If your file or object has another name, change `"server:app"`.

## Prices and redeploy

```bash
satsgate price /weather=15
```

edits `src/satsgate-prices.json`. The file is uploaded with the Worker, so apply it with `uvx --from workers-py pywrangler deploy` (the key is already a secret).

## Run it on your machine

```bash
uvx --from workers-py pywrangler dev
```

It reads `.env` by itself.

## MCP on Workers

A Worker has no long-lived process, so `protect(mcp, ...)` serves MCP stateless, with JSON answers, and without the SDK's DNS-rebinding Host check (the Host is your Worker's own name). This happens only inside a Worker (`satsgate-proxy` 0.20.0 or later); elsewhere MCP is served as before.

## Why `httpx==0.28.1`

Workers talk to the network through Cloudflare's `fetch`. httpx 0.28.1 works through it; newer httpx fails with `SSL is not supported in Pyodide`.

## Packages with native code

Python Workers run on WebAssembly. A package without a WebAssembly build fails with `could not load dynamic lib`. Imported at the top of a file, it is worse: the Worker deploys but every request answers `error code: 1105`. Move such an import inside a function, or use a pure-Python alternative. `protect` reads macaroons without native code on Workers.

## Errors and fixes

`init --json` lists these under `target.known_errors`.

| What you see | What it means | Fix |
|---|---|---|
| `The following required secrets have not been set: SATSGATE_API_KEY` | The deploy ran without the key. | grep -E '^SATSGATE_API_KEY=' .env \| uvx --from workers-py pywrangler deploy --secrets-file /dev/stdin |
| `You are not authenticated. Please run `wrangler login`.` | wrangler is not signed in. | npx wrangler login |
| `it's necessary to set a CLOUDFLARE_API_TOKEN environment variable` | wrangler is not signed in and cannot open a browser here (no terminal). | Run npx wrangler login in a terminal, or set CLOUDFLARE_API_TOKEN to a token that can edit Workers; then run the deploy command again |
| `You need to register a workers.dev subdomain` | A new Cloudflare account has no workers.dev subdomain yet, so the Worker has no URL. | Run the deploy command in a terminal and answer y when wrangler offers to register one, or register it at https://dash.cloudflare.com/?to=/:account/workers/onboarding |
| `exceeded startup limits` | Too much work when the Worker loads, for example creating an MCP server at the top of a file. | Keep src/worker.py as init wrote it (it loads your file at the first request) and move heavy setup into functions; then run the deploy command again |
| `error code: 1105` | The Worker deployed but cannot load. Measured cause: a package with native code imported at the top of a file. | npx wrangler tail; remove that import or move it inside a function; deploy again |
| `error code: 1102` | Over the CPU limit (Workers Free allows 10 ms per request). | Switch to Workers Paid: https://dash.cloudflare.com/?to=/:account/workers/plans |
| `error code: 1101` | The Worker raised an error. On Workers Free the measured cause is a new instance running over the CPU limit while it loads your app. | npx wrangler tail; if it says CpuLimitExceeded, switch to Workers Paid: https://dash.cloudflare.com/?to=/:account/workers/plans |
| `Python Worker exceeded CPU time limit` | A new Worker instance ran over the Free plan's CPU (CpuLimitExceeded; measured with MCP). | Switch to Workers Paid: https://dash.cloudflare.com/?to=/:account/workers/plans |
| `[code: 10007]` | Cloudflare had not finished creating the Worker. | Run the same deploy command again |
| `SSL is not supported in Pyodide` | httpx is not 0.28.1. | add "httpx==0.28.1" to pyproject.toml, then deploy again |
| `could not load dynamic lib` | A package without a WebAssembly build. | remove it or find a pure-Python alternative |
| `Invalid Host header` | MCP's host check: the server was built without satsgate.cloudflare. | use the src/worker.py that init writes |
| `error code: 1010` | Cloudflare refused the request because of its User-Agent (Python's urllib sends one that workers.dev blocks). The Worker is fine. | Check with curl -i, or send your own User-Agent header from Python (requests and httpx do) |
| `A permission error occurred while accessing the file system` | wrangler cannot write its cache in the folder it picked. | export WRANGLER_CACHE_DIR=.wrangler/cache && grep -E '^SATSGATE_API_KEY=' .env \| uvx --from workers-py pywrangler deploy --secrets-file /dev/stdin |

`npx wrangler tail` shows the Worker's logs.

To check the Worker from a Python script, use `requests` or `httpx`, or send your own `User-Agent` header: workers.dev answers `403` with `error code: 1010` to the default User-Agent of Python's `urllib`. curl, Node and browsers get the `402`.
