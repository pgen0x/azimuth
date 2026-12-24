"""Synthetic tests for the momentum band pre-registration runner."""
import json
import os
import tempfile
import unittest

import dlmm_momentum_band as mb

T0 = mb.iso_ts("2026-12-05T00:00:00Z")


def row(sol, h1, m5, pool=None, prof="legacy", size=0.5):
    row.n = getattr(row, "n", 0) + 1
    return {"pool": pool or f"P{row.n}", "ts": T0 + row.n, "sol": sol, "h1": h1, "m5": m5,
            "exit_profile": prof, "size_sol": size}


class BandTests(unittest.TestCase):
    def test_band_edges_are_half_open(self):
        self.assertTrue(mb.in_band(11.0, 4.0))
        self.assertTrue(mb.in_band(-3.99, -3.99))
        self.assertFalse(mb.in_band(-4.0, 0))
        self.assertFalse(mb.in_band(11.01, 0))
        self.assertFalse(mb.in_band(0, -4.0))
        self.assertFalse(mb.in_band(0, 4.01))

    def test_unknown_is_kept_never_dropped(self):
        for h1, m5 in ((None, 0), (0, None), (50, None), (None, -20), (None, None)):
            self.assertIsNone(mb.in_band(h1, m5))
            self.assertFalse(mb.dropped({"h1": h1, "m5": m5}))


class EvaluateTests(unittest.TestCase):
    def promote_case(self):
        """20 in-band small winners + 4 out-of-band losers in distinct pools."""
        rows = [row(0.01, 2, 1) for _ in range(20)]
        rows += [row(-0.03, 20, 1), row(-0.025, 0, -6), row(-0.028, -10, 0), row(-0.02, 15, 8)]
        rows += [row(0.005, None, 1), row(-0.001, 3, None)]  # unknowns kept
        return rows

    def test_metrics_and_all_bars_pass(self):
        rows = self.promote_case()
        m = mb.evaluate(rows)
        self.assertEqual((m["n"], m["dropped_n"], m["unknown_h1"], m["unknown_m5"], m["unknown_kept"]),
                         (26, 4, 1, 1, 2))
        self.assertEqual((m["drop_h1_only"], m["drop_m5_only"]), (2, 1))
        self.assertAlmostEqual(m["total_dropped"], -0.103)
        self.assertAlmostEqual(m["delta_total"], 0.103)
        # worst-5% of 26 = 2 lowest: all (-0.03, -0.028); kept (-0.001, 0.005)
        self.assertAlmostEqual(m["worst5_all"], -0.029)
        self.assertAlmostEqual(m["worst5_kept"], 0.002)
        bars = mb.bars(m, mb.evaluate(rows))
        self.assertEqual([p for _, p, _ in bars], [True] * 5, bars)
        self.assertTrue(mb.verdict(bars).startswith("PROMOTE"))

    def test_each_bar_can_fail(self):
        # 1: drops too much
        rows = [row(-0.01, 30, 0) for _ in range(10)] + [row(0.01, 0, 0) for _ in range(5)]
        b = dict((n[0], p) for n, p, _ in mb.bars(mb.evaluate(rows), mb.evaluate(rows)))
        self.assertFalse(b["1"])
        # 2 + 4: dropped entries are winners
        rows = [row(-0.01, 0, 0) for _ in range(20)] + [row(0.05, 30, 0) for _ in range(3)]
        m = mb.evaluate(rows)
        b = dict((n[0], p) for n, p, _ in mb.bars(m, m))
        self.assertFalse(b["2"])
        self.assertFalse(b["4"])
        # 3: dropping does not touch the worst tail
        rows = [row(-0.05, 0, 0), row(-0.05, 1, 1)] + [row(0.0, 0, 0) for _ in range(20)] + [row(-0.001, 30, 0)]
        m = mb.evaluate(rows)
        self.assertLess(m["worst5_gain"], mb.MIN_WORST5_GAIN)
        self.assertFalse(dict((n[0], p) for n, p, _ in mb.bars(m, m))["3"])
        # 4: a single dropped pool has no CI -> fails
        rows = [row(0.01, 0, 0) for _ in range(20)] + [row(-0.03, 30, 0, pool="Same") for _ in range(2)]
        self.assertFalse(dict((n[0], p) for n, p, _ in mb.bars(mb.evaluate(rows), mb.evaluate(rows)))["4"])

    def test_bar5_needs_sign_agreement_on_both(self):
        real = mb.evaluate(self.promote_case())
        bad_model = [row(-0.01, 0, 0) for _ in range(20)] + [row(0.05, 30, 0) for _ in range(3)]
        b = mb.bars(real, mb.evaluate(bad_model))
        self.assertFalse(b[4][1])
        self.assertIn("disagrees", b[4][2])
        self.assertEqual(mb.verdict(b), "FAIL")

    def test_nothing_dropped_fails_bar1(self):
        m = mb.evaluate([row(0.01, 0, 0) for _ in range(10)])
        self.assertFalse(mb.bars(m, m)[0][1])

    def test_diagnostics_split_profile_and_size(self):
        rows = [row(0.01, 0, 0, prof="p1", size=s) for s in (0.2, 0.3, 0.4)]
        rows += [row(-0.02, 30, 0, prof="legacy", size=s) for s in (0.5, 0.6, 0.7)]
        d = mb.diagnostics(rows)
        self.assertEqual(d["exit_profile=p1"]["n"], 3)
        self.assertEqual(d["exit_profile=legacy"]["dropped_n"], 3)
        self.assertEqual(sum(v["n"] for k, v in d.items() if "size" in k), 6)


