"""Lumen Launcher — запуск: python main.py (или pythonw main.py без консоли)."""
import sys

from lumen.app import run

if __name__ == "__main__":
    sys.exit(run(sys.argv))
