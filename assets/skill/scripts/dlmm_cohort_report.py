#!/usr/bin/env python3
"""Pool-clustered cohort report + kill rule for a loosened entry gate.

A loosened gate tags the entries it admits that the old rule would have
refused (a field under the entry `signal`). The monitor copies `signal` onto
the close row, and a re-center child inherits its root entry's tag through
`root_chain_id`. This splits pulse closes into that cohort and every other
pulse close, and judges the cohort:

  REVERT  any single cohort close < -0.03 SOL, or, after >= 15 realized
          closes, mean per close < 0 AND its pool-clustered CI upper bound < 0
  WAIT    fewer than 15 realized closes
  KEEP    otherwise

Used by `dlmm_stats.py --two-neg` (dlmm_two_neg_report.py), `--h24`,
`--h6` (which adds a tail test), `--reentry`, `--liq-up`, `--relaxed` (which adds a tail test) and `--exit-profile p1`
(which judges an exit profile against 30 days of legacy pulse closes, with a tail test). Unmeasured closes are counted, never read as 0.
`--thin-liq` judges a refusal instead (no closes): see thin_liq_report.
"""
import json
import os

from dlmm_bot_band import _rows, since_ts, summarize

KILL_MIN_CLOSES = 15
KILL_SINGLE_LOSS_SOL = -0.03
OTHER = "other"


def signal_field(rec, key):
    signal = rec.get("signal")
    return signal.get(key) if isinstance(signal, dict) else None


def tag_cohorts(closes, predicate, label):
    """Attach `_cohort` to each close: `label` if it or its root entry matches."""
    roots = {rec["position"] for rec in closes if rec.get("position") and predicate(rec)}
    for rec in closes:
        rec["_cohort"] = label if predicate(rec) or rec.get("root_chain_id") in roots else OTHER
    return closes


def kill_verdict(s):
    if s["worst_sol"] is not None and s["worst_sol"] < KILL_SINGLE_LOSS_SOL:
        return "REVERT", f"a single close lost {s['worst_sol']:+.4f} SOL (< {KILL_SINGLE_LOSS_SOL})"
    if s["realized_n"] < KILL_MIN_CLOSES:
        return "WAIT", f"{s['realized_n']} realized closes, rule needs {KILL_MIN_CLOSES}"
    if s["mean_sol"] < 0 and s["ci"] and s["ci"][1] < 0:
        return "REVERT", (f"mean per close {s['mean_sol']:+.5f} < 0 and CI upper bound "
                          f"{s['ci'][1]:+.5f} < 0")
    return "KEEP", "no revert condition met"


def cohort_report(profile_dir, since, apply_realized, predicate, label, title, revert_hint):
    """Text report for one cohort. `apply_realized` is injected by the caller so
    the realized join reads the caller's own profile path."""
    memories = os.path.join(profile_dir, "memories")
    cutoff = since_ts(since)
    closes = [r for r in _rows(os.path.join(memories, "dlmm_closes.jsonl"))
              if r.get("mode") == "pulse" and not r.get("dry_run") and (r.get("ts") or 0) >= cutoff]
    if apply_realized is not None:
        apply_realized(closes, os.path.join(memories, "dlmm_realized.jsonl"))
    tag_cohorts(closes, predicate, label)
    width = max(15, len(label))
    lines = [f"{title} since {since or 'the start of the journal'} (UTC): {len(closes)} pulse closes."]
    lines.append(f"{'cohort':<{width}} closes pools realized(n)  realized SOL   mean/close  "
                 "pool-clustered 95% CI     cash(n)   cash SOL")

    def fmt(v, w=12, p=4):
        return f"{v:+{w}.{p}f}" if v is not None else f"{'n/a':>{w}}"

    stats = {c: summarize([r for r in closes if r["_cohort"] == c]) for c in (label, OTHER)}
    for cohort in (label, OTHER):
        s = stats[cohort]
        ci = f"[{s['ci'][0]:+.5f}, {s['ci'][1]:+.5f}]" if s["ci"] else "n/a (< 2 pools)"
        lines.append(f"{cohort:<{width}} {s['closes']:>6} {s['pools']:>5} {s['realized_n']:>11} {fmt(s['realized_sol'])} "
                     f"{fmt(s['mean_sol'], 12, 5)}  {ci:<24} {s['cash_n']:>7} {fmt(s['cash_sol'], 10)}")
    verdict, why = kill_verdict(stats[label])
    lines.append(f"Kill rule ({label}): {verdict}: {why}.")
    lines.append(f"Rule: revert on any single close < {KILL_SINGLE_LOSS_SOL} SOL; after >= {KILL_MIN_CLOSES} realized "
                 "closes, revert when the mean per close < 0 and its pool-clustered CI upper bound < 0. "
                 "Unmeasured closes are counted, never read as 0.")
    lines.append(f"If the verdict says to revert: {revert_hint}")
    return "\n".join(lines)


