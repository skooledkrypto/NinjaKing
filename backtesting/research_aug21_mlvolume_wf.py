"""
research_aug21_mlvolume_wf.py -- Deliverable 1: extended walk-forward of the
high-volume loose-scanner + ML gate, with the FINAL fold testing 2026-06-01 ->
2026-08-21 (the current regime). Expanding time-based folds; every threshold is
a quantile of TRAIN probabilities only. No look-ahead anywhere.

Variants per fold:
  loose      all loose candidates (baseline)
  ml40/30/20/10  ML gate keeps top-X% of train-probability distribution
  mech       mechanical gate only (H4-aligned + disp>=0.35 ATR)
  mech+ml40  mechanical gate AND ML top-40 (the July winner)

Run:  python backtesting/research_aug21_mlvolume_wf.py
ASCII only.
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sklearn.ensemble import GradientBoostingClassifier
from sklearn.metrics import roc_auc_score

from backtesting.research_aug21_mlvolume_data import load_candidates, BASE_FEATS

# Expanding walk-forward: train = everything before test-window start.
TEST_WINDOWS = [
    ("2024-08-01", "2025-01-01"),
    ("2025-01-01", "2025-06-01"),
    ("2025-06-01", "2025-12-01"),
    ("2025-12-01", "2026-06-01"),
    ("2026-06-01", "2026-08-22"),   # FINAL fold: the money question
]
BASE_PARAMS = dict(n_estimators=200, max_depth=3, learning_rate=0.05, random_state=42)
QUANTS = {"ml40": 0.60, "ml30": 0.70, "ml20": 0.80, "ml10": 0.90}
ORDER = ["loose", "ml40", "ml30", "ml20", "ml10", "mech", "mech+ml40"]


def fold_frames(data):
    """Yield (k, train_df, test_df, months) for each expanding fold."""
    t_end_data = data["time"].max()
    for k, (ts, te) in enumerate(TEST_WINDOWS, 1):
        ts, te = pd.Timestamp(ts), pd.Timestamp(te)
        tr = data[data["time"] < ts]
        tst = data[(data["time"] >= ts) & (data["time"] < te)]
        real_end = min(te, t_end_data + pd.Timedelta(minutes=5))
        months = (real_end - ts).days / 30.44
        yield k, tr, tst, months


def run_fold(tr, te, feats, params, quants=QUANTS):
    """Fit on train, return dict variant -> selected r_net array, plus AUC."""
    y_tr = (tr["r_net"] > 0).astype(int)
    model = GradientBoostingClassifier(**params)
    model.fit(tr[feats], y_tr)
    p_tr = model.predict_proba(tr[feats])[:, 1]
    p_te = model.predict_proba(te[feats])[:, 1]
    y_te = (te["r_net"] > 0).astype(int)
    auc = roc_auc_score(y_te, p_te) if y_te.nunique() > 1 else float("nan")
    sel = {"loose": np.ones(len(te), dtype=bool),
           "mech": te["mech_pass"].values}
    for name, q in quants.items():
        thr = np.quantile(p_tr, q)
        sel[name] = p_te >= thr
    sel["mech+ml40"] = sel["mech"] & sel["ml40"]
    out = {name: te.loc[m, "r_net"].values for name, m in sel.items()}
    return out, auc, p_te, sel


def line(rs, months):
    rs = np.asarray(rs, dtype=float)
    if len(rs) < 2:
        return "n=%-5d (too few)" % len(rs)
    sd = rs.std(ddof=1)
    t = rs.mean() / (sd / np.sqrt(len(rs))) if sd > 0 else 0.0
    return ("n=%-5d %6.1f/mo WR=%5.1f%% exp=%+.3fR t=%+5.2f sum=%+7.1fR"
            % (len(rs), len(rs) / months, 100.0 * (rs > 0).mean(), rs.mean(), t, rs.sum()))


def main():
    data = load_candidates()
    feats = BASE_FEATS
    print("Pooled candidates: %d  (%s -> %s)"
          % (len(data), data["time"].iloc[0], data["time"].iloc[-1]))

    pooled = {k: [] for k in ORDER}
    fold_pos = {k: 0 for k in ORDER}
    total_months = 0.0
    final = None

    for k, tr, te, months in fold_frames(data):
        out, auc, _, _ = run_fold(tr, te, feats, BASE_PARAMS)
        total_months += months
        print("\nFOLD %d  train n=%d (< %s)  test %s -> %s  (%.1f mo)  AUC=%.3f"
              % (k, len(tr), TEST_WINDOWS[k-1][0], TEST_WINDOWS[k-1][0],
                 TEST_WINDOWS[k-1][1], months, auc))
        for name in ORDER:
            print("  %-10s %s" % (name, line(out[name], months)))
            pooled[name].append(out[name])
            fold_pos[name] += int(np.sum(out[name]) > 0)
        if k == len(TEST_WINDOWS):
            final = (out, months, auc)

    print("\n" + "=" * 90)
    print("POOLED OOS (all 5 folds, %.1f months):" % total_months)
    for name in ORDER:
        v = np.concatenate(pooled[name])
        print("  %-10s %s  folds+=%d/5" % (name, line(v, total_months), fold_pos[name]))

    out, months, auc = final
    print("\n" + "=" * 90)
    print("FINAL FOLD ONLY (2026-06-01 -> 2026-08-21, %.1f mo, AUC=%.3f) -- CURRENT REGIME:"
          % (months, auc))
    for name in ORDER:
        print("  %-10s %s" % (name, line(out[name], months)))


if __name__ == "__main__":
    main()
