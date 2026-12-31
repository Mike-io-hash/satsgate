# satsgate

Charge AI agents in Lightning and USDC on the same 402. Payments go straight to your wallet. 500 free unlocks a month.

No node to run, and no custody: the buyer pays the seller's wallet. After 500 free unlocks in a UTC month, each paid unlock debits a fee from a prepaid service balance. Fee per paid request, from your prepaid sats balance: 2 sats, or 10% of the price if lower. Requests paid in USDC: at least US$0.001, until batch settlement exists.

`satsgate init` takes a merchant from nothing to a self-hosted paywall config. It opens a free account, saves the account key in `~/.satsgate/account.env`, asks for a Lightning Address, creates the project key (`sgp_`), writes `.env` and `satsgate-proxy.yaml`, and checks the paywall with a real 402. That check does not pay, verify, or settle. It also reads whether the Lightning Address advertises LUD-21 verify.

![Animated diagram of satsgate init in proxy mode, as a person runs it. Optionally, before init, you can pay a demo paywall yourself: one real 10-sat payment to your own address. You run uvx satsgate init, choose how to charge, add your Lightning Address, and init opens a free account saved in ~/.satsgate/. You confirm the prices in one table, init checks that an unpaid request gets a 402 and nothing is paid, writes the config with secrets in .env, and you start the proxy behind your public URL.](https://raw.githubusercontent.com/Mike-io-hash/satsgate/main/docs/diagrams/cli.svg)

<details>
<summary>Text version of the satsgate init diagram</summary>

```mermaid
sequenceDiagram
    participant Y as You
    participant I as satsgate init
    participant API as Satsgate API
    participant F as Your project folder
    opt Optional: pay a demo paywall yourself
        Y->>I: satsgate try (real 10-sat payment to your own address)
    end
    Y->>I: 1. Run uvx satsgate init
    I->>Y: 2. Choose how to charge
    Y->>I: 3. Add your Lightning Address
    I->>API: 4. Free account, saved in ~/.satsgate/
    API-->>I: Account key
    I->>Y: 5. Confirm prices, one table
    I->>API: 6. Test 402 check: nothing is paid
    API-->>I: 402 with price
    I->>F: 7. Config written, secrets in .env
    Y->>Y: 8. Start the proxy behind your public URL
```

</details>

Terms: https://satsgate.org/terms. Source: https://github.com/Mike-io-hash/satsgate. API reference: https://github.com/Mike-io-hash/satsgate/blob/main/docs/api.md.

It does not ask for a seed, a private key, or a recovery phrase. It does not hold sats or USDC. The account key is not copied into the project `.env`. The project `.env` holds `SATSGATE_API_KEY` (`sgp_`, the project key) and `SATSGATE_ORIGIN_SECRET`.

Run `init` in your project folder. Pick one option and stay with it. After a project is installed, any linked machine opens its complete Project Menu without entering that folder. Entering the project folder is only needed to install with `init`. `--project` selects a project, and `--machine` when it is installed on more than one machine. Do not run `init` in your home folder to install a project: the Satsgate account lives in `~/.satsgate`. On a real terminal, `init` in the home folder of a machine that already has an account opens the Satsgate Dashboard. Re-running `init` with no extra flags in an already-installed project folder opens that project's Project Menu.

Option 1 (`uv`):

```bash
uvx satsgate init
```

Option 2 (`pip`):

```bash
pip install -U satsgate
python -m satsgate init
```

`python -m satsgate ...` works the same on Windows, macOS and Linux and needs nothing on your `PATH`. If `python` is not found, use `python3` (macOS, Linux) or `py` (Windows). The plain `satsgate ...` form works only when the `satsgate` command is on your `PATH`, which is not the case after `uvx` and may not be the case after `pip` (on Windows, the `Scripts` folder is often not on `PATH`). In the rest of this file, `satsgate ...` stands for `uvx satsgate ...` (Option 1) or `python -m satsgate ...` (Option 2): use the one you started with.

The commands that `init` prints (the start command, the next steps, `action_required`, `error.fix` and the referral line) follow the way you started it: `uvx satsgate ...`, `python -m satsgate ...`, or `satsgate ...` when that command is on your `PATH`.

Six commands:

- `satsgate try` pays a demo paywall once, to your own Lightning Address, so you see a real 402 paid and unlocked before you configure anything of your own.
- `satsgate init` writes the config for your API or your remote MCP server, or sets up a site on the hosted gate (`--mode gate`). `init --ref <code>` attaches a referral code. A code that is not found does not stop setup.
- `satsgate price` shows or changes a price.
- `satsgate status` reads the setup back. `status --accept-terms` accepts the current terms version when an earlier version still counts.
- `satsgate topup` adds prepaid balance to the account: Lightning with a QR for a person, JSON for an agent, and USDC for agents or wallets that sign x402 payments. `status` warns when the balance is low.
- `satsgate referral` prints your referral link and referred accounts. `satsgate referral --use <code>` adds a code. `--json` prints one object and does not prompt. Errors are `{code, message, fix}` in `error`. `detail` and `fix` stay at the top level.

Details: [docs/referrals.md](https://github.com/Mike-io-hash/satsgate/blob/main/docs/referrals.md).

## Try it

Once you have a Lightning Address, this takes about five minutes. It needs no API of your own and no project folder: it makes one real 10-sat payment to your own Lightning Address.

Option 1 (`uv`):

```bash
uvx satsgate try
```

Option 2 (`pip`):

```bash
pip install -U satsgate
python -m satsgate try
```

`try` opens or reuses the free account in `~/.satsgate/`, sets your Lightning Address, and mints a restricted key for this run only. A demo origin, the proxy, and a buyer run in the same process. Nothing listens on a port. The buyer asks `GET /hello`, gets a 402 for 10 sats (`--sats` sets 1 to 1000), and the terminal shows the invoice and a QR a phone camera can scan (`--no-qr` hides it).

The payment is real. The sats go to your own Lightning Address. Pay from a different wallet than the one behind that address, because some wallets cannot pay their own invoice. When the address advertises LUD-21 verify, `try` sees the payment by itself. Otherwise it asks for the payment preimage from the paying wallet. After the unlock it prints the demo response and the free unlocks left this month, then revokes the restricted key. It writes only under `.satsgate/`.

An agent cannot scan a QR for its owner. It gets the invoice and checks later:

```bash
satsgate try --json --no-wait --lightning-address merchant@pay.example
satsgate try --check <payment_hash> --json
satsgate try --check <payment_hash> --preimage <hex> --json
```

`--no-wait` never prompts, even on a terminal. It returns `status` `awaiting_payment`, the `challenge` (`invoice`, `payment_hash`, `invoice_expires_at`), and a `check_command`. The macaroon stays in `.satsgate/try.json` inside the project folder, or in `~/.satsgate/try.json` when the current folder is not the project folder, and is not printed. `--check` reads the status once. While the invoice is unpaid it returns `pending` (with `retry_after_seconds`), `expired`, `preimage_required`, or `preimage_rejected`, and it does not mint a key or use a free unlock. A confirmed payment whose access window ended before it was unlocked returns `expired` with `unlock_window_ended`. Nothing is minted or debited. Once the payment is confirmed, `--check` sends one `GET /hello` through the same in-process proxy as interactive mode, prints the demo origin's response, and uses one free unlock. The core debits that unlock only after the origin answers 2xx, and only once for that payment. A repeat check returns the saved response with `already_unlocked: true` and uses nothing more. The core, not the local file, decides that the payment was already unlocked.

`schema_version` stays 1 and `status` stays `paid`. Inside `paid`: `seconds` (a number, or null on a repeat check), `origin_response` (the demo origin's JSON), `unlocked` (true after a confirmed check or an interactive unlock), `already_unlocked` (true when this payment was already unlocked), and `free_unlocks_left` (an integer, or null when the quota was not read or was not saved). Interactive mode uses the same `paid` fields. `.satsgate/try.json` gains `unlocked`, with `origin_response`, `free_unlocks_left`, and `unlocked_at`. A file written by 0.2.0, without `unlocked`, still unlocks once. If the unlock succeeded and that record was not saved, a later check returns `paid` with `origin_response: null`, `free_unlocks_left: null`, and the warning `origin_response_not_saved`. With `--json`, `try` returns at once, like `--no-wait`, and saves the pending payment in `.satsgate/try.json`. Add `--wait` to wait for the payment when the address advertises LUD-21 verify: the invoice is then one JSON line on stderr (`{"event": "invoice", ...}`) and the result is on stdout. `--no-wait` is accepted and changes nothing with `--json`. A person on a terminal still waits.

## API or MCP

Human mode asks what you are charging for. Agent mode defaults to `--kind api`.

```bash
satsgate init --json --lightning-address merchant@pay.example --kind mcp --price deep_search=21 --price ping=free
```

`--kind mcp` writes one route with `methods: [POST, DELETE]` on `--mcp-path` (default `/mcp`) and `signal: in_band`. Every tool costs 20 sats (`default: {price_sats: 20, access: per_request}`) unless the table says otherwise; `initialize`, `tools/list`, and other MCP messages are forwarded free. Before the table, `init` calls `initialize` and `tools/list` on the upstream (default `http://127.0.0.1:8000`) and lists each tool; it never calls a tool. `--price NAME=SATS` or `--price NAME=free` sets one tool, and `--price '*=15'` changes the default. `--paid-tool NAME=SATS` is the same as `--price NAME=SATS`. Changed in 0.5.0: tools not named are charged the default price too; a config from 0.4 (default free) is kept on a re-run. The check is an unpaid `tools/call` through the in-memory proxy, and `route` in the JSON lists the tools. The resource of a paid tool is `route:mcp:<tool>`.

## Price table

Without `--path`, `init` writes a price table:

- Every path costs 20 sats (`/**`, methods GET, POST, PUT, PATCH, DELETE, `access: per_request`).
- `/health`, `/docs`, `/openapi.json`, `/robots.txt`, and `/favicon.ico` are in `free_paths`. Free paths are checked first, so a free path always wins.
- The routes your API publishes are listed too. `init` reads, in order, `/openapi.json`, `/swagger.json`, `/v3/api-docs`, `/docs/openapi.json`, `/api/openapi.json`, and `/swagger/v1/swagger.json` on the upstream (without `--upstream`, first `http://127.0.0.1:3000`, then `http://127.0.0.1:8000`, the uvicorn default; the first that answers is used), with a 3-second timeout per request and 8 seconds in all. It only reads; your code does not change. `/items/{id}` becomes `/items/*`, and the document it found is made free. Up to 500 routes are listed.
- Without a published list, the table starts with `/**` only and the warning `catalog_not_detected`. Add routes by hand, or start your API and run `init` again.
- `init --redetect` reads the list again and keeps the price of every route still published. If it finds nothing (the API does not answer, the URL is wrong, or the list is empty), nothing is written and your saved prices stay as they are: `--json` returns `status: "redetect_failed"`, `error.code` `catalog_not_detected`, exit 1, and a `fix`. The same holds for an MCP server and for the hosted gate.

Human mode shows the table once, with a number on every row. Type `6=15` or `/weather=15` to set a price (a space works too: `/weather 15`), `/stats=free` to make a route free, `/old=remove` to drop a row, and `default=25` to change the price of every other path. Separate several changes with commas (`6=15, /stats=free`); if one of them is wrong, nothing changes. `u` turns USDC on or off, and Enter on an empty line confirms. The help line under the table uses a route from your own table. `/weather/**=20` prices everything under `/weather` that has no price of its own. Above 30 routes, the table groups them by first segment (`[1] /weather/**  12 routes  10 sats`); type a group number to open it, or `all`. `/**` cannot be free: free paths always win, so nothing would be charged.

Agents pass the same changes as flags: `--price /weather=15`, `--price /stats=free`, repeatable. A bad value stops before any account is opened (exit 2 `bad_price`) and the message says how to write it. The JSON lists every row in `catalog` (`target`, `kind`, `price_sats`, `free`, `source`, `usdc`, `path`) and what was read in `detection` (`source` `openapi`, `tools_list`, `kept`, or `none`, with `url`, `count`, and `detail`). In the `init --json` output, `route` with `scope: "default"` is the price row for every unlisted path; the full table is in `catalog` (`prices_in: "catalog"`).

The YAML carries an `# init-checksum:` line. Edit the file freely: after an edit, `init` keeps it as it is and still does the account, the Lightning Address, `.env`, and the terms (`config: kept_edited`, warning `config_kept_edited`, no test 402). Only a run that needs the YAML changed (`--price`, `--usdc`, `--upstream`, `--public-url`, `--path`, `--redetect`, `--mcp-path`) stops with exit 3 `file_exists`, changes nothing, and lists the lines to paste or the command to move the file aside. A file that is not a proxy config is never used (exit 3 `file_exists`). A re-run on an unedited table keeps it and only changes USDC (`config: kept`); a person sees the table once and keeps it with Enter. A kept table with no listed routes is read again from the upstream, and `--redetect` reads it again on purpose (`config: redetected`). A re-read keeps USDC, the default price, the paths you made free, and the price of every route still published. A config written by satsgate 0.2 to 0.4 is kept as it is (`config: kept_legacy`), and `--path PATH` still writes that single-route config (one GET route at 10 sats).

## Lightning Address

When the Lightning Address is missing, or does not advertise LUD-21 verify, `init` and `try` list providers that advertised LUD-21 verify on a given date. Human mode prints the list. Agent mode adds `address_options` (`checked_on`, `providers`) and a `next_steps` line. The list is alphabetical and is not an endorsement. It can change: the live check on your own address is what counts. In human mode, `init` offers to try another address after a negative check, up to three times. The YAML does not change.

## Status

```bash
satsgate status
satsgate status --json
satsgate status --check-address
```

`status` shows the account (`key_preview` and fingerprint, never the key), the Lightning Address, the last LUD-21 check from `.satsgate/last-check.json`, the free unlocks left and when they reset, the prepaid balance, paid unlocks in the last 24 hours, the routes from `satsgate-proxy.yaml` with USDC on or off, and whether the proxy answers `GET /healthz` on its local address. `--check-address` checks the address again with one unpaid invoice; nothing is paid or debited. `--config` reads another YAML. It warns when the prepaid balance is low or the free quota is nearly used up (`warnings`: `balance_low`, `free_quota_low`, `balance_zero`). JSON adds `balance_advice` (the server's advice, or null), `low_balance`, and an `action_required` entry whose command is the exact `satsgate topup` command. A zero balance with no free unlocks left is exit 3. Exit codes: 0 fine, 1 the API or the network failed, 2 usage (for example no account here), 3 something needs a decision (no address, an address without LUD-21 verify, a suspended account, terms not accepted, USDC on a route without a verified EVM payee, a rejected key, or a zero prepaid balance with no free unlocks left).

## Top up

`satsgate topup` adds prepaid balance to the account, in every setup mode, from any folder. It reads `SATSGATE_ACCOUNT_KEY` from `~/.satsgate/account.env`, or this machine's key from `~/.satsgate/machine.env`, or from `--account-env PATH`. It does not read `.env` and it does not search parent folders. It checks that key with `GET /v1/client` before it creates an invoice or an offer, so a mistyped key cannot open a different account. It never prints the account key or the payment secrets, and it never signs a payment.

A person runs `satsgate topup`. It shows the account id and fingerprint and the prepaid balance, then asks Lightning or USDC and an amount. The amounts and any bonus come from `GET /v1/plans` (the minimum, ten times the minimum, then each bonus tier). Lightning prints a QR and the invoice and waits until the payment is confirmed. Ctrl-C stops the wait; the invoice stays valid and nothing was added. Run `satsgate topup` again to resume that invoice, or `satsgate topup --new` to drop it. `--no-qr` hides the QR. For USDC, choose `2`, then `n` to see the x402 command with the server minimum. An unavailable minimum gives a labeled example. Enter `?` instead of `n` for the same command plus optional Base mainnet wallet funding links. Neither choice creates an offer or opens a browser. Check the network on the offer before using any real funds.

An agent passes `--json` and is never asked. `satsgate topup --sats 1000 --json` returns at once with `status` `pending`, `retry_after_seconds` and `check_command`; it does not wait. Add `--wait` to wait for the payment (up to `--timeout`). `--no-wait` is accepted and changes nothing with `--json`. `satsgate topup --check --json` reads the saved invoice once. `--check --preimage` plus 64 hex characters finishes a payment whose wallet does not report it. With no amount and no saved invoice, the result is exit 2 `amount_required`, and `options` lists `methods`, `min_sats`, `min_usd`, and `suggested_sats` when `GET /v1/plans` can be read.

An unpaid Lightning invoice is saved in `~/.satsgate/topup.json` (mode 0600) with its macaroon. The macaroon is never printed. A later run with no amount, or with the same `--sats`, resumes that invoice. A different `--sats` while it is unpaid is exit 3 `pending_exists`. `--new` deletes the file and creates another. A USDC top-up does not use that file.

USDC is two steps, and the offer lasts about 60 seconds. `satsgate topup --usd 1.00 --json` returns `status` `awaiting_signature`, `next_command`, and `offer` (`usd`, `usd_atomic`, `network`, `asset`, `pay_to`, `expires_at`, `expires_in_seconds`, `payment_required`, `sats`, `msat_credit`, `bonus_bps`, `testing`, `x402_mode`). Sign `offer.payment_required`, save the signed value, and run `satsgate topup --usd 1.00 --payment-signature-file signed-payment.txt --json`. `PATH` of `-` reads the value from standard input. An empty file or a file over 16 KB is exit 2. A test-network offer adds the warning `usdc_test_network`.

Flags: `--sats N`, `--usd X`, `--json`, `--wait`, `--no-wait`, `--check [PAYMENT_HASH]`, `--preimage HEX`, `--timeout SECONDS` (default 600), `--no-qr`, `--new`, `--account-env PATH`, `--payment-signature-file PATH`, `--api-url URL`. `--sats` and `--usd` together, `--preimage` without `--check`, `--payment-signature-file` without `--usd`, and `--check` with an amount or `--new` are exit 2.

Exit codes: 0 paid, or pending with no error (`--no-wait`, `--check` still unpaid, `awaiting_signature`); 1 the API, the network, or a facilitator step failed; 2 usage (missing or bad amount, incompatible flags, no account, a restricted key, a bad API URL, nothing saved to check); 3 attention (expired, still waiting when `--timeout` ends, key rejected, preimage required or rejected, `pending_exists`, account suspended, paid service paused, region unavailable, too many unpaid invoices, or a USDC offer or signature error); 130 Ctrl-C. The invoice stays valid after Ctrl-C and after a timeout.

With `--json`, or when stdin or stdout is not a terminal, every run prints one JSON object and does not prompt. Keys, in order: `schema_version`, `ok`, `status`, `exit_code`, `api_url`, `method`, `account`, `amount`, `invoice`, `offer`, `paid`, `balance`, `options`, `check_command`, `next_command`, `retry_after_seconds`, `next_steps`, `action_required`, `warnings`, `error`, `menu_command`. `schema_version` is 1. `ok` is true when `exit_code` is 0. `status` is `paid`, `pending`, `awaiting_signature`, `expired`, `interrupted`, `usage`, `failed`, or `attention`. `account` is `client_id`, `key_preview`, and `fingerprint`. `error` is `code`, `message`, and `fix`, or null. `options` is set only for `amount_required` when the plans can be read.

## Terms

On a server that asks for terms acceptance, `init`, `try`, and `status` take `--accept-terms`. A person running `satsgate init` is asked right after the account is created, before keys, files, prices, or a site, with the vendor declaration and a link to the terms. If they say no, setup goes on and they are asked once more before the test 402 (on the hosted gate, before the site is created). `satsgate try` asks once, after the account is ready and before the invoice. An agent is never asked, and nothing is recorded without `--accept-terms`: at each of those two points `init --json` adds an `action_required` event (one JSON line on stderr, repeated in `events`) with `reason: terms_not_accepted`, `point` (`after_account`, `before_check`, or `before_site`), the version, the link, and the exact command. JSON output adds `terms`: `version`, `accepted`, `can_charge`, `grace_until`, and `next_step` (null on a server that does not ask).

When the account cannot charge yet, `init` and `try` keep the setup, skip the test 402 or the invoice, and end with exit 0, `status: "terms_required"`, and the next step (`init --json` also sets `fix` to the full command with `--accept-terms`). On the hosted gate no site is created until the terms are accepted. `status` lists `terms_not_accepted` under warnings and exits 3. Both add the item to `action_required` with the exact command. An existing account inside the grace period keeps working and sees the date. `satsgate status --accept-terms` accepts for the account. In a terminal, `status` ends with `Status: OK.` or `Status: needs attention (...)`.

## Human and agent

Human mode prompts when stdin is a terminal and `--json` is not set. It asks what you are charging for (API or MCP), the Lightning Address, whether to also accept USDC when no wallet is connected yet, and shows the price table. Each step prints one line that says what happens and why. The proxy signature check is a flag (`--framework`). Agent mode (`--json`, or stdin that is not a terminal) never prompts. It prints one JSON object on stdout and notes on stderr. A missing Lightning Address is exit 2 and names `--lightning-address`.

```bash
satsgate init --json --lightning-address merchant@pay.example
satsgate init --json --lightning-address merchant@pay.example --usdc=test
satsgate init --docker --framework fastapi
```

JSON (`schema_version` 1) includes `ok`, `status`, `exit_code`, `api_url`, `kind`, `account` (`client_id`, `key_preview`, `fingerprint`, `reused`), `payee_lightning_address`, `usdc` (`enabled`, `connect_link_file`, `expires_at`, and since 0.5.0 `status` on, off, or pending, `mode`, `wallet_verified`), `files`, `route`, `config`, `catalog`, `detection`, `test_402`, `lud21`, `address_options`, `start_command`, `next_steps`, `action_required`, `warnings`, and `error`. `config_backup` is present only when a backup was made. Since 0.5.3, `usdc` adds `expires_at_iso` (the same time as `expires_at`, in UTC), and `action_required` lists what only the owner can finish, each as `{reason, detail, command}`: `terms_not_accepted`, `usdc_pending`, `env_not_gitignored`, `env_is_group_readable`. Exit codes do not change for them. Since 0.8.0, `events` lists the `lud21_checked` and `action_required` events (each is also one JSON line on stderr), `lud21.checked` is `at_address` when the address was checked as it was typed, and `--mode gate` adds `gate`. A failed run keeps `catalog` and `detection`, and its `next_steps` repeat the fix. `status`, `error`, `next_steps`, `action_required` and `warnings` are on every JSON result. If the API does not listen on `http://127.0.0.1:3000`, pass `--upstream http://127.0.0.1:PORT` (or its public URL). When no routes are found, `action_required` has `catalog_not_detected` with the command to run again. Deploy targets: `--target fly` (the proxy on Fly.io; needs `--upstream` with a public https URL) or `--target cloudflare` (a Python app on Cloudflare Workers; implies `--mode protect`). `target.commands` lists what to run, in order. When `init --target fly` replaces a local `satsgate-proxy.yaml` it wrote, it keeps the old file as `satsgate-proxy.yaml.bak` (or `.bak.1`, `.bak.2`, …) and the JSON adds `config_backup`. A key is shown as `sg_…`, `sgm_…`, `sgp_…`, or `sgr_…` plus the last four characters, and as a fingerprint. The connect link is not a JSON field.

`satsgate help` lists every command with a short description, spelled the way you started the CLI (`uvx satsgate ...`, `python -m satsgate ...` or `satsgate ...`). `satsgate help --json` prints the same list as one JSON object. Running `satsgate` with no subcommand on a terminal opens that same list as a numbered menu (`satsgate menu` does the same). A pipe, a script, or `--json` does not prompt: it prints the list and exits 0. Every JSON result adds `menu_command`, the `help --json` command for this invocation.

`satsgate email you@example.com` registers an optional alert email (`PUT /v1/client/alert-email`). The API sends a confirmation link. `satsgate email --remove` deletes it. `satsgate site` lists hosted gate sites; `satsgate site delete SLUG` asks before it deletes, and a non-interactive run must pass `--yes`.

On a terminal, `satsgate price` with no changes opens the price editor, including in a hosted gate folder. A route that the API did not publish is still saved, with a `route_not_detected` warning. `satsgate status` says when the proxy is not running, when an in-app paywall was not checked, or when a hosted gate site is not live yet, and it spells warning codes as plain sentences.

## LUD-21 check

Right after the Lightning Address is typed or passed, before any account is created, `init` asks the address provider for a test invoice (LNURL-pay, at the smallest amount it accepts) and reads its LUD-21 `verify` link once. Nothing is paid; the invoice expires by itself. That request comes from this machine, so the provider sees its IP. A person sees the answer at once and can type another address. An agent gets a `lud21_checked` event and `lud21` with `checked: "at_address"`. A new or changed address must exist before anything is saved. If the provider says it does not exist, `init` stops with `lightning_address_not_found` (exit 2), for the saved address too. If the provider does not answer (`lightning_address_unreachable`) or is limiting requests (`provider_rate_limited`, with `retry_after_seconds` when it says), `init` stops with exit 1 for a new or changed address. Nothing is changed, and a person can type another address. For the address already saved, a provider that does not answer is not a stop: nothing is said here and the check below still runs; it says nothing more when it agrees.

After the test 402, `init` asks the core once for the status of that unpaid test invoice. It is a read: nothing is paid, nothing is debited, and no second invoice is created. The answer shows whether the Lightning Address advertises LUD-21 verify.

- `lud21.supported: true`: a person can pay the QR from any Lightning wallet, and the proxy confirms the payment without a preimage.
- `lud21.supported: false` and the warning `lud21_not_supported`: agents can still pay, because they send the preimage. A person who pays the QR from a wallet that does not show the preimage cannot finish. To accept those payments, use a Lightning Address that advertises LUD-21 verify. `init` and `status` both exit 0 for it.
- `lud21.supported: null` and the warning `lud21_not_checked`: the check did not get an answer. Run `satsgate init` again to check.

The check never fails `init` and does not change the exit code. `lud21` is `null` when `init` stopped before the check, for example when the test 402 failed. Human mode prints the same sentence after the Lightning Address.

```json
"lud21": {
  "supported": false,
  "detail": "The Lightning Address does not advertise LUD-21 verify. Agents can still pay: they send the preimage. A person who pays the QR from a wallet that does not show the preimage cannot finish. To accept those payments, use a Lightning Address that advertises LUD-21 verify."
},
"warnings": ["lud21_not_supported"]
```

Exit codes: 0 done, 1 the API or the network failed, 2 usage, 3 a human has to decide, 4 rate-limited. A 429 includes `retry_after_seconds` and is not retried.

## Files

| Path | Mode | Contents |
| --- | --- | --- |
| `.satsgate/` | 0700 | directory |
| `~/.satsgate/account.env` | 0600 | `SATSGATE_ACCOUNT_KEY` |
| `~/.satsgate/machine.env` | 0600 | `SATSGATE_MACHINE_KEY` |
| `.satsgate/.gitignore` | | `*` |
| `.env` | 0600 when created here | `SATSGATE_API_KEY`, `SATSGATE_ORIGIN_SECRET` (hosted gate: `SATSGATE_ORIGIN_SECRET` only) |
| `satsgate-gate.json` | | hosted gate: the site, the paths it sells, and the free paths; no secrets |
| `satsgate-proxy.yaml` | | proxy config, no secrets |
| `.satsgate/connect-link.txt` | 0600 | wallet link (both modes; a person also sees it once on screen) |
| `.satsgate/last-check.json` | 0600 | last LUD-21 result for `status`; a cache, not listed in `files` |
| `.satsgate/try.json` | 0600 | the pending `try` for `--check` inside the project folder, with its macaroon and, after the unlock, the saved origin response |
| `~/.satsgate/try.json` | 0600 | the pending `try` when the current folder is not the project folder |
| `~/.satsgate/topup.json` | 0600 | the unpaid top-up for `--check` and resume, with its macaroon (never printed) |

A second run reuses the account saved in `~/.satsgate/` without asking (`--new-account` opens another) and keeps the saved Lightning Address: a person presses Enter, an agent leaves out `--lightning-address`. A YAML init did not write is not overwritten (see above), nor is a foreign snippet (exit 3 `file_exists`). A different `SATSGATE_*` value is exit 3 `env_conflict`, and the message names the fix: `--replace-api-key` for a `SATSGATE_API_KEY` the API refuses (checked before any account is opened), or removing the line. If `.env` has a `SATSGATE_API_KEY` that works but `~/.satsgate/account.env` is missing, `init` does not open another account: a person is asked, and an agent gets exit 3 `account_key_missing` with a `fix` that ends in `--replace-api-key`. When the test 402 fails because the Lightning Address provider did not answer or refused, the message says so and gives `satsgate init --lightning-address NEW --replace-lightning-address`. The address is trimmed, a `lightning:` prefix is dropped, and spaces or a second `@` are refused. A symlink is refused. On Windows the run finishes and warns `permissions_not_restricted`; WSL is the supported way to get owner-only files.

## USDC payments: Base network only

USDC payments use Base only. Ethereum mainnet, Polygon, Solana, Arbitrum, and any other chain are not accepted.

| Network | Network id | Circle USDC contract | Status |
| --- | --- | --- | --- |
| Base Sepolia (testnet) | `eip155:84532` | [`0x036CbD53842c5426634e7929541eC2318f3dCF7e`](https://sepolia.basescan.org/token/0x036CbD53842c5426634e7929541eC2318f3dCF7e) | Testing. It is not a network for real buyers. |
| Base | `eip155:8453` | [`0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`](https://basescan.org/token/0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913) | Live mode (on by default on api.satsgate.org; a self-hosted core needs `SATSGATE_X402_CDP=1` and CDP credentials, see [self-hosting](https://github.com/Mike-io-hash/satsgate/blob/main/docs/self-hosting.md)). |

`payTo` must be an address you control on Base. The USDC moves from the buyer to that address. Satsgate does not hold a buyer wallet and does not run its own facilitator.

USDC from `init`: when the EVM wallet is already verified, a new table has USDC on in live mode (`x402: true`, `x402_mode: live`) and the review screen shows it as one line that `u` turns off. If this API does not take real USDC yet and no flag asked for it, `init` goes on with Lightning only and warns `usdc_live_unavailable`. Without a verified wallet, human mode asks once ("Also accept USDC on Base? You need to connect a wallet (about 2 minutes)"). Yes prints the one-time connect link, waits while you connect (up to 10 minutes, checking every 3 seconds), and turns USDC on by itself; Enter goes on without it.

Agents: `--usdc` (live), `--usdc=test` (Base Sepolia), `--usdc=off`. Without a verified wallet, `--usdc` writes the link to `.satsgate/connect-link.txt` (0600, never printed), leaves USDC off, sets `usdc.status` to `pending` (the top-level `status` stays `ready`), and adds the exact command to run after connecting. A person gets the same file too, with its expiry, and the rerun command without `--json`. `--want-usdc` still works as `--usdc=test` and warns `want_usdc_renamed`. Paying a test offer is a step for a buyer agent (`satsgate-mcp-pay`), with the key on the buyer's machine. Test mode is free.

`satsgate usdc` connects a wallet to the **account** (once). `--check` reads the state and never creates a link. `--replace` connects a different wallet. `--json` saves the link to `~/.satsgate/connect-link.txt` (0600), never prints it, and returns `connect_link_file` and `connect_expires_at`. Per project, turn USDC on or off with `price` (press `u`) or `init --usdc[=test|=off]`.

A re-run does not turn USDC off by itself. On a table `init` wrote, `--usdc=off` turns it off. On a 0.4 config, delete the YAML and run `init` again with `--usdc=off`. It is regenerated and the keys are reused. Manual edits to the YAML are lost. To keep them, remove the route's `x402` and `x402_mode` lines and restart the proxy instead.

Lightning has no test network. A paid Lightning request moves real sats to the merchant's own address.

## Start

Run this from the folder where `init` wrote `satsgate-proxy.yaml` and `.env`.

Option 1 (`uv`):

```bash
uvx satsgate-proxy --config satsgate-proxy.yaml
```

Option 2 (`pip`). The proxy reads `./.env` by itself (a variable already set in the environment wins):

```bash
python -m satsgate_proxy --config satsgate-proxy.yaml
```

`--docker` writes `docker-compose.satsgate.yml` and prints `docker compose -f docker-compose.satsgate.yml up`. You can add `-d` (`docker compose -f docker-compose.satsgate.yml up -d`) to run it in the background on a server. The compose file uses the public image `ghcr.io/mike-io-hash/satsgate-proxy` tagged with the installed proxy version. The container only runs the proxy. It receives live config with the installation key (`SATSGATE_API_KEY`, the `sgp_` key) from the environment or the mounted `.env`. You do not run `init` again inside that container. The registered machine in Satsgate is always the machine where `init` ran. The generated service listens on `0.0.0.0`; the YAML written for `uvx` stays on `127.0.0.1`. Inside the container, an upstream on `127.0.0.1` or `localhost` is rewritten to `host.docker.internal` (with `extra_hosts: host.docker.internal:host-gateway` for Linux), so the app on the host must listen on an address Docker can reach, such as `0.0.0.0`. Other hosts are left as they are. With `--docker`, `start_command` and the first next step are the `docker compose` command.

## Inside a Python app

A FastAPI or Starlette app can skip the proxy: put `@paid(sats=10)` under the route decorator of each priced route, and add `app = protect(app)`. An MCP tool (`MCPServer` in `mcp` 2.x, `FastMCP` in `mcp` 1.x) uses `@paid_tool(sats=10)` and `protect(mcp.streamable_http_app())`. Both come from `satsgate`. `protect` reads `SATSGATE_API_KEY` from the environment or from `./.env`: start the app from this folder, for example `uvicorn app:app` (or `python -m uvicorn app:app`, which works when `uvicorn` is not on your `PATH`). See [Charge from inside a Python app](https://github.com/Mike-io-hash/satsgate/blob/main/proxy/README.md#charge-from-inside-a-python-app).

`satsgate init` asks how you will charge when you run it yourself in a new folder. `--mode proxy` (the default) writes the proxy config. `--mode protect` or `--mode sdk` writes `satsgate-prices.json` and ends with one block to paste and, for protect, one command to run (`uvicorn main:app` or `uvicorn server:app`). `--prices-out` chooses another prices file, and the block to paste names it. An agent passes `--mode` and `--json` and is not asked.

A re-run with `--mode protect` or `--mode sdk` keeps a prices file that loads and is of the same kind (`config: kept`): the table starts from your prices, `--price` flags go on top, and `--redetect` reads your API again and keeps USDC, the default price, the paths you made free, and the price of every route still published (`config: redetected`). A prices file that cannot be read, or is for the other kind (`"kind": "mcp"` when this run prices an API, or the reverse), is never overwritten: a person can type another file name, and an agent gets exit 3 `file_exists` with the fix.

## Hosted gate

```bash
satsgate init --mode gate --public-url https://api.example.com
satsgate init --json --mode gate --public-url https://api.example.com --lightning-address merchant@pay.example --accept-terms
```

Buyers pay on `https://gate.satsgate.org/<site>/<route>` and repeat the request at your API with `Satsgate-Receipt`; your app only checks that receipt. HTTP APIs only: for an MCP server, use `--mode protect` or the proxy. A person who picks the hosted gate for an MCP server is offered protect, then the proxy, on the spot; an agent gets exit 2 `gate_api_only` and `fix` with the `--mode protect` command.

`init --mode gate` asks for the Lightning Address, creates the account, asks for the terms, then the public https URL of your API (`--public-url`) and the site name (`--site`, default the folder name). It creates the site, writes its secret to `.env` as `SATSGATE_ORIGIN_SECRET` before anything else, sells the routes your API publishes at their prices (free rows are not sold; paths not listed are not sold, and your server serves them as it does today), and writes `satsgate-gate.json` (the site, the paths it sells, and the free paths; no secrets). The same USDC on Base question and flags as the other modes apply. No restricted `sgr_` key is minted: the site is managed with the account key or a machine key in `~/.satsgate`.

On your server, `pip install -U satsgate` and add two lines after you create your FastAPI or Starlette app:

```python
from satsgate import gate_receipts
app = gate_receipts(app)
```

Deploy it with `satsgate-gate.json` in the folder your server starts from and `SATSGATE_ORIGIN_SECRET` in its environment (the value is in `.env`). Your server makes its own `.satsgate/` folder there for receipts, so do not copy yours: it holds your project key. If the disk is read-only, pass a store path it can write: `gate_receipts(app, store=SqliteReceiptStore('/tmp/receipts.sqlite3'))`, with `SqliteReceiptStore` from `satsgate_sdk.receipts`. Then run `satsgate init --mode gate` again. It checks your server (`GET /.well-known/satsgate-check`), and the site goes live. Until then `init` ends with `status: origin_check_needed`, and says why: no server yet, a server with another secret, or an address that is not the server you deployed. An agent gets that step in `action_required`. A re-run never creates a second site: it finds the site by `--site`, by `satsgate-gate.json`, or by the same `--public-url`. `--rotate-secret` makes a new site secret and saves it in `.env`; your server needs the new value. JSON adds `gate`: `site`, `gate_url`, `origin_url`, `status`, `live`, `routes`, `free`, `added`, `updated`, `not_in_table`, `not_sold`, `default_sats`, `origin_check`, `why_not_live`, `terms_applied`, `secret`, and `usdc`. Every stop has a code and, when there is one, a `fix` command: `missing_public_url`, `slug_taken`, `site_limit` (3 sites per account), `route_limit` (200 routes per site), `no_routes`, `env_conflict`, `payee_flagged`; terms not accepted end with `status: terms_required`. Stops happen before the site is created whenever they can. `satsgate status` shows the site, its routes, whether it is live, and whether `.env` holds the site secret (warnings `gate_secret_not_in_env` and `gate_secret_mismatch`).

## Change a price

```bash
satsgate price                                   # show the table; on a terminal, edit it (Enter saves)
satsgate price /weather=15 /stats=free           # set a price, make a route free
satsgate price deep_search=25 old_tool=remove    # MCP tools work the same way
satsgate price --default 12                      # everything not listed (/** or *)
satsgate price /weather=20 --dry-run --json      # what would change, nothing written
satsgate price --public-url https://api.example.com  # set the public HTTPS URL for USDC on a proxy
```

On a terminal, `satsgate price` with no arguments opens the same editor as `init` and saves when you press Enter on an empty line; in a script, in a pipe or with `--json` it prints the table. Pass --public-url https://... (with --project <name> from another linked machine) to set or update the public HTTPS URL used for USDC on a proxy. `satsgate price` edits the chosen project's prices: the prices file for protect and SDK (the one `init` recorded, or `--prices`), or `satsgate-proxy.yaml` for the proxy (or `--config`), or the stored configuration in Satsgate when you are away from the project folder. Inside the project folder it needs no network and no account. From another linked machine it uses the stored configuration in Satsgate, which needs the network and a machine key. It checks the table with the same rules as `init`. Current proxy, `protect`, and SDK apps apply saved prices automatically while they run. Restart or redeploy only for an older version or a manual file edit. Cloudflare Workers still needs a redeploy because the prices file is bundled with the Worker. In a folder set up with `init --target cloudflare` it edits `src/satsgate-prices.json` and says `Redeploy to apply it: uvx --from workers-py pywrangler deploy`.

On the hosted gate, `satsgate price` changes the site itself with one call to the Satsgate API, using the account key or a machine key in `~/.satsgate`, so it needs the network. The change is live at once, with nothing to restart, and `satsgate-gate.json` is rewritten; `gate_receipts` reads it again by itself. There is no default price on the hosted gate (`gate_no_default`).

It never rewrites a `satsgate-proxy.yaml` you edited by hand: it stops with exit 3 `config_edited` and the file stays as it is. `--json` prints one object: `status` (`shown`, `updated`, `unchanged`, `dry_run`, or on an error `usage`, `not_set_up`, `file_invalid`, `config_edited`, `symlink_refused`), `mode`, `kind`, `file`, `changes` (`target`, `before`, `after`, and `removed: true` when a row was deleted), `pinned` (the listed routes that kept their price when `--default` changed), `catalog`, `restart_required`, `restart_command`, `next_steps`, `action_required`, `warnings`, and `error` (`code`, `message`, and `fix` when there is one). `/old=remove` deletes that row. `--default N` changes the price of everything not listed; listed routes keep their price. Exit 0 on success, 2 for a price or target that is not valid (`bad_price`, status `usage`; with `--json` it is in the object too), and 3 when nothing is set up (`no_config`, `no_prices`, fix `satsgate init`), the file cannot be used (`prices_file_invalid`, `config_edited`), or it is a symlink.

## Deploy

- [Deploy the proxy on Fly.io](https://github.com/Mike-io-hash/satsgate/blob/main/docs/deploy-fly.md)
- [Deploy a Python app with protect on Cloudflare Workers](https://github.com/Mike-io-hash/satsgate/blob/main/docs/deploy-cloudflare.md)
- [Deploy the proxy anywhere](https://github.com/Mike-io-hash/satsgate/blob/main/docs/deploy-anywhere.md)

## Update

From `satsgate` 0.16.0 on, one command updates everything: the Satsgate packages, however you installed them (`pip`, `uv pip`, `uvx`, `uv tool` or `pipx`), and the version in the files `init` wrote in this folder.

```bash
python -m satsgate update
```

With uv: `uvx satsgate update`. It shows what will change and asks once. `--check` only looks, `--dry-run` shows the exact commands, `--yes` skips the question, `--json` is for agents, `--no-files` updates only the packages. It keeps a copy of each file it changes in `.satsgate/backups/` and never changes `.env`, `~/.satsgate/account.env` or `satsgate-proxy.yaml`. It does not restart or deploy anything: it prints the commands for that.

If your version is older than 0.16.0, or the command says it cannot update this install, run the line that matches how you installed Satsgate:

| You use | Update with |
|---|---|
| Option 2 (`pip`), in a virtual environment | `pip install -U satsgate` |
| `uv pip install` | `uv pip install -U satsgate` |
| Option 1 (`uv`), `uvx satsgate ...` | `uvx satsgate@latest --version` |
| `uv tool install satsgate` | `uv tool upgrade satsgate` |
| `pipx install satsgate` | `pipx upgrade satsgate` |

`uvx` reuses the copy it cached the first time; `uvx satsgate@latest --version` fetches the newest one. The proxy and the MCP server are separate tools for `uvx`: `uvx satsgate-proxy@latest --help`, `uvx satsgate-mcp@latest --version`. With pip, name the packages to update them all: `pip install -U satsgate satsgate-sdk satsgate-proxy` (add `satsgate-mcp` if you use it), then `python -m satsgate --version`.

After an update, restart the proxy or your app: a running process keeps the version it started with. By hand, the files `init` wrote move like this:

- Docker: change the image tag in `docker-compose.satsgate.yml` to the `satsgate-proxy` version that `--version` prints, then run `docker compose -f docker-compose.satsgate.yml pull` and `docker compose -f docker-compose.satsgate.yml up -d`.
- Fly: change the tag in the `image = "..."` line of `fly.toml`, then run `fly deploy --ha=false`.
- Cloudflare: change `satsgate==...` in `pyproject.toml`, then run `uvx --from workers-py pywrangler deploy`.
- Render, Railway and Cloud Run have no local file: change the tag of `ghcr.io/mike-io-hash/satsgate-proxy` where you set the image when you created the service, and redeploy. Cloud Run: `gcloud run services update my-proxy --image ghcr.io/mike-io-hash/satsgate-proxy:<version>`.

The image for a new version can appear a few minutes after the PyPI release; `satsgate update` leaves the tag as it is until the image exists. On a terminal, once a day, Satsgate prints one line when a new version is out; `SATSGATE_NO_UPDATE_CHECK=1` turns it off.

## Contributors' note

To build the image yourself, use `proxy/Dockerfile` from the repo. From a checkout: `pip install -e sdk/python -e proxy -e cli`.

`--framework fastapi`, `express`, or `nginx` copies the proxy signature check (an HMAC check of `X-Satsgate-Signature`). A client that can reach your server directly must fail closed. The Caddy file in the package is a note, not an HMAC check. It is not the origin check of the hosted gate (`POST /v1/sites/{slug}/verify-origin`), which proves you control a site.

If `python` is not found, use `python3` on macOS and Linux, or `py` on Windows.
