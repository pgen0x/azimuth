"""Pulse exit profile P1 (2026-12-04): meridian's exit engine on azimuth's own width and rails.

P1 = azimuth gates + 44-bin `sol_bidask` (unchanged) + these exits, all on the position's
SOL net PnL and evaluated each monitor tick (20 s):

- Take profit: close at >= +5%.
- Trailing: arms once the PnL has been >= +1.2% on 2 consecutive ticks (a confirmed peak),
  then closes on a 0.6 pp drop from the peak (a flat drop, not the legacy ratchet).
- Out of range for >= 5 min, on either side.
- Active bin more than 10 bins above the upper edge or below the lower edge: close at once.
- Price-leg stop loss at -4% (net PnL minus the position's unclaimed fees, as % of the
  deposit; the net PnL when the fees are unknown). It replaces the -8% hard SL for P1.
- Hard cap at 240 minutes. There is no 30-min low-yield check, no 60-min yield cap and no
  hold canary: the win-engine replay found a 60-min cap costs SOL (a position still in
  range keeps earning), and the live spec fixes the cap at 240 min.

Rails that stay, in the monitor: the emergency SL floor (SOUL SL - 3), rug velocity (m5 <=
-20%), the exit-side thin-liquidity floor, settlement verification, and on entry the risk
guard pause, ticket cap and thin-liquidity refusal. The legacy pulse rules that P1 drops,
because the replay that selected P1 ran without them: the peak-giveback stop, both fast-out
legs, both downtrend legs, fee-pace death, low yield, the OOR SOL-side profit lock and the
OOR recovery grace. (The fast-out variant, P3, traded SOL for a thinner tail.)

Every P1 close reason starts with "P1 " and is non-deferrable: an AI hold or an exit
indicator cannot postpone it, like the emergency rules.

The switch is `PULSE_EXIT_PROFILE` = `p1` (default) | `legacy`. Parsing matches the daemon:
trimmed, lower-cased; unset or empty means p1; anything else means legacy (the old rules).
The daemon ships it on each pulse candidate as `pulse_exit_profile`, which wins over the
pipeline's env. The entry journals it (`exit_profile`, and `signal.exit_profile`), so a
position keeps the profile it opened with when the switch flips; a position without one
(opened before P1) is legacy. `dlmm_stats.py --exit-profile p1` holds the kill rule.
"""
import os

ENV = "PULSE_EXIT_PROFILE"
P1 = "p1"
LEGACY = "legacy"
DEFAULT = P1
PROFILES = (P1, LEGACY)

TP_PCT = 5.0
TRAIL_ARM_PCT = 1.2
TRAIL_CONFIRM_TICKS = 2
TRAIL_DROP_PP = 0.6
OOR_MINUTES = 5.0
FAR_BINS = 10
SL_PRICE_LEG_PCT = -4.0
MAX_HOLD_MINUTES = 240.0
REASON_PREFIX = "P1 "


def parse_profile(raw):
    """Env text -> profile. Unset/empty -> p1; p1/legacy (any case, trimmed) -> it; else legacy."""
    if raw is None:
        return DEFAULT
    if not isinstance(raw, str):
        return LEGACY
    v = raw.strip().lower()
    if v == "":
        return DEFAULT
    return v if v in PROFILES else LEGACY


def entry_profile(candidate=None, env=None):
    """The profile a new pulse entry opens with: the daemon's shipped value, else the env."""
    shipped = candidate.get("pulse_exit_profile") if isinstance(candidate, dict) else None
    if isinstance(shipped, str) and shipped in PROFILES:
        return shipped
    env = os.environ if env is None else env
    return parse_profile(env.get(ENV))


def position_profile(meta):
    """The profile a position was opened with. Only a pulse position journaled as p1 is p1;
    a position without the field (opened before P1, or adopted blank) is legacy."""
    if not isinstance(meta, dict) or meta.get("mode") != "pulse":
        return LEGACY
    value = meta.get("exit_profile")
    if value is None:
        signal = meta.get("signal")
        value = signal.get("exit_profile") if isinstance(signal, dict) else None
    return P1 if value == P1 else LEGACY


