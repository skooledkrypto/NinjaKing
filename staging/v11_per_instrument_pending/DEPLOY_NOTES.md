# v11 — Per-Instrument Pending Files (Eliminates MNQ/MES Race)

**STATUS:** Staged for weekend deploy. NOT YET ACTIVE.

## What this fixes

The 2026-06-22 verifier diagnosis showed that when both MNQ and MES NinjaKingStrategy
instances are enabled, they race to claim a shared `pending.txt`. MES wins half the time,
sees `instrument=MNQ` on line 8, and returns the file to the queue. This thrashes the file
for 40+ seconds per signal — long enough that the Python sync wait (30s) times out and the
async poll catches it late, or the verifier (20s window) fails outright.

The fix: each NT8 instance polls its OWN pending file (`pending_MNQ.txt`, `pending_MES.txt`).
No contention possible. Cross-instrument routing logic in the .cs becomes dead code.

## Files to change

1. `ninjakng_bridge\NinjaKingStrategy.cs` — path constant + remove cross-inst routing
2. `execution\signal_writer.py` — path constant
3. `tests\test_bridge_timeout.py` — update FakeNT8 to use per-instrument path
4. `tests\verify_live_handshake.py` — update verifier path

All four edits are tiny (1-5 lines each). Diffs below.

---

## Diff 1 — NinjaKingStrategy.cs (the only file requiring recompile)

**a)** Bump version strings v10 → v11 in five places:

```
// NinjaKingStrategy.cs  v11 -- per-instrument pending files (eliminates MNQ/MES race)
...
Description = "NinjaKing v11 -- per-instrument pending files (eliminates MNQ/MES race)";
...
Print("NinjaKingStrategy v11: initialized (unmanaged) -- ShareDir=" + ShareDir);
Print("NinjaKingStrategy v11: heartbeat timer started (30s interval)");
Print("NinjaKingStrategy v11: terminated");
```

**b)** In `State.DataLoaded`, change the pending path to be per-instrument:

```csharp
// BEFORE (v10):
_pendingPath = Path.Combine(signalsDir, "pending.txt");

// AFTER (v11):
_pendingPath = Path.Combine(signalsDir, "pending_" + _instrumentName + ".txt");
```

`_instrumentName` is already initialized one line above this assignment, so no ordering
concern.

**c)** In `PollPendingSignal`, the cross-instrument routing branch becomes dead code (each
chart only sees its own file). Replace the routing branch with a hard rejection — if the
file's `instrument` field doesn't match the chart we're on, something is wrong upstream
and we should refuse rather than silently re-queue.

```csharp
// BEFORE (v10):
string sigInstrument = lines[8].Trim().ToUpper();
if (!string.IsNullOrEmpty(sigInstrument) && sigInstrument != _instrumentName.ToUpper())
{
    Print(string.Format(
        "NinjaKingStrategy: signal for {0} rejected on {1} chart -- returning to queue",
        sigInstrument, _instrumentName));
    try { File.Move(lockPath, _pendingPath); } catch { }
    return;
}

// AFTER (v11):
string sigInstrument = lines[8].Trim().ToUpper();
if (!string.IsNullOrEmpty(sigInstrument) && sigInstrument != _instrumentName.ToUpper())
{
    // With per-instrument pending files, a mismatch means signal_writer wrote to
    // the wrong path. Reject hard -- don't re-queue (no other chart polls this file).
    Print(string.Format(
        "NinjaKingStrategy: instrument mismatch -- file says {0}, chart is {1} -- REJECTING",
        sigInstrument, _instrumentName));
    string mismatchMsg = "Instrument mismatch: file=" + sigInstrument + " chart=" + _instrumentName;
    try { File.Delete(lockPath); } catch { }
    WriteFilled("ERROR", mismatchMsg);
    return;
}
```

That's the entire .cs diff. Roughly 10 lines changed total (counting version bumps).

---

## Diff 2 — execution/signal_writer.py

In `write_signal`, change the path construction:

```python
# BEFORE (v10):
pending_path = os.path.join(signals_dir, "pending.txt")

# AFTER (v11):
pending_path = os.path.join(signals_dir, "pending_%s.txt" % inst.upper())
```

`inst` is already in scope (`inst = instrument or INSTRUMENT` near the top of `write_signal`).
The variable `pending_path` is referenced 7 times further down — all of them are correct
under the new path.

No other Python changes needed. `execution/nt8_bridge.py` takes `signals_dir` and uses
`os.path.join(signals_dir, "pending.txt")` in `_force_clear_pending` — this needs to become
instrument-aware. Two options:

**Option A (cleaner)** — change `register_pending` and `_force_clear_pending` to take the
exact `pending_path` instead of `signals_dir`:

```python
# nt8_bridge.py - register_pending signature:
def register_pending(signal_id, fingerprint, instr, signals_dir, pending_path,
                     poll_secs, on_filled, on_rejected, on_expired):
    ...
    filled_path  = os.path.join(signals_dir, "filled.txt")
    # pending_path is now an explicit param, not derived
```

