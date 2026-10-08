"""
research_aug21_deadline10.py -- HONEST answer to one question (2026-08-21):

  "With ~5/7/10 TRADING days left on the eval, which policy maximizes
   P(hit the $57,850 target in time), and what is that probability?"

Account state (from shared/account/state.txt 07-21 + journal since, approximate):
  balance ~51,650 | target 57,850 (need ~+6,200) | peak EOD 53,419.55
  Scenario A: EOD trailing floor = peak-2000 = 51,419.55 (trailing, uncapped)
              -> only ~$230 of drawdown room.
  Scenario B: floor capped at the 50,000 start balance -> ~$1,650 of room.
  Daily: bot day-stop -800, hard daily loss -1000 (= eval fail), 45%%
  consistency (best day <= 45%% of total profit), >=5 profitable days ($150+).

Machinery is lifted from run_pass_deadline.py (same book, same strict-scan
trade builder, same walk-forward GBM ML tier with train-only thresholds, same
block bootstrap over day records). New here:
  * data = cached full history (2024-01..2026-07-10) + FRESH window
    (2026-07-09..2026-08-21) pulled to SEPARATE cache files (budget-guarded,
    ~1.1 USD total) and concatenated/deduped.
  * regime pools: FULL vs 2026-only vs LAST-3-MONTHS (recent-regime bootstrap;
    the July sim's full-history optimism did not survive live contact).
  * dynamic policies (target-chasing, max-aggression sized to the daily loss
    limit) replayed trade-by-trade, plus a flat-risk sweep.
  * ZERO-EDGE baseline: same trade slots/sizes, coin-flip outcomes with the
    same 3R/-1R payoff and real cost drag (EV=0 before costs). If the edge
    number is not clearly above this, the push is a lottery ticket.

Run:  python backtesting/research_aug21_deadline10.py
ASCII only.
"""
import os
import sys
import pickle

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sklearn.ensemble import GradientBoostingClassifier

import data.databento_futures as dbf
from backtesting.backtest_engine import _resample_nt8
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import scan_sweep_atr, ROLL_BARS
from backtesting.run_cost_realism_screen import SPECS
from datetime import timedelta, date

