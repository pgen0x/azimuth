#!/usr/bin/env python3
"""One-shot evaluation of the pre-registered pulse momentum band gate (research only).

Rule under test (locked 2026-12-18): admit a pulse entry only if h1 in (-4, +11] AND
m5 in (-4, +4]. An entry with unknown h1 or m5 is never dropped (fail-open) and is
counted separately.

Realized label: pulse closes in [--start, --cutoff] (close `ts`), joined through
`apply_realized` with the caller's profile path, normalised to 0.5 SOL; h1/m5 from the
journaled entry live gates. Modelled label: sol_bidask replay (dlmm_two_sided_replay
base arm) of live entries and pulse screen passes from --model-start to --cutoff.

Promote bar (ALL):
  1. drops <= 35% of entries;
  2. total SOL of kept >= total of all;
  3. worst-5% mean of kept improves >= 25% vs all;
  4. dropped-set mean CI upper < 0 (pool-clustered bootstrap, 2000);
  5. the modelled holdout agrees in sign on (2) and (3).
Diagnostics (exit profile, ticket size) never enter the verdict.

Reads the profile journals only; the datapi cache lives outside the profile. No tx, no
Redis, no env change.
"""
import argparse
import json
import math
import os
import statistics
from datetime import datetime, timezone

import dlmm_two_sided_replay as tsr
from dlmm_entry_tail_study import _merge, _num, g

SIZE_SOL = 0.5
H1_BAND = (-4.0, 11.0)   # (lo, hi]
M5_BAND = (-4.0, 4.0)    # (lo, hi]
MAX_DROP_SHARE = 0.35
MIN_WORST5_GAIN = 0.25
START = "2026-12-04T00:00:00Z"
MODEL_START = "2026-11-23T00:00:00Z"


def iso_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()


def in_band(h1, m5):
    """True inside the band, False outside, None when h1 or m5 is unknown (kept)."""
    if h1 is None or m5 is None:
        return None
    return H1_BAND[0] < h1 <= H1_BAND[1] and M5_BAND[0] < m5 <= M5_BAND[1]


def dropped(row):
    return in_band(row["h1"], row["m5"]) is False


# --- labels ------------------------------------------------------------------------------

def realized_rows(profile, apply_realized, start, cutoff):
    """(rows, gaps) for realized pulse closes with start <= close ts <= cutoff."""
    memories = os.path.join(profile, "memories")
    closes = [r for r in tsr._jsonl(os.path.join(memories, "dlmm_closes.jsonl"))
              if r.get("mode") == "pulse" and not r.get("dry_run")]
    apply_realized(closes, os.path.join(memories, "dlmm_realized.jsonl"))
    entries = {e.get("position"): e for e in tsr.load_entries(memories) if e.get("position")}
    gaps = {"in_window": 0, "after_cutoff": 0, "recenter": 0, "unmeasured": 0}
    rows = []
    for c in closes:
        ts = _num(c.get("ts"))
        if ts is None or ts < start:
            continue
        if ts > cutoff:
            gaps["after_cutoff"] += 1
            continue
        gaps["in_window"] += 1
        if c.get("recenter_of"):
            gaps["recenter"] += 1
            continue
        pct = _num(c.get("pnl_pct"))
        if c.get("pnl_basis") != "realized" or pct is None or not isinstance(c.get("pool"), str):
            gaps["unmeasured"] += 1
            continue
        m = _merge(c, entries.get(c.get("position")))
        rows.append({"pool": c["pool"], "ts": ts, "sol": pct / 100 * SIZE_SOL,
                     "h1": _num(g(m, "signal.entry_live_gates.h1_pct")),
                     "m5": _num(g(m, "signal.entry_live_gates.m5_pct")),
                     "exit_profile": c.get("exit_profile") or m.get("exit_profile") or "legacy",
                     "size_sol": _num(c.get("size_sol"))})
    gaps["rows"] = len(rows)
    return sorted(rows, key=lambda r: r["ts"]), gaps


