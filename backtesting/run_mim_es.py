"""
run_mim_es.py -- Market Intraday Momentum (MIM) on ES, the shelved lead hypothesis.

MIM was shelved 2026-07-09 with an explicit revival condition: "get ES/MES data"
(the gamma mechanism is cleanest on the S&P complex; MNQ alone was too weak/thin).
We now HAVE 2.5 years of ES 1-min bars (Databento cache), so this is that test.

SIGNAL (one trade/day, flat-by-close by construction -- perfect for TradeDay):
  r_ROD = close(15:30) / open(09:30) - 1
  Enter at 15:30 close in the SIGN of r_ROD, exit at the 16:00 cash close.

Tested exactly like OracleKing/mim_strategy.py: net of MES costs ($1.40 RT
commission + 2 ticks slippage = $2.65/contract RT), 5-fold walk-forward,
unconditional AND with a train-only |r_ROD| strength gate. Per-year splits shown
so we can see if 2026 (the regime Connor worries about) supports it.

Run:  python backtesting/run_mim_es.py
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache", "dbn_ES_1m.csv")

# MES micro contract terms
PV = 5.0            # $ per 1.0 ES point
TICK = 0.25
COMM_RT = 1.40
SLIP_TICKS = 2.0    # ~1 tick each side round-turn
COST_USD = COMM_RT + SLIP_TICKS * TICK * PV   # $2.65 per contract round-turn

OPEN_MIN, SIG_MIN, CLOSE_MIN = 9 * 60 + 30, 15 * 60 + 30, 16 * 60


def build_days():
    df = pd.read_csv(CACHE, parse_dates=["time"])
    df["et_date"] = df["time"].dt.date
    df["et_minute"] = df["time"].dt.hour * 60 + df["time"].dt.minute
    out = []
    for d, day in df.groupby("et_date"):
        m = day.set_index("et_minute")
        if not (OPEN_MIN in m.index and SIG_MIN in m.index):
            continue
        open_px = float(m.loc[OPEN_MIN, "open"] if not isinstance(m.loc[OPEN_MIN], pd.DataFrame) else m.loc[OPEN_MIN].iloc[0]["open"])
        sig_px = float(m.loc[SIG_MIN, "close"] if not isinstance(m.loc[SIG_MIN], pd.DataFrame) else m.loc[SIG_MIN].iloc[0]["close"])
        # exit at the cash close: last bar with minute < 16:00, use its close
        sess = day[(day["et_minute"] >= SIG_MIN) & (day["et_minute"] < CLOSE_MIN)]
        if sess.empty:
            continue
        exit_px = float(sess.iloc[-1]["close"])
        r_rod = sig_px / open_px - 1.0
        if r_rod == 0:
            continue
        sign = 1.0 if r_rod > 0 else -1.0
        gross_usd = sign * (exit_px - sig_px) * PV
        out.append(dict(date=pd.Timestamp(d), r_rod=r_rod, net=gross_usd - COST_USD))
    return pd.DataFrame(out)


def tstat(x):
    x = np.asarray(x, dtype=float)
    if len(x) < 2 or x.std(ddof=1) == 0:
        return 0.0
    return float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x))))


def report(name, x):
    x = np.asarray(x, dtype=float)
    print("    %-26s n=%-5d win=%4.1f%% avg=$%+6.2f total=$%+8.0f t=%+.2f"
          % (name, len(x), 100.0 * (x > 0).mean(), x.mean(), x.sum(), tstat(x)))


def main():
    days = build_days()
    print("=" * 92)
    print("  MIM ON ES (traded as MES, cost $%.2f RT): %d session days, %s -> %s"
          % (COST_USD, len(days), days["date"].iloc[0].date(), days["date"].iloc[-1].date()))
    print("=" * 92)

    print("  UNCONDITIONAL (every day):")
    report("all days", days["net"])
    for y, sub in days.groupby(days["date"].dt.year):
        report("  %d" % y, sub["net"])

    # 5-fold walk-forward with train-only |r_rod| median gate (trade only strong-signal days)
    print("\n  WALK-FORWARD (5 folds; gate = |r_rod| > train median, threshold from TRAIN only):")
    n = len(days)
    edges = np.array_split(np.arange(n), 6)
    pooled_u, pooled_g, fold_pos_u, fold_pos_g = [], [], 0, 0
    for k in range(1, 6):
        tr = days.iloc[:edges[k][0]]
        te = days.iloc[edges[k]]
        thr = tr["r_rod"].abs().median()
        g = te[te["r_rod"].abs() > thr]
        pooled_u.append(te["net"].values)
        pooled_g.append(g["net"].values)
        fold_pos_u += int(te["net"].sum() > 0)
        fold_pos_g += int(g["net"].sum() > 0)
    u = np.concatenate(pooled_u); gg = np.concatenate(pooled_g)
    report("OOS unconditional", u)
    print("      folds positive: %d/5" % fold_pos_u)
    report("OOS |r_rod| gated", gg)
    print("      folds positive: %d/5" % fold_pos_g)
    print("\n  Verdict bar (same as always): pooled t>1.5 and >=3/5 folds positive, or shelve again.")


if __name__ == "__main__":
    main()
