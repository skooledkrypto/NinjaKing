# MCL reflection 2026-08-19

## Summary
```
{
  "total_trades": 10,
  "wins": 3,
  "losses": 7,
  "breakevens": 0,
  "win_rate_pct": 30.0,
  "total_r": -4.6,
  "total_pnl_dollars": -222.0,
  "avg_win_r": 0.86,
  "avg_loss_r": -1.03,
  "profit_factor": 0.45,
  "max_consecutive_losses": 6,
  "aplus_taken": 10,
  "a_skipped": 0,
  "filtered": 0
}
```

## Failure analysis (winners vs losers)
- by instrument worst: MCL lost 7/10 (70%)
- avg hold: winners 562m vs losers 133m
- sample losers (why-taken vs outcome):
-    - MCL LONG NY_OPEN @79.5100 -> STOP -1.02R | why-taken: SWEEP LONG in NY_OPEN: H4_BULL bias, below_vwap (vwap_dist=-0.7970), A
-    - MCL SHORT AFTERNOON @80.4600 -> FLAT_CLOSE_OR_MANUAL -1.28R | why-taken: SWEEP SHORT in AFTERNOON: H4_BEAR bias, above_vwap (vwap_dist=0.8985),
-    - MCL SHORT LONDON @81.3400 -> STOP -1.03R | why-taken: SWEEP SHORT in LONDON: H4_BEAR bias, above_vwap (vwap_dist=0.4265), AT
-    - MCL SHORT PRE_NY @76.2900 -> STOP -1.17R | why-taken: SWEEP SHORT in PRE_NY: H4_BEAR bias, above_vwap (vwap_dist=0.7702), AT
-    - MCL SHORT PRE_NY @76.6600 -> STOP -1.04R | why-taken: SWEEP SHORT in PRE_NY: H4_BEAR bias, above_vwap (vwap_dist=0.7859), AT
-    - MCL LONG LONDON @83.4800 -> STOP -1.09R | why-taken: SWEEP LONG in LONDON: H4_BULL bias, below_vwap (vwap_dist=-0.3520), AT


## Repeated mistakes (shadow-gate feed)
- MCL|SHORT|PRE_NY|above_vwap|H4_BEAR : 2/2 losses, -2.20R ($-74.80) [shadow-watch]
- MCL|LONG|LONDON|below_vwap|H4_BULL : 2/2 losses, -1.65R ($-97.80) [shadow-watch]


## Observations (confirmed)
- Expectancy -0.460R / $-22.20 per trade over 10 trades (PF 0.45, WR 30.0%).
- Exit mix: 0 TP / 5 STOP / 5 FLAT-or-manual. TP:STOP = 0.00.
- Best session by R: NY_OPEN (1.6R); worst: LONDON (-2.7R). BACKTEST session gating.
- Max consecutive losses = 6 -> confirm sizing survives this streak (DD > exits, per edge findings).


## Watch (low sample)
- [low n] LONG: 5 trades, -1.3R total, WR 40.0%.
- [low n] SHORT: 5 trades, -3.3R total, WR 20.0%.
