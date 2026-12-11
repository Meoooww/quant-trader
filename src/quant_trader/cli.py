import argparse
import sys


def main():
    if sys.argv[1:2] == ["ipo-watch"]:
        from quant_trader.strategies.ipo_config import DEFAULT_CONFIG
        from quant_trader.notifications.ipo_watch import run
        parser = argparse.ArgumentParser(description="IPO 每日采集与申购评估；港股使用 Cibo，不下单")
        parser.add_argument("action", choices=("preview", "send", "once", "watch", "status", "export"))
        parser.add_argument("--config", default=DEFAULT_CONFIG, help="ipo-hk.toml 路径")
        parser.add_argument("--notification-config", help="复用 notifications.toml")
        parser.add_argument("--replay", help="仅 preview：含 prospectus.json、predict.json 的离线目录")
        parser.add_argument("--as-of", help="仅离线回放：带时区的 ISO 时间")
        parser.add_argument("--output", help="导出完整评估和原始响应的 JSON 路径")
        parser.add_argument("--report-id", help="export 的评估编号")
        parser.add_argument("--wait", type=int, default=15, help="等待投递秒数，1–120")
        args = parser.parse_args(sys.argv[2:])
        if args.replay and args.action != "preview":
            parser.error("--replay 仅用于 preview")
        if args.as_of and not args.replay:
            parser.error("--as-of 仅用于离线回放")
        if args.output and args.action not in {"preview", "export"}:
            parser.error("--output 仅用于 preview/export")
        if args.action == "export" and not (args.report_id and args.output):
            parser.error("export 需填写 --report-id 和 --output")
        if not 1 <= args.wait <= 120:
            parser.error("--wait 必须介于 1–120")
        raise SystemExit(run(args))
    if sys.argv[1:2] == ["daily-digest"]:
        from quant_trader.notifications.digest_config import DEFAULT_CONFIG
        from quant_trader.notifications.daily_digest import run
        parser = argparse.ArgumentParser(description="每日信息通知；IPO 自动采集，重点由配置指定")
        parser.add_argument("action", choices=("preview", "ipo", "once", "send", "watch", "status"),
                            help="预览 / IPO完整日历 / 到点发送一次 / 每次手动抓取并发送 / 定时运行 / 查看记录")
        parser.add_argument("--config", default=DEFAULT_CONFIG, help="daily-digest.toml 路径")
        parser.add_argument("--notification-config", help="复用的 notifications.toml 路径")
        parser.add_argument("--offline", action="store_true", help="仅 preview/ipo：不联网抓取")
        parser.add_argument("--wait", type=int, default=15, help="单次运行等待投递秒数，1–120")
        args = parser.parse_args(sys.argv[2:])
        if args.offline and args.action not in {"preview", "ipo"}:
            parser.error("--offline 仅用于 preview 或 ipo")
        if not 1 <= args.wait <= 120:
            parser.error("--wait 必须介于 1–120")
        raise SystemExit(run(args))
    if sys.argv[1:2] == ["cross-spot"]:
        from quant_trader.execution.cross_spot import main as cross_spot
        return cross_spot(sys.argv[2:])
    if sys.argv[1:2] == ["binance"]:
        from quant_trader.execution.binance_commands import main as binance
        return binance(sys.argv[2:])
    parser = argparse.ArgumentParser(epilog="币安账户见 binance --help，跨平台双腿见 cross-spot --help，每日通知见 daily-digest --help，IPO 评估见 ipo-watch --help")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--binance-depth", choices=("BTCUSDT", "PAXGUSDT"),
                       help="读取指定币安现货交易对的五档公开盘口")
    from quant_trader.execution.basis_replay import SCENARIOS
    modes.add_argument("--btc-replay", choices=SCENARIOS, help="回放二期 BTC 定期套利样例")
    modes.add_argument("--btc-report", metavar="ID", help="从本地账本重建指定交易")
    modes.add_argument("--btc-instruments", action="store_true", help="核对 OKX 模拟盘公开挂牌")
    modes.add_argument("--btc-demo", choices=("quote","check","open","sync"), help="OKX 模拟行情、账户检查、条件开仓及回报核对")
    parser.add_argument("--contract", help="指定 BTC-USD_UM 到期合约")
    parser.add_argument("--benchmark", help="开仓短债收益率 TOML 文件")
    parser.add_argument("--btc-db", help="回放账本路径")
    parser.add_argument("--details", action="store_true", help="显示原始盘口、逐笔记录及资金报告")
    parser.add_argument("--trade-id", help="为本次回放指定可复用的交易编号")
    parser.add_argument("--btc-notify", action="store_true", help="明确启用本次回放的 Pushover 通知")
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
    if args.binance_depth:
        import json
        from quant_trader.gateways.binance.spot import read_depth
        try:
            snapshot = read_depth(args.binance_depth)
        except (RuntimeError, ValueError) as exc:
            parser.exit(1, f"币安行情读取失败（{args.binance_depth}）：{exc}\n")
        print(json.dumps(snapshot, ensure_ascii=False))
        return
    if args.btc_replay or args.btc_report or args.btc_instruments or args.btc_demo:
        from quant_trader.execution.basis_commands import run
        run(args)
        return
    if args.notify_test or args.notify_status or args.notify_retry:
        from quant_trader.notifications.commands import run
        raise SystemExit(run(args))
    from quant_trader.bootstrap import run_ui
    run_ui(nvda_paper=args.nvda_paper, preview=args.preview,
           notification_config=args.notification_config)
