"""
NinjaKing -- AI-Powered MNQ/NQ NASDAQ Futures Trading Bot
Owner: Connor Kantar -- skooledkrypto/NinjaKing

Usage:
  python start_ninjakng.py
  Then type: PAPER  (paper trading mode)
             TRADE  (live mode -- requires PAPER_TRADING=False in config)
             EXIT   (quit)
"""

import sys
import os
import json
import logging
import threading
import time
import uuid
from datetime import datetime

import pytz

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJECT_ROOT)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s -- %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log     = logging.getLogger("ninjakng.main")
EASTERN = pytz.timezone("America/New_York")


def print_banner():
    crown = "\U0001F451"
    print("")
    print("  ============================================")
    print("  N I N J A K I N G  %s" % crown)
    print("  AI-Powered NASDAQ Futures Trading Bot")
    print("  Owner: Connor Kantar -- skooledkrypto")
    print("  ============================================")
    print("")


def print_config_summary():
    try:
        from config import (
            PAPER_TRADING, PROP_FIRM_MODE, INSTRUMENT, ACCOUNT_BALANCE,
            RISK_PCT, MAX_CONTRACTS_MNQ, CLAUDE_MODEL,
            MFFU_PROFIT_TARGET, MFFU_DAILY_LOSS_HARD_STOP, MFFU_MAX_EOD_DD,
            MFFU_CONSISTENCY_ABS_CAP, CONFLUENCE_THRESHOLD_NY,
            AFTERNOON_SESSION_ENABLED,
        )

        mode = "PAPER TRADING" if PAPER_TRADING else "LIVE TRADING"
        print("  Configuration")
        print("  -------------")
        print("  Mode:              %s" % mode)
        print("  Prop Firm Mode:    %s" % ("ON" if PROP_FIRM_MODE else "OFF"))
        print("  Instrument:        %s" % INSTRUMENT)
        print("  Account Balance:   $%.0f" % ACCOUNT_BALANCE)
        print("  Risk Per Trade:    %.1f%%" % (RISK_PCT * 100))
        print("  Max Contracts:     %d MNQ" % MAX_CONTRACTS_MNQ)
        print("  AI Model:          %s" % CLAUDE_MODEL)
        print("  Confluence Thresh: %d (NY/London)" % CONFLUENCE_THRESHOLD_NY)
        print("  Afternoon Session: %s" % ("ON" if AFTERNOON_SESSION_ENABLED else "OFF"))
        print("")
        print("  MFFU Evaluation Rules ($50k)")
        print("  ----------------------------")
        print("  Profit Target:     $%.0f" % MFFU_PROFIT_TARGET)
        print("  Daily Loss Stop:   $%.0f" % MFFU_DAILY_LOSS_HARD_STOP)
        print("  Max EOD DD:        $%.0f" % MFFU_MAX_EOD_DD)
        print("  Consistency Cap:   $%.0f / day (50%% of target)" % MFFU_CONSISTENCY_ABS_CAP)
        print("")
    except Exception as e:
        print("  Config error: %s" % str(e))
        print("")


def print_session_status():
    try:
        from data.session_filter import get_session_info
        info   = get_session_info()
        active = info.get("active", False)
        session = info.get("session", "INACTIVE")
        time_et = info.get("time_et", "?")
        threshold = info.get("threshold", "?")

        print("  Session Status")
        print("  --------------")
        print("  Current Time:    %s" % time_et)
        print("  Kill Zone:       %s" % session)
        print("  Active:          %s" % ("YES" if active else "NO"))
        print("  Threshold:       %s" % threshold)

        if not active:
            mins      = info.get("mins_to_next_session", 0)
            next_zone = info.get("next_session_name", "NY_OPEN")
            if mins < 60:
                print("  Next zone in:    %d minutes (%s)" % (mins, next_zone))
            else:
                h = mins // 60
                m = mins % 60
                print("  NY Open in:      %dh %dm" % (h, m))
        print("")
    except Exception as e:
        print("  Session status error: %s" % str(e))
        print("")


def print_compliance_status():
    try:
        from config import DB_PATH
        from execution.mffu_compliance import MFFUCompliance
        compliance = MFFUCompliance(db_path=DB_PATH)
        compliance.print_status()
    except Exception as e:
        print("  Compliance status error: %s" % str(e))
        print("")


