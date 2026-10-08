// NinjaKingStrategy.cs  v13 -- POSITION INTEGRITY (orphaned-position fix)
// NinjaTrader 8 Strategy -- NinjaKing order execution bridge.
//
// v13 BUNDLED CHANGES (orphaned-position fix -- see the 2026-07-06 incident):
//   FIX 1. Robust bracket cancellation. CancelOrderSafe now cancels an order in
//          ANY non-terminal state (PendingSubmit/Accepted/Working), not just
//          Working -- a just-submitted bracket sitting non-Working when a flatten
//          fired was silently skipped, then went live and filled as an unintended
//          entry. Flatten paths no longer reset synchronously: they enter a
//          _flattening state and CheckFlattenConfirm resets ONLY once NT8 Position
//          reads Flat (cancel is async; do not assume it succeeded).
//   FIX 2. Position reconciliation + guarded auto-flatten. ReconcilePosition runs
//          UNCONDITIONALLY every cycle (old management only ran inside
//          if(_inPosition), so an unrecognized orphan was never examined). NT8
//          Position is ground truth; on a confirmed, guarded mismatch (strategy
//          believes FLAT but NT8 is not) it AUTO-FLATTENS. Guards: persistence
//          debounce, recent-entry/fill grace, one-in-flight, startup grace.
//          Pre-existing position at startup -> GHOST_ON_STARTUP flatten.
//   FIX 3. Complete fill ledger. OnExecutionUpdate logs EVERY fill (strategy,
//          ghost-flatten, MANUAL) to shared\fills\executions_YYYYMMDD.log so P&L
//          is never invisible again. Python reconstructs true realized P&L.
//   FIX 4. Stale flatten-request guard. flatten_requested.txt is now freshness-
//          checked (ignored/deleted if older than FLATTEN_REQUEST_MAX_AGE_SECS)
//          and consumed unconditionally even when flat, so it cannot linger as a
//          landmine that flattens the next entry ~1s after it fills.
//
// v12 BUNDLED CHANGES (one recompile vs v10):
//   A. Per-instrument pending file -- polls shared\signals\pending_<INST>.txt
//      (was: shared\signals\pending.txt, shared across MNQ + MES = race).
//   B. SPLIT POLL: timer thread PARSES, bar thread SUBMITS.
//      The 1.5s System.Timers.Timer reads & parses pending_<INST>.txt, runs
//      file I/O only (always thread-safe), sets _hasPendingSignal=true and
//      stores the parsed fields under _orderLock. OnBarUpdate (bar thread)
//      sees the flag and calls ExecuteSignal, where SubmitOrderUnmanaged is
//      invoked on the NT bar thread -- the design NT8 documentation actually
//      recommends. This solves overnight tick starvation as long as one tick
//      arrives within MAX_SIGNAL_AGE_SECS (45s) of the signal write -- which
//      it always does during trading hours.
//   C. Stuck entry watchdog -- if a Working entry order has neither filled
//      nor rejected within ENTRY_WATCHDOG_SECS, cancel it and free up the slot
//      for the next signal (was: _entryOrder stuck non-null = strategy stuck
//      flat indefinitely). Watchdog evaluation runs on the bar thread.
//   D. Hard-reject instrument mismatch -- pending_MNQ.txt that somehow tags
//      instrument=MES is now rejected with ERROR ack instead of re-queued
//      (re-queue made no sense once paths are per-instrument).
//
// DESIGN NOTE -- why not submit orders from the timer thread?
//   Per NT8 docs SubmitOrderUnmanaged is thread-safe, but field reports show
//   intermittent issues when called outside the bar thread. The original
//   justification for timer-thread submit was "survive OnBarUpdate freezes,"
//   but log analysis showed the "freeze" alerts we'd been seeing were false
//   positives -- the M5 candle CSV had also gone stale, meaning ticks weren't
//   flowing at all (benign overnight idle), not that the tick handler was
//   orphaned. The session-aware detector in Python now distinguishes these.
//   The safer flag-based design here handles every real-world scenario.
//
// Architecture: UNMANAGED (IsUnmanaged = true)
//   Entry  : SubmitOrderUnmanaged -- market order
//   After fill (OnOrderUpdate):
//     Stop  : SubmitOrderUnmanaged -- stop-market at _sigStop (full position)
//     TP1   : SubmitOrderUnmanaged -- limit, full position at tp1 price
//   TP1 fill closes position entirely -- stop cancelled immediately.
//   Flat close 4:30 PM ET: all bracket orders cancelled, market exit submitted.
//
// Setup in NT8:
//   1. Copy to Documents\NinjaTrader 8\bin\Custom\Strategies\
//   2. Compile (Tools > Edit NinjaScript > Compile)
//   3. Add strategy to the MNQ M5 chart (and the MES M5 chart if MES_ENABLED)
//   4. Set ShareDir to C:\Users\conno\NinjaKing\shared
//   5. Set account to MFFU eval account, enable real-time trading
//
// Signal file format (shared\signals\pending_<INST>.txt):
//   Line 0: signal_id  (e.g. NK_ABCD12345678)
//   Line 1: LONG or SHORT
//   Line 2: contracts (integer)
//   Line 3: entry price (decimal)
//   Line 4: stop loss price (decimal)
//   Line 5: tp1 price (decimal)
//   Line 6: tp2 price (decimal) -- written by Python but not used by NT8
//   Line 7: tp3 price (decimal) -- written by Python but not used by NT8
//   Line 8: instrument (MNQ/MES) -- chart cross-check
//   Line 9: created_at unix epoch seconds (UTC) -- staleness gate
//
// Fill confirmation (shared\signals\filled.txt):
//   FILLED            <- status
//   NK_ABCD12345678   <- signal_id
//   21350.25          <- actual fill price
//   2026-05-14 09:32:01

#region Using declarations
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.ComponentModel.DataAnnotations;
using System.Globalization;
using System.IO;
using System.Timers;
using System.Xml.Serialization;
using NinjaTrader.Cbi;
using NinjaTrader.Data;
using NinjaTrader.Gui;
using NinjaTrader.NinjaScript;
using NinjaTrader.NinjaScript.Strategies;
#endregion

namespace NinjaTrader.NinjaScript.Strategies
{
    public class NinjaKingStrategy : Strategy
    {
        // ------------------------------------------------------------------
        // CONSTANTS
        // ------------------------------------------------------------------
        private const double POLL_TIMER_MS         = 1500.0;  // v12: 1.5s timer-thread poll cadence
        private const double STATE_INTERVAL_SECS   = 5.0;
        private const int    FLAT_CLOSE_HOUR       = 16;      // 4:30 PM ET
        private const int    FLAT_CLOSE_MINUTE     = 30;
        private const double MAX_STOP_PCT          = 0.01;    // reject stop > 1% of entry price -- instrument-agnostic outlier guard (Python ATR cap is primary gate; C# has no ATR in the signal)
        private const double EXIT_COOLDOWN_SECS    = 60.0;    // re-entry blocked 60s after any position close
        private const double ENTRY_WATCHDOG_SECS   = 30.0;    // v12 item C: cancel Working entry stuck >30s with no fill

