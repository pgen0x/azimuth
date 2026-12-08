"""PULSE_LIQ_MIN_USD: refuse a pulse candidate on KNOWN thin live liquidity, journal a
thin_liquidity_shadow watch row, and judge the refusal with dlmm_stats.py --thin-liq.
Synthetic pools, journals and entries only."""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dlmm_candidate_watch as watch  # noqa: E402
import dlmm_cohort_report as cr  # noqa: E402
import dlmm_pipeline as pipeline  # noqa: E402
import dlmm_stats as stats  # noqa: E402

POOL = "P" * 43 + "1"
DEEP = "D" * 43 + "1"
MINT = "M" * 43 + "1"
T0 = 2_000_000_000


@contextlib.contextmanager
def env(**values):
    clean = {k: v for k, v in os.environ.items() if k not in ("PULSE_LIQ_MIN_USD", "DRY_RUN", "DLMM_REJECT_IDENTITY")}
    clean.update(values)
    with patch.dict(os.environ, clean, clear=True):
        yield


def cand(pool=POOL, liquidity=None, **kw):
    c = dict(pool=pool, name=pool[:4] + "-SOL", base_symbol=pool[:4], base_mint=MINT, sol_is_x=False,
             score=75, volatility=2, bin_step=100, **kw)
    if liquidity != "absent":
        c["entry_live_gates"] = {"pool_liquidity_usd": liquidity}
    return c


class Bar(unittest.TestCase):
    def test_resolution(self):
        with env():
            self.assertEqual(pipeline.pulse_liq_min_usd(), 15000.0)
            self.assertEqual(pipeline.pulse_liq_min_usd({"pulse_liq_min_usd": 20000}), 20000.0)  # daemon wins
            self.assertEqual(pipeline.pulse_liq_min_usd({"pulse_liq_min_usd": 0}), 0.0)          # daemon disables
        with env(PULSE_LIQ_MIN_USD="12000"):
            self.assertEqual(pipeline.pulse_liq_min_usd({}), 12000.0)
            self.assertEqual(pipeline.pulse_liq_min_usd({"pulse_liq_min_usd": 18000.0}), 18000.0)
            for bad in (-1, float("nan"), float("inf"), "15000", True, None):
                self.assertEqual(pipeline.pulse_liq_min_usd({"pulse_liq_min_usd": bad}), 12000.0, bad)
        for raw in ("abc", "-5", "nan", "inf", " "):
            with env(PULSE_LIQ_MIN_USD=raw):
                self.assertEqual(pipeline.pulse_liq_min_usd(), 15000.0, raw)
        with env(PULSE_LIQ_MIN_USD="0"):
            self.assertEqual(pipeline.pulse_liq_min_usd(), 0.0)

    def test_evidence(self):
        with env():
            self.assertEqual(pipeline.thin_liquidity_evidence(cand(liquidity=11600.0), "pulse"),
                             {"liquidity_usd": 11600.0, "liq_min_usd": 15000.0})
            for c, mode in ((cand(liquidity=15000.0), "pulse"),            # at the bar: admitted
                            (cand(liquidity=None), "pulse"),               # unknown depth: fail-open (halving)
                            (cand(liquidity="absent"), "pulse"),           # no live gate ran (dry run)
                            (cand(liquidity=float("nan")), "pulse"),
                            (cand(liquidity=11600.0), "turnover"),         # pulse only
                            (cand(liquidity=11600.0, pulse_liq_min_usd=0), "pulse")):  # 0 disables
                self.assertIsNone(pipeline.thin_liquidity_evidence(c, mode), (c, mode))
        with env(PULSE_LIQ_MIN_USD="0"):
            self.assertIsNone(pipeline.thin_liquidity_evidence(cand(liquidity=11600.0), "pulse"))

    def test_parity_with_the_daemon(self):
        root = Path(__file__).resolve().parents[3]
        go = (root / "internal/meteora/momentum.go").read_text()
        self.assertIn(f"const DefaultPulseLiqMinUSD = {pipeline.PULSE_LIQ_MIN_USD_DEFAULT}", go)
        self.assertIn('`json:"pulse_liq_min_usd,omitempty"`', (root / "internal/meteora/types.go").read_text())

    def test_unknown_depth_still_halves(self):
        with env():
            ticket, ev = pipeline.liquidity_scaled_ticket(0.4, cand(liquidity=None), "pulse")
        self.assertEqual((ticket, ev["liquidity_scaled"]), (0.2, True))


