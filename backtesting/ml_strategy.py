"""
Standalone ML prediction strategy  (AI analyzes -> predicts -> sizes, per bar).

This is NOT the sweep + a filter. It is a from-scratch, high-frequency AI strategy:
at every kill-zone bar the model looks at the feature vector (the chart+indicators
as numbers), predicts the probability that a fixed-R trade wins in each direction,
and if its conviction clears a threshold it takes that direction and SIZES by the
conviction. Trained on the first 70% (chronological), validated OOS on the last 30%,
with realistic ATR-relative costs (spread + slippage + commission).

The honest test: does the OOS book have positive expectancy AFTER costs at a
frequency worth trading? High frequency amplifies cost drag, so a thin edge will
show up here as a loser -- which is the point.

Run:  python backtesting/ml_strategy.py [SYMBOL ...]   (default MNQ MCL)
"""

import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sklearn.ensemble import GradientBoostingClassifier
from sklearn.metrics import roc_auc_score

from backtesting.strategy_research import precompute_indicators, RISK_PCT, STARTING_BALANCE
from backtesting.run_multi_instrument import (
    load_symbol, INSTRUMENT_SPECS, ROLL_BARS, SLIP_ATR_FRAC, SPREAD_ATR_FRAC,
)

R_TARGET = 2.0    # fixed target in R (stop = 1 ATR)
MAX_BARS = 24     # trade must resolve within ~2h
COOLDOWN = 6      # bars to wait after an exit before a new entry


def _feat(row, is_long):
    close = float(row["close"])
    atr = float(row["atr14"])
    def g(k, d=0.0):
        v = row.get(k, d); return float(v) if pd.notna(v) else d
    return {
        "rsi14": g("rsi14", 50), "h4_rsi": g("h4_rsi", 50),
        "dist_vwap_atr": g("dist_vwap_pts") / atr,
        "close_ema20_atr": (close - g("ema20", close)) / atr,
        "close_ema50_atr": (close - g("ema50", close)) / atr,
        "close_ema200_atr": (close - g("ema200", close)) / atr,
        "ema20_slope_atr": g("ema20_slope") / atr,
        "body_ratio": g("body_ratio"),
        "range5_atr": g("range_5") / atr, "range20_atr": g("range_20") / atr,
        "et_minute": g("et_minute"), "et_weekday": g("et_weekday"),
        "dist_rollhi_atr": (g("roll_hi", close) - close) / atr,
        "dist_rolllo_atr": (close - g("roll_lo", close)) / atr,
        "h4_stack_bull": 1.0 if bool(row.get("h4_ema_stack_bull")) else 0.0,
        "h4_stack_bear": 1.0 if bool(row.get("h4_ema_stack_bear")) else 0.0,
        "is_long": 1.0 if is_long else 0.0,
    }


def _outcome(df, i, is_long, atr):
    """Fixed stop=1 ATR, target=R_TARGET ATR. Return (win, pnl_per_1contract_pts)."""
    entry = float(df.iloc[i]["close"])
    stop  = entry - atr if is_long else entry + atr
    tp    = entry + R_TARGET * atr if is_long else entry - R_TARGET * atr
    end = min(len(df), i + 1 + MAX_BARS)
    for j in range(i + 1, end):
        bh, bl = float(df.iloc[j]["high"]), float(df.iloc[j]["low"])
        if is_long:
            if bl <= stop: return 0, -atr
            if bh >= tp:   return 1, R_TARGET * atr
        else:
            if bh >= stop: return 0, -atr
            if bl <= tp:   return 1, R_TARGET * atr
    exitp = float(df.iloc[min(end - 1, len(df) - 1)]["close"])
    pts = (exitp - entry) if is_long else (entry - exitp)
    return (1 if pts > 0 else 0), pts


def build(df):
    rows, ys, idxs, longs = [], [], [], []
    atrs = df["atr14"].values
    kz = df["is_kill_zone"].values
    for i in range(200, len(df) - MAX_BARS - 1):
        if not kz[i] or atrs[i] <= 0:
            continue
        for is_long in (True, False):
            win, _ = _outcome(df, i, is_long, float(atrs[i]))
            rows.append(_feat(df.iloc[i], is_long)); ys.append(win)
            idxs.append(i); longs.append(is_long)
    X = pd.DataFrame(rows).replace([np.inf, -np.inf], 0.0).fillna(0.0)
    return X, np.array(ys), np.array(idxs), np.array(longs)


