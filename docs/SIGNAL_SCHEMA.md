# Webhook Signal Schema

The daemon POSTs one envelope per poll cycle. Its `payload` is an **array** of
every pool that newly qualified that cycle for a single mode — all elements
share the same `mode`. The agent compares the set, picks the single strongest
pool, and deploys it (via `dlmm_pipeline.py --from-pool`) — or rejects.

In **direct-deploy mode** (`DEPLOY_CMD` set) the webhook is skipped entirely:
the daemon hands the same payload array to
`dlmm_pipeline.py --from-batch '<payload>' --mode <mode>`, which re-ranks the
batch deterministically and deploys the strongest survivor itself. The payload
shape is identical in both flows.

## Transport

- **Method:** `POST`
- **URL:** `HERMES_WEBHOOK_URL` (default `http://127.0.0.1:8646/webhooks/dlmm-signal`)
- **Headers** (all three on every request, one shared `secret`):
  - `X-Webhook-Timestamp: <unix seconds>`: the `nowUnix` the caller passed to
    `webhook.Send`, the same value as the envelope's `timestamp`.
  - `X-Webhook-Signature-V2: <hex(HMAC-SHA256(secret, "<timestamp>.<body>"))>`:
    lowercase hex, no `sha256=` prefix. Hermes v1.0.0 accepts only this one and
    refuses a timestamp more than 300s from its own clock.
  - `X-Webhook-Signature: <hex(HMAC-SHA256(secret, body))>`: legacy body-only
    V1. Hermes (pre-1.0 and 1.0) checks V2 first and, when it is present,
    decides on V2 alone, so this header is ignored there; it is kept for
    receivers that predate V2.
  - `secret` = `HERMES_WEBHOOK_SECRET`, and must equal the `secret` in your
    Hermes `webhook_subscriptions.json` entry.
- **Content-Type:** `application/json`

The Solana scanner also appends the exact signal it is about to send to its
delivery journal (a `stage: "prepared"` row, see `assets/skill/scripts/ACCOUNTING.md`).
`dlmm_pipeline.py --from-pool <pool> --mode <mode>` reads the AI's pick back
from that row, so the agent passes an address instead of hand-copying a payload
element. Changing the envelope or the `payload` element shape therefore also
changes what `dlmm_signal_record.load_delivered_record` must read.

## Envelope

`payload` is an array. One signal carries the whole cycle's batch (1..N pools),
so the agent selects across the set instead of racing first-come per-pool sends.

```json
{
  "type": "alert",
  "timestamp": 1782873031,
  "source": "meteora_pool_discovery",
  "payload": [
    {
      "mode": "casual",
      "timeframe": "30m",
      "pool": "sz2UJhf8KWxa115KmwcDuJYnUZx1fxDBetcAxXSboKi",
      "name": "CATWIF-SOL",
      "base_mint": "5pYB12kEhfhSFXJjZ7JtyqDpt6uUqhsF6iu6Ee9spump",
      "base_symbol": "CATWIF",
      "sol_is_x": false,
      "tvl": 105596.0,
      "fee_tvl_ratio": 27.43,
      "fee_active_tvl_ratio": 41.2,
      "fee_tvl_ratio_change_pct": 12.0,
      "daily_fee_usd": 289.0,
      "volatility": 3.4,
      "bin_step": 100,
      "organic_score": 82.0,
      "mcap": 540000.0,
      "holders": 1240,
      "top_holders_pct": 38.0,
      "dev_balance_pct": 2.0,
      "score": 91.3
    },
    {
      "mode": "casual",
      "timeframe": "30m",
      "pool": "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin",
      "name": "ZERO-SOL",
      "base_mint": "EmcxFTNVDqyLHp11NvwvLZ4D7LKGbG9i7B8RF7dwpump",
      "base_symbol": "ZERO",
      "sol_is_x": false,
      "tvl": 87820.0,
      "fee_tvl_ratio": 3.55,
      "fee_active_tvl_ratio": 3.63,
      "fee_tvl_ratio_change_pct": 97.7,
      "daily_fee_usd": 62.0,
      "volatility": 2.82,
      "bin_step": 100,
      "organic_score": 76.0,
      "mcap": 2342037.0,
      "holders": 4879,
      "top_holders_pct": 41.0,
      "dev_balance_pct": 3.0,
      "score": 45.0
    }
  ]
}
```

A single-pool cycle still ships as a one-element array, never a bare object.

## Payload element fields

