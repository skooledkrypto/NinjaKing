# ALL reflection 2026-07-20

## Summary
```
{
  "total_trades": 5,
  "wins": 2,
  "losses": 3,
  "breakevens": 0,
  "win_rate_pct": 40.0,
  "total_r": -1.32,
  "total_pnl_dollars": -598.3,
  "avg_win_r": 0.4,
  "avg_loss_r": -0.71,
  "profit_factor": 0.29,
  "max_consecutive_losses": 3,
  "aplus_taken": 5,
  "a_skipped": 0,
  "filtered": 0
}
```

## Failure analysis (winners vs losers)
- avg hold: winners 114m vs losers 13m
- sample losers (why-taken vs outcome):
-    - MNQ SHORT PRE_NY @29891.7500 -> STOP_LOSS -1.10R | why-taken: All SMC layers confirmed: H4 bearish bias 80/100 with aligned EMAs and
-    - MNQ SHORT NY_OPEN @29856.5000 -> BREAKEVEN 0.00R | why-taken: All SMC layers confirmed: H4 bearish bias 80/100 with aligned EMAs and
-    - MCL LONG NY_OPEN @79.5100 -> STOP -1.02R | why-taken: SWEEP LONG in NY_OPEN: H4_BULL bias, below_vwap (vwap_dist=-0.7970), A


## Roster health (trailing vs benchmark -- actions)
- MCL  [INSUFFICIENT SAMPLE] n=2   exp=-0.11R bench=0.22R -> keep per config; trust the quarterly edge_decay backtest refresh, not these 2 trades
- MYM  [INSUFFICIENT SAMPLE] n=0   exp=+0.00R bench=0.26R -> keep per config; trust the quarterly edge_decay backtest refresh, not these 0 trades
- MGC  [INSUFFICIENT SAMPLE] n=0   exp=+0.00R bench=0.28R -> keep per config; trust the quarterly edge_decay backtest refresh, not these 0 trades
- MHG  [INSUFFICIENT SAMPLE] n=0   exp=+0.00R bench=0.30R -> keep per config; trust the quarterly edge_decay backtest refresh, not these 0 trades
- SIL  [INSUFFICIENT SAMPLE] n=0   exp=+0.00R bench=0.22R -> keep per config; trust the quarterly edge_decay backtest refresh, not these 0 trades
- MBT  [INSUFFICIENT SAMPLE] n=0   exp=+0.00R bench=0.48R -> keep per config; trust the quarterly edge_decay backtest refresh, not these 0 trades
- MES  [INSUFFICIENT SAMPLE] n=0   exp=+0.00R bench=0.16R -> keep per config; trust the quarterly edge_decay backtest refresh, not these 0 trades
- MNQ  [INSUFFICIENT SAMPLE] n=3   exp=-0.37R bench=0.21R -> keep per config; trust the quarterly edge_decay backtest refresh, not these 3 trades


## Observations (confirmed)


## Watch (low sample)
- Expectancy -0.264R / $-119.66 per trade over 5 trades (PF 0.29, WR 40.0%).
- [low n] LONG: 2 trades, -0.2R total, WR 50.0%.
- [low n] SHORT: 3 trades, -1.1R total, WR 33.3%.
