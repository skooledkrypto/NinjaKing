"""
H4 Bias Engine
Determines market direction using SMC Break of Structure + EMA + RSI.
Must return a clear BULLISH or BEARISH bias for a trade to be considered.
NEUTRAL = no trade.
"""

import logging
from collections import deque

import numpy as np
import pandas as pd

log = logging.getLogger("ninjakng.h4_bias")


def _find_swing_highs_lows(df, lookback=3):
    """
    Detect swing highs and lows using a simple pivot approach.
    lookback: candles required on each side to confirm pivot.
    Returns two boolean Series: swing_high, swing_low.
    """
    n  = len(df)
    sh = [False] * n
    sl = [False] * n

    for i in range(lookback, n - lookback):
        window_h = df["high"].iloc[i - lookback: i + lookback + 1]
        window_l = df["low"].iloc[i - lookback: i + lookback + 1]

        if df["high"].iloc[i] == window_h.max():
            sh[i] = True
        if df["low"].iloc[i] == window_l.min():
            sl[i] = True

    return pd.Series(sh, index=df.index), pd.Series(sl, index=df.index)


def calculate_h4_bias(df_h4, tech_context):
    """
    Analyse H4 candles for SMC bias direction.

    df_h4: DataFrame with time, open, high, low, close, volume (H4 bars)
    tech_context: dict from technical_indicators.get_technical_context()

    Returns dict:
        bias:           "BULLISH" / "BEARISH" / "NEUTRAL"
        strength:       0-100
        premium_discount: "PREMIUM" / "DISCOUNT" / "EQUILIBRIUM"
        swing_high:     float
        swing_low:      float
        last_bos_level: float
        bos_levels:     list of floats
        ema_aligned:    bool
        rsi_aligned:    bool
        tradeable:      bool
    """
    result = {
        "bias":             "NEUTRAL",
        "strength":         0,
        "premium_discount": "EQUILIBRIUM",
        "swing_high":       0.0,
        "swing_low":        0.0,
        "last_bos_level":   0.0,
        "bos_levels":       [],
        "ema_aligned":      False,
        "rsi_aligned":      False,
        "tradeable":        False,
        "reason":           "",
    }

    n_bars = 0 if df_h4 is None else len(df_h4)

    if df_h4 is None or n_bars < 10:
        result["reason"] = "Insufficient H4 data -- %d bars (need 10+)" % n_bars
        log.debug("h4_bias: %s", result["reason"])
        return result

    # Fewer than 30 bars: still attempt bias with reduced lookback (set on line 91)
    # instead of hard-returning NEUTRAL. Log a warning so it's visible.
    if n_bars < 30:
        log.warning("h4_bias: only %d H4 bars -- using lookback=2, result less reliable", n_bars)

    try:
        df = df_h4.copy().reset_index(drop=True)

        # ----------------------------------------------------------
        # 1. Swing detection
        # Reduce lookback to 2 on thin data so pivots can still be found
        # ----------------------------------------------------------
        lookback = 2 if len(df) < 50 else 3
        swing_high_mask, swing_low_mask = _find_swing_highs_lows(df, lookback=lookback)

        swing_highs = df.loc[swing_high_mask, "high"].tolist()
        swing_lows  = df.loc[swing_low_mask,  "low"].tolist()

        # Keep last 10 swings for BOS detection
        recent_swing_highs = swing_highs[-10:] if swing_highs else []
        recent_swing_lows  = swing_lows[-10:]  if swing_lows  else []

        if not recent_swing_highs or not recent_swing_lows:
            return result

        last_swing_high = recent_swing_highs[-1]
        last_swing_low  = recent_swing_lows[-1]

        result["swing_high"] = last_swing_high
        result["swing_low"]  = last_swing_low

        # ----------------------------------------------------------
        # 2. Break of Structure detection
        # ----------------------------------------------------------
        bos_bullish = 0  # count of bullish BOS events
        bos_bearish = 0
        bos_levels  = []

        # Check last 30 bars for BOS
        recent = df.tail(30)
        for idx in recent.index:
            c_close = df.loc[idx, "close"]

            # BOS bullish: close above a recent swing high
            for sh in recent_swing_highs:
                if c_close > sh and sh not in bos_levels:
                    bos_bullish += 1
                    bos_levels.append(sh)
                    break

            # BOS bearish: close below a recent swing low
            for sl in recent_swing_lows:
                if c_close < sl and sl not in bos_levels:
                    bos_bearish += 1
                    bos_levels.append(sl)
                    break

        # Keep last 3 BOS levels
        bos_levels = bos_levels[-3:] if len(bos_levels) > 3 else bos_levels
        result["bos_levels"]     = bos_levels
        result["last_bos_level"] = bos_levels[-1] if bos_levels else 0.0

        # ----------------------------------------------------------
        # 3. Determine bias from BOS counts
        # ----------------------------------------------------------
        if bos_bullish >= 2 and bos_bullish > bos_bearish:
            bias     = "BULLISH"
            strength = min(100, 60 + (bos_bullish - bos_bearish) * 10)
        elif bos_bearish >= 2 and bos_bearish > bos_bullish:
            bias     = "BEARISH"
            strength = min(100, 60 + (bos_bearish - bos_bullish) * 10)
        elif bos_bullish == 1 and bos_bearish == 0:
            bias     = "BULLISH"
            strength = 50
        elif bos_bearish == 1 and bos_bullish == 0:
            bias     = "BEARISH"
            strength = 50
        else:
            bias     = "NEUTRAL"
            strength = 0

        result["bias"]     = bias
        result["strength"] = strength

        # ----------------------------------------------------------
        # 4. Premium / Discount zone
        # ----------------------------------------------------------
        structure_range = last_swing_high - last_swing_low
        current_price   = float(df["close"].iloc[-1])

        if structure_range > 0:
            midpoint  = last_swing_low + structure_range * 0.50
            pct_range = (current_price - last_swing_low) / structure_range

            if pct_range > 0.50:
                result["premium_discount"] = "PREMIUM"
            elif pct_range < 0.50:
                result["premium_discount"] = "DISCOUNT"
            else:
                result["premium_discount"] = "EQUILIBRIUM"

        # ----------------------------------------------------------
        # 5. Technical confirmation from tech_context
        # ema_aligned is now direction-aware: True only when EMAs are
        # stacked in the SAME direction as bias.  The raw tech_context
        # flag is direction-agnostic and must not be used here.
        # ----------------------------------------------------------
        from analysis.technical_indicators import get_directional_ema_aligned
        ema_aligned = get_directional_ema_aligned(tech_context, bias)
        rsi_bullish = tech_context.get("rsi_bullish", True)

        result["ema_aligned"] = ema_aligned
        result["rsi_aligned"] = (
            (bias == "BULLISH" and rsi_bullish) or
            (bias == "BEARISH" and not rsi_bullish)
        )

        # EMA and RSI add to strength
        if ema_aligned and result["rsi_aligned"]:
            strength = min(100, strength + 10)
        elif ema_aligned or result["rsi_aligned"]:
            strength = min(100, strength + 5)

        result["strength"] = strength

        # ----------------------------------------------------------
        # 6. Tradeable check
        # ----------------------------------------------------------
        result["tradeable"] = (
            bias != "NEUTRAL" and
            strength >= 50
        )

        log.debug(
            "H4 bias: %s strength=%d premium=%s tradeable=%s",
            bias, strength, result["premium_discount"], result["tradeable"]
        )

    except Exception as e:
        log.error("calculate_h4_bias error: %s", str(e))

    return result
