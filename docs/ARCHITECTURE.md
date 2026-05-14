# NinjaKing
## AI-Powered MNQ + MES Futures Trading Bot

**Owner:** Connor Kantar
**GitHub:** skooledkrypto/NinjaKing (private)
**Version:** 1.2
**Date:** 2026-05-05
**Market:** MNQ (NASDAQ 100) + MES (S&P 500) — Micro E-mini Futures
**Platform:** NinjaTrader 8 + Python
**Prop Firm:** MyFundedFutures (MFFU)
**AI:** Claude Sonnet GO/NO GO on every trade
**Win Rate Target:** 75%+ Grade A+ setups only
**Goal:** 20 funded MFFU accounts generating $1,000–20,000+ per day

---

## Philosophy

NinjaKing trades NASDAQ 100 futures using Smart Money Concepts on the 5-minute chart.

The edge is simple: institutions sweep retail stops at overnight highs and lows every single
NY open session. The move after the sweep is fast, clean, and directional. NinjaKing detects
that sweep, waits for displacement confirmation, and enters the resulting Fair Value Gap with
a precisely sized position.

SMC gives the framework — where the liquidity sits, where the sweep will target, where the
real move begins.

Technical indicators give confirmation — ATR for dynamic stop sizing, EMAs for trend context,
volume for displacement validation, RSI for momentum direction.

Claude Sonnet is the final filter — every Grade A+ setup gets a GO/NO GO review before
any order is placed.

No daily trade count limit. If 5 A+ setups form in one day and daily loss headroom
allows it, take all 5. Grade A+ quality and MFFU risk rules are the only filters.

The same SMC stack runs independently on both MNQ and MES. Both instruments use the
same kill zones, the same A+ threshold, and the same compliance checks. Daily loss
limit is shared across both instruments — the same $800 stop applies to the combined
P&L of MNQ + MES trades for the day.

Built for MFFU from day one — EOD drawdown tracking, daily loss limits, and MFFU compliance
checks are wired into every trade decision before execution.

---

## Why MNQ + MES

| Instrument | Daily Range | Point Value | Why |
|------------|-------------|-------------|-----|
| MNQ | 200–500+ pts | $2.00/pt | NASDAQ 100 — primary instrument, proven edge |
| MES | 40–80+ pts | $5.00/pt | S&P 500 — correlated but sometimes cleaner setups |

Running both instruments doubles setup opportunities while keeping the same
SMC logic, risk rules, and compliance checks. Combined daily loss limit
applies across both — $800 hard stop regardless of which instrument it comes from.

| Reason | Detail |
|--------|--------|
| Double setups | MNQ and MES scan independently — same bar can fire both |
| Same SMC patterns | Overnight sweep + displacement plays the same way |
| Automation friendly | MFFU explicitly allows bots on evaluation AND funded |
| Micro contracts | MNQ $2/pt and MES $5/pt — precise sizing for any account |
| EOD drawdown | MFFU uses end-of-day drawdown — intraday dips don't trigger violations |
| 20-account scale | Same signals, 20 accounts running in parallel |

---

## Complete System Flow

