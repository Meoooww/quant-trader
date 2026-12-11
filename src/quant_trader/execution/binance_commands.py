"""Manual spot orders, scoped to one Binance environment and client order ID."""
import argparse
import json
import os
import re
from decimal import Decimal

from quant_trader.runtime_paths import RuntimePaths, ROOT
from quant_trader.gateways.binance.account import client, run_request

SYMBOLS = ("BTCUSDT", "PAXGUSDT")


def positive(value):
    if not re.fullmatch(r"[0-9]{1,20}(?:\.[0-9]{1,20})?", value) or Decimal(value) <= 0:
        raise argparse.ArgumentTypeError("请输入正的十进制价格或数量")
    return value


def client_id(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,36}", value):
        raise argparse.ArgumentTypeError("订单编号限 1–36 位字母、数字、下划线或连字符")
    return value


def reserve(args):
    directory = RuntimePaths(ROOT / "var").binance_orders(args.env)
    directory.mkdir(parents=True, exist_ok=True)
    try:
        with (directory / (args.id + ".json")).open("x") as file:
            json.dump(vars(args), file)
            file.flush()
            os.fsync(file.fileno())
    except FileExistsError:
        raise ValueError(f"订单编号 {args.id} 已使用，请用 status 核对") from None


def main(argv):
    parser = argparse.ArgumentParser(prog="quant-trader binance")
    parser.add_argument("--env", choices=("demo", "live"), required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (
        ("account", "读取现货余额"), ("rules", "查询交易对状态和限制"), ("depth", "读取当前环境盘口"),
        ("validate", "交易所校验限价单"), ("place", "提交 GTC 限价单"),
        ("status", "按本地编号查单"), ("fills", "按订单查询成交及手续费"), ("cancel", "撤单"),
    ):
        sub = actions.add_parser(name, help=help_text)
        if name != "account":
            sub.add_argument("symbol", choices=SYMBOLS)
        if name not in ("account", "rules", "depth"):
            sub.add_argument("--id", required=True, type=client_id)
        if name in ("place", "validate"):
            sub.add_argument("--side", choices=("BUY", "SELL"), required=True)
            sub.add_argument("--price", type=positive, required=True)
            sub.add_argument("--qty", type=positive, required=True)
        if name in ("place", "cancel"):
            sub.add_argument("--confirm-live", action="store_true", help="确认修改实盘订单")
    args = parser.parse_args(argv)
    mutation = args.action in ("place", "cancel")
    if mutation and args.env == "live" and not args.confirm_live:
        parser.error("实盘下单或撤单需要 --confirm-live")
    try:
        api = client(args.env, signed=args.action not in ("rules", "depth"))
        if args.action == "place":
            reserve(args)
    except (OSError, ValueError, ImportError) as exc:
        parser.exit(1, f"{exc}\n")
    try:
        result = run_request(api, args)
    except Exception as exc:
        # Network exceptions can contain the full signed URL. Never print them.
        code = getattr(exc, "status_code", None)
        message = f"{args.env} {args.action} 请求失败 ({type(exc).__name__}, code={code})"
        if mutation:
            message += f"。请先用 status {args.symbol} --id {args.id} 核对，再决定下一步"
        parser.exit(1, message + "\n")
    print(json.dumps({"env": args.env, "action": args.action, "result": result}, ensure_ascii=False))
