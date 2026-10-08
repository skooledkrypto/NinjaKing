"""
ORB on the CLEAN back-adjusted continuous MNQ series -- honest IS/OOS test.

- Data: back-adjusted continuous (stitch_continuous), pure MNQ, 364 ORB-eligible days.
  The ~220pt quarterly roll artifacts that contaminated the earlier naive-stitch test
  are removed.
- Rules (user spec, no tuning): first 15-min OR (09:30-09:45 ET), enter first clean
  CLOSE break, stop at range MIDPOINT, target 1.5x/2.0x range height, ONE trade/day.
- Costs: $1.40 RT + 0.25 spread/side + slippage. Headlined at 5.7pt (the user's real
  measured avg entry slippage), with 1.5pt shown for reference.
- Split: first 2/3 IN-SAMPLE, last 1/3 OUT-OF-SAMPLE.

Run:  python -m backtesting.run_orb_clean
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.stitch_continuous import inventory, build_continuous
from backtesting.backtest_engine import _resample_nt8
from backtesting.strategy_research import (
    precompute_indicators, run_candidate, compute_stats, period_months)
from backtesting.run_orb_poc import make_orb2
from backtesting.run_trend_candidates import avg_per_trade

REALISTIC_SLIP = 5.7   # user's measured avg entry slippage (pts)
REF_SLIP = 1.5         # engine default, for reference


def line(tag, s):
    return ("  %-4s n=%-4d %.1f/mo  WR%5.1f%%  PF%5.2f  avg$%+7.2f  avgR%+5.2f  maxDD$%6.0f  tot$%+8.0f"
            % (tag, s["n_trades"], s["trades_per_month"], s["win_rate"], s["pf"],
               avg_per_trade(s), s["avg_r"], s["max_dd"], s["total_pnl"]))


def main():
    print("Building clean back-adjusted continuous series...")
    rows = inventory()
    cont, rolls, offset = build_continuous(rows)
    m5 = _resample_nt8(cont, "5min")
    h1 = _resample_nt8(cont, "1h")
    h4 = _resample_nt8(cont, "4h")
    df = precompute_indicators(m5, h1, h4)
    n = len(df)
    split = int(n * 2.0 / 3.0)                       # first 2/3 IS, last 1/3 OOS
    is_mo = period_months(df, 200, split)
    oos_mo = period_months(df, split, n)
    print("  M5 bars %d | span %s -> %s" % (n, df.iloc[0]["time"], df.iloc[-1]["time"]))
    print("  IS  bars 200..%d  (%.1f mo, dev)" % (split, is_mo))
    print("  OOS bars %d..%d  (%.1f mo, validate)" % (split, n, oos_mo))
    print("  Costs: $1.40 RT + 0.25 spread/side + slippage. HEADLINE slippage = %.1fpt (real).\n"
          % REALISTIC_SLIP)

    configs = [
        ("ORB-15 tgt1.5x", 15, ("rng", 1.5)),
        ("ORB-15 tgt2.0x", 15, ("rng", 2.0)),
        ("ORB-30 tgt1.5x", 30, ("rng", 1.5)),
        ("ORB-30 tgt2.0x", 30, ("rng", 2.0)),
    ]

    results = {}
    for label, rmin, target in configs:
        print("=" * 100)
        print("%s   [realistic slippage %.1fpt]" % (label, REALISTIC_SLIP))
        is_tr = run_candidate(df, make_orb2(range_min=rmin, stop_mode="mid", target=target),
                              label, slip_pts=REALISTIC_SLIP, i_start=200, i_end=split)
        oos_tr = run_candidate(df, make_orb2(range_min=rmin, stop_mode="mid", target=target),
                               label, slip_pts=REALISTIC_SLIP, i_start=split, i_end=n)
        is_s = compute_stats(is_tr, is_mo)
        oos_s = compute_stats(oos_tr, oos_mo)
        print(line("IS", is_s))
        print(line("OOS", oos_s))
        # slippage sensitivity on OOS (ideal vs realistic)
        oos_ref = compute_stats(run_candidate(df, make_orb2(range_min=rmin, stop_mode="mid", target=target),
                                              label, slip_pts=REF_SLIP, i_start=split, i_end=n), oos_mo)
        print("  slip-sensitivity OOS avg$/trade:  ideal %.1fpt = %+.2f   |   realistic %.1fpt = %+.2f"
              % (REF_SLIP, avg_per_trade(oos_ref), REALISTIC_SLIP, avg_per_trade(oos_s)))
        results[label] = (is_s, oos_s)

    print("\n" + "=" * 100)
    print("VERDICT (realistic %.1fpt slippage, OUT-OF-SAMPLE is what counts)" % REALISTIC_SLIP)
    print("=" * 100)
    for label, (is_s, oos_s) in results.items():
        ie, oe = avg_per_trade(is_s), avg_per_trade(oos_s)
        if oos_s["n_trades"] < 25:
            v = "INCONCLUSIVE (OOS n<25)"
        elif oe > 0 and ie > 0:
            v = "REAL EDGE candidate (positive BOTH samples)"
        elif oe > 0 and ie <= 0:
            v = "NOT EDGE (OOS+ but IS- = regime luck)"
        else:
            v = "OVERFIT/FAIL (OOS <= 0)"
        print("  %-16s  IS avg$%+7.2f  OOS avg$%+7.2f  OOS PF %4.2f  ->  %s"
              % (label, ie, oe, oos_s["pf"], v))

    # 15 vs 30 head-to-head OOS (target 1.5x)
    a = results["ORB-15 tgt1.5x"][1]; b = results["ORB-30 tgt1.5x"][1]
    better = "15-min" if avg_per_trade(a) > avg_per_trade(b) else "30-min"
    print("\n  15-min vs 30-min OOS (tgt1.5x): 15=%+.2f/trade  30=%+.2f/trade  ->  %s better"
          % (avg_per_trade(a), avg_per_trade(b), better))


if __name__ == "__main__":
    main()
