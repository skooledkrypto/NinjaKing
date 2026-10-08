# How We Actually Pass a Challenge — Hypotheses & Evidence (2026-07-17)

Research session, Fable 5. **No strategy changes were made.** Three new research
scripts were added (`backtesting/run_pass_sim.py`, `run_micro_screen.py`,
`run_freq_grid.py`) — all free, local, using data we already have (2.5 years of
Databento 1-min bars, Jan 2024 -> Jul 9 2026).

---

## 1. The honest starting point (live audit)

- 8 closed live trades in ~2 months: 50% WR, **+$137.90 net**, PF 1.16.
- The account's +$3.5k is ~96% from the untracked 10-contract orphan (luck on a
  bug), not the strategy. We have never legitimately been on pace to pass.
- The new multi-instrument runner (live since 7/12) is fine mechanically, but at
  1 contract per trade the median risk is **$25-27/trade** on MCL/MYM — about
  0.05% of the account, 10x below the intended 0.5%.
- Good news verified in code: the live exit (2.0x stop, 3R target, no breakeven
  move) **matches the validated config exactly**. The entry edge is not the problem.

## 2. Root cause: throughput, not win rate

At current sizing the whole book expects **+$16-28/day**. The $7,850 target is
~1.5 years away at that rate. That is the entire reason we have not passed — not
win rate, not setup quality, not "the market changed."

Win rate is confirmed (again) to be the wrong dial: the sweep's profitable shape
IS ~37-44% WR at 3R. Every high-WR config we ever tested was either losing or a
backtest mirage (the 88% WR / PF 8 numbers).

## 3. New evidence from this session's backtests

### a. Per-instrument yearly expectancy (validated 2.0x/3R exit, real micro costs)

| Root (micro) | n | trades/mo | 2024 exp | 2025 exp | 2026 exp | verdict |
|---|---|---|---|---|---|---|
| CL (MCL) | 353 | 11.7 | +0.30R | +0.29R | **-0.05R** | flagship DECAYED in 2026 |
| YM (MYM) | 412 | 13.6 | +0.06R | +0.48R | +0.33R | healthy |
| RTY (M2K) | 374 | 12.4 | +0.01R | +0.11R | +0.28R | improving |
| GC (MGC) | 282 | 9.3 | +0.19R | +0.33R | **+0.41R** | REJECT verdict FLIPS -> keep |
| HG (MHG) | 293 | 9.7 | +0.04R | +0.56R | +0.24R | **new: t=+3.10, best in book** |
| SI (SIL) | 274 | 9.1 | +0.04R | +0.20R | **+0.61R** | new: robust 5/5 folds |
| ES (MES) | 383 | 12.7 | -0.02R | +0.25R | +0.38R | new: marginal-robust |
| NQ (MNQ) | 413 | 13.7 | +0.01R | +0.34R | +0.37R | **revived by the wider exit** |
| 6E/6A/6B | — | — | — | — | — | still rejected (FX has no edge) |

Notes:
- The old MGC REJECT came from 6 thin NT8 files; 2.5 years of Databento data says
  gold is robust every year. The old MNQ "dead" verdict was under the OLD tight
  exit; under the validated 2.0x/3R exit NQ walks forward at t=+2.49.
- On the "AI bots are killing the edge" worry: only CL decayed. Six of eight
  instruments have their BEST or near-best expectancy in 2026. The sweep class is
  not dying in our data — edge rotates between instruments, which is exactly why
  breadth (+ the edge_decay monitor) is the defense.

### b. Frequency grid (wick/displacement gates, CL/YM/RTY)

Loosening entry gates buys only +10-20% more trades (edge holds or slightly
improves — e.g. YM (0.10, 0.25): t=+3.62, 5/5 folds). Conclusion: **gates are not
the frequency lever; breadth is.** 3 instruments = ~34 trades/mo; 8 instruments =
~70-83 trades/mo.

### c. Monte Carlo TradeDay pass simulator (the missing tool, now built)

Simulates the real eval rules (target $7,850, $800 bot day-stop / $1,000 hard,
$2,000 EOD trailing DD, 45% consistency, 5 profitable days) on block-bootstrapped
day sequences from the validated trade streams. 3,000 sims per cell. Headline cells:

| Book / sizing | regime | pass% | bust% | median time |
|---|---|---|---|---|
| Current (3 inst, 1 contract) | full | ~0-43% | ~1% | 9-12+ months (timeout) |
| 4-book, 0.25% risk | full / 2026 | 51% / 66% | 46% / 26% | ~7 mo |
| 7-book no-MCL, 0.25% risk | **2026** | **86%** | 14% | **~4.5 mo** |
| 8-book, 0.25% risk | 2026 | 77% | 22% | ~6 mo |
| any book, 0.5% risk | any | 17-41% | 59-83% | 1-2.5 mo |
| any book, 1.0% risk | any | 10-20% | 80-90% | 2-4 wks |

