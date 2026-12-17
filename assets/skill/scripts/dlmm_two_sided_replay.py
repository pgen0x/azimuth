#!/usr/bin/env python3
"""Two-sided pulse replay: would a 30% token / 70% SOL DLMM shape beat sol_bidask on the same entries?

Research only, never a trade, never a Redis or journal write. Spec (operator-locked 2026-12-17,
.orchestra/tasks/two-sided-replay-20261217.md):

- Shape: two-sided spot, 30% of the deposit as token spread evenly over the bins above the entry
  bin, 70% as SOL spread evenly over the bins below it. Widths +-10/20/35% (bins per side from the
  pool's bin step). The 30% token is bought at entry: that swap pays the entry swap cost (journaled
  Jupiter price impact scaled to the swap size, else the median, plus a venue fee).
- Value is path-independent, as in dlmm_lp_counterfactual.py. Relative price p = r ** (x - a):
  a token bin at price P holds share tokens until p >= P, then share * P SOL; a SOL bin at price
  P < 1 holds share SOL until p <= P, then share / P tokens. V(p) = sum token share * min(p, P)
  + sum SOL share * min(1, p / P).
- Exits, on net % (price leg + fees so far - entry swap): above the range (all SOL) closes with
  the profit locked; trailing arms at +5% and closes on a 3 pp drop from the peak; SL -8%;
  240 min cap; the rug-velocity rail (a 5 min move <= -20%) closes at once. Thin liquidity
  cannot be seen on a price path and is not modelled.
- Fees: the counterfactual's per-in-range-minute rate (or the pool's own pulse rate).
- Baseline: dlmm_lp_counterfactual.simulate (44-bin sol_bidask, pulse exits, 30 min) on the
  SAME entry and the SAME path.
- Every position is 0.5 SOL. An entry with no usable path is counted and reported, never 0.

Paths: the price-path sampler's native active bins when they cover >= 60% of the 240 min hold,
else datapi 5m OHLCV closes (cached under --cache-dir, never in the profile). OHLCV prices are
turned into fractional native bins with log(close) / log(r).
"""
import argparse
import bisect
import glob
import json
import math
import os
import random
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dlmm_lp_counterfactual as cf  # noqa: E402

SIZE_SOL = 0.5
TOKEN_SHARE = 0.30
WIDTHS = (10, 20, 35)
TRAIL_ARM_PCT = 5.0
TRAIL_DROP_PP = 3.0
SL_PCT = -8.0
HOLD_MIN = 240
RUG_M5_PCT = -20.0            # dlmm_monitor.RUG_M5_PCT
RUG_WINDOW_S = 300
VENUE_FEE_PCT = 1.0           # pulse pools charge 1-2% base fee; Jupiter usually routes cheaper
M5_DUMP_PCT = -5.0            # dlmm_pipeline momentum_m5_dump
NATIVE_MIN_FRACTION = 0.6     # a native path must cover this share of the hold to be used
SCREEN_DEDUP_S = 7200
WORST_FLOOR_SOL = -0.06
DATAPI = "https://dlmm.datapi.meteora.ag/pools"
USER_AGENT = "azimuth-research/1.0"
BOOT = 2000


def _finite(v):
    return type(v) in (int, float) and math.isfinite(v)


# --- shape -----------------------------------------------------------------------------------

def bins_for_width(width_pct, step):
    """(bins above, bins below) covering +width% and -width% at bin step `step` (bps)."""
    lr = math.log(1 + step / 1e4)
    up = max(1, math.ceil(math.log(1 + width_pct / 100) / lr - 1e-9))
    down = max(1, math.ceil(-math.log(1 - width_pct / 100) / lr - 1e-9))
    return up, down


def two_sided_value(dx, r, up, down, token_share=TOKEN_SHARE):
    """(value, token value) per unit deposit at dx oriented bins from the entry bin."""
    p = r ** dx
    tok_v = sol_v = 0.0
    ts, ss = token_share / up, (1 - token_share) / down
    for j in range(1, up + 1):
        P = r ** j
        if p < P:
            tok_v += ts * p
        else:
            sol_v += ts * P
    for k in range(1, down + 1):
        P = r ** -k
        if p > P:
            sol_v += ss
        else:
            tok_v += ss * p / P
    return tok_v + sol_v, tok_v


