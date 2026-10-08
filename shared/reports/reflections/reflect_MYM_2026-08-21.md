# MYM reflection 2026-08-21

## Summary
```
{
  "total_trades": 3,
  "wins": 0,
  "losses": 3,
  "breakevens": 0,
  "win_rate_pct": 0.0,
  "total_r": -3.07,
  "total_pnl_dollars": -270.0,
  "avg_win_r": 0,
  "avg_loss_r": -1.02,
  "profit_factor": 0.0,
  "max_consecutive_losses": 3,
  "aplus_taken": 3,
  "a_skipped": 0,
  "filtered": 0
}
```

## Failure analysis (winners vs losers)
- sample losers (why-taken vs outcome):
-    - MYM SHORT PRE_NY @53473.0000 -> STOP -1.03R | why-taken: SWEEP SHORT in PRE_NY: H4_BEAR bias, above_vwap (vwap_dist=58.9863), A
-    - MYM SHORT LONDON @52913.0000 -> STOP -1.02R | why-taken: SWEEP SHORT in LONDON: H4_BEAR bias, above_vwap (vwap_dist=22.3830), A
-    - MYM SHORT LONDON @53048.0000 -> STOP -1.02R | why-taken: SWEEP SHORT in LONDON: H4_BEAR bias, above_vwap (vwap_dist=87.2054), A


## Repeated mistakes (shadow-gate feed)
- MYM|SHORT|LONDON|above_vwap|H4_BEAR : 2/2 losses, -2.04R ($-164.00) [shadow-watch]


## Observations (confirmed)


## Watch (low sample)
- Expectancy -1.023R / $-90.00 per trade over 3 trades (PF 0.00, WR 0.0%).
- [low n] SHORT: 3 trades, -3.1R total, WR 0.0%.