def modelled_items(profile, start, cutoff):
    """Replay items (live entries + screen passes) with start <= entry ts <= cutoff."""
    memories = os.path.join(profile, "memories")
    entries = tsr.load_entries(memories)
    passes = tsr.screen_passes(tsr._jsonl(os.path.join(memories, "dlmm_candidate_watch.jsonl")), entries)
    items = []
    for e in entries:
        if start <= e["deployed_at"] <= cutoff:
            h1, m5 = tsr.entry_momentum(e)
            items.append({"pop": "live", "pool": e["pool"], "mint": e.get("base_mint"), "ts": e["deployed_at"],
                          "sol_is_x": e.get("sol_is_x") is True,
                          "step": e["bin_step"] if type(e.get("bin_step")) is int and e["bin_step"] > 0 else None,
                          "h1": h1, "m5": m5, "mom_src": "journal"})
    for r in passes:
        if start <= r["ts"] <= cutoff:
            cand = r.get("candidate") or {}
            items.append({"pop": "screen", "pool": r["pool"], "mint": cand.get("base_mint"), "ts": r["ts"],
                          "sol_is_x": cand.get("sol_is_x") is True, "step": None, "h1": None, "m5": None,
                          "mom_src": "ohlcv"})
    return items


def modelled_rows(profile, items, api, log=print):
    """sol_bidask outcome per item (the replay's base arm). Returns (rows, gaps)."""
    memories = os.path.join(profile, "memories")
    fee_rates = tsr.cf.pool_fee_rates(tsr._jsonl(os.path.join(memories, "dlmm_closes.jsonl")),
                                      tsr._jsonl(os.path.join(memories, "dlmm_realized.jsonl")))
    natives = tsr.native_paths(os.path.join(memories, "dlmm_candidate_price_paths.jsonl"),
                               {it["pool"]: it["mint"] for it in items})
    gaps = {"items": len(items), "no_bin_step": 0, "no_path": 0, "baseline_none": 0}
    rows = []
    for n, it in enumerate(items):
        if n and n % 100 == 0:
            log(f"  {n}/{len(items)} (datapi fetched {api.fetched}, failed {api.failed})")
        npath = natives.get(it["pool"]) or []
        step = it["step"]
        if step is None:
            steps = {s for _, _, s in npath}
            if len(steps) == 1:
                step = steps.pop()
            else:
                st = (((api.pool(it["pool"]) or {}).get("pool_config")) or {}).get("bin_step")
                step = st if type(st) is int and st > 0 else None
        if step is None:
            gaps["no_bin_step"] += 1
            continue
        candles = None
        i0 = tsr._start(npath, it["ts"])
        if (i0 is not None and npath[i0][2] == step
                and tsr.native_coverage(npath, it["ts"]) >= tsr.NATIVE_MIN_FRACTION * tsr.HOLD_MIN):
            path = npath
        else:
            candles = api.candles(it["pool"], *tsr.window(it["ts"]))
            path = tsr.ohlcv_path(candles, step) if candles else []
        h1, m5 = it["h1"], it["m5"]
        if it["mom_src"] == "ohlcv":
            if candles is None:
                candles = api.candles(it["pool"], *tsr.window(it["ts"]))
            h1, m5 = tsr.ohlcv_momentum(candles or [], it["ts"])
        if not path:
            gaps["no_path"] += 1
            continue
        base = tsr.simulate_bidask(path, it["ts"], it["sol_is_x"], fee_rates.get(it["pool"], tsr.cf.FEE_PCT_PER_MIN))
        pct = _num((base or {}).get("net_pct"))
        if pct is None:
            gaps["baseline_none"] += 1
            continue
        rows.append({"pool": it["pool"], "ts": it["ts"], "pop": it["pop"], "sol": pct / 100 * SIZE_SOL,
                     "h1": _num(h1), "m5": _num(m5)})
    gaps["rows"] = len(rows)
    return sorted(rows, key=lambda r: r["ts"]), gaps


# --- metrics -----------------------------------------------------------------------------

def worst5(vals):
    vals = sorted(vals)
    return statistics.fmean(vals[:max(1, math.ceil(len(vals) * 0.05))]) if vals else None


