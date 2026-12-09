#!/usr/bin/env python3
"""DLMM fast-cycle scoreboard — a portfolio card for this bot.

The daily card is what an operator reads on a phone: closes and win rate, LP and
wallet-cash PnL, fees, avg hold, open positions, and (with DLMM_BASELINE_SOL) total
assets against a baseline. The --flag reports below hold the research detail.

Baseline row (Hermes profile env, values never live in this repo):
  DLMM_BASELINE_SOL            total assets (known_asset_subtotal_sol) at the baseline
  DLMM_BASELINE_FLOW_LAMPORTS  optional: that NAV row's external_flow_lamports; when set,
                               deposits/withdrawals since the baseline are netted out

Sources (all ground truth, no LLM):
  * memories/dlmm_realized.jsonl — per-position LP flows, filtered by close time
  * memories/dlmm_closes.jsonl — per-close hold times, modes, reasons
  * memories/dlmm_nav.jsonl — total assets for the optional baseline row
  * Redis                   — open positions

Usage:
  python3 dlmm_stats.py [--hours 24] [--send]
  python3 dlmm_stats.py --inventory-shadow
  python3 dlmm_stats.py --bot-band [--since YYYY-MM-DD]
  python3 dlmm_stats.py --two-neg [--since YYYY-MM-DD]
  python3 dlmm_stats.py --h24 [--since YYYY-MM-DD]
  python3 dlmm_stats.py --fee-gate [--since YYYY-MM-DD]
  python3 dlmm_stats.py --reentry [--since YYYY-MM-DD]
  python3 dlmm_stats.py --liq-up [--since YYYY-MM-DD]
  python3 dlmm_stats.py --thin-liq [--since YYYY-MM-DD]
"""
import argparse
import json
import os
import subprocess
import sys
import time

from dlmm_realized import apply_realized, load_realized
from dlmm_card import md_table
from tz_util import local_time_str

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(SCRIPT_DIR)))
from dlmm_redis_env import ensure_redis_auth  # noqa: E402
ensure_redis_auth(PROFILE_DIR)  # redis-cli children authenticate even outside the monitor loop


def redis_scard(key):
    try:
        # -e: an error reply (NOAUTH, WRONGTYPE) exits non-zero instead of printing as data.
        res = subprocess.run(["redis-cli", "-e", "scard", key], capture_output=True,
                             text=True, timeout=5)
        out = res.stdout.strip()
        return int(out) if res.returncode == 0 and out.isdigit() else None
    except Exception:
        return None  # unreadable is unknown, never an empty set


def load_closes(cutoff_ts):
    """Live (non-dry-run) journal closes since cutoff, uniform schema only —
    legacy free-text entries predate the fast-cycle work and lack hold times."""
    path = os.path.join(PROFILE_DIR, "memories", "dlmm_closes.jsonl")
    closes = []
    if not os.path.exists(path):
        return closes
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("dry_run") or rec.get("ts", 0) < cutoff_ts:
                continue
            if rec.get("pnl_sol") is None and rec.get("pnl_pct") is None:
                continue
            closes.append(rec)
    # The journal's pnl_sol is a mark, and a mark can be pure fiction: three
    # closes in the 2026-08-17..18 window booked full-size losses that the chain shows
    # was never lost. Prefer the reconciled on-chain flows wherever they exist
    # (dlmm_realized.py); rows it hasn't fetched keep the mark.
    return apply_realized(closes, os.path.join(PROFILE_DIR, "memories", "dlmm_realized.jsonl"))


def fmt_hold(minutes):
    if minutes is None:
        return "n/a"
    if minutes < 90:
        return f"{minutes:.0f}m"
    return f"{minutes / 60:.1f}h"


NAV_MAX_AGE_H = 6


def baseline_row(now):
    """("Total assets vs baseline", text), or None when DLMM_BASELINE_SOL is unset.

    Reads the newest usable dlmm_nav.jsonl row (the drawdown guard's own filter: complete wallet
    history, LP marks, no snapshot straddling a tx) and compares known_asset_subtotal_sol, never
    nav_sol, which one unquotable dust token nulls. With DLMM_BASELINE_FLOW_LAMPORTS (the row's
    external_flow_lamports when the baseline was taken) deposits/withdrawals since are removed."""
    raw = os.environ.get("DLMM_BASELINE_SOL", "").strip()
    if not raw:
        return None
    label = "Total assets vs baseline"
    try:
        baseline = float(raw)
    except ValueError:
        return label, "unknown (DLMM_BASELINE_SOL is not a number)"
    from dlmm_risk_guard import _tail_rows, acceptable
    for row in reversed(_tail_rows(os.path.join(PROFILE_DIR, "memories", "dlmm_nav.jsonl"))):
        got = acceptable(row, now)
        if got:
            break
    else:
        return label, "unknown (no usable NAV row)"
    equity, flow_sol = got
    age_h = (now - float(row["ts"])) / 3600
    if age_h > NAV_MAX_AGE_H:
        return label, f"unknown (newest NAV row {age_h:.0f}h old)"
    flow_raw = os.environ.get("DLMM_BASELINE_FLOW_LAMPORTS", "").strip()
    try:
        flow_delta = flow_sol - int(flow_raw) / 1e9 if flow_raw else None
    except ValueError:
        flow_delta = None
    if flow_delta is None:
        return label, f"{equity - baseline:+.4f} SOL ({equity:.4f} now, not flow-adjusted)"
    return label, f"{equity - baseline - flow_delta:+.4f} SOL ({equity:.4f} now, net of {flow_delta:+.4f} deposits)"


