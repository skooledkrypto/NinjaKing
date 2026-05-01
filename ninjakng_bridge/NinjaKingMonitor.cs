// NinjaKingMonitor.cs
// NinjaTrader 8 NinjaScript Indicator
// Writes account state to shared\account\state.txt every 30 seconds.
// Python reads this for balance, daily P&L, and EOD DD headroom.
// No external DLLs required.
//
// Setup:
//   Apply to same MNQ chart as NinjaKingBridge.
//   Set ShareDir to match NinjaKingBridge ShareDir.
//   Set StartingBalance to MFFU evaluation starting balance.

#region Using declarations
using System;
using System.ComponentModel;
using System.ComponentModel.DataAnnotations;
using System.Globalization;
using System.IO;
using System.Text;
using System.Timers;
using System.Xml.Serialization;
using NinjaTrader.Cbi;
using NinjaTrader.Data;
using NinjaTrader.Gui;
using NinjaTrader.NinjaScript;
#endregion

namespace NinjaTrader.NinjaScript.Indicators
{
    public class NinjaKingMonitor : Indicator
    {
        private string _statePath = "";

        private Timer  _writeTimer;
        private double _startingBalance = 50000.0;
        private double _eodDdFloor      = 48000.0;
        private bool   _initialized     = false;

        protected override void OnStateChange()
        {
            if (State == State.SetDefaults)
            {
                Name        = "NinjaKingMonitor";
                Description = "NinjaKing Account Monitor -- writes balance and DD floor to file";
                IsOverlay   = true;
                IsAutoScale = false;
                Calculate   = Calculate.OnBarClose;
                IsSuspendedWhileInactive = false;
                ShareDir        = @"C:\Users\conno\NinjaKing\shared";
                StartingBalance = 50000.0;
            }
            else if (State == State.DataLoaded)
            {
                _startingBalance = StartingBalance;
                _eodDdFloor      = _startingBalance - 2000.0;

                _statePath = (ShareDir ?? "").TrimEnd('\\', '/') + @"\account\state.txt";

                try { Directory.CreateDirectory(Path.GetDirectoryName(_statePath)); }
                catch { }

                // Restore EOD floor from previous session if file exists
                TryRestoreFloor();

                StartWriteTimer();
                _initialized = true;
                Print("NinjaKingMonitor: started -- " + _statePath);
            }
            else if (State == State.Terminated)
            {
                StopWriteTimer();
                _initialized = false;
                Print("NinjaKingMonitor: terminated");
            }
        }

        // Load the previously saved EOD floor so it never resets between sessions
        private void TryRestoreFloor()
        {
            try
            {
                if (!File.Exists(_statePath)) return;

                foreach (string line in File.ReadAllLines(_statePath, Encoding.UTF8))
                {
                    if (!line.StartsWith("eod_dd_floor=")) continue;

                    double v;
                    if (double.TryParse(line.Substring("eod_dd_floor=".Length),
                        NumberStyles.Float, CultureInfo.InvariantCulture, out v))
                    {
                        _eodDdFloor = v;
                        Print("NinjaKingMonitor: restored EOD floor = " + v.ToString("F2", CultureInfo.InvariantCulture));
                    }
                    break;
                }
            }
            catch { }
        }

        private void StartWriteTimer()
        {
            _writeTimer           = new Timer(30000); // 30 seconds
            _writeTimer.Elapsed  += OnWriteTimerElapsed;
            _writeTimer.AutoReset = true;
            _writeTimer.Start();
        }

        private void StopWriteTimer()
        {
            try
            {
                if (_writeTimer != null)
                {
                    _writeTimer.Stop();
                    _writeTimer.Dispose();
                    _writeTimer = null;
                }
            }
            catch { }
        }

        protected override void OnBarUpdate() { }

        private void OnWriteTimerElapsed(object sender, ElapsedEventArgs e)
        {
            if (!_initialized) return;
            try { WriteAccountState(); }
            catch (Exception ex) { Print("NinjaKingMonitor: timer error -- " + ex.Message); }
        }

        private void WriteAccountState()
        {
            Account acct = Account.All.Count > 0 ? Account.All[0] : null;
            if (acct == null) return;

            double balance       = acct.Get(AccountItem.CashValue,             Currency.UsDollar);
            double equity        = acct.Get(AccountItem.NetLiquidation,        Currency.UsDollar);
            double unrealizedPnl = acct.Get(AccountItem.UnrealizedProfitLoss,  Currency.UsDollar);
            double dailyPnl      = balance - _startingBalance;

            // EOD floor rises with equity highs, never falls
            double candidate = balance - 2000.0;
            if (candidate > _eodDdFloor)
                _eodDdFloor = candidate;

            int openPositions = 0;
            foreach (Position p in acct.Positions)
                if (p.MarketPosition != MarketPosition.Flat)
                    openPositions++;

            var sb = new StringBuilder();
            sb.AppendFormat(CultureInfo.InvariantCulture, "balance={0:F2}\n",          balance);
            sb.AppendFormat(CultureInfo.InvariantCulture, "equity={0:F2}\n",           equity);
            sb.AppendFormat(CultureInfo.InvariantCulture, "unrealized_pnl={0:F2}\n",   unrealizedPnl);
            sb.AppendFormat(CultureInfo.InvariantCulture, "daily_pnl={0:F2}\n",        dailyPnl);
            sb.AppendFormat(CultureInfo.InvariantCulture, "starting_balance={0:F2}\n", _startingBalance);
            sb.AppendFormat(CultureInfo.InvariantCulture, "eod_dd_floor={0:F2}\n",     _eodDdFloor);
            sb.AppendFormat(CultureInfo.InvariantCulture, "open_positions={0}\n",      openPositions);
            sb.AppendFormat("session_date={0}\n", DateTime.Now.ToString("yyyy-MM-dd"));
            sb.AppendFormat("updated_at={0}\n",   DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"));

            try
            {
                string tmp = _statePath + ".tmp";
                File.WriteAllText(tmp, sb.ToString(), Encoding.UTF8);
                if (File.Exists(_statePath))
                    File.Delete(_statePath);
                File.Move(tmp, _statePath);
            }
            catch (Exception ex)
            {
                Print("NinjaKingMonitor: write FAILED -- " + ex.Message);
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

        [NinjaScriptProperty]
        [Display(Name = "Starting Balance",
                 Description = "MFFU evaluation starting balance (e.g. 50000)",
                 Order = 2, GroupName = "NinjaKing")]
        public double StartingBalance { get; set; }
    }
}