Structural findings:
- **The $2,000 trailing DD is the binding constraint.** Pass probability peaks at
  ~0.25% risk/trade (~$125, i.e. ~6% of the drawdown). At 0.5%+ the most likely
  outcome is bust at every speed. This matches the research memory: ~70% of eval
  failures are sizing/sequencing.
- Honest expectation at the sweet spot: **pass probability ~50-85%** (full-history
  vs 2026-regime bounds), median 3-6 months. An eval is a repeated bet: at ~60%
  per attempt, two attempts ~84%, three ~94%. Budget eval fees accordingly.
- The consistency rule almost never binds at 0.25% sizing (a 3R win is ~$375).

## 4. Hypotheses, ranked by expected impact

**H1 — Size to ~0.25% risk per trade (kill the 1-contract cap after integrity is
proven).** Current sizing makes passing mathematically impossible; 0.25% is the
pass-probability optimum under the $2k trailing DD. Do NOT go to 0.5%+ to "pass
fast" — that flips the odds to majority-bust. Validation: already Monte-Carlo'd;
needs only execution-integrity clearance to deploy.

**H2 — Widen the book to 7-8 instruments (add MHG, SIL, MNQ, MES; keep MGC).**
Doubles frequency (34 -> 70+ trades/mo) with instrument diversification, which is
both the profit lever and the defense against single-instrument decay (see CL).
MHG is the strongest edge in the entire book (t=+3.10) and is currently blocked
only by a broken NT8 data feed — fixing that feed may be the single
highest-value infrastructure task we have. Validation: formal per-instrument
walk-forward re-run (done here at screen level), then 1-contract live validation
per instrument as per existing protocol.

**H3 — Demote or bench MCL until edge_decay turns back up.** 2026: -0.05R over 72
trades while everything else improved. Not statistically damning yet, but with 7
healthy instruments there is no reason to carry the one decayed one at full
weight. Validation: run `edge_decay.py` monthly; re-admit on a positive quarter.

**H4 — Raise MAX_CONCURRENT_POSITIONS from 2 to 3-4 once the book widens.** At
cap 2 the 8-book skips 682 setups (25%); at cap 4 it skips 283. Aggregate risk at
0.25%/trade with 4 concurrent = 1% of account = well inside the daily stop.
Validation: pass-sim already models it; verify margin usage on TradeDay micros.

**H5 — Stagger 2-3 eval accounts.** With ~60% pass odds per attempt, sequential
single-account attempts waste calendar time. Multiple accounts running the same
signals at slightly different sizings smooths the "one bad streak = start over"
problem. MUST first verify TradeDay multi-account/copy-trade rules — this was
already flagged in memory as unverified. Validation: read TradeDay ToS; ask
support in writing.

**H6 — Reconcile the flat-close mismatch.** Backtest lets trades run up to ~7.5h;
live force-flattens at 16:30 ET. Afternoon entries (13:30-15:30) may be
systematically truncated live vs backtest. Free test: re-run the walk with exits
clamped at 16:30 and compare expectancy; if afternoon decays, tighten the
afternoon entry cutoff instead.

**H7 — Wire the news filter into run_multi.py.** The +/-2min CPI/NFP blackout
exists in `data/news_filter.py` but is NOT called in the live entry path (only
the FOMC/EIA calendar in config is). Cheap consistency fix; validate by
event-tagging historical trades to measure impact first.

**H8 (deprioritized) — Loosen gates (0.10/0.25 wick/disp).** Buys ~10-15% more
trades, walk-forward holds, but it's re-tuning on the same data. Only worth
doing after H1-H4, validated on fresh OOS data.

## 5. What was deliberately NOT done

- No config, sizing, or instrument changes. Live bot untouched.
- No new AI/LLM anything (settled: AI stays off the trigger).
- No MIM revival, no FX, no MBT (all remain killed on evidence).

## 6. Caveats

- 2026-only cells rest on 47-90 trades/instrument — real but small samples; the
  truth likely sits between the full-history and 2026-only numbers.
- The simulator assumes backtest fills (bar-close entries, modeled slippage);
  live fill quality is still UNPROVEN (8 trades, empty execution ledger). Scaling
  size multiplies execution bugs by the same factor. The position-integrity gate
  (Phase 0) must be green — ~15-20 clean reconciled fills — before H1 deploys.
- Screen-level walk-forwards for the 4 new instruments are not yet the full
  formal validation battery; run it before enabling any of them live.
