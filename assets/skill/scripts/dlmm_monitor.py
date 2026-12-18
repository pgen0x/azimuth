#!/usr/bin/env python3
import sys
import json
import time
import signal
import subprocess
import os
import re
import shlex
import math
import urllib.request
from decimal import Decimal
from local_indicators import check_local_indicators
from tz_util import local_date_str, local_time_str
import dlmm_exit_profile as exit_profile
from dlmm_card import md_table

# main() rebinds p1_pos per position (exit_profile.is_p1). This module default keeps the
# legacy rule chain for any code that runs a slice of main() outside it.
p1_pos = False

METEORA_PORTFOLIO_API = "https://dlmm.datapi.meteora.ag/portfolio/open"

# Resolved from this file's own location (<profile>/skills/solana-dlmm/scripts/) so the
# script works whether it's a copy or a symlink into a Hermes profile — no install-time
# path rewrite needed.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(SCRIPT_DIR)))
from dlmm_redis_env import ensure_redis_auth  # noqa: E402
ensure_redis_auth(PROFILE_DIR)  # redis-cli children authenticate even outside the monitor loop

# Every executor child inherits a bounded V8 heap (see dlmm_node_env).
from dlmm_node_env import EXECUTOR_HEAP_MB, cap_node_heap  # noqa: E402

cap_node_heap(os.environ)

def get_wallet_address():
    try:
        with open(os.path.join(PROFILE_DIR, ".env")) as f:
            for line in f:
                if line.startswith("SOLANA_PUBLIC_KEY="):
                    return line.split("=", 1)[1].strip().strip('"\'')
    except Exception:
        pass
    return None

def position_bin_bounds(pos_addr, pool, pnl_data=None):
    """Resolve this position's range without treating Redis entry guesses as bounds.

    Portfolio pool aggregates omit position bounds. Prefer the per-position
    response when available, otherwise use the executor's exact-position entry
    record: it persists the same bin limits passed to the mint transaction.
    Re-centering creates a new position, so its old parent's limits cannot apply.
    """
    if isinstance(pnl_data, dict) and pnl_data.get("success") is not False:
        lower, upper = pnl_data.get("lower_bin"), pnl_data.get("upper_bin")
        if type(lower) is int and type(upper) is int and lower <= upper:
            return lower, upper
    if not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", pos_addr):
        return None, None
    try:
        with open(os.path.join(PROFILE_DIR, "memories", "dlmm_entries", pos_addr + ".json"),
                  encoding="utf-8") as entry_file:
            entry = json.load(entry_file)
        if not isinstance(entry, dict) or entry.get("position") != pos_addr or entry.get("pool") != pool:
            return None, None
        center, below, above = (entry.get(key) for key in ("entry_bin", "bins_below", "bins_above"))
        if all(type(value) is int for value in (center, below, above)) and below >= 0 and above >= 0:
            return center - below, center + above
    except (OSError, ValueError):
        pass
    return None, None


def verified_risk_mark(data, pool, position, now):
    """Accept only a fresh, self-consistent native mark for this exact position."""
    if not isinstance(data, dict) or data.get("success") is not True:
        return False
    if (data.get("source") != "onchain_sol_inventory" or data.get("pool") != pool
            or data.get("position") != position or data.get("pnl_currency") != "SOL"):
        return False
    for key in ("pnl_pct", "pnl_sol", "observed_at", "unclaimed_fees_sol"):
        value = data.get(key)
        if type(value) not in (int, float) or not math.isfinite(value):
            return False
    if not -5 <= now - data["observed_at"] <= 30:
        return False
    amounts = [data.get(key) for key in ("deposit_lamports", "value_lamports_upper")]
    if not all(isinstance(v, str) and re.fullmatch(r"[0-9]{1,16}", v) for v in amounts):
        return False
    deposit, value = map(int, amounts)
    if not 0 < deposit <= 2**53-1 or not 0 <= value <= 2**53-1:
        return False
    if not 0 <= data["unclaimed_fees_sol"] <= value/1e9 + 1e-9:
        return False
    if (not math.isclose(data["pnl_sol"], (value-deposit)/1e9, abs_tol=1e-12)
            or not math.isclose(data["pnl_pct"], (value-deposit)/deposit*100, abs_tol=1e-9)):
        return False
    active, lower, upper = (data.get(key) for key in ("active_bin", "lower_bin", "upper_bin"))
    return (all(type(v) is int for v in (active, lower, upper)) and lower <= upper
            and type(data.get("in_range")) is bool and data["in_range"] == (lower <= active <= upper))


def record_close_bin_observation(mark, pool, position, reason, decision_at):
    """Save existing native inventory after a close attempt, without delaying signing.

    This is a decision-time observation, never proof of a landed close. A reader
    must join finalized close evidence and respect both observation/record times.
    """
    try:
        if not verified_risk_mark(mark, pool, position, decision_at):
            return False
        observation = mark.get("bin_observation") or {}
        bins = observation.get("bins")
        if (type(observation.get("version")) is not int or observation["version"] != 1
                or not isinstance(mark.get("funding_signature"), str) or not mark["funding_signature"]
                or type(observation.get("sol_is_x")) is not bool
                or type(observation.get("bin_step")) is not int or not 0 < observation["bin_step"] <= 10000
                or not isinstance(bins, list) or not 0 < len(bins) <= 70
                or len(bins) != mark["upper_bin"]-mark["lower_bin"]+1):
            return False
        for index, item in enumerate(bins):
            if (type(item.get("id")) is not int or item["id"] != mark["lower_bin"]+index
                    or any(not isinstance(item.get(k), str) or not re.fullmatch(r"[0-9]{1,39}", item[k])
                           for k in ("liquidity_raw", "x_raw", "y_raw", "fee_x_raw", "fee_y_raw"))):
                return False
        row = {k: mark[k] for k in ("position", "pool", "source", "observed_at", "funding_signature",
               "deposit_lamports", "value_lamports_upper", "active_bin", "lower_bin", "upper_bin",
               "pnl_sol", "pnl_pct", "bin_observation")}
        row.update(version=1, recorded_at=time.time(), decision_at=decision_at,
                   close_reason=str(reason)[:500], basis="native_position_inventory_before_close_attempt; not_finalized_exit")
        serialized = json.dumps(row, allow_nan=False)+"\n"
        directory = os.path.join(PROFILE_DIR, "memories")
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "dlmm_close_bin_observations.jsonl"), "a", encoding="utf-8") as out:
            out.write(serialized)
        return True
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False  # Telemetry must not change close handling or its verdict.


# Opt-in research shadow (DLMM_SHADOW_EXITS=1). Frozen variants from exit-tail and
# gap-entry that history cannot promote; they need forward evidence, so each live
# position records, once per variant, the first tick a variant WOULD have acted
# and the mark at that tick. It never changes a decision: it uses values queued during the tick
# and flushes after all risk/close handling, with no RPC/API call and no return value.
# Later analysis joins memories/dlmm_shadow_exits.jsonl to realized_sol.
SHADOW_EXITS_FILE = "dlmm_shadow_exits.jsonl"
SHADOW_GIVEBACK_VARIANTS = {"give_0.5_1.0": (0.5, 1.0)}   # (peak arm %, giveback %), trailing TP not armed
SHADOW_HALF_BOT_PCT = 21.0                                 # half_bot21: entry would have been half-sized


