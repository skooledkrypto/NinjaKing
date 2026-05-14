"""
NinjaKing Live Dashboard — rich terminal UI, updates in place.

Run standalone:  python monitoring/dashboard.py
Imported by start_ninjakng.py for integrated display.

Refresh rate:
  In kill zone  — every 15 seconds
  Outside hours — every 60 seconds

Requires: pip install rich
"""

import logging
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta

import pytz

# Force UTF-8 stdout on Windows so emoji and box-drawing chars render correctly
if os.name == "nt" and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

try:
    from rich import box
    from rich.console import Console, Group
    from rich.live import Live
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    RICH = True
except ImportError:
    RICH = False

log     = logging.getLogger("ninjakng.dashboard")
EASTERN = pytz.timezone("America/New_York")

console = Console(force_terminal=True, highlight=False) if RICH else None

# ------------------------------------------------------------------
# SHARED STATE (updated by bot scan loop via update_state())
# ------------------------------------------------------------------
_bot_active = False
_state = {
    "compliance_status": {},
    "session_info":      {},
    "h4_bias":           {},
    "h1_analysis":       {},
    "sweep":             {},
    "confluence":        {},
    "ai_decision":       {},
    "open_positions":    [],
    "today_trades":      [],
    "performance":       {},
    "last_scan":         None,
    "paper_mode":        False,
    "news_status":       {},
    "displacement":      {},
    "last_signal_time":  None,
    "last_score":        None,
}
_state_lock = threading.Lock()


def set_bot_active(flag=True):
    global _bot_active
    _bot_active = flag


def update_state(**kwargs):
    """Thread-safe state update called from the bot scan loop."""
    with _state_lock:
        _state.update(kwargs)


# ------------------------------------------------------------------
# FORMATTING HELPERS
# ------------------------------------------------------------------

def _pnl_style(val):
    if not val:
        return "white"
    return "bold green" if val > 0 else "bold red"


def _pnl_str(val, show_sign=True):
    """Return a colored Text for a dollar P&L value."""
    if val is None:
        return Text("N/A", style="dim")
    sign = "+" if val >= 0 and show_sign else ""
    return Text("%s$%s" % (sign, "{:,.2f}".format(abs(val))), style=_pnl_style(val))


def _bar(used, total, width=14):
    """Unicode block progress bar as a Text object."""
    if total is None or total <= 0 or used is None:
        return Text("░" * width + "  0%", style="dim")
    pct    = min(1.0, max(0.0, abs(used) / total))
    filled = int(pct * width)
    color  = "green" if pct < 0.6 else "yellow" if pct < 0.85 else "bold red"
    return Text("█" * filled + "░" * (width - filled) + "  %.0f%%" % (pct * 100), style=color)


def _dot(ok):
    return Text("● ", style="bold green" if ok else "bold red")


def _na():
    return Text("N/A", style="dim")


def _age_str(secs):
    if secs is None:
        return "missing"
    if secs < 60:
        return "%.0fs ago" % secs
    return "%.0fm ago" % (secs / 60)


# ------------------------------------------------------------------
# DATA LAYER — all reads wrapped in try/except, never raise
# ------------------------------------------------------------------

def _db_path():
    try:
        from config import DB_PATH
        return DB_PATH
    except Exception:
        return None


