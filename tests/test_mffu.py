"""
NinjaKing TradeDay Compliance Tests
Validates all TradeDay FastPass EOD $50k rule enforcement.
Run: python tests/test_mffu.py
"""

import sys
import os
from datetime import datetime

import pytz

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

EASTERN = pytz.timezone("America/New_York")

results = []


def check(label, passed, detail=""):
    status = "  OK  " if passed else " FAIL "
    marker = "[%s]" % status
    line   = "%s %s" % (marker, label)
    if detail:
        line += " -- %s" % detail
    print(line)
    results.append((label, passed, detail))
    return passed


def section(title):
    print("")
    print("  " + title)
    print("  " + "-" * len(title))


def run_all():
    print("")
    print("  N I N J A K I N G")
    print("  TradeDay Compliance Rule Tests")
    print("  ===============================")

    from config import (
        DB_PATH, MFFU_DAILY_LOSS_HARD_STOP, MFFU_MAX_EOD_DD,
        MFFU_PROFIT_TARGET, MFFU_CONSISTENCY_ABS_CAP,
        ACCOUNT_BALANCE,
    )
    from execution.mffu_compliance import MFFUCompliance

    # ------------------------------------------------------------------
    # TEST 1: Daily Loss Limit
    # ------------------------------------------------------------------
    section("TEST 1 -- Daily Loss Limit")

    try:
        c = MFFUCompliance(db_path=DB_PATH)
        c.daily_pnl = 0.0
        check("No loss allows trading", c.check_daily_loss(), "daily_pnl=0")

        c.daily_pnl = -(MFFU_DAILY_LOSS_HARD_STOP - 1)
        check("$1 below hard stop still allows trading",
              c.check_daily_loss(), "daily_pnl=$%.0f" % c.daily_pnl)

        c.daily_pnl = -MFFU_DAILY_LOSS_HARD_STOP
        check("At hard stop blocks trading",
              not c.check_daily_loss(), "daily_pnl=$%.0f" % c.daily_pnl)

        c.daily_pnl = -(MFFU_DAILY_LOSS_HARD_STOP + 100)
        check("Beyond hard stop blocks trading",
              not c.check_daily_loss(), "daily_pnl=$%.0f" % c.daily_pnl)
    except Exception as e:
        check("Daily loss limit tests", False, str(e))

    # ------------------------------------------------------------------
    # TEST 2: EOD Drawdown Check
    # ------------------------------------------------------------------
    section("TEST 2 -- EOD Drawdown Check")

    try:
        c = MFFUCompliance(db_path=DB_PATH)
        c.eod_dd_floor = ACCOUNT_BALANCE - MFFU_MAX_EOD_DD
        c.eval_total_pnl = 0.0
        check("Full headroom allows trading",
              c.check_eod_drawdown(), "floor=$%.0f" % c.eod_dd_floor)

        # Push balance toward floor
        c.eval_total_pnl = -(MFFU_MAX_EOD_DD - 300)
        check("$300 from floor still allows trading",
              c.check_eod_drawdown(),
              "headroom=$%.0f" % (c.starting_balance + c.eval_total_pnl - c.eod_dd_floor))

        c.eval_total_pnl = -(MFFU_MAX_EOD_DD - 100)
        check("$100 from floor blocks trading",
              not c.check_eod_drawdown(),
              "headroom=$%.0f" % (c.starting_balance + c.eval_total_pnl - c.eod_dd_floor))
    except Exception as e:
        check("EOD DD check tests", False, str(e))

    # ------------------------------------------------------------------
    # TEST 3: Consistency Rule
    # ------------------------------------------------------------------
    section("TEST 3 -- Consistency Rule (45%% TradeDay Cap)")

    try:
        c = MFFUCompliance(db_path=DB_PATH)

        c.daily_pnl      = 0.0
        c.eval_total_pnl = 0.0
        allowed, level = c.check_consistency_rule()
        check("Zero profit -- allowed, no level", allowed and level is None,
              "allowed=%s level=%s" % (allowed, level))

        # eval_total_pnl much larger to avoid dynamic rule triggering
        c.eval_total_pnl = 5000.0
        c.daily_pnl      = MFFU_CONSISTENCY_ABS_CAP * 0.79  # 1185 / 5000 = 23.7%
        allowed, level = c.check_consistency_rule()
        check("At 79%% of abs cap -- allowed, no level",
              allowed and level is None,
              "daily=%.0f level=%s" % (c.daily_pnl, level))

        c.daily_pnl = MFFU_CONSISTENCY_ABS_CAP * 0.82
        allowed, level = c.check_consistency_rule()
        check("At 82%% of abs cap -- WARN",
              allowed and level == "WARN",
              "daily=%.0f level=%s" % (c.daily_pnl, level))

        c.daily_pnl = MFFU_CONSISTENCY_ABS_CAP * 0.91
        allowed, level = c.check_consistency_rule()
        check("At 91%% of abs cap -- REDUCE",
              allowed and level == "REDUCE",
              "daily=%.0f level=%s" % (c.daily_pnl, level))

        c.daily_pnl = MFFU_CONSISTENCY_ABS_CAP + 1.0
        allowed, level = c.check_consistency_rule()
        check("Above abs cap -- STOP",
              not allowed and level == "STOP",
              "daily=%.0f level=%s" % (c.daily_pnl, level))

        # Dynamic check -- TradeDay thresholds: WARN=35%, REDUCE=40%, STOP=45%
        c.eval_total_pnl = 2000.0
        c.daily_pnl      = 2000.0 * 0.40   # 40% -- REDUCE
        allowed, level = c.check_consistency_rule()
        check("At 40%% of cumulative -- REDUCE (dynamic)",
              allowed and level == "REDUCE",
              "pct=%.0f%% level=%s" % (c.daily_pnl / c.eval_total_pnl * 100, level))

        c.daily_pnl = 2000.0 * 0.46         # 46% -- STOP (TradeDay cap is 45%)
        allowed, level = c.check_consistency_rule()
        check("At 46%% of cumulative -- STOP (dynamic)",
              not allowed and level == "STOP",
              "pct=%.0f%% level=%s" % (c.daily_pnl / c.eval_total_pnl * 100, level))

    except Exception as e:
        check("Consistency rule tests", False, str(e))

    # ------------------------------------------------------------------
    # TEST 4: Profit Target
    # ------------------------------------------------------------------
    section("TEST 4 -- Profit Target")

    try:
        c = MFFUCompliance(db_path=DB_PATH)
        c.eval_total_pnl = 0.0
        at, near, rem = c.check_profit_target()
        check("No profit -- not at/near target", not at and not near,
              "remaining=$%.0f" % rem)

        c.eval_total_pnl = MFFU_PROFIT_TARGET - 150
        at, near, rem = c.check_profit_target()
        check("$150 from target -- near_target=True",
              not at and near, "remaining=$%.0f" % rem)

        c.eval_total_pnl = MFFU_PROFIT_TARGET
        at, near, rem = c.check_profit_target()
        check("At target -- at_target=True",
              at, "remaining=$%.0f" % rem)

    except Exception as e:
        check("Profit target tests", False, str(e))

    # ------------------------------------------------------------------
    # TEST 5: Force Close Time
    # ------------------------------------------------------------------
    section("TEST 5 -- Flat Close Time (4:30 PM ET)")

    try:
        from config import MFFU_FLAT_CLOSE_HOUR, MFFU_FLAT_CLOSE_MINUTE
        c = MFFUCompliance(db_path=DB_PATH)

        # Verify config values match TradeDay 4:30 PM requirement
        check("Flat close hour is 16 (4 PM)", MFFU_FLAT_CLOSE_HOUR == 16,
              "hour=%d" % MFFU_FLAT_CLOSE_HOUR)
        check("Flat close minute is 30 (4:30 PM ET)", MFFU_FLAT_CLOSE_MINUTE == 30,
              "minute=%d" % MFFU_FLAT_CLOSE_MINUTE)

        # check_all returns False at flat close
        c.flat_close_hour   = 0   # Force midnight = always flat close
        c.flat_close_minute = 0
        can_trade, msg, mult = c.check_all()
        check("check_all returns FLAT_CLOSE at force time",
              not can_trade and "FLAT_CLOSE" in msg,
              "msg=%s" % msg[:40])

    except Exception as e:
        check("Flat close time tests", False, str(e))

    # ------------------------------------------------------------------
    # TEST 6: Position Limit (via config check)
    # ------------------------------------------------------------------
    section("TEST 6 -- Position Limit Config")

    try:
        from config import MAX_OPEN_POSITIONS
        check("Max open positions is 3", MAX_OPEN_POSITIONS == 3,
              "max=%d" % MAX_OPEN_POSITIONS)
    except Exception as e:
        check("Position limit config", False, str(e))

    # ------------------------------------------------------------------
    # TEST 7: End Session
    # ------------------------------------------------------------------
    section("TEST 7 -- End Session State Update")

    try:
        c = MFFUCompliance(db_path=DB_PATH)
        c.daily_pnl       = 500.0
        c.eval_total_pnl  = 500.0
        c.eod_dd_floor    = ACCOUNT_BALANCE - MFFU_MAX_EOD_DD
        days_before       = c.eval_days_traded

        c.end_session()

        check("end_session increments days_traded",
              c.eval_days_traded == days_before + 1,
              "days=%d" % c.eval_days_traded)
        check("end_session resets daily_pnl to 0",
              c.daily_pnl == 0.0, "daily_pnl=%.2f" % c.daily_pnl)
        check("end_session raises EOD floor on profit",
              c.eod_dd_floor >= ACCOUNT_BALANCE + 500 - MFFU_MAX_EOD_DD,
              "floor=$%.0f" % c.eod_dd_floor)

    except Exception as e:
        check("End session tests", False, str(e))

    # ------------------------------------------------------------------
    # TEST 8: check_all integration
    # ------------------------------------------------------------------
    section("TEST 8 -- check_all Integration")

    try:
        c = MFFUCompliance(db_path=DB_PATH)
        c.flat_close_hour   = 16
        c.flat_close_minute = 0
        c.daily_pnl         = 0.0
        c.eval_total_pnl    = 0.0

        can_trade, msg, mult = c.check_all()
        check("check_all allows trading in clean state",
              can_trade or "FLAT_CLOSE" in msg,
              "can_trade=%s msg=%s" % (can_trade, msg[:50]))

    except Exception as e:
        check("check_all integration", False, str(e))

    # ------------------------------------------------------------------
    # SUMMARY
    # ------------------------------------------------------------------
    print("")
    print("  " + "=" * 40)
    total  = len(results)
    passed = sum(1 for _, ok, _ in results if ok)
    failed = total - passed

    print("  Results: %d/%d passed" % (passed, total))

    if failed:
        print("")
        print("  FAILED checks:")
        for label, ok, detail in results:
            if not ok:
                print("    [FAIL] %s" % label)
                if detail:
                    print("           %s" % detail)
        print("")
        sys.exit(1)
    else:
        print("")
        print("  All TradeDay compliance tests passed.")
        print("")


if __name__ == "__main__":
    run_all()