And update the two `register_pending` call sites in `start_ninjakng.py` to pass:
```python
"pending_path": os.path.join(PROJECT_ROOT, "shared", "signals", "pending_%s.txt" % instr.upper()),
```

**Option B (lazier)** — derive the per-instrument path inside `_force_clear_pending`:

```python
def _force_clear_pending(signals_dir, instr):
    pending_path = os.path.join(signals_dir, "pending_%s.txt" % instr.upper())
    for path in (pending_path, pending_path + ".lock"):
        ...
```

Both work. Option A is more explicit, Option B touches fewer files.

---

## Diff 3 — tests/test_bridge_timeout.py

`FakeNT8` reads `pending.txt` directly via `_read_pending(self.signals_dir)`. Update the
helper to take an instrument:

```python
# BEFORE:
def _read_pending(signals_dir):
    path = os.path.join(signals_dir, "pending.txt")
    ...

# AFTER:
def _read_pending(signals_dir, instrument):
    path = os.path.join(signals_dir, "pending_%s.txt" % instrument.upper())
    ...
```

And update `FakeNT8.run()` to pass `parsed["instrument"]`. The FakeNT8 also needs the
instrument it's simulating — pass it through `__init__`:

```python
def __init__(self, signals_dir, instrument, pickup_delay, simulated_fill_price,
             current_price_at_pickup):
    ...
    self.instrument = instrument

def run(self):
    parsed = _read_pending(self.signals_dir, self.instrument)
    ...
```

The three scenario tests construct `FakeNT8` with `instrument="MNQ"` — add that arg.

---

## Diff 4 — tests/verify_live_handshake.py

`_write_pending` writes to a hardcoded `pending.txt`. Make it instrument-aware:

```python
# BEFORE:
pending = os.path.join(SIGNALS_DIR, "pending.txt")

# AFTER:
pending = os.path.join(SIGNALS_DIR, "pending_%s.txt" % instrument.upper())
```

`_clear_old_files` similarly:

```python
# BEFORE:
for name in ("pending.txt", "pending.txt.lock", "filled.txt"):

# AFTER:
for inst in ("MNQ", "MES"):
    for suffix in ("", ".lock"):
        path = os.path.join(SIGNALS_DIR, "pending_%s.txt%s" % (inst, suffix))
        try:
            if os.path.exists(path): os.remove(path)
        except OSError: pass
# Then clear filled.txt separately as before
```

---

## Deploy sequence (this weekend, NOT tonight)

This is a recompile, so plan for a quiet window — Saturday or Sunday is ideal, weekday
outside session hours acceptable.

1. **Stop the Python bot** if running.
2. **Disable NinjaKingStrategy on BOTH MNQ and MES charts**. Watch Output for `v10: terminated`.
3. **Apply the four diffs** above (or copy from staging if I produce full files later).
4. **Copy the new .cs to NT8's Strategies dir**:
   ```powershell
   Copy-Item "C:\Users\conno\NinjaKing\ninjakng_bridge\NinjaKingStrategy.cs" `
             "$env:USERPROFILE\Documents\NinjaTrader 8\bin\Custom\Strategies\NinjaKingStrategy.cs" `
             -Force
   Get-Content "$env:USERPROFILE\Documents\NinjaTrader 8\bin\Custom\Strategies\NinjaKingStrategy.cs" -TotalCount 1
   ```
   Expected first line: `// NinjaKingStrategy.cs  v11 -- per-instrument pending files (eliminates MNQ/MES race)`
5. **Compile in NT8**. Errors pane must be empty.
6. **Manual re-enable on BOTH charts**. Watch Output for `v11: initialized` on each.
7. **Verify onbar_heartbeat still ticks**:
   ```powershell
   Get-Content C:\Users\conno\NinjaKing\shared\signals\onbar_heartbeat_MNQ.txt
   Get-Content C:\Users\conno\NinjaKing\shared\signals\onbar_heartbeat_MES.txt
   ```
   Both must advance.
8. **Run unit tests** (will need the diffs applied first):
   ```powershell
   python tests\test_bridge_timeout.py
   ```
   Should still be 7/7.
9. **Run verifier on MNQ** (with MES re-enabled this time — that's the whole point):
   ```powershell
   python tests\verify_live_handshake.py MNQ
   ```
   Both tests should pass within ~3 seconds each (vs the 40s+ contention we saw on shared file).
10. **Run verifier on MES**:
    ```powershell
    python tests\verify_live_handshake.py MES
    ```
    Both tests should also pass — confirming MES side works with no contention.
11. **Re-enable MES_ENABLED in config.py** if you set it to False for tonight.

## Rollback

If anything breaks, revert is fast:
- Restore the prior v10 `.cs` (you can `git stash` before applying or keep a backup).
- Restore `signal_writer.py`.
- Recompile, disable+enable on charts.
- Run MNQ-only with MES disabled — same as tonight.

## What this does NOT do

- Doesn't change AI gate logic
- Doesn't change order placement
- Doesn't change staleness check (the v9/v10 logic stays)
- Doesn't change OnBarUpdate liveness heartbeat (v10 instrumentation stays)
- Doesn't change bracket management or fills

This is a pure path-routing fix. Bridge contract stays identical otherwise.
