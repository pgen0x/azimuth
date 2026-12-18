#!/usr/bin/env python3
"""Pulse entry left-tail study: which ENTRY-TIME features predict the worst outcomes?

Research only. Reads the profile journals, writes nothing there, sends no tx, touches no Redis.
Output is a proposal; any gate change needs operator approval.

Two outcome labels, reported separately:
- realized: live pulse closes joined to dlmm_realized.jsonl through `apply_realized`, with the
  caller's own profile path (never the journal mark). Normalised to 0.5 SOL via realized_pct.
- modelled: per-entry sol_bidask results from `dlmm_two_sided_replay.py --json-out` (live entries
  and screen passes, already 0.5 SOL each). Screen passes carry no entry features beyond OHLCV
  h1/m5, bin_step and the hour, so every other feature is unknown for them.

Pre-registered method (anti-overfit):
- time split: oldest 70% = discovery, newest 30% = holdout, per label;
- univariate buckets first (discovery quintiles for numbers, values for flags); unknown is its
  own bucket, never imputed, and an unknown value never drops an entry;
- a candidate bucket loses on average and holds >= 1.5x the base tail rate;
- at most 3 candidate rules, picked on the REALIZED discovery split only: the two best single
  buckets by SOL saved, then the best OR of two of the top five buckets;
- each rule is evaluated once on both holdouts against the promote bar.

Tail = worst 10% of each split. Dump exits (SL / dump / rug / thin-liquidity / downtrend closes;
the model's `sl`) are reported beside it.
"""
import argparse
import json
import math
import os
import re
import statistics
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dlmm_two_sided_replay as tsr  # noqa: E402

SIZE_SOL = 0.5
DISCOVERY_FRAC = 0.70
TAIL_Q = 0.10
MAX_RULES = 3
TOP_FOR_COMBO = 5
MAX_DROP_SHARE = 0.30          # promote bar 1
MIN_WORST5_GAIN = 0.30         # promote bar 2
MIN_BUCKET_N = 10
MIN_BUCKET_SHARE = 0.05
TAIL_LIFT_MIN = 1.5            # a candidate bucket's tail rate vs the split's base rate
DUMP_RE = re.compile(r"stop-loss|\bSL\b|dump|rug|thin pool|downtrend", re.I)

# Asked for by the task but journaled nowhere at entry time: reported as 0 coverage.
NOT_JOURNALED = ["pool_age", "top10_holder_pct", "volume_5m_usd", "volume_1h_usd",
                 "smart_wallet_count", "kol_wallet_count", "is_pvp"]


def g(d, path):
    for k in path.split("."):
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def _num(v):
    return float(v) if type(v) in (int, float) and math.isfinite(v) else None


def _first(*vals):
    for v in vals:
        n = _num(v)
        if n is not None:
            return n
    return None


def _notes(e):
    notes = g(e, "risk_sizing.adjustment_notes")
    return notes if isinstance(notes, list) else None


def _note_value(e, tag):
    """Score bonus a risk-sizing note gave (e.g. 'smart+10' -> 10.0); 0 when the notes exist
    without that tag, None when there are no notes at all."""
    notes = _notes(e)
    if notes is None:
        return None
    for n in notes:
        m = re.fullmatch(rf"{re.escape(tag)}([+-]\d+(?:\.\d+)?)", str(n))
        if m:
            return float(m.group(1))
    return 0.0


def _note_flag(e, tag):
    notes = _notes(e)
    if notes is None:
        return None
    return any(str(n).startswith(tag) for n in notes)


def _hour(ts):
    return datetime.fromtimestamp(ts, timezone.utc).hour if _num(ts) is not None else None


def _relaxed(e):
    sig = e.get("signal")
    if not isinstance(sig, dict) or "relaxed" not in sig:
        return None
    return bool(sig["relaxed"])


