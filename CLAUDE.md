# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A standalone Go daemon (`azimuth`) that polls Meteora's public DLMM pool-discovery
API, screens pools through quality gates, dedups, and hands each poll cycle's
*batch* of newly-qualifying pools to one of two sinks:

- **Webhook mode** (default): one HMAC-signed webhook per batch to a Hermes
  agent (logic in `assets/hermes/`), which ranks the batch, picks one pool +
  strategy, and deploys via the skill in `assets/skill/`.
- **Direct-deploy mode** (`DEPLOY_CMD` set): the daemon runs
  `dlmm_pipeline.py --from-batch` itself — the pipeline re-ranks the batch
  deterministically (same heuristics the agent prompt encoded) and deploys the
  strongest survivor in seconds instead of an LLM agent turn.
- **AI-first mode** (`DEPLOY_CMD` + `AI_HEALTH_CMD` + webhook): probe the
  subscription/profile model before dispatch. A successful probe sends to
  Hermes; an unavailable model selects deterministic entry for that batch.

This daemon owns **entry signals only** — exits are the `dlmm_monitor.py`
cron's job.

**Where the LLM sits.** The Hermes `dlmm-signal` subscription owns entry only
in webhook-only and AI-first installations. `DEPLOY_CMD` without `AI_HEALTH_CMD`
keeps deterministic-only routing. `dlmm_ai_health.py` uses Hermes' own provider
resolver and the subscription/profile model (currently required to match).
The probe is a bounded read-only inference request, not a trade or a completed
pick acknowledgement. Since 2026-12-02 it first reads the route's OUTCOMES
(`dlmm_ai_turns.py`): every agent pipeline call journals its outcome to
`memories/dlmm_ai_turns.jsonl`, joined with the report guard's turn rows. When
>= 30% of >= 10 agent turns in 6h faulted (parse/missing-field/not-delivered
aborts, runs over 300s, turns with no pipeline call) it exits 17 and the daemon
routes `deterministic_fallback reason=ai_route_faulty` for 2h, before dispatch.
Wallet-level refusals are never AI faults; when they are >= 50% of turns the
route stays healthy and the dashboard raises `entry_starved` (wallet_refusal). A healthy probe cannot guarantee a later agent turn will
succeed. After webhook dispatch there is no timeout-based fallback, including
ambiguous delivery errors; dedup is retained. Explicit AI rejects are respected.
Post-acceptance fallback would require durable ownership/cancellation of the
agent turn before another executor could safely take over.
Neither path trusts a deploy claim blind anymore: `dlmm_pipeline.py` now
confirms the position exists on-chain (`dlmm_executor.js pnl`, 3 retries)
before printing `🚀 DEPLOYED`, flagging `⚠️ UNVERIFIED` rather than blocking
on a transient indexer-lag false negative — the anti-fabrication guard the
2026-07-06 incident (fabricated deploy reports) made a precondition for
touching entry again.

In exit the LLM has two powers, both flag-only — it never executes a trade
itself, only ever writes a decision the deterministic 20s loop then acts on.
The `sol_dlmm_ai_exit_review` cron (5m) may DEFER a non-emergency close by
10-20 minutes via `dlmm_monitor.py --override-hold`. A second, narrower cron,
`sol_dlmm_ai_close_review` (5m, ships `enabled: false`), may propose an EARLY
close — before the low-yield/OOR-timeout rule would fire on its own — via
`dlmm_monitor.py --override-close`, on the `oor`/`low-yield` bands only; the
existing HEALTH GUARD still refuses a genuinely healthy position regardless
of what the LLM asks, and the cron's prompt is never allowed to pass
`--force`. The rules stay authoritative in every case: the emergency SL
floor, rug velocity, thin liquidity and a trailing drop >= 3% all bypass a
hold in code, and so does every exit of a pulse position on the P1 exit profile. Every hold is journaled (`<profile>/memories/ai_holds.jsonl`)
and counted onto the eventual close record as `ai_holds`; an early close is
journaled like any other close, distinguished by its `reason` prefix
(`AI early-close:`) rather than a new field, so held/unheld and
AI-closed/rule-closed closes stay comparable.

Its third role writes no state at all: the `sol_dlmm_daily_proposal` cron
(21:00 in the Hermes profile time zone) reads a precomputed evidence brief
(`assets/hermes/scripts/sol_dlmm_proposal_brief.py`) and **proposes** threshold
changes to the operator over Telegram. It is declared with **no toolsets** —
withholding `terminal` is what makes "propose, never apply" structural instead
of a sentence in a prompt, and it also stops the agent re-reading the journal,
which is what keeps it citing the brief rather than inventing figures. The
brief does every calculation itself and marks thin samples, unmeasurable
sections and a below-noise-floor lift as explicitly *not* evidence; proposing
nothing is the expected output most days.

## Build / run

```bash
go build -o azimuth .              # build the daemon
./azimuth setup [--dry-run]    # guided config (internal/setup engine); DRY_RUN stays on
./azimuth doctor               # read-only diagnostics (--quiet, --ids, --plain for grep, --json)
go vet ./...                   # vet
set -a && . ./.env && set +a   # load env (fish: use bass or `env` prefix)
./azimuth                          # run (reads config from environment)
./install.sh ~/.hermes/profiles/dlmm   # wire assets into a Hermes profile + build
```

Go tests exist for `internal/deploy` and `internal/robinhood`
(`go test ./internal/...`); there is no Makefile. All config is environment-driven (`internal/config`,
defaults in `.env.example`); nothing is hardcoded except the screening
thresholds.

Run `git config core.hooksPath .githooks` once per clone — wires up the
`commit-msg` hook that enforces Conventional Commits subjects and a bulleted,
<=100-char-per-line body. `core.hooksPath` is a local git config setting, not
tracked by git, so every clone/worktree needs it set once.

## Runtime services + logs

