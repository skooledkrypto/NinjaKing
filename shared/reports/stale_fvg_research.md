# STALE_FVG Gate Research

Generated: 2026-06-23 09:29:00

**Question:** the production gate rejects A+ setups when the live price has moved more than 25pts past the FVG entry. On 2026-06-23 London open this rejected 59 consecutive A+ LONGs. Is the gate too strict, or is it correctly protecting capital?

**Method:** the production scanning pipeline (`calculate_h4_bias`, `analyse_h1_structure`, `scan_all_setups`, `score_setup`) was applied to 15 months of NT8-exported MNQ M5 data. For every A+ candidate (score ≥ 90, `proceed = True`), two simulations were run with the trusted `simulate_signal` engine (spread + slippage 1.5pt + $1.40/RT commission, 5-contract TradeDay cap):

- **FVG-entry simulation** (control): trade filled at the planned FVG midpoint, original stop.
- **Stale-entry simulation** (treatment): trade filled at the live close at signal time (the chased fill), original stop, TP recomputed at 1.5R from the new fill.

70 / 30 IS / OOS split (11.1 / 4.8 months).

## (A) Historical incidence

Total A+ candidates: **904**

| Bucket | Count | % of A+ | Status under current 25pt gate |
|---|---:|---:|---|
| 0 - 25 pts (in plan) | 488 | 54.0% | taken |
| 25 - 40 pts (moderate chase) | 185 | 20.5% | rejected |
| 40 - 60 pts (heavy chase) | 107 | 11.8% | rejected |
| 60+ pts (extreme chase) | 63 | 7.0% | rejected |
| gap < -10 pts (breakdown) | 61 | 6.7% | rejected (breakdown leg) |

## (B) Outcome of chased entries (treatment) vs FVG (control)

Both columns use the trusted `simulate_signal` engine — slippage, spread, and commission applied. Stats span the full 15.9-month dataset (IS + OOS combined for sample-size reasons).

### Stale-entry (chased) outcomes by bucket

| Bucket | Trades | WR | PF | AvgR | Total $ | T/mo |
|---|---:|---:|---:|---:|---:|---:|
| 0 - 25 pts (in plan) | 306 | 40.2% | 0.96 | -0.03 | $-1690 | 19.2 |
| 25 - 40 pts (moderate chase) | 13 | 30.8% | 0.61 | -0.26 | $-814 | 0.8 |
| 40 - 60 pts (heavy chase) | 0 | n/a | n/a | n/a | $0 | n/a |
| 60+ pts (extreme chase) | 0 | n/a | n/a | n/a | $0 | n/a |
| gap < -10 pts (breakdown) | 23 | 26.1% | 0.48 | -0.38 | $-2009 | 1.4 |

> **Structural fact:** the 40-60pt and 60+pt buckets show 0 simulated chased trades because the stop loss is anchored to the swept level (below the FVG for LONGs). When you chase 40+ pts above the FVG, your stop is now 60-100+ pts away — exceeding the 40pt MAX_STOP_POINTS cap that the simulator and the CME price-band system both enforce. **Heavy and extreme chases are not just unprofitable, they are structurally untradeable.** The only chased trades that can even be placed are in the 25-40pt bucket, where ~11% of candidates squeeze under the stop cap — and those are net losing (PF 0.61).

### FVG-entry outcomes by bucket (control)

> Note: when the gap is large, price may never retrace to the FVG, so the FVG simulator records the post-window flat-close outcome (often a loss / flat). This is exactly what would happen if the bot waited and the limit order never filled before the bracket window closed.

| Bucket | Trades | WR | PF | AvgR | Total $ | T/mo |
|---|---:|---:|---:|---:|---:|---:|
| 0 - 25 pts (in plan) | 350 | 50.3% | 1.45 | +0.20 | $+13692 | 22.0 |
| 25 - 40 pts (moderate chase) | 102 | 50.0% | 1.57 | +0.19 | $+5101 | 6.4 |
| 40 - 60 pts (heavy chase) | 41 | 43.9% | 1.09 | +0.04 | $+381 | 2.6 |
| 60+ pts (extreme chase) | 19 | 52.6% | 1.83 | +0.26 | $+1219 | 1.2 |
| gap < -10 pts (breakdown) | 2 | 0.0% | 0.00 | -1.03 | $-445 | 0.1 |

## (C) Threshold comparison (IS / OOS)

Each variant defines whether to take the chased fill. The breakdown leg (gap < -10) is rejected by every variant — nobody is questioning that.

- **current**: skip if gap > 25pt  (the live rule)
- **loose**: skip if gap > 40pt
- **atr_scaled**: skip if gap > max(25, 1.5 × ATR_M5)  (adapts the cap to current M5 volatility; on a typical 8-pt ATR session the cap is 25pt, on a high-vol 25-pt-ATR day the cap stretches to 37.5pt)

| Variant | Split | Trades | WR | PF | AvgR | Total $ | T/mo |
|---|---|---:|---:|---:|---:|---:|---:|
| current | IS | 237 | 47.3% | 1.37 | +0.12 | $+7815 | 21.4
| current | OOS | 113 | 56.6% | 1.63 | +0.35 | $+5877 | 23.4
| loose | IS | 245 | 46.9% | 1.34 | +0.12 | $+7592 | 22.1
| loose | OOS | 118 | 55.1% | 1.52 | +0.32 | $+5286 | 24.4
| atr_scaled | IS | 242 | 47.1% | 1.35 | +0.12 | $+7728 | 21.8
| atr_scaled | OOS | 117 | 55.6% | 1.55 | +0.33 | $+5516 | 24.2

### Fixed-cap sweep (OOS only)

| Cap | Trades | WR | PF | AvgR | Total $ | T/mo |
|---|---:|---:|---:|---:|---:|---:|
| 25pt | 113 | 56.6% | 1.63 | +0.35 | $+5877 | 23.4 |
| 30pt | 118 | 55.1% | 1.52 | +0.32 | $+5286 | 24.4 |
| 35pt | 118 | 55.1% | 1.52 | +0.32 | $+5286 | 24.4 |
| 40pt | 118 | 55.1% | 1.52 | +0.32 | $+5286 | 24.4 |
| 50pt | 118 | 55.1% | 1.52 | +0.32 | $+5286 | 24.4 |

## Verdict (data-driven)

OOS net-$ ranking:
- **current**: n=113  WR=56.6%  PF=1.63  AvgR=+0.35  $+5877  T/mo=23.4
- **atr_scaled**: n=117  WR=55.6%  PF=1.55  AvgR=+0.33  $+5516  T/mo=24.2
- **loose**: n=118  WR=55.1%  PF=1.52  AvgR=+0.32  $+5286  T/mo=24.4

### Are chased entries actually profitable?

- 25 - 40 pts (moderate chase) as chased trades: **BREAK-EVEN/LOSING** (WR 30.8%, PF 0.61, $-814 over 13 trades)
