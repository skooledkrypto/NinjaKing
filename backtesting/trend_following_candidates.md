# Trend-Following Backtest Candidates — "Ride the Trend of the Day"

Candidates to **test**, not deploy on feel. Each has a hypothesis, exact backtestable
rules (real precomputed column names), and a validation plan. All rules are written
against the existing research harness so they drop straight in.

## Engine facts these rules are built on (verified 2026-07-06)

- **Scanner interface** (`backtesting/strategy_research.py`): `scan_x(df, i)` returns
  `{"direction": "LONG"/"SHORT", "entry_px": float, "stop_px": float, ["tp_px": float], ["r_target": float]}`
  or `None`. Register in `CANDIDATES` (line ~1046) and run `python -m backtesting.strategy_research --candidate N`.
- **Fill/cost model** (`simulate_signal`, line 272): entry filled at signal price **+ spread (0.25) + regime-scaled slippage** (1.5 pt base × `min(bar_range/ATR, 2.0)`); commission **$1.40/RT/contract**; MNQ **$2/pt**; 0.5% risk sizing, cap 5 contracts.
- **Exit model:** walks the next `max_bars` (default 60 M5 = 5h) for **first touch** of the target (`r_target`×R, default 1.5R, or explicit `tp_px`) or the stop; else **flat-close** at window end. **No trailing/structure exit exists.**
- **Loop guards** (`run_candidate`): kill-zone only, weekdays only, 12-bar cooldown, 6 trades/day cap.
- **Precomputed columns available:** `ema20, ema50, ema200, atr14, rsi14, vwap_session, dist_vwap_pts, session_high, session_low, prev_day_high, prev_day_low, range_5, range_20, body_ratio, ema20_slope, is_kill_zone, et_minute, et_date, et_weekday, tf_h4_bullish/bearish/neutral, h4_ema20/50, h4_rsi`.
- **Data:** `backtesting/MNQ {03-25,06-25,09-25,12-25,03-26,06-26}.Last.txt` — 1-minute front-month MNQ, ~**early 2025 → mid 2026 (~15–18 months)**, resampled to M5. Confirm exact bounds from the `is_oos_split()` IS/OOS print on first load.

## ⚠️ The exit gap (must read before trusting results)

"Ride the trend of the day" is fundamentally an **exit** idea — let winners run to the
session extreme or a structure break. The current sim only does fixed-R / flat-close.
So:

- **Testable today (no code change):** fixed multi-R targets (2R/3R), explicit `tp_px`
  (e.g. session extreme), and **hold-to-session-close** via `max_bars` set to reach 16:00
  ET (relies on `FLAT_CLOSE`). These give an honest *first-pass* edge read.
- **Requires a small sim extension:** true trailing / structure-break exits. Proposed
  add to `simulate_signal` — an `exit_mode` param, backward-compatible (default =
  current 1.5R):
  - `eod` — hold to 16:00 ET flat-close (approximate now via `max_bars`).
  - `ema_trail` — exit when close crosses back through `ema20` (long: close < ema20).
  - `trail_structure` — trailing stop = rolling N-bar swing low (long); exit when a
    bar low ≤ trail. Rides variable-length runs.
  ~30–40 lines, does not touch existing candidates. **Candidate 4 depends on this;
  Candidates 1–3 can be first-passed without it and refined with it.**

---

## ⚠️⚠️ The consistency-rule constraint (reshapes candidate ranking)

TradeDay enforces **no single day > 45% of total profit** (`config.MFFU_CONSISTENCY_MAX_PCT
= 0.45`; warn 0.35, reduce-size 0.40, abs cap `MFFU_CONSISTENCY_ABS_CAP = $1,500/day`).
A lucky home-run day **actively hurts**: it concentrates profit (raising the required
target — this is why the target jumped to $7,850 after one big day was ~100% of P&L) and
can be clipped by the daily cap.

**This is in direct tension with "ride the trend of the day."** Letting winners run
produces *lumpy* P&L — one huge trend day, many flat days — which is exactly what the
consistency rule punishes. For this eval we want **steady, modest daily profit**: frequent
smaller trades with fixed modest targets, not rare home-runs.

**Reconciliation:** use trend-following *entries*, but pair them with *consistent* exits
and sizing — fixed 1.5–2R targets and/or partial profit-taking, plus a daily stop-after-
target — rather than let-winners-run trailing. Then measure the **daily P&L distribution**,
not just total PF.

