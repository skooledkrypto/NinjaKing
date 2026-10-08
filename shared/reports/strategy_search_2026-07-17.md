# Strategy Search #2 — Surviving the Changing Market (2026-07-17)

Research session #2, Fable 5. **No live changes made.** New research scripts:
`backtesting/run_mim_es.py`, `run_loose_ml_gate.py`, `run_rotation_test.py`.
All experiments free (local data). Platform note: the ~$80 platform is
**Databento** — $55.01 of credit spent, roughly $70 left for new data.

---

## 0. First, a correction that changes the picture

The "$16-28/day" number that alarmed you is **not the edge — it's the edge
strangled by the 1-contract cap** (~$25-27 risked per trade instead of the
intended $125-250). The same signals at the pass-optimal 0.25% sizing project
roughly **$40-75/day** on the current 3-4 instrument book and **~$100+/day on an
8-instrument book** — those are the numbers the Monte Carlo passed evals with
(50-86% pass probability). The edge did not disappoint; the sizing was never
turned on. Also: 8 live trades (mostly losers) is statistical noise — at 40% WR,
seeing 4-6 losers in 8 trades is expected even when everything works.

So: we do not need to abandon the strategy. But you're right that the market
rotates (MCL proved it), and this session found real upgrades.

## 1. Experiment results

### a. MIM on ES — the shelved "best academic edge" — KILLED for good
We finally had the ES data MIM was shelved for. Result: **t = -3.75, negative
every year 2024/2025/2026**. The best-published intraday edge (JFE 2018/2021)
is not just decayed on modern data — it's inverted (and the inversion is too
thin to trade after costs). Lesson confirmed: published edges die; our
walk-forward discipline is the moat. MIM is permanently closed.

### b. "Loose cannon + AI gate" — your idea, tested honestly — HALF WORKS
Loose scanner (wick 0.02 ATR, displacement 0.10 ATR, NO H4 gate, cooldown 6):
17,706 candidates over 30 months across 8 roots. Walk-forward, thresholds
train-only, 5 expanding folds:

| Selector | n/mo | WR | exp | t | folds+ |
|---|---|---|---|---|---|
| All loose signals | 586 | 30.4% | **-0.081R** | -6.2 | 0/5 |
| ML picks from loose (top 40%) | 238 | 35.6% | -0.020R | -1.1 | 2/5 |
| ML picks from loose (top 20%) | 115 | 40.4% | +0.073R | +2.7 | 5/5 |
| Mechanical gate (H4 + 0.35 disp) | 108 | 40.0% | +0.244R | +7.4 | 5/5 |
| **Mechanical gate + ML approval** | **56** | **47.5%** | **+0.367R** | **+8.5** | **5/5** |

- The loose cannon unfiltered is a money incinerator, and AI **cannot replace**
  the mechanical filters (every prior "AI on the trigger" verdict stands).
- **But AI as a SECOND OPINION on mechanically-valid setups is the strongest
  new lead since the sweep itself**: +50% per-trade expectancy, WR 40->47.5%,
  positive in all five walk-forward folds. Model = gradient boosting on the
  chart's numbers (RSI, VWAP/EMA distances, displacement, H4 stack, time-of-day),
  OOS AUC 0.571 — a weak signal that compounds into a real filter.
- Catch: it takes ~half the trades, so total R is lower. The design answer is
  **TIERED SIZING**: mech-only trades at ~0.1% risk, mech+AI-approved at
  ~0.3% risk. Keeps all the frequency, concentrates risk on the better half.
  Rough projection: ~$135/day vs ~$94/day flat — plus a better drawdown profile
  (higher WR = shorter loss streaks = fewer eval busts).

### c. Dynamic instrument rotation — neutral as profit, REAL as defense
Trailing-6-month positive-expectancy roster (no look-ahead): identical per-trade
expectancy vs static (+0.278R vs +0.279R) — rotation is not a profit source.
BUT the rule **benched CL automatically starting 2026-01** — six months before
we caught the decay by hand. Worth running as an automated monthly demotion
(via edge_decay.py) rather than a hard on/off switch.

