# Candidate 9: stat_arb_mnq_mes

Generated: 2026-06-20 23:47:37

All numbers are cost-modeled: spread + slippage + per-contract commission.
Slippage: 1.5 pt | Commission: $1.40 / RT / contract.

## Headline (Out-of-Sample, ungated)
- No OOS trades generated.

## Full table

| Split | Trades | T/mo | WR | PF | AvgR | Total $ | Max LossStrk | Worst 3mo |
|---|---|---|---|---|---|---|---|---|
| Ungated IS           | 0 | 0.0 | n/a | n/a | n/a | $0 | n/a | $0 |
| Ungated OOS          | 0 | 0.0 | n/a | n/a | n/a | $0 | n/a | $0 |
| RSI-gated IS         | 0 | 0.0 | n/a | n/a | n/a | $0 | n/a | $0 |
| RSI-gated OOS        | 0 | 0.0 | n/a | n/a | n/a | $0 | n/a | $0 |
| Tight-gate IS        | 0 | 0.0 | n/a | n/a | n/a | $0 | n/a | $0 |
| Tight-gate OOS       | 0 | 0.0 | n/a | n/a | n/a | $0 | n/a | $0 |
| Slow regime IS       | 0 | 0.0 | n/a | n/a | n/a | $0 | n/a | $0 |
| Slow regime OOS      | 0 | 0.0 | n/a | n/a | n/a | $0 | n/a | $0 |

## Honesty check

- STAT-ARB MNQ/MES CANNOT BE TESTED: no MES contract data file in backtesting/ folder.
- To run: export MES 1-min bars from NT8 in the same format (MES MM-YY.Last.txt) into backtesting/. Then re-run this script. The stat-arb scanner would compute rolling correlation between MNQ and MES, detect divergences > 2 sigma, and fade.
- Result: SKIPPED -- not a winner or loser, just untestable with current data.
