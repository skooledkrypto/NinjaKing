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
import logging
import threading
import time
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


def _run_scan_cycle(compliance, trade_manager, paper_mode, scan_count):
    """
    One full scan cycle -- called every 10 seconds from the main loop.
    Returns (signal_taken: bool, scan_summary: str, scan_record: dict)
    scan_record is written to logs/scan_log.csv by the caller.
    """
    from config import DB_PATH, AI_CONFIDENCE_THRESHOLD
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

    # PRE-FLIGHT: max open positions
    if trade_manager and trade_manager.get_open_count() >= 3:
        rec.update(stage="MAX_POSITIONS", skip_reason="3 positions already open")
        return False, "[%s] Max 3 open positions reached" % now_et, rec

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

    # ANALYSIS: fetch candles
    bridge_ok = is_bridge_connected()
    df_m5 = get_candles("M5", 200) if bridge_ok else None
    df_h1 = get_candles("H1", 100) if bridge_ok else None
    df_h4 = get_candles("H4", 200) if bridge_ok else None

    if df_m5 is None or df_m5.empty:
        rec.update(stage="NO_BRIDGE_DATA", skip_reason="NT8 bridge not streaming or stale")
        return False, "[%s] No M5 data -- NT8 bridge not streaming" % now_et, rec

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
        )

        if risk["contracts"] < 1:
            rec.update(stage="NO_FVG", skip_reason="Risk calc returned 0 contracts")
            continue

        # DETERMINE DIRECTION
        sweep_type = setup["sweep"].get("type", "")
        direction  = "LONG" if sweep_type == "SWEEP_LOW" else "SHORT"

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

        log.info(
            "Signal executed: %s x%d entry=%.2f sl=%.2f AI=%s conf=%d score=%d",
            direction, risk["contracts"],
            entry_fvg["entry_price"], entry_fvg["stop_loss"],
            ai["decision"], ai["confidence"], confluence["total_score"]
        )

        # Register position in trade manager
        if trade_manager:
            pos = TradePosition(
                ticket=signal["signal_id"],
                signal_id=signal["signal_id"],
                direction=direction,
                entry_price=signal["fill_price"] or entry_fvg["entry_price"],
                stop_loss=entry_fvg["stop_loss"],
                tp1=risk["tp1_price"],
                tp2=risk["tp2_price"],
                tp3=risk["tp3_price"],
                contracts=risk["contracts"],
                paper_trading=paper_mode,
                session=session_info.get("zone_name", "NY_OPEN"),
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
        return True, "[%s] TRADE: %s x%d entry=%.2f score=%d AI=%s" % (
            now_et, direction, risk["contracts"],
            entry_fvg["entry_price"], confluence["total_score"], ai["decision"]), rec

    rec.update(best_score=best_score, best_grade=best_grade)
    if rec.get("stage") == "START":
        rec.update(stage="BELOW_THRESHOLD",
                   skip_reason="All setups below threshold -- best score %d grade %s" % (
                       best_score, best_grade))
    return False, "[%s] Setups found but none passed all filters" % now_et, rec


def paper_trading_loop():
    """Sprint 8 main paper trading loop -- full signal pipeline."""
    from config import DB_PATH
    from execution.mffu_compliance import MFFUCompliance
    from execution.trade_manager import TradeManager
    from data.nt8_reader import get_candles
    from monitoring import dashboard

    print("  PAPER TRADING MODE -- no real orders will be placed")
    print("  Press Ctrl+C to stop")
    print("")

    compliance    = MFFUCompliance(db_path=DB_PATH)
    trade_manager = TradeManager(db_path=DB_PATH, paper_trading=True)
    scan_count    = 0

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

            # Monitor open positions every cycle
            if trade_manager.get_open_count() > 0:
                try:
                    df_m5 = get_candles("M5", 5)
                    price = float(df_m5.iloc[-1]["close"]) if not df_m5.empty else 0.0
                    if price > 0:
                        trade_manager.monitor_all_positions(price, compliance)
                except Exception as e:
                    log.warning("Position monitor error: %s", str(e))

            # Run full signal scan
            try:
                taken, summary, scan_record = _run_scan_cycle(
                    compliance, trade_manager, paper_mode=True, scan_count=scan_count
                )
                from monitoring.scan_log import append as _log_scan
                _log_scan(scan_record)
                if taken:
                    print("  %s" % summary)
                elif scan_count % 6 == 0:  # Print status every ~60 seconds
                    print("  %s" % summary)
            except Exception as e:
                log.error("Scan cycle error: %s", str(e))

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

    from config import DB_PATH
    from execution.mffu_compliance import MFFUCompliance
    from execution.trade_manager import TradeManager
    from data.nt8_reader import get_candles, is_bridge_connected
    from monitoring import dashboard

    if not is_bridge_connected():
        print("  [ WARN ] NT8 bridge not streaming yet -- candles will load when market opens.")
        print("  Make sure NinjaKingBridge is running in NT8. Bot will proceed and wait.")
        print("")

    compliance    = MFFUCompliance(db_path=DB_PATH)
    trade_manager = TradeManager(db_path=DB_PATH, paper_trading=False)
    scan_count    = 0

    stop_event = threading.Event()
    dash_thread = threading.Thread(
        target=dashboard.start,
        kwargs={"update_interval": 10, "stop_event": stop_event},
        daemon=True,
    )
    dash_thread.start()
    dashboard.set_bot_active(True)

    print("  Live trading loop running. Ctrl+C to stop and end session.")
    print("")

    try:
        while True:
            scan_count += 1

            if trade_manager.get_open_count() > 0:
                try:
                    df_m5 = get_candles("M5", 5)
                    price = float(df_m5.iloc[-1]["close"]) if not df_m5.empty else 0.0
                    if price > 0:
                        trade_manager.monitor_all_positions(price, compliance)
                except Exception as e:
                    log.warning("Position monitor error: %s", str(e))

            try:
                taken, summary, scan_record = _run_scan_cycle(
                    compliance, trade_manager, paper_mode=False, scan_count=scan_count
                )
                from monitoring.scan_log import append as _log_scan
                _log_scan(scan_record)
                if taken:
                    print("  %s" % summary)
                elif scan_count % 6 == 0:
                    print("  %s" % summary)
            except Exception as e:
                log.error("Scan cycle error: %s", str(e))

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
