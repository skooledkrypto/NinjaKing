"""
research_aug21_edge.py -- Is the validated sweep edge ALIVE right now (Jul-Aug 2026)?

Two questions, answered with fresh Databento data (2026-07-09 -> 2026-08-21):
  1. PER-ROOT RECENT EXPECTANCY: run the EXACT validated scan (scan_sweep_atr,
     STOP_SCALE=2.0, R_TARGET=3.0, COOLDOWN=12, same kill zones) over the full
     stitched history and report R-expectancy for full 2026, the live window
     (2026-07-14 -> 2026-08-21), and a trailing-3-month view.
  2. PARITY: line the backtest's window trades (CL/ES/YM/GC) up against the 23
     live journal trades and classify MATCHED / LIVE-ONLY / MISSED.

Data: existing full-history cache (2024-01-01 -> 2026-07-09) + a SMALL guarded
fresh pull (2026-07-09 -> 2026-08-21, est $1.21 total) cached to SEPARATE
dbn_fresh_* files so the original cache is never clobbered. Ledger is updated.

Run:  python backtesting/research_aug21_edge.py
ASCII only.
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data import databento_futures as dbf
from backtesting.backtest_engine import _resample_nt8
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import scan_sweep_atr, ROLL_BARS
from backtesting.run_pass_deadline import (
    SPECS, MICRO_PV, MICRO_COMM, STOP_SCALE, R_TARGET, COOLDOWN,
)

ROOTS = ["CL", "YM", "GC", "ES", "NQ", "HG", "SI", "RTY"]
SPECS.setdefault("RTY", dict(tick=0.10, pv=50.0, comm=4.0, spread_ticks=1, slip_ticks=1))

FRESH_START, FRESH_END = "2026-07-09", "2026-08-21"
WIN_START = pd.Timestamp("2026-07-14 00:00")
WIN_END   = pd.Timestamp("2026-08-21 23:59")
CACHE = dbf._CACHE

LIVE_MAP = {"MCL": "CL", "MES": "ES", "MYM": "YM", "MGC": "GC"}


# ---------------------------------------------------------------------------
# FRESH DATA (guarded pull, separate cache files, ledger updated)
# ---------------------------------------------------------------------------

def load_fresh_1m(root):
    path = os.path.join(CACHE, "dbn_fresh_%s_1m.csv" % root)
    if os.path.exists(path):
        df = pd.read_csv(path)
        df["time"] = pd.to_datetime(df["time"])
        return df
    cost = dbf.estimate_cost(root, FRESH_START, FRESH_END)
    spent, budget, remaining = dbf.spend_report()
    if spent + cost > budget:
        print("  REFUSED fresh %s: cost $%.2f, remaining $%.2f" % (root, cost, remaining))
        return None
    print("  pulling fresh %s %s->%s (est $%.4f, remaining after $%.2f)..."
          % (root, FRESH_START, FRESH_END, cost, remaining - cost))
    c = dbf._client()
    frames = []
    for cs, ce in dbf._chunk_ranges(FRESH_START, FRESH_END, days=120):
        d = dbf._get_range_retry(c, root, cs, ce)
        if d is not None and len(d) > 0:
            frames.append(d)
    if not frames:
        return None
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
        {"root": root, "start": FRESH_START, "end": FRESH_END,
         "cost": round(cost, 4), "bars": len(df), "note": "research_aug21 fresh window"})
    dbf._save_ledger(led)
    return df


def stitched(root):
    """Full-history 1m (cached) + fresh 1m, dedup, resample to M5/H1/H4."""
    hist_path = os.path.join(CACHE, "dbn_%s_1m.csv" % root)
    if not os.path.exists(hist_path):
        return None
    hist = pd.read_csv(hist_path)
    hist["time"] = pd.to_datetime(hist["time"])
    fresh = load_fresh_1m(root)
    if fresh is None:
        print("  WARNING %s: no fresh data, history only" % root)
        df = hist
    else:
        df = pd.concat([hist, fresh], ignore_index=True)
    df = df.sort_values("time").drop_duplicates(subset=["time"], keep="first").reset_index(drop=True)
    return {"df_m5": _resample_nt8(df, "5min"),
            "df_h1": _resample_nt8(df, "1h"),
            "df_h4": _resample_nt8(df, "4h"),
            "span": (str(df["time"].iloc[0])[:16], str(df["time"].iloc[-1])[:16])}


# ---------------------------------------------------------------------------
# VALIDATED WALK (identical to run_pass_deadline.build exit model)
# ---------------------------------------------------------------------------

def walk(root):
    data = stitched(root)
    if data is None:
        return None, None
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"], verbose=False)
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS,  min_periods=ROLL_BARS // 2).min()
    sp = SPECS[root]
    cost = (sp["spread_ticks"] + sp["slip_ticks"]) * sp["tick"] + MICRO_COMM / MICRO_PV[root]
    times = df["time"].values
    highs, lows, closes, atrs = df["high"].values, df["low"].values, df["close"].values, df["atr14"].values
    rows, last_i = [], -999
    max_bars = int(60 * max(1.0, R_TARGET / 2.0))
    for i in range(200, len(df)):
        if i - last_i < COOLDOWN:
            continue
        sig = scan_sweep_atr(df, i)
        if not sig or atrs[i] <= 0:
            continue
        d = sig["direction"]; entry = float(sig["entry_px"])
        base = abs(entry - float(sig["stop_px"]))
        if base <= 0:
            continue
        risk = base * STOP_SCALE
        stop = entry - risk if d == "LONG" else entry + risk
        tp = entry + R_TARGET * risk if d == "LONG" else entry - R_TARGET * risk
        end = min(len(df), i + 1 + max_bars)
        exit_px, exit_j, kind = None, end - 1, "FLAT"
        for j in range(i + 1, end):
            if d == "LONG":
                if lows[j] <= stop: exit_px, exit_j, kind = stop, j, "STOP"; break
                if highs[j] >= tp:  exit_px, exit_j, kind = tp, j, "TP"; break
            else:
                if highs[j] >= stop: exit_px, exit_j, kind = stop, j, "STOP"; break
                if lows[j] <= tp:    exit_px, exit_j, kind = tp, j, "TP"; break
        if exit_px is None:
            exit_px = closes[min(end - 1, len(df) - 1)]
        gross = (exit_px - entry) if d == "LONG" else (entry - exit_px)
        rows.append({"time": pd.Timestamp(times[i]), "exit_ts": pd.Timestamp(times[exit_j]),
                     "root": root, "dir": d, "entry": entry, "stop": stop, "tp": tp,
                     "risk": risk, "kind": kind, "r": float((gross - cost) / risk)})
        last_i = i
    return pd.DataFrame(rows), data["span"]


# ---------------------------------------------------------------------------
# STATS
# ---------------------------------------------------------------------------

def agg(rs):
    rs = np.asarray(rs, dtype=float)
    if len(rs) == 0:
        return dict(n=0, wr=float("nan"), exp=float("nan"), tot=0.0)
    return dict(n=len(rs), wr=100.0 * (rs > 0).mean(), exp=float(rs.mean()), tot=float(rs.sum()))


def fmt(a):
    if a["n"] == 0:
        return "    n=0      --      --       --"
    return "  n=%-4d WR=%5.1f%%  exp=%+.3fR  tot=%+7.2fR" % (a["n"], a["wr"], a["exp"], a["tot"])


def main():
    all_trades = {}
    spans = {}
    for root in ROOTS:
        tr, span = walk(root)
        if tr is None or tr.empty:
            print("%s: NO TRADES / NO DATA" % root)
            continue
        all_trades[root] = tr
        spans[root] = span
        print("%s: %d setups, data %s -> %s" % (root, len(tr), span[0], span[1]))

    t0_2026 = pd.Timestamp("2026-01-01")
    t_trail = WIN_END - pd.Timedelta(days=91)

    print()
    print("=" * 96)
    print("  1) PER-ROOT EXPECTANCY (validated scan, 2x stop / 3R / 12-bar cooldown, micro costs)")
    print("=" * 96)
    hdr = ("baseline 2024-2025", "full 2026", "trail 3mo (%s->)" % str(t_trail)[:10],
           "LIVE WINDOW 07-14->08-21")
    for root in ROOTS:
        if root not in all_trades:
            continue
        tr = all_trades[root]
        base = tr[tr["time"] < t0_2026]
        y26  = tr[tr["time"] >= t0_2026]
        tr3  = tr[tr["time"] >= t_trail]
        win  = tr[(tr["time"] >= WIN_START) & (tr["time"] <= WIN_END)]
        print("\n  %s" % root)
        for label, sub in zip(hdr, (base, y26, tr3, win)):
            print("    %-26s %s" % (label, fmt(agg(sub["r"].values))))

    # trailing-3-month rolling view, month by month across 2026 (all roots combined + per root)
    print()
    print("-" * 96)
    print("  2026 MONTHLY net R by root (n in parens)")
    print("-" * 96)
    months = pd.period_range("2026-01", "2026-08", freq="M")
    print("  %-5s" % "root" + "".join("  %13s" % str(m) for m in months))
    for root in ROOTS:
        if root not in all_trades:
            continue
        tr = all_trades[root]
        cells = []
        for m in months:
            sub = tr[tr["time"].dt.to_period("M") == m]
            a = agg(sub["r"].values)
            cells.append("  %+8.2f(%2d)" % (a["tot"], a["n"]) if a["n"] else "        --   ")
        print("  %-5s" % root + "".join(cells))
    combo = pd.concat(all_trades.values())
    cells = []
    for m in months:
        sub = combo[combo["time"].dt.to_period("M") == m]
        a = agg(sub["r"].values)
        cells.append("  %+8.2f(%2d)" % (a["tot"], a["n"]) if a["n"] else "        --   ")
    print("  %-5s" % "ALL" + "".join(cells))

    print()
    print("  Rolling trailing-3-month expectancy (ALL 8 roots combined), evaluated monthly:")
    for m_end in pd.date_range("2026-01-31", "2026-08-21", freq="ME").append(
            pd.DatetimeIndex([pd.Timestamp("2026-08-21")])):
        sub = combo[(combo["time"] > m_end - pd.Timedelta(days=91)) & (combo["time"] <= m_end)]
        a = agg(sub["r"].values)
        print("    3mo ending %s: %s" % (str(m_end)[:10], fmt(a)))

    # -----------------------------------------------------------------------
    # PARITY vs live journal
    # -----------------------------------------------------------------------
    print()
    print("=" * 96)
    print("  2) PARITY: backtest scan vs live journal, %s -> %s, CL/ES/YM/GC" % (str(WIN_START)[:10], str(WIN_END)[:10]))
    print("=" * 96)
    jpath = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "logs", "trade_journal.csv")
    j = pd.read_csv(jpath)
    j = j[j["instrument"].isin(LIVE_MAP)].copy()
    j["ts"] = pd.to_datetime(j["date"] + " " + j["time"])
    j = j[(j["ts"] >= WIN_START) & (j["ts"] <= WIN_END)].reset_index(drop=True)
    j["root"] = j["instrument"].map(LIVE_MAP)
    j["pnl_r"] = pd.to_numeric(j["pnl_r"], errors="coerce")
    print("  live trades in window: %d, net %+0.2fR" % (len(j), j["pnl_r"].sum()))

    bt = combo[(combo["time"] >= WIN_START) & (combo["time"] <= WIN_END)
               & (combo["root"].isin(["CL", "ES", "YM", "GC"]))].sort_values("time").reset_index(drop=True)

    print("\n  BACKTEST trades in window (CL/ES/YM/GC): %d, net %+0.2fR" % (len(bt), bt["r"].sum()))
    print("  %-17s %-4s %-5s %10s %10s %6s %-5s %+7s" % ("time ET", "root", "dir", "entry", "stop", "kind", "", "R"))
    used_live = set()
    bt_status = []
    for _, t in bt.iterrows():
        cand = j[(j["root"] == t["root"]) & (j["direction"] == t["dir"])
                 & ((j["ts"] - t["time"]).abs() <= pd.Timedelta(minutes=75))]
        cand = cand[~cand.index.isin(used_live)]
        tag = "MISSED-BY-BOT"
        if len(cand):
            k = (cand["ts"] - t["time"]).abs().idxmin()
            used_live.add(k)
            tag = "MATCHED(live %+0.2fR @%s)" % (j.loc[k, "pnl_r"], str(j.loc[k, "ts"])[11:16])
        bt_status.append(tag)
        print("  %-17s %-4s %-5s %10.4f %10.4f %-6s %-5s %+7.2f  %s"
              % (str(t["time"])[:16], t["root"], t["dir"], t["entry"], t["stop"],
                 t["kind"], "", t["r"], tag))

    print("\n  LIVE journal trades in window:")
    print("  %-17s %-4s %-5s %8s %-10s  %s" % ("time ET", "root", "dir", "liveR", "class", "note"))
    n_match = n_liveonly = 0
    for idx, t in j.iterrows():
        cls = "MATCHED" if idx in used_live else "LIVE-ONLY"
        if idx in used_live:
            n_match += 1
        else:
            n_liveonly += 1
        note = str(t.get("notes", ""))[:58]
        print("  %-17s %-4s %-5s %+8.2f %-10s  %s"
              % (str(t["ts"])[:16], t["root"], t["dir"], t["pnl_r"], cls, note))
    n_missed = sum(1 for s in bt_status if s == "MISSED-BY-BOT")

    matched_live_r = j.loc[sorted(used_live), "pnl_r"].sum()
    matched_bt = bt[[s.startswith("MATCHED") for s in bt_status]]
    liveonly_r = j.loc[[i for i in j.index if i not in used_live], "pnl_r"].sum()
    missed_bt = bt[[s == "MISSED-BY-BOT" for s in bt_status]]
    infra = j[j["pnl_r"] <= -3.0]

    print("\n  SUMMARY")
    print("    backtest stream net: %+0.2fR over %d trades" % (bt["r"].sum(), len(bt)))
    print("    live stream net:     %+0.2fR over %d trades" % (j["pnl_r"].sum(), len(j)))
    print("    matched:   %d  (live %+0.2fR vs backtest %+0.2fR on same setups)"
          % (n_match, matched_live_r, matched_bt["r"].sum()))
    print("    live-only: %d  (net %+0.2fR) -- trades the validated scan would NOT have taken"
          % (n_liveonly, liveonly_r))
    print("    missed:    %d  (backtest net %+0.2fR) -- setups the bot did not take"
          % (n_missed, missed_bt["r"].sum()))
    print("    infra disasters (|R|>3): %d trades, %+0.2fR" % (len(infra), infra["pnl_r"].sum()))
    print("    live net excl. infra:    %+0.2fR" % (j["pnl_r"].sum() - infra["pnl_r"].sum()))

    spent, budget, remaining = dbf.spend_report()
    print("\n  Databento ledger now: spent $%.2f / $%.2f (remaining $%.2f)" % (spent, budget, remaining))
    print("Done.")


if __name__ == "__main__":
    main()
