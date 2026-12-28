# Satsgate

[![CI](https://github.com/Mike-io-hash/satsgate/actions/workflows/ci.yml/badge.svg)](https://github.com/Mike-io-hash/satsgate/actions/workflows/ci.yml)

**Charge AI agents in Lightning and USDC on the same 402. Payments go straight to your wallet. 500 free unlocks a month.**

Satsgate is a paywall for an HTTP API or a remote MCP server. The buyer pays the seller's wallet directly, in Lightning or in USDC on Base, on the same 402. Satsgate keeps a prepaid service balance for the seller and debits a fee after the free quota.

Fastest path: run `init` in your project folder. Pick one option and stay with it. After that, any linked machine opens the complete Project Menu for any project. Entering the project folder is only needed to install with `init`. `--project` selects a project, and `--machine` when it is installed on more than one machine. On a real terminal, `init` in the home folder of a machine that already has an account opens the Satsgate Dashboard. Re-running `init` with no extra flags in an already-installed project folder opens that project's Project Menu.

Option 1 (`uv`):

```bash
uvx satsgate init
```

Option 2 (`pip`):

```bash
pip install -U satsgate
python -m satsgate init
```

`python -m satsgate ...` works the same on Windows, macOS and Linux and needs nothing on your `PATH`. If `python` is not found, use `python3` (macOS, Linux) or `py` (Windows). In the rest of this file, `satsgate ...` stands for `uvx satsgate ...` (Option 1) or `python -m satsgate ...` (Option 2): use the one you started with.

On Windows, pip may warn: "The script satsgate.exe is installed in ... which is not on PATH". This is expected and nothing is broken: use python -m satsgate instead of satsgate. If you prefer to type satsgate, add that Scripts folder to your PATH and open a new PowerShell window.

To update later, run `python -m satsgate update` (with uv: `uvx satsgate update`; from 0.16.0). Before 0.16.0: `pip install -U satsgate` (Option 2) or `uvx satsgate@latest --version` (Option 1). Docker, Fly and more: [Update](cli/README.md#update).

Once you have a Lightning Address, `satsgate try` shows a real payment unlock a request in about five minutes, before you configure your own paywall. It needs no API of your own. It pays a demo paywall in the same process, to your own address. Option 1 (`uv`): `uvx satsgate try`. Option 2 (`pip`): `python -m satsgate try`.

No Lightning Address yet? `satsgate try` and `satsgate init` list providers that advertised LUD-21 verify on a given date. The live check on your own address is what counts.

## Who it is for

- You run an API or a remote MCP server and want agents to pay per request.
- You are an agent setting this up for your owner. Use `satsgate init --json`. It does not prompt. `satsgate try --json` returns an invoice for your owner to pay, `satsgate try --check` then shows the unlocked response, and `satsgate status --json` reads the setup back.
- You are a buyer agent. Use `satsgate-mcp` to read a 402, pay, and fetch.

## Why Satsgate

- No node to run. Payouts go to a Lightning Address. An agent pays and sends the preimage. A person who pays the QR from a wallet that does not show the preimage needs a Lightning Address that advertises LUD-21 verify. `satsgate init` checks yours, right after you type it, by asking the address provider for a test invoice. Nothing is paid; the invoice expires by itself. That request comes from this machine, so the provider sees its IP.
- No custody. The buyer pays the seller's wallet. Satsgate does not hold, receive, forward, or refund that payment.
- Lightning and USDC on the same 402, with L402 and x402 v2. Works with Lightning Labs `lnget` and Alby `fetch402`. The client table is in [docs/api.md](docs/api.md).
- Plug in the proxy, or call the API. The core, the proxy, the SDK, and the buyer MCP are open source.
- No KYC. Payments are not private: Lightning and USDC payments are visible on the networks that move them.

## Quickstart

Published packages only. Option 2 (`pip`) is an alternative to Option 1 (`uv`), not a second step. Run `init` in your project folder, with Option 1 (`uv`) or Option 2 (`pip`) as shown at the top.

`init` reads the route list your API publishes (`/openapi.json` and the other usual places) or the `tools/list` of your MCP server, and shows one price table: every path or tool costs 20 sats, and `/health`, `/docs`, `/openapi.json`, `/robots.txt`, and `/favicon.ico` are free. Type `/weather 15` or `/stats free` to change a row, and press Enter to confirm. Nothing in your code changes. Without a published list, the table starts with every path at 20 sats. An agent passes `--json` and `--lightning-address merchant@pay.example`, and sets prices with `--price /weather=15` or `--price /stats=free` (repeatable). For a remote MCP server, add `--kind mcp`; `--price deep_search=25` prices one tool and `--price ping=free` makes one free. `--paid-tool NAME=SATS` still works.

`satsgate status` shows the account, the Lightning Address check, the free unlocks left, and whether the local proxy answers. Terms: `init` asks once after the account is created, and once more before the first charge or site if you said no; use `--accept-terms` in scripts and agents. `satsgate status --accept-terms` also works.

Start the proxy, run from the same folder.

Option 1 (`uv`): `uvx satsgate-proxy --config satsgate-proxy.yaml`.

Option 2 (`pip`): `python -m satsgate_proxy --config satsgate-proxy.yaml`. The proxy reads `./.env` by itself (a variable already set in the environment wins).

The commands that `init` prints at the end follow the way you started it: `uvx satsgate ...` or `python -m satsgate ...`.

Docker, after `init` writes the compose file:

```bash
satsgate init --docker
docker compose -f docker-compose.satsgate.yml up
```

The image is `ghcr.io/mike-io-hash/satsgate-proxy`. `satsgate init --docker` pins the exact version in `docker-compose.satsgate.yml`, so you do not need to choose a tag.

Copy the proxy signature check with `--framework fastapi`, `express`, or `nginx`. It refuses requests that did not come through the proxy: a client that can reach your server directly must fail closed. Try an unpaid request. The proxy answers 402. Paying that invoice sends real sats to the Lightning Address you set.

USDC on Base: when your wallet is already verified, `init` turns it on. Otherwise it asks once, shows the connect link (`https://satsgate.org/connect`), and turns USDC on by itself when the wallet connects; Enter goes on with Lightning only. Agents pass `--usdc` (real USDC), `--usdc=test` (Base Sepolia), or `--usdc=off`. `--want-usdc` is the old name of `--usdc=test`.

`init` writes `satsgate-proxy.yaml` (secrets stay in `.env`). Free paths are checked first; then the first route that matches sets the price. After a hand edit, `init` leaves the file alone. A config from satsgate 0.4 is kept as it is; `--path` still writes one.

```yaml
core:
  base_url: "https://api.satsgate.org"
  api_key_env: SATSGATE_API_KEY
upstream:
  base_url: "http://127.0.0.1:3000"
origin:
  secret_env: SATSGATE_ORIGIN_SECRET
server:
  host: 127.0.0.1
  port: 8080
free_paths: ["/health", "/docs", "/openapi.json", "/robots.txt", "/favicon.ico"]
routes:
  - name: default
    methods: [GET, POST, PUT, PATCH, DELETE]
    path: "/**"
    price_sats: 10
    access: per_request
    scope: route
```

## Charge from inside a Python app

A FastAPI or Starlette app can charge without the proxy. Install the framework next to Satsgate (`pip install satsgate fastapi`, or `uv add satsgate fastapi` in a `uv` project), then add one decorator per priced route and one line per app.

```python
from fastapi import FastAPI
from satsgate import paid, protect

app = FastAPI()

@app.get("/joke")
@paid(sats=10)
def joke() -> dict:
    return {"joke": "A paid joke."}

app = protect(app)
```

The same `protect` prices a tool of an MCP Python server (`MCPServer` in `mcp` 2.x, `FastMCP` in `mcp` 1.x; install it with `pip install satsgate mcp`). Unmarked tools stay free, and a tool is charged only after it succeeds.

```python
from mcp.server.mcpserver import MCPServer  # mcp 1.x: from mcp.server.fastmcp import FastMCP as MCPServer
from satsgate import paid_tool, protect
mcp = MCPServer("demo")

@mcp.tool()
@paid_tool(sats=10)
def deep_search(q: str) -> str:
    return f"result for {q}"
app = protect(mcp.streamable_http_app())
```

`protect` reads `SATSGATE_API_KEY`, the project key that `satsgate init` writes to `.env`, from the environment or from `./.env`, and stops the app at startup when it is missing, with an `ERROR` line that says what to do: start it from that folder with `uvicorn app:app` (or `python -m uvicorn app:app`). To price every route from one file instead, run `satsgate init --mode protect` and use `protect(app, prices="satsgate-prices.json")`. Put `@paid` or `@paid_tool` directly above the function. Buyers get the same 402 as from the proxy, and a payment is charged only after the route returns 2xx or the tool succeeds. Routes and tools without a decorator are not touched. To offer USDC too: `protect(app, usdc="test", public_url="https://api.example.com")`. See [proxy/README.md](proxy/README.md#charge-from-inside-a-python-app).

## How it works

![Animated diagram: a buyer requests a paid URL and gets a 402 with the price. The buyer pays the seller's wallet directly, in Lightning or USDC on Base, and retries with proof of payment. The request is then served. After the free quota, a fee comes from the seller's prepaid balance. No KYC and non-custodial.](docs/diagrams/global.svg)
```
buyer
  |  402  (L402, and x402 when USDC is on)
  v
self-hosted proxy    hosted gate    your own call to the API
  |
  v
seller Lightning Address, or the seller's address on Base
```
Satsgate debits the seller's prepaid service balance after the free quota: with the proxy, only after the origin returns 2xx; on the hosted gate, when the receipt is issued.

Four ways to integrate:

1. Self-hosted proxy in front of an HTTP API you already run.
2. `protect(app)` inside a FastAPI or Starlette app, with no proxy to run.
3. The Python SDK, if you mint challenges in your own code.
4. The hosted gate, which sells a signed receipt for an approved HTTP API (`satsgate init --mode gate`). HTTP APIs only.

Per-tool pricing for remote MCP servers: put the proxy in front of the server and add `mcp` to the route, or price a tool in process with `@paid_tool` and `protect`. Only `tools/call` is charged, at the price of that tool, and only after the tool succeeds. The handshake, the tool list, and other MCP messages pass free. See [MCP servers](proxy/README.md#mcp-servers).

### Hosted gate (x402)

Set it up with `satsgate init --mode gate` (option 4) in the folder of your API. It needs the public https URL of your API (`--public-url`). HTTP APIs only: for an MCP server, use option 2 (`protect`) or the proxy. `init` creates the site, saves its secret as `SATSGATE_ORIGIN_SECRET` in `.env` before anything else, sells the routes your API publishes (paths not listed are not sold, and your server serves them as it does today), and writes `satsgate-gate.json`. On your server, `pip install -U satsgate` and add two lines after you create your FastAPI or Starlette app: `from satsgate import gate_receipts` and `app = gate_receipts(app)`. Deploy it with `SATSGATE_ORIGIN_SECRET` and `satsgate-gate.json`, then run `satsgate init --mode gate` again: it checks your server and the site goes live. `satsgate price /weather=15` changes a price on the hosted gate at once, with nothing to restart. `satsgate status` shows the site, its routes, and whether `.env` holds the site secret. The hosted gate at `https://gate.satsgate.org` is open to everyone. A new site goes live by itself after a successful origin check and acceptance of the current terms. The self-hosted proxy needs no approval. The buyer pays the seller's wallet, then repeats the request at the seller with `Satsgate-Receipt`. See [docs/api.md](docs/api.md#hosted-sites).

## Pricing

The buyer pays the seller's wallet directly. The seller loads a prepaid service balance (Lightning, or USDC on Base converted at the BTC/USD rate at load time) kept in millisatoshis. Each paid unlock debits the model B service fee. The balance is not money, not transferable, not redeemable, and it does not expire.

- Test mode is free.
- The first 500 paid unlocks per UTC month are free for each account, across all of its projects.
- After that, the fee applies. Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. Requests paid in USDC: at least US$0.001, until batch settlement exists.
- The USDC floor covers the facilitator's per-transaction cost only.
- Top up from 1,000 sats or US$1: run `satsgate topup` (a QR for a person, `--json` for an agent; USDC with `--usd` for agents that sign x402 payments). The API is the alternative: `POST /v1/topup/lightning` with `{"sats": 1000}` or `POST /v1/topup/usdc` with `{"usd": "1.00"}`, with your account key or a machine key in `X-Api-Key`. Steps: [CUSTOMER_QUICKSTART.md](CUSTOMER_QUICKSTART.md#top-up). `satsgate status` shows your balance and warns when it is low.
- Loading the balance adds 10% from 100,000 sats, and 20% from 1,000,000 sats.
- If the free quota and the balance are both empty, buyers get `502 paywall_unavailable`.
## USDC payments: Base network only

USDC payments use Base only. Ethereum mainnet, Polygon, Solana, Arbitrum, and any other chain are not accepted.

| Network | Network id | Circle USDC contract | Status |
| --- | --- | --- | --- |
| Base Sepolia (testnet) | `eip155:84532` | [`0x036CbD53842c5426634e7929541eC2318f3dCF7e`](https://sepolia.basescan.org/token/0x036CbD53842c5426634e7929541eC2318f3dCF7e) | Testing. Not a network for real buyers. |
| Base | `eip155:8453` | [`0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`](https://basescan.org/token/0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913) | Live mode (on by default on api.satsgate.org; a self-hosted core needs `SATSGATE_X402_CDP=1` and CDP credentials, see [self-hosting](docs/self-hosting.md)). |

`payTo` must be an address you control on Base. The USDC moves from the buyer to that address. Satsgate does not hold a buyer wallet and does not run its own facilitator.

## Buyer side: `satsgate-mcp`

Option 1 (`uv`): no install; your agent client starts it with `uvx satsgate-mcp`. Option 2 (`pip`): `pip install -U satsgate-mcp`, or `pip install -U "satsgate[mcp]"`.

```json
{
  "mcpServers": {
    "satsgate": {
      "command": "satsgate-mcp",
      "env": {
        "SATSGATE_MCP_MAX_PAYMENT_SATS": "100",
        "SATSGATE_MCP_DAILY_MAX_SATS": "500"
      }
    }
  }
}
```

That form needs the `satsgate-mcp` command on your `PATH`. Without `PATH` setup (for example `pip` on Windows), use `"command": "python", "args": ["-m", "satsgate_mcp"]` (`py` on Windows or `python3` on macOS and Linux if `python` is not found). With `uv`, use `"command": "uvx", "args": ["satsgate-mcp"]`. The `env` block is the same. The full configs are in [mcp/README.md](mcp/README.md#install).

Paying also needs `SATSGATE_MCP_NWC_URI` or the USD caps in that env block. Wallet setup is in [mcp/README.md](mcp/README.md).

`remote_list_tools` and `remote_call_tool` call tools on a remote MCP server and pay its price with the same caps. See [Remote MCP servers](mcp/README.md#remote-mcp-servers).

`satsgate-mcp --help` lists the environment variables it reads and exits. `--version` prints the package version. With no arguments it speaks MCP on stdio.

## Packages

| Package | Where |
| --- | --- |
| `satsgate` | [PyPI](https://pypi.org/project/satsgate/) |
| `satsgate-sdk` | [PyPI](https://pypi.org/project/satsgate-sdk/) |
| `satsgate-proxy` | [PyPI](https://pypi.org/project/satsgate-proxy/) and [GHCR](https://github.com/Mike-io-hash/satsgate/pkgs/container/satsgate-proxy) |
| `satsgate-mcp` | [PyPI](https://pypi.org/project/satsgate-mcp/) |

OpenAPI: [https://api.satsgate.org/openapi.json](https://api.satsgate.org/openapi.json). Works with core 0.20.3 or later.

## Status

Beta. Tested end-to-end on mainnet with small amounts.

Open to everyone: accounts, the self-hosted proxy, the SDK, the buyer MCP, and the hosted gate. A new site goes live by itself after a successful origin check and acceptance of the current terms.

Not built yet:

- A TypeScript SDK.

## Security and trust

The account key (`sg_`) is shown once. Rotate it yourself. A restricted key (`sgr_`) cannot change the payout address. An alert email and a signed webhook report security events such as payout changes and account key rotation. The proxy debits the unlock fee only after the origin returns 2xx.

Customer quickstart, including key rotation: [CUSTOMER_QUICKSTART.md](CUSTOMER_QUICKSTART.md#rotate-the-account-key).

Report a security issue as described in [SECURITY.md](SECURITY.md).

## Documentation

- [docs/api.md](docs/api.md), [docs/referrals.md](docs/referrals.md) and the [flow diagrams as text](docs/diagrams/README.md)
- [docs/self-hosting.md](docs/self-hosting.md). The `docs/deploy-*.md` files are release notes for operators. Sellers do not need them.
- [docs/x402-design.md](docs/x402-design.md)
- [CUSTOMER_QUICKSTART.md](CUSTOMER_QUICKSTART.md)
- [cli/README.md](cli/README.md), with [protect on Cloudflare Workers](docs/deploy-cloudflare.md)
- [sdk/python/README.md](sdk/python/README.md)
- [proxy/README.md](proxy/README.md), with [deploying it on Fly.io](docs/deploy-fly.md) or [on a VPS, Render, Railway or Cloud Run](docs/deploy-anywhere.md)
- [mcp/README.md](mcp/README.md)
- [Terms](https://satsgate.org/terms)
- [CHANGELOG.md](CHANGELOG.md)
- [BETA.md](BETA.md)
- [STATUS.md](STATUS.md)
- Health: https://api.satsgate.org/health
- Manifest: https://api.satsgate.org/.well-known/satsgate.json

## Contributing and support

Support: [SUPPORT.md](SUPPORT.md). Development setup: [CONTRIBUTING.md](CONTRIBUTING.md). Source: [https://github.com/Mike-io-hash/satsgate](https://github.com/Mike-io-hash/satsgate).

## License

Apache-2.0. See [LICENSE](LICENSE).

If `python` is not found, use `python3` on macOS and Linux, or `py` on Windows.