def evaluate(rows):
    drop = [r for r in rows if dropped(r)]
    kept = [r for r in rows if not dropped(r)]
    w_all, w_kept = worst5([r["sol"] for r in rows]), worst5([r["sol"] for r in kept])
    m = {"n": len(rows), "pools": len({r["pool"] for r in rows}),
         "unknown_h1": sum(r["h1"] is None for r in rows), "unknown_m5": sum(r["m5"] is None for r in rows),
         "unknown_kept": sum(in_band(r["h1"], r["m5"]) is None for r in rows),
         "dropped_n": len(drop), "dropped_share": len(drop) / len(rows) if rows else None,
         "drop_h1_only": sum(not (H1_BAND[0] < r["h1"] <= H1_BAND[1]) and M5_BAND[0] < r["m5"] <= M5_BAND[1]
                             for r in drop),
         "drop_m5_only": sum(H1_BAND[0] < r["h1"] <= H1_BAND[1] and not (M5_BAND[0] < r["m5"] <= M5_BAND[1])
                             for r in drop),
         "total_all": sum(r["sol"] for r in rows), "total_kept": sum(r["sol"] for r in kept),
         "total_dropped": sum(r["sol"] for r in drop),
         "mean_dropped": statistics.fmean(r["sol"] for r in drop) if drop else None,
         "mean_kept": statistics.fmean(r["sol"] for r in kept) if kept else None,
         "dropped_ci": tsr.cluster_ci(drop, "sol") if drop else None,
         "worst5_all": w_all, "worst5_kept": w_kept}
    m["delta_total"] = m["total_kept"] - m["total_all"]
    ok = w_all is not None and w_kept is not None and w_all < 0
    m["worst5_gain"] = (w_kept - w_all) / abs(w_all) if ok else None
    return m


def _sign(x, zero_positive=False):
    if x is None:
        return None
    if x > 0 or (zero_positive and x == 0):
        return 1
    return -1 if x < 0 else 0


def bars(real, model):
    """[(name, passed, detail)] for the five pre-registered bars."""
    ci = real["dropped_ci"]
    out = [
        ("1 drops <= 35%", real["dropped_share"] is not None and real["dropped_n"] > 0
         and real["dropped_share"] <= MAX_DROP_SHARE,
         f"{real['dropped_n']}/{real['n']} = {real['dropped_share']:.1%}" if real["n"] else "n/a"),
        ("2 kept total >= all total", real["total_kept"] >= real["total_all"],
         f"kept {real['total_kept']:+.4f} vs all {real['total_all']:+.4f} (delta {real['delta_total']:+.4f})"),
        ("3 worst-5% improves >= 25%", real["worst5_gain"] is not None and real["worst5_gain"] >= MIN_WORST5_GAIN,
         "n/a" if real["worst5_gain"] is None else
         f"{real['worst5_all']:+.5f} -> {real['worst5_kept']:+.5f} ({real['worst5_gain']:+.1%})"),
        ("4 dropped mean CI upper < 0", bool(ci) and ci[1] < 0,
         "n/a" if not ci else f"mean {real['mean_dropped']:+.5f}, CI [{ci[0]:+.5f}, {ci[1]:+.5f}]"),
    ]
    agree2 = _sign(model["delta_total"], True) == _sign(real["delta_total"], True)
    agree3 = (model["worst5_gain"] is not None and real["worst5_gain"] is not None
              and _sign(model["worst5_gain"]) == _sign(real["worst5_gain"]))
    g_m = "n/a" if model["worst5_gain"] is None else f"{model['worst5_gain']:+.1%}"
    out.append(("5 modelled agrees on (2) and (3)", agree2 and agree3,
                f"modelled delta {model['delta_total']:+.4f} ({'agrees' if agree2 else 'disagrees'}), "
                f"worst-5% {g_m} ({'agrees' if agree3 else 'disagrees'})"))
    return out


def verdict(bar_list):
    return "PROMOTE (propose to operator)" if all(p for _, p, _ in bar_list) else "FAIL"


