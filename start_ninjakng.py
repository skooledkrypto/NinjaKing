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
import time
import uuid
import copy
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


def actlog(msg):
    ts = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%H:%M:%S")
    print("[%s EDT] %s" % (ts, msg), flush=True)


def _check_strategy_heartbeat():
    """Return (ok, message). ok=False if any instrument heartbeat is missing or stale."""
    try:
        from config import BASE_DIR
        sig_dir = os.path.join(BASE_DIR, "shared", "signals")
        results = []
        all_ok = True
        for inst in ("MNQ", "MES"):
            hb_path = os.path.join(sig_dir, "strategy_heartbeat_%s.txt" % inst)
            if not os.path.exists(hb_path):
                results.append("%s: not found" % inst)
                all_ok = False
            else:
                age = time.time() - os.path.getmtime(hb_path)
                if age > 120:
                    results.append("%s: %.0fs old (>2 min)" % (inst, age))
                    all_ok = False
                else:
                    results.append("%s: ok (%.0fs ago)" % (inst, age))
        return all_ok, " | ".join(results)
    except Exception as e:
        return False, "heartbeat check error: %s" % str(e)


def startup_checks():
    ok = True

    # 1. Database
    try:
        from config import DB_PATH
        from monitoring.logger import init_db, verify_schema
        init_db(DB_PATH)
        schema_ok, missing = verify_schema(DB_PATH)
        if schema_ok:
            actlog("Database ready")
        else:
            actlog("Database schema missing tables: %s" % ", ".join(missing))
            ok = False
    except Exception as e:
        actlog("Database init failed: %s" % str(e))
        ok = False

    # 2. H4 / H1 historical data — auto-seed if thin
    try:
        import csv as _csv
        from config import BASE_DIR as _BASE_DIR

        def _count_bars(csv_path):
            if not os.path.exists(csv_path):
                return 0
            try:
                with open(csv_path, newline="") as _f:
                    return max(0, sum(1 for _ in _csv.reader(_f)) - 1)
            except Exception:
                return 0

        _h4_path = os.path.join(_BASE_DIR, "shared", "candles", "h4.csv")
        _h4_bars = _count_bars(_h4_path)
        if _h4_bars < 50:
            actlog("H4 thin data — %d bars (need 50) — seeding..." % _h4_bars)
            try:
                from data.seed_h4 import seed as _seed_h4
                _seed_h4()
                _h4_bars = _count_bars(_h4_path)
                actlog("H4 seeded — %d bars loaded" % _h4_bars)
            except Exception as _se:
                actlog("H4 seed failed: %s" % str(_se))
        else:
            actlog("H4 data OK — %d bars" % _h4_bars)

        _h1_path = os.path.join(_BASE_DIR, "shared", "candles", "h1.csv")
        _h1_bars = _count_bars(_h1_path)
        if _h1_bars < 100:
            actlog("H1 thin data — %d bars (need 100) — seeding..." % _h1_bars)
            try:
                from data.seed_h1 import seed as _seed_h1
                _seed_h1()
                _h1_bars = _count_bars(_h1_path)
                actlog("H1 seeded — %d bars loaded" % _h1_bars)
            except Exception as _se:
                actlog("H1 seed failed: %s" % str(_se))
        else:
            actlog("H1 data OK — %d bars" % _h1_bars)

    except Exception as e:
        actlog("H4/H1 seed check error: %s" % str(e))

    # 3. API key
    try:
        from config import ANTHROPIC_API_KEY
        if ANTHROPIC_API_KEY and ANTHROPIC_API_KEY != "your_anthropic_api_key_here":
            actlog("Anthropic API key loaded")
        else:
            actlog("WARN — Anthropic API key not set in .env")
    except Exception as e:
        actlog("Config error: %s" % str(e))
        ok = False

    # 3. Session filter
    try:
        from data.session_filter import get_session_info
        info = get_session_info()
        actlog("Session filter ready — current time %s ET" % info.get("time_et", "?"))
    except Exception as e:
        actlog("Session filter error: %s" % str(e))
        ok = False

    # 4. MFFU compliance
    try:
        from config import DB_PATH
        from execution.mffu_compliance import MFFUCompliance
        compliance = MFFUCompliance(db_path=DB_PATH)
        status     = compliance.get_status()
        actlog("TradeDay account loaded -- $%.2f" % status["balance"])
    except Exception as e:
        actlog("TradeDay compliance error: %s" % str(e))
        ok = False

    # 5. NT8 bridge
    try:
        from config import MES_ENABLED
        from data.nt8_reader import is_bridge_connected
        connected = is_bridge_connected()
        if connected:
            actlog("NT8 bridge connected — MNQ%s" % ("/MES" if MES_ENABLED else ""))
        else:
            actlog("NT8 bridge not connected — start NinjaKingBridge in NT8")
    except Exception as e:
        actlog("NT8 bridge check skipped: %s" % str(e))

    if not ok:
        actlog("WARN — some startup checks failed — run tests\\test_connections.py")

    return ok


# ------------------------------------------------------------------
# MAIN SCANNING LOOP
# ------------------------------------------------------------------

def _get_current_price(df_m5):
    if df_m5 is None or df_m5.empty:
        return 0.0
    return float(df_m5.iloc[-1]["close"])


