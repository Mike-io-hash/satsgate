# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

CLI `satsgate` 0.19.5, `satsgate-proxy` 0.22.4, and core 0.23.5. Adjustments from the Windows and Linux retest of CLI 0.19.4. `satsgate-sdk` stays at 0.12.2. `satsgate-mcp` stays at 0.15.2. Hosted gate stays at 0.15.9.

### Added
- Core stores optional `public_url` on schema 1. Older CLIs and proxies that omit the field keep the stored value.
- Proxy mode can set the public URL from `satsgate price`, the price editor (`url=https://...`), and `satsgate price --public-url`.
- When USDC is on without a public URL, local and remote `status` show `USDC pending` and keep Lightning healthy.

### Fixed
- Enabling USDC without a public URL no longer writes `public_base: ""` with `x402: true`, and a later price edit no longer turns USDC off.
- An owned proxy config that already has that broken pair is healed on proxy start so Lightning keeps working.

## [Landing page] - 2026-12-31

Public landing page (`satsgate.org`) update. No package, API, or database changes.

### Added
- `https://satsgate.org/robots.txt` serves a robots.txt that allows every path.
- The landing page, including referral (`?ref=`) pages, has Open Graph tags (`og:title`, `og:description`, `og:type`, `og:url`, `og:site_name`) that reuse the current page title and description.

## [0.23.4] - 2026-12-30

CLI `satsgate` 0.19.4, `satsgate-proxy` 0.22.3, and core 0.23.4. Adjustments from the Windows and Linux retest of CLI 0.19.3. `satsgate-sdk` stays at 0.12.2. `satsgate-mcp` stays at 0.15.2. Hosted gate stays at 0.15.9.

### Added
- Core stores optional `last_sync_warning` and `project_folder` on each installation. Older proxies and CLIs that omit these fields keep working.
- The Dashboard has an orange `Dashboard actions` card with `f) refresh`. The remote Project Menu also accepts `f` to reload.
- `docs/deploy-anywhere.md` includes a `Without Docker (systemd)` section for a pip install on a Linux VPS.

### Fixed
- When USDC is on and `server.public_base` is missing, the proxy still applies prices, routes, and the service URL, keeps x402 off, records `usdc_needs_public_url`, and logs one WARNING. Remote `status` shows a `Sync:` line instead of `Applied revision`.
- Pending redetect uses exponential backoff (60 s, 5 min, 15 min) so a failed apply cannot flood the origin with `/openapi.json` probes.
- The `Add a new project` block for another machine always shows `python -m satsgate init`, then `python3 -m satsgate init`.
- After approving a link code, Linked machines stays on the confirmation with `m)` and `d)` cards.
- `To start charging` prints the proxy start command once and points buyers at the deploy guide.
- Inside a project folder, the closing card is `Next`: this folder opens the Project Menu, and `cd ~` opens the Dashboard.
- Remote `status` shows a clean yellow `! Proxy not running` card with the real project folder when it is known.
- Remote `service-url` and `rename` print `No changes.` and do not write when the value is unchanged. Remote `rename` updates the Project Menu card immediately.
- `a) account` shows the real mode and status of a project that lives on another machine.
- Remote Fly deploy files use the `satsgate-proxy` version, wrap cleanly, and print the preview without rewriting `satsgate-proxy`.

### Changed
- The Dashboard come-back line is `To come back later, open a terminal and run <prefix>.` in orange, using this machine's real prefix.
- Generated `docker-compose.satsgate.yml` sets `restart: unless-stopped`. An unedited compose file from an older CLI updates; a hand-edited file is left alone.

## [0.23.3] - 2026-12-27

Core 0.23.3. Per-machine invocation metadata, per-installation Docker and pending requests, and the saved `account.env` location (machine name and folder path only). Additive database migration. No new environment variables.

### Added
- Machines may report how Satsgate is invoked (`uvx`, `module`, or `script`), whether `python` exists, and installed package versions. Older clients that omit these fields keep working.
- Each installation may report whether it uses Docker Compose. `GET /v1/installations` includes saved `mode`, `kind`, `uses_docker`, and the installation `last_seen_at`.
- Pending `update`, Fly/Cloudflare deploy-file, and project-key rotation requests are stored per installation and applied when that machine next runs Satsgate or when that installation polls.
- The account stores the machine name and folder path of `~/.satsgate/account.env`. The `sg_` key itself is never stored or returned. Existing accounts backfill this the next time the machine that holds `account.env` talks to Satsgate.
- `GET /v1/client` includes `account_env_machine` and `account_env_path` when they have been saved.

## [Package release] - 2026-12-27

CLI `satsgate` 0.19.2, `satsgate-proxy` 0.22.1, `satsgate-sdk` 0.12.1, and `satsgate-mcp` 0.15.2. Unified 11-option Project Menu from any linked machine, per-machine command prefixes, machine-key commands, and the `account.env` location card. Hosted gate stays at 0.15.9.

### Added
- The complete Project Menu has 11 options. Options 1–9 keep their numbers; 10 is `service-url` and 11 is `rename`. Any linked machine opens that menu for any project without entering the project folder.
- A cyan Start Card explains how to start a stopped service. Docker Compose installations show the compose command. `gate` mode omits the card.
- `satsgate rename` and `satsgate service-url` are first-class commands and accept `--project` and `--machine`.
- Commands that run on a project's machine use that machine's saved prefix, including `python3` when `python` is not installed there.
- Linked machines can run `email`, `referral`, `topup`, `site`, `try`, and `try --check` with the machine key (`sgm_`) when `account.env` is absent.
- On a machine without `account.env`, the `a) account` screen and `account rotate-key` show where the global `account.env` is saved.

### Changed
- Price, `service-url`, and `rename` notices follow this installation's last polling signal. A stopped service is never described as the machine being offline.
- Current proxy, `protect`, and SDK apps apply saved prices while they run. Restart or redeploy is reserved for an older version or a manual file edit.
- Unpaid `topup` invoices are saved in `~/.satsgate`. `try` pending payments away from the project folder are saved there too.
- Dashboard project rows are one per machine. Mode and kind come from the saved installation config.

## [0.23.2] - 2026-12-24

Core 0.23.2. `GET /` returns a short JSON guide, and the 402 `powered_by` block adds `run_in`, `referral_bonus`, and `agent_docs`. No database schema change and no new environment variables.

### Added
- `GET /` returns 200 with a short English JSON guide linking `/docs`, `/openapi.json`, `/health`, and `/.well-known/satsgate.json`. Existing endpoints and `base_url` behavior are unchanged.
- The 402 `powered_by` block keeps `name`, `url`, `install`, and `install_pip`, and adds `run_in`, `referral_bonus`, and `agent_docs`. Older proxies and gates that ignore unknown fields keep working.

## [Package release] - 2026-12-24

CLI `satsgate` 0.19.1, `satsgate-proxy` 0.22.0, `satsgate-sdk` 0.12.0, and hosted gate 0.15.9. Live config sync, remote redetect, service-address discovery, a 20-sat default, and the 0.18.3 retest fixes. `satsgate-mcp` stays at 0.15.1.

### Added
- The proxy, `protect`, and the SDK poll `GET /v1/installations/{id}/config` outbound with the installation key and apply a newer revision without a restart. Without an `sgp_` key they keep the previous file-only or code-only behavior.
- `satsgate price` uploads local price, route, and USDC changes. A manual edit of `satsgate-proxy.yaml` or `satsgate-prices.json` is uploaded so a stale server revision does not overwrite it. Last saved change wins.
- Local and remote Project Menus show `Last change:` and a `redetect` option. `satsgate redetect` is listed in `help --json`.
- Human `init` asks where the service runs when `--upstream` is omitted. Agents never see that prompt.
- Pending detection is shown as a yellow card that distinguishes an unreachable service from a service that answered without a route or tool list.

### Changed
- Detected routes and tools start at 20 sats. `satsgate try` stays at 10 sats.
- Inside a project folder, the Dashboard mini card explains that `satsgate` opens the Project Menu, and that `d` opens the Dashboard.
- `satsgate price` can turn USDC on with `u` when the account wallet is already connected. Without a wallet it points to the Dashboard `c) usdc` command.
- Changing the Lightning Address from `init` asks for confirmation first and never probes an empty address.
- The landing page tells the seller to run `init` in the project folder on the machine where the project runs.

## [Landing page] - 2026-12-24

Public landing page (`satsgate.org`) update. No package, API, or database changes.

### Changed
- Both the default page and referral (`?ref=`) pages replace `Run in your project folder.` with the longer instruction to run `init` on the machine where the project runs, and to link this machine when an account already exists.

## [0.23.1] - 2026-12-23

Core 0.23.1. Two small machine-link and installation-key fixes. No database schema change and no new environment variables.

### Fixed
- A link code cancelled after 5 wrong-token polls frees its per-IP pending slot immediately.
- Repeated `POST /v1/installations` with `reissue_key: true` revokes the previous installation keys and leaves exactly one active key.

### Added
- `PATCH /v1/projects/{name}` with `{"name": "quotes-api"}` renames an active project. Installation rows keep the same project id. Account keys and machine keys may rename; project keys and restricted keys get 403. After a remote rename, the owner machine keeps the old name in its local `projects.json` and `.satsgate/project.json`.

## [Package release] - 2026-12-23

CLI `satsgate` 0.19.0. Global account with machines, one-time link codes, a Dashboard Machines card, remote Project Menu, and USDC connect on a server without a browser. No proxy, SDK, MCP, or gate changes.

### Added
- Each machine stores its own `sgm_` key in `~/.satsgate/machine.env`. Existing `sg_` machines register themselves the first time the Dashboard, `status`, `machines`, or `init` runs.
- `init` on a new machine can link to an existing account with a 15-minute code, approved from `m) machines`. Agents get `status: link_pending` unless they pass `--new-account`.
- `satsgate machines` lists, shows, approves, denies, renames, and removes machines.
- The Dashboard lists machines, then projects. A project on another machine opens a remote Project Menu.
- On a server without a browser, USDC connect shows the link to copy and polls until the wallet is connected.
- After `init`, and after an existing `sg_` machine registers itself, the CLI stores that installation's config in Satsgate so a remote Project Menu can read it.
- Machines screens, the remote Project Menu, and `project list` honor `SATSGATE_API_URL` the same way as the rest of the CLI.

## [0.23.0] - 2026-12-23

Core 0.23.0. Machines, per-machine keys, installations, per-installation configuration, and machine link codes. Additive database migration. No CLI, proxy, SDK, MCP, or gate changes.

### Added
- Machines registered in an account, each with its own `sgm_` machine key, an editable name, and its last connection.
- Installations: one project on one machine, each with its own `sgp_` key. Adding an installation never revokes another.
- Configuration stored per installation, with a revision, the time of the last change, and the machine that made it.
- Machine link codes: short, one use, 15 minutes, cancelled after failed attempts. The new machine receives its own machine key once.
- Registration of existing machines and upload of their current configuration without changing prices.

### Changed
- `POST /v1/projects/{name}/rotate-key` no longer revokes keys that belong to installations.

## [Package release] - 2026-12-22

CLI `satsgate` 0.18.3. Polish from a second real Windows test: a clearer price example, USDC on Base connected from the Satsgate Dashboard, and one-letter navigation between the Project Menu and the Dashboard. No API or database changes; no new dependencies or environment variables; `satsgate-proxy` stays at 0.21.5.

