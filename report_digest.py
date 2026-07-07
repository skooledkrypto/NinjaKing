"""
NinjaKing Post-Session Morning Digest
Run: python report_digest.py [YYYY-MM-DD]

Default date: today (ET).  Pass yesterday's date for morning-after review.
Saves to shared/reports/digest_YYYY-MM-DD.txt and prints to console.
Read-only -- does not touch scanner, AI, or scoring logic.
"""

import csv
import json
import os
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime, timedelta

import pytz

EASTERN      = pytz.timezone("America/New_York")
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJECT_ROOT)


# ── small helpers ─────────────────────────────────────────────────────────────

def _cfg():
    import config
    return config


def _db_path():
    return _cfg().DB_PATH


def _base():
    return _cfg().BASE_DIR


def _now_et():
    return datetime.now(pytz.utc).astimezone(EASTERN)


def _query(sql, params=()):
    db = _db_path()
    if not os.path.exists(db):
        return []
    conn = sqlite3.connect(db, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]
    except Exception:
        return []
    finally:
        conn.close()


def _read_kv(path):
    d = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if "=" in line:
                    k, _, v = line.partition("=")
                    d[k.strip()] = v.strip()
    except Exception:
        pass
    return d


def _hb_age(path):
    if not os.path.exists(path):
        return None
    return time.time() - os.path.getmtime(path)


def _d(v):
    """Format a dollar amount with comma separator: 1234.56 → '$1,234.56'"""
    return "${:,.2f}".format(v)


def _point_value(instrument):
    cfg  = _cfg()
    inst = (instrument or "MNQ").upper()
    if inst == "MES":
        return cfg.MES_POINT_VALUE
    if inst == "NQ":
        return cfg.NQ_POINT_VALUE
    return cfg.MNQ_POINT_VALUE


def _scan_rows(date_str):
    path = os.path.join(PROJECT_ROOT, "logs", "scan_log.csv")
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("date", "") == date_str:
                rows.append(row)
    return rows


# ── SECTION 1: SLIPPAGE ──────────────────────────────────────────────────────

def section_slippage(date_str, lines):
    """
    Fill-level slippage for today's session, then running totals from fill_log.

    Data source: fill_log table (intended vs actual NT8 fill, per order leg).
    Falls back to order_signals (entry-only, no exits) when fill_log is empty.
    """
    lines += [
        "================================================================",
        "  SLIPPAGE                              (intended vs actual fill)",
        "================================================================",
    ]

    # ── Today's fills from fill_log ──────────────────────────────────────
    today_fills = _query("""
        SELECT fill_id, signal_id, instrument, direction,
               order_type, intended_price, actual_fill, slippage_pts,
               contracts, session, fill_time
          FROM fill_log
         WHERE date(fill_time) = ?
         ORDER BY fill_time
    """, (date_str,))

    if today_fills:
        lines.append("  %-18s %-5s %-5s %-8s %-10s %-10s %-9s %-8s" % (
            "Signal", "Inst", "Dir", "Type", "Intended", "Actual", "Slip pt", "Slip $"))
        lines.append("  " + "-" * 80)
        session_slip_pts = 0.0
        session_slip_usd = 0.0
        for f in today_fills:
            inst     = (f.get("instrument") or "MNQ").upper()
            dirn     = (f.get("direction") or "?")
            otype    = (f.get("order_type") or "?")
            intended = f.get("intended_price")
            actual   = float(f.get("actual_fill") or 0)
            slip_pts = f.get("slippage_pts")
            qty      = int(f.get("contracts") or 1)
            pv       = _point_value(inst)

            intended_s = "%.2f" % intended if intended is not None else "N/A"
            slip_s     = "%+.3f" % slip_pts if slip_pts is not None else "N/A"
            slip_usd   = (slip_pts * pv * qty) if slip_pts is not None else 0.0
            slip_usd_s = "%+.2f" % slip_usd if slip_pts is not None else "N/A"

            if slip_pts is not None:
                session_slip_pts += slip_pts
                session_slip_usd += slip_usd

            sig_short = (f.get("signal_id") or "")[:16]
            lines.append("  %-18s %-5s %-5s %-8s %-10s %-10.2f %-9s %-8s" % (
                sig_short, inst, dirn, otype, intended_s, actual, slip_s, slip_usd_s))

        lines += [
            "  " + "-" * 80,
            "  Session slippage (today)  : %+.3fpt   %s" % (
                session_slip_pts, _d(session_slip_usd)),
            "  Sign: actual − intended.  LONG entry: positive = adverse (paid more).",
            "        LONG exit:  negative = adverse (received less).",
        ]
    else:
        # Fallback: order_signals entry fills only (no breakdown by exit type)
        legacy_fills = _query("""
            SELECT os.signal_id, os.entry_price, os.fill_price, os.fill_time,
                   os.quantity, t.instrument, t.direction
              FROM order_signals os
              LEFT JOIN trades t ON t.signal_id = os.signal_id
             WHERE os.status = 'FILLED'
               AND date(os.created_at) = ?
             ORDER BY os.created_at
        """, (date_str,))

        if legacy_fills:
            lines.append("  (fill_log empty -- showing entry-only from order_signals)")
            lines.append("  %-18s %-5s %-5s %-10s %-10s %-9s" % (
                "Signal", "Inst", "Dir", "Intended", "Actual", "Slip pt"))
            lines.append("  " + "-" * 65)
            for f in legacy_fills:
                inst     = (f.get("instrument") or "MNQ").upper()
                intended = float(f.get("entry_price") or 0)
                actual   = float(f.get("fill_price") or intended)
                slip_pts = actual - intended
                lines.append("  %-18s %-5s %-5s %-10.2f %-10.2f %+.3f" % (
                    (f.get("signal_id") or "")[:16],
                    inst, f.get("direction") or "?",
                    intended, actual, slip_pts))
        else:
            lines.append("  No fills today — slippage N/A")

    # ── Running totals (all-time, from fill_log) ─────────────────────────
    try:
        from execution.fill_tracker import get_slippage_report, format_slippage_report
        report = get_slippage_report(_db_path())
        if report.get("n", 0) > 0:
            lines += [
                "",
                "  --- Running totals (all fills in fill_log) ---",
            ]
            lines += ["  " + l.strip() for l in format_slippage_report(report)]
    except Exception as _e:
        lines.append("  (Running slippage report unavailable: %s)" % _e)

    lines.append("")


