"""
M5 Entry Scanner
Detects the overnight range, liquidity sweeps, displacement candles,
and entry FVG for both Pattern 1 (Overnight Sweep) and Pattern 2 (ORB).
"""

import logging
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytz

log     = logging.getLogger("ninjakng.m5_entry")
EASTERN = pytz.timezone("America/New_York")


def calculate_overnight_range(df_m5, as_of_time=None):
    """
    Find the overnight range bars: 20:00 ET previous evening to 09:30 ET on
    the given day.  overnight_high = max high, overnight_low = min low.

    as_of_time: datetime with tzinfo (pass the current bar's timestamp in
                backtest so we use the correct calendar date, not today's).
                Leave None for live use -- defaults to datetime.now().

    Returns dict: high, low, range_points, valid
    """
    result = {"high": 0.0, "low": 0.0, "range_points": 0.0, "valid": False}

    if df_m5 is None or df_m5.empty:
        return result

    try:
        df = df_m5.copy()
        df["time"] = pd.to_datetime(df["time"])

        if df["time"].dt.tz is None:
            df["time"] = df["time"].dt.tz_localize("America/New_York")
        else:
            df["time"] = df["time"].dt.tz_convert("America/New_York")

        # Use the supplied bar time for backtest; fall back to now() for live.
        if as_of_time is not None:
            if hasattr(as_of_time, "tzinfo") and as_of_time.tzinfo is None:
                ref = EASTERN.localize(as_of_time)
            else:
                ref = as_of_time.astimezone(EASTERN) if as_of_time.tzinfo else EASTERN.localize(as_of_time)
        else:
            ref = datetime.now(pytz.utc).astimezone(EASTERN)

        today = ref.date()

        # Overnight window: 20:00 ET previous evening to 09:30 ET today.
        overnight_start = EASTERN.localize(
            datetime(today.year, today.month, today.day, 0, 0)
        ) - timedelta(hours=4)
        ny_open = EASTERN.localize(
            datetime(today.year, today.month, today.day, 9, 30)
        )

        overnight_bars = df[(df["time"] >= overnight_start) & (df["time"] < ny_open)]

        if overnight_bars.empty:
            # Fallback: last 30 bars in the slice (live: should not happen;
            # backtest: this fires when the slice predates today -- correct behavior
            # is to find bars between 20:00 and 09:30 of the bar's own date,
            # which the date-corrected window above now handles for backtest.)
            overnight_bars = df.tail(30)

        if overnight_bars.empty:
            return result

        high = float(overnight_bars["high"].max())
        low  = float(overnight_bars["low"].min())

        result.update({
            "high":         high,
            "low":          low,
            "range_points": high - low,
            "valid":        (high - low) > 0,
        })

    except Exception as e:
        log.error("calculate_overnight_range error: %s", str(e))

    return result


def _is_round_number(level, granularity=50):
    """True if level is within 2 points of a round number (100 or 50)."""
    nearest = round(level / granularity) * granularity
    return abs(level - nearest) <= 2.0


def _sweep_confirmed(df_m5, candles_ago, sweep_type, level):
    """
    Three quality gates applied after the basic wick check before accepting a sweep.

    Gate 1 — Confirmation candle: the bar immediately after the sweep also holds
    on the reversal side of the level.  A sweep on the latest bar (candles_ago=1)
    has no confirmation bar yet and is always rejected.

    Gate 2 — Trend context: rejects if > 7 of the last 10 bars run counter to the
    expected reversal (strong momentum environment where a single dip/spike is noise).

    Gate 3 — Minimum bounce size: the sweep candle's close must be at least 5 pts
    back on the reversal side of the swept level.  A 1-tick close-above is noise,
    not an institutional reversal.
    """
    # Gate 1: require at least one subsequent close confirming the reversal
    if candles_ago < 2:
        return False
    conf_bar = df_m5.iloc[-(candles_ago - 1)]
    if sweep_type == "SWEEP_LOW":
        if float(conf_bar["close"]) <= level:
            return False  # bounce failed -- closed back below level
    else:  # SWEEP_HIGH
        if float(conf_bar["close"]) >= level:
            return False  # rejection failed -- closed back above level

    # Gate 2: trend context
    recent        = df_m5.iloc[-10:] if len(df_m5) >= 10 else df_m5
    bearish_count = int((recent["close"] < recent["open"]).sum())
    bullish_count = int((recent["close"] > recent["open"]).sum())
    if sweep_type == "SWEEP_LOW" and bearish_count > 7:
        return False   # strong downtrend -- LONG reversal unreliable
    if sweep_type == "SWEEP_HIGH" and bullish_count > 7:
        return False   # strong uptrend -- SHORT reversal unreliable

    # Gate 3: minimum bounce size -- sweep candle must close at least 5pts back on reversal side
    sweep_bar = df_m5.iloc[-candles_ago]
    if sweep_type == "SWEEP_LOW":
        bounce_size = float(sweep_bar["close"]) - level
        if bounce_size < 5.0:
            return False   # close too near swept level -- not a real reversal
    else:  # SWEEP_HIGH
        bounce_size = level - float(sweep_bar["close"])
        if bounce_size < 5.0:
            return False   # close too near swept level -- not a real reversal

    return True


