"""
Tests for the ground-truth balance gate (position-integrity fix 2026-07-08).

These verify, WITHOUT needing NinjaTrader, that:
  1. read_ground_truth_balance() correctly parses / rejects the real-balance feed.
  2. In LIVE mode, check_all() REFUSES to trade when there is no fresh feed.
  3. In PAPER mode (or when the requirement is off), the gate never blocks.
  4. The daily-loss kill switch trips on the WORST of reconstructed vs real loss.
  5. _real_daily_loss() snapshots the session start and reports the real drop.

Run:  python -m pytest tests/test_ground_truth_gate.py -v
"""

import os
import tempfile
import time
from datetime import datetime, timedelta

import pytz

import execution.mffu_compliance as mc
from execution.mffu_compliance import MFFUCompliance, read_ground_truth_balance

EASTERN = pytz.timezone("America/New_York")


def _now_et_str(offset_secs=0):
    """Return an ET timestamp string offset from now (for freshness tests)."""
    t = datetime.now(pytz.utc).astimezone(EASTERN).replace(tzinfo=None)
    t = t + timedelta(seconds=offset_secs)
    return t.strftime("%Y-%m-%d %H:%M:%S")


def _write_state(base_dir, contents, filename="account_balance.txt"):
    """Write a balance/state file under a temp BASE_DIR (default: the dedicated
    account_balance.txt written by NinjaKingMonitor v2)."""
    acct = os.path.join(base_dir, "shared", "account")
    os.makedirs(acct, exist_ok=True)
    with open(os.path.join(acct, filename), "w", encoding="utf-8") as f:
        f.write(contents)


# ---------------------------------------------------------------------------
# 1. PARSER
# ---------------------------------------------------------------------------