# ── SECTION 2: TRUE EXECUTION COUNTS ─────────────────────────────────────────

def section_funnel(date_str, lines):
    lines += [
        "================================================================",
        "  TRUE EXECUTION COUNTS                                (funnel)",
        "================================================================",
    ]

    scan  = _scan_rows(date_str)
    stage = Counter(r.get("stage", "") for r in scan)

    # Unique real AI calls = first evaluation (not cached)
    sl_ai_nogo        = stage.get("AI_NOGO", 0)
    sl_ai_nogo_cached = stage.get("AI_NOGO_CACHED", 0)
    sl_trade_taken    = stage.get("TRADE_TAKEN", 0)
    sl_cooldown       = stage.get("AI_TIMING_COOLDOWN", 0)
    sl_ai_calls       = sl_ai_nogo + sl_trade_taken   # unique first evaluations

    # A+ setups from signals DB
    aplus_db = _query("""
        SELECT signal_id, timestamp, instrument, direction, confluence_score,
               grade, ai_decision, ai_confidence, trade_taken, skip_reason, session
          FROM signals
         WHERE grade = 'A+'
           AND date(timestamp) = ?
         ORDER BY timestamp
    """, (date_str,))
    n_aplus = len(aplus_db)

    # Signals actually written to bridge
    n_written = sum(1 for r in aplus_db if r.get("trade_taken") == 1)

    # v12 item 4: AI said GO but execution failed downstream (bridge blackout,
    # NT8 sync timeout, execution error, etc). Surfaced as "LOST_GO|<reason>"
    # by the scan loop's update_signal_outcome calls. A non-zero count here
    # means the AI gate is approving trades the bridge can't deliver -- a
    # frequency leak worth tracking session-over-session.
    n_lost_go = sum(
        1 for r in aplus_db
        if (r.get("ai_decision") == "GO" and r.get("trade_taken") != 1)
    )

    # NT8 fills confirmed
    fills = _query("""
        SELECT * FROM order_signals
         WHERE status = 'FILLED' AND date(created_at) = ?
    """, (date_str,))
    n_fills = len(fills)

    # Funnel counts
    lines += [
        "  A+ setups scored (>= threshold)  : %d" % n_aplus,
        "  AI called (unique setups)         : %d" % sl_ai_calls,
        "  AI NO_GO                          : %d" % sl_ai_nogo,
        "    - cached NO_GO (same setup)     : %d" % sl_ai_nogo_cached,
        "    - timing cooldown holdoff       : %d" % sl_cooldown,
        "  AI GO                             : %d" % sl_trade_taken,
        "  LOST GOs (GO -> execution fail)   : %d" % n_lost_go,
        "  Signals written to bridge         : %d" % n_written,
        "  FILLS CONFIRMED by NT8            : %d" % n_fills,
    ]

    if n_fills == 0 and n_aplus == 0:
        lines.append("  >> ZERO setups reached threshold")
    elif n_fills == 0:
        lines.append("  >> ZERO FILLS -- all A+ setups blocked before bridge write")

    # Per-source breakdown (only shown when EMA_BOUNCE column exists)
    try:
        src_counts = _query("""
            SELECT COALESCE(signal_source, 'SWEEP') AS src, COUNT(*) AS cnt
              FROM signals
             WHERE grade = 'A+'
               AND date(timestamp) = ?
             GROUP BY src
             ORDER BY src
        """, (date_str,))
        if src_counts and any(r.get("src") != "SWEEP" for r in src_counts):
            lines.append("  By source: " + "  ".join(
                "%s=%d" % (r["src"], r["cnt"]) for r in src_counts))
    except Exception:
        pass

    # Detail table for A+ setups (show actual AI decision from scan_log, not DB PENDING)
    ai_detail_rows = [r for r in scan if r.get("stage") in ("AI_NOGO", "TRADE_TAKEN")]
    if not ai_detail_rows and aplus_db:
        # Fall back to DB rows if scan_log missing
        lines += ["", "  A+ Setups (from DB signals):"]
        lines.append("  %-20s %-5s %-5s %-8s %-6s %-12s %-10s %s" % (
            "Timestamp (ET)", "Inst", "Dir", "Score", "Sess", "AI Dec", "Conf%", "Reason"))
        lines.append("  " + "-" * 85)
        for r in aplus_db:
            ai_d  = (r.get("ai_decision") or "-")
            ai_c  = r.get("ai_confidence")
            conf_s = ("%.0f%%" % ai_c) if ai_c else "-"
            # 28-char cap hid the "(ATR=...)" suffix and turned
            # "dynamic_cap 20.0pts" into "dynamic_cap 2" -- nearly missed a real
            # finding (see shared/reports/dynamic_stop_cap_research.md).
            # 80 chars fits any current skip_reason string with room to grow.
            reason = (r.get("skip_reason") or "")[:80]
            lines.append("  %-20s %-5s %-5s %-8s %-6s %-12s %-10s %s" % (
                (r.get("timestamp") or "")[:19],
                (r.get("instrument") or ""),
                (r.get("direction") or ""),
                r.get("confluence_score", 0),
                (r.get("session") or "")[:6],
                ai_d, conf_s, reason))
    elif ai_detail_rows:
        # Build time → (instrument, direction) lookup from signals DB for enrichment
        db_by_time = {}
        for db_r in aplus_db:
            ts = (db_r.get("timestamp") or "")
            if len(ts) >= 19:
                db_by_time[ts[11:19]] = db_r  # key by HH:MM:SS

        lines += ["", "  A+ Setups (from scan log):"]
        lines.append("  %-8s %-8s %-5s %-5s %-6s %-8s %-7s %s" % (
            "Time ET", "Session", "Inst", "Dir", "Score", "AI", "Conf", "Stage"))
        lines.append("  " + "-" * 75)
        for r in ai_detail_rows:
            t_key  = (r.get("time_et") or "")[:8]
            db_ref = db_by_time.get(t_key, {})
            inst   = db_ref.get("instrument") or (r.get("instrument") or "?")
            dirn   = db_ref.get("direction")  or (r.get("direction")  or "?")
            lines.append("  %-8s %-8s %-5s %-5s %-6s %-8s %-7s %s" % (
                t_key,
                (r.get("session") or "")[:8],
                inst, dirn,
                r.get("best_score", ""),
                (r.get("ai_decision") or ""),
                (r.get("ai_confidence") or ""),
                (r.get("stage") or ""),
            ))

    lines.append("")


