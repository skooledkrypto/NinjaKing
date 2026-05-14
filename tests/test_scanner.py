"""
NinjaKing Live Pipeline Test
Shows what the full signal detection pipeline would produce right now
for both MNQ and MES. Requires NT8 bridge to be writing candles.
Run: python tests/test_scanner.py
"""

import sys
import os
from datetime import datetime

import pytz

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

EASTERN = pytz.timezone("America/New_York")


def _scan_instrument(instrument, df_m5, df_h1, df_h4, tech, h4_bias, h1, setups, DB_PATH):
    """Score and print confluence results for a given instrument's setups."""
    print("")
    print("  CONFLUENCE SCORING -- %s" % instrument)
    print("  " + "-" * (20 + len(instrument)))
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


def run_instrument_scan(instrument):
    """Run the full SMC pipeline for one instrument and return setups found."""
    from config import DB_PATH
    from data.nt8_reader import is_bridge_connected, get_candle_count, get_candles

    print("")
    print("  " + "=" * 50)
    print("  %s SCAN" % instrument)
    print("  " + "=" * 50)

    connected = is_bridge_connected(instrument=instrument)
    m5_count  = get_candle_count("M5", instrument=instrument)
    h1_count  = get_candle_count("H1", instrument=instrument)
    h4_count  = get_candle_count("H4", instrument=instrument)

    print("  Bridge: %s  |  M5=%d  H1=%d  H4=%d bars" % (
        "CONNECTED" if connected else "NOT CONNECTED", m5_count, h1_count, h4_count))

    if not connected or m5_count == 0:
        print("  No candle data -- start NinjaKingBridge on %s chart in NT8." % instrument)
        return [], None, None, None, None, None

    df_m5 = get_candles("M5", 200, instrument=instrument)
    df_h1 = get_candles("H1", 100, instrument=instrument)
    df_h4 = get_candles("H4", 50,  instrument=instrument)

    if not df_m5.empty:
        print("  Latest bar:  %s  close=%.2f" % (
            str(df_m5.iloc[-1]["time"])[:16], float(df_m5.iloc[-1]["close"])))

    tech    = {}
    h4_bias = {"bias": "NEUTRAL", "strength": 0, "tradeable": False}
    h1      = {}
    setups  = []

    try:
        from analysis.technical_indicators import get_technical_context
        tech = get_technical_context(df_h4, df_m5)
        print("  ATR M5:  %.1f pts  |  RSI H4: %.1f  |  VWAP: %.2f" % (
            tech.get("atr_m5", 0), tech.get("rsi_h4", 50), tech.get("vwap", 0)))
    except Exception as e:
        print("  Technical context error: %s" % str(e))

    try:
        from analysis.h4_bias import calculate_h4_bias
        h4_bias = calculate_h4_bias(df_h4, tech)
        print("  H4 Bias: %s  strength=%d/100  tradeable=%s" % (
            h4_bias.get("bias"), h4_bias.get("strength", 0), h4_bias.get("tradeable")))
    except Exception as e:
        print("  H4 bias error: %s" % str(e))

    try:
        from analysis.h1_structure import analyse_h1_structure
        h1 = analyse_h1_structure(df_h1, h4_bias, tech)
        print("  H1: OBs=%d  FVGs=%d (unfilled=%d)  CHoCH=%s" % (
            h1.get("ob_count", 0), h1.get("fvg_count", 0),
            h1.get("unfilled_fvg_count", 0), h1.get("choch_detected")))
    except Exception as e:
        print("  H1 structure error: %s" % str(e))

    try:
        from analysis.m5_entry import calculate_overnight_range, scan_all_setups
        overnight = calculate_overnight_range(df_m5)
        setups = scan_all_setups(df_m5, h4_bias, overnight, tech)
        print("  Overnight H=%.2f L=%.2f  |  Setups: %d detected" % (
            overnight.get("high", 0), overnight.get("low", 0), len(setups)))
    except Exception as e:
        print("  M5 entry error: %s" % str(e))

    _scan_instrument(instrument, df_m5, df_h1, df_h4, tech, h4_bias, h1, setups, DB_PATH)
    return setups, df_m5, df_h1, df_h4, tech, h4_bias


def run_pipeline_test():
    print("")
    print("  N I N J A K I N G  -- Pipeline Test")
    print("  " + "=" * 44)
    print("  Running full signal detection on current data")
    print("")

    from config import DB_PATH, MES_ENABLED

    # Session + news (shared across all instruments)
    print("  SESSION")
    print("  -------")
    try:
        from data.session_filter import get_session_info, is_in_kill_zone, get_orb_window
        info     = get_session_info()
        zone     = is_in_kill_zone()
        orb_open = get_orb_window()

        print("  Time:       %s" % info.get("time_et"))
        print("  Zone:       %s" % info.get("session"))
        print("  Active:     %s" % ("YES" if info.get("active") else "NO"))
        print("  Threshold:  %d" % info.get("threshold"))
        print("  ORB Window: %s" % ("OPEN (09:30-09:35)" if orb_open else "CLOSED"))
    except Exception as e:
        print("  Error: %s" % str(e))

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

    # Run per-instrument scans
    mnq_setups, *_ = run_instrument_scan("MNQ")

    if MES_ENABLED:
        mes_setups, *_ = run_instrument_scan("MES")
    else:
        mes_setups = []

    # Summary
    print("")
    print("  " + "=" * 44)
    print("  SCAN COMPLETE")
    print("  Time:    %s" % datetime.now(pytz.utc).astimezone(EASTERN).strftime("%H:%M:%S %Z"))
    print("  MNQ:     %d setup(s) detected" % len(mnq_setups))
    if MES_ENABLED:
        print("  MES:     %d setup(s) detected" % len(mes_setups))
    print("")


if __name__ == "__main__":
    run_pipeline_test()