def is_p1(meta):
    return position_profile(meta) == P1


def update_trailing(meta, pnl_pct):
    """Advance the P1 peak and the 2-tick arming count on `meta` (mutated). Returns
    (peak_pnl, armed). Once armed, the trailing stays armed for the position's life."""
    peak = max(float(meta.get("peak_pnl", 0.0) or 0.0), pnl_pct)
    ticks = int(meta.get("p1_arm_ticks", 0) or 0)
    ticks = ticks + 1 if pnl_pct >= TRAIL_ARM_PCT else 0
    armed = bool(meta.get("trailing_active", False)) or ticks >= TRAIL_CONFIRM_TICKS
    meta.update(peak_pnl=peak, p1_arm_ticks=ticks, trailing_active=armed)
    return peak, armed


def price_leg_pct(pnl_pct, unclaimed_fees_sol=None, size_sol=None):
    """Net PnL minus unclaimed fees as % of the deposit; the net PnL when either is unknown."""
    try:
        fees, size = float(unclaimed_fees_sol), float(size_sol)
    except (TypeError, ValueError):
        return pnl_pct
    if not (size > 0) or not (fees >= 0) or fees == float("inf"):
        return pnl_pct
    return pnl_pct - 100.0 * fees / size


def decide(pnl_pct, peak_pnl, armed, *, price_leg=None, active_bin=None, lower_bin=None,
           upper_bin=None, in_range=True, minutes_oor=None, token_side=False, age_minutes=0.0):
    """The P1 close reason for this tick, or None. Order: stop loss, far outside the range,
    take profit, trailing, OOR timeout, hard cap. Every reason starts with "P1 "."""
    leg = pnl_pct if price_leg is None else price_leg
    if leg <= SL_PRICE_LEG_PCT:
        return (f"P1 stop-loss (price leg {leg:+.2f}% <= {SL_PRICE_LEG_PCT:.1f}%, "
                f"net {pnl_pct:+.2f}%)")
    if active_bin is not None and upper_bin is not None and active_bin > upper_bin + FAR_BINS:
        return f"P1 far above range (active bin {active_bin} > upper {upper_bin} + {FAR_BINS})"
    if active_bin is not None and lower_bin is not None and active_bin < lower_bin - FAR_BINS:
        return f"P1 far below range dump exit (active bin {active_bin} < lower {lower_bin} - {FAR_BINS})"
    if pnl_pct >= TP_PCT:
        return f"P1 take-profit ({pnl_pct:+.2f}% >= +{TP_PCT:.1f}%)"
    if armed and peak_pnl - pnl_pct >= TRAIL_DROP_PP:
        return (f"P1 trailing take-profit (peak {peak_pnl:+.2f}%, now {pnl_pct:+.2f}%, "
                f"drop {peak_pnl - pnl_pct:.2f} >= {TRAIL_DROP_PP} pp)")
    if not in_range and minutes_oor is not None and minutes_oor >= OOR_MINUTES:
        side = "token-side dump exit" if token_side else "SOL side"
        return f"P1 out of range {minutes_oor:.1f}m >= {OOR_MINUTES:.0f}m ({side})"
    if age_minutes >= MAX_HOLD_MINUTES:
        return f"P1 max hold ({age_minutes:.0f}m >= {MAX_HOLD_MINUTES:.0f}m)"
    return None


def is_p1_reason(reason):
    return isinstance(reason, str) and reason.startswith(REASON_PREFIX)


def close_profile(rec):
    """The exit profile a close row was opened under (top-level field, else signal).
    A pulse row without one (every close journaled before P1) is legacy, as the monitor
    treats its position; a non-pulse row has no profile (None)."""
    if not isinstance(rec, dict):
        return None
    value = rec.get("exit_profile")
    if value is None and isinstance(rec.get("signal"), dict):
        value = rec["signal"].get("exit_profile")
    if value in PROFILES:
        return value
    return LEGACY if rec.get("mode") == "pulse" else None
