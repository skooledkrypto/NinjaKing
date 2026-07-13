"""
mcl_digest.py -- morning DIGEST for the MCL sweep bot. Run it after an overnight
session to see, in ONE screen, what the bot and the NT8 bridge actually did.

Why this exists (2026-07-13): the bot ran overnight and took zero trades. The console
was flooded with per-cycle indicator prints, so nothing useful was visible, and the
root cause (the NT8 MCL chart was exporting 1-MINUTE bars into mcl_m5.csv, so the
M5-validated sweep edge ran on the wrong bar scale) was invisible. This digest reads
the shared bridge files + the trade journal and reports health, data sanity, sessions
covered, and trades -- so a silent no-trade night is explainable at a glance.

It READS ONLY. It never trades, never writes signals. Safe to run anytime.

Usage:  python mcl_digest.py

ASCII only, os.path, heavy comments (Connor is learning).
"""
import os
import sys
import time
import sqlite3
from datetime import datetime

import pandas as pd
import pytz

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJECT_ROOT)

import config

EASTERN = pytz.timezone("America/New_York")
INSTR   = "MCL"

# Kill-zone windows (ET minutes-from-midnight) -- kept in sync with strategy_research.py.
KILL_ZONES = [
    ("LONDON",    3 * 60,        5 * 60),
    ("PRE_NY",    6 * 60 + 30,   9 * 60 + 30),
    ("NY_OPEN",   9 * 60 + 30,  11 * 60 + 30),
    ("AFTERNOON", 13 * 60 + 30, 15 * 60 + 30),
]


def _now_et():
    return datetime.now(pytz.utc).astimezone(EASTERN)


def _p(*parts):
    return os.path.join(config.BASE_DIR, *parts)


def _age(path):
    """Seconds since file was last modified, or None if missing."""
    if not os.path.exists(path):
        return None
    return time.time() - os.path.getmtime(path)


def _fmt_age(secs):
    if secs is None:
        return "MISSING"
    if secs < 90:
        return "%.0fs ago" % secs
    if secs < 5400:
        return "%.0fm ago" % (secs / 60.0)
    return "%.1fh ago" % (secs / 3600.0)


def _read_kv(path):
    """Read a key=value NT8 text file into a dict (utf-8-sig strips the BOM)."""
    out = {}
    if not os.path.exists(path):
        return out
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            for line in f:
                if "=" in line:
                    k, _, v = line.partition("=")
                    out[k.strip()] = v.strip()
    except Exception:
        pass
    return out


def _hr(title):
    print("\n" + "-" * 66)
    print(title)
    print("-" * 66)


def _bridge_section():
    _hr("1) BRIDGE HEALTH (is NT8 alive and talking?)")
    hb   = _p("shared", "signals", "strategy_heartbeat_%s.txt" % INSTR)
    onb  = _p("shared", "signals", "onbar_heartbeat_%s.txt" % INSTR)
    state = _p("shared", "account", "state_%s.txt" % INSTR)
    bal  = _p("shared", "account", "account_balance.txt")
    hb_txt = ""
    if os.path.exists(hb):
        try:
            with open(hb, "r", encoding="utf-8-sig") as f:
                hb_txt = f.read().strip()
        except Exception:
            pass
    print("  strategy heartbeat : %-12s  %s" % (_fmt_age(_age(hb)), hb_txt))
    print("  on-bar heartbeat   : %-12s" % _fmt_age(_age(onb)))
    print("  state_%s.txt       : %s" % (INSTR, _fmt_age(_age(state))))
    print("  account_balance.txt: %s" % _fmt_age(_age(bal)))
    hb_age = _age(hb)
    if hb_age is None or hb_age > 600:
        print("  >> WARNING: strategy heartbeat stale/missing -- NT8 side was NOT running.")
    else:
        print("  >> OK: NT8 bridge was live within the last 10 minutes.")


