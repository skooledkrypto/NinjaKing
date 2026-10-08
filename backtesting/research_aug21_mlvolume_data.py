"""
research_aug21_mlvolume_data.py -- data layer for the 2026-08-21 re-validation of the
high-volume loose-scanner + ML gate system (extends run_loose_ml_gate.py).

What it does:
  1. Ensures the EXTENSION range 2026-07-09 -> 2026-08-21 is cached for the 8 roots.
     The main dbn_<root>_1m.csv caches end 2026-07-09; the extension is pulled ONCE
     (cost-estimated + ledger-guarded, ~$1.21 total for 8 roots) into SEPARATE files
     dbn_<root>_1m_ext2026.csv so the long-history cache is never overwritten.
  2. Concats + dedupes the two 1-minute series, resamples via the same _resample_nt8
     pipeline the edge was validated on.
  3. Rebuilds the EXACT loose-scanner candidate dataset of run_loose_ml_gate.py
     (same gates, same exit, same costs, same features) over the full span, plus
     three cheap CAUSAL add-on features for the tuning arm:
       atr_regime      = atr14 / trailing-20-day mean atr14 (past-only)
       root_recent_exp = trailing mean r_net of this root's prior loose candidates
                         whose ENTRY was >= 1 day before this entry (exit certainly
                         known: max hold is 90 M5 bars ~ 7.5h), window = last 60
       root_recent_n   = how many such prior candidates fed that mean (0 -> mean=0)
  4. Caches the pooled candidate DataFrame to .cache/mlvolume_aug21_candidates.pkl.

Run:  python backtesting/research_aug21_mlvolume_data.py
ASCII only.
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.backtest_engine import _resample_nt8
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import ROLL_BARS
from backtesting.run_cost_realism_screen import SPECS
import data.databento_futures as dbf

SPECS.setdefault("GC", dict(tick=0.10, pv=100.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("HG", dict(tick=0.0005, pv=25000.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("SI", dict(tick=0.005, pv=5000.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("NQ", dict(tick=0.25, pv=20.0, comm=4.0, spread_ticks=1, slip_ticks=1))

MICRO_PV = {"CL": 100.0, "YM": 0.50, "RTY": 5.0, "GC": 10.0,
            "HG": 2500.0, "SI": 1000.0, "ES": 5.0, "NQ": 2.0}
MICRO_COMM = 1.40
ROOTS = ["CL", "YM", "RTY", "GC", "HG", "SI", "ES", "NQ"]

# Loose gates -- IDENTICAL to run_loose_ml_gate.py (a priori, not tuned)
WICK_L, DISP_L, STOP_CAP, LOOKBACK, COOLDOWN = 0.02, 0.10, 1.60, 3, 6
STOP_SCALE, R_TARGET = 2.0, 3.0
STRICT_DISP = 0.35

EXT_START, EXT_END = "2026-07-09", "2026-08-21"
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache")
CAND_PKL = os.path.join(CACHE_DIR, "mlvolume_aug21_candidates.pkl")

BASE_FEATS = ["rsi14", "dist_vwap_atr", "close_ema20_atr", "close_ema50_atr",
              "close_ema200_atr", "ema20_slope_atr", "body_ratio", "range5_atr",
              "range20_atr", "et_minute", "et_weekday", "is_long", "risk_atr",
              "disp_atr", "h4_bull", "h4_bear", "h4_stack_bull", "h4_stack_bear",
              "inst"]
NEW_FEATS = ["atr_regime", "root_recent_exp", "root_recent_n"]


def _ext_cache(root):
    return os.path.join(CACHE_DIR, "dbn_%s_1m_ext2026.csv" % root.upper())


def _ensure_ext(root):
    """Cache-or-pull the extension 1m range for one root. Ledger-guarded like
    databento_futures._pull_raw_1m, but writes to a SEPARATE cache file."""
    path = _ext_cache(root)
    if os.path.exists(path):
        df = pd.read_csv(path)
        df["time"] = pd.to_datetime(df["time"])
        return df
    cost = dbf.estimate_cost(root, EXT_START, EXT_END)
    spent, budget, remaining = dbf.spend_report()
    if spent + cost > budget:
        raise RuntimeError("ext pull %s refused: $%.2f > remaining $%.2f" % (root, cost, remaining))
    print("  pulling ext %s %s->%s (est $%.3f)" % (root, EXT_START, EXT_END, cost))
    client = dbf._client()
    frames = []
    for cs, ce in dbf._chunk_ranges(EXT_START, EXT_END, days=120):
        d = dbf._get_range_retry(client, root, cs, ce)
        if d is not None and len(d):
            frames.append(d)
    if not frames:
        raise RuntimeError("ext pull %s returned no data" % root)
    df = pd.concat(frames, ignore_index=True)
    tcol = "ts_event" if "ts_event" in df.columns else df.columns[0]
    df["time"] = (pd.to_datetime(df[tcol], utc=True)
                    .dt.tz_convert("America/New_York").dt.tz_localize(None))
    df = df[["time", "open", "high", "low", "close", "volume"]]
    df = df.sort_values("time").drop_duplicates(subset=["time"]).reset_index(drop=True)
    df.to_csv(path, index=False)
    led = dbf._load_ledger()
    led["spent"] = float(led.get("spent", 0.0)) + cost
    led.setdefault("pulls", []).append(
        {"root": root, "start": EXT_START, "end": EXT_END, "cost": round(cost, 4), "bars": len(df)})
    dbf._save_ledger(led)
    return df


def load_full(root):
    """Full 2024-01-01 -> 2026-08-21 series: {df_m5, df_h1, df_h4}, ET-naive."""
    base_path = dbf._raw_cache(root)
    if not os.path.exists(base_path):
        raise RuntimeError("base cache missing for %s" % root)
    base = pd.read_csv(base_path)
    base["time"] = pd.to_datetime(base["time"])
    ext = _ensure_ext(root)
    df1m = (pd.concat([base, ext], ignore_index=True)
              .sort_values("time").drop_duplicates(subset=["time"])
              .reset_index(drop=True))
    return {"df_m5": _resample_nt8(df1m, "5min"),
            "df_h1": _resample_nt8(df1m, "1h"),
            "df_h4": _resample_nt8(df1m, "4h"),
            "span": (str(df1m["time"].iloc[0])[:10], str(df1m["time"].iloc[-1])[:10])}


def build_dataset(root):
    """Loose-scanner candidates + outcomes + features, identical to
    run_loose_ml_gate.build_dataset, plus atr_regime (df-level, causal)."""
    data = load_full(root)
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).min()
    # ATR regime: current atr vs trailing ~20-trading-day mean (5760 M5 bars), past-only.
    df["atr_regime"] = (df["atr14"] /
                        df["atr14"].shift(1).rolling(5760, min_periods=500).mean()).fillna(1.0)
    sp = SPECS[root]
    cost = (sp["spread_ticks"] + sp["slip_ticks"]) * sp["tick"] + MICRO_COMM / MICRO_PV[root]
    times = df["time"].values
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
        # --- inline loose_scan (identical logic) ---
        pdh = row["roll_hi"] if pd.notna(row["roll_hi"]) else np.nan
        pdl = row["roll_lo"] if pd.notna(row["roll_lo"]) else np.nan
        close = float(row["close"])
        if pd.notna(pdh) and win_hi >= pdh + WICK_L * atr and close < pdh:
            d, ext = "SHORT", win_hi
        elif pd.notna(pdl) and win_lo <= pdl - WICK_L * atr and close > pdl:
            d, ext = "LONG", win_lo
        else:
            continue
        disp = (close - ext) if d == "LONG" else (ext - close)
        if disp < DISP_L * atr:
            continue
        stop0 = ext - 0.50 * atr if d == "LONG" else ext + 0.50 * atr
        risk0 = abs(close - stop0)
        if risk0 <= 0 or risk0 > STOP_CAP * atr:
            continue
        disp_atr = disp / atr
        # --- exit sim (identical) ---
        entry = close
        risk = risk0 * STOP_SCALE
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

        def g(k, dflt=0.0):
            v = row.get(k, dflt)
            return float(v) if pd.notna(v) else dflt

        h4_bull, h4_bear = bool(row.get("tf_h4_bullish")), bool(row.get("tf_h4_bearish"))
        h4_aligned = (d == "LONG" and h4_bull) or (d == "SHORT" and h4_bear)
        rows.append({
            "time": pd.Timestamp(times[i]), "root": root, "r_net": float(r_net),
            "mech_pass": bool(h4_aligned and disp_atr >= STRICT_DISP),
            "rsi14": g("rsi14", 50.0), "dist_vwap_atr": g("dist_vwap_pts") / atr,
            "close_ema20_atr": (close - g("ema20", close)) / atr,
            "close_ema50_atr": (close - g("ema50", close)) / atr,
            "close_ema200_atr": (close - g("ema200", close)) / atr,
            "ema20_slope_atr": g("ema20_slope_pts_per_bar") / atr,
            "body_ratio": g("body_ratio"), "range5_atr": g("range_5") / atr,
            "range20_atr": g("range_20") / atr, "et_minute": g("et_minute"),
            "et_weekday": g("et_weekday"), "is_long": 1.0 if d == "LONG" else 0.0,
            "risk_atr": risk / atr, "disp_atr": disp_atr,
            "h4_bull": 1.0 if h4_bull else 0.0, "h4_bear": 1.0 if h4_bear else 0.0,
            "h4_stack_bull": 1.0 if bool(row.get("h4_ema_stack_bull")) else 0.0,
            "h4_stack_bear": 1.0 if bool(row.get("h4_ema_stack_bear")) else 0.0,
            "inst": float(ROOTS.index(root)),
            "atr_regime": g("atr_regime", 1.0),
        })
        last_i = i
    ds = pd.DataFrame(rows)
    # root_recent_exp: trailing mean r_net of PRIOR candidates entered >= 1 day earlier
    # (their exits are certainly known: max hold ~7.5h), window = last 60 such.
    if not ds.empty:
        ds = ds.sort_values("time").reset_index(drop=True)
        exps, ns = [], []
        t_arr = ds["time"].values
        r_arr = ds["r_net"].values
        lag = np.timedelta64(1, "D")
        ptr = 0
        for k in range(len(ds)):
            while ptr < len(ds) and t_arr[ptr] <= t_arr[k] - lag:
                ptr += 1
            lo = max(0, ptr - 60)
            wnd = r_arr[lo:ptr]
            exps.append(float(wnd.mean()) if len(wnd) else 0.0)
            ns.append(float(len(wnd)))
        ds["root_recent_exp"] = exps
        ds["root_recent_n"] = ns
    return ds


def load_candidates(force=False):
    """Pooled candidate DataFrame for all 8 roots, cached to a pickle."""
    if os.path.exists(CAND_PKL) and not force:
        return pd.read_pickle(CAND_PKL)
    frames = []
    for root in ROOTS:
        ds = build_dataset(root)
        print("  %s: %d loose candidates, span %s -> %s"
              % (root, len(ds), ds["time"].iloc[0], ds["time"].iloc[-1]))
        frames.append(ds)
    pooled = pd.concat(frames).sort_values("time").reset_index(drop=True)
    pooled.to_pickle(CAND_PKL)
    return pooled


if __name__ == "__main__":
    data = load_candidates(force=("--force" in sys.argv))
    print("\nPooled: %d candidates, %s -> %s"
          % (len(data), data["time"].iloc[0], data["time"].iloc[-1]))
    print("Per root:")
    print(data.groupby("root")["r_net"].agg(["count", "mean"]))
    print("mech_pass rate: %.3f" % data["mech_pass"].mean())
    spent, budget, remaining = dbf.spend_report()
    print("Ledger: spent $%.2f / $%.2f (remaining $%.2f)" % (spent, budget, remaining))
