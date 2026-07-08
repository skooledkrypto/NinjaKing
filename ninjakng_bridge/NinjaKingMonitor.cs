// NinjaKingMonitor.cs
// NinjaTrader 8 NinjaScript Indicator
// Writes account state to shared\account\account_balance.txt every 30 seconds.
// Python reads this for the REAL balance, daily P&L, and EOD DD headroom.
// No external DLLs required.
//
// v2 (2026-07-08): writes to a DEDICATED file account_balance.txt instead of
//   state.txt. state.txt is written by NinjaKingStrategy in a POSITION format
//   (direction/contracts/...) that has no balance= line. The two used to collide
//   on state.txt, so the real balance kept getting clobbered by position writes
//   and Python was left trading blind to the real account. Separate files = no
//   collision, ever.
//
// Setup:
//   Apply to the same MNQ chart as NinjaKingBridge (on the eval account).
//   Set ShareDir to match NinjaKingBridge ShareDir.
//   Set StartingBalance to the evaluation starting balance.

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
        private bool   _acctLogged      = false;   // v2: print the chosen account once

        protected override void OnStateChange()
        {
            if (State == State.SetDefaults)
            {
                Name        = "NinjaKingMonitor";
                Description = "NinjaKing Account Monitor v2 -- writes REAL balance + DD floor to account_balance.txt";
                IsOverlay   = true;
                IsAutoScale = false;
                Calculate   = Calculate.OnBarClose;
                IsSuspendedWhileInactive = false;
                ShareDir        = @"C:\Users\conno\NinjaKing\shared";
                StartingBalance = 50000.0;
                AccountName     = "";   // v2: leave blank to use the first account; set to lock onto the eval
            }
            else if (State == State.DataLoaded)
            {
                _startingBalance = StartingBalance;
                _eodDdFloor      = _startingBalance - 2000.0;

                // v2: dedicated balance file -- never collides with the strategy's
                // position-format state.txt / state_<INST>.txt writes.
                _statePath = (ShareDir ?? "").TrimEnd('\\', '/') + @"\account\account_balance.txt";

                try { Directory.CreateDirectory(Path.GetDirectoryName(_statePath)); }
                catch { }

                // Restore EOD floor from previous session if file exists
                TryRestoreFloor();

                StartWriteTimer();
                _initialized = true;
                Print("NinjaKingMonitor: started -- " + _statePath);

                // v2: list every connected account so you can see the exact names
                // to put in the Account Name parameter. The one this monitor will
                // use is marked <== USING.
                try
                {
                    Account chosen = ResolveAccount();
                    Print("NinjaKingMonitor: connected accounts (set 'Account Name' to the eval):");
                    foreach (Account a in Account.All)
                    {
                        double bal = 0.0;
                        try { bal = a.Get(AccountItem.CashValue, Currency.UsDollar); } catch { }
                        Print(string.Format(CultureInfo.InvariantCulture,
                            "   - {0}  (CashValue={1:F2}){2}",
                            a.Name, bal, (chosen != null && a == chosen) ? "   <== USING" : ""));
                    }
                }
                catch (Exception ex) { Print("NinjaKingMonitor: account list error -- " + ex.Message); }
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

        // v2: pick the account to monitor. If AccountName is set, match it
        // (exact first, then case-insensitive "contains"); otherwise fall back to
        // the first connected account. This stops the monitor from grabbing the
        // wrong account (e.g. Sim101 $100k) when several are connected.
        private Account ResolveAccount()
        {
            if (Account.All == null || Account.All.Count == 0) return null;

            string want = (AccountName ?? "").Trim();
            if (want.Length > 0)
            {
                foreach (Account a in Account.All)
                    if (string.Equals(a.Name, want, StringComparison.OrdinalIgnoreCase))
                        return a;
                foreach (Account a in Account.All)
                    if (a.Name != null && a.Name.ToUpper().Contains(want.ToUpper()))
                        return a;
                // Named but not found -- warn once, then fall through to [0].
                if (!_acctLogged)
                {
                    Print("NinjaKingMonitor: WARNING account '" + want +
                          "' not found among connected accounts -- using first account. "
                          + "Check the 'Account Name' parameter.");
                    _acctLogged = true;
                }
            }
            return Account.All[0];
        }

        private void WriteAccountState()
        {
            Account acct = ResolveAccount();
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

        // v2: optional. Blank = first connected account. Set to the eval account's
        // exact name (see the Output window list) so the monitor never reads Sim101.
        [NinjaScriptProperty]
        [Display(Name = "Account Name",
                 Description = "Exact eval account name to monitor. Blank = first account.",
                 Order = 3, GroupName = "NinjaKing")]
        public string AccountName { get; set; }
    }
}
