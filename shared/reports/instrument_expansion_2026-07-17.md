# Instrument Expansion + Strategy Fixes — IMPLEMENTED (2026-07-17)

Session #3. This session Connor approved changes, so unlike the two hypothesis
reports, **code was changed** (Python side only — no C# changes, no recompile
needed). Everything below is either implemented or explicitly listed as a manual
NT8 step for Connor.

---

## 1. The instrument hunt — COMPLETE universe map

Every CME/CBOT/NYMEX/COMEX root we can access has now been screened under the
validated exit (2.0x stop / 3R, real costs, 5-fold walk-forward). This session
added ZB, ZN, ZM, 6J, 6C (cached) and PL, PA, LE, HE, KE (pulled today, $2.14).

**IN THE BOOK (tradeable micros, walk-forward robust):**

| Micro | Root | WF t | 2026 exp | Median $risk/ct | Status |
|---|---|---|---|---|---|
| MYM | YM | +3.38 | +0.33R | ~$25 | LIVE, cap raised to 5 |
| MGC | GC | +2.55 | **+0.41R** | ~$76 | LIVE, cap 2 |
| MHG | HG | +3.19 | +0.24R | ~$44 | enabled, cap 2 — **NT8 feed broken (fix = top priority)** |
| SIL | SI | +2.39 | **+0.61R** | ~$166 | NEW: enabled via 0.35% single-trade allowance, cap 1 |
| MES | ES | +2.04 | +0.38R | ~$43 | NEW: validation mode cap 1 (needs NT8 chart) |
| MNQ | NQ | +2.54 | +0.37R | ~$91 | NEW: validation mode cap 1 (needs NT8 chart) |
| MCL | CL | +2.10* | **-0.05R** | ~$27 | **DEMOTED** to 1-contract until edge_decay recovers |
| MBT | BTC | +2.40 | — | ~$42 | blocked: no NT8 crypto data feed |

**CONDITIONAL (robust edge, no micro exists — full-size only):**
- HO (heating oil): t=+4.08, the strongest edge anywhere. ~$411/contract risk —
  revisit when funded or take only its tightest-stop setups.
- NG (natgas): t=+2.77, ~$255/contract — borderline; same treatment.

**REJECTED THIS SESSION (completes the map):** ZB, ZN (rates), ZM (soymeal),
6J (yen), LE (cattle), HE (hogs), PL/PA (platinum/palladium — too thin to even
form setups). **WATCHLIST (positive but under the bar):** 6C (+0.25R, n=79),
KE wheat (+0.19R, n=111). **Previously rejected, stands:** M2K (micro commission
eats the edge, t=+1.46), FX micros, grains, MET.

**Bottom line: the book goes from 3 instruments to 7 enabled (5 live-ready once
NT8 charts exist), ~60-70 setups/month.** There is no "lots more instruments"
beyond this — we have now screened everything accessible. Further frequency comes
from the meta-layer (concurrency, ML tiering), not new markets.

## 2. The 60% win-rate answer (exit ladder, tested not argued)

| Config | WR | exp/trade | ~$/mo @0.25% | verdict |
|---|---|---|---|---|
| 1R target + ML gate | **60.9%** | +0.139R | ~$600 | exists! but ~13 months to target |
| 2R + ML gate | 50.9% | +0.262R | ~$1,200 | middle ground |
| 3R all setups | 39.6% | +0.234R | ~$2,700 | current config |
| 3R tiered (all small + ML-approved big) | ~40-47% | best blend | ~$2,800+ | recommended next step |

A 60%+ WR configuration **does exist** (1R target + ML approval, 5/5 walk-forward
folds positive) — but it earns ~60% less and cannot pass an eval in reasonable
time. WR and eval-passing speed are opposing goals on this edge. The path that
satisfies the intent behind the ask (smoother equity, fewer streaks, learning
from our own logs) is the **tiered ML sizing**, where win rate on the big-sized
trades runs ~47-51% and rises as the model retrains on accumulating journal data.
That retraining loop IS "reflection making us smarter over time," formalized.

## 3. Implemented today (Python only — live next session)

1. **config.py**: `RISK_PCT` 0.5% -> **0.25%** (the Monte-Carlo pass-probability
   optimum; do NOT raise to pass faster). New `MAX_SINGLE_TRADE_RISK_PCT=0.35%`
   1-contract allowance so SIL/wide-MGC setups trade instead of being skipped.
2. **run_multi.py**: sizing uses the new budget + allowance; **news blackout
   filter finally wired** into the entry path (was built but never connected).
3. **instruments.py**: SIL/MES/MNQ enabled (validation caps), MYM cap 5, MGC cap
   2, MHG cap 2, **MCL demoted to 1-contract** (2026 decay), commission fields
   completed, `benchmark_exp_r` added per instrument,
   `MAX_CONCURRENT_POSITIONS` 2 -> **3**.
4. **mcl_reflect.py**: new **ROSTER HEALTH** section — every ALL-reflection now
   compares each instrument's trailing-183-day live expectancy to its validated
   benchmark and emits an ACTION (OK / WATCH / DEMOTE / insufficient-sample),
   using the exact rule that would have benched MCL in January. Reflections now
   drive add/remove decisions instead of describing the past. Verified running.

Aggregate exposure check: 3 concurrent x 0.25% = ~0.75% ($375) worst-case open
risk, vs the $800 day-stop — bounded.

## 4. What Connor must do in NT8 (I can't do these from Python)

1. **Fix the MHG (copper) data feed** — the single highest-value task: a t=+3.19
   edge is idle because the chart shows no bars. Check the CME metals data
   subscription / reload the MHG contract; when `mhg_m5.csv` updates, set
   `nt8_ready=True` for MHG in instruments.py.
2. **Add three charts** (same recipe as MYM/MGC: NinjaKingBridge indicator +
   NinjaKingStrategy on each): **SIL, MES, MNQ**. When each writes its
   `<inst>_m5.csv` + `state_<INST>.txt`, flip its `nt8_ready=True`.
3. No C# changes were made — **no recompile, no version bump needed.**

## 5. Databento budget

$57.15 spent, **~$42.85 remaining** (ledger budget $100). Today's spend: $2.14
for PL/PA/LE/HE/KE (all rejects — cheap certainty). Per Connor's call, NO
2019-2023 history (changing market makes it low-value). Remaining credit is
reserved for: monthly 1-min refreshes (~$1/root — keeps walk-forwards and the ML
gate current), and a tick/BBO sample to validate real slippage before cap raises.

## 6. Next steps (in order)

1. Connor: NT8 chart work (section 4). Bot trades MYM/MGC/MCL tonight at new
   sizing either way.
2. Watch the first sessions at 0.25% sizing — execution integrity (~15-20 clean
   reconciled fills) is still the gate before any cap raise beyond validation.
3. Me (next session): pass-sim the tiered-ML book; build the live ML-gate shadow
   (log-only GO/NO-GO + size tier per signal) so it can be judged on real
   signals before touching sizing; optional LLM shadow alongside for comparison.
