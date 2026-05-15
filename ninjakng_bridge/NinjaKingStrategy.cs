// NinjaKingStrategy.cs
// NinjaTrader 8 Strategy -- NinjaKing order execution bridge.
// Polls shared\signals\pending.txt for trade signals from Python.
// Executes orders natively via NT8 (Rithmic/MFFU connected).
// No Tradovate API needed. No token expiry. No rate limits.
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
//
// TP management: Python calculates TP price levels, NT8 executes partials.
//   TP1: close 25% of position at tp1 price
//   TP2: close 50% of remaining at tp2 price
//   TP3: close all remaining at tp3 price
//   Breakeven: SL moves to entry when price moves 1R in our favor

#region Using declarations
using System;
using System.ComponentModel;
using System.ComponentModel.DataAnnotations;
using System.Globalization;
using System.IO;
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
        private const string ENTRY_SIGNAL = "NKEntry";
        private const double POLL_INTERVAL_SECS  = 1.0;
        private const double STATE_INTERVAL_SECS = 5.0;
        private const int    FLAT_CLOSE_HOUR     = 16;  // 4:00 PM ET

        // ------------------------------------------------------------------
        // FILE PATHS
        // ------------------------------------------------------------------
        private string _pendingPath;
        private string _filledPath;
        private string _statePath;

        // ------------------------------------------------------------------
        // TIMING
        // ------------------------------------------------------------------
        private DateTime _lastPollTime  = DateTime.MinValue;
        private DateTime _lastStateTime = DateTime.MinValue;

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
        // ACTIVE POSITION STATE
        // ------------------------------------------------------------------
        private bool _inPosition;
        private int  _contractsRemaining;
        private bool _tp1Hit;
        private bool _tp2Hit;
        private bool _breakevenSet;
        private bool _flatCloseSent;

        // Signal deduplication -- prevents re-executing the same signal_id
        private System.Collections.Generic.HashSet<string> _executedSignals
            = new System.Collections.Generic.HashSet<string>();

        // Max stop distance enforced at the strategy level (NT8 price band limit)
        private const double MAX_STOP_POINTS = 80.0;

        // ------------------------------------------------------------------
        // STATE MACHINE
        // ------------------------------------------------------------------
        protected override void OnStateChange()
        {
            if (State == State.SetDefaults)
            {
                Name        = "NinjaKingStrategy";
                Description = "NinjaKing execution bridge -- polls signals from Python, executes via NT8/Rithmic";
                Calculate   = Calculate.OnEachTick;

                // NT8 will auto-exit on session close as a safety net
                IsExitOnSessionCloseStrategy = true;
                ExitOnSessionCloseSeconds    = 60;

                BarsRequiredToTrade   = 1;
                MaximumBarsLookBack   = MaximumBarsLookBack.TwoHundredFiftySix;
                IsUnmanaged           = false;
                ShareDir              = @"C:\Users\conno\NinjaKing\shared";
            }
            else if (State == State.DataLoaded)
            {
                string signalsDir = Path.Combine(ShareDir, "signals");
                try { Directory.CreateDirectory(signalsDir); } catch { }

                _pendingPath = Path.Combine(signalsDir, "pending.txt");
                _filledPath  = Path.Combine(signalsDir, "filled.txt");
                _statePath   = Path.Combine(ShareDir, "account", "state.txt");

                Print("NinjaKingStrategy: initialized -- ShareDir=" + ShareDir);
                Print("NinjaKingStrategy: pending=" + _pendingPath);
            }
            else if (State == State.Terminated)
            {
                Print("NinjaKingStrategy: terminated");
            }
        }

        // ------------------------------------------------------------------
        // BAR UPDATE -- called on every tick (Calculate.OnEachTick)
        // ------------------------------------------------------------------
        protected override void OnBarUpdate()
        {
            // Only process the primary series
            if (BarsInProgress != 0) return;
            if (CurrentBar < BarsRequiredToTrade) return;

            // Poll for a new signal (throttled to 1s) -- only when flat
            if (!_inPosition && (DateTime.Now - _lastPollTime).TotalSeconds >= POLL_INTERVAL_SECS)
            {
                _lastPollTime = DateTime.Now;
                PollPendingSignal();
            }

            // Execute the signal that was parsed in PollPendingSignal
            if (_hasPendingSignal)
            {
                _hasPendingSignal = false;
                ExecuteSignal();
            }

            // Manage TP / breakeven / flat-close for the active position
            if (_inPosition)
            {
                if (Position.MarketPosition == MarketPosition.Flat)
                {
                    // NT8 closed us (SL hit, session end, etc.)
                    OnPositionFlattened();
                }
                else
                {
                    ManagePosition();
                }
            }

            // Write state file (throttled to 5s)
            if ((DateTime.Now - _lastStateTime).TotalSeconds >= STATE_INTERVAL_SECS)
            {
                _lastStateTime = DateTime.Now;
                WriteStateFile();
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

                // Delete first -- prevents re-execution if parsing fails
                File.Delete(_pendingPath);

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
        // EXECUTE SIGNAL
        // ------------------------------------------------------------------
        private void ExecuteSignal()
        {
            try
            {
                // Fix 3: deduplicate -- never execute the same signal_id twice
                if (_executedSignals.Contains(_sigId))
                {
                    Print("NinjaKingStrategy: duplicate signal ignored -- " + _sigId);
                    return;
                }

                // Fix 1: cap stop distance to avoid NT8 price band rejection
                double stopDistance = Math.Abs(_sigEntry - _sigStop);
                if (stopDistance > MAX_STOP_POINTS)
                {
                    Print(string.Format(
                        "NinjaKingStrategy: stop too wide ({0:F1} pts > {1} max) -- signal rejected: {2}",
                        stopDistance, MAX_STOP_POINTS, _sigId));
                    WriteFilled("ERROR", string.Format(
                        "Stop distance {0:F1} pts exceeds max {1} pts", stopDistance, MAX_STOP_POINTS));
                    return;
                }

                if (_sigDirection == "LONG")
                    EnterLong(_sigContracts, ENTRY_SIGNAL);
                else if (_sigDirection == "SHORT")
                    EnterShort(_sigContracts, ENTRY_SIGNAL);
                else
                {
                    Print("NinjaKingStrategy: unknown direction: " + _sigDirection);
                    WriteFilled("ERROR", "Unknown direction: " + _sigDirection);
                    return;
                }

                SetStopLoss(ENTRY_SIGNAL, CalculationMode.Price, _sigStop, false);

                // Fix 2: set TP3 as the profit target so the level shows on the chart.
                // TP1 and TP2 partials are managed manually in ManagePosition().
                SetProfitTarget(ENTRY_SIGNAL, CalculationMode.Price, _sigTp3);

                _executedSignals.Add(_sigId);

                _inPosition         = true;
                _contractsRemaining = _sigContracts;
                _tp1Hit             = false;
                _tp2Hit             = false;
                _breakevenSet       = false;
                _flatCloseSent      = false;

                WriteFilled("FILLED", Close[0].ToString("F2", CultureInfo.InvariantCulture));

                Print(string.Format(
                    "NinjaKingStrategy: order placed -- {0} {1} x{2} stop={3:F2} tp1={4:F2} tp2={5:F2} tp3={6:F2}",
                    _sigDirection, _sigId, _sigContracts, _sigStop, _sigTp1, _sigTp2, _sigTp3));
            }
            catch (Exception ex)
            {
                Print("NinjaKingStrategy: ExecuteSignal error -- " + ex.Message);
                WriteFilled("ERROR", ex.Message);
                _hasPendingSignal = false;
                _inPosition       = false;
            }
        }

        // ------------------------------------------------------------------
        // POSITION MANAGEMENT -- TP partials, breakeven, flat close
        // ------------------------------------------------------------------
        private void ManagePosition()
        {
            double price = Close[0];
            double risk  = Math.Abs(_sigEntry - _sigStop);

            // Force flat at 4:00 PM ET (use NT8 chart time which is ET for MNQ)
            if (!_flatCloseSent && Time[0].Hour >= FLAT_CLOSE_HOUR)
            {
                Print("NinjaKingStrategy: 4:00 PM ET -- forcing flat");
                if (_sigDirection == "LONG")
                    ExitLong(0, "FlatClose", ENTRY_SIGNAL);
                else
                    ExitShort(0, "FlatClose", ENTRY_SIGNAL);
                _flatCloseSent = true;
                return;
            }

            // TP1: close 25% at tp1 price
            if (!_tp1Hit)
            {
                bool hit = (_sigDirection == "LONG"  && price >= _sigTp1) ||
                           (_sigDirection == "SHORT" && price <= _sigTp1);
                if (hit)
                {
                    int qty = Math.Max(1, (int)Math.Round(_sigContracts * 0.25));
                    qty = Math.Min(qty, _contractsRemaining);
                    if (_sigDirection == "LONG")
                        ExitLong(qty, "TP1", ENTRY_SIGNAL);
                    else
                        ExitShort(qty, "TP1", ENTRY_SIGNAL);
                    _tp1Hit              = true;
                    _contractsRemaining -= qty;
                    Print(string.Format(
                        "NinjaKingStrategy: TP1 -- closed {0} contracts, {1} remaining",
                        qty, _contractsRemaining));
                }
            }

            // TP2: close 50% of remaining at tp2 price
            if (_tp1Hit && !_tp2Hit)
            {
                bool hit = (_sigDirection == "LONG"  && price >= _sigTp2) ||
                           (_sigDirection == "SHORT" && price <= _sigTp2);
                if (hit)
                {
                    int qty = Math.Max(1, (int)Math.Round(_contractsRemaining * 0.50));
                    if (_sigDirection == "LONG")
                        ExitLong(qty, "TP2", ENTRY_SIGNAL);
                    else
                        ExitShort(qty, "TP2", ENTRY_SIGNAL);
                    _tp2Hit              = true;
                    _contractsRemaining -= qty;
                    Print(string.Format(
                        "NinjaKingStrategy: TP2 -- closed {0} contracts, {1} remaining",
                        qty, _contractsRemaining));
                }
            }

            // TP3: close all remaining at tp3 price
            if (_tp1Hit && _tp2Hit)
            {
                bool hit = (_sigDirection == "LONG"  && price >= _sigTp3) ||
                           (_sigDirection == "SHORT" && price <= _sigTp3);
                if (hit)
                {
                    if (_sigDirection == "LONG")
                        ExitLong(0, "TP3", ENTRY_SIGNAL);
                    else
                        ExitShort(0, "TP3", ENTRY_SIGNAL);
                    Print("NinjaKingStrategy: TP3 -- closing all remaining");
                }
            }

            // Breakeven: move SL to entry when price moves 1R in our favor
            if (!_breakevenSet && risk > 0)
            {
                bool reached = (_sigDirection == "LONG"  && price >= _sigEntry + risk) ||
                               (_sigDirection == "SHORT" && price <= _sigEntry - risk);
                if (reached)
                {
                    SetStopLoss(ENTRY_SIGNAL, CalculationMode.Price, _sigEntry, false);
                    _breakevenSet = true;
                    Print(string.Format(
                        "NinjaKingStrategy: breakeven set at {0:F2}", _sigEntry));
                }
            }
        }

        // ------------------------------------------------------------------
        // POSITION FLATTENED (SL hit, session end, or TP3 closed us)
        // ------------------------------------------------------------------
        private void OnPositionFlattened()
        {
            _inPosition = false;
            Print(string.Format(
                "NinjaKingStrategy: position flat -- tp1={0} tp2={1} be={2}",
                _tp1Hit, _tp2Hit, _breakevenSet));
            WriteStateFile();
        }

        // ------------------------------------------------------------------
        // FILE HELPERS
        // ------------------------------------------------------------------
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
                    _inPosition ? _sigEntry : 0.0,
                    _inPosition ? _sigStop  : 0.0,
                    _inPosition ? _sigTp1   : 0.0,
                    _inPosition ? _sigTp2   : 0.0,
                    _inPosition ? _sigTp3   : 0.0,
                    _breakevenSet ? "true" : "false",
                    _tp1Hit       ? "true" : "false",
                    _tp2Hit       ? "true" : "false",
                    unPnl,
                    Close[0],
                    DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"));

                // Atomic write: tmp then replace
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