# ── SECTION 3: PER-TRADE RESULT ───────────────────────────────────────────────

def section_trades(date_str, lines):
    lines += [
        "================================================================",
        "  PER-TRADE RESULT",
        "================================================================",
    ]

    # Join partial TP legs onto parent rows so each trade shows its TRUE total P&L.
    # Legacy rows (no leg_type) default to 'FULL' via ALTER TABLE DEFAULT.
    # PARTIAL_CLOSE rows are excluded from the outer query and aggregated instead.
    trades = _query("""
        SELECT
            t.trade_id, t.instrument, t.direction, t.session,
            t.entry_price, t.exit_price, t.stop_loss,
            t.exit_reason, t.entry_time, t.exit_time,
            COALESCE(t.pnl_dollars, 0.0)            AS final_pnl,
            COALESCE(p.tp_pnl,      0.0)            AS tp_pnl,
            COALESCE(t.pnl_dollars, 0.0)
                + COALESCE(p.tp_pnl, 0.0)           AS total_pnl,
            COALESCE(p.tp_legs, '')                  AS tp_legs
          FROM trades t
          LEFT JOIN (
                SELECT parent_trade_id,
                       SUM(pnl_dollars)              AS tp_pnl,
                       GROUP_CONCAT(leg_type, '+')   AS tp_legs
                  FROM trades
                 WHERE status = 'PARTIAL_CLOSE'
                   AND pnl_dollars IS NOT NULL
                 GROUP BY parent_trade_id
          ) p ON p.parent_trade_id = t.trade_id
         WHERE date(t.entry_time) = ?
           AND t.status = 'CLOSED'
           AND (t.leg_type = 'FULL' OR t.leg_type IS NULL)
         ORDER BY t.entry_time
    """, (date_str,))

    if not trades:
        lines.append("  No closed trades on %s" % date_str)
        lines.append("")
        return

    lines.append("  %-5s %-5s %-8s %-10s %-10s %-10s %-12s %-9s %-6s %-7s %-6s" % (
        "Inst", "Dir", "Session", "Entry $", "Exit $", "Stop $",
        "Exit Reason", "P&L $", "Legs", "Outcome", "Hold"))
    lines.append("  " + "-" * 95)

    total_pnl = 0.0
    wins = losses = bes = partial_wins = 0

    for t in trades:
        inst      = (t.get("instrument") or "MNQ")
        dirn      = (t.get("direction") or "?")
        sess      = (t.get("session") or "?")[:8]
        entry_px  = t.get("entry_price") or 0.0
        exit_px   = t.get("exit_price")
        stop_px   = t.get("stop_loss") or 0.0
        exit_rsn  = (t.get("exit_reason") or "?")[:12]
        final_pnl = float(t.get("final_pnl") or 0.0)
        tp_pnl    = float(t.get("tp_pnl")    or 0.0)
        trade_pnl = float(t.get("total_pnl") or 0.0)
        tp_legs   = (t.get("tp_legs") or "").strip()

        hold_s = "?"
        try:
            t_in  = datetime.strptime((t.get("entry_time") or "")[:19], "%Y-%m-%d %H:%M:%S")
            t_out = datetime.strptime((t.get("exit_time") or "")[:19], "%Y-%m-%d %H:%M:%S")
            mins  = int((t_out - t_in).total_seconds() / 60)
            hold_s = "%dm" % mins
        except Exception:
            pass

        # Classify outcome on TRUE total P&L.
        # Distinguish "TP hit then BE" (partial win with TP legs) from flat BE.
        if trade_pnl > 10.0:
            outcome = "WIN"
            wins += 1
        elif trade_pnl < -10.0:
            outcome = "LOSS"
            losses += 1
        elif tp_legs:
            outcome = "PARTIAL_WIN"
            partial_wins += 1
        else:
            outcome = "BE"
            bes += 1

        total_pnl += trade_pnl
        exit_s   = "%.2f" % exit_px if exit_px is not None else "OPEN"
        legs_s   = tp_legs if tp_legs else "-"

        lines.append("  %-5s %-5s %-8s %-10.2f %-10s %-10.2f %-12s %+-9.2f %-6s %-7s %-6s" % (
            inst, dirn, sess, entry_px, exit_s, stop_px,
            exit_rsn, trade_pnl, legs_s, outcome, hold_s))

    n_trades = len(trades)
    wr_denom = wins + losses + bes + partial_wins
    wr_str   = "%.1f%%" % ((wins + partial_wins) / wr_denom * 100) if wr_denom else "N/A"
    lines += [
        "  " + "-" * 95,
        "  %d trade(s)  %dW / %dL / %dBE / %dPW  WR: %s  Total P&L: %s" % (
            n_trades, wins, losses, bes, partial_wins, wr_str, _d(total_pnl)),
        "  (W=WIN  L=LOSS  BE=breakeven no TP  PW=PARTIAL_WIN TP hit then stopped)",
    ]

    # Per-source P&L (only when EMA_BOUNCE column exists and has data)
    try:
        src_pnl = _query("""
            SELECT COALESCE(signal_source, 'SWEEP') AS src,
                   COUNT(*) AS n,
                   SUM(COALESCE(pnl_dollars, 0) + COALESCE(tp_pnl, 0)) AS total,
                   SUM(CASE WHEN COALESCE(pnl_dollars, 0) + COALESCE(tp_pnl, 0) > 10
                            THEN 1 ELSE 0 END) AS wins
              FROM trades t
              LEFT JOIN (
                    SELECT parent_trade_id, SUM(pnl_dollars) AS tp_pnl
                      FROM trades
                     WHERE status = 'PARTIAL_CLOSE' AND pnl_dollars IS NOT NULL
                     GROUP BY parent_trade_id
              ) p ON p.parent_trade_id = t.trade_id
             WHERE date(t.entry_time) = ?
               AND t.status = 'CLOSED'
               AND (t.leg_type = 'FULL' OR t.leg_type IS NULL)
             GROUP BY src
             ORDER BY src
        """, (date_str,))
        if src_pnl and any(r.get("src") != "SWEEP" for r in src_pnl):
            for sp in src_pnl:
                sp_n  = int(sp.get("n") or 0)
                sp_wr = ("%.0f%%" % (sp["wins"] / sp_n * 100)) if sp_n else "N/A"
                lines.append("  [%s] %d trade(s)  WR %s  P&L %s" % (
                    sp["src"], sp_n, sp_wr, _d(float(sp.get("total") or 0))))
    except Exception:
        pass

    lines.append("")


