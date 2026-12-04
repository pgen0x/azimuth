"""Pulse exit profile P1 (dlmm_exit_profile.py): each exit rule and its boundaries, the
profile switch and its persistence on a position, the monitor's rule chain and AI-hold /
indicator non-deferral, the close journal, daemon parity and the --exit-profile kill rule.
Synthetic data only."""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dlmm_exit_profile as xp  # noqa: E402
import dlmm_monitor as monitor  # noqa: E402
import dlmm_cohort_report as cohort  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
SOURCE = Path(monitor.__file__).read_text()


def block(start, end):
    i = SOURCE.index(start)
    return textwrap.dedent(SOURCE[i:SOURCE.index(end, i)])


RULES = block("        # Old peaks can be USD returns", "        # 6. Advanced Strategies Hooks")
GUARDS = block("        # Risk protection.", "        # Execute close if triggered")


class ParseTests(unittest.TestCase):
    TABLE = [(None, "p1"), ("", "p1"), ("p1", "p1"), ("P1", "p1"), (" p1 ", "p1"),
             ("legacy", "legacy"), ("LEGACY", "legacy"), ("p2", "legacy"), ("off", "legacy")]

    def test_parse_matches_the_daemon_table(self):
        for raw, want in self.TABLE:
            with self.subTest(raw=raw):
                self.assertEqual(xp.parse_profile(raw), want)

    def test_shipped_value_wins_over_env_and_invalid_shipped_falls_back(self):
        self.assertEqual(xp.entry_profile({"pulse_exit_profile": "legacy"}, {xp.ENV: "p1"}), "legacy")
        self.assertEqual(xp.entry_profile({"pulse_exit_profile": "p1"}, {xp.ENV: "legacy"}), "p1")
        self.assertEqual(xp.entry_profile({"pulse_exit_profile": "P9"}, {xp.ENV: "legacy"}), "legacy")
        self.assertEqual(xp.entry_profile({}, {}), "p1")
        self.assertEqual(xp.entry_profile(None, {xp.ENV: "bogus"}), "legacy")

    def test_daemon_parity(self):
        go = (ROOT / "internal/meteora/momentum.go").read_text()
        self.assertIn('PulseExitProfileP1     = "p1"', go)
        self.assertIn('PulseExitProfileLegacy = "legacy"', go)
        self.assertIn('json:"pulse_exit_profile,omitempty"', (ROOT / "internal/meteora/types.go").read_text())
        self.assertIn('os.Getenv("PULSE_EXIT_PROFILE")', (ROOT / "internal/config/config.go").read_text())
        self.assertEqual(xp.ENV, "PULSE_EXIT_PROFILE")
        go_test = (ROOT / "internal/config/config_test.go").read_text()
        body = go_test[go_test.index("func TestPulseExitProfile"):]
        pairs = re.findall(r'\{"([^"]*)", "(p1|legacy)"\}', body)
        self.assertGreaterEqual(len(pairs), 6)
        for value, want in pairs:
            self.assertEqual(xp.parse_profile(value), want, value)


class PositionProfileTests(unittest.TestCase):
    def test_only_a_pulse_position_journaled_p1_is_p1(self):
        self.assertTrue(xp.is_p1({"mode": "pulse", "exit_profile": "p1"}))
        self.assertTrue(xp.is_p1({"mode": "pulse", "signal": {"exit_profile": "p1"}}))
        for meta in ({"mode": "pulse"}, {"mode": "pulse", "exit_profile": "legacy"},
                     {"mode": "casual", "exit_profile": "p1"}, {}, None, {"mode": "pulse", "signal": "x"}):
            self.assertFalse(xp.is_p1(meta), meta)

    def test_profile_persists_across_a_switch_flip(self):
        opened_p1 = {"mode": "pulse", "exit_profile": xp.entry_profile({}, {xp.ENV: "p1"})}
        opened_legacy = {"mode": "pulse", "exit_profile": xp.entry_profile({}, {xp.ENV: "legacy"})}
        for flipped in ("legacy", "p1", ""):
            with patch.dict(os.environ, {xp.ENV: flipped}):
                self.assertEqual(xp.position_profile(opened_p1), "p1")
                self.assertEqual(xp.position_profile(opened_legacy), "legacy")
                self.assertEqual(xp.position_profile({"mode": "pulse"}), "legacy")  # pre-P1 position
                # The monitor's rule chain reads the position, never the env.
                self.assertIsNone(run_rules(dict(P1_META), -3.0, m5=-4.0, h1=-8.0)["close_reason"])

    def test_pipeline_journals_the_profile_on_pulse_entries(self):
        src = (Path(monitor.__file__).parent / "dlmm_pipeline.py").read_text()
        self.assertIn('entry_context["exit_profile"] = entry_context["signal"]["exit_profile"]', src)
        self.assertIn("exit_profile.entry_profile(winner)", src)