        // ------------------------------------------------------------------
        // v13 POSITION-INTEGRITY CONSTANTS (orphaned-position fix)
        //   FIX 1: robust bracket cancellation + confirm-before-reset
        //   FIX 2: unconditional position reconciliation + guarded auto-flatten
        //   FIX 4: stale flatten-request staleness guard
        // See NinjaKingStrategy design doc / tests/test_reconciliation_sim.py.
        // ------------------------------------------------------------------
        private const double RECONCILE_INTERVAL_SECS   = 1.0;   // FIX 2: reconcile NT8 Position vs belief at most this often
        private const int    GHOST_CONFIRM_CHECKS      = 3;     // FIX 2 Guard A: mismatch must persist this many checks
        private const double GHOST_CONFIRM_SECS        = 3.0;   // FIX 2 Guard A: ...and at least this many seconds
        private const double RECENT_ENTRY_GRACE_SECS   = 5.0;   // FIX 2 Guard B: no ghost-flatten within N s of an entry/fill
        private const double FLATTEN_CONFIRM_TIMEOUT   = 5.0;   // FIX 1: re-issue cancel/flatten if not confirmed flat in N s
        private const double STARTUP_GRACE_SECS        = 10.0;  // FIX 2: arm reconciliation N s after Realtime so startup settles
        private const double FLATTEN_REQUEST_MAX_AGE_SECS = 10.0; // FIX 4: ignore flatten_requested.txt older than this

        // Item 2 (staleness guard): a signal we pick up after a slow ack
        // is rejected if it is too old OR if price has drifted beyond the
        // entry zone. A late stale fill is worse than a missed trade.
        // Must mirror config.NT8_SIGNAL_MAX_AGE_SECS / NT8_PROXIMITY_FLOOR_PTS.
        private const double MAX_SIGNAL_AGE_SECS = 45.0;
        private const double PROXIMITY_FLOOR_PTS = 20.0;

        // OnBarUpdate liveness heartbeat. Written from INSIDE OnBarUpdate so
        // it proves the tick callback is actually firing -- the timer-thread
        // heartbeat keeps writing even when the tick handler is orphaned.
        private const double ONBAR_HB_INTERVAL_SECS = 5.0;

        // ------------------------------------------------------------------
        // FILE PATHS
        // ------------------------------------------------------------------
        private string _pendingPath;
        private string _filledPath;
        private string _statePath;
        private string _heartbeatPath;
        private string _onBarHbPath;
        private string _fillsDir;
        private string _nt8ErrorLogPath;
        private string _alertsDir;        // v13 FIX 2: ghost-position alert log directory

        // ------------------------------------------------------------------
        // TIMING
        // ------------------------------------------------------------------
        private DateTime _lastStateTime     = DateTime.MinValue;
        private DateTime _lastHeartbeatTime = DateTime.MinValue;
        private DateTime _lastExitTime      = DateTime.MinValue;
        private DateTime _lastOnBarHbTime   = DateTime.MinValue;
        private long     _onBarTickCount    = 0;
        private const double HEARTBEAT_INTERVAL_SECS = 30.0;

        // v12: timestamp of the most recent SubmitOrderUnmanaged for an
        // entry order. Read by the watchdog (bar thread) to detect Working
        // orders that never fill (broker hang / silent reject).
        private DateTime _entrySubmittedTime = DateTime.MinValue;

        // ------------------------------------------------------------------
        // TIMERS
        // ------------------------------------------------------------------
        private System.Timers.Timer _heartbeatTimer;
        private System.Timers.Timer _pollTimer;            // v12: 1.5s pending.txt poll, independent of ticks
        private readonly object     _orderLock = new object();  // v12: serializes timer body, ExecuteSignal, OnOrderUpdate state
        private string              _instrumentName;

        // ------------------------------------------------------------------
        // PENDING SIGNAL -- timer thread parses, bar thread submits.
        // _hasPendingSignal is the handoff flag, set under _orderLock.
        // ------------------------------------------------------------------
        private bool   _hasPendingSignal;
        private string _sigId;
        private string _sigDirection;
        private int    _sigContracts;
        private double _sigEntry;
        private double _sigStop;
        private double _sigTp1;
        private long   _sigCreatedAtEpoch;

        // ------------------------------------------------------------------
        // ORDERS
        // ------------------------------------------------------------------
        private Order _entryOrder;
        private Order _stopOrder;
        private Order _tp1Order;
        private Order _flatCloseOrder;

        // ------------------------------------------------------------------
        // POSITION STATE
        // ------------------------------------------------------------------
        private bool   _inPosition;
        private double _actualFillPrice;
        private int    _remainingContracts;
        private bool   _flatCloseSent;

        // ------------------------------------------------------------------
        // v13 POSITION-INTEGRITY STATE (orphaned-position fix)
        // ------------------------------------------------------------------
        // FIX 1: a flatten is in progress. While true, we do NOT reset/null the
        // order handles synchronously -- the confirm loop (CheckFlattenConfirm)
        // owns the reset, and only once NT8's real Position is Flat. This is the
        // core of "don't assume cancel succeeded; wait for confirmation."
        private bool     _flattening;
        private DateTime _flattenStartTime = DateTime.MinValue;

        // FIX 2: ghost-position reconciliation bookkeeping.
        private DateTime _lastReconcileTime = DateTime.MinValue;  // throttle to RECONCILE_INTERVAL_SECS
        private DateTime _ghostFirstSeenTime = DateTime.MinValue; // Guard A: when the current mismatch first appeared
        private int      _ghostConsecutiveCount;                  // Guard A: consecutive confirming checks
        private bool     _ghostFlattenInFlight;                   // Guard C: a ghost flatten is submitted, awaiting fill
        private DateTime _ghostFlattenTime = DateTime.MinValue;   // when the in-flight ghost flatten was submitted
        private Order    _ghostFlattenOrder;
        private DateTime _lastFillTime = DateTime.MinValue;       // Guard B: last time ANY execution filled
        private DateTime _realtimeStartTime = DateTime.MinValue;  // when State.Realtime began (startup grace)

        // FIX 3: complete execution ledger path (per-day, computed at write time).
        private string   _executionsDir;

        // ------------------------------------------------------------------
        // DEDUPLICATION
        // ------------------------------------------------------------------
        private HashSet<string> _executedSignals = new HashSet<string>();

