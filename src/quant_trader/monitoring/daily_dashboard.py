"""HTTP server for notification history; never starts a sender or collector."""
from .http import serve

from quant_trader.monitoring.daily_page import render


def main():
    serve(render, ("127.0.0.1", 18777))


if __name__ == "__main__":
    main()