```mermaid
graph TD
    A[NT8 MNQ Live Feed\nBar by bar price data] --> B[NT8 SQLite Bridge\nCandles written on close]
    B --> C{Kill Zone Active?}
    C -->|No| SLEEP[Sleep\nWait for London 03:00 EST\nor NY Open 09:30 EST\nor Afternoon 13:30 EST]
    C -->|Yes| D{News Blackout?}
    D -->|Yes| WAIT[Pause\nResume after news window]
    D -->|No| E[Fetch Multi-TF Candles\nH4 H1 M5]

    E --> F[H4 Bias Engine\nSMC BOS + EMA + RSI]
    E --> G[H1 Structure Engine\nOrder Blocks + FVGs]
    E --> H[M5 Entry Scanner\nOvernight Sweep + Displacement]
    E --> I[Technical Layer\nATR + Volume + EMA\nVWAP + ORB Levels]

    F --> J{H4 Bias Clear?}
    J -->|NEUTRAL| SKIP[Skip\nNo directional edge]
    J -->|BULLISH or BEARISH| K[Signal Combiner]
    G --> K
    H --> K
    I --> K

    K --> L[Confluence Scorer\n0 to 100 points]
    L --> M{Grade A+?\nScore 90 or above}
    M -->|A B C F| SKIP2[Skip\nBelow A+ threshold]
    M -->|A+ only| N[MFFU Compliance Check\nDaily loss / DD limits]

    N -->|Violation risk| HOLD[Hold\nProtect MFFU account]
    N -->|Clear| O[Claude Sonnet AI\nFinal GO/NO GO]

    O -->|NO GO| LOG1[Log reason and skip]
    O -->|WAIT| WAIT2[Re-evaluate next candle]
    O -->|GO 80%+ confidence| P[Risk Manager\nMFFU-aware position size]

    P --> Q{All Risk Rules Pass?}
    Q -->|Fail| LOG2[Log rejection and skip]
    Q -->|Pass| R[ATR Position Sizer\nATR-based stop distance]

    R --> S[Signal Writer\nWrite order to shared SQLite]
    S -->|PAPER mode| T[Simulated Position]
    S -->|LIVE mode| U[NT8 NinjaScript\nExecutes real order]

    T --> V[Trade Manager]
    U --> V

    V -->|Every 5 seconds| W{Monitor Open Trades}
    W --> X[Breakeven SL at 1.0R]
    W --> Y[TP1 close 25% at 1.5R]
    W --> Z[TP2 close 50% at 3.0R]
    W --> AA[TP3 close 25% at 5.0R]
    W --> BB[SL hit\nAccept loss and move on]
```

---

## Signal Stack — 8 Layers

SMC primary signals with technical and compliance confirmation.
Every layer must pass before a trade is taken.

```mermaid
graph LR
    L1[Layer 1\nKill Zone\nNY Open 09:30-11:30 EST — primary\nLondon 03:00-05:00 EST — secondary\nAfternoon 13:30-15:30 EST — optional\nHard gate — no exceptions] --> L2
    L2[Layer 2\nNews Filter\nNo FOMC CPI NFP Fed\nwithin 30 min\nHard gate] --> L3
    L3[Layer 3\nH4 Bias\nSMC Break of Structure\nEMA 20 and 50 context\nRSI momentum confirm\nMust be clear direction] --> L4
    L4[Layer 4\nH1 Structure\nOrder Blocks unmitigated\nFair Value Gaps unfilled\nChange of Character] --> L5
    L5[Layer 5\nM5 Sweep\nOvernight sweep OR ORB sweep\nWick 5+ points MNQ\nCandle closes back inside\nORB — first 5-min range breached] --> L6
    L6[Layer 6\nDisplacement\n3+ body-heavy candles\n20+ point total move\nHigh volume confirms\nATR validates size] --> L7
    L7[Layer 7\nConfluence Score\n90+ Grade A+ only\nMFFU compliance verified\nEOD DD not at risk] --> L8
    L8[Layer 8\nSonnet AI\nGO at 80%+\nconfidence] --> TRADE[Execute Trade\nMNQ or NQ]
```

---

## NinjaTrader 8 Integration Architecture

NinjaKing uses a SQLite bridge between NT8 (data and execution) and Python (intelligence).

```mermaid
graph TD
    subgraph NT8 [NinjaTrader 8 — C# NinjaScript]
        NT_DATA[NinjaKingBridge.cs\nData Exporter\nWrites OHLCV on bar close]
        NT_EXEC[NinjaKingBridge.cs\nOrder Executor\nPolls signals table every 1s]
        NT_ACCT[NinjaKingMonitor.cs\nAccount Monitor\nWrites balance and DD to DB]
    end

    subgraph BRIDGE [Shared SQLite Database]
        DB_CANDLES[(candles_m5\ncandles_h1\ncandles_h4)]
        DB_SIGNALS[(order_signals\nPENDING → FILLED)]
        DB_ACCOUNT[(account_state\nbalance DD daily_pnl)]
    end

    subgraph PY [Python — NinjaKing Bot]
        PY_READ[nt8_reader.py\nReads candle data]
        PY_ANALYZE[SMC Analysis\nSignal detection]
        PY_AI[Claude Sonnet\nGO / NO GO]
        PY_COMPLY[mffu_compliance.py\nEOD DD check]
        PY_SIGNAL[signal_writer.py\nWrites PENDING signal]
        PY_MANAGE[trade_manager.py\nTP SL monitoring]
    end

    NT_DATA -->|write bars| DB_CANDLES
    NT_ACCT -->|write state| DB_ACCOUNT
    NT_EXEC -->|poll| DB_SIGNALS
    NT_EXEC -->|update| DB_SIGNALS

    DB_CANDLES -->|read| PY_READ
    DB_ACCOUNT -->|read| PY_COMPLY
    PY_READ --> PY_ANALYZE
    PY_ANALYZE --> PY_AI
    PY_AI -->|GO| PY_COMPLY
    PY_COMPLY -->|clear| PY_SIGNAL
    PY_SIGNAL -->|write PENDING| DB_SIGNALS
    DB_SIGNALS -->|FILLED| PY_MANAGE
```

