import argparse


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--nvda-paper", action="store_true", help="Load the NVDA paper gateway and CTA panel")
    modes.add_argument("--preview", action="store_true", help="Open the UI without broker gateways")
    modes.add_argument("--notify-test", action="store_true", help="Queue a real Pushover test notification; never trade")
    modes.add_argument("--notify-status", action="store_true", help="Read local notification delivery status")
    modes.add_argument("--notify-retry", action="store_true", help="Process existing pending notifications; never trade")
    parser.add_argument("--notification-config", help="Path to local notifications.toml")
    parser.add_argument("--sample-id", help="Stable test identity for duplicate checks")
    parser.add_argument("--wait", type=int, default=15, help="Seconds to run notification worker (1-120)")
    args = parser.parse_args()
    if not 1 <= args.wait <= 120:
        parser.error("--wait must be between 1 and 120")
    if args.sample_id and not args.notify_test:
        parser.error("--sample-id requires --notify-test")

    from quant_trader.monitoring.runtime_log import setup
    setup()
    if args.notify_test or args.notify_status or args.notify_retry:
        from quant_trader.notifications.commands import run
        raise SystemExit(run(args))
    from quant_trader.bootstrap import run_ui
    run_ui(nvda_paper=args.nvda_paper, preview=args.preview,
           notification_config=args.notification_config)
