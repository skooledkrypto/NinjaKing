"""
Fill-capture math validation — pure Python, no NT8, no orders, no recompile.

Uses the REAL functions from execution/fill_tracker.py and monitoring/logger.py.
Creates a temporary SQLite DB seeded with synthetic fills.
No mocks — every call goes through the actual parsing/pairing/slippage path.

Run: python tests/validate_fill_math.py
"""

import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from execution.fill_tracker import (
    compute_slippage,
    log_entry_fill,
    FillTracker,
    get_slippage_report,
    format_slippage_report,
)
from monitoring.logger import init_db, log_trade_open, log_fill

PASS = "[PASS]"
FAIL = "[FAIL]"


def _check(label, got, expected, tol=0.001):
    ok = abs(got - expected) <= tol
    tag = PASS if ok else FAIL
    print("  %s  %s" % (tag, label))
    if not ok:
        print("       got=%.6f  expected=%.6f  diff=%.6f" % (got, expected, got - expected))
    return ok


def _check_eq(label, got, expected):
    ok = got == expected
    tag = PASS if ok else FAIL
    print("  %s  %s" % (tag, label))
    if not ok:
        print("       got=%r  expected=%r" % (got, expected))
    return ok


def _check_none(label, got):
    ok = got is None
    tag = PASS if ok else FAIL
    print("  %s  %s" % (tag, label))
    if not ok:
        print("       got=%r (expected None)" % got)
    return ok


def _query(db, sql, params=()):
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    conn.close()
    return rows


def _seed_trade(db, signal_id, direction="LONG", instrument="MNQ",
                entry=21000.00, stop=20985.00, tp1=21023.00, tp2=21040.00,
                session="NY_OPEN"):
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
        "ai_reasoning":     "validation test",
        "session":          session,
        "paper_trade":      1,
        "signal_source":    "SWEEP",
    })


def _make_tracker(db, fills_dir):
    ft = FillTracker.__new__(FillTracker)
    ft.db_path       = db
    ft.fills_dir     = fills_dir
    ft.poll_interval = 10
    ft._running      = False
    return ft


# ============================================================================
# SECTION 1 — Entry fill signs (LONG and SHORT)
# ============================================================================

