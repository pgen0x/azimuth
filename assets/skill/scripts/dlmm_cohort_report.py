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
`--reentry` and `--liq-up`. Unmeasured closes are counted, never read as 0.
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


# Pulse thin-liquidity refusal (PULSE_LIQ_MIN_USD). Unlike the cohorts above this
# one has no closes: the gate REFUSES entries, so the evidence is what the refused
# pools did afterwards. Each refusal journals a candidate-watch row (source
# thin_liquidity_shadow); the price-path sampler then records the pool's native
# active bin. Pre-registered kill rule (2026-12-02):
#   REVERT  >= 30 refused candidates with a modelled path, modelled mean >= +0.10%
#           AND its pool-clustered CI lower bound > 0 (the refused pools made money)
#   REVERT  pulse deploys < 60% of the trailing-7d daily rate for 3 straight UTC days
#   WAIT    fewer than 30 modelled candidates
#   KEEP    otherwise
# Modelled outcome = the base token's SOL price change over the sampled path,
# (1 + bin_step/1e4) ** (last_bin - first_bin) - 1: the move a refused entry
# would have ridden. It is a price path, not LP net (no fees, no swap cost).
THIN_SOURCE = "thin_liquidity_shadow"
THIN_MIN_MODELLED = 30
THIN_REVERT_MEAN_PCT = 0.10
THIN_PATH_FIRST_S = 300       # first sample within 5 min of the refusal
THIN_PATH_MIN_SPAN_S = 600    # a path covers at least 10 min
THIN_PATH_HORIZON_S = 1800    # the sampler follows a watch row for 30 min
THIN_DEDUP_S = 1800           # one refused candidate per pool per 30 min
STARVE_RATIO = 0.60
STARVE_DAYS = 3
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


def modelled_path_pct(refusal, paths):
    """Modelled % move over the native path after a refusal, or None (unmeasured)."""
    pool, mint, t0 = refusal["pool"], refusal["candidate"].get("base_mint"), refusal["ts"]
    obs = sorted((r for r in paths
                  if r.get("pool") == pool and r.get("base_mint") == mint and r.get("status") == "observed"
                  and type(r.get("observed_at")) in (int, float)
                  and t0 <= r["observed_at"] <= t0 + THIN_PATH_HORIZON_S
                  and type(r.get("active_bin")) is int and type(r.get("bin_step")) is int
                  and 0 < r["bin_step"] <= 10000),
                 key=lambda r: r["observed_at"])
    if len(obs) < 2 or len({r["bin_step"] for r in obs}) != 1:
        return None
    first, last = obs[0], obs[-1]
    if first["observed_at"] - t0 > THIN_PATH_FIRST_S or last["observed_at"] - first["observed_at"] < THIN_PATH_MIN_SPAN_S:
        return None
    return ((1 + first["bin_step"] / 1e4) ** (last["active_bin"] - first["active_bin"]) - 1) * 100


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


def starvation(days, first_day, last_day):
    """Flagged UTC days in [first_day, last_day] and the longest straight run.
    A day is flagged when its pulse deploys are < 60% of the mean of the 7 days
    before it (a zero baseline flags nothing)."""
    flagged, run, longest = [], 0, 0
    for d in range(first_day, last_day + 1):
        base = sum(days.get(d - k, 0) for k in range(1, 8)) / 7
        hit = base > 0 and days.get(d, 0) < STARVE_RATIO * base
        if hit:
            flagged.append(d)
        run = run + 1 if hit else 0
        longest = max(longest, run)
    return flagged, longest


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
    if starve_run >= STARVE_DAYS:
        return "REVERT", (f"pulse deploys were below {STARVE_RATIO:.0%} of the trailing-7d rate for "
                          f"{starve_run} straight days (starvation)")
    if n < THIN_MIN_MODELLED:
        return "WAIT", f"{n} refused candidates with a modelled path, rule needs {THIN_MIN_MODELLED}"
    if mean >= THIN_REVERT_MEAN_PCT and ci and ci[0] > 0:
        return "REVERT", (f"refused pools' modelled mean {mean:+.3f}% >= +{THIN_REVERT_MEAN_PCT:.2f}% and "
                          f"CI lower bound {ci[0]:+.3f}% > 0")
    return "KEEP", "no revert condition met"


