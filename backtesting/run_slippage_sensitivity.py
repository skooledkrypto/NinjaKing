"""
Slippage sensitivity sweep for the NinjaKing sweep strategy.

Runs the backtest at 0, 1, 1.5, 2, and 3 pt base latency slippage and
prints a WR / PF / total-$ / avg-slip-per-trade curve.

Uses NT8-exported .txt files from the backtesting/ folder (same as --nt8 mode).
Regime multiplier is active: actual per-trade slip = base * min(bar_range/ATR, 2.0).
"""

import sys
import os
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.backtest_engine import NinjaKingBacktester, load_nt8_export

SLIP_LEVELS = [0.0, 1.0, 1.5, 2.0, 3.0]


def run_one(df_m5, df_h1, df_h4, slip):
    start = df_m5["time"].min()
    end   = df_m5["time"].max()

    bt = NinjaKingBacktester(
        start_date=start,
        end_date=end,
        starting_balance=50000,
        min_confluence=90,
        include_ema_bounce=False,
        disable_mffu=True,   # don't stop at $3k — full dataset run
        slippage_pts=slip,
    )

    # Inject pre-loaded data (same pattern as _run_with_data in run_backtest.py)
    bt.df_m5      = df_m5.copy()
    bt.df_h1      = df_h1.copy()
    bt.df_h4      = df_h4.copy()
    bt.start_date = pd.to_datetime(start)
    bt.end_date   = pd.to_datetime(end)

    trades = bt.run()
    return trades


def summarize(slip, trades):
    if not trades:
        return (slip, 0, 0.0, 0.0, 0.0, 0.0)

    wins   = [t for t in trades if t["pnl_dollars"] > 0]
    losses = [t for t in trades if t["pnl_dollars"] <= 0]
    total  = len(trades)
    wr     = len(wins) / total * 100

    gross_win  = sum(t["pnl_dollars"] for t in wins)
    gross_loss = abs(sum(t["pnl_dollars"] for t in losses))
    pf         = gross_win / gross_loss if gross_loss > 0 else float("inf")
    total_pnl  = sum(t["pnl_dollars"] for t in trades)
    avg_slip   = sum(t.get("slippage_pts", 0.0) for t in trades) / total

    return (slip, total, wr, pf, total_pnl, avg_slip)


def main():
    folder = os.path.dirname(os.path.abspath(__file__))

    print("\nLoading NT8 export data from %s ..." % folder)
    try:
        data = load_nt8_export(folder)
    except Exception as e:
        print("  Failed to load NT8 files: %s" % e)
        print("  Make sure NT8-exported MNQ .txt files are in backtesting/")
        return

    df_m5 = data["df_m5"]
    df_h1 = data["df_h1"]
    df_h4 = data["df_h4"]

    print("  M5: %d bars  |  %s to %s" % (
        len(df_m5),
        str(df_m5["time"].iloc[0])[:10],
        str(df_m5["time"].iloc[-1])[:10],
    ))

    print("\nSlippage Sensitivity — Sweep-Only Backtest")
    print("Period: %s to %s" % (
        str(df_m5["time"].iloc[0])[:10],
        str(df_m5["time"].iloc[-1])[:10],
    ))
    print("Regime multiplier: min(bar_range / ATR_M5, 2.0) — fast bars get up to 2x base\n")

    rows = []
    for slip in SLIP_LEVELS:
        print("Running slippage_pts = %.1f ..." % slip)
        trades = run_one(df_m5, df_h1, df_h4, slip)
        row = summarize(slip, trades)
        rows.append(row)

    # Header
    header = "%-8s  %-7s  %-7s  %-7s  %-12s  %-10s" % (
        "Base(pt)", "Trades", "WR%", "PF", "Total $", "Avg slip"
    )
    sep = "-" * len(header)
    print()
    print(header)
    print(sep)
    for (slip, n, wr, pf, pnl, avg_slip) in rows:
        pf_str = "%.2f" % pf if pf != float("inf") else "INF"
        print("%-8.1f  %-7d  %-7.1f  %-7s  %-12.2f  %-10.3f" % (
            slip, n, wr, pf_str, pnl, avg_slip
        ))
    print(sep)

    # Delta vs 0pt baseline
    base_row = rows[0]
    if base_row[1] > 0:
        print("\nDelta vs 0pt baseline:")
        print("%-8s  %-9s  %-9s  %-12s" % ("Base(pt)", "WR delta", "PF delta", "$ delta"))
        for (slip, n, wr, pf, pnl, avg_slip) in rows[1:]:
            wr_d  = wr  - base_row[2]
            pf_d  = pf  - base_row[3]
            pnl_d = pnl - base_row[4]
            pf_str = "%.2f" % pf_d
            print("%-8.1f  %-+9.1f  %-+9s  %-+12.2f" % (slip, wr_d, pf_str, pnl_d))

    print()
    print("NOTE: No real fill data to calibrate against.")
    print("  1.5pt base is a conservative mid-range estimate for M5 file-bridge path.")
    print("  Collect intended vs actual fill_price from order_signals to refine.")


if __name__ == "__main__":
    main()