def is_h24_waived(rec):
    gate = signal_field(rec, "downtrend_gate")
    return isinstance(gate, dict) and gate.get("h24_waived") is True


def h24_report(profile_dir, since=None, apply_realized=None):
    return cohort_report(profile_dir, since, apply_realized, is_h24_waived, "h24_waived",
                         "Pulse h24 downtrend bar (PULSE_MAX_ENTRY_H24_DROP_PCT)",
                         "set PULSE_MAX_ENTRY_H24_DROP_PCT=-25 in the daemon .env (and the profile .env "
                         "if the agent path runs the pipeline), then restart the daemon.")


def is_h6_waived(rec):
    gate = signal_field(rec, "downtrend_gate")
    return isinstance(gate, dict) and gate.get("h6_waived") is True


# Pulse h6 downtrend bar (PULSE_MAX_ENTRY_H6_DROP_PCT, default off, old -12). Pre-registered
# kill rule (2026-12-05): the shared rule above, plus a tail test after >= 30 realized closes:
# REVERT when the cohort's worst-5% is worse than the other pulse closes' by > 1.5 pp.
H6_TAIL_GAP_PP = 1.5
H6_REVERT_HINT = ("set PULSE_MAX_ENTRY_H6_DROP_PCT=-12 in the daemon env file (it ships the bar on "
                  "every pulse candidate) and the profile env file, then restart the daemon.")


def h6_report(profile_dir, since=None, apply_realized=None):
    """Kill-rule report for pulse entries admitted only by the relaxed h6 bar."""
    text = cohort_report(profile_dir, since, apply_realized, is_h6_waived, "h6_waived",
                         "Pulse h6 downtrend bar (PULSE_MAX_ENTRY_H6_DROP_PCT, old -12)", H6_REVERT_HINT)
    memories = os.path.join(profile_dir, "memories")
    cutoff = since_ts(since)
    closes = [r for r in _rows(os.path.join(memories, "dlmm_closes.jsonl"))
              if r.get("mode") == "pulse" and not r.get("dry_run") and (r.get("ts") or 0) >= cutoff]
    if apply_realized is not None:
        apply_realized(closes, os.path.join(memories, "dlmm_realized.jsonl"))
    _deposits(closes, os.path.join(memories, "dlmm_realized.jsonl"))
    tag_cohorts(closes, is_h6_waived, "h6_waived")
    mine = [r for r in closes if r["_cohort"] == "h6_waived"]
    other = [r for r in closes if r["_cohort"] != "h6_waived"]
    w_mine, n_mine = worst5_pct(mine)
    w_other, _ = worst5_pct(other)
    fmt = lambda v: f"{v:+.2f}%" if v is not None else "n/a"
    lines = [text, f"Tail: worst-5% mean per close {fmt(w_mine)} ({n_mine} realized) vs other {fmt(w_other)}."]
    tail = tail_verdict(mine, other, H6_TAIL_GAP_PP)
    if tail:
        lines.append(f"Kill rule (h6_waived) TAIL: {tail[0]}: {tail[1]}. Revert: {H6_REVERT_HINT}")
    lines.append(f"Tail rule: after >= {TAIL_MIN_CLOSES} realized closes, revert when the cohort's worst-5% "
                 f"mean is worse than other's by > {H6_TAIL_GAP_PP:.1f} pp. A tail REVERT overrides KEEP/WAIT.")
    h24 = sum(1 for r in mine if is_h24_waived(r))
    lines.append(f"Overlap with h24_waived: {h24} of {len(mine)} h6_waived closes.")
    return "\n".join(lines)


def is_reentry_after_loss(rec):
    from dlmm_reentry_tag import in_cohort
    return in_cohort(signal_field(rec, "reentry"))


