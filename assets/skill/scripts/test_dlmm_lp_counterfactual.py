"""Pulse LP counterfactual (dlmm_lp_counterfactual.py): synthetic paths only."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dlmm_lp_counterfactual as cf  # noqa: E402

T0 = 2_000_000_000


def path(bins, step=100, every=60, start=T0):
    return [(start + i * every, b, step) for i, b in enumerate(bins)]


class Value(unittest.TestCase):
    def test_ladder_value(self):
        r = 1.01
        self.assertEqual(cf.position_value(0, 0, r), 1.0)              # at entry: all SOL
        self.assertEqual(cf.position_value(5, 0, r), 1.0)              # above the range: still all SOL
        self.assertEqual(cf.position_value(-1, 0, r), 1.0)             # sitting on bin 1: not crossed yet
        one = cf.position_value(-2, 0, r)                              # bin 1 crossed, one step under water
        self.assertAlmostEqual(one, 1 - (1 - r ** -1) / sum(range(1, 45)))
        deeper = [cf.position_value(-k, 0, r) for k in (1, 5, 20, 44, 60)]
        self.assertEqual(deeper, sorted(deeper, reverse=True))         # never gains on the way down


class Simulate(unittest.TestCase):
    def test_flat_path_earns_fees_for_the_full_hold(self):
        out = cf.simulate(path([100] * 31), T0)
        self.assertEqual((out["reason"], out["price_pct"], out["in_range_min"]), ("time", 0.0, 30.0))
        self.assertAlmostEqual(cf.net_pct(out), 0.84)
        self.assertAlmostEqual(cf.net_pct(out, 0.01), 0.30)           # the pool's own rate

    def test_pump_exits_at_zero_price_pnl(self):
        out = cf.simulate(path([100, 104, 111]), T0)
        self.assertEqual((out["reason"], out["price_pct"], out["minutes"]), ("pump", 0.0, 2.0))
        self.assertEqual(cf.simulate(path([100, 110] + [110] * 30), T0)["reason"], "time")  # +10 is not a pump

    def test_dump_hits_the_stop(self):
        out = cf.simulate(path([100, 90, 70, 50]), T0)
        self.assertEqual(out["reason"], "sl")
        self.assertLessEqual(out["price_pct"], cf.SL_PCT)

    def test_below_the_range_for_five_minutes(self):
        # bin step 10: 50 bins down is a small loss, so the stop does not fire first.
        out = cf.simulate(path([100] + [49] * 7, step=10), T0)
        self.assertEqual(out["reason"], "oor_down")
        self.assertGreater(out["price_pct"], cf.SL_PCT)
        self.assertAlmostEqual(out["minutes"], 6.0)                    # first below at 1 min, +5 min

    def test_sol_is_x_flips_the_axis(self):
        falling = path([100, 95, 89])                                  # token side up when SOL is X
        self.assertEqual(cf.simulate(falling, T0, sol_is_x=True)["reason"], "pump")
        self.assertLess(cf.simulate(path([100, 95] + [95] * 30), T0)["price_pct"], 0)

    def test_measurability(self):
        self.assertIsNone(cf.simulate([], T0))
        self.assertIsNone(cf.simulate(path([100] * 31, start=T0 + 200), T0))   # first sample too late
        self.assertIsNotNone(cf.simulate(path([100] * 31, start=T0 - 80), T0))  # 80 s early is fine
        self.assertIsNone(cf.simulate(path([100] * 17), T0))                    # ends before 60% of 30 min
        short = cf.simulate(path([100] * 19), T0)
        self.assertEqual((short["reason"], short["minutes"]), ("time_short", 18.0))
        mixed = path([100] * 10) + path([100] * 25, step=80, start=T0 + 600)
        self.assertIsNone(cf.simulate(sorted(mixed), T0))                       # bin step changed early

    def test_path_from_rows(self):
        rows = [{"pool": "P", "base_mint": "M", "status": "observed", "observed_at": T0 + 60, "active_bin": 2, "bin_step": 100},
                {"pool": "P", "base_mint": "M", "status": "observed", "observed_at": T0, "active_bin": 1, "bin_step": 100},
                {"pool": "P", "base_mint": "M", "status": "observed", "observed_at": T0, "active_bin": 1, "bin_step": 100},
                {"pool": "P", "base_mint": "X", "status": "observed", "observed_at": T0, "active_bin": 9, "bin_step": 100},
                {"pool": "P", "base_mint": "M", "status": "unmeasured", "observed_at": T0, "active_bin": 9, "bin_step": 100},
                {"pool": "P", "base_mint": "M", "status": "observed", "observed_at": "x", "active_bin": 9, "bin_step": 100},
                {"pool": "Q", "base_mint": "M", "status": "observed", "observed_at": T0, "active_bin": 9, "bin_step": 100}]
        self.assertEqual(cf.path_from_rows(rows, "P", "M"), [(T0, 1, 100), (T0 + 60, 2, 100)])


class FeeRates(unittest.TestCase):
    def test_own_rate_needs_sixty_held_minutes(self):
        closes = [{"position": "a", "mode": "pulse", "age_min": 40}, {"position": "b", "mode": "pulse", "age_min": 30},
                  {"position": "c", "mode": "pulse", "age_min": 50}, {"position": "d", "mode": "turnover", "age_min": 500},
                  {"position": "e", "mode": "pulse", "age_min": 90, "dry_run": True}]
        realized = [{"position": "a", "pool": "A", "fee_sol": 0.004, "deposit_sol": 1.0},
                    {"position": "b", "pool": "A", "fee_sol": 0.003, "deposit_sol": 1.0},
                    {"position": "c", "pool": "C", "fee_sol": 0.01, "deposit_sol": 1.0},
                    {"position": "d", "pool": "D", "fee_sol": 0.01, "deposit_sol": 1.0},
                    {"position": "e", "pool": "E", "fee_sol": 0.01, "deposit_sol": 1.0},
                    {"position": "a", "pool": "Z", "fee_sol": 0.01, "deposit_sol": 0}]
        self.assertEqual(cf.pool_fee_rates(closes, realized), {"A": 0.01})   # (0.4 + 0.3)% / 70 min


if __name__ == "__main__":
    unittest.main()
