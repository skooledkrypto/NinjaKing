# v12 Bundle — Deploy Sequence

Final hardening pass. One .cs recompile + Python changes already in place. Run in market hours so ticks verify the timer poll under realistic conditions.

**REVISED from initial draft**: order submission stays on the bar thread (NT8-recommended pattern). Timer thread handles file I/O + parse only; sets `_hasPendingSignal` flag; bar thread submits the order via `SubmitOrderUnmanaged` on the next tick. See "Design note" inside the .cs header.

## What's in the bundle

### NinjaKingStrategy.cs (v10 → v12)
| # | Change | Purpose |
|---|---|---|
| A | Per-instrument pending file: `pending_<INST>.txt` | Eliminates MNQ/MES race on shared `pending.txt` |
| B | **Split poll: timer PARSES, bar thread SUBMITS** | `_pollTimer` (1500ms) calls `ParsePending()` on a thread-pool thread — file I/O only, no order submission. On successful parse, sets `_hasPendingSignal=true` + populates `_sig*` fields under `_orderLock`. OnBarUpdate sees the flag, calls `ExecuteSignal()` which submits `SubmitOrderUnmanaged` on the bar thread. Handles tick starvation as long as the next tick arrives within 45s `MAX_SIGNAL_AGE_SECS` (which it always does during trading hours). NO order operations on the timer thread |
| B.1 | `_orderLock` serializes flag-handoff + OnOrderUpdate state changes + flat close | Bar thread sees fully-committed signal struct, never half-populated |
| B.2 | Timer's "fast skip checks" run WITHOUT the lock | Cheap path when there's nothing to do (no contention with bar thread) |
| B.3 | Inside-lock paranoia re-check: if `_hasPendingSignal \|\| _entryOrder \|\| _inPosition` after parse, drop the parse | Defensive — file was already rename-claimed so should be impossible, but cheap to verify |
| C | Entry watchdog: cancel Working entry if no fill within 30s | Runs in OnBarUpdate (bar thread), same thread as the original submit → same thread as the CancelOrder. Stops the bot getting stuck flat forever when a broker hang leaves `_entryOrder` non-null |
| D | Instrument mismatch → hard ERROR ack (was: re-queue) | With per-instrument paths, re-queue makes no sense — only this chart polls this file |

### Python (already applied to working tree)
| File | Change |
|---|---|
| `execution/signal_writer.py` | `pending_path = pending_<INST>.txt` to match v12 |
| `start_ninjakng.py:_check_onbar_liveness` | Session-aware: only FROZEN if onbar stale AND M5 csv fresh. M5 stale = benign overnight idle, no spam |
| `start_ninjakng.py` (live_trading_loop startup cleanup) | Cleans `pending_MNQ.txt` and `pending_MES.txt` too (plus legacy `pending.txt`) |
| `start_ninjakng.py` (post-GO failure paths) | `update_signal_outcome(..., ai_decision='GO', skip_reason='LOST_GO\|<reason>', trade_taken=0)` so lost GOs are countable |
| `report_digest.py` | New funnel line: `LOST GOs (GO -> execution fail)` |

## Deploy sequence (market hours, ~10 min)

Run all of this with the bot SHUT DOWN. Restart the bot at step 9.

### 0. Verify Python tree is clean
```powershell
cd C:\Users\conno\NinjaKing
python -c "from start_ninjakng import _check_onbar_liveness, _check_strategy_heartbeat; print(_check_strategy_heartbeat())"
```
Should print `(True, 'MNQ: ok (...s ago) | MES: skipped (MES_ENABLED=False)')`. If the import fails, STOP and fix before touching NT8.

### 1. Stop the Python bot if it's running
```powershell
# Ctrl+C in the start_ninjakng.py terminal
```

### 2. In NT8, disable NinjaKingStrategy on the MNQ chart
Right-click chart → Strategies → NinjaKingStrategy → Disable. Wait for the dialog to close. (If MES is enabled, disable it on the MES chart too.)

### 3. Copy v12 to NT8's custom strategies folder
```powershell
Copy-Item "C:\Users\conno\NinjaKing\staging\v12_bundle\NinjaKingStrategy.cs" `
          "$env:USERPROFILE\Documents\NinjaTrader 8\bin\Custom\Strategies\NinjaKingStrategy.cs" -Force
```

### 4. Verify line 1 is the v12 banner
```powershell
Get-Content "$env:USERPROFILE\Documents\NinjaTrader 8\bin\Custom\Strategies\NinjaKingStrategy.cs" -TotalCount 1
```
Must print: `// NinjaKingStrategy.cs  v12 -- timer-thread poll + entry watchdog + per-instrument pending files`

If you see "v10" or "v11" the copy didn't take — re-run step 3.

### 5. Compile in NT8
- NT8 → Tools → Edit NinjaScript → Strategy → NinjaKingStrategy
- Press **F5** (Compile)
- Must show "Compile succeeded" with zero errors. If errors, STOP and report them — DO NOT enable an old build silently.

### 6. Mirror v12 into the repo's `ninjakng_bridge/` so the working tree matches what's compiled
```powershell
Copy-Item "C:\Users\conno\NinjaKing\staging\v12_bundle\NinjaKingStrategy.cs" `
          "C:\Users\conno\NinjaKing\ninjakng_bridge\NinjaKingStrategy.cs" -Force
