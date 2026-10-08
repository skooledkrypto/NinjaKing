import os
from dotenv import load_dotenv

load_dotenv()

# ==============================================================
# NinjaKing Configuration
# AI-Powered MNQ/MES NASDAQ + S&P500 Futures Trading Bot
# Owner: Connor Kantar -- skooledkrypto/NinjaKing
# ==============================================================

# --------------------------------------------------------------
# PROP FIRM
# --------------------------------------------------------------
PROP_FIRM         = "TradeDay"   # Active prop firm
PROP_FIRM_ACCOUNT = "ELTDEN260601204409445621"           # Fill in TradeDay account number before going live
                                 # Found in TradeDay dashboard after purchase

# --------------------------------------------------------------
# MODE
# --------------------------------------------------------------
PAPER_TRADING    = False  # False = live mode via NT8/CQG file bridge
PROP_FIRM_MODE   = True   # TradeDay evaluation active -- all compliance rules enforced

# --------------------------------------------------------------
# ACCOUNT
# --------------------------------------------------------------
ACCOUNT_BALANCE   = 50000.00  # TradeDay FastPass EOD $50k starting balance (eval PnL = balance - this, matches TradeDay app)
INSTRUMENT        = "MNQ"    # Primary instrument (MNQ = Micro E-mini NASDAQ)
ACCOUNT_CURRENCY  = "USD"

# --------------------------------------------------------------
# INSTRUMENTS
# Both instruments use the same SMC signal stack independently.
# Combined daily loss limit applies across all instruments.
# --------------------------------------------------------------
SYMBOLS        = ["MNQ", "MES"]  # Active trading instruments
PRIMARY_SYMBOL = "MNQ"           # Primary instrument for dashboard display
MES_ENABLED    = False            # MES: Micro E-mini S&P 500 as second instrument

# --------------------------------------------------------------
# CONTRACT SPECS
# MNQ: $2.00 per point, 0.25 tick size = $0.50 per tick
# NQ:  $20.00 per point, 0.25 tick size = $5.00 per tick
# MES: $5.00 per point, 0.25 tick size = $1.25 per tick
# --------------------------------------------------------------
MNQ_POINT_VALUE  = 2.0    # USD per point
NQ_POINT_VALUE   = 20.0   # USD per point
MNQ_TICK_SIZE    = 0.25   # Points per tick
NQ_TICK_SIZE     = 0.25   # Points per tick
MES_POINT_VALUE  = 5.0    # USD per point
MES_TICK_SIZE    = 0.25   # Points per tick
MES_TICK_VALUE   = 1.25   # USD per tick

# --------------------------------------------------------------
# RISK
# No daily trade count limit -- only MFFU risk rules apply.
# If 5 A+ setups form and loss headroom allows, take all 5.
# --------------------------------------------------------------
# 2026-07-17 DEADLINE POLICY (backtesting/run_pass_deadline.py; Connor chose speed):
# RESTART policy -- run 0.50% budget now; the per-instrument contract caps in
# instruments.py act as the risk governor (effective risk ~0.35% on most trades),
# so bust probability is ~18-20% per attempt, and the policy is: IF THIS ACCOUNT
# BUSTS, SET RISK_PCT BACK TO 0.0025 for the reset account. Simulated: ~50%
# funded within 4 months, ~2/3 within 5, terminal-failure only 2-4%.
# WARNING: 0.0050 is only safe BECAUSE the caps bind. Do NOT raise the
# per-instrument max_contracts while RISK_PCT is at 0.0050.
RISK_PCT             = 0.0050  # 0.50% budget (caps make it ~0.35% effective)
# If a setup's per-contract risk exceeds the RISK_PCT budget but is still small
# (e.g. SIL ~ $166, MGC wide days ~ $150), allow ONE contract up to this ceiling
# instead of skipping the trade entirely. 0.35% is inside the pass-sim sweet band.
MAX_SINGLE_TRADE_RISK_PCT = 0.0035  # absolute per-trade ceiling for the 1-contract allowance
MAX_TRADES_PER_DAY   = 0      # 0 = unlimited -- only MFFU risk rules limit trading
MAX_CONTRACTS_MNQ    = 5      # TradeDay FastPass $50k hard cap (5/50 rule -- confirmed)
MAX_CONTRACTS_NQ     = 3      # MFFU position limit for $50k NQ
MAX_CONTRACTS_MES    = 6      # MFFU position limit for $50k MES
MAX_OPEN_POSITIONS   = 3      # Max concurrent open positions per instrument

