"""
Walk-forward validation of the seed edge  (Phase 1 of the hybrid).

The single-split backtest that gave MCL "PF 9.4" was a cherry-picked mirage. This
does it the way the research demands so we can trust the seed edge the whole hybrid
will sit on:

  * K sequential EXPANDING-window folds (each fold is pure out-of-sample).
  * An EMBARGO gap between train and test (labels look forward -> no leakage).
  * The ML filter's probability THRESHOLD is chosen on TRAIN ONLY (no OOS peeking).
  * Reports BOTH the raw sweep edge and the ML-filtered/-sized edge, per fold and
    pooled, with a significance t-stat and the fraction of folds that were positive.

A real edge is POSITIVE IN MOST FOLDS with a pooled t-stat that isn't noise -- not
one lucky window. Modest and consistent beats spectacular and fragile.

Run:  python backtesting/walk_forward.py [SYMBOL ...]   (default MNQ MCL)
"""

import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sklearn.ensemble import GradientBoostingClassifier

from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import (
    load_symbol, scan_sweep_atr, INSTRUMENT_SPECS, ROLL_BARS,
)
from backtesting.exit_experiment import _sim
from backtesting.ml_edge import _feat

K_FOLDS  = 5
EMBARGO  = 3      # setups skipped between train and test (label look-ahead guard)
R_TARGET = 2.0
MIN_TRAIN = 60    # need this many train setups to fit the ML filter


def _metrics(pnl):
    pnl = np.asarray(pnl, dtype=float)
    if len(pnl) == 0:
        return dict(n=0, wr=0, pf=0, exp=0, total=0, t=0.0)
    wins = pnl[pnl > 0]
    gl = -pnl[pnl <= 0].sum()
    pf = wins.sum() / gl if gl > 0 else float("inf")
    sd = pnl.std(ddof=1) if len(pnl) > 1 else 0.0
    t = (pnl.mean() / (sd / np.sqrt(len(pnl)))) if sd > 0 else 0.0
    return dict(n=len(pnl), wr=100.0 * len(wins) / len(pnl), pf=pf,
                exp=pnl.mean(), total=pnl.sum(), t=t)


def _fmt(tag, m):
    pf = "inf" if m["pf"] == float("inf") else "%.2f" % m["pf"]
    return "%-10s n=%-4d WR=%4.1f%% PF=%-5s exp=$%+7.1f total=$%+-8.0f t=%+.2f" % (
        tag, m["n"], m["wr"], pf, m["exp"], m["total"], m["t"])


def run(symbol):
    spec = INSTRUMENT_SPECS[symbol]
    data = load_symbol(symbol)
    if not spec or not data:
        print("  %s: no data" % symbol); return
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"])
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()

    # Chronological setup list.
    feats, pnls, wins = [], [], []
    last_i = -999
    atrs = df["atr14"].values
    for i in range(200, len(df)):
        if i - last_i < 12:
            continue
        sig = scan_sweep_atr(df, i)
        if not sig or atrs[i] <= 0:
            continue
        t = _sim(df, i, sig, spec, float(atrs[i]), R_TARGET)
        if not t:
            continue
        feats.append(_feat(df.iloc[i], sig, float(atrs[i])))
        pnls.append(t["pnl"]); wins.append(1 if t["reason"] == "TP" else 0)
        last_i = i

    X = pd.DataFrame(feats).replace([np.inf, -np.inf], 0.0).fillna(0.0)
    pnls = np.array(pnls); wins = np.array(wins)
    n = len(X)
    if n < K_FOLDS * 20:
        print("\n=== %s === only %d setups -- too few for %d folds" % (symbol, n, K_FOLDS)); return

    print("\n=== %s === %d sweep setups over %s -> %s" % (
        symbol, n, data["span"][0], data["span"][1]))

    fold_edges = np.array_split(np.arange(n), K_FOLDS + 1)  # first chunk = initial train
    raw_oos, ml_oos = [], []
    fold_pos_raw, fold_pos_ml = 0, 0
    nfolds = 0

    for k in range(1, K_FOLDS + 1):
        test_idx = fold_edges[k]
        train_end = test_idx[0] - EMBARGO
        if train_end < MIN_TRAIN:
            continue
        nfolds += 1
        tr = np.arange(0, train_end)
        te = test_idx

        raw_fold = pnls[te]
        raw_oos.append(raw_fold)
        if raw_fold.sum() > 0:
            fold_pos_raw += 1

        # ML filter: train, choose threshold on TRAIN, apply to TEST (size unchanged
        # here -- we test the FILTER edge; sizing comes later).
        clf = GradientBoostingClassifier(n_estimators=120, max_depth=3,
                                         learning_rate=0.05, subsample=0.8, random_state=0)
        clf.fit(X.iloc[tr], wins[tr])
        p_tr = clf.predict_proba(X.iloc[tr])[:, 1]
        best_thr, best_exp = 0.50, -1e18
        for thr in (0.45, 0.50, 0.55, 0.60):
            m = pnls[tr][p_tr >= thr]
            if len(m) >= 10 and m.mean() > best_exp:
                best_exp, best_thr = m.mean(), thr
        p_te = clf.predict_proba(X.iloc[te])[:, 1]
        ml_fold = pnls[te][p_te >= best_thr]
        ml_oos.append(ml_fold)
        if ml_fold.sum() > 0:
            fold_pos_ml += 1

        print("  fold %d: train=%d test=%d thr=%.2f | RAW %s | ML %s" % (
            k, len(tr), len(te), best_thr,
            _fmt("", _metrics(raw_fold)).strip(), _fmt("", _metrics(ml_fold)).strip()))

    raw_all = np.concatenate(raw_oos) if raw_oos else np.array([])
    ml_all  = np.concatenate(ml_oos) if ml_oos else np.array([])
    print("  " + "-" * 64)
    print("  POOLED " + _fmt("RAW sweep", _metrics(raw_all)))
    print("         " + _fmt("ML-filter", _metrics(ml_all)))
    print("  folds positive: RAW %d/%d   ML %d/%d" % (fold_pos_raw, nfolds, fold_pos_ml, nfolds))

    def _robust(all_pnl, fold_pos):
        m = _metrics(all_pnl)
        return (m["n"] >= 40 and fold_pos >= max(3, int(0.66 * nfolds)) and
                m["total"] > 0 and m["t"] > 1.5)
    rr, rm = _robust(raw_all, fold_pos_raw), _robust(ml_all, fold_pos_ml)
    print("  VERDICT: RAW sweep %s | ML filter %s" % (
        "ROBUST seed edge" if rr else "not robust",
        "adds robust edge" if rm else "no robust add"))


def main():
    print("=" * 74)
    print("  WALK-FORWARD VALIDATION -- %d expanding folds, embargo=%d, train-only thresholds" % (
        K_FOLDS, EMBARGO))
    print("  Real edge = positive in MOST folds + pooled t>1.5. Not one lucky window.")
    print("=" * 74)
    for s in (sys.argv[1:] or ["MNQ", "MCL"]):
        try:
            run(s)
        except Exception as e:
            import traceback; print("  %s ERROR: %s" % (s, e)); traceback.print_exc()


if __name__ == "__main__":
    main()
