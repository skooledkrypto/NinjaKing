"""
Confluence Scorer
Combines all signal layers into a 0-100 score per ARCHITECTURE.md.
Grade A+ (90+) required to proceed. Everything below is filtered.
"""

import logging

log = logging.getLogger("ninjakng.confluence")

# Scoring constants matching ARCHITECTURE.md table exactly
SCORES = {
    # H4 Bias (25 points)
    "h4_bias_clear":         10,
    "h4_strength_above_70":   8,
    "h4_trade_aligns":        7,
    "h4_ema_aligned":         5,
    "h4_rsi_aligned":         5,

    # H1 Structure (25 points)
    "h1_ob_present":         12,
    "h1_fvg_present":         8,
    "h1_choch_detected":      5,

    # M5 Entry (33+ points with bonuses)
    "m5_sweep":              15,
    "m5_sweep_strong_bonus":  5,
    "m5_orb_bonus":           8,
    "m5_displacement_volume":  8,
    "m5_atr_validated":        5,
    "m5_entry_fvg":           5,

    # Confluence (18 points)
    "confluence_round_number": 5,
    "confluence_prev_day":     5,
    "confluence_weekly_open":  3,
    "vwap_near":              10,

    # Penalties
    "vwap_extended":         -10,
    "daily_loss_80pct":      -25,
    "eod_dd_close":          -50,
    "h4_neutral":            -50,
    "trade_against_bias":    -50,
    "fomc_cpi_nfp":          -30,
}

INSTANT_FAIL_THRESHOLD = -40


