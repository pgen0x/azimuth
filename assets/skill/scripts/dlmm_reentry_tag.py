"""Same-mint re-entry tag: measurement only, never a gate.

The monitor already cools a mint after every close (2h dump-class, 1h other,
24h/72h on repeat losses). Whether a LONGER cooldown after a loss close pays
is open: the history says re-entries 2-6h after a loss were not worse, but
the sample is small. This tags each new entry with what preceded it on the
same base mint, so `dlmm_stats.py --reentry` can judge the cohort over time:

    signal.reentry = {"prior_close_h": 2.02, "prior_loss_class": true,
                      "prior_mark_negative": true}

Only a prior close within REENTRY_LOOKBACK_S gets a tag; no prior close (or
an unreadable journal) means no tag, never a zero.
"""
import json
import math
import os

REENTRY_LOOKBACK_S = 24 * 3600
TAIL_BYTES = 4 * 1024 * 1024
# Loss-class close reasons (substring, lowercase). Fast-out and rug exits
# carry "dump"; stop-loss, giveback and thin liquidity are named.
LOSS_CLASS_KEYWORDS = ("dump", "fast-out", "rug velocity", "stop-loss", "stop_loss",
                       "giveback", "thin pool")
# Cohort for the adopt rule (dlmm_stats.py --reentry).
COHORT_MAX_H = 6.0


def _finite(v):
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)


def last_close(path, mint, now, lookback_s=REENTRY_LOOKBACK_S):
    """Newest non-dry-run close row for `mint` within the lookback, else None."""
    if not mint:
        return None
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - TAIL_BYTES))
            raw = f.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    best = None
    for line in raw.splitlines():
        if mint not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (not isinstance(row, dict) or row.get("base_mint") != mint or row.get("dry_run")
                or not _finite(row.get("ts")) or not now - lookback_s <= row["ts"] <= now):
            continue
        if best is None or row["ts"] > best["ts"]:
            best = row
    return best


def reentry_tag(path, mint, now):
    """`signal.reentry` for a new entry on `mint`, or None."""
    row = last_close(path, mint, now)
    if row is None:
        return None
    reason = str(row.get("reason") or "").lower()
    pnl = row.get("pnl_sol")
    return {"prior_close_h": round((now - row["ts"]) / 3600, 2),
            "prior_loss_class": any(k in reason for k in LOSS_CLASS_KEYWORDS),
            "prior_mark_negative": bool(_finite(pnl) and pnl < 0)}


def in_cohort(tag):
    """Re-entry within COHORT_MAX_H of a loss-class close with a negative mark."""
    return (isinstance(tag, dict) and tag.get("prior_loss_class") is True
            and tag.get("prior_mark_negative") is True
            and _finite(tag.get("prior_close_h")) and 0 <= tag["prior_close_h"] <= COHORT_MAX_H)
