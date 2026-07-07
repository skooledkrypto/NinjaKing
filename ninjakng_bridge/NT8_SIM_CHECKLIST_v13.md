# NinjaKing v13 — NT8 Sim101 / Playback Verification Checklist

**Purpose:** This is the REAL gate before the live eval account sees v13. The Python
proofs (`tests/test_reconciliation_sim.py`, `tests/test_executions_ledger.py`,
`tests/test_digest_reconcile_integration.py`) prove the *algorithm*. This checklist
proves the *actual compiled C#* behaves correctly inside NinjaTrader 8.

**Do every test on a SIM101 (or Playback) account. Do NOT enable the live eval
account until every box below is checked and signed.**

The three behaviors that MUST hold (from the incident):
- **(A)** A flatten CANCELS just-placed brackets — no orphan forms.
- **(B)** A ghost/unrecognized position is AUTO-FLATTENED.
- **(C)** A legit just-entered trade is NEVER falsely flattened.

---

## 0. Pre-flight

- [ ] **Back up the current strategy file** (the deployed `.cs` in
  `Documents\NinjaTrader 8\bin\Custom\Strategies\`) so you can roll back instantly.
- [ ] Copy the new `NinjaKingStrategy.cs` into
  `Documents\NinjaTrader 8\bin\Custom\Strategies\`.
- [ ] **Compile:** Tools ▸ Edit NinjaScript ▸ Strategy ▸ Compile (F5). **Zero errors.**
  - If it fails to compile, STOP — note the error and do not proceed.
- [ ] Open **NinjaScript Output** window (New ▸ NinjaScript Output). You will read the
  `Print` lines here throughout. Set it to show the strategy's output.
- [ ] Add the strategy to a **MNQ M5 chart** on the **Sim101** account. Set
  `Share Dir = C:\Users\conno\NinjaKing\shared`. Enable the strategy.
- [ ] Confirm the Output window shows:
  `NinjaKingStrategy v13: initialized (unmanaged)` and
  `NinjaKingStrategy v13: heartbeat timer (30s) + poll timer (1500ms) started`.
  **If it still says v12, the old DLL loaded — recompile / restart NT8.**
- [ ] Confirm the strategy Description reads **v13 … (orphaned-position fix)** in the
  strategy parameters dialog.
- [ ] Note: `RECONCILE` arms only after **10s** (STARTUP_GRACE). Ghost confirmation
  takes **~3–5s** after that. So expect ghost auto-flattens ~3–5s after they appear.

**How to place a manual order in NT8 (used repeatedly below):** use the Chart Trader
DOM or the SuperDOM on the **same Sim101 account and MNQ instrument** the strategy is
running on. A manual order creates a real Position that the strategy did NOT open —
exactly a "ghost."

---

## TEST A — Flatten cancels just-placed brackets (FIX 1 + FIX 4)

**This is tonight's exact failure mode.** Goal: prove brackets get cancelled cleanly
when a flatten lands right after entry, so no orphan long/short is built.

Setup / actions:
1. Get the bot to take a real entry on Sim101. Easiest: let it trade a live signal, OR
   hand-write a signal file `shared\signals\pending_MNQ.txt` (10 lines, see the format
   at the top of `NinjaKingStrategy.cs`) with a small size (e.g. 2 contracts) and a
   near-market entry so it fills immediately.
2. **Within ~1 second of the entry filling**, trigger a flatten by writing
   `shared\signals\flatten_requested.txt` with the CURRENT timestamp in
   `yyyy-MM-dd HH:mm:ss` (ET). (You can do this fast with a tiny script, or use the
   Python `write_flatten_request()`.) Speed matters — the point is to hit the flatten
   while the brackets are freshly submitted.

Expected (read the Output window + Orders tab + Positions tab):
- [ ] Output shows `entry filled … bracket placed stop=… tp1=…`.
- [ ] Output shows `fresh flatten_requested.txt -- force-flat requested by Python` then
  `managed flatten initiated … (awaiting confirmed-flat before reset)`.
- [ ] In the **Orders tab**, `NKStop` and `NKTP1` end in state **Cancelled** (NOT
  Filled). A market `NKFlatClose` fills.
- [ ] Output shows `flatten confirmed FLAT -- resetting position state` then
  `position closed`.
- [ ] **Positions tab shows FLAT.** No new opposite-direction position appears in the
  next minutes.
- [ ] Repeat this test **5 times**, varying how fast you send the flatten (immediate,
  ~1s, ~3s after entry). Every time: brackets Cancelled, ends FLAT, no orphan.

**PASS:** brackets always Cancelled, always ends flat.
**FAIL (STOP):** if `NKStop` or `NKTP1` ever **Fills** after the flatten and a position
appears → capture the Orders tab + Output and do not go live.

---

## TEST B — Ghost auto-flatten, mid-session (FIX 2, GHOST_POSITION)

Goal: prove reconciliation auto-flattens an unrecognized position while the strategy
believes it is flat (tonight's aftermath — the state that sat for 3 hours).

Setup / actions:
1. Ensure the strategy has been running > 10s and has taken **at least one** trade this
   session (so it is past startup grace and `_executedSignals` is non-empty →
   the alert will be labeled `GHOST_POSITION`, not `GHOST_ON_STARTUP`).
2. Confirm the strategy is FLAT and idle (not in a trade, not flattening).
3. **Manually BUY 3 MNQ** on Sim101 via the DOM (this is the ghost — the strategy did
   not open it).

Expected within ~3–5 seconds:
- [ ] Output shows one or more `ghost candidate Long x3 -- confirming (n/3 checks …)`.
- [ ] Then the loud banner:
  ```
  NinjaKingStrategy: *********************************************************
  NinjaKingStrategy: *** GHOST_POSITION *** … NT8=Long x3 … strategy believed FLAT … flatten submitted
  NinjaKingStrategy: *********************************************************
  ```
- [ ] A market `NKGhostFlatten` order fills; Output shows
  `*** GHOST FLATTEN COMPLETE *** x3 …`.
- [ ] **Positions tab returns to FLAT.**
- [ ] File `shared\alerts\ghost_YYYYMMDD.log` contains a line describing the event.
- [ ] File `shared\fills\executions_YYYYMMDD.log` contains the manual BUY **and** the
  `NKGhostFlatten` SELL fills.
- [ ] Repeat with a **manual SELL 2** (ghost short) → auto-flattened the same way
  (`NKGhostFlatten` BuyToCover).

**PASS:** ghost flattened back to flat within ~5s, alert + ledger written.
**FAIL (STOP):** ghost persists > ~15s, or no `NKGhostFlatten` fires.

---

## TEST C — Ghost auto-flatten at STARTUP (FIX 2, GHOST_ON_STARTUP)

Goal: prove a position that already exists when the strategy starts (the restart case)
is flattened with the distinct startup label.

Setup / actions:
1. **Disable** the strategy.
2. While it is disabled, **manually BUY 4 MNQ** on Sim101 (pre-existing position).
3. **Enable** the strategy (fresh start; it has not traded this session).

Expected:
- [ ] For the first ~10s (STARTUP_GRACE) **nothing flattens** — reconciliation is
  intentionally holding fire. Position stays at 4.
- [ ] After ~10–15s, the loud banner appears labeled **`GHOST_ON_STARTUP`** (distinct
  from mid-session), `NKGhostFlatten` fills, Position → FLAT.
- [ ] `shared\alerts\ghost_YYYYMMDD.log` shows the `GHOST_ON_STARTUP` line.

**PASS:** startup position flattened after grace, labeled `GHOST_ON_STARTUP`.
**FAIL (STOP):** it flattens *during* the grace window (too aggressive), or never.

---

## TEST D — No FALSE flatten of a legit just-entered trade (GUARD — critical)

Goal: prove reconciliation NEVER flattens a normal trade the bot opens. This is the
guard that protects real money.

Setup / actions:
1. Let the strategy take a **normal entry** (live signal or a hand-written pending file),
   size 2–3.
2. Watch closely for the **first 10–15 seconds** after the entry fills, and then for
   the full life of the trade.

Expected:
- [ ] Entry fills, `NKStop` + `NKTP1` are placed and remain **Working**.
- [ ] **No `ghost candidate` line** referring to this position, and **no
  `NKGhostFlatten`** ever fires.
- [ ] The trade is managed normally (TP1/stop/flat-close as usual). Position tab matches
  what the strategy shows.
- [ ] Run this **at least 5 normal trades**, including at least one that hits TP1 and one
  that hits the stop. None are ever ghost-flattened.

**PASS:** zero false flattens across ≥5 normal trades.
**FAIL (STOP):** any `NKGhostFlatten` fires against a trade the bot legitimately opened.
This is the most important failure to catch — do not go live if it happens.

> Note: the guard works because during a real entry `_entryOrder != null` then
> `_inPosition == true`, so the position is always "recognized." The 3-check / 3-second
> debounce and the 5-second recent-fill grace are additional margin.

---

## TEST E — Complete ledger + true P&L in the digest (FIX 3)

Goal: prove every fill (including manual + ghost) is captured and the digest reports
true realized P&L.

Setup / actions:
1. After running Tests A–D, you will have a mix of bot trades, manual ghosts, and
   ghost-flattens for today on Sim101.
2. Open `shared\fills\executions_YYYYMMDD.log`.

Expected:
- [ ] Every fill you saw in the NT8 **Executions tab** for today appears as a line
  `execId|time|MNQ|orderName|action|price|qty|marketPosition` — including manual orders
  (orderName will be blank/NT-assigned) and `NKGhostFlatten`.
- [ ] Run the digest: `python report_digest.py` (or your normal digest command) for
  today. In **BALANCE RECONCILIATION**, confirm the new block
  `--- NT8 ground-truth ledger (executions_YYYYMMDD.log) ---` appears with a
  `TRUE realized P&L (ledger)` figure.
- [ ] Cross-check that `TRUE realized P&L (ledger)` matches the **Sim101 account's
  realized P&L** in NT8 (Account Performance) for today, within commissions.
- [ ] If any manual/ghost fills occurred, confirm the digest shows
  `*** GHOST / UNRECONCILED P&L DETECTED ***` with the delta and the ghost event list.

**PASS:** ledger captures all fills; digest true-P&L matches NT8 account realized P&L.
**FAIL:** any fill from the Executions tab is missing from the ledger.

---

## TEST F — Stale flatten-request landmine is defused (FIX 4)

Goal: prove an old `flatten_requested.txt` can never flatten a future entry.

Setup / actions:
1. With the strategy FLAT and idle, write `shared\signals\flatten_requested.txt` with a
   timestamp **older than 10 seconds** (e.g. two minutes ago) in `yyyy-MM-dd HH:mm:ss`.
2. Watch the Output window for a cycle or two.

Expected:
- [ ] Output shows
  `IGNORING stale flatten_requested.txt (age …s > 10s max) -- deleting landmine`.
- [ ] The file is **deleted** (check the folder).
- [ ] Now take a normal entry — it is **NOT** flattened by the (now-gone) stale file.
3. Second sub-test — cleanup while flat:
- [ ] Write a **fresh** `flatten_requested.txt` while the strategy is FLAT. Output shows
  `fresh flatten request but strategy is flat -- consumed, no-op` and the file is
  deleted (it does not linger to ambush the next entry).

**PASS:** stale file ignored+deleted; fresh-while-flat consumed+deleted; next entry
survives.
**FAIL (STOP):** a stale file triggers a flatten, or any file lingers after a cycle.

---

## Optional but recommended — Playback (historical) run

Run the strategy in **Market Replay / Playback** over a busy session (e.g. a NY open)
for a few hours at higher speed. Watch for:
- [ ] No unexpected `NKGhostFlatten` events during normal trading.
- [ ] `executions_YYYYMMDD.log` grows with every fill.
- [ ] No exceptions in the Output window (search for `error`).

---

## Sign-off

| Test | Behavior | Result | Date | Notes |
|------|----------|--------|------|-------|
| A | Flatten cancels just-placed brackets (×5) | ☐ PASS ☐ FAIL | | |
| B | Ghost auto-flatten mid-session (long + short) | ☐ PASS ☐ FAIL | | |
| C | Ghost auto-flatten at startup (labeled) | ☐ PASS ☐ FAIL | | |
| D | No false flatten of legit trade (×5) | ☐ PASS ☐ FAIL | | |
| E | Complete ledger + true-P&L digest | ☐ PASS ☐ FAIL | | |
| F | Stale flatten-request defused | ☐ PASS ☐ FAIL | | |

**Do not enable the live eval account until A, B, C, D, E, and F all read PASS.**
Test D (no false flatten) is the single most important line — if there is any doubt,
re-run it more times before trusting real money.
