"""
run_mcl.py -- LIVE runner for the VALIDATED MCL (crude) liquidity-sweep edge.

Why this exists (2026-07-09): the main NinjaKing scanner is calibrated for MNQ in NASDAQ
POINTS (SWEEP_WICK_MIN_POINTS, DISPLACEMENT_POINTS_MIN, MAX_STOP_POINTS, VWAP thresholds).
Those are meaningless on crude (~$70, ATR ~0.2). The edge that actually passed walk-forward
(PF 1.46, t=2.66, 5/5 folds) is the ATR-RELATIVE sweep in backtesting/run_multi_instrument.
This runner uses THAT validated logic on live MCL candles and routes orders through the same
NT8 file bridge (execution/signal_writer) + TradeDay compliance the rest of the bot uses.

*** NOT LIVE-READY UNTIL PROVEN ON SIM. ***
Prerequisites before this can execute a single order:
  1. NT8 side: an MCL chart running NinjaKingBridge (data export) AND NinjaKingStrategy
     (execution) -- writes strategy_heartbeat_MCL.txt, polls pending_MCL.txt, reports fills.
     Without it, signals are computed but cannot be filled (write_signal will heartbeat-fail).
  2. Prove CLEAN FILLS on SIM: correct $100/pt sizing, correct stop distance, real fills.
Only after clean SIM fills should you set MODE='live' on the real eval.

Guardrails baked in: 1-contract validation cap, 2R exit, NO breakeven@1R (research: destroys
expectancy), flat-by-close, kill-zone gate, TradeDay compliance, ground-truth balance gate.

Usage:  python run_mcl.py            # paper (internal sim, no NT8 needed) -- default, safe
        python run_mcl.py sim        # sim  (routes to NT8 SIM account -- prove fills here)
        python run_mcl.py live       # LIVE eval -- ONLY after clean SIM fills

ASCII only, os.path, heavy comments (Connor is learning).
"""
import os
import sys
import time
import logging
import subprocess
from datetime import datetime

import numpy as np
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
from monitoring.logger import init_db, log_trade_open, log_trade_close  # trade memory (journal)

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("run_mcl")
EASTERN = pytz.timezone("America/New_York")

# --- MCL-specific constants (crude) ---
INSTR         = "MCL"
MCL_POINT_VAL = 100.0     # USD per 1.00 price move (100 bbl)
# EXIT (updated 2026-07-13): the old tight-stop 2R exit is COST-DEAD under realistic
# transaction costs (fixed ~$3.40 toll swamps the tiny edge -> WF t=-0.07). Widening the
# stop and taking profit at 3R makes the toll a small fraction of R and lets winners run:
# MCL 2x-stop/3R = WF t=+1.96, 5/5 folds, +$13/trade under REAL costs (run_exit_validation).
# Risk-based sizing keeps $ risk ~constant as the stop widens.
STOP_SCALE    = 2.0       # widen the strategy's base stop to 2x (cost-robustness)
R_TARGET      = 3.0       # take profit at 3R (was 2R) -- validated bigger-target exit
MAX_CONTRACTS = 1         # VALIDATION CAP -- raise only after clean SIM + live fills accrue
SCAN_SECS     = 10        # seconds between scans
SETUP_GAP_SECS = 300      # min seconds between entries (mirrors the 12-bar backtest gap)
STATUS_SECS    = 60       # seconds between clean one-line status heartbeats to console


def _tag(msg):
    ts = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%H:%M:%S")
    print("[%s ET] %s" % (ts, msg), flush=True)


def _ground_truth_ok():
    """Mirror the live ground-truth balance gate: in live mode, refuse entries if the real
    account-balance feed is missing/stale. On SIM/paper this is informational only."""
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


def _median_bar_minutes(df):
    """Median spacing between bars, in minutes. Used to detect an M1-vs-M5 feed."""
    if df is None or len(df) < 3:
        return None
    try:
        return float(df["time"].diff().dt.total_seconds().div(60).median())
    except Exception:
        return None


