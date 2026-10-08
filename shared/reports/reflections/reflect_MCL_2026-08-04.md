# MCL reflection 2026-08-04

## Summary
```
{
  "total_trades": 5,
  "wins": 2,
  "losses": 3,
  "breakevens": 0,
  "win_rate_pct": 40.0,
  "total_r": -1.35,
  "total_pnl_dollars": -93.0,
  "avg_win_r": 0.99,
  "avg_loss_r": -1.11,
  "profit_factor": 0.6,
  "max_consecutive_losses": 2,
  "aplus_taken": 5,
  "a_skipped": 0,
  "filtered": 0
}
```

## Failure analysis (winners vs losers)
- avg hold: winners 254m vs losers 199m
- sample losers (why-taken vs outcome):
-    - MCL LONG NY_OPEN @79.5100 -> STOP -1.02R | why-taken: SWEEP LONG in NY_OPEN: H4_BULL bias, below_vwap (vwap_dist=-0.7970), A
-    - MCL SHORT AFTERNOON @80.4600 -> FLAT_CLOSE_OR_MANUAL -1.28R | why-taken: SWEEP SHORT in AFTERNOON: H4_BEAR bias, above_vwap (vwap_dist=0.8985),
-    - MCL SHORT LONDON @81.3400 -> STOP -1.03R | why-taken: SWEEP SHORT in LONDON: H4_BEAR bias, above_vwap (vwap_dist=0.4265), AT


## Repeated mistakes (shadow-gate feed)
- no signature has repeated losses without a single win yet


## Observations (confirmed)


## Watch (low sample)
- Expectancy -0.270R / $-18.60 per trade over 5 trades (PF 0.60, WR 40.0%).
- [low n] LONG: 2 trades, -0.2R total, WR 50.0%.
- [low n] SHORT: 3 trades, -1.1R total, WR 33.3%.
