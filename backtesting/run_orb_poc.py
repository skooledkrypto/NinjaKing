"""
ORB PROOF-OF-CONCEPT -- does Opening Range Breakout have a real (both-sample) edge
on MNQ after costs? Tests principled variants aimed at fixing the baseline's
negative in-sample result (chop-day false breaks). Backtest only; no live path.

Runs on the existing 16-month MNQ export via the proven strategy_research harness
(session-time aware, VWAP, cost model, 70/30 IS/OOS). Same costs as the sweep
engine: $1.40 RT + 0.25 spread/side + 1.5pt slippage, 5-contract cap.

BAR (proof-of-concept, NOT deployment): a variant is worth expanding only if it is
positive in BOTH IS and OOS after costs, with maxDay < 45% (eval consistency).
A variant positive OOS but negative IS = regime luck, not edge.

Run:  python -m backtesting.run_orb_poc
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.strategy_research import (
    load_data, precompute_indicators, run_candidate, compute_stats,
    period_months, OOS_FRACTION, DEFAULT_SLIP,
)
from backtesting.run_trend_candidates import consistency, avg_per_trade

OPEN_MIN = 9 * 60 + 30


def make_orb2(range_min=15, stop_mode="mid", target=("rng", 1.5), entry_mode="break",
              vwap_align=False, exp_band=None, body_min=0.0, direction="both"):
    """Parameterized ORB. stop_mode: mid|opposite. target: ('rng',mult)|('r',R).
    entry_mode: break|retest. exp_band: (lo,hi) OR_range/ATR band. body_min: breakout
    bar min body_ratio. direction: both|long|short."""
    entered = set()
    broke = {}
    or_end = OPEN_MIN + range_min

    def scan(df, i):
        row = df.iloc[i]
        m = int(row["et_minute"]); d = row["et_date"]
        if m < or_end or m > 11 * 60:
            return None
        if d in entered:
            return None
        day = df[(df["et_date"] == d) & (df["et_minute"] >= OPEN_MIN) & (df["et_minute"] < or_end)]
        if day.empty:
            return None
        orh = float(day["high"].max()); orl = float(day["low"].min()); rng = orh - orl
        if rng < 5 or rng > 100:
            return None
        atr = float(row["atr14"])
        if exp_band and atr > 0:
            r_atr = rng / atr
            if not (exp_band[0] <= r_atr <= exp_band[1]):
                return None
        mid = (orh + orl) / 2.0
        c = float(row["close"]); o = float(row["open"]); h = float(row["high"]); l = float(row["low"])
        vw = float(row["vwap_session"]); br = float(row["body_ratio"])

        long_ok = direction in ("both", "long")
        short_ok = direction in ("both", "short")
        if vwap_align:
            long_ok = long_ok and c > vw
            short_ok = short_ok and c < vw
        if body_min > 0 and br < body_min:
            return None

        def build(dir_, entry):
            s = mid if stop_mode == "mid" else (orl - 1.0 if dir_ == "LONG" else orh + 1.0)
            sig = {"direction": dir_, "entry_px": entry, "stop_px": s}
            if target[0] == "rng":
                sig["tp_px"] = entry + target[1] * rng if dir_ == "LONG" else entry - target[1] * rng
            else:
                sig["r_target"] = target[1]
            return sig

        if entry_mode == "break":
            if c > orh and long_ok:
                entered.add(d); return build("LONG", c)
            if c < orl and short_ok:
                entered.add(d); return build("SHORT", c)
        else:  # retest: break, pull back near the level, close back through
            st = broke.setdefault(d, {"up": False, "dn": False})
            if c > orh:
                st["up"] = True
            if c < orl:
                st["dn"] = True
            if st["up"] and long_ok and l <= orh + 0.15 * rng and c > orh and o <= orh + 0.15 * rng:
                entered.add(d); return build("LONG", c)
            if st["dn"] and short_ok and h >= orl - 0.15 * rng and c < orl and o >= orl - 0.15 * rng:
                entered.add(d); return build("SHORT", c)
        return None
    return scan


VARIANTS = [
    ("base mid-stop 1.5x both",   dict()),
    ("+expansion 0.6-1.4xATR",    dict(exp_band=(0.6, 1.4))),
    ("+VWAP align",               dict(vwap_align=True)),
    ("+momentum body>=0.5",       dict(body_min=0.5)),
    ("opposite-stop 2R",          dict(stop_mode="opposite", target=("r", 2.0))),
    ("long-only",                 dict(direction="long")),
    ("retest entry",              dict(entry_mode="retest")),
    ("2.0x target",               dict(target=("rng", 2.0))),
    ("combo: exp+VWAP+long",      dict(exp_band=(0.6, 1.4), vwap_align=True, direction="long")),
    ("combo: exp+VWAP+oppStop2R", dict(exp_band=(0.6, 1.4), vwap_align=True,
                                       stop_mode="opposite", target=("r", 2.0))),
]


def fmt(s, cons=None):
    out = ("n=%-4d %.1f/mo WR%5.1f%% PF%5.2f avg$%+7.2f tot$%+8.0f DD$%6.0f"
           % (s["n_trades"], s["trades_per_month"], s["win_rate"], s["pf"],
              avg_per_trade(s), s["total_pnl"], s["max_dd"]))
    if cons is not None:
        md = ("%.0f%%" % cons["max_day_pct"]) if cons["max_day_pct"] is not None else "n/a"
        out += "  [green%.0f%% maxDay%s]" % (cons["green_pct"], md)
    return out


def verdict(is_s, oos_s, oos_c):
    ie, oe = avg_per_trade(is_s), avg_per_trade(oos_s)
    if oos_s["n_trades"] < 25:
        return "INCONCLUSIVE (OOS n<25)"
    if ie <= 0 and oe > 0:
        return "NOT EDGE (IS negative -- OOS is regime luck)"
    if ie <= 0 and oe <= 0:
        return "FAIL (negative both)"
    if oe <= 0:
        return "FAIL (OOS<=0 despite IS)"
    # both positive:
    md = oos_c["max_day_pct"]
    if md is not None and md > 45:
        return "PROMISING* but fails consistency (maxDay>45%)"
    return "PROMISING (positive BOTH samples + consistency ok)"


def main():
    print("Loading 16-month MNQ + precomputing...")
    data = load_data()
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"])
    n = len(df); split = int(n * (1.0 - OOS_FRACTION))
    is_mo = period_months(df, 200, split); oos_mo = period_months(df, split, n)
    print("  %d M5 bars %s->%s | IS %.1fmo / OOS %.1fmo | costs: $1.40RT+0.25spr+%.1fpt slip\n"
          % (n, df.iloc[0]["time"], df.iloc[-1]["time"], is_mo, oos_mo, DEFAULT_SLIP))

    rows = []
    for label, kw in VARIANTS:
        is_tr = run_candidate(df, make_orb2(**kw), label, i_start=200, i_end=split)
        oos_tr = run_candidate(df, make_orb2(**kw), label, i_start=split, i_end=n)
        is_s = compute_stats(is_tr, is_mo); oos_s = compute_stats(oos_tr, oos_mo)
        oos_c = consistency(oos_tr)
        v = verdict(is_s, oos_s, oos_c)
        rows.append((label, is_s, oos_s, oos_c, v))
        print("%-28s %s" % (label, v))
        print("   IS : %s" % fmt(is_s))
        print("   OOS: %s" % fmt(oos_s, oos_c))

    print("\n" + "=" * 100)
    print("VERDICT SUMMARY (proof-of-concept bar = positive IS AND OOS after costs)")
    print("=" * 100)
    promising = [r for r in rows if r[4].startswith("PROMISING (")]
    for label, is_s, oos_s, oos_c, v in rows:
        print("  %-28s IS avg$%+7.2f  OOS avg$%+7.2f  ->  %s"
              % (label, avg_per_trade(is_s), avg_per_trade(oos_s), v))
    print("-" * 100)
    if promising:
        print("  >> %d variant(s) cleared the proof-of-concept bar -- worth expanding data + Sim-testing."
              % len(promising))
    else:
        print("  >> NO variant cleared the bar (positive BOTH samples + consistency).")
        print("     ORB does not show validated edge on 16 months. Positive-OOS-only = regime luck.")


if __name__ == "__main__":
    main()