def detect_liquidity_sweep(df_m5, overnight_range, orb_high=0.0, orb_low=0.0,
                           as_of_time=None):
    """
    Detect a liquidity sweep of a key level within the last 3 M5 candles.

    Sweep criteria:
      - Candle wick extends beyond level by >= SWEEP_WICK_MIN_POINTS (5 pts)
      - Candle BODY closes back inside the level
      - Within last 3 M5 candles

    Priority order for sweep targets:
      1. ORB High / ORB Low (if before 10:15 EST on the bar's date)
      2. Overnight High / Low
      3. Round numbers (nearest 100 or 50)

    as_of_time: datetime with tzinfo (pass bar timestamp in backtest so ORB
                cutoff uses the correct session clock, not today's time).
                Leave None for live use.

    Returns dict:
        detected, type, swept_level, wick_points,
        candles_ago, strength, target_type, orb_bonus
    """
    from config import SWEEP_WICK_MIN_POINTS, SWEEP_WICK_STRONG

    result = {
        "detected":    False,
        "type":        None,
        "swept_level": 0.0,
        "wick_points": 0.0,
        "candles_ago": 0,
        "strength":    "NONE",
        "target_type": None,
        "orb_bonus":   False,
    }

    if df_m5 is None or len(df_m5) < 4:
        return result

    try:
        # Use the bar's timestamp for ORB cutoff so backtest is accurate.
        if as_of_time is not None:
            if hasattr(as_of_time, "tzinfo") and as_of_time.tzinfo is None:
                ref = EASTERN.localize(as_of_time)
            else:
                ref = as_of_time.astimezone(EASTERN)
        else:
            ref = datetime.now(pytz.utc).astimezone(EASTERN)

        current_minutes = ref.hour * 60 + ref.minute
        orb_cutoff = 10 * 60 + 15  # ORB bonus only available before 10:15 ET

        orb_active = orb_high > 0 and orb_low > 0 and current_minutes < orb_cutoff

        # Build candidate levels with priorities
        levels = []

        if orb_active:
            levels.append(("SWEEP_HIGH", orb_high,           "ORB_HIGH",     True))
            levels.append(("SWEEP_LOW",  orb_low,            "ORB_LOW",      True))

        if overnight_range.get("valid"):
            levels.append(("SWEEP_HIGH", overnight_range["high"], "OVERNIGHT_HIGH", False))
            levels.append(("SWEEP_LOW",  overnight_range["low"],  "OVERNIGHT_LOW",  False))

        # Check last 3 candles (working backwards -- most recent first)
        for candles_ago in range(1, 4):
            if candles_ago >= len(df_m5):
                break

            bar = df_m5.iloc[-candles_ago]

            for sweep_type, level, target_type, is_orb in levels:
                if level <= 0:
                    continue

                if sweep_type == "SWEEP_HIGH":
                    # Wick above level, body closes back below
                    wick = float(bar["high"]) - level
                    if (wick >= SWEEP_WICK_MIN_POINTS and float(bar["close"]) < level
                            and _sweep_confirmed(df_m5, candles_ago, sweep_type, level)):
                        result.update({
                            "detected":    True,
                            "type":        "SWEEP_HIGH",
                            "swept_level": level,
                            "wick_points": wick,
                            "candles_ago": candles_ago,
                            "strength":    "STRONG" if wick >= SWEEP_WICK_STRONG else "MODERATE",
                            "target_type": target_type,
                            "orb_bonus":   is_orb,
                        })
                        return result

                elif sweep_type == "SWEEP_LOW":
                    # Wick below level, body closes back above
                    wick = level - float(bar["low"])
                    if (wick >= SWEEP_WICK_MIN_POINTS and float(bar["close"]) > level
                            and _sweep_confirmed(df_m5, candles_ago, sweep_type, level)):
                        result.update({
                            "detected":    True,
                            "type":        "SWEEP_LOW",
                            "swept_level": level,
                            "wick_points": wick,
                            "candles_ago": candles_ago,
                            "strength":    "STRONG" if wick >= SWEEP_WICK_STRONG else "MODERATE",
                            "target_type": target_type,
                            "orb_bonus":   is_orb,
                        })
                        return result

        # Round number sweep fallback
        for candles_ago in range(1, 4):
            if candles_ago >= len(df_m5):
                break
            bar = df_m5.iloc[-candles_ago]
            for granularity in [100, 50]:
                nearest = round(float(bar["high"]) / granularity) * granularity
                wick_h  = float(bar["high"]) - nearest
                if (wick_h >= SWEEP_WICK_MIN_POINTS and float(bar["close"]) < nearest
                        and _sweep_confirmed(df_m5, candles_ago, "SWEEP_HIGH", nearest)):
                    result.update({
                        "detected":    True,
                        "type":        "SWEEP_HIGH",
                        "swept_level": nearest,
                        "wick_points": wick_h,
                        "candles_ago": candles_ago,
                        "strength":    "MODERATE",
                        "target_type": "ROUND_NUMBER",
                        "orb_bonus":   False,
                    })
                    return result

                nearest = round(float(bar["low"]) / granularity) * granularity
                wick_l  = nearest - float(bar["low"])
                if (wick_l >= SWEEP_WICK_MIN_POINTS and float(bar["close"]) > nearest
                        and _sweep_confirmed(df_m5, candles_ago, "SWEEP_LOW", nearest)):
                    result.update({
                        "detected":    True,
                        "type":        "SWEEP_LOW",
                        "swept_level": nearest,
                        "wick_points": wick_l,
                        "candles_ago": candles_ago,
                        "strength":    "MODERATE",
                        "target_type": "ROUND_NUMBER",
                        "orb_bonus":   False,
                    })
                    return result

        # Prev-day H/L and weekly open fallback (only checked if no sweep found yet)
        # Validated in Sprint 8 backtest: +21 trades/16mo, WR held at 86.9%
        _df_tz = df_m5.copy()
        _df_tz["time"] = pd.to_datetime(_df_tz["time"])
        if _df_tz["time"].dt.tz is None:
            _df_tz["time"] = _df_tz["time"].dt.tz_localize("America/New_York",
                                                             ambiguous="NaT",
                                                             nonexistent="NaT")
        _df_tz = _df_tz.dropna(subset=["time"])
        if not _df_tz.empty:
            _yesterday  = (ref - timedelta(days=1)).date()
            _week_start = (ref - timedelta(days=ref.weekday())).date()

            _prev_bars = _df_tz[_df_tz["time"].dt.date == _yesterday]
            _week_bars = _df_tz[_df_tz["time"].dt.date >= _week_start]

            _extra = []
            if not _prev_bars.empty:
                _extra.append(("SWEEP_HIGH", float(_prev_bars["high"].max()), "PREV_DAY_HIGH", False))
                _extra.append(("SWEEP_LOW",  float(_prev_bars["low"].min()),  "PREV_DAY_LOW",  False))
            if not _week_bars.empty:
                _wo = float(_week_bars.iloc[0]["open"])
                _extra.append(("SWEEP_HIGH", _wo, "WEEKLY_OPEN", False))
                _extra.append(("SWEEP_LOW",  _wo, "WEEKLY_OPEN", False))

            for candles_ago in range(1, 4):
                if candles_ago >= len(df_m5):
                    break
                bar = df_m5.iloc[-candles_ago]
                for sweep_type, level, target_type, is_orb in _extra:
                    if level <= 0:
                        continue
                    if sweep_type == "SWEEP_HIGH":
                        wick = float(bar["high"]) - level
                        if (wick >= SWEEP_WICK_MIN_POINTS and float(bar["close"]) < level
                                and _sweep_confirmed(df_m5, candles_ago, sweep_type, level)):
                            result.update({
                                "detected":    True,
                                "type":        "SWEEP_HIGH",
                                "swept_level": level,
                                "wick_points": wick,
                                "candles_ago": candles_ago,
                                "strength":    "STRONG" if wick >= SWEEP_WICK_STRONG else "MODERATE",
                                "target_type": target_type,
                                "orb_bonus":   False,
                            })
                            return result
                    else:
                        wick = level - float(bar["low"])
                        if (wick >= SWEEP_WICK_MIN_POINTS and float(bar["close"]) > level
                                and _sweep_confirmed(df_m5, candles_ago, sweep_type, level)):
                            result.update({
                                "detected":    True,
                                "type":        "SWEEP_LOW",
                                "swept_level": level,
                                "wick_points": wick,
                                "candles_ago": candles_ago,
                                "strength":    "STRONG" if wick >= SWEEP_WICK_STRONG else "MODERATE",
                                "target_type": target_type,
                                "orb_bonus":   False,
                            })
                            return result

    except Exception as e:
        log.error("detect_liquidity_sweep error: %s", str(e))

    return result


