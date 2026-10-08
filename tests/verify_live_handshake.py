"""
LIVE BRIDGE HANDSHAKE VERIFIER (zero-trade dry-run)
---------------------------------------------------
Confirms the full Python <-> NT8 file handshake works post-recompile WITHOUT
placing any real order. Uses the new v9 staleness guard as a built-in
dry-run: we write a pending.txt with an entry deliberately far from current
price, NT8 reads it, the staleness check fires, NT8 writes STALE back, and
ZERO orders are submitted to Rithmic.

This script verifies:
  1. Heartbeat is fresh (strategy is alive on the right chart)
  2. NT8 reads our pending.txt with 10 lines (new format with created_at)
  3. NT8's v9 staleness logic correctly rejects out-of-zone signals
  4. NT8's v9 staleness logic correctly rejects too-old signals
  5. The filled.txt round-trip completes within reasonable time

Run BEFORE any session you want fills from. If both tests pass, you can
trust the bridge for tonight's session.

Usage:
    python tests/verify_live_handshake.py
    python tests/verify_live_handshake.py MES   # test MES side instead
"""

import os
import sys
import time
import uuid

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

import config
from data.nt8_reader import get_candles, get_candles_mes, is_bridge_connected, is_mes_bridge_connected


SHARED_DIR  = os.path.join(config.BASE_DIR, "shared")
SIGNALS_DIR = os.path.join(SHARED_DIR, "signals")


def _fail(msg):
    print("\n  [FAIL] " + msg)
    sys.exit(1)


def _ok(msg):
    print("  [OK]   " + msg)


def _info(msg):
    print("  [INFO] " + msg)


def _check_heartbeat(instrument):
    """Strategy must have written its per-instrument heartbeat within 2 min."""
    path = os.path.join(SIGNALS_DIR, "strategy_heartbeat_%s.txt" % instrument)
    if not os.path.exists(path):
        _fail("Heartbeat file missing: %s -- is NinjaKingStrategy enabled on the %s chart?" %
              (path, instrument))
    age = time.time() - os.path.getmtime(path)
    if age > 120:
        _fail("Heartbeat is %.0fs old (>120s) -- strategy is not running on %s" %
              (age, instrument))
    _ok("Heartbeat fresh (%.0fs old) on %s chart" % (age, instrument))


def _check_position_flat(instrument):
    """Strategy must be flat -- it only polls pending.txt when fully flat."""
    state_path = os.path.join(SHARED_DIR, "account", "state_%s.txt" % instrument)
    if not os.path.exists(state_path):
        _fail("state_%s.txt not found -- is the strategy running?" % instrument)
    with open(state_path) as f:
        text = f.read()
    if "direction=FLAT" not in text and "direction=NONE" not in text:
        _fail("Position not flat on %s -- skip test until between sessions:\n%s" %
              (instrument, text[:300]))
    _ok("Position flat on %s" % instrument)


def _get_current_price(instrument):
    df = get_candles("M5", 5) if instrument == "MNQ" else get_candles_mes("M5", 5)
    if df is None or df.empty:
        _fail("No M5 candles available for %s -- check NT8 bridge" % instrument)
    price = float(df.iloc[-1]["close"])
    if price <= 0:
        _fail("Bad price reading: %.2f" % price)
    _ok("Current %s price: %.2f" % (instrument, price))
    return price


def _clear_old_files(instrument="MNQ"):
    """Wipe any leftover handshake artifacts so we read a clean response.
    v12: per-instrument pending paths (matches signal_writer.py and v12 .cs)."""
    inst = instrument.upper()
    names = (
        "pending_%s.txt" % inst,
        "pending_%s.txt.lock" % inst,
        "pending.txt",        # legacy — remove if a stale v10/v11 one is around
        "pending.txt.lock",
        "filled.txt",
    )
    for name in names:
        path = os.path.join(SIGNALS_DIR, name)
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError as e:
            _info("Could not remove %s: %s" % (name, str(e)))


def _write_pending(signal_id, direction, contracts, entry, stop, tp1, tp2, tp3,
                   instrument, created_at_epoch):
    """v12: write to pending_<INST>.txt so NinjaKingStrategy v12 actually reads it."""
    payload = "\n".join([
        signal_id, direction, str(contracts),
        "%.2f" % entry, "%.2f" % stop,
        "%.2f" % tp1, "%.2f" % tp2, "%.2f" % tp3,
        instrument, str(int(created_at_epoch)),
    ])
    pending = os.path.join(SIGNALS_DIR, "pending_%s.txt" % instrument.upper())
    tmp     = pending + ".tmp"
    with open(tmp, "w") as f:
        f.write(payload)
    os.replace(tmp, pending)


def _await_filled(signal_id, timeout_secs=20.0):
    """Poll filled.txt for a matching signal_id ack. Returns (status, detail)."""
    filled = os.path.join(SIGNALS_DIR, "filled.txt")
    deadline = time.time() + timeout_secs
    while time.time() < deadline:
        if os.path.exists(filled):
            try:
                with open(filled) as f:
                    lines = f.read().strip().splitlines()
            except Exception:
                time.sleep(0.2)
                continue
            if len(lines) >= 2 and lines[1].strip() == signal_id:
                status = lines[0].strip()
                detail = lines[2].strip() if len(lines) > 2 else ""
                return status, detail
        time.sleep(0.2)
    return None, None