def bidask_token_value(dx, r, n_bins=cf.N_BINS):
    """Token value per unit deposit of the sol_bidask ladder at dx (for the exit haircut)."""
    total = sum(range(1, n_bins + 1))
    p = r ** dx
    return sum(k * p / r ** -k for k in range(1, n_bins + 1) if p <= r ** -k) / total


# --- simulation ------------------------------------------------------------------------------

def _start(path, ts):
    i = bisect.bisect_left(path, (ts - cf.START_BEFORE_S,))
    if i >= len(path) or path[i][0] > ts + cf.START_AFTER_S:
        return None
    return i


def simulate_two_sided(path, ts, width_pct, sol_is_x=False, fee_rate=cf.FEE_PCT_PER_MIN,
                       entry_cost_pct=0.0, hold_min=HOLD_MIN):
    """The two-sided outcome from an entry at `ts`, or None when the path cannot say.

    path: sorted (t, bin, bin_step); bin may be fractional (OHLCV). entry_cost_pct: % of the
    deposit lost to the entry swap. Returns {net_pct, price_pct, fee_pct, peak_pct, reason,
    minutes, in_range_min, token_frac, bins} with reason above | trail | sl | rug | time | time_short.
    """
    i = _start(path, ts)
    if i is None:
        return None
    sgn = -1 if sol_is_x else 1
    t0, a, step = path[i][0], sgn * path[i][1], path[i][2]
    r = 1 + step / 1e4
    up, down = bins_for_width(width_pct, step)
    end = t0 + hold_min * 60
    in_range = 0.0
    prev = t0
    peak = -math.inf
    armed = False
    hist = []           # (t, p) inside the rug window
    last = None

    def out(t, dx, reason):
        v, tok = two_sided_value(dx, r, up, down)
        price = (v - 1) * 100
        fee = fee_rate * in_range / 60
        net = price + fee - entry_cost_pct
        return {"net_pct": net, "price_pct": price, "fee_pct": fee, "peak_pct": max(peak, net),
                "reason": reason, "minutes": (t - t0) / 60, "in_range_min": in_range / 60,
                "token_frac": tok / v if v else 0.0, "bins": (up, down)}

    for t, b, s in path[i:]:
        if t > end + cf.END_SLACK_S or s != step:
            break
        dx = sgn * b - a
        if -down <= dx <= up:
            in_range += t - prev
        prev = t
        if dx > up:
            return out(t, dx, "above")
        v, _ = two_sided_value(dx, r, up, down)
        net = (v - 1) * 100 + fee_rate * in_range / 60 - entry_cost_pct
        last = (t, dx)
        p = r ** dx
        hist.append((t, p))
        while hist[0][0] < t - RUG_WINDOW_S:
            hist.pop(0)
        if (p / max(q for _, q in hist) - 1) * 100 <= RUG_M5_PCT:
            return out(t, dx, "rug")
        peak = max(peak, net)
        if net >= TRAIL_ARM_PCT:
            armed = True
        if armed and net <= peak - TRAIL_DROP_PP:
            return out(t, dx, "trail")
        if net <= SL_PCT:
            return out(t, dx, "sl")
        if t >= end:
            return out(t, dx, "time")
    if last and last[0] - t0 >= cf.SHORT_PATH_FRACTION * hold_min * 60:
        return out(last[0], last[1], "time_short")
    return None


def simulate_bidask(path, ts, sol_is_x=False, fee_rate=cf.FEE_PCT_PER_MIN, hold_min=cf.HOLD_MIN):
    """The baseline (dlmm_lp_counterfactual model) plus the token share it closes holding.
    hold_min other than the model's 30 is a diagnostic, never the pre-registered baseline."""
    res = cf.simulate(path, ts, sol_is_x=sol_is_x, hold_min=hold_min)
    if res is None:
        return None
    i = _start(path, ts)
    sgn = -1 if sol_is_x else 1
    a, step = sgn * path[i][1], path[i][2]
    r = 1 + step / 1e4
    t_end = path[i][0] + res["minutes"] * 60
    j = max(bisect.bisect_right(path, (t_end, math.inf)) - 1, i)
    x = sgn * path[j][1]
    v = cf.position_value(x, a, r)
    tok = bidask_token_value(x - a, r) if res["reason"] != "pump" else 0.0
    return dict(res, net_pct=cf.net_pct(res, fee_rate), token_frac=tok / v if v else 0.0)


