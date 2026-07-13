"""
run_exit_validation.py -- is the WIDER-STOP / bigger-target sweep REAL out-of-sample?

run_exit_sweep found (in-sample, on CL) that ~2-3x wider stops + a 3R target flip the
sweep from cost-dead to +$10-16/trade. That was grid-selected on one dataset = possible
curve-fit. This validates a FIXED, a-priori config (no peeking) with a 5-fold walk-forward,
REALISTIC per-instrument costs, across a mix of instruments -- including ones that COLLAPSED
under the old tight-stop exit, to see if the wider stop revives them.

Config under test (chosen a priori, NOT the grid max): stop = 2.0x base risk, target = 3R.
ROBUST bar (same as always): n>=40, folds+ >=66%, pooled totalR>0, pooled t>1.5.

Run:  python backtesting/run_exit_validation.py [ROOT ...]
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.databento_futures import load_futures
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import scan_sweep_atr, ROLL_BARS
from backtesting.run_cost_realism_screen import SPECS

STOP_SCALE = 2.0
R_TARGET   = 3.0
K_FOLDS    = 5
DEFAULT = ["CL", "NG", "HO", "RB", "ZS", "ZC", "ZW", "ZL", "YM", "RTY", "ZF"]


def _walk(df, cost_price):
    atrs = df["atr14"].values
    rs, last_i = [], -999
    for i in range(200, len(df)):
        if i - last_i < 12:
            continue
        sig = scan_sweep_atr(df, i)
        if not sig or atrs[i] <= 0:
            continue
        d = sig["direction"]; entry = float(sig["entry_px"]); base = abs(entry - float(sig["stop_px"]))
        if base <= 0:
            continue
        risk = base * STOP_SCALE
        stop = entry - risk if d == "LONG" else entry + risk
        tp   = entry + R_TARGET * risk if d == "LONG" else entry - R_TARGET * risk
        max_bars = int(60 * max(1.0, R_TARGET / 2.0))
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
        rs.append((gross - cost_price) / risk); last_i = i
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
        if fr.sum() > 0:
            fold_pos += 1
    pooled = np.concatenate(oos)
    wins = pooled[pooled > 0]; gl = -pooled[pooled <= 0].sum()
    sd = pooled.std(ddof=1) if len(pooled) > 1 else 0.0
    t = (pooled.mean() / (sd / np.sqrt(len(pooled)))) if sd > 0 else 0.0
    return dict(n=n, ok=True, pn=len(pooled), pf=(wins.sum() / gl) if gl > 0 else float("inf"),
                exp=float(pooled.mean()), total=float(pooled.sum()), t=float(t),
                fold_pos=fold_pos, nf=nf, wr=100.0 * (rs > 0).mean())


def _pf(v):
    return "inf" if v == float("inf") else "%.2f" % v


def main():
    roots = sys.argv[1:] or DEFAULT
    print("=" * 104)
    print("  EXIT-VALIDATION: sweep with stop=%.1fx base, target=%.1fR, REAL costs, 5-fold walk-forward" % (STOP_SCALE, R_TARGET))
    print("  (a-priori config, not grid-selected). ROBUST = n>=40, folds+ >=66%%, totalR>0, t>1.5")
    print("=" * 104)
    survivors = []
    for root in roots:
        if root not in SPECS:
            print("  %-4s : no spec" % root); continue
        data = load_futures(root)
        if data is None:
            print("  %-4s : no data" % root); continue
        df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
        df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
        df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
        sp = SPECS[root]
        cost_price = (sp["spread_ticks"] + sp["slip_ticks"]) * sp["tick"] + sp["comm"] / sp["pv"]
        r = _walk(df, cost_price)
        if not r.get("ok"):
            print("  %-4s : too few setups (%d)" % (root, r["n"])); continue
        robust = (r["n"] >= 40 and r["total"] > 0 and r["t"] > 1.5 and r["fold_pos"] >= max(3, int(0.66 * r["nf"])))
        # $/trade priced in the instrument's own pv
        usd = r["exp"] * 0  # placeholder; report per-instrument avg net $ using median risk below
        print("  %-4s : n=%-4d WR=%4.1f%% | WF pooled[PF=%-4s exp=%+.2fR t=%+.2f folds+=%d/%d] -> %s"
              % (root, r["n"], r["wr"], _pf(r["pf"]), r["exp"], r["t"], r["fold_pos"], r["nf"],
                 "ROBUST" if robust else "reject"))
        if robust:
            survivors.append((root, r))
    print("\n" + "=" * 104)
    print("  ROBUST under wider-stop/3R + real costs (revived + real candidates):")
    for root, r in sorted(survivors, key=lambda x: -x[1]["t"]):
        print("    %-4s t=%+.2f PF=%s exp=%+.2fR folds+=%d/%d n=%d"
              % (root, r["t"], _pf(r["pf"]), r["exp"], r["fold_pos"], r["nf"], r["n"]))
    if not survivors:
        print("    (none) -- wider stops did not survive OOS; go to strategy exploration.")
    print("=" * 104)


if __name__ == "__main__":
    main()
