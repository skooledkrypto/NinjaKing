"""
NT8 Bridge Timeout / Staleness Tests
------------------------------------
Simulates the exact 2026-06-22 03:10 scenario: a GO signal written, NT8
slow to ack. Verifies items 1 (new 30s sync timeout), 2 (staleness guard),
3 (async fill-poll) work together.

A Python "FakeNT8" thread plays the role of the .cs strategy: it reads
pending.txt, sleeps a configurable delay, applies the SAME freshness
rule the C# code applies (via the shared check_signal_freshness helper),
and writes filled.txt with FILLED or STALE.

To keep test runtime under 30 seconds, we override the production timeouts
with shorter values via TEST_* constants. The BEHAVIOR being verified is
identical -- the C# bridge uses MAX_SIGNAL_AGE_SECS=45 and the Python sync
timeout uses NT8_ACK_TIMEOUT_SECS=30 in live config.

Run with:  python -m pytest tests/test_bridge_timeout.py -v
Or:        python tests/test_bridge_timeout.py
"""

import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

# Make project root importable
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

import config
from execution import signal_writer
from execution import nt8_bridge
from execution.nt8_bridge import check_signal_freshness


# Test-only timing -- scaled down from production so the suite runs fast.
# The behaviors verified here are unchanged at production scale.
TEST_SYNC_TIMEOUT_SECS  = 3.0    # Python sync wait before PENDING_NT8
TEST_MAX_AGE_SECS       = 5.0    # FakeNT8 rejects signals older than this
TEST_PROXIMITY_FLOOR_PTS= 20.0   # Same as production -- proximity is pt-based
TEST_POLL_SECS          = 5.0    # Async poll budget after sync timeout


def _read_pending(signals_dir, instrument="MNQ"):
    """Read pending_<INST>.txt and return parsed dict, or None if missing.
    v12: per-instrument path matches signal_writer.py and v12 .cs."""
    path = os.path.join(signals_dir, "pending_%s.txt" % instrument.upper())
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r") as f:
            lines = f.read().strip().splitlines()
    except Exception:
        return None
    if len(lines) < 10:
        return None
    return {
        "signal_id":      lines[0].strip(),
        "direction":      lines[1].strip(),
        "contracts":      int(lines[2].strip()),
        "entry_price":    float(lines[3].strip()),
        "stop_loss":      float(lines[4].strip()),
        "tp1":            float(lines[5].strip()),
        "tp2":            float(lines[6].strip()),
        "tp3":            float(lines[7].strip()),
        "instrument":     lines[8].strip(),
        "created_at":     int(lines[9].strip()),
    }


def _write_filled(signals_dir, status, signal_id, detail):
    """Write filled.txt as the C# strategy would."""
    path = os.path.join(signals_dir, "filled.txt")
    content = "%s\n%s\n%s\n%s" % (
        status, signal_id, detail,
        time.strftime("%Y-%m-%d %H:%M:%S"))
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(content)
    os.replace(tmp, path)


class FakeNT8(threading.Thread):
    """
    Plays the role of NinjaKingStrategy.cs for one signal.

    Sleeps `pickup_delay`, reads pending.txt, applies the SAME freshness
    rule the .cs code applies, and writes filled.txt with FILLED or STALE.
    """

    def __init__(self, signals_dir, pickup_delay, simulated_fill_price,
                 current_price_at_pickup):
        super().__init__(daemon=True, name="FakeNT8")
        self.signals_dir          = signals_dir
        self.pickup_delay         = pickup_delay
        self.simulated_fill_price = simulated_fill_price
        self.current_price        = current_price_at_pickup
        self.last_status          = None
        self.last_detail          = None
        self.processed_signal     = None

    def run(self):
        time.sleep(self.pickup_delay)
        parsed = _read_pending(self.signals_dir)
        if parsed is None:
            return
        self.processed_signal = parsed

        # Mirror C# ExecuteSignal staleness check exactly
        age_secs  = time.time() - parsed["created_at"]
        stop_dist = abs(parsed["entry_price"] - parsed["stop_loss"])
        ok, reason = check_signal_freshness(
            signal_age_secs     = age_secs,
            current_price       = self.current_price,
            intended_entry      = parsed["entry_price"],
            stop_distance       = stop_dist,
            max_age_secs        = TEST_MAX_AGE_SECS,
            proximity_floor_pts = TEST_PROXIMITY_FLOOR_PTS,
        )

        if not ok:
            self.last_status = "STALE"
            self.last_detail = reason
            _write_filled(self.signals_dir, "STALE", parsed["signal_id"], reason)
            return

        # Remove pending_<INST>.txt to mirror the .lock-then-delete the C# does on claim
        try:
            os.remove(os.path.join(self.signals_dir,
                                   "pending_%s.txt" % parsed.get("instrument", "MNQ").upper()))
        except OSError:
            pass

        self.last_status = "FILLED"
        self.last_detail = "%.2f" % self.simulated_fill_price
        _write_filled(self.signals_dir, "FILLED", parsed["signal_id"],
                      "%.2f" % self.simulated_fill_price)


