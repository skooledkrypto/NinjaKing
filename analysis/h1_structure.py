"""
H1 Structure Engine
Detects Order Blocks, Fair Value Gaps, and Change of Character
on the H1 chart. Entry zones must align with H4 bias.
"""

import logging

import numpy as np
import pandas as pd

log = logging.getLogger("ninjakng.h1_structure")

MIN_OB_IMPULSE_POINTS  = 20.0   # Minimum impulse move to validate an Order Block
MIN_OB_BODY_RATIO      = 0.40   # OB body must be >= 40% of its candle range
OB_MAX_AGE_CANDLES     = 50     # OB must be at most 50 candles old
OB_MIN_AGE_CANDLES     = 3      # OB must be at least 3 candles old
MIN_FVG_SIZE_POINTS    = 5.0    # Minimum gap size in MNQ points
FVG_MAX_AGE_CANDLES    = 20     # FVG must be at most 20 candles old


def find_order_blocks(df_h1, bias):
    """
    Detect unmitigated Order Blocks that align with H4 bias.

    Bullish OB: last bearish candle before a strong bullish impulse.
    Bearish OB: last bullish candle before a strong bearish impulse.

    Returns list sorted by strength DESC:
        type:         "BULLISH_OB" / "BEARISH_OB"
        high:         float
        low:          float
        mid:          float
        age_candles:  int
        strength:     0-100
        mitigated:    bool
        impulse_pts:  float
    """
    results = []

    if df_h1 is None or len(df_h1) < 10:
        return results

    df    = df_h1.copy().reset_index(drop=True)
    n     = len(df)
    price = float(df["close"].iloc[-1])

    for i in range(1, n - 4):
        candle = df.iloc[i]
        body   = abs(candle["close"] - candle["open"])
        rng    = candle["high"] - candle["low"]
        body_ratio = body / rng if rng > 0 else 0.0

        if body_ratio < MIN_OB_BODY_RATIO:
            continue

        age = n - 1 - i
        if age < OB_MIN_AGE_CANDLES or age > OB_MAX_AGE_CANDLES:
            continue

        # Check for bullish impulse after bearish OB candle
        if candle["close"] < candle["open"] and bias == "BULLISH":
            # Look for 3+ bullish candles after this point
            impulse_end   = min(n, i + 6)
            impulse_bars  = df.iloc[i + 1: impulse_end]
            bull_count    = (impulse_bars["close"] > impulse_bars["open"]).sum()
            impulse_move  = float(impulse_bars["high"].max()) - float(candle["low"])

            if bull_count >= 3 and impulse_move >= MIN_OB_IMPULSE_POINTS:
                # Check if OB high has been mitigated (price returned to body)
                post_bars  = df.iloc[i + 1:]
                mitigated  = bool((post_bars["low"] <= candle["high"]).any())

                strength = min(100, int(50 + (impulse_move / MIN_OB_IMPULSE_POINTS) * 15))
                if not mitigated:
                    strength += 20

                results.append({
                    "type":        "BULLISH_OB",
                    "high":        float(candle["high"]),
                    "low":         float(candle["low"]),
                    "mid":         (float(candle["high"]) + float(candle["low"])) / 2,
                    "age_candles": age,
                    "strength":    min(100, strength),
                    "mitigated":   mitigated,
                    "impulse_pts": impulse_move,
                })

        # Check for bearish impulse after bullish OB candle
        elif candle["close"] > candle["open"] and bias == "BEARISH":
            impulse_end  = min(n, i + 6)
            impulse_bars = df.iloc[i + 1: impulse_end]
            bear_count   = (impulse_bars["close"] < impulse_bars["open"]).sum()
            impulse_move = float(candle["high"]) - float(impulse_bars["low"].min())

            if bear_count >= 3 and impulse_move >= MIN_OB_IMPULSE_POINTS:
                post_bars = df.iloc[i + 1:]
                mitigated = bool((post_bars["high"] >= candle["low"]).any())

                strength = min(100, int(50 + (impulse_move / MIN_OB_IMPULSE_POINTS) * 15))
                if not mitigated:
                    strength += 20

                results.append({
                    "type":        "BEARISH_OB",
                    "high":        float(candle["high"]),
                    "low":         float(candle["low"]),
                    "mid":         (float(candle["high"]) + float(candle["low"])) / 2,
                    "age_candles": age,
                    "strength":    min(100, strength),
                    "mitigated":   mitigated,
                    "impulse_pts": impulse_move,
                })

    # Sort by strength, unmitigated OBs first
    results.sort(key=lambda x: (not x["mitigated"], x["strength"]), reverse=True)
    return results


