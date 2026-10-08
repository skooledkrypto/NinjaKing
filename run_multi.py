"""
run_multi.py -- MULTI-INSTRUMENT live runner for the validated sweep edge.

Generalizes run_mcl to trade every enabled instrument in instruments.py at once, from one
process, sharing account-level TradeDay compliance. Each instrument uses the SAME validated
logic (ATR sweep entry, wider-stop/3R exit, kill-zone + compliance + ground-truth gates,
per-instrument journaling) with its own contract spec (point_value, stop_scale, r_target).

Only cost-robust, OOS-validated instruments are in the registry (MCL, MYM; grains/rates/FX
and M2K were rejected). More instruments => more setups per day => the frequency goal, WITHOUT
betting on cost-artifact edges.

Safety rails (this trades real money on a $50k eval):
  * Per-instrument point_value is the sizing multiplier -- printed at startup as a $ risk
    self-check so a wrong value is obvious BEFORE a single order.
  * 1-contract validation cap per instrument.
  * Account-wide MAX_CONCURRENT_POSITIONS cap (aggregate risk bound).
  * Only trades instruments whose NT8 bridge is actually connected (skips the rest).
  * Ground-truth balance gate in live mode; TradeDay compliance shared across instruments.
  * The FIRST live fills on each instrument MEASURE real slippage -- watch them (the 2-tick
    cost assumption behind validation is unconfirmed until real fills accrue).

Usage:  python run_multi.py            # paper (internal sim) -- default, safe
        python run_multi.py sim        # NT8 SIM account
        python run_multi.py live       # LIVE eval

ASCII only, os.path, heavy comments (Connor is learning).
"""
import os
import sys
import time
import atexit
import logging
import traceback
import subprocess
import faulthandler
from datetime import datetime

import pytz

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJECT_ROOT)

import config
from data.nt8_reader import get_candles, is_bridge_connected
from data.session_filter import is_in_kill_zone, is_flat_close_time
from data.news_filter import is_news_blackout
from execution.signal_writer import write_signal
from execution.mffu_compliance import MFFUCompliance
from backtesting.strategy_research import precompute_indicators
from backtesting.run_multi_instrument import scan_sweep_atr, ROLL_BARS
from backtesting.backtest_engine import _resample_nt8
from monitoring.logger import init_db, log_trade_open, log_trade_close
from instruments import enabled_instruments, MAX_CONCURRENT_POSITIONS

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("run_multi")
EASTERN = pytz.timezone("America/New_York")

SCAN_SECS      = 10
SETUP_GAP_SECS = 300      # min seconds between entries per instrument
STATUS_SECS    = 60
STOP_FLAG      = os.path.join(PROJECT_ROOT, "shared", "STOP.flag")   # `python stop_bot.py` creates this

# When a position goes flat we prefer the REAL NT8 exit fill over the 10s polling
# proxy for an EXACT journaled P&L. The fill line may lag the state flip slightly,
# so wait up to this many scan cycles (x SCAN_SECS) for it before falling back.
FILL_WAIT_CYCLES = 3

# Minimum H4 bars before the H4-bias EMAs mean anything. Below this the bias reads
# NEUTRAL regardless of the actual trend and the scanner is structurally dead.
H4_MIN_BARS = 60

# FLIGHT RECORDER (added 2026-08-12). The bot died silently mid-day on 08-12 while
# holding an open MES trade, and left ZERO evidence: console output only existed in
# the (gone) terminal window, so there was no way to tell WHEN it died or WHY
# (crash? console closed? memory -- Windows flagged python.exe with RADAR_PRE_LEAK
# at 01:34 that morning). Everything printed now also lands in this per-day file,
# plus a START banner, a CLEAN-EXIT marker (its ABSENCE after a death = the process
# was killed externally, e.g. window closed / OOM kill), and faulthandler so even a
# native crash leaves a traceback.
CONSOLE_LOG_DIR = os.path.join(PROJECT_ROOT, "logs")
BOT_HEARTBEAT   = os.path.join(PROJECT_ROOT, "shared", "signals", "bot_heartbeat.txt")


class _Tee(object):
    """Mirror every console write into the flight-recorder file. Either side may
    die (console window closed / disk hiccup) without taking the other -- or the
    bot -- down with it."""
    def __init__(self, stream, fh):
        self._s = stream
        self._f = fh

    def write(self, data):
        try:
            self._s.write(data)
        except Exception:
            pass
        try:
            self._f.write(data)
            self._f.flush()   # flush per write: a hard kill must not eat the last lines
        except Exception:
            pass

    def flush(self):
        for t in (self._s, self._f):
            try:
                t.flush()
            except Exception:
                pass

    def fileno(self):
        return self._f.fileno()

    def isatty(self):
        return False


def _install_flight_recorder(mode):
    """Tee stdout/stderr (and the logging module) into logs/run_multi_console_<date>.log,
    arm faulthandler on it, and register the clean-exit marker."""
    os.makedirs(CONSOLE_LOG_DIR, exist_ok=True)
    now = datetime.now(pytz.utc).astimezone(EASTERN)
    path = os.path.join(CONSOLE_LOG_DIR, "run_multi_console_%s.log" % now.strftime("%Y-%m-%d"))
    fh = open(path, "a", encoding="utf-8", errors="replace")
    fh.write("\n===== run_multi START pid=%d mode=%s %s ET =====\n"
             % (os.getpid(), mode, now.strftime("%Y-%m-%d %H:%M:%S")))
    fh.flush()
    sys.stdout = _Tee(sys.stdout, fh)
    sys.stderr = _Tee(sys.stderr, fh)
    # logging handlers grabbed the ORIGINAL stderr at import time -- add a handler on
    # the file too so log.error/INFO lines are recorded alongside the prints.
    h = logging.StreamHandler(fh)
    h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"))
    logging.getLogger().addHandler(h)
    faulthandler.enable(file=fh)   # native crash (segfault/abort) -> traceback in the file

    def _exit_marker():
        try:
            fh.write("===== run_multi CLEAN EXIT pid=%d %s ET =====\n"
                     % (os.getpid(), datetime.now(pytz.utc).astimezone(EASTERN)
                        .strftime("%Y-%m-%d %H:%M:%S")))
            fh.flush()
        except Exception:
            pass
    atexit.register(_exit_marker)
    _tag("flight recorder ON -> %s" % path)


