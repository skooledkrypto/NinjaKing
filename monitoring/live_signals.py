"""
NinjaKing Live Signals Monitor
Shows real-time signal detection without the full dashboard.
Run: python live_signals.py
"""

import os
import sys
import time
import logging
from datetime import datetime

import pytz

log     = logging.getLogger("ninjakng.live_signals")
EASTERN = pytz.timezone("America/New_York")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] -- %(message)s",
)


def scan_once():
    """Run one full signal scan and print results."""
    from config import DB_PATH
    from data.session_filter import get_session_info, is_in_kill_zone
    from data.news_filter import is_news_blackout
    from data.nt8_reader import get_candles, is_bridge_connected
    from analysis.technical_indicators import get_technical_context
    from analysis.h4_bias import calculate_h4_bias
    from analysis.h1_structure import analyse_h1_structure
    from analysis.m5_entry import calculate_overnight_range, scan_all_setups
    from analysis.confluence_scorer import score_setup

    now_et = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%H:%M:%S %Z")
    print("\n  [%s] Scanning..." % now_et)

    session_info = is_in_kill_zone()
    if not session_info["in_zone"]:
        print("  Zone: %s | Not in kill zone (next NY Open in ~%d min)" % (
            session_info["zone_name"], session_info["minutes_until_next"]))
        return

    blackout, event, mins = is_news_blackout()
    if blackout:
        print("  NEWS BLACKOUT: %s (%d min)" % (event, mins))
        return

    connected = is_bridge_connected()
    if not connected:
        print("  NT8 bridge not connected -- no live candle data")
        return

    df_m5 = get_candles("M5", 200)
    df_h1 = get_candles("H1", 100)
    df_h4 = get_candles("H4", 50)

    if df_m5.empty:
        print("  No M5 candles available")
        return

    tech    = get_technical_context(df_h4, df_m5)
    h4_bias = calculate_h4_bias(df_h4, tech)
    h1_aln  = analyse_h1_structure(df_h1, h4_bias, tech)

    overnight_range = calculate_overnight_range(df_m5)
    setups          = scan_all_setups(df_m5, h4_bias, overnight_range, tech)

    print("  Zone:     %s | Threshold: %d" % (
        session_info["zone_name"], session_info["threshold"]))
    print("  H4 Bias:  %s (strength %d) | EMA: %s | RSI: %.1f" % (
        h4_bias.get("bias"), h4_bias.get("strength"),
        "aligned" if h4_bias.get("ema_aligned") else "not aligned",
        tech.get("rsi_h4", 50)))
    print("  H1:       OBs=%d FVGs=%d (unfilled=%d) CHoCH=%s" % (
        h1_aln.get("ob_count"), h1_aln.get("fvg_count"),
        h1_aln.get("unfilled_fvg_count"),
        "YES" if h1_aln.get("choch_detected") else "no"))
    print("  VWAP:     %.2f | dist %+.1f pts (%s)" % (
        tech.get("vwap", 0), tech.get("vwap_distance", 0),
        tech.get("vwap_distance_label", "NORMAL")))
    print("  Overnight: H=%.2f L=%.2f" % (
        overnight_range.get("high", 0), overnight_range.get("low", 0)))

    if not setups:
        print("  No setups detected yet")
    else:
        for i, setup in enumerate(setups):
            sweep  = setup.get("sweep", {})
            disp   = setup.get("displacement", {})
            fvg    = setup.get("entry_fvg", {})

            cf = score_setup(h4_bias, h1_aln, setup, session_info, tech)

            print("")
            print("  SETUP #%d [%s]:" % (i + 1, setup.get("pattern", "?")))
            print("    Sweep:   %s at %.2f wick=%.1f pts (%s)" % (
                sweep.get("type"), sweep.get("swept_level", 0),
                sweep.get("wick_points", 0), sweep.get("strength")))
            print("    Displ:   dir=%s mag=%.1f pts vol=%s atr=%s" % (
                disp.get("direction"),
                disp.get("magnitude_points", 0),
                "YES" if disp.get("volume_confirmed") else "no",
                "YES" if disp.get("atr_validated") else "no"))
            if fvg.get("found"):
                print("    FVG:     entry=%.2f sl=%.2f risk=%.1f pts" % (
                    fvg.get("entry_price", 0),
                    fvg.get("stop_loss", 0),
                    fvg.get("risk_points", 0)))
            print("    Score:   %d/100 grade=%s proceed=%s" % (
                cf.get("total_score"), cf.get("grade"), cf.get("proceed")))

            if cf.get("instant_fail_reason"):
                print("    FAIL:    %s" % cf.get("instant_fail_reason"))


def main():
    print("")
    print("  NinjaKing Live Signals")
    print("  Scanning every 60 seconds. Ctrl+C to stop.")
    print("")

    while True:
        try:
            scan_once()
        except Exception as e:
            print("  Scan error: %s" % str(e))
        try:
            time.sleep(60)
        except KeyboardInterrupt:
            print("\n  Stopped.")
            break


if __name__ == "__main__":
    main()
