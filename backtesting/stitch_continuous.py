"""
MNQ continuous back-adjusted stitcher (backtest data prep -- no live path).

PROBLEM: per-quarter MNQ contracts (MNQ 06-25, 09-25, ...) each carry a valid
front-month window, but naive concatenation injects a fake price gap at every
quarterly roll (adjacent contracts trade at different prices). The current
load_nt8_export just dedups timestamps keeping the alphabetically-first file --
NOT back-adjusted, and not even chronological.

THIS: builds ONE clean continuous series by
  1. chronological order by expiry,
  2. roll point = first day the NEXT contract's daily volume exceeds the front's,
  3. back-adjust: newest contract kept as real prices; each older contract shifted
     by the cumulative roll gaps so the series is continuous with no artificial jumps,
  4. resample to M5, and count ORB-eligible days (complete 09:30-09:45 ET range).

Run:  python -m backtesting.stitch_continuous
Output: backtesting/.cache/mnq_continuous_m5.pkl  + a full report.
"""
import glob
import os
import re
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtesting.backtest_engine import _parse_nt8_file, _resample_nt8

FOLDER = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(FOLDER, ".cache", "mnq_continuous_m5.pkl")


def _expiry_key(fname):
    m = re.search(r"MNQ (\d{2})-(\d{2})", fname)
    if not m:
        return 0
    mo, yr = int(m.group(1)), int(m.group(2))
    return (2000 + yr) * 12 + mo


def inventory():
    files = sorted(glob.glob(os.path.join(FOLDER, "MNQ*.txt")), key=_expiry_key)
    rows = []
    for f in files:
        df = _parse_nt8_file(f)
        if df.empty:
            continue
        rows.append({
            "contract": os.path.basename(f).replace(".Last.txt", ""),
            "file": f, "df": df, "key": _expiry_key(os.path.basename(f)),
            "n": len(df), "start": df["time"].iloc[0], "end": df["time"].iloc[-1],
        })
    return rows


def detect_roll(A, B):
    """Roll date + price gap between front A and next B (both 1-min DataFrames)."""
    Ad = A.set_index("time").resample("1D")["volume"].sum()
    Bd = B.set_index("time").resample("1D")["volume"].sum()
    common = Ad.index.intersection(Bd.index)
    common = [d for d in common if Ad[d] > 0 and Bd[d] > 0]
    roll = None
    for d in sorted(common):
        if Bd[d] > Ad[d]:
            roll = d
            break
    if roll is None:
        # fallback: midpoint of the overlap
        roll = sorted(common)[len(common) // 2] if common else A["time"].iloc[-1]
    # gap = median(B.close - A.close) over matched minutes on the roll date
    day = pd.Timestamp(roll).normalize()
    Aday = A[(A["time"] >= day) & (A["time"] < day + pd.Timedelta(days=1))][["time", "close"]]
    Bday = B[(B["time"] >= day) & (B["time"] < day + pd.Timedelta(days=1))][["time", "close"]]
    merged = Aday.merge(Bday, on="time", suffixes=("_A", "_B"))
    gap = float((merged["close_B"] - merged["close_A"]).median()) if not merged.empty else 0.0
    return roll, gap


def build_continuous(rows):
    """Return (continuous_1min_df, rolls_report)."""
    rows = sorted(rows, key=lambda r: r["key"])
    m = len(rows)
    rolls = []  # (roll_date, gap) between rows[k] and rows[k+1]
    for k in range(m - 1):
        roll, gap = detect_roll(rows[k]["df"], rows[k + 1]["df"])
        rolls.append((roll, gap))

    # cumulative back-adjust offsets: newest = 0, older += gap at each roll
    offset = [0.0] * m
    for k in range(m - 2, -1, -1):
        offset[k] = offset[k + 1] + rolls[k][1]

    # segment boundaries: rows[k] used from prev_roll .. this_roll
    segments = []
    for k in range(m):
        lo = pd.Timestamp(rolls[k - 1][0]).normalize() if k > 0 else pd.Timestamp.min
        hi = pd.Timestamp(rolls[k][0]).normalize() if k < m - 1 else pd.Timestamp.max
        seg = rows[k]["df"]
        seg = seg[(seg["time"] >= lo) & (seg["time"] < hi)].copy()
        for c in ["open", "high", "low", "close"]:
            seg[c] = seg[c] + offset[k]
        segments.append(seg)

    cont = pd.concat(segments, ignore_index=True).sort_values("time")
    cont.drop_duplicates(subset=["time"], keep="last", inplace=True)
    cont.reset_index(drop=True, inplace=True)
    return cont, rolls, offset


def orb_eligible_days(df_m5):
    """Count days with a complete 09:30-09:45 ET opening range (bars at :30,:35,:40)."""
    t = df_m5["time"]
    minute = t.dt.hour * 60 + t.dt.minute
    date = t.dt.date
    wk = t.dt.weekday
    d = pd.DataFrame({"date": date, "minute": minute, "wk": wk})
    d = d[d["wk"] < 5]
    need = {9 * 60 + 30, 9 * 60 + 35, 9 * 60 + 40}
    ok = d[d["minute"].isin(need)].groupby("date")["minute"].nunique()
    return int((ok >= 3).sum()), int(d["date"].nunique())


def main():
    print("=" * 92)
    print("INVENTORY -- MNQ per-contract export files in backtesting/")
    print("=" * 92)
    rows = inventory()
    for r in sorted(rows, key=lambda r: r["key"]):
        print("  %-12s %8d 1-min bars   %s  ->  %s"
              % (r["contract"], r["n"], str(r["start"])[:10], str(r["end"])[:10]))
    print("  TOTAL contracts: %d" % len(rows))

    print("\n" + "=" * 92)
    print("BACK-ADJUSTED STITCH -- roll points (volume crossover) + price gaps")
    print("=" * 92)
    cont, rolls, offset = build_continuous(rows)
    ordered = sorted(rows, key=lambda r: r["key"])
    for k in range(len(rolls)):
        roll, gap = rolls[k]
        print("  %-10s -> %-10s  roll %s  gap %+7.2f pts"
              % (ordered[k]["contract"], ordered[k + 1]["contract"], str(roll)[:10], gap))
    print("  cumulative back-adjust offsets (oldest->newest): %s"
          % ["%+.1f" % o for o in offset])

    m5 = _resample_nt8(cont, "5min")
    orb_days, total_days = orb_eligible_days(m5)

    print("\n" + "=" * 92)
    print("CONTINUOUS SERIES RESULT")
    print("=" * 92)
    print("  1-min bars       : %d" % len(cont))
    print("  M5 bars          : %d" % len(m5))
    print("  Span             : %s  ->  %s" % (str(cont['time'].iloc[0])[:10], str(cont['time'].iloc[-1])[:10]))
    span_days = (cont["time"].iloc[-1] - cont["time"].iloc[0]).days
    print("  Calendar span    : %d days (~%.1f months)" % (span_days, span_days / 30.4))
    print("  Trading days     : %d" % total_days)
    print("  ORB-eligible days: %d  (complete 09:30-09:45 ET range)" % orb_days)
    thresh = 200
    if orb_days >= thresh:
        print("  >> %d >= %d -- ENOUGH for a trustworthy ORB test." % (orb_days, thresh))
    else:
        print("  >> %d < %d -- need more history (older quarters)." % (orb_days, thresh))

    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    m5.to_pickle(CACHE)
    print("\n  Saved continuous M5 -> %s" % CACHE)


if __name__ == "__main__":
    main()