# name -> (kind, getter(e, ts)); kind "num" buckets by quintile, "cat" by value.
FEATURES = {
    "liquidity_usd": ("num", lambda e, ts: _first(g(e, "signal.entry_live_gates.pool_liquidity_usd"),
                                                  g(e, "risk_sizing.liquidity_usd"))),
    "tvl_usd": ("num", lambda e, ts: _num(g(e, "signal.tvl"))),
    "mcap_usd": ("num", lambda e, ts: _num(g(e, "signal.mcap"))),
    "bin_step": ("num", lambda e, ts: _first(g(e, "signal.bin_step"), e.get("bin_step"))),
    "fee_active_tvl_5m": ("num", lambda e, ts: _num(g(e, "signal.fee_active_tvl_ratio"))),
    "live_fee_tvl": ("num", lambda e, ts: _num(g(e, "signal.entry_live_gates.live_fee_tvl_ratio"))),
    "volume_tvl": ("num", lambda e, ts: _num(g(e, "signal.volume_tvl_ratio"))),
    "swap_count": ("num", lambda e, ts: _num(g(e, "signal.swap_count"))),
    "unique_traders": ("num", lambda e, ts: _num(g(e, "signal.unique_traders"))),
    "holders": ("num", lambda e, ts: _num(g(e, "signal.holders"))),
    "bot_pct": ("num", lambda e, ts: _first(g(e, "signal.audit.bot_pct"), g(e, "signal.bot_holders_pct"))),
    "smart_bonus": ("num", lambda e, ts: _note_value(e, "smart")),
    "kol_bonus": ("num", lambda e, ts: _note_value(e, "kol")),
    "h1_pct": ("num", lambda e, ts: _first(g(e, "signal.entry_live_gates.h1_pct"), g(e, "signal.h1"))),
    "h6_pct": ("num", lambda e, ts: _num(g(e, "signal.entry_live_gates.h6_pct"))),
    "h24_pct": ("num", lambda e, ts: _num(g(e, "signal.entry_live_gates.h24_pct"))),
    "m5_pct": ("num", lambda e, ts: _num(g(e, "signal.entry_live_gates.m5_pct"))),
    "conviction": ("num", lambda e, ts: _num(g(e, "signal.score"))),
    "organic_score": ("num", lambda e, ts: _num(g(e, "signal.organic_score"))),
    "volatility": ("num", lambda e, ts: _num(g(e, "signal.volatility"))),
    "price_impact_pct": ("num", lambda e, ts: _num(g(e, "signal.entry_live_gates.price_impact_pct"))),
    "utc_hour": ("num", lambda e, ts: _hour(ts)),
    "reentry_hours": ("num", lambda e, ts: _num(g(e, "signal.reentry.prior_close_h"))),
    "route": ("cat", lambda e, ts: g(e, "risk_sizing.entry_route")),
    "relaxed_any": ("cat", lambda e, ts: _relaxed(e)),
    "h6_waived": ("cat", lambda e, ts: g(e, "signal.downtrend_gate.h6_waived")),
    "h24_waived": ("cat", lambda e, ts: g(e, "signal.downtrend_gate.h24_waived")),
    "below_old_bar": ("cat", lambda e, ts: g(e, "signal.fee_gate.below_old_bar")),
    "note_dev_close": ("cat", lambda e, ts: _note_flag(e, "dev_close")),
    "note_serial_dev": ("cat", lambda e, ts: _note_flag(e, "serial_dev")),
    "note_bundler": ("cat", lambda e, ts: _note_flag(e, "bundler")),
    "note_bots": ("cat", lambda e, ts: _note_flag(e, "bots")),
    "note_mcap_gt5m": ("cat", lambda e, ts: _note_flag(e, "mcap>5M")),
    "note_prior_loss": ("cat", lambda e, ts: _note_flag(e, "prior_")),
}


def features(e, ts):
    out = {}
    for name, (_, get) in FEATURES.items():
        v = get(e, ts)
        out[name] = v if v is not None and v != "" else None
    return out


def _merge(close, entry):
    """Entry file fields win over the copy journaled on the close; signal dicts merge."""
    if not entry:
        return close
    m = {**close, **entry}
    m["signal"] = {**(close.get("signal") or {}), **(entry.get("signal") or {})}
    if not entry.get("risk_sizing") and close.get("risk_sizing"):
        m["risk_sizing"] = close["risk_sizing"]
    return m


