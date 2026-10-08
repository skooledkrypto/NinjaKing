"""
run_freq_grid.py -- can we BUY trade frequency without killing the sweep edge?

Small, pre-declared 2x2 grid on the two entry gates (this is exploratory -- any
winner must be re-validated on fresh OOS data before going live):
    WICK_MULT: 0.10 (baseline) vs 0.05  -- how far the wick must clear the level
    DISP_MULT: 0.35 (baseline) vs 0.25  -- required rejection displacement

Everything else pinned to the validated config (2.0x stop, 3R target, cooldown 12,
real micro costs, same 5-fold walk-forward + ROBUST bar). Run on the three
currently-strongest roots: CL, YM, RTY.

Run:  python backtesting/run_freq_grid.py
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.databento_futures import load_futures
from backtesting.strategy_research import precompute_indicators
import backtesting.run_multi_instrument as rmi
from backtesting.run_exit_validation import _walk, _pf
from backtesting.run_cost_realism_screen import SPECS

MICRO_PV = {"CL": 100.0, "YM": 0.50, "RTY": 5.0}
MICRO_COMM = 1.40
GRID = [(0.10, 0.35), (0.10, 0.25), (0.05, 0.35), (0.05, 0.25)]


def main():
    roots = sys.argv[1:] or ["CL", "YM", "RTY"]
    print("=" * 104)
    print("  FREQUENCY GRID: WICK_MULT x DISP_MULT on the validated exit (2.0x/3R), micro costs, 5-fold WF")
    print("  baseline = (0.10, 0.35). EXPLORATORY -- winners need fresh-OOS re-validation.")
    print("=" * 104)
    for root in roots:
        sp = SPECS[root]
        data = load_futures(root)
        if data is None:
            print("  %-4s : no data" % root); continue
        df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
        df["roll_hi"] = df["high"].shift(1).rolling(rmi.ROLL_BARS, min_periods=rmi.ROLL_BARS // 2).max()
        df["roll_lo"] = df["low"].shift(1).rolling(rmi.ROLL_BARS,  min_periods=rmi.ROLL_BARS // 2).min()
        cost_price = (sp["spread_ticks"] + sp["slip_ticks"]) * sp["tick"] + MICRO_COMM / MICRO_PV[root]
        span_mo = (df.index[-1] - df.index[200]).days / 30.44 if hasattr(df.index[0], "day") else \
                  (df["time"].iloc[-1] - df["time"].iloc[200]).days / 30.44
        print("\n  %s (%.0f months):" % (root, span_mo))
        print("    %-22s %6s %7s %6s %8s %8s %10s" % ("wick/disp", "n", "n/mo", "WR%", "exp R", "t", "folds+"))
        for wick, disp in GRID:
            rmi.WICK_MULT, rmi.DISP_MULT = wick, disp
            r = _walk(df, cost_price)
            if not r.get("ok"):
                print("    (%.2f, %.2f): too few setups (%d)" % (wick, disp, r["n"])); continue
            tag = " <- baseline" if (wick, disp) == (0.10, 0.35) else ""
            print("    (%.2f, %.2f)           %-6d %-7.1f %-6.1f %+7.2f %+7.2f %6d/%d%s"
                  % (wick, disp, r["n"], r["n"] / span_mo, r["wr"], r["exp"], r["t"],
                     r["fold_pos"], r["nf"], tag))
        rmi.WICK_MULT, rmi.DISP_MULT = 0.10, 0.35  # restore
    print("\nDone.")


if __name__ == "__main__":
    main()
