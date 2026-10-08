# MCL reflection 2026-08-06

## Summary
```
{
  "total_trades": 7,
  "wins": 2,
  "losses": 5,
  "breakevens": 0,
  "win_rate_pct": 28.6,
  "total_r": -3.55,
  "total_pnl_dollars": -167.8,
  "avg_win_r": 0.99,
  "avg_loss_r": -1.11,
  "profit_factor": 0.46,
  "max_consecutive_losses": 4,
  "aplus_taken": 7,
  "a_skipped": 0,
  "filtered": 0
}
```

## Failure analysis (winners vs losers)
- avg hold: winners 254m vs losers 152m
- sample losers (why-taken vs outcome):
-    - MCL LONG NY_OPEN @79.5100 -> STOP -1.02R | why-taken: SWEEP LONG in NY_OPEN: H4_BULL bias, below_vwap (vwap_dist=-0.7970), A
-    - MCL SHORT AFTERNOON @80.4600 -> FLAT_CLOSE_OR_MANUAL -1.28R | why-taken: SWEEP SHORT in AFTERNOON: H4_BEAR bias, above_vwap (vwap_dist=0.8985),
-    - MCL SHORT LONDON @81.3400 -> STOP -1.03R | why-taken: SWEEP SHORT in LONDON: H4_BEAR bias, above_vwap (vwap_dist=0.4265), AT
-    - MCL SHORT PRE_NY @76.2900 -> STOP -1.17R | why-taken: SWEEP SHORT in PRE_NY: H4_BEAR bias, above_vwap (vwap_dist=0.7702), AT
-    - MCL SHORT PRE_NY @76.6600 -> STOP -1.04R | why-taken: SWEEP SHORT in PRE_NY: H4_BEAR bias, above_vwap (vwap_dist=0.7859), AT


## Repeated mistakes (shadow-gate feed)
- MCL|SHORT|PRE_NY|above_vwap|H4_BEAR : 2/2 losses, -2.20R ($-74.80) [shadow-watch]


## Observations (confirmed)


## Watch (low sample)
- Expectancy -0.507R / $-23.97 per trade over 7 trades (PF 0.46, WR 28.6%).
- [low n] LONG: 2 trades, -0.2R total, WR 50.0%.
- [low n] SHORT: 5 trades, -3.3R total, WR 20.0%.
- Max consecutive losses = 4 -> confirm sizing survives this streak (DD > exits, per edge findings).
