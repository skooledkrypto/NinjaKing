"""
Technical indicators for NinjaKing.
These confirm SMC signals -- they do not generate them.

All functions accept pandas DataFrames with columns:
  time, open, high, low, close, volume
"""

import logging
from datetime import datetime

import numpy as np
import pandas as pd
import pytz

log     = logging.getLogger("ninjakng.technicals")
EASTERN = pytz.timezone("America/New_York")


# ------------------------------------------------------------------
# ATR -- Most Important
# ------------------------------------------------------------------

def calculate_atr(df, period=14):
    """
    Average True Range over period.
    Returns Series aligned with df.index.
    """
    if df is None or len(df) < 2:
        return pd.Series(dtype=float)

    high  = df["high"]
    low   = df["low"]
    close = df["close"]

    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low  - prev_close).abs(),
    ], axis=1).max(axis=1)

    return tr.rolling(window=period, min_periods=1).mean()


def get_current_atr(df, period=14):
    """Return the most recent ATR value as a float."""
    atr = calculate_atr(df, period)
    if atr.empty:
        return 0.0
    return float(atr.iloc[-1])


# ------------------------------------------------------------------
# EMA
# ------------------------------------------------------------------

def calculate_ema(df, period):
    """
    Exponential Moving Average.
    Returns Series aligned with df.index.
    """
    if df is None or len(df) < 1:
        return pd.Series(dtype=float)
    return df["close"].ewm(span=period, adjust=False).mean()


# ------------------------------------------------------------------
# Volume Ratio
# ------------------------------------------------------------------

def calculate_volume_ratio(df, period=20):
    """
    Current volume divided by rolling mean of last N volumes.
    Returns float. > 1.5 = strong institutional move.
    """
    if df is None or len(df) < 2:
        return 1.0
    current = float(df["volume"].iloc[-1])
    avg     = float(df["volume"].rolling(window=period, min_periods=1).mean().iloc[-1])
    if avg == 0:
        return 1.0
    return current / avg


# ------------------------------------------------------------------
# RSI
# ------------------------------------------------------------------

def calculate_rsi(df, period=14):
    """
    Standard RSI.
    Returns Series aligned with df.index.
    Values 0-100. Above 50 = bullish momentum, below 50 = bearish.
    """
    if df is None or len(df) < 2:
        return pd.Series(dtype=float)

    delta  = df["close"].diff()
    gain   = delta.clip(lower=0)
    loss   = (-delta).clip(lower=0)

    avg_gain = gain.ewm(com=period - 1, adjust=False).mean()
    avg_loss = loss.ewm(com=period - 1, adjust=False).mean()

    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


# ------------------------------------------------------------------
# VWAP -- Session Volume Weighted Average Price
# ------------------------------------------------------------------

def calculate_vwap(df_m5, session_start_time=None):
    """
    Session VWAP from session_start_time (09:30 EST by default).
    Resets every session. Returns current VWAP as float.

    df_m5: M5 DataFrame with time, high, low, close, volume
    session_start_time: datetime or None (auto-detect 09:30 today)
    """
    if df_m5 is None or df_m5.empty:
        return 0.0

    df = df_m5.copy()
    df["time"] = pd.to_datetime(df["time"])

    if session_start_time is None:
        # Use 09:30 EST today
        today     = datetime.now(pytz.utc).astimezone(EASTERN).date()
        naive_930 = datetime(today.year, today.month, today.day, 9, 30)
        session_start_time = EASTERN.localize(naive_930)

    # Filter to session bars only
    if df["time"].dt.tz is None:
        df["time"] = df["time"].dt.tz_localize("America/New_York")
    else:
        df["time"] = df["time"].dt.tz_convert("America/New_York")

    session_df = df[df["time"] >= session_start_time].copy()

    if session_df.empty:
        session_df = df.tail(20).copy()

    typical_price = (session_df["high"] + session_df["low"] + session_df["close"]) / 3.0
    cum_tp_vol    = (typical_price * session_df["volume"]).cumsum()
    cum_vol       = session_df["volume"].cumsum()

    vwap_series = cum_tp_vol / cum_vol.replace(0, np.nan)

    if vwap_series.empty or vwap_series.isna().all():
        return float(df["close"].iloc[-1])

    return float(vwap_series.iloc[-1])