        // ------------------------------------------------------------------
        // STATE MACHINE
        // ------------------------------------------------------------------
        protected override void OnStateChange()
        {
            if (State == State.SetDefaults)
            {
                Name        = "NinjaKingStrategy";
                Description = "NinjaKing v13 -- position-integrity: robust bracket cancel + "
                            + "unconditional reconciliation/auto-flatten + complete fill ledger + "
                            + "stale flatten-request guard (orphaned-position fix)";
                Calculate   = Calculate.OnEachTick;
                IsUnmanaged = true;

                BarsRequiredToTrade = 1;
                MaximumBarsLookBack = MaximumBarsLookBack.TwoHundredFiftySix;
                ShareDir            = @"C:\Users\conno\NinjaKing\shared";
            }
            else if (State == State.DataLoaded)
            {
                string signalsDir = Path.Combine(ShareDir, "signals");
                try { Directory.CreateDirectory(signalsDir); } catch { }

                _instrumentName  = Instrument.MasterInstrument.Name;
                // v12 item A: per-instrument pending file. Eliminates the MNQ/MES
                // race on the old shared pending.txt. _instrumentName MUST be set
                // before _pendingPath since the path now depends on it.
                _pendingPath     = Path.Combine(signalsDir, "pending_" + _instrumentName + ".txt");
                _filledPath      = Path.Combine(signalsDir, "filled.txt");
                _heartbeatPath   = Path.Combine(signalsDir, "strategy_heartbeat_" + _instrumentName + ".txt");
                _onBarHbPath     = Path.Combine(signalsDir, "onbar_heartbeat_" + _instrumentName + ".txt");
                // Per-instrument state file eliminates .tmp collision between MNQ and MES instances
                _statePath       = Path.Combine(ShareDir, "account", "state_" + _instrumentName + ".txt");
                _fillsDir        = Path.Combine(ShareDir, "fills");
                string logsDir   = Path.Combine(ShareDir, "logs");
                try { Directory.CreateDirectory(logsDir); } catch { }
                _nt8ErrorLogPath = Path.Combine(logsDir, "nt8_errors.log");
                try { Directory.CreateDirectory(_fillsDir); } catch { }
                // v13 FIX 2/3: ghost alert log + complete execution ledger
                _alertsDir     = Path.Combine(ShareDir, "alerts");
                _executionsDir = _fillsDir;   // executions_YYYYMMDD.log lives alongside fills_ log
                try { Directory.CreateDirectory(_alertsDir); } catch { }

                Print("NinjaKingStrategy v13: initialized (unmanaged) -- ShareDir=" + ShareDir
                      + " -- pending=" + _pendingPath);
            }
            else if (State == State.Realtime)
            {
                // v13 FIX 2: mark when real-time trading began so reconciliation
                // holds fire for STARTUP_GRACE_SECS while the position/state settle.
                _realtimeStartTime = DateTime.Now;

                // Existing 30s timer-thread heartbeat (writes strategy_heartbeat file
                // independent of tick arrival -- proves the strategy process is alive).
                _heartbeatTimer           = new System.Timers.Timer(30000);
                _heartbeatTimer.Elapsed  += OnHeartbeatTimerElapsed;
                _heartbeatTimer.AutoReset = true;
                _heartbeatTimer.Start();

                // v12 item B: dedicated 1.5s timer for pending.txt polling.
                // Runs on a thread-pool thread, independent of tick arrival.
                // Replaces the per-tick poll inside OnBarUpdate so signals are
                // processed even during overnight tick lulls or onbar freezes.
                _pollTimer           = new System.Timers.Timer(POLL_TIMER_MS);
                _pollTimer.Elapsed  += OnPollTimerElapsed;
                _pollTimer.AutoReset = true;
                _pollTimer.Start();

                Print("NinjaKingStrategy v13: heartbeat timer (30s) + poll timer ("
                      + POLL_TIMER_MS + "ms) started");
            }
            else if (State == State.Terminated)
            {
                if (_pollTimer != null)
                {
                    _pollTimer.Stop();
                    _pollTimer.Dispose();
                    _pollTimer = null;
                }
                if (_heartbeatTimer != null)
                {
                    _heartbeatTimer.Stop();
                    _heartbeatTimer.Dispose();
                    _heartbeatTimer = null;
                }
                Print("NinjaKingStrategy v13: terminated");
            }
        }

        // ------------------------------------------------------------------
        // BAR UPDATE -- per-tick. v12: order SUBMISSION lives here (bar thread).
        // The 1.5s timer thread does the file I/O + parse + sets the flag;
        // ExecuteSignal then runs synchronously on the bar thread on the next
        // tick. During trading hours ticks arrive constantly, so handoff
        // latency is ~50ms; the 45s MAX_SIGNAL_AGE_SECS window absorbs even
        // a multi-second tick gap.
        // ------------------------------------------------------------------
        protected override void OnBarUpdate()
        {
            if (BarsInProgress != 0) return;
            if (CurrentBar < BarsRequiredToTrade) return;

            // OnBarUpdate liveness heartbeat. Written BEFORE any other work so
            // a stuck branch can't suppress it. Minimal -- no Position / Close
            // access -- so it can't throw and detach the handler.
            _onBarTickCount++;
            if ((DateTime.Now - _lastOnBarHbTime).TotalSeconds >= ONBAR_HB_INTERVAL_SECS)
            {
                _lastOnBarHbTime = DateTime.Now;
                WriteOnBarHeartbeat();
            }

            // v12 item C: entry-order watchdog. If a Working entry has neither
            // filled nor rejected within ENTRY_WATCHDOG_SECS, cancel it. Runs
            // on the bar thread so CancelOrder is on the same thread as the
            // original SubmitOrderUnmanaged that created it.
            if (_entryOrder != null && !_inPosition
                && _entrySubmittedTime != DateTime.MinValue
                && (DateTime.Now - _entrySubmittedTime).TotalSeconds > ENTRY_WATCHDOG_SECS)
            {
                lock (_orderLock)
                {
                    if (_entryOrder != null && !_inPosition)
                    {
                        Print(string.Format(
                            "NinjaKingStrategy: ENTRY WATCHDOG -- order stuck >{0}s with no fill -- cancelling {1}",
                            ENTRY_WATCHDOG_SECS, _sigId));
                        WriteFilled("ERROR|ENTRY_WATCHDOG", string.Format(
                            "Entry order stuck >{0}s -- cancelled", ENTRY_WATCHDOG_SECS));
                        CancelOrderSafe(_entryOrder);
                        _entryOrder = null;
                        _entrySubmittedTime = DateTime.MinValue;
                    }
                }
            }

            // v12 item B: process pending signal parsed by the timer thread.
            // Reading the flag under _orderLock ensures we see a fully-committed
            // signal (all _sig* fields populated) before submitting the order.
            bool runExecute = false;
            lock (_orderLock)
            {
                // v13: never start a new entry while a flatten (managed or ghost) is
                // in progress -- entering mid-flatten is exactly how an opposite-side
                // position could be built.
                if (_hasPendingSignal && _entryOrder == null && !_inPosition
                    && !_flattening && !_ghostFlattenInFlight)
                {
                    _hasPendingSignal = false;
                    runExecute = true;
                }
            }
            if (runExecute)
            {
                // ExecuteSignal owns its own try/catch + lock for the actual
                // SubmitOrderUnmanaged. Runs entirely on the bar thread.
                ExecuteSignal();
            }

            // v13 FIX 2: position reconciliation runs UNCONDITIONALLY, every cycle,
            // regardless of internal state. This is the safety net the old code lacked:
            // management only ran inside if(_inPosition), so an orphaned position the
            // strategy did not recognize was never checked. Ground truth = NT8 Position.
            ReconcilePosition();

            // v13 FIX 4: consume/clear flatten_requested.txt unconditionally (even when
            // flat) so a stale file cannot linger as a landmine, and enforce a freshness
            // window so a request written earlier cannot flatten a future entry.
            CheckFlattenRequest();

            // v13 FIX 1: while a managed flatten is in progress, drive it to confirmed
            // flat (re-cancel non-terminal brackets, re-flatten residual on timeout).
            // Do NOT reset internal state until NT8 Position actually reads Flat.
            if (_flattening)
                CheckFlattenConfirm();

            if (_inPosition)
                ManagePosition();

            if ((DateTime.Now - _lastStateTime).TotalSeconds >= STATE_INTERVAL_SECS)
            {
                _lastStateTime = DateTime.Now;
                WriteStateFile();
            }

            if ((DateTime.Now - _lastHeartbeatTime).TotalSeconds >= HEARTBEAT_INTERVAL_SECS)
            {
                _lastHeartbeatTime = DateTime.Now;
                WriteHeartbeat();
            }
        }

