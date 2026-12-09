#!/usr/bin/env python3
"""Darwinian signal weighting — learn which entry signals predict winners.

Reads the close journal (memories/dlmm_closes.jsonl), splits closed positions
into wins/losses using proved cash bounds after fees and owned rent,
and computes each entry signal's predictive lift (normalized
win-mean minus loss-mean). Each signal's weight is then pulled part-way toward
a target derived from that lift, clamped to [0.3, 2.5]. Weights persist to
memories/signal_weights.json and to Redis (sol:dlmm:signal_weights) where the
deploy pick reads them to prioritize candidates whose strongest attributes
carry high weights.

Current pickers use independent entry-mode fits: fee signals describe different
windows in pulse and turnover. Pooled fits remain only for legacy readers.

Runs from the tail of dlmm_monitor.py on every cycle; self-guards so a real
recalc happens at most every RECALC_GUARD_SECS and only with enough samples.

Two design choices, both corrections of the original scheme (audited
2026-08-13, after 108 recalcs had left 10 of 14 weights sitting exactly on a
clamp):

1. **A weight is a function of the current lift, not of its own history.** The
   original applied a x1.05 / x0.95 ratchet to the top and bottom quartile of
   each recalc. Compounding over stable quartile membership has exactly one
   destination — the rails — after which the learner is a frozen preference
   list that no amount of new evidence can move. Here the lift names a TARGET
   and the weight steps SMOOTHING of the way toward it, so every weight is
   mean-reverting: evidence that fades returns the weight to neutral, and
   saturation would need |lift| to hold above (CEILING-1)/LIFT_GAIN forever.

2. **Only signals the pick actually applies are learned.** The scored set here
   must equal WEIGHTED_SIGNALS_HIGHER_IS_BETTER in dlmm_pipeline.py. Six
   non-directional signals (volatility, mcap, tvl, fee_pct, swap_count,
   bot_holders_pct) used to be ranked here and skipped there — and because
   their lift was passed through abs(), it was never negative, so they
   systematically crowded the boost quartile and pushed the signals that DO
   score toward the floor. They are retired below and pruned from stored
   state. Re-adding a signal here means teaching the pipeline to apply it, not
   just appending a name.
"""
import argparse
import json
import math
import os
import subprocess
import time

from dlmm_accounting import report, refund_cash_bounds
from dlmm_cash_sign import cash_sign_upper_bound
from dlmm_realized import load_realized

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(SCRIPT_DIR)))
from dlmm_redis_env import ensure_redis_auth  # noqa: E402
ensure_redis_auth(PROFILE_DIR)  # redis-cli children authenticate even outside the monitor loop
CLOSES_PATH = os.path.join(PROFILE_DIR, "memories", "dlmm_closes.jsonl")
WEIGHTS_PATH = os.path.join(PROFILE_DIR, "memories", "signal_weights.json")
REDIS_WEIGHTS_KEY = "sol:dlmm:signal_weights"
OUTCOME_BASIS = "proved_cash_sign_bounds"
REFUND_BASIS = "matched_refund_cash_bounds"
UPPER_ONLY_BASIS = "nonpositive_cash_upper_bound"
# Opt-in (--cash-basis): one position's close SOL + its settlement swap's actual
# proceeds - deposit, from dlmm_realized_cash.jsonl. Default stays OUTCOME_BASIS.
WALLET_CASH_BASIS = "wallet_cash_realized"
REALIZED_PATH = os.path.join(PROFILE_DIR, "memories", "dlmm_realized.jsonl")
WEIGHT_SCOPE = "entry_mode"
MODES = ("casual", "multiday", "turnover", "pulse")

WINDOW_DAYS = 60
MIN_SAMPLES = 10
WEIGHT_FLOOR = 0.3
WEIGHT_CEILING = 2.5
RECALC_GUARD_SECS = 6 * 3600

