"""Every Telegram card renders as a VALID GFM table.

Telegram renders a markdown table only when it has a `| Metric | Value |` header,
a `|---|---|` separator and every row wrapped in leading and trailing pipes. The
old deploy and close cards had none of that, plus a stray `Pool | ...` row before
the header, so they arrived as raw pipes. Synthetic data only."""
import contextlib
import io
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dlmm_card as card  # noqa: E402
import dlmm_monitor as monitor  # noqa: E402
import dlmm_pipeline as pipeline  # noqa: E402
import dlmm_stats as stats  # noqa: E402
import uni_monitor  # noqa: E402

POSITION = "SynthPos1" + "Q" * 35
POOL = "SynthPoo1" + "P" * 34
TX = "SynthTx" + "T" * 80
CELL = re.compile(r"(?<!\\)\|")


def tables(text):
    """Every table in text, as its list of lines. Fails on a pipe row outside a table."""
    lines, found, i = text.split("\n"), [], 0
    while i < len(lines):
        if lines[i].startswith("|"):
            block = []
            while i < len(lines) and lines[i].startswith("|"):
                block.append(lines[i])
                i += 1
            found.append(block)
            continue
        if CELL.search(lines[i]):
            raise AssertionError(f"pipe outside a table: {lines[i]!r}")
        i += 1
    return found


class TableAssertions(unittest.TestCase):
    def assertValidTables(self, text, minimum=1):
        found = tables(text)
        # A table ends at a blank line; text glued to its last row is read as part of it.
        self.assertIsNone(re.search(r"^\|.*\|\n[^|\n]", text, re.M), text)
        self.assertGreaterEqual(len(found), minimum, text)
        for block in found:
            self.assertEqual(block[:2], ["| Metric | Value |", "|---|---|"], text)
            self.assertGreater(len(block), 2)
            for row in block[2:]:
                self.assertTrue(row.startswith("| ") and row.endswith(" |"), row)
                # exactly two cells: three unescaped pipes
                self.assertEqual(len(CELL.findall(row)), 3, row)
        return found


class CellTests(unittest.TestCase):
    def test_pipe_and_newline_in_a_value(self):
        self.assertEqual(card.md_row("Reason", "a | b\nc"), "| Reason | a \\| b c |")
        self.assertEqual(card.md_cell("already \\| escaped"), "already \\| escaped")

    def test_none_rows_are_skipped(self):
        self.assertEqual(card.md_table([("A", 1), ("B", None)]),
                         ["| Metric | Value |", "|---|---|", "| A | 1 |"])


class CloseCardTests(TableAssertions):
    def render(self, **overrides):
        args = dict(status_label="🚨 POSITION CLOSED", ts_str="2026-12-08 10:00 UTC", pair="SYN-SOL",
                    pos_addr=POSITION, close_reason="P1 take-profit +5.0%", entry_price=0.00012345,
                    exit_price=0.00013001, pnl_pct=5.123, mark_sol=0.015349, age_minutes=67.4,
                    settlement_notes=[("SOL settlement", "queued; not yet verified.")], tx_hash=TX)
        args.update(overrides)
        return monitor.render_close_card(**args)

    def test_layout(self):
        self.assertEqual(self.render().split("\n"), [
            "🚨 POSITION CLOSED — 2026-12-08 10:00 UTC",
            f"SYN-SOL {POSITION}",
            "",
            "| Metric | Value |",
            "|---|---|",
            "| Exit Reason | P1 take-profit +5.0% |",
            "| Entry Price | 0.00012345 |",
            "| Exit Price | 0.00013001 |",
            "| Pre-close LP mark | +5.12% (+0.0153 SOL), estimate before close/swap, not settled cash |",
            "| Hold | 1h07m |",
            "| SOL settlement | queued; not yet verified. |",
            "",
            f"TX: https://solscan.io/tx/{TX}",
        ])

    def test_valid_with_every_settlement_shape(self):
        for notes in ([], [("Re-seeded", "Redeployed 12.0000 base tokens into new LP position X")],
                      [("SOL settlement", "queued; not yet verified."),
                       ("Rebalanced", "re-centered 0.3 SOL (re-center #2/3 in 24h). New position: Y")]):
            self.assertValidTables(self.render(settlement_notes=notes))
        self.assertIn("| SOL settlement | no token swap queued |", self.render(settlement_notes=[]))

    def test_reason_with_a_pipe_stays_in_its_cell(self):
        body = self.render(close_reason="Stop-loss | -8%", tx_hash=None)
        self.assertValidTables(body)
        self.assertIn("| Exit Reason | Stop-loss \\| -8% |", body)
        self.assertTrue(body.endswith("TX: (confirmed on-chain; executor timed out before returning the hash)"))

    def test_hold_formats(self):
        self.assertEqual(monitor.format_hold(42.4), "42m")
        self.assertEqual(monitor.format_hold(60), "1h00m")
        for unknown in (None, -3, float("nan")):
            self.assertEqual(monitor.format_hold(unknown), "unknown")