class Shadow(unittest.TestCase):
    def test_row_and_sampler_identity(self):
        with tempfile.TemporaryDirectory() as tmp, env():
            self.assertTrue(watch.record_thin_liquidity_shadow(tmp, "pulse", cand(liquidity=11600.0),
                                                               {"liquidity_usd": 11600.0, "liq_min_usd": 15000.0}))
            rows = [json.loads(l) for l in (Path(tmp) / "memories" / watch.WATCH_FILENAME).read_text().splitlines()]
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["source"], r["pool"], r["mode"], r["candidate"], r["liquidity_usd"], r["liq_min_usd"]),
                         ("thin_liquidity_shadow", POOL, "pulse", {"base_mint": MINT, "sol_is_x": False}, 11600.0, 15000.0))
        self.assertTrue(r["id"].startswith("watch:"))
        import dlmm_shadow
        indexed = {}
        dlmm_shadow.index_candidate(indexed, r, r["ts"] + 60)      # the price-path sampler will follow it
        self.assertIn(POOL, indexed)

    def test_dry_run_and_bad_identity_write_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            with env(DRY_RUN="true"):
                self.assertFalse(watch.record_thin_liquidity_shadow(tmp, "pulse", cand(), {}))
            with env():
                self.assertFalse(watch.record_thin_liquidity_shadow(tmp, "pulse", cand(pool="bad"), {}))
                self.assertFalse(watch.record_thin_liquidity_shadow(tmp, "pulse", dict(cand(), sol_is_x=True), {}))
                self.assertFalse(watch.record_thin_liquidity_shadow(tmp, "nope", cand(), {}))
            self.assertFalse((Path(tmp) / "memories" / watch.WATCH_FILENAME).exists())


class EntryPaths(unittest.TestCase):
    """Execute the real main() blocks with the live gate stubbed to report each pool's depth."""

    @classmethod
    def setUpClass(cls):
        cls.source = Path(pipeline.__file__).read_text(encoding="utf-8")

    def block(self, start, end):
        a = self.source.index(start)
        return compile(textwrap.dedent(self.source[a:self.source.index(end, a)]), pipeline.__file__, "exec")

    def namespace(self, depth, **extra):
        calls = {"shadow": [], "reject": []}

        def gate(c, *args):
            c["entry_live_gates"] = {"pool_liquidity_usd": depth.get(c["pool"])}
            return None
        ns = dict(vars(pipeline), predeploy_live_gate_reject=gate,
                  check_bin_coverage=lambda *a: {"deployable": True},
                  record_thin_liquidity_shadow=lambda p, m, c, ev: calls["shadow"].append((c["pool"], ev)),
                  record_pipeline_reject=lambda *a, **k: calls["reject"].append((a[2], a[3], k.get("extra"))),
                  deploy_sol=.3, sol_balance=2.0, mode="pulse", params={}, timeframe="5m",
                  ticket_cap=pipeline.MAX_TICKET_SOL_DEFAULT, ticket_cap_source="default")
        ns.update(extra)
        return ns, calls

    def test_batch_skips_the_thin_pool_and_takes_the_runner_up(self):
        code = self.block("    # --pool override:", "    # 5. Indicators Check")
        ns, calls = self.namespace({POOL: 11600.0, DEEP: 40000.0}, valid_candidates=[cand(POOL), cand(DEEP)],
                                   cli=argparse.Namespace(pool=None, strategy="sol_bidask"), batch_mode=True)
        with env(), contextlib.redirect_stdout(io.StringIO()) as out:
            exec(code, ns)
        self.assertEqual(ns["winner"]["pool"], DEEP)
        ev = {"liquidity_usd": 11600.0, "liq_min_usd": 15000.0}
        self.assertEqual(calls["shadow"], [(POOL, ev)])
        self.assertIn(("thin_liquidity", POOL, ev), calls["reject"])
        self.assertIn("Skipping PPPP-SOL - thin liquidity: $11,600 below PULSE_LIQ_MIN_USD $15,000", out.getvalue())

    def test_batch_unknown_depth_and_disabled_bar_deploy(self):
        code = self.block("    # --pool override:", "    # 5. Indicators Check")
        for depth, bar in (({POOL: None}, None), ({POOL: 11600.0}, "0")):
            ns, calls = self.namespace(depth, valid_candidates=[cand(POOL)],
                                       cli=argparse.Namespace(pool=None, strategy="sol_bidask"), batch_mode=True)
            with env(**({"PULSE_LIQ_MIN_USD": bar} if bar else {})), contextlib.redirect_stdout(io.StringIO()):
                exec(code, ns)
            self.assertEqual((ns["winner"]["pool"], calls["shadow"]), (POOL, []), (depth, bar))

    def test_signal_path_aborts_on_thin_liquidity(self):
        code = self.block("    if not batch_mode or cli.pool:\n        rejection",
                          "    # Pulse liquidity-scaled ticket")
        for depth, aborts in ((11600.0, True), (None, False), (20000.0, False)):
            ns, calls = self.namespace({POOL: depth}, winner=cand(POOL), batch_mode=False,
                                       cli=argparse.Namespace(pool=None, from_signal="{}"))
            with env(), contextlib.redirect_stdout(io.StringIO()) as out:
                try:
                    exec(code, ns)
                    exited = False
                except SystemExit as e:
                    exited = e.code == 0
            self.assertEqual(exited, aborts, depth)
            self.assertEqual(bool(calls["shadow"]), aborts, depth)
            if aborts:
                self.assertIn("Aborting deploy: thin liquidity: $11,600 below PULSE_LIQ_MIN_USD $15,000", out.getvalue())