class TrailingTests(unittest.TestCase):
    def test_arms_only_after_two_consecutive_ticks_at_or_above_the_arm(self):
        meta = {}
        self.assertEqual(xp.update_trailing(meta, 1.2), (1.2, False))
        self.assertEqual(xp.update_trailing(meta, 1.19), (1.2, False))   # streak broken
        self.assertEqual(xp.update_trailing(meta, 1.3), (1.3, False))
        self.assertEqual(xp.update_trailing(meta, 1.25), (1.3, True))    # 2nd consecutive tick
        self.assertEqual(xp.update_trailing(meta, -0.5), (1.3, True))    # stays armed
        self.assertTrue(meta["trailing_active"])

    def test_a_single_spike_never_arms(self):
        meta = {}
        for pnl in (3.0, 0.4, 2.0, 0.1):
            xp.update_trailing(meta, pnl)
        self.assertFalse(meta["trailing_active"])
        self.assertEqual(meta["peak_pnl"], 3.0)


class DecideTests(unittest.TestCase):
    def d(self, pnl=0.0, peak=0.0, armed=False, **kw):
        return xp.decide(pnl, peak, armed, **kw)

    def test_take_profit_boundary(self):
        self.assertIn("P1 take-profit", self.d(5.0))
        self.assertIsNone(self.d(4.99))

    def test_trailing_boundary_and_arming(self):
        self.assertIn("P1 trailing take-profit", self.d(1.4, 2.0, True))
        self.assertIsNone(self.d(1.41, 2.0, True))
        self.assertIsNone(self.d(0.5, 2.0, False))  # not armed: no trailing

    def test_oor_boundary_either_side(self):
        for token_side in (True, False):
            r = self.d(in_range=False, minutes_oor=5.0, token_side=token_side)
            self.assertIn("P1 out of range", r)
            self.assertIn("dump" if token_side else "SOL side", r)
            self.assertIsNone(self.d(in_range=False, minutes_oor=4.99, token_side=token_side))
        self.assertIsNone(self.d(in_range=False, minutes_oor=None))     # first OOR tick
        self.assertIsNone(self.d(in_range=True, minutes_oor=30))

    def test_far_outside_the_range_closes_at_once(self):
        bins = dict(lower_bin=-44, upper_bin=0, in_range=False, minutes_oor=0.1)
        self.assertIsNone(self.d(active_bin=10, **bins))
        self.assertIn("P1 far above range", self.d(active_bin=11, **bins))
        self.assertIsNone(self.d(active_bin=-54, **bins))
        r = self.d(active_bin=-55, **bins)
        self.assertIn("P1 far below range", r)
        self.assertIn("dump", r)

    def test_price_leg_stop_boundary_and_fees(self):
        self.assertIn("P1 stop-loss", self.d(-4.0))
        self.assertIsNone(self.d(-3.99))
        leg = xp.price_leg_pct(-3.5, 0.005, 0.5)           # 1% of deposit in unclaimed fees
        self.assertAlmostEqual(leg, -4.5)
        self.assertIn("P1 stop-loss", self.d(-3.5, price_leg=leg))
        for fees, size in ((None, 0.5), (0.01, None), (0.01, 0), (-1, 0.5), ("x", 0.5), (float("nan"), 0.5)):
            self.assertEqual(xp.price_leg_pct(-3.5, fees, size), -3.5)

    def test_hard_cap_and_no_low_yield_or_sixty_minute_exit(self):
        self.assertIsNone(self.d(0.1, age_minutes=239.9))
        self.assertIsNone(self.d(0.1, age_minutes=60))
        self.assertIn("P1 max hold", self.d(0.1, age_minutes=240))

    def test_order_stop_loss_first_and_every_reason_is_prefixed(self):
        r = self.d(-5.0, 2.0, True, active_bin=99, upper_bin=0, in_range=False, minutes_oor=9, age_minutes=999)
        self.assertIn("P1 stop-loss", r)
        for reason in (self.d(5), self.d(1.0, 2.0, True), self.d(-4), self.d(age_minutes=300),
                       self.d(in_range=False, minutes_oor=6)):
            self.assertTrue(xp.is_p1_reason(reason), reason)


