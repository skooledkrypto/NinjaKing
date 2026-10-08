"""
Performance Analytics for NinjaKing.
Reads trade history from SQLite and computes win rate, R, and breakdown metrics.
"""

import logging
import sqlite3
from datetime import datetime, date

import pytz

log     = logging.getLogger("ninjakng.performance")
EASTERN = pytz.timezone("America/New_York")


def _get_conn(db_path):
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _trade_pnl(t):
    """True total P&L for a trade: includes TP partial-leg dollars if present."""
    tp = t.get("total_pnl")
    if tp is not None:
        return float(tp)
    return float(t.get("pnl_dollars") or 0)


_CLOSED_TRADES_SQL = """
    SELECT t.*,
           COALESCE(t.pnl_dollars, 0.0) + COALESCE(p.tp_pnl, 0.0) AS total_pnl,
           COALESCE(p.tp_legs, '')                                   AS tp_legs
      FROM trades t
      LEFT JOIN (
            SELECT parent_trade_id,
                   SUM(pnl_dollars)            AS tp_pnl,
                   GROUP_CONCAT(leg_type, '+') AS tp_legs
              FROM trades
             WHERE status = 'PARTIAL_CLOSE'
               AND pnl_dollars IS NOT NULL
             GROUP BY parent_trade_id
      ) p ON p.parent_trade_id = t.trade_id
     WHERE t.status = 'CLOSED'
       AND t.prop_firm = 'TradeDay'
       AND (t.leg_type = 'FULL' OR t.leg_type IS NULL)
"""


def get_all_closed_trades(db_path):
    """Return all closed parent trades, each with total_pnl across all legs."""
    try:
        conn = _get_conn(db_path)
        c    = conn.cursor()
        c.execute(_CLOSED_TRADES_SQL + " ORDER BY t.entry_time ASC")
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows
    except Exception as e:
        log.error("get_all_closed_trades: %s", str(e))
        return []


def get_today_trades(db_path):
    """Return today's closed parent trades, each with total_pnl across all legs."""
    today = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")
    try:
        conn = _get_conn(db_path)
        c    = conn.cursor()
        c.execute(
            _CLOSED_TRADES_SQL + " AND t.entry_time LIKE ? ORDER BY t.entry_time ASC",
            ("%s%%" % today,),
        )
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows
    except Exception as e:
        log.error("get_today_trades: %s", str(e))
        return []


def _win_rate(trades):
    """Win rate W/(W+L) — uses true total P&L; breakevens excluded."""
    wins   = sum(1 for t in trades if _trade_pnl(t) > 0)
    losses = sum(1 for t in trades if _trade_pnl(t) < 0)
    total  = wins + losses
    if total == 0:
        return 0.0, wins, losses, 0
    return (wins / total) * 100, wins, losses, total


