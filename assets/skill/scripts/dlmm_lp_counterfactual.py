#!/usr/bin/env python3
"""Pulse LP counterfactual: what a sol_bidask pulse entry would have returned on a sampled path.

Research only, never a trade. The model of the 2026-11-26 AI-reject audit, calibrated on the
real pulse closes that had price paths (model price leg -0.43% vs realized-minus-fees -0.47%,
per-position correlation 0.85; tx/rent ~ -0.01%, ignored):

- Shape: N_BINS bins below the entry's active bin, none above, linear bid-ask weights (bin k
  below carries weight k). Orientation follows sol_is_x (SOL = X flips the bin axis).
- Price leg: DLMM value is path-independent. A bin crossed downward holds token bought at that
  bin's price, so V(b) = sum_k w_k * min(1, r ** (b - (a - k))) / sum_k w_k with r = 1 + bin_step/1e4.
  Always <= 0: a sol_bidask LP earns ~nothing on a pump and bears the downside.
- Exits (the pulse rules in dlmm_monitor.py): active > upper + PUMP_BINS -> pump-above-range exit
  at 0 price PnL; price leg <= SL_PCT; below the range for OOR_DOWN_S; HOLD_MIN cap (standing in
  for low-yield exits and the median pulse hold).
- Fees: FEE_PCT_PER_MIN per in-range minute, or the pool's own pulse fee rate when its closes
  cover at least OWN_RATE_MIN_MINUTES held minutes.
"""
import bisect
import math

N_BINS = 44
PUMP_BINS = 10
SL_PCT = -8.0
OOR_DOWN_S = 300
HOLD_MIN = 30
FEE_PCT_PER_MIN = 0.028
OWN_RATE_MIN_MINUTES = 60
START_BEFORE_S = 90      # the entry sample may precede the event by this much
START_AFTER_S = 180      # ... or follow it by this much
END_SLACK_S = 150
SHORT_PATH_FRACTION = 0.6


def _finite(v):
    return type(v) in (int, float) and math.isfinite(v)


def path_from_rows(rows, pool, base_mint=None):
    """Sorted unique (observed_at, active_bin, bin_step) of one pool's observed native samples."""
    out = set()
    for r in rows:
        if (r.get("pool") != pool or r.get("status") != "observed"
                or (base_mint is not None and r.get("base_mint") != base_mint)
                or not _finite(r.get("observed_at")) or type(r.get("active_bin")) is not int
                or type(r.get("bin_step")) is not int or not 0 < r["bin_step"] <= 10000):
            continue
        out.add((r["observed_at"], r["active_bin"], r["bin_step"]))
    return sorted(out)


def position_value(x, a, r, n_bins=N_BINS):
    """V(x)/deposit for the bid-ask ladder entered at active bin a (oriented bins)."""
    weights = range(1, n_bins + 1)
    return sum(k * min(1.0, r ** (x - (a - k))) for k in weights) / sum(weights)


def simulate(path, ts, sol_is_x=False, hold_min=HOLD_MIN, n_bins=N_BINS, sl_pct=SL_PCT):
    """The counterfactual from an entry at `ts` on `path`, or None when the path cannot say.

    Returns {price_pct, in_range_min, minutes, reason} with reason pump | sl | oor_down |
    time | time_short. None: no sample within [ts - 90 s, ts + 180 s], or the path ends before
    60% of the hold.
    """
    sgn = -1 if sol_is_x else 1
    i = bisect.bisect_left(path, (ts - START_BEFORE_S,))
    if i >= len(path) or path[i][0] > ts + START_AFTER_S:
        return None
    t0, a, step = path[i][0], sgn * path[i][1], path[i][2]
    r = 1 + step / 1e4
    end = t0 + hold_min * 60
    below_since = last = None
    in_range = 0.0
    prev = t0

    def out(pnl, reason, t):
        return {"price_pct": pnl, "reason": reason, "minutes": (t - t0) / 60, "in_range_min": in_range / 60}

    for t, b, s in path[i:]:
        if t > end + END_SLACK_S or s != step:
            break
        x = sgn * b
        pnl = (position_value(x, a, r, n_bins) - 1) * 100
        if a - n_bins <= x <= a:
            in_range += t - prev
        prev, last = t, (t, pnl)
        if x > a + PUMP_BINS:
            return out(0.0, "pump", t)
        if pnl <= sl_pct:
            return out(pnl, "sl", t)
        if x < a - n_bins:
            below_since = below_since or t
            if t - below_since >= OOR_DOWN_S:
                return out(pnl, "oor_down", t)
        else:
            below_since = None
        if t >= end:
            return out(pnl, "time", t)
    if last and last[0] - t0 >= SHORT_PATH_FRACTION * hold_min * 60:
        return out(last[1], "time_short", last[0])
    return None


def net_pct(result, fee_pct_per_min=None):
    """Price leg plus fees for the in-range minutes."""
    rate = FEE_PCT_PER_MIN if fee_pct_per_min is None else fee_pct_per_min
    return result["price_pct"] + rate * result["in_range_min"]


def pool_fee_rates(closes, realized):
    """{pool: fee % of deposit per held minute} from pulse closes, for pools with at least
    OWN_RATE_MIN_MINUTES held minutes. closes: dlmm_closes rows (position, mode, age_min);
    realized: dlmm_realized rows (position, pool, fee_sol, deposit_sol)."""
    age = {c.get("position"): c.get("age_min") for c in closes
           if c.get("mode") == "pulse" and not c.get("dry_run")}
    fees, minutes = {}, {}
    for r in realized:
        a, dep, fee, pool = age.get(r.get("position")), r.get("deposit_sol"), r.get("fee_sol"), r.get("pool")
        if not (isinstance(pool, str) and _finite(a) and a > 0 and _finite(dep) and dep > 0 and _finite(fee)):
            continue
        fees[pool] = fees.get(pool, 0.0) + fee / dep * 100
        minutes[pool] = minutes.get(pool, 0.0) + a
    return {p: fees[p] / minutes[p] for p in fees if minutes[p] >= OWN_RATE_MIN_MINUTES}
