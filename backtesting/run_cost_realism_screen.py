"""
run_cost_realism_screen.py -- does the sweep edge SURVIVE realistic per-instrument costs?

The first Databento screen used ATR-relative costs (calibrated to MNQ). That UNDERSTATES
cost on tick-constrained instruments (rates especially), which is why ZF looked like a top
edge while its curve neighbors ZN/ZB rejected. This screen replaces that with a REAL cost
model per instrument, in the instrument's own Databento price units:

  round-trip cost (price) = (spread_ticks + slip_ticks) * tick_size + commission_rt / point_value

Specs below are public CME contract specs, with the price SCALE matched to what Databento
returns (verified from the cached data: grains in cents, ZL cents/lb, ZM $/ton, energy $,
indices index-points, rates decimal). point_value = USD per 1.0 move in THAT scale. Getting
this right matters twice: it decides the cost screen AND it is the exact multiplier live
sizing will use -- a wrong pv is the sizing bug that blows an eval.

Same 5-fold walk-forward, 2R target. Prints ATR-relative vs REALISTIC side by side, so we
see how much the edge shrinks. SURVIVES = still robust under real costs (t>1.5, totalR>0,
folds+ >=66%). Only survivors are real candidates.

Run:  python backtesting/run_cost_realism_screen.py [ROOT ...]
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data.databento_futures import load_futures
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import (
    scan_sweep_atr, ROLL_BARS, SLIP_ATR_FRAC, SPREAD_ATR_FRAC,
)

R_TARGET = 2.0
K_FOLDS  = 5

# tick_size + point_value are in the DATABENTO price scale (verified against cached data).
# spread_ticks/slip_ticks are the modeled execution cost; commission_rt is $/round-trip.
SPECS = {
    "CL":  dict(tick=0.01,      pv=1000.0, comm=4.0, spread_ticks=1, slip_ticks=1),
    "NG":  dict(tick=0.001,     pv=10000.0, comm=4.0, spread_ticks=1, slip_ticks=1),
    "HO":  dict(tick=0.0001,    pv=42000.0, comm=4.0, spread_ticks=1, slip_ticks=1),
    "RB":  dict(tick=0.0001,    pv=42000.0, comm=4.0, spread_ticks=1, slip_ticks=1),
    "ZS":  dict(tick=0.25,      pv=50.0,   comm=4.0, spread_ticks=1, slip_ticks=1),   # cents
    "ZW":  dict(tick=0.25,      pv=50.0,   comm=4.0, spread_ticks=1, slip_ticks=1),
    "ZC":  dict(tick=0.25,      pv=50.0,   comm=4.0, spread_ticks=1, slip_ticks=1),
    "ZL":  dict(tick=0.01,      pv=600.0,  comm=4.0, spread_ticks=1, slip_ticks=1),   # cents/lb
    "ZM":  dict(tick=0.10,      pv=100.0,  comm=4.0, spread_ticks=1, slip_ticks=1),   # $/ton
    "YM":  dict(tick=1.0,       pv=5.0,    comm=4.0, spread_ticks=1, slip_ticks=1),
    "RTY": dict(tick=0.10,      pv=50.0,   comm=4.0, spread_ticks=1, slip_ticks=1),
    "ZF":  dict(tick=0.0078125, pv=1000.0, comm=4.0, spread_ticks=1, slip_ticks=1),   # 1/128
    "ES":  dict(tick=0.25,      pv=50.0,   comm=4.0, spread_ticks=1, slip_ticks=1),
    "ZN":  dict(tick=0.015625,  pv=1000.0, comm=4.0, spread_ticks=1, slip_ticks=1),   # 1/64
}
DEFAULT = ["CL", "NG", "HO", "RB", "ZS", "ZW", "ZC", "ZL", "YM", "RTY", "ZF"]


def _walk(df, cost_fn):
    """Collect setups (2R) using cost_fn(atr,entry)->price cost, then 5-fold WF pooled metrics."""
    atrs = df["atr14"].values
    rs, last_i = [], -999
    for i in range(200, len(df)):
        if i - last_i < 12:
            continue
        sig = scan_sweep_atr(df, i)
        if not sig or atrs[i] <= 0:
            continue
        d = sig["direction"]; entry = float(sig["entry_px"]); stop = float(sig["stop_px"])
        risk = abs(entry - stop)
        if risk <= 0:
            continue
        tp = entry + R_TARGET * risk if d == "LONG" else entry - R_TARGET * risk
        exit_px = stop
        end = min(len(df), i + 1 + 60)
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
        net = gross - cost_fn(float(atrs[i]), entry)
        rs.append(net / risk); last_i = i
    rs = np.array(rs)
    n = len(rs)
    if n < K_FOLDS * 8:
        return dict(n=n, pooled=None)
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
    pooled = np.concatenate(oos) if oos else np.array([])
    wins = pooled[pooled > 0]; gl = -pooled[pooled <= 0].sum()
    sd = pooled.std(ddof=1) if len(pooled) > 1 else 0.0
    t = (pooled.mean() / (sd / np.sqrt(len(pooled)))) if sd > 0 else 0.0
    return dict(n=n, pn=len(pooled), pf=(wins.sum() / gl) if gl > 0 else float("inf"),
                exp=float(pooled.mean()), total=float(pooled.sum()), t=float(t),
                fold_pos=fold_pos, nf=nf)


def _pf(v):
    return "inf" if v == float("inf") else "%.2f" % v


def run(root):
    if root not in SPECS:
        print("  %-4s : no spec" % root); return None
    data = load_futures(root)
    if data is None:
        print("  %-4s : no data" % root); return None
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
    sp = SPECS[root]

    atr_cost = lambda atr, entry: (SPREAD_ATR_FRAC + SLIP_ATR_FRAC) * atr
    real_cost = lambda atr, entry: (sp["spread_ticks"] + sp["slip_ticks"]) * sp["tick"] + sp["comm"] / sp["pv"]

    a = _walk(df, atr_cost)
    r = _walk(df, real_cost)
    if a.get("pooled") is None and "t" not in a:
        print("  %-4s : too few setups (%d)" % (root, a["n"])); return None

    # cost as a fraction of a typical stop (median ATR-based risk proxy) for context
    med_atr = float(df["atr14"].median())
    real_c = (sp["spread_ticks"] + sp["slip_ticks"]) * sp["tick"] + sp["comm"] / sp["pv"]
    cost_vs_atr = real_c / med_atr if med_atr > 0 else float("inf")

    survives = ("t" in r and r["n"] >= 40 and r["total"] > 0 and r["t"] > 1.5
                and r["fold_pos"] >= max(3, int(0.66 * r["nf"])))
    print("  %-4s : ATR-cost[t=%+.2f PF=%-4s exp=%+.2fR] -> REAL-cost[t=%+.2f PF=%-4s exp=%+.2fR folds+=%d/%d] | cost=%.2fxATR -> %s"
          % (root, a["t"], _pf(a["pf"]), a["exp"], r["t"], _pf(r["pf"]), r["exp"],
             r["fold_pos"], r["nf"], cost_vs_atr, "SURVIVES" if survives else "COLLAPSES"))
    return dict(root=root, survives=survives, real=r, atr=a, cost_vs_atr=cost_vs_atr)


def main():
    roots = sys.argv[1:] or DEFAULT
    print("=" * 118)
    print("  COST-REALISM SCREEN -- ATR-relative (MNQ-calibrated) vs REAL per-instrument costs")
    print("  SURVIVES = still robust under real spread+slip+commission (t>1.5, totalR>0, folds+ >=66%%)")
    print("=" * 118)
    results = []
    for r in roots:
        try:
            res = run(r)
            if res:
                results.append(res)
        except Exception as e:
            import traceback; print("  %-4s ERROR %s" % (r, e)); traceback.print_exc()
    surv = [x for x in results if x["survives"]]
    print("\n" + "=" * 118)
    print("  SURVIVORS (real candidates -- edge holds under realistic costs):")
    for x in sorted(surv, key=lambda z: -z["real"]["t"]):
        print("    %-4s  t=%+.2f  PF=%s  exp=%+.2fR  cost=%.2fxATR"
              % (x["root"], x["real"]["t"], _pf(x["real"]["pf"]), x["real"]["exp"], x["cost_vs_atr"]))
    print("=" * 118)


if __name__ == "__main__":
    main()
