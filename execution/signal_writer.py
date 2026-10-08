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
from execution.nt8_bridge import has_outstanding as _bridge_has_outstanding


def _shared_dir():
    from config import BASE_DIR
    return os.path.join(BASE_DIR, "shared")


def _heartbeat_ok(instrument):
    """Return (ok, message). ok=False if per-instrument heartbeat missing or older than 2 minutes."""
    hb_path = os.path.join(_shared_dir(), "signals", "strategy_heartbeat_%s.txt" % instrument)
    if not os.path.exists(hb_path):
        return False, "strategy_heartbeat_%s.txt not found — NinjaKingStrategy not running on %s chart" % (instrument, instrument)
    age = time.time() - os.path.getmtime(hb_path)
    if age > 120:
        return False, "strategy_heartbeat_%s.txt is %.0fs old (>2 min) — NinjaKingStrategy not responding on %s chart" % (instrument, age, instrument)
    return True, "ok"


def _read_state_file(path):
    """Parse a key=value state file. Returns dict, or None on error."""
    try:
        state = {}
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                if "=" in line:
                    k, _, v = line.partition("=")
                    state[k.strip()] = v.strip()
        return state
    except Exception:
        return None


def _nt8_position_flat():
    """Return (flat, detail). flat=False if any per-instrument state file shows an open position.

    Each NT8 strategy instance writes to state_MNQ.txt / state_MES.txt / state_MCL.txt
    (per-instrument). We check every known instrument; any non-FLAT result blocks a new
    entry regardless of instrument (an open position anywhere consumes account risk).
    Falls back to legacy state.txt if no per-instrument files exist (pre-migration sessions).
    """
    from datetime import datetime as _dt
    account_dir        = os.path.join(_shared_dir(), "account")
    open_positions     = []
    found_inst_file    = False   # True once ANY per-instrument file is read successfully

    for inst in ("MNQ", "MES", "MCL"):
        state_path = os.path.join(account_dir, "state_%s.txt" % inst)
        if not os.path.exists(state_path):
            continue
        state = _read_state_file(state_path)
        if state is None:
            continue
        found_inst_file = True   # per-instrument file exists — legacy fallback must be skipped
        direction = state.get("direction", "FLAT").upper()
        try:
            contracts = int(state.get("contracts", "0") or "0")
        except ValueError:
            contracts = 0
        age_s = -1.0
        updated = state.get("updated_at")
        if updated:
            try:
                age_s = (_dt.now() - _dt.strptime(updated, "%Y-%m-%d %H:%M:%S")).total_seconds()
            except Exception:
                pass
        if direction != "FLAT" or contracts > 0:
            open_positions.append("%s: direction=%s contracts=%d age=%.0fs" % (
                inst, direction, contracts, age_s))

    if open_positions:
        return False, "; ".join(open_positions)

    # Legacy fallback: ONLY when no per-instrument files exist at all (pre-v8 builds).
    # If found_inst_file is True, the per-instrument files are authoritative — stale
    # state.txt is ignored regardless of its contents (prevents split-brain on transition).
    if not found_inst_file:
        legacy_path = os.path.join(account_dir, "state.txt")
        if os.path.exists(legacy_path):
            state = _read_state_file(legacy_path)
            if state is not None:
                direction = state.get("direction", "FLAT").upper()
                try:
                    contracts = int(state.get("contracts", "0") or "0")
                except ValueError:
                    contracts = 0
                if direction != "FLAT" or contracts > 0:
                    return False, "legacy state.txt: direction=%s contracts=%d" % (direction, contracts)

    return True, "flat"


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

    # Live mode: write pending_<INST>.txt, wait for NT8 Strategy to confirm via filled.txt.
    # v12: per-instrument pending file eliminates the MNQ/MES race on a shared path —
    # NT8's NinjaKingStrategy v12+ polls pending_<INST>.txt on each chart.
    signals_dir  = os.path.join(_shared_dir(), "signals")
    pending_path = os.path.join(signals_dir, "pending_%s.txt" % inst.upper())
    filled_path  = os.path.join(signals_dir, "filled.txt")

    os.makedirs(signals_dir, exist_ok=True)

    # Bridge blackout: never overwrite a pending.txt that NT8 might still consume.
    # If a previous signal is in the async fill-poll window, refuse this write
    # and let the caller pick it up next scan cycle.
    if _bridge_has_outstanding():
        result["status"] = "BLACKOUT"
        result["error"]  = "NT8 bridge has outstanding pending signal -- skipping new write"
        log.warning("Signal write skipped: previous NT8 signal still in PENDING_NT8")
        return result

    # Guard: NT8 strategy must be alive before we hand it an order
    hb_ok, hb_msg = _heartbeat_ok(inst)
    if not hb_ok:
        result["status"] = "ERROR"
        result["error"]  = "NT8 Strategy not responding: %s" % hb_msg
        log.error("!!! NT8 STRATEGY HEARTBEAT FAILED: %s", hb_msg)
        log.error("!!! Is NinjaKingStrategy ENABLED on the MNQ/MES chart in NT8? !!!")
        return result

    # Ground-truth position gate: refuse new entry if NT8 already has a position open
    flat, flat_detail = _nt8_position_flat()
    if not flat:
        result["status"] = "ERROR"
        result["error"]  = "NT8 position open — entry blocked: %s" % flat_detail
        log.warning("!!! POSITION GATE: blocked %s %s entry — %s", inst, direction, flat_detail)
        return result

    # Remove stale filled.txt so we don't accidentally read a previous signal's ack
    if os.path.exists(filled_path):
        os.remove(filled_path)

    # Stop-distance cap: instrument-agnostic CORRUPTION guard (per-trade dollar
    # risk is already bounded by RISK_PCT sizing upstream). Cap in ATR multiples
    # -- MAX_STOP_ATR_MULT * ATR -- so it scales with each instrument's price
    # scale instead of an absolute points value tuned for MCL. Falls back to a
    # price-percentage cap when ATR is unavailable. See config.py for the why.
    from config import MAX_STOP_ATR_MULT, MAX_STOP_PCT
    stop_distance = abs(entry_price - stop_loss)
    _atr          = float(atr_m5) if atr_m5 else 0.0
    if _atr > 0:
        dynamic_cap = _atr * float(MAX_STOP_ATR_MULT)
        cap_basis   = "%.1fx ATR" % float(MAX_STOP_ATR_MULT)
    else:
        dynamic_cap = abs(entry_price) * float(MAX_STOP_PCT)
        cap_basis   = "%.2f%% price (ATR n/a)" % (float(MAX_STOP_PCT) * 100.0)
    log.info(
        "Stop distance: %.1fpts (ATR=%.1f, dynamic_cap=%.1f [%s]) entry=%.2f stop=%.2f",
        stop_distance, _atr, dynamic_cap, cap_basis, entry_price, stop_loss,
    )
    if stop_distance > dynamic_cap:
        result["status"] = "ERROR"
        result["error"]  = (
            "Stop %.1fpts > cap %.1fpts (%s) at ATR=%.1f — REJECTED (entry=%.2f stop=%.2f)"
            % (stop_distance, dynamic_cap, cap_basis, _atr, entry_price, stop_loss)
        )
        log.error("!!! TRADE REJECTED: %s", result["error"])
        return result

    # Capture the creation timestamp BEFORE we write the file -- NT8 uses this
    # to reject any signal it picks up too late (see NT8_SIGNAL_MAX_AGE_SECS).
    # Epoch seconds (UTC) so there's no timezone ambiguity between the two
    # processes; cross-platform safe (both Python and C# read it as long).
    created_at_epoch = int(time.time())

    # Write the signal file -- 10 lines, plain text, invariant decimal format
    payload = "\n".join([
        signal_id,
        direction.upper(),
        str(contracts),
        "%.2f" % entry_price,
        "%.2f" % stop_loss,
        "%.2f" % tp1,
        "%.2f" % tp2,
        "%.2f" % tp3,
        inst.upper(),                   # Fix 4: instrument tag
        str(created_at_epoch),          # Item 2: signal age for NT8 staleness check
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

    # Item 1: timeout is now configurable. Default 30s gives NT8 enough time
    # to recover from typical overnight tick stalls (1-15s) plus a margin
    # for the market fill round-trip.
    from config import NT8_ACK_TIMEOUT_SECS

    # Wait for NinjaKingStrategy to acknowledge. We only accept a filled.txt
    # whose signal_id (line 1) matches OUR signal_id -- guards against picking
    # up a stale ack from a previous handshake left on disk.
    deadline = time.time() + float(NT8_ACK_TIMEOUT_SECS)
    while time.time() < deadline:
        if os.path.exists(filled_path):
            try:
                with open(filled_path) as f:
                    lines = f.read().strip().splitlines()
            except Exception as e:
                result["status"] = "ERROR"
                result["error"]  = "Could not read filled.txt: %s" % str(e)
                log.error(result["error"])
                return result

            # Match by signal_id; any other content is from a previous signal.
            ack_id = lines[1].strip() if len(lines) > 1 else ""
            if ack_id == signal_id:
                status = lines[0].strip().upper()
                if status == "FILLED":
                    try:
                        fill_price = float(lines[2].strip()) if len(lines) > 2 else entry_price
                    except ValueError:
                        fill_price = entry_price
                    result["status"]     = "FILLED"
                    result["fill_price"] = fill_price
                    log.info("NT8 fill confirmed: %s at %.2f", signal_id, fill_price)
                else:
                    err = lines[2].strip() if len(lines) > 2 else "NT8 strategy error"
                    result["status"] = "ERROR"
                    result["error"]  = err
                    log.error("NT8 order failed: %s -- %s", signal_id, err)
                return result
        time.sleep(0.1)

    # Item 2: timeout no longer destroys the signal. Leave pending.txt in
    # place so NT8 can still pick it up if it was just slow. NT8's staleness
    # guard (see NinjaKingStrategy.cs ExecuteSignal) will reject the signal
    # on pickup if it's older than NT8_SIGNAL_MAX_AGE_SECS or if price has
    # already left the entry zone. Item 3: caller registers an async poll
    # to wait for the late ack.
    result["status"]    = "PENDING_NT8"
    result["timed_out"] = True
    result["error"]     = (
        "NT8 Strategy did not respond within %.0f seconds -- pending.txt "
        "left for late pickup, async poll in progress" % NT8_ACK_TIMEOUT_SECS
    )
    log.warning("NT8 sync timeout for %s after %.0fs -- moving to PENDING_NT8",
                signal_id, NT8_ACK_TIMEOUT_SECS)
    return result


def get_signal_status(signal_id, db_path=None):
    """Return status of a signal (paper mode: always PAPER)."""
    return {"status": "PAPER", "fill_price": None, "fill_time": None, "error_msg": None}