def shadow_exit_observe(position, mode, pnl_pct, pnl_sol, peak_pnl, trailing_active, signal,
                        observed_at=None):
    """Post-risk, opt-in first-trigger journal; at-most-once marker claims.

    No journal scan or marker pruning. A claim is not proof of a persisted row:
    a crash/failed write can lose an observation, which must remain unknown.
    """
    if os.environ.get("DLMM_SHADOW_EXITS") != "1":
        return None
    import hashlib, stat
    from dlmm_research_io import research_writer, research_write
    marker_dir_name = "dlmm_shadow_exits.d"
    max_bytes = 64 * 1024 * 1024

    def event_id(variant):
        return hashlib.sha256(f"{position}|{variant}".encode()).hexdigest()[:32]

    try:
        if not isinstance(position, str) or not re.fullmatch(r"[A-Za-z0-9:._-]{1,64}", position):
            return None
        now = time.time() if observed_at is None else observed_at
        base = dict(position=position, mode=mode if isinstance(mode, str) and len(mode) <= 16 else None, ts=now)
        proposed = []
        bot = signal.get("bot_holders_pct") if isinstance(signal, dict) else None
        known = isinstance(bot, (int, float)) and not isinstance(bot, bool) and math.isfinite(bot)
        proposed.append(dict(base, variant="half_bot21", fired=(bot >= SHADOW_HALF_BOT_PCT) if known else None,
                             bot_holders_pct=bot if known else None))
        numbers = all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                      for v in (pnl_pct, peak_pnl))
        for variant, (arm, drop) in SHADOW_GIVEBACK_VARIANTS.items():
            if numbers and trailing_active is not True and peak_pnl >= arm and peak_pnl - pnl_pct >= drop:
                proposed.append(dict(base, variant=variant, fired=True, mark_pct=pnl_pct, peak_pct=peak_pnl,
                                     mark_sol=pnl_sol if isinstance(pnl_sol, (int, float)) and not isinstance(pnl_sol, bool)
                                     and math.isfinite(pnl_sol) else None))
        memory = os.path.join(PROFILE_DIR, "memories")
        markers = os.path.join(memory, marker_dir_name)
        # lstat rejects a symlink directory even on the dedup fast path. The fd
        # and relative marker opens also protect against a directory replacement
        # between lstat and claim. No entry is ever removed here.
        try:
            if not stat.S_ISDIR(os.lstat(markers).st_mode):
                raise OSError('marker_not_directory')
        except FileNotFoundError:
            pass
        proposed = [r for r in proposed if not os.path.lexists(os.path.join(markers, event_id(r["variant"])))]
        if not proposed:
            return None
        os.makedirs(markers, mode=0o700, exist_ok=True)
        marker_fd = os.open(markers, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            proposed = [dict(row, event_id=event_id(row['variant'])) for row in proposed]
            payloads = [(row['event_id'], (json.dumps(row, allow_nan=False) + "\n").encode())
                        for row in proposed]
            with research_writer(os.path.join(memory, SHADOW_EXITS_FILE),
                                 sum(len(data) for _, data in payloads), max_bytes) as fd:
                rows = []
                for ident, data in payloads:
                    try:
                        os.close(os.open(ident, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                         0o600, dir_fd=marker_fd))
                    except FileExistsError:
                        continue
                    rows.append(data)
                if rows:
                    research_write(fd, b"".join(rows))
        finally:
            os.close(marker_fd)
    except Exception as error:
        print('SHADOW_EXIT_OBSERVATION_ERROR ' + type(error).__name__)
    return None


def flush_tick_observers(pending):
    """Only called after ALL positions have completed risk/close handling."""
    for kind, args in pending:
        try:
            if kind == 'shadow':
                shadow_exit_observe(*args)
            elif kind == 'geometry':
                from dlmm_geometry_shadow import observe as geometry_observe
                geometry_observe(PROFILE_DIR, *args)
            elif kind == 'inventory':
                from dlmm_inventory_shadow import record as inventory_shadow_record
                inventory_shadow_record(PROFILE_DIR, *args)
            elif not record_close_bin_observation(*args):
                print('CLOSE_BIN_OBSERVATION_ERROR unmeasured')
        except Exception as error:
            print('TICK_OBSERVATION_ERROR ' + type(error).__name__)


def observed_fee_yield(data):
    """Unknown yield cannot become an observed zero or trigger a low-yield exit."""
    if not isinstance(data, dict) or data.get("fee_per_tvl_24h_available") is False:
        return None
    raw = data.get("fee_per_tvl_24h")
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return None
    try:
        value = float(raw)
    except (ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


# The young in-range stop-loss grace needs the 24h fee rate. Native-first valuation skips the
# per-position indexed read that used to supply it, so the SL branch fetches it on its own, bounded,
# and only for that non-emergency decision. A failed or unknown read grants no grace. The bound is the
# base read's own 30 s (run_command_json's default): a shorter one would close where the base deferred.
SL_GRACE_FEE_TIMEOUT_SECS = 30


def sl_grace_fee_context(data):
    """(fee_per_tvl_24h, available) from an indexed per-position read; (0.0, False) when unknown."""
    if not isinstance(data, dict) or data.get("success") is False:
        return 0.0, False
    fee = observed_fee_yield(data)
    return (fee, True) if fee is not None else (0.0, False)


def get_meteora_portfolio_positions(wallet_address, *, timeout=15):
    """Returns dict keyed by position address using Meteora Portfolio HTTP API.
    More reliable than DLMM SDK getAllLbPairPositionsByUser which requires fully initialized bin arrays."""
    try:
        url = f"{METEORA_PORTFOLIO_API}?user={wallet_address}"
        req = urllib.request.Request(url, headers={"User-Agent": "dlmm-lp/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
        sol_price_usd = float(data.get("solPrice") or 0.0)
        result = {}
        for pool_data in (data.get("pools") or []):
            pool_addr = pool_data.get("poolAddress")
            oor_set = set(pool_data.get("positionsOutOfRange") or [])
            positions = pool_data.get("listPositions") or []
            # Pool aggregates are position metrics only for a single position.
            # Otherwise preserve discovery but require the per-position fallback.
            pnl_sol = pool_data.get("pnlSol")
            pnl_pct = pool_data.get("pnlSolPctChange")
            deposit = float(pool_data.get("totalDepositSol") or 0)
            if pnl_pct is None and pnl_sol is not None and deposit > 0:
                pnl_pct = float(pnl_sol) / deposit * 100
            if len(positions) != 1:
                pnl_pct = pnl_sol = None
            if pnl_pct is not None and not math.isfinite(float(pnl_pct)):
                pnl_pct = None
            for pos_addr in (pool_data.get("listPositions") or []):
                result[pos_addr] = {
                    "position": pos_addr,
                    "pool": pool_addr,
                    "is_out_of_range": pos_addr in oor_set,
                    "pnl_pct": float(pnl_pct) if pnl_pct is not None else None,
                    "pnl_sol": float(pnl_sol) if pnl_sol is not None else None,
                    "pnl_currency": "SOL",
                    "fee_per_tvl_24h": observed_fee_yield({"fee_per_tvl_24h": pool_data.get("feePerTvl24h")}),
                    "pool_price": float(pool_data.get("poolPrice") or 0.0),
                    "bin_step": float(pool_data.get("binStep") or 0.0),
                    "unclaimed_fees_sol": float(pool_data.get("unclaimedFeesSol") or 0.0),
                    "balances_sol": float(pool_data.get("balancesSol") or 0.0),
                    "updated_at": pool_data.get("updatedAt"),
                    "sol_price_usd": sol_price_usd,
                }
        return result, None
    except Exception as e:
        return None, str(e)

# Fallback only — SOUL.md section 9 "Hard Stop-Loss" overrides at runtime.
# -8.0 since 2026-08-12 (was -25.0, itself widened from -12.0 on 2026-07-19).
# The -25 rested on tail defense living in the FAST rails — the rug velocity
# gate, the downside-OOR fuse, the sustained-downtrend exit — with the SL as a
# deep backstop. Measured over the 24h to 2026-08-12, that assumption failed:
# the downtrend rail needs a 1h trend to confirm, which is slower than the dump
# it exists to catch, so it fired at PnL -15.64% and -8.34% on a rule written
# for -5%. Between -5% and -25% nothing closed unconditionally. Six closes
# produced the entire day's loss while 33 others returned ~0.
# -8.0 is an unconditional floor with no confirmation leg — that is the point:
# an unconditional floor is what the fast rails were standing in for and could
# not deliver. Treat -8.0 as calibrated, not proven.
# Was -12.0 from 2026-08-26 to 2026-08-31, on a misread code default (-50%)
# rather than a live-traded threshold. Restored to -8.0. This constant is a FALLBACK only — SOUL.md
# section 9 "Hard Stop-Loss" governs at runtime and already reads -8.0, which
# is why live closes journal "Hard Stop-Loss hit (-10.07% <= -8.0%)" while this
# line said -12. Aligning the two so a profile without a SOUL.md does not
# silently trade a floor 4 points wider than every calibration note here
# assumes.
STOP_LOSS_PCT = -8.0
TAKE_PROFIT_PCT = 50.0
MAX_OOR_MINUTES = 30
# Asymmetric OOR (2026-07-19): the two OOR directions mean OPPOSITE things for
# a SOL-side ladder and must not share a fuse. OOR-above = the position is
# 100% SOL, PnL frozen, nothing decaying — the long fuse is fine. OOR-below =
# every bin filled, the position is a full token bag losing value every tick —
# community consensus is "sell everything immediately". This fast fuse
# replaces the 30m wait on the downside only; the one-shot green-candle
# recovery grace still applies on top of it.
OOR_DOWNSIDE_MAX_MINUTES = 5
# Turnover fast-cycle: an OOR turnover position is idle
# fee-capture capital, so it re-centers after minutes — not the multi-hour
# patience of the thesis modes. The 20s monitor loop makes this cadence real.
# 2 -> 5 on 2026-08-12: the 21-close sample that justified it (all fired at
# 2.1-2.2m, averaged near flat) was an aggregate mean that hid tail
# variance. 2026-08-21: URANUS-SOL rode the full unconditional 5.2m and
# realized -8.5% of ticket — this IS the token-side "falling
# bag" direction (turnover_max_oor_minutes governs oor_token_side, see the
# oor_limit_minutes selection below), so letting it ride 5m rather than
# cutting near 2m converts idle-capital churn into a directional loss
# whenever the drift is real instead of noise. 5 -> 3: keeps most of the
# round-trip-avoidance upside without riding a real dump for 5 minutes.
TURNOVER_MAX_OOR_MINUTES = 3
# ...but that fuse was applied to BOTH directions, which is the mistake the
# thesis modes already fixed with OOR_DOWNSIDE_MAX_MINUTES. SOL-side OOR is
# frozen SOL — nothing decays — so the fuse only trades an immediate re-pin
# against the chance price walks back INTO range (fees resume) or keeps
# running (pump-out). Measured over the 24h to 2026-08-10: turnover's six
# SOL-side OOR closes averaged +0.01% — it exits before a single fee accrues —
# while waiting 5m on the same event measured +0.04% and the pumps held
# instead of cut averaged +0.38% (n=10). Token-side keeps
# the 2m fuse: there the position IS a falling token bag.
TURNOVER_SOL_SIDE_OOR_MINUTES = 5
# Turnover rebalance circuit breaker: re-centers stop once the pool's cumulative
# realized PnL across rebalance closes (24h window) drops below this many SOL.
# Was -0.05 while the count backstop sat at 20/24h; neither ever fired. Measured
# over the 24h to 2026-08-14: the worst single pool's whole re-center run lost
# well short of -0.05, so a -0.05 floor cannot be reached before the run ends on
# its own. Set below the observed per-pool damage so it stops a losing pool
# DURING the run rather than after it.
TURNOVER_CB_LOSS_SOL = -0.015
# ...and the count is now a real guard, not a backstop. A turnover pool's
# re-center run reads as a ladder of crumbs ending in one full-size loss: over
# the 24h to 2026-08-14, five of the six pools entered more than once had their
# LARGEST loss as the LAST entry (OnlyMarms -0.43 +3.23 -0.07 +0.10 -2.80;
# Niles -0.77 +2.90 -4.48; cc +0.14 -4.57; MARIO64 -0.03 -5.21). The re-pin is
# a bid resting under a market: while the pool oscillates it earns ~0.1%, and
# when the pool finally trends it hands back 4-5% at once. Bounding the run
# bounds how many times we offer that trade. 3/24h is the smallest budget that
# still lets an oscillating pool re-pin through a normal day.
TURNOVER_RECENTER_STRIKES = 3
# Exhausting the strikes cools the POOL, not just the symbol — the symbol
# cooldown is as short as 15m after a profitable exit, and the daemon would
# re-signal the same pool straight back into a fresh run. Matches the
# pipeline's own repeat-deploy churn guard
# (dlmm_pipeline.py: 3 deploys/24h -> 12h pool cooldown), which never saw these
# runs because a monitor re-center never passes through the deploy path.
TURNOVER_STRIKE_COOLDOWN_HOURS = 12
# Stale-ticket re-pin (2026-08-17). The tight modes have a hole no rule can
# speak into: in range, pool still advertising yield, and a peak that never
# reached the ratchet trigger. Every other rail needs a condition that state
# does not meet — the OOR fuse needs OOR, the low-yield bar is
# MIN_FEE_TVL_24H_TIGHT_LIMIT (5%) against pools reading 20-35%, fee-pace-death
# cannot fire before 75m (FEE_STALL_MIN_AGE_MINUTES 45 + a 30m window), and the
# ratchet needs TURNOVER_TRAILING_TRIGGER_PCT. So the ticket sits until the
# -2.5% downtrend rail, which is a LOSS rule doing a STALENESS rule's job:
# WOFL-SOL sat 94.0m and MEOW-SOL 73.8m in exactly that state, both left at
# -2.65% / -2.82%, both still reading fee/TVL above 19% at close.
# 60m is where the mode's own outcomes stop improving — median PnL by hold
# bucket over 457 turnover closes (the phantom -100% API reads excluded) runs
# +0.13% (<30m) / +0.24% (<60m) / +0.10% (<120m) / -0.19% (>=120m), win rate
# 68.4 / 69.7 / 51.3 / 42.9. A 60m bar cannot touch the two best buckets — they
# closed on their own before it — so its whole blast radius is the 67 closes
# (14.5%) that ran past 60m, whose combined realized PnL is slightly negative.
# NOT an exit: the reason string carries no loss or income-death keyword, so a
# PROFITABLE close routes straight back through is_turnover_churn and re-pins at
# the current bin, while a losing one takes the normal exit + cooldown. That
# asymmetry is the existing churn leg, not new plumbing. What it does spend is
# the shared re-center budget (TURNOVER_RECENTER_STRIKES), which is deliberate:
# a pool being re-pinned on age is making the same offer as one re-pinned on
# drift, and 3/24h should ceiling both together.
TURNOVER_MAX_HOLD_MINUTES = 60
SOL_MINT = "So11111111111111111111111111111111111111112"
DEFAULT_DEPLOY_SOL = 0.5
TRAILING_TRIGGER_PCT = 5.0
TRAILING_DROP_PCT = 1.5
# Turnover trailing TP (2026-07-28), mode-scoped. The thesis-mode 5.0/1.5 pair is
# sized for price moves; a fee-capture position's whole win lives in the 1-2.5%
# band, so a 5% trigger never arms and the mode's only profitable exit becomes an
# upside-OOR pump-out. That starves is_turnover_churn (which requires
# realized_sol > 0) and collapses the cadence back to the cooldown path. Values
# sit inside the observed fee-capture win band (peaks ~1.45% giving back to
# ~0.64%), a pair that supports ~30 closes/day. Turnover also skips the fee/TVL trigger scaling below: its
# income is fee_pct x churn, not price, so a yield-scaled price trigger is the
# wrong axis — and that scaler's 2.0 floor would swallow a 1.2 trigger anyway.
TURNOVER_TRAILING_TRIGGER_PCT = 1.2
TURNOVER_TRAILING_DROP_PCT = 0.6
MIN_FEE_TVL_24H_LIMIT = 1.0
# ...and 1.0% is a solvency bar, not an earning bar: at that pace a position pays
# back 1% of TVL a day, of which our share is our liquidity over the pool's. A
# fee-capture ticket earns by turning over (median hold was 33m, 27 closes/24h).
# Slots were never the constraint here: the 24h to 2026-08-14 logged ZERO "Max positions reached"
# aborts and 196 cycles of "already exposed to all winners", so throughput is
# bounded by how long each ticket sits, and 11 of 27 closes sat past 54m. This
# bar is what ends that sit. Tight-scoped, not global: a multiday ticket is
# supposed to hold through a slow window, a fee-capture one is not. Set below
# 7% because the exit also has the fee-pace-death rail underneath it, which reads realized SOL rather than the pool's advertised ratio.
MIN_FEE_TVL_24H_TIGHT_LIMIT = 5.0
MIN_AGE_BEFORE_YIELD_CHECK = 60.0
# ...but 60m was calibrated on modes that enter a pool with hours of history.
# Pulse enters off a 5-MINUTE trending window, so its grace is more than an
# order of magnitude longer than the signal it acted on: a pulse pool not paying
# by 30m was never screened as a slow starter, it was screened as busy and
# stopped. Measured on the pulse-only book of 2026-08-12/13 — Solana turnover
# went off at 08-12 09:42 and the median hold ran 4.7m -> 60.9m -> 136.8m — the
# long holds sat under the 1.0% fee/TVL bar with nothing else able to fire (in
# range, PnL inside the trailing trigger, so no OOR fuse and no ratchet).
# ASTEROID-SOL read 0.63% at 54m with no exit rule available until minute 60.
# No hard max-hold accompanies this: both closes past 300m in the journal are
# winners (+1.13% mean), so length is not the defect — earning nothing is.
PULSE_MIN_AGE_BEFORE_YIELD_CHECK = 30.0
# Opt-in A/B canary (PULSE_HOLD_CANARY=1, default off): half of pulse positions,
# chosen by a deterministic hash of the position id, get this yield-check grace
# instead of the SOUL.md value. Nothing else changes. Spec and kill rules:
# .orchestra/results/pulse-hold-canary-spec.md (not in the repo).
PULSE_HOLD_CANARY_MINUTES = 60.0


def pulse_hold_canary_arm(position):
    """'A'/'B' while PULSE_HOLD_CANARY=1, else None. Stable for a position id."""
    if os.environ.get("PULSE_HOLD_CANARY") != "1" or not isinstance(position, str) or not position:
        return None
    import hashlib
    return "B" if int(hashlib.sha256(position.encode()).hexdigest()[:8], 16) % 2 == 1 else "A"


def hold_canary_arm(meta, position):
    """The canary arm journaled on a close: None for non-pulse and for p1 positions."""
    if meta.get("mode") != "pulse" or exit_profile.is_p1(meta):
        return None
    return pulse_hold_canary_arm(position)


def yield_grace_minutes_for(meta, position, pulse_minutes, default_minutes):
    """Yield-check grace for one position; arm B of the canary is the only change.
    P1 supersedes the canary (2026-12-04): a p1 position has no yield check, so it is
    never assigned an arm (see hold_canary_arm)."""
    if meta.get("mode") != "pulse":
        return default_minutes
    return PULSE_HOLD_CANARY_MINUTES if pulse_hold_canary_arm(position) == "B" else pulse_minutes
# Exit-side liquidity floor. Below the $10k entry TVL gate on purpose — only fires
# when a pool's liquidity DRAINS after entry (the "can't exit cleanly" scenario).
MIN_EXIT_LIQUIDITY_USD = 7000.0
# Emergency SL floor sits this far below the configured hard SL. Below the floor the
# close bypasses the age grace, AI holds, indicator timing, and even --report-only.
EMERGENCY_SL_BUFFER_PCT = 3.0
# Any Portfolio-API PnL at or below this is a suspect read, not a market event: the
# API returns pnlPctChange=-100 for positions it hasn't indexed yet (fresh deploy or
# same-pool re-entry) — observed live as healthy positions force-closed and booked
# as total losses while their on-chain close txs returned full funds. A suspect read
# must be confirmed by the independent executor `pnl-onchain` before close rules act on
# it; if the executor can't answer either, the position is skipped for one tick and
# only a second consecutive suspect tick is allowed through.
SUSPECT_PNL_PCT = -90.0
SUSPECT_PNL_RETRY_TTL_SECS = 300
# The legacy executor `pnl` reads the same not-yet-indexed API, so both
# sides agreed on -100.00% three times in 48h (2026-08-17..18) and the EMERGENCY SL
# closed three healthy positions at age 0.0-0.1m. Every one returned its full deposit
# on-chain (deposit == withdrawal, nothing realized) while the journal booked
# three full-size losses that never happened — money the stats, the weight learner and the
# daily book all then treated as real. Under this age an unverified catastrophic
# read remains a skipped tick. A complete native inventory/funding proof can now
# confirm a genuine loss even during this grace period.
SUSPECT_PNL_MIN_AGE_MINUTES = 3.0
# Trailing TP must lock at least this much (≈ round-trip swap cost) to count as a
# take-profit. Below it, a floor breach gets one-tick gap-through grace first.
TRAILING_MIN_LOCK_PCT = 0.3
# Fast-out velocity exit: while the trailing TP is armed and the position still
# holds at least the minimum lock, a 5m dump this steep closes IMMEDIATELY
# instead of waiting for the ratchet-floor breach — dumps gap through the floor
# between 20s ticks and turn peaked winners into booked losses.
FAST_EXIT_M5_PCT = -3.0
# ...and the same velocity read is the right trigger when the position is already
# UNDERWATER, which is where it used to be forbidden (the rule above requires an
# armed trailing TP and a position still in profit). Measured over 7d of live
# closes: the `downtrend` bucket is the single biggest real loss maker — 9 closes,
# 0% win rate, net negative — and it books an average -4.82% against triggers of
# -2.5%/-3.0%, because a one-sided SOL position that is underwater IS a token bag
# and the close swaps it out at the bottom of the move. This leg does not wait for
# the level; it fires while the pool is still moving. Tight modes only: their whole
# band is 1.2%, so a -3% 5m candle against a -1.5% position is not noise there,
# whereas a thesis-mode position is sized to sit through exactly that.
FAST_EXIT_UNDERWATER_PNL_PCT = -1.5
# Peak-giveback stop — the gap under the trailing TP. A tight-mode position only
# arms the ratchet at TURNOVER_TRAILING_TRIGGER_PCT (1.2%), so everything that
# peaks between here and there has NO downside rail at all until the downtrend
# leg at -2.5%/-3%. That gap is where the losers live: of the four worst closes in
# the 24h to 2026-08-19, three peaked at +0.51%/+0.75%/+0.76% and were booked at
# -4.12%/-3.32%/-3.27%. Over 7d the rule below would have fired on 8 of the 12
# closes worse than -1% against 2 eventual winners that dipped that far and
# recovered — roughly a 12:1 trade by realized value.
# Deliberately NOT a take-profit: the giveback lands near flat, well under
# TRAILING_MIN_LOCK_PCT, so it must never route through the TP/cooldown path.
# Widened 0.5/1.5 -> 2.5/2.5 on 2026-08-26: the 08-19 sample that motivated the
# tight version was a 12:1 edge, but later 24h/7d closes showed the opposite on
# Sue-SOL/Token-SOL/PANTS-SOL — the same pool re-pinned, stopped on a dip that
# then reversed into a large win. A +3% arm would have held them; 2.5/2.5 moves
# partway there.
# Re-tune again once enough post-change closes accumulate to judge the swap.
GIVEBACK_ARM_PCT = 2.5
GIVEBACK_DROP_PCT = 2.5
# Sustained-downtrend exit: an underwater position whose token is in a steady 1h
# decline closes early instead of riding to the SL floor (spurdo: -7.45% at the
# last cron HOLD, hard SL -17.22% ten minutes later, -21.13% booked after swap
# slippage). Both thresholds must trip; missing DexScreener data never fires it.
DOWNTREND_1H_PCT = -5.0
DOWNTREND_PNL_PCT = -5.0
# ...but -5% is the wrong tolerance for the tight-trailing modes. turnover and
# pulse bank inside a 1.2-2.5% band (TURNOVER_TRAILING_TRIGGER_PCT), so one
# -5.5% downtrend close costs 3-5 wins to repay — and it is the same
# is_tight_tp_pos set that already gets its own trailing pair for that reason.
# Measured 2026-08-08..08-13 on the live book: of 18 closes held past 120m, 15
# left via fee-pace-death / low-yield / OOR and landed near flat (one +3.41% at
# 231m), so length is not the defect. The 3 that left through THIS rule booked
# three losses that together exceeded every gain in the 30-120m buckets, each
# several times the average turnover churn gain. MARIO64-SOL
# (2026-08-13, 170m, -5.21%) is the shape: fee/TVL 15.1% so low yield could not
# fire, in range so no OOR fuse, peak under the 1.2% trigger so the ratchet never
# armed — no rule could speak until -5%. The 1h leg stays at -5%: that threshold
# states the token is bleeding, and only our tolerance for it is mode-scoped.
DOWNTREND_PNL_TIGHT_PCT = -2.5
# ...and a PnL-only leg that needs no trend confirmation. Requiring BOTH legs
# made this rail structurally slower than what it guards against: an hour of
# price history cannot confirm a dump that is minutes old, so the rule written
# for -5% actually fired at -15.64% and -8.34% in the 24h to 2026-08-12, and
# the DexScreener fail-open meant a missing h1 disarmed it entirely. This leg
# fires on the position's own PnL alone, which is always known. Set between
# DOWNTREND_PNL_PCT and the hard SL so the ordering is: confirmed downtrend at
# -5%, unconfirmed at -6%, unconditional floor at -8%. It stays non-emergency
# and keeps the "dump" routing (2h cooldown, no re-center) — the SL below is
# still the backstop that no hold can defer.
DOWNTREND_PNL_ONLY_PCT = -6.0
# ...and the tight modes need their own value here too, for the same reason they
# needed one above — but this is the leg that actually bites. Measured on the 24h
# to 2026-08-14: all four downtrend closes left through the CONFIRMED leg, and
# every one fired with h1 already at -12.8 / -18.1 / -22.2 / -23.9%. The -2.5%
# tight tolerance never got to speak: a one-sided SOL position moves ~1/5 of the
# token, so PnL crosses -2.5% long before DexScreener's h1 window has aggregated
# the decline that authorises the close. Booked PnL was -2.80 / -4.48 / -4.57 /
# -5.21% against a win band of 1.2-2.5% — those 4 closes outweighed the other
# 23 combined, i.e. the whole day's loss. Only the PnL leg is
# knowable in real time, so for the tight modes it is the primary rail, not the
# fallback: unconfirmed at -2.5% fires first, the confirmed leg at -2.5% only when
# h1 happens to arrive early enough to matter, the -8% floor unchanged. Tightened
# from -3.0 on 2026-08-30 per the daily proposal cron: "downtrend dump,
# unconfirmed" was the worst non-thin exit rule over the preceding 7d (16 closes,
# 0% win rate, net negative) and none of those 16 recovered before -3%.
DOWNTREND_PNL_ONLY_TIGHT_PCT = -2.5
# OOR-upside profit lock: above range the position is fully converted to SOL
# (PnL frozen, fees stopped); at or above this banked gain, close immediately
# instead of riding the OOR fuse and risking a retrace back into range.
# Rule: "OOR upside + profitable → close IMMEDIATELY"; threshold sits above the round-trip swap cost lock, so any real banked gain
# closes rather than riding a retrace. Lowered 3.0 -> 1.5 on 2026-07-19: with
# the sol_bidask ladder an upside OOR means the whole deploy sold into the
# pump — consensus is "above range = you already won, bank it"; waiting only
# risks re-entering range and handing the win back.
# Turnover mode is exempt (its OOR close feeds the re-center).
OOR_UPSIDE_TP_PCT = 1.5
# OOR-downside recovery grace: at fuse expiry, a 5m candle at or above this
# grants ONE extension (below) instead of closing into a recovering bounce.
OOR_RECOVERY_M5_PCT = 1.0
OOR_RECOVERY_GRACE_MINUTES = 5
# Rug velocity gate: a 5m candle this deep is not volatility, it is the token
# dying in real time — close IMMEDIATELY as an emergency (bypasses grace, AI
# holds, indicator timing, report-only), same class as the emergency SL floor.
# This is the fast tail defense that lets the hard SL sit wide: the 30d
# portfolio-API tail (9 closes <= -8%) came from dumps that gapped
# through slow rules. Fail-open: missing DexScreener m5 never fires it.
RUG_M5_PCT = -20.0
# Fee-pace-death exit: fees are the product; when they stop, the position is
# pure token risk with no income. 26 of the 40 churn closes (-2..0%) in the
# 30d ground truth earned almost nothing in fees — capital parked in pools that
# never printed. If unclaimed fees grow less than FEE_STALL_MIN_PCT of
# position value across a FEE_STALL_WINDOW_MINUTES window (>= ~1%/day pace,
# the community "close below 1%/day, no question" line), rotate out. Only
# fires on an aged, un-armed position with live Portfolio-API fee data;
# snapshot re-baselines whenever fees are claimed (unclaimed decreases).
FEE_STALL_WINDOW_MINUTES = 30.0
FEE_STALL_MIN_PCT = 0.02
FEE_STALL_MIN_AGE_MINUTES = 45.0
# Rug blacklist floor: a realized close at or below this is rug territory — no
# re-entry thesis survives it in the near term. The mint and the deployer wallet
# (when deploy metadata carries one) each go into a TTL'd Redis key, both
# checked by the pipeline before any deploy. A token-blacklist / dev-blocklist,
# auto-added instead of agent-curated.
RUG_BLACKLIST_PNL_PCT = -30.0
# Mint blacklist TTL. This was a permanent SADD until 2026-08-07. Discovery
# recycles a small pool of tickers cycle after cycle, so a monotonic blocklist
# only ever shrinks the deployable universe — given enough rugs it starves the
# mode out entirely, and the failure is silent (every batch simply reports no
# candidate). A mint earns a block while the rug is live and holders are still
# bleeding; a week on it is a dead ticker that will not clear the screen
# anyway.
RUG_BLACKLIST_TTL_SEC = int(float(os.environ.get("RUG_BLACKLIST_TTL_DAYS", "7")) * 86400)
# Deployer blocklist TTL. The deployer set stayed permanent when the mint
# blacklist got its TTL on 2026-08-07, on the argument that a wallet which rugs
# once is a rug factory and — unlike a mint — can mint again. That half-fix
# reproduced the same starvation one level up. Measured 2026-08-12: the set held
# 26 wallets at `ttl -1`, and TWO of them accounted for 99 rejected candidates,
# including 4 of the 6 batches pulse sent that morning — while two of those
# same pools went on to trade green.
# A launchpad-scale deployer signs a large fraction of the venue's memecoins, so
# banning it forever bans a slice of the universe forever, and the rejects are
# silent exactly like the mint case. Longer than the mint window because the
# deployer claim IS the stronger one; finite because stronger is not permanent.
DEV_BLOCKLIST_TTL_SEC = int(float(os.environ.get("DEV_BLOCKLIST_TTL_DAYS", "30")) * 86400)
# Liquidity collapse required to turn a rug_event into a BAN — never into an
# exit, which stays instant and unconditional. The velocity gate reads a 5m
# PRICE candle, and -20% in 5m on a memecoin is a Tuesday: of the 19
# rug-velocity bans live on 2026-08-16, several of the same pools went on to
# trade green. A rug is liquidity LEAVING, so that is what
# a ban has to see. Measured against the entry TVL the pipeline snapshots into
# meta["signal"]["tvl"].
RUG_LIQ_DROP_PCT = float(os.environ.get("RUG_LIQ_DROP_PCT", "-50.0"))
# Distinct rugged mints from one deployer before the DEPLOYER is banned. At 1,
# a single bad read costs a launchpad-scale wallet's entire output for 30 days.
# The asymmetry is the argument: a missed ban risks one ticket, a wrong ban
# forfeits every pool that wallet will ever sign inside the window. The mint
# ban still lands on the first offense — only the deployer waits for a pattern.
RUG_DEV_MIN_OFFENSES = int(os.environ.get("RUG_DEV_MIN_OFFENSES", "2"))


def rug_blacklist_mint_key(mint):
    """Per-mint blacklist key. One key per mint rather than one shared set, so
    each entry expires on its own clock — the same reason the daemon's Seen
    dedup uses SetNX per pool instead of SAdd+Expire over a set."""
    return f"sol:dlmm:blocklist:mint:{mint}"

def rug_blacklist_dev_key(dev):
    """Per-deployer blacklist key. Replaces the `sol:dlmm:blocklist:dev` SET:
    a set has no per-member expiry, so every wallet it ever held stayed banned
    forever. Same one-key-per-entry shape as the mint blacklist above."""
    return f"sol:dlmm:blocklist:dev:{dev}"

def mint_cooldown_key(meta):
    """Mint-keyed twin of the symbol re-entry cooldown. The symbol key is
    evadable in both directions: a rug relaunched under a new ticker sheds its
    history, and an unrelated token sharing the ticker inherits a cooldown it
    never earned. Set alongside the symbol key on every close; the pipeline
    checks both. Returns None when the position has no usable base mint."""
    mint = (meta or {}).get("base_mint", "")
    return f"sol:dlmm:cooldown:mint:{mint}" if mint and mint != SOL_MINT else None

def rug_dev_offenses_key(dev):
    """Distinct mints this deployer has rugged inside the ban window. A SET, not
    a counter: the same mint rugging twice is one offense, and what earns a
    deployer ban is a PATTERN across tokens. Expires on the same clock as the
    ban it feeds, so a wallet that goes quiet for a window starts clean."""
    return f"sol:dlmm:rugmints:dev:{dev}"

def rug_ban_confirmed(meta, live_liquidity_usd):
    """Second opinion on a rug_event BEFORE it becomes a ban. Returns True
    (liquidity really collapsed), False (it did not — price move only), or None
    (unmeasurable).

    The velocity gate that raises rug_event reads a 5m price candle, which is
    the right trigger for an EXIT and the wrong evidence for a BAN: a -22% 5m
    print is ordinary memecoin volatility, while a rug is the liquidity
    leaving. Compared against the entry TVL the pipeline snapshots into
    meta["signal"]["tvl"].

    None must be treated as "do not ban" by the caller — the inverse of the
    fail-open rule the trade gates use, and deliberately so. Fail-open is right
    when the cost of acting on missing data is a skipped ticket; here the cost
    is a 7-30 day ban written from data we never had."""
    entry_tvl = float(((meta or {}).get("signal") or {}).get("tvl") or 0.0)
    if live_liquidity_usd is None or entry_tvl <= 0:
        return None
    drop_pct = (float(live_liquidity_usd) - entry_tvl) / entry_tvl * 100.0
    return drop_pct <= RUG_LIQ_DROP_PCT

def maybe_blacklist_rug(meta, pnl_pct, rug_event=None, live_liquidity_usd=None,
                        operator_confirmed=False):
    """Add the mint (TTL'd) and, on a repeat offense, the deployer to the rug
    blacklists when a close realizes <= RUG_BLACKLIST_PNL_PCT, OR when the
    caller passes rug_event (a short reason string) for a close that is rug
    evidence on its own regardless of realized PnL — e.g. the RUG_M5_PCT
    velocity gate firing. A fast reaction can book a tiny/near-zero PnL on a
    token that just cratered -20%+ in 5 minutes; without this, a well-executed
    emergency exit would let the bot re-enter the same rug once its cooldown
    expires (as happened with SOLdiers-SOL: two RUG velocity closes on
    2026-07-19 booked ~0% PnL, no blacklist, re-entered 2026-07-21 and hit the
    hard SL). Callers must skip dry-run closes — permanent state must never
    come from proxy PnL.

    Two guards stand between an exit and a ban, both added 2026-08-17 after a
    purge of 44 stale keys (25 an unvetted legacy import, 19 rug-velocity):

    1. A rug_event is CONFIRMED against liquidity (rug_ban_confirmed) unless
       operator_confirmed — a human typing "rug" into --close is the
       confirmation. Unmeasurable = no ban.
    2. The deployer ban waits for RUG_DEV_MIN_OFFENSES distinct mints.

    The EXIT is never gated by either: it has already happened by the time this
    runs. These decide only what outlives it."""
    is_rug = bool(rug_event) or (pnl_pct is not None and pnl_pct <= RUG_BLACKLIST_PNL_PCT)
    if not is_rug:
        return
    # A realized loss at or past RUG_BLACKLIST_PNL_PCT is its own evidence — we
    # paid for it. Only the velocity-gate path, which bans off an unrealized 5m
    # candle, needs the liquidity second opinion.
    if rug_event and not operator_confirmed:
        confirmed = rug_ban_confirmed(meta, live_liquidity_usd)
        if confirmed is not True:
            why = ("liquidity unmeasurable" if confirmed is None
                   else f"liquidity held (drop > {RUG_LIQ_DROP_PCT:.0f}%)")
            print(f"↩️  No rug ban ({why}) — exit stands, blocklist untouched: {rug_event[:80]}")
            return
    reason = rug_event or f"{pnl_pct:+.1f}% close"
    mint = (meta or {}).get("base_mint", "")
    if mint and mint != SOL_MINT:
        # SETEX, not SADD: re-blacklisting an already-blocked mint refreshes its
        # window, which is what we want — a rug that keeps rugging keeps its ban.
        run_command(
            f"redis-cli setex \"{rug_blacklist_mint_key(mint)}\" {RUG_BLACKLIST_TTL_SEC} \"{reason[:120]}\""
        )
        days = RUG_BLACKLIST_TTL_SEC / 86400
        print(f"⛔ RUG BLACKLIST: mint {mint[:8]}… blocked for {days:.0f}d ({reason})")
    dev = (meta or {}).get("dev", "")
    if dev:
        # Record the offense first, ban only once the pattern is there. Without
        # a mint there is nothing to count distinctly, so an unknown-mint rug
        # advances nothing — it must not be able to ban a wallet by itself.
        offenses = 0
        if mint and mint != SOL_MINT:
            run_command(f"redis-cli sadd \"{rug_dev_offenses_key(dev)}\" \"{mint}\"")
            run_command(f"redis-cli expire \"{rug_dev_offenses_key(dev)}\" {DEV_BLOCKLIST_TTL_SEC}")
            card, _, _ = run_command(f"redis-cli scard \"{rug_dev_offenses_key(dev)}\"")
            try:
                offenses = int((card or "0").strip())
            except ValueError:
                offenses = 0
        if offenses < RUG_DEV_MIN_OFFENSES:
            what = "mint banned" if offenses else "no mint on the close to count"
            print(f"📝 Deployer {dev[:8]}… rug offense {offenses}/{RUG_DEV_MIN_OFFENSES} "
                  f"— {what}, deployer NOT banned yet ({reason[:60]})")
        else:
            # SETEX per wallet, not SADD into a shared set: same reasoning as the
            # mint above, and re-blacklisting a repeat offender refreshes its window
            # rather than being a no-op — a deployer that keeps rugging keeps its ban.
            run_command(
                f"redis-cli setex \"{rug_blacklist_dev_key(dev)}\" {DEV_BLOCKLIST_TTL_SEC} \"{reason[:120]}\""
            )
            dev_days = DEV_BLOCKLIST_TTL_SEC / 86400
            print(f"⛔ RUG BLACKLIST: deployer {dev[:8]}… blocked for {dev_days:.0f}d "
                  f"({offenses} distinct mints; {reason})")

def format_hold(minutes):
    """'42m' or '1h05m'; None or a negative age (clock skew) reads as unknown."""
    try:
        minutes = float(minutes)
    except (TypeError, ValueError):
        return "unknown"
    if minutes < 0 or minutes != minutes:
        return "unknown"
    hours, mins = divmod(int(minutes), 60)
    return f"{hours}h{mins:02d}m" if hours else f"{minutes:.0f}m"


def render_close_card(status_label, ts_str, pair, pos_addr, close_reason, entry_price, exit_price,
                      pnl_pct, mark_sol, age_minutes, settlement_notes, tx_hash):
    """Close card: header lines, then a valid GFM table, then the TX link on its own line.

    Telegram renders the table only when every row sits inside it with leading and
    trailing pipes, so settlement notes are rows, not appended **bold** lines.
    settlement_notes is a list of (label, text); empty means no swap was queued."""
    rows = [
        ("Exit Reason", close_reason),
        ("Entry Price", f"{entry_price:.8f}"),
        ("Exit Price", f"{exit_price:.8f}"),
        ("Pre-close LP mark", f"{pnl_pct:+.2f}% ({mark_sol:+.4f} SOL), estimate before close/swap, "
                              "not settled cash"),
        ("Hold", format_hold(age_minutes)),
    ]
    rows += list(settlement_notes) or [("SOL settlement", "no token swap queued")]
    tx_line = (f"TX: https://solscan.io/tx/{tx_hash}" if tx_hash
               else "TX: (confirmed on-chain; executor timed out before returning the hash)")
    return "\n".join([f"{status_label} — {ts_str}", f"{pair} {pos_addr}", ""]
                     + md_table(rows) + ["", tx_line])


def send_event_alert(text):
    """Persist operator alerts; network delivery must not delay settlement."""
    try:
        from dlmm_alerts import enqueue
        enqueue(PROFILE_DIR, os.environ.get("DLMM_ALERT_TARGET", "telegram"), text)
    except (OSError, ValueError) as exc:
        print(f"⚠️ Event alert enqueue failed (non-fatal): {exc}")


def trailing_floor_pct(peak_pnl, trailing_drop_pct):
    """Profit-ratchet floor for the trailing exit. Tight near activation, locks
    progressively more profit as the peak grows, and gives big winners room to run
    instead of a flat drop — a flat drop (or another rule) tends to cut every
    position early, capping the best wins at a few percent."""
    if peak_pnl >= 20.0:
        return max(14.0, peak_pnl * 0.70)
    if peak_pnl >= 10.0:
        return max(6.0, peak_pnl - 4.0)
    if peak_pnl >= 5.0:
        return max(2.0, peak_pnl - 2.5)
    return peak_pnl - trailing_drop_pct


def downside_floor_bins(bin_step, coverage=0.20):
    """Minimum bins needed to retain the requested downside price coverage."""
    step = max(float(bin_step), 1.0) / 10000.0
    return min(100, math.ceil(math.log(1 / (1 - coverage)) / math.log1p(step)))

def _read_hold_count(pos_addr):
    """How many AI holds were placed on this position (see log_hold)."""
    out, _, _ = run_command(f"redis-cli get \"sol:dlmm:position:{pos_addr}:ai_hold_count\"")
    try:
        return int(out) if out and out != "(nil)" else 0
    except (ValueError, TypeError):
        return 0

def observe_root_fee_pace(meta, state, now):
    """Measure a full 30-minute window, including positions with an exit trigger."""
    if not state:
        return False
    try:
        observed=float(state['updated_at'])
        fees=float(state['unclaimed_fees_sol'])
        value=float(state['balances_sol'])
    except (KeyError, TypeError, ValueError):
        return False
    if not all(math.isfinite(v) for v in (observed,fees,value)) or not 0 <= now-observed <= 180 or fees<0 or value<=0:
        return False
    baseline=meta.get('root_fee_baseline')
    if not baseline or fees<baseline['fees']:
        meta['root_fee_baseline']={'fees':fees,'ts':observed}
        meta.pop('fee_pace_pct_30m',None)
        meta.pop('fee_pace_observed_at',None)
        return True
    elapsed=observed-baseline['ts']
    if elapsed<FEE_STALL_WINDOW_MINUTES*60:
        return False
    meta['fee_pace_pct_30m']=(fees-baseline['fees'])/value*100*1800/elapsed
    meta['fee_pace_observed_at']=observed
    meta['root_fee_baseline']={'fees':fees,'ts':observed}
    return True


def hold_block_reason(meta, state):
    """A discretionary hold needs productive liquidity, not a price narrative."""
    if not meta or not state or state.get("success") is False:
        return "position or live metrics unavailable"
    in_range = state.get("in_range", not state.get("is_out_of_range", True))
    if not in_range:
        return "out of range: a hold cannot earn fees outside the funded range"
    fees = state.get("unclaimed_fees_sol")
    if fees is None or not math.isfinite(float(fees)) or float(fees) <= 0:
        return "no observed position fees to justify extending the hold"
    pace = meta.get("fee_pace_pct_30m")
    if pace is not None and float(pace) <= 0:
        return "position fee pace has stalled"
    return None


def set_ai_hold(pos_addr, hold_minutes, reason, dry_run=False):
    if not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", pos_addr) or hold_minutes <= 0:
        raise ValueError("Valid position address and positive hold duration required")
    meta = get_position_metadata(pos_addr)
    if not meta:
        raise ValueError("Position metadata unavailable; hold not set")
    state, err = run_command_json(f"node {shlex.quote(EXECUTOR_PATH)} pnl {shlex.quote(meta['pool'])} {pos_addr}")
    blocked = hold_block_reason(meta, state)
    if blocked:
        raise ValueError(f"Hold refused: {blocked}")
    if dry_run:
        return
    # Check position existence and write the flag/counter atomically. A close
    # racing this request must not leave a success journal for a missing key.
    script = """if redis.call('EXISTS',KEYS[1]) == 0 then return 0 end
redis.call('SET',KEYS[2],ARGV[1],'EX',ARGV[2])
local n=redis.call('INCR',KEYS[3]); redis.call('EXPIRE',KEYS[3],604800); return n"""
    key = f"sol:dlmm:position:{pos_addr}"
    until = int(time.time()) + hold_minutes * 60
    out, err, code = run_command(f"redis-cli EVAL {shlex.quote(script)} 3 {key} {key}:ai_hold_until {key}:ai_hold_count {until} {hold_minutes * 60}")
    if code != 0 or not out.isdigit() or int(out) <= 0:
        raise RuntimeError("Hold was not committed to Redis")
    log_hold(pos_addr, hold_minutes, reason, meta, int(out))


def log_hold(pos_addr, hold_minutes, reason, meta=None, count=None):
    """Journal an AI hold after set_ai_hold atomically bumps its counter."""
    meta = meta or get_position_metadata(pos_addr) or {}
    entry = {
        "ts": int(time.time()),
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "position": pos_addr,
        "pair": meta.get("pair"),
        "mode": meta.get("mode"),
        "hold_minutes": hold_minutes,
        "reason": reason,
        "hold_count": count,
    }
    try:
        path = os.path.join(PROFILE_DIR, "memories", "ai_holds.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception as e:
        print(f"⚠️ Failed to write hold journal: {e}")

def _entry_risk_sizing(meta, pos_addr, pool):
    """Redis meta carries risk_sizing for entries since 2026-11-05; older or
    adopted positions fall back to the exact-position entry file."""
    sizing = meta.get("risk_sizing")
    if isinstance(sizing, dict):
        return sizing
    if not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", str(pos_addr)):
        return None
    try:
        with open(os.path.join(PROFILE_DIR, "memories", "dlmm_entries", pos_addr + ".json"),
                  encoding="utf-8") as entry_file:
            entry = json.load(entry_file)
    except (OSError, ValueError):
        return None
    if not isinstance(entry, dict) or entry.get("position") != pos_addr or entry.get("pool") != pool:
        return None
    sizing = entry.get("risk_sizing")
    return sizing if isinstance(sizing, dict) else None

CLOSE_JOURNAL_TAIL_BYTES = 4 * 1024 * 1024


def _close_intent_dir():
    return os.path.join(PROFILE_DIR, "memories", "dlmm_close_intents")


def _intent_path(pos_addr):
    if not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", str(pos_addr)):
        return None
    return os.path.join(_close_intent_dir(), pos_addr + ".json")


def write_close_intent(pos_addr, pool, pair, meta, pnl_pct, realized_sol, fee_per_tvl_24h,
                       age_min, reason, unclaimed_fees_sol=None, pnl_basis=None):
    """Persist the close row's inputs BEFORE the close is sent.

    A landed close whose process dies before log_close (2026-11-08: the OOM
    killer, 25s after the close confirmed) used to leave no close row at all,
    which the settlement proof then could not reconcile. The next tick turns a
    surviving intent into the journal row once the chain proves the position
    gone. Best effort: a failed write never blocks the exit."""
    path = _intent_path(pos_addr)
    if path is None:
        return
    record = dict(position=pos_addr, pool=pool, pair=pair, meta=meta, pnl_pct=pnl_pct,
                  realized_sol=realized_sol, fee_per_tvl_24h=fee_per_tvl_24h, age_min=age_min,
                  reason=reason, unclaimed_fees_sol=unclaimed_fees_sol, pnl_basis=pnl_basis,
                  decided_at=time.time())
    try:
        os.makedirs(_close_intent_dir(), mode=0o700, exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as out:
            json.dump(record, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(path + ".tmp", path)
    except (OSError, TypeError, ValueError) as exc:
        print(f"⚠️ Close intent not recorded for {pos_addr}: {exc}")


def clear_close_intent(pos_addr):
    path = _intent_path(pos_addr)
    if path is None:
        return
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        print(f"⚠️ Close intent not cleared for {pos_addr}: {exc}")


def _close_journaled(pos_addr):
    """Whether the recent close journal already has an exit row for pos_addr."""
    path = os.path.join(PROFILE_DIR, "memories", "dlmm_closes.jsonl")
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > CLOSE_JOURNAL_TAIL_BYTES:
                f.seek(size - CLOSE_JOURNAL_TAIL_BYTES)
                f.readline()
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("position") == pos_addr and row.get("event", "exit") == "exit":
                    return True
    except FileNotFoundError:
        return False
    return False


def recover_close_intents():
    """Journal closes that landed but never reached log_close.

    Only an RPC-proved absence journals; a live position means the close never
    happened (the rules decide again), and an unmeasured read keeps the intent."""
    try:
        names = [n for n in os.listdir(_close_intent_dir()) if n.endswith(".json")]
    except FileNotFoundError:
        return
    for name in names:
        pos_addr = name[:-len(".json")]
        path = _intent_path(pos_addr)
        if path is None:
            continue
        try:
            with open(path, encoding="utf-8") as src:
                intent = json.load(src)
            if not isinstance(intent, dict) or intent.get("position") != pos_addr:
                raise ValueError("intent does not name its position")
        except (OSError, ValueError) as exc:
            print(f"⚠️ Unreadable close intent {name}: {exc}")
            continue
        if _close_journaled(pos_addr):
            clear_close_intent(pos_addr)
            continue
        live = position_live_onchain(pos_addr)
        if live is None:
            continue
        if live:
            clear_close_intent(pos_addr)
            continue
        meta = intent.get("meta") if isinstance(intent.get("meta"), dict) else {}
        log_close(intent.get("pool"), intent.get("pair"), meta, pos_addr, intent.get("pnl_pct") or 0.0,
                  intent.get("realized_sol"), intent.get("fee_per_tvl_24h") or 0.0,
                  intent.get("age_min") or 0.0, intent.get("reason"), [], False,
                  unclaimed_fees_sol=intent.get("unclaimed_fees_sol"),
                  pnl_basis=intent.get("pnl_basis"), recovered_from_intent=True)
        run_command(f"redis-cli srem sol:dlmm:active_positions \"{pos_addr}\"")
        run_command(f"redis-cli del \"sol:dlmm:position:{pos_addr}\"")
        run_command(f"redis-cli del \"sol:dlmm:position:{pos_addr}:oor_since\"")
        clear_close_intent(pos_addr)
        print(f"🩹 Journaled close of {pos_addr} ({intent.get('pair')}) from its intent: "
              "the close landed but its process died before writing the row.")


_REENTRY_SHADOW_WARNED = False


def reentry_shadow_qualifies(close_reason, pnl_pct, active_bin, upper_bin):
    """True when a close is a NON-LOSS exit the re-entry shadow measures: a
    pump far above range, an UPSIDE out-of-range (active bin above the upper
    bin; unknown bins never qualify), any trailing take-profit, or a fast-out
    dump exit that still closed in profit. Pure: no I/O."""
    reason = close_reason or ""
    if reason.startswith(("Pumped far above range", "Trailing",
                          "P1 take-profit", "P1 far above range", "P1 trailing")):
        return True
    if reason.startswith("P1 out of range"):
        return active_bin is not None and upper_bin is not None and active_bin > upper_bin
    if reason.startswith("Out of Range"):
        return active_bin is not None and upper_bin is not None and active_bin > upper_bin
    if reason.startswith("Fast-out dump exit"):
        return pnl_pct is not None and pnl_pct > 0
    return False


def record_reentry_shadow(pool, meta, close_reason, pnl_pct, closed_at,
                          active_bin, upper_bin, cooldown_secs):
    """LOGGING ONLY. Appends one kind:"close" row to
    memories/dlmm_reentry_shadow.jsonl for a qualifying pulse close, so a
    shadow evaluator can ask whether a fast re-entry after a non-loss exit
    would have paid. Called after the close is confirmed and the cooldown is
    already written; it reads nothing back, makes no network call, never
    raises and returns nothing the close path uses. REENTRY_SHADOW=0 disables
    it without a deploy. A write failure is logged once per process."""
    global _REENTRY_SHADOW_WARNED
    try:
        if os.environ.get("REENTRY_SHADOW", "1").strip() == "0":
            return False
        if not reentry_shadow_qualifies(close_reason, pnl_pct, active_bin, upper_bin):
            return False
        row = dict(kind="close", ts=int(time.time()), pool=pool,
                   mint=(meta or {}).get("base_mint"), reason=close_reason,
                   pnl_pct=pnl_pct, closed_at=int(closed_at), active_bin=active_bin,
                   upper_bin=upper_bin, cooldown_secs=cooldown_secs)
        path = os.path.join(PROFILE_DIR, "memories", "dlmm_reentry_shadow.jsonl")
        with open(path, "a") as journal:
            journal.write(json.dumps(row) + "\n")
        return True
    except Exception as exc:  # never let a shadow journal break a close
        if not _REENTRY_SHADOW_WARNED:
            _REENTRY_SHADOW_WARNED = True
            print(f"⚠️ Re-entry shadow journal failed (further failures silent): {exc}")
        return False


def log_close(pool, pair, meta, pos_addr, pnl_pct, realized_sol, fee_per_tvl_24h,
              age_min, reason, txs, dry_run, event="exit", unclaimed_fees_sol=None,
              pnl_basis=None, recovered_from_intent=False):
    """Append a uniform close record to memories/dlmm_closes.jsonl. Every monitor
    close is journaled here; reconcile against the Meteora portfolio API (ground
    truth) with dlmm_reconcile.py.

    `event` distinguishes the two paths that end a position on-chain. Until
    2026-08-17 only "exit" reached this file at all: the fee-compounding path
    closed and redeployed inside its own branch and `continue`d past the journal
    entirely, so every compounded ticket had its age and peak reset with no
    record that it had ever existed. Re-centers were journaled, but as ordinary
    exits — which is why MEOW-SOL's six rows read as six independent tickets
    when two of them were one run. Nothing downstream can measure a hold-time or
    trailing-trigger threshold honestly while those two facts are missing, so
    the fields below are the prerequisite for tuning either one.

    Additive only: dlmm_weights.py / dlmm_reconcile.py / dlmm_stats.py all read
    named keys through .get(), and dlmm_backfill_close.py writes rows without
    them (a backfilled close cannot recover a peak after the fact)."""
    entry = {
        "ts": int(time.time()),
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "monitor",
        "pool": pool,
        "pair": pair,
        "position": pos_addr,
        "base_mint": meta.get("base_mint"),
        "mode": meta.get("mode"),
        "pnl_pct": round(float(pnl_pct), 4),
        # Preserve a lamport: six decimals silently turn small losses into zero.
        "pnl_sol": round(float(realized_sol), 9) if realized_sol is not None else None,
        "fee_per_tvl_24h": round(float(fee_per_tvl_24h), 4),
        "age_min": round(float(age_min), 1),
        # Canary arm (PULSE_HOLD_CANARY); null when the flag is off, the mode is not pulse,
        # or the position runs the P1 exit profile (P1 supersedes the canary).
        "hold_canary_arm": hold_canary_arm(meta, pos_addr),
        # Pulse exit profile the position opened with ("p1" | "legacy"); null off pulse.
        # dlmm_stats.py --exit-profile p1 splits the book on it.
        "exit_profile": exit_profile.position_profile(meta) if meta.get("mode") == "pulse" else None,
        "reason": reason,
        "txs": txs,
        "dry_run": bool(dry_run),
        # How many times the AI exit review deferred this close (0 = pure rules).
        # This is the whole measurement for the exit-review stage — held vs
        # unheld closes are only comparable if the close record says which it was.
        "ai_holds": _read_hold_count(pos_addr),
        # Entry-time signal snapshot (written by dlmm_pipeline.py at deploy) —
        # dlmm_weights.py correlates these with pnl_pct to learn signal weights.
        "signal": meta.get("signal"),
        # Entry sizing evidence, same keys as the entry file's risk_sizing.
        # Null for entries sized without a signal (manual, re-center child).
        "risk_sizing": _entry_risk_sizing(meta, pos_addr, pool),
        # "exit" | "compound" — which path ended the position. Only "exit" rows
        # existed before 2026-08-17, so absence means "exit" for older rows.
        # A re-center is NOT a third value: the close that feeds one is a real
        # exit and cannot know it will be re-pinned (is_oor_rebalance is decided
        # after this call), so the link is recorded on the CHILD as recenter_of.
        "event": event,
        # The trailing ratchet's own state at close. A close with a peak BELOW
        # the mode's trigger is one the ratchet never got to judge, which is the
        # only sample that can say whether the trigger sits too high.
        "peak_pnl": round(float(meta.get("peak_pnl", 0.0) or 0.0), 4),
        "trailing_armed": bool(meta.get("trailing_active", False)),
        # Our own fee income, not the pool's advertised ratio. fee_per_tvl_24h is
        # the POOL's — WOFL-SOL read 35.49% while bleeding to -2.65%, so it can
        # not answer "can fees repay this drawdown". These two can. Written by
        # the fee-stall window in step 5e; null when that window has not closed.
        "unclaimed_fees_sol": round(float(unclaimed_fees_sol), 6) if unclaimed_fees_sol is not None else None,
        "fee_pace_pct_30m": meta.get("fee_pace_pct_30m"),
        "size_sol": meta.get("size_sol"),
        "strategy": meta.get("strategy"),
        # Position this one was re-pinned from, so a re-center run can be chained
        # back to its first leg instead of reading as unrelated tickets.
        "recenter_of": meta.get("recenter_of"),
        "root_chain_id": meta.get("root_chain_id") or meta.get("recenter_of") or pos_addr,
        # "pre_swap_mark" on a dump-class close (2026-08-21+): pnl_sol/pnl_pct
        # above were read BEFORE the auto-swap-back-to-SOL block runs, from a
        # portfolio-API mark. CYBERCAT-SOL's RUG_M5_PCT exit journaled -1.44%
        # here while the swap actually realized -43.5% of ticket — this flag
        # is what a reader (dlmm_realized.py, dlmm_weights.py, a human tuning
        # a threshold) needs to know NOT to trust this row's pnl_sol at face
        # value without reconciling against on-chain flows first. None means
        # unflagged / not applicable (normal exit, no swap, or pre-2026-08-21).
        "pnl_basis": pnl_basis or "pre_swap_mark",
        "pnl_currency": "SOL",
    }
    if recovered_from_intent:
        # Written on a later tick from the pre-close intent: the decision-time
        # mark is real, the close tx hashes were lost with the process.
        entry["recovered_from_intent"] = True
    try:
        path = os.path.join(PROFILE_DIR, "memories", "dlmm_closes.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception as e:
        print(f"⚠️ Failed to write close journal: {e}")
    # Pool memory: per-pool close outcomes, read by dlmm_pipeline.py's
    # "past losses" skip gate. Last 10 closes, 30-day expiry, live closes only.
    if not dry_run:
        try:
            rec = json.dumps({
                "ts": entry["ts"],
                "position": entry["position"],
                "root_chain_id": entry["root_chain_id"],
                "pnl_basis": entry["pnl_basis"],
                "pnl_pct": entry["pnl_pct"],
                "pnl_sol": entry["pnl_sol"],
                "mode": entry["mode"],
                "reason": (reason or "")[:80],
            })
            run_command(f"redis-cli lpush \"sol:dlmm:history:pool:{pool}\" '{rec}'")
            run_command(f"redis-cli ltrim \"sol:dlmm:history:pool:{pool}\" 0 9")
            run_command(f"redis-cli expire \"sol:dlmm:history:pool:{pool}\" 2592000")
        except Exception as e:
            print(f"⚠️ Failed to write pool memory: {e}")

def clear_signal_seen(pool):
    """Clear the azimuth signal daemon's dedup marker for this pool on close, so a
    still-qualifying pool can re-signal on the next poll instead of staying
    silenced for the rest of its SEEN_TTL window. The daemon's keys are
    mode-scoped (<prefix>:<mode>:<pool>) and a position's stored mode tag may be
    missing (legacy) or differ from the mode that would re-signal it, so clear
    all modes. Re-entry safety is unaffected: the pipeline's already-held check
    and the symbol/pool cooldowns set alongside this still gate any redeploy."""
    prefix = os.environ.get("REDIS_SEEN_KEY", "dlmm:signal:seen_pools")
    for mode in ("casual", "multiday", "turnover", "pulse"):
        run_command(f"redis-cli del \"{prefix}:{mode}:{pool}\"")

def load_soul_dlmm_params():
    params = {
        "STOP_LOSS_PCT": float(STOP_LOSS_PCT),
        "TRAILING_TRIGGER_PCT": float(TRAILING_TRIGGER_PCT),
        "TRAILING_DROP_PCT": float(TRAILING_DROP_PCT),
        "TURNOVER_TRAILING_TRIGGER_PCT": float(TURNOVER_TRAILING_TRIGGER_PCT),
        "TURNOVER_TRAILING_DROP_PCT": float(TURNOVER_TRAILING_DROP_PCT),
        "MAX_BINS_PUMPED_ABOVE": 10,
        "MAX_OOR_MINUTES": int(MAX_OOR_MINUTES),
        "OOR_DOWNSIDE_MAX_MINUTES": int(OOR_DOWNSIDE_MAX_MINUTES),
        "TURNOVER_MAX_OOR_MINUTES": int(TURNOVER_MAX_OOR_MINUTES),
        "TURNOVER_SOL_SIDE_OOR_MINUTES": int(TURNOVER_SOL_SIDE_OOR_MINUTES),
        "TURNOVER_CB_LOSS_SOL": float(TURNOVER_CB_LOSS_SOL),
        "TURNOVER_RECENTER_STRIKES": int(TURNOVER_RECENTER_STRIKES),
        "TURNOVER_STRIKE_COOLDOWN_HOURS": float(TURNOVER_STRIKE_COOLDOWN_HOURS),
        "TURNOVER_MAX_HOLD_MINUTES": float(TURNOVER_MAX_HOLD_MINUTES),
        "MIN_AGE_BEFORE_YIELD_CHECK": float(MIN_AGE_BEFORE_YIELD_CHECK),
        "PULSE_MIN_AGE_BEFORE_YIELD_CHECK": float(PULSE_MIN_AGE_BEFORE_YIELD_CHECK),
        "MIN_FEE_TVL_24H_TIGHT_LIMIT": float(MIN_FEE_TVL_24H_TIGHT_LIMIT),
        "MIN_FEE_TVL_24H_LIMIT": float(MIN_FEE_TVL_24H_LIMIT),
        "TIMEFRAME": "24h",
        "STRATEGY": "spot",
        "INDICATORS_ENABLED": False,
        "INDICATORS_PRESET": "supertrend_or_rsi",
        "SLIPPAGE_BPS": 1000,
        "MIN_EXIT_LIQUIDITY_USD": float(MIN_EXIT_LIQUIDITY_USD)
    }

    soul_path = os.path.join(PROFILE_DIR, "SOUL.md")
    if not os.path.exists(soul_path):
        return params
        
    try:
        with open(soul_path, "r", encoding="utf-8") as f:
            content = f.read()
            
        lines = content.splitlines()
        sec9_lines = []
        in_section = False
        for line in lines:
            if line.strip().startswith("## 9."):
                in_section = True
                continue
            elif in_section and line.strip().startswith("## "):
                break
            if in_section:
                sec9_lines.append(line.strip())
                
        for line in sec9_lines:
            if not line.startswith("*"):
                continue
            if ":" not in line:
                continue
            parts = line.split(":", 1)
            name = parts[0].replace("*", "").strip()
            value_part = parts[1].strip()
            
            # String and boolean extraction
            if "Timeframe" in name:
                token = re.split(r'[\s(]', value_part)[0].strip().lower()
                params["TIMEFRAME"] = token
                continue
            elif "Strategy" in name:
                token = re.split(r'[\s(]', value_part)[0].strip().lower()
                params["STRATEGY"] = token
                continue
            elif "Indicators Enabled" in name:
                params["INDICATORS_ENABLED"] = "true" in value_part.lower()
                continue
            elif "Indicators Preset" in name:
                token = re.split(r'[\s(]', value_part)[0].strip()
                params["INDICATORS_PRESET"] = token
                continue

            num_match = re.search(r'(-?\d[\d,.]*)', value_part)
            if not num_match:
                continue
            val_str = num_match.group(1).replace(",", "")
            try:
                val = float(val_str)
            except ValueError:
                continue
                
            if "Hard Stop-Loss" in name:
                params["STOP_LOSS_PCT"] = val
            # Turnover keys must be tested BEFORE the generic ones — their names
            # contain the generic name as a substring.
            elif "Turnover Trailing TP Trigger" in name:
                params["TURNOVER_TRAILING_TRIGGER_PCT"] = val
            elif "Turnover Trailing TP Drop" in name:
                params["TURNOVER_TRAILING_DROP_PCT"] = val
            elif "Trailing TP Trigger" in name:
                params["TRAILING_TRIGGER_PCT"] = val
            elif "Trailing TP Drop" in name:
                params["TRAILING_DROP_PCT"] = val
            elif "Max Bins Pumped Above" in name:
                params["MAX_BINS_PUMPED_ABOVE"] = int(val)
            elif "Turnover SOL-Side OOR Minutes" in name:
                params["TURNOVER_SOL_SIDE_OOR_MINUTES"] = int(val)
            elif "Turnover Max OOR Minutes" in name:
                params["TURNOVER_MAX_OOR_MINUTES"] = int(val)
            elif "Turnover CB Loss SOL" in name:
                params["TURNOVER_CB_LOSS_SOL"] = val
            elif "Turnover Re-center Strikes" in name:
                params["TURNOVER_RECENTER_STRIKES"] = int(val)
            elif "Turnover Strike Cooldown Hours" in name:
                params["TURNOVER_STRIKE_COOLDOWN_HOURS"] = val
            elif "Turnover Max Hold Minutes" in name:
                params["TURNOVER_MAX_HOLD_MINUTES"] = val
            elif "OOR Downside Max Minutes" in name:
                params["OOR_DOWNSIDE_MAX_MINUTES"] = int(val)
            elif "Max Out of Range Minutes" in name:
                params["MAX_OOR_MINUTES"] = int(val)
            # Checked before the generic line below: "Pulse Min Age for Yield
            # Check" contains that name as a substring, same trap as the
            # turnover SOL-side fuse above.
            elif "Pulse Min Age for Yield Check" in name:
                params["PULSE_MIN_AGE_BEFORE_YIELD_CHECK"] = val
            elif "Min Age for Yield Check" in name:
                params["MIN_AGE_BEFORE_YIELD_CHECK"] = val
            # Tight key before the generic one — same substring trap as the
            # turnover/pulse keys above.
            elif "Tight Min 24h Fee/TVL for Yield Check" in name:
                params["MIN_FEE_TVL_24H_TIGHT_LIMIT"] = val
            elif "Min 24h Fee/TVL for Yield Check" in name:
                params["MIN_FEE_TVL_24H_LIMIT"] = val
            elif "Slippage" in name:
                params["SLIPPAGE_BPS"] = int(val)
            elif "Min Exit Liquidity" in name:
                params["MIN_EXIT_LIQUIDITY_USD"] = val
    except Exception as e:
        print(f"Error parsing SOUL.md parameters: {e}")
        return params
    return params


# A price change at or below this is not a market move, it is a bad read —
# see implausible_change(). Mirrored as IMPLAUSIBLE_CHANGE_PCT in
# dlmm_pipeline.py and implausibleChangePct in internal/meteora/momentum.go;
# keep the three in sync.
IMPLAUSIBLE_CHANGE_PCT = -95.0


def implausible_change(pct):
    """True when a DexScreener price-change reading is arithmetically possible
    but physically isn't, and must be treated as unknown rather than as a move.

    A pool cannot shed >=95% inside a 5-minute candle and still quote: the
    liquidity is gone long before the last percent, which is why every REAL rug
    this bot has closed printed -20% to -35%, not -99.9%. Measured 2026-08-15
    over 53 `RUG velocity` closes: the -20%-band closes realized -2.9%/-3.2%/
    -6.2% PnL (real damage), while every -99.9%/-100.0% close realized
    -0.07%/-0.00%/+0.04%/+0.11%/+0.84% — the price provably had not moved at
    all. Those five false reads each wrote a 7d mint ban and a 30d deployer ban
    (maybe_blacklist_rug takes the rug_event path, which ignores PnL by
    design), and that blacklist is what starved Solana entries for 12h on
    2026-08-14 while the same pools traded green.

    The source is pair confusion, not corruption: DexScreener aggregates every
    pool of a token, and a dead husk beside a live pool quotes a real -99.96%
    of its own (Plumber, 2026-08-15: our pool -1.17% m5, a $177 husk of the
    same mint -99.96% h1). get_pool_liquidity_usd below now refuses to read a
    pair that isn't ours; this floor is the second line, for when the pool's
    OWN feed glitches.

    Deliberately NOT applied to h6/h24 — a token really can be down 99% over a
    day, and nulling that would let a corpse through the entry downtrend gate."""
    return pct is not None and pct <= IMPLAUSIBLE_CHANGE_PCT


def get_pool_liquidity_usd(pool, base_mint):
    """Live pool liquidity (USD), 1h and 5m price change (%) from DexScreener,
    looked up by pool address (falls back to the base mint's pairs). Returns
    (None, None, None) on any failure — callers MUST treat None as 'unknown, do
    not act' (fail-open) so a transient API blip never force-closes.

    Only ever returns figures for OUR pool. The token endpoint is a fallback
    for reaching the same pair by another route, never a licence to read a
    different pool: it lists every venue the token trades on, including husks
    whose price has already gone to zero, and reading one of those as if it
    were ours is what produced the false -99.9% rug closes (see
    implausible_change). No exact pairAddress match = unknown."""
    import urllib.request
    urls = [f"https://api.dexscreener.com/latest/dex/pairs/solana/{pool}"]
    if base_mint:
        urls.append(f"https://api.dexscreener.com/latest/dex/tokens/{base_mint}")
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read())
            pairs = data.get("pairs") or ([data["pair"]] if data.get("pair") else [])
            if not pairs:
                continue
            match = None
            for p in pairs:
                if p.get("pairAddress") == pool and p.get("chainId", "solana") == "solana":
                    match = p
                    break
            if match is None:
                continue
            def finite_market_number(value):
                if value is None or isinstance(value, bool):
                    return None
                try:
                    number = float(value)
                    return number if math.isfinite(number) else None
                except (TypeError, ValueError):
                    return None
            liq = finite_market_number((match.get("liquidity") or {}).get("usd"))
            if liq is not None and liq < 0:
                liq = None
            changes = match.get("priceChange") or {}
            h1_raw = changes.get("h1")
            h1 = finite_market_number(h1_raw)
            m5_raw = changes.get("m5")
            m5 = finite_market_number(m5_raw)
            # Drop an impossible reading rather than the whole response: the
            # liquidity figure beside it is still usable, and every caller
            # already treats None as "unknown, do not act".
            if implausible_change(m5):
                print(f"⚠️  Ignoring implausible 5m read ({m5:+.1f}%) for pool {pool[:8]}… — treating as unknown")
                m5 = None
            if implausible_change(h1):
                print(f"⚠️  Ignoring implausible 1h read ({h1:+.1f}%) for pool {pool[:8]}… — treating as unknown")
                h1 = None
            return liq, h1, m5
        except Exception:
            continue
    return None, None, None

EXECUTOR_PATH = os.path.join(SCRIPT_DIR, "dlmm_executor.js")

def run_command(cmd, timeout=30):
    try:
        if cmd.startswith("redis-cli "):
            cmd = cmd.replace("redis-cli ", "redis-cli -e ", 1)
        with subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True) as proc:
            try:
                out, err = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
                return "", f"Command timed out after {timeout}s; process group terminated", -1
            return out.strip(), err.strip(), proc.returncode
    except Exception as e:
        return "", str(e), -1

def run_command_json(cmd, timeout=30):
    out, err, code = run_command(cmd, timeout=timeout)
    if code != 0 or not out:
        return None, err or "No output from command"
    try:
        json_line = None
        for line in reversed(out.split('\n')):
            stripped = line.strip()
            if (stripped.startswith('{') and stripped.endswith('}')) or (stripped.startswith('[') and stripped.endswith(']')):
                json_line = stripped
                break
        if not json_line:
            return None, f"No JSON found. Raw: {out}"
        return json.loads(json_line), None
    except Exception as e:
        return None, f"JSON parse error: {e}. Raw: {out}"

# A DLMM close is a multi-tx chain (removeLiquidity ▸ claim fees ▸ closePosition),
# so the old 30s subprocess budget was thinner than the chain's own confirmation
# time. On 2026-07-30 a CHANCE-SOL trailing-TP close timed out at 30s, landed
# on-chain anyway, and was reported as a failure: Redis kept the position
# "open", the close never reached dlmm_closes.jsonl, and the trade vanished from
# the PnL journal. Give the chain room — and then verify against it before
# believing an error.
CLOSE_CMD_TIMEOUT = 120

def position_gone_onchain(wallet_address, pos_addr, attempts=2, gap_s=6):
    """True/False when the Meteora portfolio API can answer, None when it can't.

    Only a unanimous "not listed" across `attempts` polls counts as gone — one
    lagging API read must never be enough to declare a live position closed.
    """
    if not wallet_address:
        return None
    verdicts = []
    for i in range(attempts):
        if i:
            time.sleep(gap_s)
        positions, _err = get_meteora_portfolio_positions(wallet_address)
        if positions is None:
            continue
        verdicts.append(pos_addr not in positions)
    if not verdicts:
        return None
    return all(verdicts)

# A position still holding this much quote after a close that reported success
# did not actually close. Well under any real ticket (above the 0.10 SOL
# minimum deploy). This is a position-close verification threshold, separate
# from the wallet residual swap floor configured by --min-swap-sol.
CLOSE_RESIDUAL_DUST_SOL = 0.005


def position_residual_sol(wallet_address, pos_addr, attempts=2, gap_s=6):
    """Smallest balance the portfolio API reports for `pos_addr` across `attempts`
    polls; 0.0 when it is not listed at all, None when no poll could be read.

    The MINIMUM is deliberate. The indexer lags a close by seconds and keeps
    serving the pre-close balance, so a single reading of "settled" outweighs a
    stale "still funded" — the same polarity `position_gone_onchain` uses in
    reverse, for the same reason.
    """
    if not wallet_address:
        return None
    readings = []
    for i in range(attempts):
        if i:
            time.sleep(gap_s)
        positions, _err = get_meteora_portfolio_positions(wallet_address)
        if positions is None:
            continue
        bp = positions.get(pos_addr)
        try:
            readings.append(float(bp.get("balances_sol", 0.0)) if bp else 0.0)
        except (TypeError, ValueError):
            continue
    if not readings:
        return None
    return min(readings)


def position_live_onchain(pos_addr):
    """True/False from a targeted position-account read, None on RPC failure."""
    data, _err = run_command_json(f"node {EXECUTOR_PATH} position-exists {shlex.quote(pos_addr)}")
    if not isinstance(data, dict) or not isinstance(data.get("exists"), bool):
        return None
    return data["exists"]


def close_position(pos_addr, env_prefix="", wallet_address=None, is_dry_run=False, empty_only=False,
                   emergency_exit=False):
    """Execute a close, reconciling BOTH verdicts against the chain.

    Same (result, error) shape as run_command_json. A close the subprocess gave
    up on but the chain confirms comes back as a success with no tx hashes —
    losing the hash is survivable, losing the close is not: an unrecorded close
    leaves a phantom open position in Redis and a hole in the PnL journal.

    The inverse — a reported SUCCESS the chain does not confirm — was trusted
    blind until 2026-09-01, and that is how STACY-SOL booked -20.51%: the 17:55
    fast-out exit on 2026-08-31 printed "✅ Successfully closed", wrote its
    journal row and dropped the Redis key while a large share of the ticket's
    liquidity was still in the position. Nothing managed it for 68 minutes; the orphan reclaim
    found it again at -23.73%. The entry path has verified against the chain
    since the 2026-07-06 fabricated-deploy incident (dlmm_pipeline.py confirms
    the position exists before printing 🚀 DEPLOYED) — this is that guard's
    missing other half.

    An unsettled close returns success=False, so the caller keeps Redis state
    and the journal untouched and the 20s loop simply tries again next tick with
    every rule still armed. A reported success is accepted only after a targeted
    account read confirms that the position account is gone.
    """
    if not is_dry_run and not empty_only:
        queue_settlement(pos_addr, emergency_exit=emergency_exit)
    cmd = f"{env_prefix}DLMM_CLOSE_AUTH=1 node {EXECUTOR_PATH} close {pos_addr}"
    if empty_only:
        cmd += " --empty-only"
    res, err = run_command_json(cmd, timeout=CLOSE_CMD_TIMEOUT)
    if is_dry_run or (empty_only and res and res.get("funded")):
        return res, err
    if res and res.get("success"):
        live = position_live_onchain(pos_addr)
        if live is False:
            return res, err
        residual = position_residual_sol(wallet_address, pos_addr, attempts=1, gap_s=0)
        detail = f" and still holds {residual:.4f} SOL" if residual is not None else ""
        state = "still exists" if live else "could not be verified"
        print(f"⚠️ Close of {pos_addr} reported SUCCESS but its position account {state}"
              f"{detail}. Keeping it tracked and retrying next tick; NOT journaling "
              "a close that did not happen.")
        return ({"success": False, "unsettled": True, "residualSol": residual,
                 "txHashes": res.get("txHashes") or [],
                 "error": f"close unverified — position account {state}"}, None)
    if position_live_onchain(pos_addr) is False:
        detail = err or (res or {}).get("error") or "unknown error"
        print(f"⚠️ Close of {pos_addr} reported failure ({detail}) but the position "
              f"is GONE on-chain — treating as closed.")
        return {"success": True, "txHashes": [], "verifiedByChain": True}, None
    return res, err

SETTLEMENT_DIR = os.path.join(PROFILE_DIR, "memories", "dlmm_settlements")

def queue_settlement(position, emergency_exit=False):
    if os.path.basename(position) != position:
        raise ValueError("Invalid settlement position")
    meta = get_position_metadata(position) or {}
    mint = meta.get("base_mint")
    if not mint or mint == SOL_MINT or meta.get("strategy") == "single_sided_reseed":
        return
    try:
        os.makedirs(SETTLEMENT_DIR, exist_ok=True)
        path = os.path.join(SETTLEMENT_DIR, position + ".json")
        # queued_at is the marker's age: every retry rewrites the file, so its
        # mtime never ages, and a stale deferral must be measurable to retire.
        item = {"position": position, "mint": mint, "last_attempt": 0, "queued_at": time.time()}
        if os.path.exists(path):
            if emergency_exit is not True:
                return
            with open(path) as src:
                item = json.load(src)
            if (not isinstance(item, dict) or item.get("position") != position
                    or item.get("mint") != mint):
                raise ValueError("Settlement marker mismatch")
            if item.get("emergency_exit") is True:
                return
        # A failed ordinary close can escalate to an emergency on a later tick.
        # Preserve retry/provenance fields when promoting that existing marker.
        item["emergency_exit"] = emergency_exit is True
        with open(path + ".tmp", "w") as out:
            json.dump(item, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(path + ".tmp", path)
    except (OSError, ValueError) as exc:
        print(f"⚠️ Settlement recording failed for {position}: {exc}")

# An unprovable inventory proof is retried every tick for this long, then
# deferred onto the 15m backoff with its reason. The executor's entry gate
# (settlementBlocksEntry) decides whether that deferral may unblock entries;
# it does only for fresh, small, priced dust.
SETTLEMENT_UNPROVEN_DEFER_S = 2 * 3600
SETTLEMENT_SWAP_DEFER_REASONS = ("swap_no_route", "net_recovery_below_floor", "swap_quote_threshold_unavailable")


def _write_settlement(path, item):
    with open(path + ".tmp", "w") as out:
        json.dump(item, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(path + ".tmp", path)


def _settlement_dust_value(pos, mint):
    """Wallet-wide token balance priced by a fresh quote (read-only, no tx)."""
    value, err = run_command_json(
        f"node {EXECUTOR_PATH} settlement-dust-value {shlex.quote(pos)} {shlex.quote(mint)}", timeout=30)
    if value and value.get("success") and isinstance(value.get("value_lamports"), str):
        return {"remaining_raw": value.get("raw"), "remaining_value_lamports": value["value_lamports"],
                "value_verdict": "priced", "valued_at": value.get("valued_at")}
    # A definite "no route" quote: nothing can recover this inventory, so the
    # executor's entry gate treats it like a deferred swap_no_route while the
    # verdict is fresh. It is not a value: remaining_value_lamports stays null.
    if value and value.get("success") and value.get("value_verdict") == "no_route":
        return {"remaining_raw": value.get("raw"), "remaining_value_lamports": None,
                "value_verdict": "no_route", "valued_at": value.get("valued_at")}
    print(f"⚠️ Settlement dust value unavailable for {pos}: {err or (value or {}).get('verdict')}")
    return {"remaining_value_lamports": None, "value_verdict": None, "valued_at": None}


def settle_pending():
    """One targeted retry per tick. Markers survive restarts; close is not settlement.

    state=pending is written only when a swap is about to be sent: it is what
    the entry gate reads, so a marker that is merely being re-checked must not
    flip back to blocking (2026-11-07: a dust proof that could never pass held
    every entry for over a day because each retry rewrote it to pending)."""
    if not os.path.isdir(SETTLEMENT_DIR):
        return
    candidates = []
    for name in os.listdir(SETTLEMENT_DIR):
        if name.endswith(".json"):
            path = os.path.join(SETTLEMENT_DIR, name)
            try:
                with open(path) as src:
                    item = json.load(src)
                candidates.append((item.get("last_attempt", 0), path, item))
            except (OSError, ValueError) as exc:
                print(f"⚠️ Invalid settlement marker {name}: {exc}")
    # Previously unrouteable/uneconomic inventory must not displace a pending
    # exit from this worker's single attempt. Preserve oldest-attempt fairness
    # within each class; deferred inventory retains its 15-minute backoff.
    for _, path, item in sorted(candidates, key=lambda candidate: (
            candidate[2].get("state") == "deferred", candidate[0], candidate[1])):
        pos, mint = item["position"], item["mint"]
        # Keep unavailable/uneconomic inventory explicit and retry at a bounded
        # cadence. It is neither settled nor valued at zero.
        if item.get("state") == "deferred" and time.time() - item.get("last_attempt", 0) < 900:
            continue
        if position_live_onchain(pos) is not False:
            continue
        # Do not sell inventory from a different open position in the same token.
        positions, error = get_meteora_portfolio_positions(get_wallet_address())
        if positions is None:
            return
        open_meta = [get_position_metadata(addr) for addr in positions]
        if any(not meta or not meta.get("base_mint") for meta in open_meta):
            return
        if any(meta["base_mint"] == mint for meta in open_meta):
            continue
        # Keep ordinary exits tight. STRKT's emergency dump failed at 1%, then
        # retried 42s later with a 4.6% lower quote. Start emergencies at the
        # existing retry ceiling rather than first imposing the tighter bound.
        # The executor reconciles any pending signature before another send.
        slippage_bps = 300 if item.get("emergency_exit") is True or item.get("last_attempt", 0) else 100
        # The executor may requote <=250,000 lamports at 300 bps. Its extra
        # allowance is at most one base fee; larger ordinary quotes stay tight.
        small_settlement_option = " --small-settlement" if slippage_bps == 100 else ""
        prior_state, prior_reason = item.get("state"), item.get("reason")
        if not isinstance(item.get("queued_at"), (int, float)):
            item["queued_at"] = time.time()  # legacy marker: its age starts now
        item["last_attempt"] = time.time()
        _write_settlement(path, item)
        balance_cmd = f"node {EXECUTOR_PATH} settlement-balance {shlex.quote(pos)} {shlex.quote(mint)}"
        bal, err = run_command_json(balance_cmd)
        if not bal or not bal.get("success") or "amount_raw" not in bal:
            reason = (bal or {}).get("reason")
            age_h = (time.time() - item["queued_at"]) / 3600
            print(f"⚠️ Settlement balance refused for {pos}: {reason or err or 'no response'} "
                  f"(marker age {age_h:.1f}h, state {item.get('state') or 'new'})")
            # Only a definite proof refusal defers; an in-flight swap signature
            # or a transient executor failure keeps retrying every tick.
            if (reason == "settlement_inventory_unproven" and not bal.get("pending_signatures")
                    and age_h * 3600 > SETTLEMENT_UNPROVEN_DEFER_S):
                item.update(state="deferred", reason=reason, **_settlement_dust_value(pos, mint))
                _write_settlement(path, item)
                print(f"⚠️ Settlement deferred {pos}: {reason}, remaining value "
                      f"{item.get('remaining_value_lamports')} lamports, quote {item.get('value_verdict')} "
                      "(entries unblock only if it is small or has no route)")
            return
        if bal["amount_raw"] != "0":
            item["state"] = "pending"  # a swap is about to be sent
            _write_settlement(path, item)
            result, err = run_command_json(
                f"DLMM_SETTLEMENT_POSITION={shlex.quote(pos)} node {EXECUTOR_PATH} swap {shlex.quote(mint)} SOL {shlex.quote('raw:' + bal['amount_raw'])} 15 {slippage_bps} 1{small_settlement_option}", timeout=90)
            if not result or not result.get("success"):
                reason = (result or {}).get("reason")
                if reason in SETTLEMENT_SWAP_DEFER_REASONS and not result.get("pending"):
                    item.update(state="deferred", reason=reason, remaining_raw=bal["amount_raw"])
                    _write_settlement(path, item)
                elif (prior_state == "deferred" and result and result.get("aborted") is True
                      and not result.get("pending")):
                    # Refused before anything was signed: the earlier deferral stands.
                    item.update(state="deferred", reason=prior_reason)
                    _write_settlement(path, item)
                print(f"⚠️ Settlement {item['state']} {pos}: {err or result}")
                return
            bal, err = run_command_json(balance_cmd)
        if bal and bal.get("success") and bal.get("amount_raw") == "0":
            os.unlink(path)
            # Settlement invalidates the earlier wallet-capacity refusal. The
            # pipeline still checks live balance/reserve before any new entry.
            _, err, code = run_command("redis-cli DEL sol:dlmm:capacity:wallet", timeout=2)
            if code:
                print(f"Warning: capacity resume failed; existing TTL will expire: {err}")
            print(f"✅ SOL settlement verified: {pos}")
        return

def get_wallet_sol_balance():
    try:
        data, err = run_command_json(f"node {EXECUTOR_PATH} spl-balance SOL")
        if data and "balance" in data:
            return float(data.get("balance", 0.0))
    except Exception as e:
        print(f"Warning: Error fetching SOL balance via executor: {e}")
    return 10.0

def get_active_positions():
    out, _, _ = run_command("redis-cli smembers sol:dlmm:active_positions")
    if not out:
        return []
    return [line.strip() for line in out.split('\n') if line.strip()]

def get_position_metadata(position_address):
    out, _, _ = run_command(f"redis-cli get \"sol:dlmm:position:{position_address}\"")
    if not out or out == "(nil)":
        return None
    try:
        return json.loads(out)
    except:
        return None

# How far back an adoption reads the close journal. The file grows ~1 MB a
# month and adoption is rare, but this runs inside the 20s loop — a bounded tail
# keeps a pathological file from stalling a tick.
ADOPT_JOURNAL_TAIL_BYTES = 512 * 1024


def recover_position_metadata(pos_addr, pool):
    """Best-effort provenance for a position the reclaim path is adopting.

    An adopted position used to enter Redis as a blank: no pair, no base_mint,
    no mode, strategy "spot". That blank is not neutral — it silently opts the
    position out of every mode-specific rail (STACY-SOL's turnover 5m OOR fuse
    became the 30m default on 2026-08-31), out of the auto-swap that settles a
    filled bag (no base_mint means nothing to sell), and out of the rug and
    momentum checks that key on the mint.

    Our own close journal is the authority here rather than the chain: mode and
    strategy are labels we assigned and the chain never knew them. Returns {}
    when nothing is recoverable — a blank adoption is still better than none.

    POSITION-level facts (its real age) come only from an exact position match;
    a pool match yields POOL-level facts only, because an earlier ticket in the
    same pool is a different ticket.
    """
    # Executor writes this exact-position provenance before broadcasting, so
    # adoption after timeout does not invent a mode/root from an older close.
    if re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", pos_addr):
        entry_path = os.path.join(PROFILE_DIR, "memories", "dlmm_entries", pos_addr + ".json")
        try:
            with open(entry_path, encoding="utf-8") as entry_file:
                entry = json.load(entry_file)
            if entry.get("position") == pos_addr and entry.get("pool") == pool:
                return entry
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            print(f"⚠️ Entry provenance unreadable for {pos_addr}: {exc}")
    path = os.path.join(PROFILE_DIR, "memories", "dlmm_closes.jsonl")
    try:
        size = os.path.getsize(path)
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            if size > ADOPT_JOURNAL_TAIL_BYTES:
                f.seek(size - ADOPT_JOURNAL_TAIL_BYTES)
                f.readline()  # discard the partial line the seek landed inside
            rows = f.readlines()
    except Exception as e:
        print(f"⚠️ Adoption metadata lookup failed: {e}")
        return {}

    def _is_blank_adoption(rec):
        """True for a row a BLANK adoption closed out. It names the pool as the
        pair and carries no mint, so it knows nothing worth recovering — and its
        age_min is measured from the adoption, not from the mint. Reading
        provenance out of one just launders the original gap into the next
        adoption, which is exactly what the newest STACY-SOL row would have done.
        """
        return rec.get("pair") == rec.get("pool") and not rec.get("base_mint")

    # Newest first, filling only what is still missing: the most recent row that
    # KNOWS a field wins, and a later blank never overwrites an earlier fact.
    out = {}
    for line in reversed(rows):
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if _is_blank_adoption(rec):
            continue
        is_position_match = rec.get("position") == pos_addr
        if not is_position_match and rec.get("pool") != pool:
            continue
        for key in ("pair", "base_mint", "mode"):
            if not out.get(key) and rec.get(key):
                out[key] = rec[key]
        if not out.get("base_symbol") and out.get("pair"):
            out["base_symbol"] = out["pair"].split("-")[0]
        if is_position_match:
            for key in ("strategy", "recenter_of", "root_chain_id", "parent_position"):
                if not out.get(key) and rec.get(key):
                    out[key] = rec[key]
            # log_close writes ts + age_min, so the mint time is recoverable —
            # which is what lets an adopted position keep honest age protection
            # instead of being treated as newborn (see the SUSPECT-READ GUARD).
            if not out.get("deployed_at"):
                try:
                    out["deployed_at"] = int(rec["ts"]) - int(float(rec["age_min"]) * 60)
                except (KeyError, TypeError, ValueError):
                    pass
    return {k: v for k, v in out.items() if v}


def build_report_row(pos_addr, pair, pool, meta, pool_liquidity_usd, pnl_pct, pnl_sol_actual,
                      in_range, fee_per_tvl_24h, api_available, bp, active_price, entry_price,
                      peak_pnl, trailing_active, close_reason, now, *, fee_yield_available=True):
    """Builds one status-table row dict, shared by --report-only and live (HOLD) runs
    so both render through the same Telegram template instead of drifting per-run."""
    oor_val, _, _ = run_command(f"redis-cli get sol:dlmm:position:{pos_addr}:oor_since")
    oor_minutes = (now - int(oor_val)) / 60.0 if oor_val and oor_val != "(nil)" else 0.0
    hold_val, _, _ = run_command(f"redis-cli get \"sol:dlmm:position:{pos_addr}:ai_hold_until\"")
    ai_hold_active = hold_val and hold_val != "(nil)" and int(hold_val) > now
    return {
        "position": pos_addr,
        "pair": pair,
        "pool": pool,
        "base_mint": meta.get("base_mint"),
        "base_symbol": meta.get("base_symbol"),
        "mode": meta.get("mode", "multiday"),
        "pool_liquidity_usd": round(pool_liquidity_usd, 0) if pool_liquidity_usd is not None else None,
        "strategy": meta.get("strategy", "spot"),
        "pnl_pct": round(pnl_pct, 4),
        "pnl_sol": round(pnl_sol_actual, 9) if pnl_sol_actual is not None else None,
        "in_range": in_range,
        "oor_minutes": round(oor_minutes, 1),
        "fee_per_tvl_24h": round(fee_per_tvl_24h, 2) if fee_yield_available else None,
        # Deterministic days-to-breakeven: loss% / (fee% earned per 24h).
        # Computed here so the AI does NOT do this division by hand (it gets it wrong).
        # Only meaningful when underwater AND earning fees; otherwise 0 (= no breakeven concern).
        "break_even_days": (round(abs(pnl_pct) / fee_per_tvl_24h, 2) if (pnl_pct < 0 and fee_per_tvl_24h > 0) else 0.0) if fee_yield_available else None,
        "unclaimed_fees_sol": round(bp.get("unclaimed_fees_sol", 0.0) if (api_available and bp) else 0.0, 6),
        "pool_price": active_price,
        "entry_price": entry_price,
        "age_minutes": round((now - meta.get("deployed_at", now)) / 60.0, 1),
        "size_sol": meta.get("size_sol", 0.5),
        "peak_pnl": round(peak_pnl, 4),
        "trailing_active": trailing_active,
        "ai_hold_active": ai_hold_active,
        "triggered_rules": [close_reason] if close_reason else [],
        "hard_rule": close_reason and ("Stop-Loss" in close_reason or "Pumped far" in close_reason
                                       or exit_profile.is_p1_reason(close_reason)),
        # "p1" positions have no AI-deferrable exit; the exit-review gate skips them.
        "exit_profile": exit_profile.position_profile(meta) if meta.get("mode") == "pulse" else None,
    }

def render_status_report(report_rows, sol_price_usd, trailing_trigger_pct, min_fee_tvl_24h_limit, max_oor_minutes, header_label="DLMM Position Status"):
    """Renders the fixed Telegram status template from report_rows. Used by both
    --report-only and live runs (for positions that end the cycle in HOLD) so the
    delivered format never depends on which code path produced the data."""
    ts_str = local_time_str()
    lines = [f"{header_label} — {ts_str}", f"📊 Active Positions: {len(report_rows)}"]
    if not report_rows:
        lines.append("\nNo active positions. Bot is idle.")
    for r in report_rows:
        age_h = int(r["age_minutes"] // 60)
        age_m = int(r["age_minutes"] % 60)
        age_str = f"{age_h}h{age_m:02d}m" if age_h > 0 else f"{r['age_minutes']:.0f}m"
        range_str = "🟢 In Range" if r["in_range"] else f"🔴 OOR {r['oor_minutes']:.0f}m"
        risk = []
        if r["triggered_rules"]:
            risk.append(f"⚠️ Triggered: {', '.join(r['triggered_rules'])}")
        else:
            risk.append("✅ No triggered rules")
        if r["trailing_active"]:
            risk.append(f"⚠️ Trailing stop ACTIVE (peak {r['peak_pnl']:+.2f}%)")
        else:
            risk.append(f"✅ No trailing stop (needs +{trailing_trigger_pct:.0f}% PnL)")
        if r["ai_hold_active"]:
            risk.append("⚠️ AI hold override active")
        else:
            risk.append("✅ No AI hold override")
        if r["fee_per_tvl_24h"] is None:
            risk.append("⚠️ Fee/TVL unavailable")
        elif r["fee_per_tvl_24h"] >= min_fee_tvl_24h_limit:
            risk.append(f"✅ Healthy Fee/TVL ({r['fee_per_tvl_24h']:.2f}% ≥ {min_fee_tvl_24h_limit:.0f}% min)")
        else:
            risk.append(f"⚠️ Low Fee/TVL ({r['fee_per_tvl_24h']:.2f}% < {min_fee_tvl_24h_limit:.0f}% min)")
        if r["in_range"]:
            risk.append("✅ In range (earning fees)")
        else:
            risk.append(f"⚠️ Out of range {r['oor_minutes']:.0f}m (limit {max_oor_minutes}m)")
        if r["triggered_rules"]:
            summary = f"⚠️ Rule triggered: {r['triggered_rules'][0]}. AI reviewing."
        elif not r["in_range"]:
            summary = f"⏳ Out of range {r['oor_minutes']:.0f}m. Monitoring."
        elif r["fee_per_tvl_24h"] is None:
            summary = "Fee yield unavailable. Monitoring position risk."
        else:
            summary = "Position healthy, earning fees. No action needed."
        # Pipe-table card: rendered natively by the deliverer's Bot API 10.1
        # rich-message path (config platforms.telegram.extra.rich_messages:
        # true). Tables trigger _needs_rich_rendering -> sendRichMessage, so
        # they render as a real table with no MarkdownV2 flattening/escapes.
        # Compact layout: 4 merged rows instead of 12, and only ⚠️ risk
        # bullets are printed — a healthy position shows just table + summary.
        pnl_usd_str = ""
        if sol_price_usd:
            pnl_usd = (r['pnl_sol'] * sol_price_usd) if r.get('pnl_sol') is not None else (r['size_sol'] * (r['pnl_pct'] / 100) * sol_price_usd)
            pnl_usd_str = f" (${pnl_usd:+.2f})"
        fee_yield_text = f"{r['fee_per_tvl_24h']:.2f}%" if r['fee_per_tvl_24h'] is not None else "unavailable"
        fees_usd_str = f" (${r['unclaimed_fees_sol'] * sol_price_usd:.2f})" if sol_price_usd else ""
        size_str = f"{r['size_sol']:.4f}".rstrip('0').rstrip('.')
        warnings = [b for b in risk if b.startswith("⚠️")]
        lines += [
            "",
            "---",
            "",
            f"### {r['pair']} ({r['mode']})",
            f"`{r['position']}`",
            "",
        ] + md_table([
            ("PnL", f"{r['pnl_pct']:+.2f}%{pnl_usd_str} · peak {r['peak_pnl']:+.2f}%"),
            ("Range", f"{range_str} · age {age_str}"),
            ("Fee/TVL 24h", f"{fee_yield_text} · unclaimed {r['unclaimed_fees_sol']:.4f} SOL{fees_usd_str}"),
            ("Size", f"{size_str} SOL @ {r['entry_price']:.8f} → {r['pool_price']:.8f}"),
        ]) + [""] + [f"- {b}" for b in warnings] + ([""] if warnings else []) + [
            f"→ {summary}",
        ]
    return "\n".join(lines)

# local indicators are imported and check_local_indicators is used directly below.

def adverse_exit(reason):
    """A positive mark cannot turn a defensive exit into a quick re-entry."""
    return any(label in reason.lower() for label in (
        "stop-loss", "stop_loss", "downtrend", "rug", "dump",
        "sell pressure", "momentum", "giveback"))


def protect_tight_exit(reason, mode, pnl_pct, change_h1, emergency=False):
    """Risk floors outrank profit reasons; tight stops cannot be vetoed by holds."""
    if mode not in ("turnover", "pulse"):
        return reason, False
    if emergency or (reason and "stop-loss" in reason.lower()):
        return reason, True
    # PERPSPAD: trailing occupied `close_reason`, hiding the -2.5% floor,
    # then a bullish indicator deferred it all the way to the -8% hard SL.
    if (change_h1 is not None and change_h1 <= DOWNTREND_1H_PCT
            and pnl_pct <= DOWNTREND_PNL_TIGHT_PCT):
        reason = (f"Sustained downtrend dump (1h {change_h1:+.1f}% <= {DOWNTREND_1H_PCT}% "
                  f"& PnL {pnl_pct:.2f}% <= {DOWNTREND_PNL_TIGHT_PCT}%) — risk floor")
    elif pnl_pct <= DOWNTREND_PNL_ONLY_TIGHT_PCT:
        reason = (f"Downtrend dump, unconfirmed (PnL {pnl_pct:.2f}% <= "
                  f"{DOWNTREND_PNL_ONLY_TIGHT_PCT}%, no 1h confirmation) — risk floor")
    # The turnover age limit bounds capital occupancy; a price indicator or AI
    # hold must not extend that existing limit after the stale-ticket rule fires.
    if mode == "turnover" and reason and reason.lower().startswith("stale ticket re-pin"):
        return reason, True
    protected = bool(reason and any(label in reason.lower() for label in (
        "trailing take-profit", "downtrend dump", "fast-out dump exit", "peak-giveback stop")))
    return reason, protected


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-enforce", action="store_true", help="With --report-only: do not execute emergency closes (pure reporting)")
    parser.add_argument("--report-only", action="store_true", help="Output position status JSON without executing any closes")
    parser.add_argument("--override-close", type=str, default=None, metavar="POSITION_ADDR", help="AI-decided force-close for a specific position")
    parser.add_argument("--override-hold", type=str, default=None, metavar="POSITION_ADDR", help="AI-decided hold — skip auto-close rules for this position")
    parser.add_argument("--hold-minutes", type=int, default=30, help="Minutes to hold (used with --override-hold)")
    parser.add_argument("--dry-run", action="store_true", help="With --override-hold: print the hold that would be placed, write nothing")
    parser.add_argument("--reset-trailing", type=str, default=None, metavar="POSITION_ADDR", help="Reset peak_pnl and trailing_active after a standalone fee claim")
    parser.add_argument("--reason", type=str, default="AI decision", help="Reason string for close/hold (logged)")
    parser.add_argument("--force", action="store_true", help="Bypass the health GUARD on --override-close (close a healthy in-range high-fee position anyway)")
    parser.add_argument("--settle-pending", action="store_true", help="Retry one recorded exit settlement")
    parser.add_argument("--cleanup-tokens", action="store_true", help="Swap all leftover SPL token balances back to SOL")
    parser.add_argument("--min-swap-sol", type=float, default=0.005, help="Minimum SOL value threshold to trigger cleanup swap (default: 0.005)")
    cli = parser.parse_args()

    if cli.settle_pending:
        if cli.dry_run or cli.report_only or cli.no_enforce or os.environ.get("DRY_RUN", "").lower() in ("true", "1"):
            return
        settle_pending()
        return
    print("🔄 Starting DLMM Position Monitor")
    params = load_soul_dlmm_params()
    stop_loss_pct = params["STOP_LOSS_PCT"]
    trailing_trigger_pct = params["TRAILING_TRIGGER_PCT"]
    trailing_drop_pct = params["TRAILING_DROP_PCT"]
    turnover_trailing_trigger_pct = params["TURNOVER_TRAILING_TRIGGER_PCT"]
    turnover_trailing_drop_pct = params["TURNOVER_TRAILING_DROP_PCT"]
    max_bins_pumped_above = params["MAX_BINS_PUMPED_ABOVE"]
    max_oor_minutes = params["MAX_OOR_MINUTES"]
    oor_downside_max_minutes = params["OOR_DOWNSIDE_MAX_MINUTES"]
    turnover_max_oor_minutes = params["TURNOVER_MAX_OOR_MINUTES"]
    turnover_sol_side_oor_minutes = params["TURNOVER_SOL_SIDE_OOR_MINUTES"]
    min_age_before_yield_check = params["MIN_AGE_BEFORE_YIELD_CHECK"]
    pulse_min_age_before_yield_check = params["PULSE_MIN_AGE_BEFORE_YIELD_CHECK"]
    min_fee_tvl_24h_limit = params["MIN_FEE_TVL_24H_LIMIT"]
    min_fee_tvl_24h_tight_limit = params["MIN_FEE_TVL_24H_TIGHT_LIMIT"]
    min_exit_liquidity_usd = params["MIN_EXIT_LIQUIDITY_USD"]
    turnover_max_hold_minutes = params["TURNOVER_MAX_HOLD_MINUTES"]

    print(f"Loaded SOUL.md parameters -> SL: {stop_loss_pct:.1f}%, Trailing TP Trigger: {trailing_trigger_pct:.1f}%, Trailing TP Drop: {trailing_drop_pct:.1f}%, Trailing TP (turnover): {turnover_trailing_trigger_pct:.1f}%/{turnover_trailing_drop_pct:.1f}%, Max Bins Pumped Above: {max_bins_pumped_above}, Max OOR: {max_oor_minutes}m (turnover {turnover_max_oor_minutes}m token-side / {turnover_sol_side_oor_minutes}m SOL-side), Min Age for Yield Check: {min_age_before_yield_check:.1f}m (pulse {pulse_min_age_before_yield_check:.1f}m), Min Fee/TVL: {min_fee_tvl_24h_limit:.2f}% (tight {min_fee_tvl_24h_tight_limit:.2f}%), Downtrend PnL: {DOWNTREND_PNL_PCT:.1f}%/{DOWNTREND_PNL_ONLY_PCT:.1f}% (tight {DOWNTREND_PNL_TIGHT_PCT:.1f}%/{DOWNTREND_PNL_ONLY_TIGHT_PCT:.1f}%), Turnover re-center: {params['TURNOVER_RECENTER_STRIKES']}/24h then {params['TURNOVER_STRIKE_COOLDOWN_HOURS']:.0f}h pool cooldown, CB {params['TURNOVER_CB_LOSS_SOL']:+.3f} SOL, Turnover max hold: {turnover_max_hold_minutes:.0f}m (stale re-pin)")
    
    # --reset-trailing: reset peak_pnl + trailing_active after a standalone fee claim
    if cli.reset_trailing:
        meta = get_position_metadata(cli.reset_trailing)
        if not meta:
            print(f"Position {cli.reset_trailing} not found in Redis.")
            sys.exit(1)
        meta["peak_pnl"] = 0.0
        meta["trailing_active"] = False
        run_command(f"redis-cli set \"sol:dlmm:position:{cli.reset_trailing}\" '{json.dumps(meta)}'")
        print(f"🔄 Trailing TP state reset for {meta.get('pair', cli.reset_trailing)} — peak_pnl→0, trailing_active→False")
        sys.exit(0)

    # --cleanup-tokens: swap all leftover SPL token balances back to SOL
    if cli.cleanup_tokens:
        print("🧹 Token Cleanup: scanning wallet for leftover SPL tokens...")
        tokens_data, tokens_err = run_command_json(f"node {EXECUTOR_PATH} list-tokens")
        if not tokens_data or not tokens_data.get("success"):
            print(f"Failed to list tokens: {tokens_err or tokens_data}")
            sys.exit(1)
        tokens = tokens_data.get("tokens", [])
        print(f"Found {len(tokens)} non-zero SPL token(s) in wallet.")
        swapped = 0
        skipped = 0
        for t in tokens:
            mint = t.get("mint")
            balance = float(t.get("balance", 0))
            if not mint or balance <= 0:
                continue
            # Get current price in SOL via active-bin lookup or DexScreener
            try:
                import urllib.request
                dex_url = f"https://api.dexscreener.com/latest/dex/tokens/{mint}"
                req = urllib.request.Request(dex_url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=6) as resp:
                    dex_data = json.loads(resp.read())
                pairs = dex_data.get("pairs") or []
                sol_pairs = [p for p in pairs if (p.get("quoteToken") or {}).get("symbol") == "SOL"]
                price_sol = float((sol_pairs[0].get("priceNative") or 0)) if sol_pairs else 0.0
            except Exception:
                price_sol = 0.0
            est_sol = balance * price_sol
            print(f"  Token {mint[:8]}...: {balance:.4f} tokens × {price_sol:.8f} SOL = ~{est_sol:.4f} SOL")
            if est_sol < cli.min_swap_sol:
                print(f"  ⏭ Skipping (value {est_sol:.4f} SOL < min {cli.min_swap_sol} SOL)")
                skipped += 1
                continue
            print(f"  🔄 Swapping {balance:.4f} tokens back to SOL...")
            # Manual recovery uses the same impact and positive-net floor as settlement.
            swap_res, swap_err = run_command_json(f"node {EXECUTOR_PATH} swap {mint} SOL {balance} 15 300 1", timeout=90)
            if swap_res and swap_res.get("success"):
                print(f"  ✅ Swapped. Tx: {swap_res.get('txHash', '?')}")
                swapped += 1
            else:
                print(f"  ❌ Swap failed: {swap_err or swap_res.get('error') if swap_res else 'No response'}")
        print(f"\n🧹 Cleanup done: {swapped} swapped, {skipped} skipped (dust).")
        sys.exit(0)

    # --dry-run only means anything on the hold path. Every other path here
    # closes, claims or swaps for real, and a flag that looks protective while
    # protecting nothing is worse than no flag — so refuse the combination
    # rather than accept it and ignore it.
    if cli.dry_run and not cli.override_hold:
        print("--dry-run is only supported with --override-hold; it does not make any other path safe.")
        sys.exit(2)

    # --override-hold: set AI hold flag in Redis, skip auto-close for N minutes
    if cli.override_hold:
        try:
            set_ai_hold(cli.override_hold, cli.hold_minutes, cli.reason, cli.dry_run)
        except (ValueError, RuntimeError) as exc:
            print(str(exc))
            sys.exit(2)
        print(f"{'🧪 DRY RUN — would set' if cli.dry_run else '✋ Set'} AI HOLD for {cli.override_hold}, {cli.hold_minutes}m. Reason: {cli.reason}")
        sys.exit(0)

    # --override-close: force-close a specific position immediately (AI decision)
    if cli.override_close:
        meta = get_position_metadata(cli.override_close)
        if not meta:
            print(f"Position {cli.override_close} not found in Redis.")
            sys.exit(1)
        is_dry = meta.get("tx_hash") == "DRY_RUN_TX_HASH"

        # Fetch live metrics (shared by the health GUARD below and daily-PnL booking after close).
        guard_pnl_pct = None
        guard_fee_tvl = 0.0
        guard_in_range = None
        guard_break_even = 0.0
        if not is_dry:
            guard_wallet = get_wallet_address()
            if guard_wallet:
                guard_bp_dict, _ = get_meteora_portfolio_positions(guard_wallet)
                guard_bp = guard_bp_dict.get(cli.override_close) if guard_bp_dict else None
                if guard_bp:
                    guard_pnl_pct = guard_bp.get("pnl_pct", 0.0)
                    guard_fee_tvl = observed_fee_yield(guard_bp) or 0.0
                    guard_in_range = not guard_bp.get("is_out_of_range", False)
                    if guard_pnl_pct is not None and guard_pnl_pct < 0 and guard_fee_tvl > 0:
                        guard_break_even = round(abs(guard_pnl_pct) / guard_fee_tvl, 2)

        # HEALTH GUARD — block closing a healthy, in-range, high-fee, near-break-even position.
        # Mirrors the DLMM cron's GUARD so ANY caller (gateway agent, manual, cron) is bound by it.
        # Pass --force to override (genuine manual intervention). Skipped when live data is unavailable
        # (can't verify → defer to caller) and for dry-run positions.
        if (not cli.force and guard_in_range is True and guard_fee_tvl >= 10
                and guard_pnl_pct is not None and guard_pnl_pct > -20 and guard_break_even < 5):
            print(f"🛑 GUARD: refusing to close healthy {meta.get('pair')} — "
                  f"in-range, fee/TVL {guard_fee_tvl:.1f}% (>=10), PnL {guard_pnl_pct:+.2f}% (>-20), "
                  f"break_even {guard_break_even}d (<5). Pass --force to override.")
            sys.exit(2)

        # AI HOLD CHECK — respect hold flag set by a previous cron run.
        # --override-close bypasses the rules-based path where hold is normally checked,
        # so we must re-check here. Bypass only when: --force is passed, OR PnL <= hard SL (-25%)
        # — genuine emergency that no hold should block.
        if not cli.force and not is_dry and guard_in_range is True:
            hold_val, _, _ = run_command(f"redis-cli get \"sol:dlmm:position:{cli.override_close}:ai_hold_until\"")
            if hold_val and hold_val != "(nil)":
                try:
                    hold_until_ts = int(hold_val)
                    now_ts = int(time.time())
                    if hold_until_ts > now_ts:
                        is_emergency = guard_pnl_pct is not None and guard_pnl_pct <= -25.0
                        if not is_emergency:
                            mins_left = (hold_until_ts - now_ts) / 60.0
                            print(f"✋ AI HOLD active for {meta.get('pair')} ({mins_left:.0f}m left) — "
                                  f"refusing --override-close. PnL {guard_pnl_pct:+.2f}% above hard SL. "
                                  f"Pass --force to override the hold.")
                            sys.exit(2)
                        else:
                            print(f"⚡ AI HOLD bypassed: PnL {guard_pnl_pct:+.2f}% <= -25% (hard SL emergency).")
                except (ValueError, TypeError):
                    pass

        print(f"🤖 AI FORCE-CLOSE: {meta.get('pair')} — Reason: {cli.reason}")
        env_prefix = "DRY_RUN=true " if is_dry else ""
        close_res, close_err = close_position(cli.override_close, env_prefix,
                                              get_wallet_address(), is_dry)
        if close_res and close_res.get("success"):
            run_command(f"redis-cli srem sol:dlmm:active_positions \"{cli.override_close}\"")
            run_command(f"redis-cli del \"sol:dlmm:position:{cli.override_close}\"")
            run_command(f"redis-cli del \"sol:dlmm:position:{cli.override_close}:oor_since\"")
            run_command(f"redis-cli del \"sol:dlmm:position:{cli.override_close}:ai_hold_until\"")
            if meta.get("pool"):
                clear_signal_seen(meta["pool"])
            txs = close_res.get("txHashes", [close_res.get("txHash", "?")])
            print(f"✅ Force-closed. TX: {txs[0] if txs else '?'}")
            # Set re-entry cooldown (same as auto-close path)
            base_symbol_cd = meta.get("base_symbol", meta.get("pair", "").split("-")[0]).upper()
            reason_lower = cli.reason.lower()
            is_dump_close = any(kw in reason_lower for kw in ("trailing", "dump", "stop-loss", "stop_loss", "sell pressure", "momentum", "giveback"))
            cooldown_secs = 7200 if is_dump_close else 3600
            cooldown_key = f"sol:dlmm:cooldown:{base_symbol_cd}"
            run_command(f"redis-cli set \"{cooldown_key}\" \"{cli.reason[:120]}\" ex {cooldown_secs}")
            mint_cd_key = mint_cooldown_key(meta)
            if mint_cd_key:
                run_command(f"redis-cli set \"{mint_cd_key}\" \"{cli.reason[:120]}\" ex {cooldown_secs}")
            print(f"🚫 Re-entry cooldown set for {base_symbol_cd}: {cooldown_secs // 3600}h")
            # Book daily realized PnL — same as the auto-close path so override-closes are not invisible to WR/stats.
            if not is_dry and guard_pnl_pct is not None:
                today = local_date_str()  # day in DLMM_TZ (default UTC), not the host zone
                pnl_key = f"sol:dlmm:pnl:daily:{today}"
                current_pnl_str, _, _ = run_command(f"redis-cli hget {pnl_key} total_sol")
                current_pnl = float(current_pnl_str) if current_pnl_str and current_pnl_str != "(nil)" else 0.0
                size_sol = meta.get("size_sol", DEFAULT_DEPLOY_SOL)
                # Use Meteora's exact pnlSol when available; fall back to pct×size estimate
                _guard_pnl_sol = guard_bp.get("pnl_sol") if guard_bp else None
                realized_sol = _guard_pnl_sol if _guard_pnl_sol is not None else size_sol * (guard_pnl_pct / 100.0)
                run_command(f"redis-cli hset {pnl_key} total_sol {current_pnl + realized_sol}")
                run_command(f"redis-cli hincrby {pnl_key} count_exits 1")
                if realized_sol < 0:
                    run_command(f"redis-cli hincrby {pnl_key} count_losses 1")
                    # Repeat-loss escalation: extend cooldown if same token loses repeatedly within 7 days
                    loss_streak_key = f"sol:dlmm:loss_streak:{base_symbol_cd}"
                    run_command(f"redis-cli incr \"{loss_streak_key}\"")
                    run_command(f"redis-cli expire \"{loss_streak_key}\" 604800")
                    streak_str, _, _ = run_command(f"redis-cli get \"{loss_streak_key}\"")
                    loss_streak = int(streak_str) if streak_str and streak_str.strip().lstrip('-').isdigit() else 1
                    if loss_streak >= 2:
                        escalated_secs = 259200 if loss_streak >= 3 else 86400  # 3+ losses→72h, 2 losses→24h
                        run_command(f"redis-cli expire \"{cooldown_key}\" {escalated_secs}")
                        if mint_cd_key:
                            run_command(f"redis-cli expire \"{mint_cd_key}\" {escalated_secs}")
                        print(f"🔴 REPEAT LOSS #{loss_streak} in 7d — escalated {base_symbol_cd} cooldown to {escalated_secs // 3600}h")
                # A nonnegative pre-close mark is not a settled cash win. Keep
                # the existing loss history and ordinary cooldown until expiry.
                # operator_confirmed: this is the --close path, so "rug" in the
                # reason was typed by a human looking at the pool. That IS the
                # second opinion the automatic path has to fetch, and there is
                # no live liquidity read on this branch to fetch it with.
                maybe_blacklist_rug(meta, guard_pnl_pct,
                                    rug_event=(cli.reason if "rug" in reason_lower else None),
                                    operator_confirmed=True)
                print(f"📊 Daily pre-close LP mark booked (not settled cash): {realized_sol:+.4f} SOL ({guard_pnl_pct:+.2f}%)")
            # close_position persisted the settlement before closing the LP.
            # The independent worker owns balance reads and swaps.
            print("SOL settlement queued; the background worker verifies the result.")
        else:
            print(f"❌ Force-close failed: {close_err or close_res}")
        sys.exit(0)

    recover_close_intents()
    active_positions = get_active_positions()
    if not active_positions:
        print("No tracked DLMM positions; checking on-chain positions for recovery.")
        
    # Get current positions from Meteora Portfolio API (reliable vs SDK which requires fully-initialized bin arrays)
    blockchain_positions = {}
    api_available = False
    meteora_sol_price = 0.0
    wallet_address = get_wallet_address()
    if wallet_address:
        # Discovery enriches known positions but must not consume a full risk
        # cycle during an indexer outage. With no tracked positions, retain the
        # longer recovery budget so orphan discovery can still complete.
        discovery_timeout = 3 if active_positions else 15
        bp_dict, bp_err = get_meteora_portfolio_positions(wallet_address, timeout=discovery_timeout)
        if bp_dict is not None:
            blockchain_positions = bp_dict
            api_available = True
            meteora_sol_price = next((v["sol_price_usd"] for v in bp_dict.values() if v.get("sol_price_usd")), 0.0)
            print(f"Meteora Portfolio API: {len(bp_dict)} position(s) found on-chain")
        else:
            print(f"Meteora Portfolio API failed ({bp_err}). Falling back to SDK.")
            bp_list, bp_err2 = run_command_json(f"node {EXECUTOR_PATH} positions",
                                                timeout=3 if active_positions else 30)
            if bp_list and isinstance(bp_list, list):
                for bp in bp_list:
                    blockchain_positions[bp["position"]] = bp
    else:
        print("Warning: SOLANA_PUBLIC_KEY not found. Skipping on-chain verification.")

    now = int(time.time())
    report_rows = []
    pending_observers = []  # bounded in-memory snapshots; no observer I/O on the risk path

    # --- Reconciliation: adopt/reclaim on-chain positions Redis doesn't know about ---
    # The wide-range deploy path can mint a position NFT and then fail to add liquidity,
    # leaving an untracked 0-deposit zombie on-chain that the monitor is blind to (this is
    # exactly how the 5-on-chain / 3-tracked mismatch happens). Reconcile the full on-chain
    # set against Redis: close empty zombies to reclaim rent; adopt funded-but-untracked
    # positions so they get managed. Skip entirely in report-only mode (never mutate).
    if api_available and blockchain_positions:
        tracked = set(active_positions)
        for oc_addr, oc_bp in blockchain_positions.items():
            existing_meta = get_position_metadata(oc_addr)
            if existing_meta:
                if oc_addr not in tracked and not cli.report_only:
                    # Preserve trailing peaks and entry provenance when only set membership was lost.
                    run_command(f'redis-cli sadd sol:dlmm:active_positions "{oc_addr}"')
                continue
            bal_sol = oc_bp.get("balances_sol", 0.0)
            oc_pool = oc_bp.get("pool", "")
            if bal_sol < 1e-6:
                # Empty zombie NFT — reclaim rent.
                if cli.report_only:
                    print(f"🧟 [report-only] Untracked EMPTY position {oc_addr} (pool {oc_pool}) — would close to reclaim rent.")
                    continue
                print(f"🧟 Untracked EMPTY position {oc_addr} (pool {oc_pool}) — closing to reclaim rent.")
                close_res, close_err = close_position(oc_addr, "", wallet_address, empty_only=True)
                if close_res and close_res.get("success"):
                    print(f"✅ Reclaimed empty position {oc_addr}.")
                    continue
                if not (close_res and close_res.get("funded")):
                    print(f"⚠️ Empty-only reclaim deferred for {oc_addr}: {close_err or (close_res and close_res.get('error'))}")
                    continue
                print(f"➕ RPC proves {oc_addr} is funded despite the API zero; adopting it.")
            # Funded but untracked — adopt into Redis so the main loop manages it.
            if cli.report_only:
                print(f"➕ [report-only] Untracked FUNDED position {oc_addr} ({bal_sol:.4f} SOL) — would adopt.")
                continue
            # The portfolio API can keep listing a position for a while after
            # its close settled. Adopting that stale row re-closes it every tick
            # ("not found" -> verified gone -> another close card + journal row).
            # A targeted account read is authoritative; only a proven absence
            # skips, an RPC failure (None) still adopts.
            if position_live_onchain(oc_addr) is False:
                print(f"👻 Portfolio API still lists {oc_addr} (pool {oc_pool}) but its account is gone"
                      " on-chain; stale index, not adopting.")
                continue
            # Recover what we knew about this position before it was orphaned.
            # Adopting it blank leaves it managed by the DEFAULT rails rather
            # than its own — which is half of what made STACY-SOL expensive.
            prov = recover_position_metadata(oc_addr, oc_pool)
            adopt_deployed_at = prov.get("deployed_at")
            print(f"➕ Adopting untracked FUNDED position {oc_addr} (pool {oc_pool}, {bal_sol:.4f} SOL) into Redis"
                  + (f" as {prov['pair']}"
                     + (f" ({prov['mode']})" if prov.get("mode") else "")
                     if prov.get("pair") else " (provenance unknown)") + ".")
            run_command(f"redis-cli sadd sol:dlmm:active_positions \"{oc_addr}\"")
            adopt_meta = {
                "pool": oc_pool,
                "pair": prov.get("pair") or oc_pool,
                "base_mint": prov.get("base_mint") or "",
                "base_symbol": prov.get("base_symbol") or "",
                "entry_price": oc_bp.get("pool_price", 0.0), "entry_bin": 0,
                "bin_step": oc_bp.get("bin_step") or prov.get("bin_step") or 0,
                "bins_below": 0, "bins_above": 0, "size_sol": bal_sol,
                # The real mint time when the journal could name it; otherwise
                # now, which is a placeholder for "unknown" and is flagged as
                # such by adopted_age_known below — never read it as an age.
                "deployed_at": adopt_deployed_at or now,
                "tx_hash": "ADOPTED",
                "strategy": prov.get("strategy") or "spot",
                "amount_x": 0, "amount_y": 0, "adopted": True,
                "adopted_age_known": bool(adopt_deployed_at),
            }
            for key in ("entry_price", "entry_bin", "bins_below", "bins_above",
                        "size_sol", "amount_x", "amount_y", "sol_is_x", "signal",
                        "root_chain_id", "parent_position", "dev"):
                if prov.get(key) is not None:
                    adopt_meta[key] = prov[key]
            # Only ever set a mode we actually recovered. An absent mode makes
            # the consumers fall back to `multiday`, and the re-center path
            # below refuses to act on that guess.
            if prov.get("mode"):
                adopt_meta["mode"] = prov["mode"]
            if prov.get("recenter_of"):
                adopt_meta["recenter_of"] = prov["recenter_of"]
            run_command("redis-cli set \"sol:dlmm:position:%s\" '%s'" % (oc_addr, json.dumps(adopt_meta)))
        # Refresh active set after adoption so the main loop manages newly-adopted entries.
        active_positions = get_active_positions()

    for pos_addr in active_positions:
        meta = get_position_metadata(pos_addr)
        if not meta:
            # Clean up ghost key in set
            run_command(f"redis-cli srem sol:dlmm:active_positions \"{pos_addr}\"")
            print(f"Removed unregistered position {pos_addr} from Redis active set")
            continue
            
        pool = meta["pool"]
        pair = meta["pair"]
        # Skip orphan positions (deployment failures with no entry_price)
        if meta.get("orphan") or "entry_price" not in meta:
            print(f"⊘ Skipping orphan position {pos_addr} ({meta.get('pair', '?')}) — stranded NFT")
            continue
        
        entry_price = float(meta["entry_price"])
        bins_below = meta["bins_below"]
        
        # Check if position still exists on-chain
        bp = blockchain_positions.get(pos_addr)
        is_dry_run_stored = meta.get("tx_hash") == "DRY_RUN_TX_HASH"
        env_prefix = "DRY_RUN=true " if is_dry_run_stored else ""
        
        # An indexer omission is not evidence that a tracked position is gone.
        # Reuse one bounded native read before deciding to skip its risk checks.
        if not bp and not is_dry_run_stored:
            recovered_mark, _ = run_command_json(
                f"node {shlex.quote(EXECUTOR_PATH)} pnl-onchain {shlex.quote(pool)} {shlex.quote(pos_addr)}",
                timeout=3)
            if verified_risk_mark(recovered_mark, pool, pos_addr, time.time()):
                bp = {"native_prefetched": recovered_mark}

        if not bp and not is_dry_run_stored:
            if not api_available:
                # API failed — cannot confirm position is gone, skip cleanup to avoid false wipe
                print(f"⚠️ API unavailable — cannot verify {pos_addr} ({pair}) on-chain. Skipping cleanup.")
                continue
            # Grace period: skip removal for positions deployed < 2h ago (RPC lag / TX confirmation delay)
            deployed_at = meta.get("deployed_at", 0)
            if now - deployed_at < 7200:
                print(f"⏳ Position {pos_addr} ({pair}) not found on-chain yet — deployed {int((now - deployed_at) / 60)}m ago, within grace period. Skipping.")
                continue
            # An indexer omission cannot prove closure, even for an old position.
            if position_live_onchain(pos_addr) is not False:
                print(f"⚠️ Retaining {pos_addr} ({pair}): RPC has not confirmed absence.")
                continue
            print(f"⚠️ Position {pos_addr} ({pair}) confirmed absent by RPC. Cleaning up Redis state.")
            run_command(f"redis-cli srem sol:dlmm:active_positions \"{pos_addr}\"")
            run_command(f"redis-cli del \"sol:dlmm:position:{pos_addr}\"")
            run_command(f"redis-cli del \"sol:dlmm:position:{pos_addr}:oor_since\"")
            run_command(f"redis-cli del \"sol:dlmm:position:{pos_addr}:indicator_blocked_since\"")
            run_command(f"redis-cli del \"sol:dlmm:position:{pos_addr}:ai_hold_until\"")
            continue
            
        # Get current pool price and active bin, preferring proved native LP value.
        # Exit profile this position opened with (dlmm_exit_profile.py): a p1 pulse
        # position runs the P1 exits below instead of the legacy pulse chain.
        p1_pos = exit_profile.is_p1(meta)
        active_price = entry_price
        active_bin = None  # Entry-time bin is not a current observation after an RPC failure.
        in_range = True
        pnl_pct = 0.0
        pnl_data = None
        fee_per_tvl_24h = 0.0
        fee_yield_available = False

        pnl_sol_actual = None  # Meteora-exact SOL P&L; used at close-booking instead of size*pct
        indexed_pnl_available = False
        # Native inventory is the risk source of first resort. Do not wait for a
        # per-position indexer subprocess (up to 30 seconds) when it verifies.
        native_mark_valid = False
        native_mark, native_mark_err = (bp or {}).get("native_prefetched"), None
        if not is_dry_run_stored:
            if native_mark is None:
                native_mark, native_mark_err = run_command_json(
                    f"node {shlex.quote(EXECUTOR_PATH)} pnl-onchain {shlex.quote(pool)} {shlex.quote(pos_addr)}",
                    timeout=3)
            native_mark_valid = verified_risk_mark(native_mark, pool, pos_addr, time.time())
        if api_available and bp and bp.get("pnl_pct") is not None:
            # Indexed metrics remain the fallback and supply the 24h fee rate.
            indexed_pnl_available = True
            in_range = not bp.get("is_out_of_range", False)
            pnl_pct = bp.get("pnl_pct", 0.0)
            pnl_sol_actual = bp.get("pnl_sol")  # exact SOL P&L from Meteora
            fee_yield = observed_fee_yield(bp)
            fee_yield_available = fee_yield is not None
            fee_per_tvl_24h = fee_yield if fee_yield_available else 0.0
            if bp.get("pool_price", 0.0) > 0:
                active_price = bp["pool_price"]
            fee_label = f"{fee_per_tvl_24h:.2f}%" if fee_yield_available else "unavailable"
            print(f"Meteora Portfolio API: {pnl_pct:+.2f}% PnL | Fee/TVL 24h: {fee_label} | Range: {'🟢 In' if in_range else '🔴 Out'}")
        elif not is_dry_run_stored and not native_mark_valid:
            # Fall back to indexed metrics only when native inventory failed.
            pnl_data, pnl_err = run_command_json(f"node {EXECUTOR_PATH} pnl {pool} {pos_addr}")
            if pnl_data and pnl_data.get("success") != False:
                indexed_pnl_available = True
                pnl_pct = float(pnl_data.get("pnl_pct", 0.0))
                pnl_sol_actual = pnl_data.get("pnl_sol")
                in_range = pnl_data.get("in_range", True)
                fee_yield = observed_fee_yield(pnl_data)
                fee_yield_available = fee_yield is not None
                fee_per_tvl_24h = fee_yield if fee_yield_available else 0.0
                fee_label = f"{fee_per_tvl_24h:.2f}%" if fee_yield_available else "unavailable"
                print(f"Executor PnL: {pnl_pct:+.2f}% | Fee/TVL 24h: {fee_label} | Range: {'🟢 In' if in_range else '🔴 Out'}")
            else:
                print(f"⚠️ Indexed SOL PnL unavailable for {pair}; native inventory also unavailable.")
        elif is_dry_run_stored:
            # Dry run
            ab_data, ab_err = run_command_json(f"node {EXECUTOR_PATH} active-bin {pool}")
            if ab_data:
                active_price = float(ab_data.get("price", entry_price))
                active_bin = ab_data.get("binId")
            if entry_price > 0:
                pnl_pct = ((active_price - entry_price) / entry_price) * 100.0
            if active_bin is not None:
                lower_bin = meta.get("entry_bin", 0) - bins_below
                upper_bin = meta.get("entry_bin", 0) + meta.get("bins_above", 0)
                in_range = (active_bin >= lower_bin) and (active_bin <= upper_bin)
            print(f"Dry Run Price Proxy: {pnl_pct:+.2f}% PnL | Range: {'🟢 In' if in_range else '🔴 Out'}")

        # A moderate indexed loss can differ substantially from native value:
        # JPAD showed -3.21% before close; its withdrawal inventory marked -7.77%.
        # Those different-time observations do not prove earlier-exit savings.
        # Read once per real tick. A verified mark also supplies current bounds,
        # bin and price, replacing the otherwise necessary active-bin command.
        if not is_dry_run_stored:
            if not native_mark_valid and not indexed_pnl_available:
                print(f"⚠️ SOL PnL unavailable for {pair}; retry next tick. Token price return is not LP return.")
                continue
            native_price_available = False
            if native_mark_valid:
                pnl_pct, pnl_sol_actual = native_mark["pnl_pct"], native_mark["pnl_sol"]
                in_range, active_bin = native_mark["in_range"], native_mark["active_bin"]
                pnl_data = native_mark
                price = native_mark.get("pool_price")
                if type(price) in (int, float) and math.isfinite(price) and price > 0:
                    active_price = price
                    native_price_available = True
                if bp:
                    bp = {**bp, "pnl_pct": pnl_pct, "pnl_sol": pnl_sol_actual,
                          "is_out_of_range": not in_range,
                          "unclaimed_fees_sol": native_mark["unclaimed_fees_sol"],
                          "balances_sol": max(0.0, int(native_mark["value_lamports_upper"])/1e9
                                              - native_mark["unclaimed_fees_sol"]),
                          "updated_at": native_mark["observed_at"]}
                print(f"Native LP mark: {pnl_pct:+.4f}% PnL | {pnl_sol_actual:+.9f} SOL | current bin {native_mark['active_bin']}")
            if not native_mark_valid or not native_price_available:
                ab_data, ab_err = run_command_json(f"node {EXECUTOR_PATH} active-bin {pool}")
                if ab_data:
                    if not native_mark_valid:
                        active_bin = ab_data.get("binId")
                    if native_mark_valid or not (api_available and bp and bp.get("pool_price")):
                        active_price = float(ab_data.get("price", entry_price))

        # Fee growth, principal and timestamp must describe the same observation.
        # A fresh native read also proves a stalled fee counter when the indexer
        # has stopped updating. Use the clock after the read, not the tick start.
        if not is_dry_run_stored and observe_root_fee_pace(meta, bp, time.time()):
            run_command(f"redis-cli set \"sol:dlmm:position:{pos_addr}\" '{json.dumps(meta)}'")

        # SUSPECT-READ GUARD — a catastrophic Portfolio-API PnL must be confirmed
        # on-chain before any close rule may act on it (see SUSPECT_PNL_PCT).
        suspect_key = f"sol:dlmm:position:{pos_addr}:suspect_pnl_since"
        # A position with no recorded deploy time gets no age protection — unknown age
        # must not become an unclosable position.
        suspect_deployed_at = meta.get("deployed_at")
        suspect_age_min = ((now - suspect_deployed_at) / 60.0
                           if suspect_deployed_at else float("inf"))
        # An ADOPTED position's deployed_at is when the reclaim wrote the key, not
        # when the position was minted, so it reads as newborn no matter how old it
        # is. That is the same "unknown age" the line above refuses to protect —
        # and protecting it anyway is what dismissed STACY-SOL's genuine -23.73% as
        # an indexing gap for five straight ticks on 2026-08-31, three minutes it
        # spent falling. Only an adoption that recovered a real mint time keeps its
        # age protection.
        if meta.get("adopted") and not meta.get("adopted_age_known"):
            suspect_age_min = float("inf")
        # -90% only ever caught the -100% shape of the indexing-lag bug. EYE-SOL and
        # CONK-SOL (2026-08-21/22) show it also lands shallower: two DIFFERENT
        # positions in the same pool, opened seconds apart, both read the identical
        # -49.9974%/-58.328% at age <1m — the same stale figure echoed to two reads,
        # not two independent price observations (a real crash would not agree to 4
        # decimals). A young position must justify an EMERGENCY close against its own
        # floor, not a blanket -90%, so under SUSPECT_PNL_MIN_AGE_MINUTES the trigger
        # widens to whichever bar is looser.
        suspect_trigger_pct = SUSPECT_PNL_PCT
        if suspect_age_min < SUSPECT_PNL_MIN_AGE_MINUTES:
            suspect_trigger_pct = max(SUSPECT_PNL_PCT, stop_loss_pct - EMERGENCY_SL_BUFFER_PCT)
        if not is_dry_run_stored and pnl_pct <= suspect_trigger_pct:
            # Reuse this tick's proof/error; a second read would add latency
            # during a crash or RPC outage without independent funding evidence.
            verify_data, verify_err = native_mark, native_mark_err
            if verified_risk_mark(verify_data, pool, pos_addr, time.time()):
                v_pct = verify_data["pnl_pct"]
                if v_pct > suspect_trigger_pct:
                    print(f"🛡️ SUSPECT PnL: Portfolio API says {pnl_pct:.2f}% but native inventory says {v_pct:+.2f}% — using native spot mark")
                else:
                    print(f"⚠️ SUSPECT PnL CONFIRMED by native inventory: {v_pct:.2f}% — letting rules act")
                pnl_pct = v_pct
                pnl_sol_actual = verify_data["pnl_sol"]
                in_range = verify_data["in_range"]
                active_bin = verify_data["active_bin"]
                pnl_data = verify_data
                run_command(f"redis-cli del \"{suspect_key}\"")
            else:
                if isinstance(verify_data, dict):
                    verify_err = verify_err or verify_data.get("reason")
                verify_err = verify_err or "native funding/inventory proof unavailable"
                prev_suspect, _, _ = run_command(f"redis-cli get \"{suspect_key}\"")
                if suspect_age_min < SUSPECT_PNL_MIN_AGE_MINUTES:
                    print(f"🛡️ SUSPECT PnL {pnl_pct:.2f}% unverifiable (executor error: {verify_err}) "
                          f"and {pair} is only {suspect_age_min:.1f}m old — skipping this tick")
                    run_command(f"redis-cli set \"{suspect_key}\" {int(now)} ex {SUSPECT_PNL_RETRY_TTL_SECS}")
                    continue
                if prev_suspect and prev_suspect != "(nil)":
                    print(f"⚠️ SUSPECT PnL {pnl_pct:.2f}% unverifiable (executor error: {verify_err}) for a 2nd consecutive tick — letting rules act on it")
                    run_command(f"redis-cli del \"{suspect_key}\"")
                else:
                    print(f"🛡️ SUSPECT PnL: {pnl_pct:.2f}% from Portfolio API, on-chain verify unavailable ({verify_err}) — skipping {pair} this tick, will confirm next tick")
                    run_command(f"redis-cli set \"{suspect_key}\" {int(now)} ex {SUSPECT_PNL_RETRY_TTL_SECS}")
                    continue
        elif not is_dry_run_stored:
            run_command(f"redis-cli del \"{suspect_key}\"")

        # Pool aggregates do not include position bounds. Resolve exact-position
        # geometry before SL grace and OOR rules, using the already-fetched live
        # bin instead of an indexer's potentially stale in/out-of-range flag.
        if is_dry_run_stored:
            lower_bin = meta.get("entry_bin", 0) - bins_below
            upper_bin = meta.get("entry_bin", 0) + meta.get("bins_above", 0)
        else:
            lower_bin, upper_bin = position_bin_bounds(pos_addr, pool, pnl_data)
        if type(active_bin) is not int:
            active_bin = None
        if active_bin is not None and lower_bin is not None and upper_bin is not None:
            in_range = lower_bin <= active_bin <= upper_bin
            print(f"Position bins: active={active_bin}, range=[{lower_bin}, {upper_bin}], in_range={in_range}")
        # Shadow geometry study: reuse this tick's active-bin read; written only
        # by flush_tick_observers, after every risk/close decision of the tick.
        if (active_bin is not None and meta.get("mode") == "pulse" and meta.get("strategy") == "sol_bidask"
                and os.environ.get("DLMM_GEOMETRY_SHADOW", "1") != "0" and len(pending_observers) < 256):
            pending_observers.append(('geometry', (pos_addr, pool, active_bin, time.time())))
        # Shadow inventory-share exit (dlmm_inventory_shadow): evaluated on this
        # tick's verified native mark only, queued, and written by
        # flush_tick_observers. It never sets close_reason.
        if (native_mark_valid and meta.get("mode") == "pulse" and meta.get("strategy") == "sol_bidask"
                and len(pending_observers) < 256):
            try:
                from dlmm_inventory_shadow import evaluate as inventory_shadow_evaluate
                inventory_row = inventory_shadow_evaluate(pos_addr, pool, meta, native_mark, time.time())
                if inventory_row is not None:
                    pending_observers.append(('inventory', (inventory_row,)))
            except Exception as error:
                print('INVENTORY_SHADOW_ERROR ' + type(error).__name__)

        # Old peaks can be USD returns. Start a new SOL peak once; never compare
        # a legacy USD high-water mark with a SOL-denominated exit threshold.
        if meta.get("pnl_currency") != "SOL":
            meta["legacy_peak_pnl"] = meta.get("peak_pnl")
            meta.update(pnl_currency="SOL", peak_pnl=max(0.0, pnl_pct),
                        trailing_active=False, trailing_grace_used=False)
        # Update Trailing Take-Profit State in Redis
        peak_pnl = float(meta.get("peak_pnl", 0.0))
        trailing_active = meta.get("trailing_active", False)
        
        # Track the peak PnL
        if pnl_pct > peak_pnl:
            peak_pnl = pnl_pct
            
        # Check trailing TP trigger — scale by fee/TVL so high-yield pools activate sooner
        # Low yield (<10%): trigger at 2% | Mid (10-30%): trigger at 3-5% | High (>30%): trigger at 5%+
        # Turnover (2026-07-28) runs its own flat, much tighter pair and skips the
        # yield scaling entirely — see TURNOVER_TRAILING_TRIGGER_PCT. It used to be
        # excluded from the trailing TP outright, on the rationale that a TP close
        # sends the pool to cooldown and kills the fast-cycle. The churn leg
        # (is_turnover_churn, 2026-07-25) removed that consequence: a profitable
        # turnover close — trailing-TP included — reseeds immediately with no
        # cooldown. Without an armable TP the only profitable turnover exit was an
        # upside-OOR pump-out, so churn almost never fired.
        # Pulse shares the tight pair. Its screen has no base-fee or turnover
        # floor, so its entries are not the high-fee oscillators the default
        # 5.0/1.5 trailing pair was sized for: on a 5m-window pool a 5% trigger
        # usually never arms, and the position rides a fading pool back to flat
        # instead of banking. Only the trailing pair is shared; the 2m re-center
        # fuse and the churn reseed stay turnover-only.
        is_tight_tp_pos = meta.get("mode") in ("turnover", "pulse")
        if is_tight_tp_pos:
            effective_trigger = turnover_trailing_trigger_pct
            effective_drop = turnover_trailing_drop_pct
        else:
            effective_drop = trailing_drop_pct
            if fee_per_tvl_24h > 0:
                effective_trigger = max(2.0, min(trailing_trigger_pct, trailing_trigger_pct * (fee_per_tvl_24h / 30.0)))
            else:
                effective_trigger = trailing_trigger_pct
        if not p1_pos and not trailing_active and pnl_pct >= effective_trigger:
            trailing_active = True
            print(f"🔥 Trailing TP activated for {pair}! Trigger {effective_trigger:.1f}% (fee/TVL {fee_per_tvl_24h:.1f}%) reached at {pnl_pct:.2f}% PnL")
        if p1_pos:
            # P1 arms only on a CONFIRMED peak: >= +1.2% on 2 consecutive ticks.
            was_armed = bool(meta.get("trailing_active", False))
            peak_pnl, trailing_active = exit_profile.update_trailing(meta, pnl_pct)
            if trailing_active and not was_armed:
                print(f"🔥 P1 trailing armed for {pair}: {pnl_pct:.2f}% >= +{exit_profile.TRAIL_ARM_PCT}% "
                      f"on {exit_profile.TRAIL_CONFIRM_TICKS} consecutive ticks")

        meta["peak_pnl"] = peak_pnl
        meta["trailing_active"] = trailing_active
        if not is_dry_run_stored:
            run_command(f"redis-cli set \"sol:dlmm:position:{pos_addr}\" '{json.dumps(meta)}'")

        close_reason = None
        drop_from_peak = 0.0
        position_closed_this_cycle = False
        emergency_close = False
        emergency_reason = None

        # 1. Trailing Take-Profit Exit Check — ratchet floor instead of flat drop
        # P1 positions skip every legacy pulse rule (1 to 5f below, rails excepted) and are
        # decided by exit_profile.decide after 5f.
        if trailing_active and not p1_pos:
            drop_from_peak = peak_pnl - pnl_pct
            floor_pct = trailing_floor_pct(peak_pnl, effective_drop)
            print(f"ℹ️ Trailing TP active: Peak PnL {peak_pnl:.2f}% | Current PnL {pnl_pct:.2f}% | Ratchet floor: {floor_pct:.2f}%")
            if pnl_pct <= floor_pct:
                # Gap-through grace: a "take-profit" that realizes a loss means price
                # wicked through the floor between monitor ticks (BABYANSEM peaked
                # +3.31% and TP-closed at -2.07%). Give one extra tick to recover;
                # close on the next tick if still below the floor. Slow bleeds close
                # one cycle later; single-tick wicks survive. Emergency SL unaffected.
                if pnl_pct < TRAILING_MIN_LOCK_PCT and not meta.get("trailing_grace_used", False):
                    meta["trailing_grace_used"] = True
                    if not is_dry_run_stored:
                        run_command(f"redis-cli set \"sol:dlmm:position:{pos_addr}\" '{json.dumps(meta)}'")
                    print(f"⏳ Trailing TP gap-through: PnL {pnl_pct:.2f}% below floor {floor_pct:.2f}% AND below +{TRAILING_MIN_LOCK_PCT}% lock — one-tick grace before close")
                else:
                    close_reason = f"Trailing Take-Profit hit (Peak: {peak_pnl:.2f}%, Current: {pnl_pct:.2f}% <= ratchet floor {floor_pct:.2f}%)"
            elif meta.get("trailing_grace_used", False):
                # Recovered above the floor — re-arm the grace for the next gap.
                meta["trailing_grace_used"] = False
                if not is_dry_run_stored:
                    run_command(f"redis-cli set \"sol:dlmm:position:{pos_addr}\" '{json.dumps(meta)}'")

        if os.environ.get("DLMM_SHADOW_EXITS") == "1" and len(pending_observers) < 256:
            signal = meta.get("signal")
            pending_observers.append(('shadow', (
                pos_addr, meta.get("mode"), pnl_pct, pnl_sol_actual, peak_pnl, trailing_active,
                {"bot_holders_pct": signal.get("bot_holders_pct")} if isinstance(signal, dict) else None,
                time.time())))
        # 1b. Peak-giveback stop — the rail under the arming threshold. Only for
        # positions the trailing TP never armed (an armed one is owned by the
        # ratchet and by the fast-out), and only for the tight modes, whose band
        # is small enough that a 1.5-point giveback is a reversal rather than
        # noise. See GIVEBACK_ARM_PCT for the closes that motivated it.
        if (not close_reason and is_tight_tp_pos and not trailing_active and not p1_pos
                and peak_pnl >= GIVEBACK_ARM_PCT
                and (peak_pnl - pnl_pct) >= GIVEBACK_DROP_PCT):
            close_reason = (f"Peak-giveback stop (peak {peak_pnl:+.2f}%, now {pnl_pct:+.2f}% — "
                            f"gave back {peak_pnl - pnl_pct:.2f}% >= {GIVEBACK_DROP_PCT}% "
                            f"without ever arming the trailing TP)")

        # 2. Hard Stop-Loss Check. Grace is conditional: only a young position that is
        # still in range AND earning hard (fee/TVL >= 10%) may ride a breach of the SL,
        # and never below the emergency floor. An unconditional grace window lets
        # dumping positions ride far past the SL before the next tick closes them.
        emergency_floor_pct = stop_loss_pct - EMERGENCY_SL_BUFFER_PCT
        age_minutes_sl = (now - meta.get("deployed_at", now)) / 60.0
        if pnl_pct <= emergency_floor_pct:
            close_reason = f"EMERGENCY Stop-Loss ({pnl_pct:.2f}% <= {emergency_floor_pct:.1f}% floor) — bypasses grace/holds"
            emergency_close = True
            emergency_reason = close_reason
        elif pnl_pct <= stop_loss_pct and not p1_pos:
            # Only where the base read the indexed position anyway (no portfolio row, real position)
            # and only when grace is otherwise possible. The emergency branch above never waits.
            if (age_minutes_sl < 15 and in_range and not fee_yield_available and native_mark_valid
                    and not indexed_pnl_available and not is_dry_run_stored):
                grace_data, _grace_err = run_command_json(f"node {EXECUTOR_PATH} pnl {pool} {pos_addr}",
                                                          timeout=SL_GRACE_FEE_TIMEOUT_SECS)
                fee_per_tvl_24h, fee_yield_available = sl_grace_fee_context(grace_data)
                print(f"SL grace fee context: {f'{fee_per_tvl_24h:.2f}%' if fee_yield_available else 'unavailable'}")
            if age_minutes_sl < 15 and in_range and fee_yield_available and fee_per_tvl_24h >= 10.0:
                print(f"⏳ SL deferred: {age_minutes_sl:.0f}m old, in range, fee/TVL {fee_per_tvl_24h:.1f}% — grace until 15m or {emergency_floor_pct:.1f}% floor")
            else:
                close_reason = f"Hard Stop-Loss hit ({pnl_pct:.2f}% <= {stop_loss_pct}%)"

        # 3. Pumped Far Above Range Check
        if not p1_pos and active_bin is not None and upper_bin is not None:
            if active_bin > upper_bin + max_bins_pumped_above:
                close_reason = f"Pumped far above range (Active bin {active_bin} > Upper bin {upper_bin} + {max_bins_pumped_above})"

        # 3b. DexScreener liquidity + momentum, fetched BEFORE the OOR decision
        # because the recovery grace below reads the 5m candle. The exit-side
        # liquidity floor (5b) and the downtrend/fast-out exits (5c/5d) reuse
        # these values — still one fetch per position per cycle.
        # Once the hard emergency floor fires, optional market enrichment must
        # not delay the already-required exit (two HTTP endpoints can time out).
        # Unknown values keep downstream enrichment-only rules inactive; the
        # emergency reason is preserved below and still bypasses holds.
        if emergency_close:
            pool_liquidity_usd, price_change_h1, price_change_m5 = None, None, None
        else:
            pool_liquidity_usd, price_change_h1, price_change_m5 = get_pool_liquidity_usd(pool, meta.get("base_mint"))

        # 3c. Rug velocity gate: a 5m candle at or below RUG_M5_PCT is the token
        # dying in real time, not volatility — emergency close NOW, same class
        # as the emergency SL floor (bypasses grace, AI holds, indicator
        # timing, report-only). This fast rail is what lets the hard SL sit
        # wide. Fail-open: missing m5 never fires.
        if price_change_m5 is not None and price_change_m5 <= RUG_M5_PCT:
            close_reason = (f"RUG velocity dump ({price_change_m5:+.1f}% in 5m <= {RUG_M5_PCT:.0f}%) "
                            f"— emergency exit before it goes to zero")
            emergency_close = True
            emergency_reason = close_reason

        # 4. Out of Range (OOR) countdown check — the fuse is ASYMMETRIC.
        # Turnover runs its own short fuse (the OOR close feeds the rebalance
        # re-center). For thesis modes the direction decides: OOR-above means
        # the position is fully SOL with PnL frozen (nothing decays — patient
        # fuse), OOR-below means every bin filled into a token bag that loses
        # value each tick — the fast fuse sells it before the decay compounds
        # (the 30d tail closes all rode a full bag down).
        oor_key = f"sol:dlmm:position:{pos_addr}:oor_since"
        # Direction semantics depend on pool orientation (meta.sol_is_x, absent
        # = False = the legacy SOL=Y geometry, so old positions are unaffected).
        # What matters for the exit is not up/down but which side of the price
        # the position landed on: SOL side = fully SOL, PnL frozen, nothing
        # decays (patient fuse); token side = every bin filled into a token bag
        # losing value each tick (fast fuse). SOL=Y: SOL side is ABOVE range,
        # token side BELOW. SOL=X: mirrored — the token dumping walks the
        # price UP through the SOL bins. Direction must be POSITIVELY known
        # (bin data present) — unknown gets the patient fuse, not the
        # sell-everything one.
        sol_is_x_pos = bool(meta.get("sol_is_x", False))
        oor_above = (active_bin is not None and upper_bin is not None and active_bin > upper_bin)
        oor_below = (not in_range and active_bin is not None and upper_bin is not None
                     and active_bin <= upper_bin)
        oor_sol_side = (oor_below if sol_is_x_pos else oor_above)
        oor_token_side = (oor_above if sol_is_x_pos else oor_below)

        # 3d. Gap-through close — the mirror of rule 3 on the LOSING side.
        # Rule 3 tests only the UPPER edge, so the only thing watching a gap
        # past the LOWER edge was the countdown below: a 5m fast fuse
        # (OOR_DOWNSIDE_MAX_MINUTES) that the green-candle recovery grace can
        # stretch to 10m while a bid_ask position holds a full, decaying token
        # bag. That made the exit FAST on the harmless side (above range = 100%
        # SOL, PnL frozen, nothing decays) and SLOW on the side that actually
        # loses money. A gap this far past the lower edge is not drift — close
        # it without waiting the clock.
        # At this distance price has crossed the WHOLE range plus
        # MAX_BINS_PUMPED_ABOVE bins, so there is no re-entry to wait for and
        # the token side decays every tick it is held. Same bin threshold as
        # rule 3, so one number describes "gapped through" in both directions.
        # The token side carries the "dump" keyword deliberately: is_dump_close
        # keys on it, which routes the high-impact liquidation and the 2h
        # cooldown, matching the OOR token-side exit. Neither string starts with
        # "Out of Range", so is_oor_rebalance cannot re-center a gap-through;
        # only is_turnover_churn can, and that already requires realized_sol > 0.
        # Guarded by `not close_reason` so it never clobbers an emergency reason
        # (rug velocity / emergency SL) already set above.
        if (not close_reason and active_bin is not None and lower_bin is not None and not p1_pos
                and active_bin < lower_bin - max_bins_pumped_above):
            gap_bins = lower_bin - active_bin
            if oor_token_side:
                close_reason = (f"Gap-through dump exit (active bin {active_bin} is {gap_bins} bins below "
                                f"lower bin {lower_bin}, limit {max_bins_pumped_above}) — fully converted "
                                f"to token, no clock to wait")
            else:
                close_reason = (f"Gapped far below range (active bin {active_bin} is {gap_bins} bins below "
                                f"lower bin {lower_bin}, limit {max_bins_pumped_above})")
        minutes_oor = None
        if meta.get("mode") == "turnover":
            # Asymmetric here too: token-side is a decaying bag (fast fuse),
            # SOL-side is frozen SOL that may yet walk back into range or pump
            # out. Direction unknown (no bin data) falls back to the fast fuse,
            # which is what the mode did for both directions until 2026-08-10.
            oor_limit_minutes = (turnover_sol_side_oor_minutes if oor_sol_side
                                 else turnover_max_oor_minutes)
        elif oor_token_side:
            oor_limit_minutes = min(max_oor_minutes, oor_downside_max_minutes)
        else:
            oor_limit_minutes = max_oor_minutes
        if p1_pos:
            oor_limit_minutes = exit_profile.OOR_MINUTES  # P1: 5 min on either side
        if not in_range:
            oor_val, _, _ = run_command(f"redis-cli get {oor_key}")
            if not oor_val or oor_val == "(nil)":
                run_command(f"redis-cli set {oor_key} {now}")
                print(f"🔴 Position {pair} is Out of Range. Starting {oor_limit_minutes}m countdown.")
            else:
                oor_start = int(oor_val)
                minutes_oor = (now - oor_start) / 60.0
                print(f"🔴 Position {pair} has been Out of Range for {minutes_oor:.1f} minutes.")
                if minutes_oor >= oor_limit_minutes and not p1_pos:
                    # 4b. Downside recovery grace ("OOR downside + volume
                    # recovering → consider waiting"): if the 5m candle is green at fuse
                    # expiry, price is walking back toward the range — one
                    # 5-minute extension instead of closing into the bounce.
                    # One-shot per OOR episode (flag resets on range re-entry);
                    # turnover keeps its 2m re-center fuse; missing m5 never
                    # extends (fail-closed to the normal fuse).
                    if (meta.get("mode") != "turnover" and oor_token_side
                            and price_change_m5 is not None and price_change_m5 >= OOR_RECOVERY_M5_PCT
                            and not meta.get("oor_grace_used", False)):
                        meta["oor_grace_used"] = True
                        if not is_dry_run_stored:
                            run_command(f"redis-cli set \"sol:dlmm:position:{pos_addr}\" '{json.dumps(meta)}'")
                        run_command(f"redis-cli set {oor_key} {now - int((oor_limit_minutes - OOR_RECOVERY_GRACE_MINUTES) * 60)}")
                        print(f"⏳ OOR recovery grace: 5m candle {price_change_m5:+.1f}% >= +{OOR_RECOVERY_M5_PCT}% — extending fuse {OOR_RECOVERY_GRACE_MINUTES}m (one-shot)")
                    elif oor_token_side and meta.get("mode") != "turnover":
                        # Token-side OOR = full token bag; "dump" routes the
                        # close through the dump path (2h cooldown, wide swap
                        # impact, no rebalance re-center) — this is a
                        # sell-everything exit, not a re-center candidate.
                        close_reason = (f"OOR token-side dump exit ({minutes_oor:.1f}m out of range, fast fuse "
                                        f"{oor_limit_minutes}m) — position fully converted to token, selling before decay")
                    else:
                        close_reason = f"Out of Range for {minutes_oor:.1f}m (limit {oor_limit_minutes}m)"
            # 4a. OOR-upside profit lock ("OOR upside + profitable → close
            # IMMEDIATELY"). Above range the
            # position has fully converted to SOL: PnL is frozen and fees have
            # stopped, so the fuse only buys a chance for price to fall back
            # INTO range — which, with a strong win banked, hands the profit
            # back before earning resumes. Bank it now. Checked after the
            # countdown so this reason wins over the plain OOR reason (routes
            # as a profitable exit: 15m cooldown, no rebalance re-center).
            # Turnover was exempt on the grounds that its OOR close IS the
            # re-center trigger — true, but that argument only held while its
            # fuse was 2m in both directions and the two events coincided.
            # With the SOL-side fuse at 5m (above) a banked pump-out now has
            # minutes in which to hand the win back, so turnover takes the lock
            # as well; it still re-centers, because a profitable close is
            # exactly what is_turnover_churn routes back into the loop.
            if oor_sol_side and pnl_pct >= OOR_UPSIDE_TP_PCT and not p1_pos:
                close_reason = (f"OOR SOL-side profit lock ({pnl_pct:+.2f}% >= +{OOR_UPSIDE_TP_PCT}% "
                                f"with position fully in SOL) — banking the frozen win")
        else:
            # Clear OOR timer + re-arm the recovery grace for the next episode
            run_command(f"redis-cli del {oor_key}")
            if meta.get("oor_grace_used", False):
                meta["oor_grace_used"] = False
                if not is_dry_run_stored:
                    run_command(f"redis-cli set \"sol:dlmm:position:{pos_addr}\" '{json.dumps(meta)}'")

        # 5. Low Yield Exit Check
        deployed_at = meta.get("deployed_at", now)
        age_minutes = (now - deployed_at) / 60.0
        # Grace is mode-scoped: a pulse entry acted on a 5m window, so it does not
        # get an hour to prove it (see PULSE_MIN_AGE_BEFORE_YIELD_CHECK).
        yield_grace_minutes = yield_grace_minutes_for(meta, pos_addr, pulse_min_age_before_yield_check,
                                                      min_age_before_yield_check)
        # The bar itself is mode-scoped for the same reason the grace is: a
        # fee-capture ticket earns by turning over, so a pool that has fallen to
        # a solvency pace is not a slow window to sit through — it is a slot
        # another candidate should have. See MIN_FEE_TVL_24H_TIGHT_LIMIT.
        yield_limit = (min_fee_tvl_24h_tight_limit if is_tight_tp_pos
                       else min_fee_tvl_24h_limit)
        if age_minutes >= yield_grace_minutes and fee_yield_available and not p1_pos:
            if fee_per_tvl_24h < yield_limit:
                close_reason = f"Low yield (Fee/TVL 24h: {fee_per_tvl_24h:.2f}% < {yield_limit}% after {age_minutes:.1f}m)"

        # 5b. Exit-side liquidity floor: entry depth gate is not enough — pool liquidity
        # can drain AFTER entry, stranding the position. Re-checked live every cycle
        # (values fetched once at 3b). fail-open: None (fetch failed) never closes;
        # only a confirmed sub-floor reading does.
        if pool_liquidity_usd is not None:
            print(f"Exit-liquidity check: pool {pair} liquidity = ${pool_liquidity_usd:,.0f} (floor ${min_exit_liquidity_usd:,.0f})")
            if pool_liquidity_usd < min_exit_liquidity_usd and not close_reason:
                close_reason = f"Thin pool liquidity (${pool_liquidity_usd:,.0f} < ${min_exit_liquidity_usd:,.0f} floor) — exit before it strands"
                emergency_close = True
                emergency_reason = close_reason

        # 5c. Sustained-downtrend exit: underwater AND the token has bled >= 5% over
        # the last hour — fees can't outrun a steady decline, and waiting hands the
        # exit to the SL floor ~10 points deeper (drooling/spurdo pattern). "dump" in
        # the reason routes the close through the dump path (2h cooldown, wide swap
        # impact, no rebalance re-center). Non-emergency: an AI hold can still defer
        # it, and the emergency SL floor below remains the hard backstop.
        # Tolerance is mode-scoped on the same is_tight_tp_pos set as the trailing
        # pair — see DOWNTREND_PNL_TIGHT_PCT. Ordering still holds for both:
        # confirmed downtrend (-2.5% tight / -5% thesis) fires before the
        # unconfirmed leg at -6% and the unconditional floor at -8%.
        downtrend_pnl_limit = (DOWNTREND_PNL_TIGHT_PCT if is_tight_tp_pos
                               else DOWNTREND_PNL_PCT)
        if (not close_reason and not p1_pos and price_change_h1 is not None
                and price_change_h1 <= DOWNTREND_1H_PCT and pnl_pct <= downtrend_pnl_limit):
            close_reason = (f"Sustained downtrend dump (1h {price_change_h1:+.1f}% <= {DOWNTREND_1H_PCT}% "
                            f"& PnL {pnl_pct:.2f}% <= {downtrend_pnl_limit}%) — exit before the SL floor")
        # 5c-ii. The same exit on PnL alone, no trend confirmation required. The
        # rule above cannot fire faster than DexScreener can confirm an hour of
        # decline, and fails open when h1 is missing; this leg reads only the
        # position's own PnL, so nothing can disarm it but the number recovering.
        # Mode-scoped on the same set, and for the tight modes this is the rail
        # that does the work — h1 cannot confirm in time at their size of move.
        # See DOWNTREND_PNL_ONLY_TIGHT_PCT. The confirmed leg above stays FIRST
        # and stays tighter (-2.5% vs -3%), so when h1 does arrive early it still
        # wins; this leg is what fires when h1 is stale, missing, or has not yet
        # aggregated the decline.
        downtrend_pnl_only_limit = (DOWNTREND_PNL_ONLY_TIGHT_PCT if is_tight_tp_pos
                                    else DOWNTREND_PNL_ONLY_PCT)
        if not close_reason and not p1_pos and pnl_pct <= downtrend_pnl_only_limit:
            close_reason = (f"Downtrend dump, unconfirmed (PnL {pnl_pct:.2f}% <= "
                            f"{downtrend_pnl_only_limit}%, no 1h confirmation) — exit before the SL floor")

        # 5d. Fast-out velocity exit: the trailing ratchet floor is checked once
        # per tick, so a fast dump gaps THROUGH the floor and a "take-profit"
        # books a loss (9 of 26 trailing closes peaked >= 2% yet ended <= 0.5%;
        # Cupsey peaked +5.19%, floor 2.69%, booked -0.72%). When the token is
        # actively dumping on the 5m candle while the position is armed and
        # still in profit, realize the profit NOW instead of waiting for the
        # floor breach. "dump" in the reason routes the 2h cooldown path.
        # Fail-open: missing m5 never fires.
        if (not close_reason and not p1_pos and trailing_active and price_change_m5 is not None
                and price_change_m5 <= FAST_EXIT_M5_PCT and pnl_pct >= TRAILING_MIN_LOCK_PCT):
            close_reason = (f"Fast-out dump exit (5m {price_change_m5:+.1f}% <= {FAST_EXIT_M5_PCT}% "
                            f"with PnL {pnl_pct:+.2f}%, peak {peak_pnl:+.2f}%) — realizing before floor gap-through")
        # 5d-ii. The same velocity read, underwater. The downtrend legs above wait
        # for a LEVEL (-2.5%/-3%) and then book -4.8% on average because the bag is
        # sold into the move that caused the level; this fires while the move is
        # still happening. Tight modes only, and it stays strictly above the rug
        # velocity rail (RUG_M5_PCT, -20%), which remains the emergency class.
        # Fail-open: missing m5 never fires. "dump" routes the cooldown path.
        if (not close_reason and not p1_pos and is_tight_tp_pos and price_change_m5 is not None
                and price_change_m5 <= FAST_EXIT_M5_PCT
                and pnl_pct <= FAST_EXIT_UNDERWATER_PNL_PCT):
            close_reason = (f"Fast-out dump exit, underwater (5m {price_change_m5:+.1f}% <= "
                            f"{FAST_EXIT_M5_PCT}% with PnL {pnl_pct:+.2f}% <= "
                            f"{FAST_EXIT_UNDERWATER_PNL_PCT}%) — cutting before the downtrend level")

        # 5e. Fee-pace-death exit: fees are the product — when the stream stops,
        # the position is pure token risk earning nothing (26 of the 30d
        # ground truth's 40 churn closes earned almost nothing in fees). Snapshot
        # unclaimed fees in meta; if growth across the window is below
        # FEE_STALL_MIN_PCT of position value (~1%/day pace), rotate the
        # capital out. Requires live position fee data (fail-open),
        # a settled position (age >= FEE_STALL_MIN_AGE_MINUTES), and skips
        # armed winners — the trailing ratchet owns those.
        if (not close_reason and not p1_pos and bp and not trailing_active
                and age_minutes >= FEE_STALL_MIN_AGE_MINUTES):
            unclaimed_fees_sol = float(bp.get("unclaimed_fees_sol") or 0.0)
            position_value_sol = float(bp.get("balances_sol") or 0.0)
            snap_sol = meta.get("fee_snap_sol")
            snap_at = meta.get("fee_snap_at")
            if snap_sol is None or snap_at is None or unclaimed_fees_sol < float(snap_sol):
                # First sighting, or fees were claimed (unclaimed dropped) — (re)baseline.
                meta["fee_snap_sol"] = unclaimed_fees_sol
                meta["fee_snap_at"] = now
                if not is_dry_run_stored:
                    run_command(f"redis-cli set \"sol:dlmm:position:{pos_addr}\" '{json.dumps(meta)}'")
            elif (now - float(snap_at)) / 60.0 >= FEE_STALL_WINDOW_MINUTES:
                window_min = (now - float(snap_at)) / 60.0
                growth_sol = unclaimed_fees_sol - float(snap_sol)
                growth_pct = (growth_sol / position_value_sol * 100.0) if position_value_sol > 0 else None
                if growth_pct is not None and growth_pct < FEE_STALL_MIN_PCT:
                    close_reason = (f"Fee pace death (+{growth_sol:.5f} SOL fees in {window_min:.0f}m = "
                                    f"{growth_pct:.3f}% of position < {FEE_STALL_MIN_PCT}%) — rotating dead capital")
                    if not is_dry_run_stored:
                        run_command(f"redis-cli set \"sol:dlmm:position:{pos_addr}\" '{json.dumps(meta)}'")
                else:
                    # Pace healthy — roll the window forward.
                    meta["fee_snap_sol"] = unclaimed_fees_sol
                    meta["fee_snap_at"] = now
                    if not is_dry_run_stored:
                        run_command(f"redis-cli set \"sol:dlmm:position:{pos_addr}\" '{json.dumps(meta)}'")

        # 5f. Stale-ticket re-pin: turnover's missing rail. See
        # TURNOVER_MAX_HOLD_MINUTES for the hole this fills and the buckets that
        # set 60m. Conditions are the hole itself, stated positively: still in
        # range (so no fuse can speak), never armed (so no ratchet can), and past
        # the age bar. `not trailing_active` is the same carve-out fee-pace-death
        # takes — the ratchet owns armed winners and must not be pre-empted by a
        # clock. Deliberately LAST of the close rules so every rule that can name
        # a cause gets to name it first; this one only fires when none could.
        # Turnover-only, NOT the is_tight_tp_pos set that shares the trailing
        # pair: pulse has the same hole in theory but not in its journal — 18 of
        # its 28 closes past 60m left through "Low yield", because its grace is
        # 30m rather than 60m, so the rail that is missing here is present there.
        # Its whole sample is 49 closes and the >=120m bucket's median is
        # POSITIVE (+0.16%); one loser drives the negative sum. Not evidence.
        if (not close_reason and meta.get("mode") == "turnover" and in_range
                and not trailing_active and age_minutes >= turnover_max_hold_minutes):
            close_reason = (f"Stale ticket re-pin ({age_minutes:.0f}m in range, peak {peak_pnl:+.2f}% "
                            f"never armed the {effective_trigger:.1f}% ratchet, fee/TVL {fee_per_tvl_24h:.1f}%)")

        # 5g. Pulse exit profile P1 (dlmm_exit_profile.py): TP +5%, trailing 1.2/0.6 on a
        # confirmed peak, OOR 5m either side, +-10 bins past the range at once, price-leg SL
        # -4% and a 240m cap, on SOL net PnL. The rails above (emergency SL floor, rug
        # velocity, thin liquidity) still fire and win; nothing else in the legacy chain
        # ran for this position. Every reason starts with "P1 " and is non-deferrable.
        if p1_pos:
            p1_fees = (bp or {}).get("unclaimed_fees_sol")
            if p1_fees is None and isinstance(pnl_data, dict):
                p1_fees = pnl_data.get("unclaimed_fees_sol")
            p1_reason = exit_profile.decide(
                pnl_pct, peak_pnl, trailing_active,
                price_leg=exit_profile.price_leg_pct(pnl_pct, p1_fees, meta.get("size_sol")),
                active_bin=active_bin, lower_bin=lower_bin, upper_bin=upper_bin,
                in_range=in_range, minutes_oor=minutes_oor, token_side=oor_token_side,
                age_minutes=age_minutes)
            if p1_reason and not emergency_close:
                close_reason = p1_reason
                drop_from_peak = peak_pnl - pnl_pct

        # An emergency reason must not be diluted by a softer rule that fired after it
        # (pumped-above / OOR / low-yield all overwrite close_reason unconditionally).
        if emergency_close and emergency_reason:
            close_reason = emergency_reason

        # 6. Advanced Strategies Hooks (Fee Compounding & Partial Harvesting)
        strategy = meta.get("strategy", "spot")
        
        # Fee Compounding: claim fees and compound back into the position when
        # in range. Fires for the explicit fee_compounding strategy AND for any
        # turnover-mode position (fee capture is the whole thesis there, so
        # earned fees go straight back to work at a slightly higher bar to
        # clear the extra close/deploy tx cost).
        # NOTE: --report-only must never mutate on-chain state — skip all execution in report mode.
        is_turnover_compound = (meta.get("mode") == "turnover" and strategy != "single_sided_reseed")
        compound_min_sol = 0.02 if is_turnover_compound else 0.01
        if (strategy == "fee_compounding" or is_turnover_compound) and in_range and not close_reason and not cli.report_only:
            unclaimed_fees_sol = 0.0
            if api_available and bp:
                unclaimed_fees_sol = bp.get("unclaimed_fees_sol", 0.0)
            elif pnl_data:
                unclaimed_fees_sol = float(pnl_data.get("unclaimed_fees_sol", 0.0) or 0.0)
            if unclaimed_fees_sol >= compound_min_sol:
                print(f"💎 {'Turnover' if is_turnover_compound else 'Strategy: fee_compounding'} — compounding {unclaimed_fees_sol:.4f} SOL back into range...")
                claim_cmd = f"{env_prefix}node {EXECUTOR_PATH} claim {pos_addr}"
                claim_res, claim_err = run_command_json(claim_cmd)
                if claim_res and claim_res.get("success"):
                    # Close current position and redeploy total amount
                    close_res, close_err = close_position(pos_addr, env_prefix,
                                                         wallet_address, is_dry_run_stored)
                    if close_res and close_res.get("success"):
                        # Journal the leg before it disappears. This close is as
                        # real on-chain as any other, but until 2026-08-17 the
                        # branch redeployed and `continue`d straight past
                        # log_close — so a compounded position's age and peak
                        # reset with no record that the first leg existed, and
                        # every hold-time figure computed from this journal was
                        # short by however many compounds preceded the last leg.
                        # Journal only: the daily PnL counters below are left
                        # alone deliberately, because they never counted these
                        # either and silently restating them would move totals
                        # that past analysis was written against.
                        log_close(pool, pair, meta, pos_addr, pnl_pct,
                                  pnl_sol_actual if pnl_sol_actual is not None
                                  else meta.get("size_sol", DEFAULT_DEPLOY_SOL) * (pnl_pct / 100.0),
                                  fee_per_tvl_24h, age_minutes,
                                  f"Fee compounding ({unclaimed_fees_sol:.4f} SOL claimed back into range)",
                                  close_res.get("txHashes") or [], is_dry_run_stored,
                                  event="compound", unclaimed_fees_sol=unclaimed_fees_sol)
                        new_deploy_sol = meta.get("size_sol", DEFAULT_DEPLOY_SOL) + unclaimed_fees_sol
                        compound_shape = "bid_ask" if is_turnover_compound else "spot"
                        context = dict(pair=pair, base_mint=meta.get("base_mint"), mode=meta.get("mode"),
                                       base_symbol=meta.get("base_symbol"), sol_is_x=meta.get("sol_is_x"),
                                       dev=meta.get("dev"),
                                       strategy=strategy, recenter_of=meta.get("root_chain_id") or meta.get("recenter_of") or pos_addr,
                                       parent_position=pos_addr, size_sol=new_deploy_sol,
                                       fee_opportunity_observed_at=meta.get("fee_pace_observed_at"),
                                       fee_opportunity_sol=(float(meta["fee_pace_pct_30m"])*new_deploy_sol/100 if meta.get("fee_pace_pct_30m") is not None else None))
                        context_env = "DLMM_ENTRY_CONTEXT=" + shlex.quote(json.dumps(context))
                        deploy_cmd = f"{context_env} node {EXECUTOR_PATH} deploy {pool} 0 {new_deploy_sol} {bins_below} {meta.get('bins_above', 0)} {compound_shape} {params.get('SLIPPAGE_BPS', 1000)}"
                        print(f"Compounded redeploy: {deploy_cmd}")
                        dep_res, dep_err = run_command_json(deploy_cmd)
                        if dep_res and dep_res.get("success"):
                            new_pos = dep_res.get("position")
                            new_tx = dep_res.get("txHash")
                            run_command(f"redis-cli srem sol:dlmm:active_positions \"{pos_addr}\"")
                            run_command(f"redis-cli del \"sol:dlmm:position:{pos_addr}\"")
                            run_command(f"redis-cli del {oor_key}")
                            
                            ts = int(time.time())
                            tracking_data = {
                                "pool": pool,
                                "pair": pair,
                                "base_mint": meta.get("base_mint"),
                                "base_symbol": meta.get("base_symbol"),
                                "entry_price": active_price,
                                "entry_bin": active_bin,
                                "bins_below": bins_below,
                                "bins_above": meta.get("bins_above", 0),
                                "size_sol": new_deploy_sol,
                                "deployed_at": ts,
                                "tx_hash": new_tx,
                                # Turnover keeps its own strategy label so rebalance
                                # eligibility survives the compound; mode rides along
                                # for the per-mode OOR fuse and rebalance rules.
                                "strategy": strategy if is_turnover_compound else "fee_compounding",
                                "mode": meta.get("mode") or "multiday",
                                "amount_x": 0,
                                "amount_y": new_deploy_sol,
                                # Chain back to the leg this compounded out of,
                                # keeping the run's first position as the root.
                                "recenter_of": meta.get("root_chain_id") or meta.get("recenter_of") or pos_addr,
                             }
                            if not is_dry_run_stored:
                                run_command(f"redis-cli set \"sol:dlmm:position:{new_pos}\" '{json.dumps(tracking_data)}'")
                                run_command(f"redis-cli sadd \"sol:dlmm:active_positions\" \"{new_pos}\"")
                                print(f"Compounded position tracked successfully: {new_pos}")
                            send_event_alert(
                                f"💎 FEES COMPOUNDED — {pair}\n"
                                f"Claimed {unclaimed_fees_sol:.4f} SOL in fees, redeployed {new_deploy_sol:.4f} SOL total.\n"
                                f"New position: {new_pos}"
                            )
                            continue

        # Partial Harvesting: secure 50% profits if PnL reaches +10%
        has_harvested = meta.get("has_harvested", False)
        if strategy == "partial_harvest" and pnl_pct >= 10.0 and not has_harvested and in_range and not close_reason and not cli.report_only:
            print(f"💰 Strategy: partial_harvest. Securing 50% profits at +{pnl_pct:.2f}%...")
            close_res, close_err = close_position(pos_addr, env_prefix,
                                                 wallet_address, is_dry_run_stored)
            if close_res and close_res.get("success"):
                new_deploy_sol = meta.get("size_sol", DEFAULT_DEPLOY_SOL) * 0.5
                deploy_cmd = f"node {EXECUTOR_PATH} deploy {pool} 0 {new_deploy_sol} {bins_below} {meta.get('bins_above', 0)} spot {params.get('SLIPPAGE_BPS', 1000)}"
                print(f"Partial redeploy: {deploy_cmd}")
                dep_res, dep_err = run_command_json(deploy_cmd)
                if dep_res and dep_res.get("success"):
                    new_pos = dep_res.get("position")
                    new_tx = dep_res.get("txHash")
                    run_command(f"redis-cli srem sol:dlmm:active_positions \"{pos_addr}\"")
                    run_command(f"redis-cli del \"sol:dlmm:position:{pos_addr}\"")
                    run_command(f"redis-cli del {oor_key}")
                    
                    ts = int(time.time())
                    tracking_data = {
                        "pool": pool,
                        "pair": pair,
                        "base_mint": meta.get("base_mint"),
                        "base_symbol": meta.get("base_symbol"),
                        "entry_price": active_price,
                        "entry_bin": active_bin,
                        "bins_below": bins_below,
                        "bins_above": meta.get("bins_above", 0),
                        "size_sol": new_deploy_sol,
                        "deployed_at": ts,
                        "tx_hash": new_tx,
                        "strategy": "partial_harvest",
                        "has_harvested": True,
                        "amount_x": 0,
                        "amount_y": new_deploy_sol
                    }
                    if not is_dry_run_stored:
                        run_command(f"redis-cli set \"sol:dlmm:position:{new_pos}\" '{json.dumps(tracking_data)}'")
                        run_command(f"redis-cli sadd \"sol:dlmm:active_positions\" \"{new_pos}\"")
                        print(f"Partial harvested position tracked successfully: {new_pos}")
                    continue

        # Risk protection. A P1 exit (and any rail) is non-deferrable: neither an exit
        # indicator nor an AI hold may postpone it. P1 also skips protect_tight_exit's
        # -2.5% downtrend floor, which P1 replaces with its -4% price-leg stop.
        if p1_pos:
            protected_risk_exit = bool(close_reason)
        else:
            close_reason, protected_risk_exit = protect_tight_exit(
                close_reason, meta.get("mode"), pnl_pct, price_change_h1, emergency_close)

        # A risk exit remains executable through BOTH indicator and AI holds.
        # Thesis-mode discretionary exits retain their existing timing checks.
        if close_reason and not protected_risk_exit and params.get("INDICATORS_ENABLED"):
            reason_l = close_reason.lower()
            is_emergency = (emergency_close or "stop-loss" in reason_l
                            or "out of range" in reason_l or "pumped" in reason_l)
            # An income-death close is not a price call, so a price indicator has
            # nothing to say about it. "Low yield" and "fee pace death" both mean
            # the fee stream — the entire product — has stopped; postponing turns
            # a position that earns nothing into a position that earns nothing AND
            # carries token risk for up to another hour. Same verdict Robinhood
            # reached on fills (2026-08-08): a bullish supertrend read is not a
            # reason to keep capital where no fee is being paid. Measured
            # 2026-08-12/13 on the pulse-only book: 282 then 164 postponement
            # ticks, with 67-SOL blocked ~52m, ASTEROID-SOL ~20m and STONKS-SOL
            # ~19m — episodes stack, because the block key clears on every
            # confirm and a fresh block restarts the 60m timeout from zero.
            is_income_death = ("low yield" in reason_l
                               or "fee pace death" in reason_l)
            # A tight-mode downtrend close is hard risk, not a price opinion worth
            # second-guessing. DOWNTREND_PNL_TIGHT_PCT already sits at -2.5% against
            # a win band of 1.2-2.5%, so a 60m postponement can carry the position
            # past the -6% unconfirmed leg to the -8% floor and hand back three wins
            # to buy one bounce. Same verdict Robinhood reached on fills
            # (2026-08-08): a fill that closed on its own rule averaged -3.81%, one
            # postponed by this gate first averaged -9.77%, and 422 postponements in
            # three days bought back nothing. Matches both legs ("Sustained
            # downtrend dump" and "Downtrend dump, unconfirmed"). Thesis modes KEEP
            # the confirmation — their -5% floor leaves room for a bounce to matter.
            is_tight_downtrend = is_tight_tp_pos and "downtrend dump" in reason_l
            if not is_emergency and not is_income_death and not is_tight_downtrend:
                MAX_INDICATOR_BLOCK_MINUTES = 60.0
                ind_block_key = f"sol:dlmm:position:{pos_addr}:indicator_blocked_since"
                ind_block_val, _, _ = run_command(f"redis-cli get \"{ind_block_key}\"")
                ind_blocked_minutes = (now - int(ind_block_val)) / 60.0 if ind_block_val and ind_block_val != "(nil)" else 0.0
                if ind_blocked_minutes >= MAX_INDICATOR_BLOCK_MINUTES:
                    print(f"⚠️ Indicator exit check timed out for {pair} after {ind_blocked_minutes:.0f}m — forcing close.")
                    run_command(f"redis-cli del \"{ind_block_key}\"")
                else:
                    confirmed = check_local_indicators(pool, meta.get("base_mint"), "exit", params.get("INDICATORS_PRESET", "supertrend_or_rsi"), "24h")
                    if confirmed is False:
                        print(f"Indicators exit timing check rejected exit signal for {pair}. Postponing close.")
                        if not ind_block_val or ind_block_val == "(nil)":
                            run_command(f"redis-cli set \"{ind_block_key}\" {now} EX 86400")
                        close_reason = None
                    elif confirmed is None:
                        print(f"Indicators exit timing: data unavailable for {pair} — proceeding with exit (fail-open).")
                    else:
                        run_command(f"redis-cli del \"{ind_block_key}\"")

        # --report-only: collect state, skip execution — EXCEPT emergency closes.
        # The wakegate cron runs report-only and the agent decision hop adds minutes;
        # a breach of the emergency floor cannot wait for it (SOUL GUARD: "pnl < -15%
        # always closes"). --no-enforce restores pure reporting.
        enforce_emergency = emergency_close and close_reason and not cli.no_enforce
        if cli.report_only and not enforce_emergency:
            report_rows.append(build_report_row(
                pos_addr, pair, pool, meta, pool_liquidity_usd, pnl_pct, pnl_sol_actual,
                in_range, fee_per_tvl_24h, api_available, bp, active_price, entry_price,
                peak_pnl, trailing_active, close_reason, now, fee_yield_available=fee_yield_available,
            ))
            continue
        if cli.report_only and enforce_emergency:
            print(f"⚡ [report-only] Emergency close enforced for {pair}: {close_reason}")

        # AI hold check — suppress rule-based close if AI flagged hold
        # Bypass if trailing TP already dropped >= 3% from peak: that's a real dump, not a bounce dip
        # Emergency closes (SL floor / thin liquidity) are never suppressed.
        AI_HOLD_BYPASS_DROP_PCT = 3.0
        if close_reason and not emergency_close and not protected_risk_exit:
            hold_val, _, _ = run_command(f"redis-cli get \"sol:dlmm:position:{pos_addr}:ai_hold_until\"")
            hold_state = dict(pnl_data or bp or {}, in_range=in_range)
            if (hold_val and hold_val != "(nil)" and int(hold_val) > now
                    and hold_block_reason(meta, hold_state) is None):
                reason_lc = close_reason.lower()
                is_large_trailing_drop = "trailing take-profit" in reason_lc and drop_from_peak >= AI_HOLD_BYPASS_DROP_PCT
                # The two speed rules bypass too. A hold defers 10-20 minutes,
                # which is precisely the window both exist to beat: the giveback
                # stop fires before the position reaches the downtrend level, and
                # the underwater fast-out fires while the 5m candle is still
                # dumping. Deferred, each one simply becomes the -3% close it was
                # built to pre-empt, so a hold would not soften it — it would
                # delete the rule and keep its name.
                is_speed_rule = ("peak-giveback stop" in reason_lc
                                 or "fast-out dump exit, underwater" in reason_lc)
                if is_large_trailing_drop or is_speed_rule:
                    why = (f"trailing TP drop {drop_from_peak:.2f}% >= {AI_HOLD_BYPASS_DROP_PCT}% (real dump, not bounce)"
                           if is_large_trailing_drop else "speed rule — a hold would defer it past its own purpose")
                    print(f"⚡ AI HOLD bypassed for {pair}: {why}")
                else:
                    mins_left = (int(hold_val) - now) / 60.0
                    print(f"✋ AI HOLD active for {pair} ({mins_left:.0f}m left) — suppressing: {close_reason}")
                    close_reason = None

        # Execute close if triggered
        if close_reason:
            print(f"🚨 Exiting Position {pair} - Reason: {close_reason}")
            env_prefix = "DRY_RUN=true " if is_dry_run_stored else ""
            close_decision_at = time.time()
            if not is_dry_run_stored:
                intent_size = meta.get("size_sol", DEFAULT_DEPLOY_SOL)
                intent_reason = close_reason.lower()
                write_close_intent(
                    pos_addr, pool, pair, meta, pnl_pct,
                    pnl_sol_actual if pnl_sol_actual is not None else intent_size * (pnl_pct / 100.0),
                    fee_per_tvl_24h, age_minutes, close_reason,
                    unclaimed_fees_sol=(float(bp.get("unclaimed_fees_sol") or 0.0) if bp else None),
                    pnl_basis=("pre_swap_mark" if any(kw in intent_reason for kw in (
                        "trailing", "dump", "stop-loss", "stop_loss", "sell pressure", "momentum", "giveback")) else None))
            close_res, close_err = close_position(pos_addr, env_prefix,
                                                 wallet_address, is_dry_run_stored,
                                                 emergency_exit=emergency_close)
            if not (close_res and close_res.get("success")):
                clear_close_intent(pos_addr)  # nothing landed that needs a row
            if not is_dry_run_stored and not (close_res or {}).get("dryRun") and len(pending_observers) < 256:
                pending_observers.append(('close', (native_mark, pool, pos_addr, close_reason, close_decision_at)))

            if close_res and close_res.get("success"):
                position_closed_this_cycle = True
                txs = close_res.get("txHashes") or (["DRY_RUN_TX_HASH"] if is_dry_run_stored else [])
                print(f"✅ Successfully closed position {pair}. Txs: {', '.join(txs) or '(confirmed on-chain, hash unavailable)'}")
                
                # Update Redis
                run_command(f"redis-cli srem sol:dlmm:active_positions \"{pos_addr}\"")
                run_command(f"redis-cli del \"sol:dlmm:position:{pos_addr}\"")
                run_command(f"redis-cli del {oor_key}")
                clear_signal_seen(pool)
                
                # Write Daily PnL statistics
                today = local_date_str()  # day in DLMM_TZ (default UTC), not the host zone
                pnl_key = f"sol:dlmm:pnl:daily:{today}"
                current_pnl_str, _, _ = run_command(f"redis-cli hget {pnl_key} total_sol")
                current_pnl = float(current_pnl_str) if current_pnl_str and current_pnl_str != "(nil)" else 0.0
                
                size_sol = meta.get("size_sol", DEFAULT_DEPLOY_SOL)
                # Use Meteora's exact pnlSol when available; fall back to pct×size estimate
                realized_sol = pnl_sol_actual if pnl_sol_actual is not None else size_sol * (pnl_pct / 100.0)
                new_pnl = current_pnl + realized_sol
                
                run_command(f"redis-cli hset {pnl_key} total_sol {new_pnl}")
                run_command(f"redis-cli hincrby {pnl_key} count_exits 1")
                if realized_sol < 0:
                    run_command(f"redis-cli hincrby {pnl_key} count_losses 1")

                # Computed here (moved up from just below the journal write on
                # 2026-08-21) so log_close can tag dump-class rows below —
                # order-of-computation only, the re-entry cooldown logic that
                # reads these two names is unchanged.
                base_symbol_cd = meta.get("base_symbol", pair.split("-")[0]).upper()
                reason_lower = close_reason.lower()
                is_dump_close = any(kw in reason_lower for kw in ("trailing", "dump", "stop-loss", "stop_loss", "sell pressure", "momentum", "giveback"))

                # Journal every close with API-verified PnL (dlmm_reconcile.py audits
                # this file against the Meteora portfolio API).
                log_close(pool, pair, meta, pos_addr, pnl_pct, realized_sol,
                          fee_per_tvl_24h, age_minutes, close_reason, txs,
                          close_res.get("dryRun") or close_res.get("dry_run") == True,
                          # Read at close time rather than reusing the loop
                          # variable: step 5e only assigns it on the branch where
                          # the fee-stall window is live, so it is not guaranteed
                          # to be bound here.
                          unclaimed_fees_sol=(float(bp.get("unclaimed_fees_sol") or 0.0) if bp else None),
                          # A dump-class row's pnl_sol/pnl_pct above were read
                          # from the portfolio-API mark BEFORE the auto-swap
                          # block (below) runs the actual liquidation — see the
                          # field's docstring in log_close for why that matters.
                          pnl_basis=("pre_swap_mark" if is_dump_close else None))
                clear_close_intent(pos_addr)

                # Re-entry cooldown blacklist — prevent re-opening same token too soon
                cooldown_key = f"sol:dlmm:cooldown:{base_symbol_cd}"
                loss_streak_key = f"sol:dlmm:loss_streak:{base_symbol_cd}"

                # OOR rebalance (fast-cycle re-center): a position drifting
                # out of range can be a re-center opportunity instead of an exit,
                # but only when the drift doesn't contradict the mode's entry
                # thesis. Turnover pools are picked for fee flow, so re-center in
                # either direction; multiday re-centers only while profitable
                # (drift, not dump); casual re-centers only on an UPWARD break —
                # a downward OOR on a 30m-window pool is usually the dump, and
                # re-centering there re-buys a falling token. Common guards:
                # plain OOR closes only (never stop-loss / thin-liquidity /
                # dump), shallow drawdown, and max 3 re-centers per pool per 24h
                # so a genuinely trending pool still exits instead of being
                # chased forever.
                rebalance_count_key = f"sol:dlmm:rebalance_count:{pool}"
                _rc_str, _, _ = run_command(f"redis-cli get \"{rebalance_count_key}\"")
                rebalances_24h = int(_rc_str) if _rc_str and _rc_str.strip().isdigit() else 0
                mode_cd = meta.get("mode", "multiday")
                # An adopted orphan whose provenance the journal could not name has
                # a DEFAULTED mode, not a known one. Re-centering re-commits capital
                # on the strength of that label, so a guess must never buy one; a
                # plain exit is always available and always correct here.
                adopted_unknown_mode = bool(meta.get("adopted")) and not meta.get("mode")
                # Direction needs live bin data; unknown bins fail closed (no rebalance).
                oor_above = (active_bin is not None and upper_bin is not None and active_bin > upper_bin)
                mode_allows_rebalance = (
                    mode_cd == "turnover"
                    or (mode_cd == "multiday" and pnl_pct > 0)
                    or (mode_cd == "casual" and oor_above)
                )
                # Rebalance budget: 3 re-centers per pool per 24h for EVERY mode.
                # Turnover used to get 20 on the argument that it churns by design
                # and the net-PnL circuit breaker was its real guard; the 24h to
                # 2026-08-14 showed neither binding — see TURNOVER_RECENTER_STRIKES
                # for the run shape that motivates the cap, and TURNOVER_CB_LOSS_SOL
                # for why the breaker could not reach its floor first. Both guards
                # stay: the count bounds a pool that keeps oscillating, the breaker
                # cuts one that is already bleeding before the count runs out.
                rebalance_pnl_key = f"sol:dlmm:rebalance_pnl:{pool}"
                _rp_str, _, _ = run_command(f"redis-cli get \"{rebalance_pnl_key}\"")
                try:
                    rebalance_pnl_24h = float(_rp_str) if _rp_str and _rp_str.strip() and _rp_str.strip() != "(nil)" else 0.0
                except ValueError:
                    rebalance_pnl_24h = 0.0
                cb_floor_sol = params.get("TURNOVER_CB_LOSS_SOL", TURNOVER_CB_LOSS_SOL)
                if mode_cd == "turnover":
                    rebalance_cap = params.get("TURNOVER_RECENTER_STRIKES", TURNOVER_RECENTER_STRIKES)
                    rebalance_budget_ok = rebalances_24h < rebalance_cap and rebalance_pnl_24h > cb_floor_sol
                else:
                    rebalance_cap = 3
                    rebalance_budget_ok = rebalances_24h < rebalance_cap
                # Turnover churn (2026-07-25): close→reseed cadence. A
                # PROFITABLE turnover close — trailing-TP, TP, or pump-out — proves
                # the pool is hot, not a reason to sit 15m in cooldown waiting on a
                # fresh daemon signal. Re-center SOL-only at the current active bin
                # immediately (auto-swap already put capital back in SOL). This is
                # the churn that keeps liquidity on the active bin and drops avg hold
                # from hours to minutes. Losses / emergency / downtrend / rug still
                # exit + cooldown normally; the circuit breaker (rebalance_pnl_24h
                # floor) + the 20/24h cap still bound how far it can run.
                is_turnover_churn = (
                    mode_cd == "turnover"
                    and strategy != "single_sided_reseed"
                    and not emergency_close
                    and realized_sol > 0
                    # Income-death reasons are excluded for the opposite reason to
                    # the loss reasons: not that the pool hurt us, but that it
                    # stopped paying. The churn path exists because a profitable
                    # close proves the pool is HOT — "Low yield" and "Fee pace
                    # death" are the two closes that prove the opposite, and a
                    # profitable one is exactly the shape that used to slip
                    # through (realized_sol > 0, no loss keyword). The same close
                    # writes a 4h pool cooldown a few lines below, so re-centering
                    # here contradicted it: the daemon was locked out of the pool
                    # while the monitor re-pinned into it. Raising the yield bar
                    # (MIN_FEE_TVL_24H_TIGHT_LIMIT) only frees the slot if the
                    # slot is actually released.
                    and not adverse_exit(reason_lower)
                    and not any(kw in reason_lower for kw in ("low yield", "fee pace death"))
                    and rebalance_budget_ok
                )
                is_oor_rebalance = (not adopted_unknown_mode) and (is_turnover_churn or (
                    mode_allows_rebalance
                    and strategy != "single_sided_reseed"  # reseed path redeploys on its own — never both
                    and close_reason.startswith("Out of Range")
                    and not emergency_close
                    and not is_dump_close
                    # -8.0 until 2026-08-21: URANUS-SOL's OOR close realized -8.47%
                    # (deposit vs on-chain settlement) but the MARK read here — the
                    # same portfolio-API snapshot documented elsewhere in this file
                    # to lag chain truth on fast moves — likely printed something
                    # closer to -7.x%, clearing this gate and triggering a same-pool
                    # re-mint 5.7m later that added another loss on top. -6.0 gives
                    # margin against that measurement lag so a close already past
                    # the real -8% floor doesn't get re-centered on a stale read.
                    and pnl_pct > -6.0
                    and rebalance_budget_ok
                ))

                if not is_dry_run_stored:
                    # Persist only inputs available at this decision; settlement
                    # fetched later must not be treated as known in policy replay.
                    decision = dict(ts=int(time.time()), position=pos_addr, pool=pool,
                                    root_chain_id=meta.get("root_chain_id") or meta.get("recenter_of") or pos_addr,
                                    decision="recenter" if is_oor_rebalance else "stop",
                                    close_reason=close_reason, mode=mode_cd,
                                    pool_strikes=rebalances_24h, strike_cap=rebalance_cap,
                                    pool_lp_mark_sol=rebalance_pnl_24h, cb_floor_sol=cb_floor_sol,
                                    leg_lp_mark_sol=realized_sol, leg_pnl_pct=pnl_pct, size_sol=size_sol,
                                    fee_per_tvl_24h=fee_per_tvl_24h, pool_liquidity_usd=pool_liquidity_usd,
                                    active_bin=active_bin, lower_bin=lower_bin, upper_bin=upper_bin,
                                    fee_pace_pct_30m=meta.get("fee_pace_pct_30m"), fee_pace_observed_at=meta.get("fee_pace_observed_at"),
                                    emergency=bool(emergency_close), budget_ok=rebalance_budget_ok,
                                    accounting_basis="pre_swap_lp_mark")
                    try:
                        with open(os.path.join(PROFILE_DIR, "memories", "dlmm_recenter_decisions.jsonl"), "a") as journal:
                            journal.write(json.dumps(decision) + "\n")
                    except OSError as exc:
                        print(f"⚠️ Recenter decision journal failed: {exc}")

                if is_oor_rebalance:
                    print(f"♻️ {mode_cd} rebalance eligible ({rebalances_24h}/{rebalance_cap} in 24h, pool rebalance PnL {rebalance_pnl_24h:+.4f} SOL) — skipping re-entry cooldown for {base_symbol_cd}")
                else:
                    # A turnover OOR close that did NOT earn a re-center has spent
                    # the pool's churn budget — one guard or the other said stop.
                    # Cool the POOL for the full window, because the symbol cooldown
                    # written below can be as short as 15m on a profitable exit and
                    # the daemon would re-signal this same pool straight into a fresh
                    # run. This branch used to be an `elif` that only printed: it
                    # claimed "normal exit + cooldown" while skipping the cooldown
                    # block entirely, so a tripped breaker left the pool completely
                    # unguarded. See TURNOVER_STRIKE_COOLDOWN_HOURS.
                    # "Stale ticket re-pin" joins "Out of Range" here for the
                    # same reason: both are closes that ASKED for a re-center and
                    # were refused by a guard. A refused ask must cool the pool,
                    # or the 15m profitable-exit symbol cooldown lets the daemon
                    # re-signal it straight into a fresh run and the guard that
                    # just said stop is answered by a new ticket.
                    if mode_cd == "turnover" and close_reason.startswith(("Out of Range", "Stale ticket re-pin")):
                        if rebalance_pnl_24h <= cb_floor_sol:
                            strike_why = (f"circuit breaker: pool 24h rebalance PnL "
                                          f"{rebalance_pnl_24h:+.4f} SOL <= {cb_floor_sol} SOL floor")
                        else:
                            strike_why = f"re-center strikes exhausted ({rebalances_24h}/{rebalance_cap} in 24h)"
                        strike_cd_secs = int(params.get("TURNOVER_STRIKE_COOLDOWN_HOURS",
                                                        TURNOVER_STRIKE_COOLDOWN_HOURS) * 3600)
                        run_command(f"redis-cli set \"sol:dlmm:cooldown:pool:{pool}\" "
                                    f"\"{strike_why[:120]}\" ex {strike_cd_secs}")
                        print(f"⛔ Turnover pool cooled {strike_cd_secs // 3600}h — {strike_why}")
                    cooldown_secs = 7200 if is_dump_close else 3600  # 2h dump, 1h other
                    # This is a pre-close LP mark, before final swap cash and
                    # account costs. It cannot authorize a shorter cooldown.
                    if realized_sol < 0:
                        # Track repeat losses within a 7-day window and escalate cooldown duration
                        run_command(f"redis-cli incr \"{loss_streak_key}\"")
                        run_command(f"redis-cli expire \"{loss_streak_key}\" 604800")
                        streak_str, _, _ = run_command(f"redis-cli get \"{loss_streak_key}\"")
                        loss_streak = int(streak_str) if streak_str and streak_str.strip().lstrip('-').isdigit() else 1
                        if loss_streak >= 2:
                            cooldown_secs = 259200 if loss_streak >= 3 else 86400  # 3+ losses→72h, 2 losses→24h
                            print(f"🔴 REPEAT LOSS #{loss_streak} in 7d — escalating {base_symbol_cd} cooldown to {cooldown_secs // 3600}h")
                    # A positive/zero mark cannot reset prior losses: recent
                    # positive marks have settled negative after swaps and costs.
                    run_command(f"redis-cli set \"{cooldown_key}\" \"{close_reason[:120]}\" ex {cooldown_secs}")
                    mint_cd_key = mint_cooldown_key(meta)
                    if mint_cd_key:
                        run_command(f"redis-cli set \"{mint_cd_key}\" \"{close_reason[:120]}\" ex {cooldown_secs}")
                    cd_label = f"{cooldown_secs // 60}m" if cooldown_secs < 3600 else f"{cooldown_secs // 3600}h"
                    print(f"🚫 Re-entry cooldown set for {base_symbol_cd}: {cd_label} (reason: {'dump/momentum' if is_dump_close else 'normal exit'})")
                    # Logging only: the cooldown above is already written and
                    # nothing below reads this. See record_reentry_shadow.
                    if mode_cd == "pulse" and not is_dry_run_stored:
                        record_reentry_shadow(pool, meta, close_reason, pnl_pct, time.time(),
                                              active_bin, upper_bin, cooldown_secs)

                # Low-yield exits also cool the POOL itself for 4h (a low-yield
                # pool cooldown): the symbol cooldown above
                # expires in 1h, but a pool whose fee flow already decayed won't
                # recover that fast — without this we re-enter the same fee-dead
                # pool on the next signal and churn.
                if close_reason.startswith("Low yield"):
                    run_command(f"redis-cli set \"sol:dlmm:cooldown:pool:{pool}\" \"{close_reason[:120]}\" ex 14400")
                    print(f"🚫 Pool cooldown set 4h (low yield): {pool}")

                # Rug blacklist — live closes only, never proxy PnL.
                # rug_event fires independent of realized PnL: a fast RUG_M5_PCT
                # velocity exit can book a near-zero loss on a token that just
                # cratered -20%+ in 5m. That crater is what triggers the EXIT;
                # whether it also earns a BAN is decided by the liquidity read
                # fetched at step 3b of this same iteration, because a 5m price
                # candle alone cannot tell a rug from a volatile hour.
                if not (close_res.get("dryRun") or close_res.get("dry_run") == True):
                    maybe_blacklist_rug(meta, pnl_pct,
                                        rug_event=(close_reason if "rug" in reason_lower else None),
                                        live_liquidity_usd=pool_liquidity_usd)

                base_mint = meta.get("base_mint")
                skip_swap = (strategy == "single_sided_reseed")
                settlement_notes = []
                if base_mint and base_mint != SOL_MINT and not skip_swap:
                    settlement_notes.append(("SOL settlement", "queued; not yet verified."))
                    print("SOL settlement queued; continuing position risk checks.")
                elif skip_swap:
                    # In reseed strategy, redeploy token balance at new lower price bins
                    print(f"Strategy: single_sided_reseed. Bypassing auto-swap back to SOL and re-seeding position...")
                    time.sleep(5)
                    bal_data, bal_err = run_command_json(f"{env_prefix}node {EXECUTOR_PATH} spl-balance {base_mint}")
                    if bal_data and bal_data.get("balance", 0) > 0:
                        amount_x = float(bal_data.get("balance", 0))
                        ab_data, ab_err = run_command_json(f"node {EXECUTOR_PATH} active-bin {pool}")
                        if ab_data:
                            active_price = float(ab_data.get("price", entry_price))
                            active_bin = ab_data.get("binId")
                            context = dict(pair=pair, base_mint=base_mint, mode=meta.get("mode"),
                                           base_symbol=meta.get("base_symbol"), sol_is_x=meta.get("sol_is_x"),
                                           dev=meta.get("dev"),
                                           strategy=strategy, recenter_of=meta.get("root_chain_id") or meta.get("recenter_of") or pos_addr,
                                           parent_position=pos_addr, size_sol=size_sol,
                                           fee_opportunity_observed_at=meta.get("fee_pace_observed_at"),
                                       fee_opportunity_sol=(float(meta["fee_pace_pct_30m"])*size_sol/100 if meta.get("fee_pace_pct_30m") is not None else None))
                            context_env = "DLMM_ENTRY_CONTEXT=" + shlex.quote(json.dumps(context))
                            deploy_cmd = f"{context_env} node {EXECUTOR_PATH} deploy {pool} {amount_x} 0 40 0 bid_ask {params.get('SLIPPAGE_BPS', 1000)}"
                            print(f"Running re-seed LP deploy: {deploy_cmd}")
                            dep_res, dep_err = run_command_json(deploy_cmd)
                            if dep_res and dep_res.get("success"):
                                new_pos = dep_res.get("position")
                                new_tx = dep_res.get("txHash")
                                reseed_note = (f"Redeployed {amount_x:.4f} base tokens into new LP position "
                                               f"{new_pos} at active bin {active_bin}.")
                                settlement_notes = [("Re-seeded", reseed_note)]
                                tracking_data = {
                                    "pool": pool,
                                    "pair": pair,
                                    "base_mint": base_mint,
                                    "base_symbol": meta.get("base_symbol"),
                                    "entry_price": active_price,
                                    "entry_bin": active_bin,
                                    "bins_below": 40,
                                    "bins_above": 0,
                                    "size_sol": size_sol,
                                    "deployed_at": now,
                                    "tx_hash": new_tx,
                                    "strategy": "single_sided_reseed",
                                    "amount_x": amount_x,
                                    "amount_y": 0
                                }
                                if not is_dry_run_stored:
                                    run_command(f"redis-cli set \"sol:dlmm:position:{new_pos}\" '{json.dumps(tracking_data)}'")
                                    run_command(f"redis-cli sadd \"sol:dlmm:active_positions\" \"{new_pos}\"")
                                    print(f"Re-seeded position tracked: {new_pos}")
                    else:
                        print("No base token balance available to re-seed.")

                # Execute the re-center: capital is back in SOL (the auto-swap
                # above already liquidated the base side), so redeploy the same
                # pool single-sided below the current active bin, edge-weighted.
                # Width follows the mode's holding intent: turnover stays tight
                # for fee density, casual medium for the retrace window, multiday
                # wide to survive days of drift. Deploy failure falls back to a
                # normal 1h cooldown so the pool isn't silently forgotten.
                if is_oor_rebalance:
                    bin_step = float(meta.get("bin_step") or (meta.get("signal") or {}).get("bin_step") or 100)
                    rebalance_bins = max(
                        {"turnover": 20, "casual": 25, "multiday": 40}.get(mode_cd, 40),
                        downside_floor_bins(bin_step),
                    )
                    run_command(f"redis-cli incr \"{rebalance_count_key}\"")
                    run_command(f"redis-cli expire \"{rebalance_count_key}\" 86400")
                    # Feed the circuit breaker: this close's realized PnL joins the
                    # pool's 24h rebalance tally. TTL refreshes on every write, so
                    # the window is "24h since the last re-center" — sticky on
                    # purpose: a pool that keeps churning keeps its loss history.
                    run_command(f"redis-cli incrbyfloat \"{rebalance_pnl_key}\" {realized_sol:.6f}")
                    run_command(f"redis-cli expire \"{rebalance_pnl_key}\" 86400")
                    entry_context = {key: meta.get(key) for key in (
                        "pair", "base_mint", "base_symbol", "sol_is_x", "dev")}
                    # A re-center is a new entry. Keep only values measured now;
                    # inherited score/volatility/holder data would falsely look
                    # like a fresh entry-time signal in the learning journal.
                    signal = dict(fee_tvl_ratio=fee_per_tvl_24h,
                                  tvl=pool_liquidity_usd,
                                  bin_step=bin_step,
                                  recentered_at=now,
                                  recenter_source="monitor")
                    entry_context["signal"] = signal
                    entry_context.update(mode=mode_cd, strategy=f"{mode_cd}_rebalance",
                                         fee_opportunity_observed_at=meta.get("fee_pace_observed_at"),
                                       fee_opportunity_sol=(float(meta["fee_pace_pct_30m"])*size_sol/100 if meta.get("fee_pace_pct_30m") is not None else None),
                                         root_floor_sol=cb_floor_sol, root_strike_cap=rebalance_cap,
                                         size_sol=size_sol, parent_position=pos_addr, recenter_of=meta.get("root_chain_id") or meta.get("recenter_of") or pos_addr)
                    context_env = "DLMM_ENTRY_CONTEXT=" + shlex.quote(json.dumps(entry_context))
                    rebalance_cmd = f"{env_prefix}{context_env} node {EXECUTOR_PATH} deploy {pool} 0 {size_sol} {rebalance_bins} 0 bid_ask {params.get('SLIPPAGE_BPS', 1000)}"
                    print(f"♻️ {mode_cd} rebalance redeploy: {rebalance_cmd}")
                    dep_res, dep_err = run_command_json(rebalance_cmd, timeout=CLOSE_CMD_TIMEOUT)
                    if dep_res and dep_res.get("success"):
                        new_pos = dep_res.get("position")
                        ab_data, _ = run_command_json(f"node {EXECUTOR_PATH} active-bin {pool}")
                        rb_price = float(ab_data.get("price", active_price)) if ab_data else active_price
                        rb_bin = ab_data.get("binId") if ab_data else None
                        tracking_data = {
                            "pool": pool,
                            "pair": pair,
                            "base_mint": base_mint,
                            "base_symbol": meta.get("base_symbol"),
                            "entry_price": rb_price,
                            "entry_bin": rb_bin,
                            "bins_below": rebalance_bins,
                            "bins_above": 0,
                            "bin_step": bin_step,
                            "size_sol": size_sol,
                            "deployed_at": now,
                            "tx_hash": dep_res.get("txHash"),
                            "strategy": f"{mode_cd}_rebalance",
                            "mode": mode_cd,
                            "amount_x": 0,
                            "amount_y": size_sol,
                            # Chain the run: leg 1 keeps its own address as the
                            # root, every later leg carries it forward. Without
                            # this a re-center run reads as unrelated tickets —
                            # MEOW-SOL's +1.33% close and the -2.82% leg it
                            # reseeded into looked like two independent trades.
                            "recenter_of": meta.get("root_chain_id") or meta.get("recenter_of") or pos_addr,
                            "signal": signal,
                        }
                        if not is_dry_run_stored:
                            run_command(f"redis-cli set \"sol:dlmm:position:{new_pos}\" '{json.dumps(tracking_data)}'")
                            run_command(f"redis-cli sadd \"sol:dlmm:active_positions\" \"{new_pos}\"")
                        rebalance_note = (f"re-centered {size_sol} SOL at the current price (re-center "
                                          f"#{rebalances_24h + 1}/{rebalance_cap} in 24h). New position: {new_pos}")
                        settlement_notes.append(("Rebalanced", rebalance_note))
                        print(f"♻️ {mode_cd} rebalance deployed: {new_pos}")
                    else:
                        print(f"⚠️ {mode_cd} rebalance not confirmed: {dep_err or (dep_res or {}).get('error')} — no blind retry; on-chain adoption will reconcile any landed position")
                        run_command(f"redis-cli set \"{cooldown_key}\" \"{close_reason[:120]}\" ex 3600")

                # Telegram report formatting
                ts_str = local_time_str()
                is_dry = close_res.get("dryRun") or close_res.get("dry_run") == True
                status_label = "🧪 DRY RUN CLOSE" if is_dry else "🚨 POSITION CLOSED"
                # A chain-verified close (executor timed out, tx landed anyway)
                # has no hash to link; the card says so instead of printing a dead link.
                report = render_close_card(
                    status_label, ts_str, pair, pos_addr, close_reason, entry_price, active_price,
                    pnl_pct, realized_sol, age_minutes, settlement_notes, txs[0] if txs else None)
                print(report)
                # Instant operator alert — the close (with any rebalance/compound
                # detail in settlement_notes) is the event worth interrupting for; the
                # cron report card only summarizes state between events.
                send_event_alert(report)
            else:
                print(f"❌ Failed to close position {pair}: {close_err or close_res.get('error')}")

        # Live run, position still active (HOLD, or a close attempt that failed):
        # feed it through the same row builder as --report-only so the Telegram
        # status card doesn't drift into an ad-hoc format on live ticks.
        if not cli.report_only and not position_closed_this_cycle:
            report_rows.append(build_report_row(
                pos_addr, pair, pool, meta, pool_liquidity_usd, pnl_pct, pnl_sol_actual,
                in_range, fee_per_tvl_24h, api_available, bp, active_price, entry_price,
                peak_pnl, trailing_active, close_reason, now, fee_yield_available=fee_yield_available,
            ))

    flush_tick_observers(pending_observers)
    if len(pending_observers) == 256:
        print("TICK_OBSERVATION_LIMIT evidence_may_be_missing")

    if cli.report_only or report_rows:
        sol_price_usd = meteora_sol_price
        print(render_status_report(report_rows, sol_price_usd, trailing_trigger_pct, min_fee_tvl_24h_limit, max_oor_minutes))
        print("MONITOR_REPORT:" + json.dumps({"positions": report_rows}))


if __name__ == "__main__":
    from dlmm_research_io import run_observed_main
    run_observed_main('monitor', main, regular_tick=not sys.argv[1:])
