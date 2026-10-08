"""
Trend / other strategy candidates -- backtest research (NO live, NO bot changes).

Runs four user-specified candidates through the EXISTING proven harness in
strategy_research.py (same cost model: $1.40 RT commission + 0.25 spread/side +
1.5pt slippage, 5-contract cap, kill-zone + weekday + 6/day + cooldown guards,
70/30 IS/OOS split). Reports WR, PF, trades/month, avg $/trade, max DD, and
IS-vs-OOS for overfit detection, plus consistency metrics (max single-day % of
profit, green-day %) for the eval's 45%-per-day rule.

Rules per candidate are the user's exact spec. Uses precomputed columns:
  ema20, ema50, atr14, rsi14, vwap_session, dist_vwap_pts, session_high/low,
  ema20_slope, body_ratio, et_minute, et_date, tf_h4_bullish/bearish/neutral.

Run:  python -m backtesting.run_trend_candidates
"""

import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtesting.strategy_research import (
    load_data, precompute_indicators, run_candidate, compute_stats,
    period_months, OOS_FRACTION, DEFAULT_SLIP,
)

# 09:30 ET = minute 570.
OPEN_MIN = 9 * 60 + 30


# ---------------------------------------------------------------------------
# CANDIDATE SCANNERS (factories -> fresh per-run state so IS/OOS don't leak)
# ---------------------------------------------------------------------------

def make_orb(range_min=15, target_mult=1.5, h4_filter=False):
    """ORB: first `range_min`-min range; trade the break; stop at MIDPOINT;
    target target_mult x range height; ONE trade/day; window until 11:00 ET."""
    entered = set()
    or_end = OPEN_MIN + range_min

    def scan(df, i):
        row = df.iloc[i]
        m = int(row["et_minute"]); d = row["et_date"]
        if m < or_end or m > 11 * 60:      # trigger from OR-end to 11:00 ET
            return None
        if d in entered:
            return None
        day = df[(df["et_date"] == d) & (df["et_minute"] >= OPEN_MIN) & (df["et_minute"] < or_end)]
        if day.empty:
            return None
        orh = float(day["high"].max()); orl = float(day["low"].min())
        rng = orh - orl
        if rng < 5 or rng > 100:
            return None
        mid = (orh + orl) / 2.0
        c = float(row["close"])
        if h4_filter:
            long_ok = bool(row["tf_h4_bullish"]); short_ok = bool(row["tf_h4_bearish"])
        else:
            long_ok = short_ok = True
        if c > orh and long_ok:
            entered.add(d)
            return {"direction": "LONG", "entry_px": c, "stop_px": mid,
                    "tp_px": c + target_mult * rng}
        if c < orl and short_ok:
            entered.add(d)
            return {"direction": "SHORT", "entry_px": c, "stop_px": mid,
                    "tp_px": c - target_mult * rng}
        return None
    return scan


def make_vwap_trend(r_target=2.0):
    """VWAP trend-follow: uptrend (ema20>ema50) holding above VWAP, enter on a
    pullback that tags VWAP and closes back up (mirror for shorts)."""
    def scan(df, i):
        row = df.iloc[i]; atr = float(row["atr14"])
        if atr <= 0:
            return None
        e20 = float(row["ema20"]); e50 = float(row["ema50"]); vw = float(row["vwap_session"])
        c = float(row["close"]); o = float(row["open"]); lo = float(row["low"]); hi = float(row["high"])
        if e20 > e50 and c > vw and lo <= vw + 0.25 * atr and c > o:
            stop = min(float(df.iloc[max(0, i - 2):i + 1]["low"].min()), vw) - 0.10 * atr
            if not (0 < c - stop <= 40):
                return None
            return {"direction": "LONG", "entry_px": c, "stop_px": stop, "r_target": r_target}
        if e20 < e50 and c < vw and hi >= vw - 0.25 * atr and c < o:
            stop = max(float(df.iloc[max(0, i - 2):i + 1]["high"].max()), vw) + 0.10 * atr
            if not (0 < stop - c <= 40):
                return None
            return {"direction": "SHORT", "entry_px": c, "stop_px": stop, "r_target": r_target}
        return None
    return scan


