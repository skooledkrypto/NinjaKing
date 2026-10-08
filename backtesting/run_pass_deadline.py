"""
run_pass_deadline.py -- Connor's constraint is TIME. This answers, with data:
"which policy maximizes the probability of being FUNDED within N weeks?"

Policies tested on the implemented stage-2 book (YM5 GC2 CL1 HG2 SI1 ES1 NQ1,
3 concurrent, TradeDay rules):

  FLAT 0.25% / 0.35% / 0.50%     -- risk more, go faster, bust more
  TIERED ML 0.15%/0.35%          -- every setup small, ML-approved big
  TIERED ML 0.25%/0.50%          -- aggressive tiering
  RESTART policy                  -- run 0.50% for a fast pass; if busted, restart
                                    at 0.25% (models the real "shot at 6 weeks,
                                    fall back to safe" plan including reset delay)

The ML tier uses the same walk-forward GBM as run_loose_ml_gate/run_exit_ladder:
per-fold expanding training, top-40%% train-only threshold, so every trade's tier
assignment uses ONLY information available at that point in time.

Outputs P(pass <= 6wk / 2mo / 3mo / 4mo / 5mo of TRADING days), bust%%, median.

Run:  python backtesting/run_pass_deadline.py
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
from datetime import timedelta

SPECS.setdefault("GC", dict(tick=0.10, pv=100.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("HG", dict(tick=0.0005, pv=25000.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("SI", dict(tick=0.005, pv=1000.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("NQ", dict(tick=0.25, pv=20.0, comm=4.0, spread_ticks=1, slip_ticks=1))

MICRO_PV = {"CL": 100.0, "YM": 0.50, "RTY": 5.0, "GC": 10.0,
            "HG": 2500.0, "SI": 1000.0, "ES": 5.0, "NQ": 2.0}
MICRO_COMM = 1.40
CAPS = {"YM": 5, "GC": 2, "CL": 1, "HG": 2, "SI": 1, "ES": 1, "NQ": 1}
ROOTS = list(CAPS)
MAX_CONC = 3
STOP_SCALE, R_TARGET, COOLDOWN = 2.0, 3.0, 12

START_BAL = 49887.05
TARGET, DAY_STOP, DAY_FAIL = 7850.0, -800.0, -1000.0
EOD_DD, CONSIST, MIN_PDAYS, MIN_PDAY_AMT = 2000.0, 0.45, 5, 150.0
HORIZON, N_SIMS, BLOCK = 260, 3000, 5
DEADLINES = [(30, "6wk"), (42, "2mo"), (63, "3mo"), (84, "4mo"), (105, "5mo")]
RNG = np.random.default_rng(7)


def build(root):
    """Strict-scan walk collecting trades WITH features (for the ML tier)."""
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
    max_bars = int(60 * max(1.0, R_TARGET / 2.0))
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
        tp = entry + R_TARGET * risk if d == "LONG" else entry - R_TARGET * risk
        end = min(len(df), i + 1 + max_bars)
        exit_px, exit_j = None, end - 1
        for j in range(i + 1, end):
            if d == "LONG":
                if lows[j] <= stop: exit_px, exit_j = stop, j; break
                if highs[j] >= tp:  exit_px, exit_j = tp, j; break
            else:
                if highs[j] >= stop: exit_px, exit_j = stop, j; break
                if lows[j] <= tp:    exit_px, exit_j = tp, j; break
        if exit_px is None:
            exit_px = closes[min(end - 1, len(df) - 1)]
        gross = (exit_px - entry) if d == "LONG" else (entry - exit_px)
        row = df.iloc[i]
        close = float(row["close"])

        def g(k, dflt=0.0):
            v = row.get(k, dflt)
            return float(v) if pd.notna(v) else dflt
        rows.append({
            "time": pd.Timestamp(times[i]), "exit_ts": pd.Timestamp(times[exit_j]),
            "root": root, "r": float((gross - cost) / risk),
            "risk_usd": float(risk * MICRO_PV[root]),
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
        last_i = i
    return pd.DataFrame(rows)


def add_ml_tier(data):
    """Walk-forward GBM probability -> per-trade 'approved' flag (train-only thresholds).
    Fold 0 (earliest ~17%) has no training data -> approved=False (conservative)."""
    feats = [c for c in data.columns if c not in ("time", "exit_ts", "root", "r", "risk_usd", "approved")]
    data = data.sort_values("time").reset_index(drop=True)
    data["approved"] = False
    n = len(data)
    edges = np.array_split(np.arange(n), 6)
    for k in range(1, 6):
        tr, te = data.iloc[:edges[k][0]], data.iloc[edges[k]]
        model = GradientBoostingClassifier(n_estimators=200, max_depth=3,
                                           learning_rate=0.05, random_state=42)
        model.fit(tr[feats], (tr["r"] > 0).astype(int))
        p_tr = model.predict_proba(tr[feats])[:, 1]
        p_te = model.predict_proba(te[feats])[:, 1]
        thr = np.quantile(p_tr, 0.60)
        data.loc[te.index, "approved"] = p_te >= thr
    return data


def concurrency_stream(data):
    open_list, keep = [], []
    for _, t in data.iterrows():
        open_list = [o for o in open_list if o[0] > t["time"]]
        if len(open_list) >= MAX_CONC or any(o[1] == t["root"] for o in open_list):
            continue
        open_list.append((t["exit_ts"], t["root"]))
        keep.append(t)
    return pd.DataFrame(keep)


def day_records(stream, base_pct, approved_pct=None):
    """Daily P&L; if approved_pct set, ML-approved trades size to it, rest to base."""
    by_day = {}
    for _, t in stream.iterrows():
        by_day.setdefault(t["time"].date(), []).append(t)
    d0, d1 = min(by_day), max(by_day)
    days, d = [], d0
    while d <= d1:
        if d.weekday() < 5:
            cum, fail = 0.0, False
            for t in sorted(by_day.get(d, []), key=lambda x: x["time"]):
                if cum <= DAY_STOP:
                    break
                pct = base_pct
                if approved_pct is not None and bool(t.get("approved")):
                    pct = approved_pct
                budget = START_BAL * pct
                nct = int(budget // t["risk_usd"])
                if nct < 1 and t["risk_usd"] <= START_BAL * 0.0035:
                    nct = 1
                nct = min(CAPS.get(t["root"], 0), nct)
                if nct < 1:
                    continue
                cum += t["r"] * t["risk_usd"] * nct
                if cum <= DAY_FAIL:
                    fail = True
                    break
            days.append((cum, fail, cum >= MIN_PDAY_AMT))
        d = d + timedelta(days=1)
    return days


def run_sims(days, restart_days=None):
    """Simulate evals. If restart_days given: on bust, restart with THAT day-set
    (+10 trading days admin delay). Returns dict of P(pass<=deadline), bust%, median."""
    pnls = np.array([x[0] for x in days]); fails = np.array([x[1] for x in days])
    profs = np.array([x[2] for x in days]); nd = len(days)
    r_pnls = r_fails = r_profs = r_nd = None
    if restart_days is not None:
        r_pnls = np.array([x[0] for x in restart_days]); r_fails = np.array([x[1] for x in restart_days])
        r_profs = np.array([x[2] for x in restart_days]); r_nd = len(restart_days)
    pass_days, busts = [], 0
    for _ in range(N_SIMS):
        phase = 0   # 0 = primary config, 1 = restarted (safe) config
        P, F, PR, ND = pnls, fails, profs, nd
        bal, peak, best, nprof, clock, outcome = START_BAL, START_BAL, 0.0, 0, 0, None
        while clock < HORIZON and outcome is None:
            start = RNG.integers(0, ND)
            for k in range(BLOCK):
                idx = (start + k) % ND
                clock += 1
                if clock >= HORIZON:
                    break
                busted = False
                if F[idx]:
                    busted = True
                else:
                    bal += P[idx]
                    best = max(best, P[idx]); nprof += int(PR[idx])
                    peak = max(peak, bal)
                    if bal <= peak - EOD_DD:
                        busted = True
                if busted:
                    if restart_days is not None and phase == 0:
                        phase = 1
                        P, F, PR, ND = r_pnls, r_fails, r_profs, r_nd
                        bal, peak, best, nprof = START_BAL, START_BAL, 0.0, 0
                        clock += 10   # reset/admin delay
                        break
                    outcome = "bust"
                    break
                total = bal - START_BAL
                if total >= TARGET and best <= CONSIST * total and nprof >= MIN_PDAYS:
                    outcome = "pass"
                    break
        if outcome == "pass":
            pass_days.append(clock)
        elif outcome == "bust":
            busts += 1
    pass_days = np.array(pass_days)
    out = {"pass": 100.0 * len(pass_days) / N_SIMS, "bust": 100.0 * busts / N_SIMS,
           "med": int(np.median(pass_days)) if len(pass_days) else -1}
    for dl, label in DEADLINES:
        out[label] = 100.0 * float((pass_days <= dl).sum()) / N_SIMS
    return out


def main():
    frames = []
    for root in ROOTS:
        ds = build(root)
        if ds is not None and not ds.empty:
            frames.append(ds)
            print("  %s: %d setups" % (root, len(ds)))
    data = pd.concat(frames).sort_values("time").reset_index(drop=True)
    data = add_ml_tier(data)
    stream = concurrency_stream(data)
    napp = int(stream["approved"].sum())
    print("  stream: %d trades, %d ML-approved (%.0f%%)" % (len(stream), napp, 100.0 * napp / len(stream)))

    configs = [
        ("FLAT 0.25%",          dict(base_pct=0.0025), None),
        ("FLAT 0.35%",          dict(base_pct=0.0035), None),
        ("FLAT 0.50%",          dict(base_pct=0.0050), None),
        ("TIER 0.15/0.35% ML",  dict(base_pct=0.0015, approved_pct=0.0035), None),
        ("TIER 0.25/0.50% ML",  dict(base_pct=0.0025, approved_pct=0.0050), None),
        ("RESTART 0.50->0.25%", dict(base_pct=0.0050), dict(base_pct=0.0025)),
    ]
    for regime, cutoff in [("FULL", None), ("2026", pd.Timestamp("2026-01-01"))]:
        sub = stream if cutoff is None else stream[stream["time"] >= cutoff]
        print("\n  REGIME %s (%d trades): P(funded within X of starting) | bust%% | median" % (regime, len(sub)))
        print("    %-22s %6s %6s %6s %6s %6s | %6s | %s" % ("policy", "6wk", "2mo", "3mo", "4mo", "5mo", "bust", "med td"))
        for name, kw, restart_kw in configs:
            days = day_records(sub, **kw)
            rdays = day_records(sub, **restart_kw) if restart_kw else None
            r = run_sims(days, rdays)
            print("    %-22s %5.1f%% %5.1f%% %5.1f%% %5.1f%% %5.1f%% | %5.1f%% | %s"
                  % (name, r["6wk"], r["2mo"], r["3mo"], r["4mo"], r["5mo"], r["bust"],
                     r["med"] if r["med"] > 0 else "-"))
    print("\nDone.")


if __name__ == "__main__":
    main()