def _build_df():
    """Fetch live MCL candles and attach the indicators + rolling levels scan_sweep_atr needs.

    CRITICAL (2026-07-13): the NT8 MCL chart running NinjaKingBridge exports its bars
    into mcl_m5.csv at the chart's OWN period. If that chart is on a 1-minute period,
    the file holds 1-minute bars, and the validated M5 sweep edge (ATR14-M5, ROLL_BARS
    = 72 M5 bars = 6h, displacement/stop-cap all in M5 units) silently runs on M1 data
    -> wrong scale -> no signals. So we ALWAYS resample the raw feed to true 5-minute
    bars here, exactly like the backtest does (_resample_nt8 -> '5min'). This makes live
    match the walk-forward-validated backtest regardless of the chart's bar period.
    """
    if not is_bridge_connected(instrument=INSTR):
        return None, "NT8 bridge not connected for MCL"
    # Pull a wide window of raw bars; if the feed is 1-minute we need ~5x as many to
    # end up with enough 5-minute bars (ROLL_BARS=72 -> need >= ~72 M5 bars = 6h).
    df_raw = get_candles("M5", 3000, instrument=INSTR)
    df_h1  = get_candles("H1", 100,  instrument=INSTR)
    df_h4  = get_candles("H4", 200,  instrument=INSTR)
    if df_raw is None or df_raw.empty:
        return None, "no MCL M5 data from bridge"

    # Resample raw feed -> true M5 (no-op if it is already 5-minute bars).
    df_m5 = _resample_nt8(df_raw, "5min")
    if df_m5 is None or df_m5.empty:
        return None, "MCL feed resampled to empty"

    df = precompute_indicators(df_m5, df_h1, df_h4, verbose=False)
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).min()
    return df, "ok"


def _read_mcl_state():
    """Read shared/account/state_MCL.txt -> dict, or None. NT8's NinjaKingStrategy writes
    this every ~30s: direction / contracts / current_price / unrealized_pnl."""
    path = os.path.join(config.BASE_DIR, "shared", "account", "state_MCL.txt")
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


def _reconcile_open_trade(open_trade):
    """Watch the NT8-managed exit for a trade we opened, and JOURNAL the close when it flattens.

    NT8 (not this runner) manages the 2R/stop/flat-close exit natively, then writes
    direction=FLAT to state_MCL.txt. It zeroes current_price on flat, so each cycle we
    capture the last live price while the position is still open and use that as the exit
    proxy. Returns the (updated) open_trade while still open, or None once closed+journaled.

    NOTE: exit_px here is reconciled from state_MCL.txt polling (10s granularity), not the
    broker fill -- good enough for R-tracking. Verify against NT8's actual exit fill on the
    first few live trades; if NT8 later reports a realized exit price/PnL, switch to that.
    """
    if not open_trade:
        return None
    st = _read_mcl_state()
    if st is None:
        return open_trade
    direction = st.get("direction", "FLAT").upper()
    try:
        contracts = int(st.get("contracts", "0") or "0")
    except ValueError:
        contracts = 0

    if direction != "FLAT" and contracts > 0:
        # Still open -- keep the latest price as the exit proxy for when it flattens.
        try:
            open_trade["last_price"] = float(st.get("current_price", open_trade["last_price"]))
        except (ValueError, TypeError):
            pass
        return open_trade

    # Flattened -> the position closed. Compute outcome and journal it.
    exit_px = open_trade.get("last_price", open_trade["entry"])
    entry, stop, d = open_trade["entry"], open_trade["stop"], open_trade["direction"]
    risk    = abs(entry - stop)
    pnl_pts = (exit_px - entry) if d == "LONG" else (entry - exit_px)
    pnl_r   = (pnl_pts / risk) if risk > 0 else 0.0
    pnl_usd = pnl_pts * MCL_POINT_VAL * open_trade["contracts"]
    if pnl_r >= (R_TARGET - 0.25):
        reason = "TP_%gR" % R_TARGET
    elif pnl_r <= -0.75:
        reason = "STOP"
    else:
        reason = "FLAT_CLOSE_OR_MANUAL"
    ts = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S")
    try:
        log_trade_close(config.DB_PATH, open_trade["trade_id"], exit_px, ts,
                        reason, pnl_pts, pnl_usd, pnl_r)
        _tag("JOURNAL CLOSE: %s exit=%.2f %.2fR $%.0f [%s]" %
             (open_trade["trade_id"], exit_px, pnl_r, pnl_usd, reason))
    except Exception as e:
        log.error("journal close failed: %s", str(e))
    return None