def realized_rows(profile, apply_realized):
    """One row per realized live pulse close. `apply_realized` is injected so the join reads the
    caller's profile path. Returns (rows, gaps)."""
    memories = os.path.join(profile, "memories")
    closes = [r for r in tsr._jsonl(os.path.join(memories, "dlmm_closes.jsonl"))
              if r.get("mode") == "pulse" and not r.get("dry_run")]
    gaps = {"closes": len(closes)}
    apply_realized(closes, os.path.join(memories, "dlmm_realized.jsonl"))
    gaps["deduped"] = len(closes)
    entries = {e.get("position"): e for e in tsr.load_entries(memories) if e.get("position")}
    rows, unmeasured, recenter = [], 0, 0
    for c in closes:
        if c.get("recenter_of"):
            recenter += 1
            continue
        pct = _num(c.get("pnl_pct"))
        if c.get("pnl_basis") != "realized" or pct is None or not isinstance(c.get("pool"), str):
            unmeasured += 1
            continue
        e = entries.get(c.get("position"))
        ts = e["deployed_at"] if e else (_num(c.get("ts")) or 0) - 60 * (_num(c.get("age_min")) or 0)
        rows.append({"pool": c["pool"], "ts": ts, "pop": "live", "sol": pct / 100 * SIZE_SOL,
                     "raw_sol": _num(c.get("pnl_sol")), "dump": bool(DUMP_RE.search(c.get("reason") or "")),
                     "has_entry_file": e is not None, "f": features(_merge(c, e), ts)})
    gaps.update(unmeasured=unmeasured, recenter=recenter, rows=len(rows),
                with_entry_file=sum(r["has_entry_file"] for r in rows))
    return sorted(rows, key=lambda r: r["ts"]), gaps


def modelled_rows(replay, profile):
    """sol_bidask per entry from the replay JSON. Live rows get their entry's features
    (joined on pool + deployed_at); screen rows only the OHLCV momentum, bin_step and hour."""
    entries = {(e["pool"], e["deployed_at"]): e for e in tsr.load_entries(os.path.join(profile, "memories"))}
    rows = []
    for r in replay.get("results", []):
        base = r.get("base") or {}
        pct = _num(base.get("net_pct"))
        if pct is None:
            continue
        e = entries.get((r["pool"], r["ts"])) if r.get("pop") == "live" else None
        f = features(e, r["ts"]) if e else {k: None for k in FEATURES}
        for name, key in (("h1_pct", "h1"), ("m5_pct", "m5"), ("bin_step", "step")):
            if f[name] is None:
                f[name] = _num(r.get(key))
        f["utc_hour"] = _hour(r["ts"])
        rows.append({"pool": r["pool"], "ts": r["ts"], "pop": r.get("pop"), "sol": pct / 100 * SIZE_SOL,
                     "raw_sol": None, "dump": base.get("reason") == "sl", "has_entry_file": e is not None,
                     "f": f})
    return sorted(rows, key=lambda r: r["ts"])


def split(rows, frac=DISCOVERY_FRAC):
    rows = sorted(rows, key=lambda r: r["ts"])
    cut = int(round(len(rows) * frac))
    return rows[:cut], rows[cut:]


def tail_flags(rows, q=TAIL_Q):
    """Mark the worst q of `rows` as tail (in place)."""
    k = max(1, math.ceil(len(rows) * q)) if rows else 0
    tail = set(sorted(range(len(rows)), key=lambda i: rows[i]["sol"])[:k])
    for i, r in enumerate(rows):
        r["tail"] = i in tail
    return rows


def quintile_edges(values):
    vals = sorted(v for v in values if v is not None)
    if len(vals) < 5:
        return None
    return [vals[min(len(vals) - 1, int(len(vals) * q))] for q in (0.2, 0.4, 0.6, 0.8)]


def cluster_ci(rows, key="sol"):
    return tsr.cluster_ci(rows, key) if rows else None


def stats(rows):
    if not rows:
        return {"n": 0, "pools": 0, "mean": None, "total": 0.0, "tail_rate": None, "dump_rate": None, "ci": None}
    return {"n": len(rows), "pools": len({r["pool"] for r in rows}), "mean": statistics.fmean(r["sol"] for r in rows),
            "total": sum(r["sol"] for r in rows), "tail_rate": sum(r["tail"] for r in rows) / len(rows),
            "dump_rate": sum(r["dump"] for r in rows) / len(rows), "ci": cluster_ci(rows)}


def _range_pred(name, lo, hi):
    def pred(f):
        v = f.get(name)
        return v is not None and lo < v <= hi
    return pred


def _range_label(name, lo, hi):
    if lo == -math.inf:
        return f"{name} <= {hi:.6g}"
    if hi == math.inf:
        return f"{name} > {lo:.6g}"
    return f"{lo:.6g} < {name} <= {hi:.6g}"


def _eq_pred(name, v):
    return lambda f: f.get(name) == v