# --------------------------------------------------------------
# UNATTENDED OVERNIGHT CAPS
# Applied on top of MFFU rules. Prevent runaway execution when
# operator is asleep and cannot intervene.
# --------------------------------------------------------------
MAX_SESSION_TRADES     = 6  # Max total fills per kill-zone session (MNQ+MES combined); 0 = off
MAX_COMBINED_POSITIONS = 2  # Max simultaneous open positions across all instruments
EMA_BOUNCE_MAX_CONTRACTS = 1  # Hard cap for EMA bounce during live validation (raise after ~15 clean fills)
EMA_BOUNCE_ENABLED       = False  # Shelved: 45% WR failed live validation -- do not enable on eval account

# --------------------------------------------------------------
# MES (second chart) -- VALIDATION MODE
# MES is a NEW live instrument on an UNVALIDATED execution pipeline. It shares
# the combined daily-loss / DD / position caps with MNQ, so it cannot blow the
# account independently -- but it is CORRELATED to MNQ (same regime), so it adds
# exposure, not diversification. Start tiny and prove clean fills before scaling.
# Raise MES_MAX_CONTRACTS_VALIDATION toward MAX_CONTRACTS_MES only after ~15 clean,
# ledger-reconciled MES fills. 0 = use full ATR sizing (NOT recommended yet).
MES_MAX_CONTRACTS_VALIDATION = 1

# --------------------------------------------------------------
# PROP FIRM RULES -- TradeDay FastPass EOD $50k
# Platform: NinjaTrader 8 via CQG
# These match real TradeDay rules. Do not change without verification.
# Source: TradeDay support confirmation 2026-06
# --------------------------------------------------------------
MFFU_PROFIT_TARGET        = 7850.0  # TradeDay raised target to $7,850 (consistency rule: one big day was ~100% of profit)
MFFU_DAILY_LOSS_LIMIT     = 1000.0  # Hard rule -- $1,000 max daily loss
MFFU_DAILY_LOSS_HARD_STOP = 800.0   # Bot stops at $800 (buffer before $1,000 limit)
MFFU_MAX_EOD_DD           = 2000.0  # Max EOD trailing drawdown
MFFU_EOD_DD_HARD_STOP     = 1800.0  # Bot stops when $200 from floor
MFFU_MIN_TRADING_DAYS     = 3       # TradeDay FastPass: minimum 3 trading days
MFFU_FLAT_CLOSE_HOUR      = 16      # Force flat at 4:30 PM ET (TradeDay liquidates 4:50 PM ET)
MFFU_FLAT_CLOSE_MINUTE    = 30

# Target approach -- reduce size when near profit target
MFFU_TARGET_NEAR_BUFFER     = 200.0  # Slow down within $200 of target
MFFU_TARGET_NEAR_MULTIPLIER = 0.5    # Half size near target

# --------------------------------------------------------------
# CONSISTENCY RULE -- TradeDay: no single day > 45% of total profit
# TradeDay checks this at payout time. Bot enforces proactively.
# --------------------------------------------------------------
MFFU_CONSISTENCY_MAX_PCT    = 0.45   # Stop trading day at 45% of total (TradeDay cap)
MFFU_CONSISTENCY_WARN_PCT   = 0.35   # Warn at 35%
MFFU_CONSISTENCY_REDUCE_PCT = 0.40   # Reduce size at 40%
# Hard daily cap: no single day > 50% of profit target
MFFU_CONSISTENCY_ABS_CAP    = MFFU_PROFIT_TARGET * 0.50  # $1,500

# --------------------------------------------------------------
# TRADEDAY-SPECIFIC RULES (no equivalent in old MFFU)
# --------------------------------------------------------------
TRADEDAY_MIN_PROFITABLE_DAYS       = 5      # Min days with profit >= $150 to qualify payout
TRADEDAY_MIN_PROFITABLE_DAY_AMOUNT = 150.0  # Min profit per day to count as profitable
TRADEDAY_MIN_PAYOUT                = 250.0  # Minimum payout request amount
TRADEDAY_PROFIT_SPLIT              = 0.80   # 80% profit split to trader