def thin_liq_report(profile_dir, since=None, now=None):
    import statistics
    import time
    from dlmm_bot_band import _rows, cluster_ci
    memories = os.path.join(profile_dir, "memories")
    now = time.time() if now is None else now
    cutoff = since_ts(since)
    refusals = thin_refusals(_rows(os.path.join(memories, "dlmm_candidate_watch.jsonl")), cutoff)
    paths = _rows(os.path.join(memories, "dlmm_candidate_price_paths.jsonl"))
    modelled = []
    for r in refusals:
        pct = modelled_path_pct(r, paths)
        if pct is not None:
            modelled.append({"pool": r["pool"], "pct": pct})
    vals = [m["pct"] for m in modelled]
    mean = statistics.fmean(vals) if vals else None
    ci = cluster_ci(modelled, key="pct") if modelled else None
    days = pulse_deploys_by_day(_entries(memories))
    last_day = int(now // DAY) - 1                    # the latest complete UTC day
    first_day = int(cutoff // DAY) if cutoff else (min(days) if days else last_day + 1)
    flagged, longest = starvation(days, first_day, last_day)
    run_now = 0
    for d in range(last_day, first_day - 1, -1):
        if d not in flagged:
            break
        run_now += 1
    verdict, why = thin_liq_verdict(len(vals), mean, ci, longest)
    fmt = lambda v: f"{v:+.3f}%" if v is not None else "n/a"
    lines = [f"Pulse thin-liquidity refusal (PULSE_LIQ_MIN_USD) since {since or 'the start of the journal'} (UTC).",
             f"Refused candidates (one per pool per 30 min): {len(refusals)} across "
             f"{len({r['pool'] for r in refusals})} pools; with a modelled path: {len(vals)} "
             f"({len(refusals) - len(vals)} unmeasured, never read as 0).",
             f"Modelled move after refusal: mean {fmt(mean)}, pool-clustered 95% CI "
             + (f"[{ci[0]:+.3f}%, {ci[1]:+.3f}%]" if ci else "n/a (< 2 pools)")
             + (f", median {statistics.median(vals):+.3f}%, worst {min(vals):+.3f}%, best {max(vals):+.3f}%" if vals else ""),
             f"Pulse deploys, last {STARVE_DAYS} complete UTC days: "
             + ", ".join(str(days.get(d, 0)) for d in range(last_day - STARVE_DAYS + 1, last_day + 1))
             + f"; days below {STARVE_RATIO:.0%} of the trailing-7d rate: {len(flagged)} "
               f"(longest straight run {longest}, current run {run_now}).",
             f"Kill rule (thin_liquidity): {verdict}: {why}.",
             f"Rule: revert after >= {THIN_MIN_MODELLED} refused candidates with a modelled path when the "
             f"modelled mean >= +{THIN_REVERT_MEAN_PCT:.2f}% and its pool-clustered CI lower bound > 0, or when "
             f"pulse deploys stay below {STARVE_RATIO:.0%} of the trailing-7d rate for {STARVE_DAYS} straight days.",
             "Modelled = the base token's SOL price change over the sampled native active-bin path "
             f"(first sample <= {THIN_PATH_FIRST_S // 60} min after the refusal, span >= "
             f"{THIN_PATH_MIN_SPAN_S // 60} min, within {THIN_PATH_HORIZON_S // 60} min); a price path, not LP net.",
             "If the verdict says to revert: set PULSE_LIQ_MIN_USD=0 in the daemon env file (it ships the bar "
             "on every pulse candidate) and the profile env file, then restart the daemon."]
    return "\n".join(lines)