In production nothing runs in a terminal — everything is a **user** systemd unit
(`systemctl --user`, *not* system-level; `sudo systemctl` will report "unit not
found"). `loginctl enable-linger $USER` is what keeps them alive across logout.

| unit | what it is | installed by |
|---|---|---|
| `azimuth` | the `azimuth` daemon in this repo (entry signals) | `install.sh` ← `assets/systemd/azimuth.service` |
| `azimuth-sol-monitor` | 20s Solana exit loop (`dlmm_monitor_loop.sh`) — the real safety net | `install.sh` ← `assets/systemd/azimuth-sol-monitor.service` |
| `azimuth-rh-monitor` | Robinhood Chain exit loop (`uni_monitor_loop.sh`); installed disabled | `install.sh` ← `assets/systemd/azimuth-rh-monitor.service` |
| `azimuth-dashboard` | local read-only dashboard, `127.0.0.1:8787` (`cmd/dashboard`) | `install.sh --with-dashboard` (opt-in) |
| `azimuth-alerts` (.timer) | `azimuth-dashboard alerts` every 10m; sends only with `-send-cmd` | `install.sh --with-alerts` (opt-in) |
| `azimuth-sol-markers` (.timer) | archives settled executor markers every 6h; no tx | `install.sh --with-ops` (opt-in) |
| `azimuth-sol-retention` (.timer) | gzips research rows older than 14d daily (`--apply`) | `install.sh --with-ops` (opt-in, dry run first) |
| `azimuth-sol-rent` (.timer) | reclaims empty token-account rent every 30m — **signs tx** | `install.sh --with-rent-reclaim-signs-tx` only |
| `azimuth-sol-{accounting,shadow,candidate-paper,net-experiment,price-path}` (.timer) | research observers; read-only RPC/quotes, local journals only | `install.sh --with-research` (opt-in) |
| `azimuth-sol-net-research@<name>` (.timer) | frozen paired net research instance | copied by `--with-research`; enable by hand |
| `azimuth-rh-nav` (.timer) | Robinhood wallet snapshot every 10m (`uni_nav.py` → `memories/uni_nav.jsonl`): public RPC balance reads of the PUBLIC address, no key, no tx | `install.sh --with-rh-nav` (opt-in) |
| `azimuth-risk-guard` (.timer) | wallet drawdown guard every 10m (`dlmm_risk_guard.py`): flow-adjusted equity from `dlmm_nav.jsonl` vs its high-water mark; at `RISK_MAX_DRAWDOWN` (default 30%) or 12h blind it writes `~/.local/state/azimuth/risk_pause.json`, which `deployPosition` honours (new mints only, exits never). No key, no tx. `--init-hwm` once before enabling; `--resume --note` by hand only | `install.sh --with-risk-guard` (opt-in) |
| `azimuth-grad-paper` | graduation paper-trader (S1): public GT/Jupiter reads, `memories/grad_paper/` only, no tx | `install.sh --with-paper` (opt-in) |
| `azimuth-lp-paper` | LP majors paper-trader: modelled two-sided DLMM positions in fixed pools, public Meteora datapi + keyless public RPC bin reads, `memories/lp_majors_paper/` only, no tx | `install.sh --with-lp-paper` (opt-in) |
| `hermes-gateway-<profile>` | Hermes gateway that receives the webhook, and ticks the profile's cron jobs | Hermes, not this repo |

Every repo unit lives in `assets/systemd/`. Without flags `install.sh` enables
only the first two (the daemon once `<repo>/.env` exists); every `--with-*`
flag is opt-in. Units not listed here are **not** this repo's, and `install.sh`
must never write them.

**Graduation paper-trader** (`assets/skill/scripts/grad_paper.py`, experiment
S1) is the one long-running research loop. It polls GeckoTerminal `new_pools`
every 60s, keeps graduations (dex in pumpswap / meteora-damm(-v2) /
raydium(-cp/-cpmm), SOL quote, reserve >= $5k, sighted within 10m), reads 1m
candles until T0+3m+24h and closes one PAPER trade per pool (entry first candle
>= T0+3m, 25% trail, -30% stop, 24h, 8% round trip) in arms `all` and `safety`.
It shares the host's keyless GT budget with every other GT caller, so it is
paced at 8 req/min with a 429 cooldown — raise `--gt-rpm` only knowing that.
With those parameters the trail always sits above the -30% floor (first
drawdown exits at -25%); the rule is kept literal because it was
pre-registered. `--report` prints the S1 verdict (mint-clustered bootstrap).

**LP majors paper-trader** (`assets/skill/scripts/lp_majors_paper.py`, pools in
`lp_majors_pools.json`) models two-sided DLMM `spot` positions (+-5% and
+-10%, 0.5 SOL notional) in fixed deep pools: arm A majors (SOL-USDC x2,
cbBTC-SOL, SOL/HYPE x2, JUP-SOL), arm B tokenized stocks (NVDAx, SPCX x2,
TTWO), every hour session-tagged open/closed/weekend (NYSE, DST- and
holiday-aware). It is its own sampler on purpose: the candidate-watch path
expires candidates after 30m, caps 30/run and 64 pools, and its native reader
assumes a SOL-quoted memecoin, so reusing it would either starve the shared
observers or reject SOL-USDC. It reads only Meteora's datapi (one snapshot per
pool per 5m, 5m OHLCV + 1h fee history per closed hour), never GT or RPC. Fee
share (rule v2, 2026-11-25) is BIN-LEVEL where possible: once per pool per hour
`dlmm_bin_liquidity.py` reads the bin arrays within +-21% over keyless public
RPC (PDAs derived locally, layout-decoded, no key, no SDK), and each 5m candle
pays us our liquidity over all liquidity in the bins it traded through
(volume-weighted). A failed or >2h-old read falls back to the v1 share (pool
LP fees x in-range share x our value / pool TVL, which cannot tell widths
apart); each row says which in `fee_basis` and journals both figures. Re-center = 2 x tx per 70-bin chunk + half-notional swap. Gotcha: the
datapi's `volume/history` returns zeros when `start_time` and `end_time` sit in
the same hour, so queries run through the next bucket. `--report` gives net per
SOL-day with clustered CIs and the kill/promote verdicts (14d and 300
position-hours per width before any decision; promote bar = pulse's realized
SOL per deployed SOL-day from the profile journals).

```bash
journalctl --user -u azimuth -f          # live tail
journalctl --user -u azimuth -n 200 --no-pager
journalctl --user -u azimuth -u azimuth-sol-monitor -f   # both
journalctl --user -u azimuth --no-pager | grep -E 'DEPLOYED|DRY RUN|REJECT'
systemctl --user status  azimuth
systemctl --user restart azimuth          # after `go build`
```

A unit can be `active` while `is-enabled` says `disabled` — it is running now
but will not come back after a reboot. Check both before assuming a box is
self-healing; `systemctl --user enable <unit>` fixes it.

## Architecture

