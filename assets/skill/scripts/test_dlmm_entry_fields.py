"""Entry-time measurement fields: known values pass through, unknown is None."""
import contextlib
import io
import json
import os
import unittest
from unittest.mock import patch

import dlmm_entry_fields as ef
import dlmm_pipeline as pipeline

NOW = 1_800_000_000  # unix seconds


class EntryFieldsTests(unittest.TestCase):
    def test_every_field_is_written_and_null_when_unknown(self):
        out = ef.entry_fields({}, NOW)
        self.assertEqual(set(out), set(ef.FIELDS))
        self.assertTrue(all(v is None for v in out.values()), out)
        self.assertEqual(ef.entry_fields(None, NOW), out)

    def test_known_values(self):
        candidate = {
            "pool_created_at_ms": NOW * 1000 - 90 * 60_000,
            "top_holders_pct": 21.5, "gmgn_top10_pct": 18.0,
            "volume_5m_usd": 400.5, "volume_30m_usd": 2500,
            "gmgn_smart_wallets": 3, "gmgn_kol_wallets": 0,
            "is_pvp": True, "pvp_checked": True, "pvp_rival_name": "Rival",
            "pvp_rival_mint": "RivalMint", "pvp_rival_pool": "RivalPool",
            "pvp_rival_tvl": 12000, "pvp_rival_holders": 900, "pvp_rival_fees_sol": 45,
            "entry_live_gates": {"pool_volume_1h_usd": 8000},
        }
        out = ef.entry_fields(candidate, NOW)
        self.assertEqual(out["pool_age_min"], 90.0)
        self.assertEqual(out["top10_holder_pct"], 21.5)
        self.assertEqual(out["gmgn_top10_pct"], 18.0)
        self.assertEqual(out["volume_5m_usd"], 400.5)
        self.assertEqual(out["volume_30m_usd"], 2500.0)
        self.assertEqual((out["volume_1h_usd"], out["volume_1h_source"]), (8000.0, "dexscreener_pool"))
        self.assertEqual((out["gmgn_smart_wallets"], out["gmgn_kol_wallets"]), (3, 0))
        self.assertIs(out["is_pvp"], True)
        self.assertEqual(out["pvp_rival"], {"name": "Rival", "mint": "RivalMint", "pool": "RivalPool",
                                            "tvl_usd": 12000.0, "holders": 900.0, "fees_sol": 45.0})
        json.dumps(out)  # journal-safe

    def test_discovery_1h_volume_wins_over_dexscreener(self):
        out = ef.entry_fields({"volume_1h_usd": 5000, "entry_live_gates": {"pool_volume_1h_usd": 8000}}, NOW)
        self.assertEqual((out["volume_1h_usd"], out["volume_1h_source"]), (5000.0, "discovery"))

    def test_pvp_is_tri_state(self):
        self.assertIsNone(ef.entry_fields({"is_pvp": False}, NOW)["is_pvp"])
        checked = ef.entry_fields({"pvp_checked": True}, NOW)
        self.assertIs(checked["is_pvp"], False)
        self.assertIsNone(checked["pvp_rival"])

    def test_malformed_values_are_unknown_not_zero(self):
        for bad in (None, True, "x", -1, float("nan"), float("inf")):
            with self.subTest(bad=bad):
                out = ef.entry_fields({
                    "pool_created_at_ms": bad, "top_holders_pct": bad, "volume_5m_usd": bad,
                    "gmgn_smart_wallets": bad, "entry_live_gates": {"pool_volume_1h_usd": bad},
                }, NOW)
                for key in ("pool_age_min", "top10_holder_pct", "volume_5m_usd",
                            "gmgn_smart_wallets", "volume_1h_usd", "volume_1h_source"):
                    self.assertIsNone(out[key], key)
        # A 0% top-10 share is the API omitting the field; a fractional count is not a count.
        self.assertIsNone(ef.entry_fields({"top_holders_pct": 0}, NOW)["top10_holder_pct"])
        self.assertIsNone(ef.entry_fields({"gmgn_kol_wallets": 1.5}, NOW)["gmgn_kol_wallets"])
        # A zero window volume is a reading.
        self.assertEqual(ef.entry_fields({"volume_5m_usd": 0}, NOW)["volume_5m_usd"], 0.0)

    def test_pool_age_unknown_or_future_creation(self):
        self.assertIsNone(ef.pool_age_min(0, NOW))
        self.assertIsNone(ef.pool_age_min(NOW * 1000 + 60_000, NOW))
        self.assertIsNone(ef.pool_age_min(NOW * 1000, None))
        self.assertEqual(ef.pool_age_min(NOW * 1000, NOW), 0.0)