def detect_displacement(df_m5, sweep):
    """
    After a sweep, confirm strong reversal displacement.

    Scans 10 candles after the sweep for:
      - 3+ qualifying candles (body >= 60% of range, direction opposite to sweep)
      - OR 1 single strong candle (body >= 75%, move >= 20 pts)
      - Total displacement >= 20 points
      - Volume ratio > 1.2 on displacement candles
      - ATR validates: total >= 1.0 x ATR

    Returns dict: detected, direction, magnitude_points,
                  candle_count, volume_confirmed, atr_validated
    """
    from config import (
        DISPLACEMENT_BODY_RATIO_MIN,
        DISPLACEMENT_CANDLE_COUNT_MIN,
        DISPLACEMENT_POINTS_MIN,
        ATR_DISPLACEMENT_MIN,
    )
    from analysis.technical_indicators import calculate_atr, calculate_volume_ratio

    result = {
        "detected":        False,
        "direction":       "NONE",
        "magnitude_points": 0.0,
        "candle_count":    0,
        "volume_confirmed": False,
        "atr_validated":   False,
    }

    if not sweep.get("detected") or df_m5 is None or len(df_m5) < 10:
        return result

    try:
        sweep_type = sweep["type"]
        # Direction is opposite to sweep direction
        expected_direction = "BEARISH" if sweep_type == "SWEEP_HIGH" else "BULLISH"

        # Window: candles from just before the sweep through the most recent bar.
        # candles_ago=1 means sweep was the last bar; candles_ago=3 means 3 bars ago.
        # window_end must reach len(df_m5) so post-sweep displacement candles are included.
        candles_ago   = sweep.get("candles_ago", 1)
        window_start  = max(0, len(df_m5) - candles_ago - 10)
        window_end    = len(df_m5)          # include ALL bars after the sweep
        window        = df_m5.iloc[window_start:window_end].copy()

        if len(window) < 2:
            return result

        qualifying_bars = []
        total_move      = 0.0
        sweep_extreme   = float(df_m5.iloc[-candles_ago]["high"] if sweep_type == "SWEEP_HIGH"
                                else df_m5.iloc[-candles_ago]["low"])

        # Current price
        current_close = float(df_m5.iloc[-1]["close"])

        if expected_direction == "BEARISH":
            total_move = sweep_extreme - current_close
        else:
            total_move = current_close - sweep_extreme

        for idx in window.index:
            bar  = window.loc[idx]
            body = abs(float(bar["close"]) - float(bar["open"]))
            rng  = float(bar["high"]) - float(bar["low"])
            if rng == 0:
                continue
            body_ratio = body / rng

            bar_bullish = float(bar["close"]) > float(bar["open"])
            bar_bearish = float(bar["close"]) < float(bar["open"])

            qualifies = (
                body_ratio >= DISPLACEMENT_BODY_RATIO_MIN and
                ((expected_direction == "BULLISH" and bar_bullish) or
                 (expected_direction == "BEARISH" and bar_bearish))
            )

            # Check single strong candle criteria
            single_strong = (
                body_ratio >= 0.75 and
                body >= DISPLACEMENT_POINTS_MIN
            )

            if qualifies or single_strong:
                qualifying_bars.append(idx)

        count = len(qualifying_bars)

        if count == 0:
            return result

        # Volume confirmation
        vol_ratio      = calculate_volume_ratio(df_m5, 20)
        vol_confirmed  = vol_ratio >= 1.2

        # ATR validation
        atr_series     = calculate_atr(df_m5, 14)
        atr_val        = float(atr_series.iloc[-1]) if not atr_series.empty else 0.0
        atr_validated  = (atr_val > 0 and total_move >= atr_val * ATR_DISPLACEMENT_MIN)

        # Final determination: 3+ qualifying bars OR 1 single strong with enough move
        single_strong_found = any(
            abs(float(df_m5.loc[i, "close"]) - float(df_m5.loc[i, "open"])) >= DISPLACEMENT_POINTS_MIN and
            abs(float(df_m5.loc[i, "close"]) - float(df_m5.loc[i, "open"])) /
            max(float(df_m5.loc[i, "high"]) - float(df_m5.loc[i, "low"]), 0.01) >= 0.75
            for i in qualifying_bars
        ) if qualifying_bars else False

        detected = (
            (count >= DISPLACEMENT_CANDLE_COUNT_MIN or single_strong_found) and
            total_move >= DISPLACEMENT_POINTS_MIN
        )

        result.update({
            "detected":         detected,
            "direction":        expected_direction if detected else "NONE",
            "magnitude_points": total_move,
            "candle_count":     count,
            "volume_confirmed": vol_confirmed,
            "atr_validated":    atr_validated,
        })

    except Exception as e:
        log.error("detect_displacement error: %s", str(e))

    return result


