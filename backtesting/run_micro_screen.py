"""
run_micro_screen.py -- does the VALIDATED exit config (2.0x stop / 3R) work on the
instruments we never screened that HAVE tradeable micros on TradeDay?

exit_validation covered CL/NG/HO/RB/grains/YM/RTY/ZF. It never tested ES, NQ, HG,
SI, 6E, 6A, 6B -- all of which have micro contracts (MES, MNQ, MHG, SIL, M6E, M6A,
M6B). This runs the IDENTICAL a-priori walk (no tuning) with MICRO cost terms
($1.40 round-turn on 1/10 point value). ROBUST bar unchanged:
n>=40, folds+ >=66%, pooled totalR>0, pooled t>1.5.

NOTE: NQ was killed under the OLD tight-stop exit; this is the first look under the
validated wider exit. A pass here is a candidate for re-validation, not a green light.

Run:  python backtesting/run_micro_screen.py
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.databento_futures import load_futures
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import ROLL_BARS
from backtesting.run_exit_validation import _walk, _pf

# Full-size specs (Databento price scale) + the micro contract we would actually trade.
# pv = USD per 1.0 price move; micro_pv = the micro's USD per 1.0 move.
NEW_SPECS = {
    "ES":  dict(tick=0.25,    pv=50.0,     micro="MES", micro_pv=5.0,     spread_ticks=1, slip_ticks=1),
    "NQ":  dict(tick=0.25,    pv=20.0,     micro="MNQ", micro_pv=2.0,     spread_ticks=1, slip_ticks=1),
    "HG":  dict(tick=0.0005,  pv=25000.0,  micro="MHG", micro_pv=2500.0,  spread_ticks=1, slip_ticks=1),
    "SI":  dict(tick=0.005,   pv=5000.0,   micro="SIL", micro_pv=1000.0,  spread_ticks=1, slip_ticks=1),
    "6E":  dict(tick=0.00005, pv=125000.0, micro="M6E", micro_pv=12500.0, spread_ticks=1, slip_ticks=1),
    "6A":  dict(tick=0.0001,  pv=100000.0, micro="M6A", micro_pv=10000.0, spread_ticks=1, slip_ticks=1),
    "6B":  dict(tick=0.0001,  pv=62500.0,  micro="M6B", micro_pv=6250.0,  spread_ticks=1, slip_ticks=1),
}
MICRO_COMM = 1.40


def main():
    roots = sys.argv[1:] or list(NEW_SPECS.keys())
    print("=" * 104)
    print("  MICRO-EXPANSION SCREEN: validated exit (2.0x stop / 3R), micro costs, 5-fold walk-forward")
    print("=" * 104)
    survivors = []
    for root in roots:
        sp = NEW_SPECS[root]
        data = load_futures(root)
        if data is None:
            print("  %-4s : no data" % root); continue
        df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
        df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
        df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
        # cost in price units for the MICRO: spread+slip ticks + commission over micro pv
        cost_price = (sp["spread_ticks"] + sp["slip_ticks"]) * sp["tick"] + MICRO_COMM / sp["micro_pv"]
        r = _walk(df, cost_price)
        if not r.get("ok"):
            print("  %-4s (%s): too few setups (%d)" % (root, sp["micro"], r["n"])); continue
        robust = (r["n"] >= 40 and r["total"] > 0 and r["t"] > 1.5
                  and r["fold_pos"] >= max(3, int(0.66 * r["nf"])))
        print("  %-4s (%s): n=%-4d WR=%4.1f%% | WF pooled[PF=%-4s exp=%+.2fR t=%+.2f folds+=%d/%d] -> %s"
              % (root, sp["micro"], r["n"], r["wr"], _pf(r["pf"]), r["exp"], r["t"],
                 r["fold_pos"], r["nf"], "ROBUST" if robust else "reject"))
        if robust:
            survivors.append((root, sp["micro"], r))
    print("\n  ROBUST micro candidates (need formal re-validation before live):")
    for root, mic, r in sorted(survivors, key=lambda x: -x[2]["t"]):
        print("    %-4s (%s) t=%+.2f PF=%s exp=%+.2fR n=%d" % (root, mic, r["t"], _pf(r["pf"]), r["exp"], r["n"]))
    if not survivors:
        print("    (none)")
    print("=" * 104)


if __name__ == "__main__":
    main()
