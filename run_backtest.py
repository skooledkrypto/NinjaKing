"""Root shortcut -- delegates to backtesting/run_backtest.py
Usage: python run_backtest.py --nt8 | --full | --quick | --optimize | --csv FILE
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backtesting.run_backtest import main
if __name__ == "__main__":
    main()
