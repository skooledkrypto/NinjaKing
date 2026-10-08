"""
run_pass_sim_v2.py -- pass-probability + TIMELINE for the EXACT book implemented
on 2026-07-17 (per-instrument contract caps, MCL demoted, 0.25% sizing with the
0.35% single-trade allowance, 3 concurrent positions).

Answers Connor's direct question: "what is the projected timeframe with the new
approved instruments added?" -- in three realistic stages:

  STAGE 1 (tonight): MYM(cap5) + MGC(cap2) + MCL(cap1 demoted). No NT8 work needed.
  STAGE 2 (after Connor adds NT8 charts + fixes MHG feed): + MHG(2) SIL(1) MES(1) MNQ(1).
  STAGE 3 (validation caps lifted after ~15 clean fills/instrument): same book,
          caps raised so 0.25% sizing is fully expressed (cap 15, MCL stays 1).

Sizing mirrors run_multi.py exactly: budget = bal*0.25%; if budget can't afford
1 contract but risk <= bal*0.35%, take 1 (the SIL allowance). Also run at 0.35%
budget to show the pay-more-risk-to-go-faster trade-off.

Run:  python backtesting/run_pass_sim_v2.py
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.run_pass_sim import (
    collect_trades, portfolio_stream, simulate,
    START_BAL, DAY_STOP_BOT, DAY_FAIL, MIN_PROFIT_DAY_AMT,
)
from datetime import timedelta

ALLOW_PCT = 0.0035   # MAX_SINGLE_TRADE_RISK_PCT from config.py

# (root, per-instrument contract cap) per stage -- mirrors instruments.py today
STAGES = [
    ("STAGE 1 tonight (MYM5+MGC2+MCL1)",
     {"YM": 5, "GC": 2, "CL": 1}, 3),
    ("STAGE 2 charts up (+MHG2 SIL1 MES1 MNQ1)",
     {"YM": 5, "GC": 2, "CL": 1, "HG": 2, "SI": 1, "ES": 1, "NQ": 1}, 3),
    ("STAGE 3 caps lifted (validation done)",
     {"YM": 15, "GC": 15, "CL": 1, "HG": 15, "SI": 15, "ES": 15, "NQ": 15}, 3),
]
BUDGET_PCTS = [0.0025, 0.0035]


def build_days(taken, caps, budget_pct):
    """Per-day P&L with per-instrument caps + the 1-contract allowance."""
    budget = START_BAL * budget_pct
    allow = START_BAL * ALLOW_PCT
    by_day = {}
    for t in taken:
        by_day.setdefault(t["entry_ts"].date(), []).append(t)
    d0, d1 = min(by_day), max(by_day)
    days, d = [], d0
    while d <= d1:
        if d.weekday() < 5:
            cum, hit_fail = 0.0, False
            for t in sorted(by_day.get(d, []), key=lambda x: x["entry_ts"]):
                if cum <= DAY_STOP_BOT:
                    break
                risk_usd = t["risk_price"] * t["pv"]
                n = int(budget // risk_usd)
                if n < 1 and risk_usd <= allow:
                    n = 1
                n = min(caps.get(t["root"], 0), n)
                if n < 1:
                    continue
                cum += t["r"] * risk_usd * n
                if cum <= DAY_FAIL:
                    hit_fail = True
                    break
            days.append(dict(date=d, pnl=cum, fail=hit_fail,
                             profitable=(cum >= MIN_PROFIT_DAY_AMT)))
        d = d + timedelta(days=1)
    return days


def main():
    roots = sorted({r for _, caps, _ in STAGES for r in caps})
    all_trades = {}
    for root in roots:
        trades, _ = collect_trades(root)
        if trades:
            all_trades[root] = trades
            print("  %s: %d trades" % (root, len(trades)))

    print("\n" + "=" * 104)
    print("  PASS TIMELINE for the IMPLEMENTED book (per-inst caps, MCL demoted, cap3, TradeDay rules)")
    print("  (med days = TRADING days; ~21/month. pass%/bust% from 3,000 sims per cell)")
    print("=" * 104)
    for name, caps, max_conc in STAGES:
        proots = [r for r in caps if r in all_trades]
        taken, skipped = portfolio_stream(all_trades, proots, max_conc)
        print("\n  %s  (%d trades in stream, %d skipped by concurrency)" % (name, len(taken), skipped))
        for regime, cutoff in [("FULL 2024-2026", None), ("2026 ONLY", pd.Timestamp("2026-01-01"))]:
            sub = [t for t in taken if cutoff is None or t["entry_ts"] >= cutoff]
            if len(sub) < 30:
                continue
            for bp in BUDGET_PCTS:
                days = build_days(sub, caps, bp)
                p, b, to, med = simulate(days)
                exp_day = float(np.mean([x["pnl"] for x in days]))
                cal_mo = (med / 21.0) if med > 0 else -1
                print("    %-15s risk %.2f%%: pass %5.1f%%  bust %5.1f%%  timeout %5.1f%% | "
                      "median %s td (~%.1f mo) | exp $%+.0f/day"
                      % (regime, 100 * bp, p, b, to,
                         (med if med > 0 else "-"), cal_mo, exp_day))
    print("\nDone.")


if __name__ == "__main__":
    main()
