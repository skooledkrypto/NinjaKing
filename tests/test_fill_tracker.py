"""
Tests for fill pairing and slippage computation.

Verifies that:
  1. log_entry_fill() stores the entry fill with correct slippage.
  2. FillTracker._process_line() pairs an exit fill to the right trade
     and computes the correct slippage.
  3. get_slippage_report() produces correct by-type breakdowns.
  4. A wrong signal_id never pairs to another signal's fills.

Run: python -m pytest tests/test_fill_tracker.py -v
  or: python tests/test_fill_tracker.py
"""

import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from monitoring.logger import init_db, log_trade_open, log_fill
from execution.fill_tracker import log_entry_fill, FillTracker, get_slippage_report


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_db(tmpdir):
    db = os.path.join(tmpdir, "test.db")
    init_db(db)
    return db


def _seed_trade(db, signal_id, direction="LONG", instrument="MNQ",
                entry=21350.25, stop=21340.00, tp1=21365.00, tp2=21380.00):
    """Insert a minimal OPEN trade row so FillTracker can look up intended prices."""
    log_trade_open(db, {
        "trade_id":         signal_id,
        "signal_id":        signal_id,
        "instrument":       instrument,
        "direction":        direction,
        "quantity":         2,
        "entry_price":      entry,
        "entry_time":       "2026-06-16 09:32:00",
        "stop_loss":        stop,
        "tp1":              tp1,
        "tp2":              tp2,
        "tp3":              tp1,
        "confluence_score": 95,
        "grade":            "A+",
        "ai_decision":      "GO",
        "ai_confidence":    0.92,
        "ai_reasoning":     "test",
        "session":          "NY_OPEN",
        "paper_trade":      1,
        "signal_source":    "SWEEP",
    })


