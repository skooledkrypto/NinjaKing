"""
NinjaKing Backtester
Simulates the full signal pipeline on historical M5/H1/H4 data.
Uses actual SMC detection logic -- not simplified rules.
"""

import logging
import os
import sys
from datetime import datetime, timedelta

import pandas as pd
import pytz

log     = logging.getLogger("ninjakng.backtest")
EASTERN = pytz.timezone("America/New_York")

SPREAD_POINTS = 0.25   # MNQ spread per side


class NinjaKingBacktester:

    def __init__(
        self,
        start_date,
        end_date,
        starting_balance=50000.0,
        min_confluence=90,
        db_path=None,
        csv_path=None,
    ):
        """
        start_date, end_date: strings "YYYY-MM-DD" or date objects
        starting_balance:     simulation starting balance
        min_confluence:       minimum score to take a trade (default 90)
        db_path:              SQLite path for candle data (overrides csv_path)
        csv_path:             CSV file path if no SQLite available
        """
        from config import DB_PATH, MNQ_POINT_VALUE, MFFU_PROFIT_TARGET, MFFU_DAILY_LOSS_HARD_STOP, MFFU_MAX_EOD_DD

        self.db_path           = db_path or DB_PATH
        self.csv_path          = csv_path
        self.start_date        = pd.to_datetime(start_date)
        self.end_date          = pd.to_datetime(end_date)
        self.starting_balance  = starting_balance
        self.min_confluence    = min_confluence
        self.mnq_point_value   = MNQ_POINT_VALUE
        self.profit_target     = MFFU_PROFIT_TARGET
        self.daily_loss_limit  = MFFU_DAILY_LOSS_HARD_STOP
        self.max_eod_dd        = MFFU_MAX_EOD_DD

        # State
        self.balance          = starting_balance
        self.eod_dd_floor     = starting_balance - self.max_eod_dd
        self.daily_pnl        = 0.0
        self.eval_total_pnl   = 0.0
        self.eval_days_traded = 0
        self.consistency_daily_pnls = []

        # Results storage
        self.trades      = []
        self.daily_stats = []

        # Candle data (loaded in load_data)
        self.df_m5 = None
        self.df_h1 = None
        self.df_h4 = None

        log.info(
            "Backtest configured: %s to %s | balance=$%.0f | min_cf=%d",
            start_date, end_date, starting_balance, min_confluence
        )

    # ------------------------------------------------------------------
    # DATA LOADING
    # ------------------------------------------------------------------

    def load_data(self):
        """Load M5, H1, H4 candle data from SQLite or CSV."""
        if self.csv_path and os.path.exists(self.csv_path):
            self._load_from_csv()
        else:
            self._load_from_sqlite()

        if self.df_m5 is None or self.df_m5.empty:
            raise ValueError("No M5 data loaded -- check DB or CSV path")

        log.info(
            "Data loaded: M5=%d H1=%d H4=%d bars",
            len(self.df_m5), len(self.df_h1) if self.df_h1 is not None else 0,
            len(self.df_h4) if self.df_h4 is not None else 0
        )

    def _load_from_sqlite(self):
        """Load from the NT8 bridge SQLite."""
        from data.nt8_reader import get_candles
        self.df_m5 = get_candles("M5", 10000, self.db_path)
        self.df_h1 = get_candles("H1", 2000,  self.db_path)
        self.df_h4 = get_candles("H4", 500,   self.db_path)
        self._filter_date_range()

    def _load_from_csv(self):
        """Load from exported CSV (columns: time, open, high, low, close, volume)."""
        try:
            df = pd.read_csv(self.csv_path)
            df["time"] = pd.to_datetime(df["time"])
            df.sort_values("time", inplace=True)
            df.reset_index(drop=True, inplace=True)

            self.df_m5 = df.copy()
            # Resample to H1 and H4
            self.df_h1 = self._resample(df, "1h")
            self.df_h4 = self._resample(df, "4h")
            self._filter_date_range()
        except Exception as e:
            log.error("_load_from_csv failed: %s", str(e))

    def _resample(self, df, freq):
        """Resample M5 data to a higher timeframe."""
        df2 = df.copy()
        if df2["time"].dt.tz is None:
            df2["time"] = df2["time"].dt.tz_localize("America/New_York")
        df2 = df2.set_index("time")
        resampled = df2.resample(freq).agg({
            "open":   "first",
            "high":   "max",
            "low":    "min",
            "close":  "last",
            "volume": "sum",
        }).dropna().reset_index()
        return resampled

    def _filter_date_range(self):
        """Filter all dataframes to the backtest date range."""
        for attr in ["df_m5", "df_h1", "df_h4"]:
            df = getattr(self, attr)
            if df is None or df.empty:
                continue
            df["time"] = pd.to_datetime(df["time"])
            filtered = df[(df["time"] >= self.start_date) & (df["time"] <= self.end_date)]
            setattr(self, attr, filtered.reset_index(drop=True))

    # ------------------------------------------------------------------
    # BACKTEST RUNNER
    # ------------------------------------------------------------------

    def run(self):
        """
        Iterate through M5 bars and simulate the full trading pipeline.
        """
        from analysis.technical_indicators import get_technical_context
        from analysis.h4_bias import calculate_h4_bias
        from analysis.h1_structure import analyse_h1_structure
        from analysis.m5_entry import calculate_overnight_range, scan_all_setups
        from analysis.confluence_scorer import score_setup
        from execution.risk_manager import calculate_position_size

        if self.df_m5 is None or self.df_m5.empty:
            self.load_data()

        print("  Backtesting %d M5 bars from %s to %s..." % (
            len(self.df_m5), self.start_date.date(), self.end_date.date()))

        current_date = None
        consecutive_losses = 0
        pause_until = None

        for i in range(50, len(self.df_m5)):
            bar_time = self.df_m5.iloc[i]["time"]

            if hasattr(bar_time, "tzinfo") and bar_time.tzinfo is None:
                bar_time = EASTERN.localize(bar_time)

            # New day reset
            bar_date = bar_time.date()
            if current_date != bar_date:
                if current_date is not None:
                    self._end_of_day(current_date)
                current_date = bar_date
                self.daily_pnl = 0.0

            # Kill zone check (simulated)
            if not self._is_kill_zone(bar_time):
                continue

            # Flat close check
            if bar_time.hour * 60 + bar_time.minute >= 16 * 60:
                continue

            # Consecutive loss pause
            if pause_until and bar_time < pause_until:
                continue

            # MFFU checks
            if not self._mffu_ok():
                continue

            # Get data slice up to current bar
            m5_slice = self.df_m5.iloc[max(0, i - 200): i + 1].copy()
            h1_slice = self._slice_to_time(self.df_h1, bar_time, 100)
            h4_slice = self._slice_to_time(self.df_h4, bar_time, 50)

            if len(m5_slice) < 20 or len(h4_slice) < 10:
                continue

            try:
                tech    = get_technical_context(h4_slice, m5_slice, None)
                h4_bias = calculate_h4_bias(h4_slice, tech)
                h1_aln  = analyse_h1_structure(h1_slice, h4_bias, tech)

                if not h4_bias.get("tradeable"):
                    continue

                overnight = calculate_overnight_range(m5_slice)
                setups    = scan_all_setups(m5_slice, h4_bias, overnight, tech)

                for setup in setups:
                    mffu_status = self._get_mffu_status()
                    cf = score_setup(h4_bias, h1_aln, setup, self._get_session_info(bar_time), tech, mffu_status)

                    if not cf.get("proceed"):
                        continue

                    if cf["total_score"] < self.min_confluence:
                        continue

                    entry_fvg = setup.get("entry_fvg", {})
                    if not entry_fvg.get("found"):
                        continue

                    risk = calculate_position_size(
                        self.balance,
                        entry_fvg["entry_price"],
                        entry_fvg["stop_loss"],
                        tech.get("atr_m5", 10),
                        cf["total_score"],
                        self._get_session_info(bar_time),
                        mffu_status,
                    )

                    if risk["contracts"] < 1:
                        continue

                    # Simulate trade outcome
                    trade = self._simulate_trade(
                        m5_slice, i, setup, entry_fvg, risk, cf, bar_time, h4_bias
                    )

                    if trade:
                        self.trades.append(trade)
                        self.daily_pnl     += trade["pnl_dollars"]
                        self.eval_total_pnl += trade["pnl_dollars"]
                        self.balance        += trade["pnl_dollars"]

                        if trade["pnl_dollars"] < 0:
                            consecutive_losses += 1
                            if consecutive_losses >= 2:
                                pause_until = bar_time + timedelta(minutes=30)
                        else:
                            consecutive_losses = 0

                        break  # One trade per scan cycle

            except Exception as e:
                log.debug("Backtest scan error at %s: %s", bar_time, str(e))

        # Final EOD
        if current_date:
            self._end_of_day(current_date)

        print("  Backtest complete. %d trades simulated." % len(self.trades))
        return self.trades

    def _simulate_trade(self, df_m5, entry_bar_idx, setup, entry_fvg, risk, cf, bar_time, h4_bias):
        """
        Simulate entry and exit on subsequent bars.
        Returns trade dict or None.
        """
        from config import MNQ_POINT_VALUE, TP1_R, TP2_R, TP3_R, BREAKEVEN_TRIGGER_R

        direction  = "LONG" if setup["sweep"]["type"] == "SWEEP_LOW" else "SHORT"
        entry_px   = entry_fvg["entry_price"] + (SPREAD_POINTS if direction == "LONG" else -SPREAD_POINTS)
        stop_loss  = entry_fvg["stop_loss"]
        risk_pts   = abs(entry_px - stop_loss)

        if risk_pts <= 0:
            return None

        contracts    = risk["contracts"]
        tp1          = entry_px + risk_pts * TP1_R  if direction == "LONG" else entry_px - risk_pts * TP1_R
        tp2          = entry_px + risk_pts * TP2_R  if direction == "LONG" else entry_px - risk_pts * TP2_R
        tp3          = entry_px + risk_pts * TP3_R  if direction == "LONG" else entry_px - risk_pts * TP3_R
        be_level     = entry_px
        tp1_hit      = False
        remaining    = contracts
        total_pnl    = 0.0
        exit_reason  = "STOP_LOSS"
        exit_price   = stop_loss

        # Scan subsequent bars for exit
        for j in range(entry_bar_idx + 1, min(len(df_m5), entry_bar_idx + 60)):
            bar = df_m5.iloc[j]
            h   = float(bar["high"])
            l   = float(bar["low"])

            if direction == "LONG":
                if l <= stop_loss:
                    exit_reason = "BREAKEVEN" if stop_loss == entry_px else "STOP_LOSS"
                    exit_price  = stop_loss
                    break
                if not tp1_hit and h >= tp1:
                    close_qty  = max(1, round(contracts * 0.25))
                    tp1_pnl    = (tp1 - entry_px - SPREAD_POINTS) * close_qty * MNQ_POINT_VALUE
                    total_pnl += tp1_pnl
                    remaining -= close_qty
                    tp1_hit    = True
                    stop_loss  = be_level
                if tp1_hit and h >= tp2:
                    close_qty  = max(1, round(remaining * 0.5))
                    tp2_pnl    = (tp2 - entry_px - SPREAD_POINTS) * close_qty * MNQ_POINT_VALUE
                    total_pnl += tp2_pnl
                    remaining -= close_qty
                if tp1_hit and h >= tp3:
                    tp3_pnl    = (tp3 - entry_px - SPREAD_POINTS) * remaining * MNQ_POINT_VALUE
                    total_pnl += tp3_pnl
                    exit_reason = "TP3"
                    exit_price  = tp3
                    break
            else:
                if h >= stop_loss:
                    exit_reason = "BREAKEVEN" if stop_loss == entry_px else "STOP_LOSS"
                    exit_price  = stop_loss
                    break
                if not tp1_hit and l <= tp1:
                    close_qty  = max(1, round(contracts * 0.25))
                    tp1_pnl    = (entry_px - tp1 - SPREAD_POINTS) * close_qty * MNQ_POINT_VALUE
                    total_pnl += tp1_pnl
                    remaining -= close_qty
                    tp1_hit    = True
                    stop_loss  = be_level
                if tp1_hit and l <= tp2:
                    close_qty  = max(1, round(remaining * 0.5))
                    tp2_pnl    = (entry_px - tp2 - SPREAD_POINTS) * close_qty * MNQ_POINT_VALUE
                    total_pnl += tp2_pnl
                    remaining -= close_qty
                if tp1_hit and l <= tp3:
                    tp3_pnl    = (entry_px - tp3 - SPREAD_POINTS) * remaining * MNQ_POINT_VALUE
                    total_pnl += tp3_pnl
                    exit_reason = "TP3"
                    exit_price  = tp3
                    break
        else:
            # Flat close
            last_close  = float(df_m5.iloc[min(j, len(df_m5) - 1)]["close"])
            if direction == "LONG":
                total_pnl += (last_close - entry_px - SPREAD_POINTS) * remaining * MNQ_POINT_VALUE
            else:
                total_pnl += (entry_px - last_close - SPREAD_POINTS) * remaining * MNQ_POINT_VALUE
            exit_reason = "FLAT_CLOSE"
            exit_price  = last_close

        # SL hit
        if exit_reason in ("STOP_LOSS", "BREAKEVEN"):
            if direction == "LONG":
                total_pnl += (stop_loss - entry_px - SPREAD_POINTS) * remaining * MNQ_POINT_VALUE
            else:
                total_pnl += (entry_px - stop_loss - SPREAD_POINTS) * remaining * MNQ_POINT_VALUE

        pnl_r = total_pnl / (risk_pts * contracts * MNQ_POINT_VALUE) if (risk_pts * contracts) > 0 else 0

        return {
            "entry_time":   str(bar_time),
            "direction":    direction,
            "entry_price":  entry_px,
            "exit_price":   exit_price,
            "exit_reason":  exit_reason,
            "contracts":    contracts,
            "pnl_dollars":  round(total_pnl, 2),
            "pnl_r":        round(pnl_r, 2),
            "confluence":   cf["total_score"],
            "grade":        cf["grade"],
            "pattern":      setup.get("pattern", "UNKNOWN"),
            "session":      self._get_session_info(bar_time).get("zone_name", "?"),
            "balance_after": round(self.balance + total_pnl, 2),
        }

    # ------------------------------------------------------------------
    # HELPERS
    # ------------------------------------------------------------------

    def _is_kill_zone(self, bar_time):
        if bar_time.weekday() >= 5:
            return False
        m = bar_time.hour * 60 + bar_time.minute
        return (3*60 <= m < 5*60) or (9*60+30 <= m < 11*60+30) or (13*60+30 <= m < 15*60+30)

    def _get_session_info(self, bar_time):
        m = bar_time.hour * 60 + bar_time.minute
        if 9*60+30 <= m < 11*60+30:
            return {"zone_name": "NY_OPEN", "threshold": 90, "size_multiplier": 1.0, "in_zone": True}
        if 3*60 <= m < 5*60:
            return {"zone_name": "LONDON", "threshold": 90, "size_multiplier": 1.0, "in_zone": True}
        if 13*60+30 <= m < 15*60+30:
            return {"zone_name": "AFTERNOON", "threshold": 93, "size_multiplier": 0.8, "in_zone": True}
        return {"zone_name": "INACTIVE", "threshold": 90, "size_multiplier": 1.0, "in_zone": False}

    def _get_mffu_status(self):
        return {
            "can_trade":          self._mffu_ok(),
            "message":            "OK",
            "balance":            self.balance,
            "daily_pnl":          self.daily_pnl,
            "daily_loss_used":    abs(min(self.daily_pnl, 0)),
            "daily_loss_headroom": self.daily_loss_limit - abs(min(self.daily_pnl, 0)),
            "dd_headroom":        self.balance - self.eod_dd_floor,
            "target_remaining":   self.profit_target - self.eval_total_pnl,
            "eval_days_traded":   self.eval_days_traded,
            "consistency_level":  "OK",
            "size_multiplier":    1.0,
        }

    def _mffu_ok(self):
        loss = abs(min(self.daily_pnl, 0))
        if loss >= self.daily_loss_limit:
            return False
        if (self.balance - self.eod_dd_floor) < 200:
            return False
        if self.eval_total_pnl >= self.profit_target:
            return False
        return True

    def _slice_to_time(self, df, bar_time, count):
        if df is None or df.empty:
            return df
        df2 = df.copy()
        df2["time"] = pd.to_datetime(df2["time"])
        if df2["time"].dt.tz is None:
            df2["time"] = df2["time"].dt.tz_localize("America/New_York")
        filtered = df2[df2["time"] <= bar_time]
        return filtered.tail(count).reset_index(drop=True)

    def _end_of_day(self, day):
        self.eval_days_traded += 1
        self.consistency_daily_pnls.append(self.daily_pnl)

        new_floor = self.balance - self.max_eod_dd
        if new_floor > self.eod_dd_floor:
            self.eod_dd_floor = new_floor

        self.daily_stats.append({
            "date":       str(day),
            "daily_pnl":  round(self.daily_pnl, 2),
            "balance":    round(self.balance, 2),
            "dd_floor":   round(self.eod_dd_floor, 2),
            "trades_day": sum(1 for t in self.trades if str(day) in t.get("entry_time", "")),
        })

    # ------------------------------------------------------------------
    # REPORT
    # ------------------------------------------------------------------

    def generate_report(self):
        """Print a comprehensive backtest summary."""
        from monitoring.performance import compute_summary, compute_session_breakdown, compute_pattern_breakdown

        if not self.trades:
            print("  No trades to report.")
            return

        # Convert trades list to dicts with pnl_dollars key
        summary    = compute_summary(self.trades)
        sess_bk    = compute_session_breakdown(self.trades)
        pat_bk     = compute_pattern_breakdown(self.trades)

        print("")
        print("  N I N J A K I N G  -- Backtest Report")
        print("  Period:  %s to %s" % (self.start_date.date(), self.end_date.date()))
        print("  Balance: $%.0f -> $%.2f" % (self.starting_balance, self.balance))
        print("  " + "=" * 50)
        print("")
        print("  OVERALL RESULTS:")
        print("    Trades:        %d" % summary["total_trades"])
        print("    Wins:          %d | Losses: %d | BEs: %d" % (
            summary["wins"], summary["losses"], summary["breakevens"]))
        print("    Win Rate:      %.1f%% (target: 75%%+)" % summary["win_rate_pct"])
        print("    Total R:       %+.2fR" % summary["total_r"])
        print("    Total P&L:     $%.2f" % summary["total_pnl_dollars"])
        print("    Profit Factor: %.2f (target: 2.5+)" % summary["profit_factor"])
        print("    Max DD:        N/A (tracked per-day)")
        print("    Days Traded:   %d" % self.eval_days_traded)
        print("")

        # MFFU evaluation simulation
        eval_pass = (
            self.eval_total_pnl >= self.profit_target and
            self.eval_days_traded >= 10
        )
        print("  MFFU EVALUATION SIMULATION:")
        print("    Total P&L: $%.2f / $%.0f target" % (self.eval_total_pnl, self.profit_target))
        print("    Days:      %d / 10 minimum" % self.eval_days_traded)
        print("    Result:    %s" % ("PASS" if eval_pass else "NOT YET (insufficient data)"))
        print("")

        if sess_bk:
            print("  BY SESSION:")
            for s, d in sess_bk.items():
                print("    %-12s %d trades  %.1f%% WR  %+.2fR" % (
                    s, d["trades"], d["win_rate"], d["total_r"]))
            print("")

        if pat_bk:
            print("  BY PATTERN:")
            for p, d in pat_bk.items():
                print("    %-20s %d trades  %.1f%% WR  %+.2fR" % (
                    p, d["trades"], d["win_rate"], d["total_r"]))
            print("")

        meets_wr = summary["win_rate_pct"] >= 75
        meets_pf = summary["profit_factor"] >= 2.5
        print("  TARGETS:")
        print("    Win Rate 75%%+:   %s (actual %.1f%%)" % (
            "PASS" if meets_wr else "FAIL", summary["win_rate_pct"]))
        print("    Profit Factor 2.5+: %s (actual %.2f)" % (
            "PASS" if meets_pf else "FAIL", summary["profit_factor"]))
        print("")
