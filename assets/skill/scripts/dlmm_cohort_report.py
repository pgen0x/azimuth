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

Used by `dlmm_stats.py --two-neg` (dlmm_two_neg_report.py), `--h24` and
`--reentry`. Unmeasured closes are counted, never read as 0.
"""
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
