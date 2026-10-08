import os
import sqlite3
import logging
import time
from datetime import datetime

import pytz

log = logging.getLogger("ninjakng.compliance")

EASTERN = pytz.timezone("America/New_York")


def _today_et():
    return datetime.now(pytz.utc).astimezone(EASTERN).strftime("%Y-%m-%d")


def read_ground_truth_balance():
    """
    Read the REAL account balance written by NinjaKingMonitor.cs (v2) to
    shared/account/account_balance.txt (the NT8 AccountItem.CashValue "balance="
    line). Falls back to the legacy shared/account/state.txt for old Monitor builds.

    This is the account's ground truth -- unlike the reconstructed P&L the bot
    computes from 5-second price samples. Returns a dict:

        {
          "balance":    float or None,   # real CashValue, None if not present
          "updated_at": str or None,     # "YYYY-MM-DD HH:MM:SS" from the file
          "age_secs":   float or None,   # seconds since updated_at (None if unknown)
          "fresh":      bool,            # True if balance present AND age <= max_age
          "source":     str,             # file used, or "missing"/"no_balance_key"
        }

    IMPORTANT: the legacy state.txt is ALSO written by the strategy in a POSITION
    format that has NO "balance=" line. In that case balance is None and fresh is
    False -- exactly what we want: no real feed => block. Only a "balance=" line
    from the Monitor counts as a present feed.
    """
    from config import BASE_DIR, GROUND_TRUTH_MAX_AGE_SECS

    account_dir = os.path.join(BASE_DIR, "shared", "account")
    # ONLY the dedicated NinjaKingMonitor v2 file counts as ground truth. We do
    # NOT fall back to state.txt: the old v1 monitor and the strategy both write
    # state.txt, and v1 could be writing the WRONG account (e.g. Sim101 $100k).
    # Trusting a contaminated file would defeat the whole gate. No dedicated file
    # => no feed => block (fail-safe).
    source_name = "account_balance.txt"
    path        = os.path.join(account_dir, source_name)

    out = {"balance": None, "updated_at": None, "age_secs": None,
           "fresh": False, "source": "missing"}

    if not os.path.exists(path):
        return out

    balance    = None
    updated_at = None
    try:
        # utf-8-sig: NinjaTrader's File.WriteAllText(Encoding.UTF8) prepends a BOM.
        # Without -sig the first line parses as "﻿balance" and is missed.
        with open(path, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                val = val.strip()
                if key == "balance":
                    try:
                        balance = float(val)
                    except ValueError:
                        pass
                elif key == "updated_at":
                    updated_at = val
    except Exception as e:
        log.warning("read_ground_truth_balance: read failed: %s", str(e))
        return out

    out["updated_at"] = updated_at

    if balance is None:
        # File exists but has no "balance=" line (position-format state.txt).
        out["source"] = "no_balance_key"
        return out

    out["balance"] = balance
    out["source"]  = source_name

    # Freshness: use the file's MODIFICATION TIME vs now (both absolute epoch
    # seconds -- timezone-proof). We deliberately do NOT parse updated_at for
    # freshness: NinjaTrader stamps it with DateTime.Now (the machine's LOCAL
    # time), and this PC is not on Eastern, so a string compare against ET would
    # be wrong by the UTC offset. mtime sidesteps that entirely. updated_at is
    # kept only for display.
    try:
        out["age_secs"] = time.time() - os.path.getmtime(path)
    except OSError:
        out["age_secs"] = None

    if out["age_secs"] is not None and out["age_secs"] <= float(GROUND_TRUTH_MAX_AGE_SECS):
        out["fresh"] = True

    return out


class MFFUCompliance:
    """
    Enforces TradeDay FastPass EOD $50k prop firm rules.

    Rules enforced:
      1. Daily loss limit -- hard stop at $800 (limit is $1,000)
      2. EOD drawdown floor -- hard stop when $200 from floor
      3. Consistency rule -- no single day > 45% of total eval profit
      4. Profit target approach -- reduce size when within $200 of target
      5. Flat close -- all positions closed by 4:30 PM ET

    TradeDay-specific tracking (informational, does not block trades):
      - Profitable days: days where P&L >= $150
      - Minimum 5 profitable days required to request payout

    Call check_all() before placing any trade.
    Call end_session() at the end of each trading day.
    """

    def __init__(self, db_path=None, account_balance=None):
        from config import (
            DB_PATH,
            ACCOUNT_BALANCE,
            MFFU_PROFIT_TARGET,
            MFFU_DAILY_LOSS_LIMIT,
            MFFU_DAILY_LOSS_HARD_STOP,
            MFFU_MAX_EOD_DD,
            MFFU_EOD_DD_HARD_STOP,
            MFFU_MIN_TRADING_DAYS,
            MFFU_CONSISTENCY_MAX_PCT,
            MFFU_CONSISTENCY_WARN_PCT,
            MFFU_CONSISTENCY_REDUCE_PCT,
            MFFU_CONSISTENCY_ABS_CAP,
            MFFU_TARGET_NEAR_BUFFER,
            MFFU_TARGET_NEAR_MULTIPLIER,
            MFFU_FLAT_CLOSE_HOUR,
            MFFU_FLAT_CLOSE_MINUTE,
            TRADEDAY_MIN_PROFITABLE_DAYS,
            TRADEDAY_MIN_PROFITABLE_DAY_AMOUNT,
        )

        self.db_path = db_path or DB_PATH

        # Starting account balance
        self.starting_balance = account_balance or ACCOUNT_BALANCE

        # Rule constants (from config)
        self.profit_target          = MFFU_PROFIT_TARGET
        self.daily_loss_limit       = MFFU_DAILY_LOSS_LIMIT
        self.daily_loss_hard_stop   = MFFU_DAILY_LOSS_HARD_STOP
        self.max_eod_dd             = MFFU_MAX_EOD_DD
        self.eod_dd_hard_stop       = MFFU_EOD_DD_HARD_STOP
        self.min_trading_days       = MFFU_MIN_TRADING_DAYS
        self.consistency_max_pct    = MFFU_CONSISTENCY_MAX_PCT
        self.consistency_warn_pct   = MFFU_CONSISTENCY_WARN_PCT
        self.consistency_reduce_pct = MFFU_CONSISTENCY_REDUCE_PCT
        self.consistency_abs_cap    = MFFU_CONSISTENCY_ABS_CAP
        self.target_near_buffer     = MFFU_TARGET_NEAR_BUFFER
        self.target_near_multiplier = MFFU_TARGET_NEAR_MULTIPLIER
        self.flat_close_hour        = MFFU_FLAT_CLOSE_HOUR
        self.flat_close_minute      = MFFU_FLAT_CLOSE_MINUTE

        # TradeDay-specific rules
        self.min_profitable_days       = TRADEDAY_MIN_PROFITABLE_DAYS
        self.min_profitable_day_amount = TRADEDAY_MIN_PROFITABLE_DAY_AMOUNT

        # Live state (loaded from DB or initialised fresh)
        self.daily_pnl            = 0.0   # Today's realised P&L
        self.eval_total_pnl       = 0.0   # Cumulative eval profit/loss
        self.eval_days_traded     = 0     # All trading days completed (any P&L)
        self.profitable_days_count = 0    # Days where P&L >= $150 (TradeDay requirement)
        self.eod_dd_floor         = self.starting_balance - self.max_eod_dd
        self.daily_profit_history = []    # List of daily P&L values this eval

        # Track which calendar date this instance was created for (midnight reset)
        self._session_date = _today_et()

        # Divergence-warning throttle. check_daily_loss() runs every scan cycle
        # (~10s per instrument), and when the reconstructed (trade-log) loss and the
        # REAL (account-feed) loss disagree -- a known position-integrity gap -- the
        # warning floods the console. Emit it only when the (recon, real) pair
        # CHANGES or at most once every DIV_WARN_REPEAT_SECS. The kill-switch logic
        # in check_daily_loss is unchanged; this only de-noises the log.
        self._div_last_key = None
        self._div_last_log = 0.0

        # ------------------------------------------------------------------
        # GROUND-TRUTH BALANCE GATE (position-integrity fix 2026-07-08)
        # ------------------------------------------------------------------
        # live_mode drives whether the real-balance feed is REQUIRED. In paper
        # mode there is no NT8 account, so the gate is disabled automatically.
        from config import PAPER_TRADING, REQUIRE_GROUND_TRUTH_BALANCE
        self.live_mode            = not PAPER_TRADING
        self.require_ground_truth = REQUIRE_GROUND_TRUTH_BALANCE
        # Real account balance captured at the first fresh read of the day.
        # Used to compute the REAL daily loss (balance drop since session start).
        self._session_start_real_balance = None
        self._session_start_real_date     = None

        self._load_state()

    # ------------------------------------------------------------------
    # GROUND-TRUTH BALANCE (real NT8 account, not reconstructed P&L)
    # ------------------------------------------------------------------

    def _maybe_snapshot_session_start(self, balance):
        """Snapshot the session-start real balance on the first fresh read of the
        day. Returns True if this call took the snapshot. NOTE: if the bot is
        started mid-session, 'session start' is the first read, so daily P&L is
        measured from there (conservative for a fresh start; run the bot from
        before the open for a true start-of-day anchor)."""
        today = _today_et()
        if self._session_start_real_date != today or self._session_start_real_balance is None:
            self._session_start_real_balance = balance
            self._session_start_real_date     = today
            log.info("Ground-truth session-start balance snapped: $%.2f", balance)
            return True
        return False

    def _real_daily_loss(self):
        """
        Compute today's REAL daily loss (positive dollars) from the live account
        balance feed, or None if no fresh feed is available. Independent of the
        bot's reconstructed trade log, so it catches losses the reconstruction
        misses (e.g. an untracked orphan bleeding the real account).
        """
        gt = read_ground_truth_balance()
        if not gt["fresh"] or gt["balance"] is None:
            return None
        if self._maybe_snapshot_session_start(gt["balance"]):
            return 0.0
        return max(0.0, self._session_start_real_balance - gt["balance"])

    def refresh_from_ground_truth(self):
        """
        In LIVE mode, re-source daily_pnl and eval_total_pnl from the REAL account
        balance feed instead of the reconstructed trade log. This makes every
        downstream check (daily loss, EOD drawdown, consistency, profit target)
        run on ground truth. No-op (returns False) in paper mode or when there is
        no fresh feed -- callers keep their existing reconstructed values then.

        Ground truth:
          eval_total_pnl = real_balance - eval starting_balance
          daily_pnl      = real_balance - session-start real balance
        """
        if not self.live_mode:
            return False
        gt = read_ground_truth_balance()
        if not gt["fresh"] or gt["balance"] is None:
            return False

        self._maybe_snapshot_session_start(gt["balance"])
        real_balance = gt["balance"]

        new_eval  = round(real_balance - self.starting_balance, 2)
        new_daily = round(real_balance - self._session_start_real_balance, 2)

        # Only log/save when something actually changed (avoid churn every cycle).
        if abs(new_eval - self.eval_total_pnl) > 0.005 or abs(new_daily - self.daily_pnl) > 0.005:
            log.info(
                "Ground-truth refresh: eval_total %.2f->%.2f  daily %.2f->%.2f (real bal $%.2f)",
                self.eval_total_pnl, new_eval, self.daily_pnl, new_daily, real_balance,
            )
            self.eval_total_pnl = new_eval
            self.daily_pnl      = new_daily
            self._save_state()
        return True

    def check_ground_truth_feed(self):
        """
        Returns (ok, message). ok=False means: in LIVE mode we have NO fresh
        real-balance feed and REQUIRE_GROUND_TRUTH_BALANCE is on, so new entries
        must be refused -- the bot would otherwise be trading blind to the real
        account. Always ok in paper mode or when the requirement is disabled.
        """
        if not self.live_mode or not self.require_ground_truth:
            return True, "ground-truth gate off (paper mode or disabled)"

        gt = read_ground_truth_balance()
        if gt["fresh"]:
            return True, "real balance feed fresh ($%.2f, %.0fs old)" % (
                gt["balance"], gt["age_secs"] or 0.0)

        # Not fresh -- explain precisely why so the operator can fix it.
        if gt["source"] == "missing":
            why = ("shared/account/account_balance.txt not found -- NinjaKingMonitor "
                   "v2 not running / not recompiled / not added to the chart")
        elif gt["source"] == "no_balance_key":
            why = ("account_balance.txt has no 'balance=' line -- Monitor wrote a "
                   "malformed file")
        else:
            why = "real balance feed is stale (%.0fs old > %ds max)" % (
                gt["age_secs"] or -1.0,
                int(__import__("config").GROUND_TRUTH_MAX_AGE_SECS))
        return False, "NO GROUND-TRUTH BALANCE: %s" % why

    # ------------------------------------------------------------------
    # STATE PERSISTENCE
    # ------------------------------------------------------------------

    def _load_state(self):
        """Load most recent account state from SQLite."""
        if not os.path.exists(self.db_path):
            log.debug("No DB found -- starting fresh state")
            return

        try:
            conn = sqlite3.connect(self.db_path, timeout=10)
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            c.execute("""
                SELECT balance, daily_pnl, eval_total_pnl,
                       eval_days_traded, eod_dd_floor,
                       consistency_daily_max, session_date
                  FROM account_state
                 WHERE account_id = 'default'
                 ORDER BY updated_at DESC
                 LIMIT 1
            """)
            row = c.fetchone()

            if row:
                today = _today_et()

                self.eval_total_pnl   = row["eval_total_pnl"]
                self.eval_days_traded = row["eval_days_traded"]
                # TradeDay rule (support article 103000008855): the trailing DD floor
                # stops rising once it reaches the STARTING balance. Older builds
                # ratcheted past it, so clamp any over-ratcheted persisted floor here.
                self.eod_dd_floor     = min(row["eod_dd_floor"], self.starting_balance)

                # Only restore daily_pnl if the saved row is from today
                if row["session_date"] == today:
                    self.daily_pnl = row["daily_pnl"]
                else:
                    self.daily_pnl = 0.0

                log.info(
                    "Compliance state loaded -- eval_pnl=%.2f days=%d dd_floor=%.2f",
                    self.eval_total_pnl, self.eval_days_traded, self.eod_dd_floor
                )

            # Count profitable days from daily_stats table
            try:
                c.execute("""
                    SELECT COUNT(*) as cnt
                      FROM daily_stats
                     WHERE total_pnl_dollars >= ?
                """, (self.min_profitable_day_amount,))
                prow = c.fetchone()
                if prow:
                    self.profitable_days_count = int(prow["cnt"])
                    log.info(
                        "Profitable days loaded from DB: %d of %d required",
                        self.profitable_days_count, self.min_profitable_days
                    )
            except Exception:
                pass  # daily_stats may not exist yet

            conn.close()

        except Exception as e:
            log.warning("Could not load compliance state: %s", str(e))

    def _save_state(self):
        """Persist current account state to SQLite."""
        if not os.path.exists(os.path.dirname(self.db_path)):
            return

        try:
            conn = sqlite3.connect(self.db_path, timeout=10)
            conn.execute("PRAGMA journal_mode=WAL")
            c = conn.cursor()

            current_balance = self.starting_balance + self.eval_total_pnl

            best_day = max(self.daily_profit_history) if self.daily_profit_history else self.daily_pnl

            c.execute("""
                INSERT INTO account_state (
                    account_id, balance, starting_balance, eod_dd_floor,
                    daily_pnl, eval_total_pnl, eval_days_traded,
                    eval_profit_target, eval_daily_loss_limit, eval_max_dd,
                    consistency_daily_max, session_date
                ) VALUES (
                    'default', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
            """, (
                current_balance,
                self.starting_balance,
                self.eod_dd_floor,
                self.daily_pnl,
                self.eval_total_pnl,
                self.eval_days_traded,
                self.profit_target,
                self.daily_loss_hard_stop,
                self.max_eod_dd,
                best_day,
                _today_et(),
            ))
            conn.commit()
            conn.close()

        except Exception as e:
            log.error("Could not save compliance state: %s", str(e))

    # ------------------------------------------------------------------
    # INDIVIDUAL RULE CHECKS
    # ------------------------------------------------------------------

    def maybe_reset_daily(self):
        """
        Call at the start of every scan cycle.
        If the calendar date has advanced since this instance was created (or last reset),
        flush the daily P&L, update the EOD floor, save state, and start the new day clean.
        """
        today = _today_et()
        if today == self._session_date:
            return  # same day -- nothing to do

        log.info(
            "New trading day %s -- auto-resetting daily_pnl from %.2f",
            today, self.daily_pnl
        )

        if self.daily_pnl != 0.0:
            self.eval_days_traded += 1
            self.daily_profit_history.append(self.daily_pnl)

            # Count profitable day
            if self.daily_pnl >= self.min_profitable_day_amount:
                self.profitable_days_count += 1
                log.info(
                    "Profitable day recorded: $%.0f (total %d of %d required)",
                    self.daily_pnl, self.profitable_days_count, self.min_profitable_days
                )

            # Ratchet EOD DD floor upward if balance grew -- but never above the
            # starting balance (TradeDay: trailing stops at initial balance)
            current_balance = self.starting_balance + self.eval_total_pnl
            new_floor = min(current_balance - self.max_eod_dd, self.starting_balance)
            if new_floor > self.eod_dd_floor:
                self.eod_dd_floor = new_floor
                log.info("EOD DD floor ratcheted to %.2f", self.eod_dd_floor)

            self._save_state()

        self.daily_pnl     = 0.0
        self._session_date = today

    def _db_daily_pnl(self):
        """
        Compute today's realised P&L directly from the trades table.
        This is the kill-switch source of truth: it is crash-safe (survives bot
        restarts mid-session), immune to double-close accumulation in self.daily_pnl,
        and always reflects the last log_trade_close() write.

        Falls back to self.daily_pnl only if the DB is unavailable.
        """
        today = _today_et()
        try:
            conn = sqlite3.connect(self.db_path, timeout=5)
            c = conn.cursor()
            c.execute("""
                SELECT COALESCE(SUM(pnl_dollars), 0.0)
                  FROM trades
                 WHERE date(entry_time) = ?
                   AND status IN ('CLOSED', 'PARTIAL_CLOSE')
                   AND pnl_dollars IS NOT NULL
            """, (today,))
            row = c.fetchone()
            conn.close()
            return float(row[0]) if row else 0.0
        except Exception as e:
            log.warning("_db_daily_pnl DB query failed, using in-memory value: %s", str(e))
            return self.daily_pnl

    def check_daily_loss(self):
        """
        Rule: daily loss must not reach hard limit.
        Bot stops at $800 (buffer before $1,000 TradeDay limit).
        Returns True if trading is allowed.

        Reads from trades table directly (not self.daily_pnl) so the kill switch
        is accurate after a mid-session restart and cannot be confused by a
        phantom double-close that inflates self.daily_pnl.
        """
        db_pnl        = self._db_daily_pnl()
        recon_loss    = abs(min(db_pnl, 0.0))       # reconstructed (trade-log) loss

        # Fail-safe: also consider the REAL account loss from the ground-truth
        # balance feed and trip on whichever is WORSE. This can only stop trading
        # EARLIER, never later -- it catches losses the reconstruction misses.
        real_loss = self._real_daily_loss()
        loss = recon_loss if real_loss is None else max(recon_loss, real_loss)

        # Divergence warning (LOG-ONLY -- the kill switch above already trips on the
        # WORST of the two, so this never weakens safety). With exit fills journaled
        # from the real NT8 fill and commissions netted, a FLAT book now reconstructs
        # to within pennies of the account, so a gap this size means one of:
        #   (a) an open position's unrealized P&L (expected -- recon is closed-only), or
        #   (b) a real integrity break (untracked/orphan position -- the 2026-07-06 case
        #       was thousands). We warn past normal fee/unrealized noise and throttle
        #       repeats so a persistent gap doesn't flood the console.
        DIV_WARN_MIN_USD     = 25.0    # below this is fee/marking/small-unrealized noise
        DIV_WARN_REPEAT_SECS = 300
        if real_loss is not None and abs(real_loss - recon_loss) > DIV_WARN_MIN_USD:
            key = (round(recon_loss, 2), round(real_loss, 2))
            now = time.time()
            if key != self._div_last_key or (now - self._div_last_log) > DIV_WARN_REPEAT_SECS:
                log.warning(
                    "check_daily_loss: reconstructed loss=$%.2f vs REAL loss=$%.2f "
                    "-- using worst ($%.2f). Expected while a position is OPEN (recon is "
                    "closed-trades only); if FLAT this flags a trade-log/account mismatch. "
                    "(repeats suppressed)",
                    recon_loss, real_loss, loss,
                )
                self._div_last_key = key
                self._div_last_log = now
        return loss < self.daily_loss_hard_stop

    def check_eod_drawdown(self):
        """
        Rule: current balance must stay above EOD DD floor with buffer.
        Bot stops when within $200 of the floor.
        Returns True if trading is allowed.
        """
        current_balance = self.starting_balance + self.eval_total_pnl
        headroom = current_balance - self.eod_dd_floor
        required_headroom = self.max_eod_dd - self.eod_dd_hard_stop
        return headroom >= required_headroom

    def check_consistency_rule(self):
        """
        TradeDay Consistency Rule:
        No single trading day can represent more than 45% of total evaluation profit.
        TradeDay checks this at payout time -- a violation causes payout denial.
        Bot enforces this proactively before each trade.

        Also applies an absolute cap: no single day > 50% of profit target ($1,500).

        Returns: (allowed: bool, level: str or None)
          level values: None, 'WARN', 'REDUCE', 'STOP'
        """
        # Only check when today is profitable
        if self.daily_pnl <= 0:
            return True, None

        # Absolute cap: no single day > 50% of profit target
        if self.daily_pnl >= self.consistency_abs_cap:
            return False, "STOP"

        if self.daily_pnl >= self.consistency_abs_cap * 0.90:
            return True, "REDUCE"

        if self.daily_pnl >= self.consistency_abs_cap * 0.80:
            return True, "WARN"

        # Dynamic check against cumulative eval profit
        if self.eval_total_pnl > 100.0:
            today_pct = self.daily_pnl / self.eval_total_pnl

            if today_pct >= self.consistency_max_pct:     # 45%
                return False, "STOP"

            if today_pct >= self.consistency_reduce_pct:  # 40%
                return True, "REDUCE"

            if today_pct >= self.consistency_warn_pct:    # 35%
                return True, "WARN"

        return True, None

    def check_profit_target(self):
        """
        Returns (at_target: bool, near_target: bool, remaining: float)
        at_target -- evaluation is complete, stop trading
        near_target -- within $200, reduce size
        """
        remaining   = self.profit_target - self.eval_total_pnl
        at_target   = remaining <= 0
        near_target = 0 < remaining <= self.target_near_buffer
        return at_target, near_target, remaining

    def check_flat_close(self):
        """
        Returns True if it is at or past 4:30 PM ET (flat-close time).
        Bot must close all positions before this time.
        """
        now = datetime.now(pytz.utc).astimezone(EASTERN)
        flat_total   = self.flat_close_hour * 60 + self.flat_close_minute
        current_mins = now.hour * 60 + now.minute
        return current_mins >= flat_total

    def check_profitable_days(self):
        """
        Informational check: are enough profitable days banked to request payout?
        Does NOT block trading -- for dashboard display only.
        Returns (qualified: bool, count: int, needed: int)
        """
        qualified = self.profitable_days_count >= self.min_profitable_days
        return qualified, self.profitable_days_count, self.min_profitable_days

    # ------------------------------------------------------------------
    # MASTER CHECK -- call this before placing any trade
    # ------------------------------------------------------------------

    def check_all(self):
        """
        Run all compliance checks in priority order.
        Returns (can_trade: bool, message: str, size_multiplier: float)

        can_trade=False means do not place any trade.
        message explains which rule is blocking.
        size_multiplier is applied to the calculated position size.
        """
        # 0. Ground-truth balance feed -- in live mode, never trade blind to the
        #    real account. If NinjaKingMonitor.cs is not feeding a fresh balance,
        #    refuse new entries (a real limit could be breached invisibly).
        gt_ok, gt_msg = self.check_ground_truth_feed()
        if not gt_ok:
            return False, gt_msg, 0.0

        # Re-source daily/eval P&L from the REAL account before any risk check
        # (live mode only; no-op in paper). Makes DD/consistency/target run on
        # ground truth instead of the reconstructed trade log.
        self.refresh_from_ground_truth()

        # 1. Flat close time -- all positions must be closed
        if self.check_flat_close():
            return False, "FLAT_CLOSE: past %02d:%02d ET -- close all positions" % (
                self.flat_close_hour, self.flat_close_minute), 0.0

        # 2. Daily loss hard stop
        if not self.check_daily_loss():
            loss = abs(min(self.daily_pnl, 0.0))
            return False, "DAILY_LOSS_STOP: daily loss $%.2f reached hard stop $%.2f" % (
                loss, self.daily_loss_hard_stop), 0.0

        # 3. EOD drawdown floor
        if not self.check_eod_drawdown():
            current_balance = self.starting_balance + self.eval_total_pnl
            headroom = current_balance - self.eod_dd_floor
            return False, "EOD_DD_STOP: DD floor headroom $%.2f -- too close" % headroom, 0.0

        # 4. Profit target reached -- evaluation is done
        at_target, near_target, remaining = self.check_profit_target()
        if at_target:
            return False, "TARGET_REACHED: TradeDay profit target $%.0f met -- request payout" % (
                self.profit_target), 0.0

        # 5. Consistency rule check
        allowed, level = self.check_consistency_rule()
        if not allowed:
            return False, "CONSISTENCY_STOP: today at or above %.0f%% cap -- done for day" % (
                self.consistency_max_pct * 100), 0.0

        # Determine size multiplier based on warnings
        size_mult = 1.0

        if level == "REDUCE":
            size_mult = min(size_mult, 0.50)
            log.warning(
                "CONSISTENCY_REDUCE: approaching %.0f%% cap -- size 0.50x",
                self.consistency_max_pct * 100
            )

        elif level == "WARN":
            log.warning(
                "CONSISTENCY_WARN: today at %.0f%% of total eval profit -- monitor",
                self.consistency_warn_pct * 100
            )

        if near_target:
            size_mult = min(size_mult, self.target_near_multiplier)
            log.warning("TARGET_NEAR: within $%.0f of target -- size %.2fx", remaining, size_mult)

        return True, "OK", size_mult

    # ------------------------------------------------------------------
    # STATE UPDATES
    # ------------------------------------------------------------------

    def update_pnl(self, pnl_dollars):
        """
        Update daily and cumulative P&L after a trade closes.
        Call this with the realised P&L of each closed trade.
        Saves state immediately so eval_total_pnl survives a mid-session restart.
        """
        self.daily_pnl      += pnl_dollars
        self.eval_total_pnl += pnl_dollars
        log.info(
            "P&L update: trade=%.2f daily=%.2f cumulative=%.2f",
            pnl_dollars, self.daily_pnl, self.eval_total_pnl
        )
        self._save_state()  # persist immediately -- crash-safe

    def end_session(self):
        """
        Call at end of each trading session (after flat close).
        Records today as a trading day and updates EOD DD floor.
        Resets daily_pnl for the next session.
        """
        if self.daily_pnl != 0.0:
            self.eval_days_traded += 1
            self.daily_profit_history.append(self.daily_pnl)

            # Count profitable day for TradeDay payout qualification
            if self.daily_pnl >= self.min_profitable_day_amount:
                self.profitable_days_count += 1
                log.info(
                    "Profitable day recorded: $%.0f (total %d of %d required)",
                    self.daily_pnl, self.profitable_days_count, self.min_profitable_days
                )

            log.info(
                "Session ended -- day_pnl=%.2f days_traded=%d profitable_days=%d",
                self.daily_pnl, self.eval_days_traded, self.profitable_days_count
            )

        # Update EOD DD floor -- floor moves up when balance increases, never down,
        # and never above the starting balance (TradeDay: trailing stops there)
        current_balance = self.starting_balance + self.eval_total_pnl
        new_floor = min(current_balance - self.max_eod_dd, self.starting_balance)
        if new_floor > self.eod_dd_floor:
            self.eod_dd_floor = new_floor
            log.info("EOD DD floor updated to %.2f", self.eod_dd_floor)

        # Save to DB
        self._save_state()

        # Reset daily P&L for next session
        self.daily_pnl = 0.0

    # ------------------------------------------------------------------
    # STATUS REPORTING
    # ------------------------------------------------------------------

    def get_status(self):
        """
        Return a dict of current compliance state.
        Used by dashboard, tests, and start_ninjakng.
        """
        # Re-source from the real account first (live mode only) so the dashboard
        # and digest display ground truth, not reconstructed numbers.
        self.refresh_from_ground_truth()

        current_balance  = self.starting_balance + self.eval_total_pnl
        daily_loss       = abs(min(self.daily_pnl, 0.0))
        dd_headroom      = current_balance - self.eod_dd_floor
        target_remaining = self.profit_target - self.eval_total_pnl

        # Consistency pct
        consistency_pct = 0.0
        if self.eval_total_pnl > 0 and self.daily_pnl > 0:
            consistency_pct = (self.daily_pnl / self.eval_total_pnl) * 100.0

        abs_cap_pct = 0.0
        if self.consistency_abs_cap > 0:
            abs_cap_pct = (self.daily_pnl / self.consistency_abs_cap) * 100.0

        _, level = self.check_consistency_rule()
        can_trade, msg, size_mult = self.check_all()

        qualified_payout, profitable_cnt, profitable_needed = self.check_profitable_days()

        # Ground-truth balance feed status (real NT8 account vs reconstructed)
        gt        = read_ground_truth_balance()
        gt_ok, gt_msg = self.check_ground_truth_feed()
        real_loss = self._real_daily_loss()

        return {
            "gt_feed_ok":             gt_ok,
            "gt_feed_msg":            gt_msg,
            "gt_real_balance":        gt["balance"],
            "gt_age_secs":            gt["age_secs"],
            "gt_real_daily_loss":     real_loss,
            "can_trade":              can_trade,
            "message":                msg,
            "size_multiplier":        size_mult,
            "balance":                current_balance,
            "daily_pnl":              self.daily_pnl,
            "eval_total_pnl":         self.eval_total_pnl,
            "eval_days_traded":       self.eval_days_traded,
            "target_remaining":       target_remaining,
            "daily_loss_used":        daily_loss,
            "daily_loss_headroom":    self.daily_loss_hard_stop - daily_loss,
            "dd_headroom":            dd_headroom,
            "eod_dd_floor":           self.eod_dd_floor,
            "consistency_pct_of_total": consistency_pct,
            "consistency_pct_of_cap":   abs_cap_pct,
            "consistency_level":      level if level else "OK",
            "flat_close_time":        "%02d:%02d ET" % (self.flat_close_hour,
                                                         self.flat_close_minute),
            "profitable_days_count":  profitable_cnt,
            "profitable_days_needed": profitable_needed,
            "qualified_for_payout":   qualified_payout,
        }

    def print_status(self):
        """Print a formatted compliance status summary to terminal."""
        s = self.get_status()
        print("")
        print("  TradeDay FastPass Compliance Status")
        print("  -----------------------------------")
        print("  Balance:           $%.2f" % s["balance"])
        print("  Daily P&L:         $%.2f" % s["daily_pnl"])
        print("  Eval Total P&L:    $%.2f" % s["eval_total_pnl"])
        print("  Target Remaining:  $%.2f of $%.2f" % (s["target_remaining"], self.profit_target))
        print("  Days Traded:       %d of %d minimum" % (s["eval_days_traded"], self.min_trading_days))
        print("  Profitable Days:   %d of %d needed (>=$%.0f/day)" % (
            s["profitable_days_count"], s["profitable_days_needed"],
            self.min_profitable_day_amount))
        print("  Daily Loss Used:   $%.2f / $%.2f headroom" % (
            s["daily_loss_used"], s["daily_loss_headroom"]))
        print("  EOD DD Floor:      $%.2f (headroom $%.2f)" % (
            s["eod_dd_floor"], s["dd_headroom"]))
        print("  Consistency:       %.1f%% of total | %.1f%% of cap | %s" % (
            s["consistency_pct_of_total"],
            s["consistency_pct_of_cap"],
            s["consistency_level"]))
        print("  Flat Close:        %s" % s["flat_close_time"])
        print("  Payout Qualified:  %s (%d/%d profitable days)" % (
            "YES" if s["qualified_for_payout"] else "NO",
            s["profitable_days_count"], s["profitable_days_needed"]))
        print("  Can Trade:         %s -- %s" % ("YES" if s["can_trade"] else "NO", s["message"]))
        print("")