def run(symbol):
    spec = INSTRUMENT_SPECS[symbol]
    data = load_symbol(symbol)
    if not spec or not data:
        print("  %s: no data" % symbol); return
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"])
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()

    X, y, idxs, longs = build(df)
    n = len(X)
    split_i = int(df.__len__() * 0.70)   # split by BAR index (chronological)
    tr = idxs < split_i
    te = ~tr
    if tr.sum() < 200 or te.sum() < 100:
        print("  %s: too few samples" % symbol); return

    clf = GradientBoostingClassifier(n_estimators=150, max_depth=3,
                                     learning_rate=0.05, subsample=0.8, random_state=0)
    clf.fit(X[tr], y[tr])
    p_all = clf.predict_proba(X)[:, 1]
    try:
        auc = roc_auc_score(y[te], p_all[te])
    except ValueError:
        auc = float("nan")

    # Test-window months (kill-zone bars only span part of the day)
    test_days = df.iloc[split_i:]["et_date"].nunique() if "et_date" in df else 250
    months = max(test_days / 21.0, 0.1)

    print("\n=== %s === samples=%d (train %d / test %d)  OOS AUC=%.3f" % (
        symbol, n, tr.sum(), te.sum(), auc))

    # Per-bar decision: for each test bar, both directions have a row; pick the
    # higher-probability direction; enter if it clears the threshold; size by
    # conviction; respect non-overlap + cooldown; cost-model the fill.
    # Index rows by (bar_i, is_long) -> p
    pmap = {}
    for k in range(n):
        if te[k]:
            pmap[(int(idxs[k]), bool(longs[k]))] = p_all[k]

    spread_f, slip_f = SPREAD_ATR_FRAC, SLIP_ATR_FRAC
    pv = spec["point_value"]; comm = spec["commission_rt"]
    atrs = df["atr14"].values

    for thr in (0.55, 0.60, 0.65):
        trades = []
        busy_until = -1
        for i in range(split_i, len(df) - MAX_BARS - 1):
            if i <= busy_until:
                continue
            pl = pmap.get((i, True)); ps = pmap.get((i, False))
            if pl is None and ps is None:
                continue
            is_long = (pl or 0) >= (ps or 0)
            p = pl if is_long else ps
            if p is None or p < thr:
                continue
            atr = float(atrs[i])
            entry = float(df.iloc[i]["close"])
            fill = entry + (spread_f + slip_f) * atr if is_long else entry - (spread_f + slip_f) * atr
            stop = entry - atr if is_long else entry + atr
            risk = abs(fill - stop)
            base = int(max(0, (STARTING_BALANCE * RISK_PCT) // (risk * pv)))
            conviction = min(1.0, (p - 0.5) / 0.2)     # 0 at p=0.5, 1 at p>=0.7
            contracts = max(1, min(5, int(round(base * (0.4 + 0.6 * conviction)))))
            # walk to exit
            tp = fill + R_TARGET * risk if is_long else fill - R_TARGET * risk
            exitp, reason, jx = stop, "STOP", i + MAX_BARS
            for j in range(i + 1, min(len(df), i + 1 + MAX_BARS)):
                bh, bl = float(df.iloc[j]["high"]), float(df.iloc[j]["low"])
                if is_long:
                    if bl <= stop: exitp, jx = stop, j; break
                    if bh >= tp:   exitp, reason, jx = tp, "TP", j; break
                else:
                    if bh >= stop: exitp, jx = stop, j; break
                    if bl <= tp:   exitp, reason, jx = tp, "TP", j; break
            else:
                exitp = float(df.iloc[min(i + MAX_BARS, len(df) - 1)]["close"]); reason = "FLAT"
            gross = (exitp - fill - spread_f * atr) * contracts * pv if is_long \
                    else (fill - exitp - spread_f * atr) * contracts * pv
            net = gross - contracts * comm
            trades.append(net)
            busy_until = jx + COOLDOWN

        if not trades:
            print("  thr>=%.2f  no trades" % thr); continue
        t = np.array(trades)
        wins = t[t > 0]
        pf = wins.sum() / -t[t <= 0].sum() if (t <= 0).any() and -t[t <= 0].sum() > 0 else float("inf")
        print("  thr>=%.2f  trades=%-4d (%4.1f/mo)  WR=%4.1f%%  PF=%-4s  exp=$%+6.1f  total=$%+.0f" % (
            thr, len(t), len(t) / months, 100.0 * len(wins) / len(t),
            "inf" if pf == float("inf") else "%.2f" % pf, t.mean(), t.sum()))

    imp = sorted(zip(X.columns, clf.feature_importances_), key=lambda kv: -kv[1])
    print("  top features: " + ", ".join("%s(%.2f)" % (k, v) for k, v in imp[:6]))
    print("  (OOS, cost-modeled. AUC~0.50 or negative total => no edge, as expected for most.)")


def main():
    print("=" * 72)
    print("  STANDALONE ML PREDICTION STRATEGY -- predict+size per bar, OOS+costs")
    print("=" * 72)
    for s in (sys.argv[1:] or ["MNQ", "MCL"]):
        try:
            run(s)
        except Exception as e:
            import traceback; print("  %s ERROR: %s" % (s, e)); traceback.print_exc()


if __name__ == "__main__":
    main()