class DeployCardTests(TableAssertions):
    WINNER = dict(name="SYN-SOL", pool=POOL, fee_tvl_ratio=1.23456, tvl=45678.9, volatility=3.14159,
                  organic_score=81.26, mcap=987654.3, holders=12345)

    def render(self, label="🚀 DEPLOYED", verified=True):
        return pipeline.render_deploy_card(label, "2026-12-08 10:00 UTC", verified, self.WINNER, POSITION,
                                           "sol_bidask", 0.29887497, -1234, 44, 0, 0.00012345, "5m", TX)

    def test_marker_line_byte_identical(self):
        for label in ("🚀 DEPLOYED", "🧪 DRY RUN DEPLOY"):
            text = self.render(label)
            self.assertTrue(text.startswith(f"{label} — 2026-12-08 10:00 UTC\n"))
            self.assertValidTables(text)

    def test_rows_inside_table_and_rounded(self):
        text = self.render()
        (block,) = self.assertValidTables(text)
        self.assertEqual(block[2], f"| Pool | {POOL} |")  # no stray row before the header
        for row in ("| Position Size | 0.2989 SOL |", "| Entry Price | 0.00012345 |",
                    "| Fee/TVL (5m) | 1.23% |", "| Organic Score | 81.3 |", "| Volatility | 3.14 |",
                    "| TVL | $45,679 |", "| Holders | 12,345 |", "| Bins Below | 44 |"):
            self.assertIn(row, block)
        self.assertTrue(text.rstrip("\n").endswith(f"TX: https://solscan.io/tx/{TX}"))

    def test_unverified_line_stays_above_the_table(self):
        lines = self.render(verified=False).split("\n")
        self.assertEqual(lines[1], "⚠️ UNVERIFIED — not found via on-chain query after 3 retries")
        self.assertEqual(lines[2], f"SYN-SOL {POSITION}")
        self.assertValidTables("\n".join(lines))


class StatusCardTests(TableAssertions):
    ROW = dict(position=POSITION, pair="SYN-SOL", mode="pulse", pnl_pct=-1.234, pnl_sol=-0.0037,
               peak_pnl=2.5, in_range=False, oor_minutes=4, fee_per_tvl_24h=None, unclaimed_fees_sol=0.0012,
               pool_price=0.00012, entry_price=0.000121, age_minutes=75, size_sol=0.3,
               trailing_active=True, ai_hold_active=False, triggered_rules=["P1 OOR 5m"],
               break_even_days=None, hard_rule=True)

    def test_solana_status_card(self):
        text = monitor.render_status_report([self.ROW, dict(self.ROW, triggered_rules=[], in_range=True,
                                                            trailing_active=False, fee_per_tvl_24h=12.0)],
                                            150.0, 3.0, 1.0, 30.0)
        self.assertValidTables(text, minimum=2)

    def test_robinhood_status_card(self):
        row = dict(pair="SYN-WETH", pool=POOL, tokenId="7", pnl_pct=1.0, pnl_usd=0.5, value_weth=0.01,
                   entry_weth=0.0099, quote_symbol="WETH", eth_usd=3000, age_min=30, in_range=False,
                   oor_min=3, m5=None, h1=0.4, peak_pct=6.0, decision="HOLD", reason="synthetic")
        self.assertValidTables(uni_monitor.render_card([row]))

    def test_scoreboard_card(self):
        with patch.object(stats, "load_closes", return_value=[
                {"mode": "pulse", "pnl_sol": 0.2, "pnl_basis": "realized", "age_min": 10}]), \
                patch.object(stats, "load_realized", return_value={}), \
                patch.object(stats.time, "time", return_value=100_000), \
                patch.object(stats, "redis_keys", return_value=[]), \
                patch.object(stats, "redis_scard", return_value=0), \
                patch.object(stats, "accounting_report", return_value={"rent_refund_groups": []}), \
                contextlib.redirect_stdout(io.StringIO()):
            text = stats.build_card(24)
        self.assertValidTables(text)


if __name__ == "__main__":
    unittest.main()
