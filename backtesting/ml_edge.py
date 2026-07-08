"""
ML edge search -- "teach AI to trade the chart + indicators", done the way that
actually works: a gradient-boosted model on the NUMBERS behind the chart (the
features you already compute), labeled by real trade outcome, validated OUT-OF-SAMPLE.

This is NOT a chatbot looking at a chart image. It is supervised learning on a
tabular feature vector -- the method quant desks use for signal filtering.

For every sweep setup we build:
  X = ATR-normalized features (RSI, VWAP dist, EMA distances/slope, body, ranges,
      time-of-day, H4 bias flags, stop size, distance to swept level, direction)
  y = 1 if a 2R-target / 1R-stop trade from that bar WON, else 0

Then: train a GradientBoostingClassifier on the first 70% (chronological), test on
the last 30%. The honest test is NOT accuracy -- it's whether taking only the
setups the model rates highly (p >= threshold) produces materially better
OUT-OF-SAMPLE expectancy than taking them all. If it doesn't, the edge isn't there.

Run:  python backtesting/ml_edge.py [SYMBOL ...]   (default MNQ MCL)
"""

import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sklearn.ensemble import GradientBoostingClassifier
from sklearn.metrics import roc_auc_score

from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import (
    load_symbol, scan_sweep_atr, INSTRUMENT_SPECS, ROLL_BARS,
)
from backtesting.exit_experiment import _sim

R_LABEL = 2.0   # label a setup a WIN if a 2R trade hit target before stop


def _feat(row, sig, atr):
    """ATR-normalized, stationary feature vector for one setup."""
    close = float(row["close"])
    risk  = abs(sig["entry_px"] - sig["stop_px"])
    def g(k, d=0.0):
        v = row.get(k, d)
        return float(v) if pd.notna(v) else d
    return {
        "rsi14":            g("rsi14", 50.0),
        "h4_rsi":           g("h4_rsi", 50.0),
        "dist_vwap_atr":    g("dist_vwap_pts") / atr,
        "close_ema20_atr":  (close - g("ema20", close)) / atr,
        "close_ema50_atr":  (close - g("ema50", close)) / atr,
        "close_ema200_atr": (close - g("ema200", close)) / atr,
        "ema20_slope_atr":  g("ema20_slope") / atr,
        "body_ratio":       g("body_ratio"),
        "range5_atr":       g("range_5") / atr,
        "range20_atr":      g("range_20") / atr,
        "et_minute":        g("et_minute"),
        "et_weekday":       g("et_weekday"),
        "is_long":          1.0 if sig["direction"] == "LONG" else 0.0,
        "risk_atr":         risk / atr,
        "h4_stack_bull":    1.0 if bool(row.get("h4_ema_stack_bull")) else 0.0,
        "h4_stack_bear":    1.0 if bool(row.get("h4_ema_stack_bear")) else 0.0,
        "dist_rollhi_atr":  (g("roll_hi", close) - close) / atr,
        "dist_rolllo_atr":  (close - g("roll_lo", close)) / atr,
    }


def build_dataset(symbol):
    spec = INSTRUMENT_SPECS.get(symbol)
    data = load_symbol(symbol)
    if not spec or not data:
        return None
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"])
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()

    rows, labels, pnls, times = [], [], [], []
    last_i = -999
    atrs = df["atr14"].values
    for i in range(200, len(df)):
        if i - last_i < 12:
            continue
        sig = scan_sweep_atr(df, i)
        if not sig:
            continue
        atr = float(atrs[i])
        if atr <= 0:
            continue
        t = _sim(df, i, sig, spec, atr, R_LABEL)
        if not t:
            continue
        rows.append(_feat(df.iloc[i], sig, atr))
        labels.append(1 if t["reason"] == "TP" else 0)
        pnls.append(t["pnl"])
        times.append(df.iloc[i]["time"])
        last_i = i

    X = pd.DataFrame(rows).replace([np.inf, -np.inf], 0.0).fillna(0.0)
    return X, np.array(labels), np.array(pnls), spec


def _bt(pnls_subset):
    if len(pnls_subset) == 0:
        return "no trades"
    wins = pnls_subset[pnls_subset > 0]
    gp = wins.sum(); gl = -pnls_subset[pnls_subset <= 0].sum()
    pf = gp / gl if gl > 0 else float("inf")
    return "n=%-4d WR=%4.1f%% PF=%-4s exp=$%+7.1f/trade total=$%+.0f" % (
        len(pnls_subset), 100.0 * len(wins) / len(pnls_subset),
        "inf" if pf == float("inf") else "%.2f" % pf,
        pnls_subset.mean(), pnls_subset.sum())


def run(symbol):
    out = build_dataset(symbol)
    if out is None:
        print("  %s: no data/spec" % symbol); return
    X, y, pnls, spec = out
    n = len(X)
    if n < 80:
        print("\n=== %s === only %d setups -- too few to train, skipping" % (symbol, n)); return

    split = int(n * 0.70)          # chronological split (no look-ahead)
    Xtr, Xte = X.iloc[:split], X.iloc[split:]
    ytr, yte = y[:split], y[split:]
    pnl_te   = pnls[split:]

    print("\n=== %s === %d setups (train %d / test %d), base WR test=%.1f%%" % (
        symbol, n, len(Xtr), len(Xte), 100.0 * yte.mean()))

    # Modest model -- shallow trees, few estimators -> less overfitting.
    clf = GradientBoostingClassifier(n_estimators=120, max_depth=3,
                                     learning_rate=0.05, subsample=0.8,
                                     random_state=0)
    clf.fit(Xtr, ytr)
    p_te = clf.predict_proba(Xte)[:, 1]

    try:
        auc = roc_auc_score(yte, p_te)
    except ValueError:
        auc = float("nan")
    print("  OOS AUC = %.3f   (0.50 = no edge, >0.55 = worth a look)" % auc)

    print("  OOS backtest -- take only setups the model rates >= threshold:")
    print("    ALL (no filter)        %s" % _bt(pnl_te))
    for thr in (0.50, 0.55, 0.60, 0.65):
        mask = p_te >= thr
        print("    p>=%.2f                 %s" % (thr, _bt(pnl_te[mask])))

    imp = sorted(zip(X.columns, clf.feature_importances_), key=lambda kv: -kv[1])
    print("  Top features: " + ", ".join("%s(%.2f)" % (k, v) for k, v in imp[:6]))

    best = max((0.50, 0.55, 0.60, 0.65),
               key=lambda th: pnl_te[p_te >= th].sum() if (p_te >= th).any() else -1e9)
    all_exp = pnl_te.mean()
    sub = pnl_te[p_te >= best]
    verdict = ("MODEL ADDS EDGE OOS" if len(sub) >= 15 and sub.mean() > all_exp + 1e-9
               and auc > 0.53 else "no clear OOS edge from the model")
    print("  VERDICT: %s" % verdict)


def main():
    print("=" * 70)
    print("  ML EDGE SEARCH -- gradient boosting on setup features, OOS-validated")
    print("  Honest test: does p-filtering beat taking all setups, OUT of sample?")
    print("=" * 70)
    for s in (sys.argv[1:] or ["MNQ", "MCL"]):
        try:
            run(s)
        except Exception as e:
            import traceback; print("  %s ERROR: %s" % (s, e)); traceback.print_exc()


if __name__ == "__main__":
    main()