SPECS.setdefault("GC", dict(tick=0.10, pv=100.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("HG", dict(tick=0.0005, pv=25000.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("SI", dict(tick=0.005, pv=1000.0, comm=4.0, spread_ticks=1, slip_ticks=1))
SPECS.setdefault("NQ", dict(tick=0.25, pv=20.0, comm=4.0, spread_ticks=1, slip_ticks=1))

MICRO_PV = {"CL": 100.0, "YM": 0.50, "RTY": 5.0, "GC": 10.0,
            "HG": 2500.0, "SI": 1000.0, "ES": 5.0, "NQ": 2.0}
MICRO_COMM = 1.40
CAPS = {"YM": 5, "GC": 2, "CL": 1, "HG": 2, "SI": 1, "ES": 1, "NQ": 1}
LIFT = 25                      # per-root contract cap when "caps lifted"
ROOTS = list(CAPS)
MAX_CONC = 3
STOP_SCALE, R_TARGET, COOLDOWN = 2.0, 3.0, 12

# ----- account state, 2026-08-21 (approximate; state.txt stale since 07-21) --
EVAL_START = 50000.0
BAL_NOW    = 51650.0
TARGET_BAL = 57850.0
NEEDED     = TARGET_BAL - BAL_NOW          # ~6,200
PEAK_EOD   = 53419.55                      # -> scenario-A floor 51,419.55
EOD_DD     = 2000.0
DAY_STOP, DAY_FAIL = -800.0, -1000.0
CONSIST, MIN_PDAYS, MIN_PDAY_AMT = 0.45, 5, 150.0
# Prior consistency state is only partially known (untracked orphan gains made
# the peak). Base case + sensitivity printed at the end.
PRIOR_BEST, PRIOR_PDAYS = 2500.0, 3

HORIZON = 10                               # trading days simulated
N_SIMS_STATIC, N_SIMS_DYN, BLOCK = 5000, 3000, 5
FRESH_START, FRESH_END = "2026-07-09", "2026-08-21"
STREAM_PKL = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          ".cache", "research_aug21_stream.pkl")
RNG = np.random.default_rng(11)


# ---------------------------------------------------------------------------
# DATA: cached full history + fresh window in a SEPARATE cache file
# ---------------------------------------------------------------------------
def load_combined(root):
    base_path = dbf._raw_cache(root)
    if not os.path.exists(base_path):
        print("  %s: no cached history, skipped" % root)
        return None
    base = pd.read_csv(base_path)
    base["time"] = pd.to_datetime(base["time"])
    orig = dbf._raw_cache
    dbf._raw_cache = lambda r: os.path.join(dbf._CACHE, "dbn_%s_1m_fresh0821.csv" % r.upper())
    try:
        fresh, _ = dbf._pull_raw_1m(root, FRESH_START, FRESH_END, False)
    finally:
        dbf._raw_cache = orig
    frames = [base] + ([fresh] if fresh is not None and len(fresh) else [])
    df = (pd.concat(frames, ignore_index=True).sort_values("time")
            .drop_duplicates(subset=["time"]).reset_index(drop=True))
    print("  %s: 1m bars %d, span %s .. %s" % (root, len(df),
          str(df["time"].iloc[0])[:10], str(df["time"].iloc[-1])[:10]))
    return {"df_m5": _resample_nt8(df, "5min"), "df_h1": _resample_nt8(df, "1h"),
            "df_h4": _resample_nt8(df, "4h")}


# ---------------------------------------------------------------------------
# TRADE STREAM (identical logic to run_pass_deadline.build, + cost_r kept)
# ---------------------------------------------------------------------------
def build(root):
    data = load_combined(root)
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
            "risk_usd": float(risk * MICRO_PV[root]), "cost_r": float(cost / risk),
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
    """Walk-forward GBM, expanding folds, train-only 60th-pctile threshold.
    Fold 0 has no training data -> approved=False. No look-ahead."""
    feats = [c for c in data.columns if c not in
             ("time", "exit_ts", "root", "r", "risk_usd", "cost_r", "approved")]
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


# ---------------------------------------------------------------------------
# DAY POOLS: list of per-day trade lists (weekdays with no trades included)
# ---------------------------------------------------------------------------
def day_pool(stream, d_from=None):
    trades = {}
    for _, t in stream.iterrows():
        trades.setdefault(t["time"].date(), []).append(
            (float(t["r"]), float(t["risk_usd"]), t["root"],
             bool(t["approved"]), float(t["cost_r"])))
    d0 = min(trades); d1 = max(trades)
    if d_from is not None:
        d0 = max(d0, d_from)
    pool, d = [], d0
    while d <= d1:
        if d.weekday() < 5:
            pool.append(sorted(trades.get(d, [])))  # tuples sort by r; order within a
        d = d + timedelta(days=1)                   # day is bootstrap noise anyway --
    return pool                                     # re-sort by nothing (time not kept)


# ---------------------------------------------------------------------------
# POLICIES
# ---------------------------------------------------------------------------
def n_contracts(t, policy, cum, bal, days_left):
    """Contracts for one trade. t=(r, risk_usd, root, approved, cost_r)."""
    _, risk_usd, root, approved, _ = t
    caps_map = policy.get("caps", CAPS)
    kind = policy["kind"]
    if kind == "maxagg":
        allowed = cum + 800.0             # a full stop-out lands exactly on -800
        if allowed <= 0:
            return 0
        return int(min(policy.get("cap", LIFT), allowed // risk_usd))
    if kind == "flat":
        pct = policy["pct"]
    elif kind == "tier":
        pct = policy["appr"] if approved else policy["base"]
    elif kind == "chase":
        req = max(0.0, TARGET_BAL - bal) / max(1, days_left)
        ratio = req / (NEEDED / float(policy.get("deadline", 7)))
        pct = min(policy["mx"], policy["base"] * max(1.0, ratio))
    else:
        raise ValueError(kind)
    budget = EVAL_START * pct
    n = int(budget // risk_usd)
    if n < 1 and risk_usd <= EVAL_START * 0.0035 and pct >= 0.002:
        n = 1                              # original min-1 clause (small risks)
    return min(caps_map.get(root, 0) if isinstance(caps_map, dict) else policy.get("cap", LIFT), n)


def play_day(trades, policy, bal, days_left, rng=None, zero_edge=False):
    """Replay one day under a policy. Returns (pnl, hard_fail)."""
    cum = 0.0
    for t in trades:
        if cum <= DAY_STOP:
            break
        n = n_contracts(t, policy, cum, bal, days_left)
        if n < 1:
            continue
        r = t[0]
        if zero_edge:                      # coin flip: EV=0 before costs
            r = (3.0 if rng.random() < 0.25 else -1.0) - t[4]
        cum += r * t[1] * n
        if cum <= DAY_FAIL:
            return cum, True
    return cum, False


LIFTED = {r: LIFT for r in ROOTS}


# ---------------------------------------------------------------------------
# SIMULATION
# ---------------------------------------------------------------------------
def simulate(pool, policy, scenario, n_sims, zero_edge=False, seed=11):
    rng = np.random.default_rng(seed)
    nd = len(pool)
    static = policy["kind"] in ("flat", "tier") and not zero_edge
    if static:
        rec = [play_day(trs, policy, BAL_NOW, 7) for trs in pool]
    pass_day = np.full(n_sims, 99, dtype=int)
    bust_day = np.full(n_sims, 99, dtype=int)
    bal7 = np.zeros(n_sims); bal10 = np.zeros(n_sims)
    day_pnls_sum = 0.0; day_pnls_n = 0
    for s in range(n_sims):
        bal, peak, best, nprof = BAL_NOW, PEAK_EOD, PRIOR_BEST, PRIOR_PDAYS
        day, outcome = 0, None
        b7 = None
        while day < HORIZON and outcome is None:
            start = rng.integers(0, nd)
            for k in range(BLOCK):
                if day >= HORIZON:
                    break
                idx = (start + k) % nd
                day += 1
                if static:
                    pnl, fail = rec[idx]
                else:
                    pnl, fail = play_day(pool[idx], policy, bal,
                                         max(1, policy.get("deadline", 7) - day + 1),
                                         rng, zero_edge)
                bal += pnl
                day_pnls_sum += pnl; day_pnls_n += 1
                if fail:
                    outcome, bust_day[s] = "bust", day
                    break
                best = max(best, pnl)
                nprof += 1 if pnl >= MIN_PDAY_AMT else 0
                peak = max(peak, bal)
                floor = (peak - EOD_DD) if scenario == "A" else EVAL_START
                if bal <= floor + 1e-9:
                    outcome, bust_day[s] = "bust", day
                    break
                total = bal - EVAL_START
                if bal >= TARGET_BAL and best <= CONSIST * total and nprof >= MIN_PDAYS:
                    outcome, pass_day[s] = "pass", day
                    break
            if day >= 7 and b7 is None:
                b7 = bal
            if outcome is not None:
                break
        if b7 is None:
            b7 = bal
        bal7[s] = b7 if (outcome is None or pass_day[s] > 7 and bust_day[s] > 7) else bal
        bal10[s] = bal
    out = {}
    for dl in (5, 7, 10):
        out["p%d" % dl] = 100.0 * float((pass_day <= dl).sum()) / n_sims
    out["bust7"] = 100.0 * float((bust_day <= 7).sum()) / n_sims
    out["bust10"] = 100.0 * float((bust_day <= 10).sum()) / n_sims
    out["med7"] = float(np.median(bal7)); out["med10"] = float(np.median(bal10))
    out["avg_day"] = day_pnls_sum / max(1, day_pnls_n)
    return out


def fmt(name, r):
    return ("  %-26s %6.2f%% %6.2f%% %6.2f%% | %6.1f%% %6.1f%% | %8.0f %8.0f | %7.0f"
            % (name, r["p5"], r["p7"], r["p10"], r["bust7"], r["bust10"],
               r["med7"], r["med10"], r["avg_day"]))


HDR = ("  %-26s %6s %6s %6s | %6s %6s | %8s %8s | %7s"
       % ("policy", "P<=5d", "P<=7d", "P<=10d", "bust7", "bust10",
          "medBal7", "medBal10", "avg$/d"))


# ---------------------------------------------------------------------------
def main():
    # ------- build or load the trade stream ---------------------------------
    if os.path.exists(STREAM_PKL):
        with open(STREAM_PKL, "rb") as f:
            stream = pickle.load(f)
        print("stream loaded from cache: %d trades" % len(stream))
    else:
        frames = []
        for root in ROOTS:
            ds = build(root)
            if ds is not None and not ds.empty:
                frames.append(ds)
                print("  %s: %d setups" % (root, len(ds)))
        data = pd.concat(frames).sort_values("time").reset_index(drop=True)
        data = add_ml_tier(data)
        stream = concurrency_stream(data)
        with open(STREAM_PKL, "wb") as f:
            pickle.dump(stream, f)
    napp = int(stream["approved"].sum())
    print("stream: %d trades %s..%s, %d ML-approved (%.0f%%)"
          % (len(stream), str(stream['time'].min())[:10], str(stream['time'].max())[:10],
             napp, 100.0 * napp / len(stream)))

    # ------- break-even math ------------------------------------------------
    print("\n=== BREAK-EVEN MATH (need +$%.0f from ~$%.0f) ===" % (NEEDED, BAL_NOW))
    for dl in (5, 7, 10):
        print("  %2d trading days -> required $%.0f/day" % (dl, NEEDED / dl))
    print("  Scenario A room to floor: $%.2f | Scenario B room: $%.2f"
          % (BAL_NOW - (PEAK_EOD - EOD_DD), BAL_NOW - EVAL_START))
    print("  Consistency cap at exactly-target: best day <= $%.0f" % (CONSIST * (TARGET_BAL - EVAL_START)))

    # ------- regime pools ---------------------------------------------------
    pools = [("REC3MO", day_pool(stream, date(2026, 5, 21))),
             ("Y2026",  day_pool(stream, date(2026, 1, 1))),
             ("FULL",   day_pool(stream))]
    for nm, p in pools:
        tr = [t for d in p for t in d]
        rr = np.array([t[0] for t in tr])
        print("  pool %-6s: %3d days, %4d trades (%.2f/day), WR %.1f%%, avg %+0.3fR, avgRisk $%.0f/ct"
              % (nm, len(p), len(tr), len(tr) / max(1, len(p)),
                 100.0 * float((rr > 0).mean()) if len(rr) else 0.0,
                 rr.mean() if len(rr) else 0.0,
                 np.mean([t[1] for t in tr]) if tr else 0.0))

    # ------- caps-governor table (effective risk vs requested) --------------
    rec_tr = [t for d in pools[0][1] for t in d]
    print("\n=== CAPS GOVERNOR (requested risk vs realized, recent trades) ===")
    print("  %-10s %12s %12s" % ("requested", "capped", "caps-lifted"))
    for pct in (0.0025, 0.005, 0.01, 0.015, 0.02, 0.03):
        eff_c, eff_l = [], []
        for t in rec_tr:
            for caps, acc in ((CAPS, eff_c), (LIFTED, eff_l)):
                n = int(EVAL_START * pct // t[1])
                if n < 1 and t[1] <= EVAL_START * 0.0035 and pct >= 0.002:
                    n = 1
                n = min(caps[t[2]], n)
                acc.append(n * t[1] / EVAL_START * 100.0)
        print("  %8.2f%% %11.2f%% %11.2f%%" % (pct * 100, np.mean(eff_c), np.mean(eff_l)))

    # ------- policy set -----------------------------------------------------
    policies = [
        ("FLAT 0.25%",            dict(kind="flat", pct=0.0025), False),
        ("FLAT 0.50%",            dict(kind="flat", pct=0.0050), False),
        ("FLAT 1.00%",            dict(kind="flat", pct=0.0100), False),
        ("FLAT 1.50%",            dict(kind="flat", pct=0.0150), False),
        ("FLAT 2.00%",            dict(kind="flat", pct=0.0200), False),
        ("FLAT 1.00% LIFTED",     dict(kind="flat", pct=0.0100, caps=LIFTED), False),
        ("FLAT 2.00% LIFTED",     dict(kind="flat", pct=0.0200, caps=LIFTED), False),
        ("TIER 0.25/0.75% ML",    dict(kind="tier", base=0.0025, appr=0.0075), False),
        ("TIER 0.50/1.50% ML",    dict(kind="tier", base=0.0050, appr=0.0150), False),
        ("CHASE 0.5->2.0%",       dict(kind="chase", base=0.005, mx=0.020, deadline=7), False),
        ("CHASE 0.5->3.0% LIFTED", dict(kind="chase", base=0.005, mx=0.030, deadline=7, caps=LIFTED), False),
        ("MAXAGG (day-stop size)", dict(kind="maxagg", cap=LIFT), False),
        ("ZERO-EDGE FLAT2% LIFT",  dict(kind="flat", pct=0.0200, caps=LIFTED), True),
        ("ZERO-EDGE MAXAGG",       dict(kind="maxagg", cap=LIFT), True),
    ]

    for pool_name, pool in pools:
        for scen in ("A", "B"):
            print("\n=== REGIME %s | SCENARIO %s (%s) ===" % (
                pool_name, scen,
                "trailing floor 51,419.55" if scen == "A" else "floor capped at 50,000"))
            print(HDR)
            for name, pol, ze in policies:
                ns = N_SIMS_STATIC if (pol["kind"] in ("flat", "tier") and not ze) else N_SIMS_DYN
                r = simulate(pool, pol, scen, ns, zero_edge=ze)
                print(fmt(name, r))

    # ------- flat-risk sweep: argmax P(pass<=7) -----------------------------
    print("\n=== FLAT-RISK SWEEP, P(pass<=7td) (recent regime REC3MO) ===")
    print("  %-8s | %-17s | %-17s | %-17s | %-17s" % ("risk", "A capped", "A lifted", "B capped", "B lifted"))
    grid = [0.0025, 0.005, 0.0075, 0.01, 0.0125, 0.015, 0.0175, 0.02, 0.025, 0.03]
    best = {}
    rec_pool = pools[0][1]
    for pct in grid:
        row = ["  %6.2f%% |" % (pct * 100)]
        for scen in ("A", "B"):
            for caps in (CAPS, LIFTED):
                r = simulate(rec_pool, dict(kind="flat", pct=pct, caps=caps), scen, 4000)
                key = (scen, caps is LIFTED)
                if key not in best or r["p7"] > best[key][1]:
                    best[key] = (pct, r["p7"])
                row.append(" p7=%5.2f%% bust=%4.1f%% |" % (r["p7"], r["bust10"]))
        print("".join(row))
    for (scen, lifted), (pct, p7) in sorted(best.items()):
        print("  best %s %s: %.2f%% risk -> P(pass<=7td) = %.2f%%"
              % (scen, "lifted" if lifted else "capped", pct * 100, p7))

    # ------- consistency-prior sensitivity (best policy, scenario B) --------
    print("\n=== SENSITIVITY: prior best-day / profitable-days (REC3MO, scen B, FLAT 2%% LIFTED) ===")
    global PRIOR_BEST, PRIOR_PDAYS
    for pb, pp in ((1000.0, 3), (2500.0, 3), (3400.0, 1), (2500.0, 5)):
        PRIOR_BEST, PRIOR_PDAYS = pb, pp
        r = simulate(rec_pool, dict(kind="flat", pct=0.02, caps=LIFTED), "B", 4000)
        print("  prior_best=%5.0f prior_pdays=%d -> P7=%.2f%% P10=%.2f%% bust10=%.1f%%"
              % (pb, pp, r["p7"], r["p10"], r["bust10"]))
    PRIOR_BEST, PRIOR_PDAYS = 2500.0, 3
    print("\nDone.")


if __name__ == "__main__":
    main()