**Key design decisions:**
- SQLite handles concurrent reads/writes atomically — no file locking issues
- NT8 polls every 1 second — maximum 1 second execution latency (acceptable for 5-min bars)
- Python never touches NT8 directly — NinjaScript handles all order logic
- One Python orchestrator can feed signals to multiple NT8 instances (multi-account scaling)
- `PAPER_TRADING = True` bypasses NT8 execution — simulates orders in Python only

---

## Multi-Timeframe Analysis

```mermaid
graph TD
    H4[H4 Chart\nPrimary bias direction\nSMC Break of Structure\nEMA 20 and EMA 50\nRSI 14 momentum\nPremium and Discount zones]

    H1[H1 Chart\nInstitutional zones\nOrder Blocks unmitigated\nFair Value Gaps unfilled\nChange of Character\nEMA 20 for zone context]

    M5[M5 Chart\nEntry timing\nOvernight sweep OR ORB sweep\nDisplacement candles\nFair Value Gap entry\nVolume and VWAP context\nATR validation]

    TRADE[Place Order\nATR dynamic stop\nBeyond sweep wick extreme\nTP at 1.5R 3R 5R]

    H4 -->|Sets bias and direction| H1
    H1 -->|Identifies entry zones| M5
    M5 -->|Executes precisely| TRADE
```

---

## SMC Entry Patterns — NASDAQ NY Open

NinjaKing detects two distinct entry patterns. Both require the same H4 bias, H1 structure,
displacement, and confluence checks. Pattern 1 is the primary. Pattern 2 adds a +8 confluence
bonus when the ORB level is swept. Both can trigger on the same bar — bonuses stack.

### Pattern 1 — Overnight Range Sweep (Primary)

The repeating institutional pattern that NinjaKing trades every NY Open session:

```mermaid
graph LR
    A[Overnight Range Builds\nASIAN session 20:00-03:00 EST\nHigh and low cluster points\nRetail stop losses stacked here] --> B
    B[NY Open Sweep\nPrice spikes through overnight high or low\nWick 5+ points on MNQ\nCandle closes back inside range\nRetail stops collected by institutions] --> C
    C[Displacement Move\n3+ strong reversal candles\nBody 60%+ of candle range each\nHigh volume confirms institutions\nATR validates magnitude of move] --> D
    D[Fair Value Gap Left\n3-candle imbalance left behind\nUnfilled institutional orders remain\nPrice will retrace to fill gap] --> E
    E[FVG Entry\nPrice retraces to midpoint of FVG\nEntry placed at FVG midpoint\nStop beyond sweep wick extreme\nATR confirms stop distance] --> F
    F[Ride to Targets\nTP1 1.5R close 25%\nTP2 3.0R close 50%\nTP3 5.0R close 25%\nBreakeven moved at 1.0R]
```

---

### Pattern 2 — Opening Range Breakout (ORB)

The 09:30–09:35 EST opening range defines where retail traders place their initial stop
orders for the day. Institutions sweep those stops early in the session then move hard in
the opposite direction. This happens nearly every single trading day on NASDAQ futures.

```mermaid
graph LR
    A[09:30-09:35 EST\nOpening Range Defined\nORB High = highest point of first 5 min\nORB Low = lowest point of first 5 min\nRetail stops cluster at both levels] --> B
    B[ORB Sweep\nPrice spikes through ORB High or Low\nMust occur before 10:15 EST\nWick clears ORB level cleanly\nCandle closes back inside range] --> C
    C[Displacement Move\n3+ strong reversal candles\nBody 60%+ each\nHigh volume confirms\nATR validates total move size] --> D
    D[FVG Entry\nRetracement to FVG midpoint\nDirection opposite to ORB sweep\nMust align with H4 bias\nStop beyond ORB sweep extreme] --> E
    E[Ride to Targets\nTP1 1.5R close 25%\nTP2 3.0R close 50%\nTP3 5.0R close 25%\nBreakeven at 1.0R]
```

