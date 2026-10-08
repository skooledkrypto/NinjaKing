import os
import sqlite3
import logging
import traceback
from datetime import datetime

# Module-level logger (Python logger, separate from SQLite trade log)
log = logging.getLogger("ninjakng.logger")


# All table names for schema validation
REQUIRED_TABLES = [
    "candles_m5",
    "candles_h1",
    "candles_h4",
    "order_signals",
    "trades",
    "account_state",
    "signals",
    "daily_stats",
]


def get_connection(db_path):
    """Open and return a SQLite connection with WAL mode for concurrent access."""
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")   # Safe for concurrent reads/writes
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(db_path):
    """
    Create the SQLite database and all required tables if they do not exist.
    Safe to call multiple times -- uses CREATE TABLE IF NOT EXISTS.
    Called at bot startup before any other operations.
    """
    os.makedirs(os.path.dirname(db_path), exist_ok=True)

    conn = get_connection(db_path)
    try:
        c = conn.cursor()

        # ----------------------------------------------------------
        # CANDLE DATA (written by NinjaScript NT8 bridge)
        # ----------------------------------------------------------
        c.execute("""
            CREATE TABLE IF NOT EXISTS candles_m5 (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp  TEXT    NOT NULL,
                open       REAL    NOT NULL,
                high       REAL    NOT NULL,
                low        REAL    NOT NULL,
                close      REAL    NOT NULL,
                volume     INTEGER NOT NULL,
                created_at TEXT    DEFAULT (datetime('now'))
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS candles_h1 (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp  TEXT    NOT NULL,
                open       REAL    NOT NULL,
                high       REAL    NOT NULL,
                low        REAL    NOT NULL,
                close      REAL    NOT NULL,
                volume     INTEGER NOT NULL,
                created_at TEXT    DEFAULT (datetime('now'))
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS candles_h4 (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp  TEXT    NOT NULL,
                open       REAL    NOT NULL,
                high       REAL    NOT NULL,
                low        REAL    NOT NULL,
                close      REAL    NOT NULL,
                volume     INTEGER NOT NULL,
                created_at TEXT    DEFAULT (datetime('now'))
            )
        """)

        # ----------------------------------------------------------
        # ORDER SIGNALS (Python writes, NinjaScript reads and executes)
        # ----------------------------------------------------------
        c.execute("""
            CREATE TABLE IF NOT EXISTS order_signals (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                signal_id   TEXT UNIQUE NOT NULL,
                instrument  TEXT NOT NULL,
                direction   TEXT NOT NULL,
                quantity    INTEGER NOT NULL,
                entry_price REAL,
                stop_loss   REAL NOT NULL,
                tp1         REAL NOT NULL,
                tp2         REAL NOT NULL,
                tp3         REAL NOT NULL,
                status      TEXT NOT NULL DEFAULT 'PENDING',
                fill_price  REAL,
                fill_time   TEXT,
                error_msg   TEXT,
                created_at  TEXT DEFAULT (datetime('now')),
                updated_at  TEXT DEFAULT (datetime('now'))
            )
        """)

        # ----------------------------------------------------------
        # TRADE LOG (full trade lifecycle)
        # ----------------------------------------------------------
        c.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_id         TEXT UNIQUE NOT NULL,
                signal_id        TEXT,
                instrument       TEXT NOT NULL,
                direction        TEXT NOT NULL,
                quantity         INTEGER NOT NULL,
                entry_price      REAL NOT NULL,
                entry_time       TEXT NOT NULL,
                stop_loss        REAL NOT NULL,
                tp1              REAL NOT NULL,
                tp2              REAL NOT NULL,
                tp3              REAL NOT NULL,
                exit_price       REAL,
                exit_time        TEXT,
                exit_reason      TEXT,
                pnl_points       REAL,
                pnl_dollars      REAL,
                pnl_r            REAL,
                confluence_score INTEGER,
                grade            TEXT,
                ai_decision      TEXT,
                ai_confidence    REAL,
                ai_reasoning     TEXT,
                session          TEXT,
                pattern_type     TEXT,
                orb_bonus        INTEGER DEFAULT 0,
                vwap_distance    REAL,
                market_regime    TEXT,
                mffu_daily_loss_at_entry    REAL,
                mffu_dd_headroom_at_entry   REAL,
                consistency_ratio_at_entry  REAL,
                paper_trade      INTEGER DEFAULT 1,
                status           TEXT NOT NULL DEFAULT 'OPEN',
                created_at       TEXT DEFAULT (datetime('now')),
                updated_at       TEXT DEFAULT (datetime('now'))
            )
        """)

        # ----------------------------------------------------------
        # ACCOUNT STATE (written by NinjaKingMonitor NinjaScript)
        # Also updated by mffu_compliance.py at session end
        # ----------------------------------------------------------
        c.execute("""
            CREATE TABLE IF NOT EXISTS account_state (
                id                   INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id           TEXT NOT NULL DEFAULT 'default',
                balance              REAL NOT NULL,
                starting_balance     REAL NOT NULL,
                eod_dd_floor         REAL NOT NULL,
                daily_pnl            REAL NOT NULL DEFAULT 0.0,
                eval_total_pnl       REAL NOT NULL DEFAULT 0.0,
                eval_days_traded     INTEGER NOT NULL DEFAULT 0,
                eval_profit_target   REAL NOT NULL DEFAULT 3000.0,
                eval_daily_loss_limit REAL NOT NULL DEFAULT 1000.0,
                eval_max_dd          REAL NOT NULL DEFAULT 2000.0,
                consistency_daily_max REAL NOT NULL DEFAULT 0.0,
                session_date         TEXT NOT NULL,
                updated_at           TEXT DEFAULT (datetime('now'))
            )
        """)

        # ----------------------------------------------------------
        # SIGNAL LOG (every detected signal, whether traded or not)
        # ----------------------------------------------------------
        c.execute("""
            CREATE TABLE IF NOT EXISTS signals (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                signal_id        TEXT UNIQUE NOT NULL,
                timestamp        TEXT NOT NULL,
                instrument       TEXT NOT NULL,
                direction        TEXT NOT NULL,
                confluence_score INTEGER NOT NULL,
                grade            TEXT NOT NULL,
                session          TEXT NOT NULL,
                h4_bias          TEXT,
                h1_ob_present    INTEGER DEFAULT 0,
                h1_fvg_present   INTEGER DEFAULT 0,
                m5_sweep         INTEGER DEFAULT 0,
                m5_orb_sweep     INTEGER DEFAULT 0,
                m5_displacement  INTEGER DEFAULT 0,
                vwap_distance    REAL,
                atr_value        REAL,
                ai_decision      TEXT,
                ai_confidence    REAL,
                ai_reasoning     TEXT,
                trade_taken      INTEGER NOT NULL DEFAULT 0,
                skip_reason      TEXT,
                breakdown        TEXT,
                created_at       TEXT DEFAULT (datetime('now'))
            )
        """)

        # Migration: add breakdown column to existing databases that predate this schema
        try:
            c.execute("ALTER TABLE signals ADD COLUMN breakdown TEXT")
            conn.commit()
        except Exception:
            pass  # Column already exists

        # Migration: add trades columns added after initial schema deployment
        _trades_migrations = [
            "ALTER TABLE trades ADD COLUMN pattern_type TEXT",
            "ALTER TABLE trades ADD COLUMN orb_bonus INTEGER DEFAULT 0",
            "ALTER TABLE trades ADD COLUMN vwap_distance REAL",
            "ALTER TABLE trades ADD COLUMN market_regime TEXT",
            "ALTER TABLE trades ADD COLUMN mffu_daily_loss_at_entry REAL",
            "ALTER TABLE trades ADD COLUMN mffu_dd_headroom_at_entry REAL",
            "ALTER TABLE trades ADD COLUMN consistency_ratio_at_entry REAL",
            "ALTER TABLE trades ADD COLUMN paper_trade INTEGER DEFAULT 1",
        ]
        for _sql in _trades_migrations:
            try:
                c.execute(_sql)
                conn.commit()
            except Exception:
                pass  # Column already exists

        # Migration: separate TradeDay trades from legacy MFFU evaluation trades
        try:
            c.execute("ALTER TABLE trades ADD COLUMN prop_firm TEXT DEFAULT 'MFFU'")
            conn.commit()
        except Exception:
            pass  # Column already exists
        # Explicitly mark all pre-TradeDay trades as MFFU (idempotent, safe every startup)
        try:
            c.execute("UPDATE trades SET prop_firm = 'MFFU' WHERE entry_time < '2026-06-01'")
            conn.commit()
        except Exception:
            pass

        # Migration: partial TP close legs (TP1/TP2) stored as separate rows
        # leg_type: 'FULL' (default, all existing rows), 'TP1', 'TP2'
        # leg_qty:  contracts in this specific exit leg
        # parent_trade_id: NULL for FULL/legacy rows; points to parent for TP legs
        for _sql in [
            "ALTER TABLE trades ADD COLUMN leg_type TEXT DEFAULT 'FULL'",
            "ALTER TABLE trades ADD COLUMN leg_qty INTEGER",
            "ALTER TABLE trades ADD COLUMN parent_trade_id TEXT",
        ]:
            try:
                c.execute(_sql)
                conn.commit()
            except Exception:
                pass  # Column already exists

        # Migration: signal_source tags SWEEP vs EMA_BOUNCE for independent validation
        for _sql in [
            "ALTER TABLE signals ADD COLUMN signal_source TEXT DEFAULT 'SWEEP'",
            "ALTER TABLE trades  ADD COLUMN signal_source TEXT DEFAULT 'SWEEP'",
        ]:
            try:
                c.execute(_sql)
                conn.commit()
            except Exception:
                pass  # Column already exists

        # ----------------------------------------------------------
        # FILL LOG (intended vs actual prices from NT8 bridge)
        # Separate from trades table -- joinable on signal_id.
        # Entry fills: logged from Python after filled.txt confirmed.
        # Exit fills (STOP/TP1/FLATTEN): logged by FillTracker polling
        #   shared/fills/fills_YYYYMMDD.log written by NinjaKingStrategy.cs.
        # ----------------------------------------------------------
        c.execute("""
            CREATE TABLE IF NOT EXISTS fill_log (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                fill_id         TEXT UNIQUE NOT NULL,
                signal_id       TEXT NOT NULL,
                trade_id        TEXT,
                instrument      TEXT NOT NULL,
                direction       TEXT NOT NULL,
                order_type      TEXT NOT NULL,
                intended_price  REAL,
                actual_fill     REAL NOT NULL,
                slippage_pts    REAL,
                contracts       INTEGER NOT NULL,
                session         TEXT,
                signal_source   TEXT DEFAULT 'SWEEP',
                atr_m5          REAL,
                bar_range       REAL,
                fill_time       TEXT NOT NULL,
                created_at      TEXT DEFAULT (datetime('now'))
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_fill_log_signal ON fill_log(signal_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_fill_log_date   ON fill_log(fill_time)")
        conn.commit()

        # ----------------------------------------------------------
        # DAILY STATS (session summary written at end of each day)
        # ----------------------------------------------------------
        c.execute("""
            CREATE TABLE IF NOT EXISTS daily_stats (
                id                 INTEGER PRIMARY KEY AUTOINCREMENT,
                session_date       TEXT UNIQUE NOT NULL,
                session_name       TEXT,
                total_signals      INTEGER NOT NULL DEFAULT 0,
                aplus_signals      INTEGER NOT NULL DEFAULT 0,
                trades_taken       INTEGER NOT NULL DEFAULT 0,
                wins               INTEGER NOT NULL DEFAULT 0,
                losses             INTEGER NOT NULL DEFAULT 0,
                breakevens         INTEGER NOT NULL DEFAULT 0,
                win_rate           REAL,
                total_pnl_r        REAL NOT NULL DEFAULT 0.0,
                total_pnl_dollars  REAL NOT NULL DEFAULT 0.0,
                max_dd_intraday    REAL NOT NULL DEFAULT 0.0,
                best_trade_r       REAL,
                worst_trade_r      REAL,
                session_open       REAL,
                session_close      REAL,
                consistency_pct    REAL,
                created_at         TEXT DEFAULT (datetime('now'))
            )
        """)

        # ----------------------------------------------------------
        # Indexes for common queries
        # ----------------------------------------------------------
        c.execute("CREATE INDEX IF NOT EXISTS idx_candles_m5_ts  ON candles_m5(timestamp)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_candles_h1_ts  ON candles_h1(timestamp)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_candles_h4_ts  ON candles_h4(timestamp)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_signals_ts     ON order_signals(status)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_trades_status  ON trades(status)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_account_date   ON account_state(session_date)")

        conn.commit()
        log.info("Database initialised: %s", db_path)

    except Exception as e:
        log.error("DB init failed: %s", str(e))
        raise
    finally:
        conn.close()


def verify_schema(db_path):
    """
    Verify all required tables exist.
    Returns (ok, missing_tables) tuple.
    """
    if not os.path.exists(db_path):
        return False, REQUIRED_TABLES[:]

    try:
        conn = get_connection(db_path)
        c = conn.cursor()
        c.execute("SELECT name FROM sqlite_master WHERE type='table'")
        existing = {row[0] for row in c.fetchall()}
        conn.close()

        missing = [t for t in REQUIRED_TABLES if t not in existing]
        return len(missing) == 0, missing

    except Exception as e:
        log.error("Schema verification failed: %s", str(e))
        return False, REQUIRED_TABLES[:]


def log_signal(db_path, signal_dict):
    """Insert a detected signal into the signals table."""
    try:
        signal_dict.setdefault("signal_source", "SWEEP")
        conn = get_connection(db_path)
        c = conn.cursor()
        c.execute("""
            INSERT OR IGNORE INTO signals (
                signal_id, timestamp, instrument, direction,
                confluence_score, grade, session,
                h4_bias, h1_ob_present, h1_fvg_present,
                m5_sweep, m5_orb_sweep, m5_displacement,
                vwap_distance, atr_value,
                ai_decision, ai_confidence, ai_reasoning,
                trade_taken, skip_reason, breakdown,
                signal_source
            ) VALUES (
                :signal_id, :timestamp, :instrument, :direction,
                :confluence_score, :grade, :session,
                :h4_bias, :h1_ob_present, :h1_fvg_present,
                :m5_sweep, :m5_orb_sweep, :m5_displacement,
                :vwap_distance, :atr_value,
                :ai_decision, :ai_confidence, :ai_reasoning,
                :trade_taken, :skip_reason, :breakdown,
                :signal_source
            )
        """, signal_dict)
        conn.commit()
    except Exception as e:
        log.error("log_signal failed: %s", str(e))
    finally:
        conn.close()


def update_signal_outcome(db_path, signal_id, ai_decision, skip_reason,
                          ai_confidence=None, ai_reasoning=None,
                          trade_taken=None):
    """Finalize a previously-logged PENDING signal row with its actual outcome.

    Idempotent: only updates rows still in PENDING state, so a row that was
    already finalized (e.g. as GO/TRADE_TAKEN) cannot be clobbered.

    Called from the scan loop at each exit point that runs *after* the
    initial `log_signal(ai_decision='PENDING')` write, so the digest reflects
    the real reason a setup was skipped (STALE_FVG, AI_NOGO, etc.) instead
    of forever-PENDING which falsely implies an AI hang.
    """
    if not signal_id:
        return
    conn = None
    try:
        conn = get_connection(db_path)
        c = conn.cursor()
        c.execute("""
            UPDATE signals
               SET ai_decision   = ?,
                   skip_reason   = ?,
                   ai_confidence = COALESCE(?, ai_confidence),
                   ai_reasoning  = COALESCE(?, ai_reasoning),
                   trade_taken   = COALESCE(?, trade_taken)
             WHERE signal_id  = ?
               AND ai_decision = 'PENDING'
        """, (ai_decision, skip_reason, ai_confidence, ai_reasoning,
              trade_taken, signal_id))
        conn.commit()
    except Exception as e:
        log.error("update_signal_outcome failed for %s: %s", signal_id, str(e))
    finally:
        if conn is not None:
            conn.close()


def log_trade_open(db_path, trade_dict):
    """Insert a new open trade into the trades table."""
    # Merge caller dict over safe defaults so no NOT NULL field is ever None
    safe = {
        "signal_id":        None,
        "confluence_score": 0,
        "grade":            "?",
        "ai_decision":      "GO",
        "ai_confidence":    0.0,
        "ai_reasoning":     "",
        "session":          "NY_OPEN",
        "pattern_type":     None,
        "vwap_distance":    None,
        "market_regime":    None,
        "paper_trade":      1,
        "prop_firm":        "TradeDay",  # all new trades belong to current prop firm
        "signal_source":    "SWEEP",
    }
    safe.update(trade_dict)

    conn = None
    try:
        conn = get_connection(db_path)
        c = conn.cursor()
        # Plain INSERT -- constraint violations raise and are logged, not silently swallowed
        c.execute("""
            INSERT INTO trades (
                trade_id, signal_id, instrument, direction, quantity,
                entry_price, entry_time, stop_loss, tp1, tp2, tp3,
                confluence_score, grade, ai_decision, ai_confidence,
                ai_reasoning, session, pattern_type, vwap_distance,
                market_regime, paper_trade, prop_firm, signal_source, status
            ) VALUES (
                :trade_id, :signal_id, :instrument, :direction, :quantity,
                :entry_price, :entry_time, :stop_loss, :tp1, :tp2, :tp3,
                :confluence_score, :grade, :ai_decision, :ai_confidence,
                :ai_reasoning, :session, :pattern_type, :vwap_distance,
                :market_regime, :paper_trade, :prop_firm, :signal_source, 'OPEN'
            )
        """, safe)
        conn.commit()
        log.info("Trade logged OPEN: %s %s %s entry=%.2f",
                 safe.get("trade_id"), safe.get("direction"),
                 safe.get("instrument"), safe.get("entry_price", 0))
    except Exception as e:
        log.error("log_trade_open FAILED for trade_id=%s: %s\n%s",
                  safe.get("trade_id"), str(e), traceback.format_exc())
        raise
    finally:
        if conn:
            conn.close()


def log_trade_close(db_path, trade_id, exit_price, exit_time,
                    exit_reason, pnl_points, pnl_dollars, pnl_r):
    """Update a trade record with exit details and mark CLOSED."""
    conn = None
    try:
        conn = get_connection(db_path)
        c = conn.cursor()
        c.execute("""
            UPDATE trades
               SET exit_price  = ?,
                   exit_time   = ?,
                   exit_reason = ?,
                   pnl_points  = ?,
                   pnl_dollars = ?,
                   pnl_r       = ?,
                   status      = 'CLOSED',
                   updated_at  = datetime('now')
             WHERE trade_id = ?
        """, (exit_price, exit_time, exit_reason,
              pnl_points, pnl_dollars, pnl_r, trade_id))
        conn.commit()
        if c.rowcount == 0:
            # UPDATE matched no row -- trade_id was never logged as OPEN
            log.error(
                "log_trade_close: no row updated for trade_id=%s "
                "(trade was never logged OPEN -- inserting closed record now)",
                trade_id,
            )
            # Insert the closed trade directly so P&L is never lost
            c.execute("""
                INSERT OR IGNORE INTO trades (
                    trade_id, instrument, direction, quantity,
                    entry_price, entry_time, stop_loss, tp1, tp2, tp3,
                    exit_price, exit_time, exit_reason,
                    pnl_points, pnl_dollars, pnl_r, status
                ) VALUES (
                    ?, 'MNQ', 'UNKNOWN', 1,
                    0.0, ?, 0.0, 0.0, 0.0, 0.0,
                    ?, ?, ?,
                    ?, ?, ?, 'CLOSED'
                )
            """, (trade_id, exit_time, exit_price, exit_time, exit_reason,
                  pnl_points, pnl_dollars, pnl_r))
            conn.commit()
        else:
            log.info("Trade logged CLOSED: %s pnl=$%.2f %.2fR [%s]",
                     trade_id, pnl_dollars, pnl_r, exit_reason)
    except Exception as e:
        log.error("log_trade_close FAILED for trade_id=%s: %s\n%s",
                  trade_id, str(e), traceback.format_exc())
        raise
    finally:
        if conn:
            conn.close()


def log_partial_close_leg(db_path, parent_trade_id, leg_type,
                           exit_price, exit_time, pnl_points, pnl_dollars, pnl_r, leg_qty):
    """
    Insert a partial TP close (TP1 or TP2) as a new row in trades.

    Copies static entry metadata from the parent OPEN row so all legs share the
    same entry_time (enabling correct date-based P&L aggregation) and the same
    trade context fields.  Uses INSERT OR IGNORE so a bot restart mid-session
    cannot double-record a leg.

    leg_type values: 'TP1', 'TP2'
    Status of inserted row: 'PARTIAL_CLOSE' (excluded from single-leg queries,
    included in full-session P&L sums).
    """
    leg_trade_id = "%s_%s" % (parent_trade_id, leg_type)
    conn = None
    try:
        conn = get_connection(db_path)
        c = conn.cursor()
        c.execute("""
            INSERT OR IGNORE INTO trades (
                trade_id, parent_trade_id,
                signal_id, instrument, direction,
                quantity, entry_price, entry_time,
                stop_loss, tp1, tp2, tp3,
                exit_price, exit_time, exit_reason,
                pnl_points, pnl_dollars, pnl_r,
                confluence_score, grade, ai_decision, ai_confidence,
                session, pattern_type, paper_trade, prop_firm,
                status, leg_type, leg_qty
            )
            SELECT
                ?, ?,
                signal_id, instrument, direction,
                ?, entry_price, entry_time,
                stop_loss, tp1, tp2, tp3,
                ?, ?, ?,
                ?, ?, ?,
                confluence_score, grade, ai_decision, ai_confidence,
                session, pattern_type, paper_trade, prop_firm,
                'PARTIAL_CLOSE', ?, ?
              FROM trades
             WHERE trade_id = ?
               AND (leg_type = 'FULL' OR leg_type IS NULL)
        """, (leg_trade_id, parent_trade_id,
              leg_qty,
              exit_price, exit_time, leg_type,
              pnl_points, pnl_dollars, pnl_r,
              leg_type, leg_qty,
              parent_trade_id))
        conn.commit()
        if c.rowcount > 0:
            log.info("Partial close leg logged: %s leg=%s qty=%d pnl=$%.2f",
                     parent_trade_id, leg_type, leg_qty, pnl_dollars)
        else:
            log.debug("Partial close leg already recorded (INSERT OR IGNORE): %s %s",
                      parent_trade_id, leg_type)
    except Exception as e:
        log.error("log_partial_close_leg failed for %s %s: %s", parent_trade_id, leg_type, str(e))
    finally:
        if conn:
            conn.close()


def log_fill(db_path, fill_dict):
    """
    Insert one row into fill_log.

    fill_dict must contain:
      fill_id         unique per fill (signal_id + "_" + order_type)
      signal_id       links to trades/order_signals
      instrument, direction, order_type
      actual_fill     NT8's averageFillPrice -- the real executed price
      contracts       quantity filled
      fill_time       ISO timestamp string

    Optional:
      intended_price  what Python wrote to the signal (None for FLATTEN)
      slippage_pts    actual_fill - intended_price (pre-computed by caller)
      trade_id, session, signal_source, atr_m5, bar_range

    Uses INSERT OR IGNORE so re-processing the same fills log is safe.
    """
    conn = None
    try:
        conn = get_connection(db_path)
        c = conn.cursor()
        intended = fill_dict.get("intended_price")
        actual   = fill_dict.get("actual_fill")
        slip     = fill_dict.get("slippage_pts")
        if slip is None and intended is not None and actual is not None:
            slip = actual - intended
        c.execute("""
            INSERT OR IGNORE INTO fill_log (
                fill_id, signal_id, trade_id,
                instrument, direction, order_type,
                intended_price, actual_fill, slippage_pts,
                contracts, session, signal_source,
                atr_m5, bar_range, fill_time
            ) VALUES (
                :fill_id, :signal_id, :trade_id,
                :instrument, :direction, :order_type,
                :intended_price, :actual_fill, :slippage_pts,
                :contracts, :session, :signal_source,
                :atr_m5, :bar_range, :fill_time
            )
        """, {
            "fill_id":        fill_dict["fill_id"],
            "signal_id":      fill_dict["signal_id"],
            "trade_id":       fill_dict.get("trade_id"),
            "instrument":     fill_dict.get("instrument", "MNQ"),
            "direction":      fill_dict.get("direction", "UNKNOWN"),
            "order_type":     fill_dict["order_type"],
            "intended_price": intended,
            "actual_fill":    actual,
            "slippage_pts":   slip,
            "contracts":      fill_dict.get("contracts", 1),
            "session":        fill_dict.get("session"),
            "signal_source":  fill_dict.get("signal_source", "SWEEP"),
            "atr_m5":         fill_dict.get("atr_m5"),
            "bar_range":      fill_dict.get("bar_range"),
            "fill_time":      fill_dict["fill_time"],
        })
        conn.commit()
        if c.rowcount > 0:
            log.info("Fill logged: %s %s intended=%.2f actual=%.2f slip=%+.3f",
                     fill_dict.get("order_type"),
                     fill_dict.get("signal_id", "")[:18],
                     intended or 0.0, actual or 0.0, slip or 0.0)
    except Exception as e:
        log.error("log_fill failed for %s: %s", fill_dict.get("fill_id"), str(e))
    finally:
        if conn:
            conn.close()


def log_daily_stats(db_path, stats_dict):
    """Upsert daily stats at end of session."""
    try:
        conn = get_connection(db_path)
        c = conn.cursor()
        c.execute("""
            INSERT OR REPLACE INTO daily_stats (
                session_date, session_name,
                total_signals, aplus_signals, trades_taken,
                wins, losses, breakevens, win_rate,
                total_pnl_r, total_pnl_dollars, max_dd_intraday,
                best_trade_r, worst_trade_r,
                session_open, session_close, consistency_pct
            ) VALUES (
                :session_date, :session_name,
                :total_signals, :aplus_signals, :trades_taken,
                :wins, :losses, :breakevens, :win_rate,
                :total_pnl_r, :total_pnl_dollars, :max_dd_intraday,
                :best_trade_r, :worst_trade_r,
                :session_open, :session_close, :consistency_pct
            )
        """, stats_dict)
        conn.commit()
    except Exception as e:
        log.error("log_daily_stats failed: %s", str(e))
    finally:
        conn.close()
