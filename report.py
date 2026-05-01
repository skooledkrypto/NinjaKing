"""Root shortcut -- delegates to monitoring/report.py"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from monitoring.report import print_report
if __name__ == "__main__":
    print_report()