def section_entry_signs(db):
    total = ok = 0

    print()
    print("=" * 62)
    print("  1. ENTRY FILL SIGN VALIDATION")
    print("     NEGATIVE = adverse (costs the trade money)")
    print("=" * 62)

    # ── LONG entry, filled 1.5pt HIGHER (adverse) ─────────────────
    print()
    print("  LONG ENTRY  intended=21000.00  actual=21001.50  (filled 1.5pt higher)")
    sig_long = "NK_VALID_LONG01"
    log_entry_fill(
        db,
        signal_id=sig_long,
        intended_price=21000.00,
        actual_fill=21001.50,
        direction="LONG",
        instrument="MNQ",
        contracts=2,
        session="NY_OPEN",
        signal_source="SWEEP",
        atr_m5=18.0,
        bar_range=24.0,
        fill_time="2026-06-16 09:32:01",
    )
    row = _query(db, "SELECT * FROM fill_log WHERE fill_id=?", (sig_long + "_ENTRY",))
    assert row, "Entry fill not found in fill_log"
    r = row[0]
    print("  Stored: intended=%.2f  actual=%.2f  slippage=%.4fpt" % (
        r["intended_price"], r["actual_fill"], r["slippage_pts"]))
    total += 1; ok += _check("LONG entry slippage = -1.50pt (adverse=negative)", r["slippage_pts"], -1.50)
    total += 1; ok += (1 if r["slippage_pts"] < 0 else 0)
    if r["slippage_pts"] < 0:
        print("  %s  LONG adverse slippage is NEGATIVE (costs money)" % PASS)
    else:
        print("  %s  LONG adverse slippage should be negative" % FAIL)

    # ── SHORT entry, filled 1.5pt LOWER (adverse) ─────────────────
    print()
    print("  SHORT ENTRY  intended=21000.00  actual=20998.50  (filled 1.5pt lower)")
    sig_short = "NK_VALID_SHRT01"
    log_entry_fill(
        db,
        signal_id=sig_short,
        intended_price=21000.00,
        actual_fill=20998.50,
        direction="SHORT",
        instrument="MNQ",
        contracts=2,
        session="NY_OPEN",
        signal_source="SWEEP",
        atr_m5=18.0,
        bar_range=20.0,
        fill_time="2026-06-16 09:33:01",
    )
    row = _query(db, "SELECT * FROM fill_log WHERE fill_id=?", (sig_short + "_ENTRY",))
    assert row, "SHORT entry fill not found in fill_log"
    r = row[0]
    print("  Stored: intended=%.2f  actual=%.2f  slippage=%.4fpt" % (
        r["intended_price"], r["actual_fill"], r["slippage_pts"]))
    total += 1; ok += _check("SHORT entry slippage = -1.50pt (adverse=negative)", r["slippage_pts"], -1.50)
    total += 1; ok += (1 if r["slippage_pts"] < 0 else 0)
    if r["slippage_pts"] < 0:
        print("  %s  SHORT adverse slippage is NEGATIVE (costs money)" % PASS)
    else:
        print("  %s  SHORT adverse slippage should be negative" % FAIL)

    # ── Both magnitudes equal ──────────────────────────────────────
    long_slip  = _query(db, "SELECT slippage_pts FROM fill_log WHERE fill_id=?",
                        (sig_long  + "_ENTRY",))[0]["slippage_pts"]
    short_slip = _query(db, "SELECT slippage_pts FROM fill_log WHERE fill_id=?",
                        (sig_short + "_ENTRY",))[0]["slippage_pts"]
    print()
    print("  LONG  slip = %.4fpt" % long_slip)
    print("  SHORT slip = %.4fpt" % short_slip)
    total += 1; ok += _check("Both adverse at same magnitude (1.50pt)", abs(long_slip), abs(short_slip))
    total += 1; ok += _check("Both negative (consistent adverse sign)", long_slip, short_slip)

    # ── compute_slippage() with favorable fills ────────────────────
    print()
    print("  Favorable fills (should be POSITIVE):")
    fav_long  = compute_slippage("ENTRY", "LONG",  21000.00, 20999.50)  # filled lower = better
    fav_short = compute_slippage("ENTRY", "SHORT", 21000.00, 21000.75)  # filled higher = better
    print("  LONG  entry filled 0.50pt LOWER than intended  -> slip=%.4fpt" % fav_long)
    print("  SHORT entry filled 0.75pt HIGHER than intended -> slip=%.4fpt" % fav_short)
    total += 1; ok += _check("LONG  favorable = +0.50pt", fav_long,  +0.50)
    total += 1; ok += _check("SHORT favorable = +0.75pt", fav_short, +0.75)

    return total, ok


# ============================================================================
# SECTION 2 — Exit fill pairing (TP1 -> tp1_price, STOP -> stop_loss, NOT entry)
# ============================================================================