        // ------------------------------------------------------------------
        // ORDER UPDATE -- entry fill triggers bracket placement.
        // v12: state changes that affect _entryOrder are inside _orderLock
        // so the timer-thread poll and watchdog see a consistent view.
        // ------------------------------------------------------------------
        protected override void OnOrderUpdate(
            Order order, double limitPrice, double stopPrice,
            int quantity, int filled, double averageFillPrice,
            OrderState orderState, DateTime time, ErrorCode error, string comment)
        {
            lock (_orderLock)
            {
                // Entry filled -- place stop + TP1 bracket immediately
                if (_entryOrder != null && order == _entryOrder && orderState == OrderState.Filled)
                {
                    _actualFillPrice = averageFillPrice;
                    _inPosition      = true;
                    PlaceBracketOrders();
                    WriteFilled("FILLED", averageFillPrice.ToString("F2", CultureInfo.InvariantCulture));
                    Print(string.Format(
                        "NinjaKingStrategy: entry filled {0:F2} -- bracket placed stop={1:F2} tp1={2:F2}",
                        averageFillPrice, _sigStop, _sigTp1));
                    return;
                }

                // Entry rejected or cancelled -- clear _entryOrder so next signal can be polled.
                // v12: the watchdog cancels stuck Working orders; that cancellation lands here.
                if (_entryOrder != null && order == _entryOrder
                    && (orderState == OrderState.Cancelled || orderState == OrderState.Rejected))
                {
                    string reason = string.Format("Entry order {0} -- signal {1}", orderState.ToString(), _sigId);
                    Print("NinjaKingStrategy: " + reason);
                    WriteFilled("ERROR", reason);
                    _entryOrder = null;
                    return;
                }

                // v13 FIX 2: ghost-flatten order lifecycle. Handled BEFORE the
                // !_inPosition guard because a ghost flatten fires precisely when the
                // strategy recognizes FLAT (_inPosition == false) but NT8 holds a
                // position. Reconciliation submitted NKGhostFlatten; resolve it here.
                if (_ghostFlattenOrder != null && order == _ghostFlattenOrder)
                {
                    if (orderState == OrderState.Filled)
                    {
                        Print(string.Format(
                            "NinjaKingStrategy: *** GHOST FLATTEN COMPLETE *** x{0} at {1:F2} -- unrecognized position closed",
                            filled, averageFillPrice));
                        WriteExitFill("GHOST_FLATTEN", averageFillPrice, filled);
                        _ghostFlattenOrder    = null;
                        _ghostFlattenInFlight = false;
                        _ghostConsecutiveCount = 0;
                        _ghostFirstSeenTime   = DateTime.MinValue;
                        _lastExitTime         = DateTime.Now;   // 60s re-entry cooldown
                        WriteStateFile();
                    }
                    else if (orderState == OrderState.Cancelled || orderState == OrderState.Rejected)
                    {
                        // Let reconciliation re-arm and retry on the next confirmed cycle.
                        Print("NinjaKingStrategy: ghost flatten " + orderState.ToString() + " -- will retry via reconciliation");
                        _ghostFlattenOrder    = null;
                        _ghostFlattenInFlight = false;
                    }
                    return;
                }

                if (!_inPosition) return;

                // TP1 filled -- position closed in full, cancel stop.
                // v13 FIX 1: during a managed flatten, do NOT reset here -- the confirm
                // loop owns the reset and only once NT8 Position reads Flat (a bracket
                // that fills instead of cancelling is exactly the race Fix 2 backstops).
                if (_tp1Order != null && order == _tp1Order && orderState == OrderState.Filled)
                {
                    Print(string.Format(
                        "NinjaKingStrategy: TP1 +1.5R filled x{0} at {1:F2}", filled, averageFillPrice));
                    WriteExitFill("TP1", averageFillPrice, filled);
                    CancelOrderSafe(_stopOrder);
                    if (!_flattening) ResetPositionState();
                    return;
                }

                // Stop order rejected by NT8 -- price band violation, emergency exit
                if (_stopOrder != null && order == _stopOrder && orderState == OrderState.Rejected)
                {
                    Print("NinjaKingStrategy: stop order REJECTED by NT8 -- price band violation");
                    WriteFilled("ERROR|STOP_REJECTED|price_band", "Stop order rejected by NT8 broker");
                    CancelOrderSafe(_tp1Order);
                    bool isLong2 = _sigDirection == "LONG";
                    OrderAction exitEmerg = isLong2 ? OrderAction.Sell : OrderAction.BuyToCover;
                    SubmitOrderUnmanaged(0, exitEmerg, OrderType.Market,
                        _remainingContracts, 0, 0, "", "NKEmergencyExit");
                    _stopOrder = null;
                    ResetPositionState();
                    return;
                }

                // Stop filled -- cancel TP1.
                // v13 FIX 1: defer reset to the confirm loop while flattening.
                if (_stopOrder != null && order == _stopOrder && orderState == OrderState.Filled)
                {
                    Print(string.Format("NinjaKingStrategy: stop filled x{0} at {1:F2}", filled, averageFillPrice));
                    WriteExitFill("STOP", averageFillPrice, filled);
                    CancelOrderSafe(_tp1Order);
                    if (!_flattening) ResetPositionState();
                    return;
                }

                // Flat close filled -- record actual fill price.
                // v13 FIX 1: do NOT reset here. The market flatten filling does not by
                // itself prove we are flat (a bracket may have filled the opposite way in
                // the same window). CheckFlattenConfirm resets only when Position == Flat.
                if (_flatCloseOrder != null && order == _flatCloseOrder && orderState == OrderState.Filled)
                {
                    Print(string.Format("NinjaKingStrategy: flat close filled x{0} at {1:F2}", filled, averageFillPrice));
                    WriteExitFill("FLATTEN", averageFillPrice, filled);
                    _flatCloseOrder = null;
                    if (!_flattening) ResetPositionState();
                    return;
                }
            }
        }

        // ------------------------------------------------------------------
        // v12 item B: TIMER-THREAD PARSE HANDLER (file I/O only, no order submit)
        // Runs on a thread-pool thread every POLL_TIMER_MS, regardless of tick
        // arrival. Reads + parses pending_<INST>.txt, runs the cheap pre-checks
        // (instrument tag, line count), and on success sets _hasPendingSignal.
        // The actual SubmitOrderUnmanaged happens on the bar thread inside
        // ExecuteSignal -- the NT8-recommended threading pattern.
        // Try/catch around the whole body so an unhandled exception cannot
        // kill the timer.
        // ------------------------------------------------------------------
        private void OnPollTimerElapsed(object sender, System.Timers.ElapsedEventArgs e)
        {
            try
            {
                // Fast skip checks WITHOUT holding the lock -- if there's nothing
                // to do, we don't even contend on _orderLock with OnBarUpdate.
                if (_hasPendingSignal) return;          // bar thread hasn't picked it up yet
                if (_entryOrder != null || _inPosition) return;
                if (_flattening || _ghostFlattenInFlight) return;   // v13: no new signal mid-flatten
                if ((DateTime.Now - _lastExitTime).TotalSeconds < EXIT_COOLDOWN_SECS) return;
                if (!File.Exists(_pendingPath)) return;

                ParsePending();
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: poll timer error -- " + ex.Message);
                AppendNt8Error("OnPollTimerElapsed[" + _instrumentName + "]", ex.Message);
            }
        }

