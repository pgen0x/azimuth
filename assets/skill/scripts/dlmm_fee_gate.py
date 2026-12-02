#!/usr/bin/env python3
"""Pulse fee/active-TVL bar (PULSE_MIN_FEE_ACTIVE_TVL): the pipeline's mirror and its kill rule.

The daemon's pulse screen (internal/meteora/screen.go) admits a pool whose 5m fee/active-TVL ratio
is at least the bar. The bar was lowered 0.05 -> 0.025 on 2026-11-30 as a throughput change: the
near-misses in [0.025, 0.05) modelled no worse than the passers. Parsing matches the Go side:
unset -> 0.025; malformed or outside (0, 1] -> the OLD 0.05 bar, so a typo never loosens the gate.

Entries below the old bar carry `signal.fee_gate = {below_old_bar: true, ratio}` (the daemon sets
it on the candidate; the pipeline fills it in for a record that lacks it). The monitor copies
`signal` onto the close row, and `dlmm_stats.py --fee-gate` judges that cohort with the shared
cohort kill rule (dlmm_cohort_report.py), printing its overlap with the h24 and two-neg cohorts,
which are loosened gates of their own and can admit the same entries.
"""
import math
import os

ENV_KEY = "PULSE_MIN_FEE_ACTIVE_TVL"
DEFAULT_BAR = 0.025
OLD_BAR = 0.05


def valid_bar(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 < value <= 1


def batch_fee_bar(records):
    """The daemon's bar from a --from-batch payload (pulse_fee_bar_pct on each pulse candidate), else
    None. The pipeline may run under the Hermes profile's environment rather than the daemon's, so
    the daemon's own number wins over this process's env, like the bot and h24 bars."""
    for rec in records if isinstance(records, list) else ():
        bar = rec.get("pulse_fee_bar_pct") if isinstance(rec, dict) else None
        if valid_bar(bar):
            return float(bar)
    return None


def pulse_fee_bar(env=None):
    env = os.environ if env is None else env
    raw = (env.get(ENV_KEY) or "").strip()
    if not raw:
        return DEFAULT_BAR
    try:
        bar = float(raw)
    except ValueError:
        return OLD_BAR
    return bar if math.isfinite(bar) and 0 < bar <= 1 else OLD_BAR


def fee_gate_tag(candidate):
    """The `fee_gate` tag for a pulse candidate below the old bar, else None."""
    ratio = candidate.get("fee_active_tvl_ratio") if isinstance(candidate, dict) else None
    if type(ratio) not in (int, float) or not math.isfinite(ratio) or ratio >= OLD_BAR:
        return None
    return {"below_old_bar": True, "ratio": ratio}


def is_below_old_bar(rec):
    from dlmm_cohort_report import signal_field
    gate = signal_field(rec, "fee_gate")
    return isinstance(gate, dict) and gate.get("below_old_bar") is True


def fee_gate_report(profile_dir, since=None, apply_realized=None):
    from dlmm_bot_band import _rows, since_ts
    from dlmm_cohort_report import cohort_report, is_h24_waived, tag_cohorts
    from dlmm_two_neg_report import is_waived as is_two_neg_waived
    text = cohort_report(profile_dir, since, apply_realized, is_below_old_bar, "fee_below_old_bar",
                         "Pulse fee/active-TVL bar (PULSE_MIN_FEE_ACTIVE_TVL)",
                         "set PULSE_MIN_FEE_ACTIVE_TVL=0.05 in the daemon .env, then restart the daemon.")
    # Overlap with the other loosened-gate cohorts, so one entry is never read as two verdicts' evidence.
    cutoff = since_ts(since)
    closes = [r for r in _rows(os.path.join(profile_dir, "memories", "dlmm_closes.jsonl"))
              if r.get("mode") == "pulse" and not r.get("dry_run") and (r.get("ts") or 0) >= cutoff]
    fee = {id(r) for r in tag_cohorts(closes, is_below_old_bar, "x") if r["_cohort"] == "x"}
    lines = [text]
    for label, predicate in (("h24_waived", is_h24_waived), ("two-neg v0_would_block", is_two_neg_waived)):
        other = {id(r) for r in tag_cohorts(closes, predicate, "y") if r["_cohort"] == "y"}
        lines.append(f"Overlap with {label}: {len(fee & other)} of {len(fee)} fee_below_old_bar closes.")
    return "\n".join(lines)
