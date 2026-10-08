"""
NinjaKing Backtester
Simulates the full signal pipeline on historical M5/H1/H4 data.
Uses actual SMC detection logic -- not simplified rules.
"""

import glob
import logging
import os
import sys
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytz

log     = logging.getLogger("ninjakng.backtest")
EASTERN = pytz.timezone("America/New_York")

SPREAD_POINTS = 0.25   # MNQ spread per side


# ------------------------------------------------------------------
# NT8 EXPORT LOADER (module-level, usable without a backtest instance)
# ------------------------------------------------------------------

def load_nt8_export(folder_path):
    """
    Load all NT8-exported MNQ .txt files from folder_path.
    NT8 format: YYYYMMDD HHMMSS;O;H;L;C;V  (1-minute bars, Eastern time, no header)
    Combines all contract files, deduplicates, resamples to M5 / H1 / H4.
    Returns dict: {"df_m5": df, "df_h1": df, "df_h4": df}
    """
    txt_files = sorted(glob.glob(os.path.join(folder_path, "MNQ*.txt")))
    if not txt_files:
        raise FileNotFoundError("No MNQ*.txt files found in %s" % folder_path)

    print("  Loading %d contract file(s)..." % len(txt_files))
    frames = []
    for fpath in txt_files:
        df = _parse_nt8_file(fpath)
        if not df.empty:
            print("    %-36s %7d bars  %s -> %s" % (
                os.path.basename(fpath), len(df),
                str(df["time"].iloc[0])[:10],
                str(df["time"].iloc[-1])[:10],
            ))
            frames.append(df)

    if not frames:
        raise ValueError("All NT8 files were empty or unparseable")

    df_all = pd.concat(frames, ignore_index=True)
    df_all.sort_values("time", inplace=True)
    # Keep front-month data at rollover: first occurrence of each timestamp
    df_all.drop_duplicates(subset=["time"], keep="first", inplace=True)
    df_all.reset_index(drop=True, inplace=True)

    print("  Combined: %d 1-min bars  (%s to %s)" % (
        len(df_all),
        str(df_all["time"].iloc[0])[:10],
        str(df_all["time"].iloc[-1])[:10],
    ))

    print("  Resampling to M5, H1, H4...")
    df_m5 = _resample_nt8(df_all, "5min")
    df_h1 = _resample_nt8(df_all, "1h")
    df_h4 = _resample_nt8(df_all, "4h")

    print("  M5: %d bars | H1: %d bars | H4: %d bars" % (
        len(df_m5), len(df_h1), len(df_h4)))

    return {"df_m5": df_m5, "df_h1": df_h1, "df_h4": df_h4}


def _parse_nt8_file(fpath):
    """Parse a single NT8 1-minute export file.  Returns empty DataFrame on error."""
    try:
        with open(fpath, "r", encoding="utf-8", errors="replace") as f:
            first_line = f.readline()
        delim = ";" if ";" in first_line else ","

        df = pd.read_csv(
            fpath, sep=delim, header=None,
            names=["dt", "open", "high", "low", "close", "volume"],
            dtype={"dt": str}, encoding="utf-8", encoding_errors="replace",
        )
        df["time"] = pd.to_datetime(df["dt"], format="%Y%m%d %H%M%S", errors="coerce")
        df.drop(columns=["dt"], inplace=True)
        df.dropna(subset=["time"], inplace=True)

        for col in ["open", "high", "low", "close"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0).astype(int)

        df.dropna(subset=["open", "close"], inplace=True)
        return df[["time", "open", "high", "low", "close", "volume"]].reset_index(drop=True)
    except Exception as e:
        log.error("_parse_nt8_file(%s): %s", os.path.basename(fpath), e)
        return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])


