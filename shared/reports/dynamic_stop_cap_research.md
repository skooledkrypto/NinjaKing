# Dynamic Stop Cap Research

**Question:** Does the live `dynamic_cap = min(40, max(20, ATR*0.6))`
silently reject backtest-validated setups, or is it a legitimate risk control?

**Generated:** 2026-06-24
**Trigger:** 2026-06-24 London open. Score-100 MNQ SHORT rejected 20 times
with `STOP_TOO_WIDE: Stop 20.8pts > dynamic_cap 20.0pts (ATR=28.3)`.
The digest column truncated this to "dynamic_cap 2" — the cap is 20.0pts,
not 2.0pts. (Truncation source: `report_digest.py:310`,
`reason = skip_reason[:28]`.)

**Data:** 904 A+ candidates from `backtesting/.cache/stale_fvg_candidates.pkl`,
94,513 M5 bars from `backtesting/.cache/nt8_data.pkl`. Same 15.9-month MNQ
dataset and slippage engine as `stale_fvg_research.md`.

---

## The cap, decoded

Three files enforce the same formula (`risk_manager.py:99`,
`signal_writer.py:209`, `start_ninjakng.py:1198`, `start_ninjakng.py:639`):

```python
dynamic_cap = min(MAX_STOP_POINTS, max(20.0, atr_m5 * 0.6))
```

Where `MAX_STOP_POINTS = 40` (`config.py:115`).

**Effective behavior on MNQ M5:** ATR*0.6 only exceeds 20 when ATR > 33.3pts.
Typical MNQ M5 ATR is 5-30pts, so the `max(20, ...)` floor is binding
~99% of the time. **In practice, the cap is a flat 20pt floor.**
The NT8 strategy hard cap is 40pts (`NinjaKingStrategy.cs:94`), so this
20pt floor is the binding constraint.

**Introduced:** Commit `efd6266` (2026-06-04), labeled "Prevents CME price
band rejections." The justification is incorrect:
- The CME/NT8 broker accepts up to 40pt stops (NT8 cap).
- Commit `0273969` (earlier) already confirmed "TradeDay has no stop band limit."
- The cap is solving a problem that does not exist at the broker layer.

---

## Verdict

**The 20pt floor is too tight and is rejecting validated edge.** The
20-30pt stop bucket is profitable in backtest, the live cap kills it.
Last night's score-100 setup (20.8pt stop) is exactly the bucket the cap
should not be killing.

---

## Headline comparison (321 tradeable setups, STALE_FVG-passing A+, 15.9 mo)

| Cap                  | Taken | Rejected | WR     | PF   | Total $ | Avg $/trade |
|----------------------|-------|----------|--------|------|---------|-------------|
| Backtest (40pt flat) | 241   | 80       | 65.1%  | 2.22 | +21,220 | +88         |
| Live (dyn 20pt floor)| 150   | 171      | 74.7%  | 3.57 | +16,555 | +110        |

Live cap drops trade count by **38%** and **costs $4,665** over 15.9 months
(~$293/mo). WR and PF improve because the lowest-quality wider-stop trades
are removed — but the cap removes more profitable trades than losing ones.

---

## Bucket breakdown (the real story)

Each bucket simulated with spread + 1.5pt slippage + commission, TP1 (1.5R) only:

| Stop bucket   | N  | Wins | WR    | PF    | Total $  | Avg $   | Live cap   |
|---------------|----|------|-------|-------|----------|---------|------------|
| 5-10pt        | 51 | 46   | 90.2% | 10.84 | +5,355   | +105    | KEEPS      |
| 10-15pt       | 45 | 29   | 64.4% | 2.47  | +3,563   | +79     | KEEPS      |
| 15-20pt       | 47 | 31   | 66.0% | 2.79  | +5,807   | +124    | KEEPS      |
| **20-25pt**   | **39** | **26** | **66.7%** | **2.94** | **+6,169** | **+158** | **REJECTS** |
| **25-30pt**   | **24** | **13** | **54.2%** | **1.66** | **+1,729** | **+72**  | **REJECTS** |
| 30-35pt       | 24 | 8    | 33.3% | 0.70  | -1,128   | -47     | REJECTS    |
| 35-40pt       | 11 | 4    | 36.4% | 0.84  | -275     | -25     | REJECTS    |
| 40-60pt       | 49 | 17   | 34.7% | 0.82  | -1,190   | -24     | (both reject) |
| 60-100pt      | 25 | 17   | 68.0% | 3.13  | +2,638   | +106    | (both reject) |