**ORB rules:**
- ORB range locked at 09:35 EST — end of the first complete 5-minute bar
- Sweep must occur before 10:15 EST to qualify as ORB setup
- After 10:15 EST: falls back to standard overnight sweep pattern only
- ORB High and Low displayed on dashboard throughout the NY Open session
- Adds +8 to confluence score when ORB level is swept (stacks with overnight sweep)

---

## Technical Indicators — Supporting Role

These confirm SMC signals. They do not generate signals.

### ATR (Average True Range) — Most Important

- Period: 14 on M5 and H1
- Purpose: Dynamic stop loss sizing
- Formula: Stop = sweep wick extreme + (ATR × 0.5)
- Replaces fixed point stops — adapts to NASDAQ volatility
- High ATR (trending day) = wider stops, larger position
- Low ATR (consolidation) = tighter stops, smaller position
- Also validates displacement: total move must be 1.0× ATR minimum

### EMA 20 and EMA 50 on H4

- Purpose: Trend context — not signals
- Price above both = bullish context confirmed
- Price below both = bearish context confirmed
- Price between EMAs = neutral — reduce confluence score
- Adds 5 points when aligned with H4 bias direction

### Volume on M5

- Purpose: Confirm displacement is institutional, not retail noise
- Displacement candle volume must exceed 20-period average
- Low volume displacement = retail chop = lower confidence
- High volume displacement = institutional move = higher confidence
- Adds up to 8 points to confluence score

### RSI 14 on H4 only

- Purpose: Momentum direction confirmation
- RSI above 50 = bullish momentum context
- RSI below 50 = bearish momentum context
- RSI must align with H4 bias direction
- Adds 5 points when aligned
- NOT used for overbought or oversold signals

### VWAP — Session Volume Weighted Average Price

- Calculated from 09:30 EST open — resets every session
- Formula: VWAP = sum(typical price x volume) / sum(volume) from 09:30 EST to now
- Typical price = (high + low + close) / 3 per bar
- Purpose: The primary institutional fair value reference for the session
- Institutions buy below VWAP and sell above VWAP — it defines the balanced price
- Price above VWAP = bullish institutional context — bias confirmed
- Price below VWAP = bearish institutional context — bias confirmed
- Entry within 15 points of VWAP = +10 confluence (high-probability institutional zone)
- Entry beyond 40 points from VWAP = -10 confluence (extended, snap-back risk)
- VWAP acts as a magnet — price always returns to it at some point in the session
- Added to H1 structure context dict so Claude Sonnet receives VWAP distance in every prompt
- Visible on dashboard throughout the NY Open session

---

## Kill Zone Schedule — EST Times

```mermaid
gantt
    title NinjaKing Daily Trading Schedule Eastern Time
    dateFormat HH:mm
    axisFormat %H:%M

    section Avoid
    Overnight Dead Zone             :crit, done, 00:00, 03:00
    Pre-NY Low Volume Chop          :crit, done, 05:00, 09:30
    Lunch Chop Zone                 :crit, done, 11:30, 13:30
    Pre-Close Avoid                 :crit, done, 15:30, 16:00

    section Active
    London Open Setups              :active, 03:00, 05:00
    NY Open Primary Kill Zone       :active, 09:30, 11:30

    section Optional
    Afternoon Session Threshold 93  :done, 13:30, 15:30
```

**NY Open (09:30–11:30 EST) — Primary (confluence threshold: 90):** Core session. Overnight
range defined. ORB range locked at 09:35 EST. VWAP builds from the open. Institutions sweep
one side then move hard. Clearest patterns. Highest volume. Best R:R. Always trade this.

**London Open (03:00–05:00 EST) — Secondary (confluence threshold: 90):** Pre-sweeps of the
overnight range before NY takes over. Lower volume, fewer setups. Valid but requires the
same A+ threshold as morning.

**Afternoon Session (13:30–15:30 EST) — Optional (confluence threshold: 93):**
- Only active when `AFTERNOON_SESSION_ENABLED = True` in config (default: True)
- Higher confluence threshold required: 93 vs 90 for morning sessions
- Only trade if H4 bias is still clear and strong from the morning direction
- Skip entirely if the morning session was choppy or produced no clean trend
- Position size reduced to 0.8× of normal (`AFTERNOON_SIZE_MULTIPLIER = 0.8`)
- Less predictable than morning — requires more confirmation before entry