# ── SECTION 3b: RECONCILIATION ───────────────────────────────────────────────

def _get_acct_state(date_str):
    """Return most recent account_state row for date_str (or None)."""
    rows = _query("""
        SELECT * FROM account_state WHERE session_date = ?
         ORDER BY updated_at DESC LIMIT 1
    """, (date_str,))
    return rows[0] if rows else None


def _get_prior_acct_state(date_str):
    """Return most recent account_state row BEFORE date_str (or None)."""
    rows = _query("""
        SELECT * FROM account_state WHERE session_date < ?
         ORDER BY updated_at DESC LIMIT 1
    """, (date_str,))
    return rows[0] if rows else None


def section_reconcile(date_str, lines):
    """
    Explicit balance-vs-fills reconciliation.
    Runs immediately after per-trade result.
    Flags loudly if balance changed but fills=0, or if stale data sources disagree.
    """
    cfg = _cfg()

    # -- Authoritative source: account_state DB (written by MFFUCompliance) --
    today_acct = _get_acct_state(date_str)
    prior_acct = _get_prior_acct_state(date_str)

    db_balance    = float(today_acct["balance"]) if today_acct else float(cfg.ACCOUNT_BALANCE)
    db_start_bal  = float(cfg.ACCOUNT_BALANCE)          # what config.py says
    prior_balance = float(prior_acct["balance"]) if prior_acct else db_start_bal
    prior_date    = prior_acct["session_date"] if prior_acct else "(none)"

    balance_delta = db_balance - prior_balance

    # -- Fills P&L from trades table (all legs: CLOSED full legs + PARTIAL_CLOSE TP legs) --
    trade_rows = _query("""
        SELECT pnl_dollars FROM trades
         WHERE date(entry_time) = ?
           AND status IN ('CLOSED', 'PARTIAL_CLOSE')
           AND pnl_dollars IS NOT NULL
    """, (date_str,))
    fills_pnl = sum(float(r.get("pnl_dollars") or 0) for r in trade_rows)
    # Count distinct parent trades, not legs
    n_fills_db = len(_query("""
        SELECT trade_id FROM trades
         WHERE date(entry_time) = ?
           AND status = 'CLOSED'
           AND (leg_type = 'FULL' OR leg_type IS NULL)
    """, (date_str,)))

    # -- NT8 fills from order_signals --
    n_fills_nt8 = len(_query("""
        SELECT 1 FROM order_signals
         WHERE status = 'FILLED' AND date(created_at) = ?
    """, (date_str,)))

    unexplained = balance_delta - fills_pnl

    # -- Stale JSON check: mffu_state.json is NOT written by any code --
    mffu_path = os.path.join(PROJECT_ROOT, "logs", "mffu_state.json")
    json_balance = None
    if os.path.exists(mffu_path):
        try:
            with open(mffu_path) as f:
                j = json.load(f)
            json_balance = float(j.get("balance", 0.0))
        except Exception:
            pass

    # -- Build section --
    lines += [
        "================================================================",
        "  BALANCE RECONCILIATION",
        "================================================================",
    ]

    # Source declaration
    lines += [
        "  Balance source       : account_state DB  (written by MFFUCompliance)",
        "  Prior session        : %s  balance=%s" % (prior_date, _d(prior_balance)),
        "  Today (%s)  : balance=%s  daily_pnl=%+.2f" % (
            date_str, _d(db_balance),
            float(today_acct["daily_pnl"]) if today_acct else 0.0),
        "  Balance delta        : %+.2f" % balance_delta,
        "  Fills logged (trades DB)  : %d trade(s)  P&L sum=%+.2f (all legs)" % (n_fills_db, fills_pnl),
        "  Fills logged (NT8 bridge) : %d" % n_fills_nt8,
    ]

    # Orphan JSON warning
    if json_balance is not None and abs(json_balance - db_balance) > 0.50:
        lines += [
            "",
            "  *** STALE DATA SOURCE DETECTED ***",
            "  logs/mffu_state.json   : %s" % _d(json_balance),
            "  account_state DB       : %s" % _d(db_balance),
            "  Difference             : %+.2f" % (json_balance - db_balance),
            "  mffu_state.json is NOT written by any bot code -- it is stale/orphaned.",
            "  Do NOT use it as a balance reference.  Digest now reads from DB only.",
        ]

    # Reconciliation verdict (bot-tracked sources only -- the NT8 ground-truth
    # ledger block below is authoritative and can override this).
    if abs(unexplained) <= 0.50:
        lines.append("")
        lines.append("  Reconciliation (bot-tracked) : self-consistent -- DB balance delta matches bot-tracked fills")
        lines.append("                                 (see NT8 ground-truth ledger below for the authoritative P&L)")
    else:
        lines += [
            "",
            "  *** RECONCILIATION MISMATCH ***",
            "  Balance moved %+.2f but fills P&L accounts for only %+.2f" % (
                balance_delta, fills_pnl),
            "  Unexplained: %+.2f" % unexplained,
        ]
        if n_fills_db == 0 and n_fills_nt8 == 0 and abs(balance_delta) > 0.50:
            lines += [
                "  Digest shows 0 fills but balance changed -- possible causes:",
                "  1. Trade closed in NT8 but bot did not log it (check NT8 Executions tab)",
                "  2. TradeDay made an account adjustment (check TradeDay dashboard)",
                "  3. Prior-session P&L settled after EOD (check account_state history)",
                "  Action: open NT8 Executions tab and compare fills for %s" % date_str,
            ]

    # -- v13 FIX 3: INDEPENDENT NT8 GROUND-TRUTH RECONCILIATION --
    # Everything above compares two numbers that BOTH derive from bot-tracked trades,
    # so it structurally cannot see a position the bot never registered (the 2026-07-06
    # orphaned long: digest read -$746.50, reality was +$3,570.50). The execution ledger
    # written by NinjaKingStrategy.OnExecutionUpdate captures EVERY fill -- strategy,
    # ghost-flatten, and MANUAL -- so realized P&L reconstructed from it is ground truth.
    yyyymmdd = date_str.replace("-", "")
    led = None
    try:
        from execution.executions_ledger import reconstruct_from_log
        exec_path = os.path.join(PROJECT_ROOT, "shared", "fills", "executions_%s.log" % yyyymmdd)
        led = reconstruct_from_log(exec_path)
    except Exception as _le:
        lines.append("")
        lines.append("  NT8 ledger reconciliation unavailable: %s" % _le)

    if led is not None:
        lines.append("")
        lines.append("  --- NT8 ground-truth ledger (executions_%s.log) ---" % yyyymmdd)
        if led["n_fills"] == 0:
            lines.append("  (no execution ledger for this date -- pre-v13 session or no fills)")
        else:
            true_pnl = led["total_realized"]
            lines.append("  Fills captured (all sources): %d" % led["n_fills"])
            for inst, r in sorted(led["by_instrument"].items()):
                onote = "" if r["open_qty"] == 0 else \
                    "  *** OPEN residual %+d @ %.2f ***" % (r["open_qty"], r["open_avg_price"])
                lines.append("  %-4s realized P&L (FIFO): %+.2f%s" % (inst, r["realized_pnl"], onote))
            lines.append("  TRUE realized P&L (ledger): %+.2f" % true_pnl)
            ghost_delta = true_pnl - fills_pnl
            if abs(ghost_delta) > 0.50:
                lines += [
                    "",
                    "  *** GHOST / UNRECONCILED P&L DETECTED ***",
                    "  Bot-tracked trades P&L : %+.2f" % fills_pnl,
                    "  NT8 ledger true P&L    : %+.2f  (AUTHORITATIVE)" % true_pnl,
                    "  Unreconciled delta     : %+.2f  (manual and/or ghost-flattened fills)" % ghost_delta,
                    "  Investigate shared/alerts/ and the NT8 Executions tab for %s." % date_str,
                ]
            else:
                lines.append("  Ledger vs bot-tracked  : OK (delta %+.2f within tolerance)" % ghost_delta)

    # -- v13 FIX 2: surface any ghost-position auto-flatten events --
    ghost_log = os.path.join(PROJECT_ROOT, "shared", "alerts", "ghost_%s.log" % yyyymmdd)
    if os.path.exists(ghost_log):
        try:
            with open(ghost_log, encoding="utf-8") as gf:
                gl = [x.strip() for x in gf if x.strip()]
        except Exception:
            gl = []
        if gl:
            lines.append("")
            lines.append("  *** GHOST POSITION EVENTS (%d) -- reconciliation AUTO-FLATTENED ***" % len(gl))
            for g in gl[:10]:
                lines.append("    %s" % g)

    lines.append("")


