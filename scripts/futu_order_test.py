"""
富途港股模拟盘：下单 + 撤单链路测试（P1 最后一步）。

安全设计（note.md「不犯错、确保在牌桌上」）：
- 强制 SIMULATE 模拟盘，绝不碰实盘。
- 只下**远离市价的买入限价单**（默认腾讯 00700 @ 100 HKD，市价约 300-600，绝不成交）。
- 下单成功拿到回报后**立即撤单**，并等待撤单确认。

环境变量：
  FUTU_HOST / FUTU_PORT        默认 127.0.0.1 / 11111
  FUTU_TEST_SYMBOL             默认 00700（腾讯，港股，手数 100）
  FUTU_TEST_PRICE             限价，默认 100.0（远低于市价）
  FUTU_TEST_VOLUME            数量，默认 100（需为 1 手整数倍）

运行：
  .venv/bin/python quant-trader/scripts/futu_order_test.py
"""

import os
from time import sleep, time

from futu import TrdEnv

from vnpy.event import EventEngine
from vnpy.trader.engine import MainEngine
from vnpy.trader.event import EVENT_LOG, EVENT_ORDER, EVENT_TRADE
from vnpy.trader.object import OrderRequest, CancelRequest
from vnpy.trader.constant import Exchange, Direction, OrderType, Status

from vnpy_futu import FutuGateway


def main() -> None:
    host = os.environ.get("FUTU_HOST", "127.0.0.1")
    port = int(os.environ.get("FUTU_PORT", "11111"))
    symbol = os.environ.get("FUTU_TEST_SYMBOL", "00700")
    price = float(os.environ.get("FUTU_TEST_PRICE", "100.0"))
    volume = float(os.environ.get("FUTU_TEST_VOLUME", "100"))
    exchange = Exchange.SEHK  # 港股

    event_engine = EventEngine()
    main_engine = MainEngine(event_engine)
    main_engine.add_gateway(FutuGateway)

    orders = {}   # vt_orderid -> last status

    def on_log(event):
        log = event.data
        print(f"[LOG] {log.time} {log.gateway_name} {log.msg}")

    def on_order(event):
        o = event.data
        orders[o.vt_orderid] = o.status
        print(f"[ORDER] id={o.orderid} {o.vt_symbol} {o.direction.value} {o.price} x{o.volume} "
              f"traded={o.traded} status={o.status.value}")

    def on_trade(event):
        t = event.data
        print(f"[TRADE] !!! 发生成交 {t.vt_symbol} {t.price} x{t.volume}（不应出现，价格应远离市价）")

    event_engine.register(EVENT_LOG, on_log)
    event_engine.register(EVENT_ORDER, on_order)
    event_engine.register(EVENT_TRADE, on_trade)

    setting = {
        "密码": os.environ.get("FUTU_PASSWORD", ""),
        "地址": host,
        "端口": port,
        "市场": "HK",
        "环境": TrdEnv.SIMULATE,   # 强制模拟盘
    }

    print(f">>> 连接 FUTU OpenD {host}:{port} 市场=HK 环境=SIMULATE")
    main_engine.connect(setting, "FUTU")
    sleep(5)  # 等合约/账户初始化

    # 下单：远离市价的买入限价单
    req = OrderRequest(
        symbol=symbol,
        exchange=exchange,
        direction=Direction.LONG,
        type=OrderType.LIMIT,
        volume=volume,
        price=price,
        reference="p1_order_cancel_test",
    )
    print(f">>> 下单：BUY {symbol}.HK {volume} @ {price} HKD（远低于市价，不应成交）")
    vt_orderid = main_engine.send_order(req, "FUTU")

    if not vt_orderid:
        print(">>> 下单失败：send_order 返回空（见上方 LOG）")
        main_engine.close()
        return

    print(f">>> 已提交，vt_orderid={vt_orderid}")

    # 等待委托回报（SUBMITTING/NOTTRADED）
    waited = 0
    while waited < 8:
        sleep(1)
        waited += 1
        st = orders.get(vt_orderid)
        if st in (Status.NOTTRADED, Status.PARTTRADED, Status.REJECTED, Status.CANCELLED):
            break

    orderid = vt_orderid.split(".")[-1]
    status_before = orders.get(vt_orderid)
    print(f">>> 撤单前状态：{status_before.value if status_before else '无回报'}")

    if status_before == Status.REJECTED:
        print(">>> 委托被拒，无需撤单（可能港股未开盘或价格限制）")
        main_engine.close()
        sleep(1)
        return

    # 撤单
    cancel_req = CancelRequest(orderid=orderid, symbol=symbol, exchange=exchange)
    print(f">>> 撤单：orderid={orderid}")
    main_engine.cancel_order(cancel_req, "FUTU")

    # 等待撤单确认
    waited = 0
    while waited < 10:
        sleep(1)
        waited += 1
        if orders.get(vt_orderid) == Status.CANCELLED:
            break

    final = orders.get(vt_orderid)
    print("\n===== 下单/撤单自检结果 =====")
    print(f"vt_orderid = {vt_orderid}")
    print(f"最终状态   = {final.value if final else '无'}")
    ok = final == Status.CANCELLED
    print(">>> 下单/撤单链路：", "打通（已成功撤单）" if ok else f"未完全打通（最终 {final.value if final else '无回报'}）")

    main_engine.close()
    sleep(1)


if __name__ == "__main__":
    main()
