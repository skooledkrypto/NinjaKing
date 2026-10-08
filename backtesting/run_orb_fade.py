"""
ORB FADE (failed-breakout reversal) -- thesis-driven follow-up.

WHY: run_orb_poc.py showed ORB *breakouts* lose in-sample across 10 variants
(PF 0.51-0.90). If breakouts systematically fail, FADING the failed break may be
+EV -- this is a cousin of the proven sweep strategy (liquidity grab -> reversal).

Rule: price pokes beyond the 9:30-9:45 opening range, then closes back INSIDE ->
fade (short the failed upside break / long the failed downside break). Stop beyond
the poke extreme; target = opposite OR side (range fade) or R-multiple. 1 trade/day.
Same harness + costs + 70/30 IS/OOS. Backtest only.

Run:  python -m backtesting.run_orb_fade
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtesting.strategy_research import (
    load_data, precompute_indicators, run_candidate, compute_stats,
    period_months, OOS_FRACTION, DEFAULT_SLIP)
from backtesting.run_trend_candidates import consistency, avg_per_trade
from backtesting.run_orb_poc import fmt, verdict

OPEN_MIN = 9 * 60 + 30


def make_fade(range_min=15, target="opp", stop_buf=0.25, direction="both"):
    entered = set(); state = {}
    or_end = OPEN_MIN + range_min

    def scan(df, i):
        row = df.iloc[i]; m = int(row["et_minute"]); d = row["et_date"]
        if m < or_end or m > 11 * 60 + 30 or d in entered:
            return None
        day = df[(df["et_date"] == d) & (df["et_minute"] >= OPEN_MIN) & (df["et_minute"] < or_end)]
        if day.empty:
            return None
        orh = float(day["high"].max()); orl = float(day["low"].min()); rng = orh - orl
        if rng < 5 or rng > 100:
            return None
        atr = float(row["atr14"])
        c = float(row["close"]); h = float(row["high"]); l = float(row["low"])
        st = state.setdefault(d, {"pu": False, "pd": False, "ue": orh, "de": orl})
        if h > orh:
            st["pu"] = True; st["ue"] = max(st["ue"], h)
        if l < orl:
            st["pd"] = True; st["de"] = min(st["de"], l)

        if st["pu"] and c < orh and direction in ("both", "short"):
            stop = st["ue"] + stop_buf * atr
            if not (0 < stop - c <= 40):
                return None
            tp = orl if target == "opp" else c - (stop - c) * (2.0 if target == "2r" else 1.5)
            entered.add(d); return {"direction": "SHORT", "entry_px": c, "stop_px": stop, "tp_px": tp}
        if st["pd"] and c > orl and direction in ("both", "long"):
            stop = st["de"] - stop_buf * atr
            if not (0 < c - stop <= 40):
                return None
            tp = orh if target == "opp" else c + (c - stop) * (2.0 if target == "2r" else 1.5)
            entered.add(d); return {"direction": "LONG", "entry_px": c, "stop_px": stop, "tp_px": tp}
        return None
    return scan


VARIANTS = [
    ("fade opp-target both", dict(target="opp")),
    ("fade 1.5R both",       dict(target="1.5r")),
    ("fade 2R both",         dict(target="2r")),
    ("fade opp long-only",   dict(target="opp", direction="long")),
    ("fade opp short-only",  dict(target="opp", direction="short")),
]


def main():
    print("Loading 16-month MNQ + precomputing...")
    data = load_data()
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"])
    n = len(df); split = int(n * (1.0 - OOS_FRACTION))
    is_mo = period_months(df, 200, split); oos_mo = period_months(df, split, n)
    print("  IS %.1fmo / OOS %.1fmo | costs $1.40RT+0.25spr+%.1fpt slip\n" % (is_mo, oos_mo, DEFAULT_SLIP))
    rows = []
    for label, kw in VARIANTS:
        is_s = compute_stats(run_candidate(df, make_fade(**kw), label, i_start=200, i_end=split), is_mo)
        oos_tr = run_candidate(df, make_fade(**kw), label, i_start=split, i_end=n)
        oos_s = compute_stats(oos_tr, oos_mo); oos_c = consistency(oos_tr)
        v = verdict(is_s, oos_s, oos_c)
        rows.append((label, is_s, oos_s, v))
        print("%-24s %s" % (label, v))
        print("   IS : %s" % fmt(is_s))
        print("   OOS: %s" % fmt(oos_s, oos_c))
    print("\n" + "=" * 92)
    good = [r for r in rows if r[3].startswith("PROMISING (")]
    for label, is_s, oos_s, v in rows:
        print("  %-24s IS avg$%+7.2f  OOS avg$%+7.2f  -> %s" % (label, avg_per_trade(is_s), avg_per_trade(oos_s), v))
    print("-" * 92)
    print(("  >> %d fade variant(s) cleared the bar." % len(good)) if good
          else "  >> NO fade variant cleared the bar (positive BOTH samples).")


if __name__ == "__main__":
    main()