def _db_query(sql, params=()):
    """Safe SQLite read. Returns list of dicts or []."""
    try:
        db = _db_path()
        if not db or not os.path.exists(db):
            return []
        conn = sqlite3.connect(db, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        rows = conn.execute(sql, params).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    except Exception:
        return []


def _fetch_account_db():
    rows = _db_query(
        "SELECT * FROM account_state ORDER BY updated_at DESC LIMIT 1"
    )
    if rows:
        return rows[0]
    # Fall back to state.txt for balance/equity
    try:
        from config import BASE_DIR
        path = os.path.join(BASE_DIR, "shared", "account", "state.txt")
        result = {}
        if os.path.exists(path):
            with open(path) as f:
                for line in f:
                    k, _, v = line.strip().partition("=")
                    result[k.strip()] = v.strip()
            return {
                "balance":           float(result.get("balance", 50000)),
                "daily_pnl":         float(result.get("daily_pnl", 0)),
                "eval_total_pnl":    float(result.get("eval_total_pnl", 0) if "eval_total_pnl" in result else 0),
                "eval_days_traded":  int(result.get("eval_days_traded", 0) if "eval_days_traded" in result else 0),
                "eod_dd_floor":      float(result.get("eod_dd_floor", 48000)),
            }
    except Exception:
        pass
    return {}


def _fetch_today_trades():
    return _db_query(
        "SELECT * FROM trades WHERE date(entry_time) = date('now','localtime') ORDER BY entry_time"
    )


def _fetch_signal_activity():
    """Signal counts by grade for today."""
    rows = _db_query(
        """SELECT grade, COUNT(*) as total, SUM(trade_taken) as taken
             FROM signals
            WHERE date(timestamp) = date('now','localtime')
            GROUP BY grade"""
    )
    result = {}
    for r in rows:
        result[r["grade"]] = {"total": r["total"], "taken": r["taken"] or 0}
    return result


def _fetch_session_pnl():
    """P&L grouped by session from today's closed trades."""
    rows = _db_query(
        """SELECT session, COUNT(*) as cnt, SUM(pnl_dollars) as pnl
             FROM trades
            WHERE date(entry_time) = date('now','localtime')
              AND status = 'CLOSED'
            GROUP BY session"""
    )
    result = {}
    for r in rows:
        result[r["session"]] = {"cnt": r["cnt"], "pnl": r["pnl"] or 0.0}
    return result


def _read_nt8_state():
    """Parse shared/account/state.txt written by NinjaKingStrategy.cs."""
    try:
        from config import BASE_DIR
        path = os.path.join(BASE_DIR, "shared", "account", "state.txt")
        if not os.path.exists(path):
            return {}, None
        age = time.time() - os.path.getmtime(path)
        result = {}
        with open(path) as f:
            for line in f:
                if "=" in line:
                    k, _, v = line.strip().partition("=")
                    result[k.strip()] = v.strip()
        return result, age
    except Exception:
        return {}, None


def _fetch_live_data():
    """Read live prices and technicals from NT8 bridge CSV files."""
    d = {
        "price": 0.0, "price_mes": 0.0,
        "atr_m5": 0.0,
        "bias": "N/A", "strength": 0,
        "ema_aligned": False, "rsi_h4": 50.0,
        "vwap": 0.0, "vwap_dist": 0.0, "vwap_lbl": "N/A",
        "regime": "N/A",
        "bridge_age_secs": None, "bridge_ok": False,
        "mes_bridge_ok": False,
        "mnq_bar_count": 0, "mes_bar_count": 0,
        "in_zone": False, "zone_name": "INACTIVE",
        "minutes_until_next": 0, "next_zone_name": "NY_OPEN",
        "threshold": 90,
    }
    try:
        from data.session_filter import is_in_kill_zone
        kz = is_in_kill_zone()
        d["in_zone"]            = kz.get("in_zone", False)
        d["zone_name"]          = kz.get("zone_name", "INACTIVE")
        d["minutes_until_next"] = kz.get("minutes_until_next", 0)
        d["next_zone_name"]     = kz.get("next_zone_name", "NY_OPEN")
        d["threshold"]          = kz.get("threshold", 90)
    except Exception:
        pass

    try:
        from config import BASE_DIR
        # Support both old (m5.csv) and new (mnq_m5.csv) path
        for candidate in ("mnq_m5.csv", "m5.csv"):
            p = os.path.join(BASE_DIR, "shared", "candles", candidate)
            if os.path.exists(p):
                d["bridge_age_secs"] = time.time() - os.path.getmtime(p)
                d["bridge_ok"] = d["bridge_age_secs"] < 600
                break

        from data.nt8_reader import get_candles, get_candles_mes, is_mes_bridge_connected
        df_m5 = get_candles("M5", 200)
        df_h4 = get_candles("H4", 100)

        if not df_m5.empty:
            d["price"]          = float(df_m5["close"].iloc[-1])
            d["mnq_bar_count"]  = len(df_m5)
            from analysis.technical_indicators import (
                get_current_atr, calculate_vwap,
                get_vwap_distance, detect_market_regime,
            )
            d["atr_m5"]  = get_current_atr(df_m5, 14)
            vwap         = calculate_vwap(df_m5)
            d["vwap"]    = vwap
            if vwap > 0 and d["price"] > 0:
                vd, vl           = get_vwap_distance(d["price"], vwap)
                d["vwap_dist"]   = vd
                d["vwap_lbl"]    = vl
            d["regime"]  = detect_market_regime(df_m5)

        if not df_h4.empty:
            from analysis.technical_indicators import get_technical_context
            from analysis.h4_bias import calculate_h4_bias
            tech            = get_technical_context(df_h4, df_m5 if not df_m5.empty else None)
            h4              = calculate_h4_bias(df_h4, tech)
            d["bias"]       = h4.get("bias",        "N/A")
            d["strength"]   = h4.get("strength",    0)
            d["ema_aligned"] = h4.get("ema_aligned", False)
            d["rsi_h4"]     = tech.get("rsi_h4",    50.0)

        try:
            from config import MES_ENABLED
            if MES_ENABLED:
                df_mes = get_candles_mes("M5", 10)
                if not df_mes.empty:
                    d["price_mes"]    = float(df_mes["close"].iloc[-1])
                    d["mes_bar_count"] = len(df_mes)
                d["mes_bridge_ok"] = is_mes_bridge_connected()
        except Exception:
            pass

    except Exception as e:
        log.debug("_fetch_live_data: %s", e)

    return d


# ------------------------------------------------------------------
# SECTION BUILDERS
# ------------------------------------------------------------------

def _section(title, right=""):
    """Two-column Table styled as a boxed section with ├───┤ after the title row."""
    t = Table(box=box.SQUARE, show_header=False, expand=True, padding=(0, 1))
    t.add_column(style="dim", min_width=22, no_wrap=True)
    t.add_column(ratio=3)
    if right:
        t.add_row(Text(title, style="bold white"), Text(right, style="dim", justify="right"),
                  end_section=True)
    else:
        t.add_row(Text(title, style="bold white"), "", end_section=True)
    return t


def _build_header(account_id, paper_mode):
    paper_tag = "  [dim yellow][PAPER TRADING][/dim yellow]" if paper_mode else ""
    inner = Text(justify="center")
    inner.append("\nN I N J A K I N G   D A S H B O A R D  [crown]\n", style="bold white")
    inner.append("MFFU Evaluation — $50k" + ("  [PAPER]" if paper_mode else ""), style="dim")
    inner.append("\n")
    inner.append("Account: %s" % account_id, style="dim cyan")
    inner.append("\n")
    return Panel(inner, box=box.DOUBLE)


def _build_account(acct, compliance, now_et):
    t = _section("ACCOUNT STATUS", "Time: %s" % now_et)

    balance    = float(acct.get("balance",         50000.0))
    daily_pnl  = float(acct.get("daily_pnl",       0.0))
    eval_pnl   = float(acct.get("eval_total_pnl",  0.0))
    days_trd   = int(acct.get("eval_days_traded",  0))
    eod_floor  = float(acct.get("eod_dd_floor",    48000.0))
    daily_pct  = (daily_pnl / balance * 100) if balance else 0
    dd_head    = balance - eod_floor

    loss_used  = float(compliance.get("daily_loss_used",        0.0))
    consist_p  = float(compliance.get("consistency_pct_of_total", 0.0))
    consist_s  = str(compliance.get("consistency_level",        "OK"))

    consist_col = "bold green" if consist_s == "OK" \
        else "bold yellow" if "WARN" in consist_s else "bold red"

    pnl_t = Text()
    pnl_t.append("%s$%.2f" % ("+" if daily_pnl >= 0 else "", daily_pnl),
                 style=_pnl_style(daily_pnl))
    pnl_t.append("  (%+.2f%%)" % daily_pct, style="dim")

    loss_t = Text()
    loss_t.append("$%.0f / $800  " % loss_used)
    loss_t.append_text(_bar(loss_used, 800, 12))

    eval_t = Text()
    eval_t.append("$%.2f / $3,000  " % eval_pnl, style=_pnl_style(eval_pnl))
    eval_t.append_text(_bar(eval_pnl, 3000, 12))

    t.add_row("Balance:",        Text("$%s" % "{:,.2f}".format(balance), style="white"))
    t.add_row("Equity:",         Text("$%s" % "{:,.2f}".format(balance), style="white"))
    t.add_row("Daily P&L:",      pnl_t)
    t.add_row("Daily Loss Used:", loss_t)
    t.add_row("Eval P&L:",       eval_t)
    t.add_row("EOD DD Floor:",   Text("$%s   Headroom: $%s" % (
        "{:,.0f}".format(eod_floor),
        "{:,.0f}".format(max(0, dd_head))), style="white"))
    t.add_row("Days Traded:",    Text("%d / 10 minimum" % days_trd, style="white"))
    t.add_row("Consistency:",    Text("%.1f%% of cap   STATUS: %s" % (consist_p, consist_s),
                                      style=consist_col))
    return t


def _build_market(live, news):
    t = _section("MARKET")

    price     = live["price"]
    price_mes = live["price_mes"]
    atr       = live["atr_m5"]
    regime    = live["regime"]
    vwap      = live["vwap"]
    vwap_dist = live["vwap_dist"]
    vwap_lbl  = live["vwap_lbl"]
    bias      = live["bias"]
    strength  = live["strength"]
    ema_aln   = live["ema_aligned"]
    rsi_val   = live["rsi_h4"]
    zone      = live["zone_name"]
    zone_act  = live["in_zone"]
    mins_next = live["minutes_until_next"]
    next_zone = live["next_zone_name"]

    # Bias bar
    bias_col = "green" if bias == "BULLISH" else "red" if bias == "BEARISH" else "yellow"
    bias_t   = Text()
    bias_t.append("%-8s " % bias, style="bold " + bias_col)
    filled = min(12, int(strength / 100 * 12))
    bias_t.append("█" * filled + "░" * (12 - filled), style=bias_col)
    bias_t.append("  %d/100" % strength, style="dim")

    # RSI
    rsi_note = "bullish" if rsi_val >= 55 else "bearish" if rsi_val < 45 else "neutral"
    rsi_col  = "green"   if rsi_val >= 55 else "red"     if rsi_val < 45 else "yellow"
    ema_col  = "green" if ema_aln else "yellow"

    # VWAP
    vwap_t = Text()
    if vwap > 0:
        vwap_t.append("%.2f" % vwap, style="white")
        vwap_t.append("  Distance: %+.1fpts" % vwap_dist, style="dim")
        vlbl_col = "yellow" if "EXTENDED" in str(vwap_lbl).upper() \
            else "green" if "NEAR" in str(vwap_lbl).upper() else "white"
        vwap_t.append("  %s" % vwap_lbl, style=vlbl_col)
    else:
        vwap_t = Text("-- pre-session --", style="dim")

    # Session
    sess_t = Text()
    sess_t.append(zone, style="bold green" if zone_act else "dim")
    sess_t.append("  Next: %s in %dm" % (next_zone, mins_next), style="dim")

    # News
    news_bl = news.get("blackout", False)
    news_t  = Text()
    if news_bl:
        news_t.append("BLACKOUT: %s" % news.get("event_name", "?"), style="bold red")
    else:
        news_t.append("Clear", style="green")
    next_ev = news.get("next_event_name")
    if next_ev:
        news_t.append("  Next: %s in %dmin" % (next_ev, news.get("next_event_mins", 0) or 0),
                      style="dim")

    mnq_t = Text()
    if price > 0:
        mnq_t.append("%.2f" % price, style="bold white")
        mnq_t.append("  ATR: %.1fpts  Regime: %s" % (atr, regime), style="dim")
    else:
        mnq_t = Text("-- waiting for bridge --", style="dim")

    mes_t = Text()
    if price_mes > 0:
        mes_t.append("%.2f" % price_mes, style="bold white")
    else:
        mes_t = Text("-- bridge not connected --", style="dim")

    t.add_row("MNQ:",    mnq_t)
    t.add_row("MES:",    mes_t)
    t.add_row("VWAP:",   vwap_t)
    t.add_row("H4 Bias:", bias_t)
    t.add_row("H4 EMA:", Text("%s   RSI: %.1f (%s)" % (
        "ALIGNED" if ema_aln else "NOT ALIGNED", rsi_val, rsi_note),
        style=ema_col))
    t.add_row("Session:", sess_t)
    t.add_row("News:",    news_t)
    return t


def _build_structure(h1):
    t = _section("H1 STRUCTURE")
    if not _bot_active:
        t.add_row("", Text("-- Start bot to populate H1 structure analysis --", style="dim"))
        return t

    ob_cnt   = h1.get("ob_count",              0)
    ob_near  = h1.get("nearest_ob",            "")
    fvg_cnt  = h1.get("fvg_count",             0)
    unfvg    = h1.get("unfilled_fvg_count",    0)
    fvg_near = h1.get("nearest_fvg",           "")
    mes_ob   = h1.get("mes_ob_count",          0)
    mes_fvg  = h1.get("mes_fvg_count",         0)
    mes_unfvg = h1.get("mes_unfilled_fvg_count", 0)
    choch    = h1.get("choch_detected",        False)
    choch_t  = h1.get("choch_type",            "")

    ob_v = Text("%d found" % ob_cnt)
    if ob_near:
        ob_v.append("  (nearest: %s)" % ob_near, style="dim")

    fvg_v = Text("%d found" % fvg_cnt)
    if unfvg > 0:
        fvg_v.append("  (%d unfilled%s)" % (
            unfvg, (" at %s" % fvg_near) if fvg_near else ""), style="dim yellow")

    t.add_row("MNQ Order Blocks:",  ob_v)
    t.add_row("MNQ FVGs:",          fvg_v)
    t.add_row("MES Order Blocks:",  Text("%d found" % mes_ob))
    t.add_row("MES FVGs:",          Text("%d found  (%d unfilled)" % (mes_fvg, mes_unfvg)
                                         if mes_fvg else "0 found"))
    t.add_row("CHoCH:",             Text(
        ("%s (%s)" % ("Detected" if choch else "Not detected", choch_t)).strip("()").rstrip(),
        style="bold green" if choch else "dim"))
    return t


def _build_positions(positions, live):
    t = _section("OPEN POSITIONS (%d/3)" % len(positions))
    if not positions:
        t.add_row("", Text("No open positions", style="dim"))
        return t

    for p in positions:
        direction = p.get("direction", "?")
        contracts = p.get("contracts_current", 0)
        entry     = float(p.get("entry_price", 0))
        sl        = float(p.get("stop_loss", 0))
        tp1       = float(p.get("tp1", 0))
        tp2       = float(p.get("tp2", 0))
        unPnl     = float(p.get("unrealised_pnl", 0))
        pnl_r     = float(p.get("peak_profit_r", 0))
        instr     = str(p.get("instrument", "MNQ")).upper()
        cur       = live["price"] if instr == "MNQ" else live["price_mes"]

        dir_col = "bold green" if direction == "LONG" else "bold red"

        pos_t = Text()
        pos_t.append("%-5s " % direction, style=dir_col)
        pos_t.append("%s x%d" % (instr, contracts), style="white")
        pos_t.append("  Entry: %.2f" % entry, style="dim")
        pos_t.append("  SL: %.2f" % sl, style="dim red")
        if cur > 0:
            pos_t.append("  Current: %.2f" % cur, style="bold white")

        pnl_t = Text()
        pnl_t.append("Unrealized: ", style="dim")
        pnl_t.append_text(_pnl_str(unPnl))
        pnl_t.append("  (%+.1fR)" % pnl_r, style="dim")
        if tp1 > 0:
            pnl_t.append("  TP1 @ %.0f" % tp1, style="dim green")
        if tp2 > 0:
            pnl_t.append("  TP2 @ %.0f" % tp2, style="dim green")

        t.add_row("", pos_t)
        t.add_row("", pnl_t)
    return t


def _build_performance(trades_today, state_perf):
    t = _section("TODAY'S PERFORMANCE")

    wins    = [tr for tr in trades_today if float(tr.get("pnl_dollars") or 0) > 0]
    losses  = [tr for tr in trades_today if float(tr.get("pnl_dollars") or 0) < 0]
    total   = len(trades_today)
    wl_r    = float(len(wins)) / total * 100 if total > 0 else 0
    tot_pnl = sum(float(tr.get("pnl_dollars") or 0) for tr in trades_today)
    tot_r   = sum(float(tr.get("pnl_r")       or 0) for tr in trades_today)
    pnls    = [float(tr.get("pnl_dollars") or 0) for tr in trades_today]
    best    = max(pnls, default=None)
    worst   = min(pnls, default=None)
    w_pnls  = [float(tr.get("pnl_dollars") or 0) for tr in wins]
    l_pnls  = [float(tr.get("pnl_dollars") or 0) for tr in losses]
    avg_win = sum(w_pnls) / len(w_pnls) if w_pnls else None
    avg_los = sum(l_pnls) / len(l_pnls) if l_pnls else None
    pf      = (sum(w_pnls) / abs(sum(l_pnls))) if l_pnls and sum(l_pnls) != 0 else None
    consec  = int(state_perf.get("consecutive_losses", 0))

    wr_t = Text("%.1f%%" % wl_r,
                style="bold green" if wl_r >= 70 else "bold yellow" if wl_r >= 50 else "bold red") \
           if total > 0 else _na()

    tot_t = Text()
    if total > 0:
        tot_t.append("%s$%.2f" % ("+" if tot_pnl >= 0 else "", tot_pnl), style=_pnl_style(tot_pnl))
        tot_t.append("  (%+.2fR)" % tot_r, style="dim")
    else:
        tot_t = Text("$0.00", style="dim")

    t.add_row("Total Trades:",  Text(str(total), style="white"))
    t.add_row("Winners:",       Text("%d  (%.0f%%)" % (len(wins), wl_r)
                                     if total else "0", style="green" if wins else "dim"))
    t.add_row("Losers:",        Text("%d  (%.0f%%)" % (len(losses), 100 - wl_r)
                                     if total else "0", style="red" if losses else "dim"))
    t.add_row("Win Rate:",      wr_t)
    t.add_row("Total P&L:",     tot_t)
    t.add_row("Best Trade:",    _pnl_str(best)    if best    is not None else _na())
    t.add_row("Worst Trade:",   _pnl_str(worst)   if worst   is not None else _na())
    t.add_row("Avg Winner:",    _pnl_str(avg_win) if avg_win is not None else _na())
    t.add_row("Avg Loser:",     _pnl_str(avg_los) if avg_los is not None else _na())
    t.add_row("Profit Factor:", Text("%.2f" % pf if pf is not None else "N/A",
                                     style="bold green" if pf and pf > 1 else "dim"))
    t.add_row("Consecutive L:", Text(str(consec),
                                     style="bold red" if consec >= 2 else "white"))
    return t


def _build_signals(sig_activity, state):
    t = _section("SIGNAL ACTIVITY")

    total_scanned = sum(v.get("total", 0) for v in sig_activity.values())

    def _sig_row(label, grade, show_bar=False):
        data  = sig_activity.get(grade, {})
        cnt   = data.get("total", 0)
        val   = Text()
        val.append("%-4d" % cnt, style="white")
        if show_bar and total_scanned > 0:
            pct    = cnt / total_scanned
            filled = int(pct * 20)
            val.append("  " + "█" * filled + "░" * (20 - filled), style="dim")
            val.append("  %.0f%%" % (pct * 100), style="dim")
        return label, val

    t.add_row(*_sig_row("A+ Taken:",    "A+", show_bar=True))
    t.add_row(*_sig_row("A  Skipped:",  "A",  show_bar=True))
    t.add_row(*_sig_row("B  Filtered:", "B"))
    t.add_row(*_sig_row("C  Filtered:", "C"))
    t.add_row(*_sig_row("F  Rejected:", "F"))
    t.add_row("Total Scanned:", Text(str(total_scanned), style="white"))
    t.add_row("", "")
    t.add_row("Last Signal:",     Text(str(state.get("last_signal_time") or "N/A"), style="dim"))
    t.add_row("Last A+ Score:",   Text(str(state.get("last_score")        or "N/A"), style="dim"))
    t.add_row("Last AI Decision:", Text(str(state.get("ai_decision", {}).get("decision", "N/A")),
                                        style="dim"))
    return t


def _build_sessions(sess_pnl):
    t = _section("SESSION HISTORY (today)")
    for label, key in [("London",    "LONDON"),
                       ("PRE_NY",    "PRE_NY"),
                       ("NY Open",   "NY_OPEN"),
                       ("Afternoon", "AFTERNOON")]:
        data = sess_pnl.get(key, {})
        cnt  = data.get("cnt", 0)
        pnl  = data.get("pnl", 0.0)
        val  = Text()
        val.append("%d trades" % cnt, style="white")
        val.append("  P&L: ", style="dim")
        val.append_text(_pnl_str(pnl))
        t.add_row(label + ":", val)
    return t


def _build_bridge(live, nt8_state, nt8_age):
    t = _section("BRIDGE STATUS")

    mnq_ok  = live["bridge_ok"]
    mes_ok  = live["mes_bridge_ok"]
    age_s   = live["bridge_age_secs"]
    mnq_bars = live["mnq_bar_count"]
    mes_bars = live["mes_bar_count"]

    mnq_t = Text()
    mnq_t.append_text(_dot(mnq_ok))
    mnq_t.append("CONNECTED" if mnq_ok else "DISCONNECTED",
                 style="green" if mnq_ok else "bold red")
    if age_s is not None:
        mnq_t.append("  updated %s" % _age_str(age_s), style="dim")
    if mnq_bars > 0:
        mnq_t.append("  %d M5 bars" % mnq_bars, style="dim")

    mes_t = Text()
    mes_t.append_text(_dot(mes_ok))
    mes_t.append("CONNECTED" if mes_ok else "DISCONNECTED",
                 style="green" if mes_ok else "bold red")
    if mes_bars > 0:
        mes_t.append("  %d M5 bars" % mes_bars, style="dim")

    # NT8 Strategy: active if state.txt was written within 30 seconds
    nt8_ok  = nt8_age is not None and nt8_age < 30
    nt8_dir = nt8_state.get("direction", "FLAT")
    nt8_t   = Text()
    nt8_t.append_text(_dot(nt8_ok))
    nt8_t.append("ACTIVE" if nt8_ok else "NOT RUNNING",
                 style="green" if nt8_ok else "bold red")
    if nt8_ok:
        nt8_t.append("  (NinjaKingStrategy running)  Position: %s" % nt8_dir, style="dim")

    try:
        from config import CLAUDE_MODEL
        model = CLAUDE_MODEL
    except Exception:
        model = "claude-sonnet-4-6"

    t.add_row("MNQ Bridge:",    mnq_t)
    t.add_row("MES Bridge:",    mes_t)
    t.add_row("NT8 Strategy:",  nt8_t)
    t.add_row("AI Model:",      Text("%s  Ready" % model, style="dim"))
    return t


# ------------------------------------------------------------------
# RENDER
# ------------------------------------------------------------------

_refresh_count = 0


def generate_dashboard(next_refresh_et=None, interval=60):
    """Build and return a rich Group renderable for the full dashboard."""
    global _refresh_count
    _refresh_count += 1

    with _state_lock:
        s = dict(_state)

    now_et      = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%H:%M:%S %Z")
    live_data   = _fetch_live_data()
    acct        = _fetch_account_db()
    trades_td   = _fetch_today_trades()
    sig_act     = _fetch_signal_activity()
    sess_pnl    = _fetch_session_pnl()
    nt8_st, nt8_age = _read_nt8_state()

    compliance = s.get("compliance_status", {})
    h1         = s.get("h1_analysis",       {})
    positions  = s.get("open_positions",     [])
    perf       = s.get("performance",        {})
    news       = s.get("news_status",        {})

    try:
        from config import TRADOVATE_ACCOUNT_ID
        account_id = TRADOVATE_ACCOUNT_ID or "MFFUEVBLDR591073001"
    except Exception:
        account_id = "MFFUEVBLDR591073001"

    paper_mode = s.get("paper_mode", False)

    if next_refresh_et is not None:
        next_str = next_refresh_et.strftime("%H:%M:%S")
        footer_str = "Last refresh: %s  |  Next in %ds @ %s  |  Ctrl+C to exit" % (
            now_et, interval, next_str)
    else:
        footer_str = "Last refresh: %s  |  Refreshing in %ds  |  Ctrl+C to exit" % (
            now_et, interval)

    return Group(
        _build_header(account_id, paper_mode),
        _build_account(acct, compliance, now_et),
        _build_market(live_data, news),
        _build_structure(h1),
        _build_positions(positions, live_data),
        _build_performance(trades_td, perf),
        _build_signals(sig_act, s),
        _build_sessions(sess_pnl),
        _build_bridge(live_data, nt8_st, nt8_age),
        Text(footer_str, style="dim", justify="center"),
    )


# ------------------------------------------------------------------
# LOOP
# ------------------------------------------------------------------

def start(update_interval=None, stop_event=None):
    """
    In-place render loop using rich.live.Live.
    Blocks until stop_event is set or KeyboardInterrupt.
    update_interval is ignored — interval is determined adaptively.
    """
    log.info("Dashboard started (adaptive: 15s kill zone / 60s outside)")

    def _interval():
        try:
            from data.session_filter import is_in_kill_zone
            return 15 if is_in_kill_zone().get("in_zone", False) else 60
        except Exception:
            return 60

    interval = _interval()
    next_et  = datetime.now(pytz.utc).astimezone(EASTERN) + timedelta(seconds=interval)

    with Live(generate_dashboard(next_et, interval),
              screen=True, auto_refresh=False, console=console) as live_ctx:
        while True:
            # Sleep in short chunks so stop_event is checked promptly
            deadline = time.monotonic() + interval
            while time.monotonic() < deadline:
                if stop_event and stop_event.is_set():
                    return
                time.sleep(0.25)

            interval = _interval()
            next_et  = datetime.now(pytz.utc).astimezone(EASTERN) + timedelta(seconds=interval)
            try:
                live_ctx.update(generate_dashboard(next_et, interval))
                live_ctx.refresh()
            except Exception as exc:
                log.warning("Dashboard render error: %s", exc)


if __name__ == "__main__":
    if not RICH:
        print("ERROR: rich not installed.  Run:  pip install rich")
        sys.exit(1)
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        start()
    except KeyboardInterrupt:
        console.print(Text("\nDashboard stopped.", style="dim"))