# lift -> weight target: target = 1.0 + LIFT_GAIN * lift, then clamped. Lift is
# a difference of two min-max-normalized means, so it lives in [-1, 1] but in
# practice runs +/-0.3; a gain of 3 turns that working range into roughly
# [0.1, 1.9] and reserves the clamps for genuinely extreme separation.
LIFT_GAIN = 3.0
# Fraction of the distance to the target taken per recalc. Below 1.0 so a
# single unlucky window cannot reprice a signal, and so the series is an EMA
# over recent lifts rather than a step function.
SMOOTHING = 0.35

# Must stay equal to WEIGHTED_SIGNALS_HIGHER_IS_BETTER in dlmm_pipeline.py —
# every name here is applied by the deploy pick, and every name it applies is
# learned here. All are directional (higher = better candidate), so lift keeps
# its sign throughout; there is no abs() anywhere in this file.
SIGNAL_NAMES = [
    "score", "organic_score", "fee_tvl_ratio", "fee_active_tvl_ratio",
    "holders", "volume_tvl_ratio", "unique_traders", "global_fees_sol",
]

# Learned and stored until 2026-08-13, applied by nothing. Pruned from state on
# the next recalc so `--show` stops implying the pick reads them — notably
# `bot_holders_pct: 2.5` never made the bot prefer bot-heavy pools, but read
# exactly like it did.
RETIRED_SIGNALS = [
    "volatility", "mcap", "tvl", "fee_pct", "swap_count", "bot_holders_pct",
]


def run_command(cmd, timeout=10):
    try:
        out = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return out.stdout.strip()
    except Exception:
        return ""


