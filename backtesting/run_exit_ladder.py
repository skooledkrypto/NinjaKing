"""
run_exit_ladder.py -- can we get a 60%+ WIN RATE with positive expectancy?

Connor's goal: WR above 60% with high frequency. Physics of the trade-off: the
tighter the target, the higher the WR and the lower the R multiple -- profit only
survives if WR rises faster than payoff shrinks (and costs stay constant per
trade, so tight targets pay proportionally MORE cost).

This tests the ladder honestly on the strict sweep (all 8 roots, real micro
costs): targets 1.0R / 1.5R / 2.0R / 3.0R from the SAME setups, each with the
validated 2.0x stop. For each target we also test the ML second-opinion gate
(GBM, walk-forward, top-40% train-only threshold) -- the gate lifted WR
40% -> 47.5% at 3R, so the question is whether target 1.0-1.5R + ML gets to 60%
WITHOUT going negative.

Run:  python backtesting/run_exit_ladder.py
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sklearn.ensemble import GradientBoostingClassifier

from data.databento_futures import load_futures
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import scan_sweep_atr, ROLL_BARS
from backtesting.run_cost_realism_screen import SPECS

SPECS.setdefault("GC", dict(tick=0.10, pv=100.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("HG", dict(tick=0.0005, pv=25000.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("SI", dict(tick=0.005, pv=1000.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("NQ", dict(tick=0.25, pv=20.0, comm=4.0, spread_ticks=1, slip_ticks=1))

MICRO_PV = {"CL": 100.0, "YM": 0.50, "RTY": 5.0, "GC": 10.0,
            "HG": 2500.0, "SI": 1000.0, "ES": 5.0, "NQ": 2.0}
MICRO_COMM = 1.40
ROOTS = ["CL", "YM", "RTY", "GC", "HG", "SI", "ES", "NQ"]
STOP_SCALE = 2.0
TARGETS = [1.0, 1.5, 2.0, 3.0]
COOLDOWN = 12


def build(root):
    data = load_futures(root)
    if data is None:
        return None
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
    sp = SPECS[root]
    cost = (sp["spread_ticks"] + sp["slip_ticks"]) * sp["tick"] + MICRO_COMM / MICRO_PV[root]
    times = df["time"].values if "time" in df.columns else df.index.values
    highs, lows, closes, atrs = df["high"].values, df["low"].values, df["close"].values, df["atr14"].values

    rows, last_i = [], -999
    for i in range(200, len(df)):
        if i - last_i < COOLDOWN:
            continue
        sig = scan_sweep_atr(df, i)
        if not sig or atrs[i] <= 0:
            continue
        atr = float(atrs[i])
        d = sig["direction"]; entry = float(sig["entry_px"])
        base = abs(entry - float(sig["stop_px"]))
        if base <= 0:
            continue
        risk = base * STOP_SCALE
        stop = entry - risk if d == "LONG" else entry + risk
        rec = {"time": pd.Timestamp(times[i]), "root": root}
        # simulate every target from the same entry bar
        for rt in TARGETS:
            tp = entry + rt * risk if d == "LONG" else entry - rt * risk
            end = min(len(df), i + 1 + int(60 * max(1.0, rt / 2.0)))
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
            rec["r_%g" % rt] = float((gross - cost) / risk)
        row = df.iloc[i]
        close = float(row["close"])

        def g(k, dflt=0.0):
            v = row.get(k, dflt)
            return float(v) if pd.notna(v) else dflt
        rec.update({
            "rsi14": g("rsi14", 50.0), "dist_vwap_atr": g("dist_vwap_pts") / atr,
            "close_ema20_atr": (close - g("ema20", close)) / atr,
            "close_ema50_atr": (close - g("ema50", close)) / atr,
            "close_ema200_atr": (close - g("ema200", close)) / atr,
            "ema20_slope_atr": g("ema20_slope_pts_per_bar") / atr,
            "body_ratio": g("body_ratio"), "range5_atr": g("range_5") / atr,
            "range20_atr": g("range_20") / atr, "et_minute": g("et_minute"),
            "et_weekday": g("et_weekday"), "is_long": 1.0 if d == "LONG" else 0.0,
            "risk_atr": risk / atr,
            "h4_stack_bull": 1.0 if bool(row.get("h4_ema_stack_bull")) else 0.0,
            "h4_stack_bear": 1.0 if bool(row.get("h4_ema_stack_bear")) else 0.0,
            "inst": float(ROOTS.index(root)),
        })
        rows.append(rec)
        last_i = i
    return pd.DataFrame(rows)


def stats(rs, months):
    rs = np.asarray(rs, dtype=float)
    if len(rs) < 10:
        return "n=%d (too few)" % len(rs)
    sd = rs.std(ddof=1)
    t = rs.mean() / (sd / np.sqrt(len(rs))) if sd > 0 else 0.0
    return ("n=%-5d %5.1f/mo WR=%4.1f%% exp=%+.3fR t=%+.2f"
            % (len(rs), len(rs) / months, 100.0 * (rs > 0).mean(), rs.mean(), t))


def main():
    frames = []
    for root in ROOTS:
        ds = build(root)
        if ds is not None and not ds.empty:
            frames.append(ds)
            print("  %s: %d setups" % (root, len(ds)))
    data = pd.concat(frames).sort_values("time").reset_index(drop=True)
    months = (data["time"].iloc[-1] - data["time"].iloc[0]).days / 30.44
    feats = [c for c in data.columns if not c.startswith("r_") and c not in ("time", "root")]

    print("\n" + "=" * 100)
    print("  EXIT LADDER x ML GATE (strict sweep, 8 roots, %d setups, %.0f months)" % (len(data), months))
    print("=" * 100)
    n = len(data)
    edges = np.array_split(np.arange(n), 6)
    oos_months = months * 5.0 / 6.0
    for rt in TARGETS:
        col = "r_%g" % rt
        pooled_all, pooled_ml, fp_all, fp_ml = [], [], 0, 0
        for k in range(1, 6):
            tr, te = data.iloc[:edges[k][0]], data.iloc[edges[k]]
            model = GradientBoostingClassifier(n_estimators=200, max_depth=3,
                                               learning_rate=0.05, random_state=42)
            model.fit(tr[feats], (tr[col] > 0).astype(int))
            p_tr = model.predict_proba(tr[feats])[:, 1]
            p_te = model.predict_proba(te[feats])[:, 1]
            thr = np.quantile(p_tr, 0.60)
            pooled_all.append(te[col].values)
            pooled_ml.append(te.loc[p_te >= thr, col].values)
            fp_all += int(te[col].sum() > 0)
            fp_ml += int(te.loc[p_te >= thr, col].sum() > 0)
        a = np.concatenate(pooled_all); m = np.concatenate(pooled_ml)
        print("  target %.1fR:" % rt)
        print("    all setups   : %s folds+=%d/5" % (stats(a, oos_months), fp_all))
        print("    + ML top40%%  : %s folds+=%d/5" % (stats(m, oos_months), fp_ml))
    print("\n  Read: the config Connor wants is WR>=60%% AND exp>0 AND t>1.5. If no row")
    print("  achieves it, the honest answer is that 60%%+ WR does not exist on this edge")
    print("  after costs -- the eval is passed on expectancy + drawdown, not WR.")


if __name__ == "__main__":
    main()
