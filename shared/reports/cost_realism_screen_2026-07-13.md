# Cost-realism screen -- the sweep edge vs REAL transaction costs (2026-07-13)

The first Databento screen used ATR-relative costs (0.07*ATR, calibrated to MNQ). For
MNQ that's fine (tiny tick vs big ATR), but for coarse-tick instruments it is ~3-4x too
low. For MCL, 0.07*ATR = 0.77 ticks round-trip -- physically impossible (you cannot enter
AND exit for less than one tick of cost). So the "11 robust" list was largely a cost
artifact. This screen re-tests with REAL per-instrument costs:

  round-trip cost = (spread_ticks + slip_ticks)*tick_size + commission_rt/point_value
  (spread=1 tick, slip=1 tick; specs = public CME, price scale matched to Databento)

## Result: only FINE-TICK instruments survive

| inst | ATR-cost t | REAL-cost t | cost/ATR | verdict |
|------|-----------:|------------:|---------:|---------|
| HO  | +2.74 | **+2.69** | 0.09 | **SURVIVES** |
| RTY | +2.48 | **+1.82** | 0.16 | **SURVIVES** |
| YM  | +2.21 | **+1.51** | 0.15 | **SURVIVES (marginal)** |
| RB  | +1.59 | +1.34 | 0.11 | collapses |
| CL  | +2.36 | +0.99 | 0.25 | collapses |
| ZS  | +3.79 | +0.99 | 0.74 | collapses |
| NG  | +2.53 | +0.65 | 0.37 | collapses |
| ZL  | +2.13 | +0.17 | 0.44 | collapses |
| ZW  | +2.54 | -0.25 | 0.90 | collapses |
| ZF  | +3.46 | -0.36 | 1.26 | collapses (confirmed artifact) |
| ZC  | +2.31 | -0.69 | 1.55 | collapses |

The rule is stark: when round-trip cost exceeds ~0.2*ATR, the tight-stop sweep can't
overcome it. Grains (1/4-cent = $12.50 ticks) run 0.7-1.55*ATR -- costs bigger than a
whole ATR. Only fine-tick instruments (HO, index micros) keep the edge.

## *** RED ALERT: MCL itself ***

MCL is our LIVE bot. Re-tested on its own NT8 data with correct micro specs
(tick 0.01, point_value $100, commission $1.40 rt):

| cost model | t | PF | exp/trade |
|------------|---|-----|-----------|
| 0.07*ATR (what VALIDATED it) | +2.73 | 1.38 | +0.224R |
| REAL 2-tick + comm (0.31*ATR) | **-0.07** | **0.99** | **-0.006R** |
| 1-tick optimistic (limit entry) | +0.96 | 1.12 | +0.079R (still not robust) |

**Under realistic costs, MCL's edge is gone** -- exactly breakeven-to-negative. The
validation that greenlit it (and the afternoon-session enablement, and the multi-
instrument screen) all used a cost assumption that is physically too low for a coarse-
tick instrument with tight ATR stops.

## What this means / decision

- We did NOT go live tonight on new instruments and did NOT build a multi-instrument
  live launcher. Deploying capital on edges the best available cost analysis says do not
  exist would multiply losses, not frequency. This vindicates the SIM gate -- do not skip.
- The only cost-robust survivors are HO and the index micros RTY->M2K / YM->MYM. Even
  those need live-fill validation before real size.

## Real next steps (in priority order)
1. MEASURE ACTUAL MCL FILLS. A backtest cannot tell us true slippage/spread -- only real
   fills can. Take a few live/sim MCL trades and log entry-vs-signal and exit-vs-target
   slippage. If real cost ~1 tick (good limit fills), MCL is marginal-positive; if ~2+
   ticks (market orders), MCL is dead. This is the ground truth the whole thing hinges on.
2. FIX COST-FRAGILITY. Two levers, each needs re-validation:
   (a) LIMIT entries at the sweep level (save the entry spread) -- but model non-fills.
   (b) WIDER stops/targets so cost is a smaller fraction of R (changes the edge).
3. If trading additions at all, only fine-tick survivors (HO, M2K, MYM), 1 contract,
   after their own live-fill check.
4. Re-pull metals (GC/SI/HG) with correct symbology to complete the universe.

Caveat on THIS screen: 2-tick round-trip is a reasonable MARKET-order estimate; good
limit fills could be ~1 tick. The MID column shows even then MCL is only marginal. So the
honest range for MCL is "dead to marginal," not "robust." That alone is reason to pause
and measure real fills before scaling.