def tertiles(values):
    vals = sorted(v for v in values if v is not None)
    if len(vals) < 3:
        return None
    return vals[len(vals) // 3], vals[2 * len(vals) // 3]


def diagnostics(rows):
    """Per-subgroup metrics; never part of the verdict."""
    out = {}
    for prof in sorted({r["exit_profile"] for r in rows}):
        sub = [r for r in rows if r["exit_profile"] == prof]
        out[f"exit_profile={prof}"] = evaluate(sub)
    edges = tertiles([r["size_sol"] for r in rows])
    if edges:
        lo, hi = edges
        for name, pred in ((f"size<{lo:g}", lambda s: s < lo), (f"{lo:g}<=size<{hi:g}", lambda s: lo <= s < hi),
                           (f"size>={hi:g}", lambda s: s >= hi)):
            sub = [r for r in rows if r["size_sol"] is not None and pred(r["size_sol"])]
            if sub:
                out[name] = evaluate(sub)
    unk = [r for r in rows if r["size_sol"] is None]
    if unk:
        out["size=unknown"] = evaluate(unk)
    return out


# --- report ------------------------------------------------------------------------------

def _f(v, p=5):
    return "n/a" if v is None else f"{v:+.{p}f}"


def report(real, model, rgaps, mgaps, diags, cutoff_iso):
    b = bars(real, model)
    lines = [f"Cutoff {cutoff_iso}. Verdict: **{verdict(b)}**", "",
             "| bar | pass | numbers |", "|---|---|---|"]
    lines += [f"| {n} | {'PASS' if p else 'FAIL'} | {d} |" for n, p, d in b]
    lines += ["", "| label | n | pools | unknown h1 | unknown m5 | kept-unknown | dropped | h1-only | m5-only "
              "| total all | total kept | mean dropped | worst5 all | worst5 kept |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, m in (("realized", real), ("modelled", model)):
        lines.append(f"| {name} | {m['n']} | {m['pools']} | {m['unknown_h1']} | {m['unknown_m5']} | "
                     f"{m['unknown_kept']} | {m['dropped_n']} | {m['drop_h1_only']} | {m['drop_m5_only']} | "
                     f"{_f(m['total_all'], 4)} | {_f(m['total_kept'], 4)} | {_f(m['mean_dropped'])} | "
                     f"{_f(m['worst5_all'])} | {_f(m['worst5_kept'])} |")
    lines += ["", f"Realized gaps: {json.dumps(rgaps)}", f"Modelled gaps: {json.dumps(mgaps)}", "",
              "Diagnostics (realized; NOT part of the verdict):", "",
              "| subgroup | n | dropped | total all | total kept | mean dropped | dropped CI | worst5 gain |",
              "|---|---|---|---|---|---|---|---|"]
    for name, m in diags.items():
        ci = m["dropped_ci"]
        lines.append(f"| {name} | {m['n']} | {m['dropped_n']} | {_f(m['total_all'], 4)} | {_f(m['total_kept'], 4)} | "
                     f"{_f(m['mean_dropped'])} | {'n/a' if not ci else f'[{ci[0]:+.5f}, {ci[1]:+.5f}]'} | "
                     f"{'n/a' if m['worst5_gain'] is None else format(m['worst5_gain'], '+.1%')} |")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", required=True, help="Hermes profile dir (read-only)")
    ap.add_argument("--cutoff", required=True, help="frozen ISO-8601 UTC cutoff for close/entry times")
    ap.add_argument("--cache-dir", default=os.path.expanduser("~/.cache/azimuth-replay"),
                    help="datapi cache, outside the profile")
    ap.add_argument("--rpm", type=float, default=30, help="datapi requests per minute")
    ap.add_argument("--start", default=START)
    ap.add_argument("--model-start", default=MODEL_START)
    ap.add_argument("--json-out", help="write metrics here")
    a = ap.parse_args(argv)
    cutoff = iso_ts(a.cutoff)
    import dlmm_realized
    real_rows, rgaps = realized_rows(a.profile, dlmm_realized.apply_realized, iso_ts(a.start), cutoff)
    items = modelled_items(a.profile, iso_ts(a.model_start), cutoff)
    model_rows, mgaps = modelled_rows(a.profile, items, tsr.Datapi(a.cache_dir, rpm=a.rpm))
    real, model = evaluate(real_rows), evaluate(model_rows)
    diags = diagnostics(real_rows)
    print(report(real, model, rgaps, mgaps, diags, a.cutoff))
    if a.json_out:
        with open(a.json_out, "w", encoding="utf-8") as f:
            json.dump({"cutoff": a.cutoff, "realized": real, "modelled": model, "realized_gaps": rgaps,
                       "modelled_gaps": mgaps, "diagnostics": diags,
                       "bars": [list(x) for x in bars(real, model)]}, f, indent=1)


if __name__ == "__main__":
    main()