        // ------------------------------------------------------------------
        // PARSE PENDING -- called from _pollTimer (background thread).
        // FILE I/O ONLY. No SubmitOrderUnmanaged, no Close[0], no Position
        // access -- those are not safe outside the bar thread. The expensive
        // validation (age, proximity, stop distance) happens in ExecuteSignal
        // on the bar thread, where Close[0] is current and order submission
        // is on the right thread.
        // ------------------------------------------------------------------
        private void ParsePending()
        {
            // Atomic claim via rename so a second timer fire can't double-process.
            // Belt-and-braces alongside _orderLock; harmless if redundant.
            string lockPath = _pendingPath + ".lock";
            try { File.Move(_pendingPath, lockPath); }
            catch { return; }

            try
            {
                string[] lines = File.ReadAllLines(lockPath);

                if (lines.Length < 10)
                {
                    string malformedMsg = string.Format(
                        "MALFORMED: pending.txt has {0} lines, need 10", lines.Length);
                    Print("NinjaKingStrategy: " + malformedMsg);
                    File.Delete(lockPath);
                    // Pull whatever sid we can salvage so Python's _await_filled matches it.
                    string sigIdSalvage = lines.Length > 0 ? lines[0].Trim() : "MALFORMED";
                    lock (_orderLock) { _sigId = sigIdSalvage; }
                    WriteFilled("ERROR", malformedMsg);
                    return;
                }

                // Pull signal_id up so the ERROR ack on instrument mismatch carries it.
                string sigIdLocal = lines[0].Trim();

                // v12 item D: hard-reject instrument mismatch (per-instrument paths
                // mean re-queue makes no sense). WriteFilled needs _sigId set first
                // so the ack carries the right id back to Python.
                string sigInstrument = lines[8].Trim().ToUpper();
                if (!string.IsNullOrEmpty(sigInstrument) && sigInstrument != _instrumentName.ToUpper())
                {
                    lock (_orderLock) { _sigId = sigIdLocal; }
                    string mismatchMsg = string.Format(
                        "instrument mismatch: file says {0}, chart is {1}",
                        sigInstrument, _instrumentName);
                    Print("NinjaKingStrategy: " + mismatchMsg + " -- REJECTING");
                    try { File.Delete(lockPath); } catch { }
                    WriteFilled("ERROR", mismatchMsg);
                    return;
                }

                // Parse into locals first; commit under lock as a unit so the bar
                // thread never sees a half-populated signal struct.
                string sigDirection = lines[1].Trim().ToUpper();
                int    sigContracts = int.Parse(lines[2].Trim());
                double sigEntry     = double.Parse(lines[3].Trim(), CultureInfo.InvariantCulture);
                double sigStop      = double.Parse(lines[4].Trim(), CultureInfo.InvariantCulture);
                double sigTp1       = double.Parse(lines[5].Trim(), CultureInfo.InvariantCulture);
                long   sigEpoch     = 0;
                long.TryParse(lines[9].Trim(), out sigEpoch);

                File.Delete(lockPath);

                lock (_orderLock)
                {
                    // Double-check the bar thread hasn't picked up a previous signal
                    // between our outer fast-skip and now (paranoia under contention).
                    if (_hasPendingSignal || _entryOrder != null || _inPosition
                        || _flattening || _ghostFlattenInFlight)
                    {
                        // Drop this parse -- the next poll will re-read if a new
                        // pending file is written. Should never happen because the
                        // file was already claimed via rename, but be defensive.
                        return;
                    }
                    _sigId             = sigIdLocal;
                    _sigDirection      = sigDirection;
                    _sigContracts      = sigContracts;
                    _sigEntry          = sigEntry;
                    _sigStop           = sigStop;
                    _sigTp1            = sigTp1;
                    _sigCreatedAtEpoch = sigEpoch;
                    _hasPendingSignal  = true;
                }

                Print(string.Format(
                    "NinjaKingStrategy: signal parsed (handing to bar thread) -- {0} {1} x{2} entry={3:F2} sl={4:F2} tp1={5:F2}",
                    sigIdLocal, sigDirection, sigContracts, sigEntry, sigStop, sigTp1));
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: ParsePending error -- " + ex.Message);
                try { File.Delete(lockPath); } catch { }
                lock (_orderLock) { _sigId = "PARSE_ERR"; }
                WriteFilled("ERROR", ex.Message);
            }
        }

        // ------------------------------------------------------------------
        // EXECUTE SIGNAL -- bar thread only. Called from OnBarUpdate after
        // ParsePending set _hasPendingSignal. Runs the freshness / proximity /
        // stop-distance checks against current bar-thread Close[0], then
        // submits the market entry via SubmitOrderUnmanaged.
        // ------------------------------------------------------------------
        private void ExecuteSignal()
        {
            try
            {
                if (_executedSignals.Contains(_sigId))
                {
                    Print("NinjaKingStrategy: duplicate signal ignored -- " + _sigId);
                    WriteFilled("ERROR", "DUPLICATE: signal_id already executed this session");
                    return;
                }

                // Staleness guard: age
                if (_sigCreatedAtEpoch > 0)
                {
                    long nowEpoch  = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
                    double ageSecs = (double)(nowEpoch - _sigCreatedAtEpoch);
                    if (ageSecs > MAX_SIGNAL_AGE_SECS)
                    {
                        string ageMsg = string.Format(CultureInfo.InvariantCulture,
                            "STALE_AGE: signal age {0:F1}s > max {1:F1}s",
                            ageSecs, MAX_SIGNAL_AGE_SECS);
                        Print("NinjaKingStrategy: " + ageMsg + " -- " + _sigId);
                        WriteFilled("STALE", ageMsg);
                        return;
                    }
                }

                // Staleness guard: proximity. Bar thread, so Close[0] is safe.
                double currentPrice = Close[0];
                double stopDist     = Math.Abs(_sigEntry - _sigStop);
                double tolerance    = Math.Max(PROXIMITY_FLOOR_PTS, stopDist * 0.5);
                double gap          = Math.Abs(currentPrice - _sigEntry);
                if (gap > tolerance)
                {
                    string gapMsg = string.Format(CultureInfo.InvariantCulture,
                        "STALE_PRICE: gap {0:F2} > tol {1:F2} (entry={2:F2} curr={3:F2})",
                        gap, tolerance, _sigEntry, currentPrice);
                    Print("NinjaKingStrategy: " + gapMsg + " -- " + _sigId);
                    WriteFilled("STALE", gapMsg);
                    return;
                }

                // Hard stop distance check -- outlier guard as a % of entry price
                // so it scales across instruments (MYM ~52,820 vs MCL ~78). The
                // Python ATR-multiple cap is the primary gate; this catches only
                // corrupt/absurd stops that a bad-tick entry could produce.
                double maxStopDist = Math.Abs(_sigEntry) * MAX_STOP_PCT;
                if (stopDist > maxStopDist)
                {
                    Print(string.Format(CultureInfo.InvariantCulture,
                        "NinjaKingStrategy: Stop distance {0:F1} pts exceeds {1:F1}pt max ({2:P1} of entry {3:F2}) -- REJECTED: {4}",
                        stopDist, maxStopDist, MAX_STOP_PCT, _sigEntry, _sigId));
                    WriteFilled("ERROR", string.Format(CultureInfo.InvariantCulture,
                        "Stop distance {0:F1} pts exceeds {1:F1}pt max ({2:P1} of entry)", stopDist, maxStopDist, MAX_STOP_PCT));
                    return;
                }

                _remainingContracts = _sigContracts;

                OrderAction entryAction = _sigDirection == "LONG"
                    ? OrderAction.Buy
                    : OrderAction.SellShort;

                lock (_orderLock)
                {
                    _entryOrder = SubmitOrderUnmanaged(
                        0, entryAction, OrderType.Market,
                        _sigContracts, 0, 0, "", "NKEntry");
                    _entrySubmittedTime = DateTime.Now;  // v12 item C: arm watchdog
                }

                _executedSignals.Add(_sigId);
                _flatCloseSent = false;

                Print(string.Format(
                    "NinjaKingStrategy: market entry submitted -- {0} {1} x{2}",
                    _sigDirection, _sigId, _sigContracts));
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: ExecuteSignal error -- " + ex.Message);
                WriteFilled("ERROR", ex.Message);
                lock (_orderLock) { _entryOrder = null; }
            }
        }

        // ------------------------------------------------------------------
        // PLACE BRACKET ORDERS -- called from OnOrderUpdate (already under
        // _orderLock) after entry fills.
        // ------------------------------------------------------------------
        private void PlaceBracketOrders()
        {
            try
            {
                bool isLong = _sigDirection == "LONG";
                OrderAction exit = isLong ? OrderAction.Sell : OrderAction.BuyToCover;

                _stopOrder = SubmitOrderUnmanaged(
                    0, exit, OrderType.StopMarket,
                    _sigContracts, 0, _sigStop, "", "NKStop");

                _tp1Order = SubmitOrderUnmanaged(
                    0, exit, OrderType.Limit,
                    _sigContracts, _sigTp1, 0, "", "NKTP1");
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: PlaceBracketOrders error -- " + ex.Message);
            }
        }

