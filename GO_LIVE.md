# GO LIVE -- multi-instrument sweep (wider-stop/3R), tonight's session

Validated set: **MCL, MYM, MGC, MHG** (SIL off by default -- big per-trade risk).
Only instruments whose NT8 chart is up will trade; the rest are skipped automatically.
Session-gated: first entries are the morning kill zones (London 3:00am ET onward), not
the overnight open -- so leaving it running tonight arms it for the Monday-morning windows.

---

## A. COMMANDS

```bash
# ===== START / STOP the whole book (ONE process runs ALL enabled instruments) =====
python run_multi.py live        # START live on the eval (all enabled+ready instruments)
python stop_bot.py              # STOP gracefully from any terminal (NT8 still manages open exits)
python run_multi.py paper       # dry run, internal sim (no NT8 needed) -- safe test first
python run_multi.py sim         # routes to NT8 SIM account
# (never run run_mcl.py AND run_multi.py together -- double orders)

# ===== DIGEST: one-command health of the whole book =====
python digest.py                # per-instrument bridge/data/position + balance + trades

# ===== VERIFY before going live =====
python -c "from execution.mffu_compliance import read_ground_truth_balance as r; print(r())"   # want fresh:True
python -c "from data.nt8_reader import is_bridge_connected as c; print({i:c(instrument=i) for i in ['MCL','MYM','MGC','MHG']})"

# ===== REFLECTION / learning (auto-runs at flat-close; run manually anytime) =====
python mcl_reflect.py ALL           # portfolio reflection + failure analysis
python mcl_reflect.py ALL --llm     # + offline Claude failure diagnosis + hypotheses
python mcl_reflect.py MGC           # one instrument

# ===== RESEARCH (offline, never touches live) =====
python backtesting/run_cost_realism_screen.py
python backtesting/edge_decay.py            # is the edge fading? (re-run on new data)
```

Status: `run_multi.py` prints ONE clean status line per minute showing every instrument
(position, price, bridge up/down). Real entries/exits/blocks print immediately.

---

## B. NT8 CHART SETUP (per instrument)

Replicate the working MCL setup for each new instrument. **Each instrument = its own
5-minute chart on the eval account**, with NinjaKingBridge + NinjaKingStrategy. The
**Monitor goes on ONE chart only** (it reads the account, not bars -- adding it to every
chart makes them fight over account_balance.txt).

Shared for everything: **Share Dir = `C:\Users\conno\NinjaKing\shared`**

| Instrument | NT8 chart | Bridge (Indicator) | Strategy (Strategy) | Monitor |
|---|---|---|---|---|
| **MCL** crude | MCL front-month, 5-min | yes (writes mcl_m5.csv) | yes, Enabled, OnEachTick (state_MCL.txt) | **YES -- put the ONE Monitor here** |
| **MYM** Dow | MYM front-month, 5-min | yes (mym_m5.csv) | yes, Enabled, OnEachTick (state_MYM.txt) | no |
| **MGC** gold | MGC front-month, 5-min | yes (mgc_m5.csv) | yes, Enabled, OnEachTick (state_MGC.txt) | no |
| **MHG** copper | MHG front-month, 5-min | yes (mhg_m5.csv) | yes, Enabled, OnEachTick (state_MHG.txt) | no |

Per-component settings (from docs/NT8_SETTINGS.md):
- **NinjaKingBridge** (Indicator): Calculate=OnBarClose, IsOverlay=true, Share Dir set.
  Instrument is auto-detected from the chart -> writes `<inst>_m5.csv/_h1/_h4`. Use a
  **5-minute** chart (matches the validated timeframe; the runner also resamples defensively).
- **NinjaKingStrategy** (Strategy): Calculate=**OnEachTick**, BarsRequiredToTrade=1,
  Share Dir set, then **Enable** it (not just add). Confirm Output: "NinjaKingStrategy v13".
  Writes `state_<INST>.txt` + `strategy_heartbeat_<INST>.txt`, polls `pending_<INST>.txt`.
- **NinjaKingMonitor** (Indicator, ONE chart): IsSuspendedWhileInactive=**false**,
  Starting Balance=`49887.05`, **Account Name = your exact eval account** (so it doesn't
  read Sim101), Share Dir set. Writes `account_balance.txt` every ~30s.

Use the **front / most-liquid contract month** NT8 shows for each (MGC/MHG roll on their
own calendars). The bridge keys off the root symbol, so the month doesn't matter to the bot.

---

## C. GO-LIVE STEPS (in order)

1. **Set up charts.** For each instrument you want live tonight, open its 5-min chart on
   the eval account and add NinjaKingBridge + NinjaKingStrategy (Enable the strategy).
   Put the ONE NinjaKingMonitor on the MCL chart. MCL is already done.
2. **Flip the registry.** In `instruments.py`, for each instrument whose chart is now up,
   set `nt8_ready=True` (they're already `enabled=True`). MCL is already ready.
3. **Verify data + balance** (commands B-2 and B-3): every intended instrument must show
   bridge `True`, and the balance feed must be `fresh:True` with your real eval balance.
   (If balance is wrong/stale, fix the Monitor's Account Name -- the bot will correctly
   REFUSE to trade in live mode without a good balance feed.)
4. **Paper smoke test** (optional, 1 min): `python run_multi.py paper` -- confirm the
   startup SIZING SELF-CHECK shows the right point_value per instrument and it lists the
   instruments you expect. Ctrl-C.
5. **Go live:** `python run_multi.py live`. Leave it running. It arms for the morning
   kill zones. Guardrails active: 1 contract/instrument, 2 concurrent max, wider-stop/3R
   exit, kill-zone + TradeDay compliance + ground-truth-balance gates.
6. **WATCH THE FIRST FILLS.** The 2-tick cost assumption behind all the validation is
   unconfirmed until real fills. On the first trades, compare signal price vs actual fill
   (entry and exit). Good ~1-tick fills = better than modeled; ~3-tick = margins tighten.
7. **Morning after:** reflection auto-ran at flat-close -> read
   `shared/reports/reflections/reflect_ALL_<date>.md` (failure analysis + what to watch).
   Run `python mcl_reflect.py ALL --llm` for the AI's failure diagnosis + hypotheses.

---

## D. SAFETY NOTES
- **One launcher only.** run_multi replaces run_mcl. Two bots on one account = double orders.
- **Point values are the sizing multiplier** and are printed at startup -- eyeball them.
- **Micros keep risk bounded**: ~$34-90 risk/contract (MCL/MYM/MGC/MHG). SIL is ~$280/trade
  (off by default). Concurrent cap = 2 positions so aggregate risk stays inside the $2k DD.
- **Scaling:** start at 1 contract (the cap). Once real fills look clean over a few days,
  raise `max_contracts` per instrument deliberately -- more size is the main lever to
  thousands/month, bounded by the DD.