def reentry_report(profile_dir, since=None, apply_realized=None):
    return cohort_report(profile_dir, since, apply_realized, is_reentry_after_loss, "reentry_after_loss",
                         "Same-mint re-entry <= 6h after a loss-class close (measurement)",
                         "for this cohort that verdict means ADOPT: raise the dump-class re-entry cooldown in "
                         "dlmm_monitor.py from 7200 to 21600 s (both cooldown_secs sites).")


def is_liq_up(rec):
    sizing = rec.get("risk_sizing")
    return isinstance(sizing, dict) and sizing.get("liq_up") is True


def liq_up_report(profile_dir, since=None, apply_realized=None):
    return cohort_report(profile_dir, since, apply_realized, is_liq_up, "liq_up",
                         "Pulse deep-pool upsize (PULSE_LIQ_UP_USD, x1.4)",
                         "set PULSE_LIQ_UP_USD=0 in the profile env file (and the daemon env file "
                         "when it runs the pipeline as DEPLOY_CMD).")


# Pulse gate relaxation, step 1 (dlmm_relaxed_gates.py): each relaxed gate is its own
# cohort, judged by the shared rule above plus a TAIL test from the gate decomposition:
# after >= 30 realized closes, REVERT when the cohort's worst-5% mean per close is worse
# than "other"'s by more than 1.0 pp of deposit. An entry with several tags counts in each.
TAIL_MIN_CLOSES = 30
TAIL_GAP_PP = 1.0
RELAXED = {
    "conviction": ("Pulse conviction floor (PULSE_CONVICTION_FLOOR, old 30)",
                   "set PULSE_CONVICTION_FLOOR=30 in the daemon env file (it ships the floor on every "
                   "pulse candidate) and the profile env file, then restart the daemon."),
    "pvp": ("Pulse PvP symbol conflict (PULSE_PVP_REJECT)",
            "set PULSE_PVP_REJECT=true in the daemon env file and the profile env file, then restart "
            "the daemon."),
    "h1": ("Pulse h1 momentum bar (PULSE_MAX_ENTRY_H1_DROP, old -15)",
           "set PULSE_MAX_ENTRY_H1_DROP=-15 in the daemon env file and the profile env file, then "
           "restart the daemon."),
}


