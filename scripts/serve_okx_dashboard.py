"""Manually serve the OKX page when the watcher is offline."""
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quant_trader.monitoring.okx_dashboard import ADDRESS, Dashboard


if __name__ == "__main__":
    with ThreadingHTTPServer(ADDRESS, Dashboard) as server:
        server.serve_forever()
