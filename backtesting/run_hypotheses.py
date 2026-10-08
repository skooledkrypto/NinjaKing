"""
TRACK 2 -- 3 REASONED strategy hypotheses, strict 3-way split, holdout-validated.

Each hypothesis has a STRUCTURAL reason (not a data-mined filter combo). Tested on
the clean back-adjusted continuous MNQ with a 3-way split:
    DEVELOP (first 50%) / VALIDATE (next 25%) / HOLD-OUT (final 25%, untouched).
Bar: positive expectancy after realistic costs on the HOLD-OUT set. Anything that
only works in develop/validate = overfit, flagged.

Costs: passive fade/limit entries -> 2.0pt slippage + $1.40 RT + 0.25 spread/side.

Hypotheses (all in the proven FADE family -- the only edge the data supports):
  H1 PDH/PDL sweep-reversal: stops cluster beyond prior-day high/low; a poke that
     fails and reclaims is a stop-run reversal. (Same DNA as the sweep, new level.)
  H2 Gap-fill fade: index RTH gaps tend to fill toward the prior close; fade the
     gap with target = prior RTH close. (Documented gap statistics.)
  H3 Initial-Balance fade: an extension beyond the 9:30-10:30 range that fails
     reverts to value on rotational days; fade back to IB midpoint.

Run:  python -m backtesting.run_hypotheses
"""
import os, sys
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtesting.stitch_continuous import inventory, build_continuous
from backtesting.backtest_engine import _resample_nt8
from backtesting.strategy_research import (
    precompute_indicators, run_candidate, compute_stats, period_months)
from backtesting.run_trend_candidates import consistency, avg_per_trade

SLIP = 2.0  # passive fade entries


def add_levels(df):
    df = df.copy()
    op = df[df["et_minute"] == 570].groupby("et_date")["open"].first()
    df["rth_open"] = df["et_date"].map(op)
    rth = df[(df["et_minute"] >= 570) & (df["et_minute"] <= 960)]
    dayclose = rth.groupby("et_date")["close"].last()
    ds = sorted(dayclose.index)
    prevclose = {ds[i]: dayclose[ds[i - 1]] for i in range(1, len(ds))}
    df["prev_rth_close"] = df["et_date"].map(prevclose)
    ib = df[(df["et_minute"] >= 570) & (df["et_minute"] < 630)]
    df["ib_high"] = df["et_date"].map(ib.groupby("et_date")["high"].max())
    df["ib_low"] = df["et_date"].map(ib.groupby("et_date")["low"].min())
    return df


def make_pdhl():
    entered = set()
    def scan(df, i):
        row = df.iloc[i]; d = row["et_date"]; m = int(row["et_minute"])
        if d in entered or m < 570 or m > 11 * 60 + 30:
            return None
        pdh, pdl, atr = row.get("prev_day_high"), row.get("prev_day_low"), float(row["atr14"])
        if pd.isna(pdh) or pd.isna(pdl) or atr <= 0:
            return None
        h, l, c, o = float(row["high"]), float(row["low"]), float(row["close"]), float(row["open"])
        if h > pdh and c < pdh and o <= pdh + 0.3 * atr:
            stop = h + 0.25 * atr
            if 0 < stop - c <= 40:
                entered.add(d); return {"direction": "SHORT", "entry_px": c, "stop_px": stop, "r_target": 2.0}
        if l < pdl and c > pdl and o >= pdl - 0.3 * atr:
            stop = l - 0.25 * atr
            if 0 < c - stop <= 40:
                entered.add(d); return {"direction": "LONG", "entry_px": c, "stop_px": stop, "r_target": 2.0}
        return None
    return scan


def make_gapfill(gap_atr=0.5):
    entered = set()
    def scan(df, i):
        row = df.iloc[i]; d = row["et_date"]; m = int(row["et_minute"])
        if d in entered or m < 570 or m > 11 * 60:
            return None
        ro, pc, atr = row.get("rth_open"), row.get("prev_rth_close"), float(row["atr14"])
        if pd.isna(ro) or pd.isna(pc) or atr <= 0 or abs(ro - pc) < gap_atr * atr:
            return None
        c, o, h, l = float(row["close"]), float(row["open"]), float(row["high"]), float(row["low"])
        if ro > pc and c < o and c < ro:
            stop = h + 0.25 * atr
            if 0 < stop - c <= 40 and pc < c:
                entered.add(d); return {"direction": "SHORT", "entry_px": c, "stop_px": stop, "tp_px": float(pc)}
        if ro < pc and c > o and c > ro:
            stop = l - 0.25 * atr
            if 0 < c - stop <= 40 and pc > c:
                entered.add(d); return {"direction": "LONG", "entry_px": c, "stop_px": stop, "tp_px": float(pc)}
        return None
    return scan


