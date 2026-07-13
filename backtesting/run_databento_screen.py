"""
run_databento_screen.py -- screen the validated sweep edge across the Databento
futures basket, with the SAME rigor that validated MCL.

Data comes from data.databento_futures.load_futures (cached local pulls -- NO new
cost once pulled). For each root we:
  * precompute indicators + rolling levels,
  * collect every scan_sweep_atr setup chronologically with its R (2R target, ATR-
    relative spread+slip costs -- spec-invariant, so no per-instrument multiplier
    needed to judge sign-of-edge),
  * run a 5-fold EXPANDING walk-forward: pooled OOS expectancy, fraction of folds
    positive, and a pooled t-stat.

ROBUST bar (identical spirit to walk_forward.py): n>=40 setups, positive in >=66%
of folds, pooled total R > 0, pooled t > 1.5. A real edge is consistent across
folds -- not one lucky window. This is a SCREEN; anything robust here earns a
faithful port + live 1-contract validation (same gate MCL passed).

Run:  python backtesting/run_databento_screen.py [ROOT ...]   (default = full basket)
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.databento_futures import load_futures
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import (
    scan_sweep_atr, ROLL_BARS, SLIP_ATR_FRAC, SPREAD_ATR_FRAC,
)

R_TARGET = 2.0        # matches live run_mcl + walk_forward (NOT the 1.5R first-pass screen)
K_FOLDS  = 5
BASKET = ["CL", "NG", "RB", "HO", "GC", "SI", "HG", "ES", "NQ", "YM", "RTY",
          "ZN", "ZB", "ZF", "ZS", "ZC", "ZW", "ZL", "ZM", "6E", "6J", "6B", "6A", "6C"]


def _sim_r(df, i, sig, atr, max_bars=60):
    """Return net R for a setup, ATR-relative costs (spread+slip), 2R target. Spec-free."""
    d = sig["direction"]
    entry = float(sig["entry_px"]); stop = float(sig["stop_px"])
    risk = abs(entry - stop)
    if risk <= 0:
        return None
    spread = SPREAD_ATR_FRAC * atr
    slip   = SLIP_ATR_FRAC * atr
    fill = entry + (spread + slip) if d == "LONG" else entry - (spread + slip)
    tp = entry + R_TARGET * risk if d == "LONG" else entry - R_TARGET * risk
    exit_px, _ = stop, "STOP"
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
    gross = (exit_px - fill - spread) if d == "LONG" else (fill - exit_px - spread)
    return gross / risk


def _collect(df):
    atrs = df["atr14"].values
    rs, last_i = [], -999
    for i in range(200, len(df)):
        if i - last_i < 12:
            continue
        sig = scan_sweep_atr(df, i)
        if not sig or atrs[i] <= 0:
            continue
        r = _sim_r(df, i, sig, float(atrs[i]))
        if r is not None:
            rs.append(r); last_i = i
    return np.array(rs)


def _metrics(rs):
    if len(rs) == 0:
        return dict(n=0, wr=0.0, pf=0.0, exp=0.0, total=0.0, t=0.0)
    wins = rs[rs > 0]; gl = -rs[rs <= 0].sum()
    sd = rs.std(ddof=1) if len(rs) > 1 else 0.0
    t = (rs.mean() / (sd / np.sqrt(len(rs)))) if sd > 0 else 0.0
    return dict(n=len(rs), wr=100.0 * len(wins) / len(rs),
                pf=(wins.sum() / gl) if gl > 0 else float("inf"),
                exp=float(rs.mean()), total=float(rs.sum()), t=float(t))


def _pf(v):
    return "inf" if v == float("inf") else "%.2f" % v


def run_root(root):
    data = load_futures(root)
    if data is None:
        print("  %-4s : no data (pull refused/empty?)" % root)
        return None
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
    rs = _collect(df)
    n = len(rs)
    if n < K_FOLDS * 8:
        print("  %-4s : only %d setups (%s->%s) -- too few to judge"
              % (root, n, data["span"][0], data["span"][1]))
        return {"root": root, "n": n, "robust": False, "m": _metrics(rs)}

    # 5 expanding folds (first chunk = initial train, then K test folds).
    edges = np.array_split(np.arange(n), K_FOLDS + 1)
    oos, fold_pos, nf = [], 0, 0
    for k in range(1, K_FOLDS + 1):
        te = edges[k]
        if te[0] < 8:
            continue
        nf += 1
        fold_r = rs[te]
        oos.append(fold_r)
        if fold_r.sum() > 0:
            fold_pos += 1
    pooled = np.concatenate(oos) if oos else np.array([])
    m = _metrics(pooled)
    robust = (m["n"] >= 40 and fold_pos >= max(3, int(0.66 * nf)) and m["total"] > 0 and m["t"] > 1.5)
    full = _metrics(rs)
    print("  %-4s : setups=%-4d full[PF=%-4s exp=%+.2fR] | WF pooled[n=%-3d PF=%-4s exp=%+.2fR t=%+.2f folds+=%d/%d] -> %s"
          % (root, n, _pf(full["pf"]), full["exp"], m["n"], _pf(m["pf"]), m["exp"], m["t"],
             fold_pos, nf, "ROBUST" if robust else "reject"))
    return {"root": root, "n": n, "robust": robust, "m": m, "full": full,
            "fold_pos": fold_pos, "nf": nf}


def main():
    roots = sys.argv[1:] or BASKET
    print("=" * 100)
    print("  DATABENTO FUTURES SWEEP SCREEN -- 5-fold walk-forward, R-based, 2R target")
    print("  ROBUST = n>=40, folds+ >=66%%, pooled totalR>0, pooled t>1.5 (same bar MCL passed)")
    print("=" * 100)
    results = []
    for r in roots:
        try:
            res = run_root(r)
            if res:
                results.append(res)
        except Exception as e:
            import traceback; print("  %-4s ERROR: %s" % (r, e)); traceback.print_exc()
    robust = [r for r in results if r.get("robust")]
    print("\n" + "=" * 100)
    print("  ROBUST candidates (earn a faithful port + live 1-contract validation):")
    if robust:
        for r in sorted(robust, key=lambda x: -x["m"]["t"]):
            print("    %-4s  t=%+.2f  pooledPF=%s  exp=%+.2fR  folds+=%d/%d  setups=%d"
                  % (r["root"], r["m"]["t"], _pf(r["m"]["pf"]), r["m"]["exp"],
                     r["fold_pos"], r["nf"], r["n"]))
    else:
        print("    (none cleared the robustness bar)")
    print("=" * 100)


if __name__ == "__main__":
    main()