def buckets(rows, name):
    """[(label, predicate, rows)] for one feature; predicate is None for the unknown bucket.
    Numeric quintile edges come from these rows (the discovery split)."""
    kind = FEATURES[name][0]
    known = [r for r in rows if r["f"].get(name) is not None]
    out = []
    if kind == "num":
        edges = quintile_edges(r["f"][name] for r in known)
        if edges:
            bounds = [-math.inf] + sorted(set(edges)) + [math.inf]
            for lo, hi in zip(bounds, bounds[1:]):
                pred = _range_pred(name, lo, hi)
                out.append((_range_label(name, lo, hi), pred, [r for r in known if pred(r["f"])]))
    else:
        for v in sorted({r["f"][name] for r in known}, key=str):
            pred = _eq_pred(name, v)
            out.append((f"{name} = {v}", pred, [r for r in known if pred(r["f"])]))
    out.append((f"{name} unknown", None, [r for r in rows if r["f"].get(name) is None]))
    return out


def univariate(rows):
    """{feature: [(label, stats)]} over one split."""
    return {name: [(label, stats(b)) for label, _, b in buckets(rows, name)] for name in FEATURES}


def _eligible(s, n, base_tail):
    """A drop candidate must be big enough, <= 30% of the split, lose on average and hold the
    tail at >= TAIL_LIFT_MIN x the base rate. (A CI-negative mean was the first criterion; no
    realized discovery bucket met it, so significance is left to the holdout bar.)"""
    return (s["n"] >= max(MIN_BUCKET_N, MIN_BUCKET_SHARE * n) and s["n"] <= MAX_DROP_SHARE * n
            and s["mean"] < 0 and s["tail_rate"] >= TAIL_LIFT_MIN * base_tail)


def candidate_buckets(disc):
    """Edge buckets (lowest/highest numeric bucket, each known flag value) eligible as a drop
    rule (see _eligible), sorted by SOL saved."""
    n = len(disc)
    base_tail = sum(r["tail"] for r in disc) / n if n else 0.0
    out = []
    for name, (kind, _) in FEATURES.items():
        known = [b for b in buckets(disc, name) if b[1] is not None]
        edge = ([known[0], known[-1]] if len(known) >= 2 else known) if kind == "num" else known
        for label, pred, rows in edge:
            s = stats(rows)
            if _eligible(s, n, base_tail):
                out.append({"name": label, "features": [name], "preds": [pred], "saved": -s["total"]})
    return sorted(out, key=lambda c: -c["saved"])


def drops(rule, f):
    return any(p(f) for p in rule["preds"])


def pick_rules(disc, max_rules=MAX_RULES):
    """Rules 1-2: the two best single buckets on distinct features. Rule 3: the best OR of two of
    the top five buckets (distinct features) that is still eligible as a whole."""
    cands = candidate_buckets(disc)
    rules, used = [], set()
    for c in cands:
        if len(rules) == min(2, max_rules):
            break
        if c["features"][0] not in used:
            rules.append(c)
            used.add(c["features"][0])
    best = None
    base_tail = sum(r["tail"] for r in disc) / len(disc) if disc else 0.0
    top = cands[:TOP_FOR_COMBO]
    for i in range(len(top)):
        for j in range(i + 1, len(top)):
            a, b = top[i], top[j]
            if a["features"][0] == b["features"][0]:
                continue
            combo = {"name": f"{a['name']} OR {b['name']}", "features": a["features"] + b["features"],
                     "preds": a["preds"] + b["preds"]}
            s = stats([r for r in disc if drops(combo, r["f"])])
            if not s["n"] or not _eligible(s, len(disc), base_tail):
                continue
            combo["saved"] = -s["total"]
            if best is None or combo["saved"] > best["saved"]:
                best = combo
    if best and len(rules) < max_rules:
        rules.append(best)
    return rules


def worst5(vals):
    vals = sorted(vals)
    return statistics.fmean(vals[:max(1, math.ceil(len(vals) * 0.05))]) if vals else None


