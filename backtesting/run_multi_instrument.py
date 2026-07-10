"""
Multi-instrument sweep+FVG screen (ATR-normalized).

Goal: a FIRST-PASS, cost-modeled screen to see whether the overnight/session
liquidity-sweep -> displacement -> FVG idea shows ANY positive expectancy on
NEW, uncorrelated instruments (MCL, MGC, M6A, M6B, MBT) using the historical
data exported to backtesting/. It intentionally does NOT touch the validated
MNQ production scanner -- it reuses the harness's indicator + IS/OOS machinery
and applies an ATR-RELATIVE version of the sweep rules so the same logic works
on any instrument regardless of its point scale.

This is a SCREEN, not the final strategy. If an instrument shows edge here
(positive IS *and* OOS after costs), it earns a faithful production port +
live 1-contract validation. If it doesn't, we don't wire it. Same bar as
shared/reports/strategy_research_final.md.

IMPORTANT: contract specs (point_value / spread / commission) below are
PROVISIONAL first-pass estimates -- refine them from the research report before
trusting absolute dollar figures. WR / PF / expectancy-sign are robust to small
spec errors; absolute $ are not.

Run:  python backtesting/run_multi_instrument.py [SYMBOL ...]
      (no args = all configured symbols)
"""

import os
import sys
import glob

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.backtest_engine import _parse_nt8_file, _resample_nt8
from backtesting.strategy_research import (
    precompute_indicators, is_oos_split, KILL_ZONES,
    RISK_PCT, TP1_R, STARTING_BALANCE,
)

FOLDER = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# PER-INSTRUMENT SPECS  (point_value = USD per 1.0 price-unit move)
# spread_px / stop math are in the instrument's own PRICE units.
# ATR-relative thresholds are shared (unitless) so the sweep logic is portable.
# MNQ values are the validated ones and are included only as a control.
# ---------------------------------------------------------------------------
INSTRUMENT_SPECS = {
    #            point_value   spread_px   commission_rt   note
    "MNQ": dict(point_value=2.0,     spread_px=0.25,   commission_rt=1.40),  # control
    "MCL": dict(point_value=100.0,   spread_px=0.02,   commission_rt=1.40),  # 100 bbl, $1 move=$100
    "MGC": dict(point_value=10.0,    spread_px=0.20,   commission_rt=1.40),  # 10 oz,  $1 move=$10
    "M6A": dict(point_value=10000.0, spread_px=0.0002, commission_rt=1.40),  # AUD 10k
    "M6B": dict(point_value=6250.0,  spread_px=0.0002, commission_rt=1.40),  # GBP 6.25k
    "MBT": dict(point_value=0.10,    spread_px=8.0,    commission_rt=2.50),  # 0.1 BTC, $1 move=$0.10
    "ZN":  dict(point_value=1000.0,  spread_px=0.015625, commission_rt=1.40),  # 10Y note, $1 move=$1000
    "MHG": dict(point_value=2500.0,  spread_px=0.0005, commission_rt=1.40),  # micro copper 2500 lb, $1=$2500
    "ZS":  dict(point_value=50.0,    spread_px=0.25,   commission_rt=1.40),  # soybeans (cents), 1c=$50
}

# ATR-relative sweep rules (shared across instruments). Calibrated so the MNQ
# control reproduces a realistic trade count (the real sweep does dozens/yr, not
# a handful). The swept "liquidity level" is a ROLLING prior extreme (overnight-ish
# range), which is what the production strategy actually sweeps -- NOT just the
# prior-day H/L (too rare).
WICK_MULT   = 0.10   # sweep wick must clear the level by >= 0.10 * ATR
DISP_MULT   = 0.35   # displacement move over lookback >= 0.35 * ATR
STOP_BUFFER = 0.50   # stop sits 0.50 * ATR beyond the sweep extreme
STOP_CAP    = 1.60   # reject if resulting risk > 1.60 * ATR (portable stop cap)
SWEEP_LOOKBACK = 3   # bars back to find the sweep wick
ROLL_BARS   = 72     # ~6h of M5 bars -> the prior extreme that gets swept

# Costs are ATR-RELATIVE so they scale to each instrument's own price units.
# Calibrated to MNQ: 0.06*ATR ~= 1.5pt slip, 0.01*ATR ~= 0.25pt spread at ATR~25.
# (A flat "1.5" is meaningless on GBP=1.33 or crude=68 -- that was the bug.)
SLIP_ATR_FRAC   = 0.06
SPREAD_ATR_FRAC = 0.01


# ---------------------------------------------------------------------------
# DATA
# ---------------------------------------------------------------------------