def make_trendday(r_target=2.0):
    """Trend-day + pullback: trend confirmed by rising EMA stack holding vs VWAP
    (ema20>ema50, ema20 rising, price>VWAP), enter pullback to EMA20 with-trend."""
    def scan(df, i):
        row = df.iloc[i]; atr = float(row["atr14"])
        if atr <= 0:
            return None
        e20 = float(row["ema20"]); e50 = float(row["ema50"]); slope = float(row["ema20_slope"])
        vw = float(row["vwap_session"]); c = float(row["close"]); o = float(row["open"])
        lo = float(row["low"]); hi = float(row["high"])
        up = e20 > e50 and slope > 0 and c > vw
        dn = e20 < e50 and slope < 0 and c < vw
        if up and lo <= e20 and c > e20 and c > o:
            stop = float(df.iloc[max(0, i - 2):i + 1]["low"].min()) - 0.10 * atr
            if not (0 < c - stop <= 40):
                return None
            return {"direction": "LONG", "entry_px": c, "stop_px": stop, "r_target": r_target}
        if dn and hi >= e20 and c < e20 and c < o:
            stop = float(df.iloc[max(0, i - 2):i + 1]["high"].max()) + 0.10 * atr
            if not (0 < stop - c <= 40):
                return None
            return {"direction": "SHORT", "entry_px": c, "stop_px": stop, "r_target": r_target}
        return None
    return scan


def make_meanrev(ext_mult=1.0):
    """Mean-reversion / range fade on CHOP days (tf_h4_neutral only). Fade a
    >=ext_mult*ATR extension from VWAP with a reversal candle; TIGHT stop beyond
    the extreme; target = VWAP (the mean), floored at 1R."""
    def scan(df, i):
        row = df.iloc[i]; atr = float(row["atr14"])
        if atr <= 0 or not bool(row["tf_h4_neutral"]):
            return None
        dist = float(row["dist_vwap_pts"]); vw = float(row["vwap_session"])
        c = float(row["close"]); o = float(row["open"]); lo = float(row["low"]); hi = float(row["high"])
        if dist <= -ext_mult * atr and c > o:          # extended below VWAP, bullish reversal
            stop = lo - 0.5 * atr
            if not (0 < c - stop <= 40):
                return None
            tp = max(vw, c + (c - stop))               # target VWAP, >= 1R
            return {"direction": "LONG", "entry_px": c, "stop_px": stop, "tp_px": tp}
        if dist >= ext_mult * atr and c < o:           # extended above VWAP, bearish reversal
            stop = hi + 0.5 * atr
            if not (0 < stop - c <= 40):
                return None
            tp = min(vw, c - (stop - c))
            return {"direction": "SHORT", "entry_px": c, "stop_px": stop, "tp_px": tp}
        return None
    return scan


# ---------------------------------------------------------------------------
# CONSISTENCY METRICS (for the eval's 45%-per-day rule)
# ---------------------------------------------------------------------------

def consistency(trades):
    if not trades:
        return {"n_days": 0, "green_pct": 0.0, "max_day_pct": None, "top2_pct": None, "avg_day": 0.0}
    byday = defaultdict(float)
    for t in trades:
        byday[str(t["time"])[:10]] += t["pnl_dollars"]
    days = list(byday.values())
    total = sum(days)
    green = sum(1 for v in days if v > 0)
    pos = sorted([v for v in days if v > 0], reverse=True)
    if total > 0 and pos:
        max_day_pct = 100.0 * pos[0] / total
        top2_pct = 100.0 * sum(pos[:2]) / total
    else:
        max_day_pct = top2_pct = None
    return {"n_days": len(days), "green_pct": 100.0 * green / len(days),
            "max_day_pct": max_day_pct, "top2_pct": top2_pct, "avg_day": total / len(days)}


def avg_per_trade(stats):
    return stats["total_pnl"] / stats["n_trades"] if stats["n_trades"] else 0.0


# ---------------------------------------------------------------------------
# RUN
# ---------------------------------------------------------------------------

VARIANTS = [
    # (label, factory, kwargs, cooldown_bars)
    ("ORB-15min",          make_orb,       dict(range_min=15, target_mult=1.5), 12),
    ("ORB-30min",          make_orb,       dict(range_min=30, target_mult=1.5), 12),
    ("ORB-15min+H4",       make_orb,       dict(range_min=15, target_mult=1.5, h4_filter=True), 12),
    ("VWAP-trend",         make_vwap_trend, dict(r_target=2.0), 6),
    ("TrendDay-pullback",  make_trendday,  dict(r_target=2.0), 6),
    ("MeanRev-chop(H4N)",  make_meanrev,   dict(ext_mult=1.0), 6),
]