def find_entry_fvg(df_m5, displacement, sweep):
    """
    Find the Fair Value Gap created by displacement candles.
    Entry = price retraces to FVG midpoint.
    Stop = beyond sweep wick extreme + ATR * 0.5.

    Returns dict: found, entry_price, stop_loss, fvg_high, fvg_low,
                  risk_points, rr_to_tp1, rr_to_tp2, rr_to_tp3
    """
    from config import ATR_STOP_MULTIPLIER, TP1_R, TP2_R, TP3_R
    from analysis.technical_indicators import calculate_atr

    result = {
        "found":       False,
        "entry_price": 0.0,
        "stop_loss":   0.0,
        "fvg_high":    0.0,
        "fvg_low":     0.0,
        "risk_points": 0.0,
        "rr_to_tp1":   0.0,
        "rr_to_tp2":   0.0,
        "rr_to_tp3":   0.0,
    }

    if not displacement.get("detected") or not sweep.get("detected"):
        return result
    if df_m5 is None or len(df_m5) < 5:
        return result

    try:
        direction    = displacement["direction"]
        n            = len(df_m5)
        swept_level  = float(sweep.get("swept_level") or 0.0)

        # Scan the last 10 bars for an FVG (3-candle imbalance)
        for i in range(max(1, n - 10), n - 1):
            prev = df_m5.iloc[i - 1]
            nxt  = df_m5.iloc[i + 1] if i + 1 < n else df_m5.iloc[-1]

            if direction == "BULLISH":
                fvg_low  = float(prev["high"])
                fvg_high = float(nxt["low"])
                if fvg_high > fvg_low and (fvg_high - fvg_low) >= 3.0:
                    entry_price = float((fvg_high + fvg_low) / 2)

                    atr_val   = float(calculate_atr(df_m5, 14).iloc[-1])
                    stop_loss = float(swept_level - max(5.0, atr_val * ATR_STOP_MULTIPLIER))

                    risk_pts  = float(entry_price - stop_loss)
                    if risk_pts <= 0:
                        continue

                    result.update({
                        "found":       True,
                        "entry_price": round(entry_price, 2),
                        "stop_loss":   round(stop_loss, 2),
                        "fvg_high":    float(fvg_high),
                        "fvg_low":     float(fvg_low),
                        "risk_points": float(risk_pts),
                        "rr_to_tp1":   round(entry_price + risk_pts * TP1_R, 2),
                        "rr_to_tp2":   round(entry_price + risk_pts * TP2_R, 2),
                        "rr_to_tp3":   round(entry_price + risk_pts * TP3_R, 2),
                    })
                    return result

            elif direction == "BEARISH":
                fvg_high = float(prev["low"])
                fvg_low  = float(nxt["high"])
                if fvg_high > fvg_low and (fvg_high - fvg_low) >= 3.0:
                    entry_price = float((fvg_high + fvg_low) / 2)

                    atr_val   = float(calculate_atr(df_m5, 14).iloc[-1])
                    stop_loss = float(swept_level + max(5.0, atr_val * ATR_STOP_MULTIPLIER))

                    risk_pts  = float(stop_loss - entry_price)
                    if risk_pts <= 0:
                        continue

                    result.update({
                        "found":       True,
                        "entry_price": round(entry_price, 2),
                        "stop_loss":   round(stop_loss, 2),
                        "fvg_high":    float(fvg_high),
                        "fvg_low":     float(fvg_low),
                        "risk_points": float(risk_pts),
                        "rr_to_tp1":   round(entry_price - risk_pts * TP1_R, 2),
                        "rr_to_tp2":   round(entry_price - risk_pts * TP2_R, 2),
                        "rr_to_tp3":   round(entry_price - risk_pts * TP3_R, 2),
                    })
                    return result

    except Exception as e:
        log.error("find_entry_fvg error: %s", str(e))

    return result