def get_vwap_distance(current_price, vwap):
    """
    Return (distance, label) where distance is current_price - vwap.
    label: "NEAR" (within 15 pts), "EXTENDED" (beyond 40 pts), "NORMAL"
    """
    from config import VWAP_NEAR_THRESHOLD, VWAP_EXTENDED_THRESHOLD
    dist = current_price - vwap
    if abs(dist) <= VWAP_NEAR_THRESHOLD:
        return dist, "NEAR"
    if abs(dist) >= VWAP_EXTENDED_THRESHOLD:
        return dist, "EXTENDED"
    return dist, "NORMAL"


# ------------------------------------------------------------------
# ORB -- Opening Range Breakout
# ------------------------------------------------------------------

def calculate_orb(df_m5, orb_date=None):
    """
    Find the Opening Range (09:30-09:35 EST) for the given date.
    Returns dict: orb_high, orb_low, orb_range, valid.
    """
    if df_m5 is None or df_m5.empty:
        return {"orb_high": 0.0, "orb_low": 0.0, "orb_range": 0.0, "valid": False}

    df = df_m5.copy()
    df["time"] = pd.to_datetime(df["time"])

    if df["time"].dt.tz is None:
        df["time"] = df["time"].dt.tz_localize("America/New_York")
    else:
        df["time"] = df["time"].dt.tz_convert("America/New_York")

    if orb_date is None:
        orb_date = datetime.now(pytz.utc).astimezone(EASTERN).date()

    orb_start_dt = EASTERN.localize(datetime(orb_date.year, orb_date.month, orb_date.day, 9, 30))
    orb_end_dt   = EASTERN.localize(datetime(orb_date.year, orb_date.month, orb_date.day, 9, 35))

    orb_bars = df[(df["time"] >= orb_start_dt) & (df["time"] < orb_end_dt)]

    if orb_bars.empty:
        return {"orb_high": 0.0, "orb_low": 0.0, "orb_range": 0.0, "valid": False}

    orb_high  = float(orb_bars["high"].max())
    orb_low   = float(orb_bars["low"].min())
    orb_range = orb_high - orb_low

    return {
        "orb_high":  orb_high,
        "orb_low":   orb_low,
        "orb_range": orb_range,
        "valid":     orb_range > 0,
    }


# ------------------------------------------------------------------
# Market Regime
# ------------------------------------------------------------------

def detect_market_regime(df_m5, atr_period=14, regime_period=20):
    """
    Compare current ATR to 20-period ATR average.
    TRENDING: ratio > 1.5
    RANGING:  ratio < 0.75
    NORMAL:   between
    Returns string.
    """
    if df_m5 is None or len(df_m5) < regime_period + atr_period:
        return "NORMAL"

    atr_series = calculate_atr(df_m5, atr_period)
    if atr_series.empty or len(atr_series) < 2:
        return "NORMAL"

    current_atr = float(atr_series.iloc[-1])
    avg_atr     = float(atr_series.rolling(window=regime_period, min_periods=1).mean().iloc[-1])

    if avg_atr == 0:
        return "NORMAL"

    ratio = current_atr / avg_atr

    if ratio > 1.5:
        return "TRENDING"
    if ratio < 0.75:
        return "RANGING"
    return "NORMAL"


# ------------------------------------------------------------------
# Combined Technical Context
# ------------------------------------------------------------------

