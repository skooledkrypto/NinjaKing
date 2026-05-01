# NinjaKing

AI-powered MNQ/NQ NASDAQ futures trading bot. Combines Smart Money Concepts (SMC) analysis with Claude AI decisions and full MFFU prop firm compliance enforcement.

---

## Overview

NinjaKing reads live candle data from NinjaTrader 8 via SQLite, runs a multi-timeframe SMC pipeline (H4 bias → H1 structure → M5 entry), scores confluence, sends the signal package to Claude for a GO/NO_GO/WAIT decision, then writes execution signals back to NT8 for order entry.

**Core pipeline:**

```
NT8 (NinjaKingBridge.cs)
    └── SQLite (WAL mode, shared DB)
        └── nt8_reader.py (candle/account data)
            └── technical_indicators.py (ATR, EMA, RSI, VWAP, ORB)
                └── h4_bias.py   → BOS, EMA, RSI bias
                    └── h1_structure.py → OB, FVG, CHoCH
                        └── m5_entry.py → sweep, displacement, FVG entry
                            └── confluence_scorer.py → grade A+/A/B/C/F
                                └── ninjakng_ai.py → Claude GO/NO_GO/WAIT
                                    └── signal_writer.py → NT8 order
```

**Kill zones (Eastern Time):**

| Session   | Window       | Min Score | Size |
|-----------|--------------|-----------|------|
| London    | 03:00-05:00  | 90        | 1.0x |
| NY Open   | 09:30-11:30  | 90        | 1.0x |
| Afternoon | 13:30-15:30  | 93        | 0.8x |

---

## Requirements

- Python 3.10+
- NinjaTrader 8 (for live trading)
- System.Data.SQLite.dll in NT8 bin folder
- Anthropic API key

Install Python dependencies:

```
pip install -r requirements.txt
```

---

## Installation

### 1. Clone and set up environment

```
git clone <repo>
cd NinjaKing
pip install -r requirements.txt
copy .env.template .env
```

Edit `.env` and add your Anthropic API key:

```
ANTHROPIC_API_KEY=sk-ant-...
```

### 2. Install NT8 bridge indicators

Copy both files to your NinjaTrader 8 custom indicators folder:

```
ninjakng_bridge\NinjaKingBridge.cs
ninjakng_bridge\NinjaKingMonitor.cs
```

Default NT8 custom indicators path:
```
Documents\NinjaTrader 8\bin\Custom\Indicators\
```

Ensure `System.Data.SQLite.dll` is present in:
```
Documents\NinjaTrader 8\bin\Custom\
```

### 3. Compile and apply in NT8

1. Open NinjaTrader 8
2. Tools → Edit NinjaScript → Indicator → Compile
3. Apply `NinjaKingBridge` to an MNQ M5 chart
   - Set `DbPath` property to: `C:\Users\<you>\NinjaKing\logs\ninjakng.db`
4. Apply `NinjaKingMonitor` to the same chart
   - Set `DbPath` to the same path
   - Set `StartingBalance` to `50000`

### 4. Verify connections

```
python tests\test_connections.py
```

Expected: 30/31 (only NT8 bridge check may fail until chart is active).

---

## Startup Commands

### Paper trading (safe, no real orders)

```
python start_ninjakng.py
```

Runs the full pipeline with `PAPER_TRADING=True`. Scans every 10 seconds during kill zones. All signals are simulated — no orders sent to NT8.

### Dashboard (separate terminal)

```
python dashboard.py
```

### Reports

```
python report.py
```

### Live signal scanner (one-shot or loop)

```
python live_signals.py
```

### Backtesting

```
python run_backtest.py --quick          # 30-day backtest
python run_backtest.py --full           # All available data
python run_backtest.py --optimize       # Threshold sweep 85-95
python run_backtest.py --quick --csv data\candles.csv   # CSV source
```

---

## Tests

```
python tests\test_connections.py    # Infrastructure: DB, API, sessions, news
python tests\test_signals.py        # SMC signal logic: 31 checks
python tests\test_mffu.py           # MFFU compliance rules: 25 checks
python tests\test_scanner.py        # Live pipeline (requires NT8 candles)
```

