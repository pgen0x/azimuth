"""Pulse h24 downtrend bar (PULSE_MAX_ENTRY_H24_DROP_PCT), the h24_waived tag,
the re-entry measurement tag and their cohort reports. Synthetic data only."""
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
import dlmm_downtrend_gate as dg  # noqa: E402
import dlmm_pipeline as pipeline  # noqa: E402
import dlmm_reentry_tag as rt  # noqa: E402
import dlmm_stats as stats  # noqa: E402

NOW = 2_000_000_000


class BarTests(unittest.TestCase):
    def test_h6_parse_matches_go(self):
        go = (Path(__file__).resolve().parents[3] / "internal/config/config_test.go").read_text()
        body = go[go.index("func TestPulseMaxH6DropPct"):]
        import re
        pairs = re.findall(r'\{"([^"]*)", (-?[\d.]+)\}', body)
        self.assertGreaterEqual(len(pairs), 8)
        for raw, want in pairs:
            got = dg.parse_h6_bar(raw)
            self.assertEqual(0.0 if got is None else got, float(want), raw)

    def test_h6_shipped_then_env_then_off(self):
        self.assertIsNone(dg.pulse_h6_bar({}, env={}))
        self.assertEqual(dg.pulse_h6_bar({}, env={dg.H6_ENV_KEY: "-12"}), -12.0)
        self.assertIsNone(dg.pulse_h6_bar({"pulse_h6_bar_pct": 0}, env={dg.H6_ENV_KEY: "-12"}))
        self.assertEqual(dg.pulse_h6_bar({"pulse_h6_bar_pct": -20}, env={}), -20.0)
        for bad in (5, -100, "x", True, float("nan")):   # invalid shipped value -> env
            self.assertEqual(dg.pulse_h6_bar({"pulse_h6_bar_pct": bad}, env={dg.H6_ENV_KEY: "-15"}), -15.0)
        self.assertEqual(dg.h6_bar("casual", {"pulse_h6_bar_pct": 0}, -12.0, env={}), -12.0)
        self.assertIsNone(dg.h6_waiver_tag("casual", -30, -12.0))
        self.assertIsNone(dg.h6_waiver_tag("pulse", -12.0, -12.0))
        self.assertEqual(dg.h6_waiver_tag("pulse", -12.04, -12.0), {"h6_waived": True, "h6_pct": -12.0})

    def test_parse_matches_go(self):
        for v, want in [(-50, -50.0), ("-40", -40.0), (-99.9, -99.9), (0, None), (25, None), (-100, None),
                        ("x", None), (" -30", None), ("-3_0", None), ("-30 ", None), (None, None), (True, None), (float("nan"), None), (float("-inf"), None)]:
            self.assertEqual(dg.parse_bar(v), want, v)

    def test_candidate_then_env_then_default(self):
        self.assertEqual(dg.pulse_h24_bar({"pulse_h24_bar_pct": -40}, env={dg.ENV_KEY: "-30"}), -40)
        self.assertEqual(dg.pulse_h24_bar({"pulse_h24_bar_pct": 5}, env={dg.ENV_KEY: "-30"}), -30)
        self.assertEqual(dg.pulse_h24_bar({}, env={dg.ENV_KEY: "bad"}), -50)
        self.assertEqual(dg.pulse_h24_bar(None, env={}), dg.DEFAULT_PULSE_H24_BAR)

    def test_other_modes_keep_their_bar(self):
        for mode in ("casual", "multiday", "turnover"):
            self.assertEqual(dg.h24_bar(mode, {"pulse_h24_bar_pct": -50}, -25.0, env={}), -25.0)
        self.assertEqual(dg.h24_bar("pulse", {}, -25.0, env={}), -50.0)

    def test_waiver_tag(self):
        self.assertEqual(dg.waiver_tag("pulse", -49.94, -25.0), {"h24_waived": True, "h24_pct": -49.9})
        for mode, h24 in [("pulse", -25.0), ("pulse", -24.9), ("pulse", None), ("pulse", True),
                          ("pulse", float("nan")), ("casual", -40.0)]:
            self.assertIsNone(dg.waiver_tag(mode, h24, -25.0), (mode, h24))


