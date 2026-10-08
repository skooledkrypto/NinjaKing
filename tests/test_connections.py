"""
NinjaKing Sprint 1 -- Connection and Infrastructure Tests
Run: python tests\test_connections.py
Expected output: all checks passing, NinjaKing Ready
"""

import sys
import os
import time

# Add project root to path so imports work from tests\
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)


# Track results across all checks
results = []


def check(label, passed, detail=""):
    """Record and print a single test result."""
    status = "  OK  " if passed else " FAIL "
    marker = "[%s]" % status
    line = "%s %s" % (marker, label)
    if detail:
        line += " -- %s" % detail
    print(line)
    results.append((label, passed, detail))
    return passed


def section(title):
    print("")
    print("  " + title)
    print("  " + "-" * len(title))


def run_all_tests():
    print("")
    print("  N I N J A K I N G")
    print("  Sprint 1 -- Infrastructure Tests")
    print("  ==================================")

    # ----------------------------------------------------------
    # TEST 1: SQLite database created and readable
    # ----------------------------------------------------------
    section("TEST 1 -- SQLite Database")

    try:
        from config import DB_PATH
        from monitoring.logger import init_db, verify_schema, REQUIRED_TABLES

        # Create the DB (safe to call if it already exists)
        init_db(DB_PATH)
        ok, missing = verify_schema(DB_PATH)

        if ok:
            check(
                "NT8 bridge SQLite database created and readable",
                True,
                "%d/%d tables present at %s" % (
                    len(REQUIRED_TABLES), len(REQUIRED_TABLES), DB_PATH)
            )
        else:
            check(
                "NT8 bridge SQLite database created and readable",
                False,
                "Missing tables: %s" % ", ".join(missing)
            )

    except Exception as e:
        check("NT8 bridge SQLite database created and readable", False, str(e))

    # ----------------------------------------------------------
    # TEST 2: SQLite schema -- all tables present
    # ----------------------------------------------------------
    section("TEST 2 -- SQLite Schema")

    try:
        from config import DB_PATH
        from monitoring.logger import verify_schema, REQUIRED_TABLES

        ok, missing = verify_schema(DB_PATH)
        for table in REQUIRED_TABLES:
            table_ok = table not in missing
            check("Table: %s" % table, table_ok)

    except Exception as e:
        check("SQLite schema verification", False, str(e))

    # ----------------------------------------------------------
    # TEST 3: Anthropic API key valid and responding
    # ----------------------------------------------------------
    section("TEST 3 -- Anthropic API")

    try:
        from config import ANTHROPIC_API_KEY, CLAUDE_MODEL

        if not ANTHROPIC_API_KEY or ANTHROPIC_API_KEY == "your_anthropic_api_key_here":
            check(
                "Anthropic API key valid and responding",
                False,
                "ANTHROPIC_API_KEY not set in .env -- add your key and retry"
            )
        else:
            import anthropic

            client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
            response = client.messages.create(
                model=CLAUDE_MODEL,
                max_tokens=8,
                messages=[{"role": "user", "content": "Reply with the word: OK"}],
            )
            reply = response.content[0].text.strip() if response.content else ""
            check(
                "Anthropic API key valid and responding",
                len(reply) > 0,
                "Model: %s -- Response: %s" % (CLAUDE_MODEL, reply[:20])
            )

    except Exception as e:
        check("Anthropic API key valid and responding", False, str(e)[:80])

    # ----------------------------------------------------------
    # TEST 4: Session filter -- kill zone detection (EST)
    # ----------------------------------------------------------
    section("TEST 4 -- Session Filter (Kill Zone)")

    try:
        from data.session_filter import get_session_info, is_kill_zone_active

        info = get_session_info()

        # Verify the function returns the expected keys
        required_keys = ["time_et", "session", "active", "threshold", "size_multiplier"]
        keys_ok = all(k in info for k in required_keys)

        check(
            "Session filter imported and returning data",
            keys_ok,
            "Time: %s" % info.get("time_et", "?")
        )

        session_val = info.get("session", "?")
        is_valid_session = session_val in (
            "NY_OPEN", "LONDON", "PRE_NY", "AFTERNOON", "INACTIVE"
        )

        check(
            "Session value is valid",
            is_valid_session,
            "Session: %s | Active: %s | Threshold: %s" % (
                session_val,
                info.get("active", "?"),
                info.get("threshold", "?")
            )
        )

        # Verify threshold is 90 (NY/London), 92 (Pre-NY), or 93 (Afternoon)
        threshold = info.get("threshold", 0)
        threshold_ok = threshold in (90, 92, 93)
        check(
            "Confluence threshold correct (90, 92, or 93)",
            threshold_ok,
            "Threshold: %d" % threshold
        )

        # Verify weekend handling
        is_weekend = info.get("is_weekend", False)
        if is_weekend:
            weekend_ok = not info.get("active", True)
            check(
                "Weekend correctly returns INACTIVE",
                weekend_ok,
                "Weekend detected -- no kill zones active"
            )
        else:
            check(
                "Weekday detected (weekend check N/A)",
                True,
                "Weekday: %s" % info.get("weekday", "?")
            )

    except Exception as e:
        check("Session filter returning correct kill zone", False, str(e))

    # ----------------------------------------------------------
    # TEST 5: TradeDay compliance module loading without errors
    # ----------------------------------------------------------
    section("TEST 5 -- TradeDay Compliance Module")

    try:
        from config import DB_PATH
        from execution.mffu_compliance import MFFUCompliance

        compliance = MFFUCompliance(db_path=DB_PATH)

        check(
            "MFFUCompliance class instantiated",
            True,
            "Starting balance: $%.0f" % compliance.starting_balance
        )

        # Verify check_all runs without error
        can_trade, message, size_mult = compliance.check_all()
        check(
            "check_all() runs without error",
            True,
            "can_trade=%s msg=%s size=%.2f" % (can_trade, message, size_mult)
        )

        # Test consistency rule with zero profit (should always allow)
        compliance.daily_pnl = 0.0
        compliance.eval_total_pnl = 0.0
        allowed, level = compliance.check_consistency_rule()
        check(
            "Consistency rule: zero profit allows trading",
            allowed and level is None,
            "allowed=%s level=%s" % (allowed, level)
        )

        # Test consistency rule at 40% of cap (should warn)
        from config import MFFU_CONSISTENCY_ABS_CAP
        compliance.eval_total_pnl = 1000.0
        compliance.daily_pnl = MFFU_CONSISTENCY_ABS_CAP * 0.82  # ~82% of cap
        allowed_warn, level_warn = compliance.check_consistency_rule()
        check(
            "Consistency rule: at 82%% of cap triggers WARN",
            allowed_warn and level_warn == "WARN",
            "allowed=%s level=%s" % (allowed_warn, level_warn)
        )

        # Test consistency rule at 100% of cap (should stop)
        compliance.daily_pnl = MFFU_CONSISTENCY_ABS_CAP + 1.0
        allowed_stop, level_stop = compliance.check_consistency_rule()
        check(
            "Consistency rule: at cap returns STOP",
            not allowed_stop and level_stop == "STOP",
            "allowed=%s level=%s" % (allowed_stop, level_stop)
        )

        # Reset state after tests
        compliance.daily_pnl = 0.0
        compliance.eval_total_pnl = 0.0

        # Verify status dict has all required keys
        status = compliance.get_status()
        required_status_keys = [
            "can_trade", "message", "size_multiplier", "balance",
            "daily_pnl", "eval_total_pnl", "target_remaining",
            "dd_headroom", "consistency_level"
        ]
        keys_ok = all(k in status for k in required_status_keys)
        check(
            "get_status() returns all required fields",
            keys_ok,
            "balance=%.2f target_remaining=%.2f" % (
                status.get("balance", 0), status.get("target_remaining", 0))
        )

    except Exception as e:
        check("TradeDay compliance module loading without errors", False, str(e))

    # ------------------------------------------------------------------
    # TEST 6 -- NT8 Bridge (Sprint 2)
    # ------------------------------------------------------------------
    section("TEST 6 -- NT8 Bridge and nt8_reader.py")

    try:
        from data.nt8_reader import get_candles, get_account_state, is_bridge_connected

        check("nt8_reader imports without error", True, "module loaded")

        df_m5 = get_candles("M5", 10)
        check(
            "get_candles('M5') returns DataFrame",
            hasattr(df_m5, "columns"),
            "type=%s rows=%d" % (type(df_m5).__name__, len(df_m5))
        )

        if not df_m5.empty:
            expected_cols = ["time", "open", "high", "low", "close", "volume"]
            cols_ok = all(c in df_m5.columns for c in expected_cols)
            check("M5 DataFrame has correct columns", cols_ok,
                  "cols=%s" % list(df_m5.columns))
        else:
            check("M5 table empty (NT8 not streaming -- info only)", True,
                  "Start NinjaKingBridge in NT8 to populate candles")

        acct = get_account_state()
        check(
            "get_account_state() returns dict with balance",
            isinstance(acct, dict) and "balance" in acct,
            "balance=$%.0f" % acct.get("balance", 0)
        )

        connected = is_bridge_connected()
        check(
            "is_bridge_connected() returns bool",
            isinstance(connected, bool),
            "connected=%s" % connected
        )

    except Exception as e:
        check("NT8 bridge tests", False, str(e))

    # ------------------------------------------------------------------
    # TEST 7 -- session_filter new functions (Sprint 2)
    # ------------------------------------------------------------------
    section("TEST 7 -- session_filter is_in_kill_zone and get_orb_window")

    try:
        from data.session_filter import is_in_kill_zone, get_orb_window

        zone = is_in_kill_zone()
        check(
            "is_in_kill_zone() returns dict with required keys",
            all(k in zone for k in ["in_zone", "zone_name", "threshold",
                                    "size_multiplier", "minutes_until_next"]),
            "zone=%s in_zone=%s" % (zone.get("zone_name"), zone.get("in_zone"))
        )
        check(
            "is_in_kill_zone() zone_name is valid",
            zone.get("zone_name") in ("NY_OPEN", "LONDON", "PRE_NY", "AFTERNOON", "INACTIVE"),
            "zone=%s" % zone.get("zone_name")
        )
        check(
            "is_in_kill_zone() threshold is 90, 92, or 93",
            zone.get("threshold") in (90, 92, 93),
            "threshold=%s" % zone.get("threshold")
        )

        orb = get_orb_window()
        check("get_orb_window() returns bool", isinstance(orb, bool),
              "orb_window=%s" % orb)

    except Exception as e:
        check("session_filter new functions", False, str(e))

    # ------------------------------------------------------------------
    # TEST 8 -- news_filter (Sprint 2)
    # ------------------------------------------------------------------
    section("TEST 8 -- news_filter")

    try:
        from data.news_filter import is_news_blackout, get_news_status

        blackout, event, mins = is_news_blackout()
        check(
            "is_news_blackout() returns tuple (bool, str|None, int)",
            isinstance(blackout, bool),
            "blackout=%s event=%s" % (blackout, event)
        )

        status = get_news_status()
        check(
            "get_news_status() returns dict with blackout key",
            isinstance(status, dict) and "blackout" in status,
            "blackout=%s" % status.get("blackout")
        )

    except Exception as e:
        check("news_filter tests", False, str(e))

    # ------------------------------------------------------------------
    # TEST 9 -- MES Bridge (Change 2: dual-instrument)
    # ------------------------------------------------------------------
    section("TEST 9 -- MES Bridge (mes_m5.csv)")

    try:
        from config import MES_ENABLED
        from data.nt8_reader import (
            get_candles, is_mes_bridge_connected, get_candle_count,
            get_candle_count_mes, get_candles_mes,
        )

        check("MES_ENABLED flag present in config", isinstance(MES_ENABLED, bool),
              "MES_ENABLED=%s" % MES_ENABLED)

        if not MES_ENABLED:
            check("MES bridge check skipped (MES_ENABLED=False)", True,
                  "Set MES_ENABLED=True in config.py to enable MES")
        else:
            mes_connected = is_mes_bridge_connected()
            check(
                "is_mes_bridge_connected() returns bool",
                isinstance(mes_connected, bool),
                "connected=%s (apply NinjaKingBridge to MES chart to connect)" % mes_connected
            )

            mes_m5_count = get_candle_count_mes("M5")
            check(
                "get_candle_count_mes('M5') returns int",
                isinstance(mes_m5_count, int),
                "count=%d" % mes_m5_count
            )

            df_mes = get_candles_mes("M5", 10)
            check(
                "get_candles_mes('M5') returns DataFrame",
                hasattr(df_mes, "columns"),
                "type=%s rows=%d" % (type(df_mes).__name__, len(df_mes))
            )

            if not df_mes.empty:
                expected_cols = ["time", "open", "high", "low", "close", "volume"]
                cols_ok = all(c in df_mes.columns for c in expected_cols)
                check("MES M5 DataFrame has correct columns", cols_ok,
                      "cols=%s" % list(df_mes.columns))
                check(
                    "MES candles readable (bridge active)",
                    mes_connected,
                    "latest close=%.2f" % float(df_mes.iloc[-1]["close"])
                )
            else:
                check(
                    "MES table empty (bridge not streaming -- info only)", True,
                    "Apply NinjaKingBridge to MES 06-26 M5 chart in NT8, same ShareDir"
                )

    except Exception as e:
        check("MES bridge tests", False, str(e))

    # ------------------------------------------------------------------
    # TEST 10 -- NT8 Strategy Heartbeat
    # ------------------------------------------------------------------
    section("TEST 10 -- NT8 Strategy Heartbeat")

    try:
        import time as _time
        from config import BASE_DIR as _BASE_DIR

        sig_dir         = os.path.join(_BASE_DIR, "shared", "signals")
        stale_threshold = 120  # seconds

        legacy_path    = os.path.join(sig_dir, "strategy_heartbeat.txt")
        legacy_age     = None
        legacy_content = ""
        if os.path.exists(legacy_path):
            legacy_age = _time.time() - os.path.getmtime(legacy_path)
            try:
                legacy_content = open(legacy_path).read().strip()
            except Exception:
                pass

        for inst in ("MNQ", "MES"):
            per_inst_path = os.path.join(sig_dir, "strategy_heartbeat_%s.txt" % inst)

            if os.path.exists(per_inst_path):
                age = _time.time() - os.path.getmtime(per_inst_path)
                try:
                    content = open(per_inst_path).read().strip()
                except Exception:
                    content = "(unreadable)"
                check(
                    "NT8 heartbeat %s (per-instrument file)" % inst,
                    age <= stale_threshold,
                    "age=%.0fs content=%s" % (age, content)
                )
            elif legacy_age is not None and legacy_age <= stale_threshold:
                if inst in legacy_content:
                    check(
                        "NT8 heartbeat %s (legacy file -- recompile NT8 strategy)" % inst,
                        True,
                        "age=%.0fs content=%s" % (legacy_age, legacy_content)
                    )
                else:
                    shown = legacy_content.split("|")[-1] if "|" in legacy_content else "?"
                    check(
                        "NT8 heartbeat %s (legacy file -- recompile NT8 strategy)" % inst,
                        False,
                        "legacy file is fresh but shows %s only -- enable NinjaKingStrategy on %s M5 chart" % (shown, inst)
                    )
            else:
                stale_note = "(legacy %.0fs stale)" % legacy_age if legacy_age is not None else "(no legacy file)"
                check(
                    "NT8 heartbeat %s" % inst,
                    False,
                    "No fresh heartbeat found %s -- enable NinjaKingStrategy on %s M5 chart in NT8" % (stale_note, inst)
                )

    except Exception as e:
        check("NT8 strategy heartbeat", False, str(e))

    # ------------------------------------------------------------------
    # TEST 11 -- Restricted Events (TradeDay compliance gate)
    # ------------------------------------------------------------------
    section("TEST 11 -- Restricted Events (TradeDay compliance)")

    try:
        from datetime import datetime as _dt
        import pytz as _pytz
        _ET = _pytz.timezone("America/New_York")

        from data.restricted_events import (
            is_restricted_blackout, get_approaching_event, write_flatten_request
        )
        from config import RESTRICTED_EVENTS, RESTRICTED_EVENT_BUFFER_MINUTES

        check(
            "RESTRICTED_EVENTS list defined in config",
            isinstance(RESTRICTED_EVENTS, list) and len(RESTRICTED_EVENTS) > 0,
            "entries=%d" % len(RESTRICTED_EVENTS)
        )
        check(
            "RESTRICTED_EVENT_BUFFER_MINUTES defined in config",
            isinstance(RESTRICTED_EVENT_BUFFER_MINUTES, int) and RESTRICTED_EVENT_BUFFER_MINUTES > 0,
            "buffer=%d min" % RESTRICTED_EVENT_BUFFER_MINUTES
        )

        # Simulate time well away from any event -- should not be blocked
        _far_future = _ET.localize(_dt(2026, 6, 15, 12, 0))  # Monday noon, no event
        _blocked, _reason = is_restricted_blackout(_far_future)
        check(
            "is_restricted_blackout() returns False when no event nearby",
            not _blocked,
            "blocked=%s reason=%r" % (_blocked, _reason)
        )

        # Simulate time 5 min before FOMC June 17 2:00 PM ET -- should be blocked
        _before_fomc = _ET.localize(_dt(2026, 6, 17, 13, 55))  # 5 min before 14:00 ET
        _blocked2, _reason2 = is_restricted_blackout(_before_fomc)
        check(
            "is_restricted_blackout() returns True 5 min before FOMC",
            _blocked2,
            "blocked=%s reason=%r" % (_blocked2, _reason2)
        )

        # Simulate time 5 min after FOMC -- should still be blocked (post-event buffer)
        _after_fomc = _ET.localize(_dt(2026, 6, 17, 14, 5))
        _blocked3, _reason3 = is_restricted_blackout(_after_fomc)
        check(
            "is_restricted_blackout() returns True 5 min after FOMC",
            _blocked3,
            "blocked=%s reason=%r" % (_blocked3, _reason3)
        )

        # Simulate approaching event -- get_approaching_event should return result
        _approaching = _ET.localize(_dt(2026, 6, 17, 13, 50))  # 10 min before FOMC at 14:00 ET
        _app = get_approaching_event(_approaching)
        check(
            "get_approaching_event() returns event when 10 min away",
            _app is not None and _app[0] == "FOMC",
            "result=%s" % (str(_app[:2]) if _app else None)
        )

        # Simulate time 20 min before event -- get_approaching_event should return None
        _not_yet = _ET.localize(_dt(2026, 6, 17, 13, 39))  # 21 min before 14:00 ET (outside buffer)
        _app2 = get_approaching_event(_not_yet)
        check(
            "get_approaching_event() returns None when >15 min away",
            _app2 is None,
            "result=%s" % _app2
        )

        # write_flatten_request() should not raise
        try:
            write_flatten_request()
            check("write_flatten_request() executes without error", True)
        except Exception as _wfe:
            check("write_flatten_request() executes without error", False, str(_wfe))

    except Exception as e:
        check("restricted_events tests", False, str(e))

    # ----------------------------------------------------------
    # SUMMARY
    # ----------------------------------------------------------
    print("")
    print("  " + "=" * 36)

    total  = len(results)
    passed = sum(1 for _, ok, _ in results if ok)
    failed = total - passed

    print("  Results: %d/%d passed" % (passed, total))

    if failed > 0:
        print("")
        print("  FAILED checks:")
        for label, ok, detail in results:
            if not ok:
                print("    [FAIL] %s" % label)
                if detail:
                    print("           %s" % detail)
        print("")
        print("  Fix the above failures before running the bot.")
        print("")
        sys.exit(1)
    else:
        print("")
        print("  N I N J A K I N G  -- NinjaKing Ready")
        print("  Sprints 1-8 infrastructure tests passing")
        print("")


if __name__ == "__main__":
    run_all_tests()
