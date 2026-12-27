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
pip install -U satsgate
python -m satsgate init --json --lightning-address merchant@pay.example --accept-terms
```

In the rest of this file, `satsgate ...` stands for `uvx satsgate ...` (Option 1) or `python -m satsgate ...` (Option 2). Use the one you started with. The plain `satsgate ...` form works only when the `satsgate` command is on your `PATH`. `python -m satsgate ...` works the same on Windows, macOS and Linux. If `python` is not found, use `python3` (macOS, Linux) or `py` (Windows).

- After a project is installed, any linked machine opens its complete Project Menu. Entering the project folder is only needed to install with `init`. `--project` selects a project, including when its folder is on another linked machine; pass `--machine` when it is installed on more than one machine.
- Default mode is `proxy`: a separate process in front of the API, no code changes. Other modes: `--mode protect` (inside a FastAPI, Starlette or MCP Python app), `--mode sdk` (your own code), `--mode gate --public-url https://api.example.com` (buyers pay at the hosted gate and get a receipt; HTTP APIs only).
- For a remote MCP server sold through the proxy or `protect`, add `--kind mcp`.
- Prices: `--price /weather=15`, `--price /stats=free`. Without them, every path or tool costs 20 sats, and `/health`, `/docs`, `/openapi.json`, `/robots.txt` and `/favicon.ico` are free. `price /weather=15 /stats=free --json` sets prices; `/old=remove` deletes a row; `--default 12` changes the price of everything not listed (listed routes keep their price); `--dry-run` writes nothing.
- If the API does not listen on `http://127.0.0.1:3000`, pass `--upstream http://127.0.0.1:PORT` (or its public URL). When no routes are found, `action_required` has `catalog_not_detected` with the command to run again.
- Deploy targets: `--target fly` (the proxy on Fly.io; needs `--upstream` with a public https URL) or `--target cloudflare` (a Python app on Cloudflare Workers; implies `--mode protect`). `target.commands` lists what to run, in order.
- USDC is optional: `--usdc` (real USDC on Base), `--usdc=test` (Base Sepolia), `--usdc=off`.
- Start the proxy, Option 1 (`uv`): `uvx satsgate-proxy --config satsgate-proxy.yaml`.
- Start the proxy, Option 2 (`pip`): `python -m satsgate_proxy --config satsgate-proxy.yaml`. It reads `./.env` by itself (a variable already set in the environment wins).
- The commands in `next_steps`, `action_required` and `error.fix` follow the way you started `init` (`uvx satsgate ...` or `python -m satsgate ...`).
- Read the setup back with `uvx satsgate status --json` or `python -m satsgate status --json`. Change a price with `uvx satsgate price` or `python -m satsgate price`.
- JSON fields include `status`, `files`, `catalog`, `test_402`, `terms`, `start_command`, `next_steps` and `action_required`. Do what `action_required` says; each item names the command.
- Exit codes: 0 done, 1 the API or the network failed, 2 usage, 3 a human has to decide, 4 rate-limited.
- To list every command with the prefix you started with, run `uvx satsgate help --json` (Option 1) or `python -m satsgate help --json` (Option 2). It prints one JSON object and needs no account or network. Every CLI JSON object also includes `menu_command`, that same command for the way you started the CLI. `satsgate` with no subcommand on a terminal opens the Satsgate Dashboard when an account exists outside a project folder, the Project Menu inside a project folder, or a short welcome when there is no account yet. `satsgate menu` does the same. `satsgate help` is still the full command list.
- `satsgate email you@example.com` registers an optional alert email. `satsgate email --remove` deletes it. `satsgate site` lists hosted gate sites; `satsgate site delete SLUG --yes` removes one.
- `satsgate usdc --json` connects a wallet for USDC on Base on the whole account. `status` is `pending` while the owner still has to open the saved link, or `connected` when a wallet is already verified. `satsgate usdc --check --json` only reads that state and never creates a link. Do not re-run without `--check` while a link is pending; a new link invalidates the previous one.
- Start the proxy on another port with `satsgate-proxy --listen 127.0.0.1:8081` (or `python -m satsgate_proxy --listen 127.0.0.1:8081`). If the port is taken, the proxy exits 3.

## Update

Update before you set up a seller if Satsgate was installed earlier. From `satsgate` 0.16.0 on:

```bash
python -m satsgate update --check --json
python -m satsgate update --json
```