def test_price_proximity_rejection(instrument, current_price):
    """
    Test 1 (STALE_PRICE): write a signal with entry 100pts away from current.
    NT8 v9 should reject because gap > max(20, stop*0.5).
    """
    print("\n--- TEST 1: STALE_PRICE rejection ---")
    sid = "NK_VERIFY_%s" % uuid.uuid4().hex[:12].upper()

    # Entry 100pts BELOW current -- a LONG here would be massively chasing.
    # Stop 20pts below entry, TP1 30pts above entry. Stop distance = 20pt.
    # Tolerance = max(20, 10) = 20pt floor.
    # Gap = abs(current - entry) = 100pt >> 20pt tolerance -> rejection.
    entry  = current_price - 100.0
    stop   = entry - 20.0
    tp1    = entry + 30.0
    tp2    = entry + 60.0
    tp3    = entry + 100.0
    now    = int(time.time())

    _clear_old_files(instrument)
    _write_pending(sid, "LONG", 1, entry, stop, tp1, tp2, tp3, instrument, now)
    _info("Wrote pending_%s.txt -- sid=%s entry=%.2f (current=%.2f gap=100pt)" %
          (instrument, sid, entry, current_price))

    status, detail = _await_filled(sid, timeout_secs=120.0)
    if status is None:
        _fail("No ack from NT8 within 120s -- strategy is not reading pending_<INST>.txt. "
              "v12: check NT8 Output for 'poll timer (1500ms) started' line and verify "
              "the strategy is enabled on the chart in real-time (not historical) mode.")

    if status != "STALE":
        _fail("Expected STALE, got status=%s detail=%s -- v9 staleness guard NOT active. "
              "Did the recompile take? Check version string in NT8 Output." %
              (status, detail))

    if "STALE_PRICE" not in detail:
        _fail("Got STALE but wrong reason: %s -- expected STALE_PRICE" % detail)

    _ok("NT8 rejected with STALE_PRICE: %s" % detail)
    _clear_old_files(instrument)


def test_signal_age_rejection(instrument, current_price):
    """
    Test 2 (STALE_AGE): write a signal with created_at 90s in the past.
    NT8 v9 should reject because age > 45s, even with price in zone.
    """
    print("\n--- TEST 2: STALE_AGE rejection ---")
    sid = "NK_VERIFY_%s" % uuid.uuid4().hex[:12].upper()

    # Entry near current price (would pass proximity), but timestamp is old.
    entry  = current_price
    stop   = current_price - 20.0
    tp1    = current_price + 30.0
    tp2    = current_price + 60.0
    tp3    = current_price + 100.0
    old_ts = int(time.time()) - 90   # 90 seconds in the past

    _clear_old_files(instrument)
    _write_pending(sid, "LONG", 1, entry, stop, tp1, tp2, tp3, instrument, old_ts)
    _info("Wrote pending_%s.txt -- sid=%s created_at=90s ago (entry in zone)" %
          (instrument, sid))

    status, detail = _await_filled(sid, timeout_secs=120.0)
    if status is None:
        _fail("No ack from NT8 within 120s -- strategy may not be polling. v12: see test 1 message.")

    if status != "STALE":
        _fail("Expected STALE, got status=%s detail=%s -- age guard not firing" %
              (status, detail))

    if "STALE_AGE" not in detail:
        _fail("Got STALE but wrong reason: %s -- expected STALE_AGE" % detail)

    _ok("NT8 rejected with STALE_AGE: %s" % detail)
    _clear_old_files(instrument)


def main():
    instrument = sys.argv[1].upper() if len(sys.argv) > 1 else "MNQ"
    if instrument not in ("MNQ", "MES"):
        print("Usage: python tests/verify_live_handshake.py [MNQ|MES]")
        sys.exit(2)

    print("=" * 64)
    print("  NinjaKing Bridge Handshake Verifier (zero-trade dry-run)")
    print("  Instrument: %s" % instrument)
    print("=" * 64)

    # Pre-flight checks
    print("\n--- Pre-flight ---")
    _check_heartbeat(instrument)
    _check_position_flat(instrument)
    if instrument == "MNQ":
        if not is_bridge_connected():
            _fail("MNQ bridge not connected -- check NinjaKingBridge indicator on MNQ chart")
        _ok("MNQ bridge connected")
    else:
        if not is_mes_bridge_connected():
            _fail("MES bridge not connected -- check NinjaKingBridge indicator on MES chart")
        _ok("MES bridge connected")

    price = _get_current_price(instrument)

    test_price_proximity_rejection(instrument, price)
    test_signal_age_rejection(instrument, price)

    print("\n" + "=" * 64)
    print("  ALL HANDSHAKE TESTS PASSED -- bridge is safe for live trading")
    print("=" * 64)


if __name__ == "__main__":
    main()
