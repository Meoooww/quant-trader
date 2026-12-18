"""Command boundary for current services and controlled order recovery."""
import argparse
from importlib import import_module
from quant_trader.settings import DEFAULT_CONFIG, DIGEST_CONFIG, IPO_CONFIG
from quant_trader.strategies.btc_basis import positive


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("daily-digest", "ipo-watch", "mac-notes"):
        sub = commands.add_parser(name)
        actions = ("preview", "send", "once", "watch", "status")
        actions += ("export",) if name == "ipo-watch" else (("ipo",) if name == "daily-digest" else ())
        sub.add_argument("action", choices=actions)
        sub.add_argument("--config", default=IPO_CONFIG if name == "ipo-watch" else DIGEST_CONFIG)
        sub.add_argument("--wait", type=int, default=15)
        sub.set_defaults(offline=False, replay=None, as_of=None, output=None, report_id=None)
        if name == "daily-digest":
            sub.add_argument("--offline", action="store_true")
        elif name == "ipo-watch":
            for flag in ("replay", "as-of", "output", "report-id"):
                sub.add_argument("--" + flag)
    history = commands.add_parser("ipo-watch2", help="独立 IPO 历史与发行供给推送")
    history.add_argument("action", choices=("preview", "send", "once", "watch", "status", "seed", "collect", "history", "export", "note"))
    history.add_argument("--config", default=IPO_CONFIG)
    history.add_argument("--wait", type=int, default=30)
    for flag in ("code", "issue-id", "as-of", "output", "source", "text", "event-time", "supersedes"):
        history.add_argument("--" + flag)
    history.add_argument("--kind", choices=("opinion", "outcome"), default="opinion")
    recovery = commands.add_parser("cross-spot", help="核对或恢复既有交易，不新建演练")
    recovery.add_argument("action", choices=("sync", "recover"))
    recovery.add_argument("id")
    recovery.add_argument("--max-loss", type=positive)
    args = parser.parse_args()
    if args.command == "cross-spot":
        if args.action == "recover" and args.max_loss is None:
            parser.error("recover 需要明确填写 --max-loss")
        from quant_trader.execution.cross_spot import recover_command
        return recover_command(args)
    if not 1 <= args.wait <= 120:
        parser.error("--wait 必须介于 1–120")
    if args.command == "ipo-watch2":
        if args.action in {"history", "export", "note"} and not (args.code or args.issue_id):
            parser.error("请提供 --code 或 --issue-id")
        if args.action == "note" and not (args.source and args.text):
            parser.error("note 需要 --source 和 --text")
        if args.as_of and args.action not in {"history", "export"}:
            parser.error("--as-of 仅用于 history/export")
        if args.output and args.action not in {"preview", "history", "export"}:
            parser.error("--output 仅用于 preview/history/export")
        from quant_trader.notifications.ipo_watch2 import run
        return run(args)
    if args.offline and args.action not in {"preview", "ipo"}:
        parser.error("--offline 仅用于 preview/ipo")
    if args.replay and (args.command != "ipo-watch" or args.action != "preview"):
        parser.error("--replay 仅用于 IPO preview")
    if args.as_of and not args.replay:
        parser.error("--as-of 需要 --replay")
    if args.output and args.action not in {"preview", "export"}:
        parser.error("--output 仅用于 preview/export")
    if args.action == "export" and not (args.report_id and args.output):
        parser.error("export 需要 --report-id 和 --output")
    return import_module("quant_trader.notifications." + args.command.replace("-", "_")).run(args)
