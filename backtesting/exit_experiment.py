"""
Exit / R-target experiment.

Question 1 (the win-rate myth): does taking profit sooner (lower R target) --
which RAISES win rate -- actually improve expectancy? Or do you just trade a
better-looking win rate for the same/worse edge?

Question 2 (the real lever): among fixed R targets and a breakeven-at-1R variant,
which gives the best PROFIT FACTOR / expectancy on our own data?

Uses the same ATR-normalized sweep scanner + cost model as run_multi_instrument
(so results are apples-to-apples with the screen). Scans each symbol ONCE, then
re-simulates the same signals at each exit rule. IS+OOS combined for sample size.

Run:  python backtesting/exit_experiment.py [SYMBOL ...]   (default MNQ MCL)
"""

import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.strategy_research import (
    precompute_indicators, RISK_PCT, STARTING_BALANCE,
)
from backtesting.run_multi_instrument import (
    load_symbol, scan_sweep_atr, INSTRUMENT_SPECS,
    SLIP_ATR_FRAC, SPREAD_ATR_FRAC, ROLL_BARS,
)

R_TARGETS = [1.0, 1.5, 2.0, 2.5, 3.0]


def _sim(df, i, sig, spec, atr, r_target, be_at_1r=False, max_bars=60):
    """Simulate one signal at a given R target. If be_at_1r, move stop to
    entry once +1R is reached (reduces losers to ~breakeven)."""
    d   = sig["direction"]
    pv  = spec["point_value"]
    spread = SPREAD_ATR_FRAC * atr
    slip   = SLIP_ATR_FRAC * atr

    fill = sig["entry_px"] + (spread + slip) if d == "LONG" else sig["entry_px"] - (spread + slip)
    stop = sig["stop_px"]
    risk = abs(fill - stop)
    if risk <= 0:
        return None
    contracts = min(5, int(max(0, (STARTING_BALANCE * RISK_PCT) // (risk * pv))))
    if contracts < 1:
        return None

    tp = fill + risk * r_target if d == "LONG" else fill - risk * r_target
    cur_stop = stop
    moved = False

    exit_px, reason = cur_stop, "STOP"
    end = min(len(df), i + 1 + max_bars)
    for j in range(i + 1, end):
        bh, bl = float(df.iloc[j]["high"]), float(df.iloc[j]["low"])
        if be_at_1r and not moved:
            if (d == "LONG" and bh >= fill + risk) or (d == "SHORT" and bl <= fill - risk):
                cur_stop = fill; moved = True
        if d == "LONG":
            if bl <= cur_stop: exit_px, reason = cur_stop, ("BE" if moved else "STOP"); break
            if bh >= tp:       exit_px, reason = tp, "TP"; break
        else:
            if bh >= cur_stop: exit_px, reason = cur_stop, ("BE" if moved else "STOP"); break
            if bl <= tp:       exit_px, reason = tp, "TP"; break
    else:
        exit_px = float(df.iloc[min(end - 1, len(df) - 1)]["close"]); reason = "FLAT"

    gross = (exit_px - fill - spread) * contracts * pv if d == "LONG" \
            else (fill - exit_px - spread) * contracts * pv
    net = gross - contracts * spec["commission_rt"]
    return {"pnl": net, "r": net / (risk * contracts * pv), "reason": reason}


def _stats(trades):
    if not trades:
        return "no trades"
    wins = [t for t in trades if t["pnl"] > 0]
    gp = sum(t["pnl"] for t in wins)
    gl = -sum(t["pnl"] for t in trades if t["pnl"] <= 0)
    pf = (gp / gl) if gl > 0 else float("inf")
    wr = 100.0 * len(wins) / len(trades)
    avg_r = sum(t["r"] for t in trades) / len(trades)
    total = sum(t["pnl"] for t in trades)
    pf_s = "inf" if pf == float("inf") else "%.2f" % pf
    return "WR=%4.1f%%  PF=%-4s  expectancy=%+.3fR  $%+-8.0f  (n=%d)" % (
        wr, pf_s, avg_r, total, len(trades))


def run(symbol):
    spec = INSTRUMENT_SPECS.get(symbol)
    data = load_symbol(symbol)
    if not spec or not data:
        print("  %s: no spec/data" % symbol); return
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"])
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()

    # Scan signals once (with the same 1h cooldown as the screen).
    sigs, last_i = [], -999
    atrs = df["atr14"].values
    for i in range(200, len(df)):
        if i - last_i < 12:
            continue
        s = scan_sweep_atr(df, i)
        if s:
            sigs.append((i, s, float(atrs[i]))); last_i = i

    print("\n=== %s === (%d signals, %s -> %s)" % (
        symbol, len(sigs), data["span"][0], data["span"][1]))
    print("  Fixed R targets (raising WR by taking profit sooner):")
    for rt in R_TARGETS:
        trades = [t for (i, s, a) in sigs if (t := _sim(df, i, s, spec, a, rt))]
        print("    TP=%.1fR  %s" % (rt, _stats(trades)))
    print("  Breakeven-at-1R variants (cut losers to ~BE, then run to target):")
    for rt in (2.0, 3.0):
        trades = [t for (i, s, a) in sigs if (t := _sim(df, i, s, spec, a, rt, be_at_1r=True))]
        print("    TP=%.1fR +BE@1R  %s" % (rt, _stats(trades)))


def main():
    for s in (sys.argv[1:] or ["MNQ", "MCL"]):
        try:
            run(s)
        except Exception as e:
            print("  %s: ERROR %s" % (s, e))


if __name__ == "__main__":
    main()