Pipeline is a single loop in `internal/scanner`: `poll ▸ screen ▸ dedup ▸ forward`,
one pass per enabled mode per `POLL_INTERVAL`.
Pulse rejects also feed a logging-only **supply shadow** (`supply_shadow.go`):
a pool that failed ONLY the 5m fee/active-TVL gate (`meteora.NearMissFee`,
which re-runs `Screen` with that gate off) at a ratio >=
`PULSE_NEARMISS_FEE_FLOOR` (default 0.0125) gets one row per pool per `PULSE_SEEN_TTL` in
`SUPPLY_SHADOW_PATH` (empty = off). It never touches dedup or dispatch; it
exists to measure whether lowering that bar adds good supply before any gate
changes. The API applies `filter_by` before paging, so with the shadow on the
pulse query pushes the near-miss floor instead of the bar
(`ModeParams.PrefilterFeeActiveTVL`, query-only — `Screen` keeps the bar);
without that the shadow was blind (0 rows, 2026-11-16). The bar itself is
`PULSE_MIN_FEE_ACTIVE_TVL` (default 0.025 since 2026-11-30, was 0.05; malformed
or outside (0, 1] falls back to 0.05): the shadow showed the [0.025, 0.05) band
modelling no worse than passers. Entries below 0.05 carry
`signal.fee_gate.below_old_bar`; `dlmm_stats.py --fee-gate` holds the kill rule. A FULL widened page
(`DiscoverPageSize`) may have sorted strict passers out, so the strict query
runs too and its page is what gets screened (`scanner.fetchPools`).
A second logging-only journal, the **re-entry shadow**
(`memories/dlmm_reentry_shadow.jsonl`), measures fast re-entry after a NON-loss
pulse exit. It has three writers, and none of them changes a decision:
`dlmm_monitor.py` writes `kind:"close"` rows after the cooldown is set (pump
above range, upside OOR, trailing, fast-out in profit; `REENTRY_SHADOW=0`
disables it); the daemon writes `kind:"blocked"` rows when a pulse pool passed
`Screen` and only the cooldown stopped it (`reentry_shadow.go`,
`REENTRY_SHADOW_PATH`); and `dlmm_pipeline.py` writes `blocked` rows for an
m5-dump reject within 60m of a close (`dlmm_reentry_shadow.py`), because pulse
skips the daemon's momentum gate and that check only runs in the pipeline.
A third, the **smart-inflow shadow** (`smart_inflow_shadow.go`,
`SMART_INFLOW_SHADOW_PATH`, paper experiment S2), remembers each pool's last
GMGN `gmgn_smart_wallets` / `gmgn_kol_wallets` reading in memory and journals
one row (<= 1 per pool per 30m) to `memories/dlmm_smart_inflow_shadow.jsonl`
when smart rose by >= 2 or KOL by >= 1 since that reading. GMGN is only read
for pools that passed Screen and dedup, so consecutive readings are one
re-offer (~`PULSE_SEEN_TTL`) apart, and a baseline older than 6h is dropped.
Each row also appends a `source:"smart_inflow_shadow"` row to the candidate
watch journal, which buys only the price-path sampler's 30m window, not the
24h paper horizon. Unknown counts are never an event.
Its evaluator is offline, `assets/skill/scripts/s2_eval.py`: it pulls GeckoTerminal
5m OHLCV per pool-UTC-day (<= 6 req/min, cached under `memories/s2_ohlcv/`,
a finished day fetched once), applies the pre-registered rule (enter at the row,
trail 25%, stop -25%, 24h, 2% cost, `grad_paper.simulate`) to the inflow rows and
to same-period pulse screen passes from the watch journal (inflow pool/times
excluded, one per pool per 2h), and prints stats, a pool-clustered CI, the paired
difference and the registry verdict. Guards drop non-SOL quotes, dust entry
prints and UPWARD >10x candles (fake spikes inflate the trail exit); downward
moves are never filtered, because a rug is a real loss. `--report` is cache-only.

- `internal/config` — env → `Config`. Only enable-toggles live here; screening
  thresholds live in `internal/meteora`.