class FakeRedis:
    def __init__(self, oor_since=None, hold_until=None):
        self.oor_since, self.hold_until, self.calls = oor_since, hold_until, []

    def __call__(self, command, **_):
        self.calls.append(command)
        if command.startswith("redis-cli get") and "oor_since" in command:
            return (str(self.oor_since) if self.oor_since is not None else "(nil)", "", 0)
        if command.startswith("redis-cli get") and "ai_hold_until" in command:
            return (str(self.hold_until) if self.hold_until is not None else "(nil)", "", 0)
        return ("", "", 0)


def run_rules(meta, pnl, *, now=None, active_bin=-20, lower_bin=-44, upper_bin=0, in_range=True,
              oor_since=None, m5=None, h1=None, liq=100000.0, fees=0.0, age_min=10.0, fee_tvl=20.0):
    now = int(now or time.time())
    meta = dict(meta, pnl_currency="SOL", deployed_at=now - int(age_min * 60), size_sol=0.5)
    redis = FakeRedis(oor_since)
    scope = dict(vars(monitor), meta=meta, pnl_pct=pnl, pnl_sol_actual=pnl / 200, pos_addr="POS", pool="POOL",
                 pair="TOKEN-SOL", now=now, fee_per_tvl_24h=fee_tvl, fee_yield_available=True,
                 turnover_trailing_trigger_pct=1.2, turnover_trailing_drop_pct=0.6, trailing_trigger_pct=5.0,
                 trailing_drop_pct=1.5, stop_loss_pct=-8.0, max_bins_pumped_above=10, max_oor_minutes=30,
                 oor_downside_max_minutes=5, turnover_max_oor_minutes=3, turnover_sol_side_oor_minutes=5,
                 pulse_min_age_before_yield_check=30.0, min_age_before_yield_check=60.0,
                 min_fee_tvl_24h_limit=1.0, min_fee_tvl_24h_tight_limit=5.0, min_exit_liquidity_usd=7000.0,
                 turnover_max_hold_minutes=60, is_dry_run_stored=False, native_mark_valid=True,
                 indexed_pnl_available=True, active_bin=active_bin, lower_bin=lower_bin, upper_bin=upper_bin,
                 in_range=in_range, bp={"unclaimed_fees_sol": fees, "balances_sol": 0.5}, pnl_data=None,
                 pending_observers=[], run_command=redis, p1_pos=xp.is_p1(meta),
                 get_pool_liquidity_usd=lambda *a: (liq, h1, m5))
    with contextlib.redirect_stdout(io.StringIO()):
        exec(compile(RULES, monitor.__file__, "exec"), scope)
    return scope


P1_META = {"mode": "pulse", "strategy": "sol_bidask", "exit_profile": "p1", "signal": {"exit_profile": "p1"}}
LEGACY_META = {"mode": "pulse", "strategy": "sol_bidask"}


