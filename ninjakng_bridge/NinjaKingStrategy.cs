// NinjaKingStrategy.cs  v3 -- unmanaged bracket orders
// NinjaTrader 8 Strategy -- NinjaKing order execution bridge.
// Polls shared\signals\pending.txt for trade signals from Python.
// Executes orders natively via NT8 (Rithmic/MFFU connected).
//
// Architecture: UNMANAGED (IsUnmanaged = true)
//   Entry  : SubmitOrderUnmanaged -- market order
//   After fill (OnOrderUpdate):
//     Stop  : SubmitOrderUnmanaged -- stop-market at _sigStop
//     TP1   : SubmitOrderUnmanaged -- limit, 25% of position at tp1 price
//     TP2   : SubmitOrderUnmanaged -- limit, 50% of remaining at tp2 price
//     TP3   : SubmitOrderUnmanaged -- limit, remaining at tp3 price
//   All four bracket orders visible as lines on the chart.
//   When a TP fills, stop is cancelled and resubmitted with reduced qty.
//   Breakeven: stop cancelled and resubmitted at entry price when 1R reached.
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
//   Line 6: tp2 price (decimal)
//   Line 7: tp3 price (decimal)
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
        private const int    FLAT_CLOSE_HOUR     = 16;   // 4:00 PM ET
        private const double MAX_STOP_POINTS     = 40.0; // hard reject above 40pts -- adjust after confirming NT8 price band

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
        private const double HEARTBEAT_INTERVAL_SECS = 30.0;

        // ------------------------------------------------------------------
        // TIMER (FIX 1 -- heartbeat fires independently of bar updates)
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
        private double _sigTp2;
        private double _sigTp3;

        // ------------------------------------------------------------------
        // ORDERS
        // ------------------------------------------------------------------
        private Order _entryOrder;
        private Order _stopOrder;
        private Order _tp1Order;
        private Order _tp2Order;
        private Order _tp3Order;

        // ------------------------------------------------------------------
        // POSITION STATE
        // ------------------------------------------------------------------
        private bool   _inPosition;
        private double _actualFillPrice;
        private int    _remainingContracts;
        private int    _tp1Qty;
        private int    _tp2Qty;
        private int    _tp3Qty;
        private bool   _tp1Hit;
        private bool   _tp2Hit;
        private bool   _breakevenSet;
        private bool   _flatCloseSent;
        private double _currentStopPrice; // tracks live stop level (updates at breakeven)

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
                Description = "NinjaKing v3 -- unmanaged bracket orders via Rithmic";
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
                _heartbeatPath  = Path.Combine(signalsDir, "strategy_heartbeat.txt");
                _statePath      = Path.Combine(ShareDir, "account", "state.txt");
                _instrumentName = Instrument.MasterInstrument.Name;

                Print("NinjaKingStrategy v3: initialized (unmanaged) -- ShareDir=" + ShareDir);
            }
            else if (State == State.Realtime)
            {
                _heartbeatTimer           = new System.Timers.Timer(30000);
                _heartbeatTimer.Elapsed  += OnHeartbeatTimerElapsed;
                _heartbeatTimer.AutoReset = true;
                _heartbeatTimer.Start();
                Print("NinjaKingStrategy v3: heartbeat timer started (30s interval)");
            }
            else if (State == State.Terminated)
            {
                if (_heartbeatTimer != null)
                {
                    _heartbeatTimer.Stop();
                    _heartbeatTimer.Dispose();
                    _heartbeatTimer = null;
                }
                Print("NinjaKingStrategy v3: terminated");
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

            // Breakeven and flat-close are handled here; TP exits are limit orders handled by NT8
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
            // Entry filled -- place stop + TP bracket immediately
            if (_entryOrder != null && order == _entryOrder && orderState == OrderState.Filled)
            {
                _actualFillPrice = averageFillPrice;
                _inPosition      = true;
                PlaceBracketOrders();
                WriteFilled("FILLED", averageFillPrice.ToString("F2", CultureInfo.InvariantCulture));
                Print(string.Format(
                    "NinjaKingStrategy: entry filled {0:F2} -- bracket placed stop={1:F2} tp1={2:F2} tp2={3:F2} tp3={4:F2}",
                    averageFillPrice, _sigStop, _sigTp1, _sigTp2, _sigTp3));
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

            // TP1 filled -- soft breakeven: move stop to entry - 5pts (LONG) / entry + 5pts (SHORT)
            if (_tp1Order != null && order == _tp1Order && orderState == OrderState.Filled)
            {
                _tp1Hit             = true;
                _remainingContracts -= _tp1Qty;
                Print(string.Format("NinjaKingStrategy: TP1 +1.5R filled x{0} -- {1} remaining", _tp1Qty, _remainingContracts));
                if (_remainingContracts > 0)
                {
                    bool   isLong = _sigDirection == "LONG";
                    double softBe = isLong ? _sigEntry - 5.0 : _sigEntry + 5.0;
                    _breakevenSet     = true;
                    _currentStopPrice = softBe;
                    ResubmitStop(_remainingContracts, softBe);
                    Print(string.Format(
                        "NinjaKingStrategy: soft breakeven -- stop moved to {0:F2} ({1} entry {2:F2} -5pt buffer)",
                        softBe, isLong ? "LONG" : "SHORT", _sigEntry));
                }
                return;
            }

            // TP2 filled -- trail stop to TP1 level to lock in profit on remaining contracts
            if (_tp2Order != null && order == _tp2Order && orderState == OrderState.Filled)
            {
                _tp2Hit             = true;
                _remainingContracts -= _tp2Qty;
                Print(string.Format("NinjaKingStrategy: TP2 +3.0R filled x{0} -- {1} remaining", _tp2Qty, _remainingContracts));
                if (_remainingContracts > 0)
                {
                    _currentStopPrice = _sigTp1;
                    ResubmitStop(_remainingContracts, _sigTp1);
                    Print(string.Format(
                        "NinjaKingStrategy: TP2 hit -- trailing stop to TP1 level {0:F2}", _sigTp1));
                }
                return;
            }

            // TP3 filled -- position fully closed
            if (_tp3Order != null && order == _tp3Order && orderState == OrderState.Filled)
            {
                Print("NinjaKingStrategy: TP3 +5.0R filled -- position closed");
                CancelOrderSafe(_stopOrder);
                ResetPositionState();
                return;
            }

            // Stop order rejected by NT8 -- price band violation
            if (_stopOrder != null && order == _stopOrder && orderState == OrderState.Rejected)
            {
                Print("NinjaKingStrategy: stop order REJECTED by NT8 -- price band violation");
                WriteFilled("ERROR|STOP_REJECTED|price_band", "Stop order rejected by NT8 broker");
                CancelOrderSafe(_tp1Order);
                CancelOrderSafe(_tp2Order);
                CancelOrderSafe(_tp3Order);
                bool isLong2 = _sigDirection == "LONG";
                OrderAction exitEmerg = isLong2 ? OrderAction.Sell : OrderAction.BuyToCover;
                SubmitOrderUnmanaged(0, exitEmerg, OrderType.Market,
                    _remainingContracts, 0, 0, "", "NKEmergencyExit");
                _stopOrder = null;
                ResetPositionState();
                return;
            }

            // Stop filled -- cancel remaining TPs
            if (_stopOrder != null && order == _stopOrder && orderState == OrderState.Filled)
            {
                string reason = _breakevenSet ? "BREAKEVEN" : "STOP_LOSS";
                Print("NinjaKingStrategy: stop filled [" + reason + "] -- cancelling TPs");
                CancelOrderSafe(_tp1Order);
                CancelOrderSafe(_tp2Order);
                CancelOrderSafe(_tp3Order);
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

            try
            {
                string[] lines = File.ReadAllLines(_pendingPath);
                File.Delete(_pendingPath); // delete before parsing -- prevents re-execution on parse error

                if (lines.Length < 8)
                {
                    Print(string.Format(
                        "NinjaKingStrategy: pending.txt malformed ({0} lines, need 8)", lines.Length));
                    return;
                }

                _sigId        = lines[0].Trim();
                _sigDirection = lines[1].Trim().ToUpper();
                _sigContracts = int.Parse(lines[2].Trim());
                _sigEntry     = double.Parse(lines[3].Trim(), CultureInfo.InvariantCulture);
                _sigStop      = double.Parse(lines[4].Trim(), CultureInfo.InvariantCulture);
                _sigTp1       = double.Parse(lines[5].Trim(), CultureInfo.InvariantCulture);
                _sigTp2       = double.Parse(lines[6].Trim(), CultureInfo.InvariantCulture);
                _sigTp3       = double.Parse(lines[7].Trim(), CultureInfo.InvariantCulture);

                _hasPendingSignal = true;

                Print(string.Format(
                    "NinjaKingStrategy: signal -- {0} {1} x{2} entry={3:F2} sl={4:F2} tp1={5:F2} tp2={6:F2} tp3={7:F2}",
                    _sigId, _sigDirection, _sigContracts,
                    _sigEntry, _sigStop, _sigTp1, _sigTp2, _sigTp3));
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: PollPendingSignal error -- " + ex.Message);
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

                // Pre-calculate partial quantities.
                // tp2/tp3 can be 0 for small positions (1-2 contracts); those orders are skipped.
                _tp1Qty = Math.Max(1, (int)Math.Round(_sigContracts * 0.25));
                int afterTp1 = _sigContracts - _tp1Qty;
                _tp2Qty = afterTp1 > 1
                    ? Math.Max(1, (int)Math.Round(afterTp1 * 0.50))
                    : afterTp1;                        // 0 or 1
                _tp3Qty = Math.Max(0, afterTp1 - _tp2Qty);  // 0 is valid
                _remainingContracts = _sigContracts;

                // Submit market entry
                OrderAction entryAction = _sigDirection == "LONG"
                    ? OrderAction.Buy
                    : OrderAction.SellShort;

                _entryOrder = SubmitOrderUnmanaged(
                    0, entryAction, OrderType.Market,
                    _sigContracts, 0, 0, "", "NKEntry");

                _executedSignals.Add(_sigId);
                _tp1Hit        = false;
                _tp2Hit        = false;
                _breakevenSet  = false;
                _flatCloseSent = false;

                Print(string.Format(
                    "NinjaKingStrategy: market entry submitted -- {0} {1} x{2} (tp1x{3} tp2x{4} tp3x{5})",
                    _sigDirection, _sigId, _sigContracts, _tp1Qty, _tp2Qty, _tp3Qty));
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

                _currentStopPrice = _sigStop;

                // Stop loss -- full position quantity
                _stopOrder = SubmitOrderUnmanaged(
                    0, exit, OrderType.StopMarket,
                    _sigContracts, 0, _sigStop, "", "NKStop");

                // TP1 -- always at least 1 contract
                _tp1Order = SubmitOrderUnmanaged(
                    0, exit, OrderType.Limit,
                    _tp1Qty, _sigTp1, 0, "", "NKTP1");

                // TP2 -- only if afterTp1 qty remains
                _tp2Order = _tp2Qty > 0
                    ? SubmitOrderUnmanaged(0, exit, OrderType.Limit,
                          _tp2Qty, _sigTp2, 0, "", "NKTP2")
                    : null;

                // TP3 -- only if qty remains after TP1+TP2
                _tp3Order = _tp3Qty > 0
                    ? SubmitOrderUnmanaged(0, exit, OrderType.Limit,
                          _tp3Qty, _sigTp3, 0, "", "NKTP3")
                    : null;
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: PlaceBracketOrders error -- " + ex.Message);
            }
        }

        // ------------------------------------------------------------------
        // RESUBMIT STOP -- cancel existing stop, place new one with updated qty/price
        // ------------------------------------------------------------------
        private void ResubmitStop(int qty, double price)
        {
            try
            {
                CancelOrderSafe(_stopOrder);

                bool isLong = _sigDirection == "LONG";
                OrderAction exit = isLong ? OrderAction.Sell : OrderAction.BuyToCover;

                _stopOrder = SubmitOrderUnmanaged(
                    0, exit, OrderType.StopMarket,
                    qty, 0, price, "", "NKStop");

                Print(string.Format(
                    "NinjaKingStrategy: stop resubmitted x{0} at {1:F2}", qty, price));
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: ResubmitStop error -- " + ex.Message);
            }
        }

        // ------------------------------------------------------------------
        // MANAGE POSITION -- breakeven and flat-close only
        // (TP exits handled automatically by NT8 via limit orders placed above)
        // ------------------------------------------------------------------
        private void ManagePosition()
        {
            double price = Close[0];
            double risk  = Math.Abs(_sigEntry - _sigStop);

            // Force flat at 4:00 PM ET
            if (!_flatCloseSent && Time[0].Hour >= FLAT_CLOSE_HOUR)
            {
                Print("NinjaKingStrategy: 4:00 PM ET -- forcing flat");
                CancelOrderSafe(_stopOrder);
                CancelOrderSafe(_tp1Order);
                CancelOrderSafe(_tp2Order);
                CancelOrderSafe(_tp3Order);

                bool isLong = _sigDirection == "LONG";
                OrderAction exit = isLong ? OrderAction.Sell : OrderAction.BuyToCover;
                SubmitOrderUnmanaged(
                    0, exit, OrderType.Market,
                    _remainingContracts, 0, 0, "", "NKFlatClose");

                _flatCloseSent = true;
                ResetPositionState();
                return;
            }

            // Breakeven: move stop to entry - 5pts (LONG) / entry + 5pts (SHORT) when 1R reached
            if (!_breakevenSet && risk > 0)
            {
                bool reached = (_sigDirection == "LONG"  && price >= _sigEntry + risk) ||
                               (_sigDirection == "SHORT" && price <= _sigEntry - risk);
                if (reached)
                {
                    bool   beIsLong = _sigDirection == "LONG";
                    double softBe   = beIsLong ? _sigEntry - 5.0 : _sigEntry + 5.0;
                    _breakevenSet     = true;
                    _currentStopPrice = softBe;
                    ResubmitStop(_remainingContracts, softBe);
                    Print(string.Format(
                        "NinjaKingStrategy: soft breakeven -- stop moved to {0:F2} (5pt buffer)", softBe));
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
            _tp2Order           = null;
            _tp3Order           = null;
            _remainingContracts = 0;
            Print(string.Format(
                "NinjaKingStrategy: position closed -- tp1={0} tp2={1} be={2}",
                _tp1Hit, _tp2Hit, _breakevenSet));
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
        // Timer callback -- fires every 30s independent of bar updates (FIX 1)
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
                    "tp1={4:F2}\ntp2={5:F2}\ntp3={6:F2}\n" +
                    "breakeven={7}\ntp1_hit={8}\ntp2_hit={9}\n" +
                    "unrealized_pnl={10:F2}\ncurrent_price={11:F2}\nupdated_at={12}",
                    direction,
                    Position.Quantity,
                    _inPosition ? _actualFillPrice : 0.0,
                    _inPosition ? _currentStopPrice : 0.0,
                    _inPosition ? _sigTp1 : 0.0,
                    _inPosition ? _sigTp2 : 0.0,
                    _inPosition ? _sigTp3 : 0.0,
                    _breakevenSet ? "true" : "false",
                    _tp1Hit       ? "true" : "false",
                    _tp2Hit       ? "true" : "false",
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