        // ------------------------------------------------------------------
        // MANAGE POSITION -- flat close at 4:30 PM ET. Called from OnBarUpdate.
        // ------------------------------------------------------------------
        private void ManagePosition()
        {
            bool pastFlatClose = Time[0].Hour > FLAT_CLOSE_HOUR ||
                (Time[0].Hour == FLAT_CLOSE_HOUR && Time[0].Minute >= FLAT_CLOSE_MINUTE);
            if (!_flatCloseSent && !_flattening && pastFlatClose)
            {
                Print("NinjaKingStrategy: 4:30 PM ET -- forcing flat");
                BeginManagedFlatten("4:30 PM ET flat close");
            }
        }

        // ------------------------------------------------------------------
        // v13 FIX 1: BEGIN MANAGED FLATTEN -- close a KNOWN managed position.
        // Cancels the working brackets (now effective in ANY non-terminal state)
        // and submits a market flatten, then enters the _flattening state. It does
        // NOT null the order handles or clear _inPosition here: CancelOrder is
        // async, so we keep the references alive for OnOrderUpdate to match and let
        // CheckFlattenConfirm perform the reset ONLY once NT8 Position reads Flat.
        // ------------------------------------------------------------------
        private void BeginManagedFlatten(string reason)
        {
            lock (_orderLock)
            {
                if (_flattening) return;   // already flattening -- confirm loop drives it
                CancelOrderSafe(_stopOrder);
                CancelOrderSafe(_tp1Order);

                bool isLong = _sigDirection == "LONG";
                OrderAction exit = isLong ? OrderAction.Sell : OrderAction.BuyToCover;
                int qty = _remainingContracts > 0 ? _remainingContracts : Position.Quantity;
                if (qty > 0)
                {
                    _flatCloseOrder = SubmitOrderUnmanaged(
                        0, exit, OrderType.Market,
                        qty, 0, 0, "", "NKFlatClose");
                }

                _flatCloseSent    = true;
                _flattening       = true;
                _flattenStartTime = DateTime.Now;
                Print("NinjaKingStrategy: managed flatten initiated -- " + reason
                      + " (awaiting confirmed-flat before reset)");
            }
        }

        // ------------------------------------------------------------------
        // v13 FIX 1: CONFIRM MANAGED FLATTEN -- called every cycle while
        // _flattening. Drives the position to a confirmed-flat state instead of
        // assuming the cancel/flatten succeeded. Each cycle:
        //   1. Re-cancel any bracket still in a non-terminal state (defensive).
        //   2. If NT8 Position is Flat -> reset internal state, done.
        //   3. If not flat past FLATTEN_CONFIRM_TIMEOUT -> submit a fresh market
        //      flatten for whatever NT8 currently shows (handles a bracket that
        //      won the cancel race and flipped the position).
        // Anything that still slips through is caught by ReconcilePosition once
        // this reset makes the strategy's recognized state FLAT.
        // ------------------------------------------------------------------
        private void CheckFlattenConfirm()
        {
            lock (_orderLock)
            {
                if (!_flattening) return;

                CancelOrderSafe(_stopOrder);
                CancelOrderSafe(_tp1Order);

                if (Position.MarketPosition == MarketPosition.Flat)
                {
                    Print("NinjaKingStrategy: flatten confirmed FLAT -- resetting position state");
                    ResetPositionState();
                    return;
                }

                if ((DateTime.Now - _flattenStartTime).TotalSeconds > FLATTEN_CONFIRM_TIMEOUT)
                {
                    int qty = Position.Quantity;
                    OrderAction exit = Position.MarketPosition == MarketPosition.Long
                        ? OrderAction.Sell : OrderAction.BuyToCover;
                    Print(string.Format(
                        "NinjaKingStrategy: flatten NOT confirmed in {0:F0}s -- re-flattening residual {1} {2}",
                        FLATTEN_CONFIRM_TIMEOUT, Position.MarketPosition, qty));
                    if (qty > 0)
                        _flatCloseOrder = SubmitOrderUnmanaged(
                            0, exit, OrderType.Market, qty, 0, 0, "", "NKFlatClose");
                    _flattenStartTime = DateTime.Now;   // restart the confirm clock
                }
            }
        }

        // ------------------------------------------------------------------
        // v13 FIX 2: POSITION RECONCILIATION -- the orphaned-position safety net.
        // Runs UNCONDITIONALLY from OnBarUpdate every cycle (throttled), regardless
        // of internal state. NT8's real Position is ground truth; the bot must never
        // sit on a position it does not recognize. On a confirmed, guarded mismatch
        // it AUTO-FLATTENS. This is precisely what the old code lacked: management
        // only ran inside if(_inPosition), so the 10-lot orphan was never examined.
        // ------------------------------------------------------------------
        private void ReconcilePosition()
        {
            try
            {
                if ((DateTime.Now - _lastReconcileTime).TotalSeconds < RECONCILE_INTERVAL_SECS) return;
                _lastReconcileTime = DateTime.Now;

                // Startup grace: let position + internal state settle before arming.
                if (_realtimeStartTime == DateTime.MinValue) return;
                if ((DateTime.Now - _realtimeStartTime).TotalSeconds < STARTUP_GRACE_SECS) return;

                // Re-arm a ghost flatten that never confirmed (allow a retry).
                if (_ghostFlattenInFlight
                    && (DateTime.Now - _ghostFlattenTime).TotalSeconds > FLATTEN_CONFIRM_TIMEOUT)
                {
                    Print("NinjaKingStrategy: ghost flatten not confirmed in time -- re-arming reconciliation");
                    _ghostFlattenInFlight = false;
                    _ghostFlattenOrder    = null;
                }

                MarketPosition mp = Position.MarketPosition;
                int  nt8Qty  = Position.Quantity;
                bool nt8Flat = mp == MarketPosition.Flat;

                // The strategy "recognizes" a position only when it is actively
                // managing/closing one or has an entry in flight. Otherwise it
                // believes FLAT.
                bool recognizedFlat = !_inPosition && !_flattening && _entryOrder == null;

                // GHOST = strategy believes FLAT but NT8 is NOT flat (tonight exactly:
                // recognized flat, NT8 long 10). The inverse is handled elsewhere and
                // never trades here.
                bool ghost = recognizedFlat && !nt8Flat;

                if (!ghost)
                {
                    _ghostConsecutiveCount = 0;
                    _ghostFirstSeenTime    = DateTime.MinValue;
                    return;
                }

                // ---- GUARD C: only one ghost flatten in flight at a time ----
                if (_ghostFlattenInFlight) return;

                // ---- GUARD B: never flatten a legit just-entered / just-filled trade ----
                // The only window where NT8 shows a position but the strategy expects
                // flat during a REAL entry is the moment between the NT8 fill and
                // OnOrderUpdate setting _inPosition -- and there _entryOrder != null
                // (covered by recognizedFlat above). These grace checks add margin for
                // the "state registers a fraction of a second later" case.
                if (_entrySubmittedTime != DateTime.MinValue
                    && (DateTime.Now - _entrySubmittedTime).TotalSeconds < RECENT_ENTRY_GRACE_SECS)
                {
                    _ghostConsecutiveCount = 0; _ghostFirstSeenTime = DateTime.MinValue; return;
                }
                if (_lastFillTime != DateTime.MinValue
                    && (DateTime.Now - _lastFillTime).TotalSeconds < RECENT_ENTRY_GRACE_SECS)
                {
                    _ghostConsecutiveCount = 0; _ghostFirstSeenTime = DateTime.MinValue; return;
                }

                // ---- GUARD A: require the mismatch to PERSIST (debounce blips) ----
                if (_ghostConsecutiveCount == 0) _ghostFirstSeenTime = DateTime.Now;
                _ghostConsecutiveCount++;

                double persistedSecs = (DateTime.Now - _ghostFirstSeenTime).TotalSeconds;
                if (_ghostConsecutiveCount < GHOST_CONFIRM_CHECKS || persistedSecs < GHOST_CONFIRM_SECS)
                {
                    Print(string.Format(CultureInfo.InvariantCulture,
                        "NinjaKingStrategy: ghost candidate {0} x{1} -- confirming ({2}/{3} checks, {4:F1}/{5:F1}s)",
                        mp, nt8Qty, _ghostConsecutiveCount, GHOST_CONFIRM_CHECKS, persistedSecs, GHOST_CONFIRM_SECS));
                    return;
                }

                // ---- CONFIRMED GHOST -> auto-flatten ----
                // If no signal has executed this session, the position predates this
                // process (e.g. restart) -> GHOST_ON_STARTUP; otherwise it is an orphan
                // from our own churn (tonight's case).
                string label = _executedSignals.Count == 0 ? "GHOST_ON_STARTUP" : "GHOST_POSITION";
                GhostFlatten(label, mp, nt8Qty);
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: ReconcilePosition error -- " + ex.Message);
                AppendNt8Error("ReconcilePosition[" + _instrumentName + "]", ex.Message);
            }
        }

