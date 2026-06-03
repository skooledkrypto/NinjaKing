"""
NinjaKing Daily Report
Run: python report.py  (or  python monitoring/report.py)
Shows session summary, MFFU compliance, performance, and evaluation progress.
"""

import os
import sys
import logging
from datetime import datetime

import pytz

log     = logging.getLogger("ninjakng.report")
EASTERN = pytz.timezone("America/New_York")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)


def print_report():
    from config import DB_PATH, MFFU_PROFIT_TARGET, MFFU_DAILY_LOSS_HARD_STOP

    now_et = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S %Z")

    print("")
    print("  N I N J A K I N G  -- Daily Report")
    print("  Generated: %s" % now_et)
    print("  " + "=" * 50)

    # ------------------------------------------------------------------
    # MFFU COMPLIANCE STATUS
    # ------------------------------------------------------------------
    print("")
    print("  TRADEDAY COMPLIANCE")
    print("  -------------------")
    try:
        from execution.mffu_compliance import MFFUCompliance
        compliance = MFFUCompliance(db_path=DB_PATH)
        compliance.print_status()
    except Exception as e:
        print("  Error loading compliance: %s" % str(e))

    # ------------------------------------------------------------------
    # SESSION STATUS
    # ------------------------------------------------------------------
    print("")
    print("  SESSION STATUS")
    print("  --------------")
    try:
        from data.session_filter import get_session_info
        info = get_session_info()
        print("  Time:      %s" % info.get("time_et", "?"))
        print("  Zone:      %s" % info.get("session", "?"))
        print("  Active:    %s" % ("YES" if info.get("active") else "NO"))
        print("  Threshold: %d" % info.get("threshold", 90))
    except Exception as e:
        print("  Error: %s" % str(e))

    # ------------------------------------------------------------------
    # PERFORMANCE ANALYTICS
    # ------------------------------------------------------------------
    print("")
    print("  PERFORMANCE")
    print("  -----------")
    try:
        from monitoring.performance import compute_full_analytics

        analytics = compute_full_analytics(DB_PATH)

        today   = analytics["today"]
        all_t   = analytics["all_time"]
        sess_bk = analytics["session_breakdown"]
        pat_bk  = analytics["pattern_breakdown"]
        reg_bk  = analytics["regime_breakdown"]

        print("")
        print("  TODAY:")
        print("    Trades: %d | Wins: %d | Losses: %d" % (
            today["total_trades"], today["wins"], today["losses"]))
        if today["total_trades"] > 0:
            print("    Win Rate: %.1f%% | Total R: %+.2fR | P&L: $%.2f" % (
                today["win_rate_pct"], today["total_r"], today["total_pnl_dollars"]))
        else:
            print("    No trades today.")

        print("")
        print("  ALL TIME:")
        print("    Trades: %d | Wins: %d | Losses: %d | BEs: %d" % (
            all_t["total_trades"], all_t["wins"], all_t["losses"], all_t["breakevens"]))
        if all_t["total_trades"] > 0:
            print("    Win Rate: %.1f%% | Total R: %+.2fR | P&L: $%.2f" % (
                all_t["win_rate_pct"], all_t["total_r"], all_t["total_pnl_dollars"]))
            print("    Profit Factor: %.2f | Max Consec Losses: %d" % (
                all_t["profit_factor"], all_t["max_consecutive_losses"]))

        if sess_bk:
            print("")
            print("  BY SESSION:")
            for sess, data in sess_bk.items():
                print("    %-12s %d trades  %.1f%% WR  %+.2fR" % (
                    sess, data["trades"], data["win_rate"], data["total_r"]))

        if pat_bk:
            print("")
            print("  BY PATTERN:")
            for pat, data in pat_bk.items():
                print("    %-20s %d trades  %.1f%% WR  %+.2fR" % (
                    pat, data["trades"], data["win_rate"], data["total_r"]))

        if reg_bk:
            print("")
            print("  BY MARKET REGIME:")
            for reg, data in reg_bk.items():
                print("    %-12s %d trades  %.1f%% WR" % (
                    reg, data["trades"], data["win_rate"]))

        # Today's trade list
        today_trades = analytics["today_trades"]
        if today_trades:
            print("")
            print("  TODAY'S TRADES:")
            for t in today_trades:
                print("    [%s] %s  %+.2fR  $%+.2f  [%s]  %s" % (
                    t.get("direction", "?"),
                    t.get("exit_reason", "?"),
                    t.get("pnl_r") or 0,
                    t.get("pnl_dollars") or 0,
                    t.get("grade", "?"),
                    t.get("entry_time", "")[:16],
                ))

    except Exception as e:
        print("  Performance error: %s" % str(e))

    print("")
    print("  " + "=" * 50)
    print("")


if __name__ == "__main__":
    print_report()