def _beat(n_open, mode):
    """Touch the bot-side heartbeat every scan cycle. Its mtime is the bot's
    time-of-death marker (NT8's strategy_heartbeat_* files only prove NT8 is up)."""
    try:
        with open(BOT_HEARTBEAT, "w") as f:
            f.write("%s pid=%d mode=%s open=%d\n"
                    % (datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S"),
                       os.getpid(), mode, n_open))
    except OSError:
        pass


def _tag(msg):
    ts = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%H:%M:%S")
    print("[%s ET] %s" % (ts, msg), flush=True)


def _ground_truth_ok():
    try:
        path = os.path.join(config.BASE_DIR, "shared", "account", "account_balance.txt")
        if not os.path.exists(path):
            return False, "no account_balance.txt (NinjaKingMonitor not running)"
        age = time.time() - os.path.getmtime(path)
        if age > config.GROUND_TRUTH_MAX_AGE_SECS:
            return False, "account_balance.txt stale (%.0fs)" % age
        return True, "ok"
    except Exception as e:
        return False, str(e)


def _read_state(inst):
    """Read shared/account/state_<INST>.txt -> dict, or None."""
    path = os.path.join(config.BASE_DIR, "shared", "account", "state_%s.txt" % inst)
    if not os.path.exists(path):
        return None
    try:
        st = {}
        with open(path, "r", encoding="utf-8-sig") as f:
            for line in f:
                if "=" in line:
                    k, _, v = line.partition("=")
                    st[k.strip()] = v.strip()
        return st
    except Exception:
        return None


def _read_exit_fill(trade_id):
    """Find the REAL NT8 exit fill for this trade so the journal uses the exact
    executed price (not the 10s polling proxy). NT8's NinjaKingStrategy appends one
    line per fill to shared/fills/fills_YYYYMMDD.log:
        signal_id|order_type|actual_fill|contracts|fill_time
    matched here by signal_id (== our trade_id). order_type is STOP / TP1 / TP2 /
    FLATTEN. Returns (exit_px, order_type) from the LAST matching line, or None if
    no fill has been written yet. Scans the two newest fills_*.log files so a
    midnight roll (or PT/ET date-naming skew) can't hide today's fill."""
    fills_dir = os.path.join(config.BASE_DIR, "shared", "fills")
    try:
        logs = [os.path.join(fills_dir, f) for f in os.listdir(fills_dir)
                if f.startswith("fills_") and f.endswith(".log")]
    except OSError:
        return None
    logs.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    for path in logs[:2]:
        found = None
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.strip().split("|")
                    if len(parts) >= 3 and parts[0].strip() == trade_id:
                        try:
                            found = (float(parts[2].strip()), parts[1].strip().upper())
                        except ValueError:
                            pass   # keep scanning; take the last clean match
        except OSError:
            continue
        if found:
            return found
    return None