def startup_checks():
    print("  Running startup checks...")
    print("")
    ok = True

    # 1. Database
    try:
        from config import DB_PATH
        from monitoring.logger import init_db, verify_schema
        init_db(DB_PATH)
        schema_ok, missing = verify_schema(DB_PATH)
        if schema_ok:
            print("  [  OK  ] Database ready -- %s" % DB_PATH)
        else:
            print("  [ FAIL ] Database schema missing tables: %s" % ", ".join(missing))
            ok = False
    except Exception as e:
        print("  [ FAIL ] Database init failed: %s" % str(e))
        ok = False

    # 2. API key
    try:
        from config import ANTHROPIC_API_KEY
        if ANTHROPIC_API_KEY and ANTHROPIC_API_KEY != "your_anthropic_api_key_here":
            print("  [  OK  ] Anthropic API key loaded")
        else:
            print("  [ WARN ] Anthropic API key not set -- add to .env file")
    except Exception as e:
        print("  [ FAIL ] Config error: %s" % str(e))
        ok = False

    # 3. Session filter
    try:
        from data.session_filter import get_session_info
        info = get_session_info()
        print("  [  OK  ] Session filter ready -- current time: %s" % info.get("time_et", "?"))
    except Exception as e:
        print("  [ FAIL ] Session filter error: %s" % str(e))
        ok = False

    # 4. MFFU compliance
    try:
        from config import DB_PATH
        from execution.mffu_compliance import MFFUCompliance
        compliance = MFFUCompliance(db_path=DB_PATH)
        status     = compliance.get_status()
        print("  [  OK  ] MFFU compliance ready -- balance: $%.2f" % status["balance"])
    except Exception as e:
        print("  [ FAIL ] MFFU compliance error: %s" % str(e))
        ok = False

    # 5. NT8 bridge connection (info only -- not required for paper mode)
    try:
        from data.nt8_reader import is_bridge_connected
        connected = is_bridge_connected()
        if connected:
            print("  [  OK  ] NT8 bridge connected -- live candle data available")
        else:
            print("  [ INFO ] NT8 bridge not connected -- start NinjaKingBridge in NT8")
    except Exception as e:
        print("  [ INFO ] NT8 bridge check skipped: %s" % str(e))

    print("")
    if ok:
        print("  All startup checks passed.")
    else:
        print("  WARNING: Some startup checks failed.")
        print("  Run python tests\\test_connections.py for details.")
    print("")
    return ok


# ------------------------------------------------------------------
# MAIN SCANNING LOOP (Sprint 8)
# ------------------------------------------------------------------

def _get_current_price(df_m5):
    """Extract current MNQ price from latest M5 bar."""
    if df_m5 is None or df_m5.empty:
        return 0.0
    return float(df_m5.iloc[-1]["close"])


