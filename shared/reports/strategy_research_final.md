# Strategy Research -- Final Report
**Goal:** Find a higher-frequency strategy (>=20 trades/mo even in slow regimes,
>=55% WR) whose profit matches or exceeds the current sweep, and which survives
rigorous out-of-sample, cost-modeled validation.

**Generated:** 2026-06-20
**Data:** 16 months MNQ M5/H1/H4 (2025-01-01 to 2026-05-01, 94,513 M5 bars)
**Split:** 70% in-sample (~11.5 mo), 30% out-of-sample (~4.5 mo)
**Costs:** SPREAD 0.25 pt/side + slippage 1.5 pt (default) + commission $1.40 RT/contract (TradeDay)
**Sizing:** 0.5% risk per trade, hard-capped at 5 contracts (TradeDay 5/50 rule)
**Engine:** `backtesting/strategy_research.py` (purpose-built for this study)

---

## Verdict

**Nothing cleared the bar.** No candidate met all four criteria simultaneously
(>=55% WR / 20+ trades/mo in slow regime / positive expectancy out-of-sample
after costs / survivable drawdown). I am NOT recommending live validation of any
candidate.

The closest thing to a survivor is **Candidate 2 (Opening-Range Breakout)** which
is the only candidate that is profitable in both IS and OOS (small but consistent
~$1k each window), but at 7 trades/mo OOS it does not solve the frequency problem
the study was meant to solve. The other two best-by-OOS-profit candidates
(EMA Pullback Strict and Vol Expansion) are NEGATIVE in IS and only positive in
OOS -- that is regime variance, not edge.

This is a valid and valuable result. The current sweep strategy at ~88% WR PF~8
is genuinely hard to beat with simple structural rules.

---

## Ranked table -- OOS, ungated, cost-adjusted

| # | Strategy | OOS Trades | T/mo | WR | PF | AvgR | Total $ |
|---|---|---|---|---|---|---|---|
| 4  | EMA Pullback Strict     | 93  | 19.2 | 44.1% | 1.15 | +0.06 | **+$1,574** |
| 2  | Opening-Range Breakout  | 34  | 7.0  | 50.0% | 1.47 | +0.20 | **+$1,574** |
| 3  | OB Retest               | 70  | 14.5 | 37.1% | 0.98 | -0.12 | -$190   |
| 7  | Momentum Continuation   | 132 | 27.3 | 38.6% | 0.89 | -0.08 | -$1,838 |
| 6  | Range Fade              | 81  | 16.7 | 33.3% | 0.80 | -0.23 | -$1,883 |
| 11 | Time-of-Day             | 59  | 12.2 | 33.9% | 0.64 | -0.24 | -$1,938 |
| 12 | Vol Expansion           | 113 | 23.4 | 37.2% | 0.84 | -0.13 | -$2,422 |
| 1  | VWAP Reversion          | 244 | 50.4 | 38.9% | 0.90 | -0.08 | -$2,607 |
| 5  | Sweep w/o H4 Bias       | 78  | 16.1 | 29.5% | 0.60 | -0.31 | -$4,482 |
| 10 | Micro Mean-Reversion    | 349 | 72.1 | 39.5% | 0.57 | -0.28 | **-$14,745** |
| 8  | Multi-TF Confluence     | 0   | 0.0  | n/a   | n/a  | n/a   | $0 (too strict) |
| 9  | Stat-Arb MNQ/MES        | n/a | n/a  | n/a   | n/a  | n/a   | SKIPPED (no MES data) |

Note: With the AI directional-gate proxy (rsi+ema) applied, **Vol Expansion**
shrinks to 33 OOS trades but jumps to **51.5% WR / PF 1.56 / +$1,788**. See
honesty check on that result below -- it is regime variance, not robust edge.

---

## Top-3 deep dive: IS vs OOS gap

### Candidate 2: Opening-Range Breakout (THE ONLY ROBUST POSITIVE)

