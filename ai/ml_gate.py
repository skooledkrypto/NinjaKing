"""
ai/ml_gate.py -- live scorer for the ML tiered-sizing model (SIZING only, never the
trigger). Loads models/ml_gate_<INST>.pkl (trained by backtesting/train_ml_gate.py)
and scores a setup 0..1. run_multi uses the score to size UP high-confidence setups
(config.ML_TIER_MODE: "off" | "shadow" | "live"); every setup still trades at base
size regardless -- the deterministic sweep trigger is untouched.

Feature parity is enforced by construction: the live feature vector is built by the
SAME ml_edge._feat() the model was trained on, from the SAME precomputed dataframe
row the scanner just used, and reordered to the saved feature list.

Fully fail-safe: no model file / any error -> None, caller sizes at base.
"""
import os

import pandas as pd

import config

_MODELS_DIR = os.path.join(config.BASE_DIR, "models")

# {instrument: {"mtime": float, "bundle": dict|None}} -- reload only when the pkl changes
_cache = {}


def _load(instrument):
    path = os.path.join(_MODELS_DIR, "ml_gate_%s.pkl" % instrument.upper())
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    ent = _cache.get(instrument)
    if ent and ent["mtime"] == mtime:
        return ent["bundle"]
    try:
        import joblib
        bundle = joblib.load(path)
    except Exception:
        bundle = None
    _cache[instrument] = {"mtime": mtime, "bundle": bundle}
    return bundle


def score_setup(instrument, row, sig, atr):
    """Return the model's win-probability for this setup, or None if unavailable.
    row = the precomputed df row the scanner fired on; sig = scan_sweep_atr output."""
    try:
        bundle = _load(instrument)
        if not bundle:
            return None
        from backtesting.ml_edge import _feat
        feats = _feat(row, sig, float(atr))
        X = pd.DataFrame([feats]).reindex(columns=bundle["features"]).fillna(0.0)
        return float(bundle["model"].predict_proba(X)[0, 1])
    except Exception:
        return None