Every element of `payload` is one candidate pool with these fields:

| Field | Meaning |
|-------|---------|
| `mode` | `casual` (30m plays), `multiday` (24h+ holds), `turnover` (30m fee-capture on small high-fee pools) or `pulse` (5m trending) — same for every element; drives which budget/params the agent uses |
| `timeframe` | discovery timeframe the pool trended on |
| `pool` | Meteora DLMM pool address |
| `name` | pair name (e.g. `CATWIF-SOL`) |
| `base_mint` | non-SOL token mint — use for audit / momentum re-checks |
| `base_symbol` | token symbol (display) |
| `sol_is_x` | true if SOL is token_x (deploy orientation) |
| `tvl` / `fee_tvl_ratio` / `fee_active_tvl_ratio` | liquidity + yield metrics |
| `fee_tvl_ratio_change_pct` | fee/TVL trend (already gated ≥ −40%) |
| `daily_fee_usd` | absolute fees/day (already past the mode floor) |
| `volatility` | 0–15 band (IL risk); >15 already rejected |
| `bin_step` | pool bin step |
| `organic_score` / `mcap` / `holders` | base-token quality |
| `top_holders_pct` / `dev_balance_pct` | supply concentration (already gated) |
| `fee_pct` | pool base fee % (turnover mode gates ≥ 1%; other modes report it ungated) |
| `volume_tvl_ratio` | window volume / TVL turnover (turnover mode gates ≥ 3) |
| `swap_count` / `unique_traders` | window activity — wash-trade guards (turnover mode gates ≥ 20 / ≥ 15) |
| `score` | conviction score 0–100 (Degen Score: geometric mean of trading / LP-activity / fee / liquidity efficiency sub-scores, normalized to a 30m window — a high score requires balance, no single metric can fake it) |
| `active_tvl` / `volume_active_tvl_ratio` / `unique_lps` / `positions_created` | the Degen Score inputs, exposed so the agent sees *why* a score is high or low |
| `unverified` | the API reported `is_verified: false` and the mode allowed it through anyway (turnover only — casual/multiday still hard-reject). `score` already carries a ×0.85 haircut, so no further penalty is needed; treat it as a tie-break signal against an equally strong verified pool. **Absent** = verified or unknown, never unverified |
| `bot_holders_pct` / `global_fees_sol` | Jupiter audit enrichment (audit gate). **May be absent** — absent means the audit fetch failed (fail-open); treat as unknown, never as zero |
| `pulse_h24_bar_pct` | Pulse only: the 24h downtrend bar the pipeline applies to this candidate (`PULSE_MAX_ENTRY_H24_DROP_PCT`, default -50). Other modes keep the pipeline's -25. |
| `pulse_h6_bar_pct` | Pulse only: the 6h downtrend bar the pipeline applies to this candidate (`PULSE_MAX_ENTRY_H6_DROP_PCT`, default 0 = off; a malformed value ships the old -12). Wins over the pipeline's env. Entries the old -12 bar would have refused journal `signal.downtrend_gate.h6_waived`. Other modes keep the pipeline's -12; absent on them |
| `pulse_liq_min_usd` | Pulse only: the thin-liquidity bar the pipeline applies (`PULSE_LIQ_MIN_USD`, default 15000; 0 disables). A candidate whose known live liquidity is below it is refused (`thin_liquidity`); this value wins over the pipeline's own env. Absent on other modes |
| `pulse_conviction_floor` / `pulse_pvp_reject` / `pulse_h1_bar_pct` | Pulse only: gate relax step 1, applied by the pipeline, each winning over its own env. The conviction floor on the adjusted score (`PULSE_CONVICTION_FLOOR`, default 0, old 30); whether a PvP symbol conflict still rejects (`PULSE_PVP_REJECT`, default false); the 1h momentum bar (`PULSE_MAX_ENTRY_H1_DROP`, default off, shipped as 0 = off). Entries the old rules would have refused journal `signal.relaxed`. Absent on other modes |
| `pulse_exit_profile` | Pulse only: the exit profile the monitor gives a position opened from this candidate (`PULSE_EXIT_PROFILE`: `p1`, the default, or `legacy`; anything else ships `legacy`). Wins over the pipeline's env; the entry journals it as `exit_profile` and `signal.exit_profile`, and the position keeps it for life. Absent on other modes |
| `pulse_bot_bar_pct` | Pulse only: the bot-holder bar the audit gate applied (`PULSE_MAX_BOT_HOLDERS_PCT`, default 25). The pipeline's `bots-15` penalty applies to pulse only above it. Absent on other modes |
| `pulse_fee_bar_pct` / `fee_gate` | Pulse only: the 5m fee/active-TVL bar the screen applied (`PULSE_MIN_FEE_ACTIVE_TVL`, default 0.025), and `{below_old_bar: true, ratio}` when the pool is below the old 0.05 bar (the kill-rule cohort; absent otherwise) |
| `max_ticket_sol` | Every Solana mode: the daemon's per-entry ticket ceiling in SOL (`PULSE_MAX_TICKET_SOL`). The pipeline caps the ticket at the lowest of this and its own `PULSE_MAX_TICKET_SOL` (5.0 when neither is set), so the field can only lower a ticket; `risk_sizing.ticket_cap_source` journals which one bound it (`candidate` / `env` / `default`). Absent when the daemon has no cap |
| `dev` | deployer wallet address from the Jupiter asset record. The pipeline hard-skips devs holding a `sol:dlmm:blocklist:dev:<wallet>` Redis key and stores the value in position metadata so a rug close blocklists the dev for `DEV_BLOCKLIST_TTL_DAYS` (default 30d). **May be absent** — unknown deployer (fail-open) |
| `prior_closes` / `prior_net_pnl_sol` | pool memory summary from the monitor's close journal (`sol:dlmm:history:pool:<pool>`, last 10 closes / 30d), extended by accounting's proved recovered closes (finalized closes with no journal row; they carry no LP mark). **May be absent** — absent means no history (or non-Redis dedup backend), not a clean record. Negative net PnL = this pool cost us before |
| `prior_mark_pnl_sol` / `prior_cash_lower_sol` / `prior_cash_upper_sol` / `prior_pnl_basis` | how to read the pool memory. `prior_pnl_basis` is one of: `pre_swap_mark_only` (only the journal mark, an estimate), `matched_refund_cash` (`prior_net_pnl_sol` is verified wallet cash incl. matched refunds and fees), `matched_refund_cash_bounds` (verified cash interval `[prior_cash_lower_sol, prior_cash_upper_sol]`), `nonpositive_cash_upper_bound` (only an upper bound ≤ 0 is proved: a non-win, lower bound unknown). Missing values are unknown, never zero; intervals are never summed across pools |
| `is_pvp` + `pvp_rival_name` / `pvp_rival_mint` / `pvp_rival_pool` / `pvp_rival_tvl` / `pvp_rival_holders` / `pvp_rival_fees_sol` | same-symbol rival detection: an established token (≥500 holders, ≥30 SOL fees) sharing this ticker has its own live DLMM pool (≥$5k TVL) — a ticker war. Advisory flag, never a daemon reject. **Absent** = no rival found or check failed (fail-open); `pvp_checked` tells the two apart |
| `pvp_checked` | `true` when the rival search for this symbol returned an answer, so an absent `is_pvp` means no rival. **Absent** = the search failed or did not run (unknown). A failed rival-pool lookup still reads as no rival |
| `pool_created_at_ms` | pool creation time, unix milliseconds, from the discovery API's `pool_created_at`. Measurement only; the pipeline journals `signal.pool_age_min` from it. **Absent** = the API omitted it (unknown, never 0) |
| `volume_5m_usd` / `volume_30m_usd` / `volume_1h_usd` | absolute pool volume (USD) for each window this poll already read: pulse reads 5m on its page and 30m in the volatility re-read; casual/turnover read 30m. No mode reads 1h today. Measurement only, no gate reads them. **Absent** = that window was not read, never zero |
| `gmgn_smart_wallets` / `gmgn_kol_wallets` | GMGN holder quality (GMGN gate): count of smart-money wallets (proven profitable traders) and KOL/fund wallets currently holding. Higher = stronger conviction; 0 = nobody notable in yet. **May be absent** — fetch failed or gate disabled (fail-open); treat as unknown, never as zero |
| `gmgn_sniper_wallets` / `gmgn_bundler_wallets` | count of launch-sniper and bot-bundled-buy wallets holding — bot-farmed supply. High counts relative to `holders` = manufactured demand |
| `gmgn_rat_volume_pct` / `gmgn_bundler_volume_pct` | share of trade volume from insider ("rat") and bundler wallets, percent. High insider volume = exit liquidity risk. **Values above the daemon's caps never reach the payload** — candidates exceeding `GMGN_MAX_RAT_PCT` / `GMGN_MAX_BUNDLER_PCT` (default 40 each) are hard-rejected before emit; absent values still pass (fail-open) |
| `gmgn_top10_pct` | GMGN's top-10 holder supply share, percent (independent recheck of `top_holders_pct`) |
| `gmgn_dev_status` / `gmgn_dev_tokens_created` | dev wallet state (`creator_hold` = still holding, `creator_sell` = exited) and how many tokens this creator has launched before — a serial deployer (dozens+) is a rug-factory signal |