- `internal/meteora`
  - `discover.go` — builds the discovery API query. `buildFilters` pushes mode
    thresholds into the API's `filter_by` param (API-side prefilter), but
    `Screen` re-checks **every** gate locally — the API filter is best-effort.
  - `screen.go` — the gate logic and `ModeParams` (`Casual`, `Multiday`). This
    is a **verbatim port** of the Python `dlmm_pipeline.py` config.
    When changing gates or thresholds, keep them in sync with that upstream, or
    note the divergence — the comments cite where each value came from.
    Two modes are this daemon's own: `Turnover` (30m, `category=all`,
    `sort=fee:desc`) and `Pulse` (5m, `category=trending`). Same TVL/mcap/holder
    band, different discovery window, so they surface largely disjoint pools;
    running both makes entries the **union** of the two screens. Gates only
    some modes want (volatility ceiling, yield-decline, warning severity,
    verified) are zero-disabled `ModeParams` fields, so a new mode that omits
    one silently opts out — set them explicitly.
  - `momentum.go` — best-effort DexScreener downtrend gate (fail-open).
  - `audit.go` — best-effort Jupiter token-audit gate (fail-open): hard-rejects
    >30% bot holders, enriches signals with bot % + global fees paid. Pulse
    has its own bar, `PULSE_MAX_BOT_HOLDERS_PCT` (default 25; invalid or
    outside (0, 100] keeps 25, logged as `scanner: pulse audit bar`). The bar
    rides on each pulse candidate as `pulse_bot_bar_pct`, so the pipeline's
    `bots-15` penalty (20% for every other mode) applies to pulse only above
    the daemon's bar even when the agent runs the pipeline under another env.
    Pulse entries journal `signal.audit.{bot_pct,bot_band,bot_bar_pct}` onto
    the close row (`dlmm_bot_band.py`); `dlmm_stats.py --bot-band --since
    <date>` judges a raised bar's 25-30 band by its kill rule (>= 15 realized
    closes; revert if band realized < 0, the pool-clustered CI upper bound of
    the mean < 0, or any single close below -0.03 SOL).
    Pulse also has its own 24h downtrend bar, `PULSE_MAX_ENTRY_H24_DROP_PCT`
    (default -50, 2026-11-30; invalid or outside (-100, 0) keeps -50). Pulse
    skips `MomentumReject`, so the pipeline applies it
    (`dlmm_downtrend_gate.py`); the daemon only ships it as
    `pulse_h24_bar_pct`. Every other mode keeps -25. An
    entry the old -25 bar would have refused carries
    `signal.downtrend_gate.h24_waived`; `dlmm_stats.py --h24` judges that
    cohort (`dlmm_cohort_report.py`: revert on any close < -0.03 SOL, or after
    >= 15 closes when the mean and its pool-clustered CI upper bound are both
    < 0). Pulse's 6h bar is `PULSE_MAX_ENTRY_H6_DROP_PCT` (2026-12-05), default
    OFF (unset, empty, `off` or 0; a value in (-100, 0) is the bar; anything else
    keeps the old -12 and the daemon logs it); every other mode keeps -12. The
    daemon ships it as `pulse_h6_bar_pct` (0 = off), which wins over the pipeline's
    env, and logs `scanner: pulse h6 bar`. A pulse entry the old -12 bar would have
    refused carries `signal.downtrend_gate.h6_waived` (merged with `h24_waived`
    when both apply); `dlmm_stats.py --h6 [--since]` judges it (the shared rule,
    plus after >= 30 realized closes revert when its worst-5% is > 1.5 pp worse
    than other pulse closes'). Reject rows now carry `h24_pct`/`h6_pct` and the
    bar. Every entry
    also carries a measurement-only `signal.reentry` (hours since the last
    close on the same mint, and whether it was a loss); `--reentry` reports
    re-entries <= 6h after a loss close, the evidence for any longer
    post-loss cooldown.
    Gate relax step 1 (2026-12-04, `dlmm_relaxed_gates.py`) loosens three more
    PIPELINE gates for pulse only: the conviction floor (`PULSE_CONVICTION_FLOOR`,
    default 0, was 30; ranking and the risk-scaled ticket, still anchored at 30,
    are unchanged), the PvP symbol conflict (`PULSE_PVP_REJECT`, default false:
    journaled, not refused) and the h1 momentum bar (`PULSE_MAX_ENTRY_H1_DROP`,
    default off, was -15). The daemon ships all three on each pulse candidate
    (`pulse_conviction_floor`, `pulse_pvp_reject`, `pulse_h1_bar_pct` with 0 =
    off) and logs `scanner: pulse relaxed gates`; a malformed value means the old
    bar. Admitted entries the old rule would have refused carry `signal.relaxed`
    (`conviction_below_old_floor` / `pvp` / `h1`); `dlmm_stats.py --relaxed
    conviction|pvp|h1` judges each cohort (shared rule plus a tail test: after
    >= 30 closes revert when its worst-5% is > 1 pp worse than other's) and
    prints the overlaps. `momentum_m5_dump` (step 2) and `downtrend_h6` are
    unchanged.
    Pulse EXITS run a profile since 2026-12-04 (`dlmm_exit_profile.py`):
    `PULSE_EXIT_PROFILE` = `p1` (default) | `legacy` (anything else). The daemon
    ships it as `pulse_exit_profile` (logs `scanner: pulse exit profile`), the
    pipeline journals it on the entry (`exit_profile`, `signal.exit_profile`), and
    the monitor reads the POSITION's profile, never the env, so flipping the switch
    only changes new entries; a position without one is legacy. P1, on SOL net PnL
    each 20s tick: TP +5%; trailing arms after 2 consecutive ticks >= +1.2% and
    closes on a 0.6 pp drop from the peak; OOR >= 5m on either side; more than 10
    bins past either edge closes at once; price-leg SL -4% (net minus unclaimed
    fees) instead of -8%; 240m cap. P1 drops the low-yield check (and the 60m
    yield idea the replay rejected), the hold canary, peak-giveback, both fast-out
    and both downtrend legs, fee-pace death, the OOR profit lock and recovery
    grace. The emergency SL floor, rug velocity and thin-liquidity rails stay and
    win. Every P1 reason starts `P1 ` and is non-deferrable: no AI hold or exit
    indicator can postpone it, and the exit-review gate never wakes for a p1
    position. Close rows carry `exit_profile`, `peak_pnl`, `trailing_armed`;
    `dlmm_stats.py --exit-profile p1 [--since]` holds the kill rule (revert to
    legacy on any close < -0.03 SOL; after >= 15 realized closes when mean and CI
    upper < 0; after >= 30 when worst-5% is > 1.5 pp worse than the last 30 days of
    legacy pulse closes).
  - `pvp.go` — best-effort same-symbol rival detection (fail-open, advisory):
    flags candidates whose ticker is contested by an established token with
    its own live DLMM pool (`is_pvp` + rival stats); never rejects.
  - `types.go` — JSON structs mirroring the discovery API response exactly.
- `internal/robinhood` — second venue: Uniswap v3 WETH pools on Robinhood Chain
  (chain ID 4663). **Two modes, two discovery sources** — no single feed spans
  both theses, which is why `pollRobinhood` takes an `rhFetcher`:
  - `Fresh` (`discover.go`) — newly-created pools via GeckoTerminal
    `new_pools`. A launch feed: a pool scrolls off it within minutes.
  - `Mature` (`mature.go`, `ROBINHOOD_MATURE`) — established pools (24h+) still
    printing outsized fee/TVL, via Uniswap's keyless interface GraphQL gateway,
    which indexes **nothing younger than a day**. One gateway call + one
    GeckoTerminal `/pools/multi/` enrich call per cycle; the local prefilter is
    what keeps the enrich to a single request. Sets `FeePaceH24` — the fee pace
    comes from realized 24h volume, because extrapolating an h1 window would let
    one busy hour fake a 24× daily rate.

  - `Ladder` (`ROBINHOOD_LADDER`) — the `weth_ladder` thesis: N contiguous
    **one-sided WETH** rungs parked on the bid side, sized on a linear ramp,
    minted atomically — one `NPM.multicall` on v3; on v4 one `modifyLiquidities`
    unlock carrying N `MINT_POSITION` actions and a single `SETTLE_PAIR`, so the
    quote is pulled once instead of N times. It never buys the token, so its exits are
    re-pins (`ladder stale` / `ladder rung filled` / `ladder idle` — the last
    one because the first two are price rules that a frozen market disarms;
    an equity ladder held 5.6h fee-dead overnight before it existed), not
    SL/TP, and a rung is
    out-of-range **by design** — the fee-dead OOR timeout must never apply to
    it. A **fill is a wall event, not a rung event** (2026-08-07): the first
    rung to convert closes every rung of that `ladderId` (`ladder wall
    breached`), because the rest are resting bids under a market that just came
    down through one — six of eleven observed fills were a repeat in a pool
    that had already filled, averaging -11.8% against -6.7% for the first. A
    fill past `UNI_LADDER_FILL_HARD_PCT` skips indicator confirmation, and a
    fill-class close (never `idle`/`stale`, which ARE the re-pin loop) writes a
    Redis re-entry cooldown the daemon reads at deploy time. Discovery is the **union of two feeds** (`trending.go`): `Mature`'s
    gateway feed plus the cached GeckoTerminal `trending_pools` page, which
    carries v3 pools the gateway does not index at all. The page costs no extra
    GT request while `Fresh` runs — `discover.go` already fetches it and now
    publishes it to a shared, rate-limited cache. Screens on churn, not yield: the
    8%/day bar matched 1 of the 23 pools a profitable ladder LP actually
    worked. This replaced `balanced_tight` as the deploy default, which was long
    a bleeding token by construction. See `docs/ROBINHOOD_CHAIN_PLAN.md` §4b.
  - `StockLadder` (`ROBINHOOD_STOCK_LADDER`) — the same wall, `usdg_ladder`,
    under the chain's **USDG-quoted tokenized equities** (nvda, gme, spacex).
    Same gateway feed; a separate mode because every `Ladder` threshold is
    wrong for a deep, low-vol book (0.2%/day vs 1.5%, $20k floor, 240-tick
    rungs vs 1200). The stock universe spans **all three fee tiers** — of the 12
    pools this mode has minted into, 3 were 0.05% (spacing 10), 6 were 0.3% (60),
    3 were 1% (200) — and one underlying often lists at two or three at once, so
    it can hold several position slots (no per-token cap yet). `rungWidth`
    quantizes to whole spacings, so a 240-tick request collapses to 200 on the 1%
    tier: covered drop per rung is per-tier, and the executor's ladder log line
    is the only honest source for a wall's real width. It spends the wallet's
    **USDG**, so sizing uses `RobinhoodSizeUSDG` (dollar units). §4c.

  - `PulseLadder` (`ROBINHOOD_PULSE_LADDER`) — the same WETH wall as `Ladder`,
    one age band earlier: memecoin pools **1h-24h old**, handing off at exactly
    24h (`PulseLadder.MaxAge == Ladder.MinAge`, asserted by a test). It needs a
    discovery source no other mode does, because **neither feed can answer
    "which WETH pools are three hours old"** — measured 2026-08-06, `new_pools`
    returned 33 WETH pools and every one was 1-5 minutes old, while the gateway
    indexes nothing under a day. So `pulse.go` keeps a **carried registry**:
    every launch sweep records pools by identity + creation time, and each cycle
    the entries that have aged INTO the band are re-enriched in one
    `/pools/multi/` call. Only identity survives the carry — every number a gate
    reads is re-fetched, and an entry the enrich did not refresh is dropped
    rather than screened on launch-minute data. The registry is **mirrored to
    Redis** (`rh:young:<pool>`, one key per pool, TTL = the pool's *remaining*
    24h window, so Redis expires an entry when `pruneWatch` would): entries are
    only useful once they are `MinAge` old, so a process-memory-only registry
    left the mode blind for an hour and thin for a day after every restart.
    In-memory stays authoritative; the store only seeds it at startup. Geometry is unchanged
    (`uni_ladder.js` keys on the quote asset, not the mode): if a soak shows a
    first-day pool wants a different wall, add per-strategy geometry, not a
    second WETH constant.

  - `Turnover` (`ROBINHOOD_TURNOVER`) — **the venue's earning thesis as of
    2026-08-07**, and the port of Solana `turnover`: **ONE one-sided WETH rung**
    (`weth_below`) resting adjacent to spot in an oscillating pool, **re-pinned**
    when price drifts off it or it stops earning, rather than closed. It
    replaced the ladders on evidence, not taste — 104 live ladder rung closes
    produced **zero** fee-positive exits (63 `ladder idle`, 30 `ladder stale`,
    11 fills averaging −9.48%). The diagnosis is *not* "one-sided doesn't work":
    the on-chain fee meter shows the rung NEAREST spot earning (GME rung 0)
    while outer rungs read exactly 0. Two thirds of a wall's
    capital sat where the market never came. One rung concentrates it there, and
    the re-pin loop is what keeps it there. The mode pins its own strategy in
    `sizeFor` instead of inheriting `ROBINHOOD_DEPLOY_STRATEGY`; that pin is also
    what keeps `balanced_tight` — which pre-swaps half the commit into the
    memecoin and lost −15.04%/trade holding it — out of a mode screened for
    churn. Solana settled the same question: `select_batch_strategy()` ends in an
    unconditional `return "sol_bidask"`, every mode single-sided.
    Discovery is the **union of two feeds** (`ranked.go`): `Mature`'s gateway
    feed with a turnover-band prefilter, plus GeckoTerminal's plain pool list
    sorted by 24h volume (`/pools?sort=h24_volume_usd_desc`, 4 pages on a 10m
    refresh, cached and rate-limited exactly like `trending.go`). Two pages until
    2026-08-13, when screening the full ranking showed the FEED DEPTH was the
    binding constraint rather than the gates: pages 1-2 carry 21 WETH-quoted
    candidates of which 4 clear every gate, pages 1-4 carry 39 of which 10 do.
    Volume rank is not thesis rank — the head of this book is its DEEPEST pools,
    which is exactly where a re-pinned rung earns least, so the mode's real
    candidates live in the tail. Five pages was tried live and reverted: the
    keyless tier's budget is a ~4-request burst, `refreshRanked` runs BEFORE the
    gateway arm's enrich, and a 429 trips a GLOBAL GT pause — page 5 spent the
    enrich's request and the cycle logged `gateway=0 ranked=36`. The 10m refresh
    is what bounds the surviving collision to one cycle in ten. The gateway ranks by TVL, which
    sorts hardest for the deep books where a small position earns least; a churn
    mode is paid `fee_tier x volume`, so it needs a volume ranking. Measured
    2026-08-08: of the 19 pools this mode minted into over the preceding two
    days, only **2** appeared anywhere in the venue's top 60 by volume — it was
    screening a fringe of the book and calling it the book. The ranked page's
    head is full of things that must never be minted (WETH/USDG with no token
    side, `pons-v2-dex`, sub-$500-TVL husks posting four-digit turnover), so
    `mapGTPools` drops the wrong DEXes and `Screen` drops the rest: this is a
    ranking, never a gate. Polled BEFORE the ladders so a spent GeckoTerminal
    budget starves the comparison arm first.

    Ranking is also this mode's own: `RankByFeeDensity` replaces the score's
    liquidity term with a second, squared fee-density term. Depth is a virtue
    for a mode holding inventory for days (it is the exit liquidity it will
    need) and a cost for a re-pinned rung (our fee share is our liquidity over
    the pool's), so the default ranking was preferring the pool that pays us
    less. `MinReserveUSD` is what keeps the husks out once depth stops scoring.

    **Geometry is `uni_ladder.js`'s `TURNOVER_RUNG_TICKS`** (600 WETH ticks,
    ~5.8% of covered drop — half a ladder rung, because a re-pinned rung buys
    density where a wall buys depth), laid by the same `ladderBands()` with
    `rungs=1` so the bid-side direction invariant has one implementation. It is
    **out of range by design and there is no OOR fuse**: v3/v4 cannot mint
    one-sided liquidity across spot (a straddling range computes
    `liquidity = min(L(amount), L(0)) = 0`), unlike DLMM's `sol_bidask` which
    includes the active bin — so a 2-minute fuse would close and re-mint forever.
    `turnover_decide` therefore reuses the LADDER rulebook — `rung_fill_state`,
    `ladder_idle_reason` — and only the *response* differs:

    | test | ladder | turnover |
    |---|---|---|
    | filled | close + cooldown | close + cooldown (never re-pin under a market that just came down through the bid) |
    | drift > stale ticks | tear down | **re-center** |
    | earned nothing in a window | tear down | **re-center** |

    Its whole viability is the **re-center loop in `uni_monitor.py`**, which
    this venue did not have until now. Both re-center reasons share the
    `turnover re-center` prefix, which is what the close path routes on: they
    are deliberately NOT in `exit_confirmable` (confirmation would stall the
    cadence, and the rung is pure quote so there is no sell to time) and NOT in
    `cool_off` (cooling the pool would switch the mode off), and they are the
    ONLY reasons that re-mint. Mirrors `dlmm_monitor.py`'s `is_oor_rebalance`
    exclusions. Guarded by a per-pool 24h circuit breaker
    (`rh:turnover:{recenters,pnl}:<pool>`) that fails **CLOSED** — unlike
    `cool_off`, a re-center is optional work on top of an already-completed
    close, so an unreadable window means take the normal exit. Fee compounding
    is `collect`-to-wallet, not Solana's in-place increase: neither executor has
    an `increaseLiquidity` path, and a loop whose holding period is minutes
    recycles the fees into the next mint anyway.

    **No fill reason is confirmable** — `exit_confirmable` now holds only the
    two-sided momentum exits (`trailing exit` / `fast-out` / `downtrend`).
    Fills were confirmable until 2026-08-08 on the sound argument that an
    un-filling rung costs nothing while a round trip costs the fee tier twice;
    218 closes refute it. A fill that closed on its own rule averaged
    **-3.81%** (n=5); one postponed here first averaged **-9.77%** (n=9), and
    six of those nine are in the postponement log, held by a bullish
    supertrend/RSI read until they crossed the -8% hard floor. 422 postponements
    in three days bought back nothing. A fill IS token inventory, which is the
    one thing a one-sided strategy exists never to hold, so it is hard risk like
    SL/TP and the fee-dead OOR timeout.

    **Sizing is per-POOL, not just per-wallet** (`ROBINHOOD_TENURE_*`,
    `robinhood.TenureParams`). `ComputeDeployAmount` says what the wallet can
    afford; the tenure ramp says which pools have earned it. Bucketing the
    venue's own 24 WETH pools by cycles survived, full-cycle (bid spend against
    every WETH the pool paid back, so the ask recovery counts) — `>=20 cycles:
    13.0% fill, +6.50%` / `8-19: 22.9%, -0.35%` / `3-7: 39.4%, -5.04%` / `1-2:
    42.9%, -21.90%`. Monotonic, and it is one fact stated twice: a pool that
    survives many re-centers is genuinely oscillating (the thesis), one that
    fills on cycle 1-2 was trending and we were its exit liquidity. **The
    selection was never wrong** — all 24 passed the same screen — the
    allocation was: the 18 pools under 8 cycles took 54% of the spend at full
    size. So under `PROBE_CYCLES` a pool mints a floor-sized probe, between the
    bars half, at `FULL_CYCLES` the full percentage; and `MAX_FILL_PCT` vetoes a
    pool outright, which is the long horizon the 4h `cool_off` cooldown cannot
    see (a 40%-filler keeps clearing it and coming back). Counters are written
    by `uni_monitor.py`'s `note_tenure` (`rh:tenure:{cycles,fills}:<pool>`,
    rolling 7d) and read in `scanner.sizeFor`. Ask-side closes are NOT cycles —
    they work a bag an earlier fill handed over, and counting them would credit
    a pool with tenure it earned by losing. Unknown tenure (no Redis) keeps FLAT
    sizing and never vetoes: probing everything at the floor forever is a
    different strategy, not a safe default, and blocking on missing data is what
    starved Solana on 2026-08-07.

    **Gas is metered** (`noteGas` / `gasReport` in both executors, journaled by
    `uni_monitor.py` as `gas_eth` / `gas_txs`). It was measured nowhere before
    2026-08-08 while the loop churned ~200 tx/day, so the venue's net was
    always fee income minus fill losses minus a guess. Metered BEFORE the revert
    check — a reverted tx still burns gas — and gas is always ETH even for a
    USDG-quoted position, so it deliberately does not follow `quote_symbol`.
    The two executors keep separate copies; what must stay identical is the
    payload FIELD NAMES, not the code (`uni_ladder.js` is geometry and stays
    free of receipt concerns).

  Modes are quote-pinned via `ModeParams.QuoteAsset` — a ladder's rungs and its
  sizing must be the same asset, so a mode may not mix WETH- and USDG-quoted
  pools in one batch. The pin goes through `quotePinMatch`, not an address
  compare: **ether has two spellings** on this venue (the v3 ERC-20 wrapper and
  the v4 zero address, both reported as "WETH"), and a WETH pin means "LPs
  against ether". An exact compare made the WETH ladders blind to v4 — 68 of
  the 70 pools the pulse registry carried on 2026-08-07 were native-ETH — even
  though `sizeFor` and the v4 executor (`ensureNativeFunds` / `rewrapExcess`)
  were already built to fund a native-quote mint from the WETH balance. **USDG is 6 decimals, WETH is 18**: anything touching
  amounts in `uni_executor.js` must go through `parseQ`/`fmtQ`, never
  `parseEther` (the v4 executor uses `parseUnits`/`formatUnits` at `q.decimals`
  for the same reason).

  Both ladder modes screen v3 **and** v4 pools, and both executors mint the
  shape. Its geometry lives in `assets/skill/scripts/uni_ladder.js`, required by
  both — rung count/width/floor/ramp describe the thesis, not the protocol, and
  `uni_monitor.py`'s `ladder stale` rule reads the same widths. Change it there,
  never in one executor. §4d.

  All three ladder modes also gate on the **live 15-minute window**
  (`MinTxM15` / `MinVolumeM15USD` / `MinFeeTVLM15Pct`) — the port of Solana
  `Pulse`'s `(MinFeeActiveTVL, MinVolumeUSD)` pair, and the fix for the mode's
  dominant failure: 91 of 102 ladder closes earned exactly zero, and every one
  of those pools passed the h1 and 24h gates at mint. `MinFeeTVLM15Pct` is
  window-scoped, NOT annualized — comparing it to `MinFeeTVLDay` is a units
  error. Costs no extra request (GT already returns `volume_usd.m15`).

  All four modes share `Screen` and every safety gate (GMGN OpenAPI
  `chain=robinhood` security + holder quality, Blockscout holders). The deploy
  pick also passes a supertrend/RSI entry-timing gate (`indicators.go`, the Go
  port of the skill's `local_indicators.py` — keep them in sync; fail-open,
  `ROBINHOOD_INDICATOR_GATE`), and `uni_monitor.py` confirms non-emergency
  exits through the same indicators before closing. Phase 1 is
  **observe-only** (`ROBINHOOD_ENABLED`, batches journal to the log;
  `ROBINHOOD_WEBHOOK` forwards them) and NEVER routes to `DEPLOY_CMD` — the
  pipeline is Solana-only. One deliberate divergence from the fail-open rule:
  a POSITIVE honeypot/blacklist/sell-tax detection hard-rejects; unknown still
  passes. Plan + phase status: `docs/ROBINHOOD_CHAIN_PLAN.md`.