def find_fair_value_gaps(df_h1, bias):
    """
    Detect 3-candle Fair Value Gaps (imbalances) that align with H4 bias.

    Bullish FVG: candle[i+1].low > candle[i-1].high
    Bearish FVG: candle[i+1].high < candle[i-1].low

    Returns list:
        type:         "BULLISH_FVG" / "BEARISH_FVG"
        high:         float
        low:          float
        mid:          float
        size_points:  float
        age_candles:  int
        filled:       bool
    """
    results = []

    if df_h1 is None or len(df_h1) < 5:
        return results

    df = df_h1.copy().reset_index(drop=True)
    n  = len(df)

    for i in range(1, n - 1):
        prev = df.iloc[i - 1]
        curr = df.iloc[i]
        nxt  = df.iloc[i + 1]

        age = n - 1 - i
        if age > FVG_MAX_AGE_CANDLES:
            continue

        # Bullish FVG — detect regardless of bias direction so H1 imbalances
        # score during H4-bullish pullbacks as well as confirmed impulses.
        # Filled only when price passes completely through the gap zone.
        if float(nxt["low"]) > float(prev["high"]):
            gap_low  = float(prev["high"])
            gap_high = float(nxt["low"])
            size     = gap_high - gap_low

            if size < MIN_FVG_SIZE_POINTS:
                continue

            post_bars = df.iloc[i + 2:]
            filled    = bool((post_bars["low"] <= gap_low).any())

            results.append({
                "type":        "BULLISH_FVG",
                "high":        gap_high,
                "low":         gap_low,
                "mid":         (gap_high + gap_low) / 2,
                "size_points": size,
                "age_candles": age,
                "filled":      filled,
            })

        # Bearish FVG — same: detect regardless of bias direction.
        elif float(nxt["high"]) < float(prev["low"]):
            gap_high = float(prev["low"])
            gap_low  = float(nxt["high"])
            size     = gap_high - gap_low

            if size < MIN_FVG_SIZE_POINTS:
                continue

            post_bars = df.iloc[i + 2:]
            filled    = bool((post_bars["high"] >= gap_high).any())

            results.append({
                "type":        "BEARISH_FVG",
                "high":        gap_high,
                "low":         gap_low,
                "mid":         (gap_high + gap_low) / 2,
                "size_points": size,
                "age_candles": age,
                "filled":      filled,
            })

    return results


def find_change_of_character(df_h1):
    """
    Detect Change of Character (CHoCH) -- first structure break after a trend reversal.
    CHoCH is the earliest sign that momentum is shifting before a BOS.

    Returns dict:
        detected:   bool
        direction:  "BULLISH" / "BEARISH"
        level:      float (the broken level)
        strength:   0-100
    """
    result = {
        "detected":  False,
        "direction": "NONE",
        "level":     0.0,
        "strength":  0,
    }

    if df_h1 is None or len(df_h1) < 15:
        return result

    try:
        df = df_h1.copy().reset_index(drop=True)
        n  = len(df)

        # Look at the last 20 bars for recent CHoCH
        window = df.tail(20).copy().reset_index(drop=True)
        nw     = len(window)

        if nw < 6:
            return result

        for i in range(2, nw - 1):
            # Minor swing high in window
            if (window.iloc[i]["high"] > window.iloc[i-1]["high"] and
                    window.iloc[i]["high"] > window.iloc[i+1]["high"] and
                    i < nw - 1):
                level      = float(window.iloc[i]["high"])
                close_next = float(window.iloc[nw - 1]["close"])
                if close_next > level:
                    result.update({
                        "detected":  True,
                        "direction": "BULLISH",
                        "level":     level,
                        "strength":  60,
                    })
                    return result

            # Minor swing low in window
            if (window.iloc[i]["low"] < window.iloc[i-1]["low"] and
                    window.iloc[i]["low"] < window.iloc[i+1]["low"] and
                    i < nw - 1):
                level      = float(window.iloc[i]["low"])
                close_next = float(window.iloc[nw - 1]["close"])
                if close_next < level:
                    result.update({
                        "detected":  True,
                        "direction": "BEARISH",
                        "level":     level,
                        "strength":  60,
                    })
                    return result

    except Exception as e:
        log.error("find_change_of_character error: %s", str(e))

    return result


def analyse_h1_structure(df_h1, h4_bias, tech_context=None):
    """
    Run the full H1 structure analysis.
    Returns combined dict for use in confluence scoring.
    """
    bias_direction = h4_bias.get("bias", "NEUTRAL")

    obs  = find_order_blocks(df_h1, bias_direction)
    fvgs = find_fair_value_gaps(df_h1, bias_direction)
    choch = find_change_of_character(df_h1)

    # Best (unmitigated) OB
    unmitigated_obs = [ob for ob in obs if not ob["mitigated"]]
    best_ob = unmitigated_obs[0] if unmitigated_obs else (obs[0] if obs else None)

    # Unfilled FVGs only
    unfilled_fvgs = [f for f in fvgs if not f["filled"]]
    best_fvg = unfilled_fvgs[0] if unfilled_fvgs else (fvgs[0] if fvgs else None)

    return {
        "order_blocks":     obs,
        "fvgs":             fvgs,
        "choch":            choch,
        "best_ob":          best_ob,
        "best_fvg":         best_fvg,
        "ob_count":         len(obs),
        "fvg_count":        len(fvgs),
        "unfilled_fvg_count": len(unfilled_fvgs),
        "ob_present":       len(obs) > 0,
        "fvg_present":      len(unfilled_fvgs) > 0,
        "choch_detected":   choch["detected"],
    }
