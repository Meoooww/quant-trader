"""One explicitly started NVDA paper round trip."""
import json
import os
from time import monotonic, time

from vnpy.event import EVENT_TIMER
from vnpy.trader.constant import Direction, Exchange, Offset, OrderType, Status
from vnpy.trader.event import EVENT_ORDER
from vnpy.trader.object import OrderRequest
from vnpy.trader.utility import get_file_path
from vnpy_ctastrategy import APP_NAME, CtaTemplate

NAME = "NVDA_TEST"
GATEWAY = "FUTU_PAPER"


class NvdaTestStrategy(CtaTemplate):
    author = "quant-trader"
    parameters = []
    variables = ["stage", "sell_at"]
    stage = "idle"
    sell_at = 0.0
    active = False

    def on_init(self):
        self.write_log("初始化完成。点击启动后市价买入 1 股 NVDA。")

    def on_start(self):
        if self.strategy_name != NAME or self.vt_symbol != "NVDA.SMART":
            self.write_log("请使用实例 NVDA_TEST 和合约 NVDA.SMART")
            return
        main = self.cta_engine.main_engine
        self.gw = main.get_gateway(GATEWAY)
        contract = main.get_contract(self.vt_symbol)
        if not contract or contract.gateway_name != GATEWAY or not self.gw:
            self.write_log("等待 FUTU_PAPER 合约查询成功后，请停止并重新启动策略")
            return
        self.path = get_file_path("nvda_test_roundtrip.json")
        state = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.stage = state.get("stage", "idle")
        self.oid = state.get("order_id", "")
        self.sell_at = state.get("sell_at", 0.0)
        self.pos = int(self.stage in ("holding", "sell_intent", "selling"))
        # A new explicit start can launch a new round after a completed one.
        if self.stage == "done":
            self.stage = "idle"
        if self.stage in ("buy_intent", "sell_intent", "review"):
            self.write_log(f"状态 {self.stage}，请核对券商订单和持仓")
            return
        self.next_check = 0
        self.active = True
        main.event_engine.register(EVENT_ORDER, self.order_update)
        main.event_engine.register(EVENT_TIMER, self.tick_timer)
        self.write_log(f"已启动，状态 {self.stage}")

    def on_stop(self):
        if self.active:
            self.active = False
            engine = self.cta_engine.main_engine.event_engine
            engine.unregister(EVENT_TIMER, self.tick_timer)
            engine.unregister(EVENT_ORDER, self.order_update)

    def save(self, stage, oid="", sell_at=0.0):
        data = dict(stage=stage, order_id=oid, sell_at=sell_at)
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w") as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(self.path)
        self.stage, self.oid, self.sell_at = stage, oid, sell_at
        self.pos = int(stage in ("holding", "selling", "sell_intent"))
        self.put_event()

    def submit_market(self, buy):
        qty = 0 if buy else 1
        if not self.gw.clear_to_send(qty):
            self.write_log(f"持仓或挂单不符，预期 NVDA {qty} 股且无挂单")
            if buy:
                self.on_stop()
            return
        self.save("buy_intent" if buy else "sell_intent")
        req = OrderRequest(symbol="NVDA", exchange=Exchange.SMART,
                           direction=Direction.LONG if buy else Direction.SHORT,
                           offset=Offset.OPEN if buy else Offset.CLOSE,
                           type=OrderType.MARKET, volume=1, price=0,
                           reference=f"{APP_NAME}_{NAME}")
        oid = self.gw.send_order(req)
        if oid:
            self.save("buying" if buy else "selling", oid)
            self.write_log(f"已提交市价{'买' if buy else '卖'}单 {oid}")
        else:
            self.write_log("未取得订单号，请核对券商委托")

    def tick_timer(self, event):
        # CTA sets trading=True immediately after on_start returns.
        if not self.active or not self.trading or monotonic() < self.next_check:
            return
        if self.stage == "holding" and time() < self.sell_at:
            return
        self.next_check = monotonic() + 5
        try:
            if self.stage == "idle":
                self.submit_market(True)
            elif self.stage == "holding":
                self.submit_market(False)
            elif self.stage in ("buying", "selling"):
                result = self.gw.order_state(self.oid)
                if result:
                    self.settle(*result)
            elif self.stage == "verify_flat" and self.gw.clear_to_send(0):
                self.save("done")
                self.write_log("本轮完成，已确认 NVDA 空仓且无挂单")
        except Exception as exc:
            self.write_log(f"状态 {self.stage}，检查失败：{exc}")

    def order_update(self, event):
        order = event.data
        if self.active and order.vt_orderid == self.oid:
            try:
                self.settle(order.status, order.traded)
            except Exception as exc:
                self.write_log(f"处理订单回报失败：{exc}")

    def settle(self, status, traded):
        if self.stage not in ("buying", "selling"):
            return
        if traded == 1:
            if self.stage == "buying":
                self.save("holding", sell_at=time() + 180)
                self.write_log("买入成交 1 股，开始计时 180 秒")
            else:
                self.save("verify_flat")
                self.write_log("卖出成交 1 股，核对空仓")
            self.next_check = 0
        elif status in (Status.REJECTED, Status.CANCELLED):
            self.save("review", self.oid)
            self.write_log(f"委托{status.value}，请核对券商订单和持仓")