def _data_section():
    """The section that would have caught last night: is the M5 feed REALLY 5-minute?"""
    _hr("2) DATA SANITY (is the M5 feed actually 5-minute bars?)")
    m5 = _p("shared", "candles", "%s_m5.csv" % INSTR.lower())
    h1 = _p("shared", "candles", "%s_h1.csv" % INSTR.lower())
    h4 = _p("shared", "candles", "%s_h4.csv" % INSTR.lower())
    for label, path, want in (("M5", m5, 5.0), ("H1", h1, 60.0), ("H4", h4, 240.0)):
        if not os.path.exists(path):
            print("  %s: MISSING (%s)" % (label, path))
            continue
        try:
            d = pd.read_csv(path)
            tcol = "timestamp" if "timestamp" in d.columns else "time"
            d[tcol] = pd.to_datetime(d[tcol])
            gap = float(d[tcol].diff().dt.total_seconds().div(60).median())
            span_h = (d[tcol].iloc[-1] - d[tcol].iloc[0]).total_seconds() / 3600.0
            flag = "OK" if abs(gap - want) < 0.5 else "*** WRONG (want %g-min) ***" % want
            print("  %s: %d bars | median gap %.1f min | span %.1fh | last %s | %s"
                  % (label, len(d), gap, span_h, str(d[tcol].iloc[-1]), flag))
            if label == "M5" and abs(gap - want) >= 0.5:
                print("     >> This is the last-night bug: the M5-validated sweep edge needs")
                print("        TRUE 5-min bars. run_mcl.py now RESAMPLES to fix it, but the")
                print("        clean fix is to set the NT8 MCL chart to a 5-minute period.")
        except Exception as e:
            print("  %s: unreadable (%s)" % (label, str(e)))


def _sessions_section():
    _hr("3) SESSIONS (which kill zones has the bot been able to scan today?)")
    now = _now_et()
    cur = now.hour * 60 + now.minute
    for name, s, e in KILL_ZONES:
        if cur >= e:
            status = "done"
        elif s <= cur < e:
            status = "ACTIVE NOW"
        else:
            status = "upcoming (in %dm)" % (s - cur)
        print("  %-10s %02d:%02d-%02d:%02d ET   %s"
              % (name, s // 60, s % 60, e // 60, e % 60, status))


def _position_balance_section():
    _hr("4) POSITION + ACCOUNT (what does the account say right now?)")
    st  = _read_kv(_p("shared", "account", "state_%s.txt" % INSTR))
    bal = _read_kv(_p("shared", "account", "account_balance.txt"))
    print("  position   : direction=%s contracts=%s current_price=%s unrealized=%s"
          % (st.get("direction", "?"), st.get("contracts", "?"),
             st.get("current_price", "?"), st.get("unrealized_pnl", "?")))
    print("  balance    : %s  equity: %s" % (bal.get("balance", "?"), bal.get("equity", "?")))
    print("  daily_pnl  : %s  (NOTE: this is balance - starting_balance, an ACCUMULATED"
          % bal.get("daily_pnl", "?"))
    print("               figure, NOT necessarily today's realized trades -- verify in NT8)")
    print("  dd floor   : %s  open_positions: %s"
          % (bal.get("eod_dd_floor", "?"), bal.get("open_positions", "?")))


def _trades_section():
    _hr("5) TRADES (what did the bot actually journal?)")
    if not os.path.exists(config.DB_PATH):
        print("  no journal DB at %s" % config.DB_PATH)
        return
    today = _now_et().strftime("%Y-%m-%d")
    try:
        con = sqlite3.connect(config.DB_PATH)
        n_today = con.execute(
            "SELECT COUNT(*) FROM trades WHERE instrument=? AND entry_time >= ?",
            (INSTR, today)).fetchone()[0]
        n_ever = con.execute(
            "SELECT COUNT(*) FROM trades WHERE instrument=?", (INSTR,)).fetchone()[0]
        print("  MCL trades TODAY: %d   |   MCL trades EVER: %d" % (n_today, n_ever))
        rows = con.execute(
            "SELECT entry_time, direction, quantity, entry_price, exit_price, "
            "pnl_r, exit_reason FROM trades WHERE instrument=? "
            "ORDER BY entry_time DESC LIMIT 5", (INSTR,)).fetchall()
        con.close()
        if rows:
            print("  most recent MCL trades:")
            for r in rows:
                print("    %s %-5s %sx @%s -> %s  %sR  [%s]"
                      % (r[0], r[1], r[2], r[3], r[4], r[5], r[6]))
        else:
            print("  (none) -- the MCL bot has never journaled a fill.")
    except Exception as e:
        print("  journal read failed: %s" % str(e))


def _verdict():
    _hr("VERDICT")
    print("  If BRIDGE is OK, DATA is OK (M5 = ~5min), sessions were covered, and 0 trades:")
    print("     -> a genuine no-setup night. The sweep confluence simply did not align.")
    print("  If DATA flagged the M5 feed as WRONG: that suppressed all signals -- fix the")
    print("     NT8 chart to 5-min (run_mcl.py already resamples as a safety net).")
    print("  If BRIDGE was stale: the NT8 side wasn't running -- restart the MCL chart.")


def main():
    print("=" * 66)
    print("MCL OVERNIGHT DIGEST   %s" % _now_et().strftime("%Y-%m-%d %H:%M:%S ET"))
    print("=" * 66)
    _bridge_section()
    _data_section()
    _sessions_section()
    _position_balance_section()
    _trades_section()
    _verdict()
    print()


if __name__ == "__main__":
    main()
