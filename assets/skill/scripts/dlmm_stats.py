#!/usr/bin/env python3
"""DLMM fast-cycle scoreboard — a portfolio card for this bot.

Computes the headline throughput metrics (positions/24h, avg hold, realized
profit, volume churned) plus the ones that actually decide
whether the fast-cycle rules earn: fees vs principal change, win rate, per-mode
breakdown, and rebalance-chain PnL per pool (the circuit-breaker's view).

Sources (all ground truth, no LLM):
  * memories/dlmm_realized.jsonl — per-position LP flows, filtered by close time
  * memories/dlmm_closes.jsonl — per-close hold times, modes, reasons
  * Redis                   — open positions, rebalance counters + PnL tallies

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
from dlmm_accounting import report as accounting_report
from tz_util import local_time_str

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(SCRIPT_DIR)))


def redis_get(key):
    try:
        out = subprocess.run(["redis-cli", "get", key], capture_output=True,
                             text=True, timeout=5).stdout.strip()
        return None if out in ("", "(nil)") else out
    except Exception:
        return None


def redis_keys(pattern):
    try:
        out = subprocess.run(["redis-cli", "keys", pattern], capture_output=True,
                             text=True, timeout=5).stdout.strip()
        return [k for k in out.splitlines() if k]
    except Exception:
        return []


def redis_scard(key):
    try:
        out = subprocess.run(["redis-cli", "scard", key], capture_output=True,
                             text=True, timeout=5).stdout.strip()
        return int(out) if out.isdigit() else 0
    except Exception:
        return 0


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


def build_card(hours):
    now = time.time()
    cutoff = now - hours * 3600
    closes = load_closes(cutoff)

    f = lambda x: float(x or 0)
    # Portfolio pool totals are lifetime aggregates even with daysBack. A
    # recent lastClosedAt does not put every deposit in that pool in this window.
    flows = [r for r in load_realized(os.path.join(PROFILE_DIR, "memories", "dlmm_realized.jsonl")).values()
             if cutoff <= f(r.get("closed_at")) <= now]
    api_pnl = sum(f(r.get("realized_sol")) for r in flows)
    api_fee = sum(f(r.get("fee_sol")) for r in flows)
    api_dep = sum(f(r.get("deposit_sol")) for r in flows)

    # Unreconciled exit marks are observations, not settled LP outcomes.
    reconciled = [c for c in closes if c.get("pnl_basis") == "realized"]
    wins = [c for c in reconciled if f(c.get("pnl_sol")) > 0]
    losses = [c for c in reconciled if f(c.get("pnl_sol")) <= 0]
    realized = sum(f(c.get("pnl_sol")) for c in reconciled)
    holds = [f(c.get("age_min")) for c in closes if c.get("age_min") is not None]
    avg_hold = sum(holds) / len(holds) if holds else None
    win_rate = 100.0 * len(wins) / len(reconciled) if reconciled else 0.0

    by_mode = {}
    for c in reconciled:
        m = c.get("mode") or "unknown"
        d = by_mode.setdefault(m, {"n": 0, "w": 0, "pnl": 0.0, "holds": []})
        d["n"] += 1
        d["w"] += 1 if f(c.get("pnl_sol")) > 0 else 0
        d["pnl"] += f(c.get("pnl_sol"))
        if c.get("age_min") is not None:
            d["holds"].append(f(c.get("age_min")))

    # Rebalance chains: one line per pool that re-centered recently (the count
    # key's 24h rolling TTL bounds this view regardless of --hours).
    chains = []
    for key in redis_keys("sol:dlmm:rebalance_count:*"):
        pool = key.rsplit(":", 1)[-1]
        cnt = redis_get(key)
        pnl = redis_get(f"sol:dlmm:rebalance_pnl:{pool}")
        chains.append((pool, int(cnt) if cnt and cnt.isdigit() else 0,
                       float(pnl) if pnl else 0.0))
    chains.sort(key=lambda c: c[2])

    open_positions = redis_scard("sol:dlmm:active_positions")

    ts_str = local_time_str("%d %b %H:%M %Z")
    lines = [
        f"📊 DLMM Scoreboard — last {hours}h · {ts_str}",
        "| Metric | Value |",
        "|--------|-------|",
        f"| Closes / unreconciled | {len(closes)} / {len(closes) - len(reconciled)} (unreconciled excluded from PnL/win rate) |",
        (f"| Reconciled LP closes | {len(reconciled)} ({len(wins)}W/{len(losses)}L · {win_rate:.0f}% win) |"
         if reconciled else "| Reconciled LP closes | Unmeasured |"),
        f"| Avg hold | {fmt_hold(avg_hold)} |",
        (f"| Reconciled journal LP PnL | {realized:+.4f} SOL |"
         if reconciled else "| Reconciled journal LP PnL | Unmeasured |"),
    ]
    # Same closes, wallet-cash basis: close SOL + the settlement swap's actual
    # proceeds. Only fully linked rows count; the rest are unmeasured, not 0.
    cashed = [c for c in reconciled if c.get("cash_basis") == "wallet"
              and c.get("cash_realized_sol") is not None]
    if cashed:
        cash_pnl = sum(f(c.get("cash_realized_sol")) for c in cashed)
        lp_same = sum(f(c.get("pnl_sol")) for c in cashed)
        gap = sum(f(c.get("swap_gap_sol")) for c in cashed)
        lines.append(f"| Wallet cash PnL (swap proceeds) | {cash_pnl:+.4f} SOL over {len(cashed)}/"
                     f"{len(reconciled)} reconciled closes (LP PnL on same closes {lp_same:+.4f}; "
                     f"swap gap {gap:+.4f}) |")
    else:
        lines.append(f"| Wallet cash PnL (swap proceeds) | Unmeasured: 0/{len(reconciled)} reconciled "
                     "closes linked to their swap (run dlmm_realized.py --cash) |")
    if flows:
        lines += [
            f"| Cached LP PnL / fees / principal change | {api_pnl:+.4f} / {api_fee:+.4f} / {api_pnl - api_fee:+.4f} SOL |",
            f"| Deposits recycled | {api_dep:.2f} SOL across {len(flows)} cached closes |",
            "| Basis | Position flows; excludes wallet swap/gas costs; principal change is not HODL-relative IL |",
        ]
    else:
        lines.append("| Cached LP flows | n/a (run dlmm_realized.py to reconcile this window) |")
    try:
        accounting = accounting_report(PROFILE_DIR, now)
        groups = [g for g in accounting.get("rent_refund_groups", [])
                  if cutoff <= g["first_activity"] <= g["last_activity"] <= now]
        if groups:
            # Groups are disjoint in accounting; count each shared refund once.
            cash = sum(g["cash_with_matched_refunds_sol"] for g in groups)
            roots = {root for g in groups for root in g["root_chain_ids"]}
            lines.append(f"| Settled root cash + matched refunds (subset) | {cash:+.9f} SOL · {len(roots)} roots |")
        else:
            lines.append("| Settled root cash + matched refunds (subset) | Unmeasured: no complete matched groups in window |")
        lines.append("| Cash basis | Whole root lifetimes inside window; includes network/cleanup fees; excludes open, carry-in and unmatched roots. Overlaps LP PnL; do not add. Not wallet-wide profit or win rate. |")
        nav = accounting.get("nav_sol")
        change = accounting.get("flow_adjusted_wealth_change_sol")
        lines.append(f"| Marked wallet NAV | {nav:.6f} SOL |" if nav is not None else "| Marked wallet NAV | Unmeasured: missing/stale asset marks |")
        lines.append(f"| Wealth change since first valid NAV mark (external flows removed) | {change:+.6f} SOL |" if change is not None else "| Flow-adjusted wealth change | Unmeasured: wallet coverage/classification incomplete |")
        lines.append("| NAV basis | Native SOL + SPL liquidation quotes + LP marks + refundable rent; not a realized return |")
    except Exception:
        lines.append("| Wallet cash / NAV | Unavailable: accounting evidence could not be read |")
    lines.append(f"| Open positions | {open_positions} |")

    for m in ("turnover", "pulse", "casual", "multiday", "unknown"):
        d = by_mode.get(m)
        if not d:
            continue
        mh = sum(d["holds"]) / len(d["holds"]) if d["holds"] else None
        lines.append(f"| {m} | {d['n']} reconciled LP closes · {d['w']}W · {d['pnl']:+.4f} SOL · hold {fmt_hold(mh)} |")

    if chains:
        lines.append("")
        lines.append("♻️ Pool rebalance counters (rolling TTL; LP marks, not root-chain net PnL):")
        for pool, cnt, pnl in chains:
            lines.append(f"- {pool[:8]}… ×{cnt} · {pnl:+.4f} SOL")
    if not closes and not chains:
        lines.append("")
        lines.append("No closes in window — nothing traded or everything still open.")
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
