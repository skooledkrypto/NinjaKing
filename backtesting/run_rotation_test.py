"""
run_rotation_test.py -- does DYNAMIC instrument rotation beat a static book?

THE ADAPTATION HYPOTHESIS: the sweep edge rotates between instruments (CL was
+0.30R in 2024-25, -0.05R in 2026; SI went from +0.04R to +0.61R). Instead of a
fixed instrument list, re-weight monthly: trade only instruments whose TRAILING
6-month sweep expectancy is positive. Decayed instruments bench themselves; when
they recover they re-enter. No new edge needed -- this is defense against the
"market is changing" problem using only data we already have at each point in time.

Uses the same validated trade streams as run_pass_sim (2.0x stop / 3R, real micro
costs). NO look-ahead: month M's roster is decided from trades before month M.

Run:  python backtesting/run_rotation_test.py
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.run_pass_sim import collect_trades, portfolio_stream

ROOTS = ["CL", "YM", "RTY", "GC", "HG", "SI", "ES", "NQ"]
TRAIL_MONTHS = 6
WARMUP_MONTHS = 8   # first months have no trailing window -> skipped from comparison


def month_key(ts):
    return ts.year * 12 + ts.month


def main():
    all_trades = {}
    for root in ROOTS:
        trades, _ = collect_trades(root)
        if trades:
            all_trades[root] = trades
            print("  %s: %d trades" % (root, len(trades)))

    # Static book = everything through the live concurrency caps (1/instrument, 3 total)
    static, _ = portfolio_stream(all_trades, list(all_trades), max_conc=3)

    # Rotation: for each calendar month, roster = roots with positive trailing-6mo total R
    # (decided ONLY from trades that closed before the month starts)
    by_root_month = {}
    for root, trs in all_trades.items():
        for t in trs:
            by_root_month.setdefault((root, month_key(t["entry_ts"])), []).append(t["r"])

    months = sorted({month_key(t["entry_ts"]) for trs in all_trades.values() for t in trs})
    roster_by_month = {}
    for m in months:
        roster = []
        for root in all_trades:
            trail = [r for mm in range(m - TRAIL_MONTHS, m)
                     for r in by_root_month.get((root, mm), [])]
            if len(trail) >= 10 and np.sum(trail) > 0:
                roster.append(root)
        roster_by_month[m] = roster

    start_m = months[0] + WARMUP_MONTHS
    stat_rs = [t["r"] for t in static if month_key(t["entry_ts"]) >= start_m]

    rotated = {root: [t for t in trs] for root, trs in all_trades.items()}
    rot_stream, _ = portfolio_stream(rotated, list(rotated), max_conc=3)
    rot_rs = [t["r"] for t in rot_stream
              if month_key(t["entry_ts"]) >= start_m
              and t["root"] in roster_by_month.get(month_key(t["entry_ts"]), [])]

    def rep(name, rs):
        rs = np.asarray(rs, dtype=float)
        sd = rs.std(ddof=1)
        t = rs.mean() / (sd / np.sqrt(len(rs))) if sd > 0 else 0.0
        n_mo = len({month_key(x["entry_ts"]) for x in static}) - WARMUP_MONTHS
        print("  %-22s n=%-5d %5.1f/mo WR=%4.1f%% exp=%+.3fR totalR=%+7.1f t=%+.2f"
              % (name, len(rs), len(rs) / max(1, n_mo), 100.0 * (rs > 0).mean(),
                 rs.mean(), rs.sum(), t))

    print("\n" + "=" * 96)
    print("  ROTATION TEST (trailing %dmo roster, no look-ahead, cap3, months after warmup)" % TRAIL_MONTHS)
    print("=" * 96)
    rep("STATIC 8-book", stat_rs)
    rep("ROTATED (trail>0)", rot_rs)
    print("\n  Roster size by month (last 12):")
    for m in months[-12:]:
        names = ",".join(sorted(roster_by_month.get(m, [])))
        print("    %d-%02d: %d [%s]" % (m // 12, m % 12 or 12, len(roster_by_month.get(m, [])), names))


if __name__ == "__main__":
    main()
