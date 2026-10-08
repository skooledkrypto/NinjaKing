"""
SWEEP STRATEGY DIAGNOSTIC -- where does the proven edge concentrate, is it
consistent, and can dropping weak slices improve it (validated OUT-OF-SAMPLE)?

Research only. No live code touched. Runs the REAL sweep backtester
(NinjaKingBacktester) over the clean back-adjusted continuous MNQ series, then
slices its trades by session / H4 regime / direction / confluence / weekday.
Any proposed filter is chosen on IN-SAMPLE and validated on OUT-OF-SAMPLE.

Costs: realistic 5.7pt slippage (user's measured avg) + $1.40 RT + spread.

Run:  python -m backtesting.diagnose_sweep
"""
import os, sys, json
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtesting.stitch_continuous import inventory, build_continuous
from backtesting.backtest_engine import NinjaKingBacktester, _resample_nt8

CSV = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache", "mnq_continuous.csv")
TRADES_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache", "sweep_trades.json")
SLIP = 5.7


def stats(d):
    n = len(d)
    if n == 0:
        return dict(n=0, wr=0.0, pf=0.0, avg=0.0, tot=0.0, r=0.0)
    w = int((d["pnl_dollars"] > 0).sum())
    gw = d.loc[d["pnl_dollars"] > 0, "pnl_dollars"].sum()
    gl = abs(d.loc[d["pnl_dollars"] < 0, "pnl_dollars"].sum())
    tot = d["pnl_dollars"].sum()
    return dict(n=n, wr=100.0 * w / n, pf=(gw / gl if gl > 0 else 9.99),
                avg=tot / n, tot=tot, r=d["pnl_r"].mean())


def consistency(d):
    if d.empty:
        return dict(days=0, green=0.0, maxday=None)
    byday = d.groupby("date")["pnl_dollars"].sum()
    total = byday.sum()
    green = 100.0 * (byday > 0).sum() / len(byday)
    pos = byday[byday > 0].sort_values(ascending=False)
    maxday = (100.0 * pos.iloc[0] / total) if (total > 0 and len(pos)) else None
    return dict(days=len(byday), green=green, maxday=maxday)


def line(tag, s):
    return ("  %-14s n=%-4d WR%5.1f%% PF%5.2f avg$%+7.2f avgR%+5.2f tot$%+8.0f"
            % (tag, s["n"], s["wr"], s["pf"], s["avg"], s["r"], s["tot"]))


def slice_report(df, col, title):
    print("\n-- by %s --" % title)
    for val, g in sorted(df.groupby(col), key=lambda kv: stats(kv[1])["avg"], reverse=True):
        s = stats(g)
        print("  %-12s n=%-4d WR%5.1f%% PF%5.2f avg$%+7.2f tot$%+8.0f" %
              (str(val), s["n"], s["wr"], s["pf"], s["avg"], s["tot"]))


def main():
    if os.path.exists(TRADES_CACHE):
        with open(TRADES_CACHE) as f:
            trades = json.load(f)
        print("Loaded %d cached sweep trades (delete %s to re-run backtest)"
              % (len(trades), os.path.basename(TRADES_CACHE)))
    else:
        print("Building clean continuous CSV for the sweep backtester...")
        rows = inventory()
        cont, _, _ = build_continuous(rows)
        m5 = _resample_nt8(cont, "5min")
        os.makedirs(os.path.dirname(CSV), exist_ok=True)
        m5.to_csv(CSV, index=False)
        print("  wrote %d M5 bars -> %s" % (len(m5), CSV))
        print("Running REAL sweep backtester (min_cf=90, disable_mffu, slip %.1fpt)..." % SLIP)
        bt = NinjaKingBacktester("2025-01-01", "2026-07-10", csv_path=CSV,
                                 min_confluence=90, disable_mffu=True, slippage_pts=SLIP)
        bt.load_data()
        trades = bt.run()
        if not trades:
            print("  No trades produced -- cannot diagnose.")
            return
        with open(TRADES_CACHE, "w") as f:
            json.dump(trades, f, default=str)

    df = pd.DataFrame(trades)
    df["dt"] = pd.to_datetime(df["entry_time"], utc=True).dt.tz_convert("America/New_York")
    df["date"] = df["dt"].dt.date
    df["dow"] = df["dt"].dt.day_name().str[:3]
    df["cf_bucket"] = pd.cut(df["confluence"], [0, 92, 95, 98, 100],
                             labels=["90-92", "93-95", "96-98", "99-100"])

    dates = sorted(df["date"].unique())
    split_date = dates[int(len(dates) * 2 / 3)]
    is_df = df[df["date"] < split_date]
    oos_df = df[df["date"] >= split_date]

    print("\n" + "=" * 92)
    print("SWEEP BASELINE  (%d trades over %d trading days, %s -> %s)"
          % (len(df), df["date"].nunique(), dates[0], dates[-1]))
    print("=" * 92)
    print(line("IN-SAMPLE", stats(is_df)))
    print(line("OUT-SAMPLE", stats(oos_df)))
    cB = consistency(oos_df)
    print("  OOS consistency: %d days, green %.0f%%, best-day %s of profit"
          % (cB["days"], cB["green"], ("%.0f%%" % cB["maxday"]) if cB["maxday"] else "n/a"))

    # ---- where the edge concentrates (full sample) ----
    print("\n" + "=" * 92)
    print("WHERE THE EDGE CONCENTRATES (full sample, ranked by avg $/trade)")
    print("=" * 92)
    slice_report(df, "session", "SESSION")
    slice_report(df, "h4_bias_dir", "H4 REGIME")
    slice_report(df, "direction", "DIRECTION")
    slice_report(df, "cf_bucket", "CONFLUENCE")
    slice_report(df, "dow", "WEEKDAY")

    # ---- improvement test: drop IS-negative buckets, validate OOS ----
    print("\n" + "=" * 92)
    print("IMPROVEMENT TEST -- drop slices that are NEGATIVE in-sample, validate OOS")
    print("=" * 92)
    drops = {}
    for col in ["session", "h4_bias_dir", "cf_bucket"]:
        neg = [v for v, g in is_df.groupby(col) if stats(g)["avg"] < 0 and stats(g)["n"] >= 10]
        drops[col] = neg
        if neg:
            print("  IS-negative %s (>=10 trades): %s" % (col, neg))

    def keep(row):
        for col, neg in drops.items():
            if row[col] in neg:
                return False
        return True

    filt_oos = oos_df[oos_df.apply(keep, axis=1)]
    print("\n  OOS baseline : %s" % line("", stats(oos_df)).strip())
    print("  OOS filtered : %s" % line("", stats(filt_oos)).strip())
    cF = consistency(filt_oos)
    print("  OOS filtered consistency: %d days, green %.0f%%, best-day %s"
          % (cF["days"], cF["green"], ("%.0f%%" % cF["maxday"]) if cF["maxday"] else "n/a"))
    b, f = stats(oos_df)["avg"], stats(filt_oos)["avg"]
    verdict = ("IMPROVES OOS expectancy (validated)" if f > b and stats(filt_oos)["n"] >= 20
               else "no robust OOS improvement")
    print("\n  >> Dropping IS-negative slices: OOS avg$/trade %+.2f -> %+.2f  [%s]" % (b, f, verdict))


if __name__ == "__main__":
    main()