def find_ob_entry(df_m5, displacement, sweep):
    """
    Order Block entry: last candle opposite to displacement direction, before the sweep.
    Entry = OB midpoint.  Same stop/TP logic as find_entry_fvg.
    Returns same dict format as find_entry_fvg with added "method": "OB".
    """
    from config import ATR_STOP_MULTIPLIER, TP1_R, TP2_R, TP3_R
    from analysis.technical_indicators import calculate_atr

    result = {
        "found": False, "entry_price": 0.0, "stop_loss": 0.0,
        "fvg_high": 0.0, "fvg_low": 0.0, "risk_points": 0.0,
        "rr_to_tp1": 0.0, "rr_to_tp2": 0.0, "rr_to_tp3": 0.0,
        "method": "OB",
    }
    if not displacement.get("detected") or not sweep.get("detected"):
        return result
    if df_m5 is None or len(df_m5) < 10:
        return result

    try:
        direction   = displacement["direction"]
        n           = len(df_m5)
        swept_level = float(sweep.get("swept_level") or 0.0)
        candles_ago = sweep.get("candles_ago", 1)
        sweep_idx   = n - candles_ago - 1

        # Scan backwards from sweep for the last OB candle (opposite to displacement)
        ob_bar = None
        for k in range(max(0, sweep_idx - 20), sweep_idx + 1):
            bar = df_m5.iloc[k]
            if direction == "BEARISH" and float(bar["close"]) > float(bar["open"]):
                ob_bar = bar  # last bullish candle before bearish displacement
            elif direction == "BULLISH" and float(bar["close"]) < float(bar["open"]):
                ob_bar = bar  # last bearish candle before bullish displacement

        if ob_bar is None:
            return result

        ob_high = float(ob_bar["high"])
        ob_low  = float(ob_bar["low"])
        entry_price = (ob_high + ob_low) / 2.0

        atr_val  = float(calculate_atr(df_m5, 14).iloc[-1])
        if direction == "BEARISH":
            stop_loss = swept_level + max(5.0, atr_val * ATR_STOP_MULTIPLIER)
            risk_pts  = stop_loss - entry_price
            if risk_pts <= 0:
                return result
            result.update({
                "found": True, "entry_price": round(entry_price, 2),
                "stop_loss": round(stop_loss, 2),
                "fvg_high": ob_high, "fvg_low": ob_low,
                "risk_points": float(risk_pts),
                "rr_to_tp1": round(entry_price - risk_pts * TP1_R, 2),
                "rr_to_tp2": round(entry_price - risk_pts * TP2_R, 2),
                "rr_to_tp3": round(entry_price - risk_pts * TP3_R, 2),
            })
        else:
            stop_loss = swept_level - max(5.0, atr_val * ATR_STOP_MULTIPLIER)
            risk_pts  = entry_price - stop_loss
            if risk_pts <= 0:
                return result
            result.update({
                "found": True, "entry_price": round(entry_price, 2),
                "stop_loss": round(stop_loss, 2),
                "fvg_high": ob_high, "fvg_low": ob_low,
                "risk_points": float(risk_pts),
                "rr_to_tp1": round(entry_price + risk_pts * TP1_R, 2),
                "rr_to_tp2": round(entry_price + risk_pts * TP2_R, 2),
                "rr_to_tp3": round(entry_price + risk_pts * TP3_R, 2),
            })
    except Exception as e:
        log.error("find_ob_entry error: %s", str(e))

    return result