def load_weights():
    if os.path.exists(WEIGHTS_PATH):
        try:
            with open(WEIGHTS_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {"weights": {}, "last_recalc": None, "last_recalc_ts": 0, "recalc_count": 0, "history": []}


def save_weights(data):
    os.makedirs(os.path.dirname(WEIGHTS_PATH), exist_ok=True)
    with open(WEIGHTS_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    # Best-effort Redis mirror — this is what the deploy pick reads.
    compact = json.dumps({
        "weights": data["weights"],
        "lifts": data.get("lifts") or {},
        "last_recalc": data["last_recalc"],
        "outcome_basis": data["outcome_basis"],
        "weight_scope": data["weight_scope"],
        "by_mode": data["by_mode"],
    })
    run_command(f"redis-cli set \"{REDIS_WEIGHTS_KEY}\" '{compact}'")


def load_recent_closes(cash_basis=False):
    if not os.path.exists(CLOSES_PATH):
        return []
    cutoff = time.time() - WINDOW_DAYS * 86400
    records = {}
    with open(CLOSES_PATH, encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("dry_run"):
                continue
            if not isinstance(rec.get("signal"), dict):
                continue  # pre-snapshot records can't be attributed
            if (rec.get("ts") or 0) < cutoff:
                continue
            if rec.get("position"):
                records[rec["position"]] = rec
    if cash_basis:
        return wallet_cash_closes(records)
    ledger = report(PROFILE_DIR)
    chains = {c["root_chain_id"]: c for c in ledger["chains"]}
    eligible = []
    matched = {root for group in ledger["rent_refund_groups"] for root in group["root_chain_ids"]}
    for group in ledger["rent_refund_groups"]:
        for root in group["root_chain_ids"]:
            chain = chains[root]
            # A recenter's combined cash cannot label each leg's entry signals.
            if len(chain["positions"]) != 1 or chain["positions"][0] not in records:
                continue
            bounds = refund_cash_bounds(group, chains, {root})
            if bounds is None:
                continue
            rec = {**records[chain["positions"][0]], "outcome_basis": OUTCOME_BASIS,
                   "cash_pnl_lower_sol": bounds[0] / 1e9, "cash_pnl_upper_sol": bounds[1] / 1e9}
            if outcome_sol(rec) is not None:
                eligible.append(rec)
    proofs = {}
    for proof in ledger.get("nonpositive_cash_upper_bounds", []):
        proofs.setdefault(proof['root_chain_id'], []).append(proof)
    for root, candidates in proofs.items():
        chain = chains.get(root)
        if root in matched or len(candidates) != 1 or chain is None or len(chain['positions']) != 1:
            continue
        position = chain['positions'][0]
        upper = cash_sign_upper_bound(candidates[0], chain, time.time())
        if position in records and upper is not None:
            eligible.append({**records[position], "outcome_basis": UPPER_ONLY_BASIS,
                             "cash_pnl_lower_sol": None, "cash_pnl_upper_sol": upper/1e9})
    return eligible


def wallet_cash_closes(records):
    """Closes whose wallet cash is fully linked; every other close is unmeasured
    and left out of the learner rather than counted at 0."""
    # This module's own PROFILE_DIR: it runs as __main__ via the profile path.
    cash = load_realized(REALIZED_PATH, with_cash=True)
    eligible = []
    for position, rec in records.items():
        got = cash.get(position) or {}
        if got.get("cash_basis") != "wallet":
            continue
        rec = {**rec, "outcome_basis": WALLET_CASH_BASIS,
               "cash_pnl_lower_sol": got.get("cash_realized_sol"),
               "cash_pnl_upper_sol": got.get("cash_realized_sol")}
        if outcome_sol(rec) is not None:
            eligible.append(rec)
    return eligible


def outcome_sol(rec):
    # Classification only; shared fees and upper-only proofs are not exact PnL.
    lower, upper = rec.get("cash_pnl_lower_sol"), rec.get("cash_pnl_upper_sol")
    if rec.get("outcome_basis") == UPPER_ONLY_BASIS:
        return (float(upper) if lower is None and type(upper) in (int, float)
                and math.isfinite(upper) and upper <= 0 else None)
    if rec.get("outcome_basis") == WALLET_CASH_BASIS:
        # Exact, not a bound: a zero is a measured breakeven and reads as a loss,
        # the same side the bounded path puts a non-positive upper bound on.
        return (float(lower) if lower == upper and type(lower) in (int, float)
                and not isinstance(lower, bool) and math.isfinite(lower) else None)
    if (rec.get("outcome_basis") not in (OUTCOME_BASIS, REFUND_BASIS)
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                   for v in (lower, upper)) or lower > upper):
        return None
    return float(lower) if lower > 0 else float(upper) if upper <= 0 else None


def numeric_lift(signal, wins, losses):
    """Signed separation between winners and losers on one signal, in [-1, 1].

    Positive = winners carried a higher value, which for every signal in
    SIGNAL_NAMES is the direction the pick already rewards. Negative is a real
    and useful answer (the attribute anti-predicts), so the sign is never
    discarded. Returns None when the window cannot support a read."""
    win_vals = [float(r["signal"][signal]) for r in wins
                if type(r["signal"].get(signal)) in (int, float) and math.isfinite(r["signal"][signal])]
    loss_vals = [float(r["signal"][signal]) for r in losses
                 if type(r["signal"].get(signal)) in (int, float) and math.isfinite(r["signal"][signal])]
    if not win_vals or not loss_vals or len(win_vals) + len(loss_vals) < MIN_SAMPLES:
        return None
    all_vals = win_vals + loss_vals
    lo, hi = min(all_vals), max(all_vals)
    if hi == lo:
        return 0.0
    norm = lambda v: (v - lo) / (hi - lo)
    win_mean = sum(map(norm, win_vals)) / len(win_vals)
    loss_mean = sum(map(norm, loss_vals)) / len(loss_vals)
    return win_mean - loss_mean


def target_weight(lift):
    """Where this lift says the weight belongs, independent of where it is now.

    `lift is None` means the window produced no read for that signal, which is
    evidence of nothing rather than evidence against — so the target is
    neutral and the weight drifts back to 1.0 instead of holding whatever it
    last happened to reach."""
    target = 1.0 if lift is None else 1.0 + LIFT_GAIN * lift
    return max(WEIGHT_FLOOR, min(WEIGHT_CEILING, target))


def ranking_weight_context(data, mode=None):
    """Select the same mode evidence for the AI picker and deterministic ranker."""
    if not isinstance(data, dict):
        return None
    selected = data
    scope = "legacy_global"
    if data.get("weight_scope") == WEIGHT_SCOPE and mode is not None:
        groups = data.get("by_mode")
        selected = groups.get(mode, {}) if isinstance(groups, dict) else {}
        if not isinstance(selected, dict) or selected.get("status") != "measured":
            selected = {}
        scope = WEIGHT_SCOPE
    weights = selected.get("weights", selected) if scope == "legacy_global" else selected.get("weights", {})
    if not isinstance(weights, dict):
        weights = {}
    weights = {name: float(value) for name, value in weights.items()
               if name in SIGNAL_NAMES and type(value) in (int, float)
               and math.isfinite(value) and WEIGHT_FLOOR <= value <= WEIGHT_CEILING}
    lifts = selected.get("lifts") or {}
    if not isinstance(lifts, dict):
        lifts = {}
    return dict(weights=weights, lifts={name: value for name, value in lifts.items()
                if name in SIGNAL_NAMES and (value is None or type(value) in (int, float) and math.isfinite(value))},
                mode=mode, weight_scope=scope, outcome_basis=data.get("outcome_basis"),
                last_recalc=data.get("last_recalc"), status=selected.get("status", "legacy" if scope == "legacy_global" else "insufficient_samples"))


def mode_weights(recent, previous):
    """Fit each mode independently; never seed a new mode from pooled history."""
    result = {}
    previous = previous if isinstance(previous, dict) else {}
    for mode in MODES:
        records = [r for r in recent if r.get("mode") == mode]
        wins = [r for r in records if outcome_sol(r) > 0]
        losses = [r for r in records if outcome_sol(r) <= 0]
        bucket = dict(window_size=len(records), wins=len(wins), losses=len(losses),
                      status="insufficient_samples", weights={}, lifts={})
        if len(records) >= MIN_SAMPLES and wins and losses:
            lifts = {name: numeric_lift(name, wins, losses) for name in SIGNAL_NAMES}
            if any(v is not None for v in lifts.values()):
                prior_context = ranking_weight_context(previous.get(mode))
                old = prior_context["weights"] if prior_context else {}
                weights = {}
                for name, lift in lifts.items():
                    prior = old.get(name, 1.0)
                    if type(prior) not in (int, float) or not math.isfinite(prior) or not WEIGHT_FLOOR <= prior <= WEIGHT_CEILING:
                        prior = 1.0
                    weights[name] = round(prior + SMOOTHING * (target_weight(lift)-prior), 3)
                bucket.update(status="measured", weights=weights,
                              lifts={k:None if v is None else round(v, 4) for k,v in lifts.items()})
        result[mode] = bucket
    return result


def recalculate(quiet=False, cash_basis=False):
    data = load_weights()
    weights = data.get("weights") or {}
    dropped = [name for name in RETIRED_SIGNALS if name in weights]
    for name in dropped:
        del weights[name]
    for name in SIGNAL_NAMES:
        weights.setdefault(name, 1.0)

    basis = WALLET_CASH_BASIS if cash_basis else OUTCOME_BASIS
    recent = load_recent_closes(cash_basis=cash_basis)
    wins = [r for r in recent if outcome_sol(r) > 0]
    losses = [r for r in recent if outcome_sol(r) <= 0]
    if len(recent) < MIN_SAMPLES or not wins or not losses:
        if not quiet:
            print(f"Skipping recalc: {len(recent)} attributable closes in {WINDOW_DAYS}d "
                  f"(need >= {MIN_SAMPLES} with both wins and losses)")
        return False

    lifts = {signal: numeric_lift(signal, wins, losses) for signal in SIGNAL_NAMES}
    if all(v is None for v in lifts.values()):
        # A total read failure is an outage, not a verdict — decaying every
        # weight to neutral here would let one bad window erase the learning.
        if not quiet:
            print("Skipping recalc: no signal had enough samples")
        return False

    changes = []
    for signal in SIGNAL_NAMES:
        lift = lifts[signal]
        prev = weights[signal]
        nxt = round(prev + SMOOTHING * (target_weight(lift) - prev), 3)
        if nxt != prev:
            changes.append({
                "signal": signal, "from": prev, "to": nxt,
                "lift": None if lift is None else round(lift, 3),
            })
            weights[signal] = nxt

    now = time.time()
    data["weights"] = weights
    data["outcome_basis"] = basis
    previous_modes = data.get("by_mode") or {}
    data["by_mode"] = mode_weights(recent, previous_modes)
    data["weight_scope"] = WEIGHT_SCOPE
    # Published so the daily proposal job can read WHY a weight sits where it
    # does. A weight alone cannot distinguish "no evidence" from "evidence of
    # no effect" — both land near 1.0 — and an agent proposing thresholds off
    # that ambiguity proposes noise.
    data["lifts"] = {k: (None if v is None else round(v, 4)) for k, v in lifts.items()}
    data["last_recalc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    data["last_recalc_ts"] = int(now)
    data["recalc_count"] = (data.get("recalc_count") or 0) + 1
    if changes or dropped or data["by_mode"] != previous_modes:
        entry = {
            "timestamp": data["last_recalc"],
            "changes": changes,
            "window_size": len(recent),
            "wins": len(wins),
            "losses": len(losses),
            "outcome_basis": basis,
            "by_mode": data["by_mode"],
        }
        if dropped:
            entry["retired"] = dropped
        data.setdefault("history", []).append(entry)
        data["history"] = data["history"][-20:]
    save_weights(data)

    if not quiet:
        if dropped:
            print(f"Retired {len(dropped)} unapplied signal(s): {', '.join(dropped)}")
        print(f"Recalculated from {len(recent)} closes ({len(wins)}W/{len(losses)}L): "
              f"{len(changes)} weight(s) adjusted")
        for c in changes:
            lift = "no read" if c["lift"] is None else f"lift {c['lift']:+.3f}"
            print(f"  {c['signal']}: {c['from']} -> {c['to']} ({lift})")
    return True


def main():
    parser = argparse.ArgumentParser(description="Recalculate darwinian signal weights")
    parser.add_argument("--quiet", action="store_true", help="suppress output (cron mode)")
    parser.add_argument("--force", action="store_true", help="ignore the recalc-interval guard")
    parser.add_argument("--show", action="store_true", help="print current weights and exit")
    parser.add_argument("--cash-basis", action="store_true",
                        help="learn from wallet cash (close SOL + swap proceeds) per position "
                             "instead of the default proved cash-sign bounds")
    cli = parser.parse_args()

    if cli.show:
        data = load_weights()
        if data.get("weight_scope") == WEIGHT_SCOPE:
            for mode in MODES:
                context = ranking_weight_context(data, mode)
                print(f"{mode}: {context['status']}")
                for name, weight in sorted(context['weights'].items()):
                    print(f"  {name:<24} {weight:>6.3f} lift={context['lifts'].get(name)}")
            print(f"last_recalc: {data.get('last_recalc') or 'never'} "
                  f"(recalc_count {data.get('recalc_count') or 0})")
            return
        weights = data.get("weights") or {}
        lifts = data.get("lifts") or {}
        # Weight and lift side by side: a weight near 1.0 is either an
        # unmeasured signal or a measured-and-irrelevant one, and only the lift
        # column separates the two.
        for name in sorted(weights):
            lift = lifts.get(name)
            shown = "  (no read)" if lift is None else f"  (lift {lift:+.4f})"
            retired = "  [RETIRED — not applied by the pick]" if name in RETIRED_SIGNALS else ""
            print(f"{name:<24} {weights[name]:>6.3f}{shown}{retired}")
        print(f"last_recalc: {data.get('last_recalc') or 'never'} "
              f"(recalc_count {data.get('recalc_count') or 0})")
        return

    if not cli.force:
        data = load_weights()
        last = data.get("last_recalc_ts") or 0
        basis = WALLET_CASH_BASIS if cli.cash_basis else OUTCOME_BASIS
        if (data.get("outcome_basis") == basis and data.get("weight_scope") == WEIGHT_SCOPE
                and time.time() - last < RECALC_GUARD_SECS):
            if not cli.quiet:
                print(f"Recalc guard: last run {int((time.time() - last) / 60)}m ago "
                      f"(interval {RECALC_GUARD_SECS // 3600}h). Use --force to override.")
            return

    recalculate(quiet=cli.quiet, cash_basis=cli.cash_basis)


if __name__ == "__main__":
    main()
