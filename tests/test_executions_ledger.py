"""
FIX 3 PROOF -- true realized P&L reconstructed from the complete NT8 execution
ledger, using tonight's EXACT fills. Proves the digest can show +$3,570.50 instead
of the wrong -$746.50, and that the ghost/orphan + manual fills are all captured.

This test uses the REAL production code (execution/executions_ledger.py) against a
ledger file written in the exact format NinjaKingStrategy.WriteExecutionLedger emits.

Run:  python tests/test_executions_ledger.py
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from execution.executions_ledger import (
    parse_executions_log, realized_pnl_fifo, reconstruct_from_log,
)

# Tonight's real fills (2026-07-06), in NT8 execution order.
# Format: executionId|time|instrument|orderName|action|price|qty|marketPosition
TONIGHT_LEDGER = """\
e1|2026-07-06 05:30:06|MNQ|NKEntry|SellShort|29891.75|5|Short
e2|2026-07-06 05:30:07|MNQ|NKTP1|BuyToCover|29892.50|5|Long
e3|2026-07-06 06:30:30|MNQ|NKEntry|SellShort|29856.50|5|Short
e4|2026-07-06 06:30:31|MNQ|NKFlatClose|BuyToCover|29855.25|5|Long
e5|2026-07-06 06:30:36|MNQ|NKStop|BuyToCover|29864.25|2|Long
e6|2026-07-06 06:30:36|MNQ|NKStop|BuyToCover|29864.25|2|Long
e7|2026-07-06 06:30:43|MNQ|NKStop|BuyToCover|29865.25|1|Long
e8|2026-07-06 06:36:28|MNQ|NKTP1|BuyToCover|29837.00|5|Long
e9|2026-07-06 09:28:50|MNQ|Close|Sell|30029.00|10|Short
"""

EXPECTED_TOTAL = 3570.50


def _write(tmpdir, content, name="executions_20260706.log"):
    p = os.path.join(tmpdir, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(content)
    return p


def test_true_pnl_matches_reality():
    print("=" * 78)
    print("FIX 3 -- true realized P&L from the complete ledger (tonight's fills)")
    print("=" * 78)
    with tempfile.TemporaryDirectory() as d:
        path = _write(d, TONIGHT_LEDGER)
        result = reconstruct_from_log(path)

    mnq = result["by_instrument"]["MNQ"]
    print("Parsed fills          : %d" % result["n_fills"])
    print("MNQ realized P&L      : $%+.2f  (expected $+%.2f)" % (mnq["realized_pnl"], EXPECTED_TOTAL))
    print("MNQ residual open qty : %d  (expected 0 -- day ended flat)" % mnq["open_qty"])
    print("Total realized        : $%+.2f" % result["total_realized"])
    print("Digest was WRONG at   : $-746.50 (missed the +$3,565.50 long, mispriced shorts)")

    ok = (abs(mnq["realized_pnl"] - EXPECTED_TOTAL) < 0.01
          and mnq["open_qty"] == 0
          and abs(result["total_realized"] - EXPECTED_TOTAL) < 0.01
          and result["n_fills"] == 9)
    print("RESULT: %s\n" % ("PASS" if ok else "FAIL"))
    return ok


def test_leg_breakdown():
    print("=" * 78)
    print("FIX 3 -- per-leg sanity: shorts net +$5.00, orphan long nets +$3,565.50")
    print("=" * 78)
    # short #1 + short #2 in isolation
    shorts = [
        {"side": "SELL", "qty": 5, "price": 29891.75},
        {"side": "BUY",  "qty": 5, "price": 29892.50},
        {"side": "SELL", "qty": 5, "price": 29856.50},
        {"side": "BUY",  "qty": 5, "price": 29855.25},
    ]
    r_shorts = realized_pnl_fifo(shorts, 2.0)["realized_pnl"]
    # orphan long built then manually closed
    longleg = [
        {"side": "BUY",  "qty": 2, "price": 29864.25},
        {"side": "BUY",  "qty": 2, "price": 29864.25},
        {"side": "BUY",  "qty": 1, "price": 29865.25},
        {"side": "BUY",  "qty": 5, "price": 29837.00},
        {"side": "SELL", "qty": 10, "price": 30029.00},
    ]
    r_long = realized_pnl_fifo(longleg, 2.0)["realized_pnl"]
    print("Shorts realized : $%+.2f  (expected +5.00)" % r_shorts)
    print("Orphan long     : $%+.2f  (expected +3565.50)" % r_long)
    ok = abs(r_shorts - 5.00) < 0.01 and abs(r_long - 3565.50) < 0.01
    print("RESULT: %s\n" % ("PASS" if ok else "FAIL"))
    return ok


def test_dedup_on_exec_id():
    print("=" * 78)
    print("FIX 3 -- duplicate execution ids collapse (idempotent re-read)")
    print("=" * 78)
    dup = TONIGHT_LEDGER + "e9|2026-07-06 09:28:50|MNQ|Close|Sell|30029.00|10|Short\n"
    with tempfile.TemporaryDirectory() as d:
        path = _write(d, dup)
        fills = parse_executions_log(path)
    ok = len(fills) == 9  # the repeated e9 is ignored
    print("Lines with a duplicated e9 -> parsed fills: %d (expected 9)" % len(fills))
    print("RESULT: %s\n" % ("PASS" if ok else "FAIL"))
    return ok


def test_still_open_position():
    print("=" * 78)
    print("FIX 3 -- reconstruction when the day does NOT end flat (open residual)")
    print("=" * 78)
    ledger = (
        "x1|2026-07-07 09:00:00|MNQ|NKEntry|Buy|30000.00|4|Long\n"
        "x2|2026-07-07 09:05:00|MNQ|NKTP1|Sell|30010.00|2|Short\n"  # close 2 of 4
    )
    with tempfile.TemporaryDirectory() as d:
        path = _write(d, ledger)
        res = reconstruct_from_log(path)
    mnq = res["by_instrument"]["MNQ"]
    # realized on the 2 closed: (30010-30000)*2*2 = +40
    ok = (abs(mnq["realized_pnl"] - 40.0) < 0.01 and mnq["open_qty"] == 2
          and abs(mnq["open_avg_price"] - 30000.0) < 0.01)
    print("Realized (2 closed): $%+.2f (expected +40.00)" % mnq["realized_pnl"])
    print("Open residual      : %d @ %.2f (expected 2 @ 30000.00)"
          % (mnq["open_qty"], mnq["open_avg_price"]))
    print("RESULT: %s\n" % ("PASS" if ok else "FAIL"))
    return ok


def main():
    results = [
        ("true P&L = +$3,570.50",            test_true_pnl_matches_reality()),
        ("per-leg breakdown",                test_leg_breakdown()),
        ("dedup on execution id",            test_dedup_on_exec_id()),
        ("open residual reconstruction",     test_still_open_position()),
    ]
    print("=" * 78)
    print("SUMMARY")
    print("=" * 78)
    allok = True
    for name, ok in results:
        print("  [%s] %s" % ("PASS" if ok else "FAIL", name))
        allok = allok and ok
    print("=" * 78)
    print("ALL PROOFS PASS" if allok else "SOME PROOFS FAILED")
    return 0 if allok else 1


if __name__ == "__main__":
    sys.exit(main())
