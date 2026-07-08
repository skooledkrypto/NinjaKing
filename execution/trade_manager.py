"""
Trade Manager -- monitors open positions and applies TP/SL/breakeven logic.
Checks every 5 seconds. Forces all positions closed at 4:00 PM EST.
Tracks consecutive losses and pauses after 2 in a row.
"""

import logging
import sqlite3
import time
from datetime import datetime, timedelta

import pytz

log     = logging.getLogger("ninjakng.trade_manager")
EASTERN = pytz.timezone("America/New_York")


class TradePosition:
    """Represents a single open trade position."""

    def __init__(
        self,
        ticket,
        signal_id,
        direction,
        entry_price,
        stop_loss,
        tp1,
        tp2,
        tp3,
        contracts,
        paper_trading=True,
        session="NY_OPEN",
        instrument="MNQ",
    ):
        self.ticket             = ticket
        self.signal_id          = signal_id
        self.direction          = direction.upper()
        self.entry_price        = entry_price
        self.stop_loss          = stop_loss
        self.tp1                = tp1
        self.tp2                = tp2
        self.tp3                = tp3
        self.contracts_original = contracts
        self.contracts_current  = contracts
        self.breakeven_set      = False
        self.tp1_hit            = False
        self.tp2_hit            = False
        self.open_time          = datetime.now(pytz.utc).astimezone(EASTERN)
        self.peak_profit_r      = 0.0
        self.paper_trading      = paper_trading
        self.session            = session
        self.instrument         = (instrument or "MNQ").upper()
        self.status             = "OPEN"

    @property
    def point_value(self):
        from config import MNQ_POINT_VALUE, MES_POINT_VALUE
        return MES_POINT_VALUE if self.instrument == "MES" else MNQ_POINT_VALUE

    def current_profit_r(self, current_price):
        """Return current profit in R multiples."""
        risk = abs(self.entry_price - self.stop_loss)
        if risk <= 0:
            return 0.0
        if self.direction == "LONG":
            return (current_price - self.entry_price) / risk
        else:
            return (self.entry_price - current_price) / risk

    def current_pnl_dollars(self, current_price):
        """Return current unrealised P&L in dollars."""
        if self.direction == "LONG":
            return (current_price - self.entry_price) * self.contracts_current * self.point_value
        else:
            return (self.entry_price - current_price) * self.contracts_current * self.point_value

    def is_flat_close_time(self):
        """True if past 4:00 PM ET."""
        from config import MFFU_FLAT_CLOSE_HOUR, MFFU_FLAT_CLOSE_MINUTE
        now  = datetime.now(pytz.utc).astimezone(EASTERN)
        flat = MFFU_FLAT_CLOSE_HOUR * 60 + MFFU_FLAT_CLOSE_MINUTE
        return (now.hour * 60 + now.minute) >= flat


