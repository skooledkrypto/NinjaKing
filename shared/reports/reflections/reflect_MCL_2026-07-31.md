# MCL reflection 2026-07-31

## Summary
```
{
  "total_trades": 3,
  "wins": 2,
  "losses": 1,
  "breakevens": 0,
  "win_rate_pct": 66.7,
  "total_r": 0.96,
  "total_pnl_dollars": 46.8,
  "avg_win_r": 0.99,
  "avg_loss_r": -1.02,
  "profit_factor": 1.5,
  "max_consecutive_losses": 1,
  "aplus_taken": 3,
  "a_skipped": 0,
  "filtered": 0
}
```

## Failure analysis (winners vs losers)
- avg hold: winners 254m vs losers 24m
- sample losers (why-taken vs outcome):
-    - MCL LONG NY_OPEN @79.5100 -> STOP -1.02R | why-taken: SWEEP LONG in NY_OPEN: H4_BULL bias, below_vwap (vwap_dist=-0.7970), A


## Repeated mistakes (shadow-gate feed)
- no signature has repeated losses without a single win yet


## Observations (confirmed)


## Watch (low sample)
- Expectancy 0.320R / $15.60 per trade over 3 trades (PF 1.50, WR 66.7%).
- [low n] LONG: 2 trades, -0.2R total, WR 50.0%.
- [low n] SHORT: 1 trades, 1.2R total, WR 100.0%.
