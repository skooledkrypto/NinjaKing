"""
NinjaKing Trade Journal — permanent CSV record of every live trade.

Standalone viewer:
  python monitoring/trade_journal.py

Write from code:
  from monitoring.trade_journal import log_trade
  log_trade({...})

CSV path: logs/trade_journal.csv
"""

import csv
import os
import sys
from datetime import datetime

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

JOURNAL_PATH = os.path.join(PROJECT_ROOT, "logs", "trade_journal.csv")

COLUMNS = [
    "date", "time", "instrument", "direction",
    "contracts", "entry_price", "exit_price",
    "stop_loss", "tp1", "tp2", "tp3",
    "pnl_dollars", "pnl_r", "result",
    "score", "ai_confidence", "ai_reasoning",
    "session", "pattern_type", "sweep_level",
    "vwap_distance", "h4_bias", "h1_obs",
    "exit_reason", "notes",
]


def _ensure_file():
    os.makedirs(os.path.dirname(JOURNAL_PATH), exist_ok=True)
    if not os.path.exists(JOURNAL_PATH):
        with open(JOURNAL_PATH, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(COLUMNS)


def log_trade(data: dict):
    """
    Append one trade row to the journal CSV.
    All keys are optional — missing fields are written as empty strings.
    data keys match COLUMNS above.
    """
    _ensure_file()
    row = [str(data.get(col, "") or "") for col in COLUMNS]
    with open(JOURNAL_PATH, "a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow(row)


def get_trades() -> list:
    """Return all journal rows as a list of dicts."""
    _ensure_file()
    rows = []
    with open(JOURNAL_PATH, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(dict(row))
    return rows


# ------------------------------------------------------------------
# CLI VIEWER
# ------------------------------------------------------------------

def _fmt(val, width, align="<"):
    s = str(val) if val is not None else ""
    if align == ">":
        return s[:width].rjust(width)
    return s[:width].ljust(width)


def _pnl_color(val_str):
    try:
        v = float(val_str)
        if v > 0:
            return "\033[32m"   # green
        if v < 0:
            return "\033[31m"   # red
    except (ValueError, TypeError):
        pass
    return ""


RESET = "\033[0m"
BOLD  = "\033[1m"
RED   = "\033[31m"
GREEN = "\033[32m"
DIM   = "\033[2m"
YELLOW = "\033[33m"


def print_journal():
    trades = get_trades()

    print()
    print(BOLD + "  NINJAKING TRADE JOURNAL" + RESET)
    print(DIM + "  %s" % JOURNAL_PATH + RESET)
    print()

    if not trades:
        print(DIM + "  No trades recorded yet." + RESET)
        print()
        return

    # Header
    hdr = (
        _fmt("DATE",      10) + "  " +
        _fmt("TIME",       5) + "  " +
        _fmt("INSTR",      4) + "  " +
        _fmt("DIR",        5) + "  " +
        _fmt("QTY",        3, ">") + "  " +
        _fmt("ENTRY",      8, ">") + "  " +
        _fmt("EXIT",       8, ">") + "  " +
        _fmt("STOP",       8, ">") + "  " +
        _fmt("P&L $",      8, ">") + "  " +
        _fmt("P&L R",      6, ">") + "  " +
        _fmt("RESULT",     6) + "  " +
        _fmt("SCORE",      5, ">") + "  " +
        _fmt("AI%",        4, ">") + "  " +
        _fmt("SESSION",   10) + "  " +
        _fmt("PATTERN",   10) + "  " +
        _fmt("EXIT_RSN",  10) + "  " +
        _fmt("NOTES",     45)
    )
    sep = "-" * len(hdr)

    print(BOLD + "  " + hdr + RESET)
    print("  " + sep)

    wins = 0
    losses = 0
    total_pnl = 0.0
    total_r   = 0.0

    for t in trades:
        result    = t.get("result", "")
        pnl_str   = t.get("pnl_dollars", "")
        r_str     = t.get("pnl_r", "")
        col       = _pnl_color(pnl_str)
        dir_col   = GREEN if t.get("direction") == "LONG" else RED

        try:
            total_pnl += float(pnl_str)
        except (ValueError, TypeError):
            pass
        try:
            total_r += float(r_str)
        except (ValueError, TypeError):
            pass

        if result == "WIN":
            wins += 1
        elif result == "LOSS":
            losses += 1

        ai_pct = t.get("ai_confidence", "")
        try:
            ai_pct = "%.0f" % float(ai_pct)
        except (ValueError, TypeError):
            pass

        line = (
            _fmt(t.get("date", ""),           10) + "  " +
            _fmt(t.get("time", ""),             5) + "  " +
            _fmt(t.get("instrument", ""),       4) + "  " +
            dir_col + _fmt(t.get("direction", ""), 5) + RESET + "  " +
            _fmt(t.get("contracts", ""),        3, ">") + "  " +
            _fmt(t.get("entry_price", ""),      8, ">") + "  " +
            _fmt(t.get("exit_price", ""),       8, ">") + "  " +
            _fmt(t.get("stop_loss", ""),        8, ">") + "  " +
            col + _fmt(pnl_str,                 8, ">") + RESET + "  " +
            col + _fmt(r_str,                   6, ">") + RESET + "  " +
            col + _fmt(result,                  6) + RESET + "  " +
            _fmt(t.get("score", ""),            5, ">") + "  " +
            _fmt(ai_pct,                        4, ">") + "  " +
            _fmt(t.get("session", ""),         10) + "  " +
            _fmt(t.get("pattern_type", ""),    10) + "  " +
            _fmt(t.get("exit_reason", ""),     10) + "  " +
            _fmt(t.get("notes", ""),           45)
        )
        print("  " + line)

    print("  " + sep)

    # Summary row
    total = wins + losses
    wr    = (wins / total * 100) if total > 0 else 0.0
    pnl_col = GREEN if total_pnl >= 0 else RED

    print()
    print(BOLD + "  SUMMARY" + RESET)
    print("  Trades:    %d  (%dW / %dL)" % (total, wins, losses))
    print("  Win rate:  %.1f%%" % wr)
    print("  Total P&L: " + pnl_col + "$%.2f" % total_pnl + RESET)
    print("  Total R:   " + pnl_col + "%+.2fR" % total_r + RESET)
    if total > 0:
        print("  Avg P&L:   " + pnl_col + "$%.2f" % (total_pnl / total) + RESET)
        print("  Avg R:     %+.2fR" % (total_r / total))
    print()


if __name__ == "__main__":
    print_journal()