class MonitorRuleChainTests(unittest.TestCase):
    def test_legacy_pulse_rules_do_not_fire_for_p1(self):
        # -3% PnL with a dumping 5m candle and 1h trend: legacy pulse closes (downtrend /
        # fast-out); P1 holds until its own -4% stop.
        legacy = run_rules(LEGACY_META, -3.0, m5=-4.0, h1=-8.0)
        self.assertIsNotNone(legacy["close_reason"])
        p1 = run_rules(P1_META, -3.0, m5=-4.0, h1=-8.0)
        self.assertIsNone(p1["close_reason"])
        self.assertIn("P1 stop-loss", run_rules(P1_META, -4.0)["close_reason"])

    def test_no_low_yield_exit_for_p1(self):
        self.assertIn("Low yield", run_rules(LEGACY_META, 0.1, age_min=45, fee_tvl=0.5)["close_reason"])
        for age in (45, 61, 200):
            self.assertIsNone(run_rules(P1_META, 0.1, age_min=age, fee_tvl=0.5)["close_reason"])
        self.assertIn("P1 max hold", run_rules(P1_META, 0.1, age_min=240)["close_reason"])

    def test_trailing_needs_two_ticks_then_closes_on_a_point_six_drop(self):
        s = run_rules(dict(P1_META), 1.5)
        self.assertFalse(s["trailing_active"])
        s = run_rules(s["meta"], 1.6)
        self.assertTrue(s["trailing_active"])
        s = run_rules(s["meta"], 1.01)
        self.assertIsNone(s["close_reason"])
        s = run_rules(s["meta"], 1.0)
        self.assertIn("P1 trailing take-profit", s["close_reason"])
        self.assertEqual(s["meta"]["peak_pnl"], 1.6)

    def test_take_profit_and_oor_timeouts_on_either_side(self):
        self.assertIn("P1 take-profit", run_rules(P1_META, 5.0)["close_reason"])
        now = int(time.time())
        above = run_rules(P1_META, 0.8, now=now, active_bin=3, in_range=False, oor_since=now - 300)
        self.assertIn("P1 out of range", above["close_reason"])
        self.assertIn("SOL side", above["close_reason"])
        below = run_rules(P1_META, -1.0, now=now, active_bin=-46, in_range=False, oor_since=now - 300)
        self.assertIn("token-side dump exit", below["close_reason"])
        # Before 5 min nothing fires: no legacy SOL-side profit lock (+1.5%) for P1.
        early = run_rules(P1_META, 1.8, now=now, active_bin=3, in_range=False, oor_since=now - 290)
        self.assertIsNone(early["close_reason"])
        legacy = run_rules(LEGACY_META, 1.8, now=now, active_bin=3, in_range=False, oor_since=now - 290)
        self.assertIn("OOR SOL-side profit lock", legacy["close_reason"])

    def test_far_bins_close_at_once(self):
        self.assertIn("P1 far above range", run_rules(P1_META, 0.8, active_bin=11, in_range=False)["close_reason"])
        self.assertIn("P1 far below range", run_rules(P1_META, -2.0, active_bin=-55, in_range=False)["close_reason"])

    def test_rails_stay_and_win(self):
        rug = run_rules(P1_META, 5.5, m5=-25.0)
        self.assertTrue(rug["emergency_close"])
        self.assertIn("RUG velocity", rug["close_reason"])
        floor = run_rules(P1_META, -11.5)
        self.assertTrue(floor["emergency_close"])
        self.assertIn("EMERGENCY Stop-Loss", floor["close_reason"])
        thin = run_rules(P1_META, 0.2, liq=5000.0)
        self.assertTrue(thin["emergency_close"])
        self.assertIn("Thin pool liquidity", thin["close_reason"])


def run_guards(scope, *, hold_until, indicators_say=False):
    redis = FakeRedis(hold_until=hold_until)

    class Cli:
        report_only = False
        no_enforce = False
    scope = dict(scope, run_command=redis, cli=Cli(),
                 params={"INDICATORS_ENABLED": True, "INDICATORS_PRESET": "supertrend_or_rsi"},
                 check_local_indicators=lambda *a, **k: indicators_say, report_rows=[],
                 hold_block_reason=lambda meta, state: None)
    code = "for _ in [None]:\n" + textwrap.indent(GUARDS, "    ")
    with contextlib.redirect_stdout(io.StringIO()):
        exec(compile(code, monitor.__file__, "exec"), scope)
    return scope


class NonDeferralTests(unittest.TestCase):
    def test_ai_hold_and_indicators_cannot_defer_p1_tp_trailing_or_stop(self):
        future = int(time.time()) + 900
        s = run_rules(dict(P1_META), 1.5)
        s = run_rules(s["meta"], 1.6)
        trailing = run_rules(s["meta"], 1.0)
        for scope in (run_rules(P1_META, 5.2), trailing, run_rules(P1_META, -4.1),
                      run_rules(P1_META, 0.1, age_min=241)):
            reason = scope["close_reason"]
            self.assertTrue(xp.is_p1_reason(reason), reason)
            out = run_guards(scope, hold_until=future)
            self.assertEqual(out["close_reason"], reason)
            self.assertTrue(out["protected_risk_exit"])

    def test_a_legacy_discretionary_exit_is_still_holdable(self):
        # A legacy pulse low-yield close: the AI hold still defers it (unchanged).
        scope = run_rules(LEGACY_META, 0.1, age_min=45, fee_tvl=0.5)
        self.assertIn("Low yield", scope["close_reason"])
        out = run_guards(scope, hold_until=int(time.time()) + 900, indicators_say=None)
        self.assertIsNone(out["close_reason"])

    def test_report_row_marks_p1_reasons_hard_and_carries_the_profile(self):
        with patch.object(monitor, "run_command", lambda *a, **k: ("(nil)", "", 0)):
            row = monitor.build_report_row("POS", "T-SOL", "POOL", dict(P1_META, deployed_at=time.time()),
                                           None, 5.1, 0.02, True, 10.0, True, {}, 1.0, 1.0, 5.1, True,
                                           "P1 take-profit (+5.10% >= +5.0%)", time.time())
        self.assertTrue(row["hard_rule"])
        self.assertEqual(row["exit_profile"], "p1")