- `internal/store` — `Seen` dedup set: Redis (`SetNX`, one key + TTL per pool)
  or in-memory map. Empty `REDIS_ADDR` selects in-memory.
- `internal/webhook` — HMAC-SHA256 forwarder. Sends V2
  (`X-Webhook-Timestamp` = caller's `nowUnix`, `X-Webhook-Signature-V2` =
  `hex(HMAC-SHA256(secret, "<ts>.<body>"))`) plus legacy V1
  (`hex(HMAC-SHA256(secret, body))` in `X-Webhook-Signature`). Hermes v1.0.0
  rejects V1 alone and a V2 timestamp more than 300s off, so pass a SEND-time
  clock; both Hermes generations decide on V2 when it is present. The shared
  secret is `HERMES_WEBHOOK_SECRET`.
- `internal/deploy` — direct-deploy runner: execs `DEPLOY_CMD` with
  `--from-batch <payload> --mode <mode>` per batch, parses the pipeline's
  `🚀 DEPLOYED` / `🧪 DRY RUN DEPLOY` stdout markers, and pipes a condensed
  outcome to `REPORT_CMD` (e.g. `hermes -p <profile> send -t telegram`; bare `hermes send` reads the
  default Hermes home, which has no messaging target on a profile install). Execution failure
  unmarks the batch for retry; a deterministic REJECT does not.
