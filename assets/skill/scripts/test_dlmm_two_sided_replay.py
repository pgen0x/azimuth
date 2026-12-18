"""Two-sided pulse replay (dlmm_two_sided_replay.py): synthetic paths only, no network."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dlmm_two_sided_replay as t  # noqa: E402

T0 = 2_000_000_000


def path(bins, step=100, every=60, start=T0):
    return [(start + i * every, b, step) for i, b in enumerate(bins)]


class Shape(unittest.TestCase):
    def test_bins_for_width(self):
        self.assertEqual(t.bins_for_width(10, 100), (10, 11))   # 1.01**10 >= 1.10, 1.01**-11 <= 0.90
        self.assertEqual(t.bins_for_width(35, 100), (31, 44))
        up, down = t.bins_for_width(20, 25)
        self.assertGreater(up, 70)

    def test_value_at_entry_is_the_deposit_split_30_70(self):
        v, tok = t.two_sided_value(0, 1.01, 10, 11)
        self.assertAlmostEqual(v, 1.0)
        self.assertAlmostEqual(tok, 0.30)

    def test_above_range_is_all_sol_with_a_locked_gain(self):
        v, tok = t.two_sided_value(11, 1.01, 10, 11)
        self.assertEqual(tok, 0.0)
        self.assertGreater(v, 1.0)
        self.assertAlmostEqual(v, t.two_sided_value(40, 1.01, 10, 11)[0])   # no more upside past the range

    def test_below_range_is_all_token_and_monotonic(self):
        vals = [t.two_sided_value(-k, 1.01, 10, 11) for k in (0, 3, 11, 12, 30)]
        self.assertEqual([v for v, _ in vals], sorted((v for v, _ in vals), reverse=True))
        v, tok = vals[-1]
        self.assertAlmostEqual(v, tok)

    def test_captures_part_of_a_pump_unlike_bidask(self):
        v, _ = t.two_sided_value(5, 1.01, 10, 11)
        self.assertGreater(v, 1.0)

    def test_bidask_token_value(self):
        self.assertEqual(t.bidask_token_value(0, 1.01), 0.0)
        self.assertGreater(t.bidask_token_value(-50, 1.01), 0.0)


class Simulate(unittest.TestCase):
    def test_flat_path_runs_to_the_cap_with_fees_minus_entry_cost(self):
        out = t.simulate_two_sided(path([0] * 241), T0, 10, fee_rate=0.01, entry_cost_pct=0.5)
        self.assertEqual(out["reason"], "time")
        self.assertAlmostEqual(out["in_range_min"], 240.0)
        self.assertAlmostEqual(out["net_pct"], 2.4 - 0.5)

    def test_pump_through_the_range_closes_above(self):
        out = t.simulate_two_sided(path([0, 4, 8, 12]), T0, 10, fee_rate=0.0)
        self.assertEqual(out["reason"], "above")
        self.assertGreater(out["net_pct"], 0)
        self.assertEqual(out["token_frac"], 0.0)

    def test_trailing_arms_at_5_and_closes_on_a_3pp_drop(self):
        bins = [0] + list(range(2, 30, 2)) + [29] * 3 + list(range(28, 0, -2))
        out = t.simulate_two_sided(path(bins), T0, 35, fee_rate=0.0)
        self.assertEqual(out["reason"], "trail")
        self.assertGreaterEqual(out["peak_pct"], t.TRAIL_ARM_PCT)
        self.assertLessEqual(out["net_pct"], out["peak_pct"] - t.TRAIL_DROP_PP + 1e-9)

    def test_slow_dump_hits_the_stop(self):
        out = t.simulate_two_sided(path([-k for k in range(0, 60)], every=120), T0, 10, fee_rate=0.0)
        self.assertEqual(out["reason"], "sl")
        self.assertLessEqual(out["net_pct"], t.SL_PCT)

    def test_rug_velocity_closes_at_once(self):
        out = t.simulate_two_sided(path([0, 0, -30], every=60), T0, 35, fee_rate=0.0)
        self.assertEqual(out["reason"], "rug")

    def test_no_start_sample_or_short_path_is_unmeasured(self):
        self.assertIsNone(t.simulate_two_sided(path([0] * 10, start=T0 + 600), T0, 10))
        self.assertIsNone(t.simulate_two_sided(path([0] * 30), T0, 10))    # 29 min of a 240 min hold

    def test_sol_is_x_flips_the_axis(self):
        up = t.simulate_two_sided(path([0, -4, -8, -12]), T0, 10, sol_is_x=True, fee_rate=0.0)
        self.assertEqual(up["reason"], "above")

    def test_fractional_ohlcv_bins(self):
        out = t.simulate_two_sided(path([0.0, 0.4, -0.3] + [0.1] * 240), T0, 10, fee_rate=0.0)
        self.assertEqual(out["reason"], "time")

    def test_bidask_baseline_matches_the_counterfactual(self):
        import dlmm_lp_counterfactual as cf
        p = path([100] * 31)
        self.assertAlmostEqual(t.simulate_bidask(p, T0)["net_pct"], cf.net_pct(cf.simulate(p, T0)))


class Entries(unittest.TestCase):
    def test_momentum_filter(self):
        self.assertTrue(t.momentum_ok(1.0, None))
        self.assertTrue(t.momentum_ok(1.0, -5.0))
        self.assertFalse(t.momentum_ok(1.0, -5.1))
        self.assertFalse(t.momentum_ok(0.0, 2.0))
        self.assertFalse(t.momentum_ok(None, 2.0))     # unknown h1 cannot prove positive momentum

    def test_entry_momentum_prefers_live_gates(self):
        e = {"signal": {"h1": 9.0, "entry_live_gates": {"h1_pct": -1.0, "m5_pct": 2.0}}}
        self.assertEqual(t.entry_momentum(e), (-1.0, 2.0))
        self.assertEqual(t.entry_momentum({"signal": {"h1": 3.0}}), (3.0, None))

    def test_swap_cost_scales_journaled_impact(self):
        e = {"signal": {"entry_live_gates": {"price_impact_pct": 1.0, "checked_deploy_sol": 0.5}}}
        self.assertAlmostEqual(t.swap_cost_pct(e, 0.15, 9.9, venue_fee=1.0), 1.3)
        self.assertAlmostEqual(t.swap_cost_pct({}, 0.15, 0.4, venue_fee=1.0), 1.4)

    def test_screen_passes_dedup_and_skip_live(self):
        rows = [{"source": "pipeline_batch_receipt", "mode": "pulse", "pool": "A", "ts": T0 + s}
                for s in (0, 600, 8000)]
        rows += [{"source": "pipeline_batch_receipt", "mode": "pulse", "pool": "B", "ts": T0},
                 {"source": "pipeline_batch_receipt", "mode": "turnover", "pool": "C", "ts": T0}]
        got = t.screen_passes(rows, [{"pool": "B", "deployed_at": T0 + 100}])
        self.assertEqual([(r["pool"], r["ts"] - T0) for r in got], [("A", 0), ("A", 8000)])


class Paths(unittest.TestCase):
    def test_ohlcv_path_and_momentum(self):
        candles = [{"timestamp": T0 + 300 * i, "close": 1.01 ** i} for i in range(20)]
        p = t.ohlcv_path(candles, 100)
        self.assertAlmostEqual(p[5][1] - p[0][1], 5.0)
        self.assertEqual(p[0][0], T0 + 300)
        h1, m5 = t.ohlcv_momentum(candles, T0 + 300 * 15)
        self.assertAlmostEqual(m5, 1.0)
        self.assertAlmostEqual(h1, (1.01 ** 12 - 1) * 100)
        self.assertEqual(t.ohlcv_momentum(candles[:1], T0 + 300 * 15), (None, None))

    def test_window_fits_one_datapi_call(self):
        s, e = t.window(T0 + 17)
        self.assertLessEqual(e - s, 7.5 * 3600)
        self.assertLessEqual(s, T0 - 3600)

    def test_datapi_caches_and_never_refetches(self):
        calls = []

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(req, timeout):
            calls.append(req.full_url)
            return Resp(json.dumps({"data": [{"timestamp": T0, "close": 1.0}]}).encode())

        with tempfile.TemporaryDirectory() as d:
            api = t.Datapi(d, rpm=6000, opener=opener, sleep=lambda s: None)
            self.assertEqual(len(api.candles("P", 1, 2)), 1)
            self.assertEqual(len(t.Datapi(d, opener=opener).candles("P", 1, 2)), 1)
        self.assertEqual(len(calls), 1)


class Verdict(unittest.TestCase):
    def test_promote_needs_all_three(self):
        rows = [dict(pool=f"p{i}", two=0.01, base=0.0) for i in range(20)]
        self.assertEqual(t.verdict(rows)[0], "PROMOTE")
        rows[0]["two"] = -0.07
        v, checks = t.verdict(rows)
        self.assertEqual(v, "NO")
        self.assertFalse(checks[2][1])
        self.assertEqual(t.verdict([])[0], "NO DATA")

    def test_summary(self):
        s = t.summary([dict(pool=f"p{i}", v=float(i)) for i in range(20)], "v")
        self.assertEqual((s["n"], s["total"], s["worst"], s["best"]), (20, 190.0, 0.0, 19.0))
        self.assertAlmostEqual(s["top10_mean"], 18.5)
        self.assertAlmostEqual(s["win_rate"], 0.95)


if __name__ == "__main__":
    unittest.main()