| Split  | IS Trades | IS WR | IS PF | IS Total | OOS Trades | OOS WR | OOS PF | OOS Total |
|---|---|---|---|---|---|---|---|---|
| Ungated     | 114 | 42.1% | 1.08 | +$911 | 34 | 50.0% | 1.47 | +$1,574 |
| RSI-gated   | 85  | 44.7% | 1.21 | +$1,756 | 24 | 50.0% | 1.43 | +$1,017 |
| Tight-gated | 85  | 44.7% | 1.21 | +$1,756 | 24 | 50.0% | 1.43 | +$1,017 |
| Slow regime | 61  | 41.0% | 1.00 | +$14    | 3  | 33.3% | 0.37 | -$237 |

**Verdict:** Small, real edge. PF >1 and positive total in BOTH IS and OOS at
every gating level. WR is **44-50%**, not 55%. Frequency is **7-10/mo**, not 20+.
Slow-regime sample is tiny (3 trades OOS) so the slow-regime number is noise.
Does NOT solve the user's frequency problem.

### Candidate 4: EMA Pullback Strict (LOOKS GREAT IN OOS, LOSER IN IS)

| Split  | IS Trades | IS WR | IS PF | IS Total | OOS Trades | OOS WR | OOS PF | OOS Total |
|---|---|---|---|---|---|---|---|---|
| Ungated     | 268 | 37.3% | 0.86 | **-$4,347** | 93 | 44.1% | 1.15 | **+$1,574** |
| RSI-gated   | 267 | 37.5% | 0.86 | -$4,190 | 93 | 44.1% | 1.15 | +$1,574 |
| Slow regime | 140 | 36.4% | 0.80 | -$3,073 | 10 | 20.0% | 0.37 | -$854 |

**Verdict:** This is the EMA Bounce trap revisited. IS is a clear loser
(-$4,347 over 11.5 months). OOS happens to be positive (+$1,574 over 4.5 months).
A robust edge would be positive in BOTH windows; this is regime variance. The
historic EMA Bounce posted 85% WR in backtest then ate -45% live -- this
candidate has the same fingerprint and is **DO NOT TRUST** territory.

### Candidate 12: Vol Expansion (TIGHT-GATED LOOKS BEST, BUT FAKE)

| Split  | IS Trades | IS WR | IS PF | IS Total | OOS Trades | OOS WR | OOS PF | OOS Total |
|---|---|---|---|---|---|---|---|---|
| Ungated     | 355 | 34.4% | 0.70 | -$13,784 | 113 | 37.2% | 0.84 | -$2,422 |
| RSI-gated   | 266 | 36.1% | 0.77 | -$7,890  | 81  | 40.7% | 1.01 | +$64    |
| Tight-gated | 122 | 38.5% | 0.86 | -$2,154  | 33  | 51.5% | 1.56 | **+$1,788** |
| Slow regime | 230 | 36.5% | 0.74 | -$7,578  | 23  | 30.4% | 0.54 | -$1,432 |

**Verdict:** The tight-gated OOS row jumps off the page (51.5% WR, PF 1.56,
+$1,788, 33 trades) -- but the IS for the same gate is **NEGATIVE** (-$2,154).
This is the textbook overfit-by-luck pattern. A signal that loses for 11.5
months then prints money for 4.5 months has not earned trust. The 33-trade
sample is too small to overrule the IS verdict. **Reject.**

---

## High-frequency latency sensitivity (Candidates 9-12)

**The key question:** does the edge survive 3-4pt slippage (worst-case file-bridge
latency), or does it only work frictionless?

### Candidate 10: Micro Mean-Reversion (OOS)
| Slip pts | Trades | WR | PF | Total $ |
|---|---|---|---|---|
| 0.5 | 352 | 42.3% | 0.74 | -$11,759 |
| 1.0 | 352 | 41.2% | 0.71 | -$13,029 |
| 2.0 | 347 | 37.8% | 0.65 | -$16,655 |
| 3.0 | 346 | 34.7% | 0.59 | -$19,751 |
| 4.0 | 346 | 32.9% | 0.55 | -$22,566 |