        // v13 FIX 2: submit the market flatten for a confirmed ghost position and
        // raise a loud, distinct alert. The fill is captured by OnExecutionUpdate
        // (Fix 3) so its P&L is never lost.
        private void GhostFlatten(string label, MarketPosition mp, int qty)
        {
            lock (_orderLock)
            {
                if (_ghostFlattenInFlight) return;
                if (qty <= 0 || mp == MarketPosition.Flat) return;

                OrderAction act = mp == MarketPosition.Long ? OrderAction.Sell : OrderAction.BuyToCover;
                double px = Close[0];

                _ghostFlattenInFlight = true;
                _ghostFlattenTime     = DateTime.Now;
                _ghostFlattenOrder    = SubmitOrderUnmanaged(
                    0, act, OrderType.Market, qty, 0, 0, "", "NKGhostFlatten");

                WriteGhostAlert(label, mp, qty, px);
            }
        }

        // v13 FIX 2: loud + distinct ghost alert. Console banner + dedicated
        // shared/alerts/ghost_YYYYMMDD.log (read by the digest) + nt8_errors channel.
        private void WriteGhostAlert(string label, MarketPosition mp, int qty, double price)
        {
            string msg = string.Format(CultureInfo.InvariantCulture,
                "{0} | {1} | inst={2} | NT8={3} x{4} @ {5:F2} | strategy believed FLAT "
                + "(inPos={6}, flattening={7}, entryInFlight={8}) | flatten submitted",
                DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"),
                label, _instrumentName, mp, qty, price,
                _inPosition, _flattening, _entryOrder != null);

            Print("NinjaKingStrategy: *********************************************************");
            Print("NinjaKingStrategy: *** " + label + " *** " + msg);
            Print("NinjaKingStrategy: *********************************************************");

            try
            {
                if (!string.IsNullOrEmpty(_alertsDir))
                {
                    string p = Path.Combine(_alertsDir, "ghost_" + DateTime.Now.ToString("yyyyMMdd") + ".log");
                    File.AppendAllText(p, msg + "\n");
                }
            }
            catch (Exception ex) { Print("NinjaKingStrategy: WriteGhostAlert file error -- " + ex.Message); }

            AppendNt8Error("GHOST_POSITION_FLATTENED[" + _instrumentName + "]", msg);
        }

        // ------------------------------------------------------------------
        // v13 FIX 3: EXECUTION UPDATE -- authoritative, UNCONDITIONAL fill logger.
        // Fires for EVERY fill on this instrument -- strategy, ghost-flatten, and
        // MANUAL. Tonight the orphan buys and the manual close were both invisible
        // because OnOrderUpdate logged only recognized orders and bailed on
        // !_inPosition. This never gates on internal state, so the complete ledger
        // is always true. Python reconstructs real P&L from it.
        // ------------------------------------------------------------------
        protected override void OnExecutionUpdate(
            Execution execution, string executionId, double price, int quantity,
            MarketPosition marketPosition, string orderId, DateTime time)
        {
            try
            {
                _lastFillTime = DateTime.Now;   // Guard B input (recent-fill grace)
                if (execution == null || execution.Order == null) return;
                string name   = execution.Order.Name ?? "UNKNOWN";
                string action = execution.Order.OrderAction.ToString();  // Buy/Sell/SellShort/BuyToCover
                WriteExecutionLedger(executionId, name, action, price, quantity, marketPosition);
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: OnExecutionUpdate error -- " + ex.Message);
                AppendNt8Error("OnExecutionUpdate[" + _instrumentName + "]", ex.Message);
            }
        }

        // v13 FIX 3: append one line per fill to shared/fills/executions_YYYYMMDD.log.
        // Format: executionId|time|instrument|orderName|action|price|qty|marketPosition
        // executionId is first so Python can dedupe with INSERT-OR-IGNORE semantics.
        private void WriteExecutionLedger(string execId, string orderName, string action,
                                          double price, int qty, MarketPosition mp)
        {
            try
            {
                string date = DateTime.Now.ToString("yyyyMMdd");
                string path = Path.Combine(_executionsDir, "executions_" + date + ".log");
                string line = string.Format(CultureInfo.InvariantCulture,
                    "{0}|{1}|{2}|{3}|{4}|{5:F2}|{6}|{7}\n",
                    execId ?? "",
                    DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"),
                    _instrumentName, orderName, action, price, qty, mp);
                File.AppendAllText(path, line);
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: WriteExecutionLedger error -- " + ex.Message);
            }
        }

        // ------------------------------------------------------------------
        // RESET AFTER POSITION CLOSED
        // ------------------------------------------------------------------
        private void ResetPositionState()
        {
            _inPosition         = false;
            _entryOrder         = null;
            _stopOrder          = null;
            _tp1Order           = null;
            _flatCloseOrder     = null;
            _remainingContracts = 0;
            _entrySubmittedTime = DateTime.MinValue;   // v12: watchdog clock clears with position
            _lastExitTime       = DateTime.Now;        // 60s exit cooldown
            // v13 FIX 1: clear the flatten-in-progress state now that we are confirmed flat.
            _flattening         = false;
            _flattenStartTime   = DateTime.MinValue;
            Print("NinjaKingStrategy: position closed");
            WriteStateFile();
        }

        // ------------------------------------------------------------------
        // CANCEL HELPER
        // ------------------------------------------------------------------
        // v13 FIX 1: cancel an order in ANY non-terminal state, not just Working.
        // The orphaned-position bug was here: a just-submitted bracket sits in
        // PendingSubmit/Accepted for a fraction of a second, and the old guard
        // (== Working) silently skipped the cancel, leaving the order to go live
        // and fill as an unintended entry. A pending order about to become live is
        // MORE urgent to cancel, not less. NT8 queues the cancel and applies it as
        // soon as the order is acknowledged. Terminal states (Filled/Cancelled/
        // Rejected) are the only ones we skip -- cancelling them is a no-op or throws.
        private void CancelOrderSafe(Order o)
        {
            try
            {
                if (o == null) return;
                OrderState s = o.OrderState;
                if (s != OrderState.Filled && s != OrderState.Cancelled && s != OrderState.Rejected)
                    CancelOrder(o);
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: CancelOrderSafe error -- " + ex.Message);
            }
        }

        // ------------------------------------------------------------------
        // FILE HELPERS
        // ------------------------------------------------------------------
        private void OnHeartbeatTimerElapsed(object sender, System.Timers.ElapsedEventArgs e)
        {
            WriteHeartbeat();
        }