### Added
- `satsgate usdc` (and `c) usdc` in the Satsgate Dashboard's Account actions) connects a wallet to accept USDC on Base for the whole account, with no project folder needed. It shows the wallet that is already connected and never replaces it unless you ask (`--replace`). Agents get `--json` and a `--check` that never creates a new link. It is listed in `help --json`.
- After any command you run from the Project Menu, a cyan `p)` card returns to the Project Menu and an orange `d)` card opens the Satsgate Dashboard; after any Account action in the Dashboard, a `d)` card returns to the Dashboard. Enter exits. Commands you run directly from the shell, with `--json`, or without a terminal never wait for input.
- When you add a route in the price editor that ends like a listed one (for example `/search` when `/v1/tariffs/search` is listed), it is still added, and the editor now says which listed route you may have meant and how to drop the new one.

### Changed
- The price editor's example now prefers a route with more than one segment from your table (for example `/v1/alerts=15`) over a one-segment route such as `/ping`, so it is clear that the full route goes before the price.
- The Project Menu has 8 options: `init --usdc` moved to the Dashboard as `usdc` (a wallet belongs to the account, not to one project). `satsgate init --usdc` keeps working unchanged. Turn USDC on or off for one project with `price` (press `u`) or `init`.
- `satsgate site` with no hosted gate sites now says to open a project folder first (`cd your-project-folder`, then `init --mode gate`), each command on its own line.
- The home-folder error now says `open the SATSGATE DASHBOARD:` and shows its command in the Dashboard orange, so it stands out from the two project commands below it. `price` in the home folder uses the same wording.

### Fixed
- One-line cards (the Dashboard shortcut cards) no longer break their border on terminals narrower than their text; they wrap instead.

## [Landing page] - 2026-12-21

Public landing page (`satsgate.org`) update. No package, API, or database changes.

### Changed
- The landing page's `uv` and `pip` install commands now start with `cd your-project-folder` on both the default page and referral (`?ref=`) pages, while the `Try it first` commands stay runnable from any folder.
- The *In short → Start* line now notes running in your project folder and keeps the referral code in the `pip` command on `?ref=` pages.

## [Package release] - 2026-12-21

CLI `satsgate` 0.18.2. Clear separation between the global Satsgate Dashboard (orange identity) and the per-project Project Menu (cyan identity), plus UX and Windows PowerShell 5.1 fixes. No API or database changes; no new dependencies or environment variables; `satsgate-proxy` stays at 0.21.5.

### Changed
- `python -m satsgate` with no account yet now shows a clean welcome card with `cd your-project-folder` and `init` (or `try`) instead of the full menu.
- The global account screen is now **Satsgate Dashboard** with a distinct Satsgate orange visual identity, showing Lightning Address, USDC on Base, prepaid balance, free monthly quota, alerts email, projects, an `Add a new project` card, and global shortcuts (`t` topup, `e` email, `r` referral, `u` update global packages, `a` account, `s` site). Removed the `m` shortcut that opened the menu outside a project.
- Inside a project folder, **Project Menu** keeps the cyan visual identity with a focused 9-item project menu (`status`, `price`, `init`, `init --usdc`, `init --target fly`, `site`, `update`, `try`, `--version`), a `d` shortcut to the Satsgate Dashboard, and a `--help` footer tip. Global commands (`topup`, `email`, `referral`, `project`, `account`) continue working directly from the CLI and with `--json`.
- Unified the closing card across commands (including `init` error/interrupt exits) to `Go to Satsgate Dashboard: <cli>`.
- Multi-step commands in the Dashboard, `try`, `referral`, and missing-folder errors now include `cd your-project-folder` on separate lines without `&&`, working cleanly in Windows PowerShell 5.1, PowerShell 7, macOS, and Linux.

### Fixed
- Non-gate projects (`proxy`, `protect`, `sdk`) no longer show a misleading `not live` status in project lists; `live` / `not live` is shown only for hosted gate projects, and project rows no longer wrap `0 free, 0 paid this month` across two lines.
- Running `price`, `status`, or `init` in the home folder no longer tells users to run `init` in their home folder; with an existing account it directs them to the Satsgate Dashboard first, and without an account it directs them into their project folder.
- The interactive price editor now accepts `;` as well as `,` to separate multiple edits on one line.
- `satsgate account` formats whole-sat prepaid balances with a thousands separator (e.g. `1,400 sats`).
- `satsgate project` highlights the full `Next:` command in cyan instead of only the prefix.

## [Package release] - 2026-12-21

CLI `satsgate` 0.18.1. Polish from a real from-scratch Windows test of the global account. No API or database changes; no new dependencies or environment variables; `satsgate-proxy` stays at 0.21.5.

### Fixed
- Running `init` in your home folder no longer treats it as an old-format folder and no longer moves your account file. `init` in a home folder that is not a project now stops with the steps to create a project folder.
- A Lightning Address that already belongs to another account now says what to do next, and that the new account was saved.
- Ctrl+C in `init` and in every other command ends with one short line instead of a traceback (exit 130).
- Going back from `protect` to `proxy` (or the other way) from the `init` menu no longer fails with `--prices-out needs --mode protect or --mode sdk`. Your prices are carried over, and the folder remembers the mode it ended in.
- `satsgate account` shows the balance like `topup` does, with the paid unlocks it buys, and lists your projects.
- `satsgate price` draws one prices table, in cyan, instead of two.
- `protect` and `sdk` no longer print a proxy-only public URL note.

### Changed
- `status` in an old-format folder prints the command for people, not only the agent JSON.
- Outside a project, the account panel offers `m` for the main menu; inside a project the menu points to `satsgate account`.
- `topup`, `price`, `account` and `project` show the project header inside a project folder; `topup` shows the account as `sg_…XXXX`.
- `project` lists projects in the same columns as the account panel and ends with the subcommands.
- `init`: clearer Check line, the command to start a proxy that is not running, a line saying OpenAPI has no prices, a basic-table notice when no API is found, a warning before the USDC link, and the intro is not printed twice.
- `try` explains that two accounts at the same wallet provider usually settle internally, and prints the `--check` command on Ctrl+C.

## [Package release] - 2026-12-18

CLI `satsgate` 0.18.0, `satsgate-proxy` 0.21.5, and core 0.22.2. One Satsgate account for every project on this computer, a project dashboard, and the 2026-12-18 terms. No API or database changes; no new dependencies or environment variables.

### Added
- A global account in the user folder (`~/.satsgate/` on Linux and macOS, `%USERPROFILE%\.satsgate\` on Windows). The account key is never written into a project folder.
- Projects under that account: `satsgate project list|create|status|payee|rotate-key|delete`, `satsgate account`, and `satsgate account rotate-key`.
- `satsgate --project <name>` from any directory, using the local folder map in `~/.satsgate/projects.json`.
- A clean cut for folders that still use the 0.17 format (one account per folder). Nothing is migrated in silence: a person chooses, and an agent gets `legacy_folder_format` with the exact commands.
- Hosted gate terms dated 2026-12-18, covering accounts and projects. The 2026-12-10 text stays at `https://satsgate.org/terms/2026-12-10`.

### Changed
- `satsgate init` creates or reuses the global account, then creates a project and writes the project key (`sgp_`) to `.env`.
- Outside a project folder, `satsgate` and `satsgate status` show the account card and the project list.
- Inside a project folder, the menu and project views show `Project <name> · account <preview> · Mode <mode>`.
- Cards for the menu, status, prices, and top-up use cyan titles and borders. Saved prices use a green card. USDC `on` is green and `off` is red.
- `satsgate` 0.18.0 requires `satsgate-proxy>=0.21.5`.

### Fixed
- `satsgate-proxy` 0.21.5 stops cleanly on Ctrl+C, including the Windows shutdown path, and prints `satsgate-proxy: stopped.`
- `satsgate topup` says `Cancelled. Nothing was created.` when Ctrl+C happens before an invoice exists.
- `satsgate topup --check` with no unpaid top-up tells a person to run `satsgate topup`.

## [Package release] - 2026-12-18

CLI `satsgate` 0.17.1, `satsgate-proxy` 0.21.4, core 0.22.1 and connect page 0.18.5. Clarity and visual fixes from a real Windows test. No API, database, SDK, hosted gate, or MCP changes; no new dependencies or environment variables.

### Changed
- The interactive main menu uses the same visual identity as `satsgate help` (cards, cyan commands) on a color terminal. Plain output is unchanged.
- `satsgate status` spells every command the way the CLI was started, also on a color terminal.
- `satsgate status` shows the Lightning Address (LUD-21) warning once, in the order problem, impact, fix, with a readable check date such as `checked on 15 Dec 2026`.
- `satsgate status` shows the "proxy is not running" advice once, and no longer prints a doubled `!` before `Status:`.
- `satsgate status` says `Status: OK. Lightning Address not checked yet.` when the address has not been checked.
- `satsgate status` and `satsgate referral` explain that referral credit needs the newer terms, instead of seeming to contradict `Terms: accepted`.
- Terms grace dates are shown as `31 Dec 2026 (UTC)`.
- `satsgate email <address>` says it is waiting for confirmation instead of `Ready.`, and lists the alerts that are actually sent.
- `satsgate site` with no sites shows how to set one up.
- The `usage:` line of `--help` and argument errors uses the way the CLI was started.
- The connect page `/connect/confirm-email` has its own screen for confirming an alert email, without the wallet warnings, and tells a network problem apart from an invalid link.
- Security alert emails and pages describe the full set of alerts, and balance emails point to `python -m satsgate topup`.
- `satsgate` 0.17.1 requires `satsgate-sdk>=0.11.3` and `satsgate-proxy>=0.21.4`, so one upgrade brings everything.

### Fixed
- `satsgate-proxy` 0.21.4 prints the full command to use another port when the port is already in use.
- `satsgate init` in a proxy folder that is already set up no longer ends with `Unexpected error (AttributeError)` after the check.

## [Package release] - 2026-12-18

CLI `satsgate` 0.17.0 and `satsgate-proxy` 0.21.3. No core, hosted gate, SDK, or MCP changes; no new dependencies or environment variables.

### Added
- Interactive main menu when running `satsgate` (or `python -m satsgate` / `uvx satsgate`) with no subcommand in a terminal, plus `satsgate menu` as an alias. Non-terminal and `--json` runs stay non-interactive and return the same list as `satsgate help`, generated from one shared registry.
- `satsgate email <address>` (and `--remove`) to register or remove an optional alert email via `PUT` / `DELETE /v1/client/alert-email`.
- `satsgate site` (`list` and `delete <slug>`, with interactive confirmation and `--yes` for non-interactive runs) to list or remove hosted gate sites.
- Interactive price editor for hosted gate folders when running bare `satsgate price` in a terminal.
- `satsgate-proxy --listen HOST:PORT` option to override the listen address and port from the command line.
- `menu_command` field in every CLI JSON response, spelled with the active invocation style.

### Changed
- Every CLI sub-flow shows only its own section, ends with its own `Ready.` line, and displays a compact `Go to Main Menu` card (or plain line outside a terminal), replacing the `Manage Satsgate` card.
- New or changed Lightning Addresses in interactive `init` ask for an amber factual confirmation (default No) before saving; `--lightning-address` counts as confirmation for agents.
- Re-running `satsgate init` inside an already configured folder prints a concise summary (account, payout, mode, charging process, and one prices line), runs the check, and finishes without re-asking setup questions.
- `init --usdc` and Lightning Address replacement sub-flows print only their own section.
- Clearer status and check wording: prepaid balance shows approximate paid unlocks at the standard 2-sat rate, quota reset dates are human-readable, warnings in human output are plain English sentences, and `status` reports `not charging`, `app not checked`, or `site not live yet` when appropriate.
- Price summaries count both priced routes and free paths; the interactive price editor repeats the Enter-to-finish hint on every prompt; `satsgate price` warns (`route_not_detected`) when pricing a route not published by the API; `init`, `price`, and `status` warn (`restart_to_apply`) when a running local proxy charges a different price than the saved file.
- `satsgate try` clarifies the preimage prompt for non-LUD-21 addresses and exits 0 (JSON `status: "unconfirmable"`) when stopped without a preimage.
- `satsgate-proxy` 0.21.3 catches port-in-use errors before starting uvicorn, prints a clear English message with exit code 3, and silences `httpx`/`httpcore` `INFO` request logs.

### Fixed
- `satsgate site delete` checks the site name before it asks or calls the service, so a malformed name cannot reach another address.
- Re-running `satsgate init` in a hosted gate folder shows whether the site is live and lists its prices.
- `satsgate init --usdc` no longer says Ready when the wallet was not connected.
- The hosted gate summary in init no longer claims unlisted paths are charged and counts the saved free paths.
- `init --usdc` shows the blocked-address message once and reports USDC as on when the wallet was already connected.
- The free-unlocks reset date is always in English.
- `satsgate-proxy` rejects an empty `--listen` value.
- `init --redetect` prints `Routes: reading...` / `Tools: reading...` before running detection so users see progress immediately and even when detection fails.
- `status --json` reports top-level `"kind": "mcp"` for proxy + MCP configurations, and MCP closing text refers to tools and the MCP server instead of routes and API.
- Interactive URL prompts for hosted gate and Fly retry up to 3 times on invalid URLs; Fly explains the public https requirement before prompting and lets Enter stop without touching local files.
- Hosted gate `satsgate price` says the change is saved and goes live once the origin check passes when the site is not live yet.
- Stabilized the malformed referral code test against random minted codes sharing a prefix.

## [0.22.0] - 2026-12-18

Core 0.22.0 and connect page 0.18.4. Additive global-account project model and core/connect polish. No PyPI package changes; existing CLI, proxy, SDK, hosted gate, and MCP versions keep working without changes. Three new optional environment variables with safe defaults (`SATSGATE_PROJECTS_MAX_PER_ACCOUNT`, `SATSGATE_PROJECTS_MAX_PER_DAY`, `SATSGATE_PAYEE_CHECK_CACHE_SECONDS`), all passed through `docker-compose.yml`. Database migration is additive and safe to run more than once (back up `satsgate.sqlite3` before deploying).

### Added
- Projects under one global account (`POST /v1/projects`, `GET /v1/projects`, `GET /v1/projects/{name}`, `GET /v1/project`, `DELETE /v1/projects/{name}`, `POST /v1/projects/{name}/rotate-key`), plus project-scoped Lightning and verified EVM payout addresses (`POST /v1/projects/{name}/payee`, `POST /v1/projects/{name}/payee/evm/challenge`, `POST /v1/projects/{name}/payee/evm`, `POST /v1/projects/{name}/payee/evm/connect`).
- Project API keys (`sgp_`, scope `project`) issued only by the account key (`sg_`), scoped to a single project's paywall, its own hosted-gate sites, its own status (without exposing account balance), payee checks, and requesting account top-up invoices.
- Per-project monthly usage tracking (`free_unlocks` and `paid_unlocks`) included in `GET /v1/projects`, `GET /v1/projects/{name}`, `GET /v1/project`, and `GET /v1/client`.
- Atomic project creation caps (`SATSGATE_PROJECTS_MAX_PER_ACCOUNT=50` active per account and `SATSGATE_PROJECTS_MAX_PER_DAY=20` new per UTC day, returning `409 project_limit`).
- Seller-side geoblock (`451 region_unavailable`) on project creation, project key rotation, and project payout address changes. A suspended or sanctions-flagged account pauses all its projects, and a sanctioned EVM address on any project pauses the entire account.
- Exclusive payout addresses across accounts: a Lightning Address or verified EVM address belongs to at most one account (`409 payee_in_other_account`), while projects in the same account may share it.
- Cached Lightning Address check (`POST /v1/client/payee/check`, cached 10 minutes per address via `SATSGATE_PAYEE_CHECK_CACHE_SECONDS=600`).

### Changed
- Monthly free quota (500 unlocks) is counted per account (`acct:<client_id>`) across all projects.
- LNURL provider rate limits (HTTP 429 or rate-limit JSON errors such as "Too many payment requests") return `502 payee_provider_rate_limited` instead of a generic fetch failure.
- Hosted-gate `activation.reasons` for `origin_not_verified` and `recheck_needed` point to `python -m satsgate init --mode gate` instead of raw API calls.
- Referral install commands include `@latest` (`uvx satsgate@latest init --ref <code>`) and `-U` (`pip install -U satsgate && python -m satsgate init --ref <code>`).
- Connect page 0.18.4 removes the redundant "Continue without" button from the optional alert-email reminder step.

## [0.21.3] - 2026-12-17

Core 0.21.3 and hosted gate 0.15.8. Hardening and concurrency fixes. No new environment variable, no new dependency. The database migration adds nullable columns and indexes and rewrites the key of stored USDC receipts to the new format; it is safe to run more than once.

### Changed
- Stricter receipt binding: a USDC receipt is keyed by network, payer and nonce, and it is only issued for the site, account and route that settled that payment. Anything else is 409 `receipt_conflict`.
- x402 verify and settle are deterministic under repeated and concurrent requests with one `PAYMENT-SIGNATURE`: 409 `x402_in_progress` (retry the same signature after `retry_after_seconds`), 409 `x402_replay` (already settled, it does not unlock again; verify answered 402 before) and 409 `x402_nonce_conflict` (the nonce is in use with a different signature; sign a new authorization). One payment serves one request at a time. A settle of an already settled payment answers 409 `x402_replay` instead of 200.
- USDC top-ups use a collision-free key. If crediting fails after the payment settled, the answer is 502 `topup_grant_pending` with `retry_after_seconds`; sending the same request again credits the payment exactly once.
- Every Lightning unlock on the hosted gate takes the normal service fee and counts toward the free monthly unlocks, also on sites whose USDC rail is in test mode.
- Hosted gate: changing `origin_url` of an approved site puts it back to `pending` until `POST /v1/sites/{slug}/verify-origin` passes for the new origin; then it is approved again by itself. `activation.reasons` says `origin_not_verified` meanwhile.
- Fairer buyer limits: quotes that carry a buyer address no longer count toward the account cap of open challenges, and one buyer address bucket (IPv4 /24, IPv6 /64) can create at most 30 quotes per window across all sellers (429 `buyer_rate_limited`). Hosted-gate Lightning quotes reuse the buyer's open invoice for the whole offer window.
- A suspended account's hosted-gate route answers 403 `account_suspended` on a new quote too, as it already did on receipts.
- Hosted gate 0.15.8: buyer limits count per IPv4 /24 and IPv6 /64 and run before the site lookup; requests that carry a payment do not count toward the per-site limit; a 409 from core keeps its `retry_after_seconds` and `Retry-After`.

## [Package release] - 2026-12-17

`satsgate-proxy` 0.21.2 and `satsgate-sdk` 0.11.3. `satsgate` 0.16.1 and `satsgate-mcp` 0.15.1 are unchanged and pick them up through their pins. No new dependency. Publish `satsgate-sdk`, then `satsgate-proxy` (PyPI, then the GHCR image once `verify-pypi` is green, as in `docs/publishing.md`).

### Changed
- `satsgate-proxy` 0.21.2: a settle answer marked `replay: true` is not a fresh settlement; the origin response is dropped and the buyer gets 409 `x402_replay`. A 409 from core keeps its `retry_after_seconds` and `Retry-After`.
- `satsgate-sdk` 0.11.3: `MemoryReceiptStore` keeps a receipt's use count for 300 seconds after the receipt expires, so the count holds for the whole verification leeway.

## [0.16.1] - 2026-12-16

`satsgate` 0.16.1 (CLI). Pins unchanged: `satsgate-sdk>=0.11.2,<0.12`, `satsgate-proxy>=0.21.1,<0.22`, extra `mcp`: `satsgate-mcp>=0.15.1,<0.16`. No new dependency. `satsgate-sdk`, `satsgate-proxy` and `satsgate-mcp` are unchanged: no new image.

### Fixed
- `init --redetect` never erases your saved prices. When it finds no routes or tools (the API or MCP server does not answer, the URL is wrong, or the list is empty), it changes nothing and says so; `--json` returns `status: "redetect_failed"`, `error.code` `catalog_not_detected`, exit 1, and a `fix`. A bad `--upstream` (not an http or https URL) stops before anything is written (`invalid_upstream_url`, exit 2), so `satsgate-proxy.yaml` is never left invalid.
- Hosted gate: `init --mode gate --redetect` keeps the price of every route that is still published. The first install reads the routes from your public URL (or `--upstream` when you pass it), not from `http://127.0.0.1:3000`. A person always gets the price editor and a Ready line.
- Hosted gate: the first `init --mode gate` attempt records the mode, so a later command without `--mode` never falls back to the proxy. An agent in an unfinished gate folder gets `mode_required` (exit 2) with the full command.
- `init --target fly` writes `fly.toml` and the Fly `satsgate-proxy.yaml` only after the terms are accepted.

### Changed
- A new or changed Lightning Address is checked with its provider before anything is saved. An address that does not exist is refused (`lightning_address_not_found`, exit 2); a provider that does not answer (`lightning_address_unreachable`) or is limiting requests (`provider_rate_limited`, with `retry_after_seconds` when it says) stops with exit 1 and nothing changed. A person can type another address. The address already saved on the account is not blocked when its provider is down.

## [0.16.0] - 2026-12-13

`satsgate` 0.16.0 (CLI). Pins unchanged: `satsgate-sdk>=0.11.2,<0.12`, `satsgate-proxy>=0.21.1,<0.22`, extra `mcp`: `satsgate-mcp>=0.15.1,<0.16`. No new dependency. `satsgate-sdk`, `satsgate-proxy` and `satsgate-mcp` are unchanged: no new image.

### Added
- `satsgate update`: one command updates the Satsgate packages, however you installed them (`pip`, `uv pip`, `uvx`, `uv tool` or `pipx`), and the version in the files `init` wrote in this folder (`docker-compose.satsgate.yml`, `fly.toml`, a Cloudflare `pyproject.toml`), with a copy of each in `.satsgate/backups/`. It checks that the proxy image exists on GHCR before it changes a tag, verifies the result, and prints the commands that restart or deploy the new version (it never restarts or deploys by itself). `--check` only looks, `--dry-run` shows the exact commands, `--yes` skips the question, `--json` is for agents, `--no-files` updates only the packages. `upgrade` works too. It never changes `.env`, `.satsgate/account.env` or `satsgate-proxy.yaml`.
- On a terminal, once a day, one gray line says when a new Satsgate version is out. It never runs with `--json`, in CI or outside a terminal, and never waits for the network. `SATSGATE_NO_UPDATE_CHECK=1` turns it off.

### Changed
- The install hints the CLI prints say `pip install -U` (`pip install -U satsgate-sdk` in `init --mode sdk`, `pip install -U satsgate` in `init --mode gate`).
- The Update sections (`cli/README.md`, `AGENTS.md`, `README.md`, `llms.txt`, the landing page) lead with `satsgate update` and keep the manual commands for versions before 0.16.0. `docs/deploy-anywhere.md` says how to update on Render, Railway and Cloud Run.

## [Docs and landing] - 2026-12-13

Docs and landing page only. No package changes: nothing to publish. `satsgate` 0.15.1, `satsgate-proxy` 0.21.1, `satsgate-sdk` 0.11.2 and `satsgate-mcp` 0.15.1 behave as before.

### Changed
- Every install command for a Satsgate package now has `-U`: `pip install -U satsgate`, `pip install -U satsgate-proxy`, `pip install -U satsgate-sdk`, `pip install -U satsgate-mcp` and `uv pip install -U satsgate-sdk` (landing page, README, the `cli`, `proxy`, `sdk`, `gate` and `mcp` READMEs, `CUSTOMER_QUICKSTART.md`, `docs/deploy-anywhere.md`, `docs/api.md`, `llms.txt` and `AGENTS.md`). Without `-U`, pip keeps a version that is already installed, so a returning user stayed on the old release.

### Added
- An "Update" section in `cli/README.md` and `AGENTS.md`, and a short update line in `README.md`, `llms.txt` and the landing page: how to update with `pip`, `uv pip`, `uvx` (`@latest`), `uv tool` and `pipx`, and how to move the Docker, Fly and Cloudflare files that `init` wrote to the new version.

## [0.15.1] - 2026-12-13

`satsgate` 0.15.1 (CLI). Pins unchanged: `satsgate-sdk>=0.11.2,<0.12`, `satsgate-proxy>=0.21.1,<0.22`, extra `mcp`: `satsgate-mcp>=0.15.1,<0.16`. No new dependency.

### Changed
- The interactive price editor (in `satsgate init` and in bare `satsgate price`) numbers every row. You can change a price by row number or route, with `=` or a space (`6=15`, `/v1/ports=15`), drop a row with `/v1/ports=remove`, set every other path with `default=25`, and send several changes at once separated by commas (all or nothing). The Route/Tool column grows with the longest route (34 to 64 characters). The examples use a route from your own table. In a grouped table, a number with a price changes the row with that number on screen; a bare number still opens the group. Spaces around `=` are ignored (`6 = 15`).
- In the `satsgate init` editor, `remove` now deletes the row, detected routes included, the same as `satsgate price` since 0.15.0. `init --redetect` finds a detected route again.
- `satsgate price` with no arguments, on a terminal, opens the interactive editor and saves when you confirm with Enter.
- `satsgate try` and `satsgate topup` print the invoice first, then a smaller QR (uppercase invoice, low error correction), so the invoice is easy to copy.
- `satsgate try`: Ctrl-C while waiting prints one calm line, without the red error box (exit code 130).
- `satsgate try` asks again for a mistyped Lightning Address (up to 3 times) instead of stopping. An empty Enter shows the Lightning Address guide at once, as before.
- `satsgate init --target fly` on a color terminal ends with the same cards as the other modes (`Ready` bar, `Saved`, `Share Satsgate`, `Manage Satsgate`).
- `satsgate` with no command shows the same help as `satsgate help` and exits 0. `satsgate help` outside a terminal ends with one line that says how to get JSON.
- Long messages wrap with even indentation, and a command stays cyan to its last word.

### Added
- `satsgate init`, for a person, prints one soft warning when it runs in your home folder.
- Landing page: `try` is two copyable blocks, `Try it with uv` and `Try it with pip`, under a bold line. `docs/deploy-anywhere.md` shows the pip form (`python -m satsgate ...`) next to each command.

## [0.15.0] - 2026-12-13

`satsgate` 0.15.0 (CLI). Pins unchanged: `satsgate-sdk>=0.11.2,<0.12`, `satsgate-proxy>=0.21.1,<0.22`, extra `mcp`: `satsgate-mcp>=0.15.1,<0.16`. No new dependency.

### Changed
- `satsgate topup --json` and `satsgate try --json` now return at once with the invoice and a `check_command` instead of waiting for the payment (up to 10 minutes). Add `--wait` to keep waiting. `--no-wait` still works and changes nothing with `--json`. A person on a terminal waits as before, and so does every command without `--json` on a terminal.
- `satsgate try --json` always saves the pending payment in `.satsgate/try.json`, so `try --check` works after a run that was stopped. With `--wait`, the invoice is one JSON line on stderr (`{"event": "invoice", ...}`) instead of plain text.
- `satsgate referral --json`: `error` is now an object `{code, message, fix}` (it was a string). `detail` and `fix` stay at the top level.
- Every JSON result of `referral`, `price`, `help` and `init --target fly` now carries the same `status`, `error`, `next_steps`, `action_required` and `warnings` keys as `topup` and `try` (new keys only; none renamed).
- With `--json`, a flag or value that `satsgate` does not know now returns one JSON error (`error.code` `invalid_arguments`, exit code 2) instead of usage text. Without `--json` the usage text is unchanged.
- `satsgate price` and the prices file now list the routes found in your API (at the price they are charged), so the file shows what is charged. Nothing you pay changes.

### Fixed
- `satsgate init --target fly`: the public URL you type is never dropped. If `satsgate-proxy.yaml` was edited by hand and points elsewhere, `init` stops before writing anything and says what to change. If it was written by `init`, it is replaced and the old one is kept as `satsgate-proxy.yaml.bak` (the JSON has `config_backup` and a `local_config_replaced` warning). `fly.toml` is never written for a local address.
- `satsgate init --target cloudflare`: asks where your API runs (Enter skips), so the routes are found; the prices file lists them; a second run reads them again and keeps `action_required` until a catalog is found.
- `satsgate init --json` in proxy mode now returns `action_required` `catalog_not_detected`, with the command to run again, when nothing answers at the API address (the same as protect and sdk).
- `satsgate price /route=remove` removes the row for real (`removed: true`). `satsgate price --default N` no longer moves the listed routes: they keep their price and the result lists them in `pinned`.
- `init --target cloudflare` and the `--usdc` follow-up print only the steps that apply.

### Docs
- `AGENTS.md`, `llms.txt` and `cli/README.md` describe the same behavior for `topup --json`, `try --json`, `--wait`, `--upstream`, `--target`, `price` and `referral` errors.

## [0.14.0] - 2026-12-12

`satsgate` 0.14.0 (CLI). Pins unchanged: `satsgate-sdk>=0.11.2,<0.12`, `satsgate-proxy>=0.21.1,<0.22`, extra `mcp`: `satsgate-mcp>=0.15.1,<0.16`. No new dependency.

### Added
- Human terminal output has one visual style on a real terminal: numbered stage bars, soft cards, a green check on results, amber warnings, red errors, and commands and URLs in cyan. It works on Windows, macOS and Linux. With `NO_COLOR`, `TERM=dumb`, a pipe or a redirect, the output is the plain text of 0.13.0. `--json` never has color codes. A console that is not UTF-8 gets ASCII borders.
- `satsgate help` lists every command with a short description, spelled the way you started the CLI. `satsgate help --json` prints the same list as one JSON object.
- `satsgate init` ends, for a person, with a `Manage Satsgate` card that points to `satsgate help`. `init --json` adds `help_command`, the command that prints the list as JSON.

### Changed
- When Satsgate cannot be reached, the error message says what happened and what to do, instead of only the exception name. The JSON keeps the exception name in `detail` where it had it.
- `satsgate topup --json`: when the top-up is paid, the top-level `balance` shows the balance after the payment, the same as `paid.balance_sats`.
- `satsgate status`: when `.satsgate/account.env` is a symlink, it stops with a clear error (`symlink_refused`, exit 3) instead of a traceback.
- `satsgate topup --account-env`: when it creates `.satsgate/` for the pending top-up, it also writes `.satsgate/.gitignore`, so the folder is not committed.

### Docs
- Current versions in `docs/deploy-anywhere.md` (proxy 0.21.1), `docs/api.md` and `CUSTOMER_QUICKSTART.md` (satsgate-mcp 0.15.1, gate 0.15.7). The proxy start command in `docs/diagrams/cli.svg` and `cli/README.md` has no `--env-file .env`. `AGENTS.md`, `llms.txt` and `cli/README.md` mention `satsgate help`.

## [0.13.0] - 2026-12-12

`satsgate` 0.13.0 (CLI). Pins: `satsgate-sdk>=0.11.2,<0.12`, `satsgate-proxy>=0.21.1,<0.22`, extra `mcp`: `satsgate-mcp>=0.15.1,<0.16`. No new dependency.

### Added
- Every command the CLI prints (closing lines, `next_steps`, `action_required`, `error.fix`, prompts, the referral line, the JSON) is spelled the way you started it: `uvx satsgate ...`, `python -m satsgate ...`, or `satsgate ...` when that command is on your `PATH`. A `satsgate` script that is not on `PATH` (pip with Python from the Microsoft Store, for example) prints `python -m satsgate ...`. Proxy commands follow the same rule (`uvx satsgate-proxy`, `python -m satsgate_proxy`, `satsgate-proxy`).
- `satsgate referral` shows `install_pip` as the command to share when you started with pip, and `init --json` adds `referral.install_pip` when the API sends it.
- `--json` for protect, SDK and MCP: when no route or tool list is found, `action_required` has `catalog_not_detected` with the command to read it again (`--redetect`). A person reads, before the read, that the API or MCP server must be running.
- The price table names the default free paths (`Default free paths: ...`).
- Hosted gate, a person: when nothing has a price the gate can sell, init opens the price table to add a route instead of stopping with exit 2. Agents still get `no_routes`.
- `gate_receipts` reads the site secret from `./.env` when neither `SATSGATE_ORIGIN_SECRET` nor `SATSGATE_SITE_SECRET` is in the environment (the environment wins; the same conflict rule applies).
- Hosted gate, terms (CLI only): a new site needs the current terms version. A person is shown the declaration and asked; an agent needs `--accept-terms`. Without it no site is created: `status` is `terms_required` and `action_required` has the full command (`--site`, `--public-url`, `--price`, `--accept-terms`). With it, the site is created with that version. Existing sites are not asked again. The closing lines say when the accepted version is older than the current one.
- MCP seller closing: the two ways to price tools with `protect()` (the prices file, or `@paid_tool` with `protect(mcp.streamable_http_app())`).
- SDK closing: how to install `satsgate-sdk`, and the snippet uses `SatsgateClient()` with no arguments.

### Changed
- The proxy start command has no `--env-file .env` (`satsgate-proxy` 0.21.1 reads `./.env` by itself): `start_command`, `next_steps` and `satsgate status`.
- protect, SDK and MCP: `Ready.` is the last line, and the last item of `next_steps` in `--json` (it was the first, as `Ready. Prices are in ...`; that line is now `Prices are in ...`). It is left out while the terms are not accepted. The hosted gate still ends with `Live: ...` or `Not live yet ...`.
- `chmod 600 .env` is only in `action_required` (a person reads it once, as `Action needed`), no longer also in `next_steps`. On Windows, where a file cannot be locked to the owner, there is no question, no `env_is_group_readable` and no `chmod`.
- Hosted gate fixes keep this run's `--site` and `--public-url` (not when the fix names another site). A stop before the account exists keeps `--ref`.
- Start hints use `python -m uvicorn <file>:app` (also in `satsgate price`).
- `satsgate try` and `satsgate topup` say how long an invoice lasts in minutes, hours or days (`about 30 days`, not `about 43199 minutes`).
- The hosted gate does not ask `api/mcp` (it sells HTTP routes only), says `1 route` in the singular, and never prints an error without a subject for a blank URL or site name. The mode menu says when a choice is not one of the options.
- Docs: the temporary 0.12.0 notes are gone. The READMEs, `AGENTS.md` and the landing page start the proxy without loading `.env` by hand, and the landing page shows `python -m satsgate try` and the pip start next to `uvx`.

## [Package release] - 2026-12-11

`satsgate-proxy` 0.21.1, `satsgate-sdk` 0.11.2 and `satsgate-mcp` 0.15.1. `satsgate` 0.12.0 is unchanged and picks them up through its pins (`satsgate-sdk>=0.11.1,<0.12`, `satsgate-proxy>=0.21.0,<0.22`, `satsgate-mcp>=0.15.0,<0.16`). No new dependency. Publish `satsgate-sdk`, then `satsgate-proxy` (PyPI, then the GHCR image once `verify-pypi` is green, as in `docs/publishing.md`), then `satsgate-mcp`.

### Added
- `satsgate-proxy` 0.21.1: with a config file (`--config`, `SATSGATE_PROXY_CONFIG` or `./satsgate-proxy.yaml`), the proxy reads `./.env` by itself, so `satsgate-proxy --config satsgate-proxy.yaml` works in the folder where `satsgate init` ran, with no `--env-file` and no `export`. Only the secrets the config names are read (`api_key_env`, `origin.secret_env`, `receipt.previous_secrets_env`, `inject_headers[].value_env`). A variable already set in the environment always wins, and the log names the variables taken from `./.env`, never their values. With `SATSGATE_PROXY_YAML` (platform mode), `./.env` is not read.
- `satsgate-proxy` 0.21.1: a missing secret says where the proxy looked (the environment and `./.env` in the current folder) and what to do. The message still starts with `environment variable <NAME> is not set`.
- `satsgate-proxy` 0.21.1: the `powered_by` block keeps `install_pip` when the API sends it.
- `satsgate-sdk` 0.11.2: `SatsgateClient()` needs no arguments in the folder where `satsgate init` ran. Each value comes from the argument, else the environment (`SATSGATE_API_KEY`, `SATSGATE_API_URL`), else `./.env`; `base_url` defaults to `https://api.satsgate.org`, as in `protect()`. With no key anywhere it raises `SatsgateError` with `error="missing_api_key"` and `fix="satsgate init"`. Code that passes both values works as before.
- `satsgate-mcp` 0.15.1: `python -m satsgate_mcp.manual --data-dir <path>` (before `SATSGATE_MCP_DATA_DIR` and the default). The resume command it prints uses `--data-dir`, so it runs as printed in Windows PowerShell, cmd, macOS and Linux.

### Changed
- `satsgate-mcp` 0.15.1: `--help` names the default data folder (`~/.local/share/satsgate-mcp`), says that `satsgate-mcp` does not load `./.env` (MCP clients start it from any folder), and that NWC payments are refused until both `SATSGATE_MCP_MAX_PAYMENT_SATS` and `SATSGATE_MCP_DAILY_MAX_SATS` are set.
- `protect()` in `satsgate-proxy` 0.21.1 reads `./.env` with the same parser as the proxy: `#` comment lines and a UTF-8 byte order mark are now skipped.

## [0.21.2] - 2026-12-11

### Added
- `powered_by` in the 402 adds `install_pip` (`pip install satsgate && python -m satsgate init --ref <code>`) after `install`, which is unchanged. The `referral` block of `GET /v1/client` and `GET /v1/balance`, and `GET /v1/client/referral`, add `install_pip` too. Clients that do not know the field ignore it; proxies before 0.21.1 drop it from their 402.
- Hosted gate 0.15.7: keeps `install_pip` in the `powered_by` block of its 402.

## [Docs and landing] - 2026-12-11

Docs and landing page only. No package changes: nothing to publish. `satsgate` 0.12.0 behaves as before; the docs now describe it as it is.

### Added
- `https://satsgate.org/llms.txt` and `https://satsgate.org/AGENTS.md` serve the two files as plain text (`text/plain; charset=utf-8`, `Cache-Control: no-cache`), instead of redirecting to the GitHub repository. Every other path on `satsgate.org` still redirects. `scripts/build_landing.py` copies both files from the repository root into `web/landing/dist`, so a deploy must run it (and `--check`) as it already does for the landing page.

### Changed
- The landing page shows two ways to start: Option 1 (`uv`) and Option 2 (`pip`, then `python -m satsgate init`), says to run it in your project folder, and shows `try` (no API needed, one real 10-sat payment to your own Lightning Address) with both forms. The referral page shows both commands with the same code.
- The README, `cli`, `proxy`, `sdk`, `gate` and `mcp` READMEs and `CUSTOMER_QUICKSTART.md` show Option 1 (`uv`) and Option 2 (`pip`, with `python -m ...`), with macOS, Linux and Windows PowerShell variants where the shell matters. Where `satsgate 0.12.0` still behaves differently (the proxy does not read `.env` by itself; `init` can print `uvx` or plain `satsgate` commands), the docs say so and show the working command.
- `proxy/README.md` no longer mixes `export` with `--env-file`, and gives a Python one-liner next to `openssl` for the origin secret. `mcp/README.md` adds `uvx` and `python -m satsgate_mcp` configs next to `"command": "satsgate-mcp"`. `CUSTOMER_QUICKSTART.md` adds `Invoke-RestMethod` for Windows PowerShell.
- `AGENTS.md` says that `stdout` carries one JSON object and `stderr` may carry progress events, lists both options for every command, and links to absolute URLs so it reads the same when served from `satsgate.org`. `llms.txt` lists both options and links to `https://satsgate.org/AGENTS.md`.

## [Package release] - 2026-12-11

`satsgate` 0.12.0. `satsgate-proxy` 0.21.0, `satsgate-sdk` 0.11.1, `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged. Publish `satsgate` only.

### Added
- `satsgate topup` adds prepaid balance to the account in the current folder, for every setup mode. A person picks the amount, scans a QR, and sees the new balance when the payment is confirmed. An agent runs it with `--json` and gets one stable JSON object, with `--no-wait` and `--check` to come back later. An unpaid invoice is saved in `.satsgate/topup.json`, so a second run resumes it instead of making another. The command checks the account key first and never prints a key or a payment secret. USDC top-ups are two steps (`--usd`, then `--payment-signature-file`) for agents and wallets that sign x402 payments.

### Changed
- `satsgate status` warns when the prepaid balance is low or the free quota is nearly used up, and exits 3 when the balance is zero with no free unlocks left. JSON adds `balance_advice`, `low_balance` and an `action_required` entry with the exact `satsgate topup` command.
- `satsgate init` closing text: it lists the files it wrote, says where the proxy listens and that buyers need a public URL, groups the proxy next steps under "To start charging" and "Optional", and ends with `Ready.` (or the last line of the mode's closing block) after the referral lines. `init --json` adds `route.scope` and `route.prices_in` for the proxy price table. Nothing else in the JSON changes.

## [Docs] - 2026-12-11

### Added
- `llms.txt` and `AGENTS.md` at the repository root, so agents can find the docs and set up a seller.
- Four animated flow diagrams in `docs/diagrams/` (how a paid request works, `satsgate-proxy`, `satsgate-mcp` and `satsgate init`). The README and the proxy, MCP and CLI READMEs show them, and each has the same flow as text, for agents.

### Changed
- The README, the customer quickstart, the CLI and proxy READMEs, and the API reference state the fee with one sentence: fee per paid request, from your prepaid sats balance, 2 sats or 10% of the price if lower; requests paid in USDC, at least US$0.001, until batch settlement exists.
- Docs audit fixes: the hosted-gate USDC flow in the API reference and the MCP README, the proxy image name in the README, old version numbers, how to top up through the API, the proxy "Run it" steps, the forecast example, and `docs/x402-design.md` marked as a historical document.

## [Landing] - 2026-12-11

### Changed
- Landing page: the Pricing text uses the same fee sentence, with the fee, the share of the price and the USDC minimum taken from the plan values. The free-unlocks line says the quota is shared by accounts that pay out to the same Lightning Address. "How it works" says Satsgate checks the payment and your proxy or your server then serves the request.

## [Package release] - 2026-12-10

`satsgate-proxy` 0.21.0 and `satsgate` 0.11.0. `satsgate-sdk` 0.11.1, `satsgate-mcp` 0.15.0 and the hosted gate are unchanged. Publish `satsgate-proxy` first (PyPI, then the GHCR image once `verify-pypi` is green, as in `docs/publishing.md`), then `satsgate`, which needs `satsgate-proxy>=0.21.0,<0.22` and writes the `0.21.0` image tag into `fly.toml` and the compose file. `satsgate` 0.10.x keeps `satsgate-proxy` 0.20.x.

### Added
- `satsgate-proxy` 0.21.0: the 402 and the MCP payment notice end with a `powered_by` block (the seller's referral link and install command) when the Satsgate API sends one. On by default; `powered_by: false` in `satsgate-proxy.yaml` (or in `SATSGATE_PROXY_YAML`) or `protect(app, powered_by=False)` turns it off. With it off, or with an API older than 0.21.0, responses are unchanged. `WWW-Authenticate` and `PAYMENT-REQUIRED` are unchanged.
- `satsgate` 0.11.0: `satsgate init --ref <code>` opens the account with a referral code; a code that is not found never stops setup. `init` ends with your referral link, and `init --json` has a `referral` block. New `satsgate referral` (your link and referred accounts) and `satsgate referral --use <code>`, with `--json`.
- `satsgate status --accept-terms` accepts the current terms version on an account that accepted an earlier version that still counts. Nothing is accepted without the flag.

Upgrade with `pip install -U satsgate-proxy satsgate`, or pull `ghcr.io/mike-io-hash/satsgate-proxy:0.21.0`.

## [Docs] - 2026-12-10

### Changed
- The README, the customer quickstart, the CLI and proxy READMEs, and the API reference state the fee the same way as the landing: on Lightning, never more than 10% of the request's price; on USDC, at least US$0.001.

## [Landing] - 2026-12-10

### Changed
- Landing page: a "Why Satsgate exists" section, a card layout with a dark mode, and a plain-text "In short" block. The Pricing text now lists the top-up minimums, the Lightning cap and the USDC floor, all taken from the plan values.

## [0.21.1] - 2026-12-10

### Added
- `GET /v1/client/referral`: `referred_counts` (referred accounts by status) and `referrer_rewarded_msat` (credit received as the referring account).

### Changed
- The referral sweep checks only the referrals that are due, so its cost does not grow with the number waiting.
- A referral share whose conditions are first met more than 180 days after the top-up expires, even when the monthly cap is full. Shares already waiting for the monthly cap still never expire.
- The monthly cap queue is strictly first come, first served.
- `docs/deploy-core-0.21.1.md` builds the landing inside the core image.

## [0.21.0] - 2026-12-10

### Added
- Referral program: every account has a referral code. An account created on or after 2026-12-10 can add one with `referral_code` at signup or `PUT /v1/client/referral`. On its first paid top-up, both accounts get prepaid service credit (up to 10,000 sats each). `GET /v1/client/referral`, a `referral` block in `GET /v1/client` and `GET /v1/balance`, `referral_program` in `GET /v1/plans`, and the `referral.rewarded` webhook. Off unless `SATSGATE_REFERRALS=1`.
- `powered_by` in the 402 when the hosted gate or a proxy asks for it with `X-Satsgate-Powered-By: 1`. Challenges without the header are unchanged.
- `SATSGATE_TERMS_MIN_VERSION`: accounts that accepted that version or a later one keep charging when the terms version changes.
- Hosted gate 0.15.6: shows `powered_by` in its 402.
- Landing page at `https://satsgate.org/`.

## [Terms] - 2026-12-10
- New version 2026-12-10: Referral program section; accounts that accepted 2026-12-05 may keep using the service under that version.

## [Package release] - 2026-12-10

`satsgate-proxy` 0.20.1. `satsgate` 0.10.1, `satsgate-sdk` 0.11.1, `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged. Publish `satsgate-proxy` only (PyPI, then the GHCR image, as in `docs/publishing.md`). `satsgate` 0.10.1 picks up 0.20.1 through its `satsgate-proxy>=0.20.0,<0.21` pin and writes the `0.20.1` image tag into `fly.toml` and the compose file.

### Added
- `satsgate-proxy` 0.20.1: when `SATSGATE_PROXY_YAML` is set, the proxy reads its config from that variable (YAML, or JSON) instead of a file, and listens on `0.0.0.0` at `PORT` when the platform sets `PORT`. It is for platforms with no file to mount (Render, Railway, Cloud Run). The variable wins over `--config`. With a config file nothing changes, and `PORT` is ignored. An invalid `PORT` stops the proxy with exit code 2. The startup log says `config from SATSGATE_PROXY_YAML` or `config from file`.
- `docs/deploy-anywhere.md`: Render, Railway and Cloud Run with the public image, three variables and no start command, with the known errors and their fixes.

Upgrade with `pip install -U satsgate-proxy`, or pull `ghcr.io/mike-io-hash/satsgate-proxy:0.20.1`.

## [Package release] - 2026-12-10

`satsgate` 0.10.1. `satsgate-proxy` 0.20.0, `satsgate-sdk` 0.11.1, `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged. Publish `satsgate` only.

### Changed
- `satsgate init` no longer opens a new Satsgate account when `.env` has a working `SATSGATE_API_KEY` and `.satsgate/account.env` is missing. A person is asked; an agent gets `account_key_missing` (exit 3) with `error.account_id` and a `fix` that ends in `--replace-api-key`. With `--replace-api-key`, init opens a new account and gives it its own restricted key.
- When the folder has its saved account but `.env` holds the key of another account, `action_required` gets `api_key_other_account` (exit code unchanged), and `--replace-api-key` gives the saved account its own restricted key.
- The closing line of an MCP setup says `satsgate price tool=SATS` instead of `/path=SATS`.
- For a person, the fix printed after an unsupported mode or an invalid name no longer carries `--json` or example values. The JSON `fix` is unchanged.
- New restricted keys are labeled `satsgate-init <mode>[ <target>]`.
- `--replace-api-key` help: it also applies when `.env` has a key and `.satsgate/account.env` is missing.

### Added
- `target.known_errors` and `docs/deploy-cloudflare.md`: workers.dev answers 403 (error 1010) to the `Python-urllib` User-Agent; wrangler cannot write its cache (`WRANGLER_CACHE_DIR=.wrangler/cache`).

Upgrade the CLI with `pip install -U satsgate`.

## [Package release] - 2026-12-09

`satsgate-proxy` 0.20.0 and `satsgate` 0.10.0. `satsgate-sdk` 0.11.1, `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged. Publish `satsgate-proxy` first (the GHCR image, then PyPI), then `satsgate`, which needs `satsgate-proxy>=0.20.0` and writes the `0.20.0` image tag into `fly.toml` and the compose file.

### Added
- `satsgate init --target cloudflare`: `protect` (an API or an MCP server inside your Python app) on Cloudflare Python Workers. It writes `wrangler.jsonc` (with `SATSGATE_API_KEY` in `secrets.required` and the rule that uploads the prices file), `src/worker.py`, a `pyproject.toml` when there is none (with `httpx==0.28.1`), and the prices in `src/satsgate-prices.json`, and prints one command that deploys the Worker and sends the key as a Worker secret: `grep -E '^SATSGATE_API_KEY=' .env | uvx --from workers-py pywrangler deploy --secrets-file /dev/stdin`. The key is never in a deployed file. The first lines say that taking payments needs the Workers Paid plan (5 USD a month): a paid request uses about 15 to 170 ms of CPU (an MCP call up to about 600 ms), and Workers Free allows 10 ms. `--app-name` names the Worker. The JSON has a `target` block with `platform: "cloudflare"`, `worker_name`, `requires`, `preflight` when something needs fixing first (`cloudflare_app_outside_src`, `cloudflare_pyproject_deps`, `cloudflare_wrangler_kept`, `cloudflare_worker_kept`), `commands`, `check`, `known_errors` (the texts wrangler and Workers print, each with a fix) and `notes`. `--mode proxy`, `sdk` and `gate` stop with `target_mode_unsupported` and a fix. `init` never runs wrangler and never edits a file it did not write.
- `satsgate.cloudflare.entrypoint("server:app")`, the one line in `src/worker.py`: it loads your app at the first request, gives `protect` the key from the Worker's secrets, finds the prices file, takes the buyer address from `CF-Connecting-IP`, and starts the app (and an MCP server's session manager) once per Worker instance.
- `satsgate price` in a folder set up with `init --target cloudflare` edits `src/satsgate-prices.json` and says to redeploy with `uvx --from workers-py pywrangler deploy`.
- `docs/deploy-cloudflare.md`.

### Changed
- `satsgate-proxy` 0.20.0: `protect(app, mcp=server, sats=N)` charges N for every tool, as documented. Before, it priced the app's HTTP routes only and left the tools free. The routes keep the price they had.
- `satsgate-proxy` 0.20.0: inside a Cloudflare Python Worker, `protect(mcp, ...)` serves MCP stateless with JSON answers and without the SDK's DNS-rebinding Host check (the Host is the Worker's own name). Everywhere else it is unchanged.
- `satsgate-proxy` 0.20.0: where `pymacaroons` cannot be imported (its PyNaCl dependency has no WebAssembly build), the macaroon fields are read by a small pure-Python reader. With `pymacaroons` installed, nothing changes. The proxy itself behaves as in 0.19.0; the GHCR image is published as `0.20.0`, and `init --target fly` and `--docker` use that image.
- `--app-name` works with `--target fly` and `--target cloudflare`; without a target the error says so.

Upgrade with `pip install -U satsgate`, which brings `satsgate-proxy` 0.20.0.

## [Package release] - 2026-12-09

`satsgate` 0.9.2. `satsgate-proxy` 0.19.0, `satsgate-sdk` 0.11.1, `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged. Publish `satsgate` only.

### Changed
- `satsgate init --mode protect` and `--mode sdk` with `--target fly` print `fly deploy --ha=false --depot=false`: Fly's default builder (Depot) can hang for about 10 minutes before it fails, and the older builder does not. The text says what it adds to your Fly account (a `fly-builder-*` app with one machine) and how to remove it. Every fix in `target.known_errors` for these modes uses the same command. The proxy keeps `fly deploy --ha=false`: it deploys a ready image and needs no builder.
- `satsgate price` in a protect or SDK folder deployed with `init --target fly` says to redeploy with `fly deploy --ha=false --depot=false`, since the prices file is in the image. The closing line of `init` says the same.

### Added
- Before the first `fly launch`, protect and SDK check the folder when there is no `Dockerfile`: FastAPI without `fastapi[standard]` (`fly_fastapi_standard_missing`, with the one-line fix for `requirements.txt`) and Python apps `fly launch` cannot start, such as Starlette or MCP (`fly_no_dockerfile_stack`). The JSON gets the code in `warnings` and `target.preflight` with a `fix`. `init` never edits your files.
- `target.known_errors` entries for `connecting to Depot builder`, `Your machine was created, but never started or exited immediately`, `app does not have a Dockerfile or buildpacks configured`, `limited to 3 Machines` (also for the proxy, its only change) and, after the FastAPI warning, `please install "fastapi[standard]"`.
- `docs/deploy-fly.md`: why protect and SDK use `--depot=false` and how to remove the builder app, which stacks `fly launch` can start, a `Dockerfile` example, and the Free plan's 3 machines.

Upgrade the CLI with `pip install -U satsgate`.

## [Package release] - 2026-12-08

`satsgate` 0.9.1. `satsgate-proxy` 0.19.0, `satsgate-sdk` 0.11.1, `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged. Publish `satsgate` only.

### Changed
- `satsgate init --mode protect` and `--mode sdk` with `--target fly` print `fly launch --no-deploy --yes --ha=false --name <app>` first, then a command that puts `.env`, `.env.*` and `.satsgate/` back in `.dockerignore` (`fly launch` can rewrite that file), when there is no `fly.toml` in the folder. With a `fly.toml` they print the same two commands as before and leave the file alone. `--app-name` sets the app name; with a `fly.toml` the file wins and `init` says so (`app_name_ignored`).
- The Fly errors under `target.known_errors` match what `flyctl` prints (`app not found`, `missing an app name`; `Could not find App` still matches), and every fix names only commands that `init` printed or spells them out. The `health checks` fix is `fly logs --no-tail`, which returns instead of following the logs.

### Added
- `target.known_errors` entries for `not listening on the expected address`, `timeout reached waiting for health checks to pass` and `unable to start machine from current state: 'stopping'`, each with a command that fixes it.
- `docs/deploy-fly.md`: protect and SDK on Fly, waiting for `stopped` before `fly machine start`, and that a stopped machine starts on the first request.

Upgrade the CLI with `pip install -U satsgate`.

## [Package release] - 2026-12-08

`satsgate-proxy` 0.19.0 (PyPI and GHCR) and `satsgate` 0.9.0. `satsgate-sdk` 0.11.1, `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged. Publish `satsgate-proxy` first (GHCR, then PyPI), then `satsgate`.

### Added
- `server.platform` (`auto` or `off`, default `auto`). On Fly.io the core receives the buyer's address from `Fly-Client-IP` when the TCP peer is Fly's proxy. Set `platform: off` to keep the previous behavior. A bare `off` in YAML means off.
- `satsgate init --target fly` writes `fly.toml` and prints the three commands that deploy the proxy on Fly.io. `--app-name` sets the app name. Without it, the name is the folder name plus 6 random hex characters.
- `--mode protect` and `--mode sdk` with `--target fly` add `.env`, `.env.*` and `.satsgate/` to `.dockerignore` so the account key is not uploaded, and record `"target": "fly"` in `.satsgate/mode.json`.
- `satsgate price` says `fly deploy --ha=false` when a `fly.toml` written by `init` sits next to the config.

### Changed
- A proxy already running on Fly that moves from 0.18.2 to 0.19.0 sends each buyer's real address to the core. Before, every buyer was Fly's private address. `server.platform: off` keeps that.
- The proxy image installs its third-party dependencies from a hash lock. The PyPI wheel keeps the same dependency ranges.
- GHCR tags `X.Y` and `latest` move only to the highest published version. A tag whose publish failed does not hold them, and an older patch does not move them back.

Upgrade the proxy with `pip install -U satsgate-proxy`, or pull `ghcr.io/mike-io-hash/satsgate-proxy:0.19.0`. Upgrade the CLI with `pip install -U satsgate`.

## [0.20.12] - 2026-12-07

Core 0.20.12. The hosted gate, the connect page, and every package are unchanged.

### Added
- Errors of the site and route API (`/v1/sites...`) add `detail` (what happened) and `fix` (the next call to make), for example `slug_taken`, `invalid_path`, `route_exists`, `site_limit`, `route_limit`, `price_conflict`, `site_not_found`, and `route_not_found`. `ok`, `error`, and the HTTP status are unchanged, so a client that reads only `error` keeps working. `payee_flagged` keeps its `hint` and gets no `fix`. The table is in `docs/api.md`.

### Changed
- Balance texts read in sats, the same way as `satsgate status`: the low-balance advice says `It has 0.001 sats (0 sats and 1 millisat) left.`, the low-balance email `Your prepaid balance is low: 12.5 sats (12 sats and 500 millisats).`, and the zero-balance email `Your prepaid balance is 0 sats.` The API fields `balance_msat` and `balance_sats` are unchanged.

### Fixed
- A Lightning challenge or top-up could fail about once in 67,000 with `invalid macaroon` when the fixed bytes of the token (the payment hash in its identifier) spelled `L402` or `LSAT` in base64, because every retry kept those bytes in place. A retry now also changes the length of the macaroon location, an unsigned hint that no reader checks. The first try is unchanged.

## [Package release] - 2026-12-07

`satsgate` 0.8.1. `satsgate-sdk` 0.11.1, `satsgate-proxy` 0.18.2, `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged, and so are the pins.

### Fixed
- `gate_receipts` makes its `.satsgate/` folder (owner only) when your server has none, so a deploy of the app, `satsgate-gate.json` and `SATSGATE_ORIGIN_SECRET` starts. When the disk cannot be written it stops with `error=receipt_store_unavailable` and the one-line `store=` fix, not a SQLite traceback.
- When the origin check does not pass, `init` says why in plain words (another secret, not redeployed, not the server you deployed) with one next step, and an agent gets it in `action_required` (also on the first run, while the server is not set up yet: `origin_check_needed`). The warning is `origin_check_failed`; it was `origin_check_origin_check_failed`.
- A re-run of `init --mode gate` keeps the `free` list and the line "sells N routes and leaves M free" that the first run wrote. `satsgate-gate.json` has a new key, `free_found`.
- A person who mistypes the Lightning Address is asked again (3 tries). An agent still gets exit 2 with the same message, and now a `fix`: the full command with every other flag and `--lightning-address you@wallet.example`. `satsgate init` and `satsgate try` do this for a missing address too, and `satsgate try` for an invalid one. The invalid value is never repeated.

## [Package release] - 2026-12-07

`satsgate` 0.8.0. `satsgate-sdk` 0.11.1, `satsgate-proxy` 0.18.2, `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged, and so are the pins.

### Added
- `satsgate init --mode gate` sets up a site on the hosted gate, for an HTTP API with a public https URL. A person can pick it as option 4 of the first question. It creates the site, saves its secret in `.env` as `SATSGATE_ORIGIN_SECRET` before anything else, sells the routes your API publishes, and writes `satsgate-gate.json`. Paths not listed are not sold, and your server serves them as it does today. Your app checks receipts with two lines: `from satsgate import gate_receipts` and `app = gate_receipts(app)`. The next run checks your server and the site goes live. A re-run never creates a second site. `--site` names the site and `--rotate-secret` makes a new secret. JSON adds `gate`.
- `satsgate price` changes a price on the hosted gate at once, with nothing to restart, and `satsgate status` shows the site, its routes, and whether `.env` holds the site secret.
- The hosted gate gets the same USDC on Base question and flags as the other modes (`--usdc`, `--usdc=test`, `--usdc=off`) and the same LUD-21 check.
- `init` checks LUD-21 verify right after the Lightning Address is typed, before the account is created, by asking the address provider for a test invoice from this machine. Nothing is paid. A person can type another address at once; an agent gets a `lud21_checked` event and `lud21.checked: "at_address"`. The check after the test 402 stays, and says nothing more when it agrees.

### Changed
- `init` asks for the Satsgate terms right after the account is created, in every mode, and asks once more before the first charge or site if they were not accepted. Agents without `--accept-terms` get an `action_required` event at each point (one JSON line on stderr, repeated in `events`), and the run ends with `status: terms_required` and `fix`, the full command with `--accept-terms`. Nothing is charged and no site is created before the terms are accepted. With `--accept-terms`, nothing changes.
- Option 4 of the first question says `HTTP APIs only.` When an MCP server is detected or `--kind mcp` is passed with `--mode gate`, a person is offered protect, then the proxy, on the spot, and an agent gets exit 2 `gate_api_only` with the exact `--mode protect` command in `fix`. Nothing is created before that.
- The rerun command in `action_required` keeps `--mode protect`, `--mode sdk`, and `--prices-out`.
- The MCP check line reads the same in proxy and protect mode: `Check OK: an unpaid tool call got the N sats 402 (the in-band payment notice of MCP). Nothing was paid.`
- A person who has not accepted the terms sees one way to accept: `satsgate init … --accept-terms`.

### Fixed
- `missing_lightning_address` tells a person to get an address from the list above (the list is printed before it).

### Compatibility
- `gate_receipts` reads the site secret from `SATSGATE_ORIGIN_SECRET`. It also accepts `SATSGATE_SITE_SECRET` as an alias. If both are set and differ, it stops with `origin_secret_conflict`, and so does `init --mode gate`.

Upgrade with `pip install -U satsgate`.

## [Package release] - 2026-12-07

`satsgate` 0.7.0. `satsgate-sdk` 0.11.1, `satsgate-proxy` 0.18.2, `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged, and so are the pins.

### Added
- `satsgate price` shows or changes what a route or an MCP tool costs, in the file `init` wrote: `satsgate price /weather=15 /stats=free deep_search=25 old=remove`, and `--default SATS` for everything not listed. It needs no network and no account, checks the table with the same rules as `init`, and ends with the exact command that applies it (restart your app, your code, or the proxy). `--json` prints one object with `status`, `changes`, `restart_required`, and `restart_command`. It does not rewrite a `satsgate-proxy.yaml` you edited by hand (exit 3, error `config_edited`).
- Without `--upstream`, `satsgate init` looks for your API or MCP server on `127.0.0.1:3000` and then `127.0.0.1:8000` (the uvicorn default), and uses the first one that answers. A person is asked whether this is an API or an MCP server only when nothing answers.

### Changed
- Re-running `satsgate init --mode protect` or `--mode sdk` keeps a prices file that loads and is of the same kind, like `satsgate-proxy.yaml`: the table starts from your prices, `--price` flags go on top, and `--redetect` keeps the price of every route your API still publishes. Before, a re-run that did not write the exact same file stopped with `file_exists`. A file that cannot be read, or is for the other kind, still stops with `file_exists` and is never overwritten.
- In protect and SDK mode the key line says `Restricted key` instead of `Proxy key`. Proxy mode is unchanged.
- The last line after `satsgate init --mode protect` or `--mode sdk` tells you to run `satsgate price /path=SATS` (or edit the prices file) and then restart.

### Fixed
- With `--prices-out`, the code to paste names the file that was written. Before, it always said `satsgate-prices.json`.
- A negative balance under one sat is written `-0.5 sats (-500 millisats)`, not `-0.5 sats (-0 sats and 500 millisats)`. Positive amounts are unchanged.

Upgrade with `pip install -U satsgate`.

## [Package release] - 2026-12-06

`satsgate-proxy` 0.18.2 (PyPI and GHCR) and `satsgate` 0.6.0. `satsgate-sdk` 0.11.1, `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged. Publish `satsgate-proxy` first, then `satsgate`.

### Added
- `satsgate init --mode proxy|protect|sdk` chooses how you charge. On a new folder, a person is asked once. Enter keeps the proxy. `--mode protect` writes `satsgate-prices.json` and prints one block to paste plus `uvicorn main:app` (or `uvicorn server:app` for an MCP server). `--mode sdk` prints a `paywall()` function that covers free paths, Lightning, and USDC. `--prices-out` sets the prices file. The folder remembers protect and sdk in `.satsgate/mode.json`, so the next run does not ask again. A proxy folder is left as it was.
- When the server you point at answers like an MCP server and you did not pass `--kind`, init prices tools. A person is asked. An agent gets warning `kind_detected_mcp` and the command `satsgate init --kind api`.
- `satsgate status` reads the mode. A protect or sdk folder shows the prices and what to check, and does not say the proxy config is missing. A folder that only uses the hosted gate lists each site. `--json` adds `mode`, `kind`, `prices`, `balance_msat`, and `sites.items`. Existing fields keep their values.

### Changed
- The prepaid balance is written so the decimal point cannot be read as a thousands separator: `0 sats`, `1 sat`, `1152.248 sats (1152 sats and 248 millisats)`. The API fields are unchanged.
- The in-app hint no longer tells you to start with `--env-file`. `protect` reads `SATSGATE_API_KEY` from the environment or from `./.env`. The origin-check hint still names `--env-file` and says it needs `python-dotenv`.
- The README says what to install next to `satsgate` for a FastAPI app and for an MCP server.

### Fixed
- A `protect` setup error that nothing catches now ends the process with the one `ERROR:` line and exit code 3. There is no traceback. `except ProtectError`, `ValueError`, and `Exception` still catch it. In an interactive session or another thread it stays a plain `ProtectError`.
- A seller problem that fails every buyer request (a bad key, a timeout, a network error, or any other non-200 challenge) is logged once, then again after 5 minutes with a count of the repeats. Buyers still get the 502 each time.
- Next to `mcp` with `rich` installed, the Satsgate startup lines stay on one line.

Upgrade with `pip install -U satsgate`. An app that only uses the proxy package upgrades with `pip install -U satsgate-proxy`.

## [Package release] - 2026-12-06

`satsgate-sdk` 0.11.1 and `satsgate-proxy` 0.18.1 (PyPI and GHCR). `satsgate` 0.5.4, `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged. `satsgate` 0.5.4 already accepts both (`satsgate-sdk>=0.11.0,<0.12`, `satsgate-proxy>=0.18.0,<0.19`), so a fresh `pip install satsgate` or `uvx satsgate` gets them. If you already installed `satsgate` 0.5.4, run `pip install -U satsgate-proxy satsgate-sdk` (`pip install -U satsgate` does not upgrade dependencies that already fit). No new environment variable and no new dependency.

### Fixed
- `HEAD` on a priced route is charged like `GET`, in `protect`, in the proxy, and in `PriceList.lookup`. Before, `protect` on a Starlette app ran the handler of a priced route for free on `HEAD` (only the body was dropped), and the proxy answered 405. An unpaid `HEAD` now gets the same 402 headers as `GET`, and the handler does not run. `HEAD` on a free path, a 404, or a 405 still costs no call to the Satsgate API. The proxy's `Allow` header lists `HEAD` next to `GET`.
- `satsgate-sdk`: `paywall_challenge(..., usdc=...)` with an account that has no verified USDC wallet no longer raises. It returns a Lightning-only `Challenge` (`usdc_offered=False`, and `notice` says what to run) and logs one warning per process with `error=payee_evm_not_verified fix="satsgate init --usdc"`, as `protect` and the proxy already did. For 60 seconds after that answer, challenges for that key skip USDC, so it costs one call per 402. A flagged account, a region refusal, or terms not accepted still raise.

### Changed
- `protect` startup errors start with one `ERROR:` log line that says what is wrong and what to do, and end with `error=<code> fix="<fix>"`. `ProtectError` is still raised (so `except ProtectError` keeps working), now without the chained second traceback, and has `.error` and `.fix`. The messages for a missing key, a key that is not `sgr_`, a missing or invalid prices file, and `prices=` with `sats=` say the next step.
- The key error names where the key came from: `SATSGATE_API_KEY` (or the variable in `api_key_env`), plus `(read from ./.env)` when `protect` read it there. For `invalid_api_key` and `api_key_revoked` the fix is now `satsgate init --replace-api-key` (it was `satsgate init`, which stops on an existing key). A script that matched `fix="satsgate init"` for those two codes should match the code instead.
- `satsgate-sdk`: `SatsgateError` has `.error` (the API error code) and `.fix` (the command, when there is one). For `invalid_api_key` and `api_key_revoked` the message is `the API key does not work. error=... fix="satsgate init --replace-api-key"`. `Challenge` has `usdc_offered` and `notice`. Existing fields and `status_code` are unchanged.
- In an MCP server without `rich`, the `mcp` package prints log lines without their level, so a Satsgate warning looked like an info line. Satsgate lines now start with `INFO:` or `WARNING:`, like uvicorn's. Nothing is added when the app's logging already shows the level or writes to a file, JSON, or its own formatter.
- The startup line reads `2 routes with their own price in satsgate-prices.json, every other route 10 sats, 5 free paths.` An unknown field in the prices file suggests the closest field name.

## [Package release] - 2026-12-05

`satsgate-proxy` 0.18.0, `satsgate-sdk` 0.11.0, and `satsgate` 0.5.4. `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged. Publish `satsgate-sdk` first, then `satsgate-proxy`, then `satsgate`: `satsgate` 0.5.4 only changes its pins to `satsgate-sdk>=0.11.0,<0.12` and `satsgate-proxy>=0.18.0,<0.19`. Until it is out, `satsgate` 0.5.3 keeps installing `satsgate-proxy` 0.17.3 and `satsgate-sdk` 0.10.3. Everything that worked with 0.17.3 works the same: the new arguments are optional.

### Added
- `satsgate-prices.json`, one JSON file for the price of each route or MCP tool: `{"version": 1, "kind": "api", "default_sats": 10, "free": [...], "prices": {"/weather": 15, "/forecast/*": 12}, "usdc": "off"}`. The rules are the proxy's: free paths first, then the most specific listed path (`*` is one segment, a trailing `/**` is a prefix), then `default_sats` for the rest. For MCP (`"kind": "mcp"`), `prices` and `free` list tool names and `default_sats` prices every other tool. A file with an unknown field, a bad price, or a path that is both free and priced is refused with a message that names the field.
- `protect(app, prices="satsgate-prices.json")` charges from that file, and `protect(app, sats=10)` charges 10 sats on every route except `/health`, `/docs`, `/openapi.json`, `/robots.txt`, and `/favicon.ico`. A listed path or tool beats `@paid`/`@paid_tool`, and `@paid` beats `default_sats`; each time the file replaces a decorator, startup logs one line. `default_sats` covers the app's own endpoints, not a 404, a 405, or a mounted sub-app (list a mounted path in the file to charge for it), so requests to unknown paths cost no call to the Satsgate API. `protect(mcp, prices=...)` prices every tool of the server the same way. Without `prices=` or `sats=`, `protect` charges only the decorated endpoints and tools, as before.
- `usdc` in `protect` defaults to the value in the prices file (`off` without a file). `core_timeout` (seconds, default 20) sets how long `protect` waits for the Satsgate API.
- When `SATSGATE_API_KEY` is not in the environment, `protect` reads `SATSGATE_API_KEY`, `SATSGATE_API_URL`, and `SATSGATE_PUBLIC_URL` from `./.env`, the file `satsgate init` writes, so `uvicorn main:app` works without `--env-file`. Nothing else in `.env` is read, the environment always wins, and no value is logged.
- `protect` logs one startup line: the API URL, the key fingerprint, and what is priced. It makes no call to the Satsgate API at startup.
- `satsgate-sdk`: `paywall_challenge(..., usdc="live" or "test", resource_url=...)` adds USDC (x402) to the 402, `Challenge.headers()` returns `WWW-Authenticate` and `PAYMENT-REQUIRED` for it, and `x402_verify(...)` (before serving) and `x402_settle(...)` (after a 2xx) finish a USDC payment against the existing `/v1/paywall/x402/verify` and `/v1/paywall/x402/settle`. `PriceList.load("satsgate-prices.json").lookup(method, path)` returns the price and the resource, or `None` when the request is free, with the same rules as `protect` and the proxy.

### Changed
- `@paid()` and `@paid_tool()` without `sats`, and the bare `@paid` and `@paid_tool`, charge 10 sats. Before, they raised.
- `@paid` above the route decorator now stops `protect(app)` with the path and the fix, instead of a 500 at the first request. A route added after `protect` is still answered with a 500 and never served free.
- With USDC on and a USDC wallet that is not verified yet, the proxy and `protect` sell with Lightning only instead of answering 502, and log once `error=payee_evm_not_verified fix="satsgate init --usdc"`. For 60 seconds after that answer, challenges skip USDC, so it costs one call per 402. A flagged account, a region refusal, or terms not accepted still stop the sale.
- Log lines about a refused challenge end with `error=<code> fix="<command>"` when there is a command to run. The proxy self-check logs at INFO when it works or has nothing to check and at WARNING only when it fails, and it also checks a config with only MCP routes.

## [Package release] - 2026-12-05

`satsgate-proxy` 0.17.3. `satsgate` 0.5.3, `satsgate-sdk` 0.10.3, `satsgate-mcp` 0.15.0, the core, and the hosted gate are unchanged. `satsgate` 0.5.3 already accepts this proxy (`satsgate-proxy>=0.17.2,<0.18`), so a fresh install or an upgrade of `satsgate-proxy` is enough.

### Fixed
- `protect` in front of an MCP server whose replies stream (the default of `MCPServer` in `mcp` 2.x and `FastMCP` in `mcp` 1.x) cut every reply, free tools included: a client could not even finish `initialize`. `protect` read the request body to look for a priced `tools/call` and then told the app the client had disconnected, which ends a streamed reply. It now hands the body on once and then passes through the server's own disconnect signal. Servers that answer with plain JSON (`json_response=True`) were not affected.
- With `mcp` 1.x, a priced tool called inside a session was refused after the payment was accepted ("has @paid_tool but protect() is not active for this call"), because 1.x runs a session's tools in the task that opened it. The same refusal hit `protect(app, enabled=False)`, which is meant to serve the tool free. The middleware now leaves the call on the request scope, and `@paid_tool` finds it there. With `protect` enabled, nothing runs without an admitted payment, and `mcp` 2.x is unchanged.

### Added
- Tests that run a real MCP server behind `protect` and talk to it with the MCP Python SDK client (`initialize`, `tools/list`, a free tool, and a priced tool that answers with the payment offer), for `mcp` 1.x and 2.x. They also run in the `satsgate-proxy` publish checks.

## [Package release] - 2026-12-05

`satsgate` 0.5.3, `satsgate-proxy` 0.17.2, and `satsgate-sdk` 0.10.3. The core, the hosted gate, `satsgate-mcp` 0.15.0, and the connect page are unchanged. Publish `satsgate-sdk` and `satsgate-proxy` first: `satsgate` 0.5.3 needs `satsgate-sdk>=0.10.3` and `satsgate-proxy>=0.17.2`.

### Added
- `satsgate init --redetect` reads the routes (or MCP tools) the upstream publishes again. A kept price table with no listed rows is read again by itself, so starting the API and running `init` again works (`config: redetected`). A re-read keeps USDC, the default price, the paths you made free, and the price of every route still published.
- JSON output of `satsgate init` and `satsgate status` adds `action_required`: a list of `{reason, detail, command}` for what only the owner can finish: `init` lists `terms_not_accepted`, `usdc_pending`, `env_not_gitignored`, and `env_is_group_readable`; `status` lists `terms_not_accepted`. Exit codes do not change. `usdc` adds `expires_at_iso`, the connect link expiry in ISO 8601 UTC. A `.env` other users can read gets the next step `chmod 600 .env`.
- `SatsgateClient.terms()` and `SatsgateClient.accept_terms(version=None)` in `satsgate-sdk`. `accept_terms` records acceptance with `POST /v1/client/terms` for the version the server reports. Every `SatsgateError` message now carries the response `detail` when the server sends one (the first field of a 422 included), and `terms_not_accepted` names `accept_terms()`.
- `satsgate-proxy` logs one self-check line at startup: it asks the core for one unpaid 402 on the first priced HTTP route and says whether it worked. It never pays and never blocks startup.

### Changed
- A re-run of `satsgate init` uses the account saved in `.satsgate/` without asking. `--new-account` opens another one.
- A person re-running `satsgate init` sees the saved Lightning Address and keeps it with Enter. An agent re-running `init --json` without `--lightning-address` keeps the saved one.
- A YAML edited by hand no longer stops `satsgate init` when the run does not need to change it: account, Lightning Address, `.env`, terms, and snippets are done and the YAML is kept (`config: kept_edited`, warning `config_kept_edited`). When the run needs the YAML changed (`--price`, `--usdc`, `--upstream`, `--public-url`, `--path`, `--redetect`, `--mcp-path`), it still exits 3 `file_exists`, changes nothing, and lists the lines to paste. A file that is not a proxy config is still refused before any account is opened.
- When the test 402 fails because the Lightning Address provider did not respond or rejected the request, `satsgate init` says so and gives `satsgate init --lightning-address NEW --replace-lightning-address`. A failed run keeps `catalog` and `detection` in the JSON and its `next_steps` repeat the fix.
- A 502 `paywall_unavailable` from `satsgate-proxy` adds `detail`: "The seller's payment setup is not working right now. Try again later.", in the HTTP answer and in the MCP in-band notice. The proxy log names the cause and the command that fixes it. The buyer never sees the Lightning Address or the cause.
- `satsgate init --docker`: the compose service rewrites an upstream on `127.0.0.1` or `localhost` to `host.docker.internal` and adds `extra_hosts: host.docker.internal:host-gateway`. `start_command` and the first next step are the `docker compose` command.
- The price summary counts every listed route: `Prices: N routes listed (P paid, F free)`, then the routes you made free and the paths that are always free.
- A person re-running `init` on a kept price table sees it once and keeps it with Enter (`e` edits it).
- USDC without a verified wallet: a person also gets the link saved in `.satsgate/connect-link.txt` (0600) with its expiry, and the rerun command has no `--json`.
- `satsgate status` reports a Lightning Address without LUD-21 as the warning `lud21_not_supported` and exits 0, like `init`. In a terminal it ends with `Status: OK.` or `Status: needs attention (...)`.
- `satsgate init` trims the Lightning Address, drops a `lightning:` prefix, and refuses spaces or a second `@`. A `SATSGATE_API_KEY` in `.env` that the API refuses is caught before any account is opened; `--replace-api-key` replaces it, and every `env_conflict` message names the fix for its line. Next steps are ordered by impact, and `protect` steps say how to load `.env` (`uvicorn app:app --env-file .env`).

## [Package release] - 2026-12-05

`satsgate` 0.5.2 and the connect page 0.18.3. Core 0.20.11 goes with them. `satsgate-sdk` 0.10.2, `satsgate-proxy` 0.17.1, `satsgate-mcp` 0.15.0, and the hosted gate 0.15.5 are unchanged.

### Added
- `satsgate init`, `satsgate try`, and `satsgate status` take `--accept-terms`. On a server that asks for terms acceptance, a person running `satsgate init` or `satsgate try` is asked once, with the vendor declaration and a link to the terms. An agent is never asked and nothing is recorded without `--accept-terms`.
- JSON output of `init`, `try`, and `status` adds `terms`: `version`, `accepted`, `can_charge`, `grace_until`, and `next_step`. When the account cannot charge yet, `init` and `try` end with `status: "terms_required"` and exit 0. The setup is saved. `init` skips the test 402 and `try` shows no invoice.
- `satsgate status` shows a `Terms:` line. When the account cannot charge yet, it lists `terms_not_accepted` under warnings and exits 3.
- The connect page shows a second box under the wallet box when the account has not accepted the current terms: "I accept the Satsgate terms" with a link to the terms and the vendor declaration. Continue stays disabled until every box on the screen is checked. One line says whether the account cannot charge yet, can keep charging through the grace date, or is paused. The answer is sent with the signature to `POST /v1/connect/evm/verify`.

## [0.20.11] - 2026-12-05

Core 0.20.11. The terms page is version 2026-12-05; the 2026-11-27 version stays at `/terms/2026-11-27`. See the package release above.

### Added
- Account-level terms acceptance. It is enforced only when `SATSGATE_TERMS_VERSION` is the effective date (YYYY-MM-DD) and `SATSGATE_TERMS_GRACE_UNTIL` is set. `SATSGATE_TERMS_GRACE_UNTIL` must be at least 14 days after the effective date, or the core refuses to start.
- An account opened on or after the effective date cannot charge buyers, in live or test mode, until it accepts. An account opened before the effective date may keep charging through the end of the grace date (UTC). After that, charging pauses until it accepts. Acceptance turns charging back on at once.
- Only new charges stop: issuing a 402 challenge, and x402 verify and settle. A buyer who already paid a Lightning invoice still gets the unlock. The seller's own server (proxy, SDK, protect) gets HTTP 403 `terms_not_accepted` with the next step, and shows its buyer 502 `paywall_unavailable`. The hosted gate gets the neutral HTTP 503 `service_unavailable` from the core and shows its buyer the usual 502 `paywall_unavailable`.
- New table `terms_acceptances`, one row per account and version. Rows are only added. `POST /v1/client/terms` with `{"accept_terms": "<version>"}` records acceptance with the account key. The same version again is a no-op. A different version is 400 `terms_version_mismatch`. This call is not region-blocked.
- `GET /v1/client` and `GET /v1/connect/evm` add `terms_version`, `terms_accepted`, `terms_accepted_at`, `terms_grace_until`, `terms_can_charge`, and `terms_next_step`. `GET /v1/connect/evm` also adds `terms_url` when acceptance is enforced. `POST /v1/connect/evm/verify` takes an optional `accept_terms`.
- One acceptance covers the account and its sites. Accepting stamps the account's sites with the version, and `POST /v1/sites` no longer needs `accept_terms` when the account already accepted the current version.
- `GET /v1/admin/compliance` adds `terms_version`, `terms_grace_until`, `terms_grace_days_left`, and `terms_accounts_pending`.

### Changed
- The terms page (version 2026-12-05) explains how a vendor accepts, the grace period for existing accounts, the blocked countries and regions including the Crimea, Donetsk, and Luhansk regions of Ukraine, the vendor declaration, and no circumvention with a VPN, a proxy, or Tor.

## [Package release] - 2026-12-04

`satsgate-sdk` 0.10.2, `satsgate-proxy` 0.17.1, and the connect page 0.18.2. Core 0.20.10 and the hosted gate 0.15.5 go with them. `satsgate` 0.5.1 and `satsgate-mcp` 0.15.0 are unchanged; a fresh `satsgate init` picks up the new proxy and SDK within its existing ranges.

### Changed
- `satsgate-proxy` sends the buyer address (`X-Satsgate-Buyer-Ip`) on every core paywall call: challenge, verify, status, charge, and x402 verify and settle. A buyer the core refuses by region gets HTTP 451 `region_unavailable` with "Not available in your region." A refusal aimed at the seller is logged with its next step and the buyer gets 502 `paywall_unavailable`.
- `satsgate-sdk`: `paywall_verify` and `poll_paywall` take `buyer_ip`. A 451 `region_unavailable` keeps the core's next step in the error message.
- The connect page shows "Requests from this region or from Tor aren't accepted. Nothing changed. See https://satsgate.org/terms" for `region_unavailable`.

## [0.20.10] - 2026-12-04

Core 0.20.10 and the hosted gate 0.15.5. No package is released with this entry; see the package release above.

### Added
- Region block. When `SATSGATE_GEOBLOCK_COUNTRIES` is set, requests from those countries or from a Tor exit are refused. Sellers get HTTP 451 `region_unavailable` with "Requests from this region or from Tor aren't accepted. See https://satsgate.org/terms" (or `SATSGATE_TERMS_URL` when set) on signup, top-ups, payout address changes (Lightning and USDC, connect page included), site and route changes, origin checks, and paywall calls. Buyers get HTTP 451 `buyer_region_unavailable` with "Not available in your region." on 402 challenges and payment checks, Lightning and USDC, in test mode too. The hosted gate answers 451 `region_unavailable` with the same text.
- Tor exits come from the Tor Project bulk exit list. `scripts/tor_exit_update.py` downloads it, checks it, and replaces the file atomically; it keeps the old file on any error. VPNs are not blocked.
- A refusal stops only that action. It never pauses or marks the account. Reads, deletions, key and secret rotation, and webhook and alert settings stay open so a seller can wind down.
- `region_block_events` records each refusal with a keyed hash of the shortened address, never the address. Repeats within 10 minutes are recorded once. Rows older than 90 days are removed.
- `GET /v1/admin/compliance` adds `geoip_built_at`, `geoip_age_days`, `geoip_stale`, `tor_exits` (`ok`, `stale`, `missing`, or `off`), `tor_exits_count`, `tor_exits_age_hours`, `region_blocks_24h`, and `region_blocked_accounts_24h`.
- New settings: `SATSGATE_TOR_EXITS_FILE`, `SATSGATE_TOR_BLOCK`, `SATSGATE_TOR_EXITS_MAX_AGE_HOURS`, `SATSGATE_GEOIP_MAX_AGE_DAYS`.

### Changed
- With the country list set, an unreadable GeoIP database answers 503 `geoblock_unavailable` at every screened call, 402s included. A missing Tor list lets requests through and shows in compliance. A stale list is still used.
- The credit quote refusal now uses the seller text above instead of "Credit purchases are not available from this region." The error code is unchanged.
- The core reads a buyer address sent by an untrusted peer, and the new `X-Satsgate-Reported-Buyer-Ip` header, only to refuse. Buyer limits and `buyer_ip_accepted` are unchanged. The bundled Caddyfile copies a self-hosted `X-Satsgate-Buyer-Ip` into that header and still strips the original.
- The hosted gate sends the buyer address on receipt requests as well as on challenges.

## [Package release] - 2026-12-04

`satsgate` 0.5.1 and the connect page 0.18.1. Core 0.20.9 goes with them. `satsgate-sdk` 0.10.1, `satsgate-proxy` 0.17.0, `satsgate-mcp` 0.15.0, and the hosted gate 0.15.4 are unchanged.

### Changed
- While an account's payout-address mark is set, `satsgate status` and `satsgate init` say that paid service is paused for this account, with the next step: contact Satsgate support. They never say USDC is on for that account. The test 402 diagnosis says the same. JSON adds `usdc.payee_flagged`.
- The connect page shows the paused state before and after signing. After signing, the heading is "Address saved" instead of "Verified ✓" while the account is marked. A listed address refused at connect uses the same paused copy (`paid_service_paused`), not a prompt to try a different wallet.
- `satsgate init` ends the wallet wait when the account becomes flagged during connect, even if no address was saved, and prints the paused next step.

## [0.20.9] - 2026-12-04

Core 0.20.9. No package is released with this entry; see the package release above.

### Added
- `payee_blocked_addresses` records, per account, the addresses that triggered the account mark (`clients.payee_flagged_at`). `payee_flag_events` is the audit trail. Both are additive. The audit trail stores the shortened address only.
- Admin, with the admin token and outside the public OpenAPI: `GET /v1/admin/payee-flags` lists flagged accounts, recorded addresses, and the last 100 audit events, with shortened addresses. `POST /v1/admin/clients/{client_id}/payee-flag/clear` and `POST /v1/admin/payee-blocked-addresses/{blocked_id}/unblock` need a reason. They refuse with `address_still_listed`, `origin_address_unknown`, or `ofac_list_unavailable` unless the OFAC list is available and every recorded flagging address of the account is off it.
- `GET /v1/admin/compliance` adds `payee_flagged_accounts`, a count for monitoring.
- `GET /v1/client` adds `payee_flagged` and `payee_flag_next_step`.
- One-time startup pass: for an account already marked whose current address is on the OFAC list, it records that address. It never lifts a mark. It waits for the next start while the OFAC list is missing.

### Changed
- The account mark lifts automatically, with an audit row, only when every recorded flagging address is off the OFAC list, checked when the list is reloaded or consulted. Connecting a different address never lifts it.
- While the mark is set, paid service is paused for the whole account: the gate and the core issue no 402 challenges or receipts on any rail for its sites. Buyers get HTTP 503 `service_unavailable`. Credit top-ups are refused with `paid_service_paused`, and admin credit refunds stay refused. The credit balance is kept. A Lightning top-up invoice issued before the mark and paid later is still credited.
- Connecting or verifying a USDC payout address that is already on the OFAC list flags the account the same way a later listing does: the address is recorded as the flagging address, paid service is paused, and the mark lifts only when that address leaves the list. The call returns 403 `paid_service_paused` with the seller hint. The address is not saved.
- A blocked address cannot be connected again for the same account (403 `payee_not_allowed`).
- `PATCH /v1/sites/{slug}` refuses to turn USDC on while the account is marked: 403 `payee_flagged`, with a hint.
- The seller email sent when an account is marked says that paid service is paused, Lightning included, and gives the next step: contact Satsgate support.
- Lifting the mark restores Lightning by itself. USDC stays off until the seller turns it back on under the step 6 resume rules.

## [Package release] - 2026-12-04

`satsgate` 0.5.0. `satsgate-sdk` 0.10.1, `satsgate-proxy` 0.17.0, and `satsgate-mcp` 0.15.0 are unchanged. Core stays 0.20.8 and the hosted gate 0.15.4. No production change.

### Added
- `satsgate init` writes a price table: every path costs 10 sats (`/**`, methods GET, POST, PUT, PATCH, DELETE), and `/health`, `/docs`, `/openapi.json`, `/robots.txt`, and `/favicon.ico` are free paths. It reads the route list the upstream publishes (`/openapi.json`, `/swagger.json`, `/v3/api-docs`, `/docs/openapi.json`, `/api/openapi.json`, `/swagger/v1/swagger.json`; 3 seconds per request, 8 in all) or `tools/list` of a remote MCP server, and lists each route or tool. It only reads and never calls a tool. Without a list, the table starts with every path at 10 sats.
- One review screen in human mode: `/weather 15`, `/stats free`, `/old remove`, `u` for USDC, Enter to confirm. Above 30 routes the table groups them by first segment. Each step prints one line of context.
- `--price TARGET=SATS|free`, repeatable, for routes (they start with `/`) and MCP tools. `--usdc` (live), `--usdc=test`, and `--usdc=off`.
- USDC from `init`: on in live mode when the wallet is already verified; otherwise one question, the connect link, and a wait that turns USDC on when the wallet connects. Agents get `usdc.status: pending`, the link in `.satsgate/connect-link.txt`, and the exact command to finish.
- JSON: `config`, `catalog`, `detection`, and `usdc.status`, `usdc.mode`, `usdc.wallet_verified`. Existing keys keep their meaning. `satsgate status` adds `free_paths`, and for each route `usdc_mode` and, on MCP routes, `default` and `free_tools`.
- Error messages name the command or flag that fixes them.

### Changed
- MCP: tools not named are charged 10 sats (`default` is a price, not `free`). `--paid-tool NAME=SATS` is the same as `--price NAME=SATS`, and the `example_tool` placeholder is gone.
- A new API config charges every path, not only `/paid/**`. `--path PATH` still writes the single-route config of 0.4 byte for byte.
- `--want-usdc` is the old name of `--usdc=test`. It still works and warns `want_usdc_renamed`.
- The origin HMAC check that `--framework` copies is called the proxy signature check in the CLI and the READMEs. The hosted gate origin check (`verify-origin`) keeps its name. No JSON key changes.
- The packages table in the README lists the current versions.

### Compatibility
- A YAML written by satsgate 0.2 to 0.4 is kept on a re-run, with its route and prices. A table written by 0.5.0 carries an `# init-checksum:` line; a re-run keeps it unless it was edited, and an edited file is never overwritten.

## [Package release] - 2026-11-30

`satsgate-proxy` 0.17.0, `satsgate-mcp` 0.15.0, and `satsgate` 0.4.0. `satsgate-sdk` is unchanged. Core stays 0.20.6 and the hosted gate 0.15.3. No production change.

`satsgate` 0.4.0 requires `satsgate-proxy` 0.17.0 or later 0.17 and, with the `mcp` extra, `satsgate-mcp` 0.15.0 or later 0.15. The proxy image is `ghcr.io/mike-io-hash/satsgate-proxy:0.17.0`.

### Added
- `@paid_tool(sats=N)` and `protect(mcp.streamable_http_app())` charge for individual tools of a FastMCP or MCP Python server from inside the app, with no proxy process: one decorator per priced tool and one line per app. Import from `satsgate`. Buyers get the same 402 as from the proxy (HTTP 402 or the in-band price notice). A tool is charged only after it succeeds. Unmarked tools, the handshake and the tool list stay free. See [proxy/README.md](proxy/README.md#charge-from-inside-a-python-app).
- `satsgate init --kind mcp` prints a next step that names `@paid_tool` and `protect`.
- `satsgate-mcp`: optional `preimage` on `pay_and_fetch`, `check_payment` and `remote_call_tool` so a human payment can finish when the seller's Lightning Address does not advertise LUD-21 verify.

### Changed
- `satsgate-mcp` human copy now states when a payment can finish from any Lightning wallet (LUD-21 verify) and when a preimage is needed.
- The `satsgate-mcp` terminal invoice QR is drawn with block characters a phone camera can scan. The PNG is unchanged.
- The expected HTTP error from `server/discover` on an earlier MCP version is no longer also logged as a generic `request … -> 400` line.

## [Package release] - 2026-11-30

`satsgate-proxy` 0.16.0 and `satsgate` 0.3.0. `satsgate-mcp` and `satsgate-sdk` are unchanged. Core stays 0.20.6 and the hosted gate 0.15.3. No production change.

`satsgate` 0.3.0 requires `satsgate-proxy` 0.16.0 or later 0.16. The proxy image is `ghcr.io/mike-io-hash/satsgate-proxy:0.16.0`.

### Added
- `protect(app)` and `@paid(sats=N)` charge for routes of a FastAPI or Starlette app from inside the app, with no proxy process and no origin check: one decorator per priced route and one line per app. Import both from `satsgate`. `protect` reads the restricted key from `SATSGATE_API_KEY` and raises at import without it. Buyers get the same 402 (L402, and x402 when `usdc="test"` or `"live"`). A payment is confirmed before the route runs and charged only after a 2xx. Routes without `@paid` are not buffered and make no call to the API. See [Charge from inside a Python app](proxy/README.md#charge-from-inside-a-python-app).
- `satsgate init` for an API adds a next step that names `@paid` and `protect`.

### Changed
- `satsgate-proxy` adds `settings_from_mapping`, the YAML checks for an already parsed config. Proxy behavior is unchanged.

## [Package release] - 2026-11-29

`satsgate` 0.2.1. `satsgate-proxy`, `satsgate-mcp`, and `satsgate-sdk` are unchanged. Core stays 0.20.5 and the hosted gate 0.15.3. No production change.

### Changed
- `satsgate try --check <payment_hash>` now finishes the unlock once the payment is confirmed, like interactive mode: it sends one request through the in-process proxy, returns the demo origin's response in `paid.origin_response`, and uses one free unlock. A repeat check returns the same response with `already_unlocked: true` and uses nothing more. A check of an unpaid invoice still uses nothing.
- `paid` adds `unlocked`, `already_unlocked`, and `free_unlocks_left` in both modes. Existing fields are unchanged.
- A payment whose access window ended before it was unlocked returns `expired`.

## [Package release] - 2026-11-29

`satsgate` 0.2.0. `satsgate-proxy`, `satsgate-mcp`, and `satsgate-sdk` are unchanged. Core stays 0.20.5 and the hosted gate 0.15.3. No production change.

`satsgate` 0.2.0 requires `satsgate-proxy` 0.15.1 or later 0.15 and adds `segno` for the terminal QR.

### Added
- `satsgate try` pays a demo paywall once, to your own Lightning Address. The demo origin, the proxy, and the buyer run in one process, and nothing listens on a port. It shows the invoice as a QR a phone camera can scan, waits for the payment, and prints the unlocked response. The payment is real and goes to your own address; pay it from a different wallet. It mints a restricted key for the run, revokes it at the end, and writes only under `.satsgate/`.
- `satsgate try --json --no-wait` returns the invoice at once, with `status` `awaiting_payment` and a `check_command`. `satsgate try --check <payment_hash>` reads once whether it was paid: `paid`, `pending`, `expired`, or `preimage_required`. `--preimage` finishes a payment to an address without LUD-21 verify. A check does not debit and does not use a free unlock.
- `satsgate status` shows the account, the Lightning Address and its last LUD-21 check, the free unlocks left, the prepaid balance, paid unlocks in the last 24 hours, the routes and USDC per route from the YAML, and whether the local proxy answers `/healthz`. `--check-address` checks the address again. It reads existing endpoints and never prints a key. Exit 3 means something needs a decision.
- `satsgate init --kind mcp` writes an MCP route priced per tool. `--paid-tool NAME=SATS` sets each paid tool and can be repeated. Without it the route uses `example_tool` at 10 sats and warns `example_tool_placeholder`. The check is an unpaid `tools/call` through the in-memory proxy. The JSON adds `kind`.
- When the Lightning Address is missing or does not advertise LUD-21 verify, `init` and `try` list providers that advertised LUD-21 verify on a given date, in the new `address_options` JSON field and in human mode. The live check on your own address is what counts. In human mode, `init` offers to try another address.

### Changed
- Human mode asks what you are charging for (API or MCP) and no longer asks about USDC test mode or the origin snippet. Use `--want-usdc` and `--framework`. Agent mode defaults to `--kind api`, and its existing JSON fields are unchanged.
- When USDC is off, the next steps of a successful `init` include: to also accept USDC on Base, run `satsgate init` again with `--want-usdc`. If that run mints a connect link, the next step is to connect the wallet and run `satsgate init --want-usdc` again.
- `init` saves the LUD-21 result in `.satsgate/last-check.json` for `satsgate status`.

## [0.20.8] - 2026-12-03

Core 0.20.8 and hosted gate 0.15.4. No package is released.

### Added
- A hosted-gate route may end with `/*`, with the star as its own final segment. That route prices the path and every path under it. An exact stored route wins. Otherwise the longest matching prefix wins. The resource, the macaroon, the x402 offer and the receipt use the requested path, so a payment for one path does not unlock another.

### Changed
- The default of `SATSGATE_SITES_MAX_ROUTES` is 200 routes per site. It was 20. The maximum stays 200.

## [0.20.7] - 2026-12-03

Core 0.20.7. No package is released. The hosted gate stays 0.15.3.

### Added
- On `/connect`, a merchant can turn USDC back on in the same signature that sets a payout address. Core resumes USDC only when the signed text contains the action line, and only for sites an address change switched off (`sites.x402_paused_at`).
- `GET /v1/connect/evm` adds `usdc_sites_on` and `usdc_sites_paused`. Both are counts. The response has no site names.
- Owner site views (`GET /v1/sites/mine`, `GET /v1/sites/{slug}`) add `x402_paused`. The public directory does not.
- `POST /v1/connect/evm/verify` adds `usdc_resumed_live`, `usdc_resumed_test`, `usdc_not_resumed`, `usdc_paused`, `usdc_dead_sites`, `usdc_funded` and `usdc_blocked`. The request body has no new field.
- The `payee_evm_changed` webhook and email data add `rails_resumed`, `rails_resumed_live`, `rails_resumed_test`, `rails_paused`, `rails_dead` and `funded`. Every earlier field is unchanged.
- Sites that an address change turned off before 0.20.7 carry no mark and are not turned back on by this. Turn them on with `PATCH /v1/sites/{slug}`.

### Changed
- The USDC payout alert says when USDC was turned back on, or that USDC is off and how to turn it back on from a new connect link. A change that leaves USDC as it was keeps the previous subject and text.
- The connect page shows that choice on the confirm step, before the merchant signs. Signing is free and moves no funds.

## [0.20.6] - 2026-11-30

Core 0.20.6. Gate 0.15.3, `satsgate-proxy`, `satsgate-mcp`, `satsgate-sdk`, and `satsgate` are unchanged.

### Fixed
- x402 offers stay payable when a standard client signs a moment after the offer was shown, or when the same buyer gets a reused offer. `maxTimeoutSeconds` in `PAYMENT-REQUIRED` now states the seconds left to sign, 10 seconds before the offer ends. A signature valid past the offer end is still refused.
- An offer with 30 seconds or less left is no longer reused. A new offer is issued.

## [0.20.5] - 2026-11-28

Documentation and hosted gate onboarding improvements. Core **0.20.5** and hosted gate **0.15.3**. Packages are unchanged and nothing is published. No new table, column, or environment variable.

### Changed
- The README, the customer quickstart, the API reference, and the gate README describe the open hosted gate: a new site goes live by itself after a successful origin check and acceptance of the current terms. The self-hosted proxy needs no approval.
- `POST /v1/sites` returns a note that matches the server: approval by itself after the origin check and the current terms, or operator approval when `SATSGATE_SITES_AUTO_APPROVE` is off.
- Owner site views include `activation`, with `live` and the `reasons` a site is not live yet.
- `terms_not_accepted` returns `terms_version` and `terms_url`. `/.well-known/satsgate.json` adds `terms_version` and a current `description`.
- The hosted gate answers 404 `site_not_active` with a `hint` for a registered site that is not approved, instead of `not_found`. Pending and disabled look the same. An unknown slug still answers `not_found`. Nothing is charged.
- The Lightning `hint` in a gate 402 says that a retry without a preimage works only when the seller's Lightning Address supports LUD-21 verify.

## [Terms] - 2026-11-27

The hosted-gate terms at `https://satsgate.org/terms` take effect on 2026-11-27. The previous terms stay at `/terms/2026-11-13`. Core stays 0.20.4 and the hosted gate 0.15.2. This release does not publish packages and does not turn auto-approve on.

- The terms name the existing public contact for abuse reports and for a manual prepaid-balance credit claimed within about 30 days.
- They state that a paid tool call on a remote MCP server is the same live unlock, that `satsgate init` opens the free test account, that a person paying a Lightning QR needs LUD-21 verify (otherwise USDC on Base or the payment preimage), and that USDC on Base uses x402 and is paid to the vendor's wallet.

## [Package patch releases] - 2026-11-27

`satsgate-proxy` 0.15.1 (and the image `ghcr.io/mike-io-hash/satsgate-proxy:0.15.1`), `satsgate-mcp` 0.14.1, and `satsgate` 0.1.4. `satsgate-sdk` stays 0.10.1.

Core stays 0.20.4 and the hosted gate 0.15.2. No production change.

`satsgate` 0.1.4 requires `satsgate-proxy` 0.15.1 or later 0.15 and, with the `mcp` extra, `satsgate-mcp` 0.14.1 or later 0.14. `satsgate init --docker` writes the 0.15.1 image.

- `satsgate init` reports whether the Lightning Address advertises LUD-21 verify, in the new `lud21` JSON field and in human mode. It reads the status of the unpaid test invoice once. Nothing is paid or debited, and no second invoice is created. An address without LUD-21 verify adds the warning `lud21_not_supported`. A check without an answer adds `lud21_not_checked`. Neither changes the exit code.
- The README says when a person paying the QR needs LUD-21 verify.
- `satsgate-mcp`: `remote_call_tool` now reports `paid: true` and `paid_sats` when it finishes a call that a person paid in `mode=human`. A call with a stored token still reports `paid: false`.
- `satsgate-mcp`: when a server answers `server/discover` with an HTTP error and the client uses `initialize`, one INFO line says so. The HTTP client libraries log only warnings.
- `satsgate-proxy`: `GET /healthz` returns compact JSON.

## [Package releases] - 2026-11-26

`satsgate-proxy` 0.15.0 (and the image `ghcr.io/mike-io-hash/satsgate-proxy:0.15.0`), `satsgate-mcp` 0.14.0, and `satsgate` 0.1.3. `satsgate-sdk` stays 0.10.1.

Core stays 0.20.4 and the hosted gate 0.15.2. No production change.

`satsgate` 0.1.3 requires `satsgate-proxy` 0.15 and, with the `mcp` extra, `satsgate-mcp` 0.14. `satsgate init --docker` writes the 0.15.0 image.

`satsgate-proxy` 0.15.0 can price MCP routes per tool.

- Only `tools/call` is charged, and the price depends on the tool name.
- Other MCP messages are forwarded free and signed.
- The request is checked before an invoice is minted.
- A failed tool call takes no unlock fee and no use.
- `GET` on an MCP route is 405.
- Routes that do not set `mcp` are unchanged.
- The price notice on an MCP route is a tool result in an HTTP 200 response, with `isError: true`, the offer in `structuredContent`, and the same JSON as text, so a standard MCP client can read it. Set `signal: http_402` on the route to keep the HTTP 402.
- An x402 payment can be sent in `params._meta["x402/payment"]` of the `tools/call`. The proxy removes it before the request reaches the origin, and returns the settlement in `result._meta["x402/payment-response"]` and in the `PAYMENT-RESPONSE` header.
- A Lightning payment on an MCP route still uses the `Authorization: L402` header.

`satsgate-mcp` 0.14.0 can call tools on a remote MCP server.

- `remote_list_tools` lists the tools of a remote MCP server. It never calls a tool and never pays.
- `remote_call_tool` calls one tool. It speaks both the session handshake and the 2026-07-28 protocol, and reads the price from an HTTP 402 or from the in-band price notice.
- The handshake, the tool list, and an unknown tool are never paid. A failed call without a price is never paid.
- Lightning is paid with the existing NWC wallet or by a person paying the invoice. USDC on Base is paid with a `PAYMENT-SIGNATURE` from an external wallet, sent in `params._meta["x402/payment"]`. The existing caps apply.
- A token is stored per server and tool, and parallel calls to the same tool wait for one another, so one unlock that covers several calls is paid once.
- Paid retries of `pay_and_fetch` and `check_payment` keep the `Accept` header of the first request.

### Security
- `satsgate-proxy`: a request path with a `.` or `..` segment, also when percent-encoded, a backslash, or an encoded slash or backslash is now 404 before free paths and routes are matched. Such a path could otherwise reach a different path on the origin than the one the proxy matched.

## [0.20.4] - 2026-11-19

Core **0.20.4**. Hosted gate stays **0.15.2**. Packages are unchanged and nothing is published. No new table, column, or environment variable.

### Fixed
- Spelling of "millisatoshis" in the descriptions of `GET /v1/usage/forecast` and `POST /v1/topup/lightning`, shown in `/openapi.json` and `/docs`.
- The same spelling in the help and error text of the credit conversion tool (`app/migrate_credits_to_msat.py`).

## [Package patch releases] - 2026-11-18

Documentation and package metadata improvements.

`satsgate-sdk` 0.10.1, `satsgate-proxy` 0.14.2, `satsgate-mcp` 0.13.1, and `satsgate` 0.1.2.

Core stays 0.20.3 and the hosted gate 0.15.2. No production change.

- Clearer README.
- API reference moved to `docs/api.md` and self-hosting to `docs/self-hosting.md`.
- Updated install instructions (published packages and the GHCR image).
- Metadata cleanup.
- Example values replaced with placeholders.
- Deploy notes renamed.
- Publishing guide updated.
- `satsgate-mcp --help` and `--version`.

## [Release workflows] - 2026-11-17

Core stays **0.20.3** and the hosted gate stays **0.15.2**. This pull request adds the release workflows and the proxy image workflow. It publishes nothing: no PyPI, TestPyPI, or GHCR upload, and no tag or release. The date is the ART date of this change.

### Changed
- The Python packages use the SPDX license form, and each wheel ships `LICENSE`.
- `satsgate` is **0.1.1**. `init --docker` names the public GHCR proxy image and no longer writes a local Dockerfile. A probe works inside a running event loop. The compose file uses a long bind mount and a tmpfs target inside the container. To turn USDC test mode off, delete the YAML and run `init` again.
- M-1: `docs/terms/2026-11-13.md` is the frozen terms source, and `scripts/build_terms.py` renders every dated snapshot from it.
- M-8: `atomic_write` stays owner-only, an agent-mode env conflict does not prompt, a challenge that is not 10 sats fails, and each symlink check is tested.
- M-10: the live x402 test records the restricted key, the network, and the amount on the `paywall_verify` ledger row.

## [0.20.3] - 2026-11-17

Core **0.20.3**. Hosted gate stays **0.15.2**. Packages were not published. `satsgate init` is not installable from PyPI until the release workflows.

### Fixed
- USDC test payments through a self-hosted proxy no longer use quota or balance.
- A new account can take USDC through a self-hosted proxy using its free unlocks.
- A dated `/terms` path is cached for a year only when that page exists. A dated 404 is `no-store`.

### Added
- `satsgate` **0.1.0** adds `satsgate init`. It writes a self-hosted paywall config and checks it with a 402 that does not pay.
- Python SDK **0.10.0** adds `SatsgateClient.create_connect_link()`.

### Changed
- `satsgate-proxy` **0.14.1** no longer warns about a cheap per-request price. `pricing.sats_per_credit` in an old config still loads and is ignored.

## [0.20.2] - 2026-11-17

Core **0.20.2**. Hosted gate stays **0.15.2**. Packages were not published.

### Added
- The apex Caddy serves `/terms` and a frozen copy at `/terms/2026-11-13`, built from `docs/hosted-gate-terms.md`. The HTML is generated by `scripts/build_terms.py` and is not committed.
- Python SDK **0.9.0** adds `create_account`, `topup_lightning`, and `topup_usdc`. The package was not published.
- `satsgate-proxy` `pyproject.toml` is **0.14.0**, matching the code. `satsgate-mcp` stays **0.13.0**. The three existing packages carry Apache-2.0 metadata. None of them was published to PyPI or GHCR.
- `terms_url` on `GET /v1/plans`, the 201 of `POST /v1/accounts`, and `GET /v1/client` when `SATSGATE_TERMS_URL` is set. Unset, the key is present and `null`, the same as `/.well-known/satsgate.json`. Signup still does not ask the caller to accept the terms.

### Changed
- A paywall that cannot debit points at `POST /v1/topup/lightning` or `POST /v1/topup/usdc`.
- Public rate notes say the primary read is fresh for 3,600 seconds and the internal backup for 180 seconds. They do not name a rate source.

At deploy, `terms_url` becomes `https://satsgate.org/terms` instead of `null` on the well-known document and on the surfaces above. `SATSGATE_TERMS_VERSION` stays `2026-11-13`. This release does not publish packages and does not turn auto-approve on.

## [0.20.1] - 2026-11-13

Core **0.20.1**. Hosted gate stays **0.15.2**. Python SDK **0.8.0**, self-hosted proxy **0.14.0**, satsgate-mcp **0.13.0**, and the connect page **0.17.0** are unchanged. Packages were not published.

### Changed
- One effective BTC/USD quote for Satsgate's own USDC math and for buyer 402s. The primary read is an on-chain price. An internal backup is used only when that read is missing or unusable. The quote cache default is 60 seconds. The primary read is fresh for 3,600 seconds. The backup stays fresh for 180 seconds.
- `SATSGATE_ACCOUNTING_RATE_STALE_S` is the primary-read freshness window. `SATSGATE_ACCOUNTING_RATE_TIMEOUT_S` is the RPC timeout.

### Breaking
- `GET /v1/rates` no longer has `sources`. A usable quote returns `pair`, `value`, `fetched_at`, `status`, and `source` (`oracle` or `fallback`).
- A USDC top-up 402 `rate.source` is `oracle` or `fallback`. It no longer names the previous accounting vendor or the backup.
- Buyer quotes follow the same effective rate as accounting. An offer that was already issued still keeps the amount and the fee that were locked on it.

### Removed
- The previous third-party price API, and its API key setting. Core 0.20.0 had used that API for its own USDC math. The setting was removed.

### Added
- Optional `SATSGATE_BASE_RPC_FALLBACK_URL`, empty by default. Same https rules as `SATSGATE_BASE_RPC_URL`. It is tried once when the primary Base RPC does not answer.

## [0.20.0] - 2026-11-13

Core **0.20.0**, hosted gate **0.15.2**, Python SDK **0.8.0**, self-hosted proxy **0.14.0**, satsgate-mcp **0.13.0**. The connect page stays **0.17.0**.

### Breaking
- Prepaid balance is `balance_msat` (integer) and `balance_sats` (3-decimal string). `credits` is no longer a balance field on `GET /v1/balance`, `GET /v1/client`, or the usage responses.
- `POST /v1/accounts` opens an account. The `sg_` key is returned once, with status 201. A body with extra fields is rejected.
- Credit packs are retired. `GET /v1/topup/{trial,starter,growth,scale,hyper,mega}` and the matching `/x402` URLs return `410` `packs_retired`. Top up with `POST /v1/topup/lightning` (`{"sats": N}`) or `POST /v1/topup/usdc` (`{"usd": "1.00"}` or `{"usd_atomic": N}`).
- An unauthenticated Lightning top-up can still create the first account, and it uses the same signup counters as `POST /v1/accounts` (3 per IP per UTC day, 100 global per UTC day).
- `GET /v1/plans` describes model B. It is no longer a Trial–Mega catalogue. `GET /v1/usage/forecast` does not recommend a pack.
- `cost_credits`, if sent, is accepted and ignored. The live debit is the formula (2 sats, 10% cap, USDC floor), after the monthly free quota.
- An `sgr_` key can read balance, quota, forecast, and advice, including `GET /v1/balance`. It cannot sign up, top up, change the payee, refund, or rotate.

### Added
- 500 free successful live unlocks per UTC month, shared by accounts that pay out to the same Lightning Address or the same verified EVM address. Prepaid is charged only after that quota. The fee is locked when the challenge is issued.
- A conversion tool, `python -m app.migrate_credits_to_msat`, turns existing credits into 2,000 msat each. It does not open a database it was not given. Production apply is a later step and needs a separate OK.
- Accounting BTC rate (a third-party price API, with an exchange median as an internal backup) for Satsgate's own USDC math. A missing or stale rate rejects a USDC top-up and a live USDC-priced challenge with `503` `rate_unavailable`. It does not stop Lightning.
- Seller advice: `add_lightning` under US$0.01, and `balance_low` / `balance_zero` on the account. These are not attached to a buyer 402.
- `POST /v1/admin/clients/{id}/refund` credits prepaid balance. It does not pay Lightning or USDC out. The audit line does not include the admin token. Automatic repair credits a second debit or a debit with no settlement.
- Webhook kinds `balance.low` and `balance.zero`, edge-triggered.

### Changed
- Hosted gate stays **0.15.2**. When core will not issue a challenge, the buyer still receives `502` `paywall_unavailable`. The body does not contain `insufficient_balance`. The seller sees `409` `insufficient_balance`.
- SDK **0.8.0**. `list_plans()` returns the model B document. There is no pack array to index. It still sends `cost_credits`, which core ignores, and still reads `charged_credits`.
- MCP **0.13.0**. `credits_balance` reads `balance_msat` and the estimate. An `sgr_` key is allowed. The tool does not top up or rotate.
- Terms text in `docs/hosted-gate-terms.md` is model B, without a draft banner. `SATSGATE_TERMS_VERSION` is still set at deploy.

The paragraphs below are the 0.19.1 notes.

Core **0.19.1**, hosted gate **0.15.2**, Python SDK **0.7.0**, self-hosted proxy **0.14.0**, satsgate-mcp **0.12.0**. The connect page stays **0.17.0**.

### Added
- `POST /v1/client/api-key/rotate` replaces the account key immediately. The new `sg_…` key is returned once. There is no grace period. Restricted `sgr_` keys are not changed. Only the current account key in `X-Api-Key` can call it.
- A seller security webhook. `PUT /v1/client/webhook` registers an https URL and returns a `whsec_…` signing secret once. Replacing the URL keeps the secret unless `rotate_secret` is true. `GET` returns the URL, whether it is enabled, a secret prefix, and the last delivery, never the secret. `DELETE` removes it and drops deliveries that have not been posted. `POST /v1/client/webhook/test` queues a `webhook_test` event. Deliveries are `POST` JSON with `Satsgate-Webhook-Id`, `Satsgate-Webhook-Timestamp`, and `Satsgate-Webhook-Signature: v1=<hex HMAC-SHA256>`. The HMAC key is the UTF-8 bytes of the whole `whsec_` string, over `{timestamp}.{raw body}`. Receivers should reject a timestamp more than 300 seconds off. The secret is encrypted with `SATSGATE_SITE_SECRET_KEY`. A missing key is `503 webhooks_unavailable` and nothing is stored in plaintext.
- Webhook events are `payee_lightning_changed`, `payee_evm_changed`, `payee_ofac_flagged`, `alert_email_changed`, `alert_email_removed`, `account_key_rotated`, and `webhook_test`. Confirmation emails stay email-only. A 2xx is delivered. Other failures retry up to 5 sends (the first try plus 4, after 60s, 5 minutes, 30 minutes, and 2 hours) and then fail. HTTP 404 or 410 disables that webhook and, when a confirmed alert address exists, queues a `webhook_disabled` email. `SATSGATE_WEBHOOKS=0` stops the sender thread. Accounts with no webhook are unchanged.

### Changed
- Security alert emails now say to rotate the account key with `POST /v1/client/api-key/rotate` first, then to write to support so the operator can pause the sites. They still say never to send a key, seed phrase, or private key. The sanctions email is unchanged: rotating a key does not lift an OFAC block.
- `SECURITY.md` no longer says the account key cannot be rotated.
- Account-key rotation and webhook create, replace, delete, and test share `SATSGATE_RL_MAX_SECURITY` (default 10) per `SATSGATE_RL_WINDOW_SECONDS`. The bucket is the client id, so a new account key does not reset it. Only the current account key is charged. A restricted key is not.

### Fixed
- Every public gate 402 with a JSON body includes `abuse_contact` when `SATSGATE_ABUSE_CONTACT` is set. That is the unpaid Lightning, x402, and dual challenge, and also `payment_pending`, `expired`, and any other rejected 402. An empty setting omits the key. Nothing is hardcoded. HEAD stays an empty body with the same status and the same cache, link, and authenticate headers. Statuses other than 402 are unchanged.
- Recovering an x402 receipt after the offer expires also returns the original `PAYMENT-RESPONSE` header and `payment_response` field. The header is rebuilt from the persisted settlement for that authorization: transaction, payer, and network. The lookup uses network, asset, and payer as well as the nonce, and only after the exact signature hash matches. There is still no second verify, settle, debit, ledger row, or facilitator call. Test-mode receipts are included; `credit_charged` is not required. If that settlement is missing or does not match the offer, client, resource, or receipt network, the answer is `502 paywall_unavailable` with no receipt and no header, and nothing is written. A wrong signature stays `402 expired`. An expired receipt, while recovery is enabled, stays `401 token_expired`.
- `SATSGATE_X402_RECEIPT_RECOVERY_SECONDS=0` disables that expired-offer fallback, including the same second as settle, and does not load the origin secret or rebuild a header. The process still starts. The default remains 600. `0` and `86400` are valid; negatives, non-integers, and values above 86400 still refuse to boot without echoing the raw value. A positive window stays inclusive at `settled_at + window`. A replay inside an offer that is still valid is unchanged.
- The OFAC updater streams the PublicationPreview file to a temporary file in chunks of at most 64 KiB and parses that file twice with iterparse. Each finished element is detached from its parent by identity, including when the parser has already attached later siblings. Children of a `Feature` stay until that feature's text is extracted. Memory follows the open path, the feature being read, the type table, and the unique addresses, not the number of siblings already handled. It no longer falls back to the legacy treasury.gov URL. A failed download, a short body, a parse error, or a failed replace leaves the previous list in place, removes temporary files, and exits non-zero. Bytes actually written are what count, not Content-Length. The public `# source` line is the canonical PRIMARY URL. A presigned redirect query is not printed or stored.
- If the DNS worker cannot be constructed or started, its lookup permit is released once and the attempt is `fetch_failed`. No POST is made. A worker that did start still releases the permit itself, including when the caller has already timed out. A full set of four lookups still fails the next one immediately.
- Each blocking socket call on a webhook delivery — connect, TLS handshake, write, and every header or body read — is limited to the time still left on the single deadline chosen before DNS. Nothing starts once that deadline has passed. A stalled TLS read ends the worker by the deadline plus the existing 0.1 second grace. A partial body, including after a 200, 404, or 410 status, is a failed attempt and is not treated as that status. The private per-delivery client, the public-IP pin, certificate checks, and the 4 KiB raw cap are unchanged.

Tests for these six fixes are in `tests/test_satsgate_gate.py`, `tests/test_receipt_acceptance.py`, `tests/test_ofac_evm_update.py`, and `tests/test_security_webhook.py`. The OFAC memory check uses a clean child process on synthetic 16 MiB and 128 MiB files with the same address set.

Deploy core 0.19.1 and the gate 0.15.2 together. Do not rebuild the proxy, the MCP server, the SDK, or the connect page, and do not publish packages. Back up `satsgate.sqlite3` and the OFAC list. Record the current image ids and tag rollback images `pre-0.19.1` (core) and `pre-0.15.2` (gate). No migration and no payment reconciliation. Confirm `GET /health` reports `0.19.1` and the gate `GET /healthz` reports `0.15.2`, and that the gate abuse-contact environment variable is set, without printing the environment. The recovery window defaults to 600. An operator value of 0 now really disables that fallback. Run `scripts/ofac_evm_update.py` once by hand, check that the list has at least 100 addresses, that the log and the source line do not contain a presigned query, and note the RSS. Leave the address count at whatever that file contains. Do not change cron from this release. Smoke on a disposable account with no real payment: the 402 contact on expired and pending, the recovered header, a delivery that hits the deadline, and a fast webhook. Rollback is the previous images. Restore the OFAC file only if this run replaced it. Do not restore the database blindly after a payment.

The paragraphs below are the 0.19.0 notes.

Core **0.19.0**, hosted gate **0.15.1**, Python SDK **0.7.0**, self-hosted proxy **0.14.0**, satsgate-mcp **0.12.0**. The connect page stays **0.17.0**.

### Fixed
- Webhook response reads are raw bytes with `Accept-Encoding: identity`. The 4 KiB cap is applied before decompression, and reaching that cap is not a timeout. One 5 second wall-clock budget starts before DNS and covers connect, TLS, the request, the response headers, and the body. It is not restarted when the body starts. If it runs out at any point, including after part of the body has arrived, the connection is closed and that attempt fails and is retried. A response that finishes inside the budget is kept.
- Each webhook send reserves its attempt before the POST. A crash and reclaim cannot produce a sixth send. The result is applied only for that reserved attempt.
- Webhook create, URL change, secret rotation, re-enable, delete, and a 404 or 410 disable write a ledger row in the same transaction. The row has no secret, URL, query, or signing header.

Deploy core 0.19.0 only. Do not rebuild the gate, the proxy, the MCP server, or the connect page, and do not publish packages. Back up `satsgate.sqlite3` and record the current core image id. Tag the rollback image `pre-0.19.0`. Startup adds `client_webhooks` and `webhook_outbox`. It also keeps the nullable `gate_receipts.signature_sha256` and `gate_receipts.settled_at` columns from 0.18.1. Existing rows stay. There is no backfill. Confirm `SATSGATE_SITE_SECRET_KEY` is set (64 hex characters) before relying on webhooks. `SATSGATE_WEBHOOKS` defaults to on. On a disposable test account: create a key, `PUT` a webhook pointed at a test receiver, rotate the account key, and check `webhook_test` and `account_key_rotated` with the quickstart verifier. Do not rotate client 1. `GET /health` reports `0.19.0`. Rollback is the `pre-0.19.0` image. The new tables stay, and they are harmless. The gate stays 0.15.1.

The paragraphs below are the 0.18.1 notes.

Core **0.18.1**, hosted gate **0.15.1**, Python SDK **0.7.0**, self-hosted proxy **0.14.0**, satsgate-mcp **0.12.0**. The connect page stays **0.17.0**.

The hosted gate only charges. It never calls, relays, or serves the seller. A paid request returns HTTP 200, a compact HS256 receipt (`typ` `satsgate-receipt+jwt`), and `redeem_url`. The buyer repeats the request at the seller with `Satsgate-Receipt`. The seller checks the receipt offline (SDK, proxy `mode: receipt`, or the Express snippet). `pay_and_fetch` does both hops. A credit is taken when the receipt is issued, on Lightning after the invoice is confirmed and on USDC after settle. Test mode (`x402_mode: test`) mints and stores a receipt and does not debit. Self-hosted `POST /v1/paywall/*` is unchanged and still debits on settle. `SATSGATE_SITES_AUTO_APPROVE` stays off. It can approve only after a successful origin check, acceptance of the current `SATSGATE_TERMS_VERSION`, and an account that is not suspended. Terms in `docs/hosted-gate-terms.md` stay **DRAFT**.

Startup adds nullable columns `clients.suspended_at`, `clients.suspend_reason`, `clients.payee_flagged_at`, `sites.origin_verified_at`, `sites.terms_version`, `sites.terms_accepted_at`, and tables `gate_receipts` and `origin_check_attempts`. Existing rows stay usable. Copy `satsgate.sqlite3` before restart. Deploy core and the gate together: an older gate still tries to forward to the origin, and this core no longer returns `origin_secret` on the site config. Rollback is the previous core image and the previous gate image together. The new columns and tables stay, and they are harmless. Do not publish packages or download OFAC or DB-IP data as part of a test run. `scripts/ofac_evm_update.py` and `scripts/geoip_update.sh` are operator jobs. `GET /health` reports `0.18.1`. `GET /healthz` on the gate reports `0.15.1`. The demo seller stores receipt uses in SQLite at `SATSGATE_RECEIPT_STORE` (`/data/receipts.sqlite3` in Compose, named volume `demo_receipts`). A restart does not make a spent single-use receipt usable again.

### Fixed
- Origin-check JWTs include `uses: 1`. The SDK verifier reads `uses` for `satsgate-check+jwt` as well as for receipts. verify-origin works from the repo image, without a hand edit in the container.
- After an x402 payment has minted a receipt, the same `PAYMENT-SIGNATURE` on the same site and path returns that receipt until the receipt expires, even when the offer `expires_at` or the authorization `validBefore` has passed. Recovery checks SHA-256 of the exact UTF-8 header string stored at settle (the raw signature is not stored) and stops `SATSGATE_X402_RECEIPT_RECOVERY_SECONDS` after that settle (default 600). A nonce-only or edited payload, another client, site, or path, a header with no stored hash, or a retry after that clock is `402 expired`. There is no second verify, settle, ledger row, or debit. An expired receipt is still `401 token_expired`.
- The OFAC updater follows the official PublicationPreview redirect onto `wc2h-sls-prod-public-published.s3.us-gov-west-1.amazonaws.com` and only as a redirect from a treas.gov URL. It reads digital-currency addresses from the `FeatureTypeID` attribute via the reference table. A bad download, a refused host, a short file, or too few addresses keeps the previous file and exits non-zero.
- Every gate 402 body includes `abuse_contact` when `SATSGATE_ABUSE_CONTACT` is set, on Lightning-only, x402-only, and dual offers. The key is absent when the setting is empty. The value is not hardcoded.

### Added
- Offline MCP tests for `SATSGATE_MCP_GATE_HOSTS`, a seller redirect on the receipt redeem hop, and a seller connection error. A 3xx from the seller on that hop is `redirect_not_followed` and the receipt is kept. `httpx.ConnectError` from the seller is the existing `seller_unavailable` result, with `connection_failed` in the detail, and the receipt is kept. Neither case pays again.

Deploy core 0.18.1 and the gate 0.15.1 together. Back up `satsgate.sqlite3` and record the current image ids. Tag rollback images `pre-0.18.1` (core) and `pre-0.15.1` (gate). Startup adds nullable `gate_receipts.signature_sha256` and `gate_receipts.settled_at`. Existing rows stay NULL, which is backwards compatible: a receipt issued before this column cannot be recovered after the offer expires, and the buyer still retries inside the offer window the way they do today. No backfill. Rebuild and restart core and the gate together. Confirm `SATSGATE_ABUSE_CONTACT=satsgateapp@proton.me` is set in the gate env. `SATSGATE_X402_RECEIPT_RECOVERY_SECONDS` defaults to 600 and does not need to be set. `mkdir -p /opt/satsgate/ops` if the cron log directory is missing, then run `scripts/ofac_evm_update.py` once by hand and expect at least 100 EVM addresses (about 127 on the current list) and an ok admin compliance status. Confirm the running core image includes `"uses": 1` on the origin-check token, so the previous hand patch is not needed. `GET /health` reports `0.18.1`. `GET /healthz` on the gate reports `0.15.1`.

The paragraphs below are earlier unreleased notes. Current versions are the ones in this section.

### Added
- Core 0.17.0 verifies a smart-contract payee on Base mainnet. A 65-byte signature that recovers to the claimed address is still an EOA and makes no RPC call. Anything else is checked with EIP-1271 (`isValidSignature`) or, when the signature ends with the ERC-6492 magic, with one deployless `eth_call`. The RPC is `SATSGATE_BASE_RPC_URL` (default `https://mainnet.base.org`), read-only, and fail-closed (`503 smart_wallet_check_unavailable`). No code on Base is `400 smart_wallet_not_on_base`. `SATSGATE_SMART_WALLETS=0` restores the 0.16 answers. `POST /v1/client/payee/evm` accepts the same signatures as the connect page. `clients.payee_evm_kind` is `eoa` or `contract` (an empty column means `eoa`).
- An optional security-alert email. `PUT /v1/client/alert-email` and `DELETE /v1/client/alert-email` use the account key. `POST /v1/connect/alert-email` can set the first address and does not consume the connect link. A pending address does not replace a confirmed one until `POST /v1/connect/alert-email/confirm`. The link is `{CONNECT_PUBLIC_BASE}/confirm-email#t=sge_…`. Confirmed addresses are masked in responses. A confirmed address is mailed when a USDC or Lightning payout address changes (including the first set) and when the alert address changes or is removed. The old address is told too. Sends go through Resend's HTTPS API from an outbox. `SATSGATE_RESEND_API_KEY` empty turns the feature off (`503 email_unavailable`) and does not block a payee change. `SATSGATE_EMAIL_FROM` defaults to `Satsgate <alerts@satsgate.org>`. `SATSGATE_SUPPORT_EMAIL` is the Reply-To and the "if it wasn't you" contact. `SATSGATE_EMAIL_ENABLED=0` stops the sender thread.

### Changed
- The connect page is 0.17.0. Coinbase Smart Wallet is offered (`coinbasePreference: 'all'`). A Safe on Base uses WalletConnect. The confirm step can collect the alert email when the server has email turned on. `/connect/confirm-email` is the same page and does not load the wallet modal. The gate stays 0.14.0, the proxy stays 0.13.0, and satsgate-mcp stays 0.11.0.

Startup adds nullable columns on `clients` (`payee_evm_kind`, `alert_email`, `alert_email_confirmed_at`, `alert_email_pending`, `alert_email_pending_hash`, `alert_email_pending_expires`) and the `email_outbox` table. Existing rows stay empty, which means `payee_evm_kind` `eoa` and no alert email. Copy `satsgate.sqlite3` before restart. Add `SATSGATE_RESEND_API_KEY` and `SATSGATE_SUPPORT_EMAIL=satsgateapp@proton.me` to the core env by hand (the server compose has local differences). `SATSGATE_BASE_RPC_URL` can stay at the default. Rebuild the core image. Build `web/connect` on a machine with enough RAM, copy `dist/` to the box, and reload Caddy only if its file changed (it should not). `GET /health` reports `0.17.0`. Rollback is the `pre-0.17.0` image and the previous `dist/`. The new columns and table stay, and they are harmless. A softer rollback is `SATSGATE_SMART_WALLETS=0` and/or an empty `SATSGATE_RESEND_API_KEY`, then a core restart.

### Changed
- The connect page (`web/connect/`, package 0.16.1) is the approved card: white panel, 6px orange top edge, stronger Base and exchange callouts, a green verified address, and the same card on the error states. The exchange paragraph is unchanged. The Base lead-in is the callout title. A lock marks the seed-phrase line, and the success heading reads `Verified ✓`. Core stays 0.16.0. The gate stays 0.14.0, the proxy stays 0.13.0, and satsgate-mcp stays 0.11.0.

### Fixed
- The connect page no longer prints a second period when the locale time already ends with one (`6:41:17 p.m.` was shown as `p.m..`). Other locales still get a single sentence period.

No migration and no new environment variable. The Caddyfile is unchanged. Build `web/connect`, then reload Caddy so `/connect` serves the new `dist/`. `GET /health` stays `0.16.0`. Rollback is the previous connect build. The core image does not need a rebuild.

### Added
- An account key can mint a one-time connect link with `POST /v1/client/payee/evm/connect`. The token (`sgc_…`) is returned only in the URL fragment and stored as a hash. `GET /v1/connect/evm`, `POST /v1/connect/evm/challenge`, and `POST /v1/connect/evm/verify` accept `X-Connect-Token` and do not accept an API key. A successful verify clears the token. The link lasts `SATSGATE_PAYEE_CONNECT_SECONDS` (default 3600, clamped to 600–86400). `SATSGATE_CONNECT_PUBLIC_BASE` defaults to `https://satsgate.org/connect`.
- A page at `satsgate.org/connect` (`web/connect/`) connects a browser-extension wallet or a mobile wallet through a WalletConnect QR, shows the address, and asks for one `personal_sign`. The Reown project ID is not in the repo. Caddy reads `SATSGATE_REOWN_PROJECT_ID` into `/connect/config.json`. A signature that is not 65 bytes is `400 smart_wallet_not_supported`.

### Changed
- The payee challenge window is 1800 seconds by default, was 600. `SATSGATE_X402_PAYEE_CHALLENGE_SECONDS` clamps it to 300–3600. EIP-191 recovery accepts a signature `v` of 0 or 1 as well as 27 or 28. The signed message is not rewritten.

Core 0.16.0. The gate stays 0.14.0, the proxy stays 0.13.0, and satsgate-mcp stays 0.11.0. Startup adds two nullable columns on `clients` (`payee_evm_connect_hash`, `payee_evm_connect_expires`). Existing rows stay empty. Copy `satsgate.sqlite3` before restart. Rebuild the core image. Build `web/connect`, then reload Caddy. Rollback is the previous core image and the previous Caddyfile. The two columns stay, and they are harmless. `GET /health` reports `0.16.0`.

### Fixed
- Core 0.15.1 puts the EIP-712 domain name of that network's USDC contract in `extra`. Base Sepolia (`eip155:84532`) stays `name: USDC`. Base (`eip155:8453`) is `name: USD Coin`. Both keep `version: 2` and `assetTransferMethod: eip3009`. Route offers and credit-pack top-ups use the extra for the network they offer. A payment whose `accepted.extra` does not match that network is rejected before the facilitator is called. No migration. Rebuild the core image. The gate, the proxy, and satsgate-mcp do not compare or hardcode that name, so they stay 0.14.0, 0.13.0, and 0.11.0.

`GET /health` reports `0.15.1`.

### Added
- Core 0.15.0 accepts USDC on Base (`eip155:8453`) through the Coinbase CDP facilitator when `SATSGATE_X402_CDP=1` and both `SATSGATE_X402_CDP_KEY_ID` and `SATSGATE_X402_CDP_KEY_SECRET` are set. The default is off. A missing or unusable credential does not refuse boot. Sepolia and Lightning still start. The secret is a CDP Ed25519 API key. It is not logged, not on `/health`, not in the manifest, and not given to the gate. `SATSGATE_X402_NETWORK` must stay `eip155:84532`. Mainnet is the CDP switch, not that variable.
- A site has one x402 mode. `test` offers only Base Sepolia through `https://x402.org/facilitator`. `live` offers only Base through CDP, and only while the switch is on. One 402 never lists both. A new site leaves the rail off and the mode unset. Turning the rail on without a mode stores `test`, so a merchant does not take real USDC until they ask for live. Test responses set `testing: true` and describe the payment as Base Sepolia, not Base mainnet. Try on Base Sepolia with your agent first, then switch the site to live.
- `sites.x402_mode` (`TEXT NOT NULL DEFAULT ''`). Existing rows stay lightning-only with an empty mode. No other new table.
- Credit packs are mainnet USDC only while the switch is on, and Base Sepolia only while it is off. Credits are not sold for faucet USDC once mainnet is on. A merchant route can stay in test mode while packs are on mainnet.
- `GET /v1/admin/x402` (admin token) reports whether mainnet is enabled and whether a cached CDP `GET /supported` advertised `exact` on `eip155:8453`. The JSON has no secret and no key id. Call it at most once a minute.
- Hosted gate 0.14.0 accepts exactly one USDC accept, on Sepolia or on Base, and keeps `testing` and `x402_mode` on the 402 body.
- `satsgate-proxy` 0.13.0 sends `x402_mode` (`test` or `live`). `x402: true` without a mode is test. A mode without `x402: true` refuses to start.

### Changed
- The draft terms in `docs/hosted-gate-terms.md` now say that a facilitator can reject a USDC payment, including after the origin ran; that illegal or sanctioned content can be taken down; that credits are not money and are not redeemable; and that payments are not private. On the hosted gate, a credit and a use are taken only after the origin returns 2xx, and for USDC only after settle. A failed origin takes neither. The buyer retries the same macaroon or signature. Lightning sats still reach the merchant when the invoice is paid. Satsgate does not refund buyers. The draft is still pending legal review.

Those notes describe core 0.15.0. Current health is at the top of Unreleased. The hosted gate is 0.14.0. The self-hosted proxy is 0.13.0. satsgate-mcp stays 0.11.0. Copy `satsgate.sqlite3` before restart. Rebuild the core image, the gate image, and the proxy image. Rollback of that release is `SATSGATE_X402_CDP=0` and a core restart. Live sites stop offering USDC. Test mode and Lightning keep working. The column stays.

### Added
- `satsgate-mcp` 0.11.0 reads an x402 offer on a 402. `discover`, `quote`, and `pay_and_fetch` parse `PAYMENT-REQUIRED` (x402 v2, scheme `exact`) and show each accept: network, asset, the raw atomic amount, human USDC (6 decimals, so `10000` is `0.01 USDC`), `payTo`, resource URL, scheme, and expiry when the body states one. The header wins when the JSON `x402` mirror disagrees. Amounts are the locked figures on that 402. This process does not recompute them from sats or from a BTC/USD rate. A Lightning-only 402, an x402-only 402, and a 402 that offers both are all returned. A malformed x402 header does not drop a valid Lightning invoice. An unknown network or asset is reported and is not payable. Only USDC on Base Sepolia (`eip155:84532`) and USDC on Base (`eip155:8453`) count as supported. This client does not pay either network.
- A separate USD budget: `SATSGATE_MCP_MAX_PAYMENT_USD` and `SATSGATE_MCP_DAILY_MAX_USD`. Both must be set before the tool describes an external payment or forwards a `PAYMENT-SIGNATURE`. `0` refuses every positive amount. The sats caps are not used for USDC. Over the cap, or with a cap unset, the requirements are still shown and the signature is not sent.
- `pay_and_fetch` takes an optional `payment_signature`. The server holds no buyer key and does not sign. It forwards that header only when every accept is supported USDC on Base and inside both USD caps, and it does not send `Authorization` on the same request. A 2xx returns the body and the public `PAYMENT-RESPONSE` fields (`success`, `transaction`, `tx`, `network`, `payer`). An origin error says nothing was settled and no merchant credit was taken, and that the same header can be retried. `x402_rejected` covers a failed verify (send a new signature) and a failed settle (retry the same header). The signature is not logged, stored, or returned. The local sqlite file gains `quotes.x402_json` and a `spend_usd` table. Existing rows stay. Spend is recorded only after a 2xx.
- `list_sites` keeps a USD-only public route (`price_currency` `usd` and `price_usd_atomic` at least 1) and passes `price_currency` and `price_usd_atomic` through. A sats route still requires an integer `price_sats`.

### Changed
- Core 0.14.3 stores `api_key_id` on a new x402 ledger debit when the settle caller authenticated with a restricted `sgr_` key. That is the proxy's public `POST /v1/paywall/x402/settle`. The hosted gate authenticates with `GATE_TOKEN` and still leaves the column null, as does an account key. Existing rows are not rewritten. No new column and no new table. `payment_offers.api_key_id` stays null. That column is the buyer-limit scope, not this debit.
- `satsgate-proxy` 0.12.1 logs `key fp` and the first 12 hex characters of SHA-256 of the API key at startup. It does not log any part of the key. `proxy/docker-compose.yml` tags the image `satsgate-proxy:0.12.1`.
- Docs state the USDC network in plain language: Base only, with `eip155:84532` (Base Sepolia) and `eip155:8453` (Base, not live in this version). The Circle contract addresses link to BaseScan. `payTo` has to be an address the merchant controls on Base. USDC sent on another chain is not accepted. No behaviour change.

Those notes describe satsgate-mcp 0.11.0, proxy 0.12.1, gate 0.13.0, and core 0.14.3. Current versions are at the top of Unreleased. That release added no core migration. Copy `satsgate.sqlite3` before restart if you want a rollback point. Rebuild the proxy image and the core image. The gate image stayed 0.13.0. An agent that pays USDC sets both USD caps and brings a `PAYMENT-SIGNATURE` from its own wallet. That release left the facilitator at `https://x402.org/facilitator`.

### Added
- `satsgate-mcp` 0.10.0. `list_sites` reads `GET /v1/sites` on `SATSGATE_MCP_CORE_URL` (default `https://api.satsgate.org`) without any extra setting. Each row is an approved, listed site: name, slug, description, gate URL, and routes (`price_sats`, `max_uses`, `access_seconds`). A row that still carries `status` other than `approved`, or `listed` other than true, is dropped. A route without an integer `price_sats` is dropped, so a USD-priced route does not appear until a later MCP release. `SATSGATE_MCP_REGISTRY` is an optional file or URL that replaces the public directory. A directory that times out (5 seconds, and never longer than `SATSGATE_MCP_HTTP_TIMEOUT`), fails to connect, or returns a non-200 or unreadable body comes back as `registry_unavailable` or `invalid_registry` with an empty `sites` list.
- `docs/hosted-gate-terms.md`, a draft terms of use for the closed-beta hosted gate. It is not in effect until legal review.

The notes below describe 0.10.0 and gate 0.12.0. Current versions are in the paragraphs above.

### Added
- `satsgate-gate` 0.12.0. One HTTP 402 offers the rails that site has turned on. Lightning still returns the same JSON and `WWW-Authenticate` as 0.11.0, with no `PAYMENT-REQUIRED`. x402, off until the merchant enables it, adds `PAYMENT-REQUIRED` (scheme `exact`, network `eip155:84532`, Base Sepolia USDC, `payTo` the account's verified address, amount from the route's main price or the locked `/v1/rates` quote). A site can be Lightning only, x402 only, or both. The 402 lists only the enabled rails.
- A request with `PAYMENT-SIGNATURE` is verified by core, which calls the public facilitator. The gate does not. The origin is called only after verify succeeds. The body is returned, with `PAYMENT-RESPONSE`, only after the origin is 2xx and settle succeeds. One merchant credit is taken at that point. An origin HTTP error does not settle and does not take a credit. A failed settle is 402 `x402_rejected` and the origin body is not returned. The credit stays. Sending both `Authorization: L402` and `PAYMENT-SIGNATURE` is 400 `one_rail_only`. A `PAYMENT-SIGNATURE` over 8 KB is rejected before core is called.
- Toward the origin, USDC sends `X-Satsgate-Paid-Usd-Atomic` and `X-Satsgate-Payment-Hash` set to the EIP-3009 nonce (64 hex characters, no `0x`). It does not send `X-Satsgate-Paid-Sats`. `PAYMENT-SIGNATURE` is stripped. Lightning sends `X-Satsgate-Paid-Sats`. As of gate 0.13.0 the credit is taken only after the origin returns 2xx (see 0.14.1).

`GET /healthz` reports `0.13.0`. `GET /health` on core is `0.14.1`. No new table and no new column. No new environment variable. Copy `satsgate.sqlite3` before restart anyway. Rebuild the `gate` image and the core image together and start the gate with core, or start the gate first. The core site config now includes USD routes and `rail_lightning` / `rail_x402`. An older gate treats a USD route as a bad site config and answers 502 for that whole site until it is upgraded. Lightning-only sites keep working on the old gate. Leave `SATSGATE_X402_FACILITATOR_URL` at `https://x402.org/facilitator` and `SATSGATE_X402_NETWORK` at `eip155:84532`. Do not add a facilitator key or a Satsgate wallet. Buyer USDC goes to the merchant `payTo` through the facilitator.

To turn x402 on, with the account key: `POST /v1/client/payee/evm/challenge` with the merchant's `0x` address, sign that EIP-191 text (`personal_sign`), then `POST /v1/client/payee/evm` with the address and signature. Core 0.13.1 also accepts the signature when the wallet drops the trailing newline. `PATCH /v1/sites/{slug}` with `{"rail_x402": true}` requires that verified address. Lightning can stay on or be set false. A route is `{"path":"/blog/post","price_sats":21}` or `{"path":"/blog/post","price_currency":"usd","price_usd_atomic":10000}` (6 decimals). Do not send both amounts. A sats price is offered as USDC only while the BTC/USD median is fresh and the quote is at least $0.001. A private unlisted site is `listed: false`. Approve it before the gate will serve it. The private Sepolia check is in `gate/README.md`.

## [0.14.2] - 2026-10-23

Core 0.14.2 and proxy 0.12.0 add no migration and no new environment variable.

### Changed
- `satsgate-proxy` 0.12.0 matches the hosted gate's charge timing and offers both rails. An unpaid request is still HTTP 402. Lightning keeps `WWW-Authenticate`. When a route sets `x402: true` and the account has a verified EVM payee, the same 402 also carries `PAYMENT-REQUIRED` (x402 v2, scheme `exact`, Base Sepolia USDC, `payTo` that address, amount derived from the sats price). The proxy confirms a Lightning payment, or asks core to verify a `PAYMENT-SIGNATURE`, then calls the origin. One credit is taken only after that response is 2xx: `POST /v1/paywall/charge` for Lightning, and `POST /v1/paywall/x402/settle` for USDC. A 4xx or 5xx from the origin is returned as that status and body. Nothing is debited and nothing is settled. The same macaroon, or the same `PAYMENT-SIGNATURE`, can be retried. A redirect, timeout, or oversized body is 502 or 504 with `use_spent: false`. `PAYMENT-RESPONSE` is `success`, `transaction`, `network`, and `payer`, with `tx` repeating the hash. The proxy does not call the facilitator. Buyer USDC goes to the merchant `payTo`.
- `POST /v1/paywall/verify` and `GET /v1/paywall/status` still debit when `charge` is omitted or true, so proxy 0.8.0 keeps its old behaviour on this core. The new proxy sends `charge=false` and charges afterwards.
- An unpaid Lightning quote occupies the per-buyer cap, and the account cap, only for `SATSGATE_X402_OFFER_SECONDS` clamped to 60–300. The BOLT11 invoice and the macaroon claim window are unchanged, so a buyer can still pay, and a LUD-21 status check still runs, after the quote has left the cap. `Retry-After` is the soonest of those short slots. Asking for the price five times no longer blocks that IP for the life of a 24 hour invoice.
- An x402 route debit (`paywall_verify`) now stores `network` and `amount_usd_atomic` on the ledger row. The columns already exist. Lightning debits leave them empty.

`GET /health` reports `0.14.2`. `GET /healthz` on the proxy reports `0.12.0`. The gate stays `0.13.0`. No migration and no new environment variable. `server.public_base` in the proxy YAML is required only when a route sets `x402: true`. Copy `satsgate.sqlite3` before restart if you want a rollback point. Rebuild the proxy image and the core image. An old proxy image keeps debiting before it forwards. Leave the facilitator at `https://x402.org/facilitator`.

## [0.14.1] - 2026-10-22

### Changed
- Hosted gate 0.13.0 charges a Lightning credit only after the origin returns 2xx. Core confirms the preimage or LUD-21 proof first (`settled_at` is set, the credit stays), the gate calls the origin, and `POST /internal/gate/charge` then takes one use and, on the first success, one credit. A 4xx or 5xx from the origin is returned as that status and does not debit. A redirect, timeout, rebind, or oversized body is 502 or 504 with `use_spent: false`. The same macaroon retries inside its validity. `max_uses` still allows one successful delivery. Two concurrent retries debit once. The merchant pays a Satsgate credit only for a successful delivery. Buyer sats already went to the merchant's Lightning Address. Satsgate does not custody them and does not refund them.
- The self-hosted proxy is unchanged at 0.8.0. `POST /v1/paywall/verify` still debits on the first settled call, which is what the proxy uses before it forwards. An old gate that still sends `consume=true` keeps that earlier debit. Rebuild the gate image and the core image together.
- A gate-route x402 offer uses `SATSGATE_X402_OFFER_SECONDS` clamped to 60–300 (default 60), the same window as a USDC credit pack. That clock is not the Lightning invoice expiry. A reused invoice whose x402 quote has expired gets a new short quote. The BOLT11 invoice and the macaroon claim window stay as they were.
- The per-buyer open-challenge cap counts only unexpired, unused challenges. Lightning and x402 are counted separately, each against `SATSGATE_BUYER_MAX_OPEN_CHALLENGES` (default 5). An expired offer does not count. A settled Lightning invoice does not count. An x402 offer that already charged a credit does not count. `Retry-After` is the soonest expiry of the rows that still count, not the expiry plus the claim grace and not the 48 hour claim cap. The per-minute rate still counts recent creates on both rails together. The account-wide cap uses the same unexpired, unused rule and the same soonest-expiry `Retry-After`.
- `PAYMENT-RESPONSE` follows the x402 v2 settlement response: `success`, `transaction`, `network`, and `payer`. `transaction` is the name in the x402 v2 specification, section 5.3. `tx` repeats the same hash for this release. The gate copies the header. Core top-up uses the same document.

`GET /health` reports `0.14.1`. `GET /healthz` on the gate reports `0.13.0`. No migration and no new environment variable. `SATSGATE_X402_OFFER_SECONDS` is the existing setting. Copy `satsgate.sqlite3` before restart if you want a rollback point. Restart core and the gate together. The proxy image does not need a rebuild. Leave the facilitator at `https://x402.org/facilitator`.

## [0.14.0] - 2026-10-22

### Added
- `GET /v1/topup/{plan_id}/x402` sells the same credit pack for USDC on Base Sepolia. The account key is required. A restricted key cannot buy credits. With no `PAYMENT-SIGNATURE`, the response is 402 and `PAYMENT-REQUIRED` (x402 v2, scheme `exact`, asset Base Sepolia USDC, `payTo` `SATSGATE_TREASURY_EVM_ADDRESS`, amount the pack's sats price converted with the live BTC/USD median). `maxTimeoutSeconds` follows `SATSGATE_X402_OFFER_SECONDS`, clamped to 60–300. With `PAYMENT-SIGNATURE`, core checks the payload against that locked offer, asks the existing facilitator to verify and then settle, and grants the pack only after settle succeeds. The buyer response carries `PAYMENT-RESPONSE`.
- The quote rounds up to the next USDC atomic unit (6 decimals), the same way a route quote rounds. Below $0.001 is not offered. Above $1,000,000 is not offered. The $100 route cap does not apply, because a pack price is not merchant input. The integer is locked on the offer. A later median does not change it. A missing or stale median is 503 `rate_unavailable` on this path only. Lightning top-up is unchanged.
- One EIP-3009 nonce (network, asset, payer, nonce on `x402_authorizations`) can grant credits once. A second submit is 409 `x402_replay`. A duplicate still in flight is 409 `x402_in_progress`. The ledger reason is `topup_x402`, with the tx hash, network, and atomic amount. Credits stay closed-loop and are not redeemable for USDC. There is no withdrawal. Satsgate does not run a facilitator and does not forward anyone else's funds. This payment is the client loading a prepaid service balance, so the USDC is paid to Satsgate's own treasury.

`GET /health` reports `0.14.0`. Startup adds `resource_url` and `grant_credits` on `payment_offers`, `rail`, `tx_hash`, `amount_usd_atomic`, and `network` on `topups`, and `network` and `amount_usd_atomic` on `ledger`. No new table. Copy `satsgate.sqlite3` before restart if you want a rollback point. Leave `SATSGATE_TREASURY_EVM_ADDRESS` unset and the USDC pack route answers `x402_topup_disabled`. Lightning top-up keeps working. An invalid address does the same, and does not stop the process. The gate image does not need a rebuild for this release. Restart the core image. Keep `SATSGATE_X402_FACILITATOR_URL` at `https://x402.org/facilitator` and `SATSGATE_X402_NETWORK` at `eip155:84532`.

## [0.13.1] - 2026-10-22

### Fixed
- `POST /v1/client/payee/evm` accepts an EIP-191 signature over the server challenge, or over that same text with only trailing whitespace removed. Wallet UIs such as Etherscan and BaseScan trim the trailing newline before MetaMask signs. CRLF line endings verify as the same message. The nonce, expiry, address, client, and domain otherwise have to match the stored challenge. The nonce is single-use. An expired challenge is rejected. A bad signature still leaves the stored address as it was. Satsgate still does not custody funds and does not run a facilitator.

`GET /health` reports `0.13.1`. No migration and no new environment variable. The gate is unchanged. Copy `satsgate.sqlite3` before restart if you want a rollback point. Restart the core image.

## [0.13.0] - 2026-10-20

### Added
- `GET /v1/rates`, a public BTC/USD median. Core refreshes a median of several exchanges about once a minute (2 second timeout each, no API key). It keeps the median of the sources that agree. One source is not enough. A price more than 2% from the median is dropped. The last good median goes stale after 3 minutes. `status` is `ok`, `stale`, or `unavailable`.
- A route still has one main price, sats or USD. When the other rail is enabled and the median is fresh, the challenge locks the derived amount on `payment_offers` (`rate_num`, `rate_den`, `rate_fetched_at`, both amounts, expiry). A later verify uses that row, not a new fetch. If the median is missing or stale, the challenge offers only the main currency. It does not fail because the quote is down.
- Derived sats round up to the next sat (minimum 1). Derived USDC rounds up to the next atomic unit (6 decimals). A derived USDC amount below $0.001 is not offered. The merchant's own price is unchanged.
- `GET /v1/sites/mine` adds `derived` on each route: the live quote, or `unavailable` / `stale` / `below_minimum`. `GET /v1/sites` still shows the main price and `price_currency` only. It does not show `payTo` or the moving quote.

`GET /health` reports `0.13.0`. No new table and no new column. Copy `satsgate.sqlite3` before restarting onto 0.13.0. Restart to serve 0.13.0. Lightning challenges are unchanged when x402 is off or the median cannot be used. The hosted gate stays 0.11.0 and still ignores extra fields on a Lightning challenge. Satsgate does not convert, hold, or forward the payment. The buyer pays the locked amount on that rail to the merchant.

New env vars, all optional: `SATSGATE_RATES_ENABLED` (default on), `SATSGATE_RATES_REFRESH_SECONDS` (60), `SATSGATE_RATES_STALE_SECONDS` (180), `SATSGATE_RATES_SOURCE_TIMEOUT_SECONDS` (2), `SATSGATE_RATES_OUTLIER_BPS` (200).

## [0.12.0] - 2026-10-19

### Added
- Core x402 v2 on Base Sepolia (`eip155:84532`), USDC, scheme `exact` (EIP-3009). The facilitator is `https://x402.org/facilitator` unless `SATSGATE_X402_FACILITATOR_URL` is set. Satsgate does not sign, broadcast, or hold a key. Base mainnet is refused at startup. There is no CDP path.
- A merchant sets an EVM `payTo` with the account key. `POST /v1/client/payee/evm/challenge` returns an EIP-191 message (10 minutes, nothing on chain). `POST /v1/client/payee/evm` checks the signature and stores the address. A bad signature leaves the stored address as it was. Changing the address turns x402 off on that account's sites. `GET /v1/client` adds `payee_evm_address` and `payee_evm_verified`. It does not return the signature.
- `PATCH /v1/sites/{slug}` accepts `rail_lightning` and `rail_x402` from the account key only. Lightning stays on. x402 stays off until the merchant turns it on, and that requires a verified address. Both off is `400 rails_required`. A restricted key still cannot change rails.
- A route has one price: `price_currency` `sats` with `price_sats`, or `usd` with `price_usd_atomic` (USDC atomic units, 6 decimals, 1 to 100000000). Mixing the two is `400 price_conflict`. This release offers x402 only for a USD price on an x402-enabled site. A sats price stays Lightning. There is no conversion yet.
- The internal gate API, still omitted from OpenAPI and still requiring `SATSGATE_GATE_TOKEN`, can `POST /internal/gate/x402/verify` and `POST /internal/gate/x402/settle`. Verify checks the `PAYMENT-SIGNATURE` locally (amount, asset, network, payTo, validity), then asks the facilitator `/verify`, and returns `serve: true` without debiting a credit. Settle runs only after the caller reports a successful origin response: facilitator `/settle`, then one credit, then `PAYMENT-RESPONSE`. A failed settle does not debit. A used nonce is rejected. The hosted gate 0.11.0 does not call these routes yet.
- `GET /v1/sites` adds `price_currency` on each route. A USD route includes `price_usd_atomic` and omits `price_sats`. The directory still does not include `payTo`, the owner, or the origin.

`GET /health` reports `0.12.0`. Lightning challenges, invoices, and the debit-before-forward path are unchanged. The hosted gate stays 0.11.0. The self-hosted proxy stays 0.8.0. satsgate-mcp stays 0.10.0.

Copy `satsgate.sqlite3` before restart. Startup adds `payee_evm_*` on `clients` (existing rows stay NULL), `rail_lightning` (default on) and `rail_x402` (default off) on `sites`, rebuilds `site_routes` so `price_sats` may be null (existing rows stay `sats` with the same amount), and creates `payment_offers` and `x402_authorizations`. New env vars have safe defaults: leave `SATSGATE_X402_NETWORK` unset or set `eip155:84532` (anything else refuses to boot), `SATSGATE_X402_FACILITATOR_URL` defaults to `https://x402.org/facilitator`, and `SATSGATE_X402_OFFER_SECONDS` defaults to 60 (15 to 300). No new secret. A USD route is stored but the current gate does not serve it.

## [0.11.0] - 2026-10-18

### Added
- `satsgate-gate` 0.11.0, a separate container that serves `https://gate.satsgate.org/<slug>/<path>` for an approved site. It reads that site from core over an internal HTTP API (`SATSGATE_GATE_TOKEN`), not by opening the sqlite file. The response for one approved site includes that site's decrypted origin secret. Pending, disabled, and unknown slugs are the same HTTP 404. The gate caches the site for a few seconds (`SATSGATE_GATE_CACHE_SECONDS`, default 5) and checks status on every request, so a disable takes effect on the next request.
- Charging uses the existing challenge, status, and verify functions on the site owner's account. Credits come from the owner. The invoice is paid to the owner's Lightning Address. The route's price and usage policy are copied onto the challenge. The resource is `gate:<slug>:<path>`. The buyer sees the same L402 402 as the self-hosted proxy, including the no-preimage poll and a fresh 402 when the grant is used up. `X-Satsgate-Buyer-Ip` is sent by the gate. Core honors it only from the gate container.
- Forwarding signs `X-Satsgate-Signature` with the same HMAC scheme as satsgate-proxy 0.8.0. L402 `Authorization`, hop-by-hop headers, and client `X-Satsgate-*` headers are removed. The origin is https only. Redirects are not followed, including same-origin redirects. The body is read in chunks up to a cap and is not stored. Responses set `Cache-Control: no-store`. Each forward resolves DNS again and connects to that public IP, so a later private answer (DNS rebinding) is not used. Private, loopback, link-local, CGNAT, and metadata addresses are rejected.
- Docker Compose passes `SATSGATE_SITE_SECRET_KEY`, `SATSGATE_SITES_AUTO_APPROVE`, `SATSGATE_SITES_MAX_PER_ACCOUNT`, `SATSGATE_SITES_MAX_ROUTES`, and `SATSGATE_GATE_PUBLIC_BASE` into the core service. A local override file is no longer required for those five. The `gate` service has no published port. The Caddyfile rejects `/internal/*` on the API host and includes a commented site block for `gate.satsgate.org`. Both blocks strip `X-Satsgate-Buyer-Ip`.

`GET /health` reports `0.11.0`. `GET /healthz` on the gate reports `0.11.0`. The self-hosted proxy stays 0.8.0. satsgate-mcp stays 0.9.1. The public paywall, top-up, and site registry routes behave as in 0.10.0. Internal routes answer 404 until `SATSGATE_GATE_TOKEN` is set. The gate hostname is not served until its Caddy block is uncommented.

No database migration. Startup does not alter existing tables.

## [0.10.0] - 2026-10-18

### Added
- Sites registry for the hosted-proxy closed beta. A merchant registers a slug, an https origin, and routes (`price_sats`, optional `max_uses` and `access_seconds`, the same policy as 0.6.0). The account key can do this, and so can a restricted key with `sites:write` or `sites:read`. The default restricted scope stays `paywall`. New sites start `pending` unless `SATSGATE_SITES_AUTO_APPROVE=1`. An operator with `SATSGATE_ADMIN_TOKEN` approves or disables them. `GET /v1/sites` lists approved sites that opted in: gate URL, name, slug, description, and routes. No owner, origin, or secret.
- The origin HMAC secret is generated by the server, returned once on create and rotate, and stored as ciphertext under `SATSGATE_SITE_SECRET_KEY`. The proxy will need the raw secret to sign `X-Satsgate-Signature`, so it is not a one-way hash.
- Origin URLs are https only. Userinfo, private, loopback, link-local, CGNAT, and metadata addresses are rejected, including DNS answers in those ranges. That check is at registration. The proxy must repeat it on every forward (DNS rebinding).
- `satsgate-mcp` `list_sites` accepts `GET /v1/sites` (`hosted_registry`, `slug`, `routes`, `next_cursor`) and still accepts a local JSON file. The MCP package stays 0.9.1.

`GET /health` reports `0.10.0`. The self-hosted proxy stays 0.8.0. Paywall, top-up, and restricted paywall keys behave as before.

Startup creates empty `sites` and `site_routes` tables. It does not add columns to existing tables. Copy the SQLite file before restart if you want a rollback point. The process still boots when `SATSGATE_SITE_SECRET_KEY` is unset. Set it (`openssl rand -hex 32`) before the first site is created, and keep it. Defaults: 3 sites per account, 20 routes per site, no auto-approve, public base `https://gate.satsgate.org`. The gate is not serving traffic in this release.

## [0.9.1] - 2026-10-18

### Fixed
- `satsgate-mcp` 0.9.1 reads a BOLT11 amount from the human-readable part before the last `1`. That `1` is the bech32 separator. 0.9.0 split on the first `1`, so an amount whose digits contain `1` was wrong: `lnbc210n` (21 sats) was read as 2 BTC, and the budget check refused the invoice. The same misread hit 1, 10, 100, 1000, and 10000 sats. A `p`-suffix millisatoshi amount and an invoice with no amount are unchanged in meaning. The proxy does not decode BOLT11 amounts. Core still uses the `bolt11` library. `GET /health` stays `0.7.0`.
- `python -m satsgate_mcp.manual` polls until the invoice expires. The wait starts at 2 seconds and grows to 15. `--polls` and `--timeout` are optional caps. `--resume PAYMENT_HASH` continues a quote or token already stored in `SATSGATE_MCP_DATA_DIR`. If polling stops, the process prints that resume command. Status lines carry a UTC timestamp. 0.9.0 stopped after 40 polls (about four minutes), which was before a person scanning the QR had paid.

## [0.9.0] - 2026-10-17

### Added
- `satsgate-mcp` 0.9.0, a buyer-side MCP server in `mcp/`. An agent can `discover` or `quote` a URL, read the 402 L402 challenge (price, `max_uses`, `access_seconds`, expiry), and `pay_and_fetch`. Human pay returns the BOLT11 invoice and a QR, then `check_payment` polls the no-preimage path and retries with the macaroon. NWC pay reads `SATSGATE_MCP_NWC_URI` from the environment only. Per-payment and rolling 24-hour caps refuse anything above them. A local sqlite cache reuses a token that still has uses or time left. A fresh `token_used_up` is quoted again and is not paid unless `SATSGATE_MCP_AUTO_PAY` is on and the new invoice is inside the budget.
- Read-only merchant tools when `SATSGATE_MCP_API_KEY` is a restricted `sgr_` key: `challenge_status` (`consume=false`) and `credits_balance`. Core still refuses balance for a restricted key. There are no write tools. `list_sites` reads a JSON file or URL from `SATSGATE_MCP_REGISTRY`. A hosted registry is not part of this release.
- `mcp/scripts/mainnet_l402_clients.py` and `mcp/scripts/fetch402.mjs` for a manual check that a live proxy 402 matches lnget and Alby fetch402. CI checks the same parsers against the proxy's 402 header and does not pay.

### Changed
- The proxy 402 JSON now includes `max_uses` and `access_seconds` from the route (null when that side of the policy is unset). Payment behaviour is unchanged. The core API stays 0.7.0. `GET /health` on the core still reports `0.7.0`. The proxy `GET /healthz` still reports `0.8.0`.

No database migration. The MCP ledger and token cache are a new sqlite file on the buyer's machine.

## [0.8.0] - 2026-10-17

### Added
- `satsgate-proxy` 0.8.0, a self-hosted reverse proxy in `proxy/`. A merchant runs it beside an existing HTTP API. It calls this core with a restricted `sgr_` key (default `https://api.satsgate.org`). The merchant does not write paywall code. YAML sets the upstream, routes (`per_request`, `uses:N`, `pass:<seconds>`, scope `route` or `site`), free paths, limits, and secrets via the environment.
- Unpaid requests are HTTP 402 with `WWW-Authenticate: L402 macaroon="...", invoice="..."` (the same header lnget and Alby `fetch402` parse) plus a JSON body for the no-preimage poll. `Authorization: L402 <macaroon>:<preimage>` verifies with `consume=true`. `Authorization: L402 <macaroon>` polls status with `consume=true`. Pending is HTTP 402 `payment_pending` with `Retry-After` and does not mint another invoice. A used, expired, or wrong-route token is a fresh 402, not 401.
- The proxy sends `X-Satsgate-Buyer-Ip` when the buyer address is a real IP. Hosted core counts it only when the proxy's egress IP is in `SATSGATE_TRUSTED_PROXIES` and the edge does not delete the header. Otherwise the header is ignored and per-buyer limits do not apply.
- Paid requests are forwarded with `X-Satsgate-Signature` (HMAC-SHA256 of `{unix}|{METHOD}|{raw path and query}|{payment_hash}`) and `X-Satsgate-Payment-Hash`, `X-Satsgate-Resource`, `X-Satsgate-Paid-Sats`. Client `X-Satsgate-*` and L402 `Authorization` are stripped. Redirects are not followed. Origin checks ship for FastAPI, Express, and nginx, plus a Caddy note and a docker-compose example.
- Startup warns when a `per_request` price is below 10 times `pricing.sats_per_credit` (default 5, so 50 sats). Cheap calls should be a bundle or a pass.

### Security
- The proxy consumes a use before it calls the origin, so two requests cannot both be forwarded on one remaining use. If the origin then times out, redirects, or exceeds the size cap, that use is spent. Credits are not refunded: Lightning sats go to the merchant, and the credit is charged once per `payment_hash` on first settlement.
- Upstream credentials are read from the environment and are not logged. Origin responses drop `Server`, `Via`, `X-Powered-By`, and `Location`. A 3xx becomes HTTP 502 with no `Location`.

The core API stays 0.7.0. `GET /health` on the core still reports `0.7.0`. `GET /healthz` on the proxy reports `0.8.0`. No database migration.

## [0.7.0] - 2026-10-17

### Added
- `X-Satsgate-Buyer-Ip` on `POST /v1/paywall/challenge`. A trusted proxy (the TCP peer is in `SATSGATE_TRUSTED_PROXIES`, the same rule as `X-Forwarded-For`) can name the end buyer. Any other peer can send the header and it is ignored, so existing callers are unchanged. The response says `buyer_ip_accepted`.
- Per-buyer limits inside one client: `SATSGATE_BUYER_CHALLENGE_MAX` (default 10 per `SATSGATE_RL_WINDOW_SECONDS`) and `SATSGATE_BUYER_MAX_OPEN_CHALLENGES` (default 5 unpaid challenges still inside the claim window). `0` disables that limit. HTTP 429 `buyer_rate_limited` or `too_many_open_challenges_for_buyer`, with `Retry-After`. The account cap remains `too_many_open_challenges` and now also sends `Retry-After`.
- `SATSGATE_BUYER_LIMIT_SCOPE=client` (default) shares a buyer's budget across the account's keys. `key` gives each restricted key its own budget. The account key is its own bucket in that mode.
- `SATSGATE_CHALLENGE_REUSE_SECONDS` (default 30, `0` disables). An identical unpaid challenge for the same buyer, resource, amount, usage policy, payee, and key returns the same invoice (`reused: true`) instead of minting another one. The macaroon is signed again for that invoice. Retries do not call the LNURL provider.
- Python SDK `0.6.0`: `paywall_challenge(..., buyer_ip=)`.

### Security
- The buyer address is not stored. The challenge row keeps HMAC-SHA256 of the truncated address (IPv4 /24, IPv6 /64), keyed by the macaroon secret. The digest is removed with the row, on the existing challenge cleanup. A /24 or /64 shares one bucket.
- The header cannot move a buyer into a bucket unless the connection comes from a configured trusted proxy. The shipped Caddyfile deletes `X-Satsgate-Buyer-Ip` on public requests, because Caddy is that trusted peer. Forward the header only from the paywall proxy.

### Changed
- `GET /health` reports `0.7.0`.
- Caps are checked before the LNURL call, and again in the insert transaction, so a buyer at the limit does not ask the payee's provider for an invoice. Two concurrent inserts cannot both take the last unpaid slot.

### Migration
Restart the process to serve 0.7.0. Startup adds nullable `paywall_challenges.buyer_ip_hash` and an index on `(client_id, buyer_ip_hash, created_at)`. Existing rows stay unlimited. Copy the SQLite file first if you want a rollback point. No environment variable is required. Leave the new settings unset to keep the defaults above.

## [0.6.0] - 2026-10-17

### Added
- Per-challenge usage policy. `POST /v1/paywall/challenge` accepts optional `max_uses` (1 to 100000) and `access_seconds` (1 to the server cap). Omit both and the payment behaves as before: a settled token can be verified again without consuming a unit.
- `consume=true` on `POST /v1/paywall/verify` and `GET /v1/paywall/status/{payment_hash}` atomically takes one use and returns `uses_remaining`, `uses_consumed`, `access_until`, `settled_at`, and `consumed`. The check is one SQLite transaction, so two callers cannot both take the last use. Omit `consume` to read that state without changing it. Each `consume=true` is one use, including a retry after a lost response.
- `access_seconds` starts at the first settled unlock. A `max_uses` bundle that omits `access_seconds` still ends at the server cap (default 7 days) and that deadline is stored in `access_until`. Responses name it so a proxy can see when the grant dies.
- Exhausted and expired consumes return HTTP 401 `token_used_up` or `token_expired`, with `uses_remaining` and `access_until`, so the client can mint a new challenge. A non-consuming check of that same payment still returns HTTP 200.
- Python SDK `0.5.0`: `paywall_challenge(..., max_uses=, access_seconds=)`, `paywall_verify(..., consume=)`, `poll_paywall(..., consume=)`. A policy grant is not stored in the SDK cache.

### Changed
- Credits are still charged once per `payment_hash`, on the first settled unlock, including when that call also consumes a use. Later uses and the 401s above charge 0.
- `GET /health` reports `0.6.0`.
- Optional `SATSGATE_PAYWALL_ACCESS_CAP_SECONDS` (default `604800`, minimum `60`, maximum `604800`) shortens the longest pass. Leave it unset to keep 7 days.

### Security
- A settled macaroon is no longer an unlimited replay for the whole claim window when the merchant set a policy. The counter and `access_until` live in SQLite, shared by every replica that uses that database file. Writers wait up to 30 seconds for the lock.
- Restricted keys can create these challenges and consume uses. `resource_prefix` still applies. A restricted key still cannot change the payee or top up.

### Migration
Restart the process to serve 0.6.0. Startup adds nullable `paywall_challenges.max_uses`, `access_seconds`, `settled_at`, and `access_until`, plus `uses_consumed` (default 0). Existing rows stay unlimited. Copy the SQLite file first if you want a rollback point. No environment variable is required.

## [0.5.0] - 2026-10-17

### Added
- Restricted API keys. The account key (`sg_...`, from top-up) can `POST /v1/api-keys`, `GET /v1/api-keys`, and `POST /v1/api-keys/{key_id}/revoke`. A new key is returned once, stored as a SHA-256 hash, and starts with `sgr_` so it is distinguishable from the account key. Each key has a label, `created_at`, `last_used_at` (updated at most once a minute), and `revoked_at`.
- An optional `resource_prefix` limits that key to paywall resources that start with the prefix (case-sensitive). Omit it to allow every resource. Up to 50 active restricted keys per client.
- A restricted key can `POST /v1/paywall/challenge`, `GET /v1/paywall/status/{payment_hash}`, and `POST /v1/paywall/verify`. It cannot top up, set or change the payee (including on the first challenge), create or revoke keys, or read balance, client, ledger, or usage.
- Paywall debits record `api_key_id` and `resource`. `GET /v1/ledger` adds `api_key_id`, `api_key_label`, `api_key_prefix`, and `resource`. Null `api_key_id` means the account key. `GET /v1/usage/summary` adds `summary.by_api_key`.
- Python SDK `0.4.0`: `create_api_key`, `list_api_keys`, `revoke_api_key`.

### Security
- A leaked restricted key cannot redirect payouts or mint another key. Revocation is checked on every request (`api_key_revoked`). Forbidden account calls return HTTP 403 `insufficient_scope`. A resource outside the prefix returns HTTP 403 `resource_not_allowed`.
- The account key is unchanged. Existing `sg_` keys keep full access. Unknown account keys on top-up stay unauthenticated, as before. A presented `sgr_` key is never treated as unauthenticated.

### Migration
No new environment variables. Restart the process to serve 0.5.0. Startup adds the `api_keys` table and nullable `ledger.api_key_id`, `ledger.resource`, and `paywall_challenges.api_key_id` columns. Existing rows are left in place. Copy the SQLite file first if you want a rollback point. Nothing else has to be configured.

## [0.4.2] - 2026-10-17

### Fixed
- A paywall macaroon no longer expires at `SATSGATE_TOKEN_TTL_SECONDS` (default 10 minutes) while the payee's Lightning invoice is still payable. Paying an Alby invoice hours later, then `GET /v1/paywall/status/{payment_hash}` or `POST /v1/paywall/verify`, unlocks the challenge. The macaroon `exp` is the invoice expiry plus a grace window (default 1 hour), and never later than 48 hours after the challenge was created. This is the same claim window top-ups got in 0.4.1.
- A paywall token already issued with that 10-minute `exp` can still unlock while the invoice window is open. Rows written before 0.4.2 stored the token TTL in `expires_at`; the BOLT11 expiry is used when it is later. Signature, client, resource, amount, payee, and invoice bindings are unchanged. A first unlock still requires a preimage or a stored LUD-21 `verify` response that carries a matching preimage. After the window the route returns `invoice expired` and does not spend a credit, including when the macaroon `exp` has not passed and including when the provider would report the invoice settled.

### Added
- Challenge responses add `invoice_expires_at`, `claim_until`, `cache_until`, `payee_saved`, and `payee_note`. `valid_until` stays and, for a new token, equals `claim_until` (the macaroon expiry). `cache_until` is how long to cache a successful unlock. How long the buyer may use the product is the merchant's decision.
- Unlock responses add `claim_until`, `invoice_expires_at`, and `cache_until`. `valid_until` stays the macaroon `exp` caveat, which can be earlier than `claim_until` for a token minted before this release.
- The first challenge that includes `payee_lightning_address` still saves it. The response now says so (`payee_saved: true`, `payee_note`). A later different address returns `payee_mismatch` with the saved address and `POST /v1/client/payee` as the way to change it.
- `resource mismatch` includes `detail`, the caller's `expected_resource`, and, after the macaroon is verified for this API key, the issued `resource`. Another client's token still returns `client mismatch` without that resource.
- Pending unlocks name the charge: `charged_credits: 0` until settlement. Verify's HTTP 402 `payment_pending` body also includes `status: pending`. Status stays HTTP 200 `pending`. Both notes describe the other route. Settled responses keep `charged_credits` and state that verify and status share one debit per `payment_hash`.
- Python SDK `0.3.1` reads the new fields and caches until `cache_until`.

### Changed
- `ttl_seconds` on `POST /v1/paywall/challenge` is the minimum invoice lifetime. It no longer shortens the macaroon below the invoice claim window.
- `GET /health` reports `0.4.2`.
- Optional `SATSGATE_PAYWALL_TOKEN_TTL_CAP_SECONDS` (default `172800`, max `604800`) and `SATSGATE_PAYWALL_CLAIM_GRACE_SECONDS` (default `3600`, max `86400`). The grace cannot exceed the cap. Neither is required. Dev-ticket macaroons still use `SATSGATE_TOKEN_TTL_SECONDS`.

### Security
- Credits are still not spent without a preimage or a stored LUD-21 `verify` response that carries a matching preimage. The claim cap and the grace window bound how long a macaroon can unlock a payment. A replay after the first debit spends 0.

## [0.4.1] - 2026-10-17

### Fixed
- A top-up macaroon no longer expires at `SATSGATE_TOKEN_TTL_SECONDS` (default 10 minutes) while the Lightning invoice is still payable. Paying an Alby invoice hours later, then `GET /v1/topup/status/{payment_hash}` or `GET /v1/topup/{plan_id}` with the preimage, credits the account. The macaroon `exp` is the invoice `expires_at` the service already stores, plus a grace window (default 1 hour) so a payment made near expiry can still be polled, and never later than 48 hours after the row was created.
- A top-up token already issued with that 10-minute `exp` (0.4.0 macaroon or in-flight 0.3.0 JSON) can still complete while the ledger row is pending and that server-side window is open. The macaroon signature, the invoice/amount/payee bindings, and proof of payment are unchanged.

### Security
- Credits are still not issued without a preimage or a stored LUD-21 `verify` response that carries a matching preimage. After `expires_at` plus the grace window, or after the cap, the claim returns `invoice expired` and does not credit, including when the macaroon's own `exp` has not passed and including when the provider would report the invoice settled.
- Paywall and dev-ticket macaroons keep `SATSGATE_TOKEN_TTL_SECONDS` (or the paywall request's `ttl_seconds`). An expired paywall token still returns `token expired`.

### Changed
- `GET /health` reports `0.4.1`.
- Optional `SATSGATE_TOPUP_TOKEN_TTL_CAP_SECONDS` (default `172800`, max `604800`) and `SATSGATE_TOPUP_CLAIM_GRACE_SECONDS` (default `3600`, max `86400`). The grace cannot exceed the cap. Neither is required.

## [0.4.0] - 2026-10-17

### Added
- Top-ups, paywall unlocks, and dev-only tickets can finish without a preimage when the LNURL-pay provider returned a LUD-21 `verify` URL (Alby does). Poll `GET /v1/topup/status/{payment_hash}` or `GET /v1/paywall/status/{payment_hash}` with `Authorization: L402 <macaroon>` and no preimage. The same macaroon-only header is accepted on `GET /v1/topup/{plan_id}`, `POST /v1/paywall/verify`, and `GET /v1/tickets`.
- The new account's API key is returned only by the request that creates it. A replay is idempotent: it does not credit again and does not show the key. The macaroon (not the payment hash) is the claim.
- Python SDK `0.3.0`: `poll_topup` and `poll_paywall` for that pay-from-any-wallet flow.
- New tokens are libmacaroons V2 macaroons, standard base64, with an L402 v0 identifier (so lnget can read the payment hash) and caveats for the existing v2 bindings. `Authorization` accepts `L402` and legacy `LSAT`.

### Changed
- In production, `/openapi.json` and `/docs` omit `/v1/admin/*`, `/v1/tickets`, `/v1/spend`, and `/dev/mock/pay`. Those routes still behave as before.
- `GET /health` reports `0.4.0`.

### Fixed
- `GET` and `HEAD` for `/health` and `/.well-known/satsgate.json` no longer share one OpenAPI operation id.
- LNURL-pay invoice requests no longer send a LUD-12 `comment` unless `SATSGATE_LNURL_SEND_COMMENT=1` and the provider advertises `commentAllowed`. Alby puts that comment in the BOLT11 description and omits `description_hash = SHA256(metadata)`, which challenge and top-up routes rejected (`invoice_rejected` / `description_hash_mismatch`). The description-hash check stays strict.
- Docker Compose assigns the app container `172.28.0.3` so it cannot take Caddy's pinned address `172.28.0.2` (`Address already in use`). The app service checks `GET /health`.

### Security
- Auto-confirm reads only the verify URL stored with the invoice, checks it again with the SSRF guard, and credits only when the provider returns a preimage that hashes to that invoice. A caller cannot pass a verify URL. `settled: true` without that preimage does not credit.
- In-flight v2 JSON tokens from 0.3.0 still verify until they expire. v1 tokens stay rejected. Client, resource, amount, payee, and invoice bindings are unchanged.

### Migration
No new environment variables. Restart the process to serve 0.4.0.

Buyers on a provider that advertises LUD-21 `verify` can pay the invoice from any wallet and poll. Wallet of Satoshi does not advertise `verify`; those payments still need `Authorization: L402 <macaroon>:<preimage>`.

HTTP clients that pass the macaroon through unchanged (the Node demos, lnget, Alby `fetch402`) keep working. Code that decodes the old JSON token locally, including satsgate-sdk `0.2.0`, should upgrade to satsgate-sdk `0.3.0`.

## [0.3.0] - 2026-10-16

### Security
- Paywall tokens are now **v2**. The signed payload is `{v, kid, purpose, cid, ph, res, amt, payee_h, inv_h, exp, nonce}`. `/v1/paywall/verify` rejects a token whose `cid` is not the calling client, whose resource does not match, or whose invoice/amount/payee binding does not match the challenge satsgate issued. v1 tokens are rejected.
- `expected_resource` is required on `/v1/paywall/verify` (HTTP 422 when it is omitted).
- BOLT11 invoices from LNURL-pay are checked before a challenge is returned: amount, mainnet (or `SATSGATE_LN_NETWORK`), `description_hash` = SHA256 of the LUD-06 metadata string, expiry covering the token TTL, and a 32-byte payment hash. The decoder also checks the invoice signature.
- LUD-21 `verify` is used as an extra settlement check only when the provider includes it. Wallet of Satoshi does not; those payees stay preimage-only.
- Outbound LNURL fetches are https-only, DNS-checked, and pinned to a public address. Private, loopback, link-local, and CGNAT targets are refused, redirects are not followed, and responses are capped at 5s and 64 KiB.
- The process refuses to start when `SATSGATE_ENV` is production (the default) and the signing secret is empty, `dev-change-me`, or shorter than 32 bytes, or when dev mode or the mock wallet is enabled. `/dev/mock/pay`, `/v1/tickets`, and `/v1/spend` exist only in an explicit local environment with `SATSGATE_DEV_MODE=1`.
- `/health` returns only `{ok, version}`.
- Rate limits use the TCP peer unless that peer is listed in `SATSGATE_TRUSTED_PROXIES`. Unknown API keys share the IP bucket. The in-memory limiter caps how many keys it tracks. Pending top-ups per IP and open challenges per client are capped.
- `bitstring` is pinned to 4.x so `bolt11` can import (`ConstBitStream` was removed in bitstring 5).

### Changed
- Verify responses add `amount_sats` and `payee_lightning_address`. Challenge responses add `token_version`.
- Signing keys can be rotated with `SATSGATE_MACAROON_KEY_ID` and `SATSGATE_MACAROON_PREVIOUS_KEYS` (JSON object of retired kid → secret, verify-only).
- Python SDK `0.2.0`: `paywall_verify` requires `expected_resource` and rejects tokens that are not v2.

### Migration
There are no production clients to migrate. Outstanding v1 tokens stop verifying immediately (they were unbound bearer credentials). Integrators must send `expected_resource` on every verify. Copying the old `.env` with `SATSGATE_MACAROON_SECRET=dev-change-me` or `SATSGATE_DEV_MODE=1` will not boot under the default `SATSGATE_ENV=production`. Local mock:

```bash
SATSGATE_ENV=development SATSGATE_DEV_MODE=1 SATSGATE_WALLET_MODE=mock \
  SATSGATE_MACAROON_SECRET=local-dev-only \
  uvicorn app.main:app --reload --port 8000
```

`cost_credits` is unchanged: the authenticated merchant still chooses how many of their own credits a verification spends (default 1). That value is not part of the cross-tenant bypass.

## [0.2.0] - 2026-03-06

### Added
- L402 paywall endpoints (challenge/verify) with prepaid credits (plans)
- Operator reporting: ledger, usage summary, daily series, forecast + recommended purchase + trigger
- `.well-known/satsgate.json` discovery manifest + OpenAPI
- Docker + Caddy deployment configuration
- Python SDK (`satsgate-sdk`) + FastAPI examples (minimal + reference)
- CI smoke tests (mock mode)
- Trust layer docs: `SECURITY.md`, `SUPPORT.md`, `STATUS.md`, `BETA.md`

### Changed
- Improved onboarding UX in SDK examples (handle missing payee without returning 500)

### Security
- SSH hardening and access guidance documented (operator runbook is private)