def path_rows(pool, t0, bins, step=100, first_lag=30, every=60):
    return [{"pool": pool, "base_mint": MINT, "status": "observed", "observed_at": t0 + first_lag + i * every,
             "active_bin": b, "bin_step": step} for i, b in enumerate(bins)]


def refusal(pool, ts):
    return {"ts": ts, "pool": pool, "mode": "pulse", "source": "thin_liquidity_shadow",
            "candidate": {"base_mint": MINT, "sol_is_x": False}, "liquidity_usd": 11000.0, "liq_min_usd": 15000.0}


class Report(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.profile = Path(self.tmp.name)
        self.mem = self.profile / "memories"
        (self.mem / "dlmm_entries").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, watch_rows, paths, deploys_per_day=None, rejects_per_day=None):
        """`rejects_per_day` maps a UTC day to (thin_liquidity rejects, other pulse rejects)."""
        (self.mem / "dlmm_candidate_watch.jsonl").write_text("".join(json.dumps(r) + "\n" for r in watch_rows))
        (self.mem / "dlmm_candidate_price_paths.jsonl").write_text("".join(json.dumps(r) + "\n" for r in paths))
        rejects = []
        for day, (thin, other) in (rejects_per_day or {}).items():
            rejects += [{"ts": day * 86400 + 60 + i, "mode": "pulse", "gate": "thin_liquidity", "pool": POOL}
                        for i in range(thin)]
            rejects += [{"ts": day * 86400 + 600 + i, "mode": "pulse", "gate": "momentum_m5_dump", "pool": DEEP}
                        for i in range(other)]
        rejects.append({"ts": T0, "mode": "turnover", "gate": "thin_liquidity", "pool": POOL})  # other modes never count
        (self.mem / "dlmm_pipeline_rejects.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rejects))
        for f in (self.mem / "dlmm_entries").iterdir():
            f.unlink()
        for day, n in (deploys_per_day or {}).items():
            for i in range(n):
                (self.mem / "dlmm_entries" / f"e{day}_{i}.json").write_text(json.dumps(
                    {"mode": "pulse", "deployed_at": day * 86400 + 3600 + i}))

    def cohort(self, n, bins):
        rows, paths = [], []
        for i in range(n):
            pool = f"{i:02d}" + "Q" * 42
            rows.append(refusal(pool, T0 + i * 4000))
            paths += path_rows(pool, T0 + i * 4000, bins(i))
        return rows, paths

    def report(self, now=T0 + 10 * 86400):
        return cr.thin_liq_report(str(self.profile), None, now=now)

    def test_lp_counterfactual_not_price_move(self):
        from dlmm_lp_counterfactual import path_from_rows
        r = refusal(POOL, T0)

        def model(bins, **kw):
            return cr.modelled_outcome(r, {POOL: path_from_rows(path_rows(POOL, T0, bins, **kw), POOL, MINT)})
        pump = model([100, 105, 120, 140])                 # +40 bins: a token holder would be up ~49%
        self.assertEqual((pump["reason"], pump["price_pct"]), ("pump", 0.0))
        self.assertEqual(pump["net_pct"], 0.0)                # above the range from the first step: no fees either
        dump = model([100, 80, 60])
        self.assertEqual(dump["reason"], "sl")
        self.assertLess(dump["net_pct"], -7)
        flat = model([100] * 31)
        self.assertAlmostEqual(flat["net_pct"], 0.84)
        own = cr.modelled_outcome(r, {POOL: path_from_rows(path_rows(POOL, T0, [100] * 31), POOL, MINT)},
                                  {POOL: 0.01})
        self.assertAlmostEqual((own["net_pct"], own["fee_rate"])[0], 0.30)
        self.assertIsNone(model([100] * 31, first_lag=400))   # no sample near the refusal
        self.assertIsNone(model([100] * 10))                  # path too short
        self.assertIsNone(cr.modelled_outcome(r, {}))

    def test_one_refusal_per_pool_per_30_min(self):
        rows = [refusal(POOL, T0), refusal(POOL, T0 + 600), refusal(POOL, T0 + 1900), refusal(DEEP, T0 + 5),
                dict(refusal(DEEP, T0 + 10), source="scanner_before_routing")]
        self.assertEqual([(r["pool"], r["ts"]) for r in cr.thin_refusals(rows)],
                         [(POOL, T0), (DEEP, T0 + 5), (POOL, T0 + 1900)])

    def test_wait_below_thirty(self):
        rows, paths = self.cohort(29, lambda i: [0] * 31)
        self.write(rows, paths)
        self.assertIn("Kill rule (thin_liquidity): WAIT: 29 refused candidates with a modelled path", self.report())

    def test_refused_pools_making_money_reverts(self):
        rows, paths = self.cohort(30, lambda i: [0] * 31 if i % 3 else [0, -1, -2] + [-2] * 28)
        self.write(rows, paths)
        out = self.report()
        self.assertIn("with a modelled path: 30", out)
        self.assertIn("exits time 30", out)
        self.assertIn("Kill rule (thin_liquidity): REVERT: refused pools' modelled LP mean", out)
        self.assertIn("PULSE_LIQ_MIN_USD=0", out)

    def test_losing_or_noisy_refusals_keep(self):
        rows, paths = self.cohort(30, lambda i: [0, -20, -40, -60])     # dumps: the stop
        self.write(rows, paths)
        out = self.report()
        self.assertIn("exits sl 30", out)
        self.assertIn("Kill rule (thin_liquidity): KEEP", out)
        # Every refused pool pumps: a token holder would be far up, the LP earns ~0 -> KEEP.
        rows, paths = self.cohort(30, lambda i: [0, 5, 15, 30])
        self.write(rows, paths)
        out = self.report()
        self.assertIn("exits pump 30", out)
        self.assertIn("Kill rule (thin_liquidity): KEEP", out)
        # A positive mean whose CI spans 0 also keeps.
        rows, paths = self.cohort(30, lambda i: [0, -20, -40, -60] if i < 2 else [0] * 31)
        self.write(rows, paths)
        out = self.report()
        mean = float(out.split("mean ")[1].split("%")[0])
        self.assertGreater(mean, 0.10)
        self.assertIn("Kill rule (thin_liquidity): KEEP", out)

    def test_starvation_reverts(self):
        day0 = (T0 + 10 * 86400) // 86400                   # "now" falls on day0; day0-1 is the last full day
        deploys = {d: 10 for d in range(day0 - 12, day0 - 3)}
        deploys.update({day0 - 3: 5, day0 - 2: 4, day0 - 1: 3})  # three straight days < 60% of the trailing 7d
        material = {d: (2, 4) for d in range(day0 - 3, day0)}     # thin_liquidity = 33% of each day's rejects
        self.write([], [], deploys, material)
        out = self.report()
        self.assertIn("Pulse deploys, last 3 complete UTC days: 5, 4, 3", out)
        self.assertIn("below 60% of the trailing-7d rate: 3, of which 3 with thin_liquidity >= 25%", out)
        self.assertIn("(current run 3, longest 3)", out)
        self.assertIn("Kill rule (thin_liquidity): REVERT: pulse deploys have been below 60% of the trailing-7d "
                      "rate for 3 straight days with thin_liquidity >= 25%", out)
        deploys[day0 - 2] = 9                                 # the run breaks: two days are not three
        self.write([], [], deploys, material)
        self.assertIn("Kill rule (thin_liquidity): WAIT", self.report())

    def test_a_drought_the_refusal_did_not_cause_keeps(self):
        day0 = (T0 + 10 * 86400) // 86400
        deploys = {d: 10 for d in range(day0 - 12, day0 - 3)}
        deploys.update({day0 - 3: 5, day0 - 2: 4, day0 - 1: 3})
        # Supply dried up but the refusal was a small share of the rejects (1 of 9 = 11%), or absent.
        self.write([], [], deploys, {day0 - 3: (1, 8), day0 - 2: (1, 8), day0 - 1: (0, 8)})
        out = self.report()
        self.assertIn("below 60% of the trailing-7d rate: 3, of which 0 with thin_liquidity", out)
        self.assertIn("Kill rule (thin_liquidity): WAIT", out)
        # Exactly 25% counts: material is >= the share, and a day with no thin rejects never does.
        self.write([], [], deploys, {d: (1, 3) for d in range(day0 - 3, day0)})
        self.assertIn("Kill rule (thin_liquidity): REVERT", self.report())

    def test_a_run_that_already_ended_does_not_revert(self):
        day0 = (T0 + 20 * 86400) // 86400
        deploys = {d: 10 for d in range(day0 - 20, day0)}
        deploys.update({day0 - 10: 2, day0 - 9: 2, day0 - 8: 2, day0 - 7: 2})  # a 4-day run, ended a week ago
        self.write([], [], deploys, {d: (3, 1) for d in range(day0 - 20, day0)})
        out = self.report(now=T0 + 20 * 86400)
        self.assertIn("(current run 0, longest 4)", out)
        self.assertIn("Kill rule (thin_liquidity): WAIT", out)

    def test_days_before_the_gate_went_live_never_count(self):
        live = cr.since_ts(cr.THIN_LIVE_DATE) // 86400
        deploys = {d: 10 for d in range(live - 20, live - 5)}
        deploys.update({live - 5: 1, live - 4: 1, live - 3: 1, live - 2: 1, live - 1: 1})  # pre-gate drought
        deploys.update({d: 10 for d in range(live, live + 4)})
        self.write([], [], deploys, {d: (5, 0) for d in range(live - 20, live + 4)})
        out = self.report(now=(live + 4) * 86400 + 3600)
        self.assertIn(f"since the gate went live ({cr.THIN_LIVE_DATE})", out)
        self.assertIn("(current run 0, longest 0)", out)
        self.assertIn("Kill rule (thin_liquidity): WAIT", out)
        # The first refusal row moves the live day earlier, never later.
        self.assertEqual(cr.thin_live_day([refusal(POOL, (live - 3) * 86400 + 5)]), live - 3)
        self.assertEqual(cr.thin_live_day([refusal(POOL, (live + 3) * 86400)]), live)
        self.assertEqual(cr.thin_live_day([dict(refusal(POOL, 0), source="other")]), live)

    def test_reject_share_by_day(self):
        rows = [{"ts": 86400 * 3 + 1, "mode": "pulse", "gate": "thin_liquidity"},
                {"ts": 86400 * 3 + 2, "mode": "pulse", "gate": "volatility"},
                {"ts": 86400 * 4, "mode": "pulse", "gate": "volatility"},
                {"ts": 86400 * 3, "mode": "turnover", "gate": "thin_liquidity"}, {"mode": "pulse", "ts": "x"}]
        self.assertEqual(cr.thin_reject_share_by_day(rows), {3: (1, 2), 4: (0, 1)})

    def test_starvation_ignores_recenters_dry_runs_and_other_modes(self):
        entries = [{"mode": "pulse", "deployed_at": 86400 * 5}, {"mode": "pulse", "deployed_at": 86400 * 5, "dry_run": True},
                   {"mode": "pulse", "deployed_at": 86400 * 5, "recenter_of": "X"},
                   {"mode": "turnover", "deployed_at": 86400 * 5}, {"mode": "pulse", "deployed_at": "x"}]
        self.assertEqual(cr.pulse_deploys_by_day(entries), {5: 1})
        self.assertEqual(cr.starvation({}, 10, 20), ([], 0, 0))  # a zero baseline flags nothing
        days = {d: 10 for d in range(0, 20)}
        days.update({12: 1, 13: 1, 19: 1})
        self.assertEqual(cr.starvation(days, 10, 19), ([12, 13, 19], 2, 1))
        self.assertEqual(cr.starvation(days, 10, 19, material=lambda d: d != 13), ([12, 19], 1, 1))

    def test_stats_cli(self):
        self.write([], [])
        with patch.object(stats, "PROFILE_DIR", str(self.profile)), \
                patch.object(sys, "argv", ["dlmm_stats.py", "--thin-liq", "--since", "2024-01-01"]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            stats.main()
        self.assertIn("Pulse thin-liquidity refusal (PULSE_LIQ_MIN_USD) since 2024-01-01", out.getvalue())
        self.assertIn("with a modelled path: 0", out.getvalue())


if __name__ == "__main__":
    unittest.main()