def test_parser_reads_fresh_balance(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        _write_state(d,
            "balance=53419.55\nequity=53419.55\ndaily_pnl=3532.50\n"
            "updated_at=%s\n" % _now_et_str(0))
        import config
        monkeypatch.setattr(config, "BASE_DIR", d)
        gt = read_ground_truth_balance()
        assert gt["balance"] == 53419.55
        assert gt["fresh"] is True
        assert gt["source"] == "account_balance.txt"


def test_parser_handles_utf8_bom(monkeypatch):
    # NinjaTrader writes the file with a UTF-8 BOM. The parser must still find
    # balance= on the first line (regression: BOM made it read as "﻿balance").
    with tempfile.TemporaryDirectory() as d:
        acct = os.path.join(d, "shared", "account")
        os.makedirs(acct, exist_ok=True)
        with open(os.path.join(acct, "account_balance.txt"), "w",
                  encoding="utf-8-sig") as f:   # utf-8-sig writes the BOM NT8 emits
            f.write("balance=53419.55\nupdated_at=%s\n" % _now_et_str(0))
        import config
        monkeypatch.setattr(config, "BASE_DIR", d)
        gt = read_ground_truth_balance()
        assert gt["balance"] == 53419.55
        assert gt["fresh"] is True


def test_parser_prefers_dedicated_file(monkeypatch):
    # account_balance.txt (Monitor v2) must win over a position-format state.txt.
    with tempfile.TemporaryDirectory() as d:
        _write_state(d, "balance=51234.00\nupdated_at=%s\n" % _now_et_str(0),
                     filename="account_balance.txt")
        _write_state(d, "direction=FLAT\ncontracts=0\nupdated_at=%s\n" % _now_et_str(0),
                     filename="state.txt")
        import config
        monkeypatch.setattr(config, "BASE_DIR", d)
        gt = read_ground_truth_balance()
        assert gt["balance"] == 51234.00
        assert gt["fresh"] is True
        assert gt["source"] == "account_balance.txt"


def test_state_txt_is_NOT_trusted(monkeypatch):
    # SAFETY: a balance= line in state.txt must be IGNORED. state.txt is written
    # by the old v1 monitor / strategy and may carry the wrong account (Sim101
    # $100k). Only the dedicated account_balance.txt counts. No dedicated file
    # => no feed => block.
    with tempfile.TemporaryDirectory() as d:
        _write_state(d, "balance=100000.00\nupdated_at=%s\n" % _now_et_str(0),
                     filename="state.txt")
        import config
        monkeypatch.setattr(config, "BASE_DIR", d)
        gt = read_ground_truth_balance()
        assert gt["balance"] is None
        assert gt["fresh"] is False
        assert gt["source"] == "missing"


def test_parser_rejects_malformed_dedicated_file(monkeypatch):
    # If account_balance.txt exists but has no balance= line (malformed / wrong
    # format), it must count as "no feed" (no_balance_key), not silently pass.
    with tempfile.TemporaryDirectory() as d:
        _write_state(d,
            "direction=FLAT\ncontracts=0\nentry=0.00\nunrealized_pnl=0.00\n"
            "updated_at=%s\n" % _now_et_str(0), filename="account_balance.txt")
        import config
        monkeypatch.setattr(config, "BASE_DIR", d)
        gt = read_ground_truth_balance()
        assert gt["balance"] is None
        assert gt["fresh"] is False
        assert gt["source"] == "no_balance_key"


def test_parser_marks_stale(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        _write_state(d, "balance=50000.00\nupdated_at=%s\n" % _now_et_str(0))
        # Freshness is judged by file mtime -- age the file 10 minutes.
        p = os.path.join(d, "shared", "account", "account_balance.txt")
        old = time.time() - 600
        os.utime(p, (old, old))
        import config
        monkeypatch.setattr(config, "BASE_DIR", d)
        gt = read_ground_truth_balance()
        assert gt["balance"] == 50000.00
        assert gt["fresh"] is False   # too old (mtime 10 min)


def test_parser_missing_file(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        import config
        monkeypatch.setattr(config, "BASE_DIR", d)
        gt = read_ground_truth_balance()
        assert gt["fresh"] is False
        assert gt["source"] == "missing"


# ---------------------------------------------------------------------------
# 2/3. GATE BEHAVIOUR
# ---------------------------------------------------------------------------

def _fresh_compliance():
    """Build a compliance instance against a throwaway DB path."""
    c = MFFUCompliance(db_path=os.path.join(tempfile.gettempdir(), "nk_gt_test.db"))
    return c


def test_gate_blocks_live_without_feed(monkeypatch):
    c = _fresh_compliance()
    c.live_mode = True
    c.require_ground_truth = True
    monkeypatch.setattr(mc, "read_ground_truth_balance",
                        lambda: {"balance": None, "updated_at": None, "age_secs": None,
                                 "fresh": False, "source": "missing"})
    ok, msg = c.check_ground_truth_feed()
    assert ok is False
    can_trade, message, mult = c.check_all()
    assert can_trade is False
    assert "GROUND-TRUTH" in message
    assert mult == 0.0


def test_gate_allows_paper_mode(monkeypatch):
    c = _fresh_compliance()
    c.live_mode = False          # paper -> no NT8 account -> gate off
    c.require_ground_truth = True
    monkeypatch.setattr(mc, "read_ground_truth_balance",
                        lambda: {"balance": None, "updated_at": None, "age_secs": None,
                                 "fresh": False, "source": "missing"})
    ok, _ = c.check_ground_truth_feed()
    assert ok is True


def test_gate_allows_live_with_fresh_feed(monkeypatch):
    c = _fresh_compliance()
    c.live_mode = True
    c.require_ground_truth = True
    monkeypatch.setattr(mc, "read_ground_truth_balance",
                        lambda: {"balance": 50500.0, "updated_at": _now_et_str(0),
                                 "age_secs": 5.0, "fresh": True, "source": "state.txt"})
    ok, _ = c.check_ground_truth_feed()
    assert ok is True


# ---------------------------------------------------------------------------
# 4/5. MOST-PESSIMISTIC DAILY LOSS + REAL DROP
# ---------------------------------------------------------------------------

def test_real_daily_loss_snapshot_and_drop(monkeypatch):
    c = _fresh_compliance()
    seq = iter([
        {"balance": 50000.0, "fresh": True, "updated_at": _now_et_str(0),
         "age_secs": 1.0, "source": "state.txt"},   # first read -> snapshot, loss 0
        {"balance": 49300.0, "fresh": True, "updated_at": _now_et_str(0),
         "age_secs": 1.0, "source": "state.txt"},   # real account down $700
    ])
    monkeypatch.setattr(mc, "read_ground_truth_balance", lambda: next(seq))
    assert c._real_daily_loss() == 0.0        # snapshot taken here
    assert c._real_daily_loss() == 700.0      # $700 real drop


def test_daily_loss_trips_on_real_when_reconstruction_is_clean(monkeypatch):
    # Reconstruction says we are flat ($0), but the REAL account is down $850.
    # The kill switch must trip (>$800 hard stop) on the real number.
    c = _fresh_compliance()
    c.daily_loss_hard_stop = 800.0
    monkeypatch.setattr(c, "_db_daily_pnl", lambda: 0.0)     # reconstruction clean
    seq = iter([
        {"balance": 50000.0, "fresh": True, "updated_at": _now_et_str(0),
         "age_secs": 1.0, "source": "state.txt"},
        {"balance": 49150.0, "fresh": True, "updated_at": _now_et_str(0),
         "age_secs": 1.0, "source": "state.txt"},   # -$850 real
    ])
    monkeypatch.setattr(mc, "read_ground_truth_balance", lambda: next(seq))
    c._real_daily_loss()                     # snapshot at $50,000
    assert c.check_daily_loss() is False      # real -$850 > $800 hard stop -> blocked


def test_refresh_from_ground_truth_sets_real_pnl(monkeypatch):
    # Live mode: eval_total and daily P&L must come from the REAL balance, not the
    # reconstructed trade log.
    c = _fresh_compliance()
    c.live_mode = True
    c.starting_balance = 49887.05
    seq = iter([
        {"balance": 50000.0, "fresh": True, "updated_at": _now_et_str(0),
         "age_secs": 1.0, "source": "account_balance.txt"},   # snapshot session start
        {"balance": 51500.0, "fresh": True, "updated_at": _now_et_str(0),
         "age_secs": 1.0, "source": "account_balance.txt"},   # +1500 on the day
    ])
    monkeypatch.setattr(mc, "read_ground_truth_balance", lambda: next(seq))
    monkeypatch.setattr(c, "_save_state", lambda: None)       # don't touch the DB
    c.refresh_from_ground_truth()   # snapshot at 50000
    c.refresh_from_ground_truth()   # now 51500
    assert round(c.eval_total_pnl, 2) == round(51500.0 - 49887.05, 2)  # vs eval start
    assert round(c.daily_pnl, 2) == 1500.0                              # vs session start


def test_refresh_noop_in_paper_mode(monkeypatch):
    c = _fresh_compliance()
    c.live_mode = False
    c.eval_total_pnl = 123.0
    monkeypatch.setattr(mc, "read_ground_truth_balance",
                        lambda: {"balance": 99999.0, "fresh": True,
                                 "updated_at": _now_et_str(0), "age_secs": 1.0,
                                 "source": "account_balance.txt"})
    assert c.refresh_from_ground_truth() is False
    assert c.eval_total_pnl == 123.0   # untouched


def test_dd_kill_uses_real_balance(monkeypatch):
    # DD floor headroom must be judged on the REAL balance. Reconstruction thinks
    # we're up, but the real account is $150 above the $1,800 hard-stop floor.
    c = _fresh_compliance()
    c.live_mode = True
    c.starting_balance = 49887.05
    c.eod_dd_floor = 49000.0        # hard-stop when within (max_dd - hard_stop)=200 of floor
    # real balance 49150 -> headroom 150 < required 200 -> blocked
    monkeypatch.setattr(mc, "read_ground_truth_balance",
                        lambda: {"balance": 49150.0, "fresh": True,
                                 "updated_at": _now_et_str(0), "age_secs": 1.0,
                                 "source": "account_balance.txt"})
    monkeypatch.setattr(c, "_save_state", lambda: None)
    c.refresh_from_ground_truth()
    assert c.check_eod_drawdown() is False


def test_daily_loss_ok_when_both_sources_clean(monkeypatch):
    c = _fresh_compliance()
    c.daily_loss_hard_stop = 800.0
    monkeypatch.setattr(c, "_db_daily_pnl", lambda: -100.0)   # small reconstructed loss
    monkeypatch.setattr(mc, "read_ground_truth_balance",
                        lambda: {"balance": 50000.0, "fresh": True,
                                 "updated_at": _now_et_str(0), "age_secs": 1.0,
                                 "source": "state.txt"})
    c._real_daily_loss()                      # snapshot; drop 0
    assert c.check_daily_loss() is True        # -$100 recon, $0 real -> allowed