def _resample_nt8(df_1min, freq):
    """
    Resample 1-minute bars to freq ('5min', '1h', '4h').
    Timestamps are Eastern-naive.  Localize to Eastern (dropping the
    nonexistent spring-forward hour) so DST transitions are handled
    correctly, then strip tz-info back to naive before returning.
    """
    df = df_1min.copy()

    # Localize to Eastern: nonexistent spring-forward bars → NaT, drop them
    df["time"] = df["time"].dt.tz_localize(
        "America/New_York", ambiguous="NaT", nonexistent="NaT"
    )
    df = df.dropna(subset=["time"]).set_index("time")

    agg = df.resample(freq, label="left", closed="left").agg({
        "open":   "first",
        "high":   "max",
        "low":    "min",
        "close":  "last",
        "volume": "sum",
    })
    agg = agg.dropna(subset=["open", "close"])
    agg = agg[agg["volume"] > 0]
    agg = agg.reset_index()

    # Strip timezone so downstream code stays tz-naive (same as live CSV)
    agg["time"] = agg["time"].dt.tz_localize(None)
    return agg


class NinjaKingBacktester:

    def __init__(
        self,
        start_date,
        end_date,
        starting_balance=50000.0,
        min_confluence=90,
        db_path=None,
        csv_path=None,
        disable_mffu=False,
        include_ema_bounce=False,
        slippage_pts=None,
    ):
        """
        start_date, end_date: strings "YYYY-MM-DD" or date objects
        starting_balance:     simulation starting balance
        min_confluence:       minimum score to take a trade (default 90)
        db_path:              SQLite path for candle data (overrides csv_path)
        csv_path:             CSV file path if no SQLite available
        include_ema_bounce:   also scan EMA bounce setups when no sweep found
        slippage_pts:         latency slippage in points (None = use LATENCY_SLIPPAGE_POINTS from config)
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

        self.disable_mffu      = disable_mffu
        self.include_ema_bounce = include_ema_bounce
        self.slippage_pts      = slippage_pts  # None = use config default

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
        self.funnel_stats = {
            "bars_scanned":           0,
            "kill_zone":              0,
            "mffu_blocked":           0,
            "h4_tradeable":           0,
            "setups_found":           0,
            "sweeps_detected":        0,
            "displacement_confirmed": 0,
            "scored_90plus":          0,
            "entry_fvg_found":        0,
            "trades_taken":           0,
        }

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
        """
        Filter M5 to the backtest date range only.
        H1 and H4 retain all available history so bias/structure calculations
        always have enough context (H4 needs 30+ bars; filtering to a 3-day
        window would leave ~12 bars and force NEUTRAL bias on every bar).
        _slice_to_time already limits H1/H4 to data before each bar's time.
        """
        for attr in ["df_m5"]:
            df = getattr(self, attr)
            if df is None or df.empty:
                continue
            df["time"] = pd.to_datetime(df["time"])
            filtered = df[(df["time"] >= self.start_date) & (df["time"] <= self.end_date)]
            setattr(self, attr, filtered.reset_index(drop=True))

        for attr in ["df_h1", "df_h4"]:
            df = getattr(self, attr)
            if df is None or df.empty:
                continue
            df["time"] = pd.to_datetime(df["time"])
            setattr(self, attr, df.reset_index(drop=True))

    # ------------------------------------------------------------------
    # BACKTEST RUNNER
    # ------------------------------------------------------------------

    def run(self):
        """
        Iterate through M5 bars and simulate the full trading pipeline.
        Performance: H4 bias and H1 structure are cached and only recalculated
        when a new H4/H1 bar completes, reducing redundant computations.
        """
        from analysis.technical_indicators import get_technical_context
        from analysis.h4_bias import calculate_h4_bias
        from analysis.h1_structure import analyse_h1_structure
        from analysis.m5_entry import calculate_overnight_range, scan_all_setups
        from analysis.confluence_scorer import score_setup
        from execution.risk_manager import calculate_position_size

        if self.df_m5 is None or self.df_m5.empty:
            self.load_data()

        n_bars = len(self.df_m5)
        print("  Backtesting %d M5 bars from %s to %s..." % (
            n_bars, self.start_date.date(), self.end_date.date()))

        # ------------------------------------------------------------------
        # Pre-prepare H4 and H1 for fast O(log n) binary-search slicing.
        # Localize timestamps once here instead of on every bar.
        # ------------------------------------------------------------------
        def _prep_fast(df):
            d = df.copy()
            d["time"] = pd.to_datetime(d["time"])
            if d["time"].dt.tz is None:
                d["time"] = d["time"].dt.tz_localize("America/New_York",
                                                       ambiguous="NaT",
                                                       nonexistent="NaT")
            d = d.dropna(subset=["time"]).sort_values("time").reset_index(drop=True)
            return d

        h4_prep  = _prep_fast(self.df_h4)
        h1_prep  = _prep_fast(self.df_h1)
        h4_times = h4_prep["time"]
        h1_times = h1_prep["time"]

        def fast_slice_h4(bar_time, count=50):
            idx   = h4_times.searchsorted(bar_time, side="right")
            start = max(0, idx - count)
            return h4_prep.iloc[start:idx].reset_index(drop=True)

        def fast_slice_h1(bar_time, count=100):
            idx   = h1_times.searchsorted(bar_time, side="right")
            start = max(0, idx - count)
            return h1_prep.iloc[start:idx].reset_index(drop=True)

        # ------------------------------------------------------------------
        # Cache keys: last H4/H1 bar timestamp seen.
        # H4 bias and H1 structure only change when a new bar closes.
        # ------------------------------------------------------------------
        cached_h4_key   = None   # timestamp of last H4 bar in current slice
        cached_h4_bias  = None
        cached_h1_key   = None
        cached_h1_aln   = None

        current_date       = None
        consecutive_losses = 0
        pause_until        = None
        fs                 = self.funnel_stats  # short alias

        for i in range(50, n_bars):
            fs["bars_scanned"] += 1

            bar_time = self.df_m5.iloc[i]["time"]
            if hasattr(bar_time, "tzinfo") and bar_time.tzinfo is None:
                bar_time = EASTERN.localize(bar_time)

            # Progress indicator every 5 000 bars
            if i % 5000 == 0 and i > 0:
                pct = i * 100 // n_bars
                print("  ... %d%% (%d/%d bars, %d trades so far)" % (
                    pct, i, n_bars, len(self.trades)))

            # New day reset
            bar_date = bar_time.date()
            if current_date != bar_date:
                if current_date is not None:
                    self._end_of_day(current_date)
                current_date = bar_date
                self.daily_pnl = 0.0

            if not self._is_kill_zone(bar_time):
                continue

            # Flat close
            if bar_time.hour * 60 + bar_time.minute >= 16 * 60:
                continue

            fs["kill_zone"] += 1

            if pause_until and bar_time < pause_until:
                continue

            if not self._mffu_ok():
                fs["mffu_blocked"] += 1
                continue

            # ------------------------------------------------------------------
            # Data slices
            # ------------------------------------------------------------------
            m5_slice = self.df_m5.iloc[max(0, i - 200): i + 1].copy()
            h4_slice = fast_slice_h4(bar_time, 50)
            h1_slice = fast_slice_h1(bar_time, 100)

            if len(m5_slice) < 20 or len(h4_slice) < 10:
                continue

            try:
                tech = get_technical_context(h4_slice, m5_slice, None)

                # Cache H4 bias -- recalculate only when the H4 slice advances
                h4_key = h4_slice.iloc[-1]["time"] if not h4_slice.empty else None
                if h4_key != cached_h4_key:
                    cached_h4_bias = calculate_h4_bias(h4_slice, tech)
                    cached_h4_key  = h4_key
                h4_bias = cached_h4_bias

                if not h4_bias.get("tradeable"):
                    continue

                fs["h4_tradeable"] += 1

                # Cache H1 structure -- recalculate only when the H1 slice advances
                h1_key = h1_slice.iloc[-1]["time"] if not h1_slice.empty else None
                if h1_key != cached_h1_key:
                    cached_h1_aln = analyse_h1_structure(h1_slice, h4_bias, tech)
                    cached_h1_key = h1_key
                h1_aln = cached_h1_aln

                # Pass bar_time so overnight range and ORB use the correct
                # session date instead of datetime.now() (which is always today
                # and causes wrong results when replaying historical data).
                overnight = calculate_overnight_range(m5_slice, as_of_time=bar_time)
                setups    = scan_all_setups(m5_slice, h4_bias, overnight, tech,
                                            as_of_time=bar_time)

                fs["setups_found"] += len(setups)

                trade_taken_this_bar = False

                for setup in setups:
                    sweep = setup.get("sweep", {})
                    if sweep.get("detected"):
                        fs["sweeps_detected"] += 1
                    disp = setup.get("displacement", {})
                    if disp.get("detected"):
                        fs["displacement_confirmed"] += 1

                    mffu_status = self._get_mffu_status()
                    cf = score_setup(
                        h4_bias, h1_aln, setup,
                        self._get_session_info(bar_time), tech, mffu_status
                    )

                    if cf["total_score"] >= self.min_confluence:
                        fs["scored_90plus"] += 1

                    if not cf.get("proceed"):
                        continue
                    if cf["total_score"] < self.min_confluence:
                        continue

                    entry_fvg = setup.get("entry_fvg", {})
                    if not entry_fvg.get("found"):
                        continue

                    fs["entry_fvg_found"] += 1

                    bt_direction = "LONG" if sweep.get("type", "") == "SWEEP_LOW" else "SHORT"

                    risk = calculate_position_size(
                        self.balance,
                        entry_fvg["entry_price"],
                        entry_fvg["stop_loss"],
                        tech.get("atr_m5", 10),
                        cf["total_score"],
                        bt_direction,
                        self._get_session_info(bar_time),
                        mffu_status,
                    )

                    if risk["contracts"] < 1:
                        continue

                    trade = self._simulate_trade(
                        self.df_m5, i, setup, entry_fvg, risk, cf, bar_time, h4_bias, tech,
                        signal_source="SWEEP",
                    )

                    if trade:
                        fs["trades_taken"] += 1
                        self.trades.append(trade)
                        self.daily_pnl      += trade["pnl_dollars"]
                        self.eval_total_pnl += trade["pnl_dollars"]
                        self.balance        += trade["pnl_dollars"]

                        if trade["pnl_dollars"] < 0:
                            consecutive_losses += 1
                            if consecutive_losses >= 2:
                                pause_until = bar_time + timedelta(minutes=30)
                        else:
                            consecutive_losses = 0

                        trade_taken_this_bar = True
                        break  # one trade per scan cycle

                # EMA bounce fallback: runs when no sweep triggered this bar
                if not trade_taken_this_bar and not setups and self.include_ema_bounce:
                    from analysis.ema_bounce_scanner import scan_ema_bounce, EMA_BOUNCE_THRESHOLD
                    eb_setups = scan_ema_bounce(m5_slice, tech, h4_bias)
                    for eb in eb_setups:
                        if not eb.get("confluence_proceed"):
                            continue
                        eb_fvg  = eb["entry_fvg"]
                        eb_dir  = eb["direction"]
                        eb_score = eb.get("confluence_score", 60)

                        # AI proxy: same tight criteria used in backtest research
                        _bias_dir   = h4_bias.get("bias", "NEUTRAL")
                        _ema20      = tech.get("ema20_h4", 0)
                        _ema50      = tech.get("ema50_h4", 0)
                        _price      = tech.get("current_price", 0)
                        _rsi_bull   = tech.get("rsi_bullish", True)
                        _emb        = (
                            (_bias_dir == "BULLISH" and _ema50 > 0 and _price > _ema20 > _ema50) or
                            (_bias_dir == "BEARISH" and _ema50 > 0 and _price < _ema20 < _ema50)
                        )
                        _rsi_ok     = (
                            (eb_dir == "LONG"  and _rsi_bull) or
                            (eb_dir == "SHORT" and not _rsi_bull)
                        )
                        # AI proxy gate: ema_matches_bias AND rsi_aligned
                        if not (_emb and _rsi_ok):
                            continue

                        mffu_status_eb = self._get_mffu_status()
                        risk_eb = calculate_position_size(
                            self.balance,
                            eb_fvg["entry_price"],
                            eb_fvg["stop_loss"],
                            tech.get("atr_m5", 10),
                            eb_score,
                            eb_dir,
                            self._get_session_info(bar_time),
                            mffu_status_eb,
                        )
                        if risk_eb["contracts"] < 1:
                            continue

                        cf_eb = {
                            "total_score": eb_score,
                            "grade":       "A+",
                            "proceed":     True,
                        }
                        trade_eb = self._simulate_trade(
                            self.df_m5, i, eb, eb_fvg, risk_eb, cf_eb,
                            bar_time, h4_bias, tech,
                            signal_source="EMA_BOUNCE",
                        )
                        if trade_eb:
                            fs["trades_taken"] += 1
                            self.trades.append(trade_eb)
                            self.daily_pnl      += trade_eb["pnl_dollars"]
                            self.eval_total_pnl += trade_eb["pnl_dollars"]
                            self.balance        += trade_eb["pnl_dollars"]

                            if trade_eb["pnl_dollars"] < 0:
                                consecutive_losses += 1
                                if consecutive_losses >= 2:
                                    pause_until = bar_time + timedelta(minutes=30)
                            else:
                                consecutive_losses = 0
                            break

            except Exception as e:
                log.debug("Backtest scan error at %s: %s", bar_time, str(e))

        # Final EOD
        if current_date:
            self._end_of_day(current_date)

        print("  Backtest complete. %d trades simulated." % len(self.trades))
        return self.trades

    def _simulate_trade(self, df_m5, entry_bar_idx, setup, entry_fvg, risk, cf, bar_time, h4_bias, tech=None, signal_source="SWEEP"):
        """
        Simulate entry and exit on subsequent bars.
        Single TP at 1.5R -- full position closes at TP1, no partials.
        Returns trade dict or None.
        """
        from config import MNQ_POINT_VALUE, TP1_R, LATENCY_SLIPPAGE_POINTS, COMMISSION_PER_RT_MNQ

        # EMA bounce sets setup["direction"] directly; sweep derives it from sweep type
        direction  = setup.get("direction") or (
            "LONG" if setup["sweep"]["type"] == "SWEEP_LOW" else "SHORT"
        )
        entry_px   = entry_fvg["entry_price"] + (SPREAD_POINTS if direction == "LONG" else -SPREAD_POINTS)
        stop_loss  = entry_fvg["stop_loss"]
        risk_pts   = abs(entry_px - stop_loss)

        if risk_pts <= 0:
            return None

        contracts   = risk["contracts"]
        # TP/SL are bracket targets set at signal time — not adjusted for fill slippage
        tp1         = entry_px + risk_pts * TP1_R if direction == "LONG" else entry_px - risk_pts * TP1_R

        # Regime-aware latency slippage: fast bars (range > ATR) get proportionally more slip
        base_slip  = self.slippage_pts if self.slippage_pts is not None else LATENCY_SLIPPAGE_POINTS
        entry_bar  = df_m5.iloc[entry_bar_idx]
        bar_range  = float(entry_bar["high"]) - float(entry_bar["low"])
        atr_m5     = float((tech or {}).get("atr_m5", 10.0)) or 10.0
        slip_mult  = min(bar_range / atr_m5, 2.0)
        effective_slip = base_slip * slip_mult
        # Apply adverse to fill: LONG fills higher, SHORT fills lower
        entry_px  += effective_slip if direction == "LONG" else -effective_slip
        total_pnl   = 0.0
        exit_reason = "STOP_LOSS"
        exit_price  = stop_loss
        j           = entry_bar_idx  # fallback if scan window is empty (last bar)

        # Scan subsequent bars for exit: stop or TP1, whichever hits first
        for j in range(entry_bar_idx + 1, min(len(df_m5), entry_bar_idx + 60)):
            bar = df_m5.iloc[j]
            h   = float(bar["high"])
            l   = float(bar["low"])

            if direction == "LONG":
                if l <= stop_loss:
                    exit_reason = "STOP_LOSS"
                    exit_price  = stop_loss
                    break
                if h >= tp1:
                    exit_reason = "TP1"
                    exit_price  = tp1
                    break
            else:
                if h >= stop_loss:
                    exit_reason = "STOP_LOSS"
                    exit_price  = stop_loss
                    break
                if l <= tp1:
                    exit_reason = "TP1"
                    exit_price  = tp1
                    break
        else:
            # Flat close (no TP1/SL hit within scan window)
            last_close  = float(df_m5.iloc[min(j, len(df_m5) - 1)]["close"])
            exit_reason = "FLAT_CLOSE"
            exit_price  = last_close

        # Calculate gross P&L on full position
        if direction == "LONG":
            gross_pnl = (exit_price - entry_px - SPREAD_POINTS) * contracts * MNQ_POINT_VALUE
        else:
            gross_pnl = (entry_px - exit_price - SPREAD_POINTS) * contracts * MNQ_POINT_VALUE

        # Deduct round-turn commission per contract (TradeDay rates).
        commission = contracts * COMMISSION_PER_RT_MNQ
        total_pnl  = gross_pnl - commission

        pnl_r = total_pnl / (risk_pts * contracts * MNQ_POINT_VALUE) if (risk_pts * contracts) > 0 else 0

        _tech  = tech or {}
        _bias  = h4_bias.get("bias", "NEUTRAL")
        _ema20 = _tech.get("ema20_h4", 0.0)
        _ema50 = _tech.get("ema50_h4", 0.0)
        _price = _tech.get("current_price", 0.0)
        _ema_matches_bias = (
            (_bias == "BULLISH" and _ema50 > 0 and _price > _ema20 > _ema50) or
            (_bias == "BEARISH" and _ema50 > 0 and _price < _ema20 < _ema50)
        )

        return {
            "entry_time":      str(bar_time),
            "direction":       direction,
            "entry_price":     entry_px,
            "exit_price":      exit_price,
            "exit_reason":     exit_reason,
            "contracts":       contracts,
            "pnl_dollars":     round(total_pnl, 2),
            "pnl_r":           round(pnl_r, 2),
            "confluence":      cf["total_score"],
            "grade":           cf["grade"],
            "pattern":         setup.get("pattern", "UNKNOWN"),
            "entry_method":    setup.get("entry_method", "FVG"),
            "session":         self._get_session_info(bar_time).get("zone_name", "?"),
            "balance_after":   round(self.balance + total_pnl, 2),
            "rsi_aligned":     h4_bias.get("rsi_aligned",  False),
            "ema_aligned":     h4_bias.get("ema_aligned",  False),
            "h4_rsi":          _tech.get("rsi_h4", 50.0),
            "h4_bias_dir":     _bias,
            "ema_matches_bias": _ema_matches_bias,
            "signal_source":   signal_source,
            "slippage_pts":    round(effective_slip, 3),
        }

    # ------------------------------------------------------------------
    # HELPERS
    # ------------------------------------------------------------------

    def _is_kill_zone(self, bar_time):
        if bar_time.weekday() >= 5:
            return False
        m = bar_time.hour * 60 + bar_time.minute
        from config import AFTERNOON_SESSION_ENABLED
        afternoon_ok = AFTERNOON_SESSION_ENABLED and (13*60+30 <= m < 15*60+30)
        return (
            (3*60 <= m < 5*60) or
            (6*60+30 <= m < 9*60+30) or
            (9*60+30 <= m < 11*60+30) or
            afternoon_ok
        )

    def _get_session_info(self, bar_time):
        m = bar_time.hour * 60 + bar_time.minute
        if 9*60+30 <= m < 11*60+30:
            return {"zone_name": "NY_OPEN",  "threshold": 90, "size_multiplier": 1.0, "in_zone": True}
        if 3*60 <= m < 5*60:
            return {"zone_name": "LONDON",   "threshold": 90, "size_multiplier": 1.0, "in_zone": True}
        if 13*60+30 <= m < 15*60+30:
            return {"zone_name": "AFTERNOON","threshold": 93, "size_multiplier": 0.8, "in_zone": True}
        if 6*60+30 <= m < 9*60+30:
            return {"zone_name": "PRE_NY",   "threshold": 92, "size_multiplier": 1.0, "in_zone": True}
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
        if self.disable_mffu:
            return True
        loss = abs(min(self.daily_pnl, 0))
        if loss >= self.daily_loss_limit:
            return False
        if (self.balance - self.eod_dd_floor) < 200:
            return False
        if self.eval_total_pnl >= self.profit_target:
            return False
        return True

    def _slice_to_time(self, df, bar_time, count):
        """Fallback slice used outside the main run loop (e.g. tests)."""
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
        """Print a comprehensive backtest summary including signal funnel."""
        from monitoring.performance import compute_summary, compute_session_breakdown, compute_pattern_breakdown

        # ------------------------------------------------------------------
        # Signal funnel (always printed, even if no trades)
        # ------------------------------------------------------------------
        fs = self.funnel_stats
        print("")
        print("  SIGNAL FUNNEL:")
        print("    M5 bars scanned:        %6d" % fs["bars_scanned"])
        print("    In kill zone:           %6d  (%.1f%%)" % (
            fs["kill_zone"],
            fs["kill_zone"] * 100.0 / max(fs["bars_scanned"], 1)))
        print("    MFFU blocked:           %6d" % fs["mffu_blocked"])
        print("    H4 bias tradeable:      %6d  (%.1f%% of KZ)" % (
            fs["h4_tradeable"],
            fs["h4_tradeable"] * 100.0 / max(fs["kill_zone"], 1)))
        print("    Setups found:           %6d" % fs["setups_found"])
        print("    Sweeps detected:        %6d" % fs["sweeps_detected"])
        print("    Displacement confirmed: %6d" % fs["displacement_confirmed"])
        print("    Scored %d+:             %6d" % (self.min_confluence, fs["scored_90plus"]))
        print("    Entry FVG found:        %6d" % fs["entry_fvg_found"])
        print("    Trades taken:           %6d" % fs["trades_taken"])
        print("")

        if not self.trades:
            print("  No trades to report.")
            return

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

        # Entry method breakdown
        methods = {}
        for t in self.trades:
            m = t.get("entry_method", "FVG")
            methods.setdefault(m, []).append(t)
        if methods:
            from monitoring.performance import compute_summary as _cs
            print("  BY ENTRY METHOD:")
            for m, grp in sorted(methods.items()):
                s = _cs(grp)
                pf_str = "N/A" if s["profit_factor"] >= 9999 else "%.2f" % s["profit_factor"]
                print("    %-10s %3d trades  %.1f%% WR  PF %s  %+.2fR" % (
                    m, s["total_trades"], s["win_rate_pct"], pf_str, s["total_r"]))
            print("")

        meets_wr = summary["win_rate_pct"] >= 75
        meets_pf = summary["profit_factor"] >= 2.5
        pf_val    = summary["profit_factor"]
        pf_str    = "N/A (no losses)" if pf_val >= 9999 else "%.2f" % pf_val
        meets_pf  = pf_val >= 2.5 or pf_val >= 9999

        print("  TARGETS:")
        print("    Win Rate 75%%+:   %s (actual %.1f%%)" % (
            "PASS" if meets_wr else "FAIL", summary["win_rate_pct"]))
        print("    Profit Factor 2.5+: %s (actual %s)" % (
            "PASS" if meets_pf else "FAIL", pf_str))
        print("")

    def generate_split_report(self):
        """
        Split trades into AI-WOULD-GO vs AI-WOULD-VETO based on offline proxies:
          Proxy 1 (loose): rsi_aligned=True  -- RSI agrees with H4 BOS direction
          Proxy 2 (tight): rsi_aligned AND ema_matches_bias -- both indicators agree
        This measures System B (scanner + AI veto) vs System A (scanner-only).
        """
        if not self.trades:
            print("  No trades -- nothing to split.")
            return

        def _stats(group):
            if not group:
                return None
            n         = len(group)
            wins      = sum(1 for t in group if t.get("exit_reason") == "TP1")
            losses    = sum(1 for t in group if t.get("exit_reason") == "STOP_LOSS")
            flat_n    = sum(1 for t in group if t.get("exit_reason") == "FLAT_CLOSE")
            win_rate  = wins * 100.0 / n
            g_win     = sum(t["pnl_dollars"] for t in group if t["pnl_dollars"] > 0)
            g_loss    = abs(sum(t["pnl_dollars"] for t in group if t["pnl_dollars"] < 0))
            pf        = g_win / g_loss if g_loss > 0 else 9999.0
            avg_r     = sum(t.get("pnl_r", 0) for t in group) / n
            total_pnl = sum(t["pnl_dollars"] for t in group)

            # Max sequential equity drawdown
            peak = eq = max_dd = 0.0
            for t in group:
                eq   += t["pnl_dollars"]
                peak  = max(peak, eq)
                max_dd = max(max_dd, peak - eq)

            # Longest consecutive loss streak
            streak = max_streak = 0
            for t in group:
                if t["pnl_dollars"] < 0:
                    streak += 1
                    max_streak = max(max_streak, streak)
                else:
                    streak = 0

            return dict(n=n, wins=wins, losses=losses, flat_n=flat_n,
                        win_rate=win_rate, pf=pf, avg_r=avg_r,
                        total_pnl=total_pnl, max_dd=max_dd, max_streak=max_streak)

        all_t    = self.trades
        go_t     = [t for t in all_t if     t.get("rsi_aligned",     False)]
        veto_t   = [t for t in all_t if not t.get("rsi_aligned",     False)]
        tight_t  = [t for t in all_t if     t.get("rsi_aligned",     False)
                                         and t.get("ema_matches_bias", False)]
        tveto_t  = [t for t in all_t if not (t.get("rsi_aligned",     False)
                                          and t.get("ema_matches_bias", False))]

        sa  = _stats(all_t)
        sg  = _stats(go_t)
        sv  = _stats(veto_t)
        stg = _stats(tight_t)
        stv = _stats(tveto_t)

        n_all = sa["n"] if sa else 1

        def _row(label, s):
            if s is None:
                return "  %-30s  (no trades)" % label
            pct  = s["n"] * 100.0 / max(n_all, 1)
            pf_s = "N/A " if s["pf"] >= 9999 else "%.2f" % s["pf"]
            return ("  %-30s  %4d (%3.0f%%)  %5.1f%% WR  PF %-5s"
                    "  avgR %+.2f  maxDD $%5.0f  streak %d" % (
                        label, s["n"], pct, s["win_rate"], pf_s,
                        s["avg_r"], s["max_dd"], s["max_streak"]))

        W = 92
        print("")
        print("  " + "=" * W)
        print("  SYSTEM A vs SYSTEM B  --  Offline AI-Veto Split Analysis")
        print("  " + "=" * W)
        print("")
        print("  PROXY 1 (loose): rsi_aligned = RSI agrees with H4 BOS direction")
        print("  " + "-" * W)
        print(_row("ALL  [System A -- scanner only]", sa))
        print(_row("AI-WOULD-GO  (rsi_aligned=True)", sg))
        print(_row("AI-WOULD-VETO (rsi conflicts)",   sv))
        print("")
        print("  PROXY 2 (tight): rsi_aligned AND EMA ordering matches bias direction")
        print("  " + "-" * W)
        print(_row("ALL  [System A -- scanner only]",    sa))
        print(_row("TIGHT-GO  (rsi + ema both aligned)", stg))
        print(_row("TIGHT-VETO (either misaligned)",     stv))
        print("")
        print("  KEY FINDINGS:")
        if sg and sa:
            go_pct   = sg["n"] * 100.0 / max(n_all, 1)
            wr_delta = sg["win_rate"] - sa["win_rate"]
            print("    System B live freq : %d / %d trades (%.0f%% of scanner output)" % (
                sg["n"], n_all, go_pct))
            print("    System B WR        : %.1f%%  vs  System A %.1f%%  (delta %+.1f%%)" % (
                sg["win_rate"], sa["win_rate"], wr_delta))
        if sv:
            veto_wr = sv["win_rate"]
            if veto_wr >= 65:
                verdict = "AI removing winners -- EDGE LOSS"
            elif veto_wr >= 45:
                verdict = "AI removing coin-flips -- frequency loss, neutral edge"
            else:
                verdict = "AI correctly blocking losers -- edge GAIN"
            print("    Vetoed trades WR   : %.1f%%  -> %s" % (veto_wr, verdict))
        if stg and sa:
            tgo_pct = stg["n"] * 100.0 / max(n_all, 1)
            print("    Tight proxy freq   : %d / %d trades (%.0f%% of scanner output)" % (
                stg["n"], n_all, tgo_pct))
            print("    Tight proxy WR     : %.1f%%" % stg["win_rate"])
        print("")