class BridgeTimeoutTests(unittest.TestCase):

    def setUp(self):
        # Per-test temp shared dir so we never touch the live tree
        self.tmp = tempfile.mkdtemp(prefix="nktest_")
        self.signals_dir = os.path.join(self.tmp, "shared", "signals")
        os.makedirs(self.signals_dir, exist_ok=True)
        os.makedirs(os.path.join(self.tmp, "shared", "account"), exist_ok=True)

        # Pre-fresh heartbeat so signal_writer doesn't reject pre-flight
        for inst in ("MNQ", "MES"):
            hb = os.path.join(self.signals_dir, "strategy_heartbeat_%s.txt" % inst)
            with open(hb, "w") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "|ENABLED|" + inst)

        # Redirect signal_writer's shared-dir lookup at the tmp tree
        self._orig_shared_dir = signal_writer._shared_dir
        signal_writer._shared_dir = lambda: os.path.join(self.tmp, "shared")

        # Cap the sync wait so tests don't take 30s each
        self._orig_sync_timeout = config.NT8_ACK_TIMEOUT_SECS
        config.NT8_ACK_TIMEOUT_SECS = TEST_SYNC_TIMEOUT_SECS

        # Clear bridge state between tests
        with nt8_bridge._lock:
            nt8_bridge._outstanding.clear()
        with nt8_bridge._fills_lock:
            nt8_bridge._pending_fills.clear()

    def tearDown(self):
        signal_writer._shared_dir = self._orig_shared_dir
        config.NT8_ACK_TIMEOUT_SECS = self._orig_sync_timeout
        time.sleep(0.2)   # let any stragglers finish before unlinking files
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------------
    # SCENARIO A: NT8 acks within sync budget, price still in zone -> FILL
    # (Models the 03:10 case under the new 30s timeout instead of old 10s.)
    # ------------------------------------------------------------------
    def test_scenario_A_late_ack_within_sync_budget_fills(self):
        # Pick up at 2.0s (under 3s sync timeout)
        fake = FakeNT8(self.signals_dir, pickup_delay=2.0,
                       simulated_fill_price=30591.75,
                       current_price_at_pickup=30591.75)
        fake.start()

        result = signal_writer.write_signal(
            direction    = "LONG",
            contracts    = 2,
            entry_price  = 30591.75,
            stop_loss    = 30571.75,
            tp1          = 30621.75,
            tp2          = 30651.75,
            tp3          = 30691.75,
            paper_trading= False,
            instrument   = "MNQ",
            atr_m5       = 12.0,
        )
        fake.join(timeout=10.0)

        self.assertEqual(result["status"], "FILLED",
            "Sync wait should have caught the late ack within budget. "
            "Got: %s -- %s" % (result.get("status"), result.get("error")))
        self.assertAlmostEqual(result["fill_price"], 30591.75, places=2)
        self.assertEqual(fake.last_status, "FILLED")

    # ------------------------------------------------------------------
    # SCENARIO B: NT8 takes too long AND price has run past the FVG.
    # Sync wait expires -> async poll engages -> NT8 picks up after timeout
    # -> staleness guard rejects -> on_rejected fires, NO fill claimed.
    # ------------------------------------------------------------------
    def test_scenario_B_stale_price_rejected_by_nt8(self):
        # Pick up at 4s (after 3s sync timeout, within 5s age limit).
        # Price has run to entry+50pts -- well outside 20pt floor.
        fake = FakeNT8(self.signals_dir, pickup_delay=4.0,
                       simulated_fill_price=30641.75,
                       current_price_at_pickup=30641.75)
        fake.start()

        callbacks = {"filled": [], "rejected": [], "expired": []}
        cb_event  = threading.Event()

        def on_filled(sid, fp):
            callbacks["filled"].append((sid, fp))
            cb_event.set()

        def on_rejected(sid, detail):
            callbacks["rejected"].append((sid, detail))
            cb_event.set()

        def on_expired(sid, detail):
            callbacks["expired"].append((sid, detail))
            cb_event.set()

        result = signal_writer.write_signal(
            direction    = "LONG",
            contracts    = 2,
            entry_price  = 30591.75,
            stop_loss    = 30571.75,
            tp1          = 30621.75,
            tp2          = 30651.75,
            tp3          = 30691.75,
            paper_trading= False,
            instrument   = "MNQ",
            atr_m5       = 12.0,
        )

        self.assertEqual(result["status"], "PENDING_NT8",
            "Sync wait should have timed out before NT8's late pickup. "
            "Got: %s" % result.get("status"))
        self.assertTrue(result.get("timed_out"))

        nt8_bridge.register_pending(
            signal_id   = result["signal_id"],
            fingerprint = ("MNQ", "LONG", 30591),
            instr       = "MNQ",
            signals_dir = self.signals_dir,
            poll_secs   = TEST_POLL_SECS,
            on_filled   = on_filled,
            on_rejected = on_rejected,
            on_expired  = on_expired,
        )

        triggered = cb_event.wait(timeout=10.0)
        self.assertTrue(triggered, "Async poller did not resolve in 10s")

        # No FILL, exactly one reject containing STALE
        self.assertEqual(len(callbacks["filled"]), 0,
            "Trade must NOT fill when price has run past entry zone")
        self.assertEqual(len(callbacks["rejected"]), 1,
            "Expected exactly one rejection callback")
        self.assertEqual(len(callbacks["expired"]), 0)
        self.assertIn("STALE", callbacks["rejected"][0][1])
        self.assertEqual(fake.last_status, "STALE")

    # ------------------------------------------------------------------
    # SCENARIO C: NT8 picks up late but price is STILL in zone.
    # Demonstrates that item 3 (async poll) recovers a real trade the old
    # 10s timeout would have lost.
    # ------------------------------------------------------------------
    def test_scenario_C_late_pickup_still_in_zone_fills_async(self):
        # Pick up at 4s (after sync timeout) but price drift only +8pts
        fake = FakeNT8(self.signals_dir, pickup_delay=4.0,
                       simulated_fill_price=30599.75,
                       current_price_at_pickup=30599.75)
        fake.start()

        callbacks = {"filled": [], "rejected": [], "expired": []}
        cb_event  = threading.Event()

        def on_filled(sid, fp):
            callbacks["filled"].append((sid, fp))
            cb_event.set()

        def on_rejected(sid, detail):
            callbacks["rejected"].append((sid, detail))
            cb_event.set()

        def on_expired(sid, detail):
            callbacks["expired"].append((sid, detail))
            cb_event.set()

        result = signal_writer.write_signal(
            direction    = "LONG",
            contracts    = 2,
            entry_price  = 30591.75,
            stop_loss    = 30571.75,
            tp1          = 30621.75,
            tp2          = 30651.75,
            tp3          = 30691.75,
            paper_trading= False,
            instrument   = "MNQ",
            atr_m5       = 12.0,
        )

        self.assertEqual(result["status"], "PENDING_NT8")

        nt8_bridge.register_pending(
            signal_id   = result["signal_id"],
            fingerprint = ("MNQ", "LONG", 30591),
            instr       = "MNQ",
            signals_dir = self.signals_dir,
            poll_secs   = TEST_POLL_SECS,
            on_filled   = on_filled,
            on_rejected = on_rejected,
            on_expired  = on_expired,
        )

        triggered = cb_event.wait(timeout=10.0)
        self.assertTrue(triggered)

        self.assertEqual(len(callbacks["filled"]), 1,
            "Async poll should have caught the late fill")
        self.assertEqual(len(callbacks["rejected"]), 0)
        self.assertAlmostEqual(callbacks["filled"][0][1], 30599.75, places=2)

    # ------------------------------------------------------------------
    # UNIT TESTS for the shared freshness helper -- same logic the .cs
    # ExecuteSignal uses. Guards both sides of the bridge.
    # ------------------------------------------------------------------
    def test_freshness_fresh_signal_in_zone_accepted(self):
        ok, _ = check_signal_freshness(10.0, 30591.75, 30591.75, 20.0,
                                       45.0, 20.0)
        self.assertTrue(ok)

    def test_freshness_age_over_max_rejected(self):
        ok, reason = check_signal_freshness(50.0, 30591.75, 30591.75, 20.0,
                                            45.0, 20.0)
        self.assertFalse(ok)
        self.assertIn("age", reason)

    def test_freshness_price_outside_floor_rejected(self):
        # 25pt gap with 20pt floor and 10pt half-stop -> reject
        ok, reason = check_signal_freshness(5.0, 30616.75, 30591.75, 20.0,
                                            45.0, 20.0)
        self.assertFalse(ok)
        self.assertIn("gap", reason)

    def test_freshness_tolerance_scales_with_stop_distance(self):
        # 50pt stop -> tolerance = max(20, 25) = 25pt. 24pt gap should pass.
        ok, _ = check_signal_freshness(5.0, 30615.75, 30591.75, 50.0,
                                       45.0, 20.0)
        self.assertTrue(ok, "24pt gap with 50pt stop should be within tolerance")
        # 26pt gap with same 50pt stop -> reject
        ok2, _ = check_signal_freshness(5.0, 30617.75, 30591.75, 50.0,
                                        45.0, 20.0)
        self.assertFalse(ok2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
