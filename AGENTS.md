# Satsgate: guide for agents

Satsgate puts a paywall in front of an HTTP API or a remote MCP server. Buyers pay the seller's wallet directly, in Lightning (L402) or USDC on Base (x402), on the same 402. No KYC and non-custodial. A short index of the docs is in [llms.txt](https://satsgate.org/llms.txt).

## Set up a seller

Run this in the seller's project folder. It does not prompt and prints one JSON object on `stdout`. `stderr` may carry progress events, one JSON object per line (for example `lud21_checked`); read the result from `stdout`.

Option 1 (`uv`):

```bash
uvx satsgate init --json --lightning-address merchant@pay.example --accept-terms
```

Option 2 (`pip`):

```bash
pip install satsgate
python -m satsgate init --json --lightning-address merchant@pay.example --accept-terms
```

In the rest of this file, `satsgate ...` stands for `uvx satsgate ...` (Option 1) or `python -m satsgate ...` (Option 2). Use the one you started with. The plain `satsgate ...` form works only when the `satsgate` command is on your `PATH`. `python -m satsgate ...` works the same on Windows, macOS and Linux. If `python` is not found, use `python3` (macOS, Linux) or `py` (Windows).

Until the next release, some commands that `init` prints at the end start with `uvx` or with plain `satsgate`, whichever way you started it. If you chose Option 2, run them as `python -m satsgate ...` (and `python -m satsgate_proxy ...` for the proxy).

- Default mode is `proxy`: a separate process in front of the API, no code changes. Other modes: `--mode protect` (inside a FastAPI, Starlette or MCP Python app), `--mode sdk` (your own code), `--mode gate --public-url https://api.example.com` (buyers pay at the hosted gate and get a receipt; HTTP APIs only).
- For a remote MCP server sold through the proxy or `protect`, add `--kind mcp`.
- Prices: `--price /weather=15`, `--price /stats=free`. Without them, every path or tool costs 10 sats, and `/health`, `/docs`, `/openapi.json`, `/robots.txt` and `/favicon.ico` are free.
- USDC is optional: `--usdc` (real USDC on Base), `--usdc=test` (Base Sepolia), `--usdc=off`.
- Start the proxy, Option 1 (`uv`): `uvx --env-file .env satsgate-proxy --config satsgate-proxy.yaml`.
- Start the proxy, Option 2 (`pip`): `satsgate-proxy` does not read `.env` by itself in this release, so load `.env` first. macOS and Linux: `set -a; . ./.env; set +a`, then `python -m satsgate_proxy --config satsgate-proxy.yaml`. Windows PowerShell: `Get-Content .env | ForEach-Object { if ($_ -match '^(SATSGATE_[A-Z0-9_]+)=(.*)$') { Set-Item -Path "Env:$($Matches[1])" -Value $Matches[2] } }`, then `python -m satsgate_proxy --config satsgate-proxy.yaml`.
- Read the setup back with `uvx satsgate status --json` or `python -m satsgate status --json`. Change a price with `uvx satsgate price` or `python -m satsgate price`.
- JSON fields include `status`, `files`, `catalog`, `test_402`, `terms`, `start_command`, `next_steps` and `action_required`. Do what `action_required` says; each item names the command.
- Exit codes: 0 done, 1 the API or the network failed, 2 usage, 3 a human has to decide, 4 rate-limited.

## Secrets

- Never ask anyone for a seed phrase, a private key or a recovery phrase. Satsgate never needs one.
- `.satsgate/account.env` holds the account key (`sg_`). `.env` holds `SATSGATE_API_KEY` (`sgr_`, restricted) and `SATSGATE_ORIGIN_SECRET`. Do not print them, commit them or paste them in chat.
- The USDC connect link in `.satsgate/connect-link.txt` is for the owner to open. Do not paste it in chat.

## Money

- `uvx satsgate try` (Option 1) or `python -m satsgate try` (Option 2) shows a Lightning invoice for a real payment (10 sats by default) to the owner's own Lightning Address. The owner pays it from their wallet and sees the demo request unlock. Ask the owner before running it.
- Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. Requests paid in USDC: at least US$0.001, until batch settlement exists. The first 500 paid unlocks per UTC month are free.
- To add prepaid balance, run `uvx satsgate topup --sats 1000 --json` (Option 1) or `python -m satsgate topup --sats 1000 --json` (Option 2) (Lightning, minimum 1,000 sats), then `topup --check --json` with the same prefix until `status` is `paid`. For USDC (minimum US$1), an agent that signs x402 payments runs `topup --usd 1.00 --json` with the same prefix, signs the offer within about 60 seconds, and runs the printed `next_command` with `--payment-signature-file`. The API calls `POST /v1/topup/lightning` and `POST /v1/topup/usdc` do the same with the account key. See [CUSTOMER_QUICKSTART.md](https://github.com/Mike-io-hash/satsgate/blob/main/CUSTOMER_QUICKSTART.md).

## Buyer agents

Use [`satsgate-mcp`](https://github.com/Mike-io-hash/satsgate/blob/main/mcp/README.md) to read a 402, pay inside the spending caps you set, and retry with proof of payment. Set the spending caps before paying.

## Where to read more

- [README](https://github.com/Mike-io-hash/satsgate/blob/main/README.md), [CLI guide](https://github.com/Mike-io-hash/satsgate/blob/main/cli/README.md), [API reference](https://github.com/Mike-io-hash/satsgate/blob/main/docs/api.md), [proxy](https://github.com/Mike-io-hash/satsgate/blob/main/proxy/README.md), [hosted gate](https://github.com/Mike-io-hash/satsgate/blob/main/gate/README.md), [referrals](https://github.com/Mike-io-hash/satsgate/blob/main/docs/referrals.md).
- `docs/x402-design.md` is a historical document and partly out of date.
- `docs/deploy-core-*.md` and similar files are operator release notes, not seller instructions.
