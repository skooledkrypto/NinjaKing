# Frequency exploration -- can other charts add to the MCL sweep edge?  (2026-07-13)

Goal: increase trade frequency by finding OTHER instruments where the validated
ATR-relative liquidity-sweep edge is profitable. Method: `run_multi_instrument.py`
first-pass IS/OOS screen on all instruments with data, then `walk_forward.py`
(5 expanding folds, embargo, pooled t-stat, train-only thresholds) on anything the
screen flagged PROMISING. A real edge is positive in MOST folds with pooled t > 1.5 --
not one lucky window. The screen ALONE is not trustworthy (gold once screened PF 1.60
and failed robustness).

## Results

| SYM | setups | months | screen (OOS) | walk-forward verdict | action |
|-----|-------:|-------:|--------------|----------------------|--------|
| MCL | 382 | 30 | PF 1.63 | **ROBUST** (t=2.66, 5/5 folds, PF 1.46) | LIVE (with afternoon) |
| ZS (soy) | 88 | 18 | PF 1.07 | untestable (<100 setups) | export 2.5yr+ history, re-test |
| ZN (10Y) | 70 | 18 | PF 1.14 | untestable (<100 setups) | export 2.5yr+ history, re-test |
| MGC (gold) | 119 | 12 | PF 1.90 but IS neg | screen-inconsistent | more history; do not wire |
| MNQ | 224 | 18 | PF 0.91 | REJECT (dead) | do not trade |
| MHG (copper) | 159 | 18 | PF 0.66 | REJECT | no |
| MBT (bitcoin) | 103 | 12 | PF 0.39 | REJECT | no |
| M6B (GBP) | 62 | 12 | PF 0.59 | REJECT | no |
| M6A (AUD) | 35 | 12 | PF 1.35 (n=10) | REJECT | no |

## Verdict

**No other chart is currently a trustworthy way to add frequency.**
- MCL remains the ONLY robust edge (walk-forward reconfirmed, t=2.66, 5/5 folds --
  and this is WITH the afternoon session now included, so afternoon did not break it).
- ZS and ZN screened positive but have too few setups (88 / 70) to survive a 5-fold
  walk-forward -- which also means they are LOW FREQUENCY, the opposite of the goal.
  They are a WATCH LIST: export 2.5yr+ history (like MCL's 31 files) and re-run
  walk-forward before trusting or wiring either.
- Everything else is rejected by out-of-sample evidence. Do not wire.

## The real frequency win this session

Enabling the **MCL AFTERNOON session** (13:30-15:30 ET), previously gated OFF by an
MNQ-era config flag: +2.4 trades/mo, +$2609, PF 1.70 -- the single strongest MCL
session, holds OOS, doesn't break robustness. Shipped (config.AFTERNOON_SESSION_ENABLED
= True; see run_mcl_session_test.py).

## Next actions (human-in-loop, evidence-gated)
1. Watch MCL live with afternoon on; let the journal + mcl_reflect.py accumulate.
2. To pursue ZS/ZN: export 2.5yr+ NT8 history for each, re-run walk_forward.py.
   Only wire an instrument that is positive in >=66% of folds with pooled t > 1.5.
3. Refine INSTRUMENT_SPECS (point_value/spread/commission) before trusting absolute $.