def section_exit_pairing(db):
    total = ok = 0

    print()
    print("=" * 62)
    print("  2. EXIT FILL LEG PAIRING")
    print("     TP1 must pair to tp1=21023, STOP to stop=20985")
    print("     Neither must pair to entry=21000")
    print("=" * 62)

    SIGNAL = "NK_VALID_PAIR01"
    _seed_trade(db, SIGNAL, direction="LONG",
                entry=21000.00, stop=20985.00, tp1=21023.00, tp2=21040.00)

    tracker = _make_tracker(db, tempfile.mkdtemp())

    # ── TP1 fill: actual=21022.75 (0.25pt adverse) ────────────────
    print()
    print("  TP1 fill:  actual=21022.75  (intended=21023.00, 0.25pt short)")
    tp1_line = "%s|TP1|21022.75|2|2026-06-16 09:45:00" % SIGNAL
    tracker._process_line(tp1_line)

    tp1_row = _query(db, "SELECT * FROM fill_log WHERE fill_id=?", (SIGNAL + "_TP1",))
    assert tp1_row, "TP1 fill not in fill_log"
    tp = tp1_row[0]
    print("  Stored: intended=%.2f  actual=%.2f  slippage=%.4fpt" % (
        tp["intended_price"], tp["actual_fill"], tp["slippage_pts"]))

    total += 1; ok += _check("TP1 intended = 21023.00 (tp1 column, not entry)", tp["intended_price"], 21023.00)
    total += 1; ok += _check("TP1 actual   = 21022.75",                         tp["actual_fill"],    21022.75)
    total += 1; ok += _check("TP1 slip     = -0.25pt (adverse=negative)",        tp["slippage_pts"],   -0.25)
    if abs(tp["intended_price"] - 21000.00) < 0.01:
        print("  %s  TP1 paired to ENTRY price (21000) — WRONG" % FAIL); ok -= 1
    else:
        print("  %s  TP1 did NOT pair to entry price" % PASS)

    # ── STOP fill: actual=20984.25 (0.75pt adverse, gapped through) ──
    print()
    print("  STOP fill: actual=20984.25  (intended=20985.00, 0.75pt gap-through)")
    stop_line = "%s|STOP|20984.25|2|2026-06-16 10:05:00" % SIGNAL
    tracker._process_line(stop_line)

    stop_row = _query(db, "SELECT * FROM fill_log WHERE fill_id=?", (SIGNAL + "_STOP",))
    assert stop_row, "STOP fill not in fill_log"
    st = stop_row[0]
    print("  Stored: intended=%.2f  actual=%.2f  slippage=%.4fpt" % (
        st["intended_price"], st["actual_fill"], st["slippage_pts"]))

    total += 1; ok += _check("STOP intended = 20985.00 (stop_loss column, not entry)", st["intended_price"], 20985.00)
    total += 1; ok += _check("STOP actual   = 20984.25",                              st["actual_fill"],    20984.25)
    total += 1; ok += _check("STOP slip     = -0.75pt (adverse=negative)",             st["slippage_pts"],   -0.75)
    if abs(st["intended_price"] - 21000.00) < 0.01:
        print("  %s  STOP paired to ENTRY price (21000) — WRONG" % FAIL); ok -= 1
    else:
        print("  %s  STOP did NOT pair to entry price" % PASS)

    # ── Both fills on same signal_id ──────────────────────────────
    all_fills = _query(db, "SELECT fill_id, order_type FROM fill_log WHERE signal_id=? ORDER BY fill_id",
                       (SIGNAL,))
    print()
    print("  fill_log rows for %s:" % SIGNAL)
    for f in all_fills:
        print("    %s  (%s)" % (f["fill_id"], f["order_type"]))
    total += 1; ok += _check_eq("Exactly 2 fills for this signal_id", len(all_fills), 2)
    types = {f["order_type"] for f in all_fills}
    total += 1; ok += _check_eq("Fill types are TP1 and STOP", types, {"TP1", "STOP"})

    return total, ok


# ============================================================================
# SECTION 3 — Digest rendering
# ============================================================================

def section_digest_render(db):
    total = ok = 0

    print()
    print("=" * 62)
    print("  3. DIGEST SLIPPAGE SECTION RENDERING")
    print("=" * 62)

    report = get_slippage_report(db, min_fills_for_calibration=2)
    lines  = format_slippage_report(report)

    print()
    for line in lines:
        print("  " + line)

    # Spot checks on rendered output
    rendered = "\n".join(lines)
    total += 1; ok += _check_eq("Report has ENTRY breakdown", "ENTRY" in rendered, True)
    total += 1; ok += _check_eq("Report has TP1 breakdown",   "TP1"   in rendered, True)
    total += 1; ok += _check_eq("Report has STOP breakdown",  "STOP"  in rendered, True)
    total += 1; ok += _check_eq("Report mentions session",    "NY_OPEN" in rendered, True)

    # Check all entry slippages are negative in the report numeric output
    entry_stat = report["by_order_type"].get("ENTRY", {})
    total += 1; ok += (1 if entry_stat.get("avg", 0) < 0 else 0)
    if entry_stat.get("avg", 0) < 0:
        print()
        print("  %s  Entry avg in report is negative (adverse = cost)" % PASS)
    else:
        print()
        print("  %s  Entry avg in report should be negative" % FAIL)

    return total, ok