def evaluate(rule, rows):
    """Holdout metrics for one rule; an unknown feature value keeps the entry."""
    dropped = [r for r in rows if drops(rule, r["f"])]
    kept = [r for r in rows if not drops(rule, r["f"])]
    gain = [{"pool": r["pool"], "gain": -r["sol"] if drops(rule, r["f"]) else 0.0} for r in rows]
    w_before, w_after = worst5([r["sol"] for r in rows]), worst5([r["sol"] for r in kept])
    feats = set(rule["features"])
    m = {"n": len(rows), "known": sum(all(r["f"].get(k) is not None for k in feats) for r in rows),
         "dropped_n": len(dropped), "dropped_share": len(dropped) / len(rows) if rows else None,
         "tail_n": sum(r["tail"] for r in rows), "tail_caught": sum(r["tail"] for r in dropped),
         "dump_n": sum(r["dump"] for r in rows), "dump_caught": sum(r["dump"] for r in dropped),
         "total_all": sum(r["sol"] for r in rows), "total_kept": sum(r["sol"] for r in kept),
         "total_dropped": sum(r["sol"] for r in dropped),
         "mean_kept": statistics.fmean(r["sol"] for r in kept) if kept else None,
         "mean_dropped": statistics.fmean(r["sol"] for r in dropped) if dropped else None,
         "dropped_ci": cluster_ci(dropped), "worst5_before": w_before, "worst5_after": w_after,
         "diff_ci": tsr.cluster_ci(gain, "gain") if rows else None}
    ok = w_before is not None and w_after is not None and w_before < 0
    m["worst5_gain"] = (w_after - w_before) / abs(w_before) if ok else None
    return m


def bar(m):
    """(passed, [failures]) for the pre-registered promote bar."""
    if not m["dropped_n"]:
        return False, ["drops nothing on this holdout"]
    fails = []
    if m["dropped_share"] > MAX_DROP_SHARE:
        fails.append(f"drops {m['dropped_share']:.0%} > {MAX_DROP_SHARE:.0%}")
    if m["worst5_gain"] is None or m["worst5_gain"] < MIN_WORST5_GAIN:
        got = "n/a" if m["worst5_gain"] is None else f"{m['worst5_gain']:+.0%}"
        fails.append(f"worst-5% improves {got} < {MIN_WORST5_GAIN:.0%}")
    if m["total_kept"] < m["total_all"]:
        fails.append("kept total < all total (gate costs net SOL)")
    if not m["dropped_ci"] or m["dropped_ci"][1] >= 0:
        got = "n/a" if not m["dropped_ci"] else f"{m['dropped_ci'][1]:+.5f}"
        fails.append(f"dropped-mean CI upper {got} not < 0")
    return not fails, fails


def verdict(real_m, mod_m):
    """PROMOTE only when the bar holds on BOTH labels. A label where the rule drops nothing, or
    opposite signs of the dropped mean, is INCONCLUSIVE; anything else FAIL."""
    if not real_m["dropped_n"] or not mod_m["dropped_n"]:
        return "INCONCLUSIVE", "rule drops nothing on one label's holdout"
    if (real_m["mean_dropped"] < 0) != (mod_m["mean_dropped"] < 0):
        return "INCONCLUSIVE", "realized and modelled disagree in sign on the dropped entries"
    rp, rf = bar(real_m)
    mp, mf = bar(mod_m)
    if rp and mp:
        return "PROMOTE (proposal)", "bar holds on both labels"
    why = []
    if not rp:
        why.append("realized: " + "; ".join(rf))
    if not mp:
        why.append("modelled: " + "; ".join(mf))
    return "FAIL", " | ".join(why)


def study(real, model):
    """Run the pre-registered study end to end."""
    r_disc, r_hold = split(real)
    m_disc, m_hold = split(model)
    for part in (r_disc, r_hold, m_disc, m_hold):
        tail_flags(part)
    rules = pick_rules(r_disc)
    results = []
    for rule in rules:
        rm, mm = evaluate(rule, r_hold), evaluate(rule, m_hold)
        ml = evaluate(rule, [r for r in m_hold if r.get("pop") == "live"])
        v, why = verdict(rm, mm)
        results.append({"rule": rule, "realized": rm, "modelled": mm, "modelled_live": ml,
                        "verdict": v, "why": why})
    return {"r_disc": r_disc, "r_hold": r_hold, "m_disc": m_disc, "m_hold": m_hold,
            "rules": rules, "results": results}


# ---------------------------------------------------------------- report

def _f(v, p=5):
    return "n/a" if v is None else f"{v:+.{p}f}"


def _ci(ci):
    return "n/a" if not ci else f"[{ci[0]:+.5f}, {ci[1]:+.5f}]"


def _pct(v):
    return "n/a" if v is None else f"{v:.0%}"


def _span(rows):
    if not rows:
        return "empty"
    day = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")  # noqa: E731
    return f"{day(rows[0]['ts'])}..{day(rows[-1]['ts'])}"


def coverage_table(pops):
    lines = ["| feature | " + " | ".join(f"{k} known" for k in pops) + " |", "|---|" + "---|" * len(pops)]
    for name in FEATURES:
        cells = []
        for rows in pops.values():
            k = sum(r["f"].get(name) is not None for r in rows)
            cells.append(f"{k}/{len(rows)} ({k / len(rows):.0%})" if rows else "0/0")
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    for name in NOT_JOURNALED:
        lines.append(f"| {name} | " + " | ".join(f"0/{len(r)} (not journaled)" for r in pops.values()) + " |")
    return lines


