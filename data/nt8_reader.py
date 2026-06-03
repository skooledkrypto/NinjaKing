"""
NT8 Reader -- reads candle and account data from the file-based bridge.

NinjaKingBridge.cs writes (applied to MNQ chart):
  shared/candles/mnq_m5.csv  -- last 500 M5 bars, overwritten each bar close
  shared/candles/mnq_h1.csv  -- last 200 H1 bars
  shared/candles/mnq_h4.csv  -- last 500 H4 bars
  (legacy bare names m5/h1/h4.csv accepted as fallback)

NinjaKingBridge.cs writes (applied to MES chart):
  shared/candles/mes_m5.csv  -- MES M5 bars
  shared/candles/mes_h1.csv  -- MES H1 bars
  shared/candles/mes_h4.csv  -- MES H4 bars

NinjaKingMonitor.cs writes:
  shared/account/state.txt   -- key=value account state, updated every 30 sec

db_path parameters are accepted but ignored (kept for API compatibility).
"""

import logging
import os
from datetime import datetime

import pandas as pd
import pytz

log     = logging.getLogger("ninjakng.nt8_reader")
EASTERN = pytz.timezone("America/New_York")


def _shared_dir():
    from config import BASE_DIR
    return os.path.join(BASE_DIR, "shared")


def _candle_paths(timeframe, instrument="MNQ"):
    """Return candidate CSV paths in preference order (most preferred first)."""
    instrument = instrument.upper()
    tf = timeframe.upper()
    if instrument == "MES":
        preferred = {"M5": "mes_m5.csv", "H1": "mes_h1.csv", "H4": "mes_h4.csv"}
        candidates = [preferred.get(tf)]
    else:
        preferred = {"M5": "mnq_m5.csv", "H1": "mnq_h1.csv", "H4": "mnq_h4.csv"}
        legacy    = {"M5": "m5.csv",     "H1": "h1.csv",     "H4": "h4.csv"}
        candidates = [preferred.get(tf), legacy.get(tf)]
    base = os.path.join(_shared_dir(), "candles")
    return [os.path.join(base, f) for f in candidates if f]


def _candle_path(timeframe, instrument="MNQ"):
    """Return first existing CSV path, falling back to preferred path if none exist."""
    paths = _candle_paths(timeframe, instrument)
    for p in paths:
        if os.path.exists(p):
            return p
    return paths[0] if paths else None


def get_candles(timeframe, count=200, db_path=None, instrument="MNQ"):
    """
    Read candles from the NT8 bridge CSV file.
    timeframe: "M5", "H1", or "H4"
    count: most recent N bars to return
    Returns DataFrame sorted oldest to newest.
    Columns: time, open, high, low, close, volume
    Returns empty DataFrame if file not available.
    """
    csv_path = _candle_path(timeframe, instrument)
    if not csv_path:
        log.error("get_candles: unknown timeframe %s", timeframe)
        return pd.DataFrame()

    try:
        if not os.path.exists(csv_path):
            return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])

        df = pd.read_csv(csv_path)

        if "timestamp" in df.columns:
            df.rename(columns={"timestamp": "time"}, inplace=True)

        if "time" not in df.columns:
            return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])

        df["time"] = pd.to_datetime(df["time"])
        df.sort_values("time", inplace=True)
        df.reset_index(drop=True, inplace=True)

        # H4 swing detection needs all available bars -- never cap H4
        if timeframe.upper() != "H4" and count and len(df) > count:
            df = df.tail(count).reset_index(drop=True)

        return df

    except Exception as e:
        log.error("get_candles(%s) failed: %s", timeframe, str(e))
        return pd.DataFrame()


def get_account_state(db_path=None):
    """
    Read account state from shared/account/state.txt.
    Returns dict with balance, daily_pnl, eod_dd_floor, etc.
    Falls back to config defaults if file is unavailable.
    """
    from config import ACCOUNT_BALANCE, MFFU_MAX_EOD_DD

    default = {
        "balance":               ACCOUNT_BALANCE,
        "starting_balance":      ACCOUNT_BALANCE,
        "eod_dd_floor":          ACCOUNT_BALANCE - MFFU_MAX_EOD_DD,
        "daily_pnl":             0.0,
        "eval_total_pnl":        0.0,
        "eval_days_traded":      0,
        "eval_profit_target":    3000.0,
        "eval_daily_loss_limit": 1000.0,
        "eval_max_dd":           2000.0,
        "consistency_daily_max": 0.0,
        "open_positions":        0,
        "unrealized_pnl":        0.0,
        "equity":                ACCOUNT_BALANCE,
        "session_date":          datetime.now().strftime("%Y-%m-%d"),
        "updated_at":            None,
        "source":                "default",
    }

    state_path = os.path.join(_shared_dir(), "account", "state.txt")
    try:
        if not os.path.exists(state_path):
            return default

        result = dict(default)
        result["source"] = "file"

        float_keys = {
            "balance", "equity", "unrealized_pnl", "daily_pnl",
            "starting_balance", "eod_dd_floor",
        }
        int_keys = {"open_positions"}

        with open(state_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                val = val.strip()
                try:
                    if key in float_keys:
                        result[key] = float(val)
                    elif key in int_keys:
                        result[key] = int(val)
                    elif key in ("session_date", "updated_at"):
                        result[key] = val
                except ValueError:
                    pass

        return result

    except Exception as e:
        log.warning("get_account_state failed: %s", str(e))
        return default


def get_candles_mes(timeframe, count=200):
    """Read MES candles from the MES bridge CSV files."""
    return get_candles(timeframe, count, instrument="MES")


def is_bridge_connected(db_path=None, max_age_minutes=10, instrument="MNQ"):
    """
    Return True if the instrument's M5 CSV was modified within max_age_minutes.
    False if file missing or stale.
    """
    csv_path = _candle_path("M5", instrument)
    try:
        if not os.path.exists(csv_path):
            return False
        age_seconds = datetime.now().timestamp() - os.path.getmtime(csv_path)
        return age_seconds < (max_age_minutes * 60)
    except Exception as e:
        log.debug("is_bridge_connected check failed: %s", str(e))
        return False


def is_mes_bridge_connected(max_age_minutes=10):
    """Return True if mes_m5.csv was modified within max_age_minutes."""
    return is_bridge_connected(max_age_minutes=max_age_minutes, instrument="MES")


def get_candle_count(timeframe, db_path=None, instrument="MNQ"):
    """Return the number of candle rows in the CSV file."""
    csv_path = _candle_path(timeframe, instrument)
    try:
        if not csv_path or not os.path.exists(csv_path):
            return 0
        df = pd.read_csv(csv_path)
        return len(df)
    except Exception:
        return 0


def get_candle_count_mes(timeframe):
    """Return the number of MES candle rows."""
    return get_candle_count(timeframe, instrument="MES")