To deploy, the agent passes only the chosen pool to
`dlmm_pipeline.py --from-pool <pool> --audit`, which loads the exact record the
daemon delivered (memories journal, 30-minute window), skips re-screening (the
gates below already ran) and runs only the final live gates before deploy.
`--from-signal '<record>'` remains for manual use, but it too resolves to the
delivered record: an undelivered pool aborts (escape: `DLMM_FROM_SIGNAL_UNVERIFIED=1`)
and typed values that differ from the delivery are ignored and listed as drift.
In direct-deploy mode the daemon passes the **whole payload array** to
`--from-batch` instead and the pipeline does the picking.

## Screening already applied (agent can trust these)

Only pools passing **all** of these are emitted:

- SOL-paired; TVL ≥ mode floor; fee/TVL ≥ mode floor; daily fee ≥ mode floor
- `volatility > 0`, and `≤ 15` for every mode except pulse, which has no ceiling; organic ≥ mode floor (60 casual/multiday/pulse, 50 turnover); mcap ≥ mode floor; holders ≥ mode floor
- turnover mode only: TVL ≤ $150k; mcap ≤ $10M; base fee ≥ 1%; volume/TVL ≥ 3; swaps ≥ 20; unique traders ≥ 15 (30m window)
- pulse mode only: TVL ≤ $150k; mcap ≤ $10M; fee/**active**-TVL ≥ `PULSE_MIN_FEE_ACTIVE_TVL` (default 0.025, was 0.05); window volume ≥ $500 (5m window). It has no base-fee, volume/TVL, swap-count or unique-trader gate — it takes trending pools, not only high-fee oscillators — and no fee/TVL or daily-fee floor
- fee/TVL change ≥ −40% (all modes except pulse, which has no yield-decline gate); top-10 ≤ 60%; dev ≤ 20%
- no freeze/mint authority; no critical flags — and no `warning`-severity flags either, except in pulse, which gates on critical only
- `is_verified` not false — **except turnover and pulse**, where an unverified token is
  admitted with a score haircut and flagged via `unverified` (its thesis pools
  are never on the Jupiter strict list, so the hard gate rejected the mode's
  entire population; the holder/organic/concentration/authority/GMGN/audit
  gates carry the rug risk instead)
- (if enabled) not dumping: 5m > −5%, 1h > −15%, 6h > −12%, 24h > −25%
- (if enabled) Jupiter audit: bot holders ≤ 30%; pulse ≤ `PULSE_MAX_BOT_HOLDERS_PCT` (default 25) (fail-open when the audit is unavailable)
- lone-candidate conviction gate: a cycle producing exactly one fresh pool only
  emits it when `score ≥ LONE_MIN_SCORE` (default 50) — a weak solo candidate is
  held back (and un-deduped) so it can compete inside a future, richer batch

The agent still does final live checks (audit, portfolio slots, balance,
cooldowns — including the pool-level repeat-deploy cooldown — and learned
signal weights) before deploying.

## Robinhood Chain venue (`robinhood_pool_discovery`)

Enabled by `ROBINHOOD_ENABLED` (Phase 1: observe-only — batches journal to the
daemon log; `ROBINHOOD_WEBHOOK=true` forwards them with `source:
"robinhood_pool_discovery"` and the same envelope/HMAC transport). Payload is
an array of screened Uniswap v3 and v4 pools on Robinhood Chain (chain ID
4663). Never routed to `DEPLOY_CMD` — that pipeline is Solana-only; this venue
deploys through its own direct path (`robinhoodDeploy` → `uni_executor.js` for
v3, `uni_v4_executor.js` for v4 — docs/ROBINHOOD_CHAIN_PLAN.md Phases 2 and 7).
A candidate whose protocol has no executor configured
(`ROBINHOOD_EXECUTOR_CMD` / `ROBINHOOD_V4_EXECUTOR_CMD`) is excluded from the
deploy pick and stays observe-only.

```json
{
  "chain": "robinhood",
  "mode": "rh-fresh",
  "pool": "0xc187feb911997c06bc94903def113b677e6577c9",
  "dex": "uniswap-v3",
  "protocol": "v3",
  "name": "CALLIE / WETH 1%",
  "created_at": "2026-07-13T02:08:17Z",
  "age_minutes": 124.5,
  "base_address": "0x21028be78e8f521214d24328715c1a8aadbac5a8",
  "base_symbol": "CALLIE",
  "base_decimals": 18,
  "quote_address": "0x0bd7d308f8e1639fab988df18a8011f41eacad73",
  "quote_symbol": "WETH",
  "fee_pct": 1.0,
  "reserve_usd": 23794.0,
  "fdv_usd": 297000.0,
  "mcap_usd": 0,
  "volume_m15_usd": 1830.0,
  "tx_m15": 14,
  "fee_tvl_m15_pct": 0.0769,
  "volume_h1_usd": 7539.0,
  "volume_h24_usd": 7539.0,
  "fee_tvl_day_pct": 7.6,
  "tx_h1": 65,
  "buyers_h1": 20,
  "sellers_h1": 12,
  "change_m5_pct": 1.2,
  "change_h1_pct": 231.0,
  "score": 62.4,
  "holders": 160,
  "gmgn_sell_tax_pct": 0,
  "gmgn_buy_tax_pct": 0,
  "gmgn_open_source": false,
  "gmgn_launchpad": "noxa",
  "gmgn_smart_wallets": 0,
  "gmgn_bundler_wallets": 85,
  "gmgn_rat_volume_pct": 0,
  "gmgn_bundler_volume_pct": 27.98,
  "gmgn_top10_pct": 17.3,
  "gmgn_dev_status": "creator_close",
  "is_copycat": true,
  "copycat_count": 2
}
```

Field notes:

- `is_copycat` / `copycat_count` — set only when two or more candidates in the
  SAME batch share a ticker (both fields omitted otherwise). Advisory, like the
  Solana venue's `is_pvp`: it never rejects, but the autonomous picker demotes
  copycats below any clean candidate. Detection is intra-batch (same-cycle);
  cross-cycle same-symbol launches aren't correlated.
- `fee_tvl_day_pct` — projected daily fee/TVL %, computed as
  `volume_h1 x 24 x fee_pct / reserve` (GeckoTerminal exposes no fee field;
  v3 fees are deterministic).
- `volume_m15_usd` / `tx_m15` / `fee_tvl_m15_pct` — the LIVE 15-minute window,
  the port of Solana pulse's short-window gates. `fee_tvl_m15_pct` is
  window-scoped, **not** annualized: it is the fee the whole pool paid its LPs
  in the last 15 minutes as a percent of reserve, so it reads three orders of
  magnitude below `fee_tvl_day_pct` and the two must never be compared. The
  ladder modes gate on all three; the older modes leave them zero-disabled.
- `holders` + all `gmgn_*` — enrichment, absent on fetch failure (fail-open);
  treat missing as unknown, never zero.
- `protocol` — `"v3"` or `"v4"`. For v4 the `pool` field is the bytes32
  poolId (pools live inside the singleton PoolManager; there is no per-pool
  contract) and `dex` is `"uniswap-v4"`.
- `hook` — v4 hook address, omitted when hookless. Always omitted today:
  hooked pools and dynamic-fee pools are hard-rejected at screen time (a hook
  can block or skim withdrawals), so the field only appears if that gate is
  ever relaxed.
- Screening already applied: Uniswap v3/v4 quoted in WETH, USDG or (v4)
  native ETH; v4 hooked/dynamic-fee pools rejected; age 10m–24h;
  reserve $8k–$500k; fee tier ≥ 0.25%; fee pace ≥ 5%/day; ≥30 txns and ≥12
  buyers in h1; a "many buys, zero sells" pool is rejected (honeypot shape);
  FDV $20k–$50M; momentum gates (same thresholds as the Solana venue);
  Blockscout holders ≥ `ROBINHOOD_MIN_HOLDERS`; GMGN rat/bundler caps; GMGN
  contract security **hard-rejects on positive** honeypot/blacklist/sell-tax
  detection (unknown/null passes — one of the venue's two fail-closed
  divergences; the other: a v4 pool whose hook metadata cannot be resolved
  from the gateway is dropped for the cycle rather than assumed hookless).