def _run_scan_cycle(compliance, trade_manager, paper_mode, scan_count, instrument="MNQ",
                    taken_setups=None, grade_counts=None):
    """
    One full scan cycle for a single instrument.
    Returns (signal_taken: bool, scan_summary: str, scan_record: dict)
    scan_record is written to logs/scan_log.csv by the caller.
    """
    from config import DB_PATH, AI_CONFIDENCE_THRESHOLD, MAX_OPEN_POSITIONS
    from data.session_filter import is_in_kill_zone, is_flat_close_time
    from data.news_filter import is_news_blackout
    from data.nt8_reader import get_candles, is_bridge_connected
    from analysis.technical_indicators import get_technical_context
    from analysis.h4_bias import calculate_h4_bias
    from analysis.h1_structure import analyse_h1_structure
    from analysis.m5_entry import calculate_overnight_range, scan_all_setups
    from analysis.confluence_scorer import score_setup
    from ai.ninjakng_ai import get_ai_decision
    from execution.risk_manager import calculate_position_size
    from execution.signal_writer import write_signal
    from execution.trade_manager import TradePosition
    from monitoring import dashboard
    from monitoring import scan_log

    now_et = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%H:%M:%S")
    rec    = scan_log.new_record()
    instr  = instrument.upper()

    # Auto-reset daily P&L if the calendar date has advanced (midnight crossover fix)
    compliance.maybe_reset_daily()

    # Update dashboard mode on every cycle so it always reflects the correct trading mode,
    # even when sitting outside a kill zone waiting for NY Open.
    from monitoring import dashboard as _dash_early
    _dash_early.update_state(paper_mode=paper_mode)

    # PRE-FLIGHT: flat close
    if is_flat_close_time():
        rec.update(stage="FLAT_CLOSE", skip_reason="Past 4:00 PM ET -- no new trades")
        return False, "[%s] Flat close time -- no new trades" % now_et, rec

    # PRE-FLIGHT: kill zone
    session_info = is_in_kill_zone()
    rec["session"]   = session_info.get("zone_name", "INACTIVE")
    rec["kill_zone"] = session_info["in_zone"]

    if not session_info["in_zone"]:
        mins      = session_info.get("minutes_until_next", 0)
        next_zone = session_info.get("next_zone_name", "NY_OPEN")
        rec.update(stage="NO_KILL_ZONE",
                   skip_reason="Next %s in %d min" % (next_zone, mins))
        return False, "[%s] Not in kill zone -- next %s in %d min" % (now_et, next_zone, mins), rec

    # PRE-FLIGHT: consecutive loss pause
    if trade_manager and trade_manager.is_paused():
        rec.update(stage="LOSS_PAUSE", skip_reason="Consecutive loss cooldown active")
        return False, "[%s] Consecutive loss pause active" % now_et, rec

    # PRE-FLIGHT: max open positions per instrument
    if trade_manager and trade_manager.get_open_count() >= MAX_OPEN_POSITIONS:
        rec.update(stage="MAX_POSITIONS",
                   skip_reason="%s: %d positions already open" % (instr, MAX_OPEN_POSITIONS))
        return False, "[%s] %s max %d open positions reached" % (now_et, instr, MAX_OPEN_POSITIONS), rec

    # PRE-FLIGHT: MFFU compliance
    can_trade, mffu_msg, size_mult = compliance.check_all()
    if not can_trade:
        rec.update(stage="MFFU_BLOCKED", skip_reason=mffu_msg)
        return False, "[%s] MFFU blocked: %s" % (now_et, mffu_msg), rec

    # PRE-FLIGHT: news blackout
    blackout, event_name, _ = is_news_blackout()
    if blackout:
        rec.update(stage="NEWS_BLACKOUT", skip_reason=event_name)
        return False, "[%s] News blackout: %s" % (now_et, event_name), rec

    # ANALYSIS: fetch candles for this instrument
    bridge_ok = is_bridge_connected(instrument=instr)
    df_m5 = get_candles("M5", 200, instrument=instr) if bridge_ok else None
    df_h1 = get_candles("H1", 100, instrument=instr) if bridge_ok else None
    df_h4 = get_candles("H4", 200, instrument=instr) if bridge_ok else None

    if df_m5 is None or df_m5.empty:
        rec.update(stage="NO_BRIDGE_DATA",
                   skip_reason="%s NT8 bridge not streaming or stale" % instr)
        return False, "[%s] %s no M5 data -- NT8 bridge not streaming" % (now_et, instr), rec

    try:
        rec["price"]   = float(df_m5.iloc[-1]["close"])
    except Exception:
        pass

    tech     = get_technical_context(df_h4, df_m5)
    h4_bias  = calculate_h4_bias(df_h4, tech)
    h1_aln   = analyse_h1_structure(df_h1, h4_bias, tech)

    rec["h4_bias"]          = h4_bias.get("bias", "N/A")
    rec["h4_strength"]      = h4_bias.get("strength", 0)
    rec["h4_tradeable"]     = h4_bias.get("tradeable", False)
    rec["premium_discount"] = h4_bias.get("premium_discount", "N/A")
    rec["atr_m5"]           = tech.get("atr_m5", 0.0)
    rec["regime"]           = tech.get("market_regime", "N/A")

    # Update dashboard state
    mffu_status = compliance.get_status()
    dashboard.update_state(
        compliance_status=mffu_status,
        session_info=session_info,
        tech_context=tech,
        h4_bias=h4_bias,
        h1_analysis=h1_aln,
        paper_mode=paper_mode,
        last_scan=now_et,
        next_scan="%s+10s" % now_et,
    )

    if not h4_bias.get("tradeable"):
        reason = "H4 bias=%s strength=%d (need BULLISH/BEARISH >= 50)" % (
            h4_bias.get("bias"), h4_bias.get("strength", 0))
        rec.update(stage="H4_NEUTRAL", skip_reason=reason)
        return False, "[%s] H4 bias not tradeable: %s str=%d" % (
            now_et, h4_bias.get("bias"), h4_bias.get("strength", 0)), rec

    # SETUP DETECTION
    overnight = calculate_overnight_range(df_m5)
    setups    = scan_all_setups(df_m5, h4_bias, overnight, tech)

    rec["setup_count"]    = len(setups)
    rec["sweep_detected"] = any(s.get("sweep", {}).get("detected") for s in setups)

    if not setups:
        rec.update(stage="NO_SETUPS",
                   skip_reason="H4 tradeable but no M5 sweep+displacement found")
        return False, "[%s] No setups detected" % now_et, rec

    # SCORE + AI + EXECUTE each setup
    best_score = 0
    best_grade = "N/A"

    for setup in setups:
        confluence = score_setup(h4_bias, h1_aln, setup, session_info, tech, mffu_status)

        score = confluence.get("total_score", 0)
        grade = confluence.get("grade", "N/A")
        if score > best_score:
            best_score = score
            best_grade = grade

        # Accumulate signal grade counts for dashboard "Signal Grades Today" section
        if grade_counts is not None:
            if grade in ("B", "C", "F"):
                grade_counts["filtered"] = grade_counts.get("filtered", 0) + 1
            elif grade == "A":
                grade_counts["a_skipped"] = grade_counts.get("a_skipped", 0) + 1
            # A+ counted on actual execution below

        dashboard.update_state(
            sweep=setup.get("sweep", {}),
            displacement=setup.get("displacement", {}),
            confluence=confluence,
        )

        if not confluence.get("proceed"):
            log.info("Setup scored %d (%s) -- skip", confluence["total_score"], confluence["grade"])
            rec.update(stage="BELOW_THRESHOLD",
                       skip_reason="Score %d grade %s -- below threshold" % (score, grade),
                       best_score=best_score, best_grade=best_grade)

            # Log skipped signal to DB so we can query which components are missing points
            try:
                from monitoring.logger import log_signal
                _raw_bd = confluence.get("breakdown", {})
                _breakdown = {
                    "h4_bias_pts":        (_raw_bd.get("h4_bias_clear", 0) +
                                           _raw_bd.get("h4_strength_above_70", 0) +
                                           _raw_bd.get("h4_trade_aligns", 0) +
                                           _raw_bd.get("h4_ema_aligned", 0) +
                                           _raw_bd.get("h4_rsi_aligned", 0)),
                    "h1_ob_pts":          _raw_bd.get("h1_ob_present", 0),
                    "h1_fvg_pts":         _raw_bd.get("h1_fvg_present", 0),
                    "h1_choch_pts":       _raw_bd.get("h1_choch_detected", 0),
                    "m5_sweep_pts":       (_raw_bd.get("m5_sweep", 0) +
                                           _raw_bd.get("m5_sweep_strong_bonus", 0) +
                                           _raw_bd.get("m5_orb_bonus", 0)),
                    "m5_displacement_pts": (_raw_bd.get("m5_displacement_volume", 0) +
                                            _raw_bd.get("m5_atr_validated", 0)),
                    "m5_fvg_pts":         _raw_bd.get("m5_entry_fvg", 0),
                    "vwap_pts":           (_raw_bd.get("vwap_near", 0) +
                                           _raw_bd.get("vwap_extended", 0)),
                    "total":              score,
                }
                _sweep_type = setup.get("sweep", {}).get("type", "")
                log_signal(DB_PATH, {
                    "signal_id":        "NK_SKIP_%s" % uuid.uuid4().hex[:12].upper(),
                    "timestamp":        datetime.now(pytz.utc).astimezone(EASTERN).strftime(
                                            "%Y-%m-%d %H:%M:%S"),
                    "instrument":       instr,
                    "direction":        ("LONG" if _sweep_type == "SWEEP_LOW"
                                        else "SHORT" if _sweep_type == "SWEEP_HIGH"
                                        else "N/A"),
                    "confluence_score": score,
                    "grade":            grade,
                    "session":          session_info.get("zone_name", "NY_OPEN"),
                    "h4_bias":          h4_bias.get("bias", "N/A"),
                    "h1_ob_present":    int(h1_aln.get("ob_present", False)),
                    "h1_fvg_present":   int(h1_aln.get("fvg_present", False)),
                    "m5_sweep":         int(setup.get("sweep", {}).get("detected", False)),
                    "m5_orb_sweep":     int(setup.get("sweep", {}).get("orb_bonus", False)),
                    "m5_displacement":  int(setup.get("displacement", {}).get("detected", False)),
                    "vwap_distance":    tech.get("vwap_distance", None),
                    "atr_value":        tech.get("atr_m5", None),
                    "ai_decision":      None,
                    "ai_confidence":    None,
                    "ai_reasoning":     None,
                    "trade_taken":      0,
                    "skip_reason":      "BELOW_THRESHOLD",
                    "breakdown":        json.dumps(_breakdown),
                })
            except Exception as _sl_err:
                log.warning("log_signal (skip) failed: %s", str(_sl_err))

            continue

        # MFFU pre-trade check
        can_trade, mffu_msg, compliance_mult = compliance.check_all()
        if not can_trade:
            rec.update(stage="MFFU_BLOCKED", skip_reason=mffu_msg,
                       best_score=best_score, best_grade=best_grade)
            return False, "[%s] MFFU blocked pre-trade: %s" % (now_et, mffu_msg), rec

        # AI decision
        signal_package = {
            "h4_bias":      h4_bias,
            "h1_analysis":  h1_aln,
            "m5_setup":     setup,
            "tech_context": tech,
            "mffu_status":  mffu_status,
            "confluence":   confluence,
            "session":      session_info,
        }

        ai = get_ai_decision(signal_package)
        dashboard.update_state(ai_decision=ai)

        rec["ai_called"]     = True
        rec["ai_decision"]   = ai.get("decision", "N/A")
        rec["ai_confidence"] = ai.get("confidence", 0)
        rec["best_score"]    = best_score
        rec["best_grade"]    = best_grade

        if ai["decision"] != "GO":
            log.info("AI: %s confidence=%d -- %s", ai["decision"], ai["confidence"], ai["reasoning"])
            rec.update(stage="AI_NOGO",
                       skip_reason="AI=%s conf=%d: %s" % (
                           ai["decision"], ai["confidence"],
                           str(ai.get("reasoning", ""))[:80]))
            continue

        if ai["confidence"] < AI_CONFIDENCE_THRESHOLD * 100:
            log.info("AI confidence %.0f < %.0f -- skip", ai["confidence"], AI_CONFIDENCE_THRESHOLD * 100)
            rec.update(stage="LOW_CONFIDENCE",
                       skip_reason="AI conf=%d < threshold %d" % (
                           ai["confidence"], int(AI_CONFIDENCE_THRESHOLD * 100)))
            continue

        # RISK CALCULATION
        entry_fvg = setup.get("entry_fvg", {})
        if not entry_fvg.get("found"):
            rec.update(stage="NO_FVG", skip_reason="No valid FVG entry point")
            continue

        risk = calculate_position_size(
            compliance.starting_balance + compliance.eval_total_pnl,
            entry_fvg["entry_price"],
            entry_fvg["stop_loss"],
            tech.get("atr_m5", 10),
            confluence["total_score"],
            session_info,
            mffu_status,
            instrument=instr,
        )

        if risk["contracts"] < 1:
            rec.update(stage="NO_FVG", skip_reason="Risk calc returned 0 contracts")
            continue

        # DETERMINE DIRECTION
        sweep_type = setup["sweep"].get("type", "")
        direction  = "LONG" if sweep_type == "SWEEP_LOW" else "SHORT"

        # DEDUP: block re-entry of the same setup within the same session.
        # Fingerprint = (instrument, direction, entry price rounded to nearest point).
        # Prevents the scan loop from entering the same FVG multiple times in a row
        # when the setup remains valid across consecutive 10-second cycles.
        entry_price_int = int(entry_fvg.get("entry_price", 0))
        setup_fp = (instr, direction, entry_price_int)
        if taken_setups is not None and setup_fp in taken_setups:
            log.info("Dedup: %s %s @ %d already taken this session -- skip",
                     instr, direction, entry_price_int)
            rec.update(stage="DUPLICATE_SETUP",
                       skip_reason="Already entered %s %s @ %d this session" % (
                           instr, direction, entry_price_int))
            continue

        # EXECUTE
        signal = write_signal(
            direction=direction,
            contracts=risk["contracts"],
            entry_price=entry_fvg["entry_price"],
            stop_loss=entry_fvg["stop_loss"],
            tp1=risk["tp1_price"],
            tp2=risk["tp2_price"],
            tp3=risk["tp3_price"],
            paper_trading=paper_mode,
        )

        # Guard: abort if live order placement failed
        if signal.get("status") == "ERROR":
            err = signal.get("error", "Unknown execution error")
            log.error("Execution error for %s %s: %s", instr, direction, err)
            rec.update(stage="EXECUTION_ERROR", skip_reason=err)
            continue

        log.info(
            "Signal executed: %s x%d entry=%.2f sl=%.2f AI=%s conf=%d score=%d",
            direction, risk["contracts"],
            entry_fvg["entry_price"], entry_fvg["stop_loss"],
            ai["decision"], ai["confidence"], confluence["total_score"]
        )

        # Log trade open to DB so log_trade_close() can UPDATE it on exit
        from monitoring.logger import log_trade_open
        try:
            log_trade_open(DB_PATH, {
                "trade_id":        signal["signal_id"],
                "signal_id":       signal["signal_id"],
                "instrument":      instr,
                "direction":       direction,
                "quantity":        risk["contracts"],
                "entry_price":     signal.get("fill_price") or entry_fvg["entry_price"],
                "entry_time":      datetime.now(pytz.utc).astimezone(EASTERN).strftime(
                                       "%Y-%m-%d %H:%M:%S"),
                "stop_loss":       entry_fvg["stop_loss"],
                "tp1":             risk["tp1_price"],
                "tp2":             risk["tp2_price"],
                "tp3":             risk["tp3_price"],
                "confluence_score": confluence["total_score"],
                "grade":           confluence["grade"],
                "ai_decision":     ai["decision"],
                "ai_confidence":   ai["confidence"],
                "ai_reasoning":    str(ai.get("reasoning", ""))[:500],
                "session":         session_info.get("zone_name", "NY_OPEN"),
            })
        except Exception as _log_err:
            log.warning("log_trade_open failed: %s", str(_log_err))

        # Mark this setup fingerprint as taken so dedup blocks re-entry
        if taken_setups is not None:
            taken_setups.add(setup_fp)

        # Increment A+ counter
        if grade_counts is not None:
            grade_counts["aplus_taken"] = grade_counts.get("aplus_taken", 0) + 1

        # Register position in trade manager
        if trade_manager:
            pos = TradePosition(
                ticket=signal["signal_id"],
                signal_id=signal["signal_id"],
                direction=direction,
                entry_price=signal.get("fill_price") or entry_fvg["entry_price"],
                stop_loss=entry_fvg["stop_loss"],
                tp1=risk["tp1_price"],
                tp2=risk["tp2_price"],
                tp3=risk["tp3_price"],
                contracts=risk["contracts"],
                paper_trading=paper_mode,
                session=session_info.get("zone_name", "NY_OPEN"),
                instrument=instr,
            )
            trade_manager.add_position(pos)

        rec.update(
            stage="TRADE_TAKEN",
            skip_reason="",
            trade_taken=True,
            contracts=risk["contracts"],
            direction=direction,
            best_score=best_score,
            best_grade=best_grade,
        )
        return True, "[%s] TRADE %s: %s x%d entry=%.2f score=%d AI=%s" % (
            now_et, instr, direction, risk["contracts"],
            entry_fvg["entry_price"], confluence["total_score"], ai["decision"]), rec

    rec.update(best_score=best_score, best_grade=best_grade)
    if rec.get("stage") == "START":
        rec.update(stage="BELOW_THRESHOLD",
                   skip_reason="All setups below threshold -- best score %d grade %s" % (
                       best_score, best_grade))
    return False, "[%s] Setups found but none passed all filters" % now_et, rec