class InstrumentRunner:
    """Holds per-instrument live state and runs the validated cycle for that instrument."""

    def __init__(self, spec):
        self.spec = spec
        self.name = spec["name"]
        self.pv = spec["point_value"]
        self.stop_scale = spec["stop_scale"]
        self.r_target = spec["r_target"]
        self.max_contracts = spec["max_contracts"]
        self.commission_rt = spec.get("commission_rt", 1.40)   # TradeDay round-turn $/contract (net-P&L)
        self.last_entry_ts = 0.0
        self.last_ai_obs = 0.0        # last AI position-observation timestamp (advisory)
        self.flat_wait = 0            # cycles waited for the real exit fill before proxy fallback
        self.open_trade = None
        self.last_df_why = None       # last printed build_df block reason (print on CHANGE only)

    # --- data ---
    def build_df(self):
        if not is_bridge_connected(instrument=self.name):
            return None, "bridge not connected"
        df_raw = get_candles("M5", 3000, instrument=self.name)
        df_h1  = get_candles("H1", 100,  instrument=self.name)
        df_h4  = get_candles("H4", 200,  instrument=self.name)
        if df_raw is None or df_raw.empty:
            return None, "no M5 data"
        # H4 bias needs EMA20/50 on H4 -- with a freshly reloaded NT8 chart that only
        # loads a few days, the H4 file has ~28 bars, the EMA ordering is warmup noise,
        # and the bias sits NEUTRAL forever => scan_sweep_atr can NEVER fire. That was
        # the 2026-07-31 zero-trade night. Refuse to scan on starved H4 history and say
        # so out loud (cycle() prints reason changes) instead of silently doing nothing.
        if df_h4 is None or len(df_h4) < H4_MIN_BARS:
            return None, ("H4 history too short (%d bars < %d) -- bias stuck NEUTRAL, no "
                          "trades possible. Fix: NT8 chart Data Series 'Days to load' >= 30"
                          % (0 if df_h4 is None else len(df_h4), H4_MIN_BARS))
        df_m5 = _resample_nt8(df_raw, "5min")     # 1-min feed -> true M5 (idempotent if already M5)
        if df_m5 is None or df_m5.empty:
            return None, "feed resampled empty"
        df = precompute_indicators(df_m5, df_h1, df_h4, verbose=False)
        df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
        df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).min()
        return df, "ok"

    # --- exit reconciliation (journal close when NT8 flattens) ---
    def reconcile(self):
        if not self.open_trade:
            return
        st = _read_state(self.name)
        if st is None:
            return
        direction = st.get("direction", "FLAT").upper()
        try:
            contracts = int(st.get("contracts", "0") or "0")
        except ValueError:
            contracts = 0
        if direction != "FLAT" and contracts > 0:
            try:
                self.open_trade["last_price"] = float(st.get("current_price", self.open_trade["last_price"]))
            except (ValueError, TypeError):
                pass
            self.flat_wait = 0
            return

        # --- flattened -> journal close with EXACT numbers ---------------------
        # Ground truth: entry is already the real NT8 fill; take the exit from the
        # real NT8 fill too (fills_*.log by signal_id), then subtract the round-turn
        # commission so the journaled dollar P&L is NET and matches the real account.
        # The fill line can lag the state flip by a moment -- wait a few cycles for
        # it before falling back to the 10s polling proxy (and flag if we do).
        ot   = self.open_trade
        fill = _read_exit_fill(ot["trade_id"])
        if fill is None and self.flat_wait < FILL_WAIT_CYCLES:
            self.flat_wait += 1
            return   # retry next cycle -- keep open_trade so we don't journal a guess

        entry, stop, d = ot["entry"], ot["stop"], ot["direction"]
        risk = abs(entry - stop)
        if fill is not None:
            exit_px, fill_type = fill
            reason = {"STOP": "STOP",
                      "TP1": "TP_%gR" % self.r_target,
                      "TP2": "TP_%gR" % self.r_target,
                      "FLATTEN": "FLAT_CLOSE_OR_MANUAL"}.get(fill_type, "FLAT_CLOSE_OR_MANUAL")
            src = "real-fill"
        else:
            # No fill line after the wait window -- fall back to the polling proxy
            # and infer the reason from the P&L. Flag it: this exit is approximate.
            exit_px = ot.get("last_price", entry)
            _r = ((exit_px - entry) if d == "LONG" else (entry - exit_px)) / risk if risk > 0 else 0.0
            reason = ("TP_%gR" % self.r_target) if _r >= (self.r_target - 0.25) \
                     else ("STOP" if _r <= -0.75 else "FLAT_CLOSE_OR_MANUAL")
            src = "PROXY(no NT8 fill line)"
            log.warning("%s no NT8 fill line for %s after %d cycles -- journaling proxy exit %.4f",
                        self.name, ot["trade_id"], self.flat_wait, exit_px)

        pnl_pts    = (exit_px - entry) if d == "LONG" else (entry - exit_px)   # gross price move
        pnl_r      = (pnl_pts / risk) if risk > 0 else 0.0                     # gross R (a price metric)
        commission = self.commission_rt * ot["contracts"]
        pnl_usd    = pnl_pts * self.pv * ot["contracts"] - commission          # NET dollars (matches account)
        ts = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S")
        try:
            log_trade_close(config.DB_PATH, ot["trade_id"], exit_px, ts, reason, pnl_pts, pnl_usd, pnl_r)
            _tag("%s JOURNAL CLOSE: %s exit=%.4f %.2fR net$%.2f (gross$%.2f - fee$%.2f) [%s] (%s)"
                 % (self.name, ot["trade_id"], exit_px, pnl_r, pnl_usd,
                    pnl_pts * self.pv * ot["contracts"], commission, reason, src))
        except Exception as e:
            log.error("%s journal close failed: %s", self.name, str(e))

        # Permanent human-readable CSV journal (logs/trade_journal.csv) -- one row per
        # completed live trade for the CURRENT bot (MCL/MYM/MGC), not just old MNQ. The
        # DB is ground truth; this is the at-a-glance record `python monitoring/trade_journal.py`
        # renders. Fully guarded so a journal hiccup can never disturb the trade loop.
        try:
            from monitoring.trade_journal import log_trade as _csv_log
            result_tag = "WIN" if pnl_usd > 0 else ("LOSS" if pnl_usd < 0 else "BREAKEVEN")
            _csv_log({
                "date": ot.get("entry_date", ts[:10]),
                "time": ot.get("entry_time", ts[11:16]),
                "instrument": self.name, "direction": d,
                "contracts": ot["contracts"],
                "entry_price": "%.4f" % entry, "exit_price": "%.4f" % exit_px,
                "stop_loss": "%.4f" % stop, "tp1": "%.4f" % ot.get("tp", 0.0),
                "pnl_dollars": "%.2f" % pnl_usd, "pnl_r": "%.2f" % pnl_r,
                "result": result_tag, "session": ot.get("session", ""),
                "pattern_type": "SWEEP_ATR", "vwap_distance": ot.get("vwap_dist", ""),
                "h4_bias": ot.get("h4_bias", ""), "exit_reason": reason,
                "ai_reasoning": ot.get("why", ""), "notes": src,
            })
        except Exception as e:
            log.error("%s CSV journal append failed: %s", self.name, str(e))

        self.open_trade = None
        self.flat_wait = 0

    # --- entry cycle ---
    def cycle(self, compliance, mode, n_open):
        if self.open_trade:
            return
        if is_flat_close_time():
            return
        if not is_in_kill_zone().get("in_zone"):
            return
        # News blackout: skip new entries within +/-2 min of CPI/NFP/FOMC-class prints.
        # is_news_blackout() returns a (blackout, event, mins) TUPLE -- unpack it; testing
        # the tuple itself is always truthy and silently blocks every entry (2026-07-19 bug:
        # zero trades all night with 7 healthy feeds).
        news_block, news_event, _news_mins = is_news_blackout()
        if news_block:
            _tag("%s NEWS BLACKOUT: %s -- entry skipped" % (self.name, news_event))
            return
        if time.time() - self.last_entry_ts < SETUP_GAP_SECS:
            return
        if n_open >= MAX_CONCURRENT_POSITIONS:
            return
        can_trade, msg, _ = compliance.check_all()
        if not can_trade:
            _tag("%s COMPLIANCE BLOCK: %s" % (self.name, msg))
            return
        if mode == "live":
            gt_ok, gt_msg = _ground_truth_ok()
            if config.REQUIRE_GROUND_TRUTH_BALANCE and not gt_ok:
                _tag("%s GROUND-TRUTH GATE: %s -- blocked" % (self.name, gt_msg))
                return

        df, why = self.build_df()
        if df is None:
            # A dead/starved feed used to fail SILENTLY here -- an entire night of zero
            # trades with no console evidence (2026-07-31). Announce the reason once
            # per change, not per 10s cycle.
            if why != self.last_df_why:
                _tag("%s DATA BLOCK: %s" % (self.name, why))
                self.last_df_why = why
            return
        if self.last_df_why is not None:
            _tag("%s DATA OK again (was: %s)" % (self.name, self.last_df_why))
            self.last_df_why = None
        i = len(df) - 1
        atr = float(df["atr14"].iloc[i])
        if atr <= 0:
            return
        sig = scan_sweep_atr(df, i)
        if not sig:
            return

        d = sig["direction"]
        entry = float(sig["entry_px"])
        base_risk = abs(entry - float(sig["stop_px"]))
        if base_risk <= 0:
            return
        risk = base_risk * self.stop_scale          # validated wider stop
        stop = entry - risk if d == "LONG" else entry + risk
        tp1 = entry + self.r_target * risk if d == "LONG" else entry - self.r_target * risk

        bal = config.ACCOUNT_BALANCE
        risk_usd = risk * self.pv                    # $ risk for ONE contract of this setup
        raw = int((bal * config.RISK_PCT) // risk_usd)
        # 1-contract allowance: if the budget can't afford one contract but the trade
        # is still small (<= MAX_SINGLE_TRADE_RISK_PCT of account), take 1 instead of
        # skipping -- otherwise big-tick instruments (SIL, wide MGC) never trade.
        if raw < 1 and risk_usd <= bal * config.MAX_SINGLE_TRADE_RISK_PCT:
            raw = 1
        contracts = max(0, min(self.max_contracts, raw))
        if contracts < 1:
            _tag("%s size=0 (risk $%.0f/contract exceeds %.2f%% ceiling)"
                 % (self.name, risk_usd, 100.0 * config.MAX_SINGLE_TRADE_RISK_PCT))
            return

        _tag("%s SWEEP %s | entry=%.4f stop=%.4f (risk %.4f=$%.0f) tp=%.4f %gR | %dx | %s"
             % (self.name, d, entry, stop, risk, risk * self.pv, tp1, self.r_target, contracts, mode))

        # Setup context (session / vwap side / regime) -- computed BEFORE the order so
        # the shadow lessons gate can see it, then reused by the journal open below.
        kz = is_in_kill_zone()
        session = kz.get("zone_name", "?")
        vwap_dist = float(df["dist_vwap_pts"].iloc[i]) if "dist_vwap_pts" in df.columns else None
        h4 = "H4_BULL" if d == "LONG" else "H4_BEAR"
        vwside = ("above_vwap" if (vwap_dist or 0) > 0 else "below_vwap")

        # SHADOW LESSONS GATE (advisory -- ai/lessons_gate.py). If reflection has
        # flagged this exact setup signature as a repeating loser, say so LOUDLY and
        # log the would-skip -- but still take the trade. The gate earns the right to
        # block only by first proving itself on this shadow record + a backtest.
        try:
            from ai.lessons_gate import shadow_check
            lesson = shadow_check(self.name, d, session, vwside, h4)
            if lesson:
                _tag("%s LESSON-MATCH (shadow): %s has lost %d/%d (%.2fR) before [%s] "
                     "-- trade STILL TAKEN; logged to shadow_gate.log"
                     % (self.name, lesson.get("signature"), lesson.get("losses", 0),
                        lesson.get("n", 0), lesson.get("total_r", 0.0),
                        lesson.get("confidence", "?")))
        except Exception as e:
            log.error("%s lessons gate failed (advisory only, trade unaffected): %s",
                      self.name, str(e))

        # ML TIERED SIZING (2026-07-31, OOS-validated -- see config.ML_TIER_MODE).
        # Scores the setup with the per-instrument model; in "shadow" it only logs the
        # would-be decision (live feature-parity check before any real boost), in
        # "live" it boosts contracts within the max_contracts cap. Fail-safe: any
        # error -> base size, trigger untouched.
        ml_p = None
        try:
            if config.ML_TIER_MODE in ("shadow", "live"):
                from ai.ml_gate import score_setup
                ml_p = score_setup(self.name, df.iloc[i], sig, atr)
                if ml_p is not None and ml_p >= config.ML_TIER_THRESHOLD:
                    boosted = min(self.max_contracts, contracts * int(config.ML_TIER_BOOST))
                    if config.ML_TIER_MODE == "live" and boosted > contracts:
                        _tag("%s ML-TIER BOOST: p=%.2f >= %.2f -> %dx (was %dx)"
                             % (self.name, ml_p, config.ML_TIER_THRESHOLD, boosted, contracts))
                        contracts = boosted
                    else:
                        _tag("%s ML-TIER (%s): p=%.2f >= %.2f -- would size %dx->%dx (cap %d)"
                             % (self.name, config.ML_TIER_MODE, ml_p, config.ML_TIER_THRESHOLD,
                                contracts, boosted, self.max_contracts))
        except Exception as e:
            log.error("%s ml tier failed (base size used): %s", self.name, str(e))

        paper = (mode == "paper")
        result = write_signal(direction=d, contracts=contracts, entry_price=entry, stop_loss=stop,
                              tp1=tp1, tp2=tp1, tp3=tp1, paper_trading=paper, instrument=self.name,
                              atr_m5=atr)
        status = result.get("status")
        if status in ("FILLED", "PAPER"):
            fill_px = float(result.get("fill_price", entry))
            _tag("%s ENTRY %s: %s %dx @ %.4f" % (self.name, status, d, contracts, fill_px))
            trade_id = result.get("signal_id") or ("%s_%d" % (self.name, int(time.time())))
            ts = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S")
            # Setup context (kz/session/vwap/h4/vwside) already computed pre-order above.
            # ml_p rides along in the rationale so reflection can later score the tier.
            why = ("SWEEP %s in %s: %s bias, %s (vwap_dist=%s), ATR=%.4f, 2x-stop/3R risk=%.4f($%.0f)"
                   % (d, session, h4, vwside,
                      ("%.4f" % vwap_dist if vwap_dist is not None else "?"), atr, risk, risk * self.pv))
            if ml_p is not None:
                why += ", ml_p=%.2f" % ml_p
            try:
                log_trade_open(config.DB_PATH, {
                    "trade_id": trade_id, "signal_id": result.get("signal_id"),
                    "instrument": self.name, "direction": d, "quantity": contracts,
                    "entry_price": fill_px, "entry_time": ts, "stop_loss": stop,
                    "tp1": tp1, "tp2": tp1, "tp3": tp1,
                    "session": session, "pattern_type": "SWEEP_ATR",
                    "vwap_distance": vwap_dist,
                    "market_regime": h4,
                    "signal_source": "SWEEP_ATR_%s" % self.name,
                    "paper_trade": 1 if mode == "paper" else 0, "prop_firm": "TradeDay",
                    "ai_reasoning": why,
                })
            except Exception as e:
                log.error("%s journal open failed: %s", self.name, str(e))
            self.last_entry_ts = time.time()
            if not paper:
                self.open_trade = {"trade_id": trade_id, "direction": d, "entry": fill_px,
                                   "stop": stop, "tp": tp1, "contracts": contracts,
                                   "last_price": fill_px, "atr": atr,
                                   "opened_at": time.time(),
                                   "session": session, "why": why,
                                   "vwap_dist": vwap_dist, "h4_bias": h4,
                                   "entry_date": ts[:10], "entry_time": ts[11:16]}
        else:
            _tag("%s NOT FILLED (%s): %s" % (self.name, status, result.get("error", "")))

    def _live_price(self, st):
        """Best current price: the live state feed, else the trade's last-seen px."""
        try:
            return float(st.get("current_price"))
        except (TypeError, ValueError):
            return self.open_trade["last_price"] if self.open_trade else None

    def status(self):
        """One readable status LINE per instrument (its own row in the status block),
        stating plainly whether it has an open trade or not, plus live P&L. FLAT shows
        just the price + bridge health; an OPEN position shows direction/size/entry,
        current price, net unrealized $/R, the stop + target, and minutes held -- so the
        line answers 'does MCL/MYM/MGC have a trade on, and where does it stand?' at a
        glance. Bridge 'DOWN' is called out so a dead data feed is obvious."""
        st = _read_state(self.name) or {}
        br = "up" if is_bridge_connected(instrument=self.name) else "DOWN"
        cur = self._live_price(st)

        if not self.open_trade:
            pxs = ("%.2f" % cur) if cur is not None else "?"
            return "  %-4s FLAT  no open trade            px %-10s bridge %s" % (self.name, pxs, br)

        ot = self.open_trade
        d = ot["direction"]
        entry, stop, tp, contracts = ot["entry"], ot["stop"], ot["tp"], ot["contracts"]
        c = cur if cur is not None else entry
        risk = abs(entry - stop)
        pnl_pts = (c - entry) if d == "LONG" else (entry - c)
        pnl_usd = pnl_pts * self.pv * contracts - self.commission_rt * contracts   # net (matches journal)
        r = (pnl_pts / risk) if risk > 0 else 0.0
        held_m = int((time.time() - ot.get("opened_at", time.time())) / 60.0)
        return ("  %-4s OPEN  %-5s %dx @%.2f  now %.2f  uPnL $%+.0f (%+.2fR)  stop %.2f  tp %.2f  held %dm  bridge %s"
                % (self.name, d, contracts, entry, c, pnl_usd, r, stop, tp, held_m, br))

    def status_detail(self):
        """Two-line, per-instrument detail for an OPEN position (None if flat). The
        compact status() line is the at-a-glance summary; this answers 'exactly where
        does THIS trade stand': net uPnL $ and R, points+R of cushion left to the stop,
        points and % of the way to the target, minutes held, and ATR context."""
        if not self.open_trade:
            return None
        st = _read_state(self.name) or {}
        c = self._live_price(st)
        ot = self.open_trade
        d = ot["direction"]
        entry, stop, tp, contracts = ot["entry"], ot["stop"], ot["tp"], ot["contracts"]
        if c is None:
            c = entry
        risk = abs(entry - stop)
        pnl_pts = (c - entry) if d == "LONG" else (entry - c)
        net = pnl_pts * self.pv * contracts - self.commission_rt * contracts
        r = (pnl_pts / risk) if risk > 0 else 0.0
        to_stop = (c - stop) if d == "LONG" else (stop - c)     # +ve = cushion before stop
        to_tp = (tp - c) if d == "LONG" else (c - tp)           # +ve = points still to target
        r_to_stop = (to_stop / risk) if risk > 0 else 0.0
        pct_to_tp = (r / self.r_target * 100.0) if self.r_target else 0.0
        held_m = int((time.time() - ot.get("opened_at", time.time())) / 60.0)
        return [
            "  %-4s %-5s %dx  entry %.2f  now %.2f   net uPnL $%+.2f  %+.2fR   held %dm"
            % (self.name, d, contracts, entry, c, net, r, held_m),
            "       stop %.2f (cushion %.2fpt / %.2fR)  target %.2f (gap %.2fpt / %.0f%% there)  ATR %.2f"
            % (stop, to_stop, r_to_stop, tp, to_tp, pct_to_tp, ot.get("atr", 0.0)),
        ]

    def ai_monitor(self):
        """Advisory AI OBSERVER on an open position. Prints a one-line risk read;
        NEVER trades (NT8 owns the exit -- see ai/position_monitor.py). Throttled to
        AI_MONITOR_INTERVAL_SECS per position and fully fail-safe: any error here is
        logged and swallowed so the trade loop is never disturbed."""
        if not self.open_trade or not config.AI_MONITOR_ENABLED:
            return
        if time.time() - self.last_ai_obs < config.AI_MONITOR_INTERVAL_SECS:
            return
        self.last_ai_obs = time.time()   # stamp BEFORE the call so a hang can't spam

        st = _read_state(self.name) or {}
        cur = self._live_price(st)
        ot = self.open_trade
        d = ot["direction"]
        c = cur if cur is not None else ot["entry"]
        risk = abs(ot["entry"] - ot["stop"])
        pnl_pts = (c - ot["entry"]) if d == "LONG" else (ot["entry"] - c)
        pos = {
            "instrument": self.name, "direction": d,
            "entry": ot["entry"], "stop": ot["stop"], "tp": ot["tp"],
            "current": c,
            "pnl_usd": pnl_pts * self.pv * ot["contracts"],
            "pnl_r": (pnl_pts / risk) if risk > 0 else 0.0,
            "atr": ot.get("atr", 0.0),
        }
        try:
            from ai.position_monitor import observe
            note = observe(pos)
        except Exception as e:
            log.error("%s ai_monitor failed: %s", self.name, str(e))
            return
        if note:
            _tag("%s AI-WATCH: %s" % (self.name, note))


def _spawn_reflection():
    """Fire reflection as detached subprocesses (offline learning): one PORTFOLIO (ALL)
    reflection across every instrument + one per enabled instrument. Fire-and-forget so
    it can never block or crash the trade loop.

    Output is captured to shared/reports/reflections/reflect_run_<date>.log (was
    /dev/null) so there is a durable record that reflection actually RAN and what it
    printed -- 'make sure the reflection is logged'. The dated .md reports + LESSONS
    ledger are still written by mcl_reflect.py itself."""
    scopes = ["ALL"] + [spec["name"] for spec in enabled_instruments()]
    day = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")
    logdir = os.path.join(PROJECT_ROOT, "shared", "reports", "reflections")
    os.makedirs(logdir, exist_ok=True)
    logpath = os.path.join(logdir, "reflect_run_%s.log" % day)
    lf = None
    try:
        lf = open(logpath, "a", encoding="utf-8")
        for scope in scopes:
            try:
                cmd = [sys.executable, os.path.join(PROJECT_ROOT, "mcl_reflect.py"), scope]
                if scope == "ALL":
                    # One Claude narrative per day, on the portfolio scope only (it sees
                    # everything; per-instrument scopes stay cheap and deterministic).
                    cmd.append("--llm")
                subprocess.Popen(cmd, cwd=PROJECT_ROOT, stdout=lf, stderr=subprocess.STDOUT)
            except Exception as e:
                log.error("reflection spawn (%s) failed: %s", scope, str(e))
    except Exception as e:
        log.error("reflection log open failed: %s", str(e))
    finally:
        if lf is not None:
            lf.close()   # children keep their own dup of the handle
    _tag("POST-SESSION REFLECTION spawned (ALL + per-instrument) -> %s (+ reflect_<inst>_%s.md)"
         % (logpath, day))


def _reconcile_orphan_trades(runners):
    """STARTUP INTEGRITY PASS (added 2026-07-30). If the bot dies with a trade on
    (window closed, reboot, sleep), the DB row stays OPEN forever: reflection never
    sees the trade (it only reads CLOSED rows) and the journal drifts from the real
    account -- exactly how the 07-30 MCL manual flatten went missing. On every start:
      * DB says OPEN but NT8 state says the position is still ON  -> RE-ADOPT it into
        the runner so the normal reconcile loop journals its close with real fills.
      * DB says OPEN but NT8 state says FLAT -> journal-close it now: real exit fill
        from fills_*.log when available, else the last state price as an explicit
        PROXY (flagged in the CSV notes so it's never mistaken for a real fill)."""
    import sqlite3
    from instruments import INSTRUMENTS
    try:
        conn = sqlite3.connect(config.DB_PATH)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM trades WHERE status='OPEN' AND COALESCE(paper_trade,0)=0"
        ).fetchall()
        conn.close()
    except Exception as e:
        log.error("startup orphan scan failed: %s", str(e))
        return
    by_name = dict((r.name, r) for r in runners)
    for row in rows:
        inst = (row["instrument"] or "").upper()
        r = by_name.get(inst)
        st = _read_state(inst) or {}
        direction = (st.get("direction") or "FLAT").upper()
        try:
            live_contracts = int(st.get("contracts") or 0)
        except ValueError:
            live_contracts = 0

        if r is not None and direction != "FLAT" and live_contracts > 0:
            # Position is still on in NT8 -- re-adopt so reconcile() owns the close.
            # held-time restarts from now (cosmetic only; entry data stays exact).
            r.open_trade = {
                "trade_id": row["trade_id"], "direction": (row["direction"] or "").upper(),
                "entry": float(row["entry_price"] or 0.0), "stop": float(row["stop_loss"] or 0.0),
                "tp": float(row["tp1"] or 0.0), "contracts": int(row["quantity"] or 1),
                "last_price": float(st.get("current_price") or row["entry_price"] or 0.0),
                "atr": 0.0, "opened_at": time.time(),
                "session": row["session"] or "?", "why": row["ai_reasoning"] or "",
                "vwap_dist": row["vwap_distance"], "h4_bias": row["market_regime"] or "",
                "entry_date": (row["entry_time"] or "")[:10],
                "entry_time": (row["entry_time"] or "")[11:16],
            }
            _tag("%s RE-ADOPTED open trade %s from DB (NT8 still %s %dx) -- exits will be journaled"
                 % (inst, row["trade_id"], direction, live_contracts))
            continue

        # NT8 is flat -> close the orphan in the journal right now.
        spec = INSTRUMENTS.get(inst, {})
        pv   = r.pv if r else float(spec.get("point_value") or 0.0)
        comm = r.commission_rt if r else float(spec.get("commission_rt") or 1.40)
        d = (row["direction"] or "").upper()
        entry = float(row["entry_price"] or 0.0)
        stop  = float(row["stop_loss"] or 0.0)
        contracts = int(row["quantity"] or 1)
        risk = abs(entry - stop)
        fill = _read_exit_fill(row["trade_id"])
        if fill is not None:
            exit_px, fill_type = fill
            reason = {"STOP": "STOP", "FLATTEN": "FLAT_CLOSE_OR_MANUAL"}.get(
                fill_type, "TP_HIT" if fill_type.startswith("TP") else "FLAT_CLOSE_OR_MANUAL")
            src = "startup-reconcile real-fill"
        else:
            try:
                exit_px = float(st.get("current_price"))
            except (TypeError, ValueError):
                exit_px = entry
            reason = "FLAT_CLOSE_OR_MANUAL"
            src = "startup-reconcile PROXY(no fill line -- exit approximate, check NT8 log)"
        pnl_pts = (exit_px - entry) if d == "LONG" else (entry - exit_px)
        pnl_r   = (pnl_pts / risk) if risk > 0 else 0.0
        pnl_usd = pnl_pts * pv * contracts - comm * contracts
        ts = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S")
        try:
            log_trade_close(config.DB_PATH, row["trade_id"], exit_px, ts, reason,
                            pnl_pts, pnl_usd, pnl_r)
            _tag("%s ORPHAN CLOSED: %s exit=%.4f %.2fR net$%.2f [%s] (%s)"
                 % (inst, row["trade_id"], exit_px, pnl_r, pnl_usd, reason, src))
        except Exception as e:
            log.error("%s orphan close failed: %s", inst, str(e))
            continue
        try:
            from monitoring.trade_journal import log_trade as _csv_log
            _csv_log({
                "date": (row["entry_time"] or ts)[:10], "time": (row["entry_time"] or "")[11:16],
                "instrument": inst, "direction": d, "contracts": contracts,
                "entry_price": "%.4f" % entry, "exit_price": "%.4f" % exit_px,
                "stop_loss": "%.4f" % stop, "tp1": "%.4f" % float(row["tp1"] or 0.0),
                "pnl_dollars": "%.2f" % pnl_usd, "pnl_r": "%.2f" % pnl_r,
                "result": "WIN" if pnl_usd > 0 else ("LOSS" if pnl_usd < 0 else "BREAKEVEN"),
                "session": row["session"] or "", "pattern_type": row["pattern_type"] or "SWEEP_ATR",
                "vwap_distance": row["vwap_distance"] or "", "h4_bias": row["market_regime"] or "",
                "exit_reason": reason, "ai_reasoning": row["ai_reasoning"] or "", "notes": src,
            })
        except Exception as e:
            log.error("%s orphan CSV append failed: %s", inst, str(e))