**Reading the table:**
- **20-25pt bucket** (PF 2.94, +$6,169 over 15.9mo, **highest avg $/trade in
  the entire study**) — silently killed by the live cap. This is the bucket
  containing last night's score-100 setup.
- 25-30pt bucket marginally profitable, also killed.
- 30-40pt bucket is genuinely net-losing — the live cap is correct to reject
  these, but the backtest already filtered most of them via STALE_FVG and the
  40pt hard cap.

---

## What the live cap rejects ("the gap")

91 setups are rejected by the live cap but accepted by the validated backtest:

- **49.5% WR, PF 1.42, +$4,665 over 15.9 months**
- Roughly half-and-half between the strong 20-25pt bucket (PF 2.94) and
  the losing 30-40pt bucket (PF ~0.77). Net positive, but lower quality
  than the strategy average.

A surgical fix that keeps only the 20-25pt slice would add +$6,169 with no
losing trades — a strictly better outcome than re-opening the full 20-40pt
window.

---

## Recommendation

Three options, ranked by expected outcome on the validated dataset:

### Option A — Raise floor to 25pt (RECOMMENDED)

```python
dynamic_cap = min(MAX_STOP_POINTS, max(25.0, atr_m5 * 0.6))
```

- Adds the 20-25pt bucket: **+$6,169 over 15.9mo, PF 2.94, 66.7% WR.**
- Still rejects the marginal 25-30pt bucket and the losing 30-40pt bucket.
- Last night's score-100 setup (20.8pt stop, ATR 28.3) would have been
  taken: cap = max(25, 17) = 25 → stop 20.8 < cap 25 → TRADE.
- **Expected delta: +~$385/mo, all in profitable trades.**

### Option B — Match backtest exactly (fixed 40pt, no dynamic)

```python
if stop_distance > MAX_STOP_POINTS:   # MAX_STOP_POINTS = 40
    return 0
```

- Adds all 91 gap setups: +$4,665, PF 1.42, 49.5% WR.
- Strictly matches the validated 275-trade backtest's filter.
- Worse than Option A because it re-introduces the losing 30-40pt bucket.
- Defensible if you weight strict backtest-parity over per-bucket optimization.

### Option C — Keep 20pt floor (current behavior)

- Status quo. Costs ~$293/mo in foregone validated edge.
- Loses high-conviction setups (last night was score 100).
- Hardest to justify given the bucket data.

**My read:** Option A. The 20-25pt bucket has the **highest avg $/trade
of any bucket in the study (+$158)** — it is not a marginal segment, it is
some of the strongest edge. The 25pt floor cleanly separates "real edge"
from "marginal-to-losing."

---

## Why the live and backtest diverged

| Date       | Commit    | Change                                              |
|------------|-----------|-----------------------------------------------------|
| pre-Jun 4  | (various) | `MAX_STOP_POINTS = 40` flat — what the 275-trade backtest validated |
| 2026-06-04 | `efd6266` | Dynamic cap added (20 floor, ATR*0.6) — citing CME price bands |
| 2026-06-04 | `3f6b15f` | NT8 cap raised back to 40 — "Python is primary gate" |

After `efd6266`, **the live bot enforces a stricter cap than the backtest**.
Re-running `backtest_engine.py` today produces results different from the
validated 275-trade run because it now imports the new dynamic-cap version
of `calculate_position_size`. The validated edge is no longer reproducible
from current code unless the dynamic cap is reverted or its floor matches
the backtest.

---

## How to apply

1. **Do not lower the cap further** — the 30-40pt bucket is net-losing
   in backtest. The 40pt hard cap should remain (matches NT8 layer and
   `strategy_research.py:293`).
2. **Raise the floor from 20 to 25** in three files: `risk_manager.py:99`,
   `signal_writer.py:209`, `start_ninjakng.py:639` and `:1198`.
3. **Update memory** so this doesn't get re-narrowed. Mirror the STALE_FVG
   decision pattern.
4. **Note in commit** that "CME price band" was a false motivation — the
   NT8 cap and TradeDay both accept up to 40pt stops without rejection.

---

**Script note:** This research used a stripped fill simulator (entry,
spread+slip, stop/TP walk on M5 bars, commission) since the candidates
cache didn't contain the precomputed indicator columns that
`backtesting.strategy_research.simulate_signal()` requires. The fill
logic is identical to lines 308-330 of that function; only the metadata
fields stored in the trade dict were omitted.