**Re-ranking by consistency-friendliness (for THIS eval):**

| Rank | Candidate | Profile | Fit |
|------|-----------|---------|-----|
| **1** | **#2 VWAP trend-follow** | many small trades/day, fixed 2R | **Best** — smoothest daily P&L |
| 2 | **#1 ORB** | 1 clean trade/day, fixed 2R | Moderate — steady if hit-rate holds; 1/day is lumpier |
| 3 | **#4 Momentum** | frequent, but shines only with a *trailing* exit | Only if run with **fixed** targets + daily cap (kills its main edge) |
| 4 | **#3 Trend-day + pullback** | trades only on rare trend days, holds to close | **Worst** — inherently lumpy/home-run; conflicts with the rule |

So: **lead with #2**, test #1 with fixed 2R, and treat #3/#4's "let it run" variants as
research curiosities for a *funded* (post-eval) account, not the eval itself. The already-
built `MFFU_CONSISTENCY_*` guards (stop/reduce at 35/40/45%, $1,500 abs cap) should be
left ON so a good day can't blow the ratio.

---

## Candidate 1 — Opening Range Breakout (ORB) on MNQ

**Hypothesis.** On trend days the NY session sets direction early; a decisive break of
the opening range continues. Range days chop — so we gate for range "normality" and
require a decisive breakout bar. Edge is directional persistence after 09:45 ET.