# --- costs -----------------------------------------------------------------------------------

def _impact(entry):
    g = (entry.get("signal") or {}).get("entry_live_gates") or {}
    imp, size = g.get("price_impact_pct"), g.get("checked_deploy_sol") or entry.get("size_sol")
    if _finite(imp) and imp >= 0 and _finite(size) and size > 0:
        return imp / size
    return None


def swap_cost_pct(entry, swap_sol, default_impact, venue_fee=VENUE_FEE_PCT):
    """% of the swapped notional lost: journaled price impact scaled to swap_sol + venue fee."""
    per_sol = _impact(entry)
    return (per_sol * swap_sol if per_sol is not None else default_impact) + venue_fee


def median_impact_per_sol(entries):
    vals = [v for v in map(_impact, entries) if v is not None]
    return statistics.median(vals) if vals else 1.0


# --- entries ---------------------------------------------------------------------------------

def load_entries(memories):
    out = []
    for f in glob.glob(os.path.join(memories, "dlmm_entries", "*.json")):
        try:
            with open(f, encoding="utf-8") as fh:
                e = json.load(fh)
        except (OSError, ValueError):
            continue
        if (isinstance(e, dict) and e.get("mode") == "pulse" and not e.get("dry_run")
                and not e.get("recenter_of") and isinstance(e.get("pool"), str)
                and _finite(e.get("deployed_at"))):
            out.append(e)
    return sorted(out, key=lambda e: e["deployed_at"])


def entry_momentum(e):
    """(h1, m5) at entry from the journal (live gates, then the signal), None when unknown."""
    sig = e.get("signal") or {}
    g = sig.get("entry_live_gates") or {}
    h1 = g.get("h1_pct") if _finite(g.get("h1_pct")) else sig.get("h1")
    m5 = g.get("m5_pct")
    return (h1 if _finite(h1) else None), (m5 if _finite(m5) else None)


def momentum_ok(h1, m5):
    """The filtered arm: h1 > 0 and no m5 dump. Unknown h1 cannot prove positive momentum and
    fails; unknown m5 passes (the pipeline's m5 gate is fail-open)."""
    return h1 is not None and h1 > 0 and (m5 is None or m5 >= M5_DUMP_PCT)


def screen_passes(watch_rows, live_entries, dedup_s=SCREEN_DEDUP_S):
    """Pulse screen passes the bot did not enter: one per pool per dedup_s, none within dedup_s
    of a live pulse entry in the same pool."""
    live = {}
    for e in live_entries:
        live.setdefault(e["pool"], []).append(e["deployed_at"])
    out, last = [], {}
    rows = [r for r in watch_rows if r.get("source") == "pipeline_batch_receipt" and r.get("mode") == "pulse"
            and isinstance(r.get("pool"), str) and _finite(r.get("ts"))]
    for r in sorted(rows, key=lambda r: r["ts"]):
        p, t = r["pool"], r["ts"]
        if t - last.get(p, -math.inf) < dedup_s:
            continue
        if any(abs(t - lt) < dedup_s for lt in live.get(p, ())):
            continue
        last[p] = t
        out.append(r)
    return out


# --- paths -----------------------------------------------------------------------------------

def native_paths(path_file, wanted):
    """{pool: sorted (t, bin, step)} for `wanted` {pool: base_mint}."""
    rows = []
    with open(path_file, encoding="utf-8") as f:
        for line in f:
            if '"observed"' not in line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("pool") in wanted:
                rows.append(r)
    return {p: cf.path_from_rows(rows, p, m) for p, m in wanted.items()}