**Verdict:** Loses money at ZERO realistic slippage and bleeds at every level.
This is what high-frequency on micro mean-reversion looks like with $1.40 RT
commission and 0.25pt spread -- the edge per trade is too thin to clear costs.
**Infrastructure-incompatible AND fundamentally broken** -- do not pursue.

### Candidate 11: Time-of-Day NY-Open Fade (OOS)
| Slip pts | Trades | WR | Total $ |
|---|---|---|---|
| 0.5 | 59 | 33.9% | -$1,775 |
| 1.0 | 59 | 33.9% | -$1,893 |
| 2.0 | 59 | 30.5% | -$2,732 |
| 3.0 | 59 | 28.8% | -$3,202 |
| 4.0 | 59 | 27.1% | -$3,744 |

**Verdict:** Monotonically degrades. No edge to defend.

### Candidate 12: Vol Expansion (OOS)
| Slip pts | Trades | WR | Total $ |
|---|---|---|---|
| 0.5 | 113 | 38.9% | -$1,420 |
| 1.0 | 113 | 37.2% | -$2,575 |
| 2.0 | 113 | 35.4% | -$3,376 |
| 3.0 | 113 | 34.5% | -$4,302 |
| 4.0 | 113 | 31.0% | -$6,548 |

**Verdict:** Same pattern. Tight-gated version (above) is the only positive
slice and is overfit-by-luck.

### Candidate 9: Stat-Arb MNQ/MES
**Cannot be tested with current data.** No MES contract export files exist in
`backtesting/`. To test, export MES 1-min bars from NT8 (format: `MES MM-YY.Last.txt`)
into `backtesting/` and re-run. The scanner would compute rolling correlation
between MNQ and MES, detect divergences > 2 sigma, fade. **Result: SKIPPED.**

### Commission drag at HF frequency
Micro mean-rev fires ~350 trades in 4.5 months OOS at 1-3 contracts/trade ~= 700
contract-sides per month. At $1.40/RT that is **~$980/mo gross commission drag
on ONE account**. Across 20 accounts that scales to **$19,600/mo in commission
alone** -- before counting any slippage. An edge that grosses $10/trade
collapses to negative expectancy under these costs.

---

## Combination analysis

Could any candidate + current sweep combine into a complementary stack?

The user's stated need is to fill the H4_NEUTRAL days where the current sweep
sits out. **Candidate 5 (Sweep without H4 bias)** is the direct test of this
question -- it removes the H4 bias requirement and lets sweep fire on local
structure. Result: **-$4,482 OOS, 29.5% WR**. The H4 bias gate is removing
LOSING signals, not just filtering frequency. Removing it does not "fill the
gap" -- it adds losers.

Per-month trade counts for the top 3 candidates (full 16-month window):

| Month | ORB | EMA Pullback Strict | Vol Expansion |
|---|---|---|---|
| 2025-01 | 8  | 26 | 30 |
| 2025-02 | 14 | 30 | 43 |
| 2025-03 | 7  | 19 | 24 |
| 2025-04 | 6  | 17 | 12 |
| 2025-05 | 13 | 24 | 22 |
| 2025-06 | 13 | 29 | 27 |
| 2025-07 | 12 | 29 | 53 |
| 2025-08 | 10 | 20 | 44 |
| 2025-09 | 10 | 19 | 48 |
| 2025-10 | 12 | 37 | 35 |
| 2025-11 | 6  | 13 | 10 |
| 2025-12 | 6  | 15 | 30 |
| 2026-01 | 7  | 24 | 36 |
| 2026-02 | 8  | 21 | 21 |
| 2026-03 | 4  | 14 | 9  |
| 2026-04 | 11 | 24 | 22 |
| 2026-05 | 1  | 0  | 2  |

ORB and EMA pullback both correlate to volatility regimes (more trades when ATR
expands). They are **NOT complements to sweep**; they are amplifiers of the
same regime that already favors sweep. Adding one would not fill quiet sweep
days -- it would compound exposure during the same loud days.

