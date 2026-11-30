"""Pulse 24h downtrend bar: the pipeline's half of PULSE_MAX_ENTRY_H24_DROP_PCT.

The pipeline's downtrend gate rejects a candidate whose 24h price change is
below a bar. Every mode used -25 until 2026-11-30. Pulse now uses -50
(default): in a back-check, pulse h24 rejects between -50 and -25 showed no
loss tail, while the tail sat below -50. h6 and every other mode are unchanged.

The daemon ships the bar on each pulse candidate (`pulse_h24_bar_pct`), so the
pipeline judges with the daemon's number even when the Hermes agent runs it
under another environment. Without that field the pipeline reads the same env
var, then the default. Parsing matches config.go: unset, malformed or outside
(-100, 0) means -50.

A pulse entry the old -25 bar would have refused carries
`signal.downtrend_gate = {"h24_waived": true, "h24_pct": <h24>}`;
`dlmm_stats.py --h24` judges that cohort (dlmm_cohort_report.py).
"""
import math
import os

ENV_KEY = "PULSE_MAX_ENTRY_H24_DROP_PCT"
DEFAULT_PULSE_H24_BAR = -50.0


def parse_bar(value):
    """A bar in (-100, 0), else None. Same rule as meteora.ValidH24DropBar."""
    if isinstance(value, bool):
        return None
    # strconv.ParseFloat (config.go) refuses surrounding spaces and digit
    # underscores that Python's float() accepts; refuse them too so an odd env
    # value never resolves to different bars in the daemon and the pipeline.
    if isinstance(value, str) and (value != value.strip() or "_" in value):
        return None
    try:
        bar = float(value)
    except (TypeError, ValueError):
        return None
    return bar if math.isfinite(bar) and -100 < bar < 0 else None


def pulse_h24_bar(candidate=None, env=None):
    """The daemon's bar for this candidate, else the env var, else -50."""
    if isinstance(candidate, dict):
        bar = parse_bar(candidate.get("pulse_h24_bar_pct"))
        if bar is not None:
            return bar
    env = os.environ if env is None else env
    bar = parse_bar(env.get(ENV_KEY))
    return DEFAULT_PULSE_H24_BAR if bar is None else bar


def h24_bar(mode, candidate, default_bar, env=None):
    """The h24 bar this candidate is judged against: pulse's own, else the mode default."""
    return pulse_h24_bar(candidate, env) if mode == "pulse" else default_bar


def waiver_tag(mode, h24, default_bar):
    """`signal.downtrend_gate` for a pulse entry admitted only by the relaxed bar."""
    if mode != "pulse" or isinstance(h24, bool) or not isinstance(h24, (int, float)) or not math.isfinite(h24):
        return None
    if h24 >= default_bar:
        return None
    return {"h24_waived": True, "h24_pct": round(float(h24), 1)}
