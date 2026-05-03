"""
Tradovate Bridge for NinjaKing.
Replaces nt8_reader.py -- provides the same module-level interface
(get_candles, get_account_state, is_bridge_connected) but backed by the
live Tradovate REST + WebSocket API instead of the NT8 file bridge.

Module-level functions are drop-in replacements for nt8_reader so the
rest of the codebase doesn't need to change its imports.
"""

import logging
import threading
from datetime import datetime

import pandas as pd
import pytz

from data.tradovate_client import TradovateClient, get_front_month_symbol

log = logging.getLogger("ninjakng.tradovate_bridge")
EASTERN = pytz.timezone("America/New_York")

# Singleton client instance -- initialized once on first use
_client = None
_client_lock = threading.Lock()
_init_attempted = False  # prevents re-trying if credentials are missing


def _get_client():
    """
    Return the singleton TradovateClient, initializing it on first call.
    Reads credentials from config (which loads from .env).
    Returns None if credentials are missing or auth fails.
    """
    global _client, _init_attempted

    # Fast path -- already initialized
    if _client is not None:
        return _client

    with _client_lock:
        # Double-check inside the lock (another thread might have initialized)
        if _client is not None:
            return _client

        # Don't retry if we already know credentials are missing
        if _init_attempted:
            return None
        _init_attempted = True

        try:
            from config import (
                TRADOVATE_USERNAME, TRADOVATE_PASSWORD,
                TRADOVATE_ACCOUNT_ID, TRADOVATE_ENV
            )
        except ImportError as e:
            log.error("config.py missing Tradovate settings: %s", str(e))
            return None

        # Require all four credentials to be set
        if not all([TRADOVATE_USERNAME, TRADOVATE_PASSWORD, TRADOVATE_ACCOUNT_ID]):
            log.warning(
                "Tradovate credentials not set in .env -- "
                "add TRADOVATE_USERNAME, TRADOVATE_PASSWORD, TRADOVATE_ACCOUNT_ID"
            )
            return None

        # Create and authenticate the client
        client = TradovateClient(
            username=TRADOVATE_USERNAME,
            password=TRADOVATE_PASSWORD,
            account_id=TRADOVATE_ACCOUNT_ID,
            env=TRADOVATE_ENV or "demo",
        )

        token = client.authenticate()
        if not token:
            log.error("Tradovate authentication failed -- check credentials in .env")
            return None

        # Start the market data WebSocket for real-time data and bar requests
        client.connect_websocket()

        _client = client
        log.info("TradovateBridge initialized successfully")
        return _client