def worst5_pct(rows):
    """Mean of the worst 5% (at least one) realized closes, as % of deposit, else None."""
    vals = sorted(100.0 * r["pnl_sol"] / r["_deposit"] for r in rows
                  if r.get("pnl_basis") == "realized" and type(r.get("pnl_sol")) in (int, float)
                  and type(r.get("_deposit")) in (int, float) and r["_deposit"] > 0)
    if not vals:
        return None, 0
    k = max(1, len(vals) // 20)
    return sum(vals[:k]) / k, len(vals)


def _deposits(closes, realized_path):
    """Attach `_deposit` (SOL) from dlmm_realized.jsonl, else the close's own size."""
    deposit = {}
    for r in _rows(realized_path):
        if r.get("position") and type(r.get("deposit_sol")) in (int, float):
            deposit[r["position"]] = r["deposit_sol"]
    for rec in closes:
        rec["_deposit"] = deposit.get(rec.get("position"), rec.get("size_sol"))


def tail_verdict(cohort_rows, other_rows, gap_pp=TAIL_GAP_PP, other_label="other"):
    """(REVERT, why) when the cohort's worst-5% is > gap_pp worse than other's, else None."""
    mine, n = worst5_pct(cohort_rows)
    theirs, _ = worst5_pct(other_rows)
    if n < TAIL_MIN_CLOSES or mine is None or theirs is None:
        return None
    if mine < theirs - gap_pp:
        return "REVERT", (f"worst-5% mean {mine:+.2f}% vs {other_label} {theirs:+.2f}% "
                          f"(gap > {gap_pp:.1f} pp after {n} realized closes)")
    return None


def relaxed_report(profile_dir, gate, since=None, apply_realized=None):
    """Kill-rule report for one relaxed pulse gate, with its overlap with the other two."""
    from dlmm_relaxed_gates import GATES, TAG_KEYS, in_cohort
    if gate not in GATES:
        raise ValueError(f"unknown relaxed gate {gate!r}; one of {', '.join(GATES)}")
    title, hint = RELAXED[gate]
    label = f"relaxed_{gate}"
    text = cohort_report(profile_dir, since, apply_realized, lambda r: in_cohort(r, gate), label, title, hint)
    memories = os.path.join(profile_dir, "memories")
    cutoff = since_ts(since)
    closes = [r for r in _rows(os.path.join(memories, "dlmm_closes.jsonl"))
              if r.get("mode") == "pulse" and not r.get("dry_run") and (r.get("ts") or 0) >= cutoff]
    if apply_realized is not None:
        apply_realized(closes, os.path.join(memories, "dlmm_realized.jsonl"))
    _deposits(closes, os.path.join(memories, "dlmm_realized.jsonl"))
    mine = [r for r in tag_cohorts(closes, lambda r: in_cohort(r, gate), "x") if r["_cohort"] == "x"]
    other = [r for r in closes if r["_cohort"] != "x"]
    lines = [text]
    w_mine, n_mine = worst5_pct(mine)
    w_other, _ = worst5_pct(other)
    fmt = lambda v: f"{v:+.2f}%" if v is not None else "n/a"
    lines.append(f"Tail: worst-5% mean per close {fmt(w_mine)} ({n_mine} realized) vs other {fmt(w_other)}.")
    tail = tail_verdict(mine, other)
    if tail:
        lines.append(f"Kill rule ({label}) TAIL: {tail[0]}: {tail[1]}. Revert: {hint}")
    lines.append(f"Tail rule: after >= {TAIL_MIN_CLOSES} realized closes, revert when the cohort's worst-5% "
                 f"mean is worse than other's by > {TAIL_GAP_PP:.1f} pp. A tail REVERT overrides KEEP/WAIT.")
    ids = {id(r) for r in mine}
    for g in GATES:
        if g == gate:
            continue
        theirs = {id(r) for r in tag_cohorts(closes, lambda r, g=g: in_cohort(r, g), "y") if r["_cohort"] == "y"}
        lines.append(f"Overlap with relaxed_{g} ({TAG_KEYS[g]}): {len(ids & theirs)} of {len(ids)} {label} closes.")
    return "\n".join(lines)


# Pulse exit profile P1 (dlmm_exit_profile.py, PULSE_EXIT_PROFILE). The cohort is every
# pulse close whose position opened on the p1 profile; the baseline is the LEGACY pulse
# history: closes on the legacy profile (or opened before the profile existed) in the 30
# days before the report. Pre-registered kill rule (2026-12-04), on realized SOL:
#   REVERT  any p1 close < -0.03 SOL
#   REVERT  >= 15 realized p1 closes, mean per close < 0 AND its pool-clustered CI upper < 0
#   REVERT  >= 30 realized p1 closes, worst-5% worse than the legacy history's by > 1.5 pp
#   WAIT    fewer than 15 realized p1 closes (unless a REVERT above already fired)
#   KEEP    otherwise
EXIT_PROFILE_TAIL_GAP_PP = 1.5
EXIT_PROFILE_LEGACY_DAYS = 30
EXIT_PROFILE_REVERT_HINT = ("set PULSE_EXIT_PROFILE=legacy in the daemon env file (it ships the "
                            "profile on every pulse candidate) and the profile env file, then restart "
                            "the daemon. Open p1 positions keep P1 exits until they close.")


def _reason_class(reason):
    """A close reason's rule name: the text before its first parenthesis or dash."""
    text = (reason or "?").split("(")[0].split(" — ")[0].split(" - ")[0].strip()
    return text or "?"


def exit_profile_report(profile_dir, profile="p1", since=None, apply_realized=None, now=None):
    """Kill-rule report for the P1 pulse exit profile, against 30 days of legacy pulse closes."""
    import time
    from dlmm_exit_profile import close_profile
    if profile != "p1":
        raise ValueError(f"unknown exit profile {profile!r}; the kill rule is defined for p1")
    now = time.time() if now is None else now
    memories = os.path.join(profile_dir, "memories")
    realized_path = os.path.join(memories, "dlmm_realized.jsonl")
    closes = [r for r in _rows(os.path.join(memories, "dlmm_closes.jsonl"))
              if r.get("mode") == "pulse" and not r.get("dry_run")]
    if apply_realized is not None:
        apply_realized(closes, realized_path)
    _deposits(closes, realized_path)
    tag_cohorts(closes, lambda r: close_profile(r) == "p1", "p1")
    cutoff = since_ts(since)
    legacy_cutoff = now - EXIT_PROFILE_LEGACY_DAYS * 86400
    p1 = [r for r in closes if r["_cohort"] == "p1" and (r.get("ts") or 0) >= cutoff]
    # Every other pulse close is legacy, including the rows journaled before P1 had a field.
    legacy = [r for r in closes if r["_cohort"] != "p1" and close_profile(r) == "legacy"
              and legacy_cutoff <= (r.get("ts") or 0) <= now]
    stats = {"p1": summarize(p1), "legacy_30d": summarize(legacy)}

    def fmt(v, w=12, p=4):
        return f"{v:+{w}.{p}f}" if v is not None else f"{'n/a':>{w}}"

    def pct(v):
        return f"{v:+.2f}%" if v is not None else "n/a"

    def mean_pct(rows):
        vals = [100.0 * r["pnl_sol"] / r["_deposit"] for r in rows
                if r.get("pnl_basis") == "realized" and type(r.get("pnl_sol")) in (int, float)
                and type(r.get("_deposit")) in (int, float) and r["_deposit"] > 0]
        return (sum(vals) / len(vals), min(vals)) if vals else (None, None)

    def per_day(rows, s):
        ts = [r.get("ts") for r in rows if type(r.get("ts")) in (int, float)]
        if s["realized_sol"] is None or len(ts) < 2:
            return None
        return s["realized_sol"] / max(1.0, (max(ts) - min(ts)) / 86400)

    lines = [f"Pulse exit profile P1 (PULSE_EXIT_PROFILE) since {since or 'the start of the journal'} (UTC): "
             f"{len(p1)} p1 closes; baseline = {len(legacy)} legacy pulse closes in the last "
             f"{EXIT_PROFILE_LEGACY_DAYS} days."]
    journal = os.path.join(memories, "dlmm_closes.jsonl")
    if not os.path.exists(journal):
        # The usual cause: running the repo copy, whose PROFILE_DIR is the repo itself.
        lines.append(f"WARNING: no close journal at {journal}. Run the profile's copy: "
                     "<profile>/skills/solana-dlmm/scripts/dlmm_stats.py.")
    pending = [r for r in p1 if r.get("pnl_basis") != "realized"]
    if pending:
        # Journaled but not yet joined by dlmm_realized (the accounting timer): counted in
        # closes, absent from realized(n), never read as 0.
        lines.append(f"p1 pending reconciliation: {len(pending)} "
                     f"({', '.join(r.get('pair') or r.get('position') or '?' for r in pending[:5])}"
                     f"{', ...' if len(pending) > 5 else ''}); not yet in dlmm_realized.jsonl.")
    lines.append(f"{'cohort':<11} closes pools realized(n)  realized SOL   mean/close  pool-clustered 95% CI    "
                 " mean %   worst %  worst-5%   SOL/day")
    rows_by = {"p1": p1, "legacy_30d": legacy}
    for cohort in ("p1", "legacy_30d"):
        s, rows = stats[cohort], rows_by[cohort]
        ci = f"[{s['ci'][0]:+.5f}, {s['ci'][1]:+.5f}]" if s["ci"] else "n/a (< 2 pools)"
        m, worst = mean_pct(rows)
        w5, _ = worst5_pct(rows)
        lines.append(f"{cohort:<11} {s['closes']:>6} {s['pools']:>5} {s['realized_n']:>11} {fmt(s['realized_sol'])} "
                     f"{fmt(s['mean_sol'], 12, 5)}  {ci:<24} {pct(m):>8} {pct(worst):>8} {pct(w5):>9} "
                     f"{fmt(per_day(rows, s), 9, 4)}")
    if stats["p1"]["mean_sol"] is not None and stats["legacy_30d"]["mean_sol"] is not None:
        lines.append(f"Difference p1 - legacy_30d, mean per close: "
                     f"{stats['p1']['mean_sol'] - stats['legacy_30d']['mean_sol']:+.5f} SOL.")
    counts = {}
    for r in p1:
        key = _reason_class(r.get("reason"))
        counts[key] = counts.get(key, 0) + 1
    if counts:
        lines.append("p1 exits: " + ", ".join(f"{k} {v}" for k, v in
                                               sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))) + ".")
    verdict, why = kill_verdict(stats["p1"])
    tail = tail_verdict(p1, legacy, EXIT_PROFILE_TAIL_GAP_PP, "legacy_30d")
    if tail and verdict != "REVERT":
        verdict, why = tail
    lines.append(f"Kill rule (p1): {verdict}: {why}.")
    lines.append(f"Rule: revert on any p1 close < {KILL_SINGLE_LOSS_SOL} SOL; after >= {KILL_MIN_CLOSES} realized "
                 "p1 closes when the mean per close < 0 and its pool-clustered CI upper bound < 0; after >= "
                 f"{TAIL_MIN_CLOSES} realized p1 closes when its worst-5% is worse than legacy_30d's by > "
                 f"{EXIT_PROFILE_TAIL_GAP_PP:.1f} pp of deposit. Unmeasured closes are counted, never read as 0.")
    lines.append(f"If the verdict says to revert: {EXIT_PROFILE_REVERT_HINT}")
    return "\n".join(lines)


