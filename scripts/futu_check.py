"""
富途网关连通性自检脚本（无 UI，模拟盘）。

用途：验证 P1 —— 连接 OpenD、查询账户/持仓/合约、订阅行情。
前置：本机已安装并登录 Futu OpenD，API 端口 11111。

安全约定（见 trd-一期.md 第 8 节）：
- 默认强制 SIMULATE 环境，绝不误连实盘。
- 凭证一律从环境变量读取，不写进代码、不提交 git。

环境变量：
  FUTU_HOST       OpenD 地址，默认 127.0.0.1
  FUTU_PORT       OpenD 端口，默认 11111
  FUTU_PASSWORD   交易解锁密码（模拟盘查询/下单通常不需要，可留空）
  FUTU_MARKET     交易市场 HK / US / HK_FUTURE，默认 US
  FUTU_ENV        REAL / SIMULATE，默认 SIMULATE（显式设 REAL 才会连实盘）
  FUTU_SYMBOL     订阅测试标的，默认按市场自动选择
  FUTU_HOLD_SEC   连接后保持运行秒数，默认 15

运行：
  .venv/bin/python quant-trader/scripts/futu_check.py
"""

import os
from time import sleep, time

from futu import TrdEnv

from vnpy.event import EventEngine
from vnpy.trader.engine import MainEngine
from vnpy.trader.event import (
    EVENT_LOG,
    EVENT_ACCOUNT,
    EVENT_POSITION,
    EVENT_CONTRACT,
    EVENT_ORDER,
    EVENT_TRADE,
    EVENT_TICK,
)
from vnpy.trader.object import SubscribeRequest
from vnpy.trader.constant import Exchange

from vnpy_futu import FutuGateway


# 市场 -> (vn.py 交易所, 默认订阅标的)
MARKET_DEFAULTS = {
    "US": (Exchange.SMART, "AAPL"),
    "HK": (Exchange.SEHK, "00700"),
    "HK_FUTURE": (Exchange.HKFE, "HSImain"),
}


def main() -> None:
    host = os.environ.get("FUTU_HOST", "127.0.0.1")
    port = int(os.environ.get("FUTU_PORT", "11111"))
    password = os.environ.get("FUTU_PASSWORD", "")
    market = os.environ.get("FUTU_MARKET", "US").upper()
    env_name = os.environ.get("FUTU_ENV", "SIMULATE").upper()
    hold_sec = int(os.environ.get("FUTU_HOLD_SEC", "15"))

    if market not in MARKET_DEFAULTS:
        raise SystemExit(f"FUTU_MARKET 非法：{market}（应为 US / HK / HK_FUTURE）")

    # 环境：默认 SIMULATE，只有显式设 REAL 才连实盘
    env = TrdEnv.REAL if env_name == "REAL" else TrdEnv.SIMULATE
    if env == TrdEnv.REAL:
        print("!!! 警告：当前为 REAL 实盘环境 !!!")
    else:
        print(">>> 环境：SIMULATE 模拟盘")

    exchange, default_symbol = MARKET_DEFAULTS[market]
    symbol = os.environ.get("FUTU_SYMBOL", default_symbol)

    # 事件引擎 + 主引擎
    event_engine = EventEngine()
    main_engine = MainEngine(event_engine)
    main_engine.add_gateway(FutuGateway)

    # 统计计数，便于最后判定链路是否打通
    counters = {"account": 0, "position": 0, "contract": 0, "order": 0, "trade": 0, "tick": 0}

    def on_log(event):
        log = event.data
        print(f"[LOG] {log.time} {log.gateway_name} {log.msg}")

    def on_account(event):
        counters["account"] += 1
        a = event.data
        if counters["account"] <= 5:
            print(f"[ACCOUNT] {a.accountid} balance={a.balance} frozen={a.frozen}")

    def on_position(event):
        counters["position"] += 1
        p = event.data
        print(f"[POSITION] {p.vt_symbol} vol={p.volume} price={p.price} pnl={p.pnl}")

    def on_contract(event):
        counters["contract"] += 1

    def on_order(event):
        counters["order"] += 1
        o = event.data
        print(f"[ORDER] {o.vt_symbol} {o.direction.value} {o.price} x{o.volume} status={o.status.value}")

    def on_trade(event):
        counters["trade"] += 1
        t = event.data
        print(f"[TRADE] {t.vt_symbol} {t.direction.value} {t.price} x{t.volume}")

    def on_tick(event):
        counters["tick"] += 1
        t = event.data
        if counters["tick"] <= 5:
            print(f"[TICK] {t.vt_symbol} last={t.last_price} bid1={t.bid_price_1} ask1={t.ask_price_1} {t.datetime}")

    event_engine.register(EVENT_LOG, on_log)
    event_engine.register(EVENT_ACCOUNT, on_account)
    event_engine.register(EVENT_POSITION, on_position)
    event_engine.register(EVENT_CONTRACT, on_contract)
    event_engine.register(EVENT_ORDER, on_order)
    event_engine.register(EVENT_TRADE, on_trade)
    event_engine.register(EVENT_TICK, on_tick)

    setting = {
        "密码": password,
        "地址": host,
        "端口": port,
        "市场": market,
        "环境": env,
    }

    print(f">>> 连接 FUTU OpenD {host}:{port} 市场={market} 标的={symbol}")
    main_engine.connect(setting, "FUTU")

    # 等待合约/账户初始化
    sleep(5)

    # 订阅行情
    req = SubscribeRequest(symbol=symbol, exchange=exchange)
    print(f">>> 订阅行情 {symbol}.{exchange.value}")
    main_engine.subscribe(req, "FUTU")

    # 保持运行，接收推送
    deadline = time() + hold_sec
    while time() < deadline:
        sleep(1)

    print("\n===== 自检结果 =====")
    print(f"合约数量 contracts = {counters['contract']}")
    print(f"账户推送 account   = {counters['account']}")
    print(f"持仓推送 position  = {counters['position']}")
    print(f"委托推送 order     = {counters['order']}")
    print(f"成交推送 trade     = {counters['trade']}")
    print(f"行情推送 tick      = {counters['tick']}")

    ok = counters["contract"] > 0 and counters["account"] > 0
    print(">>> 连接/查询链路：", "打通" if ok else "未打通（检查 OpenD 是否登录、市场权限、密码）")

    main_engine.close()
    sleep(1)


if __name__ == "__main__":
    main()