def load_symbol(symbol):
    """Load + stitch all <SYMBOL>*.txt contract files, resample to M5/H1/H4."""
    files = sorted(glob.glob(os.path.join(FOLDER, "%s *.txt" % symbol))) or \
            sorted(glob.glob(os.path.join(FOLDER, "%s*.txt" % symbol)))
    if not files:
        return None
    frames = [_parse_nt8_file(f) for f in files]
    frames = [f for f in frames if f is not None and not f.empty]
    if not frames:
        return None
    df_all = pd.concat(frames, ignore_index=True).sort_values("time")
    df_all.drop_duplicates(subset=["time"], keep="first", inplace=True)
    df_all.reset_index(drop=True, inplace=True)
    return {
        "df_m5": _resample_nt8(df_all, "5min"),
        "df_h1": _resample_nt8(df_all, "1h"),
        "df_h4": _resample_nt8(df_all, "4h"),
        "n_files": len(files),
        "span": (str(df_all["time"].iloc[0])[:10], str(df_all["time"].iloc[-1])[:10]),
    }


# ---------------------------------------------------------------------------
# ATR-NORMALIZED SWEEP + FVG SCANNER  (portable screen)
# ---------------------------------------------------------------------------

def scan_sweep_atr(df, i):
    """
    Return a signal dict or None. ATR-relative sweep of the prior-day extreme,
    with H4-bias alignment and a displacement check. Entry at current close
    (FVG-midpoint proxy), stop beyond the sweep extreme by STOP_BUFFER*ATR.
    """
    row = df.iloc[i]
    if not bool(row["is_kill_zone"]):
        return None
    if bool(row["tf_h4_neutral"]):
        return None

    atr = float(row["atr14"])
    if atr <= 0:
        return None

    # Swept level = rolling prior extreme (overnight-ish range), precomputed as
    # roll_hi / roll_lo in run_symbol. Falls back to prior-day H/L if absent.
    pdh = row["roll_hi"] if "roll_hi" in row and pd.notna(row["roll_hi"]) else row.get("prev_day_high", np.nan)
    pdl = row["roll_lo"] if "roll_lo" in row and pd.notna(row["roll_lo"]) else row.get("prev_day_low",  np.nan)
    close = float(row["close"])

    lb_start = max(0, i - SWEEP_LOOKBACK)
    window   = df.iloc[lb_start:i + 1]
    hi = float(window["high"].max())
    lo = float(window["low"].min())

    direction = None
    sweep_extreme = None

    # Bearish sweep: wick took out prior-day HIGH, price closed back below it.
    if pd.notna(pdh) and hi >= pdh + WICK_MULT * atr and close < pdh and bool(row["tf_h4_bearish"]):
        direction, sweep_extreme = "SHORT", hi
    # Bullish sweep: wick took out prior-day LOW, price closed back above it.
    elif pd.notna(pdl) and lo <= pdl - WICK_MULT * atr and close > pdl and bool(row["tf_h4_bullish"]):
        direction, sweep_extreme = "LONG", lo

    if direction is None:
        return None

    # Displacement = REJECTION magnitude from the swept extreme back to the close
    # (a sweep-and-reverse has ~zero NET move over the window, so we measure how
    # hard price rejected AWAY from the wick, in the trade direction).
    disp = (close - sweep_extreme) if direction == "LONG" else (sweep_extreme - close)
    if disp < DISP_MULT * atr:
        return None

    entry_px = close
    if direction == "LONG":
        stop_px = sweep_extreme - STOP_BUFFER * atr
    else:
        stop_px = sweep_extreme + STOP_BUFFER * atr

    risk = abs(entry_px - stop_px)
    if risk <= 0 or risk > STOP_CAP * atr:
        return None

    return {"direction": direction, "entry_px": entry_px, "stop_px": stop_px}


# ---------------------------------------------------------------------------
# SELF-CONTAINED SIMULATOR (per-instrument spread / point_value / commission)
# ---------------------------------------------------------------------------

