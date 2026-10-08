# MES reflection 2026-08-21

## Summary
```
{
  "total_trades": 8,
  "wins": 0,
  "losses": 8,
  "breakevens": 0,
  "win_rate_pct": 0.0,
  "total_r": -13.0,
  "total_pnl_dollars": -1213.7,
  "avg_win_r": 0,
  "avg_loss_r": -1.63,
  "profit_factor": 0.0,
  "max_consecutive_losses": 8,
  "aplus_taken": 8,
  "a_skipped": 0,
  "filtered": 0
}
```

## Failure analysis (winners vs losers)
- by instrument worst: MES lost 8/8 (100%)
- sample losers (why-taken vs outcome):
-    - MES SHORT NY_OPEN @7531.5000 -> STOP -1.00R | why-taken: SWEEP SHORT in NY_OPEN: H4_BEAR bias, above_vwap (vwap_dist=12.5918), 
-    - MES SHORT PRE_NY @7385.7500 -> STOP -1.01R | why-taken: SWEEP SHORT in PRE_NY: H4_BEAR bias, above_vwap (vwap_dist=13.8668), A
-    - MES SHORT PRE_NY @7395.2500 -> STOP -1.04R | why-taken: SWEEP SHORT in PRE_NY: H4_BEAR bias, above_vwap (vwap_dist=18.9820), A
-    - MES LONG NY_OPEN @7765.2500 -> FLAT_CLOSE_OR_MANUAL -5.98R | why-taken: SWEEP LONG in NY_OPEN: H4_BULL bias, below_vwap (vwap_dist=-7.3268), A
-    - MES LONG NY_OPEN @7816.5000 -> STOP -1.00R | why-taken: SWEEP LONG in NY_OPEN: H4_BULL bias, below_vwap (vwap_dist=-7.5889), A
-    - MES SHORT LONDON @7679.2500 -> STOP -0.99R | why-taken: SWEEP SHORT in LONDON: H4_BEAR bias, above_vwap (vwap_dist=7.2168), AT


## Repeated mistakes (shadow-gate feed)
- MES|LONG|NY_OPEN|below_vwap|H4_BULL : 2/2 losses, -6.98R ($-885.30) [shadow-watch]
- MES|SHORT|PRE_NY|above_vwap|H4_BEAR : 4/4 losses, -4.04R ($-190.60) [shadow-watch]


## Observations (confirmed)
- Expectancy -1.625R / $-151.71 per trade over 8 trades (PF 0.00, WR 0.0%).
- Exit mix: 0 TP / 7 STOP / 1 FLAT-or-manual. TP:STOP = 0.00.
- Best session by R: LONDON (-1.0R); worst: NY_OPEN (-8.0R). BACKTEST session gating.
- Max consecutive losses = 8 -> confirm sizing survives this streak (DD > exits, per edge findings).


## Watch (low sample)
- [low n] LONG: 2 trades, -7.0R total, WR 0.0%.
- [low n] SHORT: 6 trades, -6.0R total, WR 0.0%.