- `assets/` — copied into a Hermes profile by `install.sh`, which rewrites the
  literal `__PROFILE__` token to the target path. `assets/skill` = solana-dlmm
  skill (Python pipeline/monitor + JS executor); `assets/hermes` = the webhook
  subscription (agent decision prompt). Hermes scripts are copied, not
  symlinked: re-run `install.sh` after merging changes under `assets/hermes/`
  (`azimuth doctor` warns via `hermes.scripts.drift`). The gateway serves the
  ROOT `$HERMES_HOME/webhook_subscriptions.json`, not the profile copy, so
  install.sh merges the `dlmm-signal` prompt into both (operator-set fields
  kept); `hermes.webhook.drift` warns when they differ. The route ships
  `"signature": "generic"` (Hermes >= 1.0 then accepts only V2; older Hermes
  ignores the key); the merge adds it only where no pin is set, and
  `hermes.webhook.pin` warns on an unpinned root route under Hermes >= 1.0
  (`hermes.version` reads `hermes --version`) and fails on any other pin.

## Conventions that matter

- **Batch, not per-pool.** One cycle emits all fresh candidates as a single
  signal array so the agent compares the set. Don't revert to first-come
  per-pool sends.
- **Dedup before momentum fetch** — avoids hitting DexScreener for already-seen
  pools. On webhook failure, the whole batch is `Unmark`ed to retry next cycle.