def get_technical_context(df_h4, df_m5, session_start=None):
    """
    Build a complete technical context dict from H4 and M5 data.
    Called once per scan cycle and passed to all analysis layers.

    Returns:
        atr_m5, ema20_h4, ema50_h4, ema_aligned,
        volume_ratio_m5, volume_strong, rsi_h4,
        rsi_bullish, vwap, vwap_distance, vwap_distance_label,
        vwap_above, orb_high, orb_low, orb_swept,
        orb_sweep_direction, market_regime, current_price
    """
    context = {
        "atr_m5":               0.0,
        "ema20_h4":             0.0,
        "ema50_h4":             0.0,
        "ema_aligned":          False,
        "volume_ratio_m5":      1.0,
        "volume_strong":        False,
        "rsi_h4":               50.0,
        "rsi_bullish":          True,
        "vwap":                 0.0,
        "vwap_distance":        0.0,
        "vwap_distance_label":  "NORMAL",
        "vwap_above":           True,
        "orb_high":             0.0,
        "orb_low":              0.0,
        "orb_valid":            False,
        "orb_swept":            False,
        "orb_sweep_direction":  "NONE",
        "market_regime":        "NORMAL",
        "current_price":        0.0,
    }

    try:
        if df_m5 is not None and not df_m5.empty:
            context["atr_m5"]          = get_current_atr(df_m5, 14)
            context["volume_ratio_m5"] = calculate_volume_ratio(df_m5, 20)
            context["volume_strong"]   = context["volume_ratio_m5"] >= 1.5
            context["market_regime"]   = detect_market_regime(df_m5)
            context["current_price"]   = float(df_m5["close"].iloc[-1])

            vwap_val = calculate_vwap(df_m5, session_start)
            context["vwap"] = vwap_val
            if context["current_price"] > 0 and vwap_val > 0:
                dist, label = get_vwap_distance(context["current_price"], vwap_val)
                context["vwap_distance"]       = dist
                context["vwap_distance_label"] = label
                context["vwap_above"]          = dist >= 0

            orb = calculate_orb(df_m5)
            context["orb_high"]  = orb["orb_high"]
            context["orb_low"]   = orb["orb_low"]
            context["orb_valid"] = orb["valid"]

    except Exception as e:
        log.error("get_technical_context (m5 section): %s", str(e))

    try:
        if df_h4 is not None and not df_h4.empty:
            ema20 = calculate_ema(df_h4, 20)
            ema50 = calculate_ema(df_h4, 50)

            if not ema20.empty:
                context["ema20_h4"] = float(ema20.iloc[-1])
            if not ema50.empty:
                context["ema50_h4"] = float(ema50.iloc[-1])

            price = float(df_h4["close"].iloc[-1])
            if context["ema20_h4"] > 0 and context["ema50_h4"] > 0:
                context["ema_aligned"] = (
                    (price > context["ema20_h4"] > context["ema50_h4"]) or
                    (price < context["ema20_h4"] < context["ema50_h4"])
                )

            rsi_series = calculate_rsi(df_h4, 14)
            if not rsi_series.empty:
                context["rsi_h4"]      = float(rsi_series.iloc[-1])
                context["rsi_bullish"] = context["rsi_h4"] >= 50.0

    except Exception as e:
        log.error("get_technical_context (h4 section): %s", str(e))

    return context


def get_directional_ema_aligned(tech_context, bias):
    """
    Direction-aware EMA alignment.
    Returns True only when EMAs are stacked in the same direction as bias:
      BULLISH: price > EMA20 > EMA50
      BEARISH: price < EMA20 < EMA50
    The existing ema_aligned in tech_context is direction-agnostic (True for
    either stack direction) and must NOT be used for bias confirmation.
    """
    ema20 = tech_context.get("ema20_h4", 0.0)
    ema50 = tech_context.get("ema50_h4", 0.0)
    price = tech_context.get("current_price", 0.0)
    if bias == "BULLISH":
        return ema50 > 0 and price > ema20 > ema50
    if bias == "BEARISH":
        return ema50 > 0 and price < ema20 < ema50
    return False
