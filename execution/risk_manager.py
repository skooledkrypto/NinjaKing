"""
Risk Manager -- MFFU-aware ATR position sizing.
Calculates contract count, dollar risk, and TP levels
based on account balance, stop distance, grade, and session.
"""

import logging
import math

log = logging.getLogger("ninjakng.risk")


def calculate_position_size(
    balance,
    entry,
    stop_loss,
    atr_m5,
    grade_score,
    direction,
    session_info=None,
    mffu_status=None,
    instrument="MNQ",
):
    """
    Calculate MFFU-compliant position size for MNQ or MES.

    balance:       current account balance (float)
    entry:         entry price (float)
    stop_loss:     stop loss price (float)
    atr_m5:        current M5 ATR in points (float)
    grade_score:   confluence score 90-100 (int)
    session_info:  dict from session_filter (optional)
    mffu_status:   dict from mffu_compliance.get_status() (optional)
    instrument:    "MNQ" (default) or "MES"

    Returns dict:
        contracts:           int
        stop_distance_points: float
        risk_dollars:        float
        tp1_price:           float
        tp2_price:           float
        tp3_price:           float
        size_multiplier:     float (combined all multipliers)
        risk_summary:        str (human-readable)
    """
    from config import (
        RISK_PCT, MAX_CONTRACTS_MNQ, MAX_CONTRACTS_MES,
        MNQ_POINT_VALUE, MES_POINT_VALUE,
        TP1_R, TP2_R, TP3_R,
        MFFU_TARGET_NEAR_BUFFER, MFFU_TARGET_NEAR_MULTIPLIER,
    )

    instrument = (instrument or "MNQ").upper()
    if instrument == "MES":
        POINT_VALUE   = MES_POINT_VALUE
        MAX_CONTRACTS = MAX_CONTRACTS_MES
    else:
        POINT_VALUE   = MNQ_POINT_VALUE
        MAX_CONTRACTS = MAX_CONTRACTS_MNQ

    result = {
        "contracts":             1,
        "stop_distance_points":  0.0,
        "risk_dollars":          0.0,
        "tp1_price":             0.0,
        "tp2_price":             0.0,
        "tp3_price":             0.0,
        "size_multiplier":       1.0,
        "risk_summary":          "",
    }

    try:
        # Defensive float casts -- values may arrive as numpy scalars or strings
        balance    = float(balance   or 0)
        entry      = float(entry     or 0)
        stop_loss  = float(stop_loss or 0)
        atr_m5     = float(atr_m5    or 0)

        # Fix 1b: validate stop is on the correct side before any sizing
        direction_upper = (direction or "").upper()
        if direction_upper == "LONG" and stop_loss >= entry:
            raise ValueError(
                "LONG stop_loss %.2f >= entry %.2f — corrupt stop rejected" % (stop_loss, entry)
            )
        if direction_upper == "SHORT" and stop_loss <= entry:
            raise ValueError(
                "SHORT stop_loss %.2f <= entry %.2f — corrupt stop rejected" % (stop_loss, entry)
            )

        # Base risk
        risk_dollars   = balance * RISK_PCT
        stop_distance  = abs(entry - stop_loss)

        if stop_distance <= 0:
            log.warning("calculate_position_size: stop distance is zero")
            return result

        from config import MAX_STOP_ATR_MULT, MAX_STOP_PCT
        # Stop-distance cap: instrument-agnostic CORRUPTION guard. Per-trade
        # dollar risk is already bounded by RISK_PCT sizing below, so this only
        # rejects corrupt/outlier stops. Cap in ATR multiples so it scales with
        # each instrument's price scale (the old absolute-points cap was tuned
        # for MCL and rejected every MYM/MGC sweep). See config.py for the why.
        if atr_m5 > 0:
            dynamic_cap = atr_m5 * float(MAX_STOP_ATR_MULT)
            cap_basis   = "%.1fx ATR" % float(MAX_STOP_ATR_MULT)
        else:
            dynamic_cap = abs(entry) * float(MAX_STOP_PCT)
            cap_basis   = "%.2f%% price (ATR n/a)" % (float(MAX_STOP_PCT) * 100.0)
        log.info(
            "Stop distance: %.1fpts (ATR=%.1f, dynamic_cap=%.1f [%s])",
            stop_distance, atr_m5, dynamic_cap, cap_basis,
        )
        if stop_distance > dynamic_cap:
            log.critical(
                "STOP_TOO_WIDE: %.1fpts > dynamic_cap=%.1fpts (%s, ATR=%.1f) — rejecting",
                stop_distance, dynamic_cap, cap_basis, atr_m5,
            )
            result["contracts"] = 0
            return result

        # Contracts: risk_dollars / (stop_points * point_value)
        raw_contracts = risk_dollars / (stop_distance * POINT_VALUE)
        contracts     = max(1, math.floor(raw_contracts))

        # Apply grade multiplier
        if grade_score >= 100:
            grade_mult = 1.25
        elif grade_score >= 95:
            grade_mult = 1.00
        else:
            grade_mult = 0.80   # 90-94

        # Apply session multiplier
        session_mult = 1.0
        if session_info:
            session_mult = float(session_info.get("size_multiplier", 1.0))

        # Apply MFFU near-target buffer
        target_mult = 1.0
        if mffu_status:
            remaining = mffu_status.get("target_remaining", 9999)
            if 0 < remaining <= MFFU_TARGET_NEAR_BUFFER:
                target_mult = MFFU_TARGET_NEAR_MULTIPLIER

            # Apply MFFU compliance multiplier (consistency rule)
            compliance_mult = float(mffu_status.get("size_multiplier", 1.0))
        else:
            compliance_mult = 1.0

        # Combined multiplier
        combined_mult = grade_mult * session_mult * target_mult * compliance_mult
        contracts     = max(1, math.floor(raw_contracts * combined_mult))
        contracts     = min(contracts, MAX_CONTRACTS)

        MAX_REASONABLE_CONTRACTS = 5  # TradeDay FastPass $50k hard cap (5/50 rule -- confirmed)
        if contracts > MAX_REASONABLE_CONTRACTS:
            log.critical(
                "CRITICAL: contracts=%d exceeds reasonable cap=%d — capping "
                "(raw=%.1f mult=%.3f stop=%.1fpts balance=$%.0f)",
                contracts, MAX_REASONABLE_CONTRACTS,
                raw_contracts, combined_mult, stop_distance, balance,
            )
            contracts = MAX_REASONABLE_CONTRACTS

        # MES validation cap: MES is a new live instrument on an unvalidated
        # pipeline -- keep it tiny until clean fills accumulate (mirror of the
        # EMA-bounce validation cap). Raise MES_MAX_CONTRACTS_VALIDATION in config
        # after ~15 clean MES fills.
        if instrument == "MES":
            try:
                from config import MES_MAX_CONTRACTS_VALIDATION
            except ImportError:
                MES_MAX_CONTRACTS_VALIDATION = 0
            if MES_MAX_CONTRACTS_VALIDATION and contracts > MES_MAX_CONTRACTS_VALIDATION:
                log.warning(
                    "MES validation cap: %d -> %d contracts (raise after clean fills)",
                    contracts, MES_MAX_CONTRACTS_VALIDATION,
                )
                contracts = MES_MAX_CONTRACTS_VALIDATION

        actual_risk   = contracts * stop_distance * POINT_VALUE

        # TP levels — use explicit direction, never infer from stop position
        is_long  = direction_upper == "LONG"
        risk_pts = stop_distance

        tp1 = (entry + risk_pts * TP1_R) if is_long else (entry - risk_pts * TP1_R)
        tp2 = (entry + risk_pts * TP2_R) if is_long else (entry - risk_pts * TP2_R)
        tp3 = (entry + risk_pts * TP3_R) if is_long else (entry - risk_pts * TP3_R)

        # Human-readable summary
        direction_str = "LONG " if is_long else "SHORT"
        summary_lines = [
            "%s | Direction: %s | Entry: %.2f | SL: %.2f" % (instrument, direction_str, entry, stop_loss),
            "Balance $%.0f | Risk %.1f%% = $%.0f" % (balance, RISK_PCT * 100, risk_dollars),
            "Stop: %.1f pts | %s value: $%.0f/contract" % (
                stop_distance, instrument, stop_distance * POINT_VALUE),
            "Contracts: %d | Dollar risk: $%.0f (%.1fx combined mult)" % (
                contracts, actual_risk, combined_mult),
            "TP1: %.2f (+%.0fpts +1.5R $%.0f)" % (
                tp1, risk_pts * TP1_R, contracts * risk_pts * TP1_R * POINT_VALUE),
            "TP2: %.2f (+%.0fpts +3.0R $%.0f)" % (
                tp2, risk_pts * TP2_R, contracts * risk_pts * TP2_R * POINT_VALUE),
            "TP3: %.2f (+%.0fpts +5.0R $%.0f)" % (
                tp3, risk_pts * TP3_R, contracts * risk_pts * TP3_R * POINT_VALUE),
        ]

        for line in summary_lines:
            log.info("  %s", line)

        result.update({
            "contracts":             contracts,
            "stop_distance_points":  stop_distance,
            "risk_dollars":          actual_risk,
            "tp1_price":             round(tp1, 2),
            "tp2_price":             round(tp2, 2),
            "tp3_price":             round(tp3, 2),
            "size_multiplier":       round(combined_mult, 3),
            "risk_summary":          "\n".join(summary_lines),
        })

    except Exception as e:
        log.error("calculate_position_size error: %s", str(e))

    return result


def print_risk_summary(result):
    """Print risk summary to terminal."""
    if result.get("risk_summary"):
        print("")
        print("  Risk Calculation:")
        for line in result["risk_summary"].split("\n"):
            print("    %s" % line)
        print("")