def compute_summary(trades):
    """
    Compute performance summary dict from a list of closed trade dicts.
    Uses total_pnl (all legs) for dollar totals and win/loss classification.
    """
    if not trades:
        return {
            "total_trades": 0, "wins": 0, "losses": 0, "breakevens": 0,
            "win_rate_pct": 0.0, "total_r": 0.0, "total_pnl_dollars": 0.0,
            "avg_win_r": 0.0, "avg_loss_r": 0.0, "profit_factor": 0.0,
            "max_consecutive_losses": 0, "aplus_taken": 0, "a_skipped": 0,
            "filtered": 0,
        }

    wins_list   = [t for t in trades if _trade_pnl(t) > 0]
    losses_list = [t for t in trades if _trade_pnl(t) < 0]
    bes_list    = [t for t in trades if _trade_pnl(t) == 0]

    win_rate_pct, wins, losses, total = _win_rate(trades)
    total_r    = sum(t.get("pnl_r") or 0 for t in trades)
    total_pnl  = sum(_trade_pnl(t)        for t in trades)
    avg_win_r  = (sum(t.get("pnl_r") or 0 for t in wins_list)   / len(wins_list))   if wins_list   else 0
    avg_loss_r = (sum(t.get("pnl_r") or 0 for t in losses_list) / len(losses_list)) if losses_list else 0

    gross_win  = sum(_trade_pnl(t) for t in wins_list)
    gross_loss = abs(sum(_trade_pnl(t) for t in losses_list))
    pf         = gross_win / gross_loss if gross_loss > 0 else (9999.0 if gross_win > 0 else 0.0)

    max_consec = 0
    current    = 0
    for t in trades:
        if _trade_pnl(t) < 0:
            current += 1
            max_consec = max(max_consec, current)
        else:
            current = 0

    return {
        "total_trades":           len(trades),
        "wins":                   wins,
        "losses":                 losses,
        "breakevens":             len(bes_list),
        "win_rate_pct":           round(win_rate_pct, 1),
        "total_r":                round(total_r, 2),
        "total_pnl_dollars":      round(total_pnl, 2),
        "avg_win_r":              round(avg_win_r, 2),
        "avg_loss_r":             round(avg_loss_r, 2),
        "profit_factor":          round(pf, 2),
        "max_consecutive_losses": max_consec,
        "aplus_taken":            len(trades),
        "a_skipped":              0,
        "filtered":               0,
    }


def compute_session_breakdown(trades):
    """Win rate by session (NY_OPEN / LONDON / AFTERNOON)."""
    sessions = {}
    for t in trades:
        sess = t.get("session") or "UNKNOWN"
        sessions.setdefault(sess, []).append(t)

    breakdown = {}
    for sess, grp in sessions.items():
        wr, w, l, total = _win_rate(grp)
        breakdown[sess] = {
            "trades":     len(grp),
            "win_rate":   round(wr, 1),
            "wins":       w,
            "losses":     l,
            "total_r":    round(sum(t.get("pnl_r") or 0 for t in grp), 2),
            "total_pnl":  round(sum(t.get("pnl_dollars") or 0 for t in grp), 2),
        }
    return breakdown


def compute_pattern_breakdown(trades):
    """Win rate by pattern type (OVERNIGHT_SWEEP / ORB)."""
    patterns = {}
    for t in trades:
        pt = t.get("pattern_type") or "UNKNOWN"
        patterns.setdefault(pt, []).append(t)

    breakdown = {}
    for pt, grp in patterns.items():
        wr, w, l, total = _win_rate(grp)
        breakdown[pt] = {
            "trades":   len(grp),
            "win_rate": round(wr, 1),
            "total_r":  round(sum(t.get("pnl_r") or 0 for t in grp), 2),
        }
    return breakdown


def compute_regime_breakdown(trades):
    """Win rate by market regime."""
    regimes = {}
    for t in trades:
        reg = t.get("market_regime") or "UNKNOWN"
        regimes.setdefault(reg, []).append(t)

    breakdown = {}
    for reg, grp in regimes.items():
        wr, w, l, total = _win_rate(grp)
        breakdown[reg] = {
            "trades":   len(grp),
            "win_rate": round(wr, 1),
        }
    return breakdown


def compute_full_analytics(db_path):
    """Return complete analytics dict for dashboard and report."""
    all_trades   = get_all_closed_trades(db_path)
    today_trades = get_today_trades(db_path)

    summary        = compute_summary(all_trades)
    session_bkdn   = compute_session_breakdown(all_trades)
    pattern_bkdn   = compute_pattern_breakdown(all_trades)
    regime_bkdn    = compute_regime_breakdown(all_trades)
    today_summary  = compute_summary(today_trades)

    return {
        "all_time":              summary,
        "today":                 today_summary,
        "session_breakdown":     session_bkdn,
        "pattern_breakdown":     pattern_bkdn,
        "regime_breakdown":      regime_bkdn,
        "trade_count_all":       len(all_trades),
        "trade_count_today":     len(today_trades),
        "today_trades":          today_trades,
    }