# Centralized stop cap -- enforced in risk_manager, signal_writer, and NinjaKingStrategy.cs
#
# The cap is a CORRUPTION guard, not the risk control: per-trade dollar risk is
# already bounded by RISK_PCT sizing (a wider stop -> fewer contracts, or the
# trade is skipped if it would round to 0 contracts). The old absolute-points
# cap (min(40, max(25, ATR*0.6))) was calibrated for MCL's price scale and
# silently rejected EVERY MYM/MGC sweep (e.g. a normal 118pt MYM stop = 2.65x
# ATR on a 52,820 instrument got clipped by a 27pt cap). Points are not
# comparable across instruments, so we cap in ATR multiples instead.
#
# The sweep stop is stop_scale (2.0) x structural distance ~= 2.5-3x ATR on a
# normal setup, so MAX_STOP_ATR_MULT=5.0 leaves headroom for legitimate wide
# structure while still rejecting corrupt stops from bad-tick data (10x+ ATR).
MAX_STOP_ATR_MULT = 5.0    # reject stop if stop_distance > ATR * this (primary gate)
MAX_STOP_PCT      = 0.01   # fallback when ATR unavailable: reject if stop > 1% of entry price
MAX_STOP_POINTS   = 40     # legacy absolute cap -- retained for callers that still import it
MAX_DD_FLOOR    = 48000.00  # Minimum account equity floor (trailing drawdown stop)
MAX_DD_FLOOR    = 48000.00  # Minimum account equity floor (trailing drawdown stop)

# Latency slippage from file-bridge fill path (Python writes → NT8 polls → fills)
# Applied adverse to entry fill in backtest; 1.5pt = conservative mid-range estimate.
# Tune this once real fill data (intended vs actual price) accumulates in order_signals.
LATENCY_SLIPPAGE_POINTS = 1.5

# --------------------------------------------------------------
# COMMISSION -- TradeDay (Tradovate clearing) round-turn rates.
# Source: TradeDay published fee schedule (commission + exchange + clearing
# + NFA). $1.40 RT is conservative; actual MNQ all-in ~$1.39.
# All backtests MUST subtract this on every closed contract.
# --------------------------------------------------------------
COMMISSION_PER_RT_MNQ = 1.40   # USD per contract, round-turn
COMMISSION_PER_RT_MES = 1.40   # USD per contract, round-turn

# --------------------------------------------------------------
# RESTRICTED EVENTS -- TradeDay compliance
# Account must be FLAT during these events or face evaluation failure.
# Bot blocks new entries within BUFFER window on each side and writes
# flatten_requested.txt to signal NT8 CS to close open positions.
# Update this list whenever TradeDay dashboard changes.
# --------------------------------------------------------------
RESTRICTED_EVENT_BUFFER_MINUTES = 15  # Block entries N min before and after each event

RESTRICTED_EVENTS = [
    # Format: (year, month, day, hour, minute, "EVENT_NAME")
    # All times Eastern

    # FOMC -- per TradeDay dashboard (decision day; must be flat at announcement)
    # June 17 2026: rate decision 14:00 ET, Chair Warsh presser 14:30 ET
    # Two entries + 15-min buffer each = blackout 13:45-14:45 ET
    (2026, 6, 17, 14,  0, "FOMC"),          # 13:45-14:15 ET
    (2026, 6, 17, 14, 30, "FOMC_PRESSER"),  # 14:15-14:45 ET

    # EIA Petroleum Status Report -- every Wednesday 10:30 AM ET
    (2026, 6,  3, 10, 30, "EIA"),
    (2026, 6, 10, 10, 30, "EIA"),
    (2026, 6, 17, 10, 30, "EIA"),
    (2026, 6, 24, 10, 30, "EIA"),
    (2026, 7,  1, 10, 30, "EIA"),
    (2026, 7,  8, 10, 30, "EIA"),
    # July 8 2026 FOMC Minutes -- 2:00 PM ET. (TradeDay dashboard shows 1:00 PM in
    # CENTRAL time, confirmed by the user: 1:00 PM CT = 2:00 PM ET. EIA 10:30 ET
    # line above is likewise the ET equivalent of the dashboard's 9:30 CT.)
    (2026, 7,  8, 14,  0, "FOMC_MINUTES"),
    (2026, 7, 15, 10, 30, "EIA"),
    (2026, 7, 22, 10, 30, "EIA"),
    (2026, 7, 29, 10, 30, "EIA"),
    (2026, 8,  5, 10, 30, "EIA"),
    (2026, 8, 12, 10, 30, "EIA"),
    (2026, 8, 19, 10, 30, "EIA"),
    (2026, 8, 26, 10, 30, "EIA"),
    (2026, 9,  2, 10, 30, "EIA"),
    (2026, 9, 10, 10, 30, "EIA"),  # Thu -- Labor Day (Sep 7 Mon) shifts this week
    (2026, 9, 16, 10, 30, "EIA"),
    (2026, 9, 23, 10, 30, "EIA"),
    (2026, 9, 30, 10, 30, "EIA"),
    (2026, 10,  7, 10, 30, "EIA"),
    (2026, 10, 14, 10, 30, "EIA"),
    (2026, 10, 21, 10, 30, "EIA"),
    (2026, 10, 28, 10, 30, "EIA"),
    (2026, 11,  4, 10, 30, "EIA"),
    (2026, 11, 11, 10, 30, "EIA"),
    (2026, 11, 18, 10, 30, "EIA"),
    (2026, 11, 25, 10, 30, "EIA"),
    (2026, 12,  2, 10, 30, "EIA"),
    (2026, 12,  9, 10, 30, "EIA"),
    (2026, 12, 16, 10, 30, "EIA"),
    (2026, 12, 23, 10, 30, "EIA"),
    (2026, 12, 30, 10, 30, "EIA"),
]

