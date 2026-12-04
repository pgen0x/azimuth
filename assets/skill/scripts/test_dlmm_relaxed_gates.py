"""Pulse gate relax step 1: conviction floor, PvP conflict and h1 bar, their tags,
the daemon parity and the --relaxed cohort reports. Synthetic data only."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dlmm_cohort_report as cr  # noqa: E402
import dlmm_pipeline as pipeline  # noqa: E402
import dlmm_relaxed_gates as rg  # noqa: E402
import dlmm_stats as stats  # noqa: E402

NOW = 2_000_000_000
ENV_KEYS = (rg.CONVICTION_ENV, rg.PVP_ENV, rg.H1_ENV)


class ParseTests(unittest.TestCase):
    """Same rules as internal/config (TestPulseRelaxedGates)."""

    def test_conviction_floor(self):
        for raw, want in [(None, 0.0), ("", 0.0), ("0", 0.0), ("12.5", 12.5), ("100", 100.0),
                          ("-1", 30.0), ("100.1", 30.0), ("thirty", 30.0), ("NaN", 30.0), (" 5", 30.0)]:
            self.assertEqual(rg.parse_conviction_floor(raw), want, raw)

    def test_pvp_reject(self):
        for raw, want in [(None, False), ("", False), ("false", False), ("true", True), ("1", True),
                          ("T", True), ("yes", False)]:
            self.assertEqual(rg.parse_pvp_reject(raw), want, raw)

    def test_h1_bar(self):
        for raw, want in [(None, None), ("", None), ("off", None), ("0", None), ("-15", -15.0),
                          ("-30.5", -30.5), ("5", -15.0), ("-100", -15.0), ("oops", -15.0), ("NaN", -15.0)]:
            self.assertEqual(rg.parse_h1_bar(raw), want, raw)

    def test_candidate_wins_over_env(self):
        env = {rg.CONVICTION_ENV: "25", rg.PVP_ENV: "true", rg.H1_ENV: "-20"}
        shipped = {"pulse_conviction_floor": 0, "pulse_pvp_reject": False, "pulse_h1_bar_pct": 0}
        self.assertEqual((rg.conviction_floor(shipped, env), rg.pvp_reject(shipped, env), rg.h1_bar(shipped, env)),
                         (0.0, False, None))
        self.assertEqual((rg.conviction_floor({}, env), rg.pvp_reject({}, env), rg.h1_bar({}, env)),
                         (25.0, True, -20.0))
        bad = {"pulse_conviction_floor": 150, "pulse_pvp_reject": "yes", "pulse_h1_bar_pct": 7}
        self.assertEqual((rg.conviction_floor(bad, {}), rg.pvp_reject(bad, {}), rg.h1_bar(bad, {})),
                         (0.0, False, None))
        self.assertEqual(rg.h1_bar({"pulse_h1_bar_pct": -15}, {}), -15.0)

    def test_tags(self):
        self.assertEqual(rg.conviction_tag(22.46), {"score": 22.5, "old_floor": 30.0})
        for s in (30, 45.0, None, True, float("nan"), "12"):
            self.assertIsNone(rg.conviction_tag(s), s)
        self.assertEqual(rg.h1_tag(-20.04, None), {"h1_pct": -20.0, "old_bar_pct": -15.0})
        self.assertEqual(rg.h1_tag(-20.0, -30.0), {"h1_pct": -20.0, "old_bar_pct": -15.0})
        for h1, bar in ((-15.0, None), (-10.0, None), (-35.0, -30.0), (None, None), (True, None)):
            self.assertIsNone(rg.h1_tag(h1, bar), (h1, bar))

    def test_daemon_parity(self):
        root = Path(__file__).resolve().parents[3]
        go = (root / "internal/meteora/momentum.go").read_text()
        self.assertIn(f"DefaultPulseConvictionFloor = {rg.DEFAULT_CONVICTION_FLOOR}", go)
        self.assertIn(f"OldPulseConvictionFloor     = {rg.OLD_CONVICTION_FLOOR}", go)
        self.assertIn(f"OldPulseMaxH1DropPct = {rg.OLD_H1_BAR}", go)
        types = (root / "internal/meteora/types.go").read_text()
        for tag in ("pulse_conviction_floor", "pulse_pvp_reject", "pulse_h1_bar_pct"):
            self.assertIn(f'`json:"{tag},omitempty"`', types)
        config = (root / "internal/config/config.go").read_text()
        for key in ENV_KEYS:
            self.assertIn(f'"{key}"', config)


class ConvictionTests(unittest.TestCase):
    def run_batch(self, mode, score, **extra):
        c = dict(name="WEAK-SOL", pool="pool", base_mint="mint", sol_is_x=False, score=score, **extra)
        rejects = []
        clean = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
        with patch.dict(os.environ, clean, clear=True), \
                patch.object(pipeline, "load_signal_weights", return_value={}), \
                patch.object(pipeline, "record_pipeline_reject", side_effect=lambda *a, **k: rejects.append(a[2])), \
                contextlib.redirect_stdout(io.StringIO()):
            kept = pipeline.apply_batch_conviction([c], mode)
        return kept, rejects

    def test_pulse_admits_below_30_and_tags_the_score(self):
        kept, rejects = self.run_batch("pulse", 12.0)
        self.assertEqual(rejects, [])
        self.assertEqual(kept[0]["relaxed"], {"conviction_below_old_floor": {"score": 12.0, "old_floor": 30.0}})

    def test_pulse_above_old_floor_is_not_tagged(self):
        kept, _ = self.run_batch("pulse", 30.0)
        self.assertNotIn("relaxed", kept[0])

    def test_daemon_floor_restores_the_gate(self):
        kept, rejects = self.run_batch("pulse", 12.0, pulse_conviction_floor=30)
        self.assertEqual((kept, rejects), ([], ["conviction_floor"]))
        kept, rejects = self.run_batch("pulse", 25.0, pulse_conviction_floor=20)
        self.assertEqual(kept[0]["relaxed"]["conviction_below_old_floor"]["score"], 25.0)

    def test_other_modes_keep_their_floor(self):
        for mode in ("casual", "turnover"):
            kept, rejects = self.run_batch(mode, 12.0, pulse_conviction_floor=0)
            self.assertEqual((kept, rejects), ([], ["conviction_floor"]), mode)

    def test_ticket_sizing_keeps_the_old_anchor(self):
        self.assertEqual(pipeline.risk_scaled_ticket(.4, 10, "pulse"), (.2, .5))
        self.assertEqual(pipeline.risk_scaled_ticket(.4, 50, "pulse"), (.3, .75))
        self.assertEqual(pipeline.risk_scaled_ticket(.4, 70, "pulse"), (.4, 1.0))


class PipelineGateTests(unittest.TestCase):
    """Drive pipeline.main() --analyze-only through the real candidate loop."""

    def run_pipeline(self, mode, h1=0.0, pvp=False, env=None, **shipped):
        candidate = dict(pool="pool", name="TOKEN-SOL", base_mint="mint", base_symbol="TOKEN",
                         tvl=50000, volatility=2, score=80, sol_is_x=False, bin_step=100, **shipped)
        rejects = []

        def command(cmd, **kwargs):
            if cmd.startswith("redis-cli "):
                return "", "", 0
            raise AssertionError("Unexpected external command: " + cmd)
        out = io.StringIO()
        clean = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
        clean.update(env or {})
        with contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(patch.dict(os.environ, clean, clear=True))
            stack.enter_context(patch.object(sys, "argv", ["dlmm_pipeline.py", "--mode", mode, "--analyze-only",
                                                           "--from-batch", json.dumps([candidate])]))
            for name, value in [("record_pipeline_candidates", None), ("reconcile_redis_vs_meteora", None),
                                ("get_active_positions_count_for_mode", 0), ("get_wallet_sol_balance", .5),
                                ("load_signal_weights", {}), ("prune_blocklists", None),
                                ("get_open_positions", []), ("check_pvp_conflict", pvp),
                                ("check_bin_coverage", None), ("record_reentry_blocked", None)]:
                stack.enter_context(patch.object(pipeline, name, return_value=value))
            stack.enter_context(patch.object(pipeline, "load_soul_dlmm_params",
                                             return_value={**pipeline.MODE_DEFAULTS[mode], "MIN_ORGANIC_SCORE": 60}))
            stack.enter_context(patch.object(pipeline, "run_command", side_effect=command))
            stack.enter_context(patch.object(pipeline, "get_momentum", return_value=(0.0, h1, 0.0, 0.0)))
            stack.enter_context(patch.object(pipeline, "record_pipeline_reject",
                                             side_effect=lambda *a, **k: rejects.append(a[2])))
            with self.assertRaises(SystemExit):
                pipeline.main()
        line = next((l for l in out.getvalue().splitlines() if l.startswith("ANALYZE_ONLY_OUTPUT:")), None)
        admitted = json.loads(line.split(":", 1)[1])["candidates"] if line else []
        return admitted, rejects

    def test_pulse_pvp_conflict_is_flag_only(self):
        admitted, rejects = self.run_pipeline("pulse", pvp=True)
        self.assertEqual(rejects, [])
        self.assertEqual(admitted[0]["relaxed"], {"pvp": {"conflict": True}})

    def test_pvp_reject_restores_the_gate(self):
        for kw in ({"env": {rg.PVP_ENV: "true"}}, {"pulse_pvp_reject": True}):
            admitted, rejects = self.run_pipeline("pulse", pvp=True, **kw)
            self.assertEqual((admitted, rejects), ([], ["pvp"]), kw)
        admitted, rejects = self.run_pipeline("casual", pvp=True)
        self.assertEqual((admitted, rejects), ([], ["pvp"]))

    def test_pulse_h1_off_admits_and_tags(self):
        admitted, rejects = self.run_pipeline("pulse", h1=-40.0)
        self.assertEqual(rejects, [])
        self.assertEqual(admitted[0]["relaxed"], {"h1": {"h1_pct": -40.0, "old_bar_pct": -15.0}})
        admitted, _ = self.run_pipeline("pulse", h1=-14.9)
        self.assertNotIn("relaxed", admitted[0])

    def test_numeric_h1_bar_restores_the_gate(self):
        admitted, rejects = self.run_pipeline("pulse", h1=-40.0, pulse_h1_bar_pct=-30.0)
        self.assertEqual((admitted, rejects), ([], ["momentum_h1"]))
        admitted, rejects = self.run_pipeline("pulse", h1=-20.0, env={rg.H1_ENV: "-30"})
        self.assertEqual(admitted[0]["relaxed"]["h1"]["h1_pct"], -20.0)
        admitted, rejects = self.run_pipeline("pulse", h1=-20.0, env={rg.H1_ENV: "-15"})
        self.assertEqual(rejects, ["momentum_h1"])

    def test_other_modes_keep_minus_15(self):
        admitted, rejects = self.run_pipeline("casual", h1=-16.0, pulse_h1_bar_pct=0)
        self.assertEqual((admitted, rejects), ([], ["momentum_h1"]))

    def test_tag_and_h1_reach_the_entry_signal(self):
        src = Path(pipeline.__file__).read_text()
        start = src.index('signal={key: winner.get(key) for key in (')
        keys = src[start:src.index("if winner.get(key) is not None", start)]
        for key in ('"relaxed"', '"is_pvp"', '"h1"'):
            self.assertIn(key, keys)


def close(pos, pool, signal=None, mode="pulse", root=None, size=0.5):
    return {"ts": NOW, "mode": mode, "pool": pool, "position": pos, "root_chain_id": root or pos,
            "pnl_sol": 0.5, "pnl_pct": 1.0, "dry_run": False, "size_sol": size, "signal": signal or {"score": 70}}


CONV = {"relaxed": {"conviction_below_old_floor": {"score": 20.0, "old_floor": 30.0}}}
BOTH = {"relaxed": {"conviction_below_old_floor": {"score": 20.0, "old_floor": 30.0},
                    "h1": {"h1_pct": -20.0, "old_bar_pct": -15.0}}}


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.profile = Path(self.tmp.name)
        (self.profile / "memories").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, closes, realized):
        mem = self.profile / "memories"
        (mem / "dlmm_closes.jsonl").write_text("".join(json.dumps(r) + "\n" for r in closes))
        (mem / "dlmm_realized.jsonl").write_text("".join(json.dumps({"position": p, "realized_sol": v,
                                                                       "realized_pct": 1.0, "deposit_sol": 0.5}) + "\n"
                                                         for p, v in realized))

    def cli(self, *args):
        out = io.StringIO()
        with patch.object(stats, "PROFILE_DIR", str(self.profile)), \
                patch.object(sys, "argv", ["dlmm_stats.py", *args]), contextlib.redirect_stdout(out):
            stats.main()
        return out.getvalue()

    def test_cohort_root_inheritance_and_overlap(self):
        self.write([close("a", "A", BOTH), close("ac", "A", root="a"), close("b", "B", CONV), close("c", "C")],
                   [("a", 0.01), ("ac", -0.002), ("b", 0.001), ("c", 0.002)])
        out = self.cli("--relaxed", "conviction")
        line = next(l for l in out.splitlines() if l.startswith("relaxed_conviction "))
        self.assertEqual(line.split()[1:4], ["3", "2", "3"])
        self.assertIn("Kill rule (relaxed_conviction): WAIT", out)
        self.assertIn("Overlap with relaxed_h1 (h1): 2 of 3 relaxed_conviction closes.", out)
        self.assertIn("Overlap with relaxed_pvp (pvp): 0 of 3", out)
        self.assertIn("PULSE_CONVICTION_FLOOR=30", out)

    def test_single_large_loss_reverts(self):
        self.write([close("a", "A", {"relaxed": {"pvp": {"conflict": True}}})], [("a", -0.031)])
        self.assertIn("Kill rule (relaxed_pvp): REVERT", self.cli("--relaxed", "pvp"))

    def test_mean_and_ci_rule_after_15(self):
        tag = {"relaxed": {"h1": {"h1_pct": -20.0, "old_bar_pct": -15.0}}}
        closes = [close(f"p{i}", f"P{i}", tag) for i in range(16)]
        self.write(closes, [(f"p{i}", -0.004 - 0.0001 * i) for i in range(16)])
        self.assertIn("Kill rule (relaxed_h1): REVERT: mean per close", self.cli("--relaxed", "h1"))

    def test_tail_rule_after_30(self):
        closes = [close(f"c{i}", f"C{i}", CONV) for i in range(40)] + [close(f"o{i}", f"O{i}") for i in range(40)]
        realized = [(f"c{i}", 0.01 if i else -0.025) for i in range(40)]
        realized += [(f"o{i}", 0.001) for i in range(40)]
        self.write(closes, realized)
        out = self.cli("--relaxed", "conviction")
        self.assertIn("Kill rule (relaxed_conviction): KEEP", out)
        self.assertIn("Kill rule (relaxed_conviction) TAIL: REVERT: worst-5% mean -1.50% vs other +0.20%", out)

    def test_tail_needs_30_closes(self):
        rows = [dict(close(f"c{i}", "C"), pnl_basis="realized", pnl_sol=-0.02, _deposit=0.5) for i in range(29)]
        other = [dict(close(f"o{i}", "O"), pnl_basis="realized", pnl_sol=0.001, _deposit=0.5) for i in range(29)]
        self.assertIsNone(cr.tail_verdict(rows, other))
        self.assertEqual(cr.worst5_pct(rows), (-4.0, 29))

    def test_unknown_gate(self):
        with self.assertRaises(ValueError):
            cr.relaxed_report(str(self.profile), "m5")


if __name__ == "__main__":
    unittest.main()
