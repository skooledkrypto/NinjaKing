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
    """Return candidate CSV paths in preference order (most preferred first).

    Per-instrument bridge files are named <inst>_<tf>.csv (mnq_m5.csv, mes_m5.csv,
    mcl_m5.csv, ...). MNQ additionally falls back to the legacy bare m5/h1/h4.csv,
    which the original MNQ-chart bridge still writes. Any new instrument (MCL, etc.)
    just needs its chart's NinjaKingBridge exporting <inst>_<tf>.csv -- no code change.
    """
    instrument = instrument.upper()
    tf_key = {"M5": "m5", "H1": "h1", "H4": "h4"}.get(timeframe.upper())
    if not tf_key:
        return []
    if instrument == "MNQ":
        candidates = ["mnq_%s.csv" % tf_key, "%s.csv" % tf_key]   # legacy bare-name fallback
    else:
        candidates = ["%s_%s.csv" % (instrument.lower(), tf_key)]
    base = os.path.join(_shared_dir(), "candles")
    return [os.path.join(base, f) for f in candidates]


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

        # NT8 charts stamp bars in the MACHINE's local timezone (this box is
        # Pacific), but the ENTIRE validated pipeline is Eastern-naive: kill zones,
        # session VWAP, prev-day H/L, and the backtest data are all ET (see
        # _resample_nt8's contract). Convert local->ET at this single entry point.
        # Root cause of the 2026-07-31 zero-trade night: PT-stamped bars matched
        # against ET kill-zone minutes, so is_kill_zone was wrong on most bars and
        # live windows were silently shifted 3h from the validated ones. Delta is
        # computed from the CURRENT offsets (PT->ET is +3h year-round; on an ET
        # machine delta is 0 and this is a no-op).
        local_off = datetime.now().astimezone().utcoffset()
        et_off = datetime.now(pytz.utc).astimezone(pytz.timezone("America/New_York")).utcoffset()
        tz_delta = et_off - local_off
        if tz_delta:
            df["time"] = df["time"] + tz_delta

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
        "balance_feed":          False,   # True only when a real balance= feed was read
        "source":                "default",
    }

    account_dir = os.path.join(_shared_dir(), "account")

    float_keys = {
        "balance", "equity", "unrealized_pnl", "daily_pnl",
        "starting_balance", "eod_dd_floor",
    }
    int_keys = {"open_positions"}

    def _parse_state_file(path, result):
        # utf-8-sig strips NinjaTrader's UTF-8 BOM (else the first key is missed).
        with open(path, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                val = val.strip()
                try:
                    if key == "unrealized_pnl":
                        result["unrealized_pnl"] = result.get("unrealized_pnl", 0.0) + float(val)
                    elif key in float_keys:
                        result[key] = float(val)
                    elif key in int_keys:
                        result[key] = result.get(key, 0) + int(val)
                    elif key in ("session_date", "updated_at"):
                        result[key] = val
                    elif key == "direction" and val.upper() != "FLAT":
                        result["direction"] = val
                except ValueError:
                    pass

    try:
        result      = dict(default)
        found_any   = False

        # 1. REAL account balance/equity/DD from NinjaKingMonitor v2's DEDICATED
        #    file only. We do NOT read state.txt for balance: the old v1 monitor /
        #    strategy write state.txt and v1 may carry the wrong account. Parse this
        #    FIRST; the position files below have no balance= line so cannot clobber it.
        balance_found = False
        bpath = os.path.join(account_dir, "account_balance.txt")
        if os.path.exists(bpath):
            try:
                with open(bpath, "r", encoding="utf-8-sig") as _bf:
                    if any(l.strip().startswith("balance=") for l in _bf):
                        _parse_state_file(bpath, result)
                        balance_found = True
                        found_any = True
            except Exception:
                pass

        # 2. Per-instrument position files (state_MNQ.txt, state_MES.txt) for
        #    direction / contracts / unrealized_pnl / current_price.
        for inst in ("MNQ", "MES"):
            inst_path = os.path.join(account_dir, "state_%s.txt" % inst)
            if os.path.exists(inst_path):
                _parse_state_file(inst_path, result)
                found_any = True

        if not found_any:
            return default

        result["balance_feed"] = balance_found   # True only if a real balance= was read
        result["source"] = "file"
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
