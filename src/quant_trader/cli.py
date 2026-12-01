import argparse


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--nvda-paper", action="store_true", help="Load the NVDA paper gateway and CTA panel")
    modes.add_argument("--preview", action="store_true", help="Open the UI without broker gateways")
    args = parser.parse_args()

    from quant_trader.monitoring.runtime_log import setup
    setup()
    from quant_trader.bootstrap import run_ui
    run_ui(nvda_paper=args.nvda_paper, preview=args.preview)