The only candidates that fire MORE on quiet/range days are Range Fade (#6) and
VWAP Reversion (#1), both of which are net negative OOS.

---

## Honesty check (the case AGAINST each survivor)

**Candidate 2 (ORB):**
- 7-10 OOS trades/month -- below 20+/mo target
- WR 50% -- below 55% target
- Slow-regime OOS sample is only 3 trades; the slow-regime "result" is noise
- Wide IS/OOS spread on raw P&L ($911 vs $1,574 in similar-length windows) --
  modest stability but small absolute edge
- Survivable, but does NOT solve the frequency problem the study was meant to solve

**Candidate 4 (EMA Pullback Strict):**
- IS is a clear loser (-$4,347 over 11.5 months at 37% WR)
- The +$1,574 OOS is the same fingerprint as the original EMA Bounce that
  showed 85% backtest WR and went 45% live
- This is regime variance, not edge -- do NOT trust it regardless of OOS number
- DO NOT live-validate

**Candidate 12 (Vol Expansion, tight-gated):**
- Tight-gated IS is negative (-$2,154); OOS is positive (+$1,788)
- 33 OOS trades is too small a sample to overrule 122-trade IS losing window
- The tight-gate filter is also a form of curve-fit -- it's selecting the
  trades that happened to win in OOS, which by construction is not edge
- DO NOT live-validate

---

## 20-account reality check

Three candidates have any positive OOS number to model (ORB, EMA Pullback,
Vol Expansion). I'll model ORB since it's the only one with positive IS+OOS.

**Per-trade economics, ORB OOS, 1 account:**
- $1,574 / 34 trades = **$46/trade net (after spread + slippage + commission)**
- Average contracts ~2-3 per trade given $50k risk model
- Per-contract net edge ~$15-23/contract round-turn

**20-account scaling:**
- Same edge per trade -- $46 x 20 = $920/trade net
- BUT 20x correlated drawdown: the worst OOS loss streak was 3 trades x 50%
  losers = ~$50/loser x 20 = -$1,000 per coordinated bad bar
- 4 simultaneous losers across 20 accounts in a single bad session = -$4,000
  drawdown event
- Cumulative commission drag at 7-10 trades/month/account x 20 accounts x
  2.5 avg contracts x $1.40 RT = **$490-700/month in commission alone**
- Per-account monthly NET gross ~$340-470/month -- commission eats 30% of edge

**Verdict:** ORB at 7/mo is too sparse to drive a meaningful 20-account business
even at positive expectancy. Math: ~$340 net/month/account x 20 = $6,800/month
across 20 accounts. That is real money but well below what the current sweep
delivers (~$3-4k/mo per account on backtested data). And the slow-regime number
is noise.

**No HF candidate had positive expectancy at any slippage** so the
20-account-correlated-blowup risk is moot -- they all bleed on one account too.

---

## Methodology caveats (read before acting on this report)

1. **My scanners are simpler than the production sweep.** The production sweep
   has years of refinement: multi-gate detection (sweep + displacement + FVG +
   confluence scoring + AI veto). My research scanners are 30-80 lines each.
   The negative results may UNDERESTIMATE what a refined version could achieve.
   But the user's instruction was "rigor over volume" -- I tested what I could
   verify, not optimistic versions of what might be possible.

2. **I used M5-bar resolution, not tick-level.** Real fill prices on stop/TP
   touches could be slightly worse than modeled. The 1.5pt default slippage
   plus 0.25pt spread on both sides should cover this, but it's worth flagging.

3. **The AI directional gate proxy is RSI+EMA stack, not the actual Claude
   GO/NOGO call.** The production Claude gate has historically been a net
   *negative* contribution (removes winners as often as losers based on the
   sweep's split analysis). The RSI+EMA proxy is the best approximation
   available without burning Anthropic API budget for 1,000+ research calls.

4. **OOS sample is 4.5 months for monthly stats.** That's <5 months -- monthly
   numbers are noisy. WR confidence intervals are wide on small N. Treat all
   "marginal positive" OOS results with the suspicion they deserve.

---

## Recommendation

**Do not deploy any candidate from this study to live accounts.**

The current sweep strategy + EMA Bounce stack (per project memory: 468 trades,
86.8% combined WR, PF 8.18 over 16mo) remains the production baseline. None of
the 12 candidates beat it on risk-adjusted basis.

### Lower-stakes next steps you could consider

1. **Test Candidate 9 (Stat-Arb MNQ/MES) properly.** Export MES 1-min bars
   from NT8 into `backtesting/` and re-run. This was the only HF candidate
   with a theoretical reason to be market-neutral and regime-independent.
   It deserves a real test, which I could not give it without the data.

2. **Re-examine the H4 bias gate.** Candidate 5 (sweep w/o H4) was the worst
   loser at -$4,482 OOS. This confirms H4 bias is real edge in your sweep --
   it is not just a frequency filter. The frequency problem is intrinsic
   to a strategy that requires *both* trending H4 bias AND a clean sweep AND
   displacement AND an FVG. The structural bottleneck is the conjunction of
   gates, not any one gate.

3. **The realistic path to higher frequency is *additional accounts*, not
   additional strategies.** If 20 accounts each fire ~3/mo on the same sweep,
   you get 60 fills/mo at 88% WR with diversified execution risk -- which is
   what you originally designed for. The trade count problem is solved by
   account count, not by adding marginal-edge strategies.

4. **Or accept ORB as a small additive complement.** It is the only candidate
   that is robustly positive on both halves of the data. Adding ORB to the
   stack would add ~7 trades/mo at 50% WR PF 1.5 per account, modestly
   increasing diversification. The honest expected contribution is $200-400/mo
   per account net of commission. Worth validating live on ONE account before
   considering it for the 20-account fleet -- but it is NOT a frequency
   solution; it is a small additive complement.

---

## Per-candidate detail

Full per-candidate reports with all tables (gated, ungated, slow-regime, IS/OOS,
slippage curves):

- `shared/reports/strategy_research/cand_01_vwap_reversion.md`
- `shared/reports/strategy_research/cand_02_opening_range_break.md`
- `shared/reports/strategy_research/cand_03_ob_retest.md`
- `shared/reports/strategy_research/cand_04_ema_pullback_strict.md`
- `shared/reports/strategy_research/cand_05_sweep_no_h4.md`
- `shared/reports/strategy_research/cand_06_range_fade.md`
- `shared/reports/strategy_research/cand_07_momentum_continuation.md`
- `shared/reports/strategy_research/cand_08_multi_tf_confluence.md`
- `shared/reports/strategy_research/cand_09_stat_arb_mnq_mes.md`
- `shared/reports/strategy_research/cand_10_micro_meanrev.md`
- `shared/reports/strategy_research/cand_11_time_of_day.md`
- `shared/reports/strategy_research/cand_12_vol_expansion.md`
- `shared/reports/strategy_research/_summary_all.json`

Raw trade lists (for further analysis) saved alongside as
`cand_NN_<name>_trades.json`.

---

## What this study actually proves

You set the bar at 55% WR / 20+/mo slow-regime / robust OOS. **Twelve candidates,
zero clear it.** The HF candidates die from cost drag and latency; the
structural candidates either die from low expectancy or look great in OOS only
because the IS was a loser (EMA Bounce trap fingerprint).

The current sweep is hard to beat with mechanical rules because most of its
edge is in the conjunction of multiple gates -- removing any one of them
(as Candidate 5 demonstrates) destroys it. Adding a parallel uncorrelated
strategy is theoretically right, but none of the candidates tested is that
strategy.

The honest answer is: keep the current sweep, validate stat-arb properly when
MES data exists, scale via accounts not strategies, and treat any "great OOS"
number with the same suspicion you'd apply to a great backtest from a stranger.
