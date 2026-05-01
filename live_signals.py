"""Root shortcut -- delegates to monitoring/live_signals.py"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from monitoring.live_signals import main
if __name__ == "__main__":
    main()
