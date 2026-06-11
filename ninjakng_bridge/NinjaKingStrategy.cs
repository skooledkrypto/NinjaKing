// NinjaKingStrategy.cs  v4 -- single TP bracket
// NinjaTrader 8 Strategy -- NinjaKing order execution bridge.
// Polls shared\signals\pending.txt for trade signals from Python.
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

        // ------------------------------------------------------------------
        // FILE PATHS
        // ------------------------------------------------------------------
        private string _pendingPath;
        private string _filledPath;
        private string _statePath;
        private string _heartbeatPath;

        // ------------------------------------------------------------------
        // TIMING
        // ------------------------------------------------------------------
        private DateTime _lastPollTime      = DateTime.MinValue;
        private DateTime _lastStateTime     = DateTime.MinValue;
        private DateTime _lastHeartbeatTime = DateTime.MinValue;
        private DateTime _lastExitTime      = DateTime.MinValue;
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

        // ------------------------------------------------------------------
        // ORDERS
        // ------------------------------------------------------------------
        private Order _entryOrder;
        private Order _stopOrder;
        private Order _tp1Order;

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
                Description = "NinjaKing v4 -- single TP bracket via Rithmic";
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

                _pendingPath    = Path.Combine(signalsDir, "pending.txt");
                _filledPath     = Path.Combine(signalsDir, "filled.txt");
                _instrumentName = Instrument.MasterInstrument.Name;
                _heartbeatPath  = Path.Combine(signalsDir, "strategy_heartbeat_" + _instrumentName + ".txt");
                _statePath      = Path.Combine(ShareDir, "account", "state.txt");

                Print("NinjaKingStrategy v4: initialized (unmanaged) -- ShareDir=" + ShareDir);
            }
            else if (State == State.Realtime)
            {
                _heartbeatTimer           = new System.Timers.Timer(30000);
                _heartbeatTimer.Elapsed  += OnHeartbeatTimerElapsed;
                _heartbeatTimer.AutoReset = true;
                _heartbeatTimer.Start();
                Print("NinjaKingStrategy v4: heartbeat timer started (30s interval)");
            }
            else if (State == State.Terminated)
            {
                if (_heartbeatTimer != null)
                {
                    _heartbeatTimer.Stop();
                    _heartbeatTimer.Dispose();
                    _heartbeatTimer = null;
                }
                Print("NinjaKingStrategy v4: terminated");
            }
        }

        // ------------------------------------------------------------------
        // BAR UPDATE -- called on every tick
        // ------------------------------------------------------------------
        protected override void OnBarUpdate()
        {
            if (BarsInProgress != 0) return;
            if (CurrentBar < BarsRequiredToTrade) return;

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
                    "NinjaKingStrategy: TP1 +1.5R filled x{0} -- position closed", _sigContracts));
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
                Print("NinjaKingStrategy: stop filled -- cancelling TP1");
                CancelOrderSafe(_tp1Order);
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
                if (lines.Length < 9)
                {
                    Print(string.Format(
                        "NinjaKingStrategy: pending.txt malformed ({0} lines, need 9)", lines.Length));
                    File.Delete(lockPath);
                    return;
                }

                // Fix 4 (instrument check): reject if file targets a different chart
                string sigInstrument = lines[8].Trim().ToUpper();
                if (!string.IsNullOrEmpty(sigInstrument) && sigInstrument != _instrumentName.ToUpper())
                {
                    Print(string.Format(
                        "NinjaKingStrategy: signal for {0} rejected on {1} chart -- returning to queue",
                        sigInstrument, _instrumentName));
                    // Return file so the correct instrument chart can consume it
                    try { File.Move(lockPath, _pendingPath); } catch { }
                    return;
                }

                _sigId        = lines[0].Trim();
                _sigDirection = lines[1].Trim().ToUpper();
                _sigContracts = int.Parse(lines[2].Trim());
                _sigEntry     = double.Parse(lines[3].Trim(), CultureInfo.InvariantCulture);
                _sigStop      = double.Parse(lines[4].Trim(), CultureInfo.InvariantCulture);
                _sigTp1       = double.Parse(lines[5].Trim(), CultureInfo.InvariantCulture);
                // Lines 6 (tp2), 7 (tp3) read but not used; Line 8 (instrument) consumed above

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

                // Hard stop distance check -- reject, never silently adjust
                double stopDist = Math.Abs(_sigEntry - _sigStop);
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
                SubmitOrderUnmanaged(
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
                Print("NinjaKingStrategy: WriteHeartbeat error -- " + ex.Message);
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