class TradeManager:
    """
    Manages all open positions for one MFFU account.
    Call run_loop() in a background thread.
    """

    def __init__(self, db_path=None, paper_trading=True):
        from config import DB_PATH, PAPER_TRADING
        self.db_path       = db_path or DB_PATH
        self.paper_trading = paper_trading if paper_trading is not None else PAPER_TRADING
        self.positions     = {}   # signal_id -> TradePosition
        self.consecutive_losses  = 0
        self.last_loss_time      = None
        self._running            = False

    # ------------------------------------------------------------------
    # POSITION REGISTRY
    # ------------------------------------------------------------------

    def add_position(self, position):
        """Register a newly opened trade."""
        self.positions[position.signal_id] = position
        log.info(
            "Position added: %s %s x%d entry=%.2f sl=%.2f",
            position.direction, position.signal_id,
            position.contracts_current, position.entry_price, position.stop_loss
        )

    def remove_position(self, signal_id):
        """Remove a closed position from the registry."""
        if signal_id in self.positions:
            del self.positions[signal_id]

    def get_open_count(self):
        return len(self.positions)

    # ------------------------------------------------------------------
    # CONSECUTIVE LOSS PAUSE
    # ------------------------------------------------------------------

    def is_paused(self):
        """True if in a post-loss 30-minute pause."""
        from config import MAX_CONSECUTIVE_LOSSES, CONSECUTIVE_LOSS_PAUSE_MINUTES
        if self.consecutive_losses < MAX_CONSECUTIVE_LOSSES:
            return False
        if self.last_loss_time is None:
            return False
        elapsed = (datetime.now(pytz.utc).astimezone(EASTERN) - self.last_loss_time).total_seconds() / 60
        return elapsed < CONSECUTIVE_LOSS_PAUSE_MINUTES

    # ------------------------------------------------------------------
    # POSITION MONITOR
    # ------------------------------------------------------------------

    def monitor_all_positions(self, current_price, compliance=None):
        """
        Check all open positions against TP, SL, and breakeven levels.
        Updates stop_loss and closes partial positions as targets are hit.
        Closes all at flat-close time.

        current_price: latest MNQ price
        compliance:    MFFUCompliance instance (optional -- for P&L updates)

        Returns list of closed trade dicts.
        """
        from config import BREAKEVEN_TRIGGER_R, TP1_R, TP2_R, TP3_R, MNQ_POINT_VALUE

        closed_trades = []

        for sig_id, pos in list(self.positions.items()):
            try:
                pnl_r = pos.current_profit_r(current_price)
                pnl_dollars = pos.current_pnl_dollars(current_price)

                if pnl_r > pos.peak_profit_r:
                    pos.peak_profit_r = pnl_r

                # TP1: close 25% at 1.5R
                if not pos.tp1_hit and pnl_r >= TP1_R:
                    close_qty = max(1, round(pos.contracts_original * 0.25))
                    close_qty = min(close_qty, pos.contracts_current)
                    pos.contracts_current -= close_qty
                    pos.tp1_hit = True
                    log.info("TP1 hit: %s +1.5R close %d contracts", sig_id, close_qty)
                    self._log_partial_close(pos, current_price, "TP1", close_qty, compliance)

                # TP2: close 50% of remaining at 3.0R
                if pos.tp1_hit and not pos.tp2_hit and pnl_r >= TP2_R:
                    close_qty = max(1, round(pos.contracts_current * 0.50))
                    pos.contracts_current -= close_qty
                    pos.tp2_hit = True
                    log.info("TP2 hit: %s +3.0R close %d contracts", sig_id, close_qty)
                    self._log_partial_close(pos, current_price, "TP2", close_qty, compliance)

                # TP3: close all remaining at 5.0R
                if pos.tp1_hit and pos.tp2_hit and pnl_r >= 5.0:
                    log.info("TP3 hit: %s +5.0R closing all %d contracts", sig_id, pos.contracts_current)
                    trade = self._close_position(pos, current_price, "TP3", compliance)
                    closed_trades.append(trade)
                    self.remove_position(sig_id)
                    continue

                # Breakeven: move SL to entry at 1.0R
                if not pos.breakeven_set and pnl_r >= BREAKEVEN_TRIGGER_R:
                    pos.stop_loss    = pos.entry_price
                    pos.breakeven_set = True
                    log.info("Breakeven set: %s SL moved to %.2f", sig_id, pos.entry_price)

                # Stop loss hit
                sl_hit = (
                    (pos.direction == "LONG"  and current_price <= pos.stop_loss) or
                    (pos.direction == "SHORT" and current_price >= pos.stop_loss)
                )
                if sl_hit:
                    reason = "BREAKEVEN" if pos.breakeven_set else "STOP_LOSS"
                    log.info("SL hit: %s at %.2f reason=%s", sig_id, current_price, reason)
                    trade = self._close_position(pos, current_price, reason, compliance)
                    closed_trades.append(trade)
                    self.remove_position(sig_id)

                    if reason == "STOP_LOSS":
                        self.consecutive_losses += 1
                        self.last_loss_time = datetime.now(pytz.utc).astimezone(EASTERN)
                    else:
                        self.consecutive_losses = 0
                    continue

                # Flat close time
                if pos.is_flat_close_time():
                    log.info("Flat close: %s time=4:00 PM ET", sig_id)
                    trade = self._close_position(pos, current_price, "FLAT_CLOSE", compliance)
                    closed_trades.append(trade)
                    self.remove_position(sig_id)
                    continue

            except Exception as e:
                log.error("monitor_all_positions error for %s: %s", sig_id, str(e))

        return closed_trades

    # ------------------------------------------------------------------
    # CLOSE HELPERS
    # ------------------------------------------------------------------

    def _close_position(self, pos, exit_price, exit_reason, compliance=None):
        """Record a closed trade and update compliance P&L."""
        if pos.direction == "LONG":
            pnl_pts = exit_price - pos.entry_price
        else:
            pnl_pts = pos.entry_price - exit_price

        pnl_dollars = pnl_pts * pos.contracts_current * pos.point_value
        risk_pts    = abs(pos.entry_price - pos.stop_loss)
        pnl_r       = (pnl_pts / risk_pts) if risk_pts > 0 else 0.0

        log.info(
            "Trade closed: %s %s x%d pnl=%.1fpts $%.2f %.2fR [%s]",
            pos.direction, pos.signal_id, pos.contracts_current,
            pnl_pts, pnl_dollars, pnl_r, exit_reason
        )

        # P&L into compliance: PAPER mode only. In LIVE mode this pnl_dollars is
        # RECONSTRUCTED from a ~10s price sample (not an NT8 fill) -- feeding it to
        # compliance is exactly what produced the fictional "-$514 BREAKEVEN".
        # Live compliance P&L is re-sourced from the real account balance feed
        # (MFFUCompliance.refresh_from_ground_truth) and the NT8 executions ledger.
        if compliance and self.paper_trading:
            try:
                compliance.update_pnl(pnl_dollars)
            except Exception as e:
                log.warning("compliance.update_pnl failed: %s", str(e))
        elif not self.paper_trading:
            log.info(
                "Live close %s [%s]: reconstructed pnl=$%.2f NOT fed to compliance "
                "-- real P&L comes from the ground-truth balance feed / ledger",
                pos.signal_id, exit_reason, pnl_dollars,
            )

        # Live mode: NT8 Strategy manages all order execution (stop loss, TPs, flat close).
        # Python's role here is SQLite logging (estimated) + display only.

        self._save_trade_close(pos, exit_price, exit_reason, pnl_pts, pnl_dollars, pnl_r)

        pos.status = "CLOSED"
        if pnl_dollars > 0:
            self.consecutive_losses = 0

        return {
            "signal_id":   pos.signal_id,
            "direction":   pos.direction,
            "entry_price": pos.entry_price,
            "exit_price":  exit_price,
            "contracts":   pos.contracts_current,
            "pnl_points":  pnl_pts,
            "pnl_dollars": pnl_dollars,
            "pnl_r":       pnl_r,
            "exit_reason": exit_reason,
        }

    def _log_partial_close(self, pos, exit_price, reason, qty, compliance):
        """Log a partial TP close and persist the leg to SQLite."""
        if pos.direction == "LONG":
            pnl_pts = exit_price - pos.entry_price
        else:
            pnl_pts = pos.entry_price - exit_price

        pnl_dollars = pnl_pts * qty * pos.point_value
        risk_pts    = abs(pos.entry_price - pos.stop_loss)
        pnl_r       = (pnl_pts / risk_pts) if risk_pts > 0 else 0.0

        log.info(
            "Partial close (%s): %s x%d pnl=%.1fpts $%.2f %.2fR",
            reason, pos.signal_id, qty, pnl_pts, pnl_dollars, pnl_r
        )
        # PAPER only -- see _close_position: live reconstructed P&L must not drive
        # compliance; it is re-sourced from the real account feed / NT8 ledger.
        if compliance and self.paper_trading:
            try:
                compliance.update_pnl(pnl_dollars)
            except Exception:
                pass

        self._save_partial_close_leg(pos, exit_price, reason, qty, pnl_pts, pnl_dollars, pnl_r)

        # Live mode: NT8 Strategy executes partial exits natively at TP price levels.

    def _save_partial_close_leg(self, pos, exit_price, reason, qty, pnl_pts, pnl_dollars, pnl_r):
        """Persist a TP partial-close leg to SQLite as a separate row."""
        try:
            from monitoring.logger import log_partial_close_leg
            log_partial_close_leg(
                self.db_path,
                pos.signal_id,
                reason,
                exit_price,
                datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S"),
                pnl_pts,
                pnl_dollars,
                pnl_r,
                qty,
            )
        except Exception as e:
            log.warning("_save_partial_close_leg failed: %s", str(e))

    def _save_trade_close(self, pos, exit_price, exit_reason, pnl_pts, pnl_dollars, pnl_r):
        """Persist trade close to SQLite."""
        try:
            from monitoring.logger import log_trade_close
            log_trade_close(
                self.db_path,
                pos.signal_id,
                exit_price,
                datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S"),
                exit_reason,
                pnl_pts,
                pnl_dollars,
                pnl_r,
            )
        except Exception as e:
            log.warning("_save_trade_close failed: %s", str(e))

    # ------------------------------------------------------------------
    # BACKGROUND LOOP
    # ------------------------------------------------------------------

    def run_loop(self, get_price_fn, compliance=None, interval_seconds=5):
        """
        Background monitoring loop. Call in a thread.
        get_price_fn: callable that returns current MNQ price as float.
        """
        self._running = True
        log.info("Trade manager loop started (interval=%ds)", interval_seconds)

        while self._running:
            try:
                if self.positions:
                    price = get_price_fn()
                    if price and price > 0:
                        self.monitor_all_positions(price, compliance)
            except Exception as e:
                log.error("Trade manager loop error: %s", str(e))

            time.sleep(interval_seconds)

    def stop(self):
        self._running = False
