"""
NinjaKing Backtest Runner
Usage:
  python run_backtest.py --quick      (last 30 days)
  python run_backtest.py --full       (all available data)
  python run_backtest.py --optimize   (test confluence thresholds 85-95)
  python run_backtest.py --csv FILE   (use exported CSV instead of SQLite)
"""

import argparse
import os
import sys
import logging
from datetime import datetime, timedelta

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] -- %(message)s",
)
log = logging.getLogger("ninjakng.run_backtest")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)


def run_quick(csv_path=None):
    """30-day backtest on most recent data."""
    end   = datetime.now()
    start = end - timedelta(days=30)
    _run(start, end, csv_path=csv_path, label="Quick (30d)")


def run_full(csv_path=None):
    """Backtest on all available candle data."""
    from config import DB_PATH
    from data.nt8_reader import get_candles
    import pandas as pd

    print("  Determining available data range...")
    df = get_candles("M5", 50000)
    if df.empty:
        print("  No candle data in SQLite -- cannot run backtest.")
        print("  Hint: attach NT8, let NinjaKingBridge write some candles first.")
        return

    start = df["time"].min()
    end   = df["time"].max()
    _run(start, end, csv_path=csv_path, label="Full")


def run_optimize(csv_path=None):
    """Test different confluence thresholds to find optimum."""
    from config import DB_PATH
    from data.nt8_reader import get_candles

    print("  Optimization run -- testing thresholds 85 to 95...")
    print("  " + "=" * 50)

    end   = datetime.now()
    start = end - timedelta(days=60)

    results = []
    for threshold in range(85, 96):
        from backtesting.backtest_engine import NinjaKingBacktester
        bt = NinjaKingBacktester(
            start_date=start,
            end_date=end,
            starting_balance=50000,
            min_confluence=threshold,
            csv_path=csv_path,
        )
        try:
            bt.load_data()
            bt.run()
            from monitoring.performance import compute_summary
            s = compute_summary(bt.trades)
            results.append({
                "threshold": threshold,
                "trades":    s["total_trades"],
                "win_rate":  s["win_rate_pct"],
                "pf":        s["profit_factor"],
                "total_r":   s["total_r"],
            })
        except Exception as e:
            results.append({
                "threshold": threshold,
                "trades": 0, "win_rate": 0, "pf": 0, "total_r": 0,
            })

    print("")
    print("  THRESHOLD OPTIMIZATION RESULTS:")
    print("  %-12s %-10s %-12s %-14s %-10s" % (
        "Threshold", "Trades", "Win Rate", "Profit Factor", "Total R"))
    print("  " + "-" * 60)
    for r in results:
        print("  %-12d %-10d %-12s %-14s %-10s" % (
            r["threshold"],
            r["trades"],
            "%.1f%%" % r["win_rate"],
            "%.2f" % r["pf"],
            "%+.2fR" % r["total_r"],
        ))
    print("")


def _run(start, end, csv_path=None, label=""):
    """Run a single backtest and print the report."""
    from backtesting.backtest_engine import NinjaKingBacktester

    print("")
    print("  NinjaKing Backtest -- %s" % label)
    print("  Period: %s to %s" % (
        start.strftime("%Y-%m-%d") if hasattr(start, "strftime") else str(start)[:10],
        end.strftime("%Y-%m-%d")   if hasattr(end, "strftime") else str(end)[:10],
    ))
    print("  " + "-" * 50)

    try:
        bt = NinjaKingBacktester(
            start_date=start,
            end_date=end,
            starting_balance=50000,
            min_confluence=90,
            csv_path=csv_path,
        )
        bt.load_data()
        bt.run()
        bt.generate_report()
    except Exception as e:
        print("  Backtest failed: %s" % str(e))
        import traceback
        traceback.print_exc()


def main():
    parser = argparse.ArgumentParser(description="NinjaKing Backtest Runner")
    parser.add_argument("--quick",    action="store_true", help="Run 30-day backtest")
    parser.add_argument("--full",     action="store_true", help="Run on all available data")
    parser.add_argument("--optimize", action="store_true", help="Optimize confluence threshold")
    parser.add_argument("--csv",      type=str,            help="Path to M5 CSV file")
    args = parser.parse_args()

    csv = args.csv if args.csv else None

    if args.optimize:
        run_optimize(csv)
    elif args.full:
        run_full(csv)
    else:
        run_quick(csv)


if __name__ == "__main__":
    main()
