"""
Signal Writer -- submits trade orders via the NT8 file bridge.

Paper mode (PAPER_TRADING=True):
  Returns immediately with status=PAPER, fill_price=entry_price.
  No files written.

Live mode (PAPER_TRADING=False):
  Writes shared/signals/pending.txt, then waits up to 10s for
  NinjaKingStrategy.cs to acknowledge via shared/signals/filled.txt.
  NT8 executes the order natively via Rithmic/MFFU -- no Tradovate API.

db_path is accepted but ignored (kept for API compatibility).
"""

import logging
import os
import time
import uuid
from datetime import datetime

import pytz

log     = logging.getLogger("ninjakng.signal_writer")
EASTERN = pytz.timezone("America/New_York")
from config import MAX_STOP_POINTS as MAX_NT8_STOP_POINTS  # single source of truth in config


def _shared_dir():
    from config import BASE_DIR
    return os.path.join(BASE_DIR, "shared")


def _heartbeat_ok():
    """Return (ok, message). ok=False if heartbeat file missing or older than 2 minutes."""
    hb_path = os.path.join(_shared_dir(), "signals", "strategy_heartbeat.txt")
    if not os.path.exists(hb_path):
        return False, "strategy_heartbeat.txt not found — NinjaKingStrategy may be disabled"
    age = time.time() - os.path.getmtime(hb_path)
    if age > 120:
        return False, "strategy_heartbeat.txt is %.0fs old (>2 min) — NinjaKingStrategy not responding" % age
    return True, "ok"


