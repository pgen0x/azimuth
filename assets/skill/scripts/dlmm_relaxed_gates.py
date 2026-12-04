"""Pulse gate relaxation, step 1 (2026-12-04): conviction floor, PvP conflict, h1 momentum.

Three pipeline gates removed pulse supply without removing a loss tail: in the gate
decomposition replay every relaxed cohort earned about what today's passers earn per
close, with an unchanged worst-5%. Pulse relaxes them; every other mode is unchanged.

- Conviction floor: `PULSE_CONVICTION_FLOOR` (default 0, was 30). The floor stops
  removing candidates; the ranking and the risk-scaled ticket (still anchored at 30)
  are unchanged. Unset or empty means 0; malformed or outside [0, 100] means the old 30.
- PvP conflict (`check_pvp_conflict`): `PULSE_PVP_REJECT` (default false). The check
  still runs and its result is journaled; it only rejects when true. Parsing matches
  Go's strconv.ParseBool; anything else keeps false.
- h1 momentum: `PULSE_MAX_ENTRY_H1_DROP` (default off, was -15). Unset, empty, `off`
  or `0` means off; a value in (-100, 0) restores that bar; anything else means the
  old -15.

The daemon ships each value on every pulse candidate (`pulse_conviction_floor`,
`pulse_pvp_reject`, `pulse_h1_bar_pct` with 0 = off), and a valid shipped value wins
over this process's env: an agent-run pipeline reads the Hermes profile env.

An entry the old rule would have refused carries `signal.relaxed`:
  {"conviction_below_old_floor": {"score": s, "old_floor": 30.0},
   "pvp": {"conflict": true},
   "h1": {"h1_pct": h1, "old_bar_pct": -15.0}}
`dlmm_stats.py --relaxed [conviction|pvp|h1]` judges each cohort
(dlmm_cohort_report.relaxed_report).
"""
import math
import os

CONVICTION_ENV = "PULSE_CONVICTION_FLOOR"
PVP_ENV = "PULSE_PVP_REJECT"
H1_ENV = "PULSE_MAX_ENTRY_H1_DROP"

DEFAULT_CONVICTION_FLOOR = 0.0
OLD_CONVICTION_FLOOR = 30.0
DEFAULT_PVP_REJECT = False
OLD_H1_BAR = -15.0
H1_OFF = None  # the bar value meaning "no h1 gate"

GATES = ("conviction", "pvp", "h1")
TAG_KEYS = {"conviction": "conviction_below_old_floor", "pvp": "pvp", "h1": "h1"}

_TRUE = {"1", "t", "T", "TRUE", "true", "True"}
_FALSE = {"0", "f", "F", "FALSE", "false", "False"}


def _number(value):
    """A finite float from a number or a Go-parseable string, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        # strconv.ParseFloat refuses surrounding spaces and digit underscores.
        if not value or value != value.strip() or "_" in value:
            return None
        try:
            value = float(value)
        except ValueError:
            return None
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    return float(value)


def parse_conviction_floor(raw):
    """Env text -> floor. Unset/empty -> 0; malformed or outside [0, 100] -> the old 30."""
    if raw is None or raw == "":
        return DEFAULT_CONVICTION_FLOOR
    v = _number(raw)
    return v if v is not None and 0 <= v <= 100 else OLD_CONVICTION_FLOOR


def parse_pvp_reject(raw):
    """Env text -> bool, as Go's getbool: unset, empty or malformed keeps false."""
    if raw in _TRUE:
        return True
    return False if raw in _FALSE else DEFAULT_PVP_REJECT


def parse_h1_bar(raw):
    """Env text -> bar or None (off). Unset/empty/off/0 -> off; (-100, 0) -> bar; else -15."""
    if raw is None or raw == "" or raw == "off":
        return H1_OFF
    v = _number(raw)
    if v == 0:
        return H1_OFF
    return v if v is not None and -100 < v < 0 else OLD_H1_BAR


def _shipped(candidate, key):
    return candidate.get(key) if isinstance(candidate, dict) else None


def conviction_floor(candidate=None, env=None):
    """The pulse conviction floor: the daemon's shipped value, else the env, else 0."""
    shipped = _shipped(candidate, "pulse_conviction_floor")
    v = _number(shipped) if not isinstance(shipped, str) else None
    if v is not None and 0 <= v <= 100:
        return v
    env = os.environ if env is None else env
    return parse_conviction_floor(env.get(CONVICTION_ENV))


def pvp_reject(candidate=None, env=None):
    """Whether a pulse PvP conflict still rejects: the daemon's value, else the env, else false."""
    v = _shipped(candidate, "pulse_pvp_reject")
    if isinstance(v, bool):
        return v
    env = os.environ if env is None else env
    return parse_pvp_reject(env.get(PVP_ENV))


def h1_bar(candidate=None, env=None):
    """The pulse h1 bar, or None when the gate is off. The daemon ships 0 for off."""
    shipped = _shipped(candidate, "pulse_h1_bar_pct")
    v = _number(shipped) if not isinstance(shipped, str) else None
    if v == 0:
        return H1_OFF
    if v is not None and -100 < v < 0:
        return v
    env = os.environ if env is None else env
    return parse_h1_bar(env.get(H1_ENV))


def add_tag(candidate, gate, value):
    """Record `value` under candidate["relaxed"][TAG_KEYS[gate]]."""
    candidate.setdefault("relaxed", {})[TAG_KEYS[gate]] = value


def conviction_tag(score):
    """The tag for a pulse score the old 30 floor would have refused, else None."""
    v = _number(score) if not isinstance(score, str) else None
    if v is None or v >= OLD_CONVICTION_FLOOR:
        return None
    return {"score": round(v, 1), "old_floor": OLD_CONVICTION_FLOOR}


def h1_tag(h1, bar):
    """The tag for a pulse h1 below the old -15 bar that `bar` (None = off) admits, else None."""
    v = _number(h1) if not isinstance(h1, str) else None
    if v is None or v >= OLD_H1_BAR or (bar is not None and v < bar):
        return None
    return {"h1_pct": round(v, 1), "old_bar_pct": OLD_H1_BAR}


def in_cohort(rec, gate):
    """Whether a close row's entry signal carries the relaxed tag for `gate`."""
    signal = rec.get("signal") if isinstance(rec, dict) else None
    relaxed = signal.get("relaxed") if isinstance(signal, dict) else None
    return isinstance(relaxed, dict) and isinstance(relaxed.get(TAG_KEYS[gate]), dict)