class LoaderTests(unittest.TestCase):
    def test_realized_rows_window_cutoff_and_join(self):
        with tempfile.TemporaryDirectory() as prof:
            mem = os.path.join(prof, "memories")
            os.makedirs(os.path.join(mem, "dlmm_entries"))
            start, cutoff = mb.iso_ts(mb.START), T0 + 100
            gates = {"entry_live_gates": {"h1_pct": 12.0, "m5_pct": 1.0}}
            closes = [
                dict(mode="pulse", pool="A", position="pa", ts=start - 1, pnl_pct=1, signal=gates),  # before
                dict(mode="pulse", pool="B", position="pb", ts=T0, pnl_pct=-4, signal={}),           # entry file
                dict(mode="pulse", pool="C", position="pc", ts=T0 + 1, pnl_pct=2, signal=gates,
                     exit_profile="p1", size_sol=0.33),
                dict(mode="pulse", pool="D", position="pd", ts=T0 + 2, pnl_pct=None, signal=gates),  # unmeasured
                dict(mode="pulse", pool="E", position="pe", ts=T0 + 3, pnl_pct=1, recenter_of="x"),
                dict(mode="pulse", pool="F", position="pf", ts=cutoff + 1, pnl_pct=1, signal=gates),  # after cutoff
                dict(mode="turnover", pool="G", position="pg", ts=T0, pnl_pct=1),
                dict(mode="pulse", pool="H", position="ph", ts=T0 + 4, pnl_pct=1, dry_run=True),
            ]
            with open(os.path.join(mem, "dlmm_closes.jsonl"), "w") as f:
                f.write("\n".join(json.dumps(c) for c in closes) + "\n")
            with open(os.path.join(mem, "dlmm_entries", "pb.json"), "w") as f:
                json.dump(dict(mode="pulse", pool="B", position="pb", deployed_at=T0 - 600,
                               signal={"entry_live_gates": {"h1_pct": -5.0, "m5_pct": None}}), f)
            seen = []

            def fake_apply(records, path):
                seen.append(path)
                for r in records:
                    r["pnl_basis"] = "realized" if r.get("pnl_pct") is not None else "mark"

            rows, gaps = mb.realized_rows(prof, fake_apply, start, cutoff)
        self.assertEqual(seen, [os.path.join(mem, "dlmm_realized.jsonl")])
        self.assertEqual([r["pool"] for r in rows], ["B", "C"])
        b, c = rows
        self.assertEqual((b["h1"], b["m5"], b["sol"]), (-5.0, None, -0.02))
        self.assertEqual((c["h1"], c["m5"], c["exit_profile"], c["size_sol"]), (12.0, 1.0, "p1", 0.33))
        self.assertEqual(gaps, {"in_window": 4, "after_cutoff": 1, "recenter": 1, "unmeasured": 1, "rows": 2})

    def test_modelled_items_window(self):
        with tempfile.TemporaryDirectory() as prof:
            mem = os.path.join(prof, "memories")
            os.makedirs(os.path.join(mem, "dlmm_entries"))
            ms = mb.iso_ts(mb.MODEL_START)
            for name, ts in (("old", ms - 10), ("in", ms + 10), ("late", ms + 10_000)):
                with open(os.path.join(mem, "dlmm_entries", f"{name}.json"), "w") as f:
                    json.dump(dict(mode="pulse", pool=name, position=name, deployed_at=ts, bin_step=100,
                                   signal={"entry_live_gates": {"h1_pct": 1.0, "m5_pct": 2.0}}), f)
            watch = [dict(source="pipeline_batch_receipt", mode="pulse", pool="S", ts=ms + 20, candidate={}),
                     dict(source="pipeline_batch_receipt", mode="pulse", pool="S2", ts=ms - 20, candidate={})]
            with open(os.path.join(mem, "dlmm_candidate_watch.jsonl"), "w") as f:
                f.write("\n".join(json.dumps(w) for w in watch) + "\n")
            items = mb.modelled_items(prof, ms, ms + 100)
        self.assertEqual(sorted((i["pop"], i["pool"]) for i in items), [("live", "in"), ("screen", "S")])
        live = [i for i in items if i["pop"] == "live"][0]
        self.assertEqual((live["h1"], live["m5"], live["step"]), (1.0, 2.0, 100))


if __name__ == "__main__":
    unittest.main()
