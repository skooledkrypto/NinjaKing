"""
Test: _nt8_position_flat() per-instrument position gate.

Verifies the duplicate-entry protection logic introduced in v8:
  - MNQ LONG + MES FLAT  → blocked (MNQ open)
  - MNQ FLAT + MES LONG  → blocked (MES open)
  - MNQ FLAT + MES FLAT  → allowed
  - Only state.txt (legacy) LONG → allowed if per-instrument files are absent
  - Per-instrument files present → legacy state.txt is IGNORED regardless of content
  - NEITHER per-instrument file present + legacy LONG → blocked (legacy fallback)
  - NEITHER file present at all → allowed (assume flat)
"""

import os
import sys
import tempfile
import unittest

# Add project root to path so we can import signal_writer
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import execution.signal_writer as sw


def _write(path, direction, contracts=1):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("direction=%s\n" % direction)
        f.write("contracts=%d\n" % (contracts if direction != "FLAT" else 0))
        f.write("updated_at=2026-06-18 09:00:00\n")


class TestPositionGate(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.account_dir = os.path.join(self.tmpdir, "account")
        os.makedirs(self.account_dir, exist_ok=True)
        # Patch _shared_dir to return our temp shared root
        self._orig = sw._shared_dir
        sw._shared_dir = lambda: self.tmpdir

    def tearDown(self):
        sw._shared_dir = self._orig
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _path(self, filename):
        return os.path.join(self.account_dir, filename)

    # ------------------------------------------------------------------
    # Core per-instrument cases
    # ------------------------------------------------------------------

    def test_mnq_long_mes_flat_blocks(self):
        """MNQ holding a LONG position — must block new entries even though MES is flat."""
        _write(self._path("state_MNQ.txt"), "LONG")
        _write(self._path("state_MES.txt"), "FLAT")
        flat, detail = sw._nt8_position_flat()
        self.assertFalse(flat, "Expected BLOCKED — MNQ is LONG. Got: %s / %s" % (flat, detail))
        self.assertIn("MNQ", detail)
        self.assertIn("LONG", detail)
        print("PASS  MNQ LONG + MES FLAT → BLOCKED  (%s)" % detail)

    def test_mes_long_mnq_flat_blocks(self):
        """MES holding a LONG position — must block even though MNQ is flat."""
        _write(self._path("state_MNQ.txt"), "FLAT")
        _write(self._path("state_MES.txt"), "LONG")
        flat, detail = sw._nt8_position_flat()
        self.assertFalse(flat, "Expected BLOCKED — MES is LONG. Got: %s / %s" % (flat, detail))
        self.assertIn("MES", detail)
        self.assertIn("LONG", detail)
        print("PASS  MNQ FLAT + MES LONG → BLOCKED  (%s)" % detail)

    def test_mnq_short_mes_flat_blocks(self):
        """MNQ SHORT — must block."""
        _write(self._path("state_MNQ.txt"), "SHORT")
        _write(self._path("state_MES.txt"), "FLAT")
        flat, detail = sw._nt8_position_flat()
        self.assertFalse(flat, "Expected BLOCKED — MNQ is SHORT. Got: %s / %s" % (flat, detail))
        print("PASS  MNQ SHORT + MES FLAT → BLOCKED  (%s)" % detail)

    def test_both_flat_allows(self):
        """Both instruments flat — must allow entry."""
        _write(self._path("state_MNQ.txt"), "FLAT")
        _write(self._path("state_MES.txt"), "FLAT")
        flat, detail = sw._nt8_position_flat()
        self.assertTrue(flat, "Expected ALLOWED — both FLAT. Got: %s / %s" % (flat, detail))
        print("PASS  MNQ FLAT + MES FLAT → ALLOWED  (%s)" % detail)

    def test_both_open_blocks_and_reports_both(self):
        """Both instruments open — must block and report both."""
        _write(self._path("state_MNQ.txt"), "LONG")
        _write(self._path("state_MES.txt"), "SHORT")
        flat, detail = sw._nt8_position_flat()
        self.assertFalse(flat, "Expected BLOCKED — both open. Got: %s / %s" % (flat, detail))
        self.assertIn("MNQ", detail)
        self.assertIn("MES", detail)
        print("PASS  MNQ LONG + MES SHORT → BLOCKED  (%s)" % detail)

    # ------------------------------------------------------------------
    # Legacy fallback precedence (split-brain guard)
    # ------------------------------------------------------------------

    def test_legacy_ignored_when_per_instrument_files_present(self):
        """Per-instrument files say FLAT; legacy state.txt says LONG.
        Legacy must be IGNORED — per-instrument files take precedence."""
        _write(self._path("state_MNQ.txt"), "FLAT")
        _write(self._path("state_MES.txt"), "FLAT")
        _write(self._path("state.txt"),     "LONG")   # stale legacy
        flat, detail = sw._nt8_position_flat()
        self.assertTrue(flat,
            "SPLIT-BRAIN: legacy state.txt overrode per-instrument files. Got: %s / %s" % (flat, detail))
        print("PASS  Legacy LONG ignored when per-inst files present → ALLOWED  (%s)" % detail)

    def test_legacy_ignored_when_only_one_per_instrument_file_present(self):
        """Only state_MNQ.txt present (FLAT); legacy says LONG. Legacy must be ignored."""
        _write(self._path("state_MNQ.txt"), "FLAT")
        _write(self._path("state.txt"),     "LONG")   # stale legacy
        flat, detail = sw._nt8_position_flat()
        self.assertTrue(flat,
            "SPLIT-BRAIN: legacy overrode single per-inst file. Got: %s / %s" % (flat, detail))
        print("PASS  Legacy LONG ignored when state_MNQ.txt present → ALLOWED  (%s)" % detail)

    def test_legacy_fallback_used_when_no_per_instrument_files(self):
        """No per-instrument files at all — legacy state.txt LONG must block."""
        _write(self._path("state.txt"), "LONG")
        flat, detail = sw._nt8_position_flat()
        self.assertFalse(flat,
            "Expected BLOCKED via legacy fallback. Got: %s / %s" % (flat, detail))
        self.assertIn("legacy", detail)
        print("PASS  No per-inst files + legacy LONG → BLOCKED  (%s)" % detail)

    def test_no_files_at_all_allows(self):
        """No state files at all — should allow (assume flat, same as before recompile)."""
        flat, detail = sw._nt8_position_flat()
        self.assertTrue(flat, "Expected ALLOWED — no state files. Got: %s / %s" % (flat, detail))
        print("PASS  No files → ALLOWED (assume flat)  (%s)" % detail)


if __name__ == "__main__":
    unittest.main(verbosity=0)
