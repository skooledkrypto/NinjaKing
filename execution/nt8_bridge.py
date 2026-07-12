"""
NT8 Bridge Coordinator
----------------------
Handles the async side of the Python <-> NT8 signal handshake.

The flow on a normal signal:
  1. signal_writer writes pending.txt and waits up to NT8_ACK_TIMEOUT_SECS.
  2. NT8 picks up pending.txt, fires market order, writes filled.txt.
  3. signal_writer reads filled.txt synchronously and returns FILLED.

The flow when NT8 is slow (the case that killed our 03:10 GO signal):
  1. signal_writer's sync wait expires before NT8 acks.
  2. signal_writer leaves pending.txt in place (so NT8 can still pick it up)
     and returns status=PENDING_NT8 instead of ERROR.
  3. The caller (start_ninjakng) hands the context to register_pending(),
     which spawns a background thread that polls filled.txt for up to
     NT8_FILL_POLL_SECS more, matching on signal_id.
  4. If NT8 acks with FILLED -> on_filled callback runs (logs trade to DB).
     If NT8 acks with STALE / ERROR -> on_rejected callback runs.
     If neither happens before the deadline -> on_expired callback runs.

Only ONE pending signal is allowed in flight at a time. has_outstanding()
lets signal_writer block new writes while a previous signal is still being
resolved -- prevents writing a fresh pending.txt over one NT8 is about
to consume.

Also exposes check_signal_freshness() -- the SAME staleness rule used in
NinjaKingStrategy.cs. The Python test suite uses this helper to verify
the NT8-side logic without spinning up NinjaTrader.
"""

import logging
import os
import threading
import time

log = logging.getLogger("ninjakng.nt8_bridge")

# Module-level registry of in-flight PENDING_NT8 signals.
# Protected by _lock so the main scan loop and poller threads can't race.
_lock = threading.Lock()
_outstanding = {}   # signal_id -> {fingerprint, instr, started_at}

# Queue of async fills the main loop must hand to trade_manager.
# Poller threads can't touch trade_manager directly (its dict isn't
# thread-safe), so they drop a payload here and the main loop drains it
# at the top of each scan cycle.
_fills_lock = threading.Lock()
_pending_fills = []   # list of dicts: see queue_async_fill() docstring


def queue_async_fill(fill_dict):
    """
    Hand off a PENDING_NT8 fill from a poller thread to the main loop.
    fill_dict shape:
        signal_id, fingerprint, instr, direction, fill_price,
        stop_loss, tp1, tp2, tp3, contracts, signal_source
    """
    with _fills_lock:
        _pending_fills.append(fill_dict)


def drain_async_fills():
    """Return and clear all queued async fills. Called from main loop only."""
    with _fills_lock:
        out = _pending_fills[:]
        _pending_fills.clear()
    return out


def has_outstanding():
    """True if any PENDING_NT8 signal is still being polled."""
    with _lock:
        return len(_outstanding) > 0


def outstanding_ids():
    """Snapshot of in-flight signal ids -- for debug logging."""
    with _lock:
        return list(_outstanding.keys())


def check_signal_freshness(signal_age_secs, current_price, intended_entry,
                           stop_distance, max_age_secs, proximity_floor_pts):
    """
    Shared staleness rule -- mirrored in NinjaKingStrategy.cs ExecuteSignal().

    Returns (ok, reason). ok=True means the signal is still safe to fire.

    Two rejection conditions:
      1. Signal older than max_age_secs (NT8 picked it up too late).
      2. Current price has drifted beyond max(proximity_floor_pts,
         stop_distance * 0.5) from the intended entry -- the FVG entry zone
         has been left behind, a fill here would be a chase.
    """
    if signal_age_secs > max_age_secs:
        return False, "signal age %.1fs > max %.1fs" % (signal_age_secs, max_age_secs)

    # Tolerance scales with the trade's own stop distance: high-ATR setups
    # get a wider acceptance window, but never below the floor.
    tolerance = max(float(proximity_floor_pts), float(stop_distance) * 0.5)
    gap = abs(float(current_price) - float(intended_entry))
    if gap > tolerance:
        return False, "price gap %.2f > tol %.2f (entry=%.2f curr=%.2f)" % (
            gap, tolerance, intended_entry, current_price)

    return True, "fresh"


