"""redis-cli calls authenticate outside the monitor loop (dlmm_redis_env).

The daily scoreboard ran `redis-cli scard` without REDISCLI_AUTH, Redis answered NOAUTH and the
card said "Open positions: unknown" (0 before #384). A stub redis-cli on PATH plays a Redis that
requires a password. Synthetic password only."""
import contextlib
import io
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import dlmm_redis_env as renv  # noqa: E402
import dlmm_stats as stats  # noqa: E402

SECRET = "synthetic-pw"
# Speaks like redis-cli -e against a server with requirepass: the error reply on stdout, exit 1.
STUB = f"""#!/bin/sh
if [ "$1" = "-e" ]; then shift; fi
if [ "$REDIS_STUB_DOWN" = "1" ]; then
  echo "Could not connect to Redis at 127.0.0.1:6379: Connection refused" >&2; exit 1
fi
if [ "$REDISCLI_AUTH" != "{SECRET}" ]; then echo "NOAUTH Authentication required."; exit 1; fi
if [ "$1" = "scard" ]; then echo 3; exit 0; fi
echo "unexpected $*" >&2; exit 1
"""


class ReadEnvValueTests(unittest.TestCase):
    def value(self, text):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / ".env"
            path.write_text(text)
            return renv.read_env_value(str(path))

    def test_shapes(self):
        self.assertEqual(self.value("REDISCLI_AUTH=abc\n"), "abc")
        self.assertEqual(self.value("export REDISCLI_AUTH='a b'\n"), "a b")
        self.assertEqual(self.value('REDISCLI_AUTH="a#b"\n'), "a#b")
        self.assertEqual(self.value("REDISCLI_AUTH=abc # note\n"), "abc")
        self.assertEqual(self.value("REDISCLI_AUTH=old\nREDISCLI_AUTH=new\n"), "new")
        self.assertIsNone(self.value("XREDISCLI_AUTH=abc\n# REDISCLI_AUTH=abc\n"))
        self.assertEqual(self.value("REDISCLI_AUTH=\n"), "")
        self.assertIsNone(renv.read_env_value("/nonexistent/.env"))


class EnsureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {}, clear=False)
        self.env.start()
        os.environ.pop(renv.KEY, None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def profile(self, name, text):
        p = self.root / name
        p.mkdir()
        (p / ".env").write_text(text)
        return p

    def test_fills_from_first_profile_that_defines_it(self):
        empty = self.profile("a", "OTHER=1\nREDISCLI_AUTH=\n")
        good = self.profile("b", f"REDISCLI_AUTH={SECRET}\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertTrue(renv.ensure_redis_auth(None, self.root / "missing", empty, good))
        self.assertEqual(os.environ[renv.KEY], SECRET)
        self.assertNotIn(SECRET, out.getvalue())

    def test_env_value_wins(self):
        os.environ[renv.KEY] = "from-env"
        self.assertTrue(renv.ensure_redis_auth(self.profile("a", f"REDISCLI_AUTH={SECRET}\n")))
        self.assertEqual(os.environ[renv.KEY], "from-env")

    def test_nothing_found(self):
        self.assertFalse(renv.ensure_redis_auth(self.profile("a", "OTHER=1\n")))
        self.assertNotIn(renv.KEY, os.environ)


class ScoreboardOpenPositionsTests(EnsureTests):
    def setUp(self):
        super().setUp()
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        stub = bin_dir / "redis-cli"
        stub.write_text(STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
        os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        os.environ.pop("REDIS_STUB_DOWN", None)

    def test_noauth_is_unknown_then_profile_password_reads_the_count(self):
        self.assertIsNone(stats.redis_scard("sol:dlmm:active_positions"))  # the 2026-12-09 card
        renv.ensure_redis_auth(self.profile("p", f"REDISCLI_AUTH={SECRET}\n"))
        self.assertEqual(stats.redis_scard("sol:dlmm:active_positions"), 3)

    def test_unreachable_stays_unknown(self):
        os.environ[renv.KEY] = SECRET
        os.environ["REDIS_STUB_DOWN"] = "1"
        self.assertIsNone(stats.redis_scard("sol:dlmm:active_positions"))


class WiringTests(unittest.TestCase):
    """Every script that shells out to redis-cli fills the password before its first call."""

    def test_entry_points_call_ensure(self):
        for name in ("dlmm_stats", "dlmm_monitor", "dlmm_pipeline", "dlmm_reconcile", "dlmm_weights",
                     "dlmm_accounting", "uni_monitor", "dlmm_backfill_close"):
            self.assertIn("ensure_redis_auth(", (HERE / f"{name}.py").read_text(), name)
        brief = HERE.parents[1] / "hermes" / "scripts" / "sol_dlmm_proposal_brief.py"
        self.assertIn("ensure_redis_auth(PROFILE)", brief.read_text())

    def test_no_unwired_redis_cli_caller(self):
        wired = {"dlmm_stats", "dlmm_monitor", "dlmm_pipeline", "dlmm_reconcile", "dlmm_weights",
                 "dlmm_accounting", "uni_monitor", "dlmm_backfill_close",
                 # library: imported only by dlmm_monitor / dlmm_pipeline / uni_monitor, which fill it
                 "local_indicators", "dlmm_redis_env"}
        callers = {p.stem for p in HERE.glob("*.py")
                   if not p.name.startswith("test_") and "redis-cli" in p.read_text()}
        self.assertEqual(callers - wired, set(), "new redis-cli caller: call ensure_redis_auth")


if __name__ == "__main__":
    unittest.main()