def univariate_table(disc, label):
    base = sum(r["tail"] for r in disc) / max(1, len(disc))
    lines = [f"### Univariate, {label} discovery (n={len(disc)}, base tail rate {base:.0%})",
             "| bucket | n | pools | tail rate | dump rate | mean SOL | total SOL | pool CI 95% |",
             "|---|---|---|---|---|---|---|---|"]
    for rows in univariate(disc).values():
        for blabel, s in rows:
            if s["n"]:
                lines.append(f"| {blabel} | {s['n']} | {s['pools']} | {_pct(s['tail_rate'])} "
                             f"| {_pct(s['dump_rate'])} | {_f(s['mean'])} | {_f(s['total'], 4)} | {_ci(s['ci'])} |")
    return lines


def eval_table(evals):
    lines = ["| label | n | rule features known | dropped | tail caught | dump caught | mean kept "
             "| mean dropped | dropped CI | total all | total kept | worst-5% before -> after | diff CI |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for label, m in evals.items():
        gain = "n/a" if m["worst5_gain"] is None else f"{m['worst5_gain']:+.0%}"
        lines.append(
            f"| {label} | {m['n']} | {m['known']} | {m['dropped_n']} ({_pct(m['dropped_share'])}) "
            f"| {m['tail_caught']}/{m['tail_n']} | {m['dump_caught']}/{m['dump_n']} | {_f(m['mean_kept'])} "
            f"| {_f(m['mean_dropped'])} | {_ci(m['dropped_ci'])} | {_f(m['total_all'], 4)} "
            f"| {_f(m['total_kept'], 4)} | {_f(m['worst5_before'])} -> {_f(m['worst5_after'])} ({gain}) "
            f"| {_ci(m['diff_ci'])} |")
    return lines


def report(s, gaps, replay_gaps):
    live = lambda rows: [r for r in rows if r.get("pop") == "live"]  # noqa: E731
    screen = lambda rows: [r for r in rows if r.get("pop") == "screen"]  # noqa: E731
    lines = ["# Pulse entry left-tail study", "",
             f"Realized closes: {gaps}. Replay gaps (unmeasured, excluded): {replay_gaps}.",
             f"Realized split: discovery {len(s['r_disc'])} ({_span(s['r_disc'])}), "
             f"holdout {len(s['r_hold'])} ({_span(s['r_hold'])}).",
             f"Modelled split: discovery {len(s['m_disc'])} ({_span(s['m_disc'])}), "
             f"holdout {len(s['m_hold'])} ({_span(s['m_hold'])}), of which live {len(live(s['m_hold']))}.",
             "", "## Feature coverage (unknown is its own bucket, never 0)", ""]
    allm = s["m_disc"] + s["m_hold"]
    lines += coverage_table({"realized": s["r_disc"] + s["r_hold"], "modelled live": live(allm),
                             "modelled screen": screen(allm)})
    lines += ["", "## Verdict per rule (picked on realized discovery, judged once on both holdouts)", ""]
    if not s["results"]:
        lines.append("No bucket met the candidate criteria on discovery: no rule to test.")
    for i, res in enumerate(s["results"], 1):
        lines += [f"### Rule {i}: drop if {res['rule']['name']}",
                  f"Discovery SOL saved: {res['rule']['saved']:+.4f}. **{res['verdict']}**: {res['why']}", ""]
        lines += eval_table({"realized holdout": res["realized"], "modelled holdout": res["modelled"],
                             "modelled holdout, live only": res["modelled_live"]})
        lines.append("")
    lines += [""] + univariate_table(s["r_disc"], "realized")
    lines += [""] + univariate_table(s["m_disc"], "modelled")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", required=True, help="Hermes profile dir (read-only)")
    ap.add_argument("--replay-json", required=True, help="dlmm_two_sided_replay.py --json-out file")
    a = ap.parse_args(argv)
    import dlmm_realized
    real, gaps = realized_rows(a.profile, dlmm_realized.apply_realized)
    with open(a.replay_json, encoding="utf-8") as f:
        replay = json.load(f)
    model = modelled_rows(replay, a.profile)
    print(report(study(real, model), gaps, replay.get("gaps")))


if __name__ == "__main__":
    main()