def native_coverage(path, ts, hold_min=HOLD_MIN):
    """Minutes of `path` after an entry at ts (0 when no start sample)."""
    i = _start(path, ts)
    if i is None:
        return 0.0
    j = bisect.bisect_right(path, (ts + hold_min * 60 + cf.END_SLACK_S, math.inf))
    return (path[j - 1][0] - path[i][0]) / 60 if j > i else 0.0


def ohlcv_path(candles, step):
    """5m candles -> (close time, fractional native bin, step). Closes only; wicks are noise."""
    lr = math.log(1 + step / 1e4)
    out = []
    for c in candles:
        try:
            ts, close = int(c["timestamp"]), float(c["close"])
        except (KeyError, TypeError, ValueError):
            continue
        if close > 0 and math.isfinite(close):
            out.append((ts + 300, math.log(close) / lr, step))
    return sorted(set(out))


def ohlcv_momentum(candles, ts):
    """(h1, m5) % from candles closed at or before ts, None when the window is missing."""
    closes = []
    for c in candles:
        try:
            t, close = int(c["timestamp"]) + 300, float(c["close"])
        except (KeyError, TypeError, ValueError):
            continue
        if close > 0 and math.isfinite(close):
            closes.append((t, close))
    before = sorted(x for x in closes if x[0] <= ts)
    if len(before) < 2:
        return None, None
    t1, c1 = before[-1]
    m5 = (c1 / before[-2][1] - 1) * 100 if t1 - before[-2][0] <= 600 else None
    hour = [x for x in before if x[0] <= t1 - 3600]
    h1 = (c1 / hour[-1][1] - 1) * 100 if hour and t1 - hour[-1][0] <= 3900 else None
    return h1, m5


