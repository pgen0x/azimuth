"""Entry left-tail study (dlmm_entry_tail_study.py): synthetic rows only, no network."""
import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dlmm_entry_tail_study as t  # noqa: E402

T0 = 2_000_000_000


def row(sol, pool="p", ts=T0, dump=False, pop="live", **f):
    feats = {k: None for k in t.FEATURES}
    feats.update(f)
    return {"pool": pool, "ts": ts, "pop": pop, "sol": sol, "raw_sol": None, "dump": dump,
            "has_entry_file": True, "f": feats}


def planted(n=200, seed=3):
    """Mostly small wins; entries with swap_count > 50 dump hard."""
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        bad = i % 5 == 0
        sol = rng.uniform(-0.06, -0.03) if bad else rng.uniform(0.0, 0.004)
        rows.append(row(sol, pool=f"p{i % 40}", ts=T0 + i * 60, dump=bad,
                        swap_count=float(60 + i % 7 if bad else 5 + i % 20), holders=float(1000 + i)))
    return rows


class Features(unittest.TestCase):
    def test_entry_fields_and_notes(self):
        e = {"signal": {"tvl": 20000, "entry_live_gates": {"h1_pct": 3.5, "pool_liquidity_usd": 9000},
                        "audit": {"bot_pct": 21.0}, "fee_gate": {"below_old_bar": True}},
             "risk_sizing": {"entry_route": "hermes_ai", "adjustment_notes": ["smart+10", "dev_close-25"]}}
        f = t.features(e, T0)
        self.assertEqual(f["tvl_usd"], 20000.0)
        self.assertEqual(f["h1_pct"], 3.5)
        self.assertEqual(f["liquidity_usd"], 9000.0)
        self.assertEqual(f["bot_pct"], 21.0)
        self.assertEqual(f["smart_bonus"], 10.0)
        self.assertEqual(f["kol_bonus"], 0.0)          # notes exist, tag absent -> 0 bonus
        self.assertIs(f["note_dev_close"], True)
        self.assertIs(f["note_bundler"], False)
        self.assertEqual(f["route"], "hermes_ai")
        self.assertIs(f["below_old_bar"], True)
        self.assertIsNotNone(f["utc_hour"])

    def test_unknown_is_none_never_zero(self):
        f = t.features({"signal": {}}, T0)
        for k in ("h1_pct", "liquidity_usd", "smart_bonus", "note_dev_close", "route", "relaxed_any"):
            self.assertIsNone(f[k], k)

    def test_h1_falls_back_to_signal(self):
        self.assertEqual(t.features({"signal": {"h1": -2}}, T0)["h1_pct"], -2.0)

    def test_merge_prefers_entry_file(self):
        m = t._merge({"signal": {"tvl": 1, "h1": 5}, "risk_sizing": {"entry_route": "x"}},
                     {"signal": {"tvl": 2}})
        self.assertEqual(m["signal"], {"tvl": 2, "h1": 5})
        self.assertEqual(m["risk_sizing"], {"entry_route": "x"})


class Split(unittest.TestCase):
    def test_time_split_and_tail(self):
        rows = [row(i / 100, ts=T0 + 10 - i) for i in range(10)]
        d, h = t.split(rows)
        self.assertEqual((len(d), len(h)), (7, 3))
        self.assertTrue(max(r["ts"] for r in d) <= min(r["ts"] for r in h))
        t.tail_flags(d)
        self.assertEqual(sum(r["tail"] for r in d), 1)
        self.assertEqual(min(d, key=lambda r: r["sol"])["tail"], True)

    def test_unknown_bucket_kept_apart(self):
        rows = [row(0.0, holders=float(i)) for i in range(20)] + [row(-1.0) for _ in range(3)]
        t.tail_flags(rows)
        bs = t.buckets(rows, "holders")
        self.assertEqual(bs[-1][0], "holders unknown")
        self.assertEqual(len(bs[-1][2]), 3)
        self.assertEqual(sum(len(b[2]) for b in bs[:-1]), 20)


