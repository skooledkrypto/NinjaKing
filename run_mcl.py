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

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("run_mcl")
EASTERN = pytz.timezone("America/New_York")

# --- MCL-specific constants (crude) ---
INSTR         = "MCL"
MCL_POINT_VAL = 100.0     # USD per 1.00 price move (100 bbl)
R_TARGET      = 2.0       # validated exit: 2R (NOT 1.5R; NOT breakeven@1R)
MAX_CONTRACTS = 1         # VALIDATION CAP -- raise only after clean SIM + live fills accrue
SCAN_SECS     = 10        # seconds between scans
SETUP_GAP_SECS = 300      # min seconds between entries (mirrors the 12-bar backtest gap)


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


def _build_df():
    """Fetch live MCL candles and attach the indicators + rolling levels scan_sweep_atr needs."""
    if not is_bridge_connected(instrument=INSTR):
        return None, "NT8 bridge not connected for MCL"
    df_m5 = get_candles("M5", 300, instrument=INSTR)
    df_h1 = get_candles("H1", 100, instrument=INSTR)
    df_h4 = get_candles("H4", 200, instrument=INSTR)
    if df_m5 is None or df_m5.empty:
        return None, "no MCL M5 data from bridge"
    df = precompute_indicators(df_m5, df_h1, df_h4)
    df["roll_hi"] = df["high"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).max()
    df["roll_lo"] = df["low"].shift(1).rolling(ROLL_BARS, min_periods=ROLL_BARS // 2).min()
    return df, "ok"


def _cycle(compliance, mode, last_entry_ts):
    """One scan cycle. Returns updated last_entry_ts (unchanged unless an entry is sent)."""
    # HARD GATES (fail-safe: any block = no trade)
    if is_flat_close_time():
        return last_entry_ts
    kz = is_in_kill_zone()
    if not kz.get("in_zone"):
        return last_entry_ts
    if time.time() - last_entry_ts < SETUP_GAP_SECS:
        return last_entry_ts
    can_trade, msg, _ = compliance.check_all()
    if not can_trade:
        _tag("COMPLIANCE BLOCK: %s" % msg)
        return last_entry_ts
    if mode == "live":
        gt_ok, gt_msg = _ground_truth_ok()
        if config.REQUIRE_GROUND_TRUTH_BALANCE and not gt_ok:
            _tag("GROUND-TRUTH GATE (live): %s -- entry blocked" % gt_msg)
            return last_entry_ts

    df, why = _build_df()
    if df is None:
        _tag("no data: %s" % why)
        return last_entry_ts

    i = len(df) - 1
    atr = float(df["atr14"].iloc[i])
    if atr <= 0:
        return last_entry_ts
    sig = scan_sweep_atr(df, i)
    if not sig:
        return last_entry_ts

    # Build the trade from the validated signal -- 2R target, validated stop
    d = sig["direction"]                    # 'LONG' / 'SHORT'
    entry = float(sig["entry_px"])
    stop = float(sig["stop_px"])
    risk = abs(entry - stop)
    if risk <= 0:
        return last_entry_ts
    tp1 = entry + R_TARGET * risk if d == "LONG" else entry - R_TARGET * risk

    # Size: risk-based, hard-capped at MAX_CONTRACTS for validation
    bal = config.ACCOUNT_BALANCE
    raw = int((bal * config.RISK_PCT) // (risk * MCL_POINT_VAL))
    contracts = max(0, min(MAX_CONTRACTS, raw))
    if contracts < 1:
        _tag("size=0 (risk $%.0f/contract too large for %.1f%% of $%.0f)" %
             (risk * MCL_POINT_VAL, 100 * config.RISK_PCT, bal))
        return last_entry_ts

    _tag("MCL SWEEP %s | entry=%.2f stop=%.2f (risk %.2f=$%.0f) tp=%.2f 2R | %dx | mode=%s" %
         (d, entry, stop, risk, risk * MCL_POINT_VAL, tp1, contracts, mode))

    paper = (mode == "paper")   # paper=internal sim (no NT8); sim/live route to NT8 bridge
    result = write_signal(direction=d, contracts=contracts, entry_price=entry, stop_loss=stop,
                          tp1=tp1, tp2=tp1, tp3=tp1, paper_trading=paper, instrument=INSTR,
                          atr_m5=atr)
    status = result.get("status")
    if status in ("FILLED", "PAPER"):
        _tag("ENTRY %s: %s %dx MCL @ %.2f" % (status, d, contracts, result.get("fill_price", entry)))
        return time.time()
    _tag("NOT FILLED (%s): %s" % (status, result.get("error", "")))
    return last_entry_ts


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
    print("Guardrails: %dx max, 2R exit, NO breakeven@1R, flat-by-close, kill-zone + compliance.\n"
          % MAX_CONTRACTS)

    compliance = MFFUCompliance(db_path=config.DB_PATH)
    last_entry_ts = 0.0
    try:
        while True:
            try:
                last_entry_ts = _cycle(compliance, mode, last_entry_ts)
            except Exception as e:
                log.error("cycle error: %s", str(e))
            time.sleep(SCAN_SECS)
    except KeyboardInterrupt:
        print("\nstopped.")


if __name__ == "__main__":
    main()
