"""Manage dashboards using the shared service lifecycle."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quant_trader.monitoring.services import main

if __name__ == "__main__":
    main("dashboards")
