"""
NinjaKing Live Dashboard — rich terminal UI, updates in place.

Run standalone:  python monitoring/dashboard.py
Also imported by start_ninjakng.py (bot calls update_state/set_bot_active,
but dashboard reads ALL data itself and works without the bot running).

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
# MINIMAL SHARED STATE  (bot may call update_state/set_bot_active —
# dashboard no longer depends on these but keeps the API intact)
# ------------------------------------------------------------------
_bot_active = False
_state = {}
_state_lock = threading.Lock()


def set_bot_active(flag=True):
    global _bot_active
    _bot_active = flag


def update_state(**kwargs):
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
    if val is None:
        return Text("N/A", style="dim")
    sign = "+" if val >= 0 and show_sign else ""
    return Text("%s$%s" % (sign, "{:,.2f}".format(abs(val))), style=_pnl_style(val))


def _bar(used, total, width=10):
    if total is None or total <= 0 or used is None:
        return Text("░" * width + " 0%", style="dim")
    pct    = min(1.0, max(0.0, abs(used) / total))
    filled = int(pct * width)
    color  = "green" if pct < 0.6 else "yellow" if pct < 0.85 else "bold red"
    return Text("█" * filled + "░" * (width - filled) + " %.0f%%" % (pct * 100), style=color)


def _dot(ok):
    return Text("● ", style="bold green" if ok else "bold red")


def _na():
    return Text("N/A", style="dim")


def _age_str(secs):
    if secs is None:
        return "?"
    if secs < 60:
        return "%.0fs ago" % secs
    return "%.0fm ago" % (secs / 60)


def _term_height():
    try:
        return os.get_terminal_size().lines
    except Exception:
        return 50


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


def _fetch_account():
    """Read account state: DB first, then state.txt fallback, then config."""
    rows = _db_query(
        "SELECT * FROM account_state ORDER BY updated_at DESC LIMIT 1"
    )
    if rows:
        return rows[0]

    try:
        from config import ACCOUNT_BALANCE as _cfg_balance, MAX_DD_FLOOR as _cfg_floor
    except Exception:
        _cfg_balance = 50000.0
        _cfg_floor   = 48000.0

    try:
        from config import BASE_DIR
        path = os.path.join(BASE_DIR, "shared", "account", "state.txt")
        if os.path.exists(path):
            result = {}
            with open(path) as f:
                for line in f:
                    k, _, v = line.strip().partition("=")
                    result[k.strip()] = v.strip()
            return {
                "balance":          float(result.get("balance",        _cfg_balance)),
                "daily_pnl":        float(result.get("daily_pnl",      0)),
                "eval_total_pnl":   float(result.get("eval_total_pnl", 0)),
                "eval_days_traded": int(result.get("eval_days_traded",  0)),
                "eod_dd_floor":     float(result.get("eod_dd_floor",   _cfg_floor)),
            }
    except Exception:
        pass
    return {"balance": _cfg_balance, "eod_dd_floor": _cfg_floor}


def _fetch_compliance():
    """Read TradeDay compliance status directly from DB."""
    try:
        from config import DB_PATH
        from execution.mffu_compliance import MFFUCompliance
        return MFFUCompliance(db_path=DB_PATH).get_status()
    except Exception:
        return {}


def _fetch_news():
    """Read current news blackout status directly."""
    try:
        from data.news_filter import is_news_blackout
        result = is_news_blackout()
        # handles both 2-tuple and 3-tuple return signatures
        if len(result) >= 3:
            blackout, event_name, mins_until = result[0], result[1], result[2]
        else:
            blackout, event_name = result[0], result[1]
            mins_until = 0
        return {
            "blackout":        blackout,
            "event_name":      event_name if blackout else None,
            "next_event_name": event_name if not blackout else None,
            "next_event_mins": mins_until if not blackout else 0,
        }
    except Exception:
        return {"blackout": False}


def _fetch_open_positions():
    """Read open trades from SQLite."""
    rows = _db_query(
        "SELECT * FROM trades WHERE status = 'OPEN' ORDER BY entry_time"
    )
    positions = []
    for row in rows:
        positions.append({
            "direction":         row.get("direction", "?"),
            "contracts_current": int(row.get("quantity", 0)),
            "entry_price":       float(row.get("entry_price", 0) or 0),
            "stop_loss":         float(row.get("stop_loss",   0) or 0),
            "tp1":               float(row.get("tp1",         0) or 0),
            "tp2":               float(row.get("tp2",         0) or 0),
            "unrealised_pnl":    0.0,   # computed in _build_positions using live price
            "peak_profit_r":     0.0,
            "instrument":        str(row.get("instrument", "MNQ")).upper(),
        })
    return positions


def _fetch_today_trades():
    # Exclude PARTIAL_CLOSE leg rows — each trade must appear exactly once.
    # total_pnl adds TP leg dollars so win/loss classification uses the true result.
    return _db_query("""
        SELECT t.*,
               COALESCE(t.pnl_dollars, 0.0) + COALESCE(p.tp_pnl, 0.0) AS total_pnl
          FROM trades t
          LEFT JOIN (
                SELECT parent_trade_id, SUM(pnl_dollars) AS tp_pnl
                  FROM trades
                 WHERE status = 'PARTIAL_CLOSE' AND pnl_dollars IS NOT NULL
                 GROUP BY parent_trade_id
          ) p ON p.parent_trade_id = t.trade_id
         WHERE date(t.entry_time) = date('now','localtime')
           AND t.status != 'PARTIAL_CLOSE'
         ORDER BY t.entry_time
    """)


def _fetch_signal_activity():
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
    # cnt: parent trades only (FULL/legacy CLOSED rows, not PARTIAL_CLOSE legs)
    # pnl: all legs summed (CLOSED + PARTIAL_CLOSE) for true session P&L
    rows = _db_query(
        """SELECT session,
                  SUM(CASE WHEN status = 'CLOSED'
                                AND (leg_type = 'FULL' OR leg_type IS NULL)
                           THEN 1 ELSE 0 END) AS cnt,
                  SUM(pnl_dollars) AS pnl
             FROM trades
            WHERE date(entry_time) = date('now','localtime')
              AND status IN ('CLOSED', 'PARTIAL_CLOSE')
              AND pnl_dollars IS NOT NULL
            GROUP BY session"""
    )
    result = {}
    for r in rows:
        result[r["session"]] = {"cnt": r["cnt"] or 0, "pnl": r["pnl"] or 0.0}
    return result


def _fetch_live_data():
    """
    Read all live market data directly from CSV files + analysis modules.
    Never depends on bot-pushed state.
    """
    d = {
        # Prices
        "price":             0.0,
        "price_mes":         0.0,
        "price_timestamp":   None,   # "HH:MM" of last bar (EDT)
        "price_mes_timestamp": None,
        # Technicals
        "atr_m5":       0.0,
        "bias":         "N/A",
        "strength":     0,
        "ema_aligned":  False,
        "rsi_h4":       50.0,
        "vwap":         0.0,
        "vwap_dist":    0.0,
        "vwap_lbl":     "N/A",
        "regime":       "N/A",
        # H1 structure (computed directly)
        "h1": {},
        # Bridge / NT8 status
        "bridge_age_secs":       None,
        "bridge_ok":             False,
        "bridge_status":         "OFF",      # OK / DELAYED / STALE / OFF
        "mes_bridge_ok":         False,
        "mes_bridge_status":     "OFF",
        "nt8_status":            "OFF",      # ACTIVE / CHECK NT8 / OFF
        "mnq_heartbeat_ok":  False,
        "mnq_heartbeat_age": None,
        "mes_heartbeat_ok":  False,
        "mes_heartbeat_age": None,
        "signals_active":        False,
        "mnq_bar_count":     0,
        "mes_bar_count":     0,
        # Session
        "in_zone":           False,
        "zone_name":         "INACTIVE",
        "minutes_until_next": 0,
        "next_zone_name":    "NY_OPEN",
        "threshold":         90,
    }

    # Session info
    try:
        from data.session_filter import is_in_kill_zone
        kz = is_in_kill_zone()
        d["in_zone"]             = kz.get("in_zone",            False)
        d["zone_name"]           = kz.get("zone_name",          "INACTIVE")
        d["minutes_until_next"]  = kz.get("minutes_until_next", 0)
        d["next_zone_name"]      = kz.get("next_zone_name",      "NY_OPEN")
        d["threshold"]           = kz.get("threshold",           90)
    except Exception:
        pass

    try:
        from config import BASE_DIR
        _now = time.time()

        # MNQ candle file → bridge status + NT8 infer
        for candidate in ("mnq_m5.csv", "m5.csv"):
            p = os.path.join(BASE_DIR, "shared", "candles", candidate)
            if os.path.exists(p):
                age = _now - os.path.getmtime(p)
                d["bridge_age_secs"] = age
                d["bridge_ok"]       = age < 600
                # Last-bar wall-clock time from file mtime
                last_bar_et = datetime.fromtimestamp(
                    _now - age, tz=pytz.utc).astimezone(EASTERN)
                d["price_timestamp"] = last_bar_et.strftime("%H:%M")
                if age < 600:
                    d["bridge_status"] = "OK"
                    d["nt8_status"]    = "ACTIVE"
                elif age < 1200:
                    d["bridge_status"] = "DELAYED"
                    d["nt8_status"]    = "ACTIVE"
                else:
                    d["bridge_status"] = "STALE"
                    d["nt8_status"]    = "CHECK NT8"
                break

        # Signals folder + per-instrument strategy heartbeats
        sig_dir = os.path.join(BASE_DIR, "shared", "signals")
        if os.path.isdir(sig_dir):
            d["signals_active"] = True
            for inst, ok_key, age_key in (
                ("MNQ", "mnq_heartbeat_ok", "mnq_heartbeat_age"),
                ("MES", "mes_heartbeat_ok", "mes_heartbeat_age"),
            ):
                hb_path = os.path.join(sig_dir, "strategy_heartbeat_%s.txt" % inst)
                if os.path.exists(hb_path):
                    hb_age = _now - os.path.getmtime(hb_path)
                    d[age_key] = hb_age
                    d[ok_key]  = hb_age <= 120

        from data.nt8_reader import get_candles, get_candles_mes, is_mes_bridge_connected

        df_m5 = get_candles("M5", 200)
        df_h4 = get_candles("H4", 100)
        df_h1 = get_candles("H1", 100)

        # M5 — price, ATR, VWAP, regime
        if not df_m5.empty:
            d["price"]         = float(df_m5["close"].iloc[-1])
            d["mnq_bar_count"] = len(df_m5)
            from analysis.technical_indicators import (
                get_current_atr, calculate_vwap,
                get_vwap_distance, detect_market_regime,
            )
            d["atr_m5"] = get_current_atr(df_m5, 14)
            vwap        = calculate_vwap(df_m5)
            d["vwap"]   = vwap
            if vwap > 0 and d["price"] > 0:
                vd, vl         = get_vwap_distance(d["price"], vwap)
                d["vwap_dist"] = vd
                d["vwap_lbl"]  = vl
            d["regime"] = detect_market_regime(df_m5)

        # H4 — bias, EMA, RSI
        tech = {}
        h4   = {}
        if not df_h4.empty:
            from analysis.technical_indicators import get_technical_context
            from analysis.h4_bias import calculate_h4_bias
            tech = get_technical_context(df_h4, df_m5 if not df_m5.empty else None)
            h4   = calculate_h4_bias(df_h4, tech)
            d["bias"]        = h4.get("bias",        "N/A")
            d["strength"]    = h4.get("strength",    0)
            d["ema_aligned"] = h4.get("ema_aligned", False)
            d["rsi_h4"]      = tech.get("rsi_h4",    50.0)

        # H1 — structure analysis (OBs, FVGs, CHoCH) — calculated directly
        if not df_h1.empty and h4:
            try:
                from analysis.h1_structure import analyse_h1_structure
                d["h1"] = analyse_h1_structure(df_h1, h4, tech)
            except Exception as _h1_err:
                log.debug("H1 structure error: %s", _h1_err)

        # MES
        try:
            from config import MES_ENABLED
            if MES_ENABLED:
                df_mes = get_candles_mes("M5", 10)
                if not df_mes.empty:
                    d["price_mes"]     = float(df_mes["close"].iloc[-1])
                    d["mes_bar_count"] = len(df_mes)
                mes_conn = is_mes_bridge_connected()
                d["mes_bridge_ok"] = mes_conn
                for mes_cand in ("mes_m5.csv",):
                    mp = os.path.join(BASE_DIR, "shared", "candles", mes_cand)
                    if os.path.exists(mp):
                        mes_age = _now - os.path.getmtime(mp)
                        last_mes_et = datetime.fromtimestamp(
                            _now - mes_age, tz=pytz.utc).astimezone(EASTERN)
                        d["price_mes_timestamp"] = last_mes_et.strftime("%H:%M")
                        if mes_age < 600:
                            d["mes_bridge_status"] = "OK"
                        elif mes_age < 1200:
                            d["mes_bridge_status"] = "DELAYED"
                        else:
                            d["mes_bridge_status"] = "STALE"
                        break
                else:
                    d["mes_bridge_status"] = "OK" if mes_conn else "OFF"
        except Exception:
            pass

    except Exception as e:
        log.debug("_fetch_live_data: %s", e)

    return d


# ------------------------------------------------------------------
# SECTION BUILDERS — compact layout ≤40 lines total
# ------------------------------------------------------------------

def _section(title, right=""):
    t = Table(box=box.SQUARE, show_header=False, expand=True, padding=(0, 1))
    t.add_column(style="dim", min_width=20, no_wrap=True)
    t.add_column(ratio=3)
    if right:
        t.add_row(Text(title, style="bold white"),
                  Text(right, style="dim", justify="right"),
                  end_section=True)
    else:
        t.add_row(Text(title, style="bold white"), "", end_section=True)
    return t


def _build_header(account_id, paper_mode, acct, compliance, now_et):
    balance         = float(acct.get("balance",          50000.0))
    daily_pnl       = float(acct.get("daily_pnl",        0.0))
    eval_pnl        = float(acct.get("eval_total_pnl",   0.0))
    days            = int(acct.get("eval_days_traded",   0))
    eod_dd_floor    = float(acct.get("eod_dd_floor",     48000.0))
    dd_cushion      = balance - eod_dd_floor
    loss_used       = float(compliance.get("daily_loss_used",          0.0))
    consist_s       = str(compliance.get("consistency_level",          "OK"))
    consist_p       = float(compliance.get("consistency_pct_of_total", 0.0))
    profitable_days = int(compliance.get("profitable_days_count",      0))
    payout_ok       = bool(compliance.get("qualified_for_payout",      False))

    mode_tag    = "[PAPER]" if paper_mode else "[LIVE]"
    daily_pct   = (daily_pnl / balance * 100) if balance else 0
    consist_col = "bold green" if consist_s == "OK" \
        else "bold yellow" if "WARN" in consist_s else "bold red"
    payout_col  = "bold green" if payout_ok else "dim yellow"

    inner = Text(justify="center")
    inner.append("N I N J A K I N G  %s  |  TradeDay FastPass EOD $50k  |  %s  |  Acct: %s\n" % (
        mode_tag, now_et, account_id), style="bold white")
    inner.append("Balance: $%s  " % "{:,.2f}".format(balance), style="white")
    inner.append("Daily: %s$%.2f (%.1f%%)  " % (
        "+" if daily_pnl >= 0 else "", daily_pnl, daily_pct),
        style=_pnl_style(daily_pnl))
    inner.append("Eval: %s$%.0f/$3,000  " % (
        "+" if eval_pnl >= 0 else "", eval_pnl),
        style=_pnl_style(eval_pnl))
    inner.append("Days: %d/3  " % days, style="white")
    inner.append("Profitable: %d/5" % profitable_days, style=payout_col)
    inner.append("\n")
    inner.append("Daily Loss: $%.0f/$800 " % loss_used)
    inner.append_text(_bar(loss_used, 800, 10))
    inner.append("   DD Floor: $%s  Cushion: " % "{:,.0f}".format(eod_dd_floor), style="dim")
    _cushion_col = "bold green" if dd_cushion > 500 else "bold yellow" if dd_cushion > 200 else "bold red"
    inner.append("$%s" % "{:,.0f}".format(dd_cushion), style=_cushion_col)
    inner.append("   Consistency: %.1f%%  " % consist_p)
    inner.append(consist_s, style=consist_col)

    return Panel(inner, box=box.DOUBLE)


def _build_market_h1(live, news):
    """MARKET + H1 STRUCTURE — 5 data rows, all computed directly."""
    t = _section("MARKET + STRUCTURE")

    price        = live["price"]
    price_ts     = live.get("price_timestamp")
    price_mes    = live["price_mes"]
    price_mes_ts = live.get("price_mes_timestamp")
    atr          = live["atr_m5"]
    regime       = live["regime"]
    bridge_st    = live["bridge_status"]

    # Row 1: Prices
    price_t = Text()
    if price > 0:
        price_t.append("MNQ: %.2f" % price, style="bold white")
        # Show last-bar time when data is not fresh (outside market hours)
        if bridge_st != "OK" and price_ts:
            price_t.append(" (last bar %s EDT)" % price_ts, style="dim yellow")
        if price_mes > 0:
            price_t.append("  MES: %.2f" % price_mes, style="white")
            if bridge_st != "OK" and price_mes_ts:
                price_t.append(" (last bar %s EDT)" % price_mes_ts, style="dim yellow")
        if atr > 0:
            price_t.append("  ATR: %.1fpts  Regime: %s" % (atr, regime), style="dim")
    else:
        price_t = Text("-- NT8 not connected --", style="dim")
    t.add_row("Prices:", price_t)

    # Row 2: VWAP
    vwap   = live["vwap"]
    vwap_t = Text()
    if vwap > 0:
        vwap_t.append("%.2f" % vwap, style="white")
        vwap_t.append("  dist: %+.1fpts" % live["vwap_dist"], style="dim")
        vlbl_col = "yellow" if "EXTENDED" in str(live["vwap_lbl"]).upper() \
            else "green" if "NEAR" in str(live["vwap_lbl"]).upper() else "white"
        vwap_t.append("  %s" % live["vwap_lbl"], style=vlbl_col)
    else:
        vwap_t = Text("-- pre-session --", style="dim")
    t.add_row("VWAP:", vwap_t)

    # Row 3: H4 Bias + EMA + RSI
    bias     = live["bias"]
    strength = live["strength"]
    ema_aln  = live["ema_aligned"]
    rsi_val  = live["rsi_h4"]
    bias_col = "green" if bias == "BULLISH" else "red" if bias == "BEARISH" else "yellow"
    rsi_lbl  = "bullish" if rsi_val >= 55 else "bearish" if rsi_val < 45 else "neutral"
    rsi_col  = "green"   if rsi_val >= 55 else "red"     if rsi_val < 45 else "yellow"
    ema_col  = "green" if ema_aln else "yellow"

    h4_t = Text()
    h4_t.append("H4: ", style="dim")
    h4_t.append("%s %d/100" % (bias, strength), style="bold " + bias_col)
    h4_t.append("  EMA: ", style="dim")
    h4_t.append("ALIGNED" if ema_aln else "NOT ALIGNED", style=ema_col)
    h4_t.append("  RSI: ", style="dim")
    h4_t.append("%.1f (%s)" % (rsi_val, rsi_lbl), style=rsi_col)
    t.add_row("Technicals:", h4_t)

    # Row 4: Session + News
    zone_act  = live["in_zone"]
    zone_name = live["zone_name"]
    mins_next = live["minutes_until_next"]
    next_zone = live["next_zone_name"]
    news_bl   = news.get("blackout", False)

    sess_t = Text()
    sess_t.append(zone_name, style="bold green" if zone_act else "dim")
    if not zone_act:
        sess_t.append("  Next: %s in %dm" % (next_zone, mins_next), style="dim")
    sess_t.append("   News: ", style="dim")
    if news_bl:
        sess_t.append("BLACKOUT: %s" % news.get("event_name", "?"), style="bold red")
    else:
        sess_t.append("Clear", style="green")
        next_ev = news.get("next_event_name")
        if next_ev:
            sess_t.append("  next: %s in %dm" % (
                next_ev, news.get("next_event_mins", 0) or 0), style="dim")
    t.add_row("Session:", sess_t)

    # Row 5: H1 Structure — calculated directly, always shown
    h1      = live.get("h1", {})
    ob_cnt  = h1.get("ob_count",           0)
    fvg_cnt = h1.get("fvg_count",          0)
    unfvg   = h1.get("unfilled_fvg_count", 0)
    choch   = h1.get("choch_detected",     False)
    choch_t = h1.get("choch_type",         "")

    h1_t = Text()
    if ob_cnt > 0 or fvg_cnt > 0 or choch:
        h1_t.append("OBs: %d  FVGs: %d" % (ob_cnt, fvg_cnt), style="white")
        if unfvg > 0:
            h1_t.append(" (%d unfilled)" % unfvg, style="dim yellow")
        h1_t.append("  CHoCH: ", style="dim")
        if choch:
            h1_t.append("Detected %s" % choch_t, style="bold green")
        else:
            h1_t.append("None", style="dim")
    elif price > 0:
        h1_t = Text("OBs: 0  FVGs: 0  CHoCH: None", style="dim")
    else:
        h1_t = Text("-- waiting for candle data --", style="dim")
    t.add_row("H1 Structure:", h1_t)

    return t


def _build_positions(positions, live):
    """Open positions — compute unrealized P&L from live price."""
    t = _section("POSITIONS (%d/3)" % len(positions))
    if not positions:
        t.add_row("", Text("No open positions", style="dim"))
        return t

    try:
        from config import MNQ_POINT_VALUE, MES_POINT_VALUE
    except Exception:
        MNQ_POINT_VALUE = 2.0
        MES_POINT_VALUE = 0.5

    for p in positions:
        direction = p.get("direction", "?")
        contracts = int(p.get("contracts_current", 0))
        entry     = float(p.get("entry_price", 0))
        sl        = float(p.get("stop_loss",   0))
        tp1       = float(p.get("tp1",         0))
        tp2       = float(p.get("tp2",         0))
        instr     = str(p.get("instrument", "MNQ")).upper()
        pv        = MNQ_POINT_VALUE if instr == "MNQ" else MES_POINT_VALUE
        cur       = live["price"] if instr == "MNQ" else live["price_mes"]

        # Compute unrealized P&L from live price
        if cur > 0 and entry > 0:
            pts = (cur - entry) if direction == "LONG" else (entry - cur)
            unPnl = pts * contracts * pv
            risk  = abs(entry - sl) if sl > 0 else 0
            pnl_r = (pts / risk) if risk > 0 else 0.0
        else:
            unPnl = 0.0
            pnl_r = 0.0

        dir_col = "bold green" if direction == "LONG" else "bold red"

        pos_t = Text()
        pos_t.append("%-5s %s x%d" % (direction, instr, contracts), style=dir_col)
        pos_t.append("  Entry: %.2f  SL: %.2f" % (entry, sl), style="dim")
        if cur > 0:
            pos_t.append("  Current: %.2f" % cur, style="bold white")

        pnl_t = Text()
        pnl_t.append("Unrealized: ")
        pnl_t.append_text(_pnl_str(unPnl))
        pnl_t.append("  %+.1fR" % pnl_r, style="dim")
        if tp1 > 0:
            pnl_t.append("  TP1@%.0f" % tp1, style="dim green")
        if tp2 > 0:
            pnl_t.append("  TP2@%.0f" % tp2, style="dim green")

        t.add_row("", pos_t)
        t.add_row("", pnl_t)
    return t


def _build_performance(trades_today, sig_activity, sess_pnl):
    """TODAY — performance + signals + sessions in 4 rows."""
    t = _section("TODAY")

    def _tpnl(tr):
        """True trade P&L: total_pnl (all legs) if present, else pnl_dollars."""
        tp = tr.get("total_pnl")
        return float(tp if tp is not None else (tr.get("pnl_dollars") or 0))

    wins    = [tr for tr in trades_today if _tpnl(tr) > 0]
    losses  = [tr for tr in trades_today if _tpnl(tr) < 0]
    total   = len(trades_today)
    wl_r    = float(len(wins)) / total * 100 if total > 0 else 0
    tot_pnl = sum(_tpnl(tr) for tr in trades_today)
    tot_r   = sum(float(tr.get("pnl_r") or 0) for tr in trades_today)
    pnls    = [_tpnl(tr) for tr in trades_today]
    best    = max(pnls, default=None)
    worst   = min(pnls, default=None)
    w_pnls  = [_tpnl(tr) for tr in wins]
    l_pnls  = [_tpnl(tr) for tr in losses]
    pf      = (sum(w_pnls) / abs(sum(l_pnls))) if l_pnls and sum(l_pnls) != 0 else None

    # Consecutive losses from tail of today's trades
    consec = 0
    for tr in reversed(trades_today):
        if _tpnl(tr) < 0:
            consec += 1
        else:
            break

    # Row 1: summary
    trades_t = Text()
    trades_t.append("Trades: %d  " % total, style="white")
    trades_t.append("%dW %dL  " % (len(wins), len(losses)),
                    style="green" if wins else "dim")
    trades_t.append("WR: ")
    if total > 0:
        wr_col = "bold green" if wl_r >= 70 else "bold yellow" if wl_r >= 50 else "bold red"
        trades_t.append("%.0f%%  " % wl_r, style=wr_col)
    else:
        trades_t.append("N/A  ", style="dim")
    trades_t.append("P&L: ")
    trades_t.append_text(_pnl_str(tot_pnl))
    trades_t.append("  %+.2fR" % tot_r, style="dim")
    if pf is not None:
        trades_t.append("  PF: %.2f" % pf, style="bold green" if pf > 1 else "dim")
    if consec >= 2:
        trades_t.append("  Consec L: %d" % consec, style="bold red")
    t.add_row("Performance:", trades_t)

    # Row 2: best/worst
    bw_t = Text()
    bw_t.append("Best: ")
    bw_t.append_text(_pnl_str(best)  if best  is not None else _na())
    bw_t.append("  Worst: ")
    bw_t.append_text(_pnl_str(worst) if worst is not None else _na())
    if w_pnls:
        bw_t.append("  Avg Win: ")
        bw_t.append_text(_pnl_str(sum(w_pnls) / len(w_pnls)))
    if l_pnls:
        bw_t.append("  Avg Loss: ")
        bw_t.append_text(_pnl_str(sum(l_pnls) / len(l_pnls)))
    t.add_row("Win/Loss:", bw_t)

    # Row 3: signal activity
    total_scanned = sum(v.get("total", 0) for v in sig_activity.values())
    aplus  = sig_activity.get("A+", {}).get("total", 0)
    a_skip = sig_activity.get("A",  {}).get("total", 0)
    b_cnt  = sig_activity.get("B",  {}).get("total", 0)
    c_cnt  = sig_activity.get("C",  {}).get("total", 0)
    f_cnt  = sig_activity.get("F",  {}).get("total", 0)

    sig_t = Text()
    sig_t.append("A+ taken: %d  " % aplus, style="bold green" if aplus else "dim")
    sig_t.append("A skipped: %d  " % a_skip, style="yellow" if a_skip else "dim")
    sig_t.append("B/C/F filtered: %d  " % (b_cnt + c_cnt + f_cnt), style="dim")
    sig_t.append("Total scanned: %d" % total_scanned, style="dim")
    t.add_row("Signals:", sig_t)

    # Row 4: session P&L
    sess_t = Text()
    for label, key in [("London", "LONDON"), ("PRE_NY", "PRE_NY"),
                       ("NY", "NY_OPEN"), ("PM", "AFTERNOON")]:
        data = sess_pnl.get(key, {})
        cnt  = data.get("cnt", 0)
        pnl  = data.get("pnl", 0.0)
        if cnt > 0:
            sess_t.append("%s: " % label, style="dim")
            sess_t.append_text(_pnl_str(pnl))
            sess_t.append("(%dT)  " % cnt, style="dim")
        else:
            sess_t.append("%s: --  " % label, style="dim")
    t.add_row("Sessions:", sess_t)

    return t


def _build_bridge(live):
    """Bridge + NT8 strategy + AI — 2 data rows."""
    t = _section("BRIDGE + AI")

    mnq_status   = live["bridge_status"]
    mes_status   = live["mes_bridge_status"]
    nt8_status   = live["nt8_status"]
    age_s        = live["bridge_age_secs"]
    sig_active   = live["signals_active"]
    mnq_hb_ok    = live["mnq_heartbeat_ok"]
    mnq_hb_age   = live["mnq_heartbeat_age"]
    mes_hb_ok    = live["mes_heartbeat_ok"]
    mes_hb_age   = live["mes_heartbeat_age"]

    _COL = {
        "OK":        "bold green",
        "DELAYED":   "bold yellow",
        "STALE":     "bold red",
        "OFF":       "bold red",
        "ACTIVE":    "bold green",
        "CHECK NT8": "bold yellow",
    }

    try:
        from config import CLAUDE_MODEL
        model = CLAUDE_MODEL
    except Exception:
        model = "claude-sonnet-4-6"

    row = Text()
    row.append_text(_dot(mnq_status == "OK"))
    row.append("MNQ %s" % mnq_status, style=_COL.get(mnq_status, "white"))
    if age_s is not None:
        row.append(" (%s)" % _age_str(age_s), style="dim")
    row.append("   ")
    row.append_text(_dot(mes_status == "OK"))
    row.append("MES %s" % mes_status, style=_COL.get(mes_status, "white"))
    row.append("   ")
    row.append_text(_dot(nt8_status == "ACTIVE"))
    row.append("NT8 %s" % nt8_status, style=_COL.get(nt8_status, "white"))
    if sig_active:
        row.append(" (signals ready)", style="dim")
    row.append("   AI: %s  Ready" % model, style="dim")

    t.add_row("Status:", row)

    def _hb_part(label, ok, age):
        part = Text()
        part.append_text(_dot(ok))
        if ok:
            part.append("%s LIVE" % label, style="bold green")
            if age is not None:
                part.append(" (%s)" % _age_str(age), style="dim")
        elif age is not None:
            part.append("%s DEAD" % label, style="bold red")
            part.append(" — last hb %s — CHECK NT8!" % _age_str(age), style="bold red")
        else:
            part.append("%s DEAD" % label, style="bold red")
            part.append(" — no heartbeat — CHECK NT8!", style="bold red")
        return part

    strat_row = Text()
    strat_row.append_text(_hb_part("MNQ", mnq_hb_ok, mnq_hb_age))
    strat_row.append("   ")
    strat_row.append_text(_hb_part("MES", mes_hb_ok, mes_hb_age))

    t.add_row("Strategy:", strat_row)
    return t


# ------------------------------------------------------------------
# COMPACT MODE (terminal height < 50)
# ------------------------------------------------------------------

def _build_compact(acct, compliance, live, positions, trades_today,
                   sig_activity, paper_mode, now_et):
    """Plain-text compact view for small terminals — ~8 lines."""
    balance      = float(acct.get("balance",        50000.0))
    daily_pnl    = float(acct.get("daily_pnl",      0.0))
    eval_pnl     = float(acct.get("eval_total_pnl", 0.0))
    eod_dd_floor = float(acct.get("eod_dd_floor",   48000.0))
    dd_cushion   = balance - eod_dd_floor
    loss_used    = float(compliance.get("daily_loss_used", 0.0))
    bias      = live["bias"]
    strength  = live["strength"]
    zone      = live["zone_name"]
    zone_act  = live["in_zone"]
    price     = live["price"]
    price_ts  = live.get("price_timestamp")
    mins_next = live["minutes_until_next"]
    next_zone = live["next_zone_name"]
    mnq_st    = live.get("bridge_status", "OFF")
    mes_st    = live.get("mes_bridge_status", "OFF")
    nt8_st    = live.get("nt8_status", "OFF")

    total   = len(trades_today)
    wins    = sum(1 for tr in trades_today if float(tr.get("pnl_dollars") or 0) > 0)
    tot_pnl = sum(float(tr.get("pnl_dollars") or 0) for tr in trades_today)
    aplus   = sig_activity.get("A+", {}).get("total", 0)

    mode_tag = "[PAPER]" if paper_mode else "[LIVE]"
    bias_col = "green" if bias == "BULLISH" else "red" if bias == "BEARISH" else "yellow"

    t = Text()
    t.append("NINJAKING %s  |  TradeDay FastPass  |  %s\n" % (mode_tag, now_et), style="bold white")
    t.append("Balance: $%s  " % "{:,.2f}".format(balance))
    t.append("Daily: %s$%.2f  " % ("+" if daily_pnl >= 0 else "", daily_pnl),
             style=_pnl_style(daily_pnl))
    t.append("Loss: $%.0f/$800  " % loss_used)
    t.append("Eval: %s$%.0f/$3,000\n" % ("+" if eval_pnl >= 0 else "", eval_pnl),
             style=_pnl_style(eval_pnl))
    _cushion_col = "bold green" if dd_cushion > 500 else "bold yellow" if dd_cushion > 200 else "bold red"
    t.append("DD Floor: $%s  Cushion: " % "{:,.0f}".format(eod_dd_floor), style="dim")
    t.append("$%s\n" % "{:,.0f}".format(dd_cushion), style=_cushion_col)

    t.append("H4: ")
    t.append("%s %d" % (bias, strength), style="bold " + bias_col)
    t.append("  |  Session: ")
    t.append(zone, style="bold green" if zone_act else "dim")
    if not zone_act:
        t.append(" (next %s in %dm)" % (next_zone, mins_next), style="dim")
    if price > 0:
        t.append("  |  MNQ: %.2f" % price)
        if mnq_st != "OK" and price_ts:
            t.append(" (last bar %s EDT)" % price_ts, style="dim yellow")
        t.append("\n")
    else:
        t.append("  |  MNQ: --\n")

    if positions:
        for p in positions:
            d   = p.get("direction", "?")
            c   = p.get("contracts_current", 0)
            ep  = float(p.get("entry_price", 0))
            ins = str(p.get("instrument", "MNQ")).upper()
            t.append("POSITION: %s %s x%d @ %.0f\n" % (d, ins, c, ep),
                     style="bold green" if d == "LONG" else "bold red")
    else:
        t.append("No open positions\n", style="dim")

    t.append("Today: %dW %dL  " % (wins, total - wins))
    t.append("%s$%.2f  " % ("+" if tot_pnl >= 0 else "", tot_pnl),
             style=_pnl_style(tot_pnl))
    t.append("A+: %d  " % aplus)
    t.append("MNQ:%s MES:%s NT8:%s" % (mnq_st, mes_st, nt8_st),
             style="green" if mnq_st == "OK" else
             "bold yellow" if mnq_st == "DELAYED" else "bold red")

    return Panel(t, box=box.SQUARE)


# ------------------------------------------------------------------
# RENDER
# ------------------------------------------------------------------

_refresh_count = 0


def generate_dashboard(next_refresh_et=None, interval=60):
    """Build full dashboard renderable — reads all data directly."""
    global _refresh_count
    _refresh_count += 1

    now_et     = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%H:%M:%S %Z")
    live_data  = _fetch_live_data()
    acct       = _fetch_account()
    trades_td  = _fetch_today_trades()
    sig_act    = _fetch_signal_activity()
    sess_pnl   = _fetch_session_pnl()
    compliance = _fetch_compliance()
    news       = _fetch_news()
    positions  = _fetch_open_positions()

    try:
        from config import PAPER_TRADING
        paper_mode = PAPER_TRADING
    except Exception:
        paper_mode = _state.get("paper_mode", False)

    try:
        from config import PROP_FIRM_ACCOUNT, PROP_FIRM
        account_id = PROP_FIRM_ACCOUNT or ("%s" % PROP_FIRM)
    except Exception:
        account_id = "TradeDay"

    if next_refresh_et is not None:
        next_str   = next_refresh_et.strftime("%H:%M:%S")
        footer_str = "Refreshed: %s  |  Next in %ds @ %s  |  Ctrl+C to exit" % (
            now_et, interval, next_str)
    else:
        footer_str = "Refreshed: %s  |  Next in %ds  |  Ctrl+C to exit" % (now_et, interval)

    term_h = _term_height()

    if term_h < 50:
        return _build_compact(
            acct, compliance, live_data, positions,
            trades_td, sig_act, paper_mode, now_et,
        )

    return Group(
        _build_header(account_id, paper_mode, acct, compliance, now_et),
        _build_market_h1(live_data, news),
        _build_positions(positions, live_data),
        _build_performance(trades_td, sig_act, sess_pnl),
        _build_bridge(live_data),
        Text(footer_str, style="dim", justify="center"),
    )


# ------------------------------------------------------------------
# LOOP
# ------------------------------------------------------------------

def start(update_interval=None, stop_event=None):
    """
    In-place render loop using rich.live.Live.
    Blocks until stop_event is set or KeyboardInterrupt.
    """
    log.info("Dashboard started (15s kill zone / 60s outside)")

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