class JournalTests(unittest.TestCase):
    def test_close_row_carries_profile_peak_armed_and_no_canary_arm(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(monitor, "PROFILE_DIR", tmp), \
                patch.object(monitor, "run_command", lambda *a, **k: ("(nil)", "", 0)), \
                patch.dict(os.environ, {"PULSE_HOLD_CANARY": "1", xp.ENV: "legacy"}):
            meta = dict(P1_META, peak_pnl=1.6, trailing_active=True, size_sol=0.5)
            monitor.log_close("POOL", "T-SOL", meta, "POS", 1.0, 0.005, 10.0, 12.0,
                              "P1 trailing take-profit (peak +1.60%, now +1.00%, drop 0.60 >= 0.6 pp)",
                              [], False)
            monitor.log_close("POOL", "T-SOL", dict(LEGACY_META), "POS2", 1.0, 0.005, 10.0, 12.0, "x", [], False)
            monitor.log_close("POOL", "T-SOL", {"mode": "casual"}, "POS3", 1.0, 0.005, 10.0, 12.0, "x", [], False)
            rows = [json.loads(line) for line in
                    Path(tmp, "memories", "dlmm_closes.jsonl").read_text().splitlines()]
        self.assertEqual(rows[0]["exit_profile"], "p1")
        self.assertEqual(rows[0]["peak_pnl"], 1.6)
        self.assertTrue(rows[0]["trailing_armed"])
        self.assertIsNone(rows[0]["hold_canary_arm"])
        self.assertTrue(rows[0]["reason"].startswith("P1 "))
        self.assertEqual(rows[1]["exit_profile"], "legacy")
        self.assertIn(rows[1]["hold_canary_arm"], ("A", "B"))
        self.assertIsNone(rows[2]["exit_profile"])

    def test_reentry_shadow_counts_p1_non_loss_exits(self):
        q = monitor.reentry_shadow_qualifies
        self.assertTrue(q("P1 take-profit (+5.0%)", 5.0, None, None))
        self.assertTrue(q("P1 trailing take-profit (...)", 1.0, None, None))
        self.assertTrue(q("P1 far above range (...)", 1.0, 20, 0))
        self.assertTrue(q("P1 out of range 5.0m >= 5m (SOL side)", 0.5, 3, 0))
        self.assertFalse(q("P1 out of range 5.0m >= 5m (token-side dump exit)", -1, -50, 0))
        self.assertFalse(q("P1 stop-loss (...)", -4, None, None))


def close(i, ts, pnl_sol, profile="p1", deposit=0.5):
    rec = {"ts": ts, "mode": "pulse", "position": f"P{profile}{i}", "pool": f"pool{i % 7}",
           "pnl_sol": pnl_sol, "pnl_basis": "realized", "size_sol": deposit,
           "reason": "P1 take-profit (+5.0%)" if profile == "p1" else "Trailing Take-Profit hit"}
    if profile:
        rec["exit_profile"] = profile
    return rec


class KillRuleTests(unittest.TestCase):
    NOW = 1_800_000_000

    def report(self, rows, since=None):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "memories"))
            with open(os.path.join(tmp, "memories", "dlmm_closes.jsonl"), "w") as f:
                for r in rows:
                    f.write(json.dumps(r) + "\n")
            return cohort.exit_profile_report(tmp, "p1", since, None, now=self.NOW)

    def legacy(self, n=40):
        return [close(i, self.NOW - 3600 * (i + 1), 0.001 if i % 10 else -0.004, "legacy") for i in range(n)]

    def test_single_large_loss_reverts(self):
        text = self.report(self.legacy() + [close(1, self.NOW - 60, -0.031)])
        self.assertIn("Kill rule (p1): REVERT: a single close lost", text)
        self.assertIn("PULSE_EXIT_PROFILE=legacy", text)

    def test_wait_then_mean_and_ci_revert(self):
        few = [close(i, self.NOW - 60 * i, 0.002) for i in range(10)]
        self.assertIn("Kill rule (p1): WAIT", self.report(self.legacy() + few))
        losing = [close(i, self.NOW - 60 * i, -0.002 - 0.0001 * (i % 3)) for i in range(16)]
        self.assertIn("REVERT: mean per close", self.report(self.legacy() + losing))

    def test_tail_reverts_at_thirty_when_worse_than_legacy_by_over_one_and_a_half_points(self):
        # legacy worst-5% (k=2 of 40) = -0.8%; p1 worst-5% (k=1 of 30) = -2.6% -> gap 1.8 pp.
        p1 = [close(i, self.NOW - 60 * i, 0.004 if i else -0.013) for i in range(30)]
        text = self.report(self.legacy() + p1)
        self.assertIn("Kill rule (p1): REVERT: worst-5% mean -2.60% vs legacy_30d -0.80%", text)
        p1_ok = [close(i, self.NOW - 60 * i, 0.004 if i else -0.011) for i in range(30)]  # gap 1.4 pp
        self.assertIn("Kill rule (p1): KEEP", self.report(self.legacy() + p1_ok))

    def test_legacy_baseline_is_the_last_thirty_days_and_since_filters_p1(self):
        old = [close(i, self.NOW - 40 * 86400, -0.02, "legacy") for i in range(5)]
        pre = [close(i, self.NOW - 86400, 0.001, None) for i in range(3)]  # pre-P1 rows count as legacy
        early_p1 = [close(9, self.NOW - 20 * 86400, 0.001)]
        text = self.report(self.legacy(10) + old + pre + early_p1 + [close(1, self.NOW - 60, 0.001)],
                           since="2027-01-15")
        self.assertIn("baseline = 13 legacy pulse closes in the last 30 days", text)
        self.assertIn(": 1 p1 closes;", text)
        self.assertIn("p1 exits: P1 take-profit 1.", text)
        with self.assertRaises(ValueError):
            cohort.exit_profile_report("/nonexistent", "legacy")