class PipelineGateTests(unittest.TestCase):
    """Drive pipeline.main() --analyze-only through the real momentum block."""

    def run_pipeline(self, mode, h24, h6=0.0, candidate_bar=None, env=None, candidate=None):
        candidate = dict(pool="pool", name="TOKEN-SOL", base_mint="mint", base_symbol="TOKEN",
                         tvl=50000, volatility=2, score=80, sol_is_x=False, bin_step=100, **(candidate or {}))
        if candidate_bar is not None:
            candidate["pulse_h24_bar_pct"] = candidate_bar
        rejects = []

        def command(cmd, **kwargs):
            if cmd.startswith("redis-cli "):
                return "", "", 0
            raise AssertionError("Unexpected external command: " + cmd)
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(patch.dict(os.environ, env or {}, clear=False))
            for key in (dg.ENV_KEY, dg.H6_ENV_KEY):
                if key not in (env or {}):
                    os.environ.pop(key, None)
            stack.enter_context(patch.object(sys, "argv", ["dlmm_pipeline.py", "--mode", mode, "--analyze-only",
                                                           "--from-batch", json.dumps([candidate])]))
            for name, value in [("record_pipeline_candidates", None), ("reconcile_redis_vs_meteora", None),
                                ("get_active_positions_count_for_mode", 0), ("get_wallet_sol_balance", .5),
                                ("load_signal_weights", {}), ("prune_blocklists", None),
                                ("get_open_positions", []), ("check_pvp_conflict", False),
                                ("check_bin_coverage", None), ("record_reentry_blocked", None)]:
                stack.enter_context(patch.object(pipeline, name, return_value=value))
            stack.enter_context(patch.object(pipeline, "load_soul_dlmm_params",
                                             return_value={**pipeline.MODE_DEFAULTS[mode], "MIN_ORGANIC_SCORE": 60}))
            stack.enter_context(patch.object(pipeline, "run_command", side_effect=command))
            stack.enter_context(patch.object(pipeline, "get_momentum", return_value=(0.0, 0.0, h6, h24)))
            stack.enter_context(patch.object(pipeline, "record_pipeline_reject",
                                             side_effect=lambda *a, **k: rejects.append((a[2], k.get("extra")))))
            with self.assertRaises(SystemExit):
                pipeline.main()
        text = out.getvalue()
        line = next((l for l in text.splitlines() if l.startswith("ANALYZE_ONLY_OUTPUT:")), None)
        admitted = json.loads(line.split(":", 1)[1])["candidates"] if line else []
        return admitted, rejects, text

    def test_pulse_admits_down_to_minus_50_and_tags(self):
        admitted, rejects, text = self.run_pipeline("pulse", -49.9)
        self.assertEqual(rejects, [])
        self.assertEqual(admitted[0]["downtrend_gate"], {"h24_waived": True, "h24_pct": -49.9})
        self.assertIn("h24_waived", text)

    def test_pulse_rejects_below_minus_50_with_evidence(self):
        admitted, rejects, text = self.run_pipeline("pulse", -50.1)
        self.assertEqual(admitted, [])
        self.assertEqual(rejects, [("downtrend_h24", {"h24_pct": -50.1, "h24_bar_pct": -50.0})])
        self.assertIn("24h trend -50.1% < -50.0%", text)

    def test_pulse_inside_old_bar_is_not_tagged(self):
        admitted, rejects, _ = self.run_pipeline("pulse", -24.9)
        self.assertNotIn("downtrend_gate", admitted[0])

    def test_daemon_bar_on_candidate_wins_over_env(self):
        admitted, rejects, _ = self.run_pipeline("pulse", -45.0, candidate_bar=-40.0,
                                                 env={dg.ENV_KEY: "-60"})
        self.assertEqual(rejects, [("downtrend_h24", {"h24_pct": -45.0, "h24_bar_pct": -40.0})])

    def test_other_modes_keep_minus_25(self):
        admitted, rejects, _ = self.run_pipeline("casual", -30.0)
        self.assertEqual(rejects, [("downtrend_h24", {"h24_pct": -30.0, "h24_bar_pct": -25.0})])

    def test_turnover_still_skips_long_horizons(self):
        admitted, rejects, _ = self.run_pipeline("turnover", -80.0, h6=-50.0)
        self.assertEqual(rejects, [])
        self.assertNotIn("downtrend_gate", admitted[0])

    def test_other_modes_keep_h6_minus_12_and_journal_its_value(self):
        admitted, rejects, _ = self.run_pipeline("casual", 0.0, h6=-12.1)
        self.assertEqual(rejects, [("downtrend_h6", {"h6_pct": -12.1, "h6_bar_pct": -12.0})])

    def test_pulse_h6_is_off_by_default_and_tags_the_waiver(self):
        admitted, rejects, text = self.run_pipeline("pulse", 0.0, h6=-30.04)
        self.assertEqual(rejects, [])
        self.assertEqual(admitted[0]["downtrend_gate"], {"h6_waived": True, "h6_pct": -30.0})
        self.assertIn("admitted by the pulse bar off (h6_waived)", text)
        admitted, _, _ = self.run_pipeline("pulse", 0.0, h6=-11.9)   # inside the old bar: no tag
        self.assertNotIn("downtrend_gate", admitted[0])

    def test_pulse_h6_env_and_daemon_bar(self):
        _, rejects, _ = self.run_pipeline("pulse", 0.0, h6=-12.1, env={dg.H6_ENV_KEY: "-12"})
        self.assertEqual(rejects, [("downtrend_h6", {"h6_pct": -12.1, "h6_bar_pct": -12.0})])
        _, rejects, _ = self.run_pipeline("pulse", 0.0, h6=-25.0, env={dg.H6_ENV_KEY: "-12"},
                                          candidate={"pulse_h6_bar_pct": -20.0})       # daemon wins
        self.assertEqual(rejects, [("downtrend_h6", {"h6_pct": -25.0, "h6_bar_pct": -20.0})])
        admitted, rejects, _ = self.run_pipeline("pulse", 0.0, h6=-40.0, env={dg.H6_ENV_KEY: "-12"},
                                                 candidate={"pulse_h6_bar_pct": 0})   # daemon says off
        self.assertEqual(rejects, [])
        self.assertTrue(admitted[0]["downtrend_gate"]["h6_waived"])
        admitted, rejects, _ = self.run_pipeline("pulse", 0.0, h6=-15.0, candidate={"pulse_h6_bar_pct": -20.0})
        self.assertEqual(admitted[0]["downtrend_gate"], {"h6_waived": True, "h6_pct": -15.0})

    def test_h6_and_h24_waivers_merge(self):
        admitted, rejects, _ = self.run_pipeline("pulse", -40.0, h6=-20.0)
        self.assertEqual(rejects, [])
        self.assertEqual(admitted[0]["downtrend_gate"],
                         {"h24_waived": True, "h24_pct": -40.0, "h6_waived": True, "h6_pct": -20.0})

    def test_unknown_h24_passes_untagged(self):
        admitted, rejects, _ = self.run_pipeline("pulse", None)
        self.assertEqual(rejects, [])
        self.assertNotIn("downtrend_gate", admitted[0])

    def test_tags_reach_the_entry_signal(self):
        src = (Path(__file__).resolve().parent / "dlmm_pipeline.py").read_text()
        self.assertIn('"pool_cash_gate", "downtrend_gate", "reentry"', src)


class ReentryTagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "dlmm_closes.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rows):
        self.path.write_text("".join(json.dumps(r) + "\n" for r in rows) + "torn{\n")

    def test_latest_close_on_the_mint(self):
        self.write([dict(ts=NOW - 5 * 3600, base_mint="M", reason="Low yield", pnl_sol=0.001),
                    dict(ts=NOW - 7272, base_mint="M", reason="Fast-out dump exit, underwater", pnl_sol=-0.008),
                    dict(ts=NOW - 60, base_mint="OTHER", reason="Fast-out dump exit", pnl_sol=-1),
                    dict(ts=NOW - 30, base_mint="M", reason="Fast-out", pnl_sol=-1, dry_run=True)])
        tag = rt.reentry_tag(str(self.path), "M", NOW)
        self.assertEqual(tag, {"prior_close_h": 2.02, "prior_loss_class": True, "prior_mark_negative": True})
        self.assertTrue(rt.in_cohort(tag))

    def test_no_tag_without_a_recent_close(self):
        self.write([dict(ts=NOW - 25 * 3600, base_mint="M", reason="RUG velocity dump", pnl_sol=-1)])
        self.assertIsNone(rt.reentry_tag(str(self.path), "M", NOW))
        self.assertIsNone(rt.reentry_tag(str(self.path) + ".missing", "M", NOW))
        self.assertIsNone(rt.reentry_tag(str(self.path), "", NOW))

    def test_cohort_bounds(self):
        base = {"prior_close_h": 6.0, "prior_loss_class": True, "prior_mark_negative": True}
        self.assertTrue(rt.in_cohort(base))
        for change in ({"prior_close_h": 6.01}, {"prior_loss_class": False}, {"prior_mark_negative": False},
                       {"prior_close_h": None}):
            self.assertFalse(rt.in_cohort({**base, **change}), change)
        tag = rt.reentry_tag
        self.write([dict(ts=NOW - 600, base_mint="M", reason="Pumped far above range", pnl_sol=0.0)])
        self.assertEqual(tag(str(self.path), "M", NOW),
                         {"prior_close_h": 0.17, "prior_loss_class": False, "prior_mark_negative": False})