# --------------------------------------------------------------
# SESSIONS (Eastern Time -- handles EST and EDT automatically)
# --------------------------------------------------------------
LONDON_OPEN_START   = (3, 0)    # 03:00 ET
LONDON_OPEN_END     = (5, 0)    # 05:00 ET
PRE_NY_START        = (6, 30)   # 06:30 ET (pre-market -- validated 75.1% WR)
PRE_NY_END          = (9, 30)   # 09:30 ET
NY_OPEN_START       = (9, 30)   # 09:30 ET (primary kill zone)
NY_OPEN_END         = (11, 30)  # 11:30 ET
AFTERNOON_START     = (13, 30)  # 13:30 ET (optional)
AFTERNOON_END       = (15, 30)  # 15:30 ET

PRE_NY_SESSION_ENABLED     = True
PRE_NY_SIZE_MULTIPLIER     = 1.0  # Full size -- validated 75.1% WR
PRE_NY_THRESHOLD           = 92   # Stricter threshold for pre-market

AFTERNOON_SESSION_ENABLED  = True   # MCL 2026-07-13: afternoon is the STRONGEST session for the
# validated MCL sweep (n=67, WR 55.2%, PF 1.70, avgR +0.30, $+2609 -- run_mcl_session_test.py);
# nearly doubles total profit vs no-afternoon and holds OOS. (The old False was an MNQ-era call;
# we run MCL-only now.) CAVEAT: the 14:00 ET FOMC print falls in this window ~8x/yr -- run_mcl has
# no event gate yet, so the 1-contract cap is the only FOMC protection. Add an FOMC-day skip later.
AFTERNOON_SIZE_MULTIPLIER  = 0.8  # 80% of normal size

# ORB (Opening Range Breakout)
# Range is set by the first complete 5-min bar after 09:30 ET
ORB_RANGE_LOCK_MINUTES_AFTER_OPEN = 5   # Lock at 09:35 ET
ORB_CUTOFF_MINUTES_AFTER_OPEN     = 45  # ORB sweep must be by 10:15 ET

# VWAP
VWAP_NEAR_THRESHOLD     = 30   # Points -- entry within 30 pts = +10 confluence
VWAP_EXTENDED_THRESHOLD = 100  # Points -- entry beyond 100 pts = -10 confluence

# --------------------------------------------------------------
# CONFLUENCE SCORING
# --------------------------------------------------------------
CONFLUENCE_THRESHOLD_NY        = 90   # NY Open and London threshold
CONFLUENCE_THRESHOLD_PRE_NY    = 92   # Pre-NY session -- validated in Sprint 7 optimization
CONFLUENCE_THRESHOLD_AFTERNOON = 93   # Afternoon session -- higher bar

# Grade thresholds
GRADE_APLUS_MIN  = 90  # A+ -- take the trade
GRADE_A_MIN      = 80  # A  -- skip (insufficient quality)
GRADE_B_MIN      = 70  # B  -- skip
# Below 70 = C, below 0 = F (instant fail)

# Position size by confluence score
SCORE_SIZE_RULES = [
    (95, 100, 1.00),   # 95-100: full size
    (90, 94,  0.80),   # 90-94: 80% size
]

