"""
run_strategy_search.py -- TRACK B: hunt for a strategy with higher frequency/expectancy
than the sweep, held to the SAME bar the sweep had to clear.

The sweep is a validated but modest edge (~$13-31/trade, ~40% WR). Track B asks: is there
a DIFFERENT entry signal that does better -- more trades, bigger expectancy, or uncorrelated
frequency we can stack? Every candidate is judged identically: wider-stop(2x)/3R exit,
REALISTIC per-instrument costs, 5-fold walk-forward. No cost-artifact mirages.

Strategy families (deliberately different in character):
  * SWEEP     -- liquidity-sweep REVERSAL (the baseline we already trade).
  * BREAKOUT  -- range-break CONTINUATION (opposite bias to the sweep).
  * VWAPREV   -- MEAN-REVERSION: price stretched far from session VWAP, rejecting back.

Run on a diverse validated set (crude/gold/Nasdaq/Dow). A candidate is INTERESTING only
if it is ROBUST (t>1.5, folds+ >=66%, totalR>0) AND either beats the sweep's expectancy or
adds meaningfully uncorrelated frequency. Anything promising earns its own exit tuning +
OOS re-validation before it goes anywhere near live.

Run:  python backtesting/run_strategy_search.py [ROOT ...]
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.databento_futures import load_futures
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import (
    scan_sweep_atr, ROLL_BARS, WICK_MULT, DISP_MULT, STOP_BUFFER, STOP_CAP,
)
from backtesting.run_cost_realism_screen import SPECS

STOP_SCALE, R_TARGET, K_FOLDS = 2.0, 3.0, 5
# Diverse validated set we have data for; edge sign judged in R (spec-invariant).
ROOTS = ["CL", "GC", "NQ", "YM"]


# ---------------------------------------------------------------------------
# STRATEGY SCANNERS (each returns {direction, entry_px, stop_px} or None)
# ---------------------------------------------------------------------------
def scan_breakout(df, i):
    """Range-break continuation with H4 trend filter (mirror of the crypto-screen breakout)."""
    row = df.iloc[i]
    if not bool(row["is_kill_zone"]) or bool(row["tf_h4_neutral"]):
        return None
    atr = float(row["atr14"])
    if atr <= 0:
        return None
    hi = row["roll_hi"] if pd.notna(row.get("roll_hi")) else np.nan
    lo = row["roll_lo"] if pd.notna(row.get("roll_lo")) else np.nan
    close = float(row["close"]); prev = float(df.iloc[i - 1]["close"]) if i > 0 else close
    direction = level = None
    if pd.notna(hi) and close >= hi + WICK_MULT * atr and prev < hi + WICK_MULT * atr and bool(row["tf_h4_bullish"]):
        direction, level = "LONG", hi
    elif pd.notna(lo) and close <= lo - WICK_MULT * atr and prev > lo - WICK_MULT * atr and bool(row["tf_h4_bearish"]):
        direction, level = "SHORT", lo
    if direction is None:
        return None
    disp = (close - level) if direction == "LONG" else (level - close)
    if disp < DISP_MULT * atr:
        return None
    stop = level - STOP_BUFFER * atr if direction == "LONG" else level + STOP_BUFFER * atr
    if abs(close - stop) <= 0 or abs(close - stop) > STOP_CAP * atr:
        return None
    return {"direction": direction, "entry_px": close, "stop_px": stop}


def scan_vwaprev(df, i):
    """Mean-reversion: price stretched >= 2*ATR from session VWAP and the current bar
    rejects back toward it -> fade toward VWAP. Stop beyond the rejection extreme."""
    row = df.iloc[i]
    if not bool(row["is_kill_zone"]):
        return None
    atr = float(row["atr14"])
    if atr <= 0 or "dist_vwap_pts" not in row:
        return None
    dist = float(row["dist_vwap_pts"])
    o, c = float(row["open"]), float(row["close"])
    hi, lo = float(row["high"]), float(row["low"])
    STRETCH = 2.0
    if dist >= STRETCH * atr and c < o:                 # far ABOVE vwap, closing down -> SHORT
        stop = hi + STOP_BUFFER * atr
        risk = stop - c
        if 0 < risk <= STOP_CAP * atr:
            return {"direction": "SHORT", "entry_px": c, "stop_px": stop}
    elif dist <= -STRETCH * atr and c > o:              # far BELOW vwap, closing up -> LONG
        stop = lo - STOP_BUFFER * atr
        risk = c - stop
        if 0 < risk <= STOP_CAP * atr:
            return {"direction": "LONG", "entry_px": c, "stop_px": stop}
    return None


STRATEGIES = {"SWEEP": scan_sweep_atr, "BREAKOUT": scan_breakout, "VWAPREV": scan_vwaprev}


# ---------------------------------------------------------------------------
# WALK-FORWARD (2x/3R exit, realistic cost)
# ---------------------------------------------------------------------------
def _walk(df, scan, cost_price):
    atrs = df["atr14"].values
    rs, last_i = [], -999
    for i in range(200, len(df)):
        if i - last_i < 12:
            continue
        sig = scan(df, i)
        if not sig or atrs[i] <= 0:
            continue
        d = sig["direction"]; e = float(sig["entry_px"]); base = abs(e - float(sig["stop_px"]))
        if base <= 0:
            continue
        risk = base * STOP_SCALE
        stop = e - risk if d == "LONG" else e + risk
        tp = e + R_TARGET * risk if d == "LONG" else e - R_TARGET * risk
        ex = stop; end = min(len(df), i + 1 + int(60 * max(1, R_TARGET / 2)))
        for j in range(i + 1, end):
            bh, bl = float(df.iloc[j]["high"]), float(df.iloc[j]["low"])
            if d == "LONG":
                if bl <= stop: ex = stop; break
                if bh >= tp:   ex = tp; break
            else:
                if bh >= stop: ex = stop; break
                if bl <= tp:   ex = tp; break
        else:
            ex = float(df.iloc[min(end - 1, len(df) - 1)]["close"])
        g = (ex - e) if d == "LONG" else (e - ex)
        rs.append((g - cost_price) / risk); last_i = i
    rs = np.array(rs); n = len(rs)
    if n < K_FOLDS * 8:
        return dict(n=n, ok=False)
    edges = np.array_split(np.arange(n), K_FOLDS + 1); oos = []; fp = 0; nf = 0
    for k in range(1, K_FOLDS + 1):
        te = edges[k]
        if te[0] < 8:
            continue
        nf += 1; fr = rs[te]; oos.append(fr); fp += (fr.sum() > 0)
    p = np.concatenate(oos); sd = p.std(ddof=1); t = p.mean() / (sd / np.sqrt(len(p))) if sd > 0 else 0
    return dict(n=n, ok=True, exp=float(p.mean()), total=float(p.sum()), t=float(t),
                fp=fp, nf=nf, wr=100.0 * (rs > 0).mean())


def main():
    roots = sys.argv[1:] or ROOTS
    print("=" * 100)
    print("  TRACK B STRATEGY SEARCH -- sweep vs breakout vs vwap-reversion")
    print("  2x/3R exit, realistic costs, 5-fold WF. ROBUST = n>=40, folds+ >=66%%, totalR>0, t>1.5")
    print("=" * 100)
    results = []
    for root in roots:
        if root not in SPECS:
            print("  %-4s no spec" % root); continue
        data = load_futures(root)
        if data is None:
            print("  %-4s no data" % root); continue
        df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
        df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
        df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
        sp = SPECS[root]
        cost = (sp["spread_ticks"] + sp["slip_ticks"]) * sp["tick"] + sp["comm"] / sp["pv"]
        mo = (df["time"].iloc[-1] - df["time"].iloc[0]).days / 30.44
        print("\n  === %s ===" % root)
        for name, scan in STRATEGIES.items():
            r = _walk(df, scan, cost)
            if not r.get("ok"):
                print("    %-9s too few (%d)" % (name, r["n"])); continue
            rob = r["n"] >= 40 and r["total"] > 0 and r["t"] > 1.5 and r["fp"] >= max(3, int(0.66 * r["nf"]))
            print("    %-9s n=%-4d(%.1f/mo) WR=%.0f%% exp=%+.2fR t=%+.2f folds+=%d/%d -> %s"
                  % (name, r["n"], r["n"] / mo, r["wr"], r["exp"], r["t"], r["fp"], r["nf"],
                     "ROBUST" if rob else "reject"))
            if rob:
                results.append((root, name, r, r["n"] / mo))
    print("\n" + "=" * 100)
    print("  ROBUST strategy/instrument combos (ranked by t):")
    for root, name, r, permo in sorted(results, key=lambda x: -x[2]["t"]):
        print("    %-9s on %-4s  t=%+.2f exp=%+.2fR %.1f/mo folds+=%d/%d"
              % (name, root, r["t"], r["exp"], permo, r["fp"], r["nf"]))
    print("=" * 100)


if __name__ == "__main__":
    main()
