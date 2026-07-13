"""
run_exit_sweep.py -- can BIGGER targets / WIDER stops make the sweep survive real costs?

The problem (cost-realism screen): a fixed ~$3.40 round-trip toll swamps a tight-stop
2R sweep whose average gross edge is only ~$2.40/trade. Connor's question: if we risk
more and aim for MUCH higher take-profits, does the profit per trade beat the toll?

Two levers, gridded here on real Databento data with REALISTIC costs:
  * stop_scale : widen the stop to N x the strategy's base risk (bigger $ risk/trade ->
                 the FIXED toll becomes a smaller fraction of R).
  * r_target   : take-profit at N x risk (let winners run: 2R .. 10R).

We report, per combo, on the SAME entries: trades, win%, avg net R, total net R, and
avg net $/trade (priced as MCL micro: point_value $100, cost 2 ticks + $1.40 commission).
A combo is interesting only if avg net $/trade is solidly positive AND big enough to be
worth the risk. Fixed-R exits only (harness has no trailing -- see memory backtest-exit-model).

Run:  python backtesting/run_exit_sweep.py [ROOT]   (default CL = crude, MCL's underlying)
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.databento_futures import load_futures
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import scan_sweep_atr, ROLL_BARS

# Price the trades as an MCL micro (what we'd actually trade on crude).
TICK, PV, COMM = 0.01, 100.0, 1.40
COST_PRICE = 2 * TICK + COMM / PV        # realistic round-trip toll, in price units
STOP_SCALES = [1.0, 1.5, 2.0, 3.0]
R_TARGETS   = [2.0, 3.0, 5.0, 8.0]
MAX_BARS_BASE = 60                        # bigger targets need more time -> scaled below


def _collect_base(df):
    """Every sweep entry with (i, direction, entry, base_risk)."""
    atrs = df["atr14"].values
    out, last_i = [], -999
    for i in range(200, len(df)):
        if i - last_i < 12:
            continue
        sig = scan_sweep_atr(df, i)
        if not sig or atrs[i] <= 0:
            continue
        entry = float(sig["entry_px"]); stop = float(sig["stop_px"])
        base_risk = abs(entry - stop)
        if base_risk <= 0:
            continue
        out.append((i, sig["direction"], entry, base_risk)); last_i = i
    return out


def _sim(df, i, d, entry, risk, r_target, max_bars):
    """Barrier sim with a scaled stop/target; realistic cost. Returns net R."""
    stop = entry - risk if d == "LONG" else entry + risk
    tp   = entry + r_target * risk if d == "LONG" else entry - r_target * risk
    exit_px = stop
    end = min(len(df), i + 1 + max_bars)
    for j in range(i + 1, end):
        bh, bl = float(df.iloc[j]["high"]), float(df.iloc[j]["low"])
        if d == "LONG":
            if bl <= stop: exit_px = stop; break
            if bh >= tp:   exit_px = tp; break
        else:
            if bh >= stop: exit_px = stop; break
            if bl <= tp:   exit_px = tp; break
    else:
        exit_px = float(df.iloc[min(end - 1, len(df) - 1)]["close"])
    gross = (exit_px - entry) if d == "LONG" else (entry - exit_px)
    net = gross - COST_PRICE
    return net / risk, net


def main():
    root = (sys.argv[1] if len(sys.argv) > 1 else "CL").upper()
    data = load_futures(root)
    if data is None:
        print("no data for %s" % root); return
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
    base = _collect_base(df)

    print("=" * 96)
    print("  EXIT SWEEP on %s -- can wider stops / bigger targets beat the $%.2f toll?" % (root, COST_PRICE * PV))
    print("  %d sweep entries. Priced as MCL micro (pv $%d). Realistic cost each trade." % (len(base), PV))
    print("  base risk = strategy's own stop; stop_scale multiplies it (more $ risk/trade).")
    print("=" * 96)
    print("  %-10s %-9s %6s %6s %8s %9s %11s" % ("stop_scale", "r_target", "n", "win%", "avgR", "totalR", "avg$/trade"))
    print("  " + "-" * 74)

    best = None
    for ss in STOP_SCALES:
        for rt in R_TARGETS:
            max_bars = int(MAX_BARS_BASE * max(1.0, rt / 2.0))   # bigger targets get more time
            rs, nets = [], []
            for (i, d, entry, br) in base:
                r, net = _sim(df, i, d, entry, br * ss, rt, max_bars)
                rs.append(r); nets.append(net * PV)
            rs = np.array(rs); nets = np.array(nets)
            win = 100.0 * (rs > 0).mean()
            avg_usd = float(nets.mean())
            row = (ss, rt, len(rs), win, float(rs.mean()), float(rs.sum()), avg_usd)
            flag = "  <== best $" if (best is None or avg_usd > best[-1]) else ""
            if best is None or avg_usd > best[-1]:
                best = row
            print("  %-10.1f %-9.1f %6d %5.1f%% %+8.2f %+9.1f %+10.2f%s"
                  % (ss, rt, len(rs), win, rs.mean(), rs.sum(), avg_usd, flag))
        print()

    print("  " + "-" * 74)
    ss, rt, n, win, avgr, totr, avgusd = best
    print("  BEST avg$/trade: stop_scale=%.1f r_target=%.1f -> $%.2f/trade (win %.1f%%, %+.2fR avg, %+.1fR total)"
          % (ss, rt, avgusd, win, avgr, totr))
    if avgusd <= 1.0:
        print("  VERDICT: no exit variant makes the sweep meaningfully profitable after costs.")
        print("           The entry edge is too small to overcome the toll -> strategy exploration.")
    else:
        print("  VERDICT: an exit variant clears the toll -- worth re-validating this config out-of-sample.")
    print("=" * 96)


if __name__ == "__main__":
    main()
