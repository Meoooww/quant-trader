"""Serve the cross-platform strategy dashboard on port 18766."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quant_trader.monitoring.cross_page import main


if __name__ == "__main__":
    main()