def simulate(df, i, sig, spec, atr, max_bars=60):
    d = sig["direction"]
    pv     = spec["point_value"]
    # ATR-relative costs (portable across instruments; calibrated to MNQ).
    spread   = SPREAD_ATR_FRAC * atr
    slip_pts = SLIP_ATR_FRAC * atr

    fill = sig["entry_px"] + (spread + slip_pts) if d == "LONG" \
           else sig["entry_px"] - (spread + slip_pts)
    stop = sig["stop_px"]
    risk = abs(fill - stop)
    if risk <= 0:
        return None

    # 0.5% risk sizing, capped at 5 contracts (TradeDay rule)
    contracts = int(max(0, (STARTING_BALANCE * RISK_PCT) // (risk * pv)))
    contracts = min(contracts, 5)
    if contracts < 1:
        return None

    tp = fill + risk * TP1_R if d == "LONG" else fill - risk * TP1_R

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

    if d == "LONG":
        gross = (exit_px - fill - spread) * contracts * pv
    else:
        gross = (fill - exit_px - spread) * contracts * pv
    net = gross - contracts * spec["commission_rt"]
    return {"pnl": net, "r": net / (risk * contracts * pv), "reason": reason}


# ---------------------------------------------------------------------------
# RUN
# ---------------------------------------------------------------------------

def run_symbol(symbol, slip_pts=1.5):
    spec = INSTRUMENT_SPECS.get(symbol)
    if spec is None:
        print("  %s: no spec configured" % symbol); return None
    data = load_symbol(symbol)
    if data is None:
        print("  %s: no data files found" % symbol); return None

    print("\n=== %s === (%d files, %s -> %s)" % (
        symbol, data["n_files"], data["span"][0], data["span"][1]))
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"])
    # Rolling prior extreme (the liquidity level that gets swept). shift(1) so the
    # current bar's own wick doesn't define the level it is sweeping.
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
    _, is_end, oos_start, n = is_oos_split(df)

    def _run(a, b):
        trades, last_i = [], -999
        for i in range(max(a, 200), b):
            if i - last_i < 12:          # 1-hour cooldown between entries
                continue
            sig = scan_sweep_atr(df, i)
            if not sig:
                continue
            t = simulate(df, i, sig, spec, float(df.iloc[i]["atr14"]))
            if t:
                trades.append(t); last_i = i
        return trades

    def _stats(trades, months):
        if not trades:
            return dict(n=0, wr=0, pf=0, avg_r=0, total=0, per_mo=0)
        wins = [t for t in trades if t["pnl"] > 0]
        gp = sum(t["pnl"] for t in wins)
        gl = -sum(t["pnl"] for t in trades if t["pnl"] <= 0)
        return dict(
            n=len(trades),
            wr=100.0 * len(wins) / len(trades),
            pf=(gp / gl) if gl > 0 else float("inf"),
            avg_r=sum(t["r"] for t in trades) / len(trades),
            total=sum(t["pnl"] for t in trades),
            per_mo=len(trades) / max(months, 0.1),
        )

    bars_per_month = 22 * 24 * 12  # ~M5 bars/month (24h instruments)
    is_mo  = (is_end) / bars_per_month
    oos_mo = (n - oos_start) / bars_per_month
    is_s   = _stats(_run(0, is_end), is_mo)
    oos_s  = _stats(_run(oos_start, n), oos_mo)

    def _fmt(tag, s):
        pf = "inf" if s["pf"] == float("inf") else "%.2f" % s["pf"]
        print("  %-4s trades=%-4d t/mo=%-4.1f WR=%4.1f%% PF=%-4s avgR=%+.2f  $%+.0f" % (
            tag, s["n"], s["per_mo"], s["wr"], pf, s["avg_r"], s["total"]))
    _fmt("IS", is_s); _fmt("OOS", oos_s)

    robust = (is_s["n"] >= 20 and oos_s["n"] >= 10 and
              is_s["total"] > 0 and oos_s["total"] > 0 and
              is_s["pf"] > 1.0 and oos_s["pf"] > 1.0)
    print("  VERDICT: %s" % ("PROMISING -- worth a faithful port + live validation"
                             if robust else "no robust edge on this screen -- do NOT wire"))
    return {"symbol": symbol, "is": is_s, "oos": oos_s, "robust": robust}


def main():
    symbols = sys.argv[1:] or ["MNQ", "MCL", "MGC", "M6A", "M6B", "MBT"]
    print("=" * 70)
    print("  MULTI-INSTRUMENT SWEEP+FVG SCREEN (ATR-normalized, cost-modeled)")
    print("  Costs: spread(per-inst) + %.1fpt slip + commission. TP1=%.1fR. 0.5%% risk, 5-cap." % (
        1.5, TP1_R))
    print("  NOTE: contract specs are PROVISIONAL -- refine from research report.")
    print("=" * 70)
    results = []
    for s in symbols:
        try:
            r = run_symbol(s)
            if r: results.append(r)
        except Exception as e:
            print("  %s: ERROR %s" % (s, e))
    print("\n" + "=" * 70)
    print("  SUMMARY")
    for r in results:
        print("  %-4s  IS $%+-8.0f (%d)  OOS $%+-8.0f (%d)  ->  %s" % (
            r["symbol"], r["is"]["total"], r["is"]["n"],
            r["oos"]["total"], r["oos"]["n"],
            "PROMISING" if r["robust"] else "reject"))
    print("=" * 70)


if __name__ == "__main__":
    main()