class Rules(unittest.TestCase):
    def test_picks_the_planted_bad_bucket(self):
        d = t.tail_flags(planted())
        rules = t.pick_rules(d)
        self.assertTrue(rules)
        self.assertEqual(rules[0]["features"], ["swap_count"])
        self.assertTrue(all(len(r["features"]) <= 2 for r in rules))
        self.assertLessEqual(len(rules), t.MAX_RULES)

    def test_no_rule_without_a_losing_tail_bucket(self):
        d = t.tail_flags([row(0.001 * (i % 3), pool=f"p{i}", holders=float(i)) for i in range(100)])
        self.assertEqual(t.pick_rules(d), [])

    def test_unknown_never_drops(self):
        rule = {"name": "x", "features": ["holders"], "preds": [t._range_pred("holders", -1e18, 10)]}
        self.assertFalse(t.drops(rule, row(0)["f"]))
        self.assertTrue(t.drops(rule, row(0, holders=5.0)["f"]))

    def test_evaluate_and_bar_pass_on_planted_holdout(self):
        d = t.tail_flags(planted(seed=3))
        h = t.tail_flags(planted(seed=4))
        rule = t.pick_rules(d)[0]
        m = t.evaluate(rule, h)
        # The top quintile edge sits on a bad value, so some bad entries stay kept.
        self.assertTrue(30 <= m["dropped_n"] <= 40, m["dropped_n"])
        self.assertLessEqual(m["dropped_share"], 0.2)
        self.assertEqual(m["dump_caught"], m["dropped_n"])   # only bad entries are dropped
        self.assertGreaterEqual(m["tail_caught"], m["tail_n"] // 2)
        self.assertGreater(m["total_kept"], m["total_all"])
        self.assertLess(m["dropped_ci"][1], 0)
        self.assertGreater(m["worst5_gain"], 0.3)
        ok, fails = t.bar(m)
        self.assertTrue(ok, fails)
        self.assertEqual(t.verdict(m, m)[0], "PROMOTE (proposal)")

    def test_bar_fails_when_dropping_winners(self):
        h = t.tail_flags(planted(seed=4))
        rule = {"name": "low swaps", "features": ["swap_count"], "preds": [t._range_pred("swap_count", -1e18, 30)]}
        ok, fails = t.bar(t.evaluate(rule, h))
        self.assertFalse(ok)
        self.assertTrue(any("drops" in f for f in fails))
        self.assertTrue(any("costs net SOL" in f for f in fails))

    def test_verdict_sign_disagreement_is_inconclusive(self):
        h = t.tail_flags(planted(seed=4))
        rule = t.pick_rules(t.tail_flags(planted(seed=3)))[0]
        good = t.evaluate(rule, h)
        flipped = t.evaluate(rule, [dict(r, sol=-r["sol"]) for r in h])
        self.assertEqual(t.verdict(good, flipped)[0], "INCONCLUSIVE")
        none = t.evaluate(rule, [dict(row(0.0, swap_count=1.0), tail=False)])
        self.assertEqual(t.verdict(good, none)[0], "INCONCLUSIVE")


class Loaders(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mem = os.path.join(self.tmp.name, "memories")
        os.makedirs(os.path.join(self.mem, "dlmm_entries"))
        entry = {"mode": "pulse", "pool": "P1", "position": "POS1", "deployed_at": T0,
                 "signal": {"holders": 500, "entry_live_gates": {"h1_pct": 2.0}}}
        with open(os.path.join(self.mem, "dlmm_entries", "POS1.json"), "w") as f:
            json.dump(entry, f)
        closes = [
            {"mode": "pulse", "pool": "P1", "position": "POS1", "ts": T0 + 600, "age_min": 10,
             "reason": "EMERGENCY Stop-Loss (-9%)", "pnl_pct": -50.0, "signal": {"tvl": 9}},
            {"mode": "pulse", "pool": "P2", "position": "POS2", "ts": T0 + 900, "age_min": 5,
             "reason": "Low yield", "pnl_pct": 1.0, "signal": {"holders": 7}},
            {"mode": "turnover", "pool": "P3", "position": "POS3", "ts": T0, "pnl_pct": 1.0},
        ]
        with open(os.path.join(self.mem, "dlmm_closes.jsonl"), "w") as f:
            f.write("\n".join(json.dumps(c) for c in closes) + "\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_realized_rows_use_the_injected_join(self):
        seen = {}

        def fake_apply(records, path):
            seen["path"] = path
            for r in records:
                if r["position"] == "POS1":
                    r.update(pnl_pct=-4.0, pnl_basis="realized")
                else:
                    r["pnl_basis"] = "mark"
            return records

        rows, gaps = t.realized_rows(self.tmp.name, fake_apply)
        self.assertEqual(seen["path"], os.path.join(self.mem, "dlmm_realized.jsonl"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(gaps["unmeasured"], 1)        # the mark-only close is a gap, not 0
        r = rows[0]
        self.assertAlmostEqual(r["sol"], -0.02)        # -4% of 0.5 SOL, never the -50% mark
        self.assertTrue(r["dump"])
        self.assertEqual(r["ts"], T0)
        self.assertEqual(r["f"]["holders"], 500.0)
        self.assertEqual(r["f"]["tvl_usd"], 9.0)
        self.assertEqual(r["f"]["h1_pct"], 2.0)

    def test_modelled_rows_join_live_and_keep_screen_thin(self):
        replay = {"results": [
            {"pop": "live", "pool": "P1", "ts": T0, "h1": 9.0, "m5": 1.0, "step": 100,
             "base": {"net_pct": -2.0, "reason": "sl"}},
            {"pop": "screen", "pool": "P9", "ts": T0 + 50, "h1": -1.0, "m5": -6.0, "step": 80,
             "base": {"net_pct": 1.0, "reason": "time"}},
        ]}
        live, screen = t.modelled_rows(replay, self.tmp.name)
        self.assertAlmostEqual(live["sol"], -0.01)
        self.assertTrue(live["dump"])
        self.assertEqual(live["f"]["holders"], 500.0)
        self.assertEqual(live["f"]["h1_pct"], 2.0)     # journaled entry gate wins over OHLCV
        self.assertEqual(screen["f"]["h1_pct"], -1.0)
        self.assertEqual(screen["f"]["bin_step"], 80.0)
        self.assertIsNone(screen["f"]["holders"])
        self.assertFalse(screen["dump"])


if __name__ == "__main__":
    unittest.main()