def write_signal(
    direction,
    contracts,
    entry_price,
    stop_loss,
    tp1,
    tp2,
    tp3,
    paper_trading=True,
    db_path=None,
    instrument=None,
    atr_m5=None,
):
    """
    Submit an order signal.

    direction:    "LONG" or "SHORT"
    contracts:    number of MNQ contracts
    entry_price:  desired entry price
    stop_loss:    stop loss price
    tp1, tp2, tp3: take profit levels
    paper_trading: True = simulate fill immediately (no NT8 required)

    Returns dict: signal_id, status, fill_price, error
    """
    from config import PAPER_TRADING, INSTRUMENT

    live = not (paper_trading if paper_trading is not None else PAPER_TRADING)
    inst = instrument or INSTRUMENT

    signal_id = "NK_%s" % uuid.uuid4().hex[:16].upper()

    result = {
        "signal_id":  signal_id,
        "status":     "PENDING" if live else "PAPER",
        "fill_price": entry_price,
        "error":      None,
    }

    log.info(
        "Signal: %s %s x%d entry=%.2f sl=%.2f [%s]",
        direction, inst, contracts, entry_price, stop_loss, result["status"]
    )

    # Paper mode: immediate simulated fill -- no files needed
    if not live:
        log.info("Paper trade simulated: %s fill=%.2f", signal_id, entry_price)
        return result

    # Live mode: write pending.txt, wait for NT8 Strategy to confirm via filled.txt
    signals_dir  = os.path.join(_shared_dir(), "signals")
    pending_path = os.path.join(signals_dir, "pending.txt")
    filled_path  = os.path.join(signals_dir, "filled.txt")

    os.makedirs(signals_dir, exist_ok=True)

    # Guard: NT8 strategy must be alive before we hand it an order
    hb_ok, hb_msg = _heartbeat_ok()
    if not hb_ok:
        result["status"] = "ERROR"
        result["error"]  = "NT8 Strategy not responding: %s" % hb_msg
        log.error("!!! NT8 STRATEGY HEARTBEAT FAILED: %s", hb_msg)
        log.error("!!! Is NinjaKingStrategy ENABLED on the MNQ/MES chart in NT8? !!!")
        return result

    # Remove stale filled.txt so we don't accidentally read a previous signal's ack
    if os.path.exists(filled_path):
        os.remove(filled_path)

    # Hard reject if stop exceeds CME dynamic price band -- do NOT cap and trade
    stop_distance = abs(entry_price - stop_loss)
    _atr          = float(atr_m5) if atr_m5 else 0.0
    dynamic_cap   = (
        min(float(MAX_NT8_STOP_POINTS), max(20.0, _atr * 0.6))
        if _atr > 0 else float(MAX_NT8_STOP_POINTS)
    )
    log.info(
        "Stop distance: %.1fpts (ATR=%.1f, dynamic_cap=%.0f) entry=%.2f stop=%.2f",
        stop_distance, _atr, dynamic_cap, entry_price, stop_loss,
    )
    if stop_distance > dynamic_cap:
        result["status"] = "ERROR"
        result["error"]  = (
            "Stop %.1fpts > dynamic cap %.0fpts at ATR=%.1f — REJECTED (entry=%.2f stop=%.2f)"
            % (stop_distance, dynamic_cap, _atr, entry_price, stop_loss)
        )
        log.error("!!! TRADE REJECTED: %s", result["error"])
        return result

    # Write the signal file -- 8 lines, plain text, invariant decimal format
    payload = "\n".join([
        signal_id,
        direction.upper(),
        str(contracts),
        "%.2f" % entry_price,
        "%.2f" % stop_loss,
        "%.2f" % tp1,
        "%.2f" % tp2,
        "%.2f" % tp3,
        inst.upper(),   # Fix 4: instrument tag -- prevents cross-instrument execution
    ])

    # Write atomically: tmp → rename so NT8 never reads a partial payload
    tmp_path = pending_path + ".tmp"
    try:
        with open(tmp_path, "w") as f:
            f.write(payload)
        if os.path.exists(pending_path):
            os.remove(pending_path)
        os.rename(tmp_path, pending_path)
        log.info("Signal written to pending.txt: %s", signal_id)
        log.info(
            "pending.txt content:\n"
            "  signal_id:   %s\n"
            "  direction:   %s\n"
            "  contracts:   %d\n"
            "  entry_price: %.2f\n"
            "  stop_loss:   %.2f  <-- %.1f pts from entry\n"
            "  tp1:         %.2f\n"
            "  tp2:         %.2f\n"
            "  tp3:         %.2f",
            signal_id, direction, contracts,
            entry_price,
            stop_loss, abs(entry_price - stop_loss),
            tp1, tp2, tp3,
        )
    except Exception as e:
        result["status"] = "ERROR"
        result["error"]  = "Could not write pending.txt: %s" % str(e)
        log.error(result["error"])
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        return result

    # Wait up to 10 seconds for NinjaKingStrategy to acknowledge
    deadline = time.time() + 10.0
    while time.time() < deadline:
        if os.path.exists(filled_path):
            try:
                with open(filled_path) as f:
                    lines = f.read().strip().splitlines()
                status = lines[0].strip() if lines else "ERROR"
                if status == "FILLED":
                    fill_price = float(lines[2].strip()) if len(lines) > 2 else entry_price
                    result["status"]     = "FILLED"
                    result["fill_price"] = fill_price
                    log.info("NT8 fill confirmed: %s at %.2f", signal_id, fill_price)
                else:
                    err = lines[2].strip() if len(lines) > 2 else "NT8 strategy error"
                    result["status"] = "ERROR"
                    result["error"]  = err
                    log.error("NT8 order failed: %s -- %s", signal_id, err)
            except Exception as e:
                result["status"] = "ERROR"
                result["error"]  = "Could not read filled.txt: %s" % str(e)
                log.error(result["error"])
            break
        time.sleep(0.1)
    else:
        result["status"] = "ERROR"
        result["error"]  = (
            "NT8 Strategy did not respond within 10 seconds -- "
            "is NinjaKingStrategy running on the MNQ chart?"
        )
        log.error("NT8 timeout for signal %s", signal_id)

    return result


def get_signal_status(signal_id, db_path=None):
    """Return status of a signal (paper mode: always PAPER)."""
    return {"status": "PAPER", "fill_price": None, "fill_time": None, "error_msg": None}