# ============================================================================
# SECTION 4 — Orphan fill (signal_id not in trades)
# ============================================================================

def section_orphan(db):
    total = ok = 0

    print()
    print("=" * 62)
    print("  4. ORPHAN FILL (signal_id not in trades table)")
    print("=" * 62)

    tracker = _make_tracker(db, tempfile.mkdtemp())

    ORPHAN = "NK_ORPHAN_GHOST1"
    print()
    print("  Feeding: %s|STOP|21000.00|1|2026-06-16 11:00:00" % ORPHAN)
    print("  (signal_id does not exist in trades table)")

    try:
        result = tracker._process_line("%s|STOP|21000.00|1|2026-06-16 11:00:00" % ORPHAN)
        print("  %s  _process_line() returned without crash" % PASS)
        total += 1; ok += 1
    except Exception as e:
        print("  %s  _process_line() crashed: %s" % (FAIL, e))
        total += 1

    rows = _query(db, "SELECT * FROM fill_log WHERE signal_id=?", (ORPHAN,))
    total += 1; ok += _check_eq("Orphan fill IS logged (with NULL intended_price)", len(rows), 1)
    if rows:
        r = rows[0]
        total += 1; ok += _check_none("intended_price is NULL (no trade to pair to)", r["intended_price"])
        total += 1; ok += _check_none("slippage_pts  is NULL (cannot compute without intended)", r["slippage_pts"])
        total += 1; ok += _check_eq("actual_fill stored correctly", r["actual_fill"], 21000.00)
        print("  %s  Orphan fill stored without crash, intended=NULL, slip=NULL" % PASS)

    return total, ok


# ============================================================================
# MAIN
# ============================================================================

def main():
    print()
    print("=" * 62)
    print("  FILL-CAPTURE MATH VALIDATION")
    print("  Pure Python — no NT8, no orders, no recompile")
    print("  All calls go through real execution/fill_tracker.py functions")
    print("=" * 62)

    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "validate.db")
        init_db(db)

        t1, ok1 = section_entry_signs(db)
        t2, ok2 = section_exit_pairing(db)
        t3, ok3 = section_digest_render(db)
        t4, ok4 = section_orphan(db)

        total = t1 + t2 + t3 + t4
        passed = ok1 + ok2 + ok3 + ok4
        failed = total - passed

        print()
        print("=" * 62)
        print("  SUMMARY: %d/%d checks passed  (%d failed)" % (passed, total, failed))
        print("=" * 62)
        print()

        if failed == 0:
            print("  ALL CHECKS PASS.")
            print()
            print("  Sign convention confirmed:")
            print("    LONG  entry  filled 1.5pt HIGHER -> slippage = -1.50pt (adverse)")
            print("    SHORT entry  filled 1.5pt LOWER  -> slippage = -1.50pt (adverse)")
            print("    LONG  TP1   filled 0.25pt LOWER  -> slippage = -0.25pt (adverse)")
            print("    LONG  STOP  filled 0.75pt LOWER  -> slippage = -0.75pt (adverse)")
            print("    Orphan fill logged safely with NULL intended/slip")
            print()
            print("  Pairing confirmed:")
            print("    TP1  fill -> intended_price = tp1   (21023)  NOT entry (21000)")
            print("    STOP fill -> intended_price = stop  (20985)  NOT entry (21000)")
        else:
            print("  *** %d CHECK(S) FAILED — see [FAIL] lines above ***" % failed)
            sys.exit(1)


if __name__ == "__main__":
    main()
