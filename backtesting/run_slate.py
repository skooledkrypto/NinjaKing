"""
FULL CANDIDATE SLATE -- 8 strategies, clean back-adjusted MNQ, honest IS/OOS.

Research only. No live code touched. Same rigor as every strategy in this project:
  - Clean back-adjusted continuous MNQ (stitch_continuous), pure MNQ, 364 ORB days.
  - IS = first 2/3 (dev), OOS = last 1/3 (validate), reported SEPARATELY.
  - DIFFERENTIAL realistic slippage: aggressive market/breakout/momentum entries chase
    price = 5.7pt (user's measured avg); passive fade/reversion LIMIT entries = 2.0pt.
    (Caveat: limit entries also carry adverse selection not fully modeled here.)
  - $1.40 RT commission + 0.25 spread/side always applied.
  - <=1-2 principled filters per candidate; negative base signals reported negative.
  - Per candidate: WR, PF, n, trades/mo, avg $/trade, avg R, max DD, consistency profile.
  - Two rankings: OOS expectancy, and consistency-rule fit. Plus family comparison.

Run:  python -m backtesting.run_slate
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.stitch_continuous import inventory, build_continuous
from backtesting.backtest_engine import _resample_nt8
from backtesting.strategy_research import (
    precompute_indicators, run_candidate, compute_stats, period_months,
    scan_vwap_reversion, scan_momentum)
from backtesting.run_orb_poc import make_orb2
from backtesting.run_orb_fade import make_fade
from backtesting.run_trend_candidates import (
    make_meanrev, make_vwap_trend, make_trendday, consistency, avg_per_trade)

OPEN_MIN = 9 * 60 + 30
SLIP_AGGR = 5.7    # market/breakout/momentum entries chase price
SLIP_PASV = 2.0    # fade/reversion limit entries


def make_orb_vol(range_min=15, vol_mult=1.2, target=("rng", 1.5)):
    """ORB breakout with ONE principled filter: break candle volume >= vol_mult x
    trailing 20-bar avg volume (false-breakout research)."""
    entered = set(); or_end = OPEN_MIN + range_min

    def scan(df, i):
        row = df.iloc[i]; m = int(row["et_minute"]); d = row["et_date"]
        if m < or_end or m > 11 * 60 or d in entered:
            return None
        day = df[(df["et_date"] == d) & (df["et_minute"] >= OPEN_MIN) & (df["et_minute"] < or_end)]
        if day.empty:
            return None
        orh = float(day["high"].max()); orl = float(day["low"].min()); rng = orh - orl
        if rng < 5 or rng > 100:
            return None
        vavg = float(df.iloc[max(0, i - 20):i]["volume"].mean())
        if vavg <= 0:
            return None
        vol = float(row["volume"]); mid = (orh + orl) / 2.0; c = float(row["close"])
        if vol < vol_mult * vavg:
            return None
        if c > orh:
            entered.add(d); return {"direction": "LONG", "entry_px": c, "stop_px": mid, "tp_px": c + target[1] * rng}
        if c < orl:
            entered.add(d); return {"direction": "SHORT", "entry_px": c, "stop_px": mid, "tp_px": c - target[1] * rng}
        return None
    return scan


# label, family, make() -> fresh scanner, slippage
SLATE = [
    ("ORB fade",           "reversal",  lambda: make_fade(target="opp"),                       SLIP_PASV),
    ("Mean-rev chop(H4N)", "reversal",  lambda: make_meanrev(ext_mult=1.0),                    SLIP_PASV),
    ("VWAP fade",          "reversal",  lambda: scan_vwap_reversion,                           SLIP_PASV),
    ("ORB +volume",        "breakout",  lambda: make_orb_vol(range_min=15),                    SLIP_AGGR),
    ("ORB retest",         "breakout",  lambda: make_orb2(range_min=15, entry_mode="retest"),  SLIP_AGGR),
    ("Trend-day pullback", "breakout",  lambda: make_trendday(r_target=2.0),                   SLIP_AGGR),
    ("VWAP trend-follow",  "trend",     lambda: make_vwap_trend(r_target=2.0),                 SLIP_AGGR),
    ("Momentum cont.",     "trend",     lambda: scan_momentum,                                 SLIP_AGGR),
]


def main():
    print("Building clean back-adjusted continuous MNQ...")
    rows = inventory()
    cont, _, _ = build_continuous(rows)
    df = precompute_indicators(_resample_nt8(cont, "5min"),
                               _resample_nt8(cont, "1h"), _resample_nt8(cont, "4h"))
    n = len(df); split = int(n * 2.0 / 3.0)
    is_mo = period_months(df, 200, split); oos_mo = period_months(df, split, n)
    print("  span %s -> %s | IS %.1fmo / OOS %.1fmo | slip: aggr %.1fpt / passive %.1fpt\n"
          % (df.iloc[0]["time"], df.iloc[-1]["time"], is_mo, oos_mo, SLIP_AGGR, SLIP_PASV))

    res = []
    for label, fam, make, slip in SLATE:
        is_s = compute_stats(run_candidate(df, make(), label, slip_pts=slip, i_start=200, i_end=split, cooldown_bars=6), is_mo)
        oos_tr = run_candidate(df, make(), label, slip_pts=slip, i_start=split, i_end=n, cooldown_bars=6)
        oos_s = compute_stats(oos_tr, oos_mo); oos_c = consistency(oos_tr)
        res.append(dict(label=label, fam=fam, slip=slip, is_s=is_s, oos_s=oos_s, oos_c=oos_c))

    def verdict(r):
        ie, oe = avg_per_trade(r["is_s"]), avg_per_trade(r["oos_s"])
        if r["oos_s"]["n_trades"] < 25:
            return "INCONCLUSIVE(n<25)"
        if oe > 0 and ie > 0:
            return "CLEARS BAR"
        if oe > 0 >= ie:
            return "regime-luck (IS<0)"
        return "FAIL"

    # ---- full stats per candidate ----
    for r in sorted(res, key=lambda r: avg_per_trade(r["oos_s"]), reverse=True):
        print("=" * 104)
        md = ("%.0f%%" % r["oos_c"]["max_day_pct"]) if r["oos_c"]["max_day_pct"] is not None else "n/a"
        print("%-20s [%-8s slip%.1f]  ->  %s" % (r["label"], r["fam"], r["slip"], verdict(r)))
        for tag, s in (("IS", r["is_s"]), ("OOS", r["oos_s"])):
            print("  %-4s n=%-4d %.1f/mo WR%5.1f%% PF%5.2f avg$%+7.2f avgR%+5.2f DD$%6.0f tot$%+8.0f"
                  % (tag, s["n_trades"], s["trades_per_month"], s["win_rate"], s["pf"],
                     avg_per_trade(s), s["avg_r"], s["max_dd"], s["total_pnl"]))
        print("  OOS consistency: %d days, green %.0f%%, best-day %s of profit (eval rule <45%%)"
              % (r["oos_c"]["n_days"], r["oos_c"]["green_pct"], md))

    # ---- RANK 1: OOS expectancy ----
    print("\n" + "=" * 104)
    print("RANK 1 -- by OUT-OF-SAMPLE expectancy after realistic costs")
    print("=" * 104)
    print("  %-20s %-9s %9s %7s %7s %8s  %-18s" % ("candidate", "family", "OOS avg$", "OOS PF", "OOS WR", "OOS/mo", "verdict"))
    for r in sorted(res, key=lambda r: avg_per_trade(r["oos_s"]), reverse=True):
        print("  %-20s %-9s %+9.2f %7.2f %6.1f%% %7.1f  %-18s"
              % (r["label"], r["fam"], avg_per_trade(r["oos_s"]), r["oos_s"]["pf"],
                 r["oos_s"]["win_rate"], r["oos_s"]["trades_per_month"], verdict(r)))

    # ---- RANK 2: consistency (positive-OOS only meaningful) ----
    print("\n" + "=" * 104)
    print("RANK 2 -- by CONSISTENCY-rule fit (green-day %% high, best-day %% low). Only +OOS matters.")
    print("=" * 104)
    def ckey(r):
        pos = avg_per_trade(r["oos_s"]) > 0
        md = r["oos_c"]["max_day_pct"] if r["oos_c"]["max_day_pct"] is not None else 999
        return (pos, r["oos_c"]["green_pct"], -md)
    for r in sorted(res, key=ckey, reverse=True):
        md = ("%.0f%%" % r["oos_c"]["max_day_pct"]) if r["oos_c"]["max_day_pct"] is not None else "n/a"
        print("  %-20s green %3.0f%%  best-day %-5s  OOS avg$%+7.2f  %s"
              % (r["label"], r["oos_c"]["green_pct"], md, avg_per_trade(r["oos_s"]), verdict(r)))

    # ---- FAMILY comparison ----
    print("\n" + "=" * 104)
    print("FAMILY comparison (mean OOS avg$/trade) -- reversal vs breakout vs trend")
    print("=" * 104)
    fams = {}
    for r in res:
        fams.setdefault(r["fam"], []).append(avg_per_trade(r["oos_s"]))
    for fam, vals in sorted(fams.items(), key=lambda kv: sum(kv[1]) / len(kv[1]), reverse=True):
        print("  %-9s mean OOS avg$/trade = %+7.2f   (candidates: %d)" % (fam, sum(vals) / len(vals), len(vals)))

    clears = [r for r in res if verdict(r) == "CLEARS BAR"]
    print("\n" + "-" * 104)
    if clears:
        print("  >> %d candidate(s) CLEAR the bar (positive BOTH samples): %s"
              % (len(clears), ", ".join(r["label"] for r in clears)))
    else:
        print("  >> NONE clear the bar. No candidate has positive OOS expectancy after realistic costs")
        print("     AND positive in-sample. Keep the proven sweep strategy.")


if __name__ == "__main__":
    main()
