"""Exit-review wake gate on monitor report rows with unavailable fee yield (synthetic, offline)."""
import unittest

import sol_dlmm_exit_review_gate as gate

BASE = {'in_range': True, 'mode': 'turnover', 'age_minutes': 600, 'pnl_pct': 0.5, 'peak_pnl': 0.5}


class WantsReviewTests(unittest.TestCase):
    def test_unknown_yield_never_wakes_the_low_yield_band(self):
        for fee in (None, True, 'n/a'):
            with self.subTest(fee=fee):
                self.assertIsNone(gate.wants_review(dict(BASE, fee_per_tvl_24h=fee)))
        self.assertIsNone(gate.wants_review(BASE))  # absent field: unknown, not zero

    def test_measured_low_yield_still_wakes_and_other_bands_are_unchanged(self):
        self.assertEqual(gate.wants_review(dict(BASE, fee_per_tvl_24h=0)), 'low-yield')
        self.assertEqual(gate.wants_review(dict(BASE, fee_per_tvl_24h=1.0)), 'low-yield')
        self.assertIsNone(gate.wants_review(dict(BASE, fee_per_tvl_24h=5.0)))
        self.assertEqual(gate.wants_review(dict(BASE, fee_per_tvl_24h=None, pnl_pct=-6)), 'drawdown')
        self.assertEqual(gate.wants_review(dict(BASE, fee_per_tvl_24h=None, triggered_rules=['x'])), 'rule-firing')

    def test_p1_positions_never_wake_a_review(self):
        p1 = dict(BASE, mode='pulse', exit_profile='p1')
        for row in (dict(p1, fee_per_tvl_24h=0), dict(p1, pnl_pct=-6), dict(p1, trailing_active=True),
                    dict(p1, triggered_rules=['P1 take-profit (+5.10% >= +5.0%)'])):
            with self.subTest(row=row):
                self.assertIsNone(gate.wants_review(row))
        self.assertEqual(gate.wants_review(dict(BASE, mode='pulse', exit_profile='legacy', pnl_pct=-6)),
                         'drawdown')


if __name__ == '__main__':
    unittest.main()