---

## MFFU Account Setup Guide

NinjaKing is built for the **MyFundedFutures (MFFU) $50k evaluation** on MNQ.

### MFFU $50k MNQ rules

| Rule | Limit | Bot hard stop |
|------|-------|---------------|
| Daily loss limit | $1,000 | $800 (buffer) |
| Max trailing EOD drawdown | $2,000 | within $200 of floor |
| Profit target | $3,000 | N/A (slows near target) |
| Min trading days | 10 | tracked automatically |
| Consistency rule | No day > 50% of total profit | enforced proactively |
| Max position | 15 MNQ contracts | enforced in risk_manager |

### Consistency rule explained

MFFU will deny payout if any single trading day represents more than 50% of your total evaluation profit. The bot enforces this two ways:

1. **Absolute cap:** Daily P&L is capped at $1,500 (50% of the $3,000 target).
2. **Dynamic cap:** Once cumulative profit exceeds $100, daily P&L is capped at 50% of the running total.

Levels: WARN at 40%, REDUCE size at 45%, STOP trading for the day at 50%.

### EOD drawdown

The trailing drawdown floor rises with each profitable session-end balance, and never falls. The bot stops trading (regardless of daily P&L) when your current balance is within $200 of the floor.

### Near-target behavior

When cumulative profit reaches within $200 of the $3,000 target, position size drops to 50% automatically to protect the evaluation pass.

### Switching from paper to live

When you are ready to run the evaluation:

1. Set `PAPER_TRADING = False` in `config.py`
2. Ensure NinjaKingBridge is active on the MNQ M5 chart
3. Run `python start_ninjakng.py` — it will require you to type `CONFIRM` before starting

**Do not change `PAPER_TRADING` until you have completed a 7-day paper trading period with 75%+ win rate (W/W+L, breakevens excluded).**

---

## Project Structure

```
NinjaKing/
├── config.py                   # All constants and settings
├── start_ninjakng.py           # Main bot entry point
├── ninjakng_bridge/            # NinjaTrader 8 C# indicators
│   ├── NinjaKingBridge.cs      # Candle writer + order executor
│   └── NinjaKingMonitor.cs     # Account state writer
├── data/
│   ├── nt8_reader.py           # Read candles and account from SQLite
│   ├── session_filter.py       # Kill zone and flat close logic
│   └── news_filter.py          # High-impact news blackout calendar
├── analysis/
│   ├── technical_indicators.py # ATR, EMA, RSI, VWAP, ORB, regime
│   ├── h4_bias.py              # H4 BOS, trend bias, premium/discount
│   ├── h1_structure.py         # Order blocks, FVGs, CHoCH
│   ├── m5_entry.py             # Liquidity sweep, displacement, entry FVG
│   └── confluence_scorer.py    # 100-point scoring → grade → proceed
├── ai/
│   └── ninjakng_ai.py          # Claude API GO/NO_GO/WAIT decisions
├── execution/
│   ├── mffu_compliance.py      # All MFFU rule checks and state
│   ├── risk_manager.py         # Position sizing, TP levels
│   ├── signal_writer.py        # Write/poll order signals via SQLite
│   └── trade_manager.py        # Open position monitoring, exit logic
├── monitoring/
│   ├── logger.py               # SQLite trade logging
│   ├── dashboard.py            # Terminal dashboard
│   ├── performance.py          # Analytics: session/pattern/regime
│   ├── report.py               # Full printed report
│   └── live_signals.py         # Live signal scanner loop
├── backtesting/
│   ├── backtest_engine.py      # Full backtester with MFFU simulation
│   └── run_backtest.py         # CLI entry point
├── tests/
│   ├── test_connections.py
│   ├── test_signals.py
│   ├── test_mffu.py
│   └── test_scanner.py
├── logs/
│   └── ninjakng.db             # Shared SQLite database (WAL mode)
└── docs/
    ├── ARCHITECTURE.md
    └── SPRINT_PLAN.md
```
