# MES reflection 2026-08-14

## Summary
```
{
  "total_trades": 5,
  "wins": 0,
  "losses": 5,
  "breakevens": 0,
  "win_rate_pct": 0.0,
  "total_r": -10.03,
  "total_pnl_dollars": -1095.75,
  "avg_win_r": 0,
  "avg_loss_r": -2.01,
  "profit_factor": 0.0,
  "max_consecutive_losses": 5,
  "aplus_taken": 5,
  "a_skipped": 0,
  "filtered": 0
}
```

## Failure analysis (winners vs losers)
- sample losers (why-taken vs outcome):
-    - MES SHORT NY_OPEN @7531.5000 -> STOP -1.00R | why-taken: SWEEP SHORT in NY_OPEN: H4_BEAR bias, above_vwap (vwap_dist=12.5918), 
-    - MES SHORT PRE_NY @7385.7500 -> STOP -1.01R | why-taken: SWEEP SHORT in PRE_NY: H4_BEAR bias, above_vwap (vwap_dist=13.8668), A
-    - MES SHORT PRE_NY @7395.2500 -> STOP -1.04R | why-taken: SWEEP SHORT in PRE_NY: H4_BEAR bias, above_vwap (vwap_dist=18.9820), A
-    - MES LONG NY_OPEN @7765.2500 -> FLAT_CLOSE_OR_MANUAL -5.98R | why-taken: SWEEP LONG in NY_OPEN: H4_BULL bias, below_vwap (vwap_dist=-7.3268), A
-    - MES LONG NY_OPEN @7816.5000 -> STOP -1.00R | why-taken: SWEEP LONG in NY_OPEN: H4_BULL bias, below_vwap (vwap_dist=-7.5889), A


## Repeated mistakes (shadow-gate feed)
- MES|LONG|NY_OPEN|below_vwap|H4_BULL : 2/2 losses, -6.98R ($-885.30) [shadow-watch]
- MES|SHORT|PRE_NY|above_vwap|H4_BEAR : 2/2 losses, -2.05R ($-114.05) [shadow-watch]


## Observations (confirmed)


## Watch (low sample)
- Expectancy -2.006R / $-219.15 per trade over 5 trades (PF 0.00, WR 0.0%).
- [low n] LONG: 2 trades, -7.0R total, WR 0.0%.
- [low n] SHORT: 3 trades, -3.0R total, WR 0.0%.
- Max consecutive losses = 5 -> confirm sizing survives this streak (DD > exits, per edge findings).