# Pulse thin-liquidity refusal (PULSE_LIQ_MIN_USD). Unlike the cohorts above this
# one has no closes: the gate REFUSES entries, so the evidence is what a pulse entry
# into each refused pool would have returned. Each refusal journals a candidate-watch
# row (source thin_liquidity_shadow); the price-path sampler then records the pool's
# native active bin, and dlmm_lp_counterfactual.py turns that path into the pulse LP
# counterfactual (44-bin sol_bidask, pulse exits, fees per in-range minute).
# Pre-registered kill rule (2026-12-02):
#   REVERT  >= 30 refused candidates with a modelled outcome, modelled mean net >= +0.10%
#           AND its pool-clustered CI lower bound > 0 (the refused pools would have paid)
#   REVERT  pulse deploys < 60% of the trailing-7d daily rate for 3 straight UTC days
#   WAIT    fewer than 30 modelled candidates
#   KEEP    otherwise
# The starvation leg (amended 2026-12-08) reads only complete UTC days on/after the
# gate went live (THIN_LIVE_DATE, or the first refusal row if earlier), counts a low
# day only when thin_liquidity is >= STARVE_SHARE of that day's pulse pipeline
# rejects, and reverts on the CURRENT run only. A pre-gate drought, a drought the
# refusal did not cause, or a run that already ended is not evidence now.
THIN_SOURCE = "thin_liquidity_shadow"
THIN_MIN_MODELLED = 30
THIN_REVERT_MEAN_PCT = 0.10
THIN_DEDUP_S = 1800           # one refused candidate per pool per 30 min
STARVE_RATIO = 0.60
STARVE_DAYS = 3
STARVE_SHARE = 0.25            # thin_liquidity share of a day's pulse pipeline rejects
THIN_LIVE_DATE = "2026-12-02"  # the PULSE_LIQ_MIN_USD refusal went live
THIN_GATE = "thin_liquidity"
DAY = 86400