def _rows(db, sql, params=()):
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestEntryFill(unittest.TestCase):

    def test_entry_fill_logged_and_slippage_computed(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = _make_db(tmp)

            signal_id = "NK_TEST00000001"
            intended  = 21350.25
            actual    = 21350.75  # filled 0.50pt higher -- adverse for LONG

            log_entry_fill(
                db,
                signal_id=signal_id,
                intended_price=intended,
                actual_fill=actual,
                instrument="MNQ",
                direction="LONG",
                contracts=2,
                session="NY_OPEN",
                signal_source="SWEEP",
                atr_m5=18.0,
                bar_range=22.0,  # ratio=1.22 → medium volatility bucket
                fill_time="2026-06-16 09:32:01",
            )

            rows = _rows(db, "SELECT * FROM fill_log WHERE signal_id = ?", (signal_id,))
            self.assertEqual(len(rows), 1, "Expected exactly one fill row")

            row = rows[0]
            self.assertEqual(row["fill_id"],    signal_id + "_ENTRY")
            self.assertEqual(row["order_type"], "ENTRY")
            self.assertAlmostEqual(row["intended_price"], intended, places=2)
            self.assertAlmostEqual(row["actual_fill"],    actual,   places=2)
            # LONG entry adverse = filled higher → slippage = -0.50 (negative = adverse)
            self.assertAlmostEqual(row["slippage_pts"], -0.50, places=3,
                                   msg="LONG entry slippage should be -0.50pt (adverse=negative)")
            self.assertEqual(row["session"],       "NY_OPEN")
            self.assertEqual(row["signal_source"], "SWEEP")
            self.assertAlmostEqual(row["atr_m5"],    18.0, places=1)
            self.assertAlmostEqual(row["bar_range"],  22.0, places=1)

    def test_idempotent_double_log(self):
        """INSERT OR IGNORE -- logging the same fill twice must not duplicate."""
        with tempfile.TemporaryDirectory() as tmp:
            db = _make_db(tmp)
            for _ in range(3):
                log_entry_fill(
                    db,
                    signal_id="NK_TEST00000002",
                    intended_price=21350.0,
                    actual_fill=21350.5,
                    fill_time="2026-06-16 09:32:01",
                )
            rows = _rows(db, "SELECT * FROM fill_log WHERE signal_id = ?",
                         ("NK_TEST00000002",))
            self.assertEqual(len(rows), 1, "Duplicate fill must be ignored")


class TestExitFillPairing(unittest.TestCase):

    def _make_tracker(self, db, shared_dir):
        ft = FillTracker.__new__(FillTracker)
        ft.db_path       = db
        ft.fills_dir     = os.path.join(shared_dir, "fills")
        ft.poll_interval = 10
        ft._running      = False
        os.makedirs(ft.fills_dir, exist_ok=True)
        return ft

    def test_tp1_fill_pairs_to_correct_signal(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = _make_db(tmp)
            signal_id = "NK_TEST00000003"
            _seed_trade(db, signal_id, direction="LONG", tp1=21365.00)

            ft   = self._make_tracker(db, tmp)
            line = "%s|TP1|21364.75|2|2026-06-16 09:38:00" % signal_id
            result = ft._process_line(line)

            self.assertTrue(result, "_process_line should return True for a valid line")
            rows = _rows(db, "SELECT * FROM fill_log WHERE signal_id = ?", (signal_id,))
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["fill_id"],    signal_id + "_TP1")
            self.assertEqual(row["order_type"], "TP1")
            self.assertAlmostEqual(row["intended_price"], 21365.00, places=2)
            self.assertAlmostEqual(row["actual_fill"],    21364.75, places=2)
            # LONG TP1: raw = 21364.75-21365.00 = -0.25; EXIT LONG keeps raw → -0.25 (adverse)
            self.assertAlmostEqual(row["slippage_pts"], -0.25, places=3,
                                   msg="LONG TP1 slippage should be -0.25pt (adverse=negative)")

    def test_stop_fill_pairs_to_correct_signal(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = _make_db(tmp)
            signal_id = "NK_TEST00000004"
            _seed_trade(db, signal_id, direction="LONG", stop=21340.00)

            ft   = self._make_tracker(db, tmp)
            line = "%s|STOP|21339.50|2|2026-06-16 09:45:00" % signal_id
            ft._process_line(line)

            rows = _rows(db, "SELECT * FROM fill_log WHERE signal_id = ?", (signal_id,))
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["order_type"], "STOP")
            self.assertAlmostEqual(row["intended_price"], 21340.00, places=2)
            self.assertAlmostEqual(row["actual_fill"],    21339.50, places=2)
            # LONG STOP: raw=-0.50; EXIT LONG keeps raw → -0.50 (adverse=negative)
            self.assertAlmostEqual(row["slippage_pts"], -0.50, places=3)

    def test_wrong_signal_id_does_not_pair(self):
        """A fill with a nonexistent signal_id should still be logged (with intended=None)."""
        with tempfile.TemporaryDirectory() as tmp:
            db  = _make_db(tmp)
            ft  = self._make_tracker(db, tmp)
            line = "NK_NONEXISTENT99|STOP|21339.50|2|2026-06-16 09:45:00"
            ft._process_line(line)

            rows = _rows(db, "SELECT * FROM fill_log WHERE signal_id = ?",
                         ("NK_NONEXISTENT99",))
            self.assertEqual(len(rows), 1)
            self.assertIsNone(rows[0]["intended_price"],
                              "intended_price should be NULL when signal not found")
            self.assertIsNone(rows[0]["slippage_pts"],
                              "slippage_pts should be NULL when intended unknown")

    def test_two_signals_do_not_cross_pair(self):
        """Two separate signals must never share fill records."""
        with tempfile.TemporaryDirectory() as tmp:
            db  = _make_db(tmp)
            ft  = self._make_tracker(db, tmp)

            sig_a = "NK_TEST0000000A"
            sig_b = "NK_TEST0000000B"
            _seed_trade(db, sig_a, tp1=21365.00)
            _seed_trade(db, sig_b, tp1=21380.00)

            ft._process_line("%s|TP1|21364.75|2|2026-06-16 09:38:00" % sig_a)
            ft._process_line("%s|TP1|21379.50|2|2026-06-16 09:55:00" % sig_b)

            rows_a = _rows(db, "SELECT * FROM fill_log WHERE signal_id = ?", (sig_a,))
            rows_b = _rows(db, "SELECT * FROM fill_log WHERE signal_id = ?", (sig_b,))
            self.assertEqual(len(rows_a), 1)
            self.assertEqual(len(rows_b), 1)
            self.assertAlmostEqual(rows_a[0]["intended_price"], 21365.00, places=2)
            self.assertAlmostEqual(rows_b[0]["intended_price"], 21380.00, places=2)


class TestSlippageReport(unittest.TestCase):

    def _fill_db(self, db):
        """Insert a mix of entry and exit fills across sessions using compute_slippage."""
        from execution.fill_tracker import compute_slippage
        fills = [
            # (fill_id, sig_id, order_type, intended, actual, qty, session, atr, bar_range)
            # LONG NY_OPEN entries: actual > intended → adverse → slip < 0
            ("NK_AAAA_ENTRY", "NK_AAAA", "ENTRY", 21350.25, 21350.75, 2, "NY_OPEN", 18.0, 22.0),
            ("NK_BBBB_ENTRY", "NK_BBBB", "ENTRY", 21200.00, 21200.50, 2, "NY_OPEN", 20.0, 19.0),
            # LONG exits: actual < intended → adverse → slip < 0
            ("NK_AAAA_TP1",   "NK_AAAA", "TP1",   21365.00, 21364.75, 2, "NY_OPEN", None, None),
            ("NK_BBBB_STOP",  "NK_BBBB", "STOP",  21340.00, 21339.25, 2, "NY_OPEN", None, None),
            # LONG PRE_NY entry: 1.00pt adverse
            ("NK_CCCC_ENTRY", "NK_CCCC", "ENTRY", 21300.00, 21301.00, 1, "PRE_NY",  15.0, 12.0),
        ]
        for (fill_id, sig_id, otype, intended, actual, qty, sess, atr, br) in fills:
            log_fill(db, {
                "fill_id":        fill_id,
                "signal_id":      sig_id,
                "instrument":     "MNQ",
                "direction":      "LONG",
                "order_type":     otype,
                "intended_price": intended,
                "actual_fill":    actual,
                "slippage_pts":   compute_slippage(otype, "LONG", intended, actual),
                "contracts":      qty,
                "session":        sess,
                "signal_source":  "SWEEP",
                "atr_m5":         atr,
                "bar_range":      br,
                "fill_time":      "2026-06-16 09:32:00",
            })

    def test_report_counts_and_breakdowns(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = _make_db(tmp)
            self._fill_db(db)

            report = get_slippage_report(db, min_fills_for_calibration=3)

            self.assertEqual(report["n"], 5)

            ot = report["by_order_type"]
            self.assertIn("ENTRY", ot)
            self.assertIn("TP1",   ot)
            self.assertIn("STOP",  ot)
            self.assertEqual(ot["ENTRY"]["n"], 3)
            self.assertEqual(ot["TP1"]["n"],   1)
            self.assertEqual(ot["STOP"]["n"],  1)

            # LONG entries adverse=negative: (-0.50 + -0.50 + -1.00) / 3 = -0.667
            self.assertAlmostEqual(ot["ENTRY"]["avg"], (-0.50 + -0.50 + -1.00) / 3, places=3)

            # LONG TP1: raw=-0.25, EXIT LONG keeps raw → -0.25
            self.assertAlmostEqual(ot["TP1"]["avg"], -0.25, places=3)

            # LONG STOP: raw=-0.75, EXIT LONG keeps raw → -0.75
            self.assertAlmostEqual(ot["STOP"]["avg"], -0.75, places=3)

            # Session breakdown
            sess = report["by_session"]
            self.assertIn("NY_OPEN", sess)
            self.assertIn("PRE_NY",  sess)

            # Calibration fires at 3+ entry fills
            cal = report["calibration"]
            self.assertIsNotNone(cal, "Calibration should be populated at 3+ fills")
            self.assertEqual(cal["n_entry_fills"], 3)
            self.assertAlmostEqual(cal["measured_entry_slip"], (-0.50 + -0.50 + -1.00) / 3, places=3)
            # magnitude = abs(measured) = 0.667
            self.assertAlmostEqual(cal["measured_entry_mag"], (0.50 + 0.50 + 1.00) / 3, places=3)

    def test_report_empty_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            db     = _make_db(tmp)
            report = get_slippage_report(db)
            self.assertEqual(report["n"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
