# NinjaKing -- Position Integrity Findings & Phase-0 Plan
**Date:** 2026-07-08
**Trigger:** 2 months live, 2nd challenge, ~5 fills, mostly unprofitable. Request to
"dial in position management" and scale to many charts.
**Decision this session:** FIX EXECUTION INTEGRITY FIRST. Do NOT scale yet.

---

## TL;DR

The strategy signal quality is not the immediate problem. **The execution and
accounting layer cannot be trusted, and the bot is currently trading blind to its
own real account.** Scaling this across more charts/accounts would multiply the
failure, not the edge. This doc records exactly what is broken and the order to
fix it.

---

## Evidence (ground truth from the DB + digests)

### 1. The eval is green only by accident
- TradeDay eval shows **+$3,532** (07-07), but the bot's own trade log cannot
  account for it.
- Real account balance jumped **$49,140 -> $53,419 overnight (07-06 -> 07-07)**
  with **zero logged trades**, while a **10-contract LONG orphan** (cap is 5) sat
  open overnight untracked (07-06 digest "OVERNIGHT INTEGRITY").
- That ~$4,279 orphan resolving in our favor *is* the eval profit. config.py even
  admits the target was raised to $7,850 because "one big day was ~100% of profit."
- **This is luck on a bug, not edge.** It could just as easily have gone -$4,000
  and blown the account.

### 2. The deliberate automated trades are net negative
Every real fill (trades table):
| Date | Dir | Qty | Recorded | Note |
|------|-----|-----|----------|------|
| 05-22 | LONG | 4 | +$736 | `NK_MANUAL` -- accidental/manual |
| 05-26 | LONG | 9 | $0 | corrupt record: entry 7544 / stops 29891, qty>cap |
| 06-11 | SHORT | 6 | +$170 | qty>cap |
| 07-06 | SHORT | 5 | -$232 | stopped out |
| 07-06 | SHORT | 5 | -$514 | labeled "BREAKEVEN" but lost $514 |

Automated (non-manual) net: **~ -$576.**

### 3. The stop loss / P&L is RECONSTRUCTED, not real
- In live mode, `start_ninjakng.py:1774` runs `trade_manager.monitor_all_positions`
  using an **M5 candle close sampled every ~10s** (`get_candles("M5",5)`).
- `_close_position` computes exit price + P&L from that sampled price, labels it,
  writes it to `trades`, and feeds it to `compliance.update_pnl()`.
- The 07-06 "-$514 BREAKEVEN": price hit TP1 (set breakeven), then ripped 69 pts up.
  NT8's resting breakeven bracket would have filled near entry (~$0), but Python only
  sampled the M5 close *after* the rip and recorded -$514. **The number is fiction.**

### 4. The kill switch runs on the fiction
- `check_daily_loss()` -> `_db_daily_pnl()` sums the `trades` table = the reconstructed
  numbers. So the **$800 daily hard-stop and the DD/consistency math run on guessed
  prices**, not the real account. On a prop eval this is the single most dangerous
  arrangement: a real -$1,500 can look like -$500 and the kill never fires.

### 5. There is NO live ground-truth balance feed
- `NinjaKingMonitor.cs` is supposed to write the real `balance=` (NT8 CashValue) to
  `shared/account/state.txt` every 30s. That file on disk holds the **strategy's
  position format** and is **stale since Jun 18** -> the Monitor is not running.
- Compounding bug: `data/nt8_reader.get_account_state()` reads the per-instrument
  *position* files first (no `balance=`), so even if the Monitor ran, its balance
  would be ignored (name collision on `state.txt`).

### 6. v13 orphan fix is on the LIVE eval, UNVERIFIED
- `ninjakng_bridge/NT8_SIM_CHECKLIST_v13.md` (tests A-F) is the mandatory Sim101 gate.
  **Every box is unchecked.** The doc says in bold: do not enable the live eval until
  A-F all PASS. The 07-06 orphan is the exact failure mode v13 was meant to fix.
- The v13 executions ledger (`shared/fills/executions_YYYYMMDD.log`) -- the intended
  ground-truth P&L source that the digest already knows how to reconcile against --
  is **empty**. So the digest's reconciliation guard has nothing to compare to.

---

## What was changed THIS session (safe, fail-safe, tested)

Purely defensive -- can only stop trading EARLIER, never enable more risk.

1. **`config.py`**: `REQUIRE_GROUND_TRUTH_BALANCE=True`, `GROUND_TRUTH_MAX_AGE_SECS=180`.
2. **`execution/mffu_compliance.py`**:
   - `read_ground_truth_balance()` -- parses the real `balance=` from `state.txt` with
     freshness. (Position-format file correctly counts as "no feed".)
   - `check_ground_truth_feed()` + a new **gate 0 in `check_all()`**: in LIVE mode,
     if there is no fresh real-balance feed, **refuse new entries** with a loud reason.
   - `_real_daily_loss()` -- snapshots session-start real balance and reports the real
     drop. `check_daily_loss()` now trips on the **worst of** reconstructed vs real.
   - `get_status()` exposes the feed status for the dashboard/digest.
3. **`tests/test_ground_truth_gate.py`** -- 10 tests, all green; full suite 38 passed.