def thin_refusals(rows, cutoff=0):
    """Thin-liquidity watch rows, one per pool per THIN_DEDUP_S, oldest first."""
    from dlmm_bot_band import _finite
    out, last = [], {}
    keep = [r for r in rows if r.get("source") == THIN_SOURCE and r.get("mode") == "pulse"
            and isinstance(r.get("pool"), str) and isinstance(r.get("candidate"), dict)
            and _finite(r.get("ts")) and r["ts"] >= cutoff]
    for r in sorted(keep, key=lambda r: r["ts"]):
        if r["ts"] - last.get(r["pool"], -THIN_DEDUP_S) < THIN_DEDUP_S:
            continue
        last[r["pool"]] = r["ts"]
        out.append(r)
    return out


def modelled_outcome(refusal, paths, fee_rates=None):
    """The pulse LP counterfactual for one refusal: {net_pct, price_pct, reason, fee_rate}, or
    None when the sampled path cannot say. `paths` maps pool -> path_from_rows(...)."""
    from dlmm_lp_counterfactual import simulate, net_pct, FEE_PCT_PER_MIN
    cand = refusal.get("candidate") or {}
    result = simulate(paths.get(refusal["pool"], []), refusal["ts"], sol_is_x=cand.get("sol_is_x") is True)
    if result is None:
        return None
    rate = (fee_rates or {}).get(refusal["pool"], FEE_PCT_PER_MIN)
    return dict(result, net_pct=net_pct(result, rate), fee_rate=rate)


