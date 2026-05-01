"""
NinjaKing Live Pipeline Test
Shows what the full signal detection pipeline would produce right now.
Requires NT8 bridge to be writing candles (or shows placeholders).
Run: python tests/test_scanner.py
"""

import sys
import os
from datetime import datetime

import pytz

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

EASTERN = pytz.timezone("America/New_York")


def run_pipeline_test():
    print("")
    print("  N I N J A K I N G  -- Pipeline Test")
    print("  " + "=" * 44)
    print("  Running full signal detection on current data")
    print("")

    from config import DB_PATH

    # Session status
    print("  SESSION")
    print("  -------")
    try:
        from data.session_filter import get_session_info, is_in_kill_zone, get_orb_window
        info     = get_session_info()
        zone     = is_in_kill_zone()
        orb_open = get_orb_window()

        print("  Time:      %s" % info.get("time_et"))
        print("  Zone:      %s" % info.get("session"))
        print("  Active:    %s" % ("YES" if info.get("active") else "NO"))
        print("  Threshold: %d" % info.get("threshold"))
        print("  ORB Window: %s" % ("OPEN (09:30-09:35)" if orb_open else "CLOSED"))
    except Exception as e:
        print("  Error: %s" % str(e))

    # News filter
    print("")
    print("  NEWS FILTER")
    print("  -----------")
    try:
        from data.news_filter import get_news_status
        ns = get_news_status()
        if ns["blackout"]:
            print("  STATUS:     BLACKOUT -- %s (%d min)" % (ns["event_name"], ns["mins_to_event"]))
        else:
            print("  STATUS:     Clear")
        if ns["next_event_name"]:
            print("  Next event: %s in %d minutes" % (ns["next_event_name"], ns["next_event_mins"] or 0))
    except Exception as e:
        print("  Error: %s" % str(e))

    # NT8 bridge status
    print("")
    print("  NT8 BRIDGE")
    print("  ----------")
    try:
        from data.nt8_reader import is_bridge_connected, get_candle_count
        connected = is_bridge_connected()
        m5_count  = get_candle_count("M5")
        h1_count  = get_candle_count("H1")
        h4_count  = get_candle_count("H4")

        print("  Connected: %s" % ("YES" if connected else "NO (no live candles in last 5 min)"))
        print("  M5 bars:   %d" % m5_count)
        print("  H1 bars:   %d" % h1_count)
        print("  H4 bars:   %d" % h4_count)

        if not connected or m5_count == 0:
            print("")
            print("  No candle data -- skipping signal analysis.")
            print("  Start NinjaKingBridge in NT8 to populate candles.")
            print("")
            return
    except Exception as e:
        print("  Error: %s" % str(e))
        return

    # Load candles
    print("")
    print("  CANDLE DATA")
    print("  -----------")
    from data.nt8_reader import get_candles
    df_m5 = get_candles("M5", 200)
    df_h1 = get_candles("H1", 100)
    df_h4 = get_candles("H4", 50)

    print("  Loaded M5=%d H1=%d H4=%d bars" % (len(df_m5), len(df_h1), len(df_h4)))
    if not df_m5.empty:
        print("  Latest M5:  %s  close=%.2f" % (
            str(df_m5.iloc[-1]["time"])[:16], float(df_m5.iloc[-1]["close"])))

    # Technical context
    print("")
    print("  TECHNICAL CONTEXT")
    print("  -----------------")
    try:
        from analysis.technical_indicators import get_technical_context
        tech = get_technical_context(df_h4, df_m5)

        print("  Price:       %.2f" % tech.get("current_price", 0))
        print("  ATR M5:      %.1f pts" % tech.get("atr_m5", 0))
        print("  EMA20 H4:    %.2f" % tech.get("ema20_h4", 0))
        print("  EMA50 H4:    %.2f" % tech.get("ema50_h4", 0))
        print("  EMA Aligned: %s" % tech.get("ema_aligned"))
        print("  RSI H4:      %.1f" % tech.get("rsi_h4", 50))
        print("  Volume Ratio: %.2f (%s)" % (
            tech.get("volume_ratio_m5", 1.0),
            "STRONG" if tech.get("volume_strong") else "normal"))
        print("  VWAP:        %.2f" % tech.get("vwap", 0))
        print("  VWAP Dist:   %+.1f pts (%s)" % (
            tech.get("vwap_distance", 0), tech.get("vwap_distance_label", "NORMAL")))
        print("  ORB High:    %.2f" % tech.get("orb_high", 0))
        print("  ORB Low:     %.2f" % tech.get("orb_low", 0))
        print("  Regime:      %s" % tech.get("market_regime", "NORMAL"))
    except Exception as e:
        print("  Error: %s" % str(e))
        tech = {}

    # H4 Bias
    print("")
    print("  H4 BIAS")
    print("  -------")
    try:
        from analysis.h4_bias import calculate_h4_bias
        h4_bias = calculate_h4_bias(df_h4, tech)

        print("  Bias:      %s" % h4_bias.get("bias"))
        print("  Strength:  %d/100" % h4_bias.get("strength", 0))
        print("  P/D Zone:  %s" % h4_bias.get("premium_discount"))
        print("  EMA OK:    %s" % h4_bias.get("ema_aligned"))
        print("  RSI OK:    %s" % h4_bias.get("rsi_aligned"))
        print("  Tradeable: %s" % h4_bias.get("tradeable"))
        print("  BOS Lvls:  %s" % [round(x, 2) for x in h4_bias.get("bos_levels", [])])
    except Exception as e:
        print("  Error: %s" % str(e))
        h4_bias = {"bias": "NEUTRAL", "strength": 0, "tradeable": False}

    # H1 Structure
    print("")
    print("  H1 STRUCTURE")
    print("  ------------")
    try:
        from analysis.h1_structure import analyse_h1_structure
        h1 = analyse_h1_structure(df_h1, h4_bias, tech)

        print("  OBs found:     %d" % h1.get("ob_count", 0))
        print("  FVGs found:    %d (unfilled: %d)" % (
            h1.get("fvg_count", 0), h1.get("unfilled_fvg_count", 0)))
        print("  CHoCH:         %s" % h1.get("choch_detected"))

        if h1.get("best_ob"):
            ob = h1["best_ob"]
            print("  Best OB:       %s H=%.2f L=%.2f age=%d str=%d" % (
                ob.get("type"), ob.get("high", 0), ob.get("low", 0),
                ob.get("age_candles", 0), ob.get("strength", 0)))

        if h1.get("best_fvg"):
            fvg = h1["best_fvg"]
            print("  Best FVG:      %s H=%.2f L=%.2f size=%.1f pts" % (
                fvg.get("type"), fvg.get("high", 0), fvg.get("low", 0),
                fvg.get("size_points", 0)))
    except Exception as e:
        print("  Error: %s" % str(e))
        h1 = {}

    # M5 Overnight Range + Sweep
    print("")
    print("  M5 ENTRY SIGNALS")
    print("  ----------------")
    try:
        from analysis.m5_entry import calculate_overnight_range, detect_liquidity_sweep, detect_displacement, scan_all_setups

        overnight = calculate_overnight_range(df_m5)
        print("  Overnight H: %.2f  L: %.2f  Range: %.1f pts" % (
            overnight.get("high", 0), overnight.get("low", 0), overnight.get("range_points", 0)))

        orb_h = tech.get("orb_high", 0)
        orb_l = tech.get("orb_low", 0)
        if orb_h > 0:
            print("  ORB:      H=%.2f L=%.2f range=%.1f pts" % (orb_h, orb_l, orb_h - orb_l))

        sweep = detect_liquidity_sweep(df_m5, overnight, orb_h, orb_l)
        print("  Sweep:    detected=%s type=%s level=%.2f wick=%.1f (%s)" % (
            sweep.get("detected"), sweep.get("type"), sweep.get("swept_level", 0),
            sweep.get("wick_points", 0), sweep.get("strength", "N/A")))

        if sweep.get("detected"):
            displacement = detect_displacement(df_m5, sweep)
            print("  Displ:    detected=%s dir=%s mag=%.1fpts vol=%s atr=%s" % (
                displacement.get("detected"),
                displacement.get("direction"),
                displacement.get("magnitude_points", 0),
                displacement.get("volume_confirmed"),
                displacement.get("atr_validated")))
        else:
            displacement = {"detected": False}

        setups = scan_all_setups(df_m5, h4_bias, overnight, tech)
        print("  Setups:   %d detected" % len(setups))

    except Exception as e:
        print("  Error: %s" % str(e))
        setups = []
        h1 = h1 if "h1" in dir() else {}

    # Confluence scoring
    print("")
    print("  CONFLUENCE SCORING")
    print("  ------------------")
    try:
        from analysis.confluence_scorer import score_setup
        from data.session_filter import is_in_kill_zone
        from execution.mffu_compliance import MFFUCompliance

        session_info = is_in_kill_zone()
        compliance   = MFFUCompliance(db_path=DB_PATH)
        mffu_status  = compliance.get_status()

        if not setups:
            print("  No setups to score")
        else:
            for i, setup in enumerate(setups):
                cf = score_setup(h4_bias, h1, setup, session_info, tech, mffu_status)
                print("  Setup #%d: score=%d grade=%s proceed=%s threshold=%d" % (
                    i + 1, cf.get("total_score"), cf.get("grade"),
                    cf.get("proceed"), cf.get("session_threshold")))
                if cf.get("instant_fail_reason"):
                    print("    FAIL: %s" % cf.get("instant_fail_reason"))
                if cf.get("breakdown"):
                    numeric = [(k, v) for k, v in cf["breakdown"].items()
                               if isinstance(v, (int, float))]
                    top_scores = sorted(numeric, key=lambda x: abs(x[1]), reverse=True)[:5]
                    for key, val in top_scores:
                        print("    %+d %s" % (val, key))

    except Exception as e:
        print("  Error: %s" % str(e))

    # Summary
    print("")
    print("  SCAN COMPLETE")
    print("  -------------")
    print("  Time: %s" % datetime.now(pytz.utc).astimezone(EASTERN).strftime("%H:%M:%S %Z"))
    print("  Setups detected: %d" % len(setups if "setups" in dir() else []))
    print("")


if __name__ == "__main__":
    run_pipeline_test()
