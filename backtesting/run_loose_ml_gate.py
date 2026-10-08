"""
run_loose_ml_gate.py -- Connor's "loose cannon + AI gate" hypothesis, tested honestly.

THE IDEA: instead of strict mechanical gates (H4 bias + tight wick/displacement)
that only fire ~34x/month, run a LOOSE scanner that fires several times more often,
and let a trained model decide WHICH of those loose signals actually fire.

This is the backtestable version of "AI reads the chart and dictates when to
shoot": a gradient-boosted model on the numbers behind the chart (same features
ml_edge.py used), trained on past outcomes, walk-forward validated. If model-gated
loose signals beat (a) taking all loose signals and (b) the existing strict
mechanical gate, the concept is real -- and the gate could later be an LLM,
an ML model, or both.

LOOSE SCANNER (a priori, deliberately permissive):
  - same rolling-extreme sweep structure, kill zones, 1.6xATR stop cap
  - wick clearance >= 0.02*ATR (vs 0.10 strict)
  - displacement >= 0.10*ATR (vs 0.35 strict)
  - NO H4 bias requirement (H4 flags become model FEATURES instead of a hard gate)
  - cooldown 6 bars (vs 12)
Exit = the validated 2.0x stop / 3R target, real micro costs.

WALK-FORWARD: pooled across 8 roots chronologically, 5 expanding-window folds,
model threshold = top-40% (and top-20%) of TRAIN probabilities only. Baselines:
all-loose, and the H4-aligned strict-displacement subset (the mechanical gate).

Run:  python backtesting/run_loose_ml_gate.py
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sklearn.ensemble import GradientBoostingClassifier
from sklearn.metrics import roc_auc_score

from data.databento_futures import load_futures
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import ROLL_BARS
from backtesting.run_cost_realism_screen import SPECS

SPECS.setdefault("GC", dict(tick=0.10, pv=100.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("HG", dict(tick=0.0005, pv=25000.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("SI", dict(tick=0.005, pv=5000.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("NQ", dict(tick=0.25, pv=20.0, comm=4.0, spread_ticks=1, slip_ticks=1))

MICRO_PV = {"CL": 100.0, "YM": 0.50, "RTY": 5.0, "GC": 10.0,
            "HG": 2500.0, "SI": 1000.0, "ES": 5.0, "NQ": 2.0}
MICRO_COMM = 1.40
ROOTS = ["CL", "YM", "RTY", "GC", "HG", "SI", "ES", "NQ"]

# Loose gates (a priori -- NOT tuned)
WICK_L, DISP_L, STOP_CAP, LOOKBACK, COOLDOWN = 0.02, 0.10, 1.60, 3, 6
STOP_SCALE, R_TARGET = 2.0, 3.0
STRICT_DISP = 0.35   # for the mechanical-baseline flag


def loose_scan(row, win_hi, win_lo, atr):
    """Loose sweep candidate: same structure as scan_sweep_atr minus the H4 gate."""
    pdh = row["roll_hi"] if pd.notna(row.get("roll_hi", np.nan)) else np.nan
    pdl = row["roll_lo"] if pd.notna(row.get("roll_lo", np.nan)) else np.nan
    close = float(row["close"])
    if pd.notna(pdh) and win_hi >= pdh + WICK_L * atr and close < pdh:
        d, ext = "SHORT", win_hi
    elif pd.notna(pdl) and win_lo <= pdl - WICK_L * atr and close > pdl:
        d, ext = "LONG", win_lo
    else:
        return None
    disp = (close - ext) if d == "LONG" else (ext - close)
    if disp < DISP_L * atr:
        return None
    stop = ext - 0.50 * atr if d == "LONG" else ext + 0.50 * atr
    risk = abs(close - stop)
    if risk <= 0 or risk > STOP_CAP * atr:
        return None
    return dict(direction=d, entry_px=close, stop_px=stop, disp_atr=disp / atr)


def build_dataset(root):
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
    kz = df["is_kill_zone"].values
    max_bars = int(60 * max(1.0, R_TARGET / 2.0))

    rows, last_i = [], -999
    for i in range(200, len(df)):
        if not kz[i] or i - last_i < COOLDOWN or atrs[i] <= 0:
            continue
        atr = float(atrs[i])
        win_hi = float(highs[max(0, i - LOOKBACK):i + 1].max())
        win_lo = float(lows[max(0, i - LOOKBACK):i + 1].min())
        row = df.iloc[i]
        sig = loose_scan(row, win_hi, win_lo, atr)
        if not sig:
            continue
        d = sig["direction"]; entry = sig["entry_px"]
        risk = abs(entry - sig["stop_px"]) * STOP_SCALE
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
        r_net = (gross - cost) / risk
        close = float(row["close"])

        def g(k, dflt=0.0):
            v = row.get(k, dflt)
            return float(v) if pd.notna(v) else dflt

        h4_bull, h4_bear = bool(row.get("tf_h4_bullish")), bool(row.get("tf_h4_bearish"))
        h4_aligned = (d == "LONG" and h4_bull) or (d == "SHORT" and h4_bear)
        rows.append({
            "time": pd.Timestamp(times[i]), "root": root, "r_net": float(r_net),
            "mech_pass": bool(h4_aligned and sig["disp_atr"] >= STRICT_DISP),
            # --- features ---
            "rsi14": g("rsi14", 50.0), "dist_vwap_atr": g("dist_vwap_pts") / atr,
            "close_ema20_atr": (close - g("ema20", close)) / atr,
            "close_ema50_atr": (close - g("ema50", close)) / atr,
            "close_ema200_atr": (close - g("ema200", close)) / atr,
            "ema20_slope_atr": g("ema20_slope_pts_per_bar") / atr,
            "body_ratio": g("body_ratio"), "range5_atr": g("range_5") / atr,
            "range20_atr": g("range_20") / atr, "et_minute": g("et_minute"),
            "et_weekday": g("et_weekday"), "is_long": 1.0 if d == "LONG" else 0.0,
            "risk_atr": risk / atr, "disp_atr": sig["disp_atr"],
            "h4_bull": 1.0 if h4_bull else 0.0, "h4_bear": 1.0 if h4_bear else 0.0,
            "h4_stack_bull": 1.0 if bool(row.get("h4_ema_stack_bull")) else 0.0,
            "h4_stack_bear": 1.0 if bool(row.get("h4_ema_stack_bear")) else 0.0,
            "inst": float(ROOTS.index(root)),
        })
        last_i = i
    return pd.DataFrame(rows)


def stats(rs, months):
    rs = np.asarray(rs, dtype=float)
    if len(rs) < 2:
        return "n=%d (too few)" % len(rs)
    sd = rs.std(ddof=1)
    t = rs.mean() / (sd / np.sqrt(len(rs))) if sd > 0 else 0.0
    return ("n=%-5d %5.1f/mo WR=%4.1f%% exp=%+.3fR t=%+.2f"
            % (len(rs), len(rs) / months, 100.0 * (rs > 0).mean(), rs.mean(), t))


def main():
    frames = []
    for root in ROOTS:
        ds = build_dataset(root)
        if ds is None or ds.empty:
            print("  %s: no data" % root); continue
        print("  %s: %d loose candidates" % (root, len(ds)))
        frames.append(ds)
    data = pd.concat(frames).sort_values("time").reset_index(drop=True)
    months = (data["time"].iloc[-1] - data["time"].iloc[0]).days / 30.44
    feats = [c for c in data.columns if c not in ("time", "root", "r_net", "mech_pass")]

    print("\n" + "=" * 100)
    print("  LOOSE-CANNON + ML GATE: pooled %d candidates over %.0f months (8 roots)" % (len(data), months))
    print("=" * 100)
    print("  BASELDINES (full sample):")
    print("    all-loose        : %s" % stats(data["r_net"], months))
    print("    mechanical gate  : %s" % stats(data.loc[data["mech_pass"], "r_net"], months))

    # 5 expanding-window walk-forward folds on the pooled chronological stream
    n = len(data)
    edges = np.array_split(np.arange(n), 6)
    pooled = {"loose": [], "mech": [], "ml40": [], "ml20": [], "ml40+mech": []}
    fold_pos = {k: 0 for k in pooled}
    aucs = []
    for k in range(1, 6):
        tr = data.iloc[:edges[k][0]]
        te = data.iloc[edges[k]]
        y_tr = (tr["r_net"] > 0).astype(int)
        model = GradientBoostingClassifier(n_estimators=200, max_depth=3,
                                           learning_rate=0.05, random_state=42)
        model.fit(tr[feats], y_tr)
        p_tr = model.predict_proba(tr[feats])[:, 1]
        p_te = model.predict_proba(te[feats])[:, 1]
        y_te = (te["r_net"] > 0).astype(int)
        if y_te.nunique() > 1:
            aucs.append(roc_auc_score(y_te, p_te))
        thr40 = np.quantile(p_tr, 0.60)   # keep top 40% (threshold from TRAIN only)
        thr20 = np.quantile(p_tr, 0.80)   # keep top 20%
        sel = {
            "loose": te["r_net"].values,
            "mech": te.loc[te["mech_pass"], "r_net"].values,
            "ml40": te.loc[p_te >= thr40, "r_net"].values,
            "ml20": te.loc[p_te >= thr20, "r_net"].values,
            "ml40+mech": te.loc[(p_te >= thr40) & te["mech_pass"], "r_net"].values,
        }
        for key, v in sel.items():
            pooled[key].append(v)
            fold_pos[key] += int(np.sum(v) > 0)

    oos_months = months * 5.0 / 6.0
    print("\n  WALK-FORWARD OOS (5 expanding folds, thresholds train-only; OOS AUC=%.3f):"
          % (float(np.mean(aucs)) if aucs else float("nan")))
    for key in ("loose", "mech", "ml40", "ml20", "ml40+mech"):
        v = np.concatenate(pooled[key])
        print("    %-10s : %s folds+=%d/5" % (key, stats(v, oos_months), fold_pos[key]))

    # 2026-only slice of the pooled OOS (the regime that matters)
    cut = pd.Timestamp("2026-01-01")
    oos_all = data.iloc[np.concatenate([edges[k] for k in range(1, 6)])]
    print("\n  2026-ONLY subsets (from pooled OOS window):")
    m26 = (data["time"].iloc[-1] - cut).days / 30.44
    sub = oos_all[oos_all["time"] >= cut]
    print("    all-loose        : %s" % stats(sub["r_net"], m26))
    print("    mechanical gate  : %s" % stats(sub.loc[sub["mech_pass"], "r_net"], m26))
    print("\n  Verdict bar: ml gate must BEAT the mechanical gate's OOS expectancy at")
    print("  comparable-or-higher frequency, t>1.5, folds+>=3/5 -- else the idea stays dead.")


if __name__ == "__main__":
    main()