def pulse_deploys_by_day(entries):
    """Live pulse entries (not re-centers) per UTC day index."""
    from dlmm_bot_band import _finite
    days = {}
    for e in entries:
        if (e.get("mode") == "pulse" and not e.get("dry_run") and not e.get("recenter_of")
                and _finite(e.get("deployed_at"))):
            d = int(e["deployed_at"] // DAY)
            days[d] = days.get(d, 0) + 1
    return days


def starvation(days, first_day, last_day, material=None):
    """Flagged UTC days in [first_day, last_day], the longest straight run and the
    run still open at last_day (the current run). A day is flagged when its pulse
    deploys are < 60% of the mean of the 7 days before it (a zero baseline flags
    nothing) and, when `material` is given, material(day) is true."""
    flagged, run, longest = [], 0, 0
    for d in range(first_day, last_day + 1):
        base = sum(days.get(d - k, 0) for k in range(1, 8)) / 7
        hit = base > 0 and days.get(d, 0) < STARVE_RATIO * base and (material is None or material(d))
        if hit:
            flagged.append(d)
        run = run + 1 if hit else 0
        longest = max(longest, run)
    return flagged, longest, run


def thin_live_day(watch_rows):
    """First UTC day the refusal could have starved anything: the earlier of
    THIN_LIVE_DATE and the first thin-liquidity refusal row."""
    from dlmm_bot_band import _finite
    days = [since_ts(THIN_LIVE_DATE) // DAY]
    days += [int(r["ts"] // DAY) for r in watch_rows
             if r.get("source") == THIN_SOURCE and _finite(r.get("ts"))]
    return min(days)


def thin_reject_share_by_day(reject_rows):
    """{UTC day: (thin_liquidity rejects, all pulse pipeline rejects)}."""
    from dlmm_bot_band import _finite
    out = {}
    for r in reject_rows:
        if r.get("mode") != "pulse" or not _finite(r.get("ts")):
            continue
        d = int(r["ts"] // DAY)
        thin, total = out.get(d, (0, 0))
        out[d] = (thin + (r.get("gate") == THIN_GATE), total + 1)
    return out


def _entries(memories):
    folder = os.path.join(memories, "dlmm_entries")
    out = []
    try:
        names = [n for n in os.listdir(folder) if n.endswith(".json")]
    except OSError:
        return out
    for name in names:
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                row = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def thin_liq_verdict(n, mean, ci, starve_run):
    """`starve_run` is the CURRENT run of material low days, never a past one."""
    if starve_run >= STARVE_DAYS:
        return "REVERT", (f"pulse deploys have been below {STARVE_RATIO:.0%} of the trailing-7d rate for "
                          f"{starve_run} straight days with thin_liquidity >= {STARVE_SHARE:.0%} of each "
                          f"day's pulse rejects (starvation)")
    if n < THIN_MIN_MODELLED:
        return "WAIT", f"{n} refused candidates with a modelled path, rule needs {THIN_MIN_MODELLED}"
    if mean >= THIN_REVERT_MEAN_PCT and ci and ci[0] > 0:
        return "REVERT", (f"refused pools' modelled LP mean {mean:+.3f}% >= +{THIN_REVERT_MEAN_PCT:.2f}% and "
                          f"CI lower bound {ci[0]:+.3f}% > 0")
    return "KEEP", "no revert condition met"


def thin_liq_report(profile_dir, since=None, now=None):
    import statistics
    import time
    from dlmm_bot_band import _rows, cluster_ci
    memories = os.path.join(profile_dir, "memories")
    now = time.time() if now is None else now
    cutoff = since_ts(since)
    from dlmm_lp_counterfactual import path_from_rows, pool_fee_rates
    refusals = thin_refusals(_rows(os.path.join(memories, "dlmm_candidate_watch.jsonl")), cutoff)
    wanted = {(r["pool"], r["candidate"].get("base_mint")) for r in refusals}
    rows = [r for r in _rows(os.path.join(memories, "dlmm_candidate_price_paths.jsonl"))
            if (r.get("pool"), r.get("base_mint")) in wanted]
    paths = {pool: path_from_rows(rows, pool, mint) for pool, mint in wanted}
    fee_rates = pool_fee_rates(_rows(os.path.join(memories, "dlmm_closes.jsonl")),
                               _rows(os.path.join(memories, "dlmm_realized.jsonl")))
    modelled = []
    for r in refusals:
        m = modelled_outcome(r, paths, fee_rates)
        if m is not None:
            modelled.append(dict(m, pool=r["pool"]))
    vals = [m["net_pct"] for m in modelled]
    mean = statistics.fmean(vals) if vals else None
    ci = cluster_ci(modelled, key="net_pct") if modelled else None
    reasons = {}
    for m in modelled:
        reasons[m["reason"]] = reasons.get(m["reason"], 0) + 1
    days = pulse_deploys_by_day(_entries(memories))
    last_day = int(now // DAY) - 1                    # the latest complete UTC day
    live_day = thin_live_day(_rows(os.path.join(memories, "dlmm_candidate_watch.jsonl")))
    first_day = max(live_day, int(cutoff // DAY)) if cutoff else live_day
    shares = thin_reject_share_by_day(_rows(os.path.join(memories, "dlmm_pipeline_rejects.jsonl")))

    def material(d):
        thin, total = shares.get(d, (0, 0))
        return thin > 0 and thin >= STARVE_SHARE * total
    low, _, _ = starvation(days, first_day, last_day)
    flagged, longest, run_now = starvation(days, first_day, last_day, material)
    verdict, why = thin_liq_verdict(len(vals), mean, ci, run_now)
    live = time.strftime("%Y-%m-%d", time.gmtime(live_day * DAY))
    fmt = lambda v: f"{v:+.3f}%" if v is not None else "n/a"
    lines = [f"Pulse thin-liquidity refusal (PULSE_LIQ_MIN_USD) since {since or 'the start of the journal'} (UTC).",
             f"Refused candidates (one per pool per 30 min): {len(refusals)} across "
             f"{len({r['pool'] for r in refusals})} pools; with a modelled path: {len(vals)} "
             f"({len(refusals) - len(vals)} unmeasured, never read as 0).",
             f"Modelled pulse LP net after refusal: mean {fmt(mean)}, pool-clustered 95% CI "
             + (f"[{ci[0]:+.3f}%, {ci[1]:+.3f}%]" if ci else "n/a (< 2 pools)")
             + (f", price leg {statistics.fmean(m['price_pct'] for m in modelled):+.3f}%, "
                f"median {statistics.median(vals):+.3f}%, worst {min(vals):+.3f}%, best {max(vals):+.3f}%; "
                f"exits " + ", ".join(f"{k} {v}" for k, v in sorted(reasons.items())) + "; "
                f"{sum(1 for m in modelled if m['pool'] in fee_rates)} at the pool's own fee rate" if vals else ""),
             f"Pulse deploys, last {STARVE_DAYS} complete UTC days: "
             + ", ".join(str(days.get(d, 0)) for d in range(last_day - STARVE_DAYS + 1, last_day + 1))
             + f"; complete days since the gate went live ({live}) below {STARVE_RATIO:.0%} of the "
               f"trailing-7d rate: {len(low)}, of which {len(flagged)} with thin_liquidity >= "
               f"{STARVE_SHARE:.0%} of the day's pulse rejects (current run {run_now}, longest {longest}).",
             f"Kill rule (thin_liquidity): {verdict}: {why}.",
             f"Rule: revert after >= {THIN_MIN_MODELLED} refused candidates with a modelled outcome when the "
             f"modelled LP mean >= +{THIN_REVERT_MEAN_PCT:.2f}% and its pool-clustered CI lower bound > 0, or when "
             f"the current run of complete UTC days since the gate went live with pulse deploys below "
             f"{STARVE_RATIO:.0%} of the trailing-7d rate AND thin_liquidity >= {STARVE_SHARE:.0%} of that day's "
             f"pulse pipeline rejects reaches {STARVE_DAYS}.",
             "Modelled = the pulse LP counterfactual (dlmm_lp_counterfactual.py): a 44-bin sol_bidask entry "
             "at the refusal, linear bid-ask weights, exits pump > upper+10 at 0 / SL -8% / OOR-down 5 min / "
             "30 min cap, fees 0.028% per in-range minute or the pool's own pulse fee rate (>= 60 held min).",
             "If the verdict says to revert: set PULSE_LIQ_MIN_USD=0 in the daemon env file (it ships the bar "
             "on every pulse candidate) and the profile env file, then restart the daemon."]
    return "\n".join(lines)
