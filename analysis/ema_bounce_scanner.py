"""
EMA Bounce Scanner
Detects M5 price retests of H4 EMA20 in the direction of H4 bias.
Called after scan_all_setups() finds no sweep setup (NO_SETUPS path).

Entry conditions:
  LONG  (BULLISH bias, price > EMA20 > EMA50):
    - Current price within EMA_PROXIMITY_PTS above EMA20
    - Last M5 candle low touched EMA20 area (low <= EMA20 + EMA_TOUCH_PTS)
    - Close at or above EMA20 (bounced)
  SHORT (BEARISH bias, price < EMA20 < EMA50):
    - Current price within EMA_PROXIMITY_PTS below EMA20
    - Last M5 candle high touched EMA20 area (high >= EMA20 - EMA_TOUCH_PTS)
    - Close at or below EMA20 (rejected)

Stop:  beyond EMA20 by max(5, ATR * 0.3) — trade invalidates if EMA20 breaks
TPs:   1.5R / 3.0R / 5.0R (same as sweep strategy)
Score: 40-85 on EMA-specific scale; threshold EMA_BOUNCE_THRESHOLD = 60
"""

import logging

log = logging.getLogger("ninjakng.ema_bounce")

EMA_PROXIMITY_PTS    = 20   # price must be within this many pts of EMA20 to qualify
EMA_TOUCH_PTS        = 8    # wick must reach within this many pts of EMA20
EMA_BOUNCE_THRESHOLD = 60   # minimum score to proceed to AI gate


def scan_ema_bounce(df_m5, tech_context, h4_bias_result):
    """
    Returns list of EMA bounce setup dicts, or empty list.
    Each dict is compatible with the live scan pipeline (write_signal, log_trade_open).
    At most one setup is returned per call.
    """
    bias        = h4_bias_result.get("bias", "NEUTRAL")
    ema_aligned = h4_bias_result.get("ema_aligned", False)

    if bias == "NEUTRAL" or not ema_aligned:
        return []

    ema20 = float(tech_context.get("ema20_h4", 0))
    ema50 = float(tech_context.get("ema50_h4", 0))
    atr   = float(tech_context.get("atr_m5", 10))

    if ema20 <= 0 or ema50 <= 0:
        return []

    if df_m5 is None or len(df_m5) < 5:
        return []

    last      = df_m5.iloc[-1]
    bar_high  = float(last["high"])
    bar_low   = float(last["low"])
    bar_open  = float(last["open"])
    bar_close = float(last["close"])

    # Stop just below/above EMA20 -- trade fails if EMA20 is broken cleanly
    stop_buf = max(5.0, atr * 0.3)

    if bias == "BULLISH":
        # price > EMA20 > EMA50: expect EMA20 to hold as support
        dist = bar_close - ema20
        if not (0 <= dist <= EMA_PROXIMITY_PTS):
            return []
        touched   = bar_low <= ema20 + EMA_TOUCH_PTS
        bounced   = bar_close >= ema20 - 2
        if not (touched and bounced):
            return []
        direction  = "LONG"
        entry      = bar_close
        stop       = ema20 - stop_buf   # stop below EMA20, not EMA50
        risk_pts   = entry - stop
        conf_body  = bar_close >= bar_open
        wick_pts   = abs(bar_low - ema20)

    else:
        # price < EMA20 < EMA50: expect EMA20 to act as resistance
        dist = ema20 - bar_close
        if not (0 <= dist <= EMA_PROXIMITY_PTS):
            return []
        touched   = bar_high >= ema20 - EMA_TOUCH_PTS
        bounced   = bar_close <= ema20 + 2
        if not (touched and bounced):
            return []
        direction  = "SHORT"
        entry      = bar_close
        stop       = ema20 + stop_buf   # stop above EMA20, not EMA50
        risk_pts   = stop - entry
        conf_body  = bar_close <= bar_open
        wick_pts   = abs(bar_high - ema20)

    if risk_pts < 5:
        return []

    try:
        from config import TP1_R
    except Exception:
        TP1_R = 1.5

    if direction == "LONG":
        tp1 = entry + risk_pts * TP1_R
        tp2 = entry + risk_pts * 3.0
        tp3 = entry + risk_pts * 5.0
    else:
        tp1 = entry - risk_pts * TP1_R
        tp2 = entry - risk_pts * 3.0
        tp3 = entry - risk_pts * 5.0

    score = _score(h4_bias_result, tech_context, direction, conf_body)

    log.debug(
        "EMA bounce: %s entry=%.2f stop=%.2f risk=%.1fpts score=%d ema20=%.2f ema50=%.2f",
        direction, entry, stop, risk_pts, score, ema20, ema50,
    )

    return [{
        "signal_source":     "EMA_BOUNCE",
        "setup_type":        "EMA_BOUNCE",
        "direction":         direction,
        "ema_level":         ema20,
        "sweep": {
            "detected":     False,
            "type":         "EMA_BOUNCE",
            "swept_level":  ema20,
            "wick_points":  wick_pts,
            "strength":     "EMA_RETEST",
            "target_type":  "EMA20_H4",
            "orb_bonus":    False,
        },
        "displacement": {
            "detected":         False,
            "direction":        direction,
            "magnitude_points": 0.0,
            "candle_count":     0,
            "volume_confirmed": False,
            "atr_validated":    False,
        },
        "entry_fvg": {
            "found":        True,
            "entry_price":  entry,
            "stop_loss":    stop,
            "risk_points":  risk_pts,
            "rr_to_tp1":    tp1,
            "rr_to_tp2":    tp2,
            "rr_to_tp3":    tp3,
        },
        "confluence_score":   score,
        "confluence_proceed": score >= EMA_BOUNCE_THRESHOLD,
    }]


def _score(h4_bias_result, tech_context, direction, conf_body):
    """EMA-bounce-specific score (40-85 scale, threshold 60)."""
    score = 40  # base: ema_aligned required to reach this function

    rsi_bullish = tech_context.get("rsi_bullish", True)
    if (direction == "LONG" and rsi_bullish) or (direction == "SHORT" and not rsi_bullish):
        score += 15

    strength = h4_bias_result.get("strength", 0)
    if strength >= 70:
        score += 10
    elif strength >= 50:
        score += 5

    if conf_body:
        score += 10

    if tech_context.get("vwap_distance_label", "") != "EXTENDED":
        score += 5

    return score
