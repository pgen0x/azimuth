#!/usr/bin/env python3
"""Kill-rule report for the pool-cash two-loss materiality floor (rule V5).

Since 2026-11-26 `pool_cash_two_negative` counts a close as a loss only when
it lost at least 0.002 SOL or 0.5% of its deposit, and a proved streak blocks
for 7d after the newer loss (dlmm_pool_cash_gate.py). Entries the old rule
(any negative sign, no decay) would have refused carry
`signal.pool_cash_gate = {"v0_would_block": true}`. The monitor copies
`signal` onto the close row, and a re-center child inherits its root entry's
tag through `root_chain_id`.

Report (`dlmm_stats.py --two-neg [--since YYYY-MM-DD]`): pulse closes split
into the loosened cohort (v0_would_block) and every other pulse close, with
realized and wallet-cash SOL, mean per close and a pool-clustered bootstrap
CI. Kill rule on the cohort: REVERT on any single close below -0.03 SOL, or,
after >= 15 realized closes, when the mean per close is < 0 AND the CI upper
bound is < 0. Revert = set TWO_NEG_FLOOR_LAMPORTS = 1 and
TWO_NEG_FLOOR_DIV = 2**62 in dlmm_pool_cash_gate.py (any negative sign counts
again); the 7d decay stays.
"""
from dlmm_cohort_report import (KILL_MIN_CLOSES, KILL_SINGLE_LOSS_SOL, cohort_report,  # noqa: F401
                                kill_verdict, signal_field, tag_cohorts as _tag)

COHORTS = ("v0_would_block", "other")


def is_waived(rec):
    gate = signal_field(rec, "pool_cash_gate")
    return isinstance(gate, dict) and gate.get("v0_would_block") is True


def tag_cohorts(closes):
    """Attach `_cohort` to each close: waived if it or its root entry was."""
    return _tag(closes, is_waived, COHORTS[0])


def report(profile_dir, since=None, apply_realized=None):
    return cohort_report(profile_dir, since, apply_realized, is_waived, COHORTS[0],
                         "Pool-cash two-loss floor (V5)",
                         "set TWO_NEG_FLOOR_LAMPORTS = 1 and TWO_NEG_FLOOR_DIV = 2**62 in "
                         "dlmm_pool_cash_gate.py (any negative sign counts again; the 7d decay stays).")