`--check` changes nothing; `status` is `update_available` or `up_to_date` (exit 0 for both). `update --json` updates the packages and the version in `docker-compose.satsgate.yml`, `fly.toml` or a Cloudflare `pyproject.toml` in this folder, with a backup in `.satsgate/backups/`, without a question. It never restarts or deploys anything, and never changes `.env`, `~/.satsgate/account.env` or `satsgate-proxy.yaml`. What a person must still do (restart or redeploy) is in `action_required`: ask the owner before you restart or redeploy anything that serves buyers. Use `--no-files` if the owner does not want those files changed. Errors carry `error.code` and the exact `error.fix` command. With uv: `uvx satsgate update --json`.

Older than 0.16.0 (no `update` command). Option 1 (`uv`): run `uvx satsgate@latest --version` once, then use `uvx satsgate ...` as before. The proxy and the MCP server are separate tools: `uvx satsgate-proxy@latest --help`, `uvx satsgate-mcp@latest --version`. Option 2 (`pip`):

```bash
pip install -U satsgate satsgate-sdk satsgate-proxy
python -m satsgate --version
```

Add `satsgate-mcp` if it is installed. With `uv pip`, run `uv pip install -U ...`. For `uv tool install` use `uv tool upgrade satsgate`; for pipx use `pipx upgrade satsgate`. The steps for the files are in the [CLI guide](https://github.com/Mike-io-hash/satsgate/blob/main/cli/README.md#update).

## Secrets

- Never ask anyone for a seed phrase, a private key or a recovery phrase. Satsgate never needs one.
- The account key (`sg_`) lives in the user folder (`~/.satsgate/account.env` on Linux and macOS, `%USERPROFILE%\.satsgate\account.env` on Windows), never in a project folder. `.env` holds `SATSGATE_API_KEY` (`sgp_`, the project key) and `SATSGATE_ORIGIN_SECRET`. Do not print them, commit them or paste them in chat.
- The USDC connect link in `.satsgate/connect-link.txt` is for the owner to open. Do not paste it in chat.

## Money

- `uvx satsgate try` (Option 1) or `python -m satsgate try` (Option 2) shows a Lightning invoice for a real payment (10 sats by default) to the owner's own Lightning Address. The owner pays it from their wallet and sees the demo request unlock. Ask the owner before running it. As an agent, run `try --json` with the same prefix and your `--lightning-address`: it returns at once with `status` `awaiting_payment`, the invoice and a `check_command`. Show the invoice to the owner, then run the `check_command` until `status` is `paid`. `--wait` makes it wait for the payment (the invoice is one JSON line on stderr).
- Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. Requests paid in USDC: at least US$0.001, until batch settlement exists. The first 500 paid unlocks per UTC month are free.
- To add prepaid balance, run `uvx satsgate topup --sats 1000 --json` (Option 1) or `python -m satsgate topup --sats 1000 --json` (Option 2). With `--json` it returns at once with `status` `pending`, the `invoice` and a `check_command`; it does not wait for the payment. Run `topup --check --json` (same prefix) until `status` is `paid`, or add `--wait` to the first command to make it wait up to `--timeout` seconds (600 by default). `--no-wait` still works. Lightning, minimum 1,000 sats. For USDC (minimum US$1), an agent that signs x402 payments runs `topup --usd 1.00 --json` with the same prefix, signs the offer within about 60 seconds, and runs the printed `next_command` with `--payment-signature-file`. The API calls `POST /v1/topup/lightning` and `POST /v1/topup/usdc` do the same with the account key or a machine key. See [CUSTOMER_QUICKSTART.md](https://github.com/Mike-io-hash/satsgate/blob/main/CUSTOMER_QUICKSTART.md).
- `referral --json` shows the referral link; `referral --use CODE --json` adds a code. Errors are `{code, message, fix}` in `error`.
- With `--json`, an unknown flag returns one JSON error (`error.code` `invalid_arguments`, exit 2) instead of usage text. Always pass `--json`.

## Buyer agents

Use [`satsgate-mcp`](https://github.com/Mike-io-hash/satsgate/blob/main/mcp/README.md) to read a 402, pay inside the spending caps you set, and retry with proof of payment. Set the spending caps before paying.

## Where to read more

- [README](https://github.com/Mike-io-hash/satsgate/blob/main/README.md), [CLI guide](https://github.com/Mike-io-hash/satsgate/blob/main/cli/README.md), [API reference](https://github.com/Mike-io-hash/satsgate/blob/main/docs/api.md), [proxy](https://github.com/Mike-io-hash/satsgate/blob/main/proxy/README.md), [hosted gate](https://github.com/Mike-io-hash/satsgate/blob/main/gate/README.md), [referrals](https://github.com/Mike-io-hash/satsgate/blob/main/docs/referrals.md).
- `docs/x402-design.md` is a historical document and partly out of date.
- `docs/deploy-core-*.md` and similar files are operator release notes, not seller instructions.

If `python` is not found, use `python3` on macOS and Linux, or `py` on Windows.
