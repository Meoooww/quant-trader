"""CLI for inspecting the durable paper ledger and running deterministic replays."""
import json
from pathlib import Path
import time

from quant_trader.execution.basis_ledger import Ledger
from quant_trader.execution.basis_replay import replay
from quant_trader.runtime_paths import PATHS
from quant_trader.notifications.config import DEFAULT_CONFIG, build_service, load_settings
from quant_trader.notifications.service import WorkerAlreadyRunning
from quant_trader.strategies.btc_basis import number


def print_report(report, detail):
    if detail:
        print(json.dumps(report, default=number, ensure_ascii=False, indent=2))
        return
    print(f"模拟交易 {report['id']}")
    d = report["decision"]
    if "edge_usd" in d:
        print(f"预计净收益 {d['net_usd']} 美元，短债 {d['bond_usd']} 美元，差额 {d['edge_usd']} 美元")
    if d["reason"]:
        print(f"跳过开仓：{d['reason']}，可配对 {d['available_btc']} BTC")
    for event in report["events"]:
        if event["notice"]:
            n = json.loads(event["notice"])
            print(n["body"].split("\n")[0], "#" + n["event_id"][:12])
    print(f"剩余现货 {number(report['position']['spot_btc'])} BTC，"
          f"合约空头 {number(report['position']['short_btc'])} BTC")


def deliver(ledger, trade, config, wait):
    settings = load_settings(Path(config) if config else DEFAULT_CONFIG)
    if not settings:
        raise ValueError("通知通道尚未启用")
    service = build_service(settings)
    try:
        try:
            service.start()
        except WorkerAlreadyRunning:
            pass
        ledger.publish(service, trade)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if not any(r["status"]=="pending" for r in service.store.rows()):
                break
            time.sleep(0.2)
        print("请在通知账本核对送达状态，并在手表核对短编号。")
    finally:
        service.close()


def run(args):
    if args.btc_demo:
        from vnpy.event import EventEngine
        from quant_trader.gateways.okx.basis_demo import DemoGateway
        from quant_trader.execution.okx_demo import ledger_for, opening, prepare, public_quote, reconcile
        gateway = DemoGateway(EventEngine())
        if args.btc_demo == "quote":
            quote = public_quote(gateway,args.contract)
            if not args.details:
                quote["spot_asks"] = quote["spot_asks"][:1]
                quote["future_bids"] = quote["future_bids"][:1]
            print(json.dumps(quote, ensure_ascii=False, indent=2))
            return
        if args.btc_demo == "sync":
            uid = gateway.api("account/config")[0]["uid"]
            ledger = ledger_for(uid)
            trade = ledger.active("OKX_DEMO/"+uid)
            if not trade:
                print("没有待核对的 OKX 模拟组合")
                return
            report = reconcile(gateway,ledger,trade)
        else:
            plan, acct = prepare(gateway,args.contract)
            if args.btc_demo == "check":
                fields = ("spot","contract","qty","currency","leverage","spot_rate","future_rate","delivery_rate")
                print(json.dumps({k:plan[k] for k in fields},ensure_ascii=False,indent=2))
                print(f"现有挂单 {len(acct['pending'])}，合约持仓 {len(acct['positions'])}")
                return
            ledger = ledger_for(acct["uid"])
            report = opening(gateway,plan,acct,ledger,args.benchmark)
        print_report(report,args.details)
        checks = [e["data"] for e in report["events"] if e["kind"]=="reconcile" and "matches" in e["data"]]
        if checks:
            print("交易所持仓核对", json.dumps(checks[-1],ensure_ascii=False))
        if args.btc_notify:
            deliver(ledger,report["id"],args.notification_config,args.wait)
        return
    if args.btc_instruments:
        from vnpy.event import EventEngine
        from quant_trader.gateways.okx.basis_demo import DemoGateway
        rows = DemoGateway(EventEngine()).instruments()
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        if not rows:
            print("OKX 模拟环境没有可用的 USD 线性 BTC 定期合约。")
        return
    ledger = Ledger(args.btc_db or PATHS.basis_replay)
    if args.btc_replay:
        report = replay(ledger, args.btc_replay, args.trade_id)
    else:
        report = ledger.inspect(args.btc_report)
    print_report(report, args.details)
    if args.btc_notify:
        deliver(ledger, report["id"], args.notification_config, args.wait)
