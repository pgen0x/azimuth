"""PULSE_MIN_FEE_ACTIVE_TVL on the Python side: bar parsing, the below-old-bar tag and its
kill-rule report. Synthetic journals only."""
import contextlib
import importlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dlmm_fee_gate as fg  # noqa: E402
import dlmm_pipeline as pipeline  # noqa: E402
import dlmm_stats as stats  # noqa: E402


class Bar(unittest.TestCase):
    def test_parse_matches_go(self):
        cases = {"": 0.025, "0.025": 0.025, "0.04": 0.04, "1": 1.0, "0.05": 0.05,
                 "oops": 0.05, "0": 0.05, "-0.01": 0.05, "1.5": 0.05, "nan": 0.05, "inf": 0.05}
        for raw, want in cases.items():
            self.assertEqual(fg.pulse_fee_bar({fg.ENV_KEY: raw}), want, raw)
        self.assertEqual(fg.pulse_fee_bar({}), 0.025)

    def test_pipeline_header_follows_the_env(self):
        try:
            with patch.dict(os.environ, {fg.ENV_KEY: "0.04"}):
                importlib.reload(pipeline)
                self.assertEqual(pipeline.MODE_DEFAULTS["pulse"]["MIN_FEE_TVL_24H"], 0.04)
            with patch.dict(os.environ, {fg.ENV_KEY: ""}):
                importlib.reload(pipeline)
                self.assertEqual(pipeline.MODE_DEFAULTS["pulse"]["MIN_FEE_TVL_24H"], 0.025)
        finally:
            importlib.reload(pipeline)

    def test_daemon_bar_from_the_batch_wins(self):
        self.assertEqual(fg.batch_fee_bar([{"pool": "x"}, {"pulse_fee_bar_pct": 0.04}]), 0.04)
        for bad in (None, "[]", [], [{"pulse_fee_bar_pct": 0}], [{"pulse_fee_bar_pct": 2}],
                    [{"pulse_fee_bar_pct": "0.03"}], [{"pulse_fee_bar_pct": True}], ["x"]):
            self.assertIsNone(fg.batch_fee_bar(bad), bad)
        src = Path(pipeline.__file__).read_text()
        self.assertIn('daemon_bar = batch_fee_bar(json.loads(cli.from_batch))', src)
        self.assertIn('params["MIN_FEE_TVL_24H"] = daemon_bar', src)
        # The 5m floor never overrides a configured bar: the header shows the bar itself.
        for bar in (0.0125, 0.025, 0.04):
            self.assertEqual(pipeline.get_scaled_thresholds("5m", bar)[0], bar)

    def test_tag(self):
        self.assertEqual(fg.fee_gate_tag({"fee_active_tvl_ratio": 0.031}), {"below_old_bar": True, "ratio": 0.031})
        for c in ({"fee_active_tvl_ratio": 0.05}, {"fee_active_tvl_ratio": 0.2}, {}, {"fee_active_tvl_ratio": "x"},
                  {"fee_active_tvl_ratio": float("nan")}, None):
            self.assertIsNone(fg.fee_gate_tag(c), c)

    def test_pipeline_tags_pulse_entries(self):
        src = Path(pipeline.__file__).read_text()
        self.assertIn('"downtrend_gate", "reentry", "fee_gate")', src)   # daemon tag travels with the signal
        self.assertIn('entry_context["signal"]["fee_gate"] = fee_gate_tag(winner)', src)  # filled in otherwise


def close(pos, pool, ts=2_000_000_000, root=None, **signal):
    return {"ts": ts, "mode": "pulse", "pool": pool, "position": pos, "root_chain_id": root or pos,
            "pnl_sol": 0.0, "dry_run": False, "signal": signal}


class Report(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.profile = Path(self.tmp.name)
        (self.profile / "memories").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, closes, realized):
        mem = self.profile / "memories"
        (mem / "dlmm_closes.jsonl").write_text("".join(json.dumps(r) + "\n" for r in closes))
        (mem / "dlmm_realized.jsonl").write_text("".join(
            json.dumps({"position": p, "realized_sol": v, "realized_pct": 1.0}) + "\n" for p, v in realized))

    def report(self, since=None):
        from dlmm_realized import apply_realized
        return fg.fee_gate_report(str(self.profile), since, apply_realized)

    def test_cohort_overlap_and_verdict(self):
        below = {"fee_gate": {"below_old_bar": True, "ratio": 0.03}}
        self.write([close("a", "A", **below),
                    close("b", "B", **below, downtrend_gate={"h24_waived": True}),
                    close("c", "C", **below, pool_cash_gate={"v0_would_block": True}),
                    close("c2", "C", root="c"),                         # re-center child inherits the cohort
                    close("d", "D"), close("e", "E", downtrend_gate={"h24_waived": True})],
                   [("a", 0.002), ("b", 0.001), ("c", -0.001), ("c2", 0.0005), ("d", 0.003), ("e", 0.0)])
        out = self.report()
        self.assertIn("Pulse fee/active-TVL bar (PULSE_MIN_FEE_ACTIVE_TVL)", out)
        line = next(l for l in out.splitlines() if l.startswith("fee_below_old_bar"))
        self.assertEqual(line.split()[1:4], ["4", "3", "4"])                    # closes, pools, realized(n)
        self.assertIn("Kill rule (fee_below_old_bar): WAIT: 4 realized closes", out)
        self.assertIn("Overlap with h24_waived: 1 of 4 fee_below_old_bar closes.", out)
        self.assertIn("Overlap with two-neg v0_would_block: 2 of 4 fee_below_old_bar closes.", out)
        self.assertIn("PULSE_MIN_FEE_ACTIVE_TVL=0.05", out)

    def test_single_big_loss_reverts(self):
        self.write([close("a", "A", fee_gate={"below_old_bar": True, "ratio": 0.03})], [("a", -0.031)])
        self.assertIn("Kill rule (fee_below_old_bar): REVERT", self.report())

    def test_stats_cli(self):
        self.write([], [])
        with patch.object(stats, "PROFILE_DIR", str(self.profile)), \
                patch.object(sys, "argv", ["dlmm_stats.py", "--fee-gate", "--since", "2024-01-01"]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            stats.main()
        self.assertIn("since 2024-01-01", out.getvalue())
        self.assertIn("Overlap with h24_waived: 0 of 0", out.getvalue())


if __name__ == "__main__":
    unittest.main()