def paper_trading_loop():
    """Sprint 8 main paper trading loop -- full signal pipeline (MNQ + MES)."""
    from config import DB_PATH, MES_ENABLED
    from execution.mffu_compliance import MFFUCompliance
    from execution.trade_manager import TradeManager
    from data.nt8_reader import get_candles, get_candles_mes
    from monitoring import dashboard

    print("  PAPER TRADING MODE -- no real orders will be placed")
    print("  Instruments: MNQ%s" % (" + MES" if MES_ENABLED else ""))
    print("  Press Ctrl+C to stop")
    print("")

    compliance       = MFFUCompliance(db_path=DB_PATH)     # shared -- combined daily loss limit
    trade_mgr_mnq    = TradeManager(db_path=DB_PATH, paper_trading=True)
    trade_mgr_mes    = TradeManager(db_path=DB_PATH, paper_trading=True)
    scan_count       = 0

    # Per-session tracking -- reset daily at midnight
    taken_setups = set()   # dedup fingerprints: (instrument, direction, entry_price_int)
    grade_counts = {"aplus_taken": 0, "a_skipped": 0, "filtered": 0}
    _trade_date  = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")

    # Start dashboard in background thread
    stop_event = threading.Event()
    dash_thread = threading.Thread(
        target=dashboard.start,
        kwargs={"update_interval": 10, "stop_event": stop_event},
        daemon=True,
    )
    dash_thread.start()
    dashboard.set_bot_active(True)

    try:
        while True:
            scan_count += 1

            # Midnight reset: clear dedup set and grade counters on new calendar day
            _today = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")
            if _today != _trade_date:
                taken_setups.clear()
                grade_counts = {"aplus_taken": 0, "a_skipped": 0, "filtered": 0}
                _trade_date  = _today

            # Monitor open MNQ positions
            if trade_mgr_mnq.get_open_count() > 0:
                try:
                    df_m5 = get_candles("M5", 5)
                    price = float(df_m5.iloc[-1]["close"]) if not df_m5.empty else 0.0
                    if price > 0:
                        trade_mgr_mnq.monitor_all_positions(price, compliance)
                except Exception as e:
                    log.warning("MNQ position monitor error: %s", str(e))

            # Monitor open MES positions
            if MES_ENABLED and trade_mgr_mes.get_open_count() > 0:
                try:
                    df_mes = get_candles_mes("M5", 5)
                    price_mes = float(df_mes.iloc[-1]["close"]) if not df_mes.empty else 0.0
                    if price_mes > 0:
                        trade_mgr_mes.monitor_all_positions(price_mes, compliance)
                except Exception as e:
                    log.warning("MES position monitor error: %s", str(e))

            from monitoring.scan_log import append as _log_scan

            # MNQ scan
            try:
                taken, summary, rec = _run_scan_cycle(
                    compliance, trade_mgr_mnq, paper_mode=True,
                    scan_count=scan_count, instrument="MNQ",
                    taken_setups=taken_setups, grade_counts=grade_counts,
                )
                _log_scan(rec)
                if taken:
                    print("  %s" % summary)
                elif scan_count % 6 == 0:
                    print("  %s" % summary)
            except Exception as e:
                log.error("MNQ scan cycle error: %s", str(e))

            # MES scan
            if MES_ENABLED:
                try:
                    taken_mes, summary_mes, rec_mes = _run_scan_cycle(
                        compliance, trade_mgr_mes, paper_mode=True,
                        scan_count=scan_count, instrument="MES",
                        taken_setups=taken_setups, grade_counts=grade_counts,
                    )
                    _log_scan(rec_mes)
                    if taken_mes:
                        print("  %s" % summary_mes)
                except Exception as e:
                    log.error("MES scan cycle error: %s", str(e))

            # Push grade counts to dashboard every cycle
            dashboard.update_state(performance={
                "total_trades": grade_counts["aplus_taken"],
                "win_rate_pct": 0,
                "total_r":      0,
                "aplus_taken":  grade_counts["aplus_taken"],
                "a_skipped":    grade_counts["a_skipped"],
                "filtered":     grade_counts["filtered"],
            })

            time.sleep(10)

    except KeyboardInterrupt:
        print("")
        print("  Stopped by user.")
        stop_event.set()
        compliance.end_session()
        print("  Session ended. Goodbye.")
        print("")