def close(pos, pool, signal=None, ts=NOW, mode="pulse", root=None):
    return {"ts": ts, "mode": mode, "pool": pool, "position": pos, "root_chain_id": root or pos,
            "pnl_sol": 0.5, "pnl_pct": 1.0, "dry_run": False, "signal": signal or {"score": 70}}


class CohortReportTests(unittest.TestCase):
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
                                                                       "realized_pct": 1.0}) + "\n"
                                                         for p, v in realized))

    def cli(self, flag):
        out = io.StringIO()
        with patch.object(stats, "PROFILE_DIR", str(self.profile)), \
                patch.object(sys, "argv", ["dlmm_stats.py", flag]), contextlib.redirect_stdout(out):
            stats.main()
        return out.getvalue()

    def test_h24_cohort_with_root_inheritance(self):
        waived = {"downtrend_gate": {"h24_waived": True, "h24_pct": -40.0}}
        self.write([close("a", "A", waived), close("ac", "A", root="a"), close("b", "B"),
                    close("t", "T", waived, mode="turnover")],
                   [("a", 0.01), ("ac", -0.002), ("b", 0.001)])
        out = self.cli("--h24")
        line = next(l for l in out.splitlines() if l.startswith("h24_waived"))
        self.assertEqual(line.split()[1:4], ["2", "1", "2"])
        self.assertIn("Kill rule (h24_waived): WAIT", out)
        self.assertIn("PULSE_MAX_ENTRY_H24_DROP_PCT=-25", out)

    def test_h24_single_large_loss_reverts(self):
        self.write([close("a", "A", {"downtrend_gate": {"h24_waived": True}})], [("a", -0.031)])
        self.assertIn("Kill rule (h24_waived): REVERT", self.cli("--h24"))

    def h6_close(self, pos, pool, waived, pnl, ts=NOW):
        rec = close(pos, pool, {"downtrend_gate": {"h6_waived": True, "h6_pct": -20.0}} if waived else None, ts=ts)
        rec["size_sol"] = 0.5
        return rec

    def test_h6_cohort_wait_and_single_loss_revert(self):
        self.write([self.h6_close("a", "A", True, 0), self.h6_close("b", "B", False, 0)],
                   [("a", 0.001), ("b", 0.001)])
        out = self.cli("--h6")
        self.assertIn("Kill rule (h6_waived): WAIT", out)
        self.assertIn("Overlap with h24_waived: 0 of 1 h6_waived closes.", out)
        self.write([self.h6_close("a", "A", True, 0)], [("a", -0.031)])
        out = self.cli("--h6")
        self.assertIn("Kill rule (h6_waived): REVERT", out)
        self.assertIn("PULSE_MAX_ENTRY_H6_DROP_PCT=-12", out)

    def test_h6_tail_rule_at_thirty_closes(self):
        # other worst-5% (k=1 of 30) = -1.0%; cohort worst-5% (k=1 of 30) = -2.6% (gap 1.6) vs -2.4% (1.4).
        for worst, verdict in ((-0.013, True), (-0.012, False)):
            closes = [self.h6_close(f"w{i}", f"P{i % 6}", True, 0) for i in range(30)]
            closes += [self.h6_close(f"o{i}", f"Q{i % 6}", False, 0) for i in range(30)]
            realized = [(f"w{i}", worst if i == 0 else 0.004) for i in range(30)]
            realized += [(f"o{i}", -0.005 if i == 0 else 0.002) for i in range(30)]
            self.write(closes, realized)
            out = self.cli("--h6")
            self.assertEqual("Kill rule (h6_waived) TAIL: REVERT" in out, verdict, out)

    def test_reentry_cohort(self):
        tag = {"reentry": {"prior_close_h": 2.02, "prior_loss_class": True, "prior_mark_negative": True}}
        late = {"reentry": {"prior_close_h": 7.0, "prior_loss_class": True, "prior_mark_negative": True}}
        self.write([close("a", "A", tag), close("b", "B", late)], [("a", 0.001), ("b", 0.002)])
        out = self.cli("--reentry")
        line = next(l for l in out.splitlines() if l.startswith("reentry_after_loss"))
        self.assertEqual(line.split()[1:4], ["1", "1", "1"])
        self.assertIn("ADOPT", out)

    def test_verdict_boundaries(self):
        s = {"worst_sol": -0.01, "realized_n": 15, "mean_sol": -0.001, "ci": (-0.002, -0.0005)}
        self.assertEqual(cr.kill_verdict(s)[0], "REVERT")
        self.assertEqual(cr.kill_verdict({**s, "ci": (-0.002, 0.0)})[0], "KEEP")
        self.assertEqual(cr.kill_verdict({**s, "realized_n": 14})[0], "WAIT")


if __name__ == "__main__":
    unittest.main()
