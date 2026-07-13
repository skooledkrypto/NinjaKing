"""
stop_bot.py -- gracefully stop the running multi-instrument bot from ANY terminal.

Writes shared/STOP.flag, which run_multi.py checks every cycle (<=10s) and then exits
cleanly. It does NOT close open positions -- NT8's NinjaKingStrategy keeps managing any
open trade's stop/target/flat-close natively. Use this instead of hunting for the bot's
window. To restart:  python run_multi.py live

Usage:  python stop_bot.py
"""
import os
import time

FLAG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shared", "STOP.flag")

if __name__ == "__main__":
    os.makedirs(os.path.dirname(FLAG), exist_ok=True)
    with open(FLAG, "w", encoding="utf-8") as f:
        f.write("stop requested %s\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
    print("STOP signal sent -> %s" % FLAG)
    print("run_multi will exit within ~10s. (Any open position is still managed by NT8.)")
