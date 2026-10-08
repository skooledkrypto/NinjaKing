// NinjaKingStrategy.cs  v11 -- per-instrument pending files (eliminates MNQ/MES race)
// NinjaTrader 8 Strategy -- NinjaKing order execution bridge.
// Polls shared\signals\pending_<INST>.txt for trade signals from Python.
// (e.g. pending_MNQ.txt on the MNQ chart, pending_MES.txt on the MES chart)
// Per-instrument files eliminate the MNQ/MES race that thrashed v10's shared
// pending.txt -- see staging/v11_per_instrument_pending/DEPLOY_NOTES.md.
// Executes orders natively via NT8 (Rithmic/MFFU connected).
//
// Architecture: UNMANAGED (IsUnmanaged = true)
//   Entry  : SubmitOrderUnmanaged -- market order
//   After fill (OnOrderUpdate):
//     Stop  : SubmitOrderUnmanaged -- stop-market at _sigStop (full position)
//     TP1   : SubmitOrderUnmanaged -- limit, full position at tp1 price
//   TP1 fill closes position entirely -- stop cancelled immediately.
//   Flat close 4PM ET: all bracket orders cancelled, market exit submitted.
//
// Setup in NT8:
//   1. Copy to Documents\NinjaTrader 8\bin\Custom\Strategies\
//   2. Compile (Tools > Edit NinjaScript > Compile)
//   3. Add strategy to the same MNQ M5 chart as NinjaKingBridge indicator
//   4. Set ShareDir to C:\Users\conno\NinjaKing\shared
//   5. Set account to MFFU eval account, enable real-time trading
//
// Signal file format (shared\signals\pending.txt):
//   Line 0: signal_id  (e.g. NK_ABCD12345678)
//   Line 1: LONG or SHORT
//   Line 2: contracts (integer)
//   Line 3: entry price (decimal)
//   Line 4: stop loss price (decimal)
//   Line 5: tp1 price (decimal)
//   Line 6: tp2 price (decimal) -- written by Python but not used by NT8
//   Line 7: tp3 price (decimal) -- written by Python but not used by NT8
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
        private const double POLL_INTERVAL_SECS  = 1.0;
        private const double STATE_INTERVAL_SECS = 5.0;
        private const int    FLAT_CLOSE_HOUR     = 16;   // 4:30 PM ET (TradeDay liquidates 4:50 PM ET)
        private const int    FLAT_CLOSE_MINUTE   = 30;
        private const double MAX_STOP_POINTS     = 40.0; // hard reject extreme outliers -- Python dynamic cap max(20,ATR*0.6) is primary gate
        private const double EXIT_COOLDOWN_SECS  = 60.0; // re-entry blocked 60s after any position close

        // Item 2 (staleness guard): a signal we pick up after a slow ack
        // is rejected if it is too old OR if price has drifted beyond the
        // entry zone. A late stale fill is worse than a missed trade.
        // Must mirror the values in Python config.NT8_SIGNAL_MAX_AGE_SECS
        // and NT8_PROXIMITY_FLOOR_PTS.
        private const double MAX_SIGNAL_AGE_SECS = 45.0;
        private const double PROXIMITY_FLOOR_PTS = 20.0;

        // Item 5: OnBarUpdate liveness heartbeat. Written from INSIDE
        // OnBarUpdate -- proves the tick callback is actually firing, vs
        // the timer-thread heartbeat which keeps writing even when the
        // tick handler is orphaned (e.g. after a compile-induced reload).
        private const double ONBAR_HB_INTERVAL_SECS = 5.0;

        // ------------------------------------------------------------------
        // FILE PATHS
        // ------------------------------------------------------------------
        private string _pendingPath;
        private string _filledPath;
        private string _statePath;
        private string _heartbeatPath;
        private string _onBarHbPath;    // Item 5: shared/signals/onbar_heartbeat_<INST>.txt
        private string _fillsDir;       // shared/fills/ -- exit fill log for Python FillTracker
        private string _nt8ErrorLogPath; // shared/logs/nt8_errors.log -- surfaced in morning digest

        // ------------------------------------------------------------------
        // TIMING
        // ------------------------------------------------------------------
        private DateTime _lastPollTime      = DateTime.MinValue;
        private DateTime _lastStateTime     = DateTime.MinValue;
        private DateTime _lastHeartbeatTime = DateTime.MinValue;
        private DateTime _lastExitTime      = DateTime.MinValue;
        private DateTime _lastOnBarHbTime   = DateTime.MinValue;   // Item 5
        private long     _onBarTickCount    = 0;                    // Item 5: cumulative OnBarUpdate calls
        private const double HEARTBEAT_INTERVAL_SECS = 30.0;

        // ------------------------------------------------------------------
        // TIMER (heartbeat fires independently of bar updates)
        // ------------------------------------------------------------------
        private System.Timers.Timer _heartbeatTimer;
        private string              _instrumentName;

        // ------------------------------------------------------------------
        // PENDING SIGNAL (parsed from file, executed next OnBarUpdate)
        // ------------------------------------------------------------------
        private bool   _hasPendingSignal;
        private string _sigId;
        private string _sigDirection;
        private int    _sigContracts;
        private double _sigEntry;
        private double _sigStop;
        private double _sigTp1;
        private long   _sigCreatedAtEpoch;   // Item 2: unix seconds (UTC) -- staleness timer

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
                Description = "NinjaKing v11 -- per-instrument pending files (eliminates MNQ/MES race)";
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

                // v11: per-instrument pending file -- eliminates MNQ/MES race on shared pending.txt.
                // _instrumentName must be set BEFORE _pendingPath since the path now uses it.
                _instrumentName  = Instrument.MasterInstrument.Name;
                _pendingPath    = Path.Combine(signalsDir, "pending_" + _instrumentName + ".txt");
                _filledPath     = Path.Combine(signalsDir, "filled.txt");
                _heartbeatPath   = Path.Combine(signalsDir, "strategy_heartbeat_" + _instrumentName + ".txt");
                _onBarHbPath     = Path.Combine(signalsDir, "onbar_heartbeat_" + _instrumentName + ".txt");
                // Per-instrument state file eliminates .tmp collision between MNQ and MES instances
                _statePath       = Path.Combine(ShareDir, "account", "state_" + _instrumentName + ".txt");
                _fillsDir        = Path.Combine(ShareDir, "fills");
                string logsDir   = Path.Combine(ShareDir, "logs");
                try { Directory.CreateDirectory(logsDir); } catch { }
                _nt8ErrorLogPath = Path.Combine(logsDir, "nt8_errors.log");
                try { Directory.CreateDirectory(_fillsDir); } catch { }

                Print("NinjaKingStrategy v11: initialized (unmanaged) -- ShareDir=" + ShareDir);
            }
            else if (State == State.Realtime)
            {
                _heartbeatTimer           = new System.Timers.Timer(30000);
                _heartbeatTimer.Elapsed  += OnHeartbeatTimerElapsed;
                _heartbeatTimer.AutoReset = true;
                _heartbeatTimer.Start();
                Print("NinjaKingStrategy v11: heartbeat timer started (30s interval)");
            }
            else if (State == State.Terminated)
            {
                if (_heartbeatTimer != null)
                {
                    _heartbeatTimer.Stop();
                    _heartbeatTimer.Dispose();
                    _heartbeatTimer = null;
                }
                Print("NinjaKingStrategy v11: terminated");
            }
        }

        // ------------------------------------------------------------------
        // BAR UPDATE -- called on every tick
        // ------------------------------------------------------------------
        protected override void OnBarUpdate()
        {
            if (BarsInProgress != 0) return;
            if (CurrentBar < BarsRequiredToTrade) return;

            // Item 5: OnBarUpdate liveness heartbeat. Written BEFORE any other
            // work so a stuck poll / state / order branch can't suppress it.
            // Keep this block minimal -- no Position / Close access -- so it
            // can't throw and detach the handler.
            _onBarTickCount++;
            if ((DateTime.Now - _lastOnBarHbTime).TotalSeconds >= ONBAR_HB_INTERVAL_SECS)
            {
                _lastOnBarHbTime = DateTime.Now;
                WriteOnBarHeartbeat();
            }

            // Poll only when fully flat (no pending entry, no open position)
            if (_entryOrder == null && !_inPosition
                && (DateTime.Now - _lastPollTime).TotalSeconds >= POLL_INTERVAL_SECS)
            {
                _lastPollTime = DateTime.Now;
                PollPendingSignal();
            }

            if (_hasPendingSignal)
            {
                _hasPendingSignal = false;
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
        // ORDER UPDATE -- entry fill triggers bracket placement
        // ------------------------------------------------------------------
        protected override void OnOrderUpdate(
            Order order, double limitPrice, double stopPrice,
            int quantity, int filled, double averageFillPrice,
            OrderState orderState, DateTime time, ErrorCode error, string comment)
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

            // Entry rejected or cancelled -- clear _entryOrder so next signal can be polled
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

        // ------------------------------------------------------------------
        // POLL PENDING SIGNAL
        // ------------------------------------------------------------------
        private void PollPendingSignal()
        {
            if (!File.Exists(_pendingPath)) return;

            // Fix 3: 60-second cooldown after any position close -- blocks re-entry chasing
            if ((DateTime.Now - _lastExitTime).TotalSeconds < EXIT_COOLDOWN_SECS) return;

            // Fix 2 (TOCTOU): atomic claim via rename -- only one NT8 instance wins
            string lockPath = _pendingPath + ".lock";
            try { File.Move(_pendingPath, lockPath); }
            catch { return; } // another instance claimed it first, or file vanished between check and rename

            try
            {
                string[] lines = File.ReadAllLines(lockPath);

                // pending.txt format:
                //   Line 0: signal_id
                //   Line 1: direction (LONG/SHORT)
                //   Line 2: contracts
                //   Line 3: entry_price
                //   Line 4: stop_loss
                //   Line 5: tp1
                //   Line 6: tp2
                //   Line 7: tp3
                //   Line 8: instrument (MNQ/MES)
                //   Line 9: created_at unix epoch seconds (UTC)  -- Item 2 staleness guard
                if (lines.Length < 10)
                {
                    Print(string.Format(
                        "NinjaKingStrategy: pending.txt malformed ({0} lines, need 10)", lines.Length));
                    File.Delete(lockPath);
                    return;
                }

                // v11: pull signal_id up so an ERROR ack carries the correct sid back to Python
                _sigId = lines[0].Trim();

                // v11: with per-instrument pending files, a mismatch means signal_writer
                // wrote to the wrong path. Reject hard -- don't re-queue (no other chart
                // polls this file). Surface as ERROR so Python sees the bug instead of a
                // silent file thrash.
                string sigInstrument = lines[8].Trim().ToUpper();
                if (!string.IsNullOrEmpty(sigInstrument) && sigInstrument != _instrumentName.ToUpper())
                {
                    string mismatchMsg = string.Format(
                        "instrument mismatch: file says {0}, chart is {1}",
                        sigInstrument, _instrumentName);
                    Print("NinjaKingStrategy: " + mismatchMsg + " -- REJECTING");
                    try { File.Delete(lockPath); } catch { }
                    WriteFilled("ERROR", mismatchMsg);
                    return;
                }

                // _sigId already set above so ERROR acks carry the right id
                _sigDirection = lines[1].Trim().ToUpper();
                _sigContracts = int.Parse(lines[2].Trim());
                _sigEntry     = double.Parse(lines[3].Trim(), CultureInfo.InvariantCulture);
                _sigStop      = double.Parse(lines[4].Trim(), CultureInfo.InvariantCulture);
                _sigTp1       = double.Parse(lines[5].Trim(), CultureInfo.InvariantCulture);
                // Lines 6 (tp2), 7 (tp3) read but not used; Line 8 (instrument) consumed above

                // Line 9: signal creation time as unix epoch seconds (UTC).
                // Used in ExecuteSignal to reject stale signals NT8 picked up late.
                if (!long.TryParse(lines[9].Trim(), out _sigCreatedAtEpoch))
                {
                    _sigCreatedAtEpoch = 0;
                }

                File.Delete(lockPath);
                _hasPendingSignal = true;

                Print(string.Format(
                    "NinjaKingStrategy: signal -- {0} {1} x{2} entry={3:F2} sl={4:F2} tp1={5:F2}",
                    _sigId, _sigDirection, _sigContracts,
                    _sigEntry, _sigStop, _sigTp1));
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: PollPendingSignal error -- " + ex.Message);
                try { File.Delete(lockPath); } catch { }
                WriteFilled("ERROR", ex.Message);
            }
        }

        // ------------------------------------------------------------------
        // EXECUTE SIGNAL -- submit market entry order
        // ------------------------------------------------------------------
        private void ExecuteSignal()
        {
            try
            {
                // Deduplication
                if (_executedSignals.Contains(_sigId))
                {
                    Print("NinjaKingStrategy: duplicate signal ignored -- " + _sigId);
                    return;
                }

                // Item 2: staleness guard. If Python's sync wait timed out
                // and NT8 only just got around to processing this signal,
                // we must reject it when (a) it's too old, or (b) price has
                // already left the entry zone. A late stale fill is worse
                // than a missed trade. Mirrors check_signal_freshness() in
                // execution/nt8_bridge.py.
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

                // Hard stop distance check -- reject, never silently adjust
                double stopDist = Math.Abs(_sigEntry - _sigStop);

                // Item 2 (cont'd): price-proximity guard. tolerance scales
                // with the trade's own stop distance, never below the floor.
                double currentPrice = Close[0];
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

                // Submit market entry
                OrderAction entryAction = _sigDirection == "LONG"
                    ? OrderAction.Buy
                    : OrderAction.SellShort;

                _entryOrder = SubmitOrderUnmanaged(
                    0, entryAction, OrderType.Market,
                    _sigContracts, 0, 0, "", "NKEntry");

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
                _entryOrder = null;
            }
        }

        // ------------------------------------------------------------------
        // PLACE BRACKET ORDERS -- called from OnOrderUpdate after entry fills
        // ------------------------------------------------------------------
        private void PlaceBracketOrders()
        {
            try
            {
                bool isLong = _sigDirection == "LONG";
                OrderAction exit = isLong ? OrderAction.Sell : OrderAction.BuyToCover;

                // Stop loss -- full position quantity
                _stopOrder = SubmitOrderUnmanaged(
                    0, exit, OrderType.StopMarket,
                    _sigContracts, 0, _sigStop, "", "NKStop");

                // TP1 -- full position quantity -- single target, clean exit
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
        // MANAGE POSITION -- flat close only; TP exit handled by NT8 limit order
        // ------------------------------------------------------------------
        private void ManagePosition()
        {
            // Force flat at 4:30 PM ET (Python bot closes first; this is the safety net)
            bool pastFlatClose = Time[0].Hour > FLAT_CLOSE_HOUR ||
                (Time[0].Hour == FLAT_CLOSE_HOUR && Time[0].Minute >= FLAT_CLOSE_MINUTE);
            if (!_flatCloseSent && pastFlatClose)
            {
                Print("NinjaKingStrategy: 4:30 PM ET -- forcing flat");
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
            _lastExitTime       = DateTime.Now;   // Fix 3: start cooldown -- blocks re-entry for 60s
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
        // EXIT FILL LOG -- read by Python FillTracker for slippage tracking
        // Format: signal_id|order_type|actual_fill|contracts|fill_time
        // actual_fill = averageFillPrice from OnOrderUpdate (real Rithmic/CQG price)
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

        // Item 5: OnBarUpdate liveness file. Distinct from the timer-thread
        // heartbeat. Contains a tick counter so the digest can spot a stuck
        // counter (file touched recently but ticks not advancing).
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
                // Do NOT throw out of OnBarUpdate -- log and move on
                Print("NinjaKingStrategy: WriteOnBarHeartbeat error -- " + ex.Message);
                AppendNt8Error("WriteOnBarHeartbeat[" + _instrumentName + "]", ex.Message);
            }
        }

        // ------------------------------------------------------------------
        // NT8 ERROR LOG -- appended by any file-write failure; read by morning digest
        // Format: [yyyy-MM-dd HH:mm:ss] context: message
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
        // FORCE-FLAT VIA FILE SIGNAL (Python writes flatten_requested.txt)
        // Polled every tick while in position. Deletes the file after acting
        // so it does not re-trigger. ResetPositionState() is called by
        // OnOrderUpdate when the market fill confirms, not here.
        // ------------------------------------------------------------------
        private void CheckFlattenRequest()
        {
            try
            {
                string flatPath = Path.Combine(ShareDir, "signals", "flatten_requested.txt");
                if (!File.Exists(flatPath) || _flatCloseSent) return;

                Print("NinjaKingStrategy: flatten_requested.txt detected -- force-flat requested by Python");
                CancelOrderSafe(_stopOrder);
                CancelOrderSafe(_tp1Order);

                bool isLong2 = _sigDirection == "LONG";
                OrderAction exitAct = isLong2 ? OrderAction.Sell : OrderAction.BuyToCover;
                _flatCloseOrder = SubmitOrderUnmanaged(
                    0, exitAct, OrderType.Market,
                    _remainingContracts, 0, 0, "", "NKFlatClose");

                _flatCloseSent = true;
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