def make_ibfade():
    entered = set()
    def scan(df, i):
        row = df.iloc[i]; d = row["et_date"]; m = int(row["et_minute"])
        if d in entered or m < 630 or m > 13 * 60:
            return None
        ibh, ibl, atr = row.get("ib_high"), row.get("ib_low"), float(row["atr14"])
        if pd.isna(ibh) or pd.isna(ibl) or atr <= 0:
            return None
        c, h, l = float(row["close"]), float(row["high"]), float(row["low"])
        mid = (ibh + ibl) / 2.0
        if h > ibh and c < ibh:
            stop = h + 0.25 * atr
            if 0 < stop - c <= 40 and mid < c:
                entered.add(d); return {"direction": "SHORT", "entry_px": c, "stop_px": stop, "tp_px": mid}
        if l < ibl and c > ibl:
            stop = l - 0.25 * atr
            if 0 < c - stop <= 40 and mid > c:
                entered.add(d); return {"direction": "LONG", "entry_px": c, "stop_px": stop, "tp_px": mid}
        return None
    return scan


HYPS = [
    ("H1 PDH/PDL sweep-rev", make_pdhl),
    ("H2 Gap-fill fade",     make_gapfill),
    ("H3 Initial-Bal fade",  make_ibfade),
]


def stat_line(tag, s, c=None):
    out = "  %-9s n=%-4d WR%5.1f%% PF%5.2f avg$%+7.2f avgR%+5.2f DD$%6.0f" % (
        tag, s["n_trades"], s["win_rate"], s["pf"], avg_per_trade(s), s["avg_r"], s["max_dd"])
    if c:
        out += "  green%.0f%%" % c["green"] if False else ""
    return out


def main():
    print("Building clean continuous MNQ + level columns...")
    rows = inventory()
    cont, _, _ = build_continuous(rows)
    df = precompute_indicators(_resample_nt8(cont, "5min"),
                               _resample_nt8(cont, "1h"), _resample_nt8(cont, "4h"))
    df = add_levels(df)
    n = len(df)
    d1, d2 = int(n * 0.5), int(n * 0.75)
    seg = [("DEVELOP", 200, d1), ("VALIDATE", d1, d2), ("HOLDOUT", d2, n)]
    months = {name: period_months(df, a, b) for name, a, b in seg}
    print("  %d M5 bars | DEVELOP 200..%d | VALIDATE %d..%d | HOLDOUT %d..%d  (slip %.1fpt)\n"
          % (n, d1, d1, d2, d2, n, SLIP))

    results = []
    for label, factory in HYPS:
        print("=" * 92)
        print(label)
        segstats = {}
        for name, a, b in seg:
            tr = run_candidate(df, factory(), label, slip_pts=SLIP, i_start=a, i_end=b, cooldown_bars=6)
            s = compute_stats(tr, months[name])
            segstats[name] = s
            print(stat_line(name, s))
        results.append((label, segstats))

    print("\n" + "=" * 92)
    print("HOLD-OUT VERDICT (untouched final 25% -- the number that counts)")
    print("=" * 92)
    for label, segstats in sorted(results, key=lambda r: avg_per_trade(r[1]["HOLDOUT"]), reverse=True):
        ho = segstats["HOLDOUT"]; dv = segstats["DEVELOP"]; va = segstats["VALIDATE"]
        oe = avg_per_trade(ho)
        if ho["n_trades"] < 20:
            v = "INCONCLUSIVE (holdout n<20)"
        elif oe > 0 and avg_per_trade(dv) > 0 and avg_per_trade(va) > 0:
            v = "CLEARS BAR (positive all 3 incl. holdout)"
        elif oe > 0:
            v = "holdout+ but not all segments (fragile)"
        else:
            v = "FAIL (holdout <= 0)"
        print("  %-22s DEV %+7.2f  VAL %+7.2f  HOLDOUT %+7.2f (PF %.2f, n=%d)  -> %s"
              % (label, avg_per_trade(dv), avg_per_trade(va), oe, ho["pf"], ho["n_trades"], v))

    clears = [r for r in results
              if avg_per_trade(r[1]["HOLDOUT"]) > 0 and r[1]["HOLDOUT"]["n_trades"] >= 20
              and avg_per_trade(r[1]["DEVELOP"]) > 0 and avg_per_trade(r[1]["VALIDATE"]) > 0]
    print("-" * 92)
    if clears:
        print("  >> %d hypothesis(es) CLEAR the holdout bar: %s" % (len(clears), ", ".join(r[0] for r in clears)))
    else:
        print("  >> NONE clear the holdout bar. No new strategy validated. Keep the proven sweep.")


if __name__ == "__main__":
    main()