def _classify_ai_rejection(reasoning):
    """Return 'timing' or 'structural' from AI rejection reasoning text."""
    r = reasoning.lower()
    if (("entry" in r and "missed" in r)
            or "price has already moved" in r
            or "price has not reached" in r
            or "above current price" in r
            or "below current price" in r
            or "wait" in r):
        return "timing"
    return "structural"


def _run_scan_cycle(compliance, trade_manager, paper_mode, scan_count, instrument="MNQ",
                    taken_setups=None, grade_counts=None, in_kill_zone_flag=False,
                    ai_nogo_setups=None, ai_timing_cooldowns=None, stale_fvg_cache=None):
    """
    One full scan cycle for a single instrument.
    Returns (signal_taken: bool, stage: str, scan_record: dict)
    Logs key events via actlog() as they happen.
    """
    from config import DB_PATH, AI_CONFIDENCE_THRESHOLD, MAX_OPEN_POSITIONS, MAX_STOP_POINTS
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
    from monitoring import scan_log

    rec   = scan_log.new_record()
    instr = instrument.upper()

    compliance.maybe_reset_daily()

    # PRE-FLIGHT: flat close
    if is_flat_close_time():
        rec.update(stage="FLAT_CLOSE", skip_reason="Past 4:30 PM ET -- no new trades")
        return False, "FLAT_CLOSE", rec

    # PRE-FLIGHT: kill zone
    session_info = is_in_kill_zone()
    rec["session"]   = session_info.get("zone_name", "INACTIVE")
    rec["kill_zone"] = session_info["in_zone"]

    if not session_info["in_zone"]:
        mins      = session_info.get("minutes_until_next", 0)
        next_zone = session_info.get("next_zone_name", "NY_OPEN")
        rec.update(stage="NO_KILL_ZONE",
                   skip_reason="Next %s in %d min" % (next_zone, mins))
        return False, "NO_KILL_ZONE", rec

    # PRE-FLIGHT: consecutive loss pause
    if trade_manager and trade_manager.is_paused():
        rec.update(stage="LOSS_PAUSE", skip_reason="Consecutive loss cooldown active")
        return False, "LOSS_PAUSE", rec

    # PRE-FLIGHT: max open positions per instrument
    if trade_manager and trade_manager.get_open_count() >= MAX_OPEN_POSITIONS:
        rec.update(stage="MAX_POSITIONS",
                   skip_reason="%s: %d positions already open" % (instr, MAX_OPEN_POSITIONS))
        return False, "MAX_POSITIONS", rec

    # PRE-FLIGHT: MFFU compliance
    can_trade, mffu_msg, size_mult = compliance.check_all()
    if not can_trade:
        rec.update(stage="MFFU_BLOCKED", skip_reason=mffu_msg)
        actlog("DAILY LOSS LIMIT — trading halted: %s" % mffu_msg)
        return False, "MFFU_BLOCKED", rec

    # PRE-FLIGHT: news blackout
    blackout, event_name, _ = is_news_blackout()
    if blackout:
        rec.update(stage="NEWS_BLACKOUT", skip_reason=event_name)
        return False, "NEWS_BLACKOUT", rec

    # ANALYSIS: fetch candles
    bridge_ok = is_bridge_connected(instrument=instr)
    df_m5 = get_candles("M5", 200, instrument=instr) if bridge_ok else None
    df_h1 = get_candles("H1", 100, instrument=instr) if bridge_ok else None
    df_h4 = get_candles("H4", 200, instrument=instr) if bridge_ok else None

    if df_m5 is None or df_m5.empty:
        rec.update(stage="NO_BRIDGE_DATA",
                   skip_reason="%s NT8 bridge not streaming or stale" % instr)
        actlog("%s — no M5 data, NT8 bridge not streaming" % instr)
        return False, "NO_BRIDGE_DATA", rec

    try:
        rec["price"] = float(df_m5.iloc[-1]["close"])
    except Exception:
        pass

    tech    = get_technical_context(df_h4, df_m5)
    h4_bias = calculate_h4_bias(df_h4, tech)
    h1_aln  = analyse_h1_structure(df_h1, h4_bias, tech)

    rec["h4_bias"]          = h4_bias.get("bias", "N/A")
    rec["h4_strength"]      = h4_bias.get("strength", 0)
    rec["h4_tradeable"]     = h4_bias.get("tradeable", False)
    rec["premium_discount"] = h4_bias.get("premium_discount", "N/A")
    rec["atr_m5"]           = tech.get("atr_m5", 0.0)
    rec["regime"]           = tech.get("market_regime", "N/A")

    _atr_now = float(tech.get("atr_m5", 0.0))

    mffu_status = compliance.get_status()

    if not h4_bias.get("tradeable"):
        reason = "H4 bias=%s strength=%d (need BULLISH/BEARISH >= 50)" % (
            h4_bias.get("bias"), h4_bias.get("strength", 0))
        rec.update(stage="H4_NEUTRAL", skip_reason=reason)
        return False, "H4_NEUTRAL", rec

    # SETUP DETECTION
    overnight = calculate_overnight_range(df_m5)
    setups    = scan_all_setups(df_m5, h4_bias, overnight, tech)

    rec["setup_count"]    = len(setups)
    rec["sweep_detected"] = any(s.get("sweep", {}).get("detected") for s in setups)

    if not setups:
        rec.update(stage="NO_SETUPS",
                   skip_reason="H4 tradeable but no M5 sweep+displacement found")
        return False, "NO_SETUPS", rec

    actlog("%s scan — sweep detected! scoring..." % instr)

    # SCORE + AI + EXECUTE each setup
    best_score = 0
    best_grade = "N/A"

    for setup in setups:
        _entry_fvg_snap = copy.deepcopy(setup.get("entry_fvg", {}))  # Fix 1c: snapshot before confluence/AI can mutate
        confluence = score_setup(h4_bias, h1_aln, setup, session_info, tech, mffu_status)

        score = confluence.get("total_score", 0)
        grade = confluence.get("grade", "N/A")
        if score > best_score:
            best_score = score
            best_grade = grade

        if grade_counts is not None:
            if grade in ("B", "C", "F"):
                grade_counts["filtered"] = grade_counts.get("filtered", 0) + 1
            elif grade == "A":
                grade_counts["a_skipped"] = grade_counts.get("a_skipped", 0) + 1

        if not confluence.get("proceed"):
            log.info("Setup scored %d (%s) -- skip", confluence["total_score"], confluence["grade"])
            rec.update(stage="BELOW_THRESHOLD",
                       skip_reason="Score %d grade %s -- below threshold" % (score, grade),
                       best_score=best_score, best_grade=best_grade)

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

        actlog("%s score: %d GRADE %s — sending to AI" % (instr, score, grade))

        # MFFU pre-trade check
        can_trade, mffu_msg, compliance_mult = compliance.check_all()
        if not can_trade:
            rec.update(stage="MFFU_BLOCKED", skip_reason=mffu_msg,
                       best_score=best_score, best_grade=best_grade)
            actlog("DAILY LOSS LIMIT — trading halted: %s" % mffu_msg)
            return False, "MFFU_BLOCKED", rec

        # AI decision
        # Fingerprint on swept_level (static) not entry_price (recalculated each tick)
        _ai_sweep = setup.get("sweep", {}).get("type", "")
        _ai_ep    = int(setup.get("sweep", {}).get("swept_level", 0))
        ai_fp     = (instr, _ai_sweep, _ai_ep)

        # Fix 3: bypass caches for elite setups -- score >=98 AND strong H4 bias
        _bypass_cache = (score >= 98 and h4_bias.get("strength", 0) >= 95)
        if _bypass_cache:
            log.info("CACHE_BYPASSED: score %d h4str %d -- fresh AI eval",
                     score, h4_bias.get("strength", 0))
            actlog("Cache bypass: score %d + H4 str %d" % (score, h4_bias.get("strength", 0)))

        if not _bypass_cache and ai_nogo_setups is not None and ai_fp in ai_nogo_setups:
            _expiry = ai_nogo_setups[ai_fp]
            if time.time() < _expiry:
                _mins_left = int((_expiry - time.time()) / 60) + 1
                log.info("CACHED_STRUCTURAL: %s %s @%d %dmin remaining -- skip",
                         instr, _ai_sweep, _ai_ep, _mins_left)
                actlog("AI structural rejection — %dmin remaining" % _mins_left)
                rec.update(stage="AI_NOGO_CACHED",
                           skip_reason="CACHED_STRUCTURAL: %s %s @%d %dmin remaining" % (
                               instr, _ai_sweep, _ai_ep, _mins_left))
                continue
            else:
                del ai_nogo_setups[ai_fp]

        if not _bypass_cache and ai_timing_cooldowns is not None and ai_fp in ai_timing_cooldowns:
            _elapsed   = time.time() - ai_timing_cooldowns[ai_fp]
            _remaining = 300.0 - _elapsed
            if _remaining > 0:
                _mins_left = int(_remaining / 60) + 1
                log.info("AI timing cooldown: %s %s @%d -- retry in %dm",
                         instr, _ai_sweep, _ai_ep, _mins_left)
                actlog("AI timing rejection — retry in %dm" % _mins_left)
                rec.update(stage="AI_TIMING_COOLDOWN",
                           skip_reason="Timing cooldown — retry in %dm" % _mins_left)
                continue
            else:
                del ai_timing_cooldowns[ai_fp]

        # FIX 4a: log every A+ setup that reaches the AI (audit trail for GO + NOGO)
        try:
            from monitoring.logger import log_signal
            _raw_bd_ai = confluence.get("breakdown", {})
            _breakdown_ai = {
                "h4_bias_pts":        (_raw_bd_ai.get("h4_bias_clear", 0) +
                                       _raw_bd_ai.get("h4_strength_above_70", 0) +
                                       _raw_bd_ai.get("h4_trade_aligns", 0) +
                                       _raw_bd_ai.get("h4_ema_aligned", 0) +
                                       _raw_bd_ai.get("h4_rsi_aligned", 0)),
                "h1_ob_pts":          _raw_bd_ai.get("h1_ob_present", 0),
                "h1_fvg_pts":         _raw_bd_ai.get("h1_fvg_present", 0),
                "h1_choch_pts":       _raw_bd_ai.get("h1_choch_detected", 0),
                "m5_sweep_pts":       (_raw_bd_ai.get("m5_sweep", 0) +
                                       _raw_bd_ai.get("m5_sweep_strong_bonus", 0) +
                                       _raw_bd_ai.get("m5_orb_bonus", 0)),
                "m5_displacement_pts": (_raw_bd_ai.get("m5_displacement_volume", 0) +
                                        _raw_bd_ai.get("m5_atr_validated", 0)),
                "m5_fvg_pts":         _raw_bd_ai.get("m5_entry_fvg", 0),
                "vwap_pts":           (_raw_bd_ai.get("vwap_near", 0) +
                                       _raw_bd_ai.get("vwap_extended", 0)),
                "total":              score,
            }
            _sweep_type_ai = setup.get("sweep", {}).get("type", "")
            log_signal(DB_PATH, {
                "signal_id":        "NK_AI_%s" % uuid.uuid4().hex[:12].upper(),
                "timestamp":        datetime.now(pytz.utc).astimezone(EASTERN).strftime(
                                        "%Y-%m-%d %H:%M:%S"),
                "instrument":       instr,
                "direction":        ("LONG" if _sweep_type_ai == "SWEEP_LOW"
                                    else "SHORT" if _sweep_type_ai == "SWEEP_HIGH"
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
                "ai_decision":      "PENDING",
                "ai_confidence":    None,
                "ai_reasoning":     None,
                "trade_taken":      0,
                "skip_reason":      "AI_PENDING",
                "breakdown":        json.dumps(_breakdown_ai),
            })
        except Exception as _ai_log_err:
            log.warning("log_signal (aplus) failed: %s", str(_ai_log_err))

        _diag_ep  = float(_entry_fvg_snap.get("entry_price", 0))
        _diag_sl  = float(_entry_fvg_snap.get("stop_loss",   0))
        actlog("SETUP | %s %s | sweep=%s | H4=%s str=%d | entry=%.2f stop=%.2f dist=%.1fpts | score=%d" % (
            instr,
            "LONG" if _ai_sweep == "SWEEP_LOW" else "SHORT",
            _ai_sweep,
            h4_bias.get("bias", "N/A"),
            h4_bias.get("strength", 0),
            _diag_ep, _diag_sl, abs(_diag_ep - _diag_sl),
            score,
        ))

        signal_package = {
            "h4_bias":      h4_bias,
            "h1_analysis":  h1_aln,
            "m5_setup":     setup,
            "tech_context": tech,
            "mffu_status":  mffu_status,
            "confluence":   confluence,
            "session":      session_info,
        }

        # Pre-AI stale FVG check — directional: block if missed run OR breakdown
        _preflight_entry = float(_entry_fvg_snap.get("entry_price", 0))
        _preflight_price = float(df_m5.iloc[-1]["close"])
        if _preflight_entry > 0:
            _is_long  = (_ai_sweep == "SWEEP_LOW")
            _gap      = _preflight_price - _preflight_entry  # signed
            _is_stale = (
                (_is_long  and (_gap >  25.0 or _gap < -10.0)) or
                (not _is_long and (_gap < -25.0 or _gap >  10.0))
            )
            if _is_stale:
                # Cache: suppress repeated log spam for the same fingerprint for 5 min
                _stale_cached = (
                    stale_fvg_cache is not None
                    and ai_fp in stale_fvg_cache
                    and time.time() < stale_fvg_cache[ai_fp]
                )
                if not _stale_cached:
                    _reason = ("missed_run" if (
                        (_is_long and _gap > 25.0) or (not _is_long and _gap < -25.0)
                    ) else "breakdown")
                    log.info(
                        "STALE_FVG: price %.2f gap %+.1fpts from entry %.2f (%s) -- skip AI",
                        _preflight_price, _gap, _preflight_entry, _reason,
                    )
                    actlog("STALE_FVG (%s): price %.2f gap %+.1fpts from FVG %.2f — skip" % (
                        _reason, _preflight_price, _gap, _preflight_entry))
                    if stale_fvg_cache is not None:
                        stale_fvg_cache[ai_fp] = time.time() + 300.0  # 5-min TTL
                rec.update(
                    stage="STALE_FVG",
                    skip_reason="Price %.2f gap %+.1fpts from FVG %.2f" % (
                        _preflight_price, _gap, _preflight_entry),
                )
                continue

        ai = get_ai_decision(signal_package)

        rec["ai_called"]     = True
        rec["ai_decision"]   = ai.get("decision", "N/A")
        rec["ai_confidence"] = ai.get("confidence", 0)
        rec["best_score"]    = best_score
        rec["best_grade"]    = best_grade

        actlog("AI decision: %s confidence=%d%%" % (ai["decision"], ai.get("confidence", 0)))

        if ai["decision"] != "GO":
            _reasoning     = str(ai.get("reasoning", ""))
            _reject_type   = _classify_ai_rejection(_reasoning)
            log.info("AI: %s confidence=%d (%s) -- %s",
                     ai["decision"], ai["confidence"], _reject_type, _reasoning)
            if _reject_type == "timing":
                if ai_timing_cooldowns is not None:
                    ai_timing_cooldowns[ai_fp] = time.time()
                    log.info("AI timing rejection cached: %s %s @%d -- retry in 5m",
                             instr, _ai_sweep, _ai_ep)
                actlog("AI timing rejection — retry in 5m")
                rec.update(stage="AI_NOGO",
                           skip_reason="AI=%s conf=%d (timing — retry): %s" % (
                               ai["decision"], ai["confidence"], _reasoning[:80]))
            else:
                if ai_nogo_setups is not None:
                    ai_nogo_setups[ai_fp] = time.time() + 1800  # 30-min TTL
                    log.info("AI structural rejection cached: %s %s @%d blocked 30min",
                             instr, _ai_sweep, _ai_ep)
                actlog("AI structural rejection — blocked 30min")
                rec.update(stage="AI_NOGO",
                           skip_reason="AI=%s conf=%d (structural — 30min block): %s" % (
                               ai["decision"], ai["confidence"], _reasoning[:80]))
            continue

        if ai["confidence"] < AI_CONFIDENCE_THRESHOLD * 100:
            log.info("AI confidence %.0f < %.0f -- skip", ai["confidence"], AI_CONFIDENCE_THRESHOLD * 100)
            rec.update(stage="LOW_CONFIDENCE",
                       skip_reason="AI conf=%d < threshold %d" % (
                           ai["confidence"], int(AI_CONFIDENCE_THRESHOLD * 100)))
            continue

        # RISK CALCULATION — use pre-mutation snapshot (Fix 1c)
        entry_fvg = _entry_fvg_snap
        if not entry_fvg.get("found"):
            rec.update(stage="NO_FVG", skip_reason="No valid FVG entry point")
            continue

        # Fix 1a: direction from sweep before any risk calc — never infer from stop position
        sweep_type = setup["sweep"].get("type", "")
        direction  = "LONG" if sweep_type == "SWEEP_LOW" else "SHORT"

        # reject if market has moved too far from FVG entry zone: 20pt min, scales with ATR
        _live_price = float(df_m5.iloc[-1]["close"])
        _fvg_entry  = float(entry_fvg.get("entry_price", 0))
        _entry_gap  = abs(_live_price - _fvg_entry)
        _max_gap    = max(20.0, _atr_now * 0.75)
        if _entry_gap > _max_gap:
            log.info(
                "Entry gap too wide: live=%.2f fvg=%.2f gap=%.1f pts (max %.1f) -- skip",
                _live_price, _fvg_entry, _entry_gap, _max_gap,
            )
            actlog("ENTRY REJECTED: %.1f pts from FVG (>%.0fpt limit)" % (_entry_gap, _max_gap))
            rec.update(stage="ENTRY_GAP_TOO_WIDE",
                       skip_reason="live %.2f is %.1f pts from FVG %.2f (max %.1fpt)" % (
                           _live_price, _entry_gap, _fvg_entry, _max_gap))
            continue

        risk = calculate_position_size(
            compliance.starting_balance + compliance.eval_total_pnl,
            entry_fvg["entry_price"],
            entry_fvg["stop_loss"],
            tech.get("atr_m5", 10),
            confluence["total_score"],
            direction,
            session_info,
            mffu_status,
            instrument=instr,
        )

        if risk["contracts"] < 1:
            _stop_dist_check = abs(
                float(entry_fvg.get("entry_price", 0)) - float(entry_fvg.get("stop_loss", 0))
            )
            _cap_check = (
                min(float(MAX_STOP_POINTS), max(20.0, _atr_now * 0.6))
                if _atr_now > 0 else float(MAX_STOP_POINTS)
            )
            if _stop_dist_check > _cap_check:
                actlog("STOP_TOO_WIDE: %.1fpts > cap %.1fpts (ATR=%.1f) — rejected" % (
                    _stop_dist_check, _cap_check, _atr_now))
                rec.update(
                    stage="STOP_TOO_WIDE",
                    skip_reason="Stop %.1fpts > dynamic_cap %.1fpts (ATR=%.1f)" % (
                        _stop_dist_check, _cap_check, _atr_now),
                )
            else:
                rec.update(stage="NO_FVG", skip_reason="Risk calc returned 0 contracts")
            continue

        # DEDUP — 4-tuple with rounded prices prevents tick-move bypass (Fix 3 Python side)
        _ep_rounded = round(float(entry_fvg.get("entry_price", 0)), 1)
        _sl_rounded = round(float(entry_fvg.get("stop_loss",   0)), 1)
        setup_fp = (instr, direction, _ep_rounded, _sl_rounded)
        if taken_setups is not None and setup_fp in taken_setups:
            log.info("Dedup: %s %s @ %.1f already taken this session -- skip",
                     instr, direction, _ep_rounded)
            rec.update(stage="DUPLICATE_SETUP",
                       skip_reason="Already entered %s %s @ %.1f this session" % (
                           instr, direction, _ep_rounded))
            continue

        actlog("Position sized: %dx %s %s @ %.0f" % (
            risk["contracts"], instr, direction, entry_fvg["entry_price"]))
        actlog("Stop: %.2f (%.1fpts from entry)  TP1: %.2f  TP2: %.2f  TP3: %.2f" % (
            entry_fvg["stop_loss"],
            abs(entry_fvg["entry_price"] - entry_fvg["stop_loss"]),
            risk["tp1_price"], risk["tp2_price"], risk["tp3_price"]))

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
            atr_m5=tech.get("atr_m5", 0),
        )

        if signal.get("status") == "ERROR":
            err = signal.get("error", "Unknown execution error")
            log.error("Execution error for %s %s: %s", instr, direction, err)
            rec.update(stage="EXECUTION_ERROR", skip_reason=err)
            actlog("Execution error — %s %s: %s" % (instr, direction, err))
            continue

        actlog("Signal sent to NT8 — waiting for fill")

        fill_price = signal.get("fill_price") or entry_fvg["entry_price"]
        actlog("TRADE FILLED — %dx %s %s @ %.0f" % (
            risk["contracts"], instr, direction, fill_price))
        actlog("SL: %.0f  TP1: %.0f  TP2: %.0f" % (
            entry_fvg["stop_loss"], risk["tp1_price"], risk["tp2_price"]))

        log.info(
            "Signal executed: %s x%d entry=%.2f sl=%.2f AI=%s conf=%d score=%d",
            direction, risk["contracts"],
            entry_fvg["entry_price"], entry_fvg["stop_loss"],
            ai["decision"], ai["confidence"], confluence["total_score"]
        )

        from monitoring.logger import log_trade_open
        try:
            log_trade_open(DB_PATH, {
                "trade_id":        signal["signal_id"],
                "signal_id":       signal["signal_id"],
                "instrument":      instr,
                "direction":       direction,
                "quantity":        risk["contracts"],
                "entry_price":     fill_price,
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
                "pattern_type":    setup.get("sweep", {}).get("type", None),
                "vwap_distance":   tech.get("vwap_distance", None),
                "market_regime":   tech.get("market_regime", None),
                "paper_trade":     1 if paper_mode else 0,
            })
        except Exception as _log_err:
            log.error("log_trade_open FAILED — trade not recorded in DB: %s", str(_log_err))
            actlog("DB ERROR: trade not logged — %s" % str(_log_err))

        try:
            from monitoring.trade_journal import log_trade as _journal_log
            _now_et = datetime.now(pytz.utc).astimezone(EASTERN)
            _journal_log({
                "date":          _now_et.strftime("%Y-%m-%d"),
                "time":          _now_et.strftime("%H:%M"),
                "instrument":    instr,
                "direction":     direction,
                "contracts":     risk["contracts"],
                "entry_price":   "%.2f" % fill_price,
                "exit_price":    "",
                "stop_loss":     "%.2f" % entry_fvg["stop_loss"],
                "tp1":           "%.2f" % risk["tp1_price"],
                "tp2":           "%.2f" % risk["tp2_price"],
                "tp3":           "%.2f" % risk["tp3_price"],
                "pnl_dollars":   "",
                "pnl_r":         "",
                "result":        "",
                "score":         confluence["total_score"],
                "ai_confidence": ai["confidence"],
                "ai_reasoning":  str(ai.get("reasoning", ""))[:200],
                "session":       session_info.get("zone_name", ""),
                "pattern_type":  setup.get("sweep", {}).get("type", ""),
                "sweep_level":   "%.2f" % setup.get("sweep", {}).get("swept_level", 0) if setup.get("sweep", {}).get("swept_level") else "",
                "vwap_distance": "%.1f" % tech.get("vwap_distance", 0) if tech.get("vwap_distance") is not None else "",
                "h4_bias":       h4_bias.get("bias", ""),
                "h1_obs":        h1_aln.get("ob_count", ""),
                "exit_reason":   "",
                "notes":         "",
            })
        except Exception as _jlog_err:
            log.warning("trade_journal log failed: %s", str(_jlog_err))

        if taken_setups is not None:
            taken_setups.add(setup_fp)

        if grade_counts is not None:
            grade_counts["aplus_taken"] = grade_counts.get("aplus_taken", 0) + 1

        if trade_manager:
            pos = TradePosition(
                ticket=signal["signal_id"],
                signal_id=signal["signal_id"],
                direction=direction,
                entry_price=fill_price,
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
        return True, "TRADE_TAKEN", rec

    rec.update(best_score=best_score, best_grade=best_grade)
    if rec.get("stage") == "START":
        rec.update(stage="BELOW_THRESHOLD",
                   skip_reason="All setups below threshold -- best score %d grade %s" % (
                       best_score, best_grade))
    return False, "BELOW_THRESHOLD", rec


def _log_closed_trades(closed_trades):
    """Log TP/SL hits from monitor_all_positions return value."""
    for t in closed_trades:
        reason  = t.get("exit_reason", "")
        dollars = t.get("pnl_dollars", 0)
        r_val   = t.get("pnl_r", 0)
        qty     = t.get("contracts", 0)
        instr   = t.get("instrument", "MNQ") if "instrument" in t else "MNQ"
        price   = t.get("exit_price", 0)

        if reason in ("TP1", "TP2", "TP3"):
            actlog("%s HIT — closed %d contracts @ %.0f  Profit locked: %+.0f (%+.1fR)" % (
                reason, qty, price, dollars, r_val))
        elif reason == "STOP_LOSS":
            actlog("SL HIT — closed %d contracts @ %.0f  Loss: %+.0f (%+.1fR)" % (
                qty, price, dollars, r_val))
        elif reason == "BREAKEVEN":
            actlog("Breakeven exit — closed %d contracts @ %.0f  P&L: %+.0f" % (
                qty, price, dollars))
        elif reason == "FLAT_CLOSE":
            actlog("Flat close 4:30 PM — closed %d contracts @ %.0f  P&L: %+.0f" % (
                qty, price, dollars))


def _trading_loop(paper_mode):
    """Shared scan loop for both paper and live modes."""
    from config import DB_PATH, MES_ENABLED
    from execution.mffu_compliance import MFFUCompliance
    from execution.trade_manager import TradeManager
    from data.nt8_reader import get_candles, get_candles_mes
    from data.session_filter import is_in_kill_zone
    from data.news_filter import is_news_blackout
    from monitoring.scan_log import append as _log_scan

    mode_label = "PAPER TRADING" if paper_mode else "LIVE TRADING"
    actlog("Bot started — %s mode" % mode_label)

    compliance    = MFFUCompliance(db_path=DB_PATH)
    trade_mgr_mnq = TradeManager(db_path=DB_PATH, paper_trading=paper_mode)
    trade_mgr_mes = TradeManager(db_path=DB_PATH, paper_trading=paper_mode)
    scan_count    = 0

    taken_setups        = set()
    ai_nogo_setups      = {}      # structural rejections -- fp -> expiry_epoch (30-min TTL)
    ai_timing_cooldowns = {}      # timing rejections -- fingerprint -> start_epoch, 5-min block
    stale_fvg_cache     = {}      # stale FVG fingerprints -- fp -> expiry_epoch (5-min TTL)
    grade_counts        = {"aplus_taken": 0, "a_skipped": 0, "filtered": 0}
    _trade_date  = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")

    # State tracking for kill zone transitions and log throttle
    _was_in_kill_zone  = False
    _last_wait_log     = 0.0     # epoch seconds of last standby log
    _WAIT_LOG_INTERVAL = 300     # 5 minutes between outside-kill-zone standby logs
    _was_news_blackout = False

    # Startup status block
    try:
        from data.nt8_reader import is_bridge_connected, is_mes_bridge_connected
        cstatus  = compliance.get_status()
        mnq_conn = is_bridge_connected()
        mes_conn = is_mes_bridge_connected() if MES_ENABLED else False
        bridge_parts = ["MNQ %s" % ("connected" if mnq_conn else "NOT connected")]
        if MES_ENABLED:
            bridge_parts.append("MES %s" % ("connected" if mes_conn else "NOT connected"))
        kz_now   = is_in_kill_zone()

        actlog("Mode: %s" % ("PAPER TRADING" if paper_mode else "LIVE TRADING"))
        actlog("Balance: $%.2f" % cstatus["balance"])
        actlog("Bridge: %s" % " — ".join(bridge_parts))
        if kz_now["in_zone"]:
            actlog("Session: %s ACTIVE" % kz_now.get("zone_name", ""))
        else:
            actlog("Session: INACTIVE")
            _mins = kz_now.get("minutes_until_next", 0)
            _nz   = kz_now.get("next_zone_name", "NY OPEN").replace("_", " ")
            actlog("Next kill zone: %s in %d min" % (_nz, _mins))
            actlog("Waiting...")
    except Exception as _st_err:
        log.warning("Startup status error: %s", _st_err)

    actlog("Ctrl+C to stop")

    try:
        while True:
            scan_count += 1

            # Midnight reset
            _today = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")
            if _today != _trade_date:
                taken_setups.clear()
                ai_nogo_setups.clear()
                ai_timing_cooldowns.clear()
                grade_counts = {"aplus_taken": 0, "a_skipped": 0, "filtered": 0}
                _trade_date  = _today
                actlog("New trading day — daily P&L reset")

            # Check session state before scan
            session_info = is_in_kill_zone()
            now_in_kz    = session_info["in_zone"]
            zone_name    = session_info.get("zone_name", "")

            # Kill zone start
            if now_in_kz and not _was_in_kill_zone:
                actlog("═══ %s — BOT ACTIVE ═══" % zone_name.replace("_", " "))
                _was_in_kill_zone = True

            # Kill zone end
            if not now_in_kz and _was_in_kill_zone:
                actlog("Kill zone ended — outside session")
                _was_in_kill_zone = False

            # News blackout edge detection
            blackout, event_name, _ = is_news_blackout()
            if blackout and not _was_news_blackout:
                actlog("News blackout start — %s" % event_name)
                _was_news_blackout = True
            elif not blackout and _was_news_blackout:
                actlog("News blackout ended — resuming scans")
                _was_news_blackout = False

            # Monitor MNQ open positions
            if trade_mgr_mnq.get_open_count() > 0:
                try:
                    df_m5 = get_candles("M5", 5)
                    price = float(df_m5.iloc[-1]["close"]) if not df_m5.empty else 0.0
                    if price > 0:
                        closed = trade_mgr_mnq.monitor_all_positions(price, compliance)
                        _log_closed_trades(closed)
                        if now_in_kz and not closed:
                            pos_list = list(trade_mgr_mnq.positions.values())
                            if pos_list:
                                pos   = pos_list[0]
                                pnl_d = pos.current_pnl_dollars(price)
                                pnl_r = pos.current_profit_r(price)
                                actlog("Position update — unrealized %+.0f  %+.1fR" % (pnl_d, pnl_r))
                except Exception as e:
                    log.warning("MNQ position monitor error: %s", str(e))

            # Monitor MES open positions
            if MES_ENABLED and trade_mgr_mes.get_open_count() > 0:
                try:
                    df_mes = get_candles_mes("M5", 5)
                    price_mes = float(df_mes.iloc[-1]["close"]) if not df_mes.empty else 0.0
                    if price_mes > 0:
                        closed_mes = trade_mgr_mes.monitor_all_positions(price_mes, compliance)
                        _log_closed_trades(closed_mes)
                except Exception as e:
                    log.warning("MES position monitor error: %s", str(e))

            # Per-cycle kill zone status lines (one per instrument, every 10s)
            zone_display = zone_name.replace("_", " ")
            if now_in_kz:
                actlog("%s — MNQ scanning..." % zone_display)

            # MNQ scan
            try:
                taken, stage, rec = _run_scan_cycle(
                    compliance, trade_mgr_mnq, paper_mode=paper_mode,
                    scan_count=scan_count, instrument="MNQ",
                    taken_setups=taken_setups, grade_counts=grade_counts,
                    in_kill_zone_flag=now_in_kz,
                    ai_nogo_setups=ai_nogo_setups,
                    ai_timing_cooldowns=ai_timing_cooldowns,
                    stale_fvg_cache=stale_fvg_cache,
                )
                _log_scan(rec)
            except Exception as e:
                log.error("MNQ scan cycle error: %s", str(e))
                stage = "ERROR"

            # MES scan
            if MES_ENABLED:
                if now_in_kz:
                    actlog("%s — MES scanning..." % zone_display)
                try:
                    taken_mes, stage_mes, rec_mes = _run_scan_cycle(
                        compliance, trade_mgr_mes, paper_mode=paper_mode,
                        scan_count=scan_count, instrument="MES",
                        taken_setups=taken_setups, grade_counts=grade_counts,
                        in_kill_zone_flag=now_in_kz,
                        ai_nogo_setups=ai_nogo_setups,
                        ai_timing_cooldowns=ai_timing_cooldowns,
                        stale_fvg_cache=stale_fvg_cache,
                    )
                    _log_scan(rec_mes)
                except Exception as e:
                    log.error("MES scan cycle error: %s", str(e))

            # Outside kill zone: standby line every 5 minutes
            if not now_in_kz:
                now_epoch = time.time()
                if now_epoch - _last_wait_log >= _WAIT_LOG_INTERVAL:
                    mins      = session_info.get("minutes_until_next", 0)
                    next_zone = session_info.get("next_zone_name", "NY OPEN")
                    actlog("Standby — next %s in %d min" % (
                        next_zone.replace("_", " "), mins))
                    _last_wait_log = now_epoch

            time.sleep(10)

    except KeyboardInterrupt:
        actlog("Stopped by user")
        compliance.end_session()
        actlog("Session ended — goodbye")


def paper_trading_loop():
    _trading_loop(paper_mode=True)


def live_trading_loop():
    from config import PAPER_TRADING

    if PAPER_TRADING:
        actlog("ERROR — LIVE mode requested but PAPER_TRADING = True in config.py")
        actlog("Set PAPER_TRADING = False when ready for TradeDay evaluation")
        return

    actlog("LIVE TRADING MODE -- real orders will be placed on TradeDay account")
    actlog("Make sure NinjaTrader 8 is running and connected to Rithmic")

    hb_ok, hb_msg = _check_strategy_heartbeat()
    if not hb_ok:
        print("")
        print("  " + "=" * 60)
        print("  WARNING: NT8 Strategy heartbeat not detected!")
        print("  " + "=" * 60)
        print("  %s" % hb_msg)
        print("")
        print("  Make sure NinjaKingStrategy is ENABLED on both")
        print("  MNQ and MES charts in NinjaTrader 8.")
        print("")
        print("  Steps to fix:")
        print("    1. Open NinjaTrader 8")
        print("    2. Right-click the MNQ M5 chart")
        print("    3. Strategies > NinjaKingStrategy > Enable")
        print("    4. Repeat for MES M5 chart if using MES")
        print("    5. Wait 30 seconds for heartbeat to appear")
        print("  " + "=" * 60)
        print("")
        try:
            input("  Press Enter to continue anyway, or Ctrl+C to fix NT8 first: ")
        except (KeyboardInterrupt, EOFError):
            actlog("Cancelled — fix NT8 strategy and restart")
            return
    else:
        actlog("NT8 Strategy heartbeat OK — %s" % hb_msg)

    confirm = input("  Type CONFIRM to proceed: ").strip()
    if confirm != "CONFIRM":
        actlog("Cancelled")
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

    from data.nt8_reader import is_bridge_connected
    if not is_bridge_connected():
        actlog("WARN — NT8 bridge not streaming yet — bot will wait for market open")

    _trading_loop(paper_mode=False)


def main():
    startup_checks()

    try:
        from config import PAPER_TRADING
        mode_str = "PAPER TRADING" if PAPER_TRADING else "LIVE TRADING"
        actlog("Mode: %s" % mode_str)
    except Exception:
        pass

    print("")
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
            actlog("Exiting NinjaKing — goodbye")
            sys.exit(0)

        if choice == "PAPER":
            paper_trading_loop()
            break

        elif choice == "TRADE":
            live_trading_loop()
            break

        elif choice == "EXIT":
            actlog("NinjaKing exited — goodbye")
            sys.exit(0)

        else:
            print("  Unknown command. Type PAPER, TRADE, or EXIT.")


if __name__ == "__main__":
    main()
