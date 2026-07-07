"""
FIX 3 END-TO-END PROOF -- the DIGEST itself now shows the TRUE +$3,570.50 and
flags the ghost, instead of the wrong -$746.50.

Hermetic: stubs the DB accessors with tonight's *bot-tracked* values (the wrong
-$746.50 the real digest produced) and points PROJECT_ROOT at a temp tree holding
a reconstructed executions ledger + a ghost alert. Then runs the REAL
report_digest.section_reconcile and asserts the rendered digest contains the truth.

Run:  python tests/test_digest_reconcile_integration.py
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import report_digest as rd
from tests.test_executions_ledger import TONIGHT_LEDGER

DATE = "2026-07-06"

# What the real (buggy) digest saw on 2026-07-06: two shorts, bot-tracked -746.50.
BOT_TRACKED_PNL = -746.50
PRIOR_BALANCE   = 49887.05
TODAY_BALANCE   = 49140.55   # prior + (-746.50)


def _run():
    print("=" * 78)
    print("FIX 3 e2e -- digest section_reconcile renders TRUE P&L + ghost flag")
    print("=" * 78)

    with tempfile.TemporaryDirectory() as d:
        # Build temp shared tree with the ledger + ghost alert the C# would have written.
        fills_dir  = os.path.join(d, "shared", "fills")
        alerts_dir = os.path.join(d, "shared", "alerts")
        os.makedirs(fills_dir)
        os.makedirs(alerts_dir)
        with open(os.path.join(fills_dir, "executions_20260706.log"), "w", encoding="utf-8") as f:
            f.write(TONIGHT_LEDGER)
        with open(os.path.join(alerts_dir, "ghost_20260706.log"), "w", encoding="utf-8") as f:
            f.write("2026-07-06 06:36:30 | GHOST_POSITION | inst=MNQ | NT8=Long x10 @ 29850.72 "
                    "| strategy believed FLAT (inPos=False, flattening=False, entryInFlight=False) "
                    "| flatten submitted\n")

        # Point the digest's PROJECT_ROOT at the temp tree, and stub the DB accessors.
        orig_root   = rd.PROJECT_ROOT
        orig_acct   = rd._get_acct_state
        orig_prior  = rd._get_prior_acct_state
        orig_query  = rd._query
        try:
            rd.PROJECT_ROOT = d
            rd._get_acct_state  = lambda ds: {"balance": TODAY_BALANCE, "daily_pnl": BOT_TRACKED_PNL,
                                              "session_date": DATE}
            rd._get_prior_acct_state = lambda ds: {"balance": PRIOR_BALANCE, "session_date": "2026-07-01"}

            def fake_query(sql, params=()):
                s = " ".join(sql.split())
                if "SELECT pnl_dollars FROM trades" in s:
                    # two losing shorts, bot-tracked
                    return [{"pnl_dollars": -232.50}, {"pnl_dollars": -514.00}]
                if "SELECT trade_id FROM trades" in s:
                    return [{"trade_id": "a"}, {"trade_id": "b"}]   # 2 closed
                if "FROM order_signals" in s:
                    return []
                return []
            rd._query = fake_query

            lines = []
            rd.section_reconcile(DATE, lines)
        finally:
            rd.PROJECT_ROOT = orig_root
            rd._get_acct_state = orig_acct
            rd._get_prior_acct_state = orig_prior
            rd._query = orig_query

    text = "\n".join(lines)
    print(text)
    print("-" * 78)

    checks = {
        "shows bot-tracked -746.50":     "-746.50" in text,
        "shows TRUE ledger +3570.50":    "+3570.50" in text,
        "flags GHOST / UNRECONCILED":    "GHOST / UNRECONCILED P&L DETECTED" in text,
        "shows unreconciled delta":      "Unreconciled delta" in text,
        "lists ghost auto-flatten event":"GHOST POSITION EVENTS" in text,
        "ledger marked AUTHORITATIVE":   "AUTHORITATIVE" in text,
    }
    allok = True
    for name, ok in checks.items():
        print("  [%s] %s" % ("PASS" if ok else "FAIL", name))
        allok = allok and ok
    print("=" * 78)
    print("PASS" if allok else "FAIL")
    return allok


if __name__ == "__main__":
    sys.exit(0 if _run() else 1)