```

### 7. Re-enable NinjaKingStrategy on the MNQ chart
Right-click chart → Strategies → NinjaKingStrategy → Enable. Confirm in the NT8 Output window you see:
```
NinjaKingStrategy v12: initialized (unmanaged) -- ShareDir=... -- pending=...\pending_MNQ.txt
NinjaKingStrategy v12: heartbeat timer (30s) + poll timer (1500ms) started
```
Both lines must appear. If only the "initialized" line appears without the timer line, the strategy never reached `State.Realtime` (chart probably needs to be live-connected).

### 8. Verify the file footprint
```powershell
Get-ChildItem "C:\Users\conno\NinjaKing\shared\signals\" |
    Where-Object { $_.Name -like '*heartbeat*' -or $_.Name -like 'pending*' } |
    Format-Table Name, LastWriteTime
```
You should see `strategy_heartbeat_MNQ.txt` and `onbar_heartbeat_MNQ.txt` both updating in real time. Watch for ~20 seconds — `onbar_heartbeat_MNQ.txt`'s `ticks=N` value must be incrementing if the market is open.

### 9. Run the handshake verifier with a 120s timeout
The default 20s was too tight for the first cold-start poll; the timer poll runs every 1.5s, the bar thread submits within ~1 tick (≤1s in active hours). Total cold-start ack typically ≤5s in market hours but 120s gives plenty of headroom.

```powershell
cd C:\Users\conno\NinjaKing
python tests\verify_live_handshake.py MNQ
```

If `_await_filled(timeout_secs=20.0)` fails (no STALE ack within 20s), bump it via env or edit (the verifier hardcodes 20s — see `verify_live_handshake.py:161,198`). Both tests should produce STALE acks within 5–15s once the timer is running:
- Test 1: `STALE` / `STALE_PRICE: gap ...`
- Test 2: `STALE` / `STALE_AGE: signal age 9X.Xs > max 45.0s`

If both pass → bridge is live and v12 is processing signals from the timer thread. **Done.**

If Test 1 times out: check `filled.txt` and the NT8 Output window. If filled.txt appears later (10–60s) with the STALE ack, the timer poll IS running but slow — verify the poll timer log line from step 7 was actually printed.

### 10. Start the Python bot
```powershell
cd C:\Users\conno\NinjaKing
python start_ninjakng.py
```
Choose `TRADE`. Startup must:
- Pass account verification (ELTDEN…)
- Pass heartbeat gate (MNQ OK, MES skipped)
- Pass candle freshness (MNQ OK)
- Print "All checks passed. Type CONFIRM to start live trading"

Type `CONFIRM`. Bot is live on v12.

## Recovery paths

| Symptom | Action |
|---|---|
| Step 5 compile errors | Read the NT8 Output errors, fix in `staging/v12_bundle/NinjaKingStrategy.cs`, re-run step 3 |
| Step 7: only "initialized" line, no "heartbeat timer + poll timer" line | Chart isn't in `State.Realtime`. Make sure NT8 is connected to data feed and the chart is live (not historical-only) |
| Step 9: BOTH tests fail with "no ack" after 120s | Timer not firing. Re-disable + re-enable strategy on chart. Watch Output for any `poll timer error` messages |
| Step 9: tests pass but heartbeat goes stale within minutes | The timer threw an uncaught exception. Check `shared/logs/nt8_errors.log` for the entry tagged `OnPollTimerElapsed[MNQ]` |
| Want to rollback to v10 | Copy `ninjakng_bridge/NinjaKingStrategy.cs` from a git commit prior to v12 mirror back into NT8's Strategies folder, recompile. Python side will silently work with v10 too because the pending path uses per-instrument naming that v10 doesn't read — so you must ALSO revert `execution/signal_writer.py`'s pending_path change |

## What every known failure mode now closes

| Failure mode | Closed by |
|---|---|
| Overnight tick starvation (signals STALE_AGE'd waiting for a tick) | v12-B: timer parses every 1.5s; bar thread picks up flag on next tick (any tick within 45s recovers the signal) |
| OnBarUpdate freeze leaving strategy functionally dead | Not addressed in .cs (no evidence real freezes ever occurred — see analysis below). v12-Python session-aware detector stops the false-FROZEN spam |
| `_entryOrder` stuck Working forever (broker hang) | v12-C: 30s watchdog cancels + clears, runs on bar thread |
| MNQ/MES race on shared `pending.txt` | v12-A + Python signal_writer update |
| Lost GOs invisible in digest | Python: ai_decision='GO' preserved on execution failure; new digest funnel line |
| Forever-PENDING DB rows masquerading as AI hangs | Earlier `update_signal_outcome` work — finalizer wired into every post-PENDING exit |
| MES_ENABLED=False blocking startup on stale MES heartbeat | Earlier `_check_strategy_heartbeat` gating |

### Why the .cs doesn't try to handle "OnBarUpdate freeze"
Log analysis on 2026-06-23 showed every "FROZEN" alert was a false positive: the M5 candle CSV had also gone stale, meaning ticks weren't flowing at all (benign overnight idle / chart disconnected from feed), not that the tick handler was orphaned. There is no evidence in the available logs of a real OnBarUpdate freeze ever occurring. The session-aware Python detector now distinguishes "ticks coming but tick handler stuck" (real freeze, alert loudly) from "no ticks at all" (benign, silent). If a real freeze ever does occur, the alert will fire correctly and we can address with a thread-marshal pattern at that time. For now, the lower-risk flag-based handoff covers every observed failure.

After v12 deploys cleanly, the bridge is fully hardened against every failure mode actually seen in the logs.