**Rules.**
- **Opening range:** high/low of the 09:30–09:45 ET M5 bars (3 bars). Columns: filter
  `et_minute` in [570, 585); track OR_high/OR_low (add as a per-day precompute or compute
  in-scanner from the day's bars).
- **Entry:** first M5 **close** beyond OR (long: close > OR_high; short: close < OR_low),
  between 09:45 and 11:00 ET. **One trade/day** (first valid breakout only — enforce with
  a per-day `entered` set in the scanner; the 6/day cap is not enough).
- **Filters (test each on/off):**
  - Breakout bar `body_ratio ≥ 0.5` (decisive, not a wick poke).
  - OR range normal: `0.5×atr14 ≤ OR_range ≤ 2.5×atr14` (skip micro-coils and gap blowouts).
  - Trend alignment: long only if `close > vwap_session`; short only if `close < vwap_session`.
  - Optional bias: `tf_h4_bullish` for longs / `tf_h4_bearish` for shorts (fewer trades, likely higher WR — compare).
- **Stop:** opposite side of the opening range (long: OR_low). If `entry − OR_low > 40pt`,
  fall back to `entry − max(1.0×atr14, 10)`; reject if still > 40 (sim caps at 40).
- **Target:** primary `r_target = 2.0`; comparison runs at `1.5`, `3.0`, and **EOD-hold**
  (`max_bars` to 16:00 + `ema_trail`). Breakouts have low base WR, so ≥2R is the honest test.
- **Cardinality:** ONE trade/day.

**Scanner sketch.**
```python
_orb_entered = set()  # reset per backtest run
def scan_orb(df, i):
    row = df.iloc[i]
    d, m = row["et_date"], int(row["et_minute"])
    if not (585 <= m <= 660) or d in _orb_entered:      # 09:45–11:00 ET, 1/day
        return None
    day = df[(df["et_date"] == d) & (df["et_minute"] >= 570) & (df["et_minute"] < 585)]
    if len(day) < 3: return None
    orh, orl = day["high"].max(), day["low"].min()
    atr = float(row["atr14"]); orr = orh - orl
    if not (0.5*atr <= orr <= 2.5*atr): return None
    if float(row["body_ratio"]) < 0.5: return None
    c, vw = float(row["close"]), float(row["vwap_session"])
    if c > orh and c > vw:
        _orb_entered.add(d); return {"direction":"LONG","entry_px":c,"stop_px":orl,"r_target":2.0}
    if c < orl and c < vw:
        _orb_entered.add(d); return {"direction":"SHORT","entry_px":c,"stop_px":orh,"r_target":2.0}
    return None
```

**Validation.** ~1 trade/day → ~250–330 total; OOS (30%) ≈ 80–110 trades (usable, watch
sample). Report after-cost PF, expectancy R, WR, max DD, and % of trend days captured.
Grid: {1.5R, 2R, 3R, EOD-trail} × {H4 filter on/off}. Tune on IS only.

---

## Candidate 2 — VWAP trend-follow (pullback continuation)

**Hypothesis.** In a trending session price stays one side of session VWAP; pullbacks
to VWAP that hold are continuation entries. Edge is buying dips in an up-session /
selling rips in a down-session, anchored to VWAP.

**Rules.**
- **Regime:** established one-sided VWAP — long-regime if `dist_vwap_pts > 0` for the
  majority of the last ~10 bars **and** the session earlier reached `dist_vwap_pts ≥ 0.5×atr14`
  (a real trend, not the first wobble). Symmetric for short.
- **Entry (pullback + hold):** bar tags VWAP (`low ≤ vwap_session ≤ high`) and closes
  back on the trend side with `body_ratio ≥ 0.4` (rejection). Long example: `low ≤ vwap`,
  `close > vwap`, `ema20 > ema50`.
- **Filters:** `ema20 > ema50` (long) as M5 trend confirm; optional `tf_h4_bullish`.
- **Stop:** below the pullback swing low = `min(low[i-2..i]) − 0.25×atr14` (long); ≤ 40pt.
- **Target:** `r_target = 2.0` primary; alt `tp_px = session_high` (ride toward the
  extreme); plus `ema_trail` EOD variant (needs extension).
- **Cardinality:** MANY (each qualifying pullback), naturally spaced by the 12-bar
  cooldown — the "add on pullbacks" style.

**Scanner sketch.**
```python
def scan_vwap_trend(df, i):
    row = df.iloc[i]; atr = float(row["atr14"])
    win = df.iloc[max(0,i-10):i+1]
    up = (win["dist_vwap_pts"] > 0).mean() >= 0.7 and (win["dist_vwap_pts"].max() >= 0.5*atr)
    dn = (win["dist_vwap_pts"] < 0).mean() >= 0.7 and (win["dist_vwap_pts"].min() <= -0.5*atr)
    lo, hi, c, vw = float(row["low"]), float(row["high"]), float(row["close"]), float(row["vwap_session"])
    if up and lo <= vw <= hi and c > vw and float(row["ema20"]) > float(row["ema50"]) and float(row["body_ratio"]) >= 0.4:
        stop = float(df.iloc[max(0,i-2):i+1]["low"].min()) - 0.25*atr
        return {"direction":"LONG","entry_px":c,"stop_px":stop,"r_target":2.0}
    if dn and lo <= vw <= hi and c < vw and float(row["ema20"]) < float(row["ema50"]) and float(row["body_ratio"]) >= 0.4:
        stop = float(df.iloc[max(0,i-2):i+1]["high"].max()) + 0.25*atr
        return {"direction":"SHORT","entry_px":c,"stop_px":stop,"r_target":2.0}
    return None
```

**Validation.** Sample-rich (multiple/day) → best OOS statistics of the four. After-cost
PF, expectancy, WR; sensitivity on the regime-strictness (0.7 fraction, 0.5×ATR).

---

## Candidate 3 — Trend-day identification + pullback entry

**Hypothesis.** ~20–30% of days are "trend days" (open near one extreme, close near the
other, shallow counter-moves). If we can flag a trend day **early (~by 10:30 ET)** from
structure, pullback entries in the trend direction have outsized expectancy because the
day keeps extending.

**Rules.**
- **Trend-day proxy (computable by 10:30 ET), long version:**
  - Displacement: `session_high − day_open ≥ 1.5×atr14` by 10:30.
  - Location: current close in top 30% of the session range so far.
  - One-sided VWAP: `dist_vwap_pts > 0` for ≥ 80% of session bars so far.
  - Range expansion: session range so far ≥ `0.6 × (prev_day_high − prev_day_low)`.
  (Symmetric for a short trend day.) Add a `trend_day_long/short` precompute column.
- **Entry:** after confirmation, first pullback to `ema20` **or** `vwap_session` in the
  trend direction (reuse Candidate 2's pullback trigger). 1–2 entries/day max.
- **Stop:** below pullback swing low (long); ≤ 40pt.
- **Target:** the purest ride — **hold to session close** (`max_bars` to 16:00, or
  `trail_structure`). Also report a fixed `3.0R` comparison.
- **Cardinality:** 1–2/day, trend days only.

**Validation.** Requires the `trend_day_*` classifier column first. **Sample-constrained**
— trend days are a minority (~60–90 trades/yr) so OOS may be thin; flag as *inconclusive*
if OOS < 40 trades and pool across all six contracts. Headline metric: expectancy on
trend days vs the all-days baseline (does early classification actually add edge?).

---

## Candidate 4 — Momentum continuation with structure-break exit

**Hypothesis.** Strong momentum bars (large body, range expansion) aligned with higher-TF
bias continue; the edge is in **letting the run go and exiting on a structure break**,
not a fixed target. Fixed-R will *understate* this — the whole point is variable-length winners.

**Rules.**
- **Entry:** M5 bar with `body_ratio ≥ 0.7` **and** `range ≥ 1.3×atr14` (displacement),
  in the direction of `tf_h4_bullish/bearish`, with `dist_vwap_pts` on the same side.
  Enter at the displacement bar close (or a 25% retrace of it).
- **Stop:** below the displacement bar low (long); ≤ 40pt.
- **Exit (the point):** `trail_structure` — trail under the rolling N-bar (e.g. 3) swing
  low; exit when a bar low ≤ trail. **Requires the sim exit extension.**
- **Cardinality:** MANY (each fresh displacement), cooldown-gated.

**Validation.** Two-stage: (1) *entry-quality* first pass with fixed `1.5R` and `3R` to
confirm the entries aren't garbage; (2) *real* test with `trail_structure` once the sim
extension lands. Compare avg win R and win-length distribution vs fixed-R — the thesis is
"bigger, fewer-but-longer winners." Also test the extension against Candidate 1–3 to see
if trailing beats fixed-R everywhere.

---

## Shared validation protocol (applies to all four)

1. **Data / period.** MNQ 1-min exports (6 contracts), resampled M5, ~early 2025 → mid
   2026. Print exact IS/OOS bounds from `is_oos_split()` on first load.
2. **Out-of-sample discipline.** Design and tune **only** on the IS 70%. Run OOS 30%
   **once**, untouched, and report it separately. Re-tuning on OOS = burning the OOS.
3. **Costs always on.** Commission $1.40/RT/contract + 0.25 spread/side + regime-scaled
   slippage. **No frictionless runs.** Then a **slippage-sensitivity sweep** (there's
   already `run_slippage_sensitivity.py`) — the edge must survive **2× slippage**.
4. **Acceptance bar (all after costs, on OOS) before *any* live consideration:**
   - Profit factor ≥ **1.3**
   - Expectancy ≥ **+0.15R / trade**
   - Max intraday DD within eval limits (< $800/day, < $2,000 trailing)
   - **≥ 40 OOS trades** (else label "insufficient sample — inconclusive," don't advance)
   - IS→OOS degradation < **30%** (overfit guard)
   - **CONSISTENCY (eval-critical):** on the daily-P&L series — **max single day ≤ 30% of
     total profit** (buffer under the firm's 45% cap), **≥ 55% green days**, and the **top
     2 days ≤ 50% of total**. Report mean/median/std of daily P&L and the daily-P&L curve.
     A strategy that clears PF but concentrates profit in 1–2 days **fails this eval** even
     if profitable — reject or redesign toward smaller/more-frequent wins.
5. **Robustness checks.** Per-contract and per-quarter P&L breakdown (no single expiry
   carrying it); long-only vs short-only symmetry; with/without the H4 filter; a random-
   entry / shuffled-signal control to confirm the edge isn't just "MNQ drifted up."
6. **Cross-check vs incumbent.** Run on the same period as the current SMC strategy — is
   trend-follow additive (low correlation of daily P&L) or redundant?
7. **Only after OOS passes** → forward-test on Sim101 (paper) before the eval sees it.
   Nothing goes live on backtest alone.

## Suggested order of work

1. Add the `exit_mode` extension to `simulate_signal` (unlocks EOD/trail for #1–#4).
2. Candidate **2 (VWAP trend-follow)** first — sample-rich, cleanest OOS read.
3. Candidate **1 (ORB)** — canonical, 1/day, easy to reason about.
4. Candidate **4 (momentum + trail)** — needs the extension; tests the "let it run" thesis.
5. Candidate **3 (trend-day)** last — needs the classifier column and is sample-thin.
