"""
NinjaKing Live Terminal Dashboard
Updates every 10 seconds showing full bot state.
Run standalone with: python monitoring/dashboard.py
Or call start() in a background thread from start_ninjakng.py.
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


def update_state(**kwargs):
    """Thread-safe state update. Call from the main scanning loop."""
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


def render():
    """Render the full dashboard to stdout."""
    with _state_lock:
        s = dict(_state)

    now_et = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%H:%M:%S %Z")

    compliance = s.get("compliance_status", {})
    session    = s.get("session_info", {})
    tech       = s.get("tech_context", {})
    h4         = s.get("h4_bias", {})
    h1         = s.get("h1_analysis", {})
    sweep      = s.get("sweep", {})
    confluence = s.get("confluence", {})
    ai_dec     = s.get("ai_decision", {})
    positions  = s.get("open_positions", [])
    trades     = s.get("today_trades", [])
    perf       = s.get("performance", {})
    news       = s.get("news_status", {})

    mode_str   = "PAPER TRADING  (no real trades)" if s.get("paper_mode") else "LIVE TRADING"
    scan_time  = s.get("last_scan") or "N/A"
    next_scan  = s.get("next_scan") or "N/A"

    # Account
    balance   = compliance.get("balance", 50000)
    daily_pnl = compliance.get("daily_pnl", 0)
    loss_used = compliance.get("daily_loss_used", 0)
    loss_head = compliance.get("daily_loss_headroom", 800)
    eod_floor = compliance.get("eod_dd_floor", 48000)
    dd_head   = compliance.get("dd_headroom", 2000)
    profit_t  = compliance.get("target_remaining", 3000)
    eval_pnl  = compliance.get("eval_total_pnl", 0)
    days_trd  = compliance.get("eval_days_traded", 0)
    consist   = compliance.get("consistency_level", "OK")
    consist_p = compliance.get("consistency_pct_of_total", 0)

    # Session
    zone      = session.get("zone_name", session.get("session", "INACTIVE"))
    zone_act  = session.get("in_zone", session.get("active", False))
    threshold = session.get("threshold", 90)
    time_et   = session.get("time_et", now_et)

    # Market
    price     = tech.get("current_price", 0)
    atr_m5    = tech.get("atr_m5", 0)
    regime    = tech.get("market_regime", "NORMAL")
    vwap      = tech.get("vwap", 0)
    vwap_dist = tech.get("vwap_distance", 0)
    vwap_lbl  = tech.get("vwap_distance_label", "NORMAL")
    orb_h     = tech.get("orb_high", 0)
    orb_l     = tech.get("orb_low", 0)

    # H4
    bias      = h4.get("bias", "N/A")
    strength  = h4.get("strength", 0)
    ema_aln   = h4.get("ema_aligned", False)
    rsi_val   = tech.get("rsi_h4", 50)

    # H1
    ob_cnt    = h1.get("ob_count", 0)
    fvg_cnt   = h1.get("fvg_count", 0)
    unfvg_cnt = h1.get("unfilled_fvg_count", 0)

    # Sweep/Entry
    sw_det    = sweep.get("detected", False)
    sw_type   = sweep.get("type", "N/A")
    disp_det  = s.get("displacement", {}).get("detected", False)

    # Confluence
    cf_score  = confluence.get("total_score", 0)
    cf_grade  = confluence.get("grade", "N/A")

    # AI
    ai_d      = ai_dec.get("decision", "N/A")
    ai_conf   = ai_dec.get("confidence", 0)

    # Performance
    total_tr  = perf.get("total_trades", 0)
    win_rate  = perf.get("win_rate_pct", 0)
    total_r   = perf.get("total_r", 0)
    aplus_tk  = perf.get("aplus_taken", 0)
    a_skipped = perf.get("a_skipped", 0)
    filtered  = perf.get("filtered", 0)

    news_str  = "BLACKOUT: %s" % news.get("event_name") if news.get("blackout") else "Clear"
    next_news = news.get("next_event_name")
    if next_news:
        news_str += "  (next: %s in %dmin)" % (next_news, news.get("next_event_mins", 0) or 0)

    lines = [
        "",
        "  +======================================================+",
        "  |          N I N J A K I N G                           |",
        "  |       AI NASDAQ Futures -- MNQ/NQ                    |",
        "  |  Smart Money Concepts + Claude Sonnet AI             |",
        "  |  Mode: %-46s|" % (mode_str + "  "),
        "  |  Target: 75%+ Win Rate -- Grade A+ only              |",
        "  +======================================================+",
        "",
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
        "  MARKET:",
        "    MNQ:               %.2f" % price,
        "    ATR M5:            %.1f points" % atr_m5,
        "    Session:           %s (%s)" % (zone, "ACTIVE" if zone_act else "INACTIVE"),
        "    Kill Zone:         %s -- threshold %d" % (
            "YES" if zone_act else "NO", threshold),
        "    Market Regime:     %s" % regime,
        "    News:              %s" % news_str,
        "",
        "  TECHNICAL:",
        "    H4 Bias:           %s (strength %d/100)" % (bias, strength),
        "    H4 EMAs:           %s" % ("ALIGNED" if ema_aln else "NOT ALIGNED"),
        "    H4 RSI:            %.1f (%s)" % (
            rsi_val, "bullish" if rsi_val >= 50 else "bearish"),
        "    VWAP:              %.2f" % vwap,
        "    VWAP Distance:     %+.1f pts (%s)" % (vwap_dist, vwap_lbl),
        "    ORB High:          %.2f" % orb_h,
        "    ORB Low:           %.2f" % orb_l,
        "    ORB Status:        %s" % ("Set" if orb_h > 0 else "Waiting for 09:35 EST"),
        "",
        "  H1 STRUCTURE:",
        "    Order Blocks:      %d found" % ob_cnt,
        "    FVGs:              %d found (%d unfilled)" % (fvg_cnt, unfvg_cnt),
        "",
        "  SIGNAL STATUS:",
        "    M5 Sweep:          %s" % (("%s" % sw_type) if sw_det else "Not detected"),
        "    Displacement:      %s" % ("Confirmed" if disp_det else "Not detected"),
        "    Confluence Score:  %s" % (("%d/100 grade %s" % (cf_score, cf_grade)) if cf_score else "N/A"),
        "    AI Decision:       %s" % (("%s (%d%%)" % (ai_d, ai_conf)) if ai_d != "N/A" else "N/A"),
        "",
    ]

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
        "  Last scan: %s" % scan_time,
        "  Next scan: %s" % next_scan,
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
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    start()
