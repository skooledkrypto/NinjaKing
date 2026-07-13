"""
digest.py -- ALL-INSTRUMENT morning digest for the multi-instrument sweep bot.

One command to eyeball the whole book: per-instrument bridge health + data sanity
(catches the M1-vs-M5 feed bug and dead feeds like the MHG chart), current position,
plus the shared account balance, kill-zone status, and per-instrument trade counts.

Reads only -- never trades. Run it any morning:  python digest.py

Generalizes the old MCL-only mcl_digest.py to every instrument in the registry.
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
from instruments import INSTRUMENTS, enabled_instruments

EASTERN = pytz.timezone("America/New_York")

KILL_ZONES = [
    ("LONDON", 3 * 60, 5 * 60), ("PRE_NY", 6 * 60 + 30, 9 * 60 + 30),
    ("NY_OPEN", 9 * 60 + 30, 11 * 60 + 30), ("AFTERNOON", 13 * 60 + 30, 15 * 60 + 30),
]


def _now_et():
    return datetime.now(pytz.utc).astimezone(EASTERN)


def _p(*parts):
    return os.path.join(config.BASE_DIR, *parts)


def _age(path):
    return (time.time() - os.path.getmtime(path)) if os.path.exists(path) else None


def _fmt_age(s):
    if s is None:
        return "MISSING"
    return "%.0fs" % s if s < 90 else ("%.0fm" % (s / 60.0) if s < 5400 else "%.1fh" % (s / 3600.0))


def _read_kv(path):
    out = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                for line in f:
                    if "=" in line:
                        k, _, v = line.partition("=")
                        out[k.strip()] = v.strip()
        except Exception:
            pass
    return out


def _instrument_row(name):
    """One line of health per instrument: bridge/data/heartbeat/position, with WARN flags."""
    m5 = _p("shared", "candles", "%s_m5.csv" % name.lower())
    hb = _p("shared", "signals", "strategy_heartbeat_%s.txt" % name)
    st = _read_kv(_p("shared", "account", "state_%s.txt" % name))

    data_note = "NO DATA (dead feed)"
    if os.path.exists(m5):
        try:
            d = pd.read_csv(m5)
            tcol = "timestamp" if "timestamp" in d.columns else "time"
            d[tcol] = pd.to_datetime(d[tcol])
            gap = float(d[tcol].diff().dt.total_seconds().div(60).median())
            tf_ok = abs(gap - 5.0) < 0.5
            data_note = "%d bars %.0fmin %s last=%s" % (
                len(d), gap, "OK" if tf_ok else "*** NOT 5-min ***",
                str(d[tcol].iloc[-1])[11:16])
        except Exception as e:
            data_note = "unreadable (%s)" % str(e)[:30]

    pos = st.get("direction", "?")
    if pos and pos.upper() != "FLAT":
        pos = "%s %sx @%s" % (pos, st.get("contracts", "?"), st.get("current_price", "?"))
    px = st.get("current_price", "?")

    warn = ""
    if _age(m5) is None or (_age(m5) or 1e9) > 600:
        warn = "  <== FEED DOWN"
    elif _age(hb) is None or (_age(hb) or 1e9) > 600:
        warn = "  <== STRATEGY DOWN (heartbeat stale)"
    print("  %-4s | bridge %-7s hb %-7s | %-42s | px %-9s pos %s%s"
          % (name, _fmt_age(_age(m5)), _fmt_age(_age(hb)), data_note, px, pos, warn))


def main():
    print("=" * 96)
    print("  MULTI-INSTRUMENT DIGEST   %s" % _now_et().strftime("%Y-%m-%d %H:%M:%S ET"))
    print("=" * 96)

    # Which instruments to show: everything enabled in the registry (so a broken one shows too).
    names = [k for k, v in INSTRUMENTS.items() if v["enabled"]]
    ready = [s["name"] for s in enabled_instruments()]
    print("  enabled: %s   |   trading (bridge live): %s\n" % (", ".join(names), ", ".join(ready) or "NONE"))

    print("  PER-INSTRUMENT HEALTH:")
    for name in names:
        _instrument_row(name)

    # Shared account + sessions
    bal = _read_kv(_p("shared", "account", "account_balance.txt"))
    print("\n  ACCOUNT: balance %s equity %s daily_pnl %s dd_floor %s (updated %s)"
          % (bal.get("balance", "?"), bal.get("equity", "?"), bal.get("daily_pnl", "?"),
             bal.get("eod_dd_floor", "?"), _fmt_age(_age(_p("shared", "account", "account_balance.txt")))))

    now = _now_et(); cur = now.hour * 60 + now.minute
    active = next((n for n, s, e in KILL_ZONES if s <= cur < e), None)
    nxt = min(((s - cur) % (24 * 60), n) for n, s, e in KILL_ZONES)
    print("  SESSION: %s" % (("ACTIVE %s" % active) if active else "idle (next %s in %dm)" % (nxt[1], nxt[0])))

    # Trades today per instrument
    if os.path.exists(config.DB_PATH):
        today = now.strftime("%Y-%m-%d")
        try:
            con = sqlite3.connect(config.DB_PATH)
            print("\n  TRADES TODAY:")
            for name in names:
                n = con.execute("SELECT COUNT(*) FROM trades WHERE instrument=? AND entry_time>=?",
                                (name, today)).fetchone()[0]
                ev = con.execute("SELECT COUNT(*) FROM trades WHERE instrument=?", (name,)).fetchone()[0]
                print("    %-4s today=%d  ever=%d" % (name, n, ev))
            con.close()
        except Exception as e:
            print("  trades read failed: %s" % e)

    print("\n  VERDICT: instruments with 'FEED DOWN' cannot trade -- fix the NT8 data/chart.")
    print("=" * 96)


if __name__ == "__main__":
    main()
