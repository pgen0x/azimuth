<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.png">
    <img src="docs/assets/logo-light.png" alt="Azimuth" width="160">
  </picture>
</p>

# Azimuth — Concentrated-Liquidity Pool Signal Daemon for AI Agents

[![Version](https://img.shields.io/static/v1?label=version&message=2.37.0&color=informational)](CHANGELOG.md) <!-- x-release-please-version -->
[![Go Version](https://img.shields.io/badge/go-1.22%2B-00ADD8?logo=go&logoColor=white)](go.mod)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Status](https://img.shields.io/badge/status-beta-yellow)](#project-status)
[![Chain](https://img.shields.io/badge/chain-Solana-9945FF?logo=solana&logoColor=white)](#)
[![Chain](https://img.shields.io/badge/chain-Robinhood%20Chain-00C805)](#)

**Azimuth** is a Go daemon that watches concentrated-liquidity pools across two
venues — **Meteora DLMM** (Dynamic Liquidity Market Maker) on **Solana** and
**Uniswap v3/v4** on **Robinhood Chain** — screens them through quality gates,
and hands an **AI trading agent** (built on
[Hermes](https://github.com/NousResearch/hermes)) a batch of vetted candidates
to pick from and deploy — instead of you babysitting a screener or grabbing the
first mediocre pool a dumb cron finds.

Each venue gets its own exit monitor. Solana is the mature path (screening,
entry and automated exits); the Robinhood Chain side screens and signals, and
its exit loop ships disabled until you deploy there yourself.

> ⚠️ **This trades real funds.** DYOR. NFA. Use at your own risk — see
> [Disclaimer](#disclaimer).

<p align="center">
  <a href="#dashboard">
    <img src="docs/assets/dashboard/overview.png" alt="Azimuth dashboard: today's SOL growth broken down by source, a stacked daily balance chart, and the live experiments table" width="100%">
  </a>
  <br>
  <sub>The bundled read-only dashboard. Sample data: addresses are randomized and SOL amounts are rescaled.</sub>
</p>

---

## Table of Contents

- [Why this exists](#why-this-exists)
- [Features](#features)
- [Architecture](#architecture)
- [Quick Start](#quick-start)
- [What gets screened](#what-gets-screened)
- [Configuration](#configuration)
- [Operator tooling](#operator-tooling)
- [Repo layout](#repo-layout)
- [Example output](#example-output)
- [Project Status](#project-status)
- [Contributing](#contributing)
- [Security](#security)
- [Disclaimer](#disclaimer)

## Why this exists

Most pool screeners run on a fixed schedule and deploy into whatever happens
to be trending at that moment, grabbing the first pool that clears their
filters. Both habits cost money: stale snapshots miss short-lived fee
opportunities, and first-match selection lets a mediocre pool take the slot a
stronger one deserved.

This daemon instead watches Meteora's pool-discovery API *continuously* and,
each cycle, emits every pool that crosses all quality gates as one batch. Your
AI agent sees the full set side by side and deploys only the strongest
candidate — always off fresh data.

The Solana path runs entirely on Meteora's **public pool-discovery API** — no
third-party accounts, API keys, or scraping required to source signals. The
Robinhood Chain path is keyless for discovery too (GeckoTerminal's public tier
plus Uniswap's interface GraphQL gateway), though its token-safety gates want a
GMGN key and fail open without one.

## Features

- **Continuous discovery, not polling snapshots** — every `POLL_INTERVAL`
  cycle, not just on a fixed cron tick.
- **Batch signalling** — one HMAC-signed webhook per cycle carries *every*
  qualifying pool, so your agent ranks the set instead of racing to grab the
  first one.
- **Four isolated Solana screening modes** — `casual` (30m, volume-spike plays),
  `multiday` (24h, quality holds), `turnover` (30m, fee-capture plays on
  small high-base-fee pools) and `pulse` (5m trending) with independent
  thresholds and position budgets. `turnover` and `pulse` share a band but
  sample it through different discovery windows, so enabling both makes entries
  the union of the two screens rather than either alone.
- **Four more on Robinhood Chain** — `fresh` (launch feed), `mature` (24h+ pools
  still printing an outsized fee pace), and two **one-sided bid-wall** modes,
  `ladder` (WETH-quoted) and `usdg-ladder` (USDG-quoted tokenized equities),
  which park resting quote-asset rungs *below* spot and never buy the token.
- **Layered risk gates** — TVL, fee/TVL, market cap, holder count, organic
  score, top-10/dev supply concentration, mint/freeze authority, Jupiter
  shield status, a best-effort DexScreener downtrend filter, and a Jupiter
  token-audit gate (bot-holder %, global fees paid).
- **Conviction scoring** — every signal carries a 0–100 Degen Score (balanced
  trading/LP/fee/liquidity efficiency); single-candidate cycles must clear a
  conviction floor, so "only option" never auto-reads as "good option".
- **PVP rival detection** — candidates whose ticker is contested by an
  established same-symbol token with its own live DLMM pool are flagged with
  the rival's stats, so the agent avoids LPing the losing side of a ticker war.
- **Learning loop** — deploys snapshot their entry signals, closes journal the
  outcome per pool (skip pools that already lost money, cool down churned
  pools), and a darwinian recalc boosts/decays signal weights the deploy agent
  reads on every pick.
- **Fail-open by design** — gates with unreliable upstream data (verified
  status, momentum) default to *pass* instead of over-rejecting on missing
  fields.
- **Pluggable dedup store** — in-memory for a single instance, or Redis to
  share "seen" pools across restarts/instances with a per-pool rolling TTL.
- **Exit management included** — a companion `dlmm_monitor.py` cron owns all
  closes, applying stop-loss, trailing take-profit, out-of-range, and a
  "don't close a healthy winner" GUARD.
- **One install script** — wires the skill, webhook subscription, and
  SOUL.md/cron templates into a [Hermes](https://github.com/NousResearch/hermes)
  profile and builds the daemon.

## Architecture

```mermaid
flowchart LR
    A["azimuth (this Go daemon)<br/>poll → screen → dedup"] -->|"HMAC-signed POST /webhooks/dlmm-signal<br/>(batch array)"| B["Hermes agent<br/>ranks the batch,<br/>picks 1 + strategy<br/>→ dlmm_pipeline.py"]
    C[(Meteora discovery API)] --> A
    B --> D[(Meteora on-chain<br/>deploy/monitor)]
```

The daemon (`internal/scanner`) does one thing on a loop: poll the discovery
API, screen every candidate locally (the API's own filter is best-effort),
dedup against pools already signalled, and forward the batch. Your Hermes
agent owns the judgment call — which pool, which strategy, whether to reject
the whole batch.

## Quick Start

### Prerequisites

- **Go 1.22+** — builds the daemon.
- **Node.js** (18+) and **Python 3** — run the `solana-dlmm` skill (pipeline,
  monitor, on-chain executor) inside your Hermes profile.
- A [Hermes](https://github.com/NousResearch/hermes) agent profile to install
  into (see [Hermes compatibility](#hermes-compatibility)).
- **Redis** (optional) — only needed if you want the dedup set to survive
  restarts or run multiple instances; in-memory works fine for a single box.
- A Solana RPC endpoint (Helius, QuickNode, or the public
  `api.mainnet-beta.solana.com` as a fallback) and a funded wallet.

### Hermes compatibility

| Hermes | Status |
|---|---|
| v1.0.0 | Tested. Requires azimuth **2.34.7 or newer**. |
| 0.23.0 – pre-1.0 | Supported. |

**Why 1.0 matters.** Hermes 1.0 rejects the old body-only webhook signature
(`X-Webhook-Signature`, "V1") on every route. azimuth 2.34.7 and newer also
sends the timestamped V2 signature (`X-Webhook-Timestamp` +
`X-Webhook-Signature-V2`), which both Hermes lines accept. V2 needs this
host's clock to be within 300s of the gateway's. Details are in
[docs/SIGNAL_SCHEMA.md](docs/SIGNAL_SCHEMA.md#transport). An older daemon
stops delivering signals as soon as Hermes is updated, so upgrade azimuth
first.

**A bad signature now returns 404, not 401.** Hermes 1.0 answers
`Unknown route` so that route names cannot be probed. When diagnosing a
secret mismatch, look for `webhook 404` in the daemon log.

**After `hermes update`:**

1. Re-run `./install.sh <profile>`. It merges the `dlmm-signal` route into the
   profile copy and into the root `$HERMES_HOME/webhook_subscriptions.json`
   (the file the gateway actually serves). Unless an operator has already set
   a `signature` pin, it adds `"signature": "generic"`, which accepts only V2.
   Your secret, delivery and model are kept.
2. Run `./azimuth doctor`. Check `hermes.version`, `hermes.webhook.pin`,
   `hermes.scripts.drift` and `hermes.webhook.drift`.

`hermes update` pauses the gateway while it runs. A cron job that fires
during the update fails once with `Gateway draining: update_paused`. This is
expected, and the next tick runs normally.

### Build → set up → diagnose

```bash
go build -o azimuth .
./azimuth setup            # guided, idempotent; DRY_RUN stays on unless you confirm live
./azimuth doctor           # read-only; re-run any time
./azimuth doctor --json    # machine-readable report, same exit codes
```

`azimuth setup` walks nine steps: preflight doctor; discovery modes and
`DRY_RUN`; wallet (generate a new keypair or import one, typed with echo off);
Solana RPC with a live read-only test; entry route (deterministic, or Hermes AI
with a probe test); optional Telegram reports with a test message; entry-gate
defaults; systemd user units via `install.sh` (same opt-in flags), linger and
the dashboard password hash; and a closing doctor run. It writes two files,
both `0600`: the daemon's `<repo>/.env` (seeded from `.env.example` on first
run) and `<profile>/.env`, which alone holds the wallet private key. Re-running
edits both in place: comments, ordering and keys setup does not own survive.

Safety rules the engine enforces for every front end:

- A new config gets `DRY_RUN=true`. Going live needs the exact phrase
  `I UNDERSTAND THIS TRADES REAL FUNDS`, typed interactively or passed as
  `--live --confirm-live '<phrase>'`. An existing `DRY_RUN` is never changed as
  a side effect: a non-interactive re-run keeps it unless you pass
  `--simulate-trades` (back to dry run) or `--live`, and an interactive re-run
  on a live config asks "Keep live trading?" with keep as the default.
- Secrets (wallet key, webhook secret, RPC URLs, API keys, dashboard password)
  never appear in output, plan listings or errors; they reach helper processes
  on stdin, never argv.
- Replacing an existing wallet key needs `REPLACE` typed (or `--replace-wallet`).
- The rent-reclaim timer, which signs transactions, needs `SIGNS TX` typed.

Automation: `--non-interactive` takes every answer from flags (unset flags keep
current values), and `--dry-run` prints the planned changes without writing:

```bash
./azimuth setup --non-interactive --dry-run --wallet import --private-key-file key.txt \
  --rpc-urls 'https://mainnet.helius-rpc.com/?api-key=YOUR_KEY' --route deterministic \
  --modes pulse --install --with-dashboard --dashboard-password-file pw.txt --linger
```

Secret files may be `-` (stdin, one per run). `--set KEY=VALUE` edits any other
non-secret daemon setting; `azimuth setup --help` lists every flag. The Solana
ticket size is fixed in `dlmm_pipeline.py` and is not set by the wizard.

Doctor reports `PASS`, `WARN`, or `FAIL` with repair hints. Exit codes are **0**
for all passes, **1** for any failure, and **2** for warnings without failures.
It checks configuration, tools, Redis authentication, read-only RPC health and
wallet funding, AI runtime dependencies, user services, the skill symlink,
resources, and executable architecture. It does not start the scanner, send
transactions, write configuration, or change services.

**Reading the output.**

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│                              🩺 azimuth doctor                               │
│          azimuth 2.36.0 · Hermes 1.0.0 · linux/arm64 · profile dlmm          │
│                                 ⚠ 1 warning                                  │
└──────────────────────────────────────────────────────────────────────────────┘

◆ Redis / RPC / Wallet                                                   2 ✓ 1 ℹ
  ✓ Redis           authenticated PING 2ms
  ✓ RPC #1          healthy 120ms
  ℹ wallet balance
    → Balance not checked: SOLANA_PUBLIC_KEY lives in the profile, not the daemon env.

◆ systemd units                                                          2 ✓ 1 ⚠
  ✓ azimuth.service  active, enabled
  ⚠ azimuth-sol-net-experiment.timer
    → User unit is installed but is not both active and enabled.
    → fix: Review configuration, then enable and start it when ready.

24 passed · 1 warning · 0 failures · 4 info · 14.3s
```

The header box carries the versions, the host, the profile in use and a verdict
(`✓ healthy`, `⚠ 3 warnings`, `✗ 1 failure, 2 warnings`). Each section header
(Environment, Tools, Hermes, Redis / RPC / Wallet, AI route, systemd units,
Host resources, Binaries) has a right-aligned tally. Every check is one line: a
status icon (`✓` pass, `⚠` warn, `✗` fail, `ℹ` info), a short label and its key
fact (a version, a latency, a size, a unit state). Anything not passing gets `→`
lines with the detail and the fix. INFO needs no action and never changes the
exit code. The footer has the counts and the run time.

Colour appears only on a terminal with `NO_COLOR` unset. Icons and box drawing
need a UTF-8 locale (`LC_ALL` / `LC_CTYPE` / `LANG`) and `TERM` other than
`dumb`; otherwise doctor prints an ASCII fallback (`[ok]`, `[warn]`, `[FAIL]`,
`[info]`, `->`). Lines wrap to `$COLUMNS` (default 100).

| flag | output |
|---|---|
| (none) | every check, one line each |
| `--quiet` / `-q` | only WARN and FAIL checks |
| `--ids` | also each check id, dim on the right |
| `--plain` | the legacy table, one `STATUS  check.id  detail  fix` row per check (for grep) |
| `--json` | machine-readable report (unchanged) |
| `--all` / `-v` | accepted for compatibility; every check is already listed |

**What it reads.** Without `--env-file`, when the installed `azimuth.service`
loads this checkout's `.env`, doctor judges the daemon's *effective*
environment: that file plus the unit's drop-in `EnvironmentFile`s (e.g.
`~/.config/azimuth/*.conf`) and `Environment=` settings, in systemd's order. So
an `AI_HEALTH_CMD` set in a drop-in is the probe doctor runs, with the daemon's
environment. `--env-file FILE` reads that file alone. `SOLANA_PUBLIC_KEY` and
`SOLANA_RPC_URLS` live in the Hermes profile by design; when they are absent
from the daemon env, those checks (and the RPC/balance probes) report INFO
rather than FAIL. Without `--profile`, doctor uses the profile named by
`DEPLOY_CMD` / `REPORT_CMD` / `AI_HEALTH_CMD`, else the only profile with the
`solana-dlmm` skill, else `~/.hermes/profiles/dlmm`; with none found the profile
check is INFO. Exit 17 from the AI probe (route marked faulty, deterministic
fallback for up to 2h) is a WARN.

Use `--profile /path/to/profile` to check another profile's skill symlink.
Doctor selects the newest bundled Python version under
`$HERMES_HOME_BASE/tools/python-*/bin/python3` (`HERMES_HOME_BASE` defaults to
`~/.hermes`) and checks imports in isolated mode through `hermes_bootstrap`.
The source tree defaults to `$HERMES_HOME_BASE/hermes-agent`; `--hermes-root`
overrides it. The import check runs from that directory and adds it to `sys.path`.
Use `--hermes-python /path/to/bundled/bin/python3` to select an interpreter
explicitly. If no bundled runtime exists, `--hermes-root /path/to/hermes-agent`
can locate a legacy `venv` or `.venv`; successful legacy checks report `WARN`
and recommend using the bundled runtime for `AI_HEALTH_CMD`.
`--repo` selects the checkout and `--env-file` selects
the configuration file. Doctor reads literal dotenv assignments without sourcing
shell code. It does not open wallet key files or profile secrets itself. To
check wallet funding, put only `SOLANA_PUBLIC_KEY` and `SOLANA_RPC_URLS` in the
selected config. Reports omit configured values and numeric balances.

When `AI_HEALTH_CMD` is set, doctor runs that trusted, read-only probe (65-second
deadline). The probe resolves its own provider credentials; its output is
suppressed. Exit **14** is a configuration failure, including missing dependencies
in the selected interpreter, rather than a healthy deterministic fallback.
Other commands and network checks default to a five-second timeout (`--timeout`).

The shared environment schema, diagnostic engine and setup engine live in
`internal/setup`; tests check every documented assignment and default in
`.env.example` for drift. A localhost-only dashboard onboarding UI is planned
(Phase 3); it will drive the same engine, whose secret-write path accepts only
loopback callers while in setup mode.

### Manual path

The sections below are the manual equivalent of `azimuth setup`, which
automates them.

### Create a Hermes profile

If you don't have a Hermes profile yet, create a dedicated one for the trading
agent (full guide: [Hermes docs — Profiles](https://hermes-agent.nousresearch.com/docs/user-guide/profiles)):

```bash
# Create a profile named "dlmm" — this also registers a `dlmm` command alias
hermes profile create dlmm

# Configure API keys and model settings interactively
dlmm setup

# Optional config tweaks
dlmm config set model.default anthropic/claude-sonnet-4
```

Key files under `~/.hermes/profiles/dlmm/`:

- `.env` — API keys and, for this project, your wallet (`SOLANA_PUBLIC_KEY` /
  `SOLANA_PRIVATE_KEY`, see [Configuration](#quick-start) below).
- `config.yaml` — model, platforms, and the webhook port this daemon posts to.
- `SOUL.md` — the agent's personality/policy document; `install.sh` merges the
  DLMM trading rules in as section 9.

Start the messaging gateway (Telegram delivery, webhook listener):

```bash
dlmm gateway start        # foreground
dlmm gateway install      # or persistent systemd/launchd service
```

### Installation

```bash
git clone https://github.com/pgen0x/azimuth.git
cd azimuth

# Installs the skill (symlinked, not copied — edits here go live instantly),
# the webhook subscription, SOUL.md section + cron job templates, the 20s
# monitor-loop systemd service, and builds azimuth.
./install.sh ~/.hermes/profiles/<your-profile>

# Optional operator tooling, each flag opt-in (./install.sh --help lists them):
./install.sh ~/.hermes/profiles/<your-profile> --with-dashboard --with-alerts --with-ops
```

Without flags only the core units are installed. The flags, and what each one
enables, are in [Operator tooling](#operator-tooling). Re-running with the same
flags is safe.

The install enables `azimuth-sol-monitor.service` (user-level systemd), which runs
`dlmm_monitor.py` every 20 seconds. **This loop is the trader-side safety net** —
auto-close, auto-swap-to-SOL, out-of-range re-centering and cooldowns all fire
from it; the Hermes cron job is only the reporting/judgment layer. Make it
survive logout once per machine:

```bash
loginctl enable-linger $USER
systemctl --user status azimuth-sol-monitor   # verify it's running
```

Without user systemd (e.g. macOS), run the loop some other persistent way:
`nohup bash <profile>/skills/solana-dlmm/scripts/dlmm_monitor_loop.sh &`

The AI exit-review cron follows the profile model and its fallback chain. Its
momentum command prints only the exact Solana pool's address and `m5`/`h1`
changes; the full API response can exhaust a smaller model's context.
`install.sh` preserves existing jobs, so a reinstall does not migrate an old
model pin or prompt. For an existing profile, release the old pin with:

```bash
hermes -p <your-profile> cron edit sol_dlmm_ai_exit_review --unpin
hermes -p <your-profile> cron runs sol_dlmm_ai_exit_review --limit 5
```

Use the compact prompt in `assets/hermes/cron_jobs_template.json` when editing
an existing job, replacing `__PROFILE__` with its absolute profile path.
Hermes includes system instructions and tool schemas in addition to this prompt.
Keep every fallback and any separately configured `auxiliary.compression` model
within Hermes' supported context limits (currently at least 64K tokens); do not
inflate a model's configured context length to hide its actual limit. A completed
run with `wakeAgent=false` means the gate skipped AI; verify a review that woke
the agent before declaring a model error resolved.

### Configuration

`install.sh` prints the exact next steps for your profile path, but in short,
create `<profile>/.env`:

```bash
SOLANA_PUBLIC_KEY=...
SOLANA_PRIVATE_KEY=...            # base58, used by dlmm_executor.js
SOLANA_RPC_URLS=https://mainnet.helius-rpc.com/?api-key=YOUR_KEY,https://api.mainnet-beta.solana.com
DLMM_ALERT_TARGET=telegram        # instant trade-event alerts (close/rebalance/compound)
                                  # sent script-side via `hermes send` — no LLM tokens.
                                  # "platform" or "platform:chat_id"; empty disables.
DLMM_TZ=UTC                       # report-card times and daily buckets (any IANA name,
                                  # e.g. America/New_York; empty/unset = UTC)
DLMM_STATS_HOUR=09                # daily scoreboard send hour in DLMM_TZ (00-23, default 09)
DLMM_BASELINE_SOL=                # optional: scoreboard "Total assets vs baseline" row
                                  # (known_asset_subtotal_sol at the baseline; empty omits it)
DLMM_BASELINE_FLOW_LAMPORTS=      # optional: that NAV row's external_flow_lamports, so
                                  # deposits/withdrawals since are netted out
```

And the daemon's own `.env` (this repo's root):

```bash
cp .env.example .env        # set HERMES_WEBHOOK_SECRET to match the subscription
```

### Launch

```bash
set -a && . ./.env && set +a
./azimuth
```

The daemon is stateless except for its dedup set (in-memory by default; point
`REDIS_ADDR` at a Redis instance to persist "seen" pools across restarts).

## What gets screened

Four isolated modes, each with its own budget in the agent:

| Mode | Timeframe | Min TVL | Min fee/TVL (window) | Min mcap | Min holders | Min fees/day |
|------|-----------|---------|----------------------|----------|-------------|--------------|
| `casual`   | 30m | $5k  | 0.1%  | $250k | 10000 | $20  |
| `multiday` | 24h | $50k | 1.0%  | $1M   | 5000  | $150 |
| `turnover` | 30m | $10k | 0.15% | $150k | 500   | $25  |
| `pulse` | 5m  | $10k | —     | $150k | 500   | —    |

`pulse` gates on fee/**active**-TVL (≥ `PULSE_MIN_FEE_ACTIVE_TVL`, default 0.025, for the 5m window) rather than
fee/TVL, and has no absolute fees/day floor — see below.

Shared gates (all modes): SOL-paired · `volatility > 0` · organic score
floor · top-10 ≤ 60% · dev ≤ 20% · no freeze/mint authority · no critical
warnings · (optional) not dumping (5m > −5%, 1h > −15%, 6h > −12%, 24h > −25%).
`volatility ≤ 15`, fee/TVL change ≥ −40%, the `warning`-severity flag gate and
`is_verified` not false apply to every mode *except* where noted below.

### Turnover mode

While `casual`/`multiday` chase trending pools, `turnover` targets the niche
they never see: **small pools (TVL $10k–$150k) with degen base fees (≥1%)
turning their TVL over fast**. The thesis is fee capture, not price — fee
income is `fee_pct × turnover` and isn't capped by the monitor's trailing
take-profit, so a $50k pool doing 5× volume/TVL at a 2% fee out-earns a
"better" trending pool.

Extra gates on top of the shared set: TVL ≤ $150k · pool base fee ≥ 1% ·
volume/TVL ≥ 3 per 30m window · ≥ 20 swaps and ≥ 15 unique traders in-window
(wash-trade guard — this is what lets the organic floor relax to 50) · fee/TVL
≥ 0.15% per 30m (~7.2%/day pace). Discovery queries `category=all` sorted by
`fee:desc` instead of trending.

**Enable it** in the daemon's `.env` (off by default):

```bash
ENABLE_TURNOVER=true
```

then restart `./azimuth`. Signals arrive with `"mode": "turnover"`; the agent
prompt and `dlmm_pipeline.py --mode turnover` already handle the mode end to
end (2 position slots, tight-range `custom_ratio_spot` preferred).

### Pulse mode

`pulse` is a second screen. It sits on the **same**
TVL/mcap/holder band as `turnover` ($10k–$150k TVL, $150k–$10M mcap, ≥500
holders, bin step 80–125, organic ≥60), and the point is not the band — it is
the **window**. `turnover` queries `category=all` on a 30m timeframe sorted by
`fee:desc`; `pulse` queries `category=trending` on a **5m** timeframe. The
same universe sampled two ways yields largely disjoint pools, which is the
whole reason to run both: entries become the union of the screens.

What it drops relative to `turnover`: no base-fee, volume/TVL, swap-count or
unique-trader gate (it takes trending pools, not only high-fee oscillators);
no fee/TVL or fees/day floor; no volatility ceiling; no yield-decline gate; no
`warning`-severity gate (critical still hard-rejects). What it adds: fee/active-TVL
≥ `PULSE_MIN_FEE_ACTIVE_TVL` (default 0.025) and window volume ≥ $500. Organic stays at **60**, above turnover's
relaxed 50 — without the swap/trader wash-trade guards, organic score is the
only inorganic-volume defence left in the screen.

The daemon's own momentum / Jupiter-audit / GMGN / PVP gates still apply to
this mode, so it is strictly tighter here than in the bot it came from.

```bash
ENABLE_PULSE=true
```

### Robinhood Chain modes

The second venue (Uniswap v3/v4, chain 4663) has four modes of its own. They
share one `Screen` and every safety gate, but not their discovery source — no
single feed spans all four theses:

| Mode | Toggle | Discovery | Thesis |
|---|---|---|---|
| `fresh` | `ROBINHOOD_ENABLED` | GeckoTerminal `new_pools` | brand-new pools; a launch feed, so a pool scrolls off within minutes |
| `mature` | `ROBINHOOD_MATURE` | Uniswap interface GraphQL gateway (keyless) | 24h+ pools still printing an outsized fee/TVL pace — the gateway indexes nothing younger than a day |
| `ladder` | `ROBINHOOD_LADDER` | gateway ∪ cached GeckoTerminal trending page | `weth_ladder`: a one-sided **WETH** bid wall under an established pool |
| `usdg-ladder` | `ROBINHOOD_STOCK_LADDER` | gateway | `usdg_ladder`: the same wall under **USDG-quoted tokenized equities** |

Each mode is quote-pinned, so a batch never mixes WETH- and USDG-quoted pools:
a ladder's rungs and its sizing must be denominated in the same asset. **USDG is
6 decimals, WETH is 18** — every amount in the executors goes through a
quote-aware parse/format, never `parseEther`.

#### The ladder shape

Both ladder modes mint the same thing: N contiguous rungs of the **quote asset
only**, stacked on the bid side below spot, sized on a linear ramp so the rung
nearest spot is smallest, minted atomically — one `multicall` on v3, one
`modifyLiquidities` unlock on v4.

Two consequences worth understanding before enabling either:

- **It never buys the token.** That is the entire edge — the failure mode of a
  two-sided range is holding a bag after a collapse. So its exits are *re-pins*
  (the wall is stale, a rung filled, or the wall has gone fee-dead), not
  stop-loss/take-profit, and a rung sitting **out of range is by design** — the
  fee-dead OOR timeout that governs other strategies must never apply to it.
- **Rung width quantizes to the pool's tick spacing**, which differs per fee
  tier (0.05% → 10, 0.3% → 60, 1% → 200). The requested width rounds to whole
  spacings, so a 240-tick request stays 240 at spacings 10 and 60 but collapses
  to a single 200-tick spacing on the 1% tier. **Covered drop per rung is
  therefore per-tier**, and the executor's ladder log line — not the env var —
  is the honest source for how wide a wall actually is.

The equity universe in particular is not one fee tier: an underlying frequently
lists at two or three of them simultaneously, so `ROBINHOOD_MAX_PER_TOKEN`
(default 1) caps how many of the `ROBINHOOD_MAX_OPEN_POSITIONS` slots a single
underlying may hold. Without it one token takes the whole book — three walls
under one price, which all fill together.

Both feeds are also rate-limited in one place. GeckoTerminal's public tier allows
~30 requests/minute per IP, and a 429 on the enrich call costs a mode its entire
cycle, so every GT request in the package passes a shared gate that spaces
requests, backs off hard on a 429, and caches the per-candidate candle reads the
entry-timing gate would otherwise repeat every cycle.

Geometry (rung count, per-quote width, dust floor, size ramp, band layout) lives
in one shared module, `assets/skill/scripts/uni_ladder.js`, required by both the
v3 and v4 executors and mirrored by the exit monitor's stale-rung rule — those
numbers describe the thesis, not the protocol, so change them there and never in
one executor.

See [`docs/SIGNAL_SCHEMA.md`](docs/SIGNAL_SCHEMA.md) for the exact webhook payload,
and [`docs/ROBINHOOD_CHAIN_PLAN.md`](docs/ROBINHOOD_CHAIN_PLAN.md) for this venue's
full plan and phase status.

## Configuration

### Two `.env` files, two readers

This trips up most first-time setups. There are **two** env files and they are
not interchangeable:

| | `<repo>/.env` | `<profile>/.env` |
|---|---|---|
| read by | the Go daemon, via systemd `EnvironmentFile=` | the Python/Node executors + exit monitors |
| holds | *what to screen, which venues, how to dispatch* | **every secret** — wallet keys, RPC URLs, alert targets |
| wallet keys | none, ever | `SOLANA_PRIVATE_KEY`, `EVM_PRIVATE_KEY` |

`install.sh` never writes either one — you create both. The daemon's unit uses
the repo file as its `EnvironmentFile`, so **the service cannot start until
`<repo>/.env` exists**.

> ⚠️ Duplicate keys silently win from the bottom. systemd's `EnvironmentFile`
> applies the *last* assignment, so a stray second `FOO=false` further down the
> file makes edits to the first one look like they do nothing. Check with:
> `grep -oE '^[A-Z_0-9]+=' .env | sort | uniq -d`

### Enabling a venue

Each venue is gated **twice**, on purpose — screening and spending are separate
switches, so you can watch a venue produce signals for days before it can touch
funds:

| | Solana (Meteora DLMM) | Robinhood Chain (Uniswap v3/v4) |
|---|---|---|
| screen + signal | `ENABLE_CASUAL` / `ENABLE_MULTIDAY` / `ENABLE_TURNOVER` / `ENABLE_PULSE` | `ROBINHOOD_ENABLED` (fresh) / `ROBINHOOD_MATURE` / `ROBINHOOD_LADDER` / `ROBINHOOD_STOCK_LADDER` — independent, any subset |
| actually trade | `DEPLOY_CMD=` → `dlmm_pipeline.py` (omit for webhook mode) | `ROBINHOOD_DEPLOY_ENABLED=true`, plus the mode allowlist `ROBINHOOD_DEPLOY_MODES` |
| secrets in `<profile>/.env` | `SOLANA_PUBLIC_KEY`, `SOLANA_PRIVATE_KEY` (base58), `SOLANA_RPC_URLS` (comma-separated, failover in order) | `EVM_PRIVATE_KEY`, `ROBINHOOD_RPC_URL` |
| executors | — | `ROBINHOOD_EXECUTOR_CMD` (v3), `ROBINHOOD_V4_EXECUTOR_CMD` (v4) |
| sizing | set in `SOUL.md` / the pipeline | `ROBINHOOD_DEPLOY_PCT`, `..._FLOOR_WETH`, `..._CEIL_WETH`, `..._RESERVE_WETH`, `..._MIN_GAS_ETH` (+ `_USDG` variants) |
| exit monitor | `azimuth-sol-monitor.service` (enabled by `install.sh`) | `azimuth-rh-monitor.service` — **ships disabled** |

For **AI-first Solana entry**, configure `AI_HEALTH_CMD` alongside `DEPLOY_CMD`
and the Hermes webhook (see `.env.example`). A successful inference probe sends
the batch to Hermes; a failed probe chooses deterministic entry before dispatch.
The short probe accepts generated content or reasoning as inference availability;
completed AI picks and tool execution require separate evidence.
There is no fallback after an accepted or ambiguous webhook, or after an AI
rejection, because a late agent turn could otherwise execute a second entry.

> ⚠️ Enabling `ROBINHOOD_DEPLOY_ENABLED` without also enabling
> `azimuth-rh-monitor.service` gives you positions with **no automated exits** —
> no stop-loss, no take-profit, no out-of-range close:
> `systemctl --user enable --now azimuth-rh-monitor`

Set `DRY_RUN=1` in `<profile>/.env` to exercise the whole path without
spending. Dry runs read your **real** wallet balance — it is a read-only RPC
call that spends nothing — so a soak reports the ticket sizes a live run would
actually deploy. Only the offline fallback (RPC unreachable) substitutes a
synthetic balance.

### Daemon variables

All daemon config is via environment (see `.env.example`):

| Variable | Purpose |
|---|---|
| `METEORA_DISCOVER_URL` | Base pool-discovery endpoint |
| `POLL_INTERVAL` | How often to poll each enabled timeframe |
| `HERMES_WEBHOOK_URL` / `HERMES_WEBHOOK_SECRET` | Where signals go, HMAC secret |
| `REDIS_ADDR` / `REDIS_SEEN_KEY` / `SEEN_TTL` | Dedup store (empty `REDIS_ADDR` = in-memory) |
| `ENABLE_CASUAL` / `ENABLE_MULTIDAY` / `ENABLE_TURNOVER` / `ENABLE_PULSE` | Toggle each Solana screening mode (`turnover` and `pulse` off by default) |
| `ROBINHOOD_ENABLED` / `ROBINHOOD_MATURE` / `ROBINHOOD_LADDER` / `ROBINHOOD_STOCK_LADDER` | Toggle each Robinhood Chain mode (all off by default; independent of each other) |
| `ROBINHOOD_DEPLOY_ENABLED` / `ROBINHOOD_DEPLOY_MODES` | Let this venue spend funds, and which modes may (others still screen + journal) |
| `ROBINHOOD_MAX_OPEN_POSITIONS` | Position cap for the venue, counted in ladders (funded pools) across all modes |
| `ROBINHOOD_MAX_PER_TOKEN` | How many of those slots one underlying may hold (default 1, 0 disables) |
| `ENABLE_MOMENTUM_GATE` | DexScreener downtrend filter (fails open) |
| `ENABLE_AUDIT_GATE` | Jupiter token-audit gate: rejects >30% bot holders (pulse: above `PULSE_MAX_BOT_HOLDERS_PCT`), ships bot % + global fees in the signal (fails open) |
| `PULSE_MAX_ENTRY_H24_DROP_PCT` | Pulse 24h downtrend bar applied by the pipeline (default -50; other modes keep -25, h6 unchanged; invalid or outside (-100, 0) keeps -50). Kill rule: `dlmm_stats.py --h24` |
| `PULSE_MAX_BOT_HOLDERS_PCT` | Pulse bot-holder bar for the audit gate and the pipeline's bots penalty (default 25; invalid or outside (0, 100] keeps 25). `dlmm_stats.py --bot-band` reports the 25-30 band against its kill rule |
| `PULSE_MIN_FEE_ACTIVE_TVL` | Pulse 5m fee/active-TVL bar for the screen and the discovery prefilter (default 0.025; malformed or outside (0, 1] falls back to 0.05). `dlmm_stats.py --fee-gate` judges the entries below the old 0.05 bar against its kill rule |
| `ENABLE_PVP_CHECK` | same-symbol rival detection: flags candidates contested by an established token with its own live DLMM pool — advisory `is_pvp` + rival stats, never rejects (fails open) |
| `LONE_MIN_SCORE` | Conviction floor for single-candidate batches (degen score 0–100, default 50, 0 disables) |

## Operator tooling

Everything below is optional and off by default. `install.sh` renders every
optional unit into `<profile>/systemd/` on each run; a `--with-*` flag also
installs the named units into `~/.config/systemd/user/` and enables them.

### Units

| unit | family | what it runs | writes | default | install flag |
|---|---|---|---|---|---|
| `azimuth` | core | the Go discovery daemon | dedup set (Redis or memory); trades only through `DEPLOY_CMD` | on (once `<repo>/.env` exists) | none |
| `azimuth-sol-monitor` | core | 20s Solana exit loop (`dlmm_monitor_loop.sh`) | **signs**: closes, swaps, re-centers | on | none |
| `azimuth-rh-monitor` | core | Robinhood Chain exit loop (`uni_monitor_loop.sh`) | **signs** once enabled | installed, off | none (enable by hand) |
| `azimuth-dashboard` | operator | local dashboard on `127.0.0.1:8787` | its own state in `~/.local/state/azimuth` | off | `--with-dashboard` |
| `azimuth-alerts.timer` | operator | `azimuth-dashboard alerts` every 10 min | dedup state file; sends a message only with `-send-cmd` | off | `--with-alerts` |
| `azimuth-sol-markers.timer` | operator | `dlmm_executor.js reconcile-stale-markers --execute` every 6h | moves settled marker files to `memories/archive/markers/`; RPC reads only | off | `--with-ops` |
| `azimuth-sol-retention.timer` | operator | `dlmm_retention.py --keep-days 14 --apply` daily | gzips research rows older than 14 days into `memories/archive/` | off | `--with-ops` (dry run shown first) |
| `azimuth-sol-rent.timer` | operator | `dlmm_executor.js reclaim-empty-accounts --execute --batch` every 30 min | **signs and sends** account-close transactions | off | `--with-rent-reclaim-signs-tx` |
| `azimuth-sol-accounting.timer` | research | `dlmm_executor.js accounting` every 5 min | transaction/NAV journals in `memories/`, syncs pool memory; RPC reads only | off | `--with-research` |
| `azimuth-sol-shadow.timer` | research | `dlmm_shadow.py` every 5 min | rejected-candidate outcomes and bin samples in `memories/` | off | `--with-research` |
| `azimuth-sol-candidate-paper.timer` | research | `dlmm_candidate_paper.py` every minute | paper entries under `~/.local/state/azimuth/optimization/` | off | `--with-research` |
| `azimuth-sol-net-experiment.timer` | research | `dlmm_net_experiment.py dry-tick` every minute | dry-run exit samples under `~/.local/state/azimuth/optimization/` | off | `--with-research` |
| `azimuth-sol-price-path.timer` | research | `dlmm_price_path.py` every minute | candidate price paths in `memories/` | off | `--with-research` |
| `azimuth-sol-net-research@.timer` | research | `dlmm_net_experiment.py dry-tick` per named instance | `~/.local/state/azimuth/optimization/<name>/` | off | copied by `--with-research`, enable `@<name>` by hand |
| `azimuth-grad-paper` | research | `grad_paper.py`, long-running: graduation paper-trader polling public GeckoTerminal/Jupiter | paper trades in `memories/grad_paper/`; no wallet, no tx | off | `--with-paper` |
| `azimuth-lp-paper` | research | `lp_majors_paper.py`, long-running: modelled two-sided DLMM positions in fixed majors/tokenized-stock pools from the public Meteora datapi, with bin liquidity from a keyless public RPC | hourly paper rows in `memories/lp_majors_paper/`; no wallet, no tx | off | `--with-lp-paper` |
| `azimuth-risk-guard.timer` | safety | `dlmm_risk_guard.py` every 10 min: flow-adjusted wallet equity from `dlmm_nav.jsonl` against its high-water mark | `~/.local/state/azimuth/risk_{hwm,pause,status}.json` + `risk_guard.jsonl`; at a `RISK_MAX_DRAWDOWN` (default 0.30) drawdown, or 12h without an acceptable NAV row, the executor refuses new entries (exits keep running) until `--resume --note` | off | `--with-risk-guard` (run `--init-hwm current` first) |

Only the rent timer sends transactions, so it has its own flag. `--with-ops`
installs its files but does not enable it.

### Dashboard

<table>
  <tr>
    <td width="50%"><img src="docs/assets/dashboard/capital.png" alt="Capital page: wallet cash, balance history, daily deltas and a monthly P&amp;L calendar"><br><sub><b>capital</b>: balance history, daily deltas, P&amp;L calendar</sub></td>
    <td width="50%"><img src="docs/assets/dashboard/ops.png" alt="Ops page: alerts, entry funnel with reject reasons per gate, and host and service health"><br><sub><b>ops</b>: alerts, entry funnel by gate, service health</sub></td>
  </tr>
  <tr>
    <td colspan="2"><img src="docs/assets/dashboard/journal.png" alt="Journal page: every candidate, AI decision, gate, deploy, exit and swap with explicit identifiers and Solscan links"><br><sub><b>journal</b>: candidate → AI → gate → deploy → exit → swap, each row tied to explicit on-chain identifiers</sub></td>
  </tr>
</table>

<sub>Screenshots use sample data: addresses and signatures are randomized and SOL amounts are rescaled.</sub>

`azimuth-dashboard` serves overview, capital, live and ops pages on
`127.0.0.1:8787` (loopback only; forward it over SSH for remote use). The
pages show wallet and realized SOL, open positions, recent closes, the entry
funnel, service health and the current alerts, all read from the profile's
journals. It serves no data until `DASHBOARD_PASSWORD_HASH` is set, which goes
in a separate environment file through a unit drop-in
([password setup](docs/DASHBOARD_DEPLOY.md#password-hash)). The stock unit reads
`~/.hermes/profiles/dlmm`; for another profile `--with-dashboard` writes the
`profile.conf` drop-in described in [docs/DASHBOARD.md](docs/DASHBOARD.md).

The same binary prints a short text status without the web server:

```bash
azimuth-dashboard brief --profile ~/.hermes/profiles/<your-profile>
```

Details: [docs/DASHBOARD.md](docs/DASHBOARD.md). Updating a running dashboard:
[docs/DASHBOARD_DEPLOY.md](docs/DASHBOARD_DEPLOY.md).

### Alerts

`azimuth-alerts.timer` runs `azimuth-dashboard alerts` every 10 minutes and
reports each new or cleared red flag once (at most once per alert per 6h):
service health (core units, disk, memory, a stale monitor tick), stale
executor markers, no deploy in 12h, and realized-SOL losses. The loss rules read realized SOL, never the journal's mark:

| variable | default | fires when |
|---|---|---|
| `ALERT_SINGLE_LOSS_SOL` | 0.05 | one close in the last 24h realized at or below `-value` |
| `ALERT_DAY_LOSS_SOL` | 0.08 | realized sum over the rolling 24h at or below `-value` |
| `ALERT_WEEK_LOSS_SOL` | 0.15 | realized sum over the rolling 7d at or below `-value` |

The alerts process reads these from its own environment, so set them with an
`Environment=` line in a drop-in (`systemctl --user edit azimuth-alerts.service`).
Without `-send-cmd` the messages only go to the unit's journal; to deliver them
over Telegram, restate `ExecStart` in the same drop-in with
`-send-cmd "%h/.local/bin/hermes -p <profile> send -t telegram"` (the unit header has the
exact lines). Alerts never trade or stop anything.

### Rent reclaim, markers, retention

- **Rent reclaim** (`azimuth-sol-rent`) closes empty token accounts the wallet
  owns and recovers their rent. It signs and sends transactions, which is why
  it needs `--with-rent-reclaim-signs-tx`.
- **Markers** (`azimuth-sol-markers`) archives executor markers (pending swap,
  deploy, close and rent records) whose blockhash has expired and whose
  outcome is final. Anything still ambiguous stays put. No transactions.
- **Retention** (`azimuth-sol-retention`) moves research journal rows older
  than 14 days into gzip archives under `memories/archive/`; readers include
  the archives. `install.sh --with-ops` prints a dry run first.

See [docs/OBSERVE_BUNDLE_DEPLOY.md](docs/OBSERVE_BUNDLE_DEPLOY.md) for the gated
rollout of the observe bundle on a production checkout.

## Repo layout

```
main.go                     daemon entrypoint
internal/config             env config
internal/meteora            discovery client, screening gates, momentum
internal/scanner            poll ▸ screen ▸ dedup ▸ forward loop
internal/webhook            HMAC-signed forwarder
internal/store              seen-pool dedup (Redis or in-memory)
assets/skill                solana-dlmm skill (pipeline/monitor/executor) + safety scripts
assets/hermes               dlmm-signal webhook subscription + SOUL.md/cron templates
docs/SIGNAL_SCHEMA.md       webhook contract
install.sh                  wires assets into a Hermes profile + builds daemon
```

`install.sh` symlinks `assets/skill/scripts/` and the DLMM-relevant
`solana-web3` scripts into your profile instead of copying them — edits in
this repo take effect in every installed profile immediately, no reinstall
needed.

### Performance scoreboard

```bash
python3 <profile>/skills/solana-dlmm/scripts/dlmm_stats.py [--hours 24] [--send]
```

Deterministic phone card (closes with W/L and win rate, reconciled LP PnL,
wallet-cash PnL with how many closes were measured, fees earned, avg hold, open
positions, and an optional total-assets-vs-baseline row) built from the close
journal, the reconciled flows, the NAV journal and Redis — no LLM. Research
detail lives in its `--flag` reports. The
monitor loop auto-sends it daily at `DLMM_STATS_HOUR` (default 09) in `DLMM_TZ` via `hermes send` when
`DLMM_ALERT_TARGET` is set.

## Example output

The agent reports each deploy decision as a card like this (illustrative values;
the live card carries only measured ones — the prompt never lets it fabricate a
size/entry/TX):

```
🤖 AI Pick — multiday · 14:32 UTC

Candidates screened: 5
Chose: world-SOL over 4 others — highest organic score, healthiest fee/TVL
Strategy: custom_ratio_spot — meme-pool volatility, symmetric range fits

`<POOL>`

| Metric | Value |
|---|---|
| Token | world |
| Decision | ✅ DEPLOYED (multiday) pos <POSITION> |
| Size | <SIZE> SOL |
| Range | 62↓ 62↑ bins |
| Fee/TVL | 10.8%/d |
| Score | 290.7 |
```

## Project Status

**Beta.** The entry-signal daemon (this repo) and the Solana screening gates are
stable and running against real capital. Go tests cover the screening,
deploy-pick and indicator logic (`go test ./internal/...`, with `go vet ./...`
the other bar), but there is no CI and coverage is not uniform across packages.
The Robinhood Chain venue is newer than the Solana one and its ladder exits are
still being validated against live fills — if that's a blocker for your use case,
treat this as a reference implementation to adapt rather than a drop-in
production dependency.

## Contributing

Issues and PRs welcome — see [`CONTRIBUTING.md`](CONTRIBUTING.md) for dev
setup, commit conventions, and the versioning policy. Keep changes scoped:
this is a small, single-purpose daemon by design. If you're proposing a new
screening gate or threshold change, explain the reasoning (what failure mode
it prevents) in the PR description.

See [`CHANGELOG.md`](CHANGELOG.md) for release history. This project follows
[Semantic Versioning](https://semver.org/); the current version is reported
by `./azimuth -version`.

## Security

- Wallet keys never live in this repo. The skill reads `SOLANA_PUBLIC_KEY` /
  `SOLANA_PRIVATE_KEY` from your profile `.env` at runtime.
- Same for RPC endpoints: set `SOLANA_RPC_URLS` (comma-separated, tried in order
  with failover) in your profile `.env`. Never hardcode provider keys (Helius,
  QuickNode, etc.) into the scripts — this repo is public.
- The webhook is HMAC-SHA256 signed; keep `HERMES_WEBHOOK_SECRET` secret and
  matched on both sides.
- Found a vulnerability? Please open a private security advisory on GitHub
  rather than a public issue.

## Disclaimer

**DYOR. NFA (Not Financial Advice).** This software trades real funds
autonomously on Solana. Meme-pool liquidity provision carries real, frequent
risk of loss (impermanent loss, rug pulls, thin-liquidity exits). Nothing
here is a guarantee of profit. Start with a small, disposable budget, read
the screening gates and exit rules before trusting it with real capital, and
never deploy more than you can afford to lose. No warranty, express or
implied — see [LICENSE](LICENSE).
