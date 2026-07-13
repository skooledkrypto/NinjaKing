"""
run_crypto_screen.py -- screen strategies on FREE Alpaca spot crypto (24/7).

Goal (2026-07-13): cheap hunt for added frequency / new edges on crypto, using the
same validated harness. Connor's prior: the sweep (a reversal) probably won't
transfer -- so we ALSO test a breakout/continuation strategy (crypto trends hard),
and we do it honestly:

  * TWO session gates:
      - SESSION: only the ET equity kill zones (apples-to-apples with futures).
      - 24/7   : ignore the session gate (crypto's real advantage = always-on).
  * REALISTIC COSTS: crypto taker fees (~0.15-0.25%/side) dwarf futures commissions.
    We model a round-trip fee as a fraction of ENTRY PRICE and report every result at
    0.00% (frictionless -- does ANY edge exist?) and 0.30% (Alpaca-ish -- does it
    SURVIVE fees?). An edge that only works at 0% is not tradeable.
  * R-based metrics (WR/PF/avgR/totalR) -- spec-invariant, so we don't need a precise
    crypto contract multiplier to judge sign-of-edge.

Two strategies:
  * SWEEP    : reuse scan_sweep_atr (liquidity-sweep reversal; the MCL edge).
  * BREAKOUT : new scan_breakout_atr (range-break continuation with H4 trend filter).

Run:  python backtesting/run_crypto_screen.py [SYMBOL ...]   (default a liquid basket)
      symbols use slash notation on the CLI without the slash, e.g. BTC ETH SOL
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.alpaca_crypto import load_crypto
from backtesting.strategy_research import precompute_indicators, is_oos_split
from backtesting.run_multi_instrument import (
    scan_sweep_atr, ROLL_BARS, WICK_MULT, DISP_MULT, STOP_BUFFER, STOP_CAP,
)

R_TARGET = 2.0
FEE_LEVELS = [0.0, 0.0030]     # round-trip fee as fraction of entry price
DEFAULT_COINS = ["BTC", "ETH", "SOL", "LINK", "LTC", "DOGE"]
START, END = "2024-01-01", "2026-07-10"


# ---------------------------------------------------------------------------
# NEW STRATEGY: ATR-relative breakout / continuation (H4-trend-filtered)
# ---------------------------------------------------------------------------
def scan_breakout_atr(df, i):
    """Range-break CONTINUATION (opposite of the sweep). Long when price breaks the
    rolling high by >= WICK_MULT*ATR in an H4-bull regime (short symmetric). Stop
    beyond the broken level; entry at close. Same ATR-relative knobs as the sweep so
    the two are comparable."""
    row = df.iloc[i]
    if not bool(row["is_kill_zone"]):
        return None
    if bool(row["tf_h4_neutral"]):
        return None
    atr = float(row["atr14"])
    if atr <= 0:
        return None
    hi = row["roll_hi"] if "roll_hi" in row and pd.notna(row["roll_hi"]) else np.nan
    lo = row["roll_lo"] if "roll_lo" in row and pd.notna(row["roll_lo"]) else np.nan
    close = float(row["close"])
    prev_close = float(df.iloc[i - 1]["close"]) if i > 0 else close

    direction = level = None
    # Bullish breakout: close clears the rolling high by a margin, prev bar had not.
    if pd.notna(hi) and close >= hi + WICK_MULT * atr and prev_close < hi + WICK_MULT * atr \
            and bool(row["tf_h4_bullish"]):
        direction, level = "LONG", hi
    # Bearish breakdown.
    elif pd.notna(lo) and close <= lo - WICK_MULT * atr and prev_close > lo - WICK_MULT * atr \
            and bool(row["tf_h4_bearish"]):
        direction, level = "SHORT", lo

    if direction is None:
        return None
    # Require momentum: displacement of the breakout bar itself.
    disp = (close - level) if direction == "LONG" else (level - close)
    if disp < DISP_MULT * atr:
        return None
    entry_px = close
    stop_px = level - STOP_BUFFER * atr if direction == "LONG" else level + STOP_BUFFER * atr
    risk = abs(entry_px - stop_px)
    if risk <= 0 or risk > STOP_CAP * atr:
        return None
    return {"direction": direction, "entry_px": entry_px, "stop_px": stop_px}


# ---------------------------------------------------------------------------
# COST-AWARE SIM (crypto %-fee on notional, expressed in price units)
# ---------------------------------------------------------------------------
def simulate_crypto(df, i, sig, atr, fee_rt_frac, max_bars=60):
    d = sig["direction"]
    entry = float(sig["entry_px"]); stop = float(sig["stop_px"])
    risk = abs(entry - stop)
    if risk <= 0:
        return None
    tp = entry + R_TARGET * risk if d == "LONG" else entry - R_TARGET * risk
    exit_px, reason = stop, "STOP"
    end = min(len(df), i + 1 + max_bars)
    for j in range(i + 1, end):
        bh, bl = float(df.iloc[j]["high"]), float(df.iloc[j]["low"])
        if d == "LONG":
            if bl <= stop: exit_px, reason = stop, "STOP"; break
            if bh >= tp:   exit_px, reason = tp, "TP"; break
        else:
            if bh >= stop: exit_px, reason = stop, "STOP"; break
            if bl <= tp:   exit_px, reason = tp, "TP"; break
    else:
        exit_px = float(df.iloc[min(end - 1, len(df) - 1)]["close"]); reason = "FLAT"

    gross = (exit_px - entry) if d == "LONG" else (entry - exit_px)
    fee = fee_rt_frac * entry            # round-trip fee in price units
    net = gross - fee
    return {"r": net / risk, "reason": reason, "net": net}


def _run(df, scan, fee, a, b):
    trades, last_i = [], -999
    atrs = df["atr14"].values
    for i in range(max(a, 200), b):
        if i - last_i < 12:
            continue
        sig = scan(df, i)
        if not sig or atrs[i] <= 0:
            continue
        t = simulate_crypto(df, i, sig, float(atrs[i]), fee)
        if t:
            trades.append(t); last_i = i
    return trades


def _stats(trades):
    if not trades:
        return dict(n=0, wr=0.0, pf=0.0, avg_r=0.0, total_r=0.0)
    rs = np.array([t["r"] for t in trades])
    wins = rs[rs > 0]
    gl = -rs[rs <= 0].sum()
    return dict(n=len(rs), wr=100.0 * len(wins) / len(rs),
                pf=(wins.sum() / gl) if gl > 0 else float("inf"),
                avg_r=float(rs.mean()), total_r=float(rs.sum()))


def _pf(v):
    return "inf" if v == float("inf") else "%.2f" % v


def _line(tag, s):
    print("      %-22s n=%-4d WR=%4.1f%% PF=%-5s avgR=%+.2f totalR=%+.1f"
          % (tag, s["n"], s["wr"], _pf(s["pf"]), s["avg_r"], s["total_r"]))


def run_coin(sym):
    symbol = "%s/USD" % sym.upper()
    data = load_crypto(symbol, START, END)
    if data is None:
        print("\n=== %s === no data" % symbol); return
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
    _, is_end, oos_start, n = is_oos_split(df)

    print("\n=== %s === %s -> %s  (M5 bars: %d)"
          % (symbol, data["span"][0], data["span"][1], len(df)))

    session_col = df["is_kill_zone"].copy()   # preserve the real ET-session flag
    strategies = [("SWEEP", scan_sweep_atr), ("BREAKOUT", scan_breakout_atr)]
    for name, scan in strategies:
        for gate in ("SESSION", "24/7"):
            df["is_kill_zone"] = (session_col if gate == "SESSION"
                                  else pd.Series(True, index=df.index))
            for fee in FEE_LEVELS:
                s_oos = _stats(_run(df, scan, fee, oos_start, n))
                _line("%s %-7s fee=%.2f%% OOS" % (name, gate, fee * 100), s_oos)
        print()
    df["is_kill_zone"] = session_col


def main():
    print("=" * 78)
    print("  CRYPTO STRATEGY SCREEN (free Alpaca data, 24/7)  --  OOS results")
    print("  strategies: SWEEP (reversal) + BREAKOUT (continuation)")
    print("  gates: SESSION (ET kill zones) vs 24/7 | fees: 0%% (edge?) vs 0.30%% (survives?)")
    print("  edge bar: OOS PF>1 AND positive at the 0.30%% fee. R-metrics (spec-invariant).")
    print("=" * 78)
    for c in (sys.argv[1:] or DEFAULT_COINS):
        try:
            run_coin(c)
        except Exception as e:
            import traceback; print("  %s ERROR: %s" % (c, e)); traceback.print_exc()
    print("=" * 78)


if __name__ == "__main__":
    main()
