"""Root shortcut -- delegates to monitoring/dashboard.py"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from monitoring.dashboard import start
if __name__ == "__main__":
    start()