**Config constants (config.py):**
```python
AFTERNOON_SESSION_ENABLED = True
AFTERNOON_CONFLUENCE_THRESHOLD = 93
AFTERNOON_SIZE_MULTIPLIER = 0.8
```

---

## Confluence Scoring — 100 Points Total

| Layer | Signal | Points |
|-------|--------|--------|
| H4 Bias | Clear bias — not neutral | 10 |
| H4 Bias | Bias strength above 70 | 8 |
| H4 Bias | Trade aligns with bias direction | 7 |
| H4 Technical | EMA 20 and 50 aligned with bias | 5 |
| H4 Technical | RSI above or below 50 matches bias | 5 |
| H1 Structure | Order Block at entry zone | 12 |
| H1 Structure | FVG identified and unfilled | 8 |
| H1 Structure | CHoCH detected recently | 5 |
| M5 Entry | Overnight high or low swept | 15 |
| M5 Entry | Sweep is STRONG — wick 7+ points | 5 bonus |
| M5 Entry | Opening Range high or low swept (ORB bonus) | +8 bonus |
| M5 Entry | High volume displacement confirmed | 8 |
| M5 Entry | ATR validates displacement size | 5 |
| M5 Entry | Entry FVG found | 5 |
| Confluence | Round number swept (100 or 50 level MNQ) | 5 |
| Confluence | Previous day high or low swept | 5 |
| Confluence | Weekly open level swept | 3 |
| VWAP | Entry within 15 points of session VWAP | +10 |
| VWAP | Entry beyond 40 points from session VWAP | -10 penalty |

**Grade thresholds:**

| Grade | Score | Action |
|-------|-------|--------|
| A+ | 90–100 | **Take — 1.0× size** |
| A | 80–89 | **Skip — not high enough** |
| B | 70–79 | Skip |
| C | below 70 | Skip |
| F | instant fail | Skip immediately |

**Instant fail deductions:**

| Condition | Deduction |
|-----------|-----------|
| FOMC/CPI/NFP within 30 min | minus 30 |
| NY Pre-open spread spike | minus 20 |
| H4 bias is NEUTRAL | minus 50 instant fail |
| Trade against H4 bias | minus 50 instant fail |
| MFFU daily loss at 80% | minus 25 |
| MFFU EOD DD within $200 | minus 50 instant fail |

---

## Dynamic Position Sizing with ATR

```mermaid
graph LR
    A[Get current ATR\nM5 period 14] --> B
    B[Calculate stop distance\nSweep extreme + ATR x 0.5] --> C
    C[Get account balance\nFrom MFFU account state] --> D
    D[Apply risk percentage\n0.5% of balance] --> E
    E[Calculate contracts\nRisk dollars divided by\nStop points x contract value] --> F
    F[Apply grade bonus\nA+ score 90-94 = 0.8x\nA+ score 95-99 = 1.0x\nA+ score 100 = 1.25x] --> G
    G[Round to whole contracts\nEnforce MFFU position limits] --> H[Place Order]
```

**MNQ vs NQ contract selection:**

| Account Size | Instrument | Value/Point | Max Contracts | Notes |
|---|---|---|---|---|
| $50k eval | MNQ | $2.00 | 15 MNQ | Precise sizing |
| $100k eval | MNQ or NQ | $2/$20 | 30 MNQ or 3 NQ | Transition size |
| $150k+ funded | NQ | $20.00 | 5 NQ | Full contracts |

---

## Exit Strategy

```mermaid
graph LR
    OPEN[Trade Opens\nFull position size] -->|Profit 1.0R| BE
    BE[Breakeven SL\nMoved to entry\nZero loss risk] -->|Profit 1.5R| TP1
    TP1[Close 25%\nPartial profit locked] -->|Profit 3.0R| TP2
    TP2[Close 50% of remaining\nMajor profit secured] -->|Profit 5.0R| TP3
    TP3[Close final 25%\nFull target achieved]

    OPEN -->|SL hit| LOSS[Maximum loss\n0.5% of account]
    BE -->|Returns to entry| ZERO[Breakeven exit\nZero loss]
```

---

## MFFU Compliance Rules — Built Into Every Trade

MyFundedFutures uses **EOD (End-of-Day) trailing drawdown** — the most bot-friendly
prop firm structure. Drawdown is calculated from your highest **end-of-session balance**,
not from intraday highs. Close all positions before 4:15 PM EST to lock in daily gains.