## 2. The LLM question, answered straight

Dead (tested, multiple ways, stays dead): LLM/vision reading chart images
(AUC 0.474), LLM directional prediction (~coin flip), AI replacing the
mechanical filters (section 1b, again).

Alive:
- **The GBM second-opinion gate (1b) IS "AI dictates when the cannon fires"** —
  done with the kind of AI that is backtestable, free, and reproducible.
- If you want the literal LLM version a fair shot: run an **LLM shadow gate** —
  on every mech-passed live signal, ask Claude for GO/NO-GO + reasoning,
  LOG ONLY (advisory, like the position monitor). After ~100 signals, compare
  its picks vs the GBM's picks vs taking everything. Costs cents per call from
  the existing API key, risks nothing, and settles the question with OUR data
  instead of another argument.

## 3. How to spend the ~$70 Databento credit

1. **Extend history to 2019-2023** for the core roots (YM, GC, HG, SI, NQ, ES,
   RTY, CL): ~$5-7/root for 5 more years -> ~$45-55. Buys: 7.5-year walk-forwards
   (covers the 2020 crash + 2022 bear = regime stress tests the 2.5y sample
   can't), and 3x training data for the ML gate.
2. **A small tick/BBO sample** (1-2 weeks, MCL+MYM) to measure REAL spread/slip
   vs our modeled 1-tick each — validates the fill model live scaling depends on. (~$5-10)
3. Keep the remainder as buffer for monthly 1-min updates (~$1/root).

## 4. Ranked hypotheses (the path forward)

**H1 — Tiered sizing with the ML gate** (new, this session): mech gate stays the
trigger; GBM approval decides 0.1% vs 0.3% risk. Validate: re-run pass-sim with
tiered streams; formal per-instrument walk-forward; then paper-shadow the model
live for 2-4 weeks before it touches sizing.

**H2 — Widen the book to 7-8 instruments + 0.25% base risk** (carried from
report #1, still the biggest single lever): MHG feed fix first (t=+3.10 edge
sitting idle behind a broken data feed).

**H3 — Automated monthly demotion** (rotation-as-defense): trailing-6mo
expectancy < 0 -> instrument drops to 1-contract validation size until it
recovers. Would have benched CL in January.

**H4 — LLM shadow gate on live signals** (your ask, fair test, zero risk):
log-only GO/NO-GO on every mech-passed signal; judge at n=100.

**H5 — Deep-history revalidation** (Databento spend): re-run the whole
validation battery on 7.5 years; anything that survives 2019-2026 including
two bear markets earns real confidence for the "future market."

**H6 — Reconcile flat-close + wire news filter** (carried from report #1,
cheap correctness).

**H7 — Fresh strategy families: only event-driven remains untested.** Every
price-pattern family we've tried (breakout, VWAP-reversion, ORB, EMA bounce,
micro mean-reversion, time-of-day, MIM) is tested-dead. The one untested lead
from the research shortlist: **EIA crude inventory surprise drift** (needs a
free EIA actual-vs-consensus feed). Worth one build IF crude re-enters the book.

**H8 — Do NOT restart broad strategy search.** 12 candidates + 3 families +
MIM have all died under walk-forward. The evidence says the sweep is real and
the upgrades are in the meta-layer (sizing tiers, breadth, defense, AI gate) —
that IS the adaptation to the changing market.

## 5. Honest caveats
- ML gate results are screen-level: pooled model, one architecture, thresholds
  a priori but single-run. Needs per-instrument checks + more history (H5 helps).
- All numbers assume backtest fills; live execution integrity is still the
  unproven link (8 trades, orphan incident). Phase-0 (~15-20 clean reconciled
  fills) remains the gate before ANY sizing increase.
- 2026 slices are 47-127 trades per instrument — real but small.
