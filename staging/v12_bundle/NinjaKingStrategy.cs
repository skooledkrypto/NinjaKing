// NinjaKingStrategy.cs  v12 -- timer-thread PARSE + bar-thread submit + entry watchdog + per-instrument pending
// NinjaTrader 8 Strategy -- NinjaKing order execution bridge.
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
        private const double MAX_STOP_POINTS       = 40.0;    // hard reject extreme outliers -- Python dynamic cap is primary gate
        private const double EXIT_COOLDOWN_SECS    = 60.0;    // re-entry blocked 60s after any position close
        private const double ENTRY_WATCHDOG_SECS   = 30.0;    // v12 item C: cancel Working entry stuck >30s with no fill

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
                Description = "NinjaKing v12 -- timer-thread poll + entry watchdog + per-instrument pending";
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

                Print("NinjaKingStrategy v12: initialized (unmanaged) -- ShareDir=" + ShareDir
                      + " -- pending=" + _pendingPath);
            }
            else if (State == State.Realtime)
            {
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

                Print("NinjaKingStrategy v12: heartbeat timer (30s) + poll timer ("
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
                Print("NinjaKingStrategy v12: terminated");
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
                if (_hasPendingSignal && _entryOrder == null && !_inPosition)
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

            if (_inPosition)
            {
                ManagePosition();
                CheckFlattenRequest();
            }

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

                if (!_inPosition) return;

                // TP1 filled -- position closed in full, cancel stop
                if (_tp1Order != null && order == _tp1Order && orderState == OrderState.Filled)
                {
                    Print(string.Format(
                        "NinjaKingStrategy: TP1 +1.5R filled x{0} at {1:F2}", filled, averageFillPrice));
                    WriteExitFill("TP1", averageFillPrice, filled);
                    CancelOrderSafe(_stopOrder);
                    ResetPositionState();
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

                // Stop filled -- cancel TP1
                if (_stopOrder != null && order == _stopOrder && orderState == OrderState.Filled)
                {
                    Print(string.Format("NinjaKingStrategy: stop filled x{0} at {1:F2}", filled, averageFillPrice));
                    WriteExitFill("STOP", averageFillPrice, filled);
                    CancelOrderSafe(_tp1Order);
                    ResetPositionState();
                    return;
                }

                // Flat close filled -- record actual fill price, then reset state
                if (_flatCloseOrder != null && order == _flatCloseOrder && orderState == OrderState.Filled)
                {
                    Print(string.Format("NinjaKingStrategy: flat close filled x{0} at {1:F2}", filled, averageFillPrice));
                    WriteExitFill("FLATTEN", averageFillPrice, filled);
                    _flatCloseOrder = null;
                    ResetPositionState();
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
                    if (_hasPendingSignal || _entryOrder != null || _inPosition)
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

                // Hard stop distance check
                if (stopDist > MAX_STOP_POINTS)
                {
                    Print(string.Format(
                        "NinjaKingStrategy: Stop distance {0:F1} pts exceeds {1}pt max -- REJECTED: {2}",
                        stopDist, MAX_STOP_POINTS, _sigId));
                    WriteFilled("ERROR", string.Format(
                        "Stop distance {0:F1} pts exceeds {1}pt max", stopDist, MAX_STOP_POINTS));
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
            if (!_flatCloseSent && pastFlatClose)
            {
                Print("NinjaKingStrategy: 4:30 PM ET -- forcing flat");
                lock (_orderLock)
                {
                    CancelOrderSafe(_stopOrder);
                    CancelOrderSafe(_tp1Order);

                    bool isLong = _sigDirection == "LONG";
                    OrderAction exit = isLong ? OrderAction.Sell : OrderAction.BuyToCover;
                    _flatCloseOrder = SubmitOrderUnmanaged(
                        0, exit, OrderType.Market,
                        _remainingContracts, 0, 0, "", "NKFlatClose");

                    _flatCloseSent = true;
                    ResetPositionState();
                }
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
            Print("NinjaKingStrategy: position closed");
            WriteStateFile();
        }

        // ------------------------------------------------------------------
        // CANCEL HELPER
        // ------------------------------------------------------------------
        private void CancelOrderSafe(Order o)
        {
            try
            {
                if (o != null && o.OrderState == OrderState.Working)
                    CancelOrder(o);
            }
            catch { }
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
        // ------------------------------------------------------------------
        private void CheckFlattenRequest()
        {
            try
            {
                string flatPath = Path.Combine(ShareDir, "signals", "flatten_requested.txt");
                if (!File.Exists(flatPath) || _flatCloseSent) return;

                Print("NinjaKingStrategy: flatten_requested.txt detected -- force-flat requested by Python");
                lock (_orderLock)
                {
                    CancelOrderSafe(_stopOrder);
                    CancelOrderSafe(_tp1Order);

                    bool isLong2 = _sigDirection == "LONG";
                    OrderAction exitAct = isLong2 ? OrderAction.Sell : OrderAction.BuyToCover;
                    _flatCloseOrder = SubmitOrderUnmanaged(
                        0, exitAct, OrderType.Market,
                        _remainingContracts, 0, 0, "", "NKFlatClose");

                    _flatCloseSent = true;
                }
                try { File.Delete(flatPath); } catch { }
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
