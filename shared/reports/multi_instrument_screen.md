# Multi-Instrument Sweep Screen -- First Pass
**Date:** 2026-07-08
**Tool:** `backtesting/run_multi_instrument.py` (ATR-normalized sweep+FVG, cost-modeled, IS/OOS)
**Purpose:** screen uncorrelated instruments for the sweep edge before wiring any live.

## Method + honesty caveats
- SIMPLIFIED screen, NOT the production scanner. The MNQ *control* fires ~14/mo at
  PF~1.15 IS / ~0.9 OOS -- weaker than the real multi-gate sweep, so absolute numbers
  UNDERSTATE what a faithful port would do. Use this to rank sign-of-edge, not for $.
- Costs are ATR-relative (calibrated so MNQ ~= its real 1.5pt slip / 0.25pt spread) so
  they scale honestly across instruments. Commission $1.40 RT ($2.50 MBT).
- Contract point-values confirmed against the research report. WR/PF/expectancy-SIGN are
  robust to small spec errors; absolute $ are not.
- Bar for "PROMISING": >=20 IS + >=10 OOS trades, positive $ AND PF>1 in BOTH windows.

## Results (0.5% risk, 5-cap, TP1=1.5R)

| Sym | IS trades | IS WR | IS PF | IS $ | OOS trades | OOS WR | OOS PF | OOS $ | Verdict |
|-----|-----------|-------|-------|------|------------|--------|--------|-------|---------|
| MNQ (control) | 159 | 46.5% | 1.15 | +2451 | 65 | 41.5% | 0.91 | -701 | control |
| **MCL** (crude) | 53 | 49.1% | 1.50 | **+1524** | 26 | 65.4% | 2.36 | **+2203** | **PROMISING** |
| MGC (gold) | 83 | 39.8% | 0.91 | -791 | 36 | 55.6% | 1.90 | +2947 | reject (trap) |
| M6A (AUD) | 25 | 28.0% | 0.28 | -475 | 10 | 30.0% | 1.35 | +75 | reject |
| M6B (GBP) | 49 | 51.0% | 1.03 | +18 | 13 | 38.5% | 0.59 | -74 | reject |
| MBT (BTC) | 81 | 45.7% | 1.03 | +205 | 22 | 31.8% | 0.39 | -1093 | reject |

## Read
- **MCL (crude) is the only clear winner** -- positive in BOTH windows, WR 49%->65%,
  PF 1.5->2.36, ~11-13/mo, and this is WITHOUT the EIA news filter the research says it
  needs (so it should only improve). Crude is also the best correlation diversifier to
  Nasdaq (~ -0.2). This is the one to port faithfully + validate live at 1 contract.
- **MGC (gold) is a TRAP: negative IS (-$791), positive OOS (+$2947).** Same
  fingerprint as the shelved EMA-bounce (great OOS, losing IS = regime variance, not
  edge). Do NOT trust the OOS number. Matches the discipline in strategy_research_final.md.
- M6A / M6B / MBT: no robust edge. MBT confirmed poor fit (CME BTC went ~24/7 on
  2026-05-29 -- no session structure left to sweep).

## Caveats before acting on MCL
- Only ~8 months of MCL data (short IS/OOS windows) -- export more history to confirm.
- 26 OOS trades is a small sample. Positive but not bulletproof.
- Screen omits the production sweep's extra gates AND the mandatory EIA (Wed 10:30 ET)
  / API / OPEC news blocking -- both must be added for a real MCL deployment.

## Recommendation
1. Export MORE MCL history (12-18 mo) and re-run to confirm the edge holds.
2. Build a faithful MCL port of the production sweep + an EIA/OPEC news filter.
3. Live-validate MCL at MES_MAX-style 1-contract cap behind the real-account kill switch.
4. Do NOT wire MGC/M6A/M6B/MBT.
