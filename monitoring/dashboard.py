"""
NinjaKing Live Terminal Dashboard
Updates every 10 seconds showing full bot state.

Run standalone with: python monitoring/dashboard.py
Or call start() in a background thread from start_ninjakng.py.

Two modes:
  DASHBOARD MONITOR -- standalone, reads CSVs directly, bot not running
  BOT ACTIVE        -- called from start_ninjakng.py, full scan loop running
"""

import logging
import os
import sys
import threading
import time
from datetime import datetime

import pytz

log     = logging.getLogger("ninjakng.dashboard")
EASTERN = pytz.timezone("America/New_York")

# Set to True by start_ninjakng.py when the full bot is running
_bot_active = False

_state = {
    "compliance_status": {},
    "session_info":      {},
    "tech_context":      {},
    "h4_bias":           {},
    "h1_analysis":       {},
    "sweep":             {},
    "confluence":        {},
    "ai_decision":       {},
    "open_positions":    [],
    "today_trades":      [],
    "performance":       {},
    "last_scan":         None,
    "next_scan":         None,
    "paper_mode":        False,
    "news_status":       {},
}

_state_lock = threading.Lock()


def set_bot_active(flag=True):
    """Called by start_ninjakng.py once the bot loop is running."""
    global _bot_active
    _bot_active = flag


def update_state(**kwargs):
    """Thread-safe state update. Called from the main scanning loop."""
    with _state_lock:
        _state.update(kwargs)


def _clear_screen():
    os.system("cls" if os.name == "nt" else "clear")


def _fmt_dollar(val, show_sign=True):
    if val is None:
        return "N/A"
    sign = "+" if val >= 0 else ""
    return "%s$%.2f" % (sign if show_sign else "", val)


def _pct_bar(used, total, width=20):
    """ASCII progress bar."""
    if total <= 0:
        return "[" + " " * width + "] 0%"
    pct  = min(1.0, used / total)
    fill = int(pct * width)
    bar  = "[" + "#" * fill + "-" * (width - fill) + "]"
    return "%s %.0f%%" % (bar, pct * 100)


def _fetch_live_data():
    """
    Read market data directly from NT8 bridge CSV files.
    Called every render cycle so the dashboard always shows live prices
    even when no scan cycle is running (outside kill zones, standalone mode).
    Returns a dict of market and technical values, plus bridge health.
    """
    result = {
        "price":              0.0,
        "atr_m5":             0.0,
        "bias":               "N/A",
        "strength":           0,
        "ema_aligned":        False,
        "rsi_h4":             50.0,
        "vwap":               0.0,
        "vwap_dist":          0.0,
        "vwap_lbl":           "N/A",
        "orb_high":           0.0,
        "orb_low":            0.0,
        "regime":             "N/A",
        "bridge_age_minutes": None,   # None = file missing, float = minutes since last write
        "bridge_ok":          False,
        # Kill zone timing -- always read live from session filter
        "in_zone":            False,
        "zone_name":          "INACTIVE",
        "minutes_until_next": 0,
        "next_zone_name":     "NY_OPEN",
        "threshold":          90,
    }

    try:
        # Kill zone timing is always live -- no CSV needed
        from data.session_filter import is_in_kill_zone
        kz = is_in_kill_zone()
        result["in_zone"]            = kz.get("in_zone",            False)
        result["zone_name"]          = kz.get("zone_name",          "INACTIVE")
        result["minutes_until_next"] = kz.get("minutes_until_next", 0)
        result["next_zone_name"]     = kz.get("next_zone_name",      "NY_OPEN")
        result["threshold"]          = kz.get("threshold",           90)
    except Exception as e:
        log.debug("_fetch_live_data session error: %s", str(e))

    try:
        from config import BASE_DIR
        m5_path = os.path.join(BASE_DIR, "shared", "candles", "m5.csv")

        # Check how fresh the CSV is
        if os.path.exists(m5_path):
            age_secs = datetime.now().timestamp() - os.path.getmtime(m5_path)
            result["bridge_age_minutes"] = age_secs / 60.0
            result["bridge_ok"] = age_secs < 600  # warn if > 10 min old
        else:
            return result  # file missing, nothing to read

        from data.nt8_reader import get_candles
        df_m5 = get_candles("M5", 200)
        df_h4 = get_candles("H4", 100)

        if not df_m5.empty:
            result["price"] = float(df_m5["close"].iloc[-1])

            from analysis.technical_indicators import (
                get_current_atr,
                calculate_vwap,
                get_vwap_distance,
                calculate_orb,
                detect_market_regime,
            )

            result["atr_m5"] = get_current_atr(df_m5, 14)

            vwap_val = calculate_vwap(df_m5)
            result["vwap"] = vwap_val
            if vwap_val > 0 and result["price"] > 0:
                vd, vl = get_vwap_distance(result["price"], vwap_val)
                result["vwap_dist"] = vd
                result["vwap_lbl"]  = vl

            orb = calculate_orb(df_m5)
            result["orb_high"] = orb.get("orb_high", 0.0)
            result["orb_low"]  = orb.get("orb_low",  0.0)
            result["regime"]   = detect_market_regime(df_m5)

        if not df_h4.empty:
            from analysis.technical_indicators import get_technical_context
            from analysis.h4_bias import calculate_h4_bias

            tech = get_technical_context(df_h4, df_m5 if not df_m5.empty else None)
            h4   = calculate_h4_bias(df_h4, tech)

            result["bias"]        = h4.get("bias",        "N/A")
            result["strength"]    = h4.get("strength",    0)
            result["ema_aligned"] = h4.get("ema_aligned", False)
            result["rsi_h4"]      = tech.get("rsi_h4",    50.0)

    except Exception as e:
        log.debug("_fetch_live_data error: %s", str(e))

    return result


