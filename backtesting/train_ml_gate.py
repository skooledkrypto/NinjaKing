"""
train_ml_gate.py -- train + save the FINAL tiered-sizing model for live shadow/boost.

Provenance (2026-07-31): ml_edge.py proved the gradient-boosted second opinion adds
OOS edge on MCL (AUC 0.560; gated expectancy ~2x base). tiered_sizing_test then
showed the RIGHT way to use it: take every setup at base size, size UP the model's
favorites (p >= 0.55 -> 2x) -- 4/5 expanding walk-forward folds better, +31% total
profit, drawdown scaling proportionally, zero throughput lost (pass-sim lesson:
evals fail on throughput, not win rate).

This script trains the same modest model (shallow trees, few estimators) on ALL
available setups for each symbol -- the OOS validation already happened above; the
production model uses every sample. Saved to models/ml_gate_<SYM>.pkl with its
feature list so the live loader (ai/ml_gate.py) can enforce feature parity.

Re-run whenever the backtest data is re-exported. Never auto-loaded into anything
but the SIZING tier -- the trigger stays deterministic.

Run:  python backtesting/train_ml_gate.py [SYMBOL ...]   (default MCL)
"""
import os
import sys
from datetime import datetime

import joblib
from sklearn.ensemble import GradientBoostingClassifier

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.ml_edge import build_dataset

MODELS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")


def train(symbol):
    out = build_dataset(symbol)
    if out is None:
        print("%s: no data/spec -- skipped" % symbol)
        return
    X, y, pnls, spec = out
    print("%s: training on ALL %d setups (%.1f%% winners)" % (symbol, len(X), 100.0 * y.mean()))
    clf = GradientBoostingClassifier(n_estimators=120, max_depth=3,
                                     learning_rate=0.05, subsample=0.8, random_state=0)
    clf.fit(X, y)
    os.makedirs(MODELS_DIR, exist_ok=True)
    path = os.path.join(MODELS_DIR, "ml_gate_%s.pkl" % symbol)
    joblib.dump({
        "model": clf,
        "features": list(X.columns),   # order matters -- loader must feed exactly this
        "symbol": symbol,
        "n_setups": len(X),
        "trained_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "provenance": "ml_edge OOS AUC + tiered_sizing_test 4/5 WF folds (2026-07-31)",
    }, path)
    print("  saved -> %s" % path)


def main():
    symbols = [a.upper() for a in sys.argv[1:]] or ["MCL"]
    for s in symbols:
        train(s)


if __name__ == "__main__":
    main()