# ── SECTION 4: EVAL HEALTH ────────────────────────────────────────────────────

def section_eval(date_str, lines):
    lines += [
        "================================================================",
        "  EVAL HEALTH                         (TradeDay $50k FastPass)",
        "================================================================",
    ]

    cfg              = _cfg()
    dd_floor_cfg     = cfg.MAX_DD_FLOOR              # 48000 hard floor from config
    daily_kill       = cfg.MFFU_DAILY_LOSS_HARD_STOP # 800
    profit_target    = cfg.MFFU_PROFIT_TARGET         # 3000
    consistency_max  = cfg.MFFU_CONSISTENCY_MAX_PCT   # 0.45
    consistency_warn = cfg.MFFU_CONSISTENCY_WARN_PCT  # 0.35

    # Authoritative source: account_state DB (MFFUCompliance._save_state writes here)
    # balance = starting_balance + eval_total_pnl  (computed by compliance module)
    acct = _get_acct_state(date_str)
    if not acct:
        # Fall back to most recent row if no row for today
        rows = _query("SELECT * FROM account_state ORDER BY updated_at DESC LIMIT 1")
        acct = rows[0] if rows else {}

    balance        = float(acct.get("balance", cfg.ACCOUNT_BALANCE))
    eval_pnl       = float(acct.get("eval_total_pnl", 0.0))
    days_trd       = int(acct.get("eval_days_traded", 0))
    eod_floor      = float(acct.get("eod_dd_floor", dd_floor_cfg))
    daily_pnl      = float(acct.get("daily_pnl", 0.0))
    cons_daily_max = float(acct.get("consistency_daily_max", 0.0))

    dd_cushion     = balance - dd_floor_cfg
    daily_headroom = daily_kill - abs(min(0.0, daily_pnl))
    pct_to_target  = (eval_pnl / profit_target * 100) if profit_target > 0 else 0.0
    cons_pct       = (cons_daily_max / eval_pnl) if eval_pnl > 0 and cons_daily_max > 0 else 0.0

    # Status flags
    dd_warn   = "  *** BELOW DD FLOOR ***" if balance < dd_floor_cfg else ""
    kill_warn = "  *** KILL SWITCH ***"     if daily_pnl <= -daily_kill else ""
    cons_warn = ("  *** CONSISTENCY CAP ***" if cons_pct >= consistency_max else
                 "  (approaching limit)"     if cons_pct >= consistency_warn else "")

    lines += [
        "  Balance              : %s%s" % (_d(balance), dd_warn),
        "  DD floor (config)    : %s  (cushion: %+.2f)" % (_d(dd_floor_cfg), dd_cushion),
        "  EOD trailing floor   : %s  (ratchets up with balance)" % _d(eod_floor),
        "  Daily P&L            : %+.2f%s" % (daily_pnl, kill_warn),
        "  Daily kill headroom  : %.2f before $%.0f stop" % (daily_headroom, daily_kill),
        "  Eval P&L (total)     : %+.2f  (%.1f%% of %s target)" % (
            eval_pnl, pct_to_target, _d(profit_target)),
        "  Days traded          : %d / 3 required" % days_trd,
        "  Consistency          : %.1f%% of eval P&L from one day (max %.0f%%)%s" % (
            cons_pct * 100, consistency_max * 100, cons_warn),
        "",
    ]