### Evaluation Account Rules ($50k)

| Rule | Limit | Bot Action |
|------|-------|------------|
| Profit target | $3,000 (6%) | Slow down when within $200 |
| Daily loss limit | $1,000 (2%) | Hard stop at $800 daily loss |
| Max EOD drawdown | $2,000 (4% trailing) | Hard stop when $200 from floor |
| Min trading days | 10 days | Track and report daily |
| Position closing | Flat by 4:15 PM EST | Force close all positions |
| Automation | Fully allowed | No restrictions |

### EOD Drawdown Calculation

```
Example progression:
Day 0: Balance $50,000 → Drawdown floor = $48,000
Day 1: Close at $50,800 → Drawdown floor moves to $48,800
Day 2: Close at $51,500 → Drawdown floor moves to $49,500
Day 3: Intraday dips to $50,200 then closes at $51,800 → Floor = $49,800
       (Intraday dip does NOT trigger violation — only EOD balance matters)
```

### Daily Compliance Sequence (built into mffu_compliance.py)

1. Session start: Read current balance and EOD DD floor from DB
2. Before each trade: Check if daily loss headroom > 2× risk/trade
3. Before each trade: Check if EOD DD floor headroom > 3× risk/trade
4. If profit target within $200: Reduce position size to 0.5×
5. Session end: Write EOD balance to DB, update trailing DD floor
6. Force close all positions at 4:00 PM EST

---

## Multi-Account Scaling — Path to 20 Funded Accounts

```mermaid
graph TD
    BUILD[Build and Validate\nSprints 1-8\nPaper trading confirmed] --> EVAL1

    EVAL1[Evaluation Account 1\n$50k MFFU\nSprint 9\nBot passes alone] --> FUNDED1

    FUNDED1[Account 1 Funded\n$812 per day\nSprint 10\nValidate live] --> SCALE5

    SCALE5[Run 4 More Evaluations\nSimultaneously\nSprint 11\n$620/mo per eval] --> FUNDED5

    FUNDED5[5 Accounts Funded\n$4,062 per day\nSprint 12\nAutomate handoff] --> SCALE10

    SCALE10[Run 5 More Evaluations\nSprints 12-13] --> FUNDED10

    FUNDED10[10 Accounts Funded\n$8,125 per day\nSprint 13] --> SCALE20

    SCALE20[Run 10 More Evaluations\nSprint 14] --> FUNDED20

    FUNDED20[20 Accounts Funded\n$16,250 per day\nGOAL ACHIEVED\nSprint 15]
```

### Multi-Account Orchestrator Design

Each funded account runs as an independent NT8 instance. One Python process manages all accounts.

```mermaid
graph TD
    ORCH[Python Orchestrator\naccount_manager.py\nOne process controls all] --> A1
    ORCH --> A2
    ORCH --> A3
    ORCH --> A20

    A1[Account 1\nNT8 Instance 1\nMFFU Credentials 1\nIndependent SQLite DB]
    A2[Account 2\nNT8 Instance 2\nMFFU Credentials 2\nIndependent SQLite DB]
    A3[Account 3\nNT8 Instance 3\nMFFU Credentials 3\nIndependent SQLite DB]
    A20[Account 20\nNT8 Instance 20\nMFFU Credentials 20\nIndependent SQLite DB]

    SIGNALS[Single Signal Engine\nSame SMC analysis\nSame Claude Sonnet call\nBroadcast to all accounts]

    SIGNALS --> ORCH
```

**Scaling principle:** Same signal, broadcast to all accounts. Claude Sonnet called once
per trade setup — not 20 times. Each account executes independently with its own risk limits.

---

## Contract Specifications

| Spec | MNQ | MES | NQ |
|------|-----|-----|----|
| Full name | Micro E-mini Nasdaq-100 | Micro E-mini S&P 500 | E-mini Nasdaq-100 |
| Exchange | CME Group | CME Group | CME Group |
| Contract value | $2 per point | $5 per point | $20 per point |
| Tick size | 0.25 points | 0.25 points | 0.25 points |
| Tick value | $0.50 | $1.25 | $5.00 |
| Trading hours | Sun 18:00–Fri 17:00 CT | Sun 18:00–Fri 17:00 CT | Sun 18:00–Fri 17:00 CT |
| Daily range (avg) | 200–500 points | 40–80 points | 200–500 points |
| Approx margin | $500–$1,500 | $600–$1,800 | $5,000–$15,000 |
| Bot status | **Active** | **Active** | Funded accounts only |