# --------------------------------------------------------------
# ATR SETTINGS
# --------------------------------------------------------------
ATR_PERIOD           = 14   # ATR period for M5 and H1
ATR_STOP_MULTIPLIER  = 0.5  # Stop = sweep extreme + (ATR x 0.5)
ATR_DISPLACEMENT_MIN = 1.0  # Displacement must be >= 1.0 x ATR

# Displacement detection (do not change without backtest validation)
DISPLACEMENT_BODY_RATIO_MIN  = 0.60  # Body must be 60%+ of candle range
DISPLACEMENT_CANDLE_COUNT_MIN = 3    # Minimum qualifying candles
DISPLACEMENT_POINTS_MIN      = 20   # Minimum total move in MNQ points

# Sweep detection
SWEEP_WICK_MIN_POINTS = 5    # Minimum wick size for sweep (MNQ points)
SWEEP_WICK_STRONG     = 7    # Strong sweep -- adds +5 confluence bonus

# --------------------------------------------------------------
# RISK MANAGEMENT
# --------------------------------------------------------------
MAX_CONSECUTIVE_LOSSES        = 2   # Pause after 2 losses in a row
CONSECUTIVE_LOSS_PAUSE_MINUTES = 30  # Minutes to pause

# Breakeven and TP levels (in R multiples)
BREAKEVEN_TRIGGER_R = 1.0   # Move SL to entry when +1.0R
TP1_R               = 1.5   # Close 100% at +1.5R (single target)
TP2_R               = 3.0   # Kept for signal file format; NT8 only uses TP1
TP3_R               = 5.0   # Kept for signal file format; NT8 only uses TP1
TP1_CLOSE_PCT       = 1.00  # Close 100% at TP1 -- single target, clean exit
TP2_CLOSE_PCT       = 0.50  # Unused by NT8 -- kept for future reference
TP3_CLOSE_PCT       = 1.00  # Unused by NT8 -- kept for future reference

# --------------------------------------------------------------
# AI SETTINGS
# --------------------------------------------------------------
CLAUDE_MODEL            = "claude-sonnet-4-6"
AI_CONFIDENCE_THRESHOLD = 0.80  # GO at 80%+ confidence
AI_MAX_RETRIES          = 3
AI_RETRY_DELAY          = 2     # Seconds between retries

# --------------------------------------------------------------
# AI POSITION MONITOR  (advisory OBSERVER on open positions -- NEVER trades)
# --------------------------------------------------------------
# A lightweight Claude call that watches an OPEN position and returns a one-line
# risk read for the console. It does NOT open/close/modify anything -- NT8 owns
# every exit, and the settled project decision is that AI does NOT belong on the
# trigger (memory: adaptive-trader-pivot). This is a second pair of eyes only.
# Cheapest/fastest tier on purpose: it runs on a timer while a trade is live.
AI_MONITOR_ENABLED       = True
AI_MONITOR_MODEL         = "claude-haiku-4-5"   # cheapest/fastest; advisory-only call
AI_MONITOR_INTERVAL_SECS = 300                  # seconds between observations per open position

# --------------------------------------------------------------
# GROUND-TRUTH BALANCE GATE  (position-integrity fix 2026-07-08)
# --------------------------------------------------------------
# The bot's internal P&L is RECONSTRUCTED from 5-second price samples in
# trade_manager (live mode). That reconstruction is not the real account:
# on 2026-07-06 an untracked 10-lot orphan moved the REAL account +$4,279
# while the bot's trade log only knew about -$746. Running the daily-loss
# and drawdown kill switches off the reconstructed number means the account
# can breach a real limit while the bot thinks it is fine.
#
# The real account balance is written by NinjaKingMonitor.cs (v2) to
# shared/account/account_balance.txt as a "balance=" line (NT8 CashValue).
# (Legacy state.txt with a balance= line is still accepted as a fallback.)
# When that feed is present and fresh, the kill switch also checks the REAL
# account and trips on whichever source is worse (fail-safe: can only stop
# EARLIER, never later).
#
# REQUIRE_GROUND_TRUTH_BALANCE = True means: in LIVE mode, if there is no
# fresh real-balance feed, REFUSE new entries. Trading blind on a prop eval
# is how challenges get blown. Set False only to consciously accept that risk
# (e.g. a controlled Sim test where NinjaKingMonitor is not loaded).
REQUIRE_GROUND_TRUTH_BALANCE = True   # Block live entries when real balance feed is missing/stale
GROUND_TRUTH_MAX_AGE_SECS    = 180    # Real-balance feed older than this counts as stale (Monitor writes every 30s)