# ── SECTION 5: OVERNIGHT INTEGRITY ───────────────────────────────────────────

def section_integrity(date_str, lines):
    lines += [
        "================================================================",
        "  OVERNIGHT INTEGRITY",
        "================================================================",
    ]

    shared = os.path.join(PROJECT_ROOT, "shared")
    sigs   = os.path.join(shared, "signals")

    # Timer-thread heartbeat -- alive even when OnBarUpdate is orphaned.
    # The onbar_heartbeat below is the authoritative liveness signal.
    for inst in ("MNQ", "MES"):
        hb_path = os.path.join(sigs, "strategy_heartbeat_%s.txt" % inst)
        age     = _hb_age(hb_path)
        if age is None:
            lines.append("  Heartbeat %-5s : MISSING  -- NinjaKingStrategy not running" % inst)
        elif age > 300:
            lines.append("  Heartbeat %-5s : STALE    -- %.0fs old  *** CHECK NT8 ***" % (inst, age))
        elif age > 120:
            lines.append("  Heartbeat %-5s : WARN     -- %.0fs old (>2 min)" % (inst, age))
        else:
            lines.append("  Heartbeat %-5s : OK       -- %.0fs ago" % (inst, age))

    # Item 5: OnBarUpdate liveness -- the file the .cs writes from INSIDE
    # OnBarUpdate. If the timer heartbeat is fresh but this is stale, the
    # tick handler has detached and the strategy is functionally dead.
    # The 2026-06-22 11:00 freeze was exactly this failure.
    for inst in ("MNQ", "MES"):
        ob_path = os.path.join(sigs, "onbar_heartbeat_%s.txt" % inst)
        ob_age  = _hb_age(ob_path)
        timer_path = os.path.join(sigs, "strategy_heartbeat_%s.txt" % inst)
        timer_age  = _hb_age(timer_path)

        if ob_age is None:
            # No file at all -- v10 hasn't run yet, or strategy never enabled
            lines.append("  OnBarUpdate %-3s : MISSING  -- v10 not running or never enabled on chart" % inst)
        elif ob_age > 60:
            # Stale. Flag the dangerous case: timer fresh but onbar dead.
            if timer_age is not None and timer_age < 120:
                lines.append("  OnBarUpdate %-3s : FROZEN   -- %.0fs since last tick (timer heartbeat %.0fs)" % (
                    inst, ob_age, timer_age))
                lines.append("  *** ONBARUPDATE FROZEN ON %s -- strategy functionally DEAD, tick handler orphaned ***" % inst)
                lines.append("  *** Disable + Re-enable NinjaKingStrategy on the %s chart to recover ***" % inst)
            else:
                lines.append("  OnBarUpdate %-3s : STALE    -- %.0fs old (timer also stale -- strategy disabled)" % (
                    inst, ob_age))
        else:
            lines.append("  OnBarUpdate %-3s : OK       -- %.0fs ago" % (inst, ob_age))

    # NT8 position state -- per-instrument files (state_MNQ.txt / state_MES.txt)
    account_dir = os.path.join(shared, "account")
    any_open    = False
    for inst in ("MNQ", "MES"):
        inst_path = os.path.join(account_dir, "state_%s.txt" % inst)
        if os.path.exists(inst_path):
            state     = _read_kv(inst_path)
            direction = state.get("direction", "?")
            contracts = state.get("contracts", "0")
            updated   = state.get("updated_at", "?")
            pos_warn  = "  *** OVERNIGHT POSITION OPEN ***" if direction not in ("FLAT", "?") else ""
            lines.append("  NT8 %-4s pos    : %-6s (contracts=%-2s  as of %s)%s" % (
                inst, direction, contracts, updated, pos_warn))
            if direction not in ("FLAT", "?"):
                any_open = True
        else:
            # Fall back to legacy state.txt for pre-migration sessions
            legacy = os.path.join(account_dir, "state.txt")
            if inst == "MNQ" and os.path.exists(legacy):
                state     = _read_kv(legacy)
                direction = state.get("direction", "?")
                contracts = state.get("contracts", "0")
                updated   = state.get("updated_at", "?")
                pos_warn  = "  *** OVERNIGHT POSITION OPEN ***" if direction not in ("FLAT", "?") else ""
                lines.append("  NT8 pos (legacy): %-6s (contracts=%-2s  as of %s)%s" % (
                    direction, contracts, updated, pos_warn))
                if direction not in ("FLAT", "?"):
                    any_open = True
            else:
                lines.append("  NT8 %-4s pos    : (state_%s.txt not found)" % (inst, inst))

    # flatten_requested.txt
    flat_path = os.path.join(sigs, "flatten_requested.txt")
    if os.path.exists(flat_path):
        try:
            flat_ts = open(flat_path, encoding="utf-8").read().strip()
            lines.append("  Flatten requested  : %s" % flat_ts)
        except Exception:
            lines.append("  Flatten requested  : (unreadable)")
    else:
        lines.append("  Flatten requested  : none recorded")

    # Restricted events scheduled for this date
    try:
        from config import RESTRICTED_EVENTS, RESTRICTED_EVENT_BUFFER_MINUTES
        buf        = timedelta(minutes=RESTRICTED_EVENT_BUFFER_MINUTES)
        now_et     = _now_et()
        report_dt  = datetime.strptime(date_str, "%Y-%m-%d").date()
        day_events = [(EASTERN.localize(datetime(y, mo, d, h, mn)), name)
                      for (y, mo, d, h, mn, name) in RESTRICTED_EVENTS
                      if datetime(y, mo, d).date() == report_dt]
        if day_events:
            for ev_dt, name in day_events:
                if (ev_dt - buf) <= now_et <= (ev_dt + buf):
                    status = "BLACKOUT ACTIVE"
                else:
                    status = ""
                lines.append("  Restricted event   : %-6s @ %s  %s" % (
                    name, ev_dt.strftime("%H:%M ET"), status))
        else:
            lines.append("  Restricted events  : none scheduled for %s" % date_str)
    except Exception as e:
        lines.append("  Restricted events  : (error: %s)" % str(e))

    # Scan-log error rows for this date
    scan      = _scan_rows(date_str)
    err_rows  = [r for r in scan if r.get("stage", "").upper().startswith("ERR")]
    if err_rows:
        lines.append("  Scan errors        : %d error rows in scan_log.csv" % len(err_rows))
        for r in err_rows[:3]:
            lines.append("    [%s] %s -- %s" % (
                r.get("time_et", "?"), r.get("stage", ""), r.get("skip_reason", "")))
    else:
        lines.append("  Scan errors        : none")

    # NT8-side error log (WriteStateFile / WriteHeartbeat failures logged by C# strategy)
    nt8_log = os.path.join(shared, "logs", "nt8_errors.log")
    if os.path.exists(nt8_log):
        try:
            with open(nt8_log, encoding="utf-8") as _f:
                all_nt8_errs = [l.rstrip() for l in _f if l.strip()]
            session_errs = [l for l in all_nt8_errs if date_str in l]
            if session_errs:
                lines.append("  NT8 errors         : %d logged this session  *** CHECK NT8 ***" % len(session_errs))
                for e in session_errs[-5:]:
                    lines.append("    %s" % e)
            else:
                lines.append("  NT8 errors         : none logged for %s" % date_str)
        except Exception as _ex:
            lines.append("  NT8 errors         : (read error: %s)" % str(_ex))
    else:
        lines.append("  NT8 errors         : log not found -- v8 ran cleanly (log only written on file-write errors)")

    # Session activity summary from scan_log
    stage_counts = Counter(r.get("stage", "") for r in scan)
    if stage_counts:
        interesting = {k: v for k, v in stage_counts.items()
                       if k not in ("NO_SETUPS", "NO_KILL_ZONE", "BELOW_THRESHOLD") and v > 0}
        if interesting:
            lines.append("  Notable scan stages: " + "  ".join(
                "%s=%d" % (k, v) for k, v in sorted(interesting.items())))

    lines.append("")


# ── MAIN ─────────────────────────────────────────────────────────────────────

def build_report(date_str):
    now_et    = _now_et()
    generated = now_et.strftime("%Y-%m-%d %H:%M:%S %Z")

    lines = [
        "",
        "=" * 66,
        "  N I N J A K I N G  --  Post-Session Digest  --  %s" % date_str,
        "  Generated: %s" % generated,
        "=" * 66,
        "",
    ]

    section_slippage(date_str, lines)
    section_funnel(date_str, lines)
    section_trades(date_str, lines)
    section_reconcile(date_str, lines)
    section_eval(date_str, lines)
    section_integrity(date_str, lines)

    lines.append("  [end of digest]")
    return "\n".join(lines)


def main():
    date_arg = sys.argv[1] if len(sys.argv) > 1 else None
    date_str = date_arg.strip() if date_arg else _now_et().strftime("%Y-%m-%d")

    report = build_report(date_str)

    out_dir = os.path.join(PROJECT_ROOT, "shared", "reports")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "digest_%s.txt" % date_str)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(report)

    print(report)
    print("  Saved: %s" % out_path)


if __name__ == "__main__":
    main()