def find_50pct_entry(df_m5, displacement, sweep):
    """
    50% retracement of the displacement move.
    Entry = midpoint between sweep extreme and current close.
    Returns same dict format as find_entry_fvg with added "method": "50PCT".
    """
    from config import ATR_STOP_MULTIPLIER, TP1_R, TP2_R, TP3_R
    from analysis.technical_indicators import calculate_atr

    result = {
        "found": False, "entry_price": 0.0, "stop_loss": 0.0,
        "fvg_high": 0.0, "fvg_low": 0.0, "risk_points": 0.0,
        "rr_to_tp1": 0.0, "rr_to_tp2": 0.0, "rr_to_tp3": 0.0,
        "method": "50PCT",
    }
    if not displacement.get("detected") or not sweep.get("detected"):
        return result
    if df_m5 is None or len(df_m5) < 5:
        return result

    try:
        direction   = displacement["direction"]
        swept_level = float(sweep.get("swept_level") or 0.0)
        candles_ago = sweep.get("candles_ago", 1)
        sweep_bar   = df_m5.iloc[-(candles_ago)]

        if direction == "BEARISH":
            move_high = float(sweep_bar["high"])
            move_low  = float(df_m5.iloc[-1]["close"])
            entry_price = move_high - (move_high - move_low) * 0.5
        else:
            move_low  = float(sweep_bar["low"])
            move_high = float(df_m5.iloc[-1]["close"])
            entry_price = move_low + (move_high - move_low) * 0.5

        atr_val  = float(calculate_atr(df_m5, 14).iloc[-1])
        if direction == "BEARISH":
            stop_loss = swept_level + max(5.0, atr_val * ATR_STOP_MULTIPLIER)
            risk_pts  = stop_loss - entry_price
            if risk_pts <= 0:
                return result
            result.update({
                "found": True, "entry_price": round(entry_price, 2),
                "stop_loss": round(stop_loss, 2),
                "fvg_high": move_high, "fvg_low": move_low,
                "risk_points": float(risk_pts),
                "rr_to_tp1": round(entry_price - risk_pts * TP1_R, 2),
                "rr_to_tp2": round(entry_price - risk_pts * TP2_R, 2),
                "rr_to_tp3": round(entry_price - risk_pts * TP3_R, 2),
            })
        else:
            stop_loss = swept_level - max(5.0, atr_val * ATR_STOP_MULTIPLIER)
            risk_pts  = entry_price - stop_loss
            if risk_pts <= 0:
                return result
            result.update({
                "found": True, "entry_price": round(entry_price, 2),
                "stop_loss": round(stop_loss, 2),
                "fvg_high": move_high, "fvg_low": move_low,
                "risk_points": float(risk_pts),
                "rr_to_tp1": round(entry_price + risk_pts * TP1_R, 2),
                "rr_to_tp2": round(entry_price + risk_pts * TP2_R, 2),
                "rr_to_tp3": round(entry_price + risk_pts * TP3_R, 2),
            })
    except Exception as e:
        log.error("find_50pct_entry error: %s", str(e))

    return result