class Datapi:
    """Read-only datapi client with an on-disk cache (outside the profile)."""

    def __init__(self, cache_dir, rpm=30, opener=urllib.request.urlopen, sleep=time.sleep, clock=time.time):
        self.dir = Path(cache_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.gap, self.opener, self.sleep, self.clock = 60.0 / rpm, opener, sleep, clock
        self.next = 0.0
        self.fetched = self.failed = 0

    def _get(self, url):
        for attempt in range(3):
            wait = self.next - self.clock()
            if wait > 0:
                self.sleep(wait)
            self.next = self.clock() + self.gap
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with self.opener(req, timeout=20) as resp:
                    self.fetched += 1
                    return json.loads(resp.read())
            except urllib.error.HTTPError as e:
                if e.code != 429:
                    break
                self.sleep(30 * (attempt + 1))
            except (urllib.error.URLError, TimeoutError, ValueError, OSError):
                self.sleep(5)
        self.failed += 1
        return None

    def _cached(self, name, url):
        f = self.dir / name
        if f.exists():
            try:
                return json.loads(f.read_text())
            except ValueError:
                pass
        data = self._get(url)
        if data is not None:
            f.write_text(json.dumps(data))
        return data

    def candles(self, pool, start, end):
        data = self._cached(f"ohlcv_{pool}_{start}_{end}.json",
                            f"{DATAPI}/{pool}/ohlcv?timeframe=5m&start_time={start}&end_time={end}")
        return data.get("data") if isinstance(data, dict) else None

    def pool(self, pool):
        data = self._cached(f"pool_{pool}.json", f"{DATAPI}/{pool}")
        return data if isinstance(data, dict) else None


def window(ts):
    """One <= 7.5h datapi range: an hour of momentum before the entry, the hold after it."""
    start = int(ts // 300 * 300) - 3900
    return start, start + 3900 + HOLD_MIN * 60 + 900


# --- statistics ------------------------------------------------------------------------------

def cluster_ci(rows, key, n_boot=BOOT, seed=7):
    """95% CI of the per-entry mean, resampling whole pools. None with fewer than two pools."""
    groups = {}
    for r in rows:
        groups.setdefault(r["pool"], []).append(r[key])
    groups = list(groups.values())
    if len(groups) < 2:
        return None
    rng = random.Random(seed)
    means = sorted(statistics.fmean([x for _ in groups for x in rng.choice(groups)]) for _ in range(n_boot))
    return means[int(0.025 * n_boot)], means[int(0.975 * n_boot) - 1]


def summary(rows, key):
    vals = sorted(r[key] for r in rows)
    if not vals:
        return {"n": 0}
    n = len(vals)
    return {"n": n, "total": sum(vals), "mean": statistics.fmean(vals), "median": statistics.median(vals),
            "ci": cluster_ci(rows, key), "top10_mean": statistics.fmean(vals[-max(1, n // 10):]),
            "worst5_mean": statistics.fmean(vals[:max(1, math.ceil(n * 0.05))]),
            "worst": vals[0], "best": vals[-1], "win_rate": sum(v > 0 for v in vals) / n}


def verdict(rows, worst_floor=WORST_FLOOR_SOL):
    """Pre-registered promote bar over rows {pool, two, base} (SOL per 0.5 SOL)."""
    if not rows:
        return "NO DATA", []
    diffs = [dict(pool=r["pool"], d=r["two"] - r["base"]) for r in rows]
    two, base = sum(r["two"] for r in rows), sum(r["base"] for r in rows)
    ci = cluster_ci(diffs, "d")
    worst = min(r["two"] for r in rows)
    checks = [("total > sol_bidask", two > base, f"{two:+.4f} vs {base:+.4f}"),
              ("diff CI lower > 0", bool(ci and ci[0] > 0), f"[{ci[0]:+.5f}, {ci[1]:+.5f}]" if ci else "n/a"),
              (f"worst >= {worst_floor}", worst >= worst_floor, f"{worst:+.4f}")]
    return ("PROMOTE" if all(c[1] for c in checks) else "NO"), checks


# --- driver ----------------------------------------------------------------------------------

def _jsonl(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def run(profile, cache_dir, rpm=30, venue_fee=VENUE_FEE_PCT, with_screen=True, log=print):
    memories = os.path.join(profile, "memories")
    entries = load_entries(memories)
    passes = screen_passes(_jsonl(os.path.join(memories, "dlmm_candidate_watch.jsonl")), entries) if with_screen else []
    fee_rates = cf.pool_fee_rates(_jsonl(os.path.join(memories, "dlmm_closes.jsonl")),
                                  _jsonl(os.path.join(memories, "dlmm_realized.jsonl")))
    swap_sol = SIZE_SOL * TOKEN_SHARE
    default_impact = median_impact_per_sol(entries) * swap_sol

    items = []
    for e in entries:
        h1, m5 = entry_momentum(e)
        items.append({"pop": "live", "pool": e["pool"], "mint": e.get("base_mint"), "ts": e["deployed_at"],
                      "sol_is_x": e.get("sol_is_x") is True,
                      "step": e["bin_step"] if type(e.get("bin_step")) is int and e["bin_step"] > 0 else None,
                      "h1": h1, "m5": m5,
                      "mom_src": "journal", "cost": swap_cost_pct(e, swap_sol, default_impact, venue_fee)})
    for r in passes:
        cand = r.get("candidate") or {}
        items.append({"pop": "screen", "pool": r["pool"], "mint": cand.get("base_mint"), "ts": r["ts"],
                      "sol_is_x": cand.get("sol_is_x") is True, "step": None, "h1": None, "m5": None,
                      "mom_src": "ohlcv", "cost": default_impact + venue_fee})

    natives = native_paths(os.path.join(memories, "dlmm_candidate_price_paths.jsonl"),
                           {it["pool"]: it["mint"] for it in items})
    api = Datapi(cache_dir, rpm=rpm)
    gaps = {"no_bin_step": 0, "no_path": 0, "baseline_none": 0, "two_sided_none": 0}
    results = []
    for n, it in enumerate(items):
        if n and n % 100 == 0:
            log(f"  {n}/{len(items)} (datapi fetched {api.fetched}, failed {api.failed})")
        npath = natives.get(it["pool"]) or []
        if it["step"] is None:
            steps = {s for _, _, s in npath}
            if len(steps) == 1:
                it["step"] = steps.pop()
            else:
                st = (((api.pool(it["pool"]) or {}).get("pool_config")) or {}).get("bin_step")
                it["step"] = st if type(st) is int and st > 0 else None
        if it["step"] is None:
            gaps["no_bin_step"] += 1
            continue
        candles = None
        i0 = _start(npath, it["ts"])
        if (i0 is not None and npath[i0][2] == it["step"]
                and native_coverage(npath, it["ts"]) >= NATIVE_MIN_FRACTION * HOLD_MIN):
            path, src = npath, "native"
        else:
            candles = api.candles(it["pool"], *window(it["ts"]))
            path, src = (ohlcv_path(candles, it["step"]) if candles else []), "ohlcv"
        if it["mom_src"] == "ohlcv":
            if candles is None:
                candles = api.candles(it["pool"], *window(it["ts"]))
            it["h1"], it["m5"] = ohlcv_momentum(candles or [], it["ts"])
        if not path:
            gaps["no_path"] += 1
            continue
        rate = fee_rates.get(it["pool"], cf.FEE_PCT_PER_MIN)
        base = simulate_bidask(path, it["ts"], it["sol_is_x"], rate)
        if base is None:
            gaps["baseline_none"] += 1
            continue
        row = dict(it, src=src, fee_rate=rate, base=base, filtered=momentum_ok(it["h1"], it["m5"]),
                   base240=simulate_bidask(path, it["ts"], it["sol_is_x"], rate, hold_min=HOLD_MIN))
        for w in WIDTHS:
            res = simulate_two_sided(path, it["ts"], w, it["sol_is_x"], rate, TOKEN_SHARE * it["cost"])
            if res is None:
                break
            row[f"two{w}"] = res
        else:
            results.append(row)
            continue
        gaps["two_sided_none"] += 1
    return {"results": results, "gaps": gaps, "items": len(items), "live": len(entries), "screen": len(passes),
            "default_impact_pct": default_impact, "venue_fee_pct": venue_fee, "datapi": (api.fetched, api.failed)}


def sol(row, key, haircut=False):
    """SOL outcome of `key` ('base' or 'two<w>') at SIZE_SOL; haircut charges the entry's swap
    cost again on the token value held at close (the exit swap)."""
    res = row[key]
    pct = res["net_pct"]
    if haircut:
        pct -= row["cost"] * res["token_frac"] * (1 + res["price_pct"] / 100)
    return pct / 100 * SIZE_SOL


SHAPES = [("base", "sol_bidask")] + [(f"two{w}", f"two-sided +-{w}%") for w in WIDTHS]


def tables(results, haircut=False):
    lines = []
    for pop in ("live", "screen", "all"):
        rows = [r for r in results if pop == "all" or r["pop"] == pop]
        if not rows:
            continue
        for arm in ("filtered", "unfiltered"):
            sel = [r for r in rows if r["filtered"]] if arm == "filtered" else rows
            if not sel:
                continue
            lines.append(f"\n### {pop} entries, {arm} (n={len(sel)}, pools={len({r['pool'] for r in sel})})\n")
            lines.append("| shape | n | total SOL | mean | median | pool CI 95% (mean) | top-10% mean | worst-5% mean | worst | win rate |")
            lines.append("|---|---|---|---|---|---|---|---|---|---|")
            for key, name in SHAPES:
                s = summary([dict(pool=r["pool"], v=sol(r, key, haircut)) for r in sel], "v")
                ci = f"[{s['ci'][0]:+.5f}, {s['ci'][1]:+.5f}]" if s.get("ci") else "n/a"
                lines.append(f"| {name} | {s['n']} | {s['total']:+.4f} | {s['mean']:+.5f} | {s['median']:+.5f} | {ci} | "
                             f"{s['top10_mean']:+.5f} | {s['worst5_mean']:+.5f} | {s['worst']:+.4f} | {s['win_rate']:.0%} |")
            lines.append("")
            for w in WIDTHS:
                v, checks = verdict([dict(pool=r["pool"], two=sol(r, f"two{w}", haircut), base=sol(r, "base", haircut))
                                     for r in sel])
                lines.append(f"- +-{w}%: **{v}** — " + "; ".join(
                    f"{c[0]} {'PASS' if c[1] else 'FAIL'} ({c[2]})" for c in checks))
    return lines


def diagnostic(results):
    """sol_bidask held for the same 240 min as the two-sided arm: how much is hold, how much shape."""
    lines = ["\n## Diagnostic (not the promote bar): sol_bidask held 240 min, same entries\n",
             "| entries | n | sol_bidask 30m | sol_bidask 240m | two-sided +-10% | +-20% | +-35% |",
             "|---|---|---|---|---|---|---|"]
    for pop in ("live", "screen", "all"):
        for arm in ("filtered", "unfiltered"):
            sel = [r for r in results if (pop == "all" or r["pop"] == pop) and r.get("base240")
                   and (arm == "unfiltered" or r["filtered"])]
            if not sel:
                continue
            tot = lambda key: sum(sol(r, key) for r in sel)
            lines.append(f"| {pop} {arm} | {len(sel)} | {tot('base'):+.4f} | {tot('base240'):+.4f} | "
                         + " | ".join(f"{tot(f'two{w}'):+.4f}" for w in WIDTHS) + " |")
    lines.append("\nTotals in SOL at 0.5 SOL per entry; entries where the 240 min baseline has no path are left out.")
    return lines


def _count(values):
    c = {}
    for v in values:
        c[v] = c.get(v, 0) + 1
    return dict(sorted(c.items(), key=lambda kv: -kv[1]))


def report(out):
    res = out["results"]
    lines = [f"# Two-sided pulse replay ({time.strftime('%Y-%m-%d', time.gmtime())} UTC)", "",
             f"Candidates: {out['live']} live pulse entries + {out['screen']} screen passes = {out['items']}. "
             f"Modelled: {len(res)} ({sum(r['pop'] == 'live' for r in res)} live, "
             f"{sum(r['pop'] == 'screen' for r in res)} screen). Unmeasured, never read as 0: {out['gaps']}.",
             f"Path source: native {sum(r['src'] == 'native' for r in res)}, datapi OHLCV "
             f"{sum(r['src'] == 'ohlcv' for r in res)}. Datapi requests {out['datapi'][0]}, failed {out['datapi'][1]}.",
             f"Momentum filter (h1 > 0, m5 >= {M5_DUMP_PCT}): {sum(r['filtered'] for r in res)} pass; h1 unknown "
             f"{sum(r['h1'] is None for r in res)}.",
             f"Entry swap: {TOKEN_SHARE:.0%} of {SIZE_SOL} SOL; cost = impact scaled to {SIZE_SOL * TOKEN_SHARE:g} SOL "
             f"(default {out['default_impact_pct']:.2f}%) + venue fee {out['venue_fee_pct']:.1f}%; median "
             + (f"{statistics.median(r['cost'] for r in res):.2f}%" if res else "n/a") + " of the swapped SOL."]
    for w in WIDTHS:
        lines.append(f"Exit reasons +-{w}%: {_count(r[f'two{w}']['reason'] for r in res)}")
    lines.append(f"Baseline exit reasons: {_count(r['base']['reason'] for r in res)}")
    lines.append("\n## Headline: entry swap on two-sided, no exit swap haircut (as the baseline model)")
    lines += tables(res)
    lines.append("\n## Sensitivity: exit swap haircut on the token held at close, both shapes")
    lines += tables(res, haircut=True)
    lines += diagnostic(res)
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", required=True, help="Hermes profile dir (read-only)")
    ap.add_argument("--cache-dir", required=True, help="datapi cache, outside the profile")
    ap.add_argument("--rpm", type=float, default=30, help="datapi requests per minute")
    ap.add_argument("--venue-fee", type=float, default=VENUE_FEE_PCT, help="entry swap venue fee %%")
    ap.add_argument("--no-screen", action="store_true", help="live pulse entries only")
    ap.add_argument("--json-out", help="write per-entry results here")
    a = ap.parse_args(argv)
    if os.path.realpath(a.cache_dir).startswith(os.path.realpath(a.profile) + os.sep):
        ap.error("--cache-dir must be outside the profile")
    out = run(a.profile, a.cache_dir, a.rpm, a.venue_fee, not a.no_screen, log=lambda s: print(s, file=sys.stderr))
    print(report(out))
    if a.json_out:
        with open(a.json_out, "w", encoding="utf-8") as f:
            json.dump(out, f, default=str)


if __name__ == "__main__":
    main()