- **Fail-open gates.** `verified` / Jupiter shield / momentum treat missing data
  as passing (`boolOr(..., true)`). Preserve this — the API omits these fields
  for some tokens and failing closed would over-reject.
- **A price feed names a POOL, not a token.** DexScreener's token endpoint
  returns every venue a mint trades on, dead ones included, and the order is
  not a contract. Never read `pairs[0]`: match our exact `pairAddress` when we
  hold the position (`dlmm_monitor.get_pool_liquidity_usd` — no match means
  *unknown*, never a substitute pool), and take the DEEPEST pair when all we
  have is a mint (`dlmm_pipeline.get_momentum`, `meteora.momentumFrom`). Paired
  with that, a short-window change at or below `IMPLAUSIBLE_CHANGE_PCT` (-95%,
  mirrored in all three) is a bad read rather than a move and is nulled to
  unknown; h6/h24 are exempt, because a token really can be down 99% in a day
  and nulling that would walk a corpse past the downtrend gate. Not a nicety —
  a husk pool's honest -99.96% read as ours fired the rug-velocity rule on
  healthy positions, and since that rule blacklists via `rug_event`
  (PnL-independent, by design) each false read cost a 7d mint ban plus a 30d
  deployer ban. Eleven such bans starved Solana of every entry for 12h on
  2026-08-14 while those same pools traded green. Pinned by
  `internal/meteora/momentum_test.go`.
- **Pulse ticket follows live pool depth, both ways.** Since 2026-12-02 a pulse
  candidate whose KNOWN live liquidity is below `PULSE_LIQ_MIN_USD` (default
  $15k; the daemon ships it as `pulse_liq_min_usd`, which wins; 0 disables) is
  REFUSED (`thin_liquidity`), not halved: that band carried 60% of the swap gap
  and both -12% cash closes. Each refusal journals a `thin_liquidity_shadow`
  candidate-watch row for the price-path sampler; `dlmm_stats.py --thin-liq`
  holds the kill rule (revert after >= 30 modelled refusals with mean >= +0.10%
  and CI lower bound > 0, or when the CURRENT run of complete UTC days since the
  gate went live, each with pulse deploys < 60% of the trailing-7d rate AND
  `thin_liquidity` >= 25% of that day's pulse pipeline rejects, reaches 3; a
  pre-gate drought, a drought the refusal did not cause, or a run that already
  ended is not evidence). "Modelled" is the pulse LP counterfactual
  (`dlmm_lp_counterfactual.py`: 44-bin sol_bidask, exits pump/SL/OOR-down/30m,
  fees per in-range minute), never the raw token move: a sol_bidask LP earns ~0
  on a pump and bears the downside. `liquidity_scaled_ticket`
  (`dlmm_pipeline.py`) halves a pulse ticket below `PULSE_LIQ_HALF_USD`
  (default $15k, or unknown depth; with the refusal on, unknown depth only) and, since 2026-11-30, multiplies it by 1.4
  at or above `PULSE_LIQ_UP_USD` (default $30k; 0 disables). The upsize only
  happens on KNOWN depth with a measured price impact whose x1.4 still clears
  `MAX_PRICE_IMPACT_PCT` (the live gate measured the base size), is floored to
  what native SOL funds over the reserve and rent allowance, and is still cut by
  the ticket cap. `risk_sizing.liq_up` and `liquidity_multiplier` journal
  it; `dlmm_stats.py --liq-up` judges the cohort (revert on any close < -0.03 SOL,
  or after >= 15 closes when the mean and its pool-clustered CI upper bound are
  both < 0). The cap (`resolve_ticket_cap`) is the LOWEST of the candidate's
  `max_ticket_sol` (the daemon's `PULSE_MAX_TICKET_SOL`, shipped on every Solana
  candidate) and the pipeline's own env, 5.0 when neither is set: an agent-run
  pipeline reads the Hermes profile env, which need not carry the daemon's cap
  (2026-12-02: live entries journaled `ticket_cap_sol=5`). The candidate can only
  lower it; `risk_sizing.ticket_cap_source` says which bound it.
- **A sign is not a loss.** The pipeline's pool-cash streak gate
  (`dlmm_pool_cash_gate.py`, reject `pool_cash_two_negative`) counts a close
  only when its proved cash upper bound is at or below
  `-max(0.002 SOL, 0.5% of deposit)` (deposit = the position's
  `dlmm_realized` `deposit_sol`, carried on the proof as `deposit_lamports`;
  absent means the absolute floor), and a streak blocks for 7d after the newer
  loss. Until 2026-11-26 any negative sign counted, so closes that returned
  their deposit minus a tx fee banned pools, and because a blocked pool gets
  no new closes the ban lasted the whole 30d journal window. Entries the old
  rule would have refused carry `signal.pool_cash_gate.v0_would_block`;
  `dlmm_stats.py --two-neg` judges them (revert on any close < -0.03 SOL, or
  after >= 15 closes when the mean and its pool-clustered CI upper bound are
  both < 0). The `pool_cash_upper_bound` branch is unchanged.
- **A Redis active-set member is not a position.** `reconcile_redis_vs_meteora`
  prunes on RPC-proved absence, and since 2026-11-30 also after an UNBROKEN day of
  RPC "unknown" while the portfolio API never lists it (>= 3 checks, no gap over 6h;
  `memories/dlmm_reconcile_unknown.json`, prunes journaled to
  `dlmm_reconcile_pruned.jsonl`). Anything else keeps it. Slot-cap refusals journal
  `slots_full` rows with the API count, so a phantom holding a slot alerts
  (`slots_full_phantom`) long before that.
- **Redis TTL is per-key on purpose.** `SetNX` per pool gives each an independent
  rolling `SEEN_TTL`. The old `SAdd`+`Expire` refreshed the whole set's TTL every
  write so pools were deduped forever — see the comment in `store.go`; don't
  reintroduce a single-key set.
- **A close is not closed until the chain says so, and an adopted orphan is not
  young.** `close_position` verifies BOTH verdicts: a reported failure against
  `position_gone_onchain` (since 2026-07-30) and, since 2026-09-01, a reported
  SUCCESS against `position_residual_sol` — the portfolio API's `balances_sol`,
  tie-broken by the executor's own SDK read (`position_live_onchain`) so indexer
  lag can never be read as a partial close. A close that left value behind
  returns `success: False` so the caller keeps Redis and the journal untouched
  and the 20s loop retries with every rule still armed; unmeasurable keeps
  trusting the report. STACY-SOL is why: on 2026-08-31 a fast-out exit printed
  `✅ Successfully closed`, journaled -1.66% and dropped the Redis key while
  most of the ticket still sat in the position — unmanaged for 68 minutes, reclaimed at
  -23.73%, realized -20.51%. Paired with that, the reclaim path
  (`recover_position_metadata`) rebuilds an adopted position's pair, mint, mode
  and mint TIME from the close journal instead of adopting it blank: a blank
  inherits the DEFAULT rails rather than its own (turnover's 5m OOR fuse became
  the 30m default), has no mint to auto-swap, and — because adoption stamped
  `deployed_at = now` — reads as newborn, which is what let the SUSPECT-READ
  guard dismiss that genuine -23.73% as an indexing gap for five straight ticks.
  Only an adoption that recovered a real mint time (`adopted_age_known`) keeps
  age protection, and a re-center refuses to act on a defaulted mode. Rows a
  blank adoption itself journaled are skipped as evidence — otherwise each
  adoption launders the previous one's gap forward.