def fmt(stats, cons=None):
    s = ("n=%-4d  %.1f/mo  WR %4.1f%%  PF %4.2f  avg$%+7.2f  tot$%+9.0f  maxDD$%7.0f  Lstreak %d"
         % (stats["n_trades"], stats["trades_per_month"], stats["win_rate"], stats["pf"],
            avg_per_trade(stats), stats["total_pnl"], stats["max_dd"], stats["max_loss_streak"]))
    if cons is not None:
        md = ("%.0f%%" % cons["max_day_pct"]) if cons["max_day_pct"] is not None else "n/a"
        s += ("   [days=%d green=%.0f%% maxDay=%s top2=%s]"
              % (cons["n_days"], cons["green_pct"], md,
                 ("%.0f%%" % cons["top2_pct"]) if cons["top2_pct"] is not None else "n/a"))
    return s


def verdict(is_s, oos_s):
    ie, oe = avg_per_trade(is_s), avg_per_trade(oos_s)
    if oos_s["n_trades"] < 30:
        return "INCONCLUSIVE (OOS n<30)"
    if oe <= 0:
        return "FAIL/OVERFIT (OOS expectancy <= 0)" if ie > 0 else "FAIL (negative both)"
    if oos_s["pf"] < 1.1:
        return "WEAK (OOS PF<1.1)"
    if ie > 0 and oe < 0.4 * ie:
        return "MARGINAL (OOS << IS -- overfit risk)"
    return "PASS (OOS positive after costs)"


def main():
    print("Loading NT8 export + precomputing indicators...")
    data = load_data()
    df = precompute_indicators(data["df_m5"], data["df_h1"], data["df_h4"])
    n = len(df)
    split = int(n * (1.0 - OOS_FRACTION))
    is_mo = period_months(df, 200, split)
    oos_mo = period_months(df, split, n)
    print("  M5 bars: %d  (%s -> %s)" % (n, df.iloc[0]["time"], df.iloc[-1]["time"]))
    print("  IS: bars 200..%d (%.1f mo) | OOS: bars %d..%d (%.1f mo)  [70/30]"
          % (split, is_mo, split, n, oos_mo))
    print("  Costs: $1.40 RT commission + 0.25 spread/side + %.1fpt slippage; 5-contract cap\n"
          % DEFAULT_SLIP)

    rows = []
    for label, factory, kw, cd in VARIANTS:
        is_tr = run_candidate(df, factory(**kw), label, slip_pts=DEFAULT_SLIP,
                              i_start=200, i_end=split, cooldown_bars=cd)
        oos_tr = run_candidate(df, factory(**kw), label, slip_pts=DEFAULT_SLIP,
                               i_start=split, i_end=n, cooldown_bars=cd)
        is_s = compute_stats(is_tr, is_mo)
        oos_s = compute_stats(oos_tr, oos_mo)
        oos_c = consistency(oos_tr)
        v = verdict(is_s, oos_s)
        rows.append((label, is_s, oos_s, oos_c, v))
        print("=" * 108)
        print("%s   -->  %s" % (label, v))
        print("  IS : %s" % fmt(is_s))
        print("  OOS: %s" % fmt(oos_s, oos_c))

    # -------- ranking --------
    print("\n" + "=" * 108)
    print("RANKING (out-of-sample, after costs)")
    print("=" * 108)
    ranked = sorted(rows, key=lambda r: avg_per_trade(r[2]), reverse=True)
    print("%-20s %10s %8s %7s %9s %8s  %-28s" %
          ("candidate", "OOS avg$", "OOS PF", "OOS WR", "OOS tot$", "maxDay%", "verdict"))
    print("-" * 108)
    for label, is_s, oos_s, oos_c, v in ranked:
        md = ("%.0f%%" % oos_c["max_day_pct"]) if oos_c["max_day_pct"] is not None else "n/a"
        print("%-20s %+10.2f %8.2f %6.1f%% %+9.0f %8s  %-28s" %
              (label, avg_per_trade(oos_s), oos_s["pf"], oos_s["win_rate"],
               oos_s["total_pnl"], md, v))
    print("\nConsistency note: 'maxDay%%' is the single best day's share of total OOS profit.")
    print("Eval rule = no single day > 45%. Lower maxDay%% + more green days = better eval fit.")


if __name__ == "__main__":
    main()