def _cycle(compliance, mode, last_entry_ts, open_trade):
    """One scan cycle. Returns (last_entry_ts, open_trade). open_trade is set when a new
    entry fills (so the caller can watch its exit), else unchanged."""
    # If we already hold a position, do not stack another -- just keep watching its exit.
    if open_trade:
        return last_entry_ts, open_trade

    # HARD GATES (fail-safe: any block = no trade)
    if is_flat_close_time():
        return last_entry_ts, None
    kz = is_in_kill_zone()
    if not kz.get("in_zone"):
        return last_entry_ts, None
    if time.time() - last_entry_ts < SETUP_GAP_SECS:
        return last_entry_ts, None
    can_trade, msg, _ = compliance.check_all()
    if not can_trade:
        _tag("COMPLIANCE BLOCK: %s" % msg)
        return last_entry_ts, None
    if mode == "live":
        gt_ok, gt_msg = _ground_truth_ok()
        if config.REQUIRE_GROUND_TRUTH_BALANCE and not gt_ok:
            _tag("GROUND-TRUTH GATE (live): %s -- entry blocked" % gt_msg)
            return last_entry_ts, None

    df, why = _build_df()
    if df is None:
        _tag("no data: %s" % why)
        return last_entry_ts, None

    i = len(df) - 1
    atr = float(df["atr14"].iloc[i])
    if atr <= 0:
        return last_entry_ts, None
    sig = scan_sweep_atr(df, i)
    if not sig:
        return last_entry_ts, None

    # Build the trade from the validated signal. WIDER STOP (STOP_SCALE) + 3R target:
    # the strategy's own stop is scaled out so the fixed transaction toll is a small
    # fraction of R (see EXIT note above). Take profit at R_TARGET x the widened risk.
    d = sig["direction"]                    # 'LONG' / 'SHORT'
    entry = float(sig["entry_px"])
    base_stop = float(sig["stop_px"])
    base_risk = abs(entry - base_stop)
    if base_risk <= 0:
        return last_entry_ts, None
    risk = base_risk * STOP_SCALE           # widened risk
    stop = entry - risk if d == "LONG" else entry + risk
    tp1 = entry + R_TARGET * risk if d == "LONG" else entry - R_TARGET * risk

    # Size: risk-based, hard-capped at MAX_CONTRACTS for validation
    bal = config.ACCOUNT_BALANCE
    raw = int((bal * config.RISK_PCT) // (risk * MCL_POINT_VAL))
    contracts = max(0, min(MAX_CONTRACTS, raw))
    if contracts < 1:
        _tag("size=0 (risk $%.0f/contract too large for %.1f%% of $%.0f)" %
             (risk * MCL_POINT_VAL, 100 * config.RISK_PCT, bal))
        return last_entry_ts, None

    _tag("MCL SWEEP %s | entry=%.2f stop=%.2f (risk %.2f=$%.0f) tp=%.2f 2R | %dx | mode=%s" %
         (d, entry, stop, risk, risk * MCL_POINT_VAL, tp1, contracts, mode))

    paper = (mode == "paper")   # paper=internal sim (no NT8); sim/live route to NT8 bridge
    result = write_signal(direction=d, contracts=contracts, entry_price=entry, stop_loss=stop,
                          tp1=tp1, tp2=tp1, tp3=tp1, paper_trading=paper, instrument=INSTR,
                          atr_m5=atr)
    status = result.get("status")
    if status in ("FILLED", "PAPER"):
        fill_px = float(result.get("fill_price", entry))
        _tag("ENTRY %s: %s %dx MCL @ %.2f" % (status, d, contracts, fill_px))
        # --- JOURNAL the entry (memory): full setup context for later reflection ---
        trade_id = result.get("signal_id") or ("MCL_%d" % int(time.time()))
        ts = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S")
        try:
            vwap_dist = float(df["dist_vwap_pts"].iloc[i]) if "dist_vwap_pts" in df.columns else None
            log_trade_open(config.DB_PATH, {
                "trade_id":      trade_id,
                "signal_id":     result.get("signal_id"),
                "instrument":    "MCL",
                "direction":     d,
                "quantity":      contracts,
                "entry_price":   fill_px,
                "entry_time":    ts,
                "stop_loss":     stop,
                "tp1": tp1, "tp2": tp1, "tp3": tp1,
                "session":       kz.get("zone_name", "?"),
                "pattern_type":  "SWEEP_ATR",
                "vwap_distance": vwap_dist,
                "market_regime": ("H4_BULL" if d == "LONG" else "H4_BEAR"),
                "signal_source": "SWEEP_ATR_MCL",
                "paper_trade":   1 if mode == "paper" else 0,
                "prop_firm":     "TradeDay",
                "ai_reasoning":  "ATR-sweep entry=%.2f stop=%.2f risk=%.2f(%.0f$) atr=%.3f 2R" %
                                 (entry, stop, risk, risk * MCL_POINT_VAL, atr),
            })
        except Exception as e:
            log.error("journal open failed: %s", str(e))
        new_open = {"trade_id": trade_id, "direction": d, "entry": fill_px,
                    "stop": stop, "tp": tp1, "contracts": contracts, "last_price": fill_px}
        # paper mode never routes to NT8, so there is no state_MCL exit to watch -> don't track.
        return time.time(), (None if paper else new_open)
    _tag("NOT FILLED (%s): %s" % (status, result.get("error", "")))
    return last_entry_ts, None


def _spawn_reflection():
    """Fire the post-session reflection as a DETACHED subprocess. Fire-and-forget so
    it can never block or crash the trading loop -- reflection is offline analysis of
    the journal, not part of the trade path. Deterministic (no --llm) so it needs no
    API key; Connor can run 'python mcl_reflect.py MCL --llm' by hand for a narrative."""
    try:
        script = os.path.join(PROJECT_ROOT, "mcl_reflect.py")
        subprocess.Popen([sys.executable, script, INSTR],
                         cwd=PROJECT_ROOT,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _tag("POST-SESSION REFLECTION spawned -> shared/reports/reflections/")
    except Exception as e:
        log.error("reflection spawn failed (non-fatal): %s", str(e))


def _trades_today():
    """Cheap count of MCL trades journaled today (for the status line). 0 on any error."""
    try:
        import sqlite3
        today = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")
        con = sqlite3.connect(config.DB_PATH)
        n = con.execute("SELECT COUNT(*) FROM trades WHERE instrument='MCL' "
                        "AND entry_time >= ?", (today,)).fetchone()[0]
        con.close()
        return int(n or 0)
    except Exception:
        return 0


def _status_line(mode, last_entry_ts, open_trade):
    """Return ONE clean status line summarizing the bot's live state -- printed once a
    minute so the console is readable (replaces the per-cycle indicator spam)."""
    kz = is_in_kill_zone()
    st = _read_mcl_state() or {}
    px = st.get("current_price", "?")
    bridge = "up" if is_bridge_connected(instrument=INSTR) else "DOWN"
    if open_trade:
        pos = "%s %dx @%.2f" % (open_trade["direction"], open_trade["contracts"], open_trade["entry"])
    else:
        pos = "FLAT"
    if kz.get("in_zone"):
        zone = "%s(scanning)" % kz.get("zone_name", "?")
    else:
        zone = "idle(next kz in %dm)" % kz.get("minutes_until_next", 0)
    if last_entry_ts > 0:
        last = "%.0fm ago" % ((time.time() - last_entry_ts) / 60.0)
    else:
        last = "none"
    return ("MCL %s | px %s | bridge %s | %s | %d trades today | last entry %s | mode %s"
            % (pos, px, bridge, zone, _trades_today(), last, mode))


def main():
    mode = (sys.argv[1].lower() if len(sys.argv) > 1 else "paper")
    if mode not in ("paper", "sim", "live"):
        print("mode must be paper | sim | live"); return
    print("=" * 74)
    print("run_mcl -- VALIDATED MCL sweep runner   MODE=%s" % mode.upper())
    print("=" * 74)
    if mode == "live":
        print("*** LIVE on the real eval. Only run this AFTER clean SIM fills. ***")
        print("*** Requires: MCL chart in NT8 with NinjaKingBridge + NinjaKingStrategy running,")
        print("    and NinjaKingMonitor writing account_balance.txt (ground-truth gate). ***")
    print("Guardrails: %dx max, 2R exit, NO breakeven@1R, flat-by-close, kill-zone + compliance."
          % MAX_CONTRACTS)
    print("Journal: every entry/exit -> %s (trades table).\n" % config.DB_PATH)

    init_db(config.DB_PATH)   # ensure the trades journal (memory) exists
    compliance = MFFUCompliance(db_path=config.DB_PATH)
    last_entry_ts = 0.0
    open_trade    = None      # dict while we hold a position; watched for the NT8 exit
    last_status   = 0.0       # throttle for the one-line status heartbeat
    reflected_on  = None      # ET date we already ran post-session reflection for
    try:
        while True:
            try:
                # 1) journal the exit of any position we're holding
                open_trade = _reconcile_open_trade(open_trade)
                # 2) look for a new entry (skipped while a position is open)
                last_entry_ts, open_trade = _cycle(compliance, mode, last_entry_ts, open_trade)
                # 3) clean once-a-minute status heartbeat (real events still print immediately)
                if time.time() - last_status >= STATUS_SECS:
                    _tag(_status_line(mode, last_entry_ts, open_trade))
                    last_status = time.time()
                # 4) once per day at flat-close, reflect on the session's journal (learning loop)
                today_et = datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")
                if is_flat_close_time() and reflected_on != today_et and not open_trade:
                    _spawn_reflection()
                    reflected_on = today_et
            except Exception as e:
                log.error("cycle error: %s", str(e))
            time.sleep(SCAN_SECS)
    except KeyboardInterrupt:
        print("\nstopped.")


if __name__ == "__main__":
    main()
