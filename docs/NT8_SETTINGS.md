# NinjaKing -- NinjaTrader 8 Setup Reference
**Last updated:** 2026-07-08

Put all three NinjaScripts on the **same MNQ 5-minute chart** on the **eval
account**, real-time data enabled. Add the MES chart set only if `MES_ENABLED=True`
in config.py (currently False). All three share the same Share Dir.

Shared value for every component:
- **Share Dir** = `C:\Users\conno\NinjaKing\shared`

---

## 1. NinjaKingBridge  (Indicator)  -- candle + data export
| Setting | Value | Notes |
|---|---|---|
| Type | Indicator | Add via Indicators on the chart |
| Chart | MNQ, 5-minute | Instrument is auto-detected from the chart |
| Calculate | OnBarClose | (code default) |
| IsOverlay | true | |
| IsSuspendedWhileInactive | true | (code default) |
| BarsRequiredToPlot | 10 | |
| **Share Dir** | `C:\Users\conno\NinjaKing\shared` | must match the others |

## 2. NinjaKingMonitor  (Indicator)  -- REAL account balance feed  (v2)
| Setting | Value | Notes |
|---|---|---|
| Type | Indicator | Add via Indicators on the chart |
| Chart | MNQ, 5-minute (eval account) | Reads the account, not the bars |
| Calculate | OnBarClose | **Irrelevant** -- writes via a 30s timer, not bars |
| IsOverlay | true | |
| IsSuspendedWhileInactive | **false** | KEEP false so the 30s timer keeps writing |
| **Share Dir** | `C:\Users\conno\NinjaKing\shared` | |
| **Starting Balance** | `49887.05` | your eval start balance |
| **Account Name** | *(exact eval account name)* | REQUIRED if Sim101 is also connected -- otherwise it reads the $100k Sim account |
| Writes | `shared/account/account_balance.txt` | every ~30s (dedicated file, no collision) |
| Confirm loaded | Description reads **"NinjaKingMonitor v2 ..."** | if not, recompile |
| Find account name | NinjaScript **Output** window lists all accounts + CashValue, marks `<== USING` | pick the eval, NOT the $100k Sim101 |

## 3. NinjaKingStrategy  (Strategy)  -- order execution  (v13)
| Setting | Value | Notes |
|---|---|---|
| Type | Strategy | Add via Strategies on the chart, then Enable |
| Chart | MNQ, 5-minute (eval account) | Instrument auto-detected; writes `state_MNQ.txt` |
| Calculate | **OnEachTick** | REQUIRED -- tick-level position management |
| BarsRequiredToTrade | 1 | |
| **Share Dir** | `C:\Users\conno\NinjaKing\shared` | |
| Confirm loaded | Output: "NinjaKingStrategy v13: initialized" | if v12, recompile/restart NT8 |
| Real-time trading | Enabled | strategy must be ENABLED, not just added |

---

## IMPORTANT caveat -- which account the Monitor reads
`NinjaKingMonitor` currently reads `Account.All[0]` -- the FIRST account NT8 has
connected. If you have more than one account connected (e.g. Sim101 + the eval),
`[0]` may not be the eval account, and the balance feed would be for the wrong
account. **Verify:** after adding the Monitor, open `account_balance.txt` and confirm
the `balance=` value matches your TradeDay eval balance shown in NT8. If it doesn't,
tell Claude -- there is a one-line change to add an explicit "Account Name" parameter
so it targets the eval account by name.

## Verify the feed is live (run from the NinjaKing folder)
```
python -c "from execution.mffu_compliance import read_ground_truth_balance as r; print(r())"
```
Want `fresh: True` and the right `balance`. Until then the live bot correctly
refuses to trade with a "NO GROUND-TRUTH BALANCE" message.
