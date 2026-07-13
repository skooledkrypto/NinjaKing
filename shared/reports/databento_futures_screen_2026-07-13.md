# Databento futures sweep screen -- 24 instruments, deep data (2026-07-13)

Pulled 2.5yr of 1-minute continuous futures (Databento GLBX.MDP3, $40.53 of the $125
free credit) and ran the validated ATR-sweep through a 5-fold walk-forward, R-based,
2R target. ROBUST bar = same one MCL passed: n>=40 setups, folds+ >=66%, pooled totalR>0,
pooled t>1.5. This is a SCREEN: robust here earns a faithful port + live 1-contract SIM
validation, NOT a live switch-on.

## ROBUST (11) -- ranked by pooled t-stat

| inst | sector | t | pooled PF | exp/trade | folds+ | setups | note |
|------|--------|---|-----------|-----------|--------|--------|------|
| ZS  | grain  | +3.73 | 2.03 | +0.50R | 5/5 | 145 | **strongest; REPLICATES the prior thin-data signal** |
| ZF  | rate   | +3.41 | 1.95 | +0.48R | 5/5 | 134 | **SUSPICIOUS -- see caveat; likely cost artifact** |
| HO  | energy | +2.65 | 1.44 | +0.26R | 4/5 | 270 | heating oil; on par with MCL |
| ZW  | grain  | +2.48 | 1.67 | +0.37R | 5/5 | 121 | wheat |
| NG  | energy | +2.42 | 1.33 | +0.20R | 4/5 | 372 | natural gas; high frequency |
| RTY | index  | +2.37 | 1.33 | +0.20R | 4/5 | 374 | Russell 2000 |
| ZC  | grain  | +2.26 | 1.75 | +0.40R | 5/5 | 86  | corn |
| CL  | energy | +2.26 | 1.32 | +0.20R | 3/5 | 353 | full-size crude = MCL's parent (correlated, confirms edge) |
| YM  | index  | +2.10 | 1.27 | +0.17R | 5/5 | 412 | Dow |
| ZL  | grain  | +2.06 | 1.47 | +0.28R | 4/5 | 150 | soybean oil |
| RB  | energy | +1.51 | 1.25 | +0.15R | 4/5 | 249 | gasoline; marginal (t just clears bar) |

## REJECT (9)
ES (t+0.86), NQ (t+1.23) -- primary indices, over-arbitraged (matches MNQ being dead).
ZN (t-0.42), ZB (t-0.24) -- 10Y/30Y rates negative. **ZN kills the prior thin-data
"promising" read (70 setups) -- a small-sample mirage.**
ZM (t+1.33) -- soybean meal, marginal miss. 6E/6J/6B/6A (FX majors, all weak), 6C (t-0.55).

## INCONCLUSIVE -- data artifact (3)
GC / SI / HG (metals): 3-6 setups only. The continuous `.c.0` mapping returned sparse
data (15-30k bars vs 300-880k for others). NOT a real rejection -- re-pull with correct
COMEX metals symbology before judging.

## What this means

The edge is SECTOR-COHERENT, which is the strongest sign it is real and not data-mined:
- ENERGY: 4/4 robust (CL, NG, RB, HO) -- MCL's home complex, fully confirmed.
- GRAINS: 4/5 robust (ZS, ZC, ZW, ZL; ZM near-miss) -- a NEW coherent complex.
- INDICES: secondary (YM, RTY) robust; primary (ES, NQ) reject -- the less HFT-saturated
  indices keep the edge; the crowded ones lose it. Economically sensible.
- RATES: reject (ZN, ZB); ZF a lone outlier (treat as artifact).
- FX: uniformly no edge (efficient/arbitraged).

Commodities with genuine session-driven liquidity sweeps show the edge; over-arbitraged
financials do not. That story is believable, and the frequency prize is large: the energy
+ grain complex offers many uncorrelated-ish setups per month vs MCL alone.

## CAVEATS (be honest before trusting magnitudes)
1. COSTS are ATR-relative, calibrated to MNQ. This UNDERSTATES cost on tick-constrained
   instruments (rates worst) -> ZF's PF 1.95 is almost certainly inflated; its neighbors
   ZN/ZB reject, so ZF is likely a cost/roll artifact, not a real edge. The SIGN and
   fold-consistency are robust; absolute expectancy is NOT until per-instrument spreads/
   ticks are modeled.
2. No event gating. Grains have USDA/WASDE report days (huge gaps); energy has EIA; all
   need event-day handling before live.
3. Screen only. Next gate = faithful port + live 1-contract SIM fills (what MCL passed).

## NEXT STEPS (evidence-gated, no live change yet)
1. Per-instrument cost realism: model real tick/spread per instrument, re-screen. This
   vets ZF and shrink-tests the commodity winners. DO THIS before believing any $ figure.
2. Deployment priority (robustness x frequency x diversification x liquidity):
   tier 1 = ZS (strongest, replicated), NG + HO (energy, high freq); tier 2 = ZW, ZC,
   ZL (grains), RTY/YM (index diversification). CL adds frequency but is correlated to MCL.
   ZF = hold pending cost check.
3. Re-pull GC/SI/HG with correct symbology.
4. Build multi-instrument live infra (generalize run_mcl) -- gated on live SIM validation.

Raw per-instrument log: databento_futures_screen_2026-07-13.txt
Spend: $40.53 of $125 credit (ledger backtesting/.cache/databento_spend.json).