        private void WriteFilled(string status, string detail)
        {
            try
            {
                string content = string.Format("{0}\n{1}\n{2}\n{3}",
                    status,
                    _sigId ?? "",
                    detail,
                    DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"));
                File.WriteAllText(_filledPath, content);
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: WriteFilled error -- " + ex.Message);
            }
        }

        // ------------------------------------------------------------------
        // EXIT FILL LOG -- read by Python FillTracker for slippage tracking.
        // Format: signal_id|order_type|actual_fill|contracts|fill_time
        // ------------------------------------------------------------------
        private void WriteExitFill(string orderType, double fillPrice, int qty)
        {
            try
            {
                string date    = DateTime.Now.ToString("yyyyMMdd");
                string logPath = Path.Combine(_fillsDir, "fills_" + date + ".log");
                string line    = string.Format(CultureInfo.InvariantCulture,
                    "{0}|{1}|{2:F2}|{3}|{4}\n",
                    _sigId ?? "UNKNOWN",
                    orderType,
                    fillPrice,
                    qty,
                    DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"));
                File.AppendAllText(logPath, line);
                Print(string.Format(
                    "NinjaKingStrategy: exit fill logged {0} {1} at {2:F2} x{3}",
                    _sigId, orderType, fillPrice, qty));
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: WriteExitFill error -- " + ex.Message);
            }
        }

        private void WriteHeartbeat()
        {
            try
            {
                string content = string.Format("{0}|ENABLED|{1}",
                    DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"),
                    _instrumentName ?? "MNQ");
                File.WriteAllText(_heartbeatPath, content);
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: WriteHeartbeat error [" + (_heartbeatPath ?? "path unknown") + "] -- " + ex.Message);
                AppendNt8Error("WriteHeartbeat[" + _instrumentName + "]", ex.Message);
            }
        }

        private void WriteOnBarHeartbeat()
        {
            if (string.IsNullOrEmpty(_onBarHbPath)) return;
            try
            {
                string content = string.Format(CultureInfo.InvariantCulture,
                    "{0}|{1}|ticks={2}",
                    DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"),
                    _instrumentName ?? "?",
                    _onBarTickCount);
                File.WriteAllText(_onBarHbPath, content);
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: WriteOnBarHeartbeat error -- " + ex.Message);
                AppendNt8Error("WriteOnBarHeartbeat[" + _instrumentName + "]", ex.Message);
            }
        }

        // ------------------------------------------------------------------
        // NT8 ERROR LOG
        // ------------------------------------------------------------------
        private void AppendNt8Error(string context, string message)
        {
            if (string.IsNullOrEmpty(_nt8ErrorLogPath)) return;
            try
            {
                string line = string.Format("[{0}] {1}: {2}\n",
                    DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"),
                    context,
                    message.Replace('\n', ' ').Replace('\r', ' '));
                File.AppendAllText(_nt8ErrorLogPath, line);
            }
            catch { }
        }

        // ------------------------------------------------------------------
        // FORCE-FLAT VIA FILE SIGNAL
        //
        // v13 FIX 4: this is the exact mechanism that precipitated the orphaned
        // position. Two defects are fixed here:
        //   1. STALENESS: the file embeds the ET timestamp it was written at, but
        //      the old code never checked it -- a request written days earlier was
        //      obeyed as if live. Now a request older than FLATTEN_REQUEST_MAX_AGE_SECS
        //      is ignored (and deleted).
        //   2. LANDMINE / no cleanup while flat: the old code only ran inside
        //      if(_inPosition), so a request written while the strategy was flat was
        //      never consumed or deleted. It lingered and flattened the NEXT entry ~1s
        //      after it filled. This method is now called UNCONDITIONALLY every cycle
        //      and always deletes the file, whether or not there is a position, so it
        //      can never accumulate as a landmine.
        // ------------------------------------------------------------------
        private void CheckFlattenRequest()
        {
            try
            {
                string flatPath = Path.Combine(ShareDir, "signals", "flatten_requested.txt");
                if (!File.Exists(flatPath)) return;

                // Freshness gate. The file's single line is the ET write timestamp
                // ("yyyy-MM-dd HH:mm:ss"). If it is stale (or unparseable), treat it
                // as a landmine: delete and ignore -- never act on it.
                double ageSecs = double.MaxValue;
                try
                {
                    string body = File.ReadAllText(flatPath).Trim();
                    DateTime writtenAt;
                    if (DateTime.TryParseExact(body, "yyyy-MM-dd HH:mm:ss",
                            CultureInfo.InvariantCulture, System.Globalization.DateTimeStyles.None,
                            out writtenAt))
                    {
                        ageSecs = (DateTime.Now - writtenAt).TotalSeconds;
                    }
                }
                catch { /* unparseable -> treated as stale below */ }

                if (ageSecs > FLATTEN_REQUEST_MAX_AGE_SECS)
                {
                    Print(string.Format(
                        "NinjaKingStrategy: IGNORING stale flatten_requested.txt (age {0:F0}s > {1:F0}s max) -- deleting landmine",
                        ageSecs, FLATTEN_REQUEST_MAX_AGE_SECS));
                    try { File.Delete(flatPath); } catch { }
                    return;
                }

                // Fresh request. Consume the file unconditionally (delete first so it
                // can never be re-processed), then act only if there is something to flatten.
                try { File.Delete(flatPath); } catch { }

                if (_flatCloseSent || _flattening)
                {
                    Print("NinjaKingStrategy: fresh flatten request but already flattening -- consumed, no-op");
                    return;
                }

                if (!_inPosition && Position.MarketPosition == MarketPosition.Flat)
                {
                    // Nothing to flatten; reconciliation handles any true ghost.
                    Print("NinjaKingStrategy: fresh flatten request but strategy is flat -- consumed, no-op");
                    return;
                }

                Print("NinjaKingStrategy: fresh flatten_requested.txt -- force-flat requested by Python");
                BeginManagedFlatten("Python flatten_requested.txt");
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: CheckFlattenRequest error -- " + ex.Message);
            }
        }

        private void WriteStateFile()
        {
            try
            {
                string direction = Position.MarketPosition == MarketPosition.Long  ? "LONG"  :
                                   Position.MarketPosition == MarketPosition.Short ? "SHORT" : "FLAT";

                double unPnl = Position.MarketPosition != MarketPosition.Flat
                    ? Position.GetUnrealizedProfitLoss(PerformanceUnit.Currency, Close[0])
                    : 0.0;

                string content = string.Format(CultureInfo.InvariantCulture,
                    "direction={0}\ncontracts={1}\nentry={2:F2}\nstop={3:F2}\n" +
                    "tp1={4:F2}\ntp2=0.00\ntp3=0.00\n" +
                    "breakeven=false\ntp1_hit=false\ntp2_hit=false\n" +
                    "unrealized_pnl={5:F2}\ncurrent_price={6:F2}\nupdated_at={7}",
                    direction,
                    Position.Quantity,
                    _inPosition ? _actualFillPrice : 0.0,
                    _inPosition ? _sigStop : 0.0,
                    _inPosition ? _sigTp1 : 0.0,
                    unPnl,
                    Close[0],
                    DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"));

                string tmp = _statePath + ".tmp";
                File.WriteAllText(tmp, content);
                if (File.Exists(_statePath)) File.Delete(_statePath);
                File.Move(tmp, _statePath);
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: WriteStateFile error -- " + ex.Message);
                AppendNt8Error("WriteStateFile[" + _instrumentName + "]", ex.Message);
            }
        }

        // ------------------------------------------------------------------
        // PROPERTIES
        // ------------------------------------------------------------------
        [NinjaScriptProperty]
        [Display(Name = "Share Dir",
                 Description = "Full path to NinjaKing shared folder",
                 Order = 1, GroupName = "NinjaKing")]
        public string ShareDir { get; set; }
    }
}