def live_trading_loop():
    """Live trading mode -- only after PAPER_TRADING = False in config."""
    from config import PAPER_TRADING

    if PAPER_TRADING:
        print("")
        print("  ERROR: LIVE mode requested but PAPER_TRADING = True in config.py")
        print("  Change PAPER_TRADING = False only when ready for Sprint 9 MFFU evaluation.")
        print("")
        return

    print("")
    print("  LIVE TRADING MODE")
    print("  WARNING: This will place real orders on your MFFU account.")
    print("  Make sure NinjaTrader 8 is running and connected to Rithmic.")
    print("")
    confirm = input("  Type CONFIRM to proceed: ").strip()
    if confirm != "CONFIRM":
        print("  Cancelled.")
        return

    # Clean up stale signal files from any previous crashed session
    try:
        import os as _os
        from config import BASE_DIR as _BASE_DIR
        _sig_dir = _os.path.join(_BASE_DIR, "shared", "signals")
        for _stale in ("pending.txt", "filled.txt"):
            _stale_path = _os.path.join(_sig_dir, _stale)
            if _os.path.exists(_stale_path):
                _os.remove(_stale_path)
                log.info("Cleaned up stale signal file: %s", _stale)
    except Exception as _cleanup_err:
        log.warning("Signal file cleanup failed: %s", _cleanup_err)

    from config import DB_PATH, MES_ENABLED
    from execution.mffu_compliance import MFFUCompliance
    from execution.trade_manager import TradeManager
    from data.nt8_reader import get_candles, get_candles_mes, is_bridge_connected
    from monitoring import dashboard

    if not is_bridge_connected():
        print("  [ WARN ] NT8 bridge not streaming yet -- candles will load when market opens.")
        print("  Make sure NinjaKingBridge is running in NT8. Bot will proceed and wait.")
        print("")

    compliance    = MFFUCompliance(db_path=DB_PATH)      # shared -- combined daily loss limit
    trade_mgr_mnq = TradeManager(db_path=DB_PATH, paper_trading=False)
    trade_mgr_mes = TradeManager(db_path=DB_PATH, paper_trading=False)
    scan_count    = 0

    # Per-session tracking -- reset daily at midnight
    taken_setups = set()   # dedup fingerprints: (instrument, direction, entry_price_int)
    grade_counts = {"aplus_taken": 0, "a_skipped": 0, "filtered": 0}
    _trade_date  = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")

    stop_event = threading.Event()
    dash_thread = threading.Thread(
        target=dashboard.start,
        kwargs={"update_interval": 10, "stop_event": stop_event},
        daemon=True,
    )
    dash_thread.start()
    dashboard.set_bot_active(True)

    print("  Live trading loop running. Instruments: MNQ%s" % (" + MES" if MES_ENABLED else ""))
    print("  Ctrl+C to stop and end session.")
    print("")

    try:
        while True:
            scan_count += 1

            # Midnight reset: clear dedup set and grade counters on new calendar day
            _today = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")
            if _today != _trade_date:
                taken_setups.clear()
                grade_counts = {"aplus_taken": 0, "a_skipped": 0, "filtered": 0}
                _trade_date  = _today

            if trade_mgr_mnq.get_open_count() > 0:
                try:
                    df_m5 = get_candles("M5", 5)
                    price = float(df_m5.iloc[-1]["close"]) if not df_m5.empty else 0.0
                    if price > 0:
                        trade_mgr_mnq.monitor_all_positions(price, compliance)
                except Exception as e:
                    log.warning("MNQ position monitor error: %s", str(e))

            if MES_ENABLED and trade_mgr_mes.get_open_count() > 0:
                try:
                    df_mes = get_candles_mes("M5", 5)
                    price_mes = float(df_mes.iloc[-1]["close"]) if not df_mes.empty else 0.0
                    if price_mes > 0:
                        trade_mgr_mes.monitor_all_positions(price_mes, compliance)
                except Exception as e:
                    log.warning("MES position monitor error: %s", str(e))

            from monitoring.scan_log import append as _log_scan

            try:
                taken, summary, scan_record = _run_scan_cycle(
                    compliance, trade_mgr_mnq, paper_mode=False,
                    scan_count=scan_count, instrument="MNQ",
                    taken_setups=taken_setups, grade_counts=grade_counts,
                )
                _log_scan(scan_record)
                if taken:
                    print("  %s" % summary)
                elif scan_count % 6 == 0:
                    print("  %s" % summary)
            except Exception as e:
                log.error("MNQ scan cycle error: %s", str(e))

            if MES_ENABLED:
                try:
                    taken_mes, summary_mes, rec_mes = _run_scan_cycle(
                        compliance, trade_mgr_mes, paper_mode=False,
                        scan_count=scan_count, instrument="MES",
                        taken_setups=taken_setups, grade_counts=grade_counts,
                    )
                    _log_scan(rec_mes)
                    if taken_mes:
                        print("  %s" % summary_mes)
                except Exception as e:
                    log.error("MES scan cycle error: %s", str(e))

            # Push grade counts to dashboard every cycle
            dashboard.update_state(performance={
                "total_trades": grade_counts["aplus_taken"],
                "win_rate_pct": 0,
                "total_r":      0,
                "aplus_taken":  grade_counts["aplus_taken"],
                "a_skipped":    grade_counts["a_skipped"],
                "filtered":     grade_counts["filtered"],
            })

            time.sleep(10)

    except KeyboardInterrupt:
        print("")
        print("  Stopped by user.")
        stop_event.set()
        compliance.end_session()
        print("  Session ended. All positions should be closed manually if any open.")
        print("")


def main():
    print_banner()

    try:
        from config import PAPER_TRADING
        if PAPER_TRADING:
            print("  Mode: PAPER TRADING -- signals simulated, no real orders")
        else:
            print("  Mode: LIVE TRADING -- real orders will be placed on MFFU account")
    except Exception:
        pass
    print("")

    print_config_summary()
    print_session_status()

    checks_ok = startup_checks()

    print_compliance_status()

    print("  Select mode:")
    print("  ------------")
    print("  PAPER  -- Paper trading (safe, simulated orders)")
    print("  TRADE  -- Live trading (requires PAPER_TRADING=False)")
    print("  EXIT   -- Quit")
    print("")

    while True:
        try:
            choice = input("  > ").strip().upper()
        except (KeyboardInterrupt, EOFError):
            print("")
            print("  Exiting NinjaKing. Goodbye.")
            sys.exit(0)

        if choice == "PAPER":
            paper_trading_loop()
            break

        elif choice == "TRADE":
            live_trading_loop()
            break

        elif choice == "EXIT":
            print("")
            print("  NinjaKing exited. Goodbye.")
            print("")
            sys.exit(0)

        else:
            print("  Unknown command. Type PAPER, TRADE, or EXIT.")


if __name__ == "__main__":
    main()
