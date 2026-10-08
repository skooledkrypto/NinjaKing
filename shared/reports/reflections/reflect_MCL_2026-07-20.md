# MCL reflection 2026-07-20

## Summary
```
{
  "total_trades": 2,
  "wins": 1,
  "losses": 1,
  "breakevens": 0,
  "win_rate_pct": 50.0,
  "total_r": -0.22,
  "total_pnl_dollars": -21.8,
  "avg_win_r": 0.8,
  "avg_loss_r": -1.02,
  "profit_factor": 0.77,
  "max_consecutive_losses": 1,
  "aplus_taken": 2,
  "a_skipped": 0,
  "filtered": 0
}
```

## Failure analysis (winners vs losers)
- avg hold: winners 169m vs losers 24m
- sample losers (why-taken vs outcome):
-    - MCL LONG NY_OPEN @79.5100 -> STOP -1.02R | why-taken: SWEEP LONG in NY_OPEN: H4_BULL bias, below_vwap (vwap_dist=-0.7970), A


## Observations (confirmed)


## Watch (low sample)
- Expectancy -0.110R / $-10.90 per trade over 2 trades (PF 0.77, WR 50.0%).
- [low n] LONG: 2 trades, -0.2R total, WR 50.0%.