- **An exit is not a ban, and a TTL is not a bound.** The two are separate
  decisions in `maybe_blacklist_rug` and must stay that way. The RUG_M5_PCT
  velocity gate reads a 5m PRICE candle: right trigger for an emergency close,
  wrong evidence for a 7-30 day blocklist entry, because -20% in 5m on a
  memecoin is ordinary. A `rug_event` therefore only becomes a ban once
  `rug_ban_confirmed` sees LIQUIDITY collapse against the entry TVL — and
  unmeasurable means **no ban**, the deliberate inverse of the fail-open rule
  the trade gates use (fail-open is right when acting on missing data costs a
  skipped ticket; here it costs a month of a deployer's output). A realized
  loss past `RUG_BLACKLIST_PNL_PCT` needs no confirmation — we paid for that
  evidence. The deployer ban additionally waits for `RUG_DEV_MIN_OFFENSES`
  distinct mints (`sol:dlmm:rugmints:dev:<wallet>`), because one bad read must
  not forfeit every pool a launchpad wallet will sign.
  Separately, per-key TTLs bound each entry's AGE but not the SET SIZE, and
  size is what decides throughput: at the observed write rate the dev set
  converges on ~30 wallets (31 were found on 2026-08-16, of which 25 were an
  unvetted legacy import). `prune_blocklists()` caps both sets and evicts
  lowest-remaining-TTL — the stalest evidence — first.
- **No hidden clock reads.** `webhook.Send` takes `nowUnix` from the caller.
  Keep time injection at the edges.
- **Webhook payload is a contract** documented in `docs/SIGNAL_SCHEMA.md`.
  Update that doc when changing the emitted shape.
- **Neither is `pnl_sol`, on Solana.** In `dlmm_closes.jsonl` both figures are the
  MARK the monitor read one tick before it closed, and the Portfolio API returns
  `-100%` for a position it has not indexed yet — so three closes on 2026-08-17..18
  booked full-size losses that the chain never took (deposit == withdrawal on all three).
  `dlmm_realized.py` writes the arbiter to `memories/dlmm_realized.jsonl` (deposit /
  withdrawal / fee flows per closed position, joined on `position`), and the
  scoreboard, the weight learner and the proposal brief all read `realized_sol`
  through `apply_realized()`, stamping `pnl_basis`. **Pass the caller's own path to
  it**: the profile's `skills/solana-dlmm/scripts` is a symlink into this repo and
  Python resolves sys.path[0], so an imported module computes the REPO as its
  profile and every close silently comes back "mark". A position the reconciler has
  not fetched is unmeasured, never 0.0. `realized_sol` still values the token side
  at the datapi's price, not at what the settlement swap paid: `dlmm_realized.py
  --cash` (`dlmm_realized_cash.py`) joins each close to its journaled close/swap txs
  and writes `memories/dlmm_realized_cash.jsonl` (`cash_realized_sol`, `swap_gap_sol`,
  fees and rent kept separate). Only `cash_basis == "wallet"` rows are measured;
  `apply_realized(..., basis="cash")` and `dlmm_weights.py --cash-basis` opt in, the
  default basis is unchanged.
- **`pnl_pct` is not money.** In `uni_closes.jsonl` it is a percentage against the
  position's *marked* value, so a close that ended holding an unsellable token can
  read +90% while returning almost no quote, leaving behind a token side no venue
  will buy. Four closes did exactly that. The arbiter is the pair added
  2026-08-13: `realized_quote` (quote out minus quote in, so no price opinion can
  enter it) and `pnl_basis` (`"mark"` when the close left `stranded`/`unclaimed`
  value behind). Sum `realized_quote` over `pnl_basis == "realized"` rows; treat
  `null` as unmeasurable and count it, never as 0.0. Use `pnl_pct` for ranking
  only. The same trap sits in third-party position trackers, whose net worth
  counts zero-market dust rows — including impostor tokens that spell their symbol
  like a real quote asset — at a stale print.
- **The drawdown pause is a file, read at one choke point.** `dlmm_risk_guard.py`
  (timer) writes `risk_pause.json`; `assertNotRiskPaused()` in `deployPosition` is
  the only reader that blocks, so pulse, AI-agent and re-center mints all stop
  while no exit path is touched. Missing file = not paused; corrupt or unreadable
  = refuse. Drawdown is measured on `known_asset_subtotal_sol` (not `nav_sol`,
  which one unquotable dust token nulls) against a FLOW-NEUTRAL mark: the guard
  stores `hwm_adj = max(E - F)` with `F` the cumulative `external_flow_lamports`,
  and compares `E` with `hwm_adj + F`. A deposit moves both, so it neither trips
  the guard nor raises the mark; the literal `1 - adj/hwm` is wrong whenever `F`
  is non-zero. A changed NAV basis (wallet or `coverage_since`) restarts `F`, so
  the guard carries the last measured peak over to the new flows. Pauses have a
  `kind`: `drawdown` (a measured loss) is manual-only and `--resume` resets the
  mark; `evidence` (blind 12h, no or corrupt mark, unreadable pause file) clears
  itself on the first clean evaluation. Blind is not a loss: NAV goes blind
  whenever a dust token has no quote route. Paused re-alerts every 6h. One NAV
  row never moves the mark or pauses: both need two consecutive acceptable rows
  (the lower for a peak, the higher for a drawdown); a lone spike or dip is
  journaled `spike_ignored`. A NAV snapshot that straddled a deploy/close/swap is
  flagged `snapshot_straddles_tx` and is not equity (2026-11-30 double count).
- **A one-sided rung settles in quote.** `--no-swap-out` exists in both executors
  but the monitor never passes it: the re-list that kept filled bags was retired
  2026-08-13 (see the note by `ASK_BAG_STOP_PCT`). Closes that ended in quote
  returned +7.8% of the quote they spent; closes that kept the bag returned half
  of it. A fill is settled at the one moment the pool is provably tradable — it
  has just traded through our rung.

## Security

Wallet keys never live in this repo — the skill reads `SOLANA_PUBLIC_KEY` /
`SOLANA_PRIVATE_KEY` from the Hermes profile `.env` at runtime. Keep
`HERMES_WEBHOOK_SECRET` matched on both daemon and subscription. Trades real funds.

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).

## Agent skills

### Issue tracker

GitHub Issues on this repo, via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

The five default role labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one root `GLOSSARY.md` plus `docs/adr/`, both created lazily. See `docs/agents/domain.md`.
