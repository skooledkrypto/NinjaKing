"""
NinjaKing Backtest Runner
Usage:
  python run_backtest.py --quick      (last 30 days, live bridge data)
  python run_backtest.py --full       (all live bridge data)
  python run_backtest.py --nt8        (NT8 exported .txt files in backtesting/)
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


def run_nt8():
    """
    Load NT8-exported MNQ .txt files from backtesting/ and run a full backtest.
    Runs at threshold 90 first; if < 50 trades, re-runs at 88 and compares.
    """
    from backtesting.backtest_engine import NinjaKingBacktester, load_nt8_export
    from monitoring.performance import compute_summary

    folder = os.path.join(PROJECT_ROOT, "backtesting")

    print("")
    print("  NinjaKing Backtest -- NT8 Export Files")
    print("  " + "=" * 50)

    try:
        data = load_nt8_export(folder)
    except Exception as e:
        print("  Failed to load NT8 files: %s" % e)
        return

    df_m5 = data["df_m5"]
    df_h1 = data["df_h1"]
    df_h4 = data["df_h4"]

    print("")
    print("  Data summary:")
    print("    M5: %6d bars | %s to %s" % (
        len(df_m5),
        str(df_m5["time"].iloc[0])[:10],
        str(df_m5["time"].iloc[-1])[:10],
    ))
    print("    H1: %6d bars | %s to %s" % (
        len(df_h1),
        str(df_h1["time"].iloc[0])[:10],
        str(df_h1["time"].iloc[-1])[:10],
    ))
    print("    H4: %6d bars | %s to %s" % (
        len(df_h4),
        str(df_h4["time"].iloc[0])[:10],
        str(df_h4["time"].iloc[-1])[:10],
    ))
    print("")

    # ------------------------------------------------------------------
    # Run at threshold = 90
    # ------------------------------------------------------------------
    print("  --- Running at confluence threshold = 90 ---")
    bt90 = _run_with_data(df_m5, df_h1, df_h4, threshold=90)

    s90 = compute_summary(bt90.trades)
    n_trades_90 = len(bt90.trades)

    # ------------------------------------------------------------------
    # Re-run at 88 if under 50 trades OR win rate below 75% target
    # ------------------------------------------------------------------
    run_88 = n_trades_90 < 50 or s90["win_rate_pct"] < 75
    if run_88:
        reason = ("under 50 trades (%d)" % n_trades_90
                  if n_trades_90 < 50
                  else "win rate %.1f%% below 75%% target" % s90["win_rate_pct"])
        print("")
        print("  %s -- re-running at threshold 88 for comparison..." % reason)
        print("  --- Running at confluence threshold = 88 ---")
        bt88 = _run_with_data(df_m5, df_h1, df_h4, threshold=88)
        s88  = compute_summary(bt88.trades)

        print("")
        print("  THRESHOLD COMPARISON:")
        print("  %-14s %-10s %-12s %-14s %-10s" % (
            "Threshold", "Trades", "Win Rate", "Profit Factor", "Total R"))
        print("  " + "-" * 60)
        for label, s in [("90 (default)", s90), ("88 (relaxed)", s88)]:
            pf_val = s["profit_factor"]
            pf_str = "N/A" if pf_val >= 9999 else "%.2f" % pf_val
            print("  %-14s %-10d %-12s %-14s %-10s" % (
                label, s["total_trades"],
                "%.1f%%" % s["win_rate_pct"],
                pf_str,
                "%+.2fR" % s["total_r"],
            ))
        print("")


def _run_with_data(df_m5, df_h1, df_h4, threshold=90):
    """
    Instantiate a backtester with pre-loaded DataFrames and run it.
    MFFU profit-target stop is disabled so the full dataset is scanned.
    Returns the NinjaKingBacktester instance after run + report.
    """
    from backtesting.backtest_engine import NinjaKingBacktester

    start = df_m5["time"].min()
    end   = df_m5["time"].max()

    bt = NinjaKingBacktester(
        start_date=start,
        end_date=end,
        starting_balance=50000,
        min_confluence=threshold,
        disable_mffu=True,   # don't stop at $3k target -- full dataset run
    )

    # Inject pre-loaded data -- bypasses load_data() / _filter_date_range()
    import pandas as pd
    bt.df_m5 = df_m5.copy()
    bt.df_h1 = df_h1.copy()
    bt.df_h4 = df_h4.copy()
    bt.start_date = pd.to_datetime(start)
    bt.end_date   = pd.to_datetime(end)

    try:
        bt.run()
        bt.generate_report()
        bt.generate_split_report()
    except Exception as e:
        print("  Backtest failed: %s" % str(e))
        import traceback
        traceback.print_exc()

    return bt


def run_quick(csv_path=None):
    """30-day backtest on most recent live bridge data."""
    end   = datetime.now()
    start = end - timedelta(days=30)
    _run(start, end, csv_path=csv_path, label="Quick (30d)")


def run_full(csv_path=None):
    """Backtest on all available live bridge candle data."""
    from data.nt8_reader import get_candles
    import pandas as pd

    print("  Determining available data range...")
    df = get_candles("M5", 50000)
    if df.empty:
        print("  No candle data -- cannot run backtest.")
        print("  Hint: attach NT8, let NinjaKingBridge write candles first.")
        return

    start = df["time"].min()
    end   = df["time"].max()
    _run(start, end, csv_path=csv_path, label="Full")


def run_optimize(csv_path=None):
    """Test different confluence thresholds to find optimum."""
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
    """Run a single backtest on live bridge data and print the report."""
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
        bt.generate_split_report()
    except Exception as e:
        print("  Backtest failed: %s" % str(e))
        import traceback
        traceback.print_exc()


def run_nt8_optimize():
    """
    OPT 2: test confluence thresholds 85, 88, 90, 92 on full NT8 dataset.
    Shows trades/month, WR, PF, total profit for each threshold.
    """
    from backtesting.backtest_engine import NinjaKingBacktester, load_nt8_export
    from monitoring.performance import compute_summary

    folder = os.path.join(PROJECT_ROOT, "backtesting")

    print("")
    print("  NinjaKing -- NT8 Threshold Optimization")
    print("  " + "=" * 50)

    try:
        data = load_nt8_export(folder)
    except Exception as e:
        print("  Failed to load NT8 files: %s" % e)
        return

    df_m5 = data["df_m5"]
    df_h1 = data["df_h1"]
    df_h4 = data["df_h4"]

    import pandas as pd
    start = df_m5["time"].min()
    end   = df_m5["time"].max()
    months = max(1, (pd.to_datetime(end) - pd.to_datetime(start)).days / 30.44)

    results = []
    for threshold in [85, 88, 90, 92]:
        print("")
        print("  --- Threshold %d ---" % threshold)
        try:
            bt = NinjaKingBacktester(
                start_date=start, end_date=end,
                starting_balance=50000, min_confluence=threshold,
                disable_mffu=True,
            )
            bt.df_m5 = df_m5.copy()
            bt.df_h1 = df_h1.copy()
            bt.df_h4 = df_h4.copy()
            bt.start_date = pd.to_datetime(start)
            bt.end_date   = pd.to_datetime(end)
            bt.run()
            bt.generate_report()
            s = compute_summary(bt.trades)
            pf_val = s["profit_factor"]
            results.append({
                "threshold":    threshold,
                "trades":       s["total_trades"],
                "trades_month": s["total_trades"] / months,
                "win_rate":     s["win_rate_pct"],
                "pf":           pf_val,
                "total_pnl":    s["total_pnl_dollars"],
                "monthly_pnl":  s["total_pnl_dollars"] / months,
            })
        except Exception as e:
            print("  Threshold %d failed: %s" % (threshold, e))
            import traceback; traceback.print_exc()
            results.append({
                "threshold": threshold, "trades": 0, "trades_month": 0,
                "win_rate": 0, "pf": 0, "total_pnl": 0, "monthly_pnl": 0,
            })

    print("")
    print("  THRESHOLD OPTIMIZATION RESULTS (%.1f months):" % months)
    print("  %-12s %-10s %-12s %-12s %-14s %-12s %-12s" % (
        "Threshold", "Trades", "Trades/Mo", "Win Rate", "Profit Factor",
        "Total $", "Monthly $"))
    print("  " + "-" * 84)
    for r in results:
        pf_str = "N/A" if r["pf"] >= 9999 else "%.2f" % r["pf"]
        print("  %-12d %-10d %-12.1f %-12s %-14s $%-11.0f $%-11.0f" % (
            r["threshold"], r["trades"], r["trades_month"],
            "%.1f%%" % r["win_rate"], pf_str, r["total_pnl"], r["monthly_pnl"]))
    print("")


def main():
    parser = argparse.ArgumentParser(description="NinjaKing Backtest Runner")
    parser.add_argument("--quick",        action="store_true", help="Run 30-day backtest on live data")
    parser.add_argument("--full",         action="store_true", help="Run on all live bridge data")
    parser.add_argument("--nt8",          action="store_true", help="Run on NT8 exported .txt files in backtesting/")
    parser.add_argument("--nt8-optimize", action="store_true", help="Test thresholds 85/88/90/92 on NT8 data")
    parser.add_argument("--optimize",     action="store_true", help="Optimize confluence threshold")
    parser.add_argument("--csv",          type=str,            help="Path to M5 CSV file")
    args = parser.parse_args()

    csv = args.csv if args.csv else None

    if getattr(args, "nt8_optimize", False):
        run_nt8_optimize()
    elif args.nt8:
        run_nt8()
    elif args.optimize:
        run_optimize(csv)
    elif args.full:
        run_full(csv)
    else:
        run_quick(csv)


if __name__ == "__main__":
    main()
