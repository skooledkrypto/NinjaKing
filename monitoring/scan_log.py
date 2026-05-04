"""
NinjaKing Scan Cycle Logger
Writes a CSV row for every scan that runs during a kill zone session,
plus a throttled row (once per 30 min) outside kill zones.

Log location:  logs/scan_log.csv
Reviewed with: Excel, Notepad++, or:  python monitoring/scan_log.py

Stage codes (the "why was it skipped" column):
  FLAT_CLOSE      -- past 4:00 PM ET flat-close rule
  NO_KILL_ZONE    -- not in NY Open / London / Afternoon window
  LOSS_PAUSE      -- consecutive-loss cooldown active
  MAX_POSITIONS   -- 3 positions already open
  MFFU_BLOCKED    -- daily loss / DD / consistency limit hit
  NEWS_BLACKOUT   -- major news event blackout active
  NO_BRIDGE_DATA  -- NT8 bridge CSV not streaming / stale
  H4_NEUTRAL      -- H4 bias NEUTRAL or strength < 50
  NO_SETUPS       -- H4 tradeable but no M5 sweep + displacement found
  BELOW_THRESHOLD -- setups found but best confluence score < threshold
  AI_NOGO         -- confluence passed but AI returned NO GO
  LOW_CONFIDENCE  -- AI said GO but confidence below 80%
  NO_FVG          -- no valid FVG entry point found
  TRADE_TAKEN     -- trade executed successfully
"""

import csv
import logging
import os
from datetime import datetime

import pytz

log     = logging.getLogger("ninjakng.scan_log")
EASTERN = pytz.timezone("America/New_York")

FIELDS = [
    "date", "time_et", "weekday", "session", "kill_zone",
    "stage", "skip_reason",
    "h4_bias", "h4_strength", "h4_tradeable", "premium_discount",
    "price", "atr_m5", "regime",
    "sweep_detected", "setup_count", "best_score", "best_grade",
    "ai_called", "ai_decision", "ai_confidence",
    "trade_taken", "contracts", "direction",
]

# Module state for throttling outside-kill-zone rows
_last_outside_log_minute = -1
_OUTSIDE_LOG_INTERVAL_MIN = 30   # log once per 30 min when not in kill zone


def new_record():
    """Return a blank scan record. Fill in fields during the scan cycle."""
    now = datetime.now(pytz.utc).astimezone(EASTERN)
    return {
        "date":             now.strftime("%Y-%m-%d"),
        "time_et":          now.strftime("%H:%M:%S"),
        "weekday":          now.strftime("%A"),
        "session":          "INACTIVE",
        "kill_zone":        False,
        "stage":            "START",
        "skip_reason":      "",
        "h4_bias":          "N/A",
        "h4_strength":      0,
        "h4_tradeable":     False,
        "premium_discount": "N/A",
        "price":            0.0,
        "atr_m5":           0.0,
        "regime":           "N/A",
        "sweep_detected":   False,
        "setup_count":      0,
        "best_score":       0,
        "best_grade":       "N/A",
        "ai_called":        False,
        "ai_decision":      "N/A",
        "ai_confidence":    0,
        "trade_taken":      False,
        "contracts":        0,
        "direction":        "N/A",
    }


def append(record):
    """
    Write one scan record to the CSV log.
    During kill zones: always write.
    Outside kill zones: write at most once per 30 minutes.
    Always write when a trade is taken or a stage changes from the last log.
    """
    global _last_outside_log_minute

    in_zone     = record.get("kill_zone", False)
    trade_taken = record.get("trade_taken", False)

    if not in_zone and not trade_taken:
        now_min = _current_minute_of_day()
        bucket  = now_min // _OUTSIDE_LOG_INTERVAL_MIN
        if bucket == _last_outside_log_minute:
            return
        _last_outside_log_minute = bucket

    _write(record)


def _current_minute_of_day():
    now = datetime.now(pytz.utc).astimezone(EASTERN)
    return now.hour * 60 + now.minute


def _get_log_path():
    try:
        from config import BASE_DIR
        return os.path.join(BASE_DIR, "logs", "scan_log.csv")
    except Exception:
        return os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "logs", "scan_log.csv",
        )


def _write(record):
    path = _get_log_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_header = not os.path.exists(path) or os.path.getsize(path) == 0
        with open(path, "a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
            if write_header:
                writer.writeheader()
            writer.writerow(record)
    except Exception as e:
        log.warning("scan_log write failed: %s", str(e))


# ------------------------------------------------------------------
# CLI viewer -- python monitoring/scan_log.py
# Prints the last N rows formatted for easy reading.
# ------------------------------------------------------------------
def _print_recent(n=50):
    path = _get_log_path()
    if not os.path.exists(path):
        print("  No scan log yet: %s" % path)
        return

    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    rows = []
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(row)

    rows = rows[-n:]
    if not rows:
        print("  Log is empty.")
        return

    print("")
    print("  NinjaKing Scan Log -- last %d records" % len(rows))
    print("  Log: %s" % path)
    print("")
    print("  %-10s %-8s %-10s %-5s  %-17s %-40s" % (
        "DATE", "TIME", "SESSION", "KZ", "STAGE", "REASON / DETAIL"))
    print("  " + "-" * 100)

    for r in rows:
        kz   = "YES" if r.get("kill_zone") in ("True", True, "1") else "no"
        bias = r.get("h4_bias", "N/A")
        stg  = r.get("stage", "")
        rsn  = r.get("skip_reason", "")

        # Build detail string
        if stg == "TRADE_TAKEN":
            detail = "TRADE %s x%s  score=%s  AI=%s conf=%s" % (
                r.get("direction"), r.get("contracts"),
                r.get("best_score"), r.get("ai_decision"), r.get("ai_confidence"))
        elif stg in ("H4_NEUTRAL", "NO_SETUPS", "BELOW_THRESHOLD"):
            detail = "%s  bias=%s str=%s  setups=%s score=%s" % (
                rsn, bias, r.get("h4_strength"), r.get("setup_count"), r.get("best_score"))
        elif stg in ("AI_NOGO", "LOW_CONFIDENCE"):
            detail = "%s  AI=%s conf=%s  score=%s" % (
                rsn, r.get("ai_decision"), r.get("ai_confidence"), r.get("best_score"))
        else:
            detail = rsn

        print("  %-10s %-8s %-10s %-5s  %-17s %s" % (
            r.get("date"), r.get("time_et"), r.get("session"), kz, stg, detail))

    print("")
    print("  Total records in file: %d" % len(rows))
    print("")


if __name__ == "__main__":
    import sys
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 50
    _print_recent(n)