class LiveGateVolumeTests(unittest.TestCase):
    def gate(self, pairs):
        candidate = dict(pool="Pool", base_mint="token", name="TOKEN-SOL", fee_tvl_ratio=1)
        body = io.StringIO(json.dumps({"pairs": pairs}))
        with patch.dict(os.environ, {"DRY_RUN": "false"}), \
             patch.object(pipeline, "load_exit_params", return_value={"MIN_EXIT_LIQUIDITY_USD": 0}), \
             patch.object(pipeline.urllib.request, "urlopen", return_value=contextlib.nullcontext(body)), \
             patch.object(pipeline, "fetch_live_fee_tvl", return_value=1), \
             patch.object(pipeline, "get_price_impact_sol_to_token", return_value=0), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(pipeline.predeploy_live_gate_reject(candidate, .1, "5m"))
        return candidate["entry_live_gates"]

    def test_exact_pool_volumes_are_journaled_with_momentum(self):
        gates = self.gate([
            dict(chainId="solana", pairAddress="Other", liquidity={"usd": 99999},
                 volume={"m5": 1, "h1": 2}, priceChange={"m5": 1, "h1": 2, "h6": 3, "h24": 4}),
            dict(chainId="solana", pairAddress="Pool", liquidity={"usd": 20000},
                 volume={"m5": 300, "h1": 7000}, priceChange={"m5": 0}),
        ])
        self.assertEqual((gates["pool_volume_5m_usd"], gates["pool_volume_1h_usd"]), (300.0, 7000.0))
        # Momentum and live liquidity keep being journaled alongside.
        self.assertEqual((gates["m5_pct"], gates["h1_pct"], gates["h6_pct"], gates["h24_pct"]), (1, 2, 3, 4))
        self.assertEqual(gates["pool_liquidity_usd"], 20000.0)

    def test_other_pool_volume_is_never_substituted(self):
        gates = self.gate([dict(chainId="solana", pairAddress="Other", liquidity={"usd": 99999},
                                volume={"m5": 1, "h1": 2}, priceChange={"m5": 0})])
        self.assertIsNone(gates["pool_volume_5m_usd"])
        self.assertIsNone(gates["pool_volume_1h_usd"])
        gates = self.gate([dict(chainId="solana", pairAddress="Pool", liquidity={"usd": 1},
                                volume={"h1": "bad"}, priceChange={"m5": 0})])
        self.assertEqual((gates["pool_volume_5m_usd"], gates["pool_volume_1h_usd"]), (None, None))


class WiringTests(unittest.TestCase):
    def test_entry_signal_merges_fields_and_keeps_live_gates(self):
        with open(pipeline.__file__, encoding="utf-8") as f:
            src = f.read()
        self.assertIn('entry_context["signal"].update(entry_fields(winner, time.time()))', src)
        signal_keys = src[src.index('signal={key: winner.get(key) for key in ('):]
        signal_keys = signal_keys[:signal_keys.index("if winner.get(key) is not None")]
        for key in ("entry_live_gates", "h1", "is_pvp"):
            self.assertIn(f'"{key}"', signal_keys)
        # The merge runs for every mode, before the pulse-only tags.
        self.assertLess(src.index("entry_context[\"signal\"].update(entry_fields("),
                        src.index('entry_context["signal"]["audit"] = bot_audit_tag(winner)'))


if __name__ == "__main__":
    unittest.main()