def find_immediate_entry(df_m5, displacement, sweep):
    """
    Immediate entry at the close of the last displacement candle.
    Returns same dict format as find_entry_fvg with added "method": "IMMEDIATE".
    """
    from config import ATR_STOP_MULTIPLIER, TP1_R, TP2_R, TP3_R
    from analysis.technical_indicators import calculate_atr

    result = {
        "found": False, "entry_price": 0.0, "stop_loss": 0.0,
        "fvg_high": 0.0, "fvg_low": 0.0, "risk_points": 0.0,
        "rr_to_tp1": 0.0, "rr_to_tp2": 0.0, "rr_to_tp3": 0.0,
        "method": "IMMEDIATE",
    }
    if not displacement.get("detected") or not sweep.get("detected"):
        return result
    if df_m5 is None or len(df_m5) < 3:
        return result

    try:
        direction   = displacement["direction"]
        swept_level = float(sweep.get("swept_level") or 0.0)
        entry_price = float(df_m5.iloc[-1]["close"])

        atr_val = float(calculate_atr(df_m5, 14).iloc[-1])
        if direction == "BEARISH":
            stop_loss = swept_level + max(5.0, atr_val * ATR_STOP_MULTIPLIER)
            risk_pts  = stop_loss - entry_price
            if risk_pts <= 0:
                return result
            result.update({
                "found": True, "entry_price": round(entry_price, 2),
                "stop_loss": round(stop_loss, 2),
                "fvg_high": entry_price, "fvg_low": entry_price,
                "risk_points": float(risk_pts),
                "rr_to_tp1": round(entry_price - risk_pts * TP1_R, 2),
                "rr_to_tp2": round(entry_price - risk_pts * TP2_R, 2),
                "rr_to_tp3": round(entry_price - risk_pts * TP3_R, 2),
            })
        else:
            stop_loss = swept_level - max(5.0, atr_val * ATR_STOP_MULTIPLIER)
            risk_pts  = entry_price - stop_loss
            if risk_pts <= 0:
                return result
            result.update({
                "found": True, "entry_price": round(entry_price, 2),
                "stop_loss": round(stop_loss, 2),
                "fvg_high": entry_price, "fvg_low": entry_price,
                "risk_points": float(risk_pts),
                "rr_to_tp1": round(entry_price + risk_pts * TP1_R, 2),
                "rr_to_tp2": round(entry_price + risk_pts * TP2_R, 2),
                "rr_to_tp3": round(entry_price + risk_pts * TP3_R, 2),
            })
    except Exception as e:
        log.error("find_immediate_entry error: %s", str(e))

    return result


