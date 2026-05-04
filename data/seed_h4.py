"""
NinjaKing H4 Historical Data Seeder
Backfills shared/candles/h4.csv with ~2 years of NQ futures H4 bars
from Yahoo Finance (NQ=F). Run once to give the H4 bias engine enough
context for reliable BOS detection.

Usage:
    python data/seed_h4.py

After running, restart NinjaKingBridge in NT8 -- on the next bar close
NT8 will overwrite h4.csv with live data. Until then the seeded file
provides immediate context for the bias engine.

Requirements:
    pip install yfinance pandas
"""

import os
import sys
import csv
from datetime import datetime, timedelta, timezone

# Ensure project root is on path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _get_h4_path():
    try:
        from config import BASE_DIR
        return os.path.join(BASE_DIR, "shared", "candles", "h4.csv")
    except Exception:
        return os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "shared", "candles", "h4.csv",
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
        print("  Warning: could not read existing h4.csv: %s" % e)
    return existing_ts, rows


def _fetch_from_yahoo(days_back=365):
    """
    Download NQ=F 1-hour bars from Yahoo Finance and resample to 4-hour bars.
    Returns list of dicts: {timestamp, open, high, low, close, volume}
    Timestamps are US/Eastern naive strings matching NT8 format.
    """
    try:
        import yfinance as yf
        import pandas as pd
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
        df_1h  = ticker.history(start=start_dt, end=end_dt, interval="1h", auto_adjust=True)
    except Exception as e:
        print("  Yahoo Finance download failed: %s" % e)
        return []

    if df_1h is None or df_1h.empty:
        print("  No data returned from Yahoo Finance for NQ=F")
        return []

    print("  Downloaded %d 1h bars" % len(df_1h))

    # Normalise columns
    df_1h.columns = [c.lower() for c in df_1h.columns]
    if df_1h.index.tz is None:
        df_1h.index = df_1h.index.tz_localize("UTC")
    df_1h.index = df_1h.index.tz_convert(EASTERN)

    # Resample 1h -> 4h using standard OHLCV rules
    # Anchor to 18:00 ET (CME Globex session open) so H4 bars align with trading hours
    import pandas as pd
    df_4h = df_1h.resample("4h", offset="18h").agg({
        "open":   "first",
        "high":   "max",
        "low":    "min",
        "close":  "last",
        "volume": "sum",
    }).dropna()

    print("  Resampled to %d H4 bars" % len(df_4h))

    bars = []
    for ts, row in df_4h.iterrows():
        # Use ET naive string to match NT8 format
        ts_str = ts.strftime("%Y-%m-%d %H:%M:%S")
        bars.append({
            "timestamp": ts_str,
            "open":      "%.2f" % row["open"],
            "high":      "%.2f" % row["high"],
            "low":       "%.2f" % row["low"],
            "close":     "%.2f" % row["close"],
            "volume":    str(int(row["volume"])),
        })

    return bars


def seed(days_back=365, dry_run=False):
    """
    Seed h4.csv with historical NQ H4 bars, merging with any existing data.
    days_back: how far back to request from Yahoo (max ~730 days for 1h data)
    dry_run:   if True, print what would happen without writing anything
    """
    path = _get_h4_path()
    print("")
    print("  NinjaKing H4 Historical Seeder")
    print("  Target: %s" % path)
    print("")

    existing_ts, existing_rows = _load_existing(path)
    print("  Existing bars: %d" % len(existing_rows))

    new_bars = _fetch_from_yahoo(days_back=days_back)
    if not new_bars:
        print("  No new bars fetched -- check internet connection or install yfinance")
        return

    # Merge: only add bars not already in the file
    added = [b for b in new_bars if b["timestamp"] not in existing_ts]
    print("  New bars to add: %d  (already have: %d)" % (
        len(added), len(new_bars) - len(added)))

    if not added:
        print("  Nothing to add -- h4.csv is already up to date.")
        return

    if dry_run:
        print("  DRY RUN -- would add %d bars, first: %s, last: %s" % (
            len(added), added[0]["timestamp"], added[-1]["timestamp"]))
        return

    # Combine and sort chronologically
    all_rows = existing_rows + added
    all_rows.sort(key=lambda r: r["timestamp"])

    # Keep last 500 bars (same as NT8 bridge limit)
    if len(all_rows) > 500:
        all_rows = all_rows[-500:]

    # Write atomically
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
        print("  ERROR writing h4.csv: %s" % e)
        return

    print("")
    print("  Done. h4.csv now has %d bars." % len(all_rows))
    print("  Date range: %s  ->  %s" % (all_rows[0]["timestamp"], all_rows[-1]["timestamp"]))
    print("")
    print("  The H4 bias engine will use this data immediately on the next bot start.")
    print("  Once NinjaKingBridge starts streaming, NT8 will replace this file with live data.")
    print("")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Seed NinjaKing H4 historical data")
    parser.add_argument("--days",    type=int, default=365, help="Days of history to fetch (default 365)")
    parser.add_argument("--dry-run", action="store_true",  help="Preview without writing")
    args = parser.parse_args()
    seed(days_back=args.days, dry_run=args.dry_run)