# --------------------------------------------------------------
# ML TIERED SIZING (2026-07-31) -- the validated "second opinion" used the RIGHT way:
# every setup still trades at base size (throughput is what passes evals); setups the
# per-instrument model rates >= threshold get sized UP, within max_contracts caps.
# OOS evidence (MCL): AUC 0.560, tier p>=0.55 x2 beat flat in 4/5 walk-forward folds,
# +31% total profit, drawdown scaling proportionally. Models live in models/ (trained
# by backtesting/train_ml_gate.py); instruments without a model file are unaffected.
#   "off"    -- feature disabled entirely
#   "shadow" -- score + LOG what the tier WOULD do; sizing unchanged (parity check)
#   "live"   -- actually boost contracts (respects max_contracts; MCL cap=1 means no
#               real boost until its cap is deliberately raised -- a policy decision)
ML_TIER_MODE      = "shadow"
ML_TIER_THRESHOLD = 0.55
ML_TIER_BOOST     = 2

# --------------------------------------------------------------
# NT8 BRIDGE TIMING
# Python writes pending.txt and waits NT8_ACK_TIMEOUT_SECS for NT8 to ack.
# On timeout, signal moves to PENDING_NT8 and an async poller watches
# filled.txt for another NT8_FILL_POLL_SECS before declaring the trade lost.
# NT8 itself rejects any signal it picks up older than NT8_SIGNAL_MAX_AGE_SECS,
# or where current price has moved beyond max(PROXIMITY_FLOOR, stop*0.5) pts
# from the intended entry -- a stale fill is worse than a missed trade.
# --------------------------------------------------------------
NT8_ACK_TIMEOUT_SECS     = 30      # Sync wait window for NT8 fill ack
NT8_FILL_POLL_SECS       = 60      # Async poll window after sync timeout
NT8_SIGNAL_MAX_AGE_SECS  = 45      # NT8 rejects pickups older than this
NT8_PROXIMITY_FLOOR_PTS  = 20.0    # NT8 rejects if price gap > max(floor, stop_dist*0.5)

# --------------------------------------------------------------
# DATABASE
# Base dir is the NinjaKing project root
# --------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH  = os.path.join(BASE_DIR, "logs", "ninjakng.db")

# Candle lookback
CANDLE_LOOKBACK_M5  = 200   # M5 bars to keep in memory
CANDLE_LOOKBACK_H1  = 100   # H1 bars
CANDLE_LOOKBACK_H4  = 200   # H4 bars (~7 weeks of context for reliable BOS detection)

# --------------------------------------------------------------
# API KEYS (from .env -- never hardcode here)
# --------------------------------------------------------------
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

# Databento (historical futures data for research). Free-tier $125 credit -- the
# databento_futures adapter cost-estimates EVERY pull and refuses to exceed the
# configured budget. Key lives in .env (gitignored), never hardcode here.
DATABENTO_API_KEY   = os.getenv("DATABENTO_API_KEY", "")
DATABENTO_BUDGET_USD = 100.0   # hard research cap (leaves a $25 buffer under the $125 credit)

# Tradovate credentials -- MFFU evaluation account is on Tradovate demo environment
TRADOVATE_USERNAME   = os.getenv("TRADOVATE_USERNAME", "")
TRADOVATE_PASSWORD   = os.getenv("TRADOVATE_PASSWORD", "")
TRADOVATE_ACCOUNT_ID = os.getenv("TRADOVATE_ACCOUNT_ID", "")
TRADOVATE_ENV        = os.getenv("TRADOVATE_ENV", "demo")  # "demo" for eval, "live" for funded
TRADOVATE_SEC        = os.getenv("TRADOVATE_SEC", "")        # SHA-256 app secret for cid=1 auth
TRADOVATE_DEVICE_ID  = os.getenv("TRADOVATE_DEVICE_ID", "")  # Stable device UUID for cid=1 auth
TRADOVATE_CID        = os.getenv("TRADOVATE_CID", "1")        # 0=developer plain-text, 1=registered app
TRADOVATE_TOKEN      = os.getenv("TRADOVATE_TOKEN", "")       # Static Bearer token -- last resort fallback only

# --------------------------------------------------------------
# MONITORING
# --------------------------------------------------------------
TRADE_MONITOR_INTERVAL = 5   # Seconds between position checks
LOG_LEVEL              = "INFO"
