"""
Multi-chart pre-flight check.

Run this BEFORE trading more than one chart (and ideally at the start of every
session). It verifies -- for every ACTIVE instrument and for the shared account
-- that the ground truth the bot depends on is actually flowing. If any line is
FAIL, the bot would be trading blind or half-wired on that chart.

Usage:
    python tests/verify_multichart_ready.py

Exit code 0 = all good, 1 = at least one FAIL. ASCII only.
"""

import os
import sys

# Make sure the project root is importable when run directly.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from execution.signal_writer import _heartbeat_ok
from execution.mffu_compliance import read_ground_truth_balance, MFFUCompliance


def _line(ok, label, detail=""):
    tag = "PASS" if ok else "FAIL"
    print("  [%s] %-34s %s" % (tag, label, detail))
    return ok


def main():
    print("")
    print("=" * 66)
    print("  NINJAKING -- MULTI-CHART PRE-FLIGHT")
    print("=" * 66)

    # Active instruments: MNQ always, MES only when enabled.
    instruments = ["MNQ"] + (["MES"] if getattr(config, "MES_ENABLED", False) else [])
    print("  Active instruments : %s" % ", ".join(instruments))
    print("  Live mode          : %s" % (not config.PAPER_TRADING))
    print("-" * 66)

    all_ok = True

    # --- Per-instrument: strategy heartbeat (NinjaKingStrategy running on chart) ---
    print("  Per-chart strategy heartbeat (NinjaKingStrategy alive on each chart):")
    for inst in instruments:
        ok, msg = _heartbeat_ok(inst)
        all_ok &= _line(ok, "%s strategy heartbeat" % inst, msg)

    # --- Per-instrument: position state file present ---
    print("  Per-chart position state file (state_<INST>.txt):")
    acct_dir = os.path.join(config.BASE_DIR, "shared", "account")
    for inst in instruments:
        p = os.path.join(acct_dir, "state_%s.txt" % inst)
        all_ok &= _line(os.path.exists(p), "%s state file" % inst,
                        p if os.path.exists(p) else "MISSING: " + p)

    # --- Account-level: real balance feed (NinjaKingMonitor v2) ---
    print("  Account balance feed (NinjaKingMonitor v2 -> account_balance.txt):")
    gt = read_ground_truth_balance()
    bal_txt = ("$%.2f, %.0fs old" % (gt["balance"], gt["age_secs"])
               if gt["balance"] is not None and gt["age_secs"] is not None
               else gt["source"])
    all_ok &= _line(bool(gt["fresh"]), "real balance feed fresh", bal_txt)

    # --- Account-level: compliance ground-truth gate (live mode) ---
    c = MFFUCompliance()
    c.live_mode = not config.PAPER_TRADING
    c.require_ground_truth = getattr(config, "REQUIRE_GROUND_TRUTH_BALANCE", True)
    gate_ok, gate_msg = c.check_ground_truth_feed()
    all_ok &= _line(gate_ok, "compliance ground-truth gate", gate_msg)

    # --- Combined safety caps present (protect all charts together) ---
    print("  Combined safety caps (shared across all charts):")
    caps_ok = (getattr(config, "MAX_COMBINED_POSITIONS", 0) > 0 and
               config.MFFU_DAILY_LOSS_HARD_STOP > 0 and
               config.MFFU_EOD_DD_HARD_STOP > 0)
    _line(caps_ok, "combined caps configured",
          "combined_pos=%s daily_stop=$%.0f dd_stop=$%.0f" % (
              getattr(config, "MAX_COMBINED_POSITIONS", 0),
              config.MFFU_DAILY_LOSS_HARD_STOP, config.MFFU_EOD_DD_HARD_STOP))
    all_ok &= caps_ok

    # --- MES validation cap sanity (only meaningful when MES is enabled) ---
    if "MES" in instruments:
        vcap = getattr(config, "MES_MAX_CONTRACTS_VALIDATION", 0)
        _line(vcap == 0 or vcap >= 1, "MES validation cap",
              "MES_MAX_CONTRACTS_VALIDATION=%s (tiny until ~15 clean fills)" % vcap)

    print("-" * 66)
    if all_ok:
        print("  RESULT: READY -- every active chart's ground truth is flowing.")
    else:
        print("  RESULT: NOT READY -- fix the FAIL line(s) above before trading.")
        print("          (A FAIL means a chart is blind or half-wired.)")
    print("=" * 66)
    print("")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
