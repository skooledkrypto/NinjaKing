"""
NinjaKing H1 Historical Data Seeder
Backfills shared/candles/h1.csv with ~90 days of NQ futures 1-hour bars
from Yahoo Finance (NQ=F). Run once to give the H1 structure engine enough
history for reliable Order Block, FVG, and CHoCH detection (up to 25
confluence points).

Usage:
    python data/seed_h1.py
    python data/seed_h1.py --days 180
    python data/seed_h1.py --dry-run

After running, restart NinjaKingBridge in NT8 -- on the next bar close
NT8 will overwrite h1.csv with live data. Until then the seeded file
provides immediate context.

Requirements:
    pip install yfinance pandas
"""

import os
import sys
import csv
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _get_h1_path():
    try:
        from config import BASE_DIR
        return os.path.join(BASE_DIR, "shared", "candles", "h1.csv")
    except Exception:
        return os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "shared", "candles", "h1.csv",
        )


def _load_existing(path):
    """Return a set of timestamp strings already in the CSV."""
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return set(), []
    existing_ts = set()
    rows = []
    try:
        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                ts = row.get("timestamp", "")
                if ts:
                    existing_ts.add(ts)
                    rows.append(row)
    except Exception as e:
        print("  Warning: could not read existing h1.csv: %s" % e)
    return existing_ts, rows


def _fetch_from_yahoo(days_back=90):
    """
    Download NQ=F 1-hour bars from Yahoo Finance.
    1h bars ARE the H1 bars -- no resampling needed.
    Returns list of dicts: {timestamp, open, high, low, close, volume}
    Timestamps are US/Eastern naive strings matching NT8 format.
    """
    try:
        import yfinance as yf
    except ImportError:
        print("")
        print("  ERROR: yfinance not installed.")
        print("  Run:  pip install yfinance pandas")
        print("")
        return []

    import pytz
    EASTERN = pytz.timezone("America/New_York")

    end_dt   = datetime.now(timezone.utc)
    start_dt = end_dt - timedelta(days=days_back)

    print("  Downloading NQ=F 1h bars from Yahoo Finance (%d days)..." % days_back)
    try:
        ticker = yf.Ticker("NQ=F")
        df     = ticker.history(start=start_dt, end=end_dt, interval="1h", auto_adjust=True)
    except Exception as e:
        print("  Yahoo Finance download failed: %s" % e)
        return []

    if df is None or df.empty:
        print("  No data returned from Yahoo Finance for NQ=F")
        return []

    print("  Downloaded %d H1 bars" % len(df))

    df.columns = [c.lower() for c in df.columns]
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    df.index = df.index.tz_convert(EASTERN)

    bars = []
    for ts, row in df.iterrows():
        ts_str = ts.strftime("%Y-%m-%d %H:%M:%S")
        bars.append({
            "timestamp": ts_str,
            "open":      "%.2f" % row["open"],
            "high":      "%.2f" % row["high"],
            "low":       "%.2f" % row["low"],
            "close":     "%.2f" % row["close"],
            "volume":    str(int(row.get("volume", 0))),
        })

    return bars


def seed(days_back=90, dry_run=False):
    """
    Seed h1.csv with historical NQ H1 (1-hour) bars, merging with existing data.
    days_back: how far back to fetch (Yahoo Finance caps 1h data at ~730 days)
    dry_run:   print what would happen without writing
    """
    path = _get_h1_path()
    print("")
    print("  NinjaKing H1 Historical Seeder")
    print("  Target: %s" % path)
    print("")

    existing_ts, existing_rows = _load_existing(path)
    print("  Existing bars: %d" % len(existing_rows))

    new_bars = _fetch_from_yahoo(days_back=days_back)
    if not new_bars:
        print("  No bars fetched -- check internet connection or install yfinance")
        return

    added = [b for b in new_bars if b["timestamp"] not in existing_ts]
    print("  New bars to add: %d  (already have: %d)" % (
        len(added), len(new_bars) - len(added)))

    if not added:
        print("  Nothing to add -- h1.csv is already up to date.")
        return

    if dry_run:
        print("  DRY RUN -- would add %d bars, first: %s, last: %s" % (
            len(added), added[0]["timestamp"], added[-1]["timestamp"]))
        return

    all_rows = existing_rows + added
    all_rows.sort(key=lambda r: r["timestamp"])

    # Keep last 500 bars to match NT8 bridge export limit
    if len(all_rows) > 500:
        all_rows = all_rows[-500:]

    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fields = ["timestamp", "open", "high", "low", "close", "volume"]
    try:
        with open(tmp, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(all_rows)
        if os.path.exists(path):
            os.remove(path)
        os.rename(tmp, path)
    except Exception as e:
        print("  ERROR writing h1.csv: %s" % e)
        return

    print("")
    print("  Done. h1.csv now has %d bars." % len(all_rows))
    print("  Date range: %s  ->  %s" % (all_rows[0]["timestamp"], all_rows[-1]["timestamp"]))
    print("")
    print("  H1 OB/FVG/CHoCH detection will use this immediately on the next bot start.")
    print("  Once NinjaKingBridge starts streaming, NT8 will replace this file with live data.")
    print("")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Seed NinjaKing H1 historical data")
    parser.add_argument("--days",    type=int, default=90, help="Days of history to fetch (default 90)")
    parser.add_argument("--dry-run", action="store_true",  help="Preview without writing")
    args = parser.parse_args()
    seed(days_back=args.days, dry_run=args.dry_run)