**Point value examples:**
- 10-point stop: MNQ = $20 risk | MES = $50 risk | NQ = $200 risk
- 25-point TP1 (2.5R on 10pt stop): MNQ = $50 | MES = $125 | NQ = $500
- 50-point TP2 (5R): MNQ = $100 | MES = $250 | NQ = $1,000

---

## Tech Stack

| Component | Tool | Purpose |
|-----------|------|---------|
| Trading Terminal | NinjaTrader 8 | Live data feed and order execution |
| Data Provider | Rithmic (via MFFU) | CME futures live data |
| NT8 Bridge | NinjaScript C# | SQLite candle export + order execution |
| Bot Language | Python 3.12 | All strategy and AI logic |
| AI | Claude Sonnet | Final GO/NO GO on every trade |
| Bridge Database | SQLite | Shared candle data and order signals |
| Trade Log | SQLite | Persistent trade history and performance |
| Dashboard | Python terminal | Live display — positions, P&L, compliance |
| News Filter | Hardcoded + calendar | FOMC/CPI/NFP/Fed event blocking |
| Backtesting | NT8 data export + Python | Historical NASDAQ 5-min simulation |

---

## Risk Rules — Non-Negotiable

- Daily loss $1,000 on MFFU $50k = full stop for that account that day (combined MNQ + MES)
- No daily trade count limit — only risk rules and compliance stop trading
- EOD drawdown within $200 of MFFU floor = no new trades
- 2 consecutive losses per instrument = 30-minute pause on that instrument
- Max 3 concurrent open positions per instrument (MNQ and MES tracked independently)
- Hard stop loss placed immediately on every single trade
- Breakeven SL moved to entry at exactly 1.0R — no exceptions
- Never move stop loss against trade direction
- News filter cannot be disabled under any circumstances
- PAPER_TRADING = True until Sprint 9 evaluation is ready
- All positions closed by 4:00 PM EST every day — flat before close
- Never commit .env file to GitHub

---

## File Structure

```
C:\Users\conno\NinjaKing\
  start_ninjakng.py              Main entry point
  config.py                      All constants and settings
  .env                           API keys — never commit
  requirements.txt               Python dependencies

  ninjakng_bridge\               NinjaScript C# files
    NinjaKingBridge.cs           Candle exporter + order executor
    NinjaKingMonitor.cs          Account balance and DD monitor

  data\
    nt8_reader.py                Reads candles from SQLite bridge
    session_filter.py            Kill zone detection — EST times
    news_filter.py               FOMC CPI NFP Fed earnings filter

  analysis\
    h4_bias.py                   H4 SMC BOS + EMA + RSI
    h1_structure.py              H1 Order Blocks + FVGs + CHoCH
    m5_entry.py                  M5 overnight sweep + ORB sweep + displacement + FVG
    confluence_scorer.py         0-100 scoring + dynamic thresholds
    technical_indicators.py      ATR + EMA + Volume + RSI + VWAP + ORB levels + regime

  ai\
    ninjakng_ai.py               Claude Sonnet GO/NO GO integration

  execution\
    risk_manager.py              MFFU-aware ATR position sizing
    signal_writer.py             Writes orders to SQLite for NT8
    trade_manager.py             TP/SL/breakeven monitoring
    mffu_compliance.py           EOD DD tracker + daily limits + flat-close

  monitoring\
    dashboard.py                 Live terminal display
    logger.py                    SQLite trade logging
    performance.py               Stats + per-session analytics

  backtesting\
    backtest_engine.py           Historical 5-min simulation
    run_backtest.py              CLI runner — quick/full/optimize modes

  scaling\
    account_manager.py           Multi-account orchestrator

  docs\
    ARCHITECTURE.md              This file
    SPRINT_PLAN.md               Development roadmap

  tests\
    test_connections.py          NT8 bridge + Anthropic API tests
    test_signals.py              SMC signal detection unit tests
    test_scanner.py              Live pipeline test
    test_mffu.py                 MFFU compliance rules tests

  logs\
    ninjakng.db                  SQLite auto-created

  shared\                        NT8 <-> Python bridge files
    candles\                     Auto-populated by NinjaScript
    signals\                     Order signals Python -> NT8
```