def _reflection_catchup():
    """If the newest CLOSED trade's exit date has never been followed by a reflection
    run (hard kill, or a trade still open at stop time), fire one now -- reflection is
    cumulative over the whole journal, so one catch-up covers everything missed."""
    import sqlite3
    try:
        conn = sqlite3.connect(config.DB_PATH)
        row = conn.execute("SELECT MAX(exit_time) FROM trades WHERE status='CLOSED'").fetchone()
        conn.close()
        last_exit_date = (row[0] or "")[:10]
        if not last_exit_date:
            return
        logdir = os.path.join(PROJECT_ROOT, "shared", "reports", "reflections")
        run_dates = []
        if os.path.isdir(logdir):
            for f in os.listdir(logdir):
                if f.startswith("reflect_run_") and f.endswith(".log"):
                    run_dates.append(f[len("reflect_run_"):-len(".log")])
        if run_dates and max(run_dates) >= last_exit_date:
            return   # a reflection has run on/after the last close -- nothing missed
        _tag("REFLECTION CATCH-UP: trades closed %s but no reflection ran since -- reflecting now"
             % last_exit_date)
        _spawn_reflection()
    except Exception as e:
        log.error("reflection catch-up failed: %s", str(e))


def main():
    mode = (sys.argv[1].lower() if len(sys.argv) > 1 else "paper")
    if mode not in ("paper", "sim", "live"):
        print("mode must be paper | sim | live"); return
    _install_flight_recorder(mode)

    runners = [InstrumentRunner(s) for s in enabled_instruments()]
    print("=" * 78)
    print("run_multi -- VALIDATED multi-instrument sweep   MODE=%s" % mode.upper())
    print("=" * 78)
    if not runners:
        print("No instruments are enabled AND nt8_ready. Edit instruments.py:")
        print("  set up the NT8 chart (bridge + strategy), then enabled=True + nt8_ready=True.")
        return
    print("Exit: %gx wider stop + %gR target (validated cost-robust). Max concurrent: %d. Caps: %s."
          % (runners[0].stop_scale, runners[0].r_target, MAX_CONCURRENT_POSITIONS,
             ", ".join("%s %dx" % (r.name, r.max_contracts) for r in runners)))
    print("SIZING SELF-CHECK ($ risk per 1 contract at a 1.0-price stop -- sanity the point_value):")
    for r in runners:
        print("  %-4s point_value=$%-9.2f  (1.0 move = $%.2f/contract)" % (r.name, r.pv, r.pv))
    if mode == "live":
        print("*** LIVE on the real eval. First fills MEASURE real slippage -- watch them. ***")
    print("Journal + daily reflection per instrument. Instruments: %s\n"
          % ", ".join(r.name for r in runners))

    # FEED HEALTH at startup: row counts + verdict per instrument, so a starved H4
    # series (chart reloaded with too few days) is visible BEFORE a silent zero-trade
    # night instead of after one.
    print("FEED HEALTH (M5/H1/H4 rows; H4 needs >= %d for a usable bias):" % H4_MIN_BARS)
    for r in runners:
        try:
            n5 = len(get_candles("M5", 3000, instrument=r.name))
            n1 = len(get_candles("H1", 100, instrument=r.name))
            n4 = len(get_candles("H4", 200, instrument=r.name))
            verdict = "OK" if n4 >= H4_MIN_BARS else "STARVED -- raise NT8 chart 'Days to load'"
            print("  %-4s m5=%-5d h1=%-4d h4=%-4d %s" % (r.name, n5, n1, n4, verdict))
        except Exception as e:
            print("  %-4s feed check failed: %s" % (r.name, str(e)))
    print()

    init_db(config.DB_PATH)
    _reconcile_orphan_trades(runners)   # heal DB-OPEN trades from a dead session FIRST
    _reflection_catchup()               # ...then reflect on anything a hard kill missed
    compliance = MFFUCompliance(db_path=config.DB_PATH)
    last_status = 0.0
    reflected_on = None
    if os.path.exists(STOP_FLAG):
        os.remove(STOP_FLAG)          # clear any stale stop signal from a prior run
    try:
        while True:
            try:
                today_et = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")
                if os.path.exists(STOP_FLAG):
                    os.remove(STOP_FLAG)
                    _tag("STOP flag detected -- shutting down (NT8 keeps managing any open exits).")
                    # Reflect on graceful stop too (not just at 4:30 flat-close), so a
                    # session that's stopped early still leaves a logged reflection.
                    if reflected_on != today_et and not any(r.open_trade for r in runners):
                        _spawn_reflection()
                        reflected_on = today_et
                    break
                n_open = sum(1 for r in runners if r.open_trade)
                for r in runners:
                    r.reconcile()
                for r in runners:
                    n_open = sum(1 for x in runners if x.open_trade)
                    r.cycle(compliance, mode, n_open)
                for r in runners:
                    r.ai_monitor()   # advisory AI observer on any open position (never trades)
                if time.time() - last_status >= STATUS_SECS:
                    kz = is_in_kill_zone()
                    zone = kz.get("zone_name") if kz.get("in_zone") else "idle"
                    n_open = sum(1 for r in runners if r.open_trade)
                    # Header, then ONE readable line per instrument (open-or-flat + P&L).
                    _tag("STATUS [%s] -- %d open, %d flat" % (zone, n_open, len(runners) - n_open))
                    for r in runners:
                        print(r.status(), flush=True)
                    # Extra depth (cushion / target %% / ATR) only for positions on.
                    for r in runners:
                        detail = r.status_detail()
                        if detail:
                            for ln in detail:
                                print(ln, flush=True)
                    last_status = time.time()
                if is_flat_close_time() and reflected_on != today_et and not any(r.open_trade for r in runners):
                    _spawn_reflection()
                    reflected_on = today_et
            except Exception as e:
                log.error("cycle error: %s", str(e))
            _beat(sum(1 for r in runners if r.open_trade), mode)   # alive-marker even on error cycles
            time.sleep(SCAN_SECS)
    except KeyboardInterrupt:
        print("\nstopped.")
        # Ctrl-C is the usual way Connor stops the bot -- reflect here too (if we
        # haven't already today and nothing is still open) so a manual stop still
        # produces a logged reflection.
        try:
            today_et = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")
            if reflected_on != today_et and not any(r.open_trade for r in runners):
                _spawn_reflection()
        except Exception as e:
            log.error("shutdown reflection failed: %s", str(e))
    except BaseException as e:
        # ANY other way out of the trade loop is abnormal (MemoryError during sleep,
        # SystemExit from a library, ...). Stamp the traceback into the flight
        # recorder BEFORE dying so the next silent death is diagnosable.
        _tag("FATAL: trade loop died: %r" % e)
        traceback.print_exc()
        raise


if __name__ == "__main__":
    main()
