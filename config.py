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
ACCOUNT_BALANCE   = 49654.85  # TradeDay FastPass EOD $50k starting balance
INSTRUMENT        = "MNQ"    # Primary instrument (MNQ = Micro E-mini NASDAQ)
ACCOUNT_CURRENCY  = "USD"

# --------------------------------------------------------------
# INSTRUMENTS
# Both instruments use the same SMC signal stack independently.
# Combined daily loss limit applies across all instruments.
# --------------------------------------------------------------
SYMBOLS        = ["MNQ", "MES"]  # Active trading instruments
PRIMARY_SYMBOL = "MNQ"           # Primary instrument for dashboard display
MES_ENABLED    = True            # MES: Micro E-mini S&P 500 as second instrument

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
RISK_PCT             = 0.005  # 0.5% of account per trade
MAX_TRADES_PER_DAY   = 0      # 0 = unlimited -- only MFFU risk rules limit trading
MAX_CONTRACTS_MNQ    = 15     # MFFU position limit for $50k MNQ
MAX_CONTRACTS_NQ     = 3      # MFFU position limit for $50k NQ
MAX_CONTRACTS_MES    = 6      # MFFU position limit for $50k MES
MAX_OPEN_POSITIONS   = 3      # Max concurrent open positions per instrument

# --------------------------------------------------------------
# PROP FIRM RULES -- TradeDay FastPass EOD $50k
# Platform: NinjaTrader 8 via CQG
# These match real TradeDay rules. Do not change without verification.
# Source: TradeDay support confirmation 2026-06
# --------------------------------------------------------------
MFFU_PROFIT_TARGET        = 3000.0  # $3,000 profit to pass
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
MAX_STOP_POINTS = 40  # Disabled MFFU-specific ATR filter -- TradeDay has no stop band limit
MAX_DD_FLOOR    = 48000.00  # Minimum account equity floor (trailing drawdown stop)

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

AFTERNOON_SESSION_ENABLED  = False  # disabled -- weakest session (72.7% WR), re-enable after eval passed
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