def _bridge_status_line(live):
    """Format the NT8 bridge status string for the MARKET section."""
    age = live.get("bridge_age_minutes")
    if age is None:
        return "MISSING -- place NinjaKingBridge.csv in shared/candles/"
    if not live.get("bridge_ok"):
        return "WARNING -- last update %.0f min ago (market closed?)" % age
    if age < 1:
        return "CONNECTED -- updated <1 min ago"
    return "CONNECTED -- updated %.0f min ago" % age


def render():
    """Render the full dashboard to stdout."""
    with _state_lock:
        s = dict(_state)

    now_et = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%H:%M:%S %Z")

    # Fetch live market data directly from CSV files every render
    live = _fetch_live_data()

    compliance = s.get("compliance_status", {})
    session    = s.get("session_info", {})
    h1         = s.get("h1_analysis", {})
    sweep      = s.get("sweep", {})
    confluence = s.get("confluence", {})
    ai_dec     = s.get("ai_decision", {})
    positions  = s.get("open_positions", [])
    trades     = s.get("today_trades", [])
    perf       = s.get("performance", {})
    news       = s.get("news_status", {})

    mode_str  = "PAPER TRADING  (no real trades)" if s.get("paper_mode") else "LIVE TRADING"
    scan_time = s.get("last_scan") or "N/A"
    next_scan = s.get("next_scan") or "N/A"

    # Account -- from compliance status dict (populated by bot scan cycles)
    balance   = compliance.get("balance", 50000)
    daily_pnl = compliance.get("daily_pnl", 0)
    loss_used = compliance.get("daily_loss_used", 0)
    eod_floor = compliance.get("eod_dd_floor", 48000)
    dd_head   = compliance.get("dd_headroom", 2000)
    profit_t  = compliance.get("target_remaining", 3000)
    eval_pnl  = compliance.get("eval_total_pnl", 0)
    days_trd  = compliance.get("eval_days_traded", 0)
    consist   = compliance.get("consistency_level", "OK")
    consist_p = compliance.get("consistency_pct_of_total", 0)

    # Session -- always use live values from _fetch_live_data (is_in_kill_zone called fresh)
    zone      = live["zone_name"]
    zone_act  = live["in_zone"]
    threshold = live["threshold"]
    time_et   = session.get("time_et", now_et)
    mins_next = live["minutes_until_next"]
    next_zone = live["next_zone_name"]

    # Market -- always from live CSV reads
    price     = live["price"]
    atr_m5    = live["atr_m5"]
    regime    = live["regime"]
    vwap      = live["vwap"]
    vwap_dist = live["vwap_dist"]
    vwap_lbl  = live["vwap_lbl"]
    orb_h     = live["orb_high"]
    orb_l     = live["orb_low"]

    # Technical -- always from live CSV reads
    bias      = live["bias"]
    strength  = live["strength"]
    ema_aln   = live["ema_aligned"]
    rsi_val   = live["rsi_h4"]

    # H1 structure -- only available during bot scan cycles
    ob_cnt    = h1.get("ob_count",         0)
    fvg_cnt   = h1.get("fvg_count",        0)
    unfvg_cnt = h1.get("unfilled_fvg_count", 0)

    # Signal status -- only available during bot scan cycles
    sw_det   = sweep.get("detected", False)
    sw_type  = sweep.get("type", "N/A")
    disp_det = s.get("displacement", {}).get("detected", False)
    cf_score = confluence.get("total_score", 0)
    cf_grade = confluence.get("grade", "N/A")
    ai_d     = ai_dec.get("decision", "N/A")
    ai_conf  = ai_dec.get("confidence", 0)

    # Performance
    total_tr  = perf.get("total_trades",   0)
    win_rate  = perf.get("win_rate_pct",   0)
    total_r   = perf.get("total_r",        0)
    aplus_tk  = perf.get("aplus_taken",    0)
    a_skipped = perf.get("a_skipped",      0)
    filtered  = perf.get("filtered",       0)

    news_str  = "BLACKOUT: %s" % news.get("event_name") if news.get("blackout") else "Clear"
    next_news = news.get("next_event_name")
    if next_news:
        news_str += "  (next: %s in %dmin)" % (next_news, news.get("next_event_mins", 0) or 0)

    bridge_str = _bridge_status_line(live)

    # ---------------------------------------------------------------
    # Header -- visually different when bot is not running
    # ---------------------------------------------------------------
    if _bot_active:
        header_lines = [
            "",
            "  +======================================================+",
            "  |    N I N J A K I N G   --   B O T   A C T I V E     |",
            "  |       AI NASDAQ Futures -- MNQ/NQ                    |",
            "  |  Smart Money Concepts + Claude Sonnet AI             |",
            "  |  Mode: %-46s|" % (mode_str + "  "),
            "  |  Target: 75%+ Win Rate -- Grade A+ only              |",
            "  +======================================================+",
            "",
        ]
    else:
        header_lines = [
            "",
            "  +------------------------------------------------------+",
            "  |    N I N J A K I N G   --   D A S H B O A R D        |",
            "  |       AI NASDAQ Futures -- MNQ/NQ                    |",
            "  |  Smart Money Concepts + Claude Sonnet AI             |",
            "  |  ** MONITOR ONLY -- Bot is NOT running **            |",
            "  |  Signal/H1/AI data requires bot scan cycle           |",
            "  +------------------------------------------------------+",
            "",
        ]

    lines = header_lines + [
        "  ACCOUNT (MFFU $50k Evaluation):",
        "    Balance:           $%.2f" % balance,
        "    Daily P&L:         %s (%.2f%%)" % (
            _fmt_dollar(daily_pnl), (daily_pnl / balance * 100) if balance else 0),
        "    Daily Loss Used:   $%.0f / $800  %s" % (
            loss_used, _pct_bar(loss_used, 800, 15)),
        "    EOD DD Floor:      $%.0f  |  Headroom: $%.0f" % (eod_floor, dd_head),
        "    Eval P&L:          $%.2f" % eval_pnl,
        "    Profit Target:     $%.0f remaining  %s" % (
            profit_t, _pct_bar(3000 - profit_t, 3000, 15)),
        "    Days Traded:       %d / 10 minimum" % days_trd,
        "    Consistency:       %.1f%% of eval profit | %s" % (consist_p, consist),
        "",
        "  MARKET (live from NT8 bridge CSV):",
        "    Bridge Status:     %s" % bridge_str,
        "    MNQ:               %s" % ("%.2f" % price if price > 0 else "-- waiting for data --"),
        "    ATR M5:            %s" % ("%.1f points" % atr_m5 if atr_m5 > 0 else "-- waiting --"),
        "    Session:           %s (%s)" % (zone, "ACTIVE" if zone_act else "INACTIVE"),
        "    Kill Zone:         %s -- threshold %d" % (
            "YES" if zone_act else "NO", threshold),
        "    Next Kill Zone:    %s in %d min" % (next_zone, mins_next),
        "    Market Regime:     %s" % regime,
        "    News:              %s" % news_str,
        "",
        "  TECHNICAL (live from NT8 bridge CSV):",
        "    H4 Bias:           %s (strength %d/100)" % (bias, strength),
        "    H4 EMAs:           %s" % ("ALIGNED" if ema_aln else "NOT ALIGNED"),
        "    H4 RSI:            %.1f (%s)" % (
            rsi_val, "bullish" if rsi_val >= 50 else "bearish"),
        "    VWAP:              %s" % ("%.2f" % vwap if vwap > 0 else "-- pre-session --"),
        "    VWAP Distance:     %+.1f pts (%s)" % (vwap_dist, vwap_lbl) if vwap > 0 else "    VWAP Distance:     -- pre-session --",
        "    ORB High:          %s" % ("%.2f" % orb_h if orb_h > 0 else "-- waiting for 09:35 EST --"),
        "    ORB Low:           %s" % ("%.2f" % orb_l if orb_l > 0 else "-- waiting for 09:35 EST --"),
        "",
    ]

    # H1 Structure -- note when bot is not running
    lines.append("  H1 STRUCTURE%s:" % (" (requires bot scan)" if not _bot_active else ""))
    if _bot_active or ob_cnt > 0 or fvg_cnt > 0:
        lines.append("    Order Blocks:      %d found" % ob_cnt)
        lines.append("    FVGs:              %d found (%d unfilled)" % (fvg_cnt, unfvg_cnt))
    else:
        lines.append("    -- Start bot to see H1 structure analysis --")
    lines.append("")

    # Signal Status -- only meaningful when bot is running
    lines.append("  SIGNAL STATUS%s:" % (" (requires bot scan)" if not _bot_active else ""))
    if _bot_active:
        lines.append("    M5 Sweep:          %s" % (("%s" % sw_type) if sw_det else "Not detected"))
        lines.append("    Displacement:      %s" % ("Confirmed" if disp_det else "Not detected"))
        lines.append("    Confluence Score:  %s" % (
            ("%d/100 grade %s" % (cf_score, cf_grade)) if cf_score else "N/A"))
        lines.append("    AI Decision:       %s" % (
            ("%s (%d%%)" % (ai_d, ai_conf)) if ai_d != "N/A" else "N/A"))
    else:
        lines.append("    -- Start bot to see live signal analysis --")
    lines.append("")

    # Open positions
    lines.append("  OPEN POSITIONS (%d/3):" % len(positions))
    if positions:
        for p in positions:
            lines.append("    [%s] %s x%d  entry=%.2f  sl=%.2f  pnl=%s" % (
                p.get("direction", "?"),
                p.get("signal_id", "?")[:12],
                p.get("contracts_current", 0),
                p.get("entry_price", 0),
                p.get("stop_loss", 0),
                _fmt_dollar(p.get("unrealised_pnl", 0)),
            ))
    else:
        lines.append("    None")
    lines.append("")

    # Today's trades
    lines.append("  TODAY'S TRADES (%d):" % len(trades))
    if trades:
        for t in trades[-5:]:
            lines.append("    [%s] %s  %.1fR  %s  [%s]" % (
                t.get("direction", "?"),
                _fmt_dollar(t.get("pnl_dollars", 0)),
                t.get("pnl_r", 0),
                t.get("exit_reason", "?"),
                t.get("grade", "?"),
            ))
    else:
        lines.append("    None yet")
    lines.append("")

    # Performance
    lines += [
        "  PERFORMANCE:",
        "    Total Trades:      %d" % total_tr,
        "    Win Rate:          %s" % ("%.1f%%" % win_rate if total_tr > 0 else "N/A"),
        "    Total R:           %+.2fR" % total_r,
        "",
        "  SIGNAL GRADES TODAY:",
        "    A+ taken:          %d" % aplus_tk,
        "    A skipped:         %d" % a_skipped,
        "    B/C/F filtered:    %d" % filtered,
        "",
    ]

    if _bot_active:
        lines += [
            "  Last scan: %s" % scan_time,
            "  Next scan: %s" % next_scan,
            "",
        ]
    else:
        lines += [
            "  Dashboard refreshes every 10s.  Run start_ninjakng.py to start the bot.",
            "  Market data reads live from NT8 bridge CSV files.",
            "",
        ]

    _clear_screen()
    for line in lines:
        print(line)


def start(update_interval=10, stop_event=None):
    """Start the dashboard refresh loop. Blocks until stop_event is set."""
    log.info("Dashboard started")
    while True:
        try:
            render()
        except Exception as e:
            log.warning("Dashboard render error: %s", str(e))

        if stop_event and stop_event.is_set():
            break
        time.sleep(update_interval)


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    # Standalone mode -- bot is not running, reads CSVs directly
    print("  NinjaKing Dashboard Monitor -- reading NT8 bridge CSV files")
    print("  Press Ctrl+C to exit")
    print("")
    start()
