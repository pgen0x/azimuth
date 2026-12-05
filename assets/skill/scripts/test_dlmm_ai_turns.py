"""Outcome-aware AI route probe (dlmm_ai_turns.py + dlmm_ai_health.py): synthetic journals only."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dlmm_ai_turns as t  # noqa: E402

T0 = 2_000_000_000


class Classify(unittest.TestCase):
    def test_outcomes(self):
        cases = [
            ("🚀 DEPLOYED WASTED-SOL\nPosition Size | 0.1", 0, "deployed"),
            ("🧪 DRY RUN DEPLOY X", 0, "deployed"),
            ("Aborting: --from-signal record missing required fields: volatility", 1, "abort:missing_field"),
            ("Aborting: --from-signal pool not in a delivered pulse signal (x); use --from-pool", 1, "abort:not_delivered"),
            ("Aborting: --from-pool: no pulse signal for P delivered in the last 30 min", 1, "abort:not_delivered"),
            ("Aborting: --from-signal is not valid JSON: Expecting ','", 1, "abort:parse"),
            ("Aborting: --from-pool is not a Solana pool address: 'x'", 1, "abort:parse"),
            ("Deployment failed: ENTRY REFUSED: risk pause (dd=31.0%; drawdown)", 1, "executor:entry_refused:risk_pause"),
            ("Deployment failed: ENTRY PENDING: unreadable reservation W.json", 1,
             "executor:entry_pending:unreadable_reservation_w_json"),
            ("Deployment failed: native reserve would fall below 0.02 SOL", 1, "wallet:native_reserve"),
            ("[SKIP] Wallet 0.120 SOL < 0.165 SOL entry minimum", 0, "wallet:floor"),
            ("Deployment failed: simulation error", 1, "executor:deploy_failed"),
            ("Traceback ...", 2, "executor:exit_2"),
            ("nothing recognisable", 0, "gate:unknown"),
            ("Signalled candidate failed conviction gates.", 0, "gate:conviction_floor"),
        ]
        for text, code, want in cases:
            self.assertEqual(t.classify_outcome(text, code), want, text)
        self.assertTrue(t.classify_outcome(
            "Deployment failed: ENTRY REFUSED: a previous exit is awaiting verified SOL settlement", 1)
            .startswith("executor:entry_refused:a_previous_exit"))
        for wallet in ("wallet:floor", "wallet:native_reserve", "executor:entry_refused:x", "executor:entry_pending:x"):
            self.assertTrue(t.is_wallet_fault(wallet))
        for not_wallet in ("abort:parse", "executor:deploy_failed", "gate:x", "deployed"):
            self.assertFalse(t.is_wallet_fault(not_wallet))

    def test_simulation_refusals_are_neither_wallet_nor_ai_faults(self):
        failed = ('Deployment failed: ENTRY REFUSED: entry simulation failed ({"InstructionError":[2,'
                  '{"Custom":6040}]}; logs: Program log: bin slippage | Program X failed)')
        cases = [
            (failed, 1, "executor:entry_refused:simulation_failed"),
            ("Deployment failed: ENTRY REFUSED: native reserve simulation unmeasured (balance unreadable)", 1,
             "executor:entry_refused:simulation_unmeasured"),
            ("Deployment failed: ENTRY REFUSED: native reserve simulation unmeasured (balance moved 5->6)", 1,
             "executor:entry_refused:simulation_unmeasured"),
            ("Deployment failed: ENTRY REFUSED: native reserve simulation unmeasured", 1,   # pre-split text
             "executor:entry_refused:simulation_unmeasured"),
            ("Deployment failed: ENTRY REFUSED: rent/fees would breach 0.2 SOL native reserve", 1,
             "wallet:native_reserve"),
            ("Deployment failed: native reserve would fall below 0.02 SOL", 1, "wallet:native_reserve"),
        ]
        for text, code, want in cases:
            self.assertEqual(t.classify_outcome(text, code), want, text)
        for outcome in t.SIMULATION_REFUSALS:
            self.assertFalse(t.is_wallet_fault(outcome))
            self.assertFalse(outcome.startswith("abort:"))
        self.assertTrue(t.is_wallet_fault("wallet:native_reserve"))

    def test_simulation_refusals_do_not_trip_either_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp)
            with open(mem / t.TURNS_FILE, "w") as f:
                for i in range(10):
                    outcome = "executor:entry_refused:simulation_failed" if i < 6 else "gate:x"
                    f.write(json.dumps({"ts": T0 - 600, "session_id": f"s{i}", "mode": "pulse",
                                        "entry": "from_pool", "outcome": outcome, "duration_s": 3.0}) + "\n")
            v = t.verdict(str(mem), T0)
        self.assertEqual((v["state"], v["ai_faults"], v["wallet_faults"], v["wallet_refusal"]),
                         ("healthy", 0, 0, False))

    def test_canonical_gate_ids_label_gate_rejects(self):
        self.assertEqual(t.classify_outcome("Skipping X-SOL - 5m dump", 0, ["momentum_m5_dump"]),
                         "gate:momentum_m5_dump")
        self.assertEqual(t.classify_outcome("x", 0, ["pvp", "downtrend_h6"]), "gate:downtrend_h6")  # last wins
        self.assertEqual(t.classify_outcome("REJECT: close 0.00085105 rsi 55.7 st bearish", 0, ["entry_timing"]),
                         "gate:entry_timing")
        # Deploys, aborts, wallet and executor outcomes still win over a recorded reject.
        self.assertEqual(t.classify_outcome("🚀 DEPLOYED X", 0, ["pvp"]), "deployed")
        self.assertEqual(t.classify_outcome("Aborting: --from-pool is not a Solana pool address: 'x'", 1,
                                            ["pvp"]), "abort:parse")
        self.assertEqual(t.classify_outcome("[SKIP] Wallet 0.1 SOL", 0, ["pvp"]), "wallet:floor")
        self.assertEqual(t.classify_outcome("Traceback", 2, ["pvp"]), "executor:exit_2")
        self.assertEqual(t.classify_outcome("nothing", 0, []), "gate:unknown")

    def test_fallback_slug_carries_no_numbers(self):
        for text in ("REJECT: close 0.00085105 rsi 55.7 st bearish",
                     "REJECTED — close 1,234.5 rsi 12 st bearish (-3.5%)",
                     "[SKIP] close 8.693e-02 rsi 34.7 st bearish"):
            out = t.classify_outcome(text, 0)
            self.assertEqual(out, "gate:close_rsi_st_bearish", text)
            self.assertFalse(any(ch.isdigit() for ch in out), out)


class Verdict(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.profile = Path(self.tmp.name)
        self.mem = self.profile / "memories"
        self.mem.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def turns(self, outcomes, ts=T0 - 600, guard_only=0, start=0, duration=12.0):
        with open(self.mem / t.TURNS_FILE, "a") as f, open(self.mem / t.GUARD_FILE, "a") as g:
            for i, o in enumerate(outcomes):
                sid = f"s{start + i}"
                f.write(json.dumps({"ts": ts, "session_id": sid, "mode": "pulse", "entry": "from_pool",
                                    "outcome": o, "duration_s": duration}) + "\n")
                g.write(json.dumps({"ts": ts + 5, "session_id": sid, "status": "receipt_report"}) + "\n")
            for j in range(guard_only):                    # agent turns that never called the pipeline
                g.write(json.dumps({"ts": ts, "session_id": f"g{start + j}", "status": "no_execution_claim"}) + "\n")

    def test_three_aborts_in_ten_turns_is_faulty_and_the_probe_exits_17(self):
        self.turns(["abort:parse", "abort:missing_field", "abort:not_delivered"] + ["gate:x"] * 7)
        v = t.verdict(str(self.mem), T0)
        self.assertEqual((v["state"], v["turns"], v["ai_faults"]), ("faulty", 10, 3))
        import dlmm_ai_health
        with patch.object(sys, "argv", ["dlmm_ai_health.py", "--profile", str(self.profile),
                                        "--hermes-root", "/nonexistent"]), \
                patch.object(t.time, "time", return_value=T0), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(dlmm_ai_health.main(), 17)
        self.assertIn("AI probe route faulty: 3/10 agent turns faulted in 6h", out.getvalue())

    def test_wallet_refusals_are_not_ai_faults(self):
        self.turns(["executor:entry_refused:settlement"] * 3 + ["gate:x"] * 7)
        v = t.verdict(str(self.mem), T0)
        self.assertEqual((v["state"], v["wallet_faults"], v["ai_faults"], v["wallet_refusal"]),
                         ("healthy", 3, 0, False))

    def test_mostly_wallet_refusals_stay_healthy_and_flag_wallet_refusal(self):
        self.turns(["executor:entry_refused:settlement"] * 4 + ["wallet:floor"] * 2 + ["abort:parse"] * 4)
        v = t.verdict(str(self.mem), T0)
        self.assertEqual((v["state"], v["wallet_refusal"]), ("healthy", True))  # 40% aborts, but the wallet decides

    def test_nine_turns_is_no_verdict(self):
        self.turns(["abort:parse"] * 9)
        self.assertEqual(t.verdict(str(self.mem), T0)["state"], "insufficient")

    def test_no_pipeline_call_and_slow_runs_are_ai_faults(self):
        self.turns(["gate:x"] * 7, guard_only=3)
        self.assertEqual(t.verdict(str(self.mem), T0)["ai_faults"], 3)

    def test_slow_runs_are_ai_faults(self):
        self.turns(["gate:x"] * 7)
        self.turns(["deployed"] * 3, start=7, duration=301)
        self.assertEqual(t.verdict(str(self.mem), T0)["state"], "faulty")

    def test_window_is_six_hours(self):
        self.turns(["abort:parse"] * 10, ts=T0 - 6 * 3600 - 10)
        self.assertEqual(t.verdict(str(self.mem), T0)["turns"], 0)

    def test_two_hour_cooloff_then_one_ai_batch_is_allowed(self):
        self.turns(["abort:parse"] * 4 + ["gate:x"] * 6)
        first = t.judge(str(self.profile), now=T0)
        self.assertEqual((first["state"], first["cooloff_until"]), ("faulty", T0 + 2 * 3600))
        self.assertEqual(t.judge(str(self.profile), now=T0 + 3600)["state"], "faulty")   # held
        after = t.judge(str(self.profile), now=T0 + 2 * 3600 + 1)
        self.assertEqual(after["state"], "insufficient")                                  # AI allowed again
        self.assertEqual(after["judge_from"], T0 + 2 * 3600)
        # The next window re-judges only turns since the cool-off ended.
        self.turns(["abort:parse"] * 3 + ["gate:x"] * 7, ts=T0 + 3 * 3600, start=100)
        self.assertEqual(t.judge(str(self.profile), now=T0 + 3 * 3600 + 60)["state"], "faulty")


class Recording(unittest.TestCase):
    def run_main(self, main, argv, env):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            try:
                t.run_recorded(main, argv, tmp, env=env)
                code = 0
            except SystemExit as e:
                code = e.code
            path = Path(tmp) / "memories" / t.TURNS_FILE
            rows = [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []
        return code, rows

    def test_agent_pipeline_calls_are_journaled(self):
        env = {"DLMM_REPORT_SESSION": "sess-1"}
        code, rows = self.run_main(lambda: print("🚀 DEPLOYED X"), ["p", "--from-pool", "P", "--mode", "pulse"], env)
        self.assertEqual((code, rows[0]["outcome"], rows[0]["session_id"], rows[0]["entry"], rows[0]["mode"]),
                         (0, "deployed", "sess-1", "from_pool", "pulse"))

        def aborts():
            print("Aborting: --from-pool: no pulse signal for P delivered in the last 30 min")
            sys.exit(1)
        code, rows = self.run_main(aborts, ["p", "--from-pool", "P", "--mode=pulse"], env)
        self.assertEqual((code, rows[0]["outcome"]), (1, "abort:not_delivered"))   # the exit code is kept

    def test_the_pipeline_reject_gate_labels_the_turn_and_does_not_leak(self):
        import dlmm_candidate_watch as cw
        env = {"DLMM_REPORT_SESSION": "sess-2"}
        argv = ["p", "--from-pool", "P", "--mode", "pulse"]

        def rejects():
            cw.record_pipeline_reject("/nonexistent", "pulse", "downtrend_h6", "P", None, None, "X-SOL")
            print("Skipping X-SOL - h6 downtrend -14.2% (bar -12%)")
            print("❌ No candidates survived the gates.")
        with patch.dict("os.environ", {"DLMM_REJECT_IDENTITY": ""}):   # identity off: still labelled, no I/O
            self.assertEqual(self.run_main(rejects, argv, env)[1][0]["outcome"], "gate:downtrend_h6")
            # The next turn starts clean: a run with no reject is not labelled by the previous one.
            self.assertEqual(self.run_main(lambda: print("nothing"), argv, env)[1][0]["outcome"], "gate:unknown")

    def test_canonical_gate_turns_stay_non_faults(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp)
            with open(mem / t.TURNS_FILE, "w") as f:
                for i, gate in enumerate(["momentum_m5_dump", "downtrend_h6", "pool_cash_upper_bound",
                                          "thin_liquidity", "live_gate", "entry_timing"] * 2):
                    f.write(json.dumps({"ts": T0 - 600, "session_id": f"s{i}", "mode": "pulse",
                                        "entry": "from_pool", "outcome": "gate:" + gate,
                                        "duration_s": 3.0}) + "\n")
            v = t.verdict(str(mem), T0)
        self.assertEqual((v["state"], v["ai_faults"], v["wallet_faults"], v["turns"]), ("healthy", 0, 0, 12))

    def test_other_runs_write_nothing(self):
        for argv, env in ((["p", "--from-pool", "P"], {}), (["p", "--from-batch", "[]"], {"DLMM_REPORT_SESSION": "s"})):
            self.assertEqual(self.run_main(lambda: print("x"), argv, env)[1], [])


if __name__ == "__main__":
    unittest.main()