class TradovateBridge:
    """
    High-level bridge between NinjaKing Python logic and the Tradovate API.
    Wraps TradovateClient with the exact interface expected by the rest of the bot.

    get_candles(), get_account_state(), is_bridge_connected() match nt8_reader.py exactly.
    Additional methods handle live trade execution (used when PAPER_TRADING = False).
    """

    def __init__(self):
        self._client = _get_client()

    # ------------------------------------------------------------------
    # NT8_READER COMPATIBLE INTERFACE
    # ------------------------------------------------------------------

    def get_candles(self, timeframe, count=200):
        """
        Fetch OHLCV bars from Tradovate and return as a pandas DataFrame.
        timeframe: "M5", "H1", or "H4"
        count:     number of bars to return (ignored for H4 -- returns all available)
        Returns DataFrame with columns: time, open, high, low, close, volume
        Returns empty DataFrame if not connected or on error.
        """
        if not self._client:
            return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])

        # Map timeframe strings to Tradovate minute counts
        tf_map = {"M5": 5, "H1": 60, "H4": 240}
        unit_number = tf_map.get(timeframe.upper())
        if not unit_number:
            log.error("Unknown timeframe '%s' -- expected M5, H1, or H4", timeframe)
            return pd.DataFrame()

        # H4 needs all available bars for swing detection -- don't cap it
        fetch_count = count if timeframe.upper() != "H4" else 300

        symbol = get_front_month_symbol()

        try:
            bars = self._client.get_bars(symbol, "Minute", unit_number, fetch_count)
        except Exception as e:
            log.error("get_bars(%s) failed: %s", timeframe, str(e))
            return pd.DataFrame()

        if not bars:
            log.warning("No bars returned for %s %s", symbol, timeframe)
            return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])

        # Convert Tradovate bar format to the standard DataFrame format
        rows = []
        for bar in bars:
            try:
                # Tradovate bars have upVolume + downVolume; sum for total volume
                volume = float(bar.get("upVolume", 0)) + float(bar.get("downVolume", 0))
                rows.append({
                    "time":   pd.to_datetime(bar["timestamp"]),
                    "open":   float(bar.get("open", 0)),
                    "high":   float(bar.get("high", 0)),
                    "low":    float(bar.get("low", 0)),
                    "close":  float(bar.get("close", 0)),
                    "volume": volume,
                })
            except (KeyError, ValueError, TypeError) as e:
                log.debug("Skipping malformed bar: %s -- %s", str(e), str(bar)[:80])

        if not rows:
            return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])

        df = pd.DataFrame(rows)
        df.sort_values("time", inplace=True)
        df.reset_index(drop=True, inplace=True)

        # Cap to requested count after sorting (for non-H4 timeframes)
        if timeframe.upper() != "H4" and count and len(df) > count:
            df = df.tail(count).reset_index(drop=True)

        return df

    def get_account_state(self):
        """
        Fetch current account state from Tradovate.
        Returns a dict matching nt8_reader.get_account_state() format exactly
        so mffu_compliance.py and other modules work without changes.
        Falls back to config defaults if Tradovate is unavailable.
        """
        from config import ACCOUNT_BALANCE, MFFU_MAX_EOD_DD

        # Default dict -- same structure as nt8_reader's default
        default = {
            "balance":               ACCOUNT_BALANCE,
            "starting_balance":      ACCOUNT_BALANCE,
            "eod_dd_floor":          ACCOUNT_BALANCE - MFFU_MAX_EOD_DD,
            "daily_pnl":             0.0,
            "eval_total_pnl":        0.0,
            "eval_days_traded":      0,
            "eval_profit_target":    3000.0,
            "eval_daily_loss_limit": 1000.0,
            "eval_max_dd":           2000.0,
            "consistency_daily_max": 0.0,
            "open_positions":        0,
            "unrealized_pnl":        0.0,
            "equity":                ACCOUNT_BALANCE,
            "session_date":          datetime.now().strftime("%Y-%m-%d"),
            "updated_at":            None,
            "source":                "default",
        }

        if not self._client:
            return default

        try:
            # Get cash balance snapshot from Tradovate
            balance_data = self._client.get_cash_balance()
            positions    = self._client.get_positions()

            if not balance_data:
                return default

            # Map Tradovate fields to NinjaKing expected keys
            # Tradovate cashBalance is the current account equity
            cash_balance = float(balance_data.get("cashBalance", ACCOUNT_BALANCE))
            realized_pnl = float(balance_data.get("realizedPnL", 0.0))
            unrealized   = float(balance_data.get("openTradeEquity", 0.0))
            equity       = cash_balance + unrealized

            # Count open positions (non-zero netPos)
            open_count = len([p for p in positions if p.get("netPos", 0) != 0])

            result = dict(default)
            result.update({
                "balance":        cash_balance,
                "equity":         equity,
                "daily_pnl":      realized_pnl,
                "unrealized_pnl": unrealized,
                "open_positions": open_count,
                "updated_at":     datetime.now(EASTERN).strftime("%Y-%m-%d %H:%M:%S"),
                "source":         "tradovate",
            })
            return result

        except Exception as e:
            log.warning("get_account_state from Tradovate failed: %s", str(e))
            return default

    def is_bridge_connected(self):
        """
        Return True if the Tradovate client is authenticated and the
        WebSocket is connected and authorized.
        """
        if not self._client:
            return False
        return self._client.is_authenticated() and self._client._ws_authorized

    # ------------------------------------------------------------------
    # LIVE TRADE EXECUTION
    # Only called when PAPER_TRADING = False (Sprint 9+)
    # ------------------------------------------------------------------

    def place_trade(self, direction, contracts, stop_loss, tp1, tp2, tp3):
        """
        Place a live market order with a stop-loss bracket via Tradovate.
        direction:  "LONG" or "SHORT"
        contracts:  integer
        stop_loss:  stop price level
        tp1/tp2/tp3: take profit levels (trade_manager handles closing at each TP)
        Returns dict: {"order_id": str, "status": "LIVE"|"FAILED", "error": str|None}

        NOTE: PAPER_TRADING = True is hardcoded in config.py.
        This function will not be reached until Sprint 9 when that is changed.
        """
        from config import PAPER_TRADING

        if PAPER_TRADING:
            # Should never reach here during paper mode -- safety guard
            log.warning("place_trade called in PAPER mode -- returning simulated fill")
            return {"order_id": "PAPER-GUARD", "status": "PAPER", "error": None}

        if not self._client:
            return {"order_id": None, "status": "FAILED", "error": "Tradovate not connected"}

        # Map LONG/SHORT to BUY/SELL for Tradovate
        tv_direction = "BUY" if direction.upper() == "LONG" else "SELL"

        order_id = self._client.place_bracket_order(tv_direction, contracts, stop_loss)
        if order_id:
            log.info(
                "Live trade placed: %s x%d stop=%.2f tp1=%.2f -- orderId=%s",
                direction, contracts, stop_loss, tp1, order_id
            )
            return {"order_id": order_id, "status": "LIVE", "error": None}
        else:
            log.error("place_trade failed for %s x%d", direction, contracts)
            return {"order_id": None, "status": "FAILED", "error": "Order placement failed"}

    def close_position(self, position_id, contracts, direction):
        """
        Close an open position by placing a market order in the opposite direction.
        position_id: Tradovate order/position ID
        contracts:   number of contracts to close (partial close supported)
        direction:   "LONG" or "SHORT" (of the ORIGINAL position -- we invert it)
        Returns orderId of the close order, or None on failure.
        """
        if not self._client:
            return None

        # To close a LONG, we SELL; to close a SHORT, we BUY
        close_dir = "SELL" if direction.upper() == "LONG" else "BUY"
        order_id = self._client.close_position_market(close_dir, contracts)
        if order_id:
            log.info("Position closed: %s %s x%d -- closeOrderId=%s",
                     direction, position_id, contracts, order_id)
        return order_id

    def monitor_positions(self):
        """
        Get current open positions and their unrealized P&L.
        Returns list of dicts: {position_id, direction, contracts, entry_price, current_pnl}
        Returns empty list if not connected or no open positions.
        """
        if not self._client:
            return []

        try:
            positions = self._client.get_positions()
            result = []
            for pos in positions:
                net = pos.get("netPos", 0)
                if net == 0:
                    continue
                result.append({
                    "position_id": str(pos.get("id", "")),
                    "direction":   "LONG" if net > 0 else "SHORT",
                    "contracts":   abs(net),
                    "entry_price": float(pos.get("netPrice", 0)),
                    "current_pnl": float(pos.get("openPnL", 0)),
                })
            return result
        except Exception as e:
            log.error("monitor_positions error: %s", str(e))
            return []


# ------------------------------------------------------------------
# MODULE-LEVEL FUNCTIONS -- drop-in replacements for nt8_reader.py
# Imports can be changed from: from data.nt8_reader import X
# To:                          from data.tradovate_bridge import X
# ------------------------------------------------------------------

_bridge = TradovateBridge()  # module-level singleton


def get_candles(timeframe, count=200, db_path=None):
    """Same signature as nt8_reader.get_candles(). db_path ignored."""
    return _bridge.get_candles(timeframe, count)


def get_account_state(db_path=None):
    """Same signature as nt8_reader.get_account_state(). db_path ignored."""
    return _bridge.get_account_state()


def is_bridge_connected(db_path=None, max_age_minutes=5):
    """Same signature as nt8_reader.is_bridge_connected(). max_age_minutes ignored."""
    return _bridge.is_bridge_connected()


def get_candle_count(timeframe, db_path=None):
    """Return number of available bars for a timeframe (for diagnostics)."""
    df = _bridge.get_candles(timeframe, 10)
    return len(df)