def score_setup(h4_bias, h1_analysis, m5_entry, session_info, tech_context, mffu_status=None):
    """
    Score a trade setup from 0-100.
    Returns dict with total_score, grade, proceed, size_multiplier,
    breakdown, session_threshold, instant_fail_reason.

    h4_bias:       dict from h4_bias.calculate_h4_bias()
    h1_analysis:   dict from h1_structure.analyse_h1_structure()
    m5_entry:      list of setups from m5_entry.scan_all_setups() (use first valid)
    session_info:  dict from session_filter.get_session_info() or is_in_kill_zone()
    tech_context:  dict from technical_indicators.get_technical_context()
    mffu_status:   dict from mffu_compliance.get_status() (optional)
    """
    from config import (
        CONFLUENCE_THRESHOLD_NY,
        CONFLUENCE_THRESHOLD_AFTERNOON,
        VWAP_NEAR_THRESHOLD,
        VWAP_EXTENDED_THRESHOLD,
        MFFU_DAILY_LOSS_HARD_STOP,
    )

    breakdown = {}
    score     = 0
    instant_fail_reason = None

    # Use first setup if m5_entry is a list
    setup = None
    if isinstance(m5_entry, list):
        setup = m5_entry[0] if m5_entry else None
    elif isinstance(m5_entry, dict):
        setup = m5_entry

    sweep        = setup.get("sweep", {})        if setup else {}
    displacement = setup.get("displacement", {}) if setup else {}
    entry_fvg    = setup.get("entry_fvg", {})    if setup else {}

    # ------------------------------------------------------------------
    # INSTANT FAIL CHECKS (stop scoring immediately)
    # ------------------------------------------------------------------

    # H4 bias NEUTRAL = instant fail
    if h4_bias.get("bias") == "NEUTRAL":
        return _instant_fail("H4 bias is NEUTRAL -- no directional edge", breakdown, session_info)

    # Trade direction vs bias check
    if sweep.get("detected"):
        sweep_type   = sweep.get("type", "")
        bias         = h4_bias.get("bias", "NEUTRAL")
        trade_dir    = "LONG" if sweep_type == "SWEEP_LOW" else "SHORT"
        bias_dir     = "LONG" if bias == "BULLISH" else "SHORT"

        if trade_dir != bias_dir:
            return _instant_fail("Trade direction against H4 bias", breakdown, session_info)

    # MFFU EOD DD within $200 = instant fail
    if mffu_status:
        dd_headroom = float(mffu_status.get("dd_headroom") or 9999)
        if dd_headroom < 200:
            return _instant_fail(
                "MFFU EOD DD headroom $%.0f -- too close to floor" % dd_headroom,
                breakdown, session_info
            )

    # ------------------------------------------------------------------
    # H4 BIAS SCORING (25 pts)
    # ------------------------------------------------------------------

    bias     = h4_bias.get("bias", "NEUTRAL")
    strength = h4_bias.get("strength", 0)

    if bias != "NEUTRAL":
        score += SCORES["h4_bias_clear"]
        breakdown["h4_bias_clear"] = SCORES["h4_bias_clear"]

    if strength >= 70:
        score += SCORES["h4_strength_above_70"]
        breakdown["h4_strength_above_70"] = SCORES["h4_strength_above_70"]

    # Trade alignment with bias (always true if we passed instant fail check)
    if sweep.get("detected"):
        score += SCORES["h4_trade_aligns"]
        breakdown["h4_trade_aligns"] = SCORES["h4_trade_aligns"]

    if h4_bias.get("ema_aligned"):
        score += SCORES["h4_ema_aligned"]
        breakdown["h4_ema_aligned"] = SCORES["h4_ema_aligned"]

    if h4_bias.get("rsi_aligned"):
        score += SCORES["h4_rsi_aligned"]
        breakdown["h4_rsi_aligned"] = SCORES["h4_rsi_aligned"]

    # ------------------------------------------------------------------
    # H1 STRUCTURE SCORING (25 pts)
    # ------------------------------------------------------------------

    if h1_analysis.get("ob_present"):
        score += SCORES["h1_ob_present"]
        breakdown["h1_ob_present"] = SCORES["h1_ob_present"]

    if h1_analysis.get("fvg_present"):
        score += SCORES["h1_fvg_present"]
        breakdown["h1_fvg_present"] = SCORES["h1_fvg_present"]

    if h1_analysis.get("choch_detected"):
        score += SCORES["h1_choch_detected"]
        breakdown["h1_choch_detected"] = SCORES["h1_choch_detected"]

    # ------------------------------------------------------------------
    # M5 ENTRY SCORING (33+ pts)
    # ------------------------------------------------------------------

    if sweep.get("detected"):
        score += SCORES["m5_sweep"]
        breakdown["m5_sweep"] = SCORES["m5_sweep"]

        if sweep.get("strength") == "STRONG":
            score += SCORES["m5_sweep_strong_bonus"]
            breakdown["m5_sweep_strong_bonus"] = SCORES["m5_sweep_strong_bonus"]

        if sweep.get("orb_bonus"):
            score += SCORES["m5_orb_bonus"]
            breakdown["m5_orb_bonus"] = SCORES["m5_orb_bonus"]

    if displacement.get("detected"):
        if displacement.get("volume_confirmed"):
            score += SCORES["m5_displacement_volume"]
            breakdown["m5_displacement_volume"] = SCORES["m5_displacement_volume"]

        if displacement.get("atr_validated"):
            score += SCORES["m5_atr_validated"]
            breakdown["m5_atr_validated"] = SCORES["m5_atr_validated"]

    if entry_fvg.get("found"):
        score += SCORES["m5_entry_fvg"]
        breakdown["m5_entry_fvg"] = SCORES["m5_entry_fvg"]

    # ------------------------------------------------------------------
    # CONFLUENCE SCORING (18 pts)
    # ------------------------------------------------------------------

    target_type = sweep.get("target_type", "")

    if target_type == "ROUND_NUMBER":
        score += SCORES["confluence_round_number"]
        breakdown["confluence_round_number"] = SCORES["confluence_round_number"]

    if "PREV_DAY" in target_type:
        score += SCORES["confluence_prev_day"]
        breakdown["confluence_prev_day"] = SCORES["confluence_prev_day"]

    # VWAP scoring
    vwap_label = tech_context.get("vwap_distance_label", "NORMAL")
    if vwap_label == "NEAR":
        score += SCORES["vwap_near"]
        breakdown["vwap_near"] = SCORES["vwap_near"]
    elif vwap_label == "EXTENDED":
        score += SCORES["vwap_extended"]
        breakdown["vwap_extended"] = SCORES["vwap_extended"]

    # ------------------------------------------------------------------
    # MFFU DEDUCTIONS
    # ------------------------------------------------------------------

    if mffu_status:
        daily_loss_used  = float(mffu_status.get("daily_loss_used") or 0)
        daily_loss_limit = float(MFFU_DAILY_LOSS_HARD_STOP)

        if daily_loss_limit > 0 and daily_loss_used / daily_loss_limit >= 0.80:
            score += SCORES["daily_loss_80pct"]
            breakdown["daily_loss_80pct"] = SCORES["daily_loss_80pct"]

    # ------------------------------------------------------------------
    # SESSION THRESHOLD
    # ------------------------------------------------------------------

    zone_name = session_info.get("zone_name") or session_info.get("session", "")
    if zone_name == "AFTERNOON":
        threshold = CONFLUENCE_THRESHOLD_AFTERNOON
    elif zone_name == "PRE_NY":
        from config import CONFLUENCE_THRESHOLD_PRE_NY
        threshold = CONFLUENCE_THRESHOLD_PRE_NY
    else:
        threshold = CONFLUENCE_THRESHOLD_NY

    # ------------------------------------------------------------------
    # GRADE AND PROCEED
    # ------------------------------------------------------------------

    score = max(0, min(100, score))
    grade, proceed, size_mult = _grade(score, threshold, h4_bias.get("strength", 0))

    return {
        "total_score":        score,
        "grade":              grade,
        "proceed":            proceed,
        "size_multiplier":    size_mult,
        "breakdown":          breakdown,
        "session_threshold":  threshold,
        "instant_fail_reason": instant_fail_reason,
    }


def _grade(score, threshold, h4_strength=0):
    """Return (grade, proceed, size_multiplier) for a given score."""
    from config import GRADE_APLUS_MIN, GRADE_A_MIN, GRADE_B_MIN

    if score >= GRADE_APLUS_MIN and score >= threshold:
        if score == 100:
            return "A+", True, 1.25   # perfect score: full 1.25x
        if score >= 95:
            return "A+", True, 1.0    # near-perfect: full size
        return "A+", True, 0.8        # 90-94: 80% size

    if score >= GRADE_A_MIN:
        return "A", False, 0.0

    if score >= GRADE_B_MIN:
        return "B", False, 0.0

    if score >= 0:
        return "C", False, 0.0

    return "F", False, 0.0


def _instant_fail(reason, breakdown, session_info):
    """Return a failed scoring result for instant-fail conditions."""
    # Do NOT put reason string into breakdown -- breakdown values must be numeric
    # The reason is already surfaced via the instant_fail_reason key in the return dict

    from config import CONFLUENCE_THRESHOLD_NY
    threshold = session_info.get("threshold", CONFLUENCE_THRESHOLD_NY)

    return {
        "total_score":        0,
        "grade":              "F",
        "proceed":            False,
        "size_multiplier":    0.0,
        "breakdown":          breakdown,
        "session_threshold":  threshold,
        "instant_fail_reason": reason,
    }
