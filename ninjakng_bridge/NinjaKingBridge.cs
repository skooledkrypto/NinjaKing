// NinjaKingBridge.cs
// NinjaTrader 8 NinjaScript Indicator
// Data bridge only -- writes candle CSVs for Python to read.
// No order execution. Paper trading is handled entirely in Python.
// Live order execution is Sprint 9 (NinjaKingStrategy.cs).
//
// Setup in NT8:
//   1. Copy to Documents\NinjaTrader 8\bin\Custom\Indicators\
//   2. Compile in NT8 (Tools > Edit NinjaScript > Compile)
//   3. Apply to MNQ M5 chart  -- writes mnq_m5.csv / mnq_h1.csv / mnq_h4.csv
//   4. Apply to MES M5 chart  -- writes mes_m5.csv / mes_h1.csv / mes_h4.csv
//   5. Set ShareDir property to C:\Users\conno\NinjaKing\shared on each chart
//
// The indicator auto-detects the chart instrument (MNQ vs MES) and writes
// to the correct file prefix. Both charts must use the same ShareDir.
//
// Output files (overwritten on each bar close):
//   MNQ chart: shared\candles\mnq_m5.csv / mnq_h1.csv / mnq_h4.csv
//   MES chart: shared\candles\mes_m5.csv / mes_h1.csv / mes_h4.csv

#region Using declarations
using System;
using System.ComponentModel;
using System.ComponentModel.DataAnnotations;
using System.Globalization;
using System.IO;
using System.Text;
using System.Xml.Serialization;
using NinjaTrader.Cbi;
using NinjaTrader.Data;
using NinjaTrader.Gui;
using NinjaTrader.Gui.Chart;
using NinjaTrader.NinjaScript;
using NinjaTrader.NinjaScript.DrawingTools;
#endregion

namespace NinjaTrader.NinjaScript.Indicators
{
    public class NinjaKingBridge : Indicator
    {
        private string _m5Path = "";
        private string _h1Path = "";
        private string _h4Path = "";
        private string _instrName = "MNQ";
        private bool   _initialized = false;

        // ------------------------------------------------------------------
        // STATE MACHINE
        // ------------------------------------------------------------------
        protected override void OnStateChange()
        {
            if (State == State.SetDefaults)
            {
                Name        = "NinjaKingBridge";
                Description = "NinjaKing data bridge -- streams candle CSVs for Python";
                IsOverlay   = true;
                IsAutoScale = false;
                Calculate   = Calculate.OnBarClose;
                IsSuspendedWhileInactive = true;
                ShareDir    = @"C:\Users\conno\NinjaKing\shared";

                // Load all available history for all series (M5, H1, H4).
                // Without this NT8 only keeps a small sliding window of bars,
                // which starves the H4 bias engine of BOS context.
                // The chart's "Days to load" setting (set to 90+ days) controls
                // how much history Rithmic/CME actually delivers.
                MaximumBarsLookBack = MaximumBarsLookBack.Infinite;
                BarsRequiredToPlot  = 10;
            }
            else if (State == State.Configure)
            {
                AddDataSeries(BarsPeriodType.Minute, 60);   // H1 -- BarsInProgress 1
                AddDataSeries(BarsPeriodType.Minute, 240);  // H4 -- BarsInProgress 2
            }
            else if (State == State.DataLoaded)
            {
                string root = (ShareDir ?? "").TrimEnd('\\', '/');

                // Auto-detect instrument -- MNQ uses original paths (backward compat),
                // MES uses mes_ prefix, any other instrument uses lower-case name prefix.
                _instrName = Instrument.MasterInstrument.Name.ToUpper();
                string prefix = "";
                if (_instrName.Contains("MES"))
                    prefix = "mes_";
                else if (!_instrName.Contains("MNQ"))
                    prefix = _instrName.ToLower().Replace(" ", "_") + "_";

                _m5Path = root + @"\candles\" + prefix + "m5.csv";
                _h1Path = root + @"\candles\" + prefix + "h1.csv";
                _h4Path = root + @"\candles\" + prefix + "h4.csv";

                try { Directory.CreateDirectory(root + @"\candles"); }
                catch (Exception ex) { Print("NinjaKingBridge: mkdir error -- " + ex.Message); }

                _initialized = true;
                Print("NinjaKingBridge: started -- " + _instrName + " -- " + ShareDir);
            }
            else if (State == State.Terminated)
            {
                _initialized = false;
                Print("NinjaKingBridge: terminated");
            }
        }

        // ------------------------------------------------------------------
        // BAR UPDATE -- write CSV for whichever series just closed
        // With Calculate.OnBarClose each series fires exactly once per bar close
        // ------------------------------------------------------------------
        protected override void OnBarUpdate()
        {
            if (!_initialized) return;

            try
            {
                switch (BarsInProgress)
                {
                    case 0: WriteCandles(_m5Path, 0, 500); break;
                    case 1: WriteCandles(_h1Path, 1, 200); break;
                    case 2: WriteCandles(_h4Path, 2, 500); break;  // 500 H4 bars = ~12 weeks
                }
            }
            catch (Exception ex)
            {
                Print("NinjaKingBridge: OnBarUpdate error -- " + ex.Message);
            }
        }

        // ------------------------------------------------------------------
        // CANDLE WRITER
        // Rewrites the entire CSV on every bar close.
        // Atomic: writes to .tmp then replaces so Python never reads partial.
        // Timestamps are in NT8's chart timezone (Eastern for MNQ).
        // ------------------------------------------------------------------
        private void WriteCandles(string csvPath, int seriesIdx, int maxBars)
        {
            try
            {
                int available = CurrentBars[seriesIdx] + 1;
                int count     = Math.Min(available, maxBars);
                if (count == 0) return;

                var sb = new StringBuilder(count * 64);
                sb.Append("timestamp,open,high,low,close,volume\n");

                // oldest to newest: i = count-1 is oldest, i = 0 is most recent
                for (int i = count - 1; i >= 0; i--)
                {
                    sb.AppendFormat(CultureInfo.InvariantCulture,
                        "{0},{1:F2},{2:F2},{3:F2},{4:F2},{5}\n",
                        Times[seriesIdx][i].ToString("yyyy-MM-dd HH:mm:ss"),
                        Opens[seriesIdx][i],
                        Highs[seriesIdx][i],
                        Lows[seriesIdx][i],
                        Closes[seriesIdx][i],
                        (long)Volumes[seriesIdx][i]);
                }

                string tmp = csvPath + ".tmp";
                File.WriteAllText(tmp, sb.ToString(), Encoding.UTF8);
                if (File.Exists(csvPath))
                    File.Delete(csvPath);
                File.Move(tmp, csvPath);
            }
            catch (Exception ex)
            {
                Print("NinjaKingBridge: WriteCandles error -- " + ex.Message);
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
