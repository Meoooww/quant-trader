"""Serve the OKX page, optionally rendering a live, read-only preview."""
import argparse
from functools import partial
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quant_trader.monitoring.http import serve
from quant_trader.monitoring.okx_dashboard import ADDRESS, render


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=ADDRESS[1])
    parser.add_argument("--preview", action="store_true", help="从现有账本实时渲染，不重启交易监控")
    args = parser.parse_args()
    serve(partial(render, dynamic=args.preview), (ADDRESS[0], args.port))