def build_card(hours):
    """The daily phone card: a title, a blank line, then one valid two-column table.

    Telegram renders a table only as its own block; a title line glued to it folds the whole
    table into one paragraph. Research detail (per-mode splits, root cash, NAV basis) lives in
    the --flag reports, not here."""
    now = time.time()
    cutoff = now - hours * 3600
    closes = load_closes(cutoff)

    f = lambda x: float(x or 0)
    # Portfolio pool totals are lifetime aggregates even with daysBack. A
    # recent lastClosedAt does not put every deposit in that pool in this window.
    flows = [r for r in load_realized(os.path.join(PROFILE_DIR, "memories", "dlmm_realized.jsonl")).values()
             if cutoff <= f(r.get("closed_at")) <= now]

    # Unreconciled exit marks are observations, not settled LP outcomes.
    reconciled = [c for c in closes if c.get("pnl_basis") == "realized"]
    wins = [c for c in reconciled if f(c.get("pnl_sol")) > 0]
    holds = [f(c.get("age_min")) for c in closes if c.get("age_min") is not None]
    pending = len(closes) - len(reconciled)

    if reconciled:
        closes_text = (f"{len(reconciled)} ({len(wins)}W/{len(reconciled) - len(wins)}L · "
                       f"{100.0 * len(wins) / len(reconciled):.0f}% win)")
        lp_text = f"{sum(f(c.get('pnl_sol')) for c in reconciled):+.4f} SOL"
    else:
        closes_text, lp_text = "0", "n/a"
    if pending:
        closes_text += f" + {pending} not yet reconciled"
    # Wallet-cash basis: close SOL + what the settlement swap actually paid. Only linked rows count.
    cashed = [c for c in reconciled if c.get("cash_basis") == "wallet" and c.get("cash_realized_sol") is not None]
    cash_text = (f"{sum(f(c.get('cash_realized_sol')) for c in cashed):+.4f} SOL "
                 f"({len(cashed)}/{len(reconciled)} closes measured)" if cashed
                 else f"unmeasured (0/{len(reconciled)} closes measured)")
    open_positions = redis_scard("sol:dlmm:active_positions")

    rows = [
        ("Closes", closes_text),
        ("LP PnL", lp_text),
        ("Wallet cash PnL", cash_text),
        ("Fees earned", f"{sum(f(r.get('fee_sol')) for r in flows):+.4f} SOL" if flows else "n/a"),
        ("Avg hold", fmt_hold(sum(holds) / len(holds) if holds else None)),
        ("Open positions", "unknown" if open_positions is None else str(open_positions)),
    ]
    baseline = baseline_row(now)
    if baseline:
        rows.append(baseline)
    lines = [f"📊 DLMM Scoreboard — last {hours}h · {local_time_str('%d %b %H:%M %Z')}", ""]
    lines += md_table(rows)
    lines += ["", "PnL counts reconciled closes only; wallet cash includes swap costs."]
    return "\n".join(lines)


