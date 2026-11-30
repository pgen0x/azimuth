"""Phantom-slot pruning (audit row 9): synthetic Redis, API and RPC; nothing real is read or written."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dlmm_pipeline as pipeline  # noqa: E402

H = 3600
T0 = 2_000_000_000
POS = "P" * 44
LIVE = "L" * 44


class Verdict(unittest.TestCase):
    def test_unbroken_day_of_unknowns_prunes(self):
        st = {}
        for i, t in enumerate([T0, T0 + 6 * H, T0 + 12 * H, T0 + 18 * H]):
            self.assertFalse(pipeline.unknown_absence_verdict(st, POS, t, None), i)
        self.assertTrue(pipeline.unknown_absence_verdict(st, POS, T0 + 24 * H, None))
        self.assertEqual(st[POS]["checks"], 5)

    def test_needs_both_the_span_and_the_checks(self):
        st = {}
        pipeline.unknown_absence_verdict(st, POS, T0, None)
        self.assertFalse(pipeline.unknown_absence_verdict(st, POS, T0 + 24 * H, None))  # gap > 6h: restart
        st = {}
        for t in (T0, T0 + 5 * H, T0 + 10 * H, T0 + 15 * H, T0 + 20 * H):
            pipeline.unknown_absence_verdict(st, POS, t, None)
        self.assertFalse(pipeline.unknown_absence_verdict(st, POS, T0 + 24 * H - 1, None))  # just under a day
        st = {POS: {"first": T0, "last": T0 + 23 * H, "checks": 1}}
        self.assertFalse(pipeline.unknown_absence_verdict(st, POS, T0 + 24 * H, None))  # only 2 checks

    def test_any_rpc_answer_or_bad_record_resets(self):
        st = {POS: {"first": T0, "last": T0 + 23 * H, "checks": 9}}
        self.assertFalse(pipeline.unknown_absence_verdict(st, POS, T0 + 24 * H, True))
        self.assertNotIn(POS, st)
        st = {POS: {"first": T0, "last": T0 + 23 * H, "checks": 9}}
        self.assertFalse(pipeline.unknown_absence_verdict(st, POS, T0 + 24 * H, False))  # caller prunes on proof
        self.assertNotIn(POS, st)
        for bad in ("x", {"first": "0"}, {"first": T0, "last": T0 + 30 * H, "checks": 9}):
            st = {POS: bad}
            self.assertFalse(pipeline.unknown_absence_verdict(st, POS, T0 + 25 * H, None))
            self.assertEqual(st[POS]["checks"], 1)


class Reconcile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.profile = Path(self.tmp.name)
        (self.profile / "memories").mkdir()
        (self.profile / ".env").write_text("SOLANA_PUBLIC_KEY=synthetic-wallet\n")
        self.redis = {"set": {POS, LIVE},
                      "kv": {f"sol:dlmm:position:{POS}": json.dumps({"deployed_at": T0 - 10 * H, "mode": "pulse"}),
                             f"sol:dlmm:position:{LIVE}": json.dumps({"deployed_at": T0 - 10 * H, "mode": "pulse"})}}
        self.api = [LIVE]
        self.rpc = {POS: None, LIVE: True}

    def tearDown(self):
        self.tmp.cleanup()

    def run_command(self, cmd, **kw):
        if cmd == "redis-cli smembers sol:dlmm:active_positions":
            return "\n".join(sorted(self.redis["set"])) or "(empty set)", "", 0
        if cmd.startswith("redis-cli get "):
            return self.redis["kv"].get(cmd.split('"')[1], "(nil)"), "", 0
        if cmd.startswith("redis-cli srem "):
            self.redis["set"].discard(cmd.split('"')[1])
            return "1", "", 0
        if cmd.startswith("redis-cli del "):
            self.redis["kv"].pop(cmd.split('"')[1], None)
            return "1", "", 0
        if cmd.startswith("redis-cli keys "):
            return "\n".join(self.redis["kv"]) or "(empty array)", "", 0
        raise AssertionError("unexpected command " + cmd)

    def reconcile(self, now):
        body = json.dumps({"pools": [{"listPositions": list(self.api)}]}).encode()

        class Resp:
            def __enter__(s):
                return s

            def __exit__(s, *a):
                return False

            def read(s):
                return body
        with patch.object(pipeline, "PROFILE_DIR", str(self.profile)), \
                patch.object(pipeline, "run_command", side_effect=self.run_command), \
                patch.object(pipeline, "position_live_onchain", side_effect=lambda a: self.rpc.get(a)), \
                patch.object(pipeline.urllib.request, "urlopen", return_value=Resp()), \
                patch.object(pipeline.time, "time", return_value=now), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            got = pipeline.reconcile_redis_vs_meteora()
        return got, out.getvalue()

    def pruned_rows(self):
        f = self.profile / "memories" / pipeline.RECONCILE_PRUNED_FILE
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def test_phantom_is_pruned_after_a_day_and_journaled(self):
        for t in range(T0, T0 + 24 * H, 4 * H):
            got, out = self.reconcile(t)
            self.assertEqual(got, {LIVE})
            self.assertIn(POS, self.redis["set"])
            self.assertIn("RPC has not confirmed absence", out)
        got, out = self.reconcile(T0 + 24 * H)
        self.assertNotIn(POS, self.redis["set"])
        self.assertIn(LIVE, self.redis["set"])                     # the live one is never touched
        self.assertIn(f"Pruning {POS[:20]}...: RPC unknown and absent from the portfolio API for 24.0h (7 checks)", out)
        self.assertEqual([(r["position"], r["reason"], r["first_unknown"], r["checks"]) for r in self.pruned_rows()],
                         [(POS, "rpc_unknown_api_absent", T0, 7)])
        state = json.loads((self.profile / "memories" / pipeline.RECONCILE_UNKNOWN_FILE).read_text())
        self.assertEqual(state, {})

    def test_api_listing_or_rpc_answer_resets_the_clock(self):
        for t in range(T0, T0 + 16 * H, 4 * H):
            self.reconcile(t)
        self.api = [LIVE, POS]                                     # the API lists it once
        self.reconcile(T0 + 16 * H)
        self.api = [LIVE]
        for t in range(T0 + 20 * H, T0 + 40 * H, 4 * H):
            self.reconcile(t)
        self.assertIn(POS, self.redis["set"])                      # 20h since the reset: kept
        self.rpc[POS] = True
        self.reconcile(T0 + 44 * H)
        self.rpc[POS] = None
        self.reconcile(T0 + 48 * H)
        self.assertIn(POS, self.redis["set"])
        self.assertEqual(self.pruned_rows(), [])

    def test_young_positions_and_proved_absence_keep_their_old_rules(self):
        self.redis["kv"][f"sol:dlmm:position:{POS}"] = json.dumps({"deployed_at": T0 - H})
        for t in range(T0, T0 + H, 600):
            self.reconcile(t)
        self.assertIn(POS, self.redis["set"])                      # < 2h old: skipped entirely
        self.rpc[POS] = False
        _, out = self.reconcile(T0 + 2 * H)
        self.assertNotIn(POS, self.redis["set"])
        self.assertIn("Removing RPC-confirmed absent position", out)
        self.assertEqual(self.pruned_rows(), [])                   # not an unknown-absence prune

    def test_api_failure_returns_none_and_changes_nothing(self):
        with patch.object(pipeline, "PROFILE_DIR", str(self.profile)), \
                patch.object(pipeline, "run_command", side_effect=self.run_command), \
                patch.object(pipeline.urllib.request, "urlopen", side_effect=OSError("down")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(pipeline.reconcile_redis_vs_meteora())
        self.assertEqual(self.redis["set"], {POS, LIVE})


class SlotsFullJournal(unittest.TestCase):
    def test_slot_refusal_records_the_api_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp)
            params = dict(MIN_TVL_USD=10000, MIN_FEE_TVL_24H=1, MIN_ORGANIC_SCORE=60,
                          MIN_MCAP_USD=150000, MIN_HOLDERS=100, MAX_POSITIONS=2)
            for api, want in (({LIVE}, 1), (None, None)):
                with patch.object(pipeline, "PROFILE_DIR", str(profile)), \
                        patch.object(pipeline.sys, "argv", ["pipeline", "--mode", "pulse", "--from-batch", "[]"]), \
                        patch.object(pipeline, "load_soul_dlmm_params", return_value=params), \
                        patch.object(pipeline, "reconcile_redis_vs_meteora", return_value=api), \
                        patch.object(pipeline, "active_positions_for_mode", return_value=[POS, LIVE]), \
                        patch.object(pipeline, "get_active_positions_count_for_mode", return_value=2), \
                        patch.object(pipeline, "record_pipeline_candidates", return_value=0), \
                        patch.object(pipeline, "defer_capacity_signals"), \
                        contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(SystemExit) as stop:
                        pipeline.main()
                self.assertEqual(stop.exception.code, 0)
                row = json.loads((profile / "memories" / pipeline.CAPACITY_SKIPS_FILE).read_text().splitlines()[-1])
                self.assertEqual((row["reason"], row["mode"], row["redis_count"], row["cap"], row["api_count"]),
                                 ("slots_full", "pulse", 2, 2, want))


if __name__ == "__main__":
    unittest.main()