def register_pending(signal_id, fingerprint, instr, signals_dir,
                     poll_secs, on_filled, on_rejected, on_expired):
    """
    Start a background poller for a PENDING_NT8 signal.

    Polls filled.txt every 500ms for up to poll_secs, matching on signal_id.
    On any terminal status it fires the matching callback exactly once
    and removes itself from the registry. If the deadline passes with no
    ack from NT8, it removes pending.txt (so NT8 doesn't fire it later
    on a dead-stale signal) and calls on_expired.

    Callbacks take (signal_id, detail) and run on the poller thread.
    Caller is responsible for thread-safety of any DB writes they do.
    """
    filled_path  = os.path.join(signals_dir, "filled.txt")
    # v12: per-instrument pending file (matches NinjaKingStrategy v12 read path
    # and signal_writer.py write path). Using bare pending.txt here would leave
    # an expired signal's pending_<INST>.txt on disk after timeout -- NT8 would
    # then process it stale on the next poll and the real order would never
    # fire. instr is required for the same reason signal_writer.py requires it.
    pending_path = os.path.join(signals_dir, "pending_%s.txt" % instr.upper())

    with _lock:
        _outstanding[signal_id] = {
            "fingerprint": fingerprint,
            "instr":       instr,
            "started_at":  time.time(),
        }

    def _poll():
        deadline = time.time() + float(poll_secs)
        log.info("nt8_bridge: async poll started for %s (deadline %.0fs)",
                 signal_id, poll_secs)
        try:
            while time.time() < deadline:
                if os.path.exists(filled_path):
                    try:
                        with open(filled_path, "r", encoding="utf-8") as f:
                            lines = f.read().strip().splitlines()
                    except Exception as e:
                        log.warning("nt8_bridge: filled.txt read failed: %s", str(e))
                        time.sleep(0.5)
                        continue

                    # Only act on a filled.txt whose signal_id matches ours.
                    # Anything else is stale (prior signal) or partial -- ignore.
                    if len(lines) >= 2 and lines[1].strip() == signal_id:
                        status = lines[0].strip().upper()
                        detail = lines[2].strip() if len(lines) > 2 else ""
                        if status == "FILLED":
                            # Detail field carries fill price in normal flow
                            try:
                                fill_price = float(detail)
                            except ValueError:
                                fill_price = 0.0
                            log.info("nt8_bridge: late FILL ack for %s @ %.2f",
                                     signal_id, fill_price)
                            on_filled(signal_id, fill_price)
                        else:
                            # STALE, ERROR, anything else NT8 wrote -- not a fill
                            log.warning("nt8_bridge: late reject for %s status=%s detail=%s",
                                        signal_id, status, detail)
                            on_rejected(signal_id, "%s: %s" % (status, detail))
                        return
                time.sleep(0.5)

            # Deadline passed with no terminal status from NT8.
            # Remove pending.txt so it can never be picked up after this point.
            _force_clear_pending(pending_path)
            log.warning("nt8_bridge: %s expired after %.0fs -- pending.txt cleared",
                        signal_id, poll_secs)
            on_expired(signal_id, "no NT8 ack within %.0fs" % poll_secs)

        finally:
            with _lock:
                _outstanding.pop(signal_id, None)

    t = threading.Thread(target=_poll, daemon=True,
                         name="nt8_poll_" + signal_id[:12])
    t.start()


def _force_clear_pending(pending_path):
    """Best-effort delete of pending.txt and its .lock sibling."""
    for path in (pending_path, pending_path + ".lock"):
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError as e:
            log.warning("nt8_bridge: could not remove %s: %s",
                        os.path.basename(path), str(e))
