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
import logging
import subprocess
from datetime import datetime

import pytz

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJECT_ROOT)

import config
from data.nt8_reader import get_candles, is_bridge_connected
from data.session_filter import is_in_kill_zone, is_flat_close_time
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


class InstrumentRunner:
    """Holds per-instrument live state and runs the validated cycle for that instrument."""

    def __init__(self, spec):
        self.spec = spec
        self.name = spec["name"]
        self.pv = spec["point_value"]
        self.stop_scale = spec["stop_scale"]
        self.r_target = spec["r_target"]
        self.max_contracts = spec["max_contracts"]
        self.last_entry_ts = 0.0
        self.open_trade = None

    # --- data ---
    def build_df(self):
        if not is_bridge_connected(instrument=self.name):
            return None, "bridge not connected"
        df_raw = get_candles("M5", 3000, instrument=self.name)
        df_h1  = get_candles("H1", 100,  instrument=self.name)
        df_h4  = get_candles("H4", 200,  instrument=self.name)
        if df_raw is None or df_raw.empty:
            return None, "no M5 data"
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
            return
        # flattened -> journal close
        ot = self.open_trade
        exit_px = ot.get("last_price", ot["entry"])
        entry, stop, d = ot["entry"], ot["stop"], ot["direction"]
        risk = abs(entry - stop)
        pnl_pts = (exit_px - entry) if d == "LONG" else (entry - exit_px)
        pnl_r = (pnl_pts / risk) if risk > 0 else 0.0
        pnl_usd = pnl_pts * self.pv * ot["contracts"]
        if pnl_r >= (self.r_target - 0.25):
            reason = "TP_%gR" % self.r_target
        elif pnl_r <= -0.75:
            reason = "STOP"
        else:
            reason = "FLAT_CLOSE_OR_MANUAL"
        ts = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S")
        try:
            log_trade_close(config.DB_PATH, ot["trade_id"], exit_px, ts, reason, pnl_pts, pnl_usd, pnl_r)
            _tag("%s JOURNAL CLOSE: %s exit=%.4f %.2fR $%.0f [%s]"
                 % (self.name, ot["trade_id"], exit_px, pnl_r, pnl_usd, reason))
        except Exception as e:
            log.error("%s journal close failed: %s", self.name, str(e))
        self.open_trade = None

    # --- entry cycle ---
    def cycle(self, compliance, mode, n_open):
        if self.open_trade:
            return
        if is_flat_close_time():
            return
        if not is_in_kill_zone().get("in_zone"):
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
            return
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
        raw = int((bal * config.RISK_PCT) // (risk * self.pv))
        contracts = max(0, min(self.max_contracts, raw))
        if contracts < 1:
            _tag("%s size=0 (risk $%.0f/contract too large)" % (self.name, risk * self.pv))
            return

        _tag("%s SWEEP %s | entry=%.4f stop=%.4f (risk %.4f=$%.0f) tp=%.4f %gR | %dx | %s"
             % (self.name, d, entry, stop, risk, risk * self.pv, tp1, self.r_target, contracts, mode))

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
            try:
                kz = is_in_kill_zone()
                # Full setup context so the reflection can explain WHY each trade was taken.
                vwap_dist = float(df["dist_vwap_pts"].iloc[i]) if "dist_vwap_pts" in df.columns else None
                h4 = "H4_BULL" if d == "LONG" else "H4_BEAR"
                vwside = ("above_vwap" if (vwap_dist or 0) > 0 else "below_vwap")
                why = ("SWEEP %s in %s: %s bias, %s (vwap_dist=%s), ATR=%.4f, 2x-stop/3R risk=%.4f($%.0f)"
                       % (d, kz.get("zone_name", "?"), h4, vwside,
                          ("%.4f" % vwap_dist if vwap_dist is not None else "?"), atr, risk, risk * self.pv))
                log_trade_open(config.DB_PATH, {
                    "trade_id": trade_id, "signal_id": result.get("signal_id"),
                    "instrument": self.name, "direction": d, "quantity": contracts,
                    "entry_price": fill_px, "entry_time": ts, "stop_loss": stop,
                    "tp1": tp1, "tp2": tp1, "tp3": tp1,
                    "session": kz.get("zone_name", "?"), "pattern_type": "SWEEP_ATR",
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
                                   "stop": stop, "tp": tp1, "contracts": contracts, "last_price": fill_px}
        else:
            _tag("%s NOT FILLED (%s): %s" % (self.name, status, result.get("error", "")))

    def status(self):
        st = _read_state(self.name) or {}
        px = st.get("current_price", "?")
        pos = ("%s %dx@%.4f" % (self.open_trade["direction"], self.open_trade["contracts"], self.open_trade["entry"])
               if self.open_trade else "FLAT")
        br = "up" if is_bridge_connected(instrument=self.name) else "DOWN"
        return "%s[%s px %s br %s]" % (self.name, pos, px, br)


def _spawn_reflection():
    """Fire reflection as detached subprocesses (offline learning): one PORTFOLIO (ALL)
    reflection across every instrument + one per enabled instrument. Fire-and-forget so
    it can never block or crash the trade loop."""
    scopes = ["ALL"] + [spec["name"] for spec in enabled_instruments()]
    for scope in scopes:
        try:
            subprocess.Popen([sys.executable, os.path.join(PROJECT_ROOT, "mcl_reflect.py"), scope],
                             cwd=PROJECT_ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            log.error("reflection spawn (%s) failed: %s", scope, str(e))
    _tag("POST-SESSION REFLECTION spawned (ALL + per-instrument) -> shared/reports/reflections/")


def main():
    mode = (sys.argv[1].lower() if len(sys.argv) > 1 else "paper")
    if mode not in ("paper", "sim", "live"):
        print("mode must be paper | sim | live"); return

    runners = [InstrumentRunner(s) for s in enabled_instruments()]
    print("=" * 78)
    print("run_multi -- VALIDATED multi-instrument sweep   MODE=%s" % mode.upper())
    print("=" * 78)
    if not runners:
        print("No instruments are enabled AND nt8_ready. Edit instruments.py:")
        print("  set up the NT8 chart (bridge + strategy), then enabled=True + nt8_ready=True.")
        return
    print("Exit: %gx wider stop + %gR target (validated cost-robust). Max concurrent: %d. Cap: 1x/inst."
          % (runners[0].stop_scale, runners[0].r_target, MAX_CONCURRENT_POSITIONS))
    print("SIZING SELF-CHECK ($ risk per 1 contract at a 1.0-price stop -- sanity the point_value):")
    for r in runners:
        print("  %-4s point_value=$%-9.2f  (1.0 move = $%.2f/contract)" % (r.name, r.pv, r.pv))
    if mode == "live":
        print("*** LIVE on the real eval. First fills MEASURE real slippage -- watch them. ***")
    print("Journal + daily reflection per instrument. Instruments: %s\n"
          % ", ".join(r.name for r in runners))

    init_db(config.DB_PATH)
    compliance = MFFUCompliance(db_path=config.DB_PATH)
    last_status = 0.0
    reflected_on = None
    if os.path.exists(STOP_FLAG):
        os.remove(STOP_FLAG)          # clear any stale stop signal from a prior run
    try:
        while True:
            try:
                if os.path.exists(STOP_FLAG):
                    os.remove(STOP_FLAG)
                    _tag("STOP flag detected -- shutting down (NT8 keeps managing any open exits).")
                    break
                n_open = sum(1 for r in runners if r.open_trade)
                for r in runners:
                    r.reconcile()
                for r in runners:
                    n_open = sum(1 for x in runners if x.open_trade)
                    r.cycle(compliance, mode, n_open)
                if time.time() - last_status >= STATUS_SECS:
                    kz = is_in_kill_zone()
                    zone = kz.get("zone_name") if kz.get("in_zone") else "idle"
                    _tag("[%s] %s" % (zone, " | ".join(r.status() for r in runners)))
                    last_status = time.time()
                today_et = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")
                if is_flat_close_time() and reflected_on != today_et and not any(r.open_trade for r in runners):
                    _spawn_reflection()
                    reflected_on = today_et
            except Exception as e:
                log.error("cycle error: %s", str(e))
            time.sleep(SCAN_SECS)
    except KeyboardInterrupt:
        print("\nstopped.")


if __name__ == "__main__":
    main()
