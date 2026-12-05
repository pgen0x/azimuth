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

Pulse 6h downtrend bar (2026-12-05): `PULSE_MAX_ENTRY_H6_DROP_PCT`, default OFF for
pulse (every other mode keeps -12). Unset, empty, `off` or `0` means off; a value in
(-100, 0) is the bar; anything else means the old -12 (the daemon logs it). The daemon
ships it as `pulse_h6_bar_pct` (0 = off), which wins over this process's env. A pulse
entry the old -12 bar would have refused carries `signal.downtrend_gate.h6_waived`
(with `h6_pct`); `dlmm_stats.py --h6` judges that cohort.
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


H6_ENV_KEY = "PULSE_MAX_ENTRY_H6_DROP_PCT"
OLD_H6_BAR = -12.0
H6_OFF = None  # the bar value meaning "no h6 gate"


def _go_float(raw):
    """strconv.ParseFloat semantics for env text: no surrounding spaces or underscores."""
    if not isinstance(raw, str) or raw != raw.strip() or "_" in raw:
        return None
    try:
        v = float(raw)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def parse_h6_bar(raw):
    """Env text -> bar or None (off), as config.getH6DropBar: unset, empty, "off" or a
    number equal to 0 -> off; a value in (-100, 0) -> that bar; anything else -> -12."""
    if raw is None or raw == "" or raw == "off":
        return H6_OFF
    v = _go_float(raw)
    if v == 0:
        return H6_OFF
    return v if v is not None and -100 < v < 0 else OLD_H6_BAR


def pulse_h6_bar(candidate=None, env=None):
    """The daemon's shipped bar (0 = off) for this candidate, else the env var, else off."""
    if isinstance(candidate, dict):
        shipped = candidate.get("pulse_h6_bar_pct")
        if type(shipped) in (int, float) and math.isfinite(shipped):
            if shipped == 0:
                return H6_OFF
            bar = parse_bar(shipped)
            if bar is not None:
                return bar
    env = os.environ if env is None else env
    return parse_h6_bar(env.get(H6_ENV_KEY))


def h6_bar(mode, candidate, default_bar, env=None):
    """The h6 bar this candidate is judged against (None = off): pulse's own, else the default."""
    return pulse_h6_bar(candidate, env) if mode == "pulse" else default_bar


def h6_waiver_tag(mode, h6, default_bar):
    """The `signal.downtrend_gate` fields for a pulse entry the old h6 bar would have refused."""
    if mode != "pulse" or isinstance(h6, bool) or not isinstance(h6, (int, float)) or not math.isfinite(h6):
        return None
    if h6 >= default_bar:
        return None
    return {"h6_waived": True, "h6_pct": round(float(h6), 1)}