### IMPORTANT behavior change
With `PAPER_TRADING=False`, the bot will now **REFUSE to trade** until
`NinjaKingMonitor.cs` feeds a fresh `balance=` to `state.txt`. This is intentional:
no blind trading on a live eval. To satisfy it: run the Monitor. To consciously
override (e.g. a controlled Sim test): set `REQUIRE_GROUND_TRUTH_BALANCE=False`.

---

## Phase-0 remaining work (before ANY scaling) -- ordered

1. **Make the real-balance feed real.** -- DONE on the software side 2026-07-08.
   - `NinjaKingMonitor.cs` (v2) now writes to its own `shared/account/account_balance.txt`
     (dedicated file -- eliminates the `state.txt` collision permanently).
   - `read_ground_truth_balance()` (compliance gate) and `get_account_state()`
     (nt8_reader) now read `account_balance.txt` (legacy state.txt balance= as fallback).
   - E2E verified: a fresh `account_balance.txt` flips the gate from BLOCK to ALLOW and
     surfaces the real balance. Full suite 40 passed.
   - **REQUIRES CONNOR (NT8, one-time):** recompile `NinjaKingMonitor.cs` in NinjaTrader
     (Tools > Edit NinjaScript > Indicator > compile), add the **NinjaKingMonitor**
     indicator to the MNQ chart on the **eval account**, set Share Dir =
     `C:\Users\conno\NinjaKing\shared` and Starting Balance = the eval start. Confirm
     `shared/account/account_balance.txt` appears and updates every ~30s. Until then the
     live gate (correctly) blocks trading.

2. **Stop reconstructing exits/P&L in live mode.** -- DONE 2026-07-08 (compliance side).
   - `MFFUCompliance.refresh_from_ground_truth()` re-sources daily_pnl + eval_total_pnl
     from the REAL account balance feed every check (live only). So daily-loss, EOD
     drawdown, consistency, and profit-target all now run on ground truth.
   - `trade_manager._close_position` / `_log_partial_close` no longer feed the
     reconstructed (price-sample) P&L into compliance in live mode (that was the source
     of the "-$514 BREAKEVEN"). Paper mode unchanged.
   - Verified live: compliance eval_total = real balance - starting ($3,532.50), DD
     headroom from real balance. Tests: 46 passed.
   - NT8 side already wired: deployed strategy == repo v13, `OnExecutionUpdate ->
     WriteExecutionLedger` appends every fill to `executions_YYYYMMDD.log`. The file is
     empty only because nothing has traded since v13 deployed; it will populate on the
     next fill and the digest already reconstructs true P&L + flags divergence from it.
   - STILL OPEN (needs a live fill / NT8 Playback to validate): confirm the ledger
     actually appends on a real fill; the `trades` table exit rows are still Python
     reconstructions (flagged, not authoritative) -- optionally drive those from the
     ledger too for clean WR/stats. NOTE: session-start daily-P&L anchor = first fresh
     balance read of the day, so run the bot from before the open for a true anchor.

3. **Complete the v13 Sim101 checklist (A-F).** This is THE gate. No live eval trading
   until every box is PASS -- especially Test D (never false-flatten a real trade).

4. **Prove edge:** ~15-20 clean, reconciled fills on ONE instrument. Reconciled P&L
   (ledger, not reconstruction) must be positive after costs.

5. **THEN scale via accounts** (broadcast same signal to N NT8 instances), NOT via
   correlated instruments. Per `shared/reports/strategy_research_final.md`: MNQ+MES are
   the same regime; frequency comes from account count, not new strategies.

## Multi-chart readiness (2026-07-08)
Software is multi-chart-ready; MES is one flag + NT8 setup away, gated by safety:
- MES sizing capped to `MES_MAX_CONTRACTS_VALIDATION=1` (raise after ~15 clean MES fills).
- Combined daily-loss/DD/position caps (now on the REAL account) govern all charts
  together -- a 2nd chart cannot blow the account independently, but MES is CORRELATED
  to MNQ (adds exposure, not diversification).
- `tests/verify_multichart_ready.py` -- one-command pre-flight: checks each active
  chart's strategy heartbeat + state file, the real balance feed, the ground-truth gate,
  and combined caps. MNQ currently READY.
- Scan-log funnel reality (why frequency is capped): dominant blockers are H4_NEUTRAL
  (no bias) and the ATR/stop cap (ATR_TOO_HIGH + STOP_TOO_WIDE) -- both by-design and
  validated. Stop width is NOT the main limiter. MES adds correlated setups, not new edge.

**GO GATE before MES trades live on the eval:**
  (a) confirm the executions ledger populates on a real fill (NT8 Playback or first MNQ
      trade), (b) v13 Sim101 checklist A-F PASS, (c) `verify_multichart_ready.py` all PASS
  with MES set up. Then set `MES_ENABLED=True` and add Bridge+Strategy to an MES 5-min
  chart on the same account.

---

## Do-not-relitigate (already decided, backed by backtests)
- STALE_FVG gate 25pt, dynamic stop-cap 25pt floor -- validated, keep.
- No mechanical HF strategy beat the sweep (12 candidates, 0 cleared). Frequency is
  intrinsic; the fix is account count, not looser gates.