class ReportFixTests(unittest.TestCase):
    """2026-12-04 report fix: pre-P1 pulse rows are legacy; unreconciled p1 closes are shown."""
    NOW, report, legacy = KillRuleTests.NOW, KillRuleTests.report, KillRuleTests.legacy

    def test_close_profile_defaults_legacy_for_pulse_rows_without_the_field(self):
        self.assertEqual(xp.close_profile({"mode": "pulse"}), "legacy")
        self.assertEqual(xp.close_profile({"mode": "pulse", "exit_profile": None, "signal": {}}), "legacy")
        self.assertEqual(xp.close_profile({"mode": "pulse", "exit_profile": "bogus"}), "legacy")
        self.assertEqual(xp.close_profile({"mode": "pulse", "signal": {"exit_profile": "p1"}}), "p1")
        self.assertIsNone(xp.close_profile({"mode": "casual"}))
        self.assertIsNone(xp.close_profile(None))

    def test_pre_p1_rows_with_no_or_null_field_fill_the_baseline(self):
        rows = []
        for i in range(12):
            r = close(i, self.NOW - 3600 * (i + 1), 0.001, None)
            if i % 2:
                r["exit_profile"] = None   # journaled as null by the monitor's own field
            rows.append(r)
        rows.append(dict(close(99, self.NOW - 3600, 0.001, None), mode="casual"))  # never a baseline
        text = self.report(rows + [close(1, self.NOW - 60, 0.001)])
        self.assertIn("baseline = 12 legacy pulse closes", text)

    def test_unreconciled_p1_closes_are_reported_as_pending(self):
        waiting = dict(close(1, self.NOW - 60, -1e-9), pnl_basis="pre_swap_mark", pair="TOKEN-SOL")
        text = self.report(self.legacy(5) + [waiting, close(2, self.NOW - 120, 0.001)])
        self.assertIn(": 2 p1 closes;", text)
        self.assertIn("p1 pending reconciliation: 1 (TOKEN-SOL)", text)
        self.assertNotIn("pending reconciliation", self.report(self.legacy(5) + [close(2, self.NOW, 0.001)]))

    def test_missing_journal_is_called_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = cohort.exit_profile_report(tmp, "p1", None, None, now=self.NOW)
        self.assertIn("WARNING: no close journal at", text)
        self.assertIn("baseline = 0 legacy", text)


if __name__ == "__main__":
    unittest.main()