def send_card(text):
    """Deliver via `hermes send` (same contract as dlmm_monitor.send_event_alert:
    script-side platform delivery, zero LLM, DLMM_ALERT_TARGET from profile .env)."""
    target = os.environ.get("DLMM_ALERT_TARGET", "telegram")
    if not target:
        return
    import tempfile
    path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as tf:
            tf.write(text)
            path = tf.name
        from dlmm_alerts import hermes_send_argv
        result = subprocess.run(hermes_send_argv(PROFILE_DIR) + ["-t", target, "-f", path, "-q"],
                                timeout=30, capture_output=True)
        if result.returncode != 0:
            detail = (result.stderr or b"").decode("utf-8", "replace").strip()[-200:]
            print(f"⚠️ Scoreboard SEND FAILED (exit {result.returncode}): {detail}", file=sys.stderr)
    except Exception as e:
        print(f"⚠️ Scoreboard delivery failed (non-fatal): {e}")
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=int, default=24, help="Lookback window (default 24)")
    ap.add_argument("--send", action="store_true", help="Also deliver the card via `hermes send`")
    ap.add_argument("--inventory-shadow", action="store_true",
                    help="Report the shadow inventory-share exit (dlmm_inventory_shadow) and exit")
    ap.add_argument("--bot-band", action="store_true",
                    help="Report pulse closes by entry bot-holder band (<25 / 25-30 / >=30) with the "
                         "PULSE_MAX_BOT_HOLDERS_PCT kill-rule verdict, and exit")
    ap.add_argument("--two-neg", action="store_true",
                    help="Report pulse closes the pre-V5 pool-cash two-loss rule would have blocked, with the "
                         "materiality-floor kill-rule verdict, and exit")
    ap.add_argument("--h24", action="store_true",
                    help="Report pulse closes admitted only by the relaxed pulse h24 downtrend bar "
                         "(PULSE_MAX_ENTRY_H24_DROP_PCT), with the kill-rule verdict, and exit")
    ap.add_argument("--h6", action="store_true",
                    help="Report pulse closes admitted only by the relaxed pulse h6 downtrend bar "
                         "(PULSE_MAX_ENTRY_H6_DROP_PCT, old -12), with the kill-rule verdict and tail test, and exit")
    ap.add_argument("--fee-gate", action="store_true",
                    help="Report pulse closes admitted below the old 0.05 fee/active-TVL bar "
                         "(PULSE_MIN_FEE_ACTIVE_TVL), with the kill-rule verdict and the overlap with "
                         "the h24 and two-neg cohorts, and exit")
    ap.add_argument("--reentry", action="store_true",
                    help="Report pulse re-entries <= 6h after a loss-class close on the same mint "
                         "(measurement for the post-loss cooldown), and exit")
    ap.add_argument("--liq-up", action="store_true",
                    help="Report pulse closes whose ticket was upsized on a deep pool (PULSE_LIQ_UP_USD), "
                         "with the kill-rule verdict, and exit")
    ap.add_argument("--thin-liq", action="store_true",
                    help="Report pulse candidates refused for thin live liquidity (PULSE_LIQ_MIN_USD): their "
                         "modelled price paths, the starvation check and the kill-rule verdict, and exit")
    ap.add_argument("--relaxed", choices=("conviction", "pvp", "h1"),
                    help="Report pulse closes admitted by one relaxed gate (gate relax step 1: conviction "
                         "floor, PvP conflict, h1 momentum), with the kill-rule verdict, the tail test and "
                         "the overlap with the other two, and exit")
    ap.add_argument("--exit-profile", choices=("p1",),
                    help="Report pulse closes on the P1 exit profile (PULSE_EXIT_PROFILE) against the last "
                         "30 days of legacy pulse closes, with the kill-rule verdict, and exit")
    ap.add_argument("--since", help="With --bot-band/--two-neg/--h24/--h6/--fee-gate/--reentry/--liq-up/--thin-liq/--relaxed/"
                                    "--exit-profile: only "
                                    "rows on or after this UTC date (YYYY-MM-DD)")
    cli = ap.parse_args()

    if cli.h6:
        from dlmm_cohort_report import h6_report
        print(h6_report(PROFILE_DIR, cli.since, apply_realized))
        return

    if cli.fee_gate:
        from dlmm_fee_gate import fee_gate_report
        print(fee_gate_report(PROFILE_DIR, cli.since, apply_realized))
        return

    if cli.exit_profile:
        from dlmm_cohort_report import exit_profile_report
        print(exit_profile_report(PROFILE_DIR, cli.exit_profile, cli.since, apply_realized))
        return

    if cli.relaxed:
        from dlmm_cohort_report import relaxed_report
        print(relaxed_report(PROFILE_DIR, cli.relaxed, cli.since, apply_realized))
        return

    if cli.thin_liq:
        from dlmm_cohort_report import thin_liq_report
        print(thin_liq_report(PROFILE_DIR, cli.since))
        return

    if cli.liq_up:
        from dlmm_cohort_report import liq_up_report
        print(liq_up_report(PROFILE_DIR, cli.since, apply_realized))
        return

    if cli.h24 or cli.reentry:
        from dlmm_cohort_report import h24_report, reentry_report
        print((h24_report if cli.h24 else reentry_report)(PROFILE_DIR, cli.since, apply_realized))
        return

    if cli.two_neg:
        from dlmm_two_neg_report import report as two_neg_report
        print(two_neg_report(PROFILE_DIR, cli.since, apply_realized))
        return

    if cli.bot_band:
        from dlmm_bot_band import report as bot_band_report
        print(bot_band_report(PROFILE_DIR, cli.since, apply_realized))
        return

    if cli.inventory_shadow:
        from dlmm_inventory_shadow import report as inventory_shadow_report
        print(inventory_shadow_report(PROFILE_DIR))
        return

    card = build_card(cli.hours)
    print(card)
    if cli.send:
        send_card(card)


if __name__ == "__main__":
    main()
