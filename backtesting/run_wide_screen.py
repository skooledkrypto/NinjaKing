"""
run_wide_screen.py -- screen EVERY remaining cached root under the validated exit.

Goal: find all instruments worth adding to the book. Runs the identical a-priori
walk (2.0x stop / 3R target, run_exit_validation config, 5-fold walk-forward)
on the cached roots never tested under this exit: ZB, ZN, ZM, 6J, 6C -- plus a
recheck of NG, HO, RB (validated earlier but full-size only) with the number
that decides tradability on a $50k eval: MEDIAN $ RISK PER CONTRACT.

A root is ADDABLE if: ROBUST (n>=40, folds+>=66%, totalR>0, t>1.5) AND the
median per-contract risk fits the sizing budget (<= ~$250 so 0.25% risk >= 1
contract; micros make this easy, full-size depends on the number printed here).

Also prints a median-price sanity check so a wrong price-scale spec (the classic
sizing bug) is visible immediately.

Run:  python backtesting/run_wide_screen.py
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.databento_futures import load_futures
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import scan_sweep_atr, ROLL_BARS
from backtesting.run_exit_validation import _pf
from backtesting.run_cost_realism_screen import SPECS

STOP_SCALE, R_TARGET, COOLDOWN, K_FOLDS = 2.0, 3.0, 12, 5

# Full-size specs for roots not in the shared SPECS (Databento price scale).
# expected_px = rough current quote in that scale -- printed sanity check.
EXTRA = {
    "ZB": dict(tick=0.03125, pv=1000.0, comm=4.0, spread_ticks=1, slip_ticks=1, expected_px=115.0),
    "ZM": dict(tick=0.10,    pv=100.0,  comm=4.0, spread_ticks=1, slip_ticks=1, expected_px=300.0),
    "6J": dict(tick=0.0000005, pv=12500000.0, comm=4.0, spread_ticks=1, slip_ticks=1, expected_px=0.0068),
    "6C": dict(tick=0.00005, pv=100000.0, comm=4.0, spread_ticks=1, slip_ticks=1, expected_px=0.73),
    # New roots pulled 2026-07-17 (no micros; full-size only). Price scales verified
    # by the expected_px sanity flag below -- a mismatch prints loudly.
    "PL": dict(tick=0.10,   pv=50.0,   comm=4.0, spread_ticks=2, slip_ticks=2, expected_px=1000.0),  # platinum 50oz; thin book -> 2-tick spread
    "PA": dict(tick=0.10,   pv=100.0,  comm=4.0, spread_ticks=4, slip_ticks=4, expected_px=1000.0),  # palladium 100oz; VERY thin -> wide cost
    "LE": dict(tick=0.025,  pv=400.0,  comm=4.0, spread_ticks=1, slip_ticks=1, expected_px=200.0),   # live cattle 40k lb, cents/lb
    "HE": dict(tick=0.025,  pv=400.0,  comm=4.0, spread_ticks=1, slip_ticks=1, expected_px=95.0),    # lean hogs 40k lb, cents/lb
    "KE": dict(tick=0.25,   pv=50.0,   comm=4.0, spread_ticks=1, slip_ticks=1, expected_px=580.0),   # KC wheat 5k bu, cents/bu
}
# Micros that exist for these roots (None = full-size only)
MICRO = {"ZB": None, "ZN": None, "ZM": None, "6J": None, "6C": None,
         "NG": None, "HO": None, "RB": None}
MICRO_COMM = 1.40
ROOTS = ["ZB", "ZN", "ZM", "6J", "6C", "NG", "HO", "RB"]


def walk(df, cost_price, pv):
    """Validated walk; returns WF metrics + median $ risk per contract."""
    atrs = df["atr14"].values
    highs, lows, closes = df["high"].values, df["low"].values, df["close"].values
    rs, risks_usd, last_i = [], [], -999
    max_bars = int(60 * max(1.0, R_TARGET / 2.0))
    for i in range(200, len(df)):
        if i - last_i < COOLDOWN:
            continue
        sig = scan_sweep_atr(df, i)
        if not sig or atrs[i] <= 0:
            continue
        d = sig["direction"]; entry = float(sig["entry_px"])
        base = abs(entry - float(sig["stop_px"]))
        if base <= 0:
            continue
        risk = base * STOP_SCALE
        stop = entry - risk if d == "LONG" else entry + risk
        tp = entry + R_TARGET * risk if d == "LONG" else entry - R_TARGET * risk
        end = min(len(df), i + 1 + max_bars)
        exit_px = None
        for j in range(i + 1, end):
            if d == "LONG":
                if lows[j] <= stop: exit_px = stop; break
                if highs[j] >= tp:  exit_px = tp; break
            else:
                if highs[j] >= stop: exit_px = stop; break
                if lows[j] <= tp:    exit_px = tp; break
        if exit_px is None:
            exit_px = closes[min(end - 1, len(df) - 1)]
        gross = (exit_px - entry) if d == "LONG" else (entry - exit_px)
        rs.append((gross - cost_price) / risk)
        risks_usd.append(risk * pv)
        last_i = i
    rs = np.array(rs)
    n = len(rs)
    if n < K_FOLDS * 8:
        return dict(n=n, ok=False)
    edges = np.array_split(np.arange(n), K_FOLDS + 1)
    oos, fold_pos, nf = [], 0, 0
    for k in range(1, K_FOLDS + 1):
        te = edges[k]
        if te[0] < 8:
            continue
        nf += 1
        fr = rs[te]; oos.append(fr)
        fold_pos += int(fr.sum() > 0)
    pooled = np.concatenate(oos)
    wins = pooled[pooled > 0]; gl = -pooled[pooled <= 0].sum()
    sd = pooled.std(ddof=1) if len(pooled) > 1 else 0.0
    t = (pooled.mean() / (sd / np.sqrt(len(pooled)))) if sd > 0 else 0.0
    return dict(n=n, ok=True, pf=(wins.sum() / gl) if gl > 0 else float("inf"),
                exp=float(pooled.mean()), total=float(pooled.sum()), t=float(t),
                fold_pos=fold_pos, nf=nf, wr=100.0 * (rs > 0).mean(),
                med_risk=float(np.median(risks_usd)))


def main():
    roots = sys.argv[1:] or ROOTS
    print("=" * 110)
    print("  WIDE SCREEN: validated exit (2.0x/3R), 5-fold WF + $risk/contract ($50k-eval fit check)")
    print("=" * 110)
    for root in roots:
        sp = SPECS.get(root) or EXTRA.get(root)
        if sp is None:
            print("  %-4s : no spec" % root); continue
        data = load_futures(root)
        if data is None:
            print("  %-4s : no data" % root); continue
        df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
        df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
        df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
        med_px = float(df["close"].median())
        exp_px = sp.get("expected_px")
        scale_flag = ""
        if exp_px and not (0.2 * exp_px < med_px < 5.0 * exp_px):
            scale_flag = "  ** PRICE-SCALE MISMATCH? expected ~%g got %g **" % (exp_px, med_px)
        cost_price = (sp["spread_ticks"] + sp["slip_ticks"]) * sp["tick"] + sp["comm"] / sp["pv"]
        r = walk(df, cost_price, sp["pv"])
        if not r.get("ok"):
            print("  %-4s : too few setups (%d)%s" % (root, r["n"], scale_flag)); continue
        robust = (r["n"] >= 40 and r["total"] > 0 and r["t"] > 1.5
                  and r["fold_pos"] >= max(3, int(0.66 * r["nf"])))
        fits = r["med_risk"] <= 250.0
        verdict = "ADDABLE" if (robust and fits) else ("ROBUST but $risk too big" if robust else "reject")
        print("  %-4s : n=%-4d WR=%4.1f%% PF=%-4s exp=%+.2fR t=%+.2f folds+=%d/%d | med $risk/ct=$%-6.0f px~%g -> %s%s"
              % (root, r["n"], r["wr"], _pf(r["pf"]), r["exp"], r["t"], r["fold_pos"], r["nf"],
                 r["med_risk"], med_px, verdict, scale_flag))
    print("=" * 110)


if __name__ == "__main__":
    main()