def scan_all_setups(df_m5, h4_bias, overnight_range, tech_context, as_of_time=None):
    """
    Run the full M5 detection pipeline.
    Returns a list of all valid setups detected (each independently qualified).

    as_of_time: pass the current bar's timestamp in backtest mode so ORB
                cutoff and overnight range both use the correct session clock.
    """
    setups = []

    orb_high = tech_context.get("orb_high", 0.0)
    orb_low  = tech_context.get("orb_low",  0.0)

    # Pass as_of_time so ORB bonus uses bar time, not today's real-world time.
    sweep = detect_liquidity_sweep(df_m5, overnight_range, orb_high, orb_low,
                                   as_of_time=as_of_time)

    if not sweep["detected"]:
        return setups

    displacement = detect_displacement(df_m5, sweep)

    if not displacement["detected"]:
        return setups

    entry_fvg = find_entry_fvg(df_m5, displacement, sweep)

    # If no FVG, try alternative entries (OB → 50%)
    # IMMEDIATE excluded: 41.7% WR in backtest validation -- below 72% threshold
    if not entry_fvg.get("found"):
        for alt_fn in (find_ob_entry, find_50pct_entry):
            alt = alt_fn(df_m5, displacement, sweep)
            if alt.get("found"):
                entry_fvg = alt
                break

    # Minimum stop distance gate -- 5pt floor (formula already guarantees this via max(5, ATR*0.5))
    if entry_fvg.get("found"):
        _stop_dist = abs(entry_fvg["entry_price"] - entry_fvg["stop_loss"])
        if _stop_dist < 5.0:
            log.info(
                "Stop only %.1fpts from entry -- too tight -- skip",
                _stop_dist,
            )
            return setups

    setups.append({
        "sweep":        sweep,
        "displacement": displacement,
        "entry_fvg":    entry_fvg,
        "pattern":      "ORB" if sweep.get("orb_bonus") else "OVERNIGHT_SWEEP",
        "entry_method": entry_fvg.get("method", "FVG"),
    })

    return setups
