"""Every pipeline path that drops a candidate journals a canonical gate (record_pipeline_reject).

Source-anchored, like test_dlmm_reentry_shadow: each print that announces a drop ("Skipping ...",
"Aborting...", "[SKIP] ...", "... REJECT ...") must follow a record call in the same block, unless it
is on the allowlist below with its reason. A new drop path without a record call fails here, so
per-gate research (reject brackets, reject-cost-by-gate) and the AI turn labels can see it.
Synthetic data only."""
import ast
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
import dlmm_ai_turns as turns  # noqa: E402
import dlmm_candidate_watch as watch  # noqa: E402
import dlmm_pipeline as pipeline  # noqa: E402

SOURCE = Path(pipeline.__file__).read_text()
RECORDERS = {"record_pipeline_reject", "record_signalled_reject"}

# Drops that are not a candidate gate, with why each needs no reject row.
ALLOWED = {
    # Wallet capacity: no candidate is judged. journal_wallet_skip writes its own row and the AI
    # turn classifier labels these wallet:floor.
    "[SKIP] Wallet ": "wallet floor (journal_wallet_skip)",
    "Aborting: deploy amount ": "wallet ticket below minimum (journal_wallet_skip)",
    "Aborting: Insufficient SOL balance": "wallet balance (journal_wallet_skip)",
    # Malformed input: there is no valid candidate to label; the classifier labels these abort:*.
    "Aborting: --from-pool cannot be combined": "argument error",
    "Aborting: --from-batch ": "malformed --from-batch payload",
    "Aborting: no valid records in --from-batch": "malformed --from-batch payload",
    "Skipping malformed batch record": "record missing required fields (no valid identity)",
    "Aborting: --from-signal ": "malformed or undelivered --from-signal record",
    "Aborting: {}": "--from-pool / --from-signal resolution error",
}
POOL = "SynthPoo1" + "P" * 34


def _text(call):
    arg = call.args[0] if call.args else None
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    if isinstance(arg, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in arg.values)
    return ""


def _is_drop(text):
    return text.startswith(("Skipping ", "Aborting", "[SKIP]")) or "REJECT" in text


def _is_record(stmt):
    return isinstance(stmt, ast.Expr) and any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in RECORDERS
        for n in ast.walk(stmt))


def drop_prints():
    """(line, text, recorded) for every drop print in dlmm_pipeline.py."""
    out = []
    for node in ast.walk(ast.parse(SOURCE)):
        for field in ("body", "orelse", "finalbody"):
            body = getattr(node, field, None)
            if not isinstance(body, list):
                continue
            for i, stmt in enumerate(body):
                if (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
                        and getattr(stmt.value.func, "id", None) == "print"):
                    text = _text(stmt.value)
                    if _is_drop(text):
                        out.append((stmt.lineno, text, any(_is_record(b) for b in body[:i])))
    return sorted(out)


class SourceCoverageTests(unittest.TestCase):
    def test_every_drop_print_follows_a_record_call(self):
        prints = drop_prints()
        self.assertGreater(len(prints), 40)  # the scan really sees the pipeline's drop paths
        missing = [f"{line}: {text}" for line, text, recorded in prints
                   if not recorded and not any(text.startswith(p) for p in ALLOWED)]
        self.assertEqual(missing, [], "drop path without record_pipeline_reject:\n" + "\n".join(missing))

    def test_allowlist_has_no_stale_entries(self):
        unrecorded = [text for _, text, recorded in drop_prints() if not recorded]
        for prefix in ALLOWED:
            self.assertTrue(any(t.startswith(prefix) for t in unrecorded), f"stale allowlist entry: {prefix}")

    def test_single_signal_paths_use_canonical_gate_ids(self):
        for gate in ("entry_timing", "live_gate", "exit_liquidity_floor", "risk_ticket_min",
                     "audit_token", "no_base_mint", "slots_full"):
            self.assertIn(f'"{gate}"', SOURCE, gate)
            self.assertRegex(gate, watch.REJECT_GATE)


class SignalledRejectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"DLMM_REJECT_IDENTITY": "1", "DRY_RUN": "false"})
        self.env.start()
        watch.reset_turn_reject_gates()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def rows(self):
        path = Path(self.tmp.name) / "memories" / watch.REJECT_FILENAME
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_signalled_record_and_batch_skip(self):
        class Cli:
            from_signal = json.dumps({"pool": POOL, "name": "SYN-SOL"})
            from_batch = None
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(pipeline.record_signalled_reject(self.tmp.name, Cli(), "pulse", "slots_full"))
            Cli.from_signal, Cli.from_batch = None, json.dumps([{"pool": POOL}])
            self.assertFalse(pipeline.record_signalled_reject(self.tmp.name, Cli(), "pulse", "slots_full"))
            self.assertFalse(pipeline.record_signalled_reject(self.tmp.name, None, "pulse", "slots_full"))
        self.assertEqual([(r["gate"], r["pool"]) for r in self.rows()], [("slots_full", POOL)])
        self.assertEqual(watch.turn_reject_gates(), ["slots_full"])

    def test_live_gate_abort_labels_the_ai_turn(self):
        # The 2026-12-05 shape: a single-signal live-gate abort used to journal gate:unknown.
        stdout = "Aborting deploy: live gate rejected: fee/TVL dropped 86.4% since screening"
        with contextlib.redirect_stdout(io.StringIO()):
            pipeline.record_signalled_reject(self.tmp.name, None, "pulse", "live_gate",
                                             {"pool": POOL, "name": "SYN-SOL"})
        self.assertEqual(turns.classify_outcome(stdout, 0), "gate:unknown")  # the text alone
        self.assertEqual(turns.classify_outcome(stdout, 0, watch.turn_reject_gates()), "gate:live_gate")


if __name__ == "__main__":
    unittest.main()
